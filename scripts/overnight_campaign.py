#!/usr/bin/env python3
"""Partitioned, alternating discovery/verification campaign for Hellas.

This orchestrates the EXISTING CLI, not a second crawler. Linux/macOS, Python 3.10+.
Run from the repository root with the usual uv environment installed.
"""

from __future__ import annotations

import argparse
import concurrent.futures
from hashlib import sha256
import csv
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PRINT_LOCK = threading.Lock()
PROCESS_LOCK = threading.Lock()
RUNNING: set[subprocess.Popen] = set()
STOP = threading.Event()


def note(message: str) -> None:
    with PRINT_LOCK:
        print(f"[{datetime.now(timezone.utc).isoformat(timespec='seconds')}] {message}", flush=True)


def on_signal(sig, _frame) -> None:
    if STOP.is_set():
        note("Stop already requested. Let workers flush SQLite; avoid force-killing them.")
        return
    STOP.set()
    note(f"Received signal {sig}; asking active workers to stop gracefully...")
    with PROCESS_LOCK:
        processes = list(RUNNING)
    for proc in processes:
        if proc.poll() is None:
            try:
                proc.send_signal(signal.SIGINT)  # Hellas forwards SIGINT to Scrapy
            except ProcessLookupError:
                pass


def status(db: Path) -> dict:
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30) as c:
        health = c.execute("PRAGMA quick_check").fetchone()[0]
        if health != 'ok':
            raise RuntimeError(f"SQLite quick_check failed for {db}: {health}")
        row = c.execute("SELECT COUNT(*) FROM frontier").fetchone()[0]
        pending = c.execute("SELECT COUNT(*) FROM frontier WHERE status='pending'").fetchone()[0]
        greek = c.execute("""SELECT COUNT(*) FROM domains WHERE decision='greek'
                          AND status_code=200 AND word_count>0 AND greek_share>=0.5""").fetchone()[0]
        return {'candidates': row, 'pending': pending, 'accepted': greek}


def cli(*args: str, log_path: Path | None = None) -> str:
    cmd = ['uv', 'run', '--locked', 'hellas', *map(str, args)]
    note('RUN: ' + ' '.join(cmd))
    proc = subprocess.run(cmd, cwd=ROOT, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, check=False)
    output = proc.stdout or ''
    if log_path:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(' '.join(cmd) + '\n' + output, encoding='utf-8')
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed (exit {proc.returncode}): {' '.join(cmd)}\n{output[-3500:]}")
    if output.strip():
        note(output.strip()[-900:])
    return output


def extract_database(archive: Path, destination: Path) -> None:
    if destination.exists():
        raise FileExistsError(f"Refusing to overwrite an existing worker DB: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix('.tmp')
    try:
        with zipfile.ZipFile(archive) as z, z.open('output/crawl.sqlite3') as src, temporary.open('wb') as dst:
            shutil.copyfileobj(src, dst)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    status(destination)  # integrity check before allowing a worker to use it


def run_job(cmd: list[str], output_log: Path, worker: int) -> bool:
    if STOP.is_set():
        return False
    output_log.parent.mkdir(parents=True, exist_ok=True)
    note(f"START worker {worker}: {cmd[-1]}")
    # The uv/Hellas parent is stopped with SIGINT; Hellas gracefully stops its Scrapy child.
    with output_log.open('w', encoding='utf-8') as f:
        f.write('COMMAND: ' + ' '.join(cmd) + '\n')
        f.flush()
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, errors='replace', bufsize=1,
                                start_new_session=(os.name == 'posix'))
        with PROCESS_LOCK:
            RUNNING.add(proc)
        if STOP.is_set() and proc.poll() is None:
            proc.send_signal(signal.SIGINT)
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                f.write(line)
                if any(marker in line for marker in ('[MEASURE]', '[FINISH]', 'Finished job', 'Stopped job', 'Crawl failed')):
                    note(f"w{worker}: {line.rstrip()}")
            rc = proc.wait()
        finally:
            with PROCESS_LOCK:
                RUNNING.discard(proc)
    if rc != 0 and not STOP.is_set():
        raise RuntimeError(f"Worker {worker} exit {rc}; inspect {output_log}")
    note(f"DONE worker {worker}: exit={rc}, log={output_log}")
    return rc == 0


