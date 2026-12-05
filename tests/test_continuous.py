"""Continuous crawling is an orchestration loop, not an unsafe unlimited spider."""

import signal
from pathlib import Path

import pytest

from greekcrawler import cli


def test_continuous_runs_distinct_jobs_and_stops_cleanly(monkeypatch):
    seen, sleeps = [], []
    monkeypatch.setattr(cli.time, "sleep", lambda seconds: sleeps.append(seconds))

    def batch(job):
        seen.append(job)
        # Mimic Ctrl+C gracefully stopping the active Scrapy batch.
        return len(seen) < 3

    cli.run_continuously(batch=batch, prefix="trial", worker_index=1,
                         workers=2, mode="targeted", pause_seconds=2)
    assert len(seen) == len(set(seen)) == 3
    assert all("trial-w1of2-" in job for job in seen)
    assert seen[0].endswith("-00001")
    assert seen[-1].endswith("-00003")
    assert sleeps == [2, 2]


def test_continuous_handles_ctrl_c_between_batches(monkeypatch, capsys):
    def interrupted(_):
        raise KeyboardInterrupt

    cli.run_continuously(batch=interrupted, prefix="t", worker_index=0,
                         workers=1, mode="balanced")
    assert "stopped after 1 batch(es)" in capsys.readouterr().out


def test_continuous_cli_rejects_verify_only(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)
    with pytest.raises(SystemExit) as exc:
        cli.main(["crawl", "--continuous", "--verify-only"])
    assert exc.value.code == 2


def test_continuous_cli_passes_worker_and_database_separately(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)
    observed = {}

    def fake_run_continuously(**kwargs):
        observed.update(kwargs)
        kwargs["batch"]("batch-w0of2-synthetic-00001")

    def fake_batch(db, work, cfg, **kwargs):
        observed["database"] = db
        observed["workspace"] = work
        observed["batch_args"] = kwargs
        return True

    monkeypatch.setattr(cli, "run_continuously", fake_run_continuously)
    monkeypatch.setattr(cli, "run_crawl_batch", fake_batch)
    cli.main(["crawl", "--mode", "targeted", "--continuous",
              "--worker", "0/2", "--db", str(tmp_path / "worker-0.sqlite3"),
              "--job", "partition-test"])
    assert observed["worker_index"] == 0
    assert observed["workers"] == 2
    assert observed["database"] == str(tmp_path / "worker-0.sqlite3")
    assert "workers" in str(observed["workspace"])
    assert observed["batch_args"]["index"] == 0
    assert observed["batch_args"]["total"] == 2
    assert observed["batch_args"]["job"] == "batch-w0of2-synthetic-00001"
    assert observed["batch_args"]["mode"] == "targeted"


def test_batch_still_finishes_measurement_on_interrupted_spider(monkeypatch, tmp_path):
    from greekcrawler import run_metrics
    calls = []
    monkeypatch.setattr(run_metrics, "start_measurement", lambda *a, **k: tmp_path / "baseline.json")
    monkeypatch.setattr(run_metrics, "finish_measurement", lambda *a, **k: (
        calls.append("report") or {
            "initial_eligible_pending": 8,
            "initial_pending_checked_this_run": 3,
            "homepage_domains_classified_this_run": 2,
            "homepage_domains_cooldown_this_run": 1,
            "initial_pending_accepted_greek": 1,
            "new_accepted_greek_net": 1,
        }))
    monkeypatch.setattr(cli, "run_spider", lambda *a, **k: False)
    result = cli.run_crawl_batch(str(tmp_path / "work.db"), tmp_path, cli.load_config(),
                                 job="partial", mode="targeted", seeds="seeds/start_urls.txt",
                                 index=0, total=2)
    assert result is False
    assert calls == ["report"]


def test_ctrl_c_forwards_one_graceful_sigint_and_drains_logs(monkeypatch, tmp_path):
    """The parent, not the terminal group, signals the Scrapy child once."""
    class Output:
        def __init__(self):
            self.index = 0

        def __iter__(self):
            return self

        def __next__(self):
            self.index += 1
            if self.index == 1:
                raise KeyboardInterrupt
            if self.index == 2:
                return "2026-12-05 [web] INFO: [FINISH] reason=shutdown\\n"
            raise StopIteration

    class Child:
        def __init__(self, *args, **kwargs):
            assert kwargs["start_new_session"] is True
            self.stdout = Output()
            self.signals = []
            children.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def poll(self):
            return None

        def send_signal(self, signum):
            self.signals.append(signum)

        def wait(self):
            return 0

    children = []
    monkeypatch.setattr(cli.subprocess, "Popen", Child)
    cfg = {"project": {"user_agent": "Crawler/0.1 (+mailto:me@example.org)"}}
    assert cli.run_spider("web", cfg, job="stop-safely", workspace=tmp_path) is False
    assert children[0].signals == [signal.SIGINT]
    log = (tmp_path / "logs" / "stop-safely.log").read_text()
    assert "[FINISH]" in log


def test_partitioned_continuous_refuses_coordinator_db(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)
    with pytest.raises(SystemExit) as exc:
        cli.main(["crawl", "--mode", "targeted", "--continuous", "--worker", "0/2"])
    assert exc.value.code == 2


def test_targeted_partition_startups_schedule_disjoint_homepages(tmp_path):
    """Two independent workers may discover the same URLs, but only one owns each homepage."""
    import asyncio
    from types import SimpleNamespace
    import scrapy
    from greekcrawler.storage import connect, save_observation
    from greekcrawler.spiders.web import GreekWebSpider
    from greekcrawler.urls import shard_of

    database = tmp_path / "candidates.db"
    seeds = tmp_path / "empty-seeds.txt"
    seeds.write_text("")
    with connect(database) as db:
        for number in range(60):
            domain = f"part-worker-{number}.gr"
            save_observation(db, {
                "kind": "candidate", "domain": domain, "url": f"https://{domain}/",
                "parent_url": "https://directory.gr/",
                "discovery_method": "hyperlink", "balanced_ok": True,
                "priority": 35, "run_id": "setup",
            })

    def start(index):
        spider = GreekWebSpider(mode="targeted", seeds=str(seeds),
                                shard=index, shards=2)
        spider.crawler = SimpleNamespace(settings={"HELLAS_DB": str(database)})

        async def collect():
            return [item async for item in spider.start()]

        return {r.meta["website"] for r in asyncio.run(collect())
                if isinstance(r, scrapy.Request) and r.meta["kind"] == "homepage"}

    first, second = start(0), start(1)
    assert first and second
    assert first.isdisjoint(second)
    assert first | second == {f"part-worker-{number}.gr" for number in range(60)}
    assert all(shard_of(domain, 2) == 0 for domain in first)
    assert all(shard_of(domain, 2) == 1 for domain in second)
