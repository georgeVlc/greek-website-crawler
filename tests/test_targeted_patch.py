"""Checks for concise logs, progressive retries, targeted breadth, and measured runs."""

import json
from datetime import datetime, timezone

from greekcrawler.console import CompactConsole
from greekcrawler.greek import greek_stats
from greekcrawler.policy import cooldown_delay, source_is_productive, targeted_candidate
from greekcrawler.run_metrics import finish_measurement, start_measurement
from greekcrawler.storage import connect, save_observation


def _candidate(domain, source, balanced=False):
    """Simulate a discovered homepage without performing a network request."""
    return {"kind": "candidate", "domain": domain, "url": f"https://{domain}/",
            "parent_url": f"https://{source}/directory", "discovery_method": "hyperlink",
            "balanced_ok": balanced, "run_id": "old", "priority": 35}


def _homepage(domain, decision_run="measurement"):
    """Simulate the exact Greek-word decision that a finished spider would save."""
    text = "Αυτή είναι μια πραγματικά ελληνική σελίδα"
    return {"kind": "homepage", "domain": domain, "url": f"https://{domain}/",
            "status_code": 200, "text": text, "run_id": decision_run, **greek_stats(text)}


def test_dns_tracebacks_are_compacted_without_altering_original_text():
    """A DNS error appears once in the terminal while the caller retains raw output."""
    line = ("2026-12-04 12:05:05 [scrapy.downloadermiddlewares.retry] ERROR: "
            "Gave up retrying <GET https://brexit.gov.gr/robots.txt> (failed 2 times): "
            "DNS lookup failed: no results for hostname lookup: brexit.gov.gr.\n")
    display = CompactConsole()
    shown = display.render(line)
    assert shown.startswith("[DNS]")
    assert "brexit.gov.gr" in shown
    assert display.render(line) is None
    assert display.render("twisted.internet.error.DNSLookupError: failed\n") is None
    assert "Gave up retrying" in line  # the unmodified line is what gets saved to disk.


def test_certificate_and_large_sitemap_warnings_are_short():
    """TLS and decompressed sitemap limits get readable one-line terminal diagnostics."""
    console = CompactConsole()
    tls = ('2026-12-04 12:05:14 [scrapy.core.downloader.tls] WARNING: Remote certificate '
           'is not valid for hostname "dataprotection.gov.cy"\n')
    large = ('2026-12-04 12:05:13 [scrapy.downloadermiddlewares.httpcompression] WARNING: '
             'Ignored response <200 https://example.gr/sitemap.xml> because its body '
             'exceeded DOWNLOAD_MAXSIZE (5242880 B)\n')
    assert "[TLS]" in console.render(tls)
    assert "[SIZE]" in console.render(large)


def test_repeated_failures_double_the_delay_up_to_cap():
    """Consecutive DNS errors are deferred for 1, 2, then 4 hours in shared policy."""
    policy = {"cooldown_seconds": {"dns_failure": 3600}, "max_cooldown_seconds": 14400}
    assert [cooldown_delay("dns_failure", n, policy) for n in range(5)] == [
        3600, 7200, 14400, 14400, 14400]
    assert cooldown_delay("dns_failure", 3, policy, retry_after_seconds=20000) == 20000


def test_database_retains_failure_count_and_timestamp(tmp_path):
    """SQLite saves exponentially growing cooldowns across completely separate jobs."""
    db = connect(tmp_path / "crawler.db")
    save_observation(db, _candidate("bad.gr", "hub.gr"))
    previous_delay = None
    for n in range(2):
        save_observation(db, {"kind": "homepage", "domain": "bad.gr",
            "url": "https://bad.gr/", "decision": "cooldown", "error": "dns_failure",
            "cooldown_seconds": 3600, "max_cooldown_seconds": 86400,
            "fetched_at": "2026-12-04T10:00:00+00:00"})
        record = db.execute("SELECT failure_count,cooldown_until FROM frontier WHERE domain='bad.gr'").fetchone()
        assert record["failure_count"] == n + 1
        current_delay = int((datetime.fromisoformat(record["cooldown_until"]) -
                             datetime(2026, 12, 4, 10, tzinfo=timezone.utc)).total_seconds())
        assert current_delay == 3600 * (2 ** n)
        previous_delay = current_delay
    assert previous_delay == 7200
    db.close()