def write_json(path: Path, payload: dict) -> None:
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(payload, indent=2) + '\n', encoding='utf-8')
    os.replace(temp, path)


def run_worker(i: int, n: int, rd: Path, args, round_num: int, label: str) -> bool:
    db = rd / f'worker-{i}.sqlite3'
    actions = []
    for jobnum in range(1, args.discovery_jobs + 1):
        mode = args.mode
        if args.broad_every and round_num % args.broad_every == 0 and jobnum == args.discovery_jobs:
            mode = 'broad'
        name = f'{label}-r{round_num:04d}-w{i}-d{jobnum:02d}-{mode}'
        cmd = ['uv', 'run', '--locked', 'hellas', 'crawl', '--mode', mode,
               '--worker', f'{i}/{n}', '--db', str(db), '--job', name]
        if args.seeds:
            cmd += ['--seeds', args.seeds]
        if args.exclude_known_db:
            cmd += ['--exclude-known-db', str(Path(args.exclude_known_db).resolve())]
        actions.append((name, cmd))
    for jobnum in range(1, args.verify_jobs + 1):
        name = f'{label}-r{round_num:04d}-w{i}-v{jobnum:02d}'
        cmd = ['uv', 'run', '--locked', 'hellas', 'crawl', '--mode', 'balanced',
               '--verify-only', '--verify-pool', 'all', '--max-domains', str(args.verify_budget),
               '--worker', f'{i}/{n}', '--db', str(db), '--job', name]
        if args.exclude_known_db:
            cmd += ['--exclude-known-db', str(Path(args.exclude_known_db).resolve())]
        actions.append((name, cmd))
    for j, (name, cmd) in enumerate(actions):
        if STOP.is_set():
            break
        if not run_job(cmd, rd / 'logs' / f'{name}.log', i):
            break
        if j != len(actions) - 1 and not STOP.is_set():
            STOP.wait(args.between_jobs)
    return True


def merge_round(rd: Path, workers: int, round_num: int, label: str, coordinator: Path):
    # All worker child processes have exited before this is called.
    backups = []
    for i in range(workers):
        source_db = rd / f'worker-{i}.sqlite3'
        status(source_db)
        name = f'{label}-r{round_num:04d}-w{i}-merge'
        result = cli('snapshot', '--db', str(source_db), '--name', name,
                     log_path=rd / 'logs' / f'snapshot-w{i}.log')
        match = re.search(r'Snapshot saved:\s*(.+?\.zip)\s*$', result, re.M)
        if not match:
            raise RuntimeError(f"Could not find worker snapshot filename in output: {result!r}")
        snapshot = Path(match.group(1).strip())
        if not snapshot.is_absolute():
            snapshot = ROOT / snapshot
        target = rd / 'merge' / f'worker-{i}.sqlite3'
        extract_database(snapshot, target)
        backups.append(target)
    # Merge uses transaction/deduplication implemented in the existing project.
    cli('merge', '--db', str(coordinator), *map(str, backups),
        log_path=rd / 'logs' / 'merge.log')
    cli('doctor', '--db', str(coordinator), log_path=rd / 'logs' / 'doctor.log')
    return status(coordinator)


