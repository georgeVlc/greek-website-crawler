"""Integration-style offline checks for repeatable teamwork and a clean release."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest

from greekcrawler.collaboration import export_handoffs, import_handoffs, snapshot
from greekcrawler.greek import greek_stats
from greekcrawler.storage import connect, merge_databases, save_observation, sync_policy
from greekcrawler.urls import shard_of


def candidate(domain, source=None, run="source-1", eligible=True):
    """Make one foreign or domestic candidate without a network request."""
    return {"kind": "candidate", "domain": domain, "url": f"https://{domain}/",
            "parent_url": f"https://{source}/directory" if source else None,
            "discovery_method": "hyperlink", "run_id": run,
            "discovery_mode": "balanced", "priority": 45,
            "balanced_ok": eligible}


def homepage(domain, text, checked_at, run="source-1"):
    """Make a real classification from supplied text and an explicit timestamp."""
    return {"kind": "homepage", "domain": domain, "url": f"https://{domain}/",
            "status_code": 200, "text": text, "run_id": run,
            "fetched_at": checked_at, **greek_stats(text)}


def test_merging_same_worker_twice_does_not_duplicate_any_history(tmp_path):
    """A coordinator can safely re-import a teammate's latest database backup."""
    coordinator, worker = tmp_path / "coordinator.sqlite3", tmp_path / "worker.sqlite3"
    src = connect(worker)
    save_observation(src, candidate("one.gr", "hub.gr"))
    save_observation(src, homepage("one.gr", "Αυτή είναι μια ελληνική σελίδα", "2026-12-04T10:00:00+00:00"))
    src.commit()
    src.close()
    merge_databases(str(coordinator), [str(worker)])
    with connect(coordinator) as db:
        before = (db.execute("SELECT COUNT(*) FROM observations").fetchone()[0],
                  db.execute("SELECT COUNT(*) FROM discoveries").fetchone()[0])
    merge_databases(str(coordinator), [str(worker)])
    with connect(coordinator) as db:
        after = (db.execute("SELECT COUNT(*) FROM observations").fetchone()[0],
                 db.execute("SELECT COUNT(*) FROM discoveries").fetchone()[0])
        assert db.execute("SELECT decision FROM domains WHERE domain='one.gr'").fetchone()[0] == "greek"
    assert before == after == (1, 1)


def test_merge_keeps_newest_homepage_and_pending_frontier(tmp_path):
    """Older worker snapshots cannot overwrite fresher checks or lose queued domains."""
    main, worker = tmp_path / "main.db", tmp_path / "worker.db"
    a = connect(main)
    save_observation(a, candidate("repeat.gr"))
    save_observation(a, homepage("repeat.gr", "Ελληνική σελίδα", "2026-12-04T12:00:00+00:00"))
    a.commit()
    a.close()
    b = connect(worker)
    save_observation(b, candidate("repeat.gr"))
    save_observation(b, homepage("repeat.gr", "English language", "2026-12-04T10:00:00+00:00"))
    save_observation(b, candidate("unvisited.gr", "directory.gr"))
    b.commit()
    b.close()
    merge_databases(str(main), [str(worker)])
    db = connect(main)
    assert db.execute("SELECT decision FROM domains WHERE domain='repeat.gr'").fetchone()[0] == "greek"
    assert db.execute("SELECT status FROM frontier WHERE domain='repeat.gr'").fetchone()[0] == "done"
    assert db.execute("SELECT status FROM frontier WHERE domain='unvisited.gr'").fetchone()[0] == "pending"
    db.close()


def test_merge_rejects_self_and_missing_files(tmp_path):
    """A typo must not silently create an empty fake worker database."""
    main = tmp_path / "main.db"
    connect(main).close()
    with pytest.raises(ValueError):
        merge_databases(str(main), [str(main)])
    with pytest.raises(FileNotFoundError):
        merge_databases(str(main), [str(tmp_path / "missing.db")])
    assert not (tmp_path / "missing.db").exists()


def test_handoffs_only_transfer_the_named_workers_ownership(tmp_path):
    """JSONL handoffs preserve source URLs and balanced eligibility across machines."""
    source, receiver = tmp_path / "source.db", tmp_path / "receiver.db"
    domains = [f"example{i}.gr" for i in range(50)]
    db = connect(source)
    for name in domains:
        save_observation(db, candidate(name, "public-directory.gr", eligible=False))
    db.commit()
    db.close()
    result = export_handoffs(str(source), 1, 2, tmp_path / "handoffs")
    imported = import_handoffs(str(receiver), [result["jsonl"]], 1, 2)
    expected = {d for d in domains if shard_of(d, 2) == 1}
    assert imported["new_candidates"] == len(expected)
    db = connect(receiver)
    rows = list(db.execute("SELECT domain,balanced_ok,source_domain FROM frontier"))
    assert {r["domain"] for r in rows} == expected
    assert all(r["balanced_ok"] == 0 and r["source_domain"] == "public-directory.gr" for r in rows)
    db.close()
    imported_again = import_handoffs(str(receiver), [result["jsonl"]], 1, 2)
    assert imported_again["existing_candidates"] == len(expected)
    with pytest.raises(ValueError):
        import_handoffs(str(receiver), [result["jsonl"]], 0, 2)


