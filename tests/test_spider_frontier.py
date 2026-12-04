"""Exercise the two important spider-to-frontier boundaries without using the internet."""

import asyncio
from types import SimpleNamespace
from urllib.parse import urljoin

import pytest

scrapy = pytest.importorskip("scrapy")

from greekcrawler.spiders.web import GreekWebSpider
from greekcrawler.storage import connect, save_observation


async def collect_start(spider):
    """Consume Scrapy's asynchronous start stream without launching a downloader."""
    return [result async for result in spider.start()]


def test_balanced_mode_requeues_candidate_saved_by_previous_run(tmp_path):
    """A new crawl picks up domains that were discovered but never fetched."""
    path = tmp_path / "crawler.db"
    db = connect(path)
    save_observation(db, {
        "kind": "candidate", "domain": "queued.gr", "url": "https://queued.gr/news",
        "parent_url": "https://greek-hub.gr/", "discovery_method": "hyperlink",
        "priority": 30, "balanced_ok": True, "run_id": "earlier-job",
    })
    db.commit()
    db.close()
    empty_seeds = tmp_path / "seeds.txt"
    empty_seeds.write_text("", encoding="utf-8")
    spider = GreekWebSpider(seeds=str(empty_seeds), mode="balanced")
    spider.crawler = SimpleNamespace(settings={"HELLAS_DB": str(path)})

    produced = asyncio.run(collect_start(spider))
    scheduled = [item.url for item in produced if isinstance(item, scrapy.Request)]
    assert "https://queued.gr/" in scheduled
    assert spider.loaded_pending == 1


def test_focused_mode_keeps_external_link_for_a_later_broad_run(tmp_path):
    """Focused mode does not fetch another domain, but saves it as a frontier candidate."""
    spider = GreekWebSpider(mode="focused")

    class Anchor:
        """Tiny selector substitute for an HTML anchor."""
        attrib = {"href": "https://other-site.com/article"}

        def css(self, selector):
            """Expose the anchor's visible label."""
            return SimpleNamespace(getall=lambda: ["English link"])

    class Response:
        """Tiny response substitute carrying the link and crawl depth."""
        meta = {"website": "known.gr", "crawl_depth": 0}
        url = "https://known.gr/"

        def css(self, selector):
            """Return the one external hyperlink."""
            return [Anchor()]

        def urljoin(self, url):
            """Resolve relative links as Scrapy normally would."""
            return urljoin(self.url, url)

    produced = list(spider._links(Response(), parent_is_greek=True))
    assert len(produced) == 1
    assert produced[0]["kind"] == "candidate"
    assert produced[0]["domain"] == "other-site.com"
    assert produced[0]["balanced_ok"] is True
