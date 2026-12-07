"""A frozen-reference skip must survive the coordinator's cooldown reconciliation."""

from greekcrawler.storage import connect, merge_databases, pending_candidates


def _put(db, domain, *, decision, status, reason=None, checked_at="2026-12-07T10:00:00+00:00"):
    db.execute("""INSERT INTO domains (domain, decision, checked_at)
        VALUES (?, ?, ?)""", (domain, decision, checked_at))
    db.execute("""INSERT INTO frontier
        (domain, candidate_url, status, skip_reason, cooldown_until, first_seen, last_seen)
        VALUES (?, ?, ?, ?, ?, ?, ?)""", (
        domain, f"https://{domain}/", status, reason,
        "2026-12-08T12:00:00+00:00" if status == "cooldown" else None,
        "2026-12-07T10:00:00+00:00", "2026-12-07T10:00:00+00:00",
    ))


def test_merge_keeps_reference_skip_even_if_homepage_was_in_cooldown(tmp_path):
    coordinator = tmp_path / "coordinator.sqlite3"
    worker = tmp_path / "worker.sqlite3"

    with connect(coordinator) as db:
        _put(db, "known.gr", decision="cooldown", status="skipped", reason="reference_known")
        _put(db, "ordinary.gr", decision="cooldown", status="cooldown")
        _put(db, "fresh.gr", decision="unverified", status="pending", checked_at=None)
    with connect(worker) as db:
        # The worker may still carry older cooldown state for the same domain.
        _put(db, "known.gr", decision="cooldown", status="cooldown")
        _put(db, "ordinary.gr", decision="cooldown", status="cooldown")
        _put(db, "fresh.gr", decision="unverified", status="pending", checked_at=None)

    # A second merge of the same worker must not re-enable the known domain.
    for _ in range(2):
        merge_databases(str(coordinator), [str(worker)])
        with connect(coordinator) as db:
            known = db.execute("""SELECT status, skip_reason, cooldown_until FROM frontier
                WHERE domain='known.gr'""").fetchone()
            assert tuple(known) == ("skipped", "reference_known", None)
            assert db.execute("""SELECT status FROM frontier
                WHERE domain='ordinary.gr'""").fetchone()[0] == "cooldown"
            assert [r["domain"] for r in pending_candidates(db)] == ["fresh.gr"]


def test_merge_preserves_reference_skip_in_new_worker_record(tmp_path):
    coordinator = tmp_path / "coordinator.sqlite3"
    worker = tmp_path / "worker.sqlite3"
    with connect(coordinator) as db:
        _put(db, "known.gr", decision="cooldown", status="cooldown")
    with connect(worker) as db:
        _put(db, "known.gr", decision="cooldown", status="skipped", reason="reference_known")

    merge_databases(str(coordinator), [str(worker)])
    with connect(coordinator) as db:
        row = db.execute("""SELECT status, skip_reason, cooldown_until FROM frontier
            WHERE domain='known.gr'""").fetchone()
        assert tuple(row) == ("skipped", "reference_known", None)
