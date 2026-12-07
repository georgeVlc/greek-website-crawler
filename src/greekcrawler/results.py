"""Export accepted domains, sample reproducibly, and compute the official score."""
from __future__ import annotations

import csv
import json
import random
from hashlib import sha256
from collections import Counter
from pathlib import Path

from greekcrawler.greek import greek_stats
from greekcrawler.storage import connect, get_homepage_text, source_report


def accepted_rows(db):
    """Never include blank, unreachable or non-Greek homepage records in N."""
    return list(db.execute("""SELECT * FROM domains WHERE decision='greek'
       AND status_code=200 AND word_count>0 AND greek_share>=0.5 ORDER BY domain"""))


def export_results(db_path: str, folder="output/exports") -> dict:
    """Write submission domain list and full audit-friendly CSVs."""
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    db = connect(db_path)
    accepted = accepted_rows(db)
    (out / "accepted_domains.txt").write_text(
        "".join(r["domain"] + "\n" for r in accepted), encoding="utf-8")
    columns = ("domain", "homepage_url", "decision", "word_count", "greek_word_count",
               "greek_share", "status_code", "error", "discovered_from", "discovery_method",
               "run_id", "discovery_mode", "config_hash", "policy_version", "checked_at")
    with (out / "domains.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for row in db.execute("SELECT * FROM domains ORDER BY domain"):
            writer.writerow({key: row[key] for key in columns})
    with (out / "source_provenance.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(("domain","source_url","discovery_method","run_id","discovery_mode","discovered_at"))
        for row in db.execute("""SELECT domain,source_url,discovery_method,run_id,
                              discovery_mode,discovered_at FROM discoveries"""):
            writer.writerow(row)
    # keep source-yield statistics and the persistent frontier inspectable as CSV files.
    with (out / "source_yield.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle,
                                fieldnames=("source", "candidates", "checked", "accepted", "yield", "skipped", "cooldown"))
        writer.writeheader()
        writer.writerows(source_report(db, limit=None))
    with (out / "frontier_pending.csv").open("w", encoding="utf-8", newline="") as handle:
        columns = ("domain", "candidate_url", "source_domain", "source_url",
                   "discovery_method", "priority", "balanced_ok", "first_seen")
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for row in db.execute("SELECT * FROM frontier WHERE status='pending' ORDER BY priority DESC"):
            writer.writerow({key: row[key] for key in columns})
    # policy exports make skipped/cooling domains visible without submitting them as Greek.
    frontier_columns = ("domain", "source_domain", "balanced_ok", "priority", "status",
                        "skip_reason", "cooldown_until", "failure_count", "first_seen")
    with (out / "frontier_policy.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=frontier_columns)
        writer.writeheader()
        for row in db.execute("""SELECT * FROM frontier
                                 WHERE status IN ('skipped','cooldown') ORDER BY status,domain"""):
            writer.writerow({key: row[key] for key in frontier_columns})
    event_columns = ("domain", "event_type", "reason", "run_id", "source_domain", "applied_at")
    with (out / "policy_events.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=event_columns)
        writer.writeheader()
        for row in db.execute("SELECT * FROM policy_events ORDER BY id"):
            writer.writerow({key: row[key] for key in event_columns})
    # only actual first 'greek' observations count as new acceptances in a run.
    with (out / "run_acceptances.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(("domain", "first_accepted_run", "first_accepted_at"))
        for row in db.execute("""SELECT domain,run_id,fetched_at FROM observations
            WHERE id IN (SELECT MIN(id) FROM observations WHERE kind='homepage'
              AND decision='greek' GROUP BY domain) ORDER BY fetched_at,domain"""):
            writer.writerow(row)
    with (out / "run_checks.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(("domain", "run_id", "decision", "fetched_at"))
        for row in db.execute("""SELECT domain,run_id,decision,fetched_at
                               FROM observations WHERE kind='homepage' ORDER BY id"""):
            writer.writerow(row)
    summary = {"discovered_domains": db.execute("SELECT COUNT(*) FROM domains").fetchone()[0],
               "accepted_domains_N": len(accepted),
               "decisions": dict(Counter(r[0] for r in db.execute("SELECT decision FROM domains"))),
               "homepage_snapshots": db.execute("SELECT COUNT(*) FROM domains WHERE homepage_text IS NOT NULL").fetchone()[0],
               "pending_candidates": db.execute("SELECT COUNT(*) FROM frontier WHERE status='pending'").fetchone()[0],
               "skipped_candidates": db.execute("SELECT COUNT(*) FROM frontier WHERE status='skipped'").fetchone()[0],
               "cooldown_candidates": db.execute("SELECT COUNT(*) FROM frontier WHERE status='cooldown'").fetchone()[0]}
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    db.close()
    return summary


def draw_sample(db_path: str, folder: str, seed: int, size: int) -> dict:
    """Draw an uncherry-picked random sample from the full accepted-domain list."""
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    db = connect(db_path)
    rows = accepted_rows(db)
    total = len(rows)
    n = min(size, total)
    if n < min(200, total):
        raise ValueError("The sample must have at least 200 domains, or include all if N < 200")
    sample = random.Random(seed).sample(rows, n)
    with (out / "sample.jsonl").open("w", encoding="utf-8") as handle:
        for row in sample:
            text = get_homepage_text(row)
            handle.write(json.dumps({
                "domain": row["domain"], "original_url": row["homepage_url"],
                "original_text": text, "original_greek_share": row["greek_share"],
                "original_word_count": row["word_count"], "original_checked_at": row["checked_at"],
                "discovered_from": row["discovered_from"], "discovery_mode": row["discovery_mode"]
            }, ensure_ascii=False) + "\n")
    (out / "sample_domains.txt").write_text(
        "".join(r["domain"] + "\n" for r in sample), encoding="utf-8")
    # Also fingerprint the full accepted set: a changed membership invalidates
    # the sample even if the total count N happens to remain unchanged.
    accepted_list = "".join(r["domain"] + "\n" for r in rows)
    info = {"N": total, "n": n, "seed": seed, "rule": "50% Greek words on homepage",
            "source_db": str(db_path), "sample_size_requested": size,
            "accepted_domains_sha256": sha256(accepted_list.encode("utf-8")).hexdigest()}
    (out / "sampling.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    db.close()
    return info


def score_sample(folder: str, audit_path: str | None = None, offline=False) -> dict:
    """Recompute n/k/P/Score; fail if the required live-check file is absent."""
    out = Path(folder)
    info = json.loads((out / "sampling.json").read_text(encoding="utf-8"))
    # Iterate physical LF-delimited records: str.splitlines() also splits on
    # Unicode U+0085/U+2028/U+2029, which may occur inside homepage JSON text.
    with (out / "sample.jsonl").open(encoding="utf-8") as handle:
        sample = [json.loads(line) for line in handle if line.strip()]
    if not offline and not audit_path:
        raise ValueError("Supply --audit output/sample/audit.jsonl, or --offline for a non-final demo")
    live = {}
    if audit_path:
        with Path(audit_path).open(encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    row = json.loads(line)
                    live[row["domain"]] = row
    records = []
    for row in sample:
        original = greek_stats(row["original_text"])
        if offline:
            passed = original["decision"] == "greek"
            check = original
            status = "archived_only"
        else:
            fresh = live.get(row["domain"], {})
            check = greek_stats(fresh.get("text", ""))
            passed = bool(fresh.get("live_ok") and fresh.get("live_status") == 200 and
                          fresh.get("decision") == "greek" and check["decision"] == "greek")
            status = fresh.get("reason", "missing_audit_result")
        records.append({"domain": row["domain"], "passed": passed,
                        "original_share": original["greek_share"],
                        "checked_share": check["greek_share"],
                        "checked_word_count": check["word_count"], "reason": status})
    N, n = info["N"], len(records)
    k = sum(r["passed"] for r in records)
    r = k / n if n else 0
    P = N * r
    score = (0.75 * N + 0.25 * P) * r
    output = {"N": N, "n": n, "k": k, "k_over_n": r, "P": P,
              "Score": score, "seed": info["seed"], "audit_mode": "offline" if offline else "live",
              "formula": "(0.75*N + 0.25*P) * (k/n)"}
    with (out / "sample_results.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(records[0]) if records else ["domain","passed"])
        writer.writeheader()
        writer.writerows(records)
    (out / "score.json").write_text(json.dumps(output, indent=2), encoding="utf-8")
    return output
