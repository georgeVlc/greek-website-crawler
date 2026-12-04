"""Share candidate domains, inspect a local database, and create safe worker backups.

These operations use ordinary JSONL/ZIP files: teammates do not need a server,
shared network filesystem, or third-party synchronization service.
"""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import importlib.util
import json
import re
import sqlite3
import tempfile
import zipfile

from greekcrawler.config import PROJECT_ROOT, load_config
from greekcrawler.storage import connect, database_status, save_observation
from greekcrawler.urls import domain_of, shard_of


def export_handoffs(db_path: str, index: int, workers: int,
                    folder: str | Path = "output/handoffs") -> dict:
    """Produce both auditable JSONL and optional URL seeds for a recipient worker.

    JSONL retains original discovery provenance and eligibility; the .txt file is
    only a convenience for manual seeding, which can change scheduling eligibility.
    """
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    base = out / f"to-{index}of{workers}"
    db = connect(db_path)
    rows = [dict(r) for r in db.execute(
        "SELECT * FROM frontier WHERE status='pending' ORDER BY domain")
        if shard_of(r["domain"], workers) == index]
    db.close()
    with base.with_suffix(".jsonl").open("w", encoding="utf-8") as handle:
        for row in rows:
            record = {key: row.get(key) for key in (
                "domain", "candidate_url", "source_url", "discovery_method",
                "source_run_id", "source_mode", "priority", "balanced_ok")}
            record["owner"] = f"{index}/{workers}"
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    base.with_suffix(".txt").write_text(
        "".join(f"https://{r['domain']}/\n" for r in rows), encoding="utf-8")
    return {"candidate_domains": len(rows), "jsonl": str(base.with_suffix(".jsonl")),
            "txt": str(base.with_suffix(".txt")), "worker": f"{index}/{workers}"}


def import_handoffs(db_path: str, paths: list[str], index: int, workers: int) -> dict:
    """Import only domains assigned to this worker, retaining first-link source.

    Re-imports are safe; records are upserted into the frontier and cannot reset
    an already checked homepage. The next crawl consumes eligible pending rows.
    """
    db = connect(db_path)
    accepted = duplicate = 0
    try:
        for file in paths:
            for number, line in enumerate(Path(file).read_text(encoding="utf-8").splitlines(), 1):
                if not line.strip():
                    continue
                item = json.loads(line)
                domain = item["domain"].lower()
                if (item.get("owner") != f"{index}/{workers}"
                        or shard_of(domain, workers) != index
                        or domain_of(f"https://{domain}/") != domain):
                    raise ValueError(f"Invalid ownership or domain in {file}:{number}: {domain}")
                old = db.execute("SELECT 1 FROM frontier WHERE domain=?", (domain,)).fetchone()
                if old:
                    duplicate += 1
                else:
                    accepted += 1
                save_observation(db, {
                    "kind": "candidate", "domain": domain,
                    "url": item.get("candidate_url") or f"https://{domain}/",
                    "parent_url": item.get("source_url"),
                    "discovery_method": item.get("discovery_method") or "handoff",
                    "run_id": item.get("source_run_id") or "handoff",
                    "discovery_mode": item.get("source_mode") or "handoff",
                    "priority": int(item.get("priority") or 0),
                    "balanced_ok": bool(item.get("balanced_ok")),
                })
        db.commit()
    finally:
        db.close()
    return {"new_candidates": accepted, "existing_candidates": duplicate,
            "worker": f"{index}/{workers}"}


