#!/usr/bin/env python3
"""Read-only inspection of a stopped worker/coordinator SQLite database.

Usage: uv run --locked python scripts/recovery_inspect.py --db output/crawl.sqlite3
       uv run --locked python scripts/recovery_inspect.py --db output/worker-1.sqlite3 \
           --worker 1/3 --job-prefix rr26-
"""

import argparse
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import sys

# Use the repository code for the exact same partition calculation.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from greekcrawler.urls import shard_of


def count(db, sql, params=()):
    return db.execute(sql, params).fetchone()[0]


def inspect(db_path, worker=None, job_prefix=None):
    # sqlite read-only URI: cannot initialize/migrate or accidentally modify input.
    path = Path(db_path).resolve()
    if not path.is_file():
        raise SystemExit(f"Database not found: {path}")
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        integrity = db.execute("PRAGMA quick_check").fetchone()[0]
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        print(f"\nDatabase: {path}\nIntegrity: {integrity}")
        print("\nFrontier:")
        for row in db.execute("SELECT status, COUNT(*) AS n FROM frontier GROUP BY status ORDER BY status"):
            print(f"  {row['status']:<12} {row['n']:,}")
        print("\nLatest homepage decisions:")
        for row in db.execute("SELECT COALESCE(decision,'[unknown]') AS decision, COUNT(*) AS n "
                              "FROM domains GROUP BY decision ORDER BY n DESC"):
            print(f"  {row['decision']:<12} {row['n']:,}")
        queries = {
            "Accepted Greek": "SELECT COUNT(*) FROM domains WHERE decision='greek' AND status_code=200 AND word_count>0 AND greek_share>=0.5",
            "Down with redirect HTTP status": "SELECT COUNT(*) FROM domains WHERE decision='down' AND status_code IN (301,302,303,307,308)",
            "Redirect failures not yet recovery-attempted": """SELECT COUNT(*) FROM domains d JOIN frontier f ON f.domain=d.domain
                WHERE f.status='done' AND d.decision='down' AND d.status_code IN (301,302,303,307,308)
                  AND NOT EXISTS (SELECT 1 FROM observations o WHERE o.domain=d.domain
                       AND o.kind='homepage' AND o.discovery_mode='recovery-redirects')""",
            "Due cooldowns": "SELECT COUNT(*) FROM frontier WHERE status='cooldown' AND (cooldown_until IS NULL OR cooldown_until <= ?)",
            "Future cooldowns": "SELECT COUNT(*) FROM frontier WHERE status='cooldown' AND cooldown_until > ?",
            "Frontier missing domain row": "SELECT COUNT(*) FROM frontier f LEFT JOIN domains d ON f.domain=d.domain WHERE d.domain IS NULL",
            "Domains missing frontier row": "SELECT COUNT(*) FROM domains d LEFT JOIN frontier f ON f.domain=d.domain WHERE f.domain IS NULL",
            "Done without terminal decision": """SELECT COUNT(*) FROM frontier f LEFT JOIN domains d ON d.domain=f.domain
                WHERE f.status='done' AND (d.checked_at IS NULL OR d.decision IS NULL
                OR d.decision IN ('cooldown','skipped','unverified'))""",
        }
        print("\nHealth and recovery:")
        for label, sql in queries.items():
            params = (now,) if label in ("Due cooldowns", "Future cooldowns") else ()
            print(f"  {label:<48} {count(db, sql, params):,}")
        print("\nRecovery observation decisions (historical, not final states):")
        for row in db.execute("""SELECT discovery_mode,COALESCE(decision,'[none]') AS decision,
                       COUNT(DISTINCT domain) AS n FROM observations
                       WHERE kind='homepage' AND discovery_mode LIKE 'recovery-%'
                       GROUP BY discovery_mode,decision ORDER BY discovery_mode,n DESC"""):
            print(f"  {row['discovery_mode']:<20} {row['decision']:<11} {row['n']:>6,}")
        if worker:
            index, total = map(int, worker.split('/'))
            if not (total >= 1 and 0 <= index < total):
                raise SystemExit("Invalid worker index/total")
            if not job_prefix:
                raise SystemExit("Supply --job-prefix to audit only this worker's new observations")
            rows = db.execute("""SELECT DISTINCT domain FROM observations
                                 WHERE kind='homepage' AND run_id LIKE ?""",
                              (job_prefix + '%',)).fetchall()
            wrong = [r['domain'] for r in rows if shard_of(r['domain'], total) != index]
            print(f"\nPartition {worker}: {len(rows):,} homepage outcomes for {job_prefix}*; "
                  f"wrong-owner={len(wrong):,}")
            if wrong:
                print("Examples:", ", ".join(wrong[:10]))
                raise SystemExit("WRONG-OWNER RECOVERY OBSERVATIONS FOUND")
        if integrity != "ok":
            raise SystemExit("SQLite integrity check failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--worker", help="Ownership of newly observed jobs, e.g. 0/3")
    parser.add_argument("--job-prefix", help="Prefix of only this worker's new job IDs")
    args = parser.parse_args()
    inspect(args.db, args.worker, args.job_prefix)