def prune_completed_rounds(campaign_dir: Path, label: str, keep_last: int) -> None:
    """Delete only confirmed merged *older* rounds and their isolated worker state.

    This is called by the orchestrator after a successful coordinator merge and
    doctor check, while the campaign lock is still held. Retain the newest N.
    """
    if keep_last <= 0:
        return
    rounds = sorted(p for p in campaign_dir.glob("round-*") if p.is_dir()
                    and re.fullmatch(r"round-\d{4,}", p.name))
    if len(rounds) <= keep_last:
        return
    archive = campaign_dir / 'archived-manifests'
    for rd in rounds[:-keep_last]:
        manifest_path = rd / 'manifest.json'
        try:
            manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            note(f'PRUNE SKIP {rd.name}: unreadable manifest')
            continue
        round_num = int(rd.name.split('-')[1])
        if (manifest.get('status') != 'merged' or manifest.get('merged') is not True
                or manifest.get('round') != round_num):
            note(f'PRUNE SKIP {rd.name}: not confirmed merged')
            continue
        workers = sorted(rd.glob('worker-*.sqlite3'))
        if not workers:
            note(f'PRUNE SKIP {rd.name}: missing worker databases')
            continue
        workspaces = []
        for db in workers:
            resolved = db.resolve()
            safe = re.sub(r"[^A-Za-z0-9_-]", "_", resolved.stem)[:40] or 'worker'
            digest = sha256(str(resolved).encode('utf-8')).hexdigest()[:8]
            workspaces.append(ROOT / 'output' / 'workers' / f'{safe}-{digest}')
        # Snapshot storage depends on --db: nondefault coordinators put backups
        # under output/workers/<coordinator-workspace>/backups, not output/backups.
        baseline = Path(manifest.get('baseline') or
                        ROOT / 'output' / 'backups' / f'{label}-r{round_num:04d}-baseline.zip')
        if not baseline.is_absolute():
            baseline = ROOT / baseline
        expected_name = f'{label}-r{round_num:04d}-baseline.zip'
        if (baseline.name != expected_name or
                not baseline.resolve().is_relative_to((ROOT / 'output').resolve())):
            raise RuntimeError(f'Unsafe baseline cleanup path: {baseline}')
        # Preserve the small research provenance before removing large round state.
        archive.mkdir(parents=True, exist_ok=True)
        preserved = archive / f'{rd.name}.json'
        if not preserved.exists():
            shutil.copy2(manifest_path, preserved)
        elif preserved.read_bytes() != manifest_path.read_bytes():
            raise RuntimeError(f'Archived manifest conflicts with {manifest_path}')
        for ws in workspaces:
            if ws.is_symlink():
                raise RuntimeError(f'Unsafe symlink cleanup target: {ws}')
            if ws.is_dir():
                shutil.rmtree(ws)
        if baseline.is_symlink():
            raise RuntimeError(f'Unsafe baseline symlink: {baseline}')
        baseline.unlink(missing_ok=True)
        shutil.rmtree(rd)
        note(f'PRUNE {rd.name}: removed merged worker DBs, merge copies, logs, JOBDIRs and snapshots')


