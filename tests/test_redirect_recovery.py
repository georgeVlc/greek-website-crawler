"""HTTP redirect and bounded recovery regressions, with no external network."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import asyncio

import pytest

scrapy = pytest.importorskip("scrapy")
pytest.importorskip("tldextract")

from scrapy.http import HtmlResponse
from scrapy.settings import Settings

from greekcrawler.redirects import same_domain_redirect
from greekcrawler.spiders.web import GreekWebSpider
from greekcrawler.spiders.audit import SampleAuditSpider
from greekcrawler.storage import connect, recovery_candidates, save_observation
from greekcrawler.urls import shard_of


def response(request, status=301, location="/el/", body=b""):
    headers = {"Content-Type": "text/html; charset=utf-8"}
    if location is not None:
        headers["Location"] = location
    return HtmlResponse(request.url, request=request, status=status,
                        headers=headers, body=body, encoding="utf-8")


def make_web():
    spider = GreekWebSpider(mode="balanced", recover="redirects", max_domains="20")
    spider.crawler = SimpleNamespace(settings=Settings({"REDIRECT_MAX_TIMES": 4}))
    return spider


def test_redirect_helper_allows_relative_and_www_but_not_foreign_domain():
    target, chain, error = same_domain_redirect("https://example.gr/", "/el/", "example.gr")
    assert (target, error) == ("https://example.gr/el/", None)
    target, chain, error = same_domain_redirect("https://example.gr/", "https://www.example.gr/", "example.gr")
    assert target == "https://www.example.gr/"
    target, _, error = same_domain_redirect("https://example.gr/", "https://external.com/", "example.gr")
    assert target is None and error == "redirect_cross_domain"


def test_redirect_loop_and_limit_are_bounded():
    a, chain, _ = same_domain_redirect("https://example.gr/", "/el/", "example.gr")
    target, _, error = same_domain_redirect(a, "/", "example.gr", chain)
    assert target is None and error == "redirect_loop"
    target, _, error = same_domain_redirect("https://example.gr/el/", "/more/", "example.gr",
                                            chain, max_hops=1)
    assert target is None and error == "redirect_limit"


def test_web_spider_follows_same_domain_and_classifies_landing_page():
    spider = make_web()
    root = spider._home_request("example.gr", 0, None, "frontier", 0)
    redirects = list(spider.parse_homepage(response(root, location="/el/")))
    assert len(redirects) == 1 and isinstance(redirects[0], scrapy.Request)
    redirected = redirects[0]
    assert redirected.url == "https://example.gr/el/"
    assert redirected.meta["website"] == "example.gr"
    body = "<html><body>Καλημέρα κόσμε Αθήνα Ελλάδα</body></html>".encode("utf-8")
    result = list(spider.parse_homepage(response(redirected, 200, None, body)))
    assert len(result) == 1 and result[0]["decision"] == "greek"
    assert result[0]["final_url"] == "https://example.gr/el/"
    assert result[0]["discovery_mode"] == "recovery-redirects"


def test_web_spider_never_fetches_foreign_redirect_target():
    spider = make_web()
    root = spider._home_request("example.gr", 0, None, "frontier", 0)
    results = list(spider.parse_homepage(response(root, location="https://foreign.com/")))
    requested = [x.url for x in results if isinstance(x, scrapy.Request)]
    assert requested == ["https://www.example.gr/"]
    assert all("foreign.com" not in url for url in requested)


def test_audit_spider_in_domain_redirect_and_cross_domain_fallback(tmp_path):
    sample = tmp_path / "sample.jsonl"
    sample.write_text('{"domain":"example.gr"}\n', encoding="utf-8")
    audit = SampleAuditSpider(sample=str(sample))
    audit.crawler = SimpleNamespace(settings=Settings({"REDIRECT_MAX_TIMES": 4}))
    first = audit._request("example.gr", 0)
    followed = list(audit.parse_home(response(first, location="https://www.example.gr/el/")))
    assert len(followed) == 1 and followed[0].url == "https://www.example.gr/el/"
    blocked = list(audit.parse_home(response(first, location="https://foreign.com/")))
    assert len(blocked) == 1 and blocked[0].url == "https://www.example.gr/"


def test_recovery_selection_is_one_time_and_cooldowns_are_due_only(tmp_path):
    db_path = tmp_path / "test.db"
    db = connect(db_path)
    for domain, decision, status in (
        ("a.gr", "down", 301), ("b.gr", "down", 302),
        ("c.gr", "down", 404), ("d.gr", "not_greek", 200),
        ("e.gr", "down", None),
    ):
        save_observation(db, {"kind": "homepage", "domain": domain,
                              "url": f"https://{domain}/", "status_code": status,
                              "decision": decision, "discovery_mode": "balanced",
                              "run_id": "old"})
    assert {row["domain"] for row in recovery_candidates(db, "redirects")} == {"a.gr", "b.gr"}
    assert {row["domain"] for row in recovery_candidates(db, "down")} == {"c.gr", "e.gr"}
    save_observation(db, {"kind": "homepage", "domain": "a.gr", "url": "https://a.gr/",
                          "status_code": 301, "decision": "down",
                          "discovery_mode": "recovery-redirects", "run_id": "pilot"})
    assert [row["domain"] for row in recovery_candidates(db, "redirects")] == ["b.gr"]
    db.execute("INSERT OR IGNORE INTO frontier(domain,candidate_url,status,first_seen,last_seen) "
               "VALUES('f.gr','https://f.gr/','cooldown','2026-01-01','2026-01-01')")
    db.execute("UPDATE frontier SET cooldown_until=? WHERE domain='f.gr'",
               ((datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),))
    db.commit()
    assert "f.gr" not in {row["domain"] for row in recovery_candidates(db, "cooldowns")}
    db.execute("UPDATE frontier SET cooldown_until='2020-01-01' WHERE domain='f.gr'")
    db.commit()
    assert "f.gr" in {row["domain"] for row in recovery_candidates(db, "cooldowns")}
    db.close()


def test_each_partition_owns_all_recovery_requests(tmp_path):
    path = tmp_path / "test.db"
    db = connect(path)
    for i in range(75):
        domain = f"site{i}.gr"
        save_observation(db, {"kind": "homepage", "domain": domain,
                              "url": f"https://{domain}/", "status_code": 301,
                              "decision": "down", "run_id": "old"})
    db.commit()
    db.close()

    async def collect(index):
        spider = GreekWebSpider(mode="balanced", recover="redirects",
                                max_domains="20", shard=index, shards=3)
        spider.crawler = SimpleNamespace(settings={"HELLAS_DB": str(path)})
        return [r async for r in spider.start()]

    batches = [asyncio.run(collect(i)) for i in range(3)]
    selected = [{req.meta["website"] for req in batch if isinstance(req, scrapy.Request)}
                for batch in batches]
    assert all(len(batch) <= 20 for batch in selected)
    assert not (selected[0] & selected[1] or selected[0] & selected[2] or selected[1] & selected[2])
    for worker, domains in enumerate(selected):
        assert all(shard_of(domain, 3) == worker for domain in domains)
