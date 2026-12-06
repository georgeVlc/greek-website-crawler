#!/usr/bin/env python3
"""Ingest bulk homepage candidate lists into Hellas's persistent SQLite frontier ONCE.

This never reclassifies already-seen domains and never fetches websites.
Run only when coordinator / workers are stopped. Back up the DB first.
"""
from __future__ import annotations
import argparse
from pathlib import Path
from greekcrawler.config import load_config
from greekcrawler.policy import skip_reason
from greekcrawler.storage import connect
from greekcrawler.urls import domain_of, normalize_url
from greekcrawler.storage import save_observation


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("files", nargs="+")
    ap.add_argument("--db", default="output/crawl.sqlite3")
    ap.add_argument("--source-url", required=True, help="Dataset landing page for provenance")
    ap.add_argument("--method", default="dataset")
    ap.add_argument("--run-id", default="dataset-import-20261206")
    ap.add_argument("--priority", type=int, default=110)
    ap.add_argument("--max-new", type=int, default=0, help="0 means no cap")
    ap.add_argument("--greek-tld-only", action="store_true")
    args = ap.parse_args()

    cfg = load_config()
    db = connect(args.db)
    existing = {row[0] for row in db.execute("SELECT domain FROM domains")}
    accepted = excluded = duplicate = invalid = total = 0
    policy = cfg.get("policy", {})
    try:
        for fname in args.files:
            with Path(fname).open("r", encoding="utf-8") as handle:
                for raw in handle:
                    raw = raw.strip()
                    if not raw or raw.startswith("#"):
                        continue
                    total += 1
                    domain = domain_of(raw)
                    if not domain:
                        invalid += 1
                        continue
                    if args.greek_tld_only and not domain.endswith((".gr", ".xn--qxam", ".cy")):
                        excluded += 1
                        continue
                    if skip_reason(domain, policy):
                        excluded += 1
                        continue
                    if domain in existing:
                        duplicate += 1
                        continue
                    save_observation(db, {
                        "kind": "candidate", "domain": domain,
                        "url": f"https://{domain}/", "parent_url": args.source_url,
                        "discovery_method": args.method, "run_id": args.run_id,
                        "discovery_mode": "bulk-dataset-import",
                        "priority": args.priority, "balanced_ok": True,
                    })
                    existing.add(domain)
                    accepted += 1
                    if accepted % 1000 == 0:
                        db.commit()
                        print(f"Imported {accepted:,} novel candidate domains...", flush=True)
                    if args.max_new > 0 and accepted >= args.max_new:
                        break
            if args.max_new > 0 and accepted >= args.max_new:
                break
        db.commit()
    finally:
        db.close()
    print({"input_lines":total, "new_candidates":accepted,
           "already_known":duplicate,"filtered":excluded,"invalid":invalid})

if __name__ == "__main__":
    main()