def parse_args():
    p = argparse.ArgumentParser(description='Hellas partitioned discovery/verification campaign')
    p.add_argument('--workers', type=int, default=3)
    p.add_argument('--discovery-jobs', type=int, default=3)
    p.add_argument('--verify-jobs', type=int, default=1)
    p.add_argument('--verify-budget', type=int, default=450)
    p.add_argument('--mode', choices=['balanced', 'targeted', 'broad'], default='targeted')
    p.add_argument('--broad-every', type=int, default=0, help='Make final discovery job broad every N rounds; 0=never')
    p.add_argument('--rounds', type=int, default=0, help='0=repeat indefinitely until Ctrl+C')
    p.add_argument('--seeds', default='', help='Optional SMALL directory-hub seed file; not the OSM bulk candidate file')
    p.add_argument('--coordinator', default='output/crawl.sqlite3')
    p.add_argument('--exclude-known-db', default='',
                   help='Frozen reference SQLite database of already-known domains')
    p.add_argument('--campaign', default='night-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
    p.add_argument('--between-jobs', type=float, default=3)
    p.add_argument('--between-rounds', type=float, default=20)
    p.add_argument('--idle-seconds', type=float, default=600, help='Pause if a round added no candidates or accepted sites and pending=0')
    p.add_argument('--min-free-gb', type=float, default=3, help='Stop before a new round if disk free space falls below this threshold')
    p.add_argument('--retain-merged-rounds', type=int, default=2, help='Automatically delete old merged round state; keep newest N (0=off)')
    p.add_argument('--dry-run', action='store_true', help='Print planned commands; make no files or HTTP requests')
    return p.parse_args()


def main():
    args = parse_args()
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,36}', args.campaign):
        raise SystemExit('--campaign must be 1..37 safe filename characters')
    if args.workers < 1 or args.workers > 32 or args.discovery_jobs < 0 or args.verify_jobs < 1:
        raise SystemExit('Specify 1..32 workers, at least one discovery job and one verification job')
    if not 1 <= args.verify_budget <= 450 or args.broad_every < 0 or args.rounds < 0:
        raise SystemExit('--verify-budget must be 1..450; --rounds and --broad-every cannot be negative')
    for v in (args.between_jobs, args.between_rounds, args.idle_seconds, args.min_free_gb, args.retain_merged_rounds):
        if v < 0:
            raise SystemExit('Delay arguments must be nonnegative')
    os.chdir(ROOT)
    coordinator = (ROOT / args.coordinator).resolve()
    if not coordinator.is_file():
        raise SystemExit(f'Coordinator DB not found: {coordinator}')
    if args.seeds and not (ROOT / args.seeds).is_file():
        raise SystemExit(f'--seeds file not found: {args.seeds}')
    if args.exclude_known_db:
        excluded = (ROOT / args.exclude_known_db).resolve()
        if not excluded.is_file() or excluded == coordinator:
            raise SystemExit('--exclude-known-db must be an existing, separate frozen database')
        with sqlite3.connect(excluded.as_uri() + '?mode=ro', uri=True) as reference:
            known = reference.execute('SELECT COUNT(*) FROM domains').fetchone()[0]
            if known == 0:
                raise SystemExit('--exclude-known-db reference is empty')
        args.exclude_known_db = str(excluded)
        note(f'Excluding domains in {excluded} ({known:,} reference records)')
    initial = status(coordinator)
    campaign_dir = ROOT / 'output' / 'campaigns' / args.campaign
    note(f'Coordinator={coordinator} initial={initial}')
    note(f'Plan: {args.workers} parallel workers, {args.discovery_jobs} discovery + {args.verify_jobs} verification jobs/worker/round')
    if args.dry_run:
        rd = campaign_dir / 'round-0001'
        for i in range(args.workers):
            for j in range(1, args.discovery_jobs + 1):
                mode = 'broad' if args.broad_every == 1 and j == args.discovery_jobs else args.mode
                note(f'PLAN w{i} d{j}: uv run --locked hellas crawl --mode {mode} --worker {i}/{args.workers} --db {rd}/worker-{i}.sqlite3 --job {args.campaign}-r0001-w{i}-d{j:02d}-{mode}')
            note(f'PLAN w{i} verify: uv run --locked hellas crawl --mode balanced --verify-only --verify-pool all --max-domains {args.verify_budget} --worker {i}/{args.workers} --db {rd}/worker-{i}.sqlite3')
        note('Then snapshot stopped worker DBs, merge to coordinator, take fresh baseline and repeat')
        return
    agent = os.environ.get('HELLAS_USER_AGENT', '')
    if not agent or '@' not in agent or 'REPLACE_WITH_YOUR_EMAIL' in agent:
        raise SystemExit('Set HELLAS_USER_AGENT to a contact-bearing user agent before network crawling.')
    lock_path = ROOT / 'output' / 'campaigns' / '.campaign.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('w') as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit('A campaign is already running (.campaign.lock); stop it first.')
        if campaign_dir.exists():
            raise SystemExit(f'Campaign directory already exists: {campaign_dir}; use a fresh --campaign label')
        campaign_dir.mkdir(parents=True)
        signal.signal(signal.SIGINT, on_signal)
        signal.signal(signal.SIGTERM, on_signal)
        run_no = 0
        summary = campaign_dir / 'rounds.csv'
        with summary.open('w', newline='', encoding='utf-8') as f:
            csv.writer(f).writerow(['round', 'before_candidates', 'after_candidates', 'before_accepted', 'after_accepted', 'after_pending'])
        try:
            while not STOP.is_set() and (args.rounds == 0 or run_no < args.rounds):
                free_gb = shutil.disk_usage(ROOT).free / (1024 ** 3)
                if free_gb < args.min_free_gb:
                    raise RuntimeError(f'Low disk space ({free_gb:.1f} GiB free): refusing another round, minimum {args.min_free_gb:.1f} GiB')
                run_no += 1
                rd = campaign_dir / f'round-{run_no:04d}'
                rd.mkdir()
                before = status(coordinator)
                manifest = {'round': run_no, 'status': 'starting', 'before': before, 'merged': False}
                write_json(rd / 'manifest.json', manifest)
                snap_name = f'{args.campaign}-r{run_no:04d}-baseline'
                # Freeze coordinator; workers are created from *identical* SQLite snapshot.
                result = cli('snapshot', '--db', str(coordinator), '--name', snap_name,
                             log_path=rd / 'logs' / 'baseline.log')
                match = re.search(r'Snapshot saved:\s*(.+?\.zip)\s*$', result, re.M)
                if not match:
                    raise RuntimeError(f'Could not locate baseline snapshot in command output: {result!r}')
                zipfile_output = Path(match.group(1).strip())
                if not zipfile_output.is_absolute():
                    zipfile_output = ROOT / zipfile_output
                zipfile_output = zipfile_output.resolve()
                if not zipfile_output.is_file():
                    raise RuntimeError(f'Baseline snapshot missing: {zipfile_output}')
                for i in range(args.workers):
                    extract_database(zipfile_output, rd / f'worker-{i}.sqlite3')
                manifest.update(status='running', baseline=str(zipfile_output))
                write_json(rd / 'manifest.json', manifest)
                note(f'ROUND {run_no} START: {before}, worker data in {rd}')
                errors = []
                with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as executor:
                    future_map = {
                        executor.submit(run_worker, i, args.workers, rd, args, run_no, args.campaign): i
                        for i in range(args.workers)
                    }
                    for future in concurrent.futures.as_completed(future_map):
                        try:
                            future.result()
                        except Exception as e:
                            errors.append((future_map[future], str(e)))
                            # Gracefully stop other workers after unexpected error.
                            on_signal(signal.SIGTERM, None)
                if errors:
                    manifest.update(status='failed_before_merge', errors=errors)
                    write_json(rd / 'manifest.json', manifest)
                    raise RuntimeError(f'Worker failure(s) {errors}; NO automatic merge. Stopped worker DBs retained in {rd}')
                manifest['status'] = 'merging'
                write_json(rd / 'manifest.json', manifest)
                after = merge_round(rd, args.workers, run_no, args.campaign, coordinator)
                manifest.update(status='merged', merged=True, after=after)
                write_json(rd / 'manifest.json', manifest)
                with summary.open('a', newline='', encoding='utf-8') as f:
                    csv.writer(f).writerow([run_no, before['candidates'], after['candidates'],
                                           before['accepted'], after['accepted'], after['pending']])
                note(f'ROUND {run_no} MERGED: new candidates={after["candidates"] - before["candidates"]}, new Greek={after["accepted"] - before["accepted"]}, pending={after["pending"]}')
                prune_completed_rounds(campaign_dir, args.campaign, args.retain_merged_rounds)
                if STOP.is_set():
                    break
                delay = args.between_rounds
                if (after['candidates'] == before['candidates'] and after['accepted'] == before['accepted']
                        and after['pending'] == 0):
                    delay = max(delay, args.idle_seconds)
                    note('No new domains and no pending sites; throttling idle discovery cycles.')
                STOP.wait(delay)
        finally:
            if run_no:
                note(f'Campaign stopped. Inspect {summary} and individual round manifests.')
            note('Coordinator was only merged after all workers stopped; check final doctor/export before submission.')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        note('ERROR: ' + str(exc))
        sys.exit(1)