def test_targeted_exploration_uses_sufficient_source_evidence():
    """Strong sources promote broad-only sites; new/low-yield foreign sources do not."""
    settings = {"min_source_checks": 4, "min_source_yield": 0.65,
                "preferred_suffixes": [".gr", ".cy"]}
    stats = {"productive.gr": {"checked": 14, "yield": 0.93},
             "tiny.gr": {"checked": 1, "yield": 1.0},
             "vogue.in": {"checked": 22, "yield": 0.0}}
    assert targeted_candidate({"domain": "candidate.com", "balanced_ok": 1}, stats, settings)
    assert targeted_candidate({"domain": "candidate.cy", "balanced_ok": 0}, stats, settings)
    assert targeted_candidate({"domain": "candidate.com", "source_domain": "productive.gr",
                               "balanced_ok": 0}, stats, settings)
    assert not targeted_candidate({"domain": "candidate.com", "source_domain": "tiny.gr",
                                   "balanced_ok": 0}, stats, settings)
    assert not source_is_productive("vogue.in", stats, settings)
    assert not targeted_candidate({"domain": "candidate.com", "source_domain": "vogue.in",
                                   "balanced_ok": 0}, stats, settings)


def test_balanced_job_measures_exact_saved_pending_cohort(tmp_path):
    """A run report compares the same starting domains even after new discoveries arrive."""
    dbfile = tmp_path / "crawler.db"
    db = connect(dbfile)
    save_observation(db, _candidate("first.gr", "hub.gr", True))
    save_observation(db, _candidate("second.com", "other.com", False))
    db.commit()
    db.close()
    folder = tmp_path / "runs"
    cfg = {"targeted": {"min_source_checks": 4}}
    baseline = start_measurement(str(dbfile), "balanced-measured", "balanced", cfg, folder=folder)
    assert json.loads(baseline.read_text())["eligible_pending_domains"] == ["first.gr"]
    # a resumed job must retain the first baseline rather than silently resetting it.
    assert start_measurement(str(dbfile), "balanced-measured", "balanced", cfg, folder=folder) == baseline
    db = connect(dbfile)
    save_observation(db, _homepage("first.gr", "balanced-measured"))
    save_observation(db, _candidate("later.gr", "hub.gr", True))
    db.commit()
    db.close()
    result = finish_measurement(str(dbfile), baseline, folder=folder)
    assert result["initial_eligible_pending"] == 1
    assert result["initial_pending_checked_this_run"] == 1
    assert result["initial_pending_accepted_greek"] == 1
    assert result["new_accepted_greek_net"] == 1
    assert result["total_accepted_after"] == 1
    assert (folder / "balanced-measured.md").is_file()


def test_targeted_measurement_includes_expired_cooldown_and_separates_classifications(tmp_path):
    """Cohort selection matches the spider, and cooldowns aren't language checks."""
    from datetime import timedelta
    path = tmp_path / "measure.db"
    db = connect(path)
    save_observation(db, _candidate("ready.gr", "hub.gr", True))
    save_observation(db, _candidate("cooling.gr", "hub.gr", True))
    save_observation(db, {"kind": "homepage", "domain": "cooling.gr",
        "url": "https://cooling.gr/", "decision": "cooldown",
        "error": "dns_failure", "run_id": "previous", "cooldown_seconds": 1})
    db.execute("UPDATE frontier SET cooldown_until=? WHERE domain='cooling.gr'",
               ((datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),))
    db.commit(); db.close()
    folder = tmp_path / "runs"
    cfg = {"targeted": {"preferred_suffixes": [".gr"]}}
    baseline = start_measurement(str(path), "targeted-measured", "targeted", cfg, folder=folder)
    assert set(json.loads(baseline.read_text())["eligible_pending_domains"]) == {
        "ready.gr", "cooling.gr"}
    db = connect(path)
    save_observation(db, _homepage("ready.gr", "targeted-measured"))
    save_observation(db, {"kind": "homepage", "domain": "cooling.gr",
        "url": "https://cooling.gr/", "decision": "cooldown",
        "error": "dns_failure", "run_id": "targeted-measured"})
    db.commit(); db.close()
    result = finish_measurement(str(path), baseline, folder=folder)
    assert result["homepage_domains_checked_this_run"] == 2  # legacy: any outcome
    assert result["homepage_domains_classified_this_run"] == 1
    assert result["homepage_domains_cooldown_this_run"] == 1
    markdown = (folder / "targeted-measured.md").read_text()
    assert "Homepages actually language-classified | 1" in markdown
    assert "temporarily put in cooldown | 1" in markdown
