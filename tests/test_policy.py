"""Explainable checks for exclusions, cooldowns and new acquisition statistics."""

from datetime import datetime, timedelta, timezone
import json

from greekcrawler.analysis import analyze_exports
from greekcrawler.policy import matching_domain, skip_reason, source_penalty
from greekcrawler.results import export_results
from greekcrawler.storage import (
    connect, pending_candidates, save_observation, source_report, sync_policy,
)


def candidate(domain, source='https://directory.gr/links'):
    """Simulate discovering a previously unknown homepage candidate."""
    return {'kind': 'candidate', 'domain': domain, 'url': 'https://' + domain + '/',
            'parent_url': source, 'discovery_method': 'hyperlink',
            'run_id': 'discovery', 'balanced_ok': True, 'priority': 40}


def test_domain_exclusions_match_host_and_subdomains_but_not_similar_names():
    """instagram.com and www.instagram.com are skipped; notinstagram.com is not."""
    rules = {'skip_domains': ['instagram.com', 'linkedin.com']}
    assert skip_reason('instagram.com', rules) == 'excluded_domain:instagram.com'
    assert skip_reason('m.instagram.com', rules) == 'excluded_domain:instagram.com'
    assert skip_reason('notinstagram.com', rules) is None
    assert matching_domain('linkedin.com.evil.net', rules['skip_domains']) is None


def test_soft_source_penalty_never_turns_into_a_hard_skip():
    """A low-yield discovery source is deprioritized without rejecting its target."""
    rules = {'skip_domains': [], 'source_penalties': {'vogue.gr': 50}}
    assert source_penalty('www.vogue.gr', rules) == 50
    assert skip_reason('vogue.gr', rules) is None


def test_policy_migration_skips_saved_pending_and_can_restore_it(tmp_path):
    """An existing pending domain is skipped on upgrade and restored if the list changes."""
    db = connect(tmp_path / 'database.sqlite3')
    save_observation(db, candidate('instagram.com'))
    db.commit()
    result = sync_policy(db, {'skip_domains': ['instagram.com']}, 'patch-run')
    assert result == {'skipped': 1, 'restored': 0}
    row = db.execute("SELECT status,skip_reason FROM frontier").fetchone()
    assert row['status'] == 'skipped'
    assert row['skip_reason'] == 'excluded_domain:instagram.com'
    assert list(pending_candidates(db)) == []
    assert db.execute('SELECT COUNT(*) FROM policy_events').fetchone()[0] == 1
    assert db.execute('SELECT decision FROM domains').fetchone()[0] == 'unverified'
    result = sync_policy(db, {'skip_domains': []}, 'unskip-run')
    assert result == {'skipped': 0, 'restored': 1}
    assert [r['domain'] for r in pending_candidates(db)] == ['instagram.com']
    db.close()


def test_temporary_failure_is_deferred_and_expires_without_manual_reset(tmp_path):
    """A failed homepage stays in the DB and is not rescheduled until cooldown expires."""
    db = connect(tmp_path / 'database.sqlite3')
    save_observation(db, candidate('flaky.gr'))
    save_observation(db, {'kind': 'homepage', 'domain': 'flaky.gr',
                          'url': 'https://flaky.gr/', 'decision': 'cooldown',
                          'error': 'dns_failure', 'cooldown_seconds': 1800,
                          'max_cooldown_seconds': 86400, 'run_id': 'retry-later'})
    db.commit()
    row = db.execute('SELECT * FROM frontier WHERE domain=?', ('flaky.gr',)).fetchone()
    assert row['status'] == 'cooldown'
    assert row['failure_count'] == 1
    assert list(pending_candidates(db)) == []
    db.execute('UPDATE frontier SET cooldown_until=? WHERE domain=?',
               ((datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec='seconds'),
                'flaky.gr'))
    db.commit()
    assert [r['domain'] for r in pending_candidates(db)] == ['flaky.gr']
    db.close()


