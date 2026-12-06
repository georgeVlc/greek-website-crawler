#!/usr/bin/env python3
"""Safely prune completed campaign rounds and their worker workspaces.

Uses the exact workspace naming and snapshot layout of overnight_campaign.py
and greekcrawler.config.workspace_for_db. No database outside confirmed merged
historical rounds is deleted. Dry-run by default.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
CAMPAIGN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,36}\Z")
ROUND_RE = re.compile(r"round-(\d{4,})\Z")


def workspace_for(db: Path) -> Path:
    db = db.resolve()
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", db.stem)[:40] or "worker"
    digest = hashlib.sha256(str(db).encode()).hexdigest()[:8]
    return ROOT / "output" / "workers" / f"{safe}-{digest}"


def size_and_files(path: Path) -> tuple[int, int]:
    if path.is_file() and not path.is_symlink():
        return path.stat().st_size, 1
    if not path.is_dir() or path.is_symlink():
        return 0, 0
    size = 0
    files = 0
    for p in path.rglob("*"):
        if p.is_file() and not p.is_symlink():
            try:
                size += p.stat().st_size
                files += 1
            except FileNotFoundError:
                continue
    return size, files


def main():
    ap = argparse.ArgumentParser(description="Prune old merged rounds (dry-run by default)")
    ap.add_argument("--campaign", required=True)
    ap.add_argument("--keep-last", type=int, default=2, help="Keep this many most recent rounds (default: 2)")
    ap.add_argument("--min-accepted", type=int, default=15591, help="Refuse cleanup if coordinator has fewer accepted domains")
    ap.add_argument("--apply", action="store_true", help="Actually delete after verifying safeguards")
    args = ap.parse_args()
    if not CAMPAIGN_RE.fullmatch(args.campaign) or args.keep_last < 1:
        ap.error("Invalid campaign name or keep-last; keep-last must be >=1")

    campaign_dir = ROOT / "output" / "campaigns" / args.campaign
    coordinator = ROOT / "output" / "crawl.sqlite3"
    lockfile = ROOT / "output" / "campaigns" / ".campaign.lock"
    if not campaign_dir.is_dir() or not coordinator.is_file():
        raise SystemExit("Campaign directory or coordinator database not found. Run from installed scripts/ directory.")
    lockfile.parent.mkdir(exist_ok=True, parents=True)
    with lockfile.open("a+") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("A campaign is currently running; refuse cleanup.")
        with sqlite3.connect(f"file:{coordinator}?mode=ro", uri=True, timeout=30) as c:
            check = c.execute("PRAGMA quick_check").fetchone()[0]
            if check != "ok":
                raise SystemExit(f"Coordinator SQLite quick_check is not OK: {check}")
            accepted = c.execute("""SELECT COUNT(*) FROM domains WHERE decision='greek'
                                  AND status_code=200 AND word_count>0 AND greek_share>=0.5""").fetchone()[0]
            if accepted < args.min_accepted:
                raise SystemExit(f"Coordinator has {accepted} accepted, below safety floor {args.min_accepted}")

        rounds = sorted((p for p in campaign_dir.iterdir() if p.is_dir() and ROUND_RE.fullmatch(p.name)), key=lambda p:p.name)
        if len(rounds) <= args.keep_last:
            print(f"Nothing to prune: only {len(rounds)} rounds, retaining {args.keep_last}.")
            return
        keep = {p.name for p in rounds[-args.keep_last:]}
        eligible = []
        planned = []
        total_bytes, total_files = 0, 0
        for rd in rounds:
            if rd.name in keep:
                continue
            mf = rd / "manifest.json"
            try:
                info = json.loads(mf.read_text())
            except (OSError, ValueError) as e:
                print(f"SKIP {rd.name}: unreadable manifest: {e}")
                continue
            if info.get("status") != "merged" or info.get("merged") is not True:
                print(f"SKIP {rd.name}: not confirmed merged")
                continue
            round_no = int(ROUND_RE.fullmatch(rd.name).group(1))
            if info.get("round") != round_no:
                print(f"SKIP {rd.name}: mismatched round number")
                continue
            worker_files = sorted(rd.glob("worker-*.sqlite3"))
            if not worker_files:
                print(f"SKIP {rd.name}: no worker databases; perhaps already cleaned")
                continue
            bas = ROOT / "output" / "backups" / f"{args.campaign}-r{round_no:04d}-baseline.zip"
            pieces = [rd, bas]
            pieces.extend(workspace_for(db) for db in worker_files)
            # Path safety: only campaign round, its baseline, and its own deterministic workspaces.
            if (rd.resolve().parent != campaign_dir.resolve()
                    or bas.resolve().parent != (ROOT / 'output' / 'backups').resolve()
                    or any(p.resolve().parent != (ROOT / 'output' / 'workers').resolve() for p in pieces[2:])):
                raise SystemExit(f"Unexpected deletion path for {rd.name}")
            for p in pieces:
                nbytes, nfiles = size_and_files(p)
                total_bytes += nbytes
                total_files += nfiles
                planned.append((rd.name, p, nbytes))
            eligible.append((rd, mf))

        print(f"Coordinator: {accepted:,} accepted; SQLite quick_check=ok")
        print(f"Retaining recent rounds: {', '.join(sorted(keep))}")
        print(f"Eligible completed rounds to prune: {len(eligible)}")
        print(f"Approximate space reclaimable: {total_bytes / (1024**3):.2f} GiB ({total_files:,} files)")
        for rd_name, p, nbytes in planned:
            if p.exists():
                print(f"  {rd_name}: {p.relative_to(ROOT)}  [{nbytes / (1024**2):,.1f} MiB]")
        if not args.apply:
            print("\nDRY RUN ONLY. Rerun with --apply if the paths look correct.")
            return
        if not eligible:
            print("Nothing eligible to remove.")
            return
        archive = campaign_dir / 'archived-manifests'
        archive.mkdir(exist_ok=True)
        for rd, mf in eligible:
            dst = archive / f"{rd.name}.json"
            if dst.exists() and dst.read_bytes() != mf.read_bytes():
                raise SystemExit(f"Conflicting archived manifest: {dst}")
            if not dst.exists():
                shutil.copy2(mf, dst)
        for _, p, _ in planned:
            if p.is_symlink():
                raise SystemExit(f"Refuse to delete symlink: {p}")
            if p.is_dir():
                shutil.rmtree(p)
            elif p.is_file():
                p.unlink()
        print(f"Removed artifacts from {len(eligible)} confirmed merged rounds; manifests saved under {archive}")
        print("Coordinator untouched. Now run 'uv run --locked hellas doctor' and 'df -h .'.")


if __name__ == '__main__':
    try:
        main()
    except (OSError, sqlite3.Error) as exc:
        sys.exit(f"ERROR: {exc}")