def test_snapshot_contains_consistent_research_database_not_scrapy_caches(tmp_path):
    """A stopped worker exports the DB safely without including JOBDIR or logs."""
    dbpath = tmp_path / "worker.sqlite3"
    db = connect(dbpath)
    save_observation(db, candidate("snapshot.gr"))
    db.commit()
    db.close()
    result = snapshot(str(dbpath), "first-worker", tmp_path / "backups")
    with zipfile.ZipFile(result) as archive:
        assert "output/crawl.sqlite3" in archive.namelist()
        assert not any("jobs/" in p or "logs/" in p for p in archive.namelist())
        assert json.loads(archive.read("snapshot-manifest.json"))["name"] == "first-worker"
    with pytest.raises(FileExistsError):
        snapshot(str(dbpath), "first-worker", tmp_path / "backups")


def test_reapplying_skip_policy_works_with_existing_skipped_domain(tmp_path):
    """Regression: a second run may encounter a previously skipped domain."""
    db = connect(tmp_path / "policy.db")
    save_observation(db, candidate("threads.net", "example.gr"))
    policy = {"skip_domains": ["threads.net"]}
    assert sync_policy(db, policy, "first")["skipped"] == 1
    assert sync_policy(db, policy, "second")["skipped"] == 0
    assert db.execute("SELECT skip_reason FROM frontier").fetchone()[0] == "excluded_domain:threads.net"
    db.close()


def test_startup_reserves_domain_budget_for_new_discoveries(tmp_path):
    """A backlog cannot starve same-run discoveries of all domain-check slots."""
    scrapy = pytest.importorskip("scrapy")
    from greekcrawler.spiders.web import GreekWebSpider

    path = tmp_path / "db.sqlite3"
    db = connect(path)
    for n in range(20):
        save_observation(db, candidate(f"known{n}.gr", "hub.gr"))
    db.commit()
    db.close()
    seeds = tmp_path / "seeds.txt"
    seeds.write_text("", encoding="utf-8")
    spider = GreekWebSpider(seeds=str(seeds), mode="balanced")
    spider.limits = {**spider.limits, "max_domains": 10}
    spider.crawler = SimpleNamespace(settings={"HELLAS_DB": str(path)})
    produced = asyncio.run(_collect(spider))
    scheduled = [obj for obj in produced if isinstance(obj, scrapy.Request)]
    assert len(scheduled) == 7
    assert spider.domain_count == 7
    assert len(list(spider._discover("https://fresh.gr/", None, "hyperlink", 1,
                                    balanced_ok=True))) >= 2
    assert spider.domain_count == 8


async def _collect(spider):
    """Run the async spider start stream without network I/O."""
    return [result async for result in spider.start()]


def test_two_worker_databases_have_separate_crawl_artifact_workspaces(tmp_path, monkeypatch):
    """Two local crawlers may keep independent reports and JOBDIRs on one machine."""
    import greekcrawler.config as config
    monkeypatch.setattr(config, "PROJECT_ROOT", tmp_path)
    primary = tmp_path / "output" / "crawl.sqlite3"
    worker = tmp_path / "output" / "worker1.sqlite3"
    another = tmp_path / "other" / "worker1.sqlite3"
    assert config.workspace_for_db(primary, primary) == tmp_path / "output"
    assert config.workspace_for_db(worker, primary) != config.workspace_for_db(another, primary)
    assert "workers" in config.workspace_for_db(worker, primary).parts


def test_submission_freeze_rejects_changed_domain_membership(tmp_path, monkeypatch):
    """A different list with the same N cannot silently reuse the old random sample."""
    import greekcrawler.collaboration as collaboration
    from greekcrawler.results import draw_sample, score_sample

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(collaboration, "PROJECT_ROOT", tmp_path)
    db_path = tmp_path / "output" / "crawl.sqlite3"
    db = connect(db_path)
    good = "Μια πραγματικά ελληνική σελίδα"
    for name in ("alpha.gr", "beta.gr"):
        save_observation(db, candidate(name))
        save_observation(db, homepage(name, good, "2026-12-04T10:00:00+00:00"))
    db.commit()
    db.close()
    sample_dir = tmp_path / "output" / "sample"
    draw_sample(str(db_path), str(sample_dir), seed=12, size=2)
    selected = [json.loads(x) for x in (sample_dir / "sample.jsonl").read_text().splitlines()]
    with (sample_dir / "audit.jsonl").open("w", encoding="utf-8") as file:
        for item in selected:
            record = {"domain": item["domain"], "live_status": 200,
                      "text": good, "decision": "greek", "reason": "checked_homepage"}
            file.write(json.dumps(record, ensure_ascii=False) + "\n")
    score_sample(str(sample_dir), str(sample_dir / "audit.jsonl"))
    result = collaboration.prepare_submission(str(db_path), tmp_path / "submission")
    assert result["accepted_domains"] == 2
    db = connect(db_path)
    # Replace beta with gamma; N remains two but the accepted list has changed.
    save_observation(db, homepage("beta.gr", "English only", "2026-12-04T11:00:00+00:00"))
    save_observation(db, homepage("gamma.gr", good, "2026-12-04T11:00:00+00:00"))
    db.commit()
    db.close()
    with pytest.raises(ValueError, match="stale"):
        collaboration.prepare_submission(str(db_path), tmp_path / "submission")