def test_source_penalty_changes_queue_order_but_does_not_remove_candidates(tmp_path):
    """A candidate from a low-yield hub remains queueable but moves below neutral ones."""
    db = connect(tmp_path / 'database.sqlite3')
    save_observation(db, candidate('from-vogue.gr', 'https://vogue.gr/page'))
    save_observation(db, candidate('from-news.gr', 'https://news.gr/page'))
    db.commit()
    ranks = list(pending_candidates(db, source_penalties={'vogue.gr': 80}))
    assert [r['domain'] for r in ranks] == ['from-news.gr', 'from-vogue.gr']
    assert len(ranks) == 2
    db.close()


def test_exports_and_analysis_report_skip_cooldown_and_new_acceptance(tmp_path):
    """Exports include policy events, retry dates and exact newly accepted domains per run."""
    db_path = tmp_path / 'database.sqlite3'
    db = connect(db_path)
    save_observation(db, candidate('instagram.com'))
    sync_policy(db, {'skip_domains': ['instagram.com']}, 'policy-run')
    save_observation(db, candidate('flaky.gr'))
    save_observation(db, {'kind': 'homepage', 'domain': 'flaky.gr',
                          'url': 'https://flaky.gr/', 'decision': 'cooldown',
                          'cooldown_seconds': 1200, 'run_id': 'check-run'})
    save_observation(db, candidate('greek.gr'))
    save_observation(db, {'kind': 'homepage', 'domain': 'greek.gr', 'run_id': 'check-run',
                          'url': 'https://greek.gr/', 'status_code': 200,
                          'decision': 'greek', 'text': 'Ελληνική γλώσσα και πολιτισμός',
                          'word_count': 4, 'greek_word_count': 4, 'greek_share': 1.0})
    db.commit()
    db.close()
    output = tmp_path / 'exports'
    summary = export_results(str(db_path), output)
    assert summary['accepted_domains_N'] == 1
    assert summary['skipped_candidates'] == 1
    assert summary['cooldown_candidates'] == 1
    report = analyze_exports(output, tmp_path / 'logs', tmp_path / 'analysis')
    assert report['policy']['skipped_domains'] == 1
    assert report['policy']['cooldown_domains'] == 1
    assert report['policy']['estimated_homepage_requests_avoided'] == 1
    by_run = {row['run']: row for row in report['run_efficiency']}
    assert by_run['check-run']['new_accepted'] == 1
    assert by_run['check-run']['homepage_domains_checked'] == 2
    assert json.loads((tmp_path / 'analysis' / 'crawl_analysis.json').read_text())['policy']['skip_reasons']


def test_malformed_domain_skip_survives_policy_sync(tmp_path):
    """Only configurable exclusions can be restored; malformed URLs cannot."""
    db = connect(tmp_path / "database.sqlite3")
    save_observation(db, candidate("invalid .gr"))
    save_observation(db, {"kind": "policy_skip", "domain": "invalid .gr",
        "url": "https://invalid .gr/", "reason": "malformed_domain",
        "run_id": "invalid-run"})
    db.commit()
    assert sync_policy(db, {"skip_domains": []}, "next-run") == {
        "skipped": 0, "restored": 0}
    row = db.execute("SELECT status, skip_reason FROM frontier").fetchone()
    assert row["status"] == "skipped"
    assert row["skip_reason"] == "malformed_domain"
    db.close()


def test_failed_refresh_does_not_erase_accepted_homepage(tmp_path):
    """An accepted site's saved Greek text must survive a later network outage."""
    db = connect(tmp_path / "database.sqlite3")
    save_observation(db, candidate("greek.gr"))
    save_observation(db, {"kind": "homepage", "domain": "greek.gr",
        "url": "https://greek.gr/", "status_code": 200,
        "decision": "greek", "greek_share": 1., "word_count": 2,
        "greek_word_count": 2, "text": "Ελληνική γλώσσα", "run_id": "good"})
    save_observation(db, {"kind": "homepage", "domain": "greek.gr",
        "url": "https://greek.gr/", "decision": "cooldown",
        "error": "timeout", "run_id": "offline"})
    saved = db.execute("SELECT decision, greek_share FROM domains WHERE domain='greek.gr'").fetchone()
    assert (saved["decision"], saved["greek_share"]) == ("greek", 1.)
    assert db.execute("SELECT status FROM frontier WHERE domain='greek.gr'").fetchone()[0] == "done"
    assert db.execute("SELECT COUNT(*) FROM observations WHERE domain='greek.gr'").fetchone()[0] == 2
    db.close()