def snapshot(db_path: str, name: str, folder: str | Path = "output/backups",
             workspace: str | Path = "output") -> Path:
    """Create a consistent SQLite backup with essential research outputs, no caches.

    Never simply copy a running WAL-mode .sqlite3 file: SQLite's backup API
    creates a transactionally consistent snapshot even when WAL is active.
    """
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}", name):
        raise ValueError("Snapshot name must contain only letters, digits, dot, _ or -")
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"{name}.zip"
    source = Path(db_path)
    if not source.is_file():
        raise FileNotFoundError(f"No database to back up: {source}")
    if target.exists():
        raise FileExistsError(f"Snapshot exists, choose another name: {target}")
    with tempfile.TemporaryDirectory() as temp:
        copy = Path(temp) / "crawl.sqlite3"
        with sqlite3.connect(source) as src, sqlite3.connect(copy) as dst:
            src.backup(dst)
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            archive.write(copy, "output/crawl.sqlite3")
            # Keep the sample evidence and per-run measurements; logs/JOBDIR are disposable.
            for subdir in ("exports", "analysis", "sample"):
                base = Path(workspace) / subdir
                if base.is_dir():
                    for entry in sorted(base.rglob("*")):
                        if entry.is_file():
                            archive.write(entry,
                                          (Path("output") / subdir /
                                           entry.relative_to(base)).as_posix())
            manifest = {"created_utc": datetime.now(timezone.utc).isoformat(),
                        "source_db": str(source), "name": name,
                        "database_sha256": sha256(copy.read_bytes()).hexdigest(),
                        "note": "Backup for research/merge, not a shared live worker database"}
            archive.writestr("snapshot-manifest.json", json.dumps(manifest, indent=2))
    return target


def doctor(db_path: str) -> dict:
    """Run fast, offline preflight checks before sharing or crawling a project."""
    config = load_config()
    db = connect(db_path)
    try:
        integrity = db.execute("PRAGMA quick_check").fetchone()[0]
        state = database_status(db)
    finally:
        db.close()
    dependencies = {module: importlib.util.find_spec(module) is not None
                    for module in ("scrapy", "tldextract", "bs4", "regex", "yaml", "pytest")}
    return {"sqlite_integrity": integrity, "database": str(db_path),
            "state": {k: state[k] for k in ("candidate_domains", "pending", "checked", "accepted_greek")},
            "requirements_available": dependencies,
            "lockfile_exists": (PROJECT_ROOT / "uv.lock").exists(),
            "config_mode": config["project"]["default_mode"]}


def prepare_submission(db_path: str, folder: str | Path = "submission") -> dict:
    """Freeze only validated submission evidence into a Git-trackable directory.

    This is deliberately separate from `output/`: daily experiments are local,
    while a final accepted-domain list and random-sample evidence can be committed.
    """
    from shutil import copyfile
    from greekcrawler.results import export_results

    summary = export_results(db_path)
    sample_dir = PROJECT_ROOT / "output" / "sample"
    sampling = sample_dir / "sampling.json"
    score = sample_dir / "score.json"
    if not sampling.is_file() or not score.is_file():
        raise ValueError("Run hellas sample, audit, and score before preparing a submission")
    info = json.loads(sampling.read_text(encoding="utf-8"))
    final = json.loads(score.read_text(encoding="utf-8"))
    accepted_file = PROJECT_ROOT / "output" / "exports" / "accepted_domains.txt"
    accepted_hash = sha256(accepted_file.read_bytes()).hexdigest()
    if (info.get("N") != summary["accepted_domains_N"]
            or final.get("N") != summary["accepted_domains_N"]
            or final.get("audit_mode") != "live"
            or info.get("accepted_domains_sha256") != accepted_hash):
        raise ValueError("Sample/score is stale or not live: re-run sample, audit and score")
    artifacts = ("sample.jsonl", "sample_domains.txt", "sampling.json",
                 "audit.jsonl", "score.json", "sample_results.csv")
    for name in artifacts:
        if not (sample_dir / name).is_file():
            raise FileNotFoundError(f"Expected live audit evidence: {sample_dir / name}")
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    copyfile(accepted_file, out / "accepted_domains.txt")
    for name in artifacts:
        copyfile(sample_dir / name, out / name)
    return {"accepted_domains": summary["accepted_domains_N"],
            "sampled": info["n"], "output": str(out)}
