"""Malformed candidate hosts must never terminate a verification batch."""

import asyncio
from types import SimpleNamespace

import pytest

from greekcrawler.urls import domain_of, normalize_url, valid_hostname


def test_malformed_hostnames_never_reach_the_frontier():
    assert normalize_url("https://varoutsikos .com/") is None
    assert domain_of("https://varoutsikos .com/") is None
    assert normalize_url("https://bad_name.gr/") is None
    assert normalize_url("https://broken..gr/") is None
    assert normalize_url("https://a\x00b.gr/") is None
    assert normalize_url("https://host\u200b.gr/") is None
    assert normalize_url("https://valid-example.gr/") == "https://valid-example.gr/"
    assert valid_hostname("δοκιμή.gr")


def test_invalid_saved_frontier_row_is_skipped_without_abort(tmp_path):
    scrapy = pytest.importorskip("scrapy")
    from greekcrawler.spiders.web import GreekWebSpider
    from greekcrawler.storage import connect, save_observation

    path = tmp_path / "crawler.db"
    db = connect(path)
    for name in ("varoutsikos .com", "valid-example.gr"):
        save_observation(db, {
            "kind": "candidate", "domain": name, "url": f"https://{name}/",
            "parent_url": "https://directory.gr/", "discovery_method": "hyperlink",
            "priority": 30, "balanced_ok": True, "run_id": "seed-run",
        })
    db.commit()
    db.close()

    spider = GreekWebSpider(verify_only="1", max_domains="2")
    spider.crawler = SimpleNamespace(settings={"HELLAS_DB": str(path)})

    async def collect():
        return [item async for item in spider.start()]

    items = asyncio.run(collect())
    requests = [item for item in items if isinstance(item, scrapy.Request)]
    skips = [item for item in items if isinstance(item, dict)]
    assert len(requests) == 1
    assert requests[0].url == "https://valid-example.gr/"
    assert skips and skips[0]["domain"] == "varoutsikos .com"
    assert skips[0]["kind"] == "policy_skip"
    assert skips[0]["reason"] == "malformed_domain"
    assert spider.loaded_pending == 1

    # Persist the skip through the real observation writer, without removing
    # historical discovery evidence or altering a valid candidate.
    db = connect(path)
    for item in skips:
        save_observation(db, item)
    db.commit()
    assert db.execute("SELECT status FROM frontier WHERE domain=?",
                      ("varoutsikos .com",)).fetchone()[0] == "skipped"
    assert db.execute("SELECT status FROM frontier WHERE domain=?",
                      ("valid-example.gr",)).fetchone()[0] == "pending"
    db.close()


def test_request_constructor_errors_do_not_abort_spider(monkeypatch):
    scrapy = pytest.importorskip("scrapy")
    from greekcrawler.spiders.web import GreekWebSpider

    spider = GreekWebSpider(verify_only="1")

    def reject(**kwargs):
        raise ValueError("unsupported hostname")

    monkeypatch.setattr(scrapy, "Request", reject)
    assert spider._request("https://valid-example.gr/", lambda _: None, {}) is None
    assert spider.request_count == 0
    assert not spider.scheduled_urls
