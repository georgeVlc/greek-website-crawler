#!/usr/bin/env python3
"""Skip still-unchecked CC domains present in a frozen reference SQLite database.

Dry-run by default; --apply requires --backup and works only on the CC coordinator.
Never updates the reference DB or any already-checked CC homepage decisions.
"""

from __future__ import annotations

import argparse
import fcntl
from pathlib import Path
import sqlite3


def run(cc_path: Path, reference_path: Path, *, apply: bool = False,
        backup_path: Path | None = None) -> dict:
    cc_path = cc_path.resolve()
    reference_path = reference_path.resolve()
    if cc_path == reference_path:
        raise ValueError('CC and reference database must be different files')
    if not cc_path.is_file() or not reference_path.is_file():
        raise FileNotFoundError('Both CC and reference SQLite databases must exist')
    if apply and backup_path is None:
        raise ValueError('Applying changes requires a separate --backup path')
    if backup_path is not None:
        backup_path = backup_path.resolve()
        if backup_path in (cc_path, reference_path):
            raise ValueError('Backup path must differ from both databases')
        if apply and backup_path.exists():
            raise FileExistsError(f'Backup already exists: {backup_path}')

    lock_file = cc_path.parent / 'campaigns' / '.campaign.lock'
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    with lock_file.open('a+b') as campaign_lock:
        try:
            fcntl.flock(campaign_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError('A campaign is running in this checkout; stop it first') from exc
        mode = 'rw' if apply else 'ro'
        with sqlite3.connect(cc_path.as_uri() + '?mode=' + mode, uri=True, timeout=30) as cc:
            cc.execute('PRAGMA busy_timeout=30000')
            cc.execute('ATTACH DATABASE ? AS baseline',
                       (reference_path.as_uri() + '?mode=ro',))
            # Both source tables are part of the project's on-disk schema.
            for schema, table in (('main', 'frontier'), ('baseline', 'frontier'),
                                  ('baseline', 'domains')):
                if not cc.execute(f'SELECT 1 FROM {schema}.sqlite_master '
                                  'WHERE type=? AND name=?', ('table', table)).fetchone():
                    raise ValueError(f'Missing expected table {schema}.{table}')
            known = '(SELECT domain FROM baseline.domains UNION SELECT domain FROM baseline.frontier)'
            stats = dict(cc.execute(f'''SELECT status, COUNT(*) FROM main.frontier
                WHERE domain IN {known} GROUP BY status'''))
            eligible = stats.get('pending', 0) + stats.get('cooldown', 0)
            result = {
                'reference_known_domains': cc.execute(
                    'SELECT COUNT(*) FROM (SELECT domain FROM baseline.domains '
                    'UNION SELECT domain FROM baseline.frontier)').fetchone()[0],
                'cc_overlap_by_status': stats,
                'to_skip_pending_or_cooldown': eligible,
                'mode': 'apply' if apply else 'preview',
            }
            if apply:
                backup_path.parent.mkdir(parents=True, exist_ok=True)
                with sqlite3.connect(backup_path) as dest:
                    cc.backup(dest)
                # Preserve accepted/checked CC observations, classifications and provenance.
                cc.execute('BEGIN IMMEDIATE')
                before = cc.total_changes
                cc.execute(f'''UPDATE main.frontier
                    SET status='skipped', skip_reason='reference_known', cooldown_until=NULL
                    WHERE status IN ('pending', 'cooldown') AND domain IN {known}''')
                result['skipped'] = cc.total_changes - before
                if result['skipped'] != eligible:
                    cc.rollback()
                    raise RuntimeError('Skip count changed during update; transaction rolled back')
                cc.commit()
                result['backup'] = str(backup_path)
        return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--cc-db', type=Path, default=Path('output/cc-cohort.sqlite3'))
    ap.add_argument('--reference-db', type=Path, required=True)
    ap.add_argument('--apply', action='store_true', help='Actually mark known pending domains skipped')
    ap.add_argument('--backup', type=Path, help='Required on --apply; offline backup of original CC database')
    args = ap.parse_args()
    import json
    print(json.dumps(run(args.cc_db, args.reference_db,
                         apply=args.apply, backup_path=args.backup), indent=2))


if __name__ == '__main__':
    main()
