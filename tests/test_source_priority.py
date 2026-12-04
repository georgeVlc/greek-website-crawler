"""Ensure pending directory sources receive a fair chance at homepage checks."""

import asyncio
from collections import Counter
from types import SimpleNamespace

import pytest

from greekcrawler.frontier_queue import select_startup
from greekcrawler.storage import connect, save_observation


def ranked(source, number, rank=50):
    """Build domain rows already ordered by the existing rank calculation."""
    return [{"domain": f"{source.replace('.', '-')}-{n}.gr", "source_domain": source,
             "rank": rank} for n in range(number)]


def test_source_diversity_keeps_one_massive_source_from_taking_all_slots():
    """A 1000-link directory cannot crowd smaller sources out of startup."""
    rows = ranked("huge.gr", 1000, 100) + ranked("small.gr", 20, 60)
    picked = select_startup(rows, 40, source_cap=20)
    counts = Counter(r["source_domain"] for r in picked)
    assert counts == {"huge.gr": 20, "small.gr": 20}


def test_source_focus_fairly_samples_all_four_real_directory_sources():
    """An explicit experiment samples all four directories despite low global rank."""
    chosen_sources = ("secaplas.gr", "pac.gr", "synddel.gr", "sekee.gr")
    rows = ranked("earlier.gr", 1000, 110)
    rows += sum((ranked(source, 100, 40) for source in chosen_sources), [])
    picked = select_startup(rows, 300, source_cap=15, focus_sources=chosen_sources,
                            focus_fraction=0.8, focus_source_cap=80)
    counts = Counter(r["source_domain"] for r in picked)
    assert all(counts[source] == 60 for source in chosen_sources)
    assert len(picked) == 300
    assert len(set(r["domain"] for r in picked)) == 300


def test_focus_does_not_change_priority_of_nonfocused_candidates():
    """Unfocused slots maintain original rank order after the reserved pool."""
    rows = ranked("best.gr", 5, 100) + ranked("focus.gr", 3, 10)
    picked = select_startup(rows, 6, source_cap=10, focus_sources=("focus.gr",),
                            focus_fraction=0.5)
    assert [r["source_domain"] for r in picked] == ["focus.gr"] * 3 + ["best.gr"] * 3


def test_empty_and_insufficient_pools_do_not_throw_away_work():
    """Source caps are soft when the pending pool contains only one source."""
    rows = ranked("only.gr", 30)
    assert select_startup(rows, 0) == []
    assert len(select_startup(rows, 25, source_cap=5)) == 25


def test_source_priority_is_deterministic_for_repeatable_runs():
    """Repeated selection from identical ranked rows has identical domains."""
    rows = ranked("a.gr", 30) + ranked("b.gr", 10)
    a = select_startup(rows, 20, focus_sources=("b.gr",), focus_fraction=0.4)
    b = select_startup(rows, 20, focus_sources=("b.gr",), focus_fraction=0.4)
    assert [r["domain"] for r in a] == [r["domain"] for r in b]


def test_spider_focus_uses_existing_balanced_frontier_without_mutation(tmp_path):
    """The four directory cohorts can be queued without editing their database rows."""
    scrapy = pytest.importorskip("scrapy")
    from greekcrawler.spiders.web import GreekWebSpider
    db_path = tmp_path / "crawler.db"
    db = connect(db_path)
    sources = ["secaplas.gr", "pac.gr", "synddel.gr", "sekee.gr"]
    for source in sources:
        for n in range(10):
            save_observation(db, {"kind": "candidate", "domain": f"{source.split('.')[0]}-{n}.gr",
                                  "url": f"https://{source.split('.')[0]}-{n}.gr/",
                                  "parent_url": f"https://{source}/members/",
                                  "discovery_method": "hyperlink", "priority": 35,
                                  "balanced_ok": True, "run_id": "old"})
    db.commit()
    seed_file = tmp_path / "empty-seeds.txt"
    seed_file.write_text("", encoding="utf-8")
    spider = GreekWebSpider(seeds=str(seed_file), mode="balanced",
                            focus_sources=",".join(sources))
    spider.crawler = SimpleNamespace(settings={"HELLAS_DB": str(db_path)})

    async def collect():
        return [r async for r in spider.start()]

    requests = [r for r in asyncio.run(collect()) if isinstance(r, scrapy.Request)]
    assert len(requests) == 40
    assert all(any(source.split('.')[0] in r.url for source in sources) for r in requests)
    assert db.execute("SELECT COUNT(*) FROM frontier WHERE status='pending'").fetchone()[0] == 40
    db.close()
