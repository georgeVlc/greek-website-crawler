"""Reference-cohort dedup must preserve previously checked CC data."""

import sqlite3
import pytest
from scripts.deduplicate_cc_pending import run


def test_preview_apply_and_repeated_noop(tmp_path):
    cc = tmp_path / 'output' / 'cc.sqlite3'
    cc.parent.mkdir(parents=True)
    ref = tmp_path / 'original.sqlite3'
    backup = tmp_path / 'output' / 'backups' / 'before.sqlite3'
    with sqlite3.connect(ref) as db:
        db.execute('CREATE TABLE domains(domain TEXT PRIMARY KEY)')
        db.execute('CREATE TABLE frontier(domain TEXT PRIMARY KEY)')
        db.executemany('INSERT INTO domains VALUES (?)', [('old.gr',), ('accepted.gr',)])
        db.execute("INSERT INTO frontier VALUES ('cool.gr')")
    with sqlite3.connect(cc) as db:
        db.execute('CREATE TABLE frontier(domain TEXT PRIMARY KEY, status TEXT, '
                   'skip_reason TEXT, cooldown_until TEXT)')
        db.execute('CREATE TABLE domains(domain TEXT PRIMARY KEY, decision TEXT)')
        db.executemany('INSERT INTO frontier VALUES (?,?,?,NULL)', [
            ('old.gr', 'pending', None),
            ('cool.gr', 'cooldown', None),
            ('accepted.gr', 'done', None),
            ('fresh.gr', 'pending', None),
        ])
        db.execute("INSERT INTO domains VALUES ('accepted.gr','greek')")
    preview = run(cc, ref)
    assert preview['to_skip_pending_or_cooldown'] == 2
    with sqlite3.connect(cc) as db:
        assert db.execute('SELECT COUNT(*) FROM frontier WHERE status="skipped"').fetchone()[0] == 0
    applied = run(cc, ref, apply=True, backup_path=backup)
    assert applied['skipped'] == 2
    assert backup.exists()
    with sqlite3.connect(cc) as db:
        assert dict(db.execute('SELECT domain, status FROM frontier')) == {
            'old.gr': 'skipped', 'cool.gr': 'skipped',
            'accepted.gr': 'done', 'fresh.gr': 'pending'}
        assert db.execute("SELECT decision FROM domains WHERE domain='accepted.gr'").fetchone()[0] == 'greek'
    assert run(cc, ref)['to_skip_pending_or_cooldown'] == 0
    with pytest.raises(FileExistsError):
        run(cc, ref, apply=True, backup_path=backup)


def test_fails_closed_for_missing_db(tmp_path):
    with pytest.raises(FileNotFoundError):
        run(tmp_path / 'missing', tmp_path / 'also-missing')
