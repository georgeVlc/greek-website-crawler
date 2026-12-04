"""Readable tests for durable discovery, source yield and two-worker merging."""

from greekcrawler.storage import (
    connect, database_status, merge_databases, pending_candidates, save_observation, source_report,
)
from greekcrawler.greek import greek_stats


def candidate(domain, source=None, priority=35, mode="balanced"):
    """Build a candidate record that would normally come from a crawled hyperlink."""
    return {"kind": "candidate", "domain": domain, "url": f"https://{domain}/",
            "parent_url": source, "discovery_method": "hyperlink", "run_id": "test-run",
            "discovery_mode": mode, "priority": priority, "balanced_ok": True}


def homepage(domain, text):
    """Create the exact official homepage assessment for a candidate domain."""
    return {"kind": "homepage", "domain": domain, "url": f"https://{domain}/",
            "final_url": f"https://{domain}/", "status_code": 200,
            "text": text, "discovery_method": "hyperlink", **greek_stats(text)}


def test_unvisited_candidate_survives_database_reopening(tmp_path):
    """A URL found near a crawl's budget limit must remain pending in the next job."""
    path = tmp_path / "crawler.db"
    db = connect(path)
    save_observation(db, candidate("newsite.gr", "https://hub.gr/directory"))
    db.commit()
    db.close()

    restarted = connect(path)
    pending = list(pending_candidates(restarted))
    assert [row["domain"] for row in pending] == ["newsite.gr"]
    assert pending[0]["source_domain"] == "hub.gr"
    assert pending[0]["status"] == "pending"
    restarted.close()


def test_checked_homepage_leaves_the_pending_frontier(tmp_path):
    """A terminal homepage result remains stored but is no longer scheduled as pending."""
    db = connect(tmp_path / "crawler.db")
    save_observation(db, candidate("checked.gr", "https://hub.gr/list"))
    save_observation(db, homepage("checked.gr", "Αυτή είναι μια ελληνική ιστοσελίδα"))
    db.commit()
    assert list(pending_candidates(db)) == []
    status = database_status(db)
    assert (status["candidate_domains"], status["pending"], status["accepted_greek"]) == (1, 0, 1)
    db.close()


def test_first_discovery_source_gets_credit_even_when_seen_twice(tmp_path):
    """Different referrers never double-count one website in the source-yield figures."""
    db = connect(tmp_path / "crawler.db")
    save_observation(db, candidate("one.gr", "https://first.gr/page"))
    save_observation(db, candidate("one.gr", "https://second.gr/page", priority=60))
    save_observation(db, homepage("one.gr", "Μια καθαρά ελληνική σελίδα"))
    db.commit()
    first = db.execute("SELECT source_domain,priority FROM frontier WHERE domain='one.gr'").fetchone()
    assert (first["source_domain"], first["priority"]) == ("first.gr", 60)
    sources = source_report(db)
    assert len(sources) == 1 and sources[0]["accepted"] == 1
    db.close()


def test_productive_sources_increase_the_priority_of_unvisited_domains(tmp_path):
    """Greek success raises later pending links from that source above low-yield sources."""
    db = connect(tmp_path / "crawler.db")
    save_observation(db, candidate("accepted.gr", "https://productive.gr/page"))
    save_observation(db, homepage("accepted.gr", "Αυτή είναι μία ελληνική δοκιμαστική σελίδα"))
    save_observation(db, candidate("failed.gr", "https://unproductive.gr/page"))
    save_observation(db, homepage("failed.gr", "This is entirely written in English"))
    save_observation(db, candidate("later1.gr", "https://productive.gr/page"))
    save_observation(db, candidate("later2.gr", "https://unproductive.gr/page"))
    db.commit()
    ranks = {row["domain"]: row["rank"] for row in pending_candidates(db, bonus=60)}
    assert ranks["later1.gr"] > ranks["later2.gr"]
    db.close()


def test_cross_machine_merge_preserves_both_frontiers(tmp_path):
    """Merging stopped workers keeps pending handoffs and checked website results."""
    a, b = tmp_path / "a.db", tmp_path / "b.db"
    db_a = connect(a)
    save_observation(db_a, candidate("a.gr", "https://seeda.gr/"))
    db_a.commit()
    db_a.close()
    db_b = connect(b)
    save_observation(db_b, candidate("b.gr", "https://seedb.gr/"))
    save_observation(db_b, homepage("b.gr", "Αυτή είναι μια ελληνική σελίδα"))
    db_b.commit()
    db_b.close()
    merge_databases(str(a), [str(b)])
    merged = connect(a)
    assert {row["domain"] for row in pending_candidates(merged)} == {"a.gr"}
    assert database_status(merged)["accepted_greek"] == 1
    merged.close()


def test_older_database_is_migrated_without_erasing_homepage_text(tmp_path):
    """The new frontier schema can be applied to an existing crawl database safely."""
    path = tmp_path / "legacy.db"
    db = connect(path)
    save_observation(db, homepage("old.gr", "Μια ελληνική ιστοσελίδα"))
    db.execute("DELETE FROM frontier")
    db.execute("PRAGMA user_version=1")
    db.commit()
    db.close()
    upgraded = connect(path)
    row = upgraded.execute("SELECT status FROM frontier WHERE domain='old.gr'").fetchone()
    assert row["status"] == "done"
    assert upgraded.execute("SELECT length(homepage_text) FROM domains").fetchone()[0] > 0
    upgraded.close()
