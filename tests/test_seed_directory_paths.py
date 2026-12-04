"""keep explicitly provided deep discovery seeds from silently becoming homepage-only."""

import asyncio
from types import SimpleNamespace

import pytest

scrapy = pytest.importorskip("scrapy")

from greekcrawler.spiders.web import GreekWebSpider
from greekcrawler.storage import connect


def start_items(spider):
    """exercise spider startup without making network requests."""
    async def collect():
        return [item async for item in spider.start()]
    return asyncio.run(collect())


def test_deep_seed_schedules_homepage_and_directory_page(tmp_path):
    """the member-list seed must be crawled as a page, not just as a domain."""
    db_path = tmp_path / "crawler.db"
    db = connect(db_path)
    db.close()
    seed_file = tmp_path / "seeds.txt"
    seed_file.write_text("https://pac.gr/members/\n", encoding="utf-8")
    spider = GreekWebSpider(seeds=str(seed_file), mode="balanced")
    spider.crawler = SimpleNamespace(settings={"HELLAS_DB": str(db_path)})
    requests = [item for item in start_items(spider) if isinstance(item, scrapy.Request)]
    indexed = {request.url: request for request in requests}
    assert "https://pac.gr/" in indexed
    directory = indexed["https://pac.gr/members/"]
    assert directory.callback == spider.parse_page
    assert directory.meta["kind"] == "page"
    assert directory.priority == spider.scheduling["seed_page_priority"]
    assert spider.page_counts["pac.gr"] == 1


def test_homepage_seed_does_not_schedule_extra_page(tmp_path):
    """ordinary root seeds still issue just one application request."""
    db_path = tmp_path / "crawler.db"
    db = connect(db_path)
    db.close()
    seed_file = tmp_path / "seeds.txt"
    seed_file.write_text("https://pac.gr/\n", encoding="utf-8")
    spider = GreekWebSpider(seeds=str(seed_file), mode="balanced")
    spider.crawler = SimpleNamespace(settings={"HELLAS_DB": str(db_path)})
    requests = [item for item in start_items(spider) if isinstance(item, scrapy.Request)]
    assert [request.url for request in requests] == ["https://pac.gr/"]
    assert spider.page_counts["pac.gr"] == 0


def test_duplicate_deep_seed_is_not_requested_twice(tmp_path):
    """normalized duplicate seed URLs do not consume additional requests."""
    db_path = tmp_path / "crawler.db"
    db = connect(db_path)
    db.close()
    seed_file = tmp_path / "seeds.txt"
    seed_file.write_text("https://pac.gr/members/\nhttps://pac.gr/members/\n", encoding="utf-8")
    spider = GreekWebSpider(seeds=str(seed_file), mode="balanced")
    spider.crawler = SimpleNamespace(settings={"HELLAS_DB": str(db_path)})
    requests = [item for item in start_items(spider) if isinstance(item, scrapy.Request)]
    assert [request.url for request in requests].count("https://pac.gr/members/") == 1
    assert spider.page_counts["pac.gr"] == 1
