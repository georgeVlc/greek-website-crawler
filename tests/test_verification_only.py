"""Verification-only runs must consume saved pending domains without discovering more."""

import asyncio
from collections import Counter
from types import SimpleNamespace

import pytest

scrapy = pytest.importorskip("scrapy")

from greekcrawler.cli import main
from greekcrawler.run_metrics import finish_measurement, start_measurement
from greekcrawler.spiders.web import GreekWebSpider
from greekcrawler.storage import connect, save_observation
from greekcrawler.config import load_config
from greekcrawler.urls import shard_of


def make_frontier(tmp_path, *sources, balanced=True, each=5):
    """Store candidate-only records using the production SQLite code."""
    path = tmp_path / "crawler.db"
    db = connect(path)
    for source in sources:
        for n in range(each):
            domain = f"{source.replace('.', '-')}-{n}.gr"
            save_observation(db, {
                "kind": "candidate", "domain": domain,
                "url": f"https://{domain}/article",
                "parent_url": f"https://{source}/directory/",
                "discovery_method": "hyperlink", "priority": 35,
                "balanced_ok": balanced, "run_id": "seed-run",
            })
    db.commit()
    db.close()
    return path


def run_start(path, **kwargs):
    """Collect only the spider startup stream, without making HTTP requests."""
    spider = GreekWebSpider(seeds="missing-seeds-intentionally.txt", **kwargs)
    spider.crawler = SimpleNamespace(settings={"HELLAS_DB": str(path)})

    async def collect():
        return [r async for r in spider.start()]

    items = asyncio.run(collect())
    return spider, items


def test_verification_only_uses_full_budget_and_multiple_sources(tmp_path):
    """Unlike normal balanced crawling, no 30% reservation is needed."""
    path = make_frontier(tmp_path, "huge.gr", "small.gr", each=25)
    spider, items = run_start(path, verify_only="1", max_domains="30", mode="balanced")
    assert len(items) == 30
    assert all(isinstance(item, scrapy.Request) for item in items)
    assert all(item.callback == spider.parse_homepage for item in items)
    assert all(item.meta["kind"] == "homepage" for item in items)
    assert all(item.url.endswith("/") for item in items)
    assert Counter(item.url.split("//")[1].split("-")[0] for item in items) == {
        "huge": 20, "small": 10,
    }
    assert spider.loaded_pending == spider.domain_count == 30
    assert spider.request_count == 30
    assert not spider.seen_candidates
    assert not spider.seed_domains
    db = connect(path)
    assert db.execute("SELECT COUNT(*) FROM discoveries WHERE run_id='run-1'").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM frontier WHERE status='pending'").fetchone()[0] == 50
    db.close()


def test_verification_only_is_deterministic_for_same_frontier(tmp_path):
    """Same DB snapshot, configuration and source ordering yield the same set/order."""
    path = make_frontier(tmp_path, "alpha.gr", "beta.gr", "gamma.gr", each=20)
    first, a = run_start(path, verify_only="true", max_domains="35")
    second, b = run_start(path, verify_only="true", max_domains="35")
    assert [r.url for r in a] == [r.url for r in b]
    assert first.loaded_pending == second.loaded_pending == 35


def test_verification_pool_includes_only_requested_domain_group(tmp_path):
    """Broad-only candidates can be evaluated without changing their eligibility bits."""
    path = make_frontier(tmp_path, "hinted.gr", balanced=True, each=4)
    db = connect(path)
    for n in range(3):
        domain = f"broad-{n}.gr"
        save_observation(db, {
            "kind": "candidate", "domain": domain,
            "url": f"https://{domain}/", "parent_url": "https://hub.gr/",
            "discovery_method": "hyperlink", "priority": 35,
            "balanced_ok": False, "run_id": "seed-run",
        })
    db.commit()
    db.close()
    _, balanced = run_start(path, verify_only="1", verify_pool="balanced")
    _, broad = run_start(path, verify_only="1", verify_pool="broad-only")
    _, both = run_start(path, verify_only="1", verify_pool="all")
    assert len(balanced) == 4
    assert len(broad) == 3
    assert len(both) == 7
    assert all(isinstance(r, scrapy.Request) for r in broad)
    assert all("broad-" in r.url for r in broad)
    db = connect(path)
    assert db.execute("SELECT SUM(balanced_ok) FROM frontier").fetchone()[0] == 4
    db.close()


def test_verification_never_rechecks_completed_or_cooling_domains(tmp_path):
    """A ready cooldown is still excluded from the strictly pending cohort."""
    path = make_frontier(tmp_path, "source.gr", each=4)
    db = connect(path)
    domains = [r[0] for r in db.execute("SELECT domain FROM frontier ORDER BY domain")]
    db.execute("UPDATE frontier SET status='cooldown',cooldown_until='2000-01-01' WHERE domain=?",
               (domains[0],))
    db.execute("UPDATE frontier SET status='done' WHERE domain=?", (domains[1],))
    db.commit()
    db.close()
    _, requests = run_start(path, verify_only="1")
    assert len(requests) == 2
    assert not any(domains[0] in r.url or domains[1] in r.url for r in requests)


