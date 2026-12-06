"""Measure changes to the exact pending-homepage cohort at the start of each crawl."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re

from greekcrawler.policy import targeted_candidate
from greekcrawler.storage import connect, source_report, recovery_candidates
from greekcrawler.urls import shard_of


def _names(db, query: str) -> set[str]:
    """Return unique registrable domains from a one-column SQL query."""
    return {row[0] for row in db.execute(query)}


def _path(folder: Path, job: str, suffix: str) -> Path:
    """Keep measurement files inside the project, even for arbitrary job names."""
    safe = re.sub(r"[^a-zA-Z0-9_.-]", "_", job)
    return folder / f"{safe}{suffix}"


def start_measurement(db_path: str, job: str, mode: str, cfg: dict,
                      worker_index: int = 0, workers: int = 1,
                      folder: str | Path = "output/analysis/runs",
                      verify_only: bool = False, verify_pool: str = "balanced",
                      recover: str = "") -> Path:
    """Freeze this worker's eligible pending cohort before scheduling any requests."""
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    path = _path(out, job, ".baseline.json")
    if path.exists():
        # resuming a Scrapy job must not reset its before-run comparison.
        return path
    db = connect(db_path)
    sources = {r["source"]: r for r in source_report(db, limit=None)}
    pending = []
    # Normal crawls also schedule expired cooldowns; verification-only
    # intentionally excludes them. Match the spider's actual eligible queue.
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows = (recovery_candidates(db, recover) if recover else db.execute("""
          SELECT * FROM frontier WHERE status='pending'
             OR (? = 0 AND status='cooldown' AND cooldown_until <= ?)""",
          (int(verify_only), now)))
    for row in rows:
        if shard_of(row["domain"], workers) != worker_index:
            continue
        if mode == "focused":
            continue
        if recover:
            pass  # do not limit legacy failures to balanced-hinted domains
        elif verify_only:
            if verify_pool == "balanced" and not row["balanced_ok"]:
                continue
            if verify_pool == "broad-only" and row["balanced_ok"]:
                continue
        elif mode == "balanced" and not row["balanced_ok"]:
            continue
        elif mode == "targeted" and not targeted_candidate(dict(row), sources, cfg.get("targeted", {})):
            continue
        pending.append(row["domain"])
    baseline = {
        "job": job, "mode": mode, "worker": f"{worker_index}/{workers}",
        "verification_only": bool(verify_only),
        "verify_pool": verify_pool if verify_only else None,
        "recover": recover or None,
        "created_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "eligible_pending_domains": sorted(set(pending)),
        "accepted_domains_before": sorted(_names(db, """
            SELECT domain FROM domains WHERE decision='greek' AND status_code=200
                AND word_count>0 AND greek_share>=0.5""")),
        "checked_before": db.execute(
            "SELECT COUNT(*) FROM domains WHERE checked_at IS NOT NULL").fetchone()[0],
        "candidate_domains_before": db.execute("SELECT COUNT(*) FROM frontier").fetchone()[0],
        "pending_before": db.execute("SELECT COUNT(*) FROM frontier WHERE status='pending'").fetchone()[0],
    }
    db.close()
    path.write_text(json.dumps(baseline, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def finish_measurement(db_path: str, baseline_path: str | Path,
                       folder: str | Path = "output/analysis/runs") -> dict:
    """Count verified outcomes for the original cohort, plus net accepted-domain growth."""
    baseline = json.loads(Path(baseline_path).read_text(encoding="utf-8"))
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    db = connect(db_path)
    initial = set(baseline["eligible_pending_domains"])
    visited = {r[0] for r in db.execute(
        "SELECT DISTINCT domain FROM observations WHERE kind='homepage' AND run_id=?",
        (baseline["job"],))}
    # current outcomes tell us whether the original cohort ultimately qualified.
    checked_from_cohort = visited & initial
    cohort_greek = {d for d in checked_from_cohort if db.execute(
        "SELECT 1 FROM domains WHERE domain=? AND decision='greek' "
        "AND status_code=200 AND word_count>0 AND greek_share>=0.5", (d,)).fetchone()}
    accepted_after = _names(db, """
        SELECT domain FROM domains WHERE decision='greek' AND status_code=200
            AND word_count>0 AND greek_share>=0.5""")
    initial_accepted = set(baseline["accepted_domains_before"])
    observed_new = accepted_after - initial_accepted
    counts = {}
    for row in db.execute("SELECT status, COUNT(*) FROM frontier GROUP BY status"):
        counts[row[0]] = row[1]
    new_candidates = db.execute("SELECT COUNT(DISTINCT domain) FROM discoveries WHERE run_id=?",
                                (baseline["job"],)).fetchone()[0]
    checks_run = visited
    # Distinguish attempted homepages from actual Greek-language decisions.
    # Cooldown/blocked/down observations do not contain classified homepage text.
    classified = {r[0] for r in db.execute("""SELECT DISTINCT domain FROM observations
          WHERE kind='homepage' AND run_id=? AND decision IN ('greek','not_greek','blank')""",
          (baseline["job"],))}
    cooling = {r[0] for r in db.execute("""SELECT DISTINCT domain FROM observations
          WHERE kind='homepage' AND run_id=? AND decision='cooldown'""",
          (baseline["job"],))}
    result = {
        "job": baseline["job"], "mode": baseline["mode"],
        "finished_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "initial_eligible_pending": len(initial),
        "initial_pending_checked_this_run": len(checked_from_cohort),
        "initial_pending_accepted_greek": len(cohort_greek),
        "initial_pending_not_checked": len(initial - checked_from_cohort),
        "homepage_domains_checked_this_run": len(checks_run),  # legacy: any outcome
        "homepage_domains_classified_this_run": len(classified),
        "homepage_domains_cooldown_this_run": len(cooling),
        "new_accepted_greek_net": len(observed_new),
        "total_accepted_before": len(initial_accepted),
        "total_accepted_after": len(accepted_after),
        "domains_with_discovery_events_this_run": new_candidates,
        "verification_only": bool(baseline.get("verification_only", False)),
        "verify_pool": baseline.get("verify_pool"),
        "recover": baseline.get("recover"),
        "candidate_domains_before": baseline["candidate_domains_before"],
        "candidate_domains_after": db.execute("SELECT COUNT(*) FROM frontier").fetchone()[0],
        "pending_before": baseline.get("pending_before"),
        "pending_after": counts.get("pending", 0),
        "frontier_status_after": counts,
    }
    db.close()
    path = _path(out, baseline["job"], ".json")
    path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    md = [f"# Crawl comparison — {baseline['job']}", "",
          f"Mode: **{baseline['mode']}**" +
          (f" · Verification-only pool: **{baseline['verify_pool']}**" if baseline.get('verification_only') else
           f" · Recovery pool: **{baseline['recover']}**" if baseline.get('recover') else "") +
          f" · Worker: **{baseline['worker']}**", "",
          "| Metric | Value |", "|---|---:|",
          f"| Eligible starting cohort (recovery if selected) | {result['initial_eligible_pending']:,} |",
          f"| Of these, with recorded homepage outcomes | {result['initial_pending_checked_this_run']:,} |",
          f"| Of these, currently accepted Greek | {result['initial_pending_accepted_greek']:,} |",
          f"| Initial eligible domains without an outcome | {result['initial_pending_not_checked']:,} |",
          f"| All homepages with an outcome this run | {result['homepage_domains_checked_this_run']:,} |",
          f"| Homepages actually language-classified | {result['homepage_domains_classified_this_run']:,} |",
          f"| Homepages temporarily put in cooldown | {result['homepage_domains_cooldown_this_run']:,} |",
          f"| Net new accepted Greek domains | {result['new_accepted_greek_net']:,} |",
          f"| Accepted domains before | {result['total_accepted_before']:,} |",
          f"| Accepted domains after | {result['total_accepted_after']:,} |",
          f"| Candidate domains before / after | {result['candidate_domains_before']:,} / {result['candidate_domains_after']:,} |",
          f"| Pending before / after | {result['pending_before']:,} / {result['pending_after']:,} |"
          if result['pending_before'] is not None else "",
          f"| New discovery events this run | {result['domains_with_discovery_events_this_run']:,} |",
          "", "*Outcome counts include temporary failures; only the classified count "
          "represents homepages evaluated for language. Net new Greek counts use the pre-run snapshot.*", ""]
    _path(out, baseline["job"], ".md").write_text("\n".join(md), encoding="utf-8")
    return result