def test_verification_respects_worker_ownership(tmp_path):
    """Only domains belonging to the configured stable shard may be scheduled."""
    path = make_frontier(tmp_path, "source.gr", each=20)
    _, requests = run_start(path, verify_only="1", shard=0, shards=2)
    assert requests
    assert all(shard_of(r.meta["website"], 2) == 0 for r in requests)


def test_verification_homepage_does_not_follow_links_or_sitemaps(tmp_path):
    """A successful Greek homepage produces one observation and zero discoveries."""
    path = make_frontier(tmp_path, "source.gr", each=1)
    spider, requests = run_start(path, verify_only="1")
    request = requests[0]

    class Header(dict):
        def get(self, key, default=None):
            return super().get(key, default)

    class Response:
        status = 200
        text = "<html lang='el'><body>Ελλάδα Αθήνα Ελλάδα Αθήνα</body></html>"
        headers = Header({b"Content-Type": b"text/html; charset=utf-8"})

        def __init__(self, source_request):
            self.request = source_request
            self.url = source_request.url
            self.meta = source_request.meta

        def css(self, selector):
            if selector == "html::attr(lang)":
                return SimpleNamespace(get=lambda: "el")
            return SimpleNamespace(get=lambda: None)

    def forbidden(*args, **kwargs):
        raise AssertionError("verification-only must never discover extra candidates")

    spider._links = forbidden
    spider._queue_sitemap = forbidden
    observations = list(spider.parse_homepage(Response(request)))
    assert len(observations) == 1
    assert observations[0]["kind"] == "homepage"
    assert observations[0]["decision"] == "greek"
    assert observations[0]["discovery_mode"] == "verify-only"


def test_measurements_match_broad_only_pool_and_show_no_new_candidates(tmp_path):
    """Report the correct original cohort and visible backlog delta."""
    path = make_frontier(tmp_path, "balanced.gr", each=2)
    db = connect(path)
    save_observation(db, {"kind": "candidate", "domain": "broad.gr",
                          "url": "https://broad.gr/", "parent_url": "https://hub.gr/",
                          "discovery_method": "hyperlink", "priority": 35,
                          "balanced_ok": False, "run_id": "seed-run"})
    db.commit()
    db.close()
    folder = tmp_path / "runs"
    baseline = start_measurement(str(path), "verify-broad", "balanced", load_config(),
                                 folder=folder, verify_only=True, verify_pool="broad-only")
    db = connect(path)
    save_observation(db, {"kind": "homepage", "domain": "broad.gr",
                          "url": "https://broad.gr/", "status_code": 200,
                          "decision": "greek", "greek_share": 1.0, "word_count": 4,
                          "greek_word_count": 4, "text": "Αθήνα Ελλάδα Αθήνα Ελλάδα",
                          "run_id": "verify-broad", "discovery_mode": "verify-only"})
    db.commit()
    db.close()
    result = finish_measurement(str(path), baseline, folder=folder)
    assert result["initial_eligible_pending"] == 1
    assert result["initial_pending_checked_this_run"] == 1
    assert result["new_accepted_greek_net"] == 1
    assert result["domains_with_discovery_events_this_run"] == 0
    assert result["candidate_domains_after"] == result["candidate_domains_before"] == 3
    assert result["pending_before"] == 3
    assert result["pending_after"] == 2
    assert "Verification-only pool: **broad-only**" in (folder / "verify-broad.md").read_text()


@pytest.mark.parametrize("kwargs", [
    {"verify_only": "1", "mode": "broad"},
    {"verify_only": "1", "max_domains": "0"},
    {"verify_only": "1", "max_domains": "451"},
    {"verify_only": "1", "verify_pool": "invalid"},
    {"verify_only": "0", "verify_pool": "all"},
])
def test_invalid_verification_configuration_fails_early(kwargs):
    with pytest.raises(ValueError):
        GreekWebSpider(**kwargs)


def test_cli_rejects_mismatched_verification_flags():
    with pytest.raises(SystemExit) as exc:
        main(["crawl", "--mode", "broad", "--verify-only"])
    assert exc.value.code == 2


def test_cli_passes_verification_flags_and_writes_comparison(tmp_path, monkeypatch):
    """The user-facing command wires its options to Scrapy and run reporting."""
    from greekcrawler import cli
    path = make_frontier(tmp_path, "example-source.gr", each=3)
    observed = {}

    def no_network(name, cfg, **kwargs):
        observed.update({"name": name, **kwargs})

    monkeypatch.setattr(cli, "run_spider", no_network)
    cli.main(["crawl", "--db", str(path), "--verify-only",
              "--verify-pool", "balanced", "--max-domains", "2",
              "--job", "verify-cli-fixture"])
    assert observed["name"] == "web"
    assert observed["spider_args"]["verify_only"] == "1"
    assert observed["spider_args"]["verify_pool"] == "balanced"
    assert observed["spider_args"]["max_domains"] == 2
    output = observed["workspace"] / "analysis" / "runs" / "verify-cli-fixture.json"
    import json
    result = json.loads(output.read_text())
    assert result["verification_only"] is True
    assert result["initial_eligible_pending"] == 3
    assert result["domains_with_discovery_events_this_run"] == 0
