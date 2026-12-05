# Continuous discovery + partitioned-worker experiment

## Scope

Add `uv run hellas crawl --continuous` to repeat **normal bounded Scrapy jobs** until the user presses Ctrl+C. Every batch gets a unique run ID, log, JOBDIR and before/after comparison. Results are saved in the existing SQLite frontier while a batch runs. The runner asks Scrapy to shut down gracefully and writes the partial batch comparison before stopping. Completed batch JOBDIR queues are deleted to avoid unbounded disk growth; interrupted queues, logs and measurement reports are retained.

Changed files: `src/greekcrawler/cli.py`, `tests/test_continuous.py`. No new dependencies, configuration or SQLite migrations. Reuses all current spider logic.

**Unchanged safety:** robots.txt, 1.25s shared registrable-domain downloader delay, homepage-only Greek decision at >=50%, domain de-duplication, 500/429 behavior, TLS safety and network cooldowns. Each **individual** targeted batch still obeys its configured domain/request caps; continuous repeats batches instead of lifting them. Workers must use distinct SQLite database paths.

## Install

From the project directory, with all crawlers stopped:

```bash
uv run hellas snapshot --name before-continuous-partition-patch
unzip -o ~/Downloads/greek-crawler-continuous-partitions.zip -d .
uv run pytest -q
uv run hellas doctor
```

The offline structural suite passed **105/105 tests** using dependency stand-ins; run real Scrapy tests on the workstation.

## One-worker smoke run (uses the current coordinator database)

```bash
uv run hellas crawl --mode targeted --continuous --job long-targeted
```

Press **Ctrl+C once**. This command uses `--worker 0/1`, so it is **not** a partitioning test. It is the simplest way to verify continuous behavior against the current frontier. A three-second pause separates batches. A new invocation resumes from SQLite under a new unique set of job names.

## Two-worker partition experiment (separate terminals)

**Before starting:** stop every crawler and snapshot your coordinator. Create two SQLite-consistent copies of the coordinator database. Do **not** use plain `cp` on an open WAL-mode SQLite database:

```bash
python - <<'PY'
import sqlite3
from pathlib import Path

src = Path('output/crawl.sqlite3')
for i in (0, 1):
    dst = Path(f'output/partition-worker-{i}.sqlite3')
    if dst.exists():
        raise SystemExit(f'{dst} exists; merge or move it first, do not overwrite')
    with sqlite3.connect(src) as source, sqlite3.connect(dst) as target:
        source.backup(target)
    print('Created', dst)
PY
```

Terminal 1:

```bash
uv run hellas crawl --continuous --mode targeted --worker 0/2 \
  --db output/partition-worker-0.sqlite3 --job partition-test
```

Terminal 2:

```bash
uv run hellas crawl --continuous --mode targeted --worker 1/2 \
  --db output/partition-worker-1.sqlite3 --job partition-test
```

Run for as long as needed, then press Ctrl+C **once in each terminal**. Do not start a second crawler on either database. Each worker verifies only domains whose stable `sha256(registrable-domain) % 2` ownership matches its index. The two processes can coexist, and each has isolated logs, JOBDIRs and reports under `output/workers/...`.

To assert no overlapping homepage **work** across workers (historical observations in the copied database are excluded by run ID):

```bash
uv run python - <<'PY'
import sqlite3
from greekcrawler.urls import shard_of

for i in (0, 1):
    with sqlite3.connect(f'output/partition-worker-{i}.sqlite3') as db:
        domains = {r[0] for r in db.execute(
            "SELECT DISTINCT domain FROM observations "
            "WHERE kind='homepage' AND run_id LIKE ?", (f'partition-test-w{i}of2-%',))}
    wrong = [domain for domain in domains if shard_of(domain, 2) != i]
    print(f'worker {i}/2: {len(domains)} homepage outcome domains; wrong ownership={len(wrong)}')
    assert not wrong, wrong[:10]
PY
```

Merge only **after both workers have stopped**, using the existing idempotent merge mechanism:

```bash
uv run hellas merge --db output/crawl.sqlite3 \
  output/partition-worker-0.sqlite3 output/partition-worker-1.sqlite3
uv run hellas analyze
uv run hellas status
uv run hellas doctor
```

**Important limitation:** if worker 0 discovers a domain owned by worker 1, it records the candidate but does not check it. Worker 1 does not see that new candidate until a handoff or the merged database is used to initialize a new worker pair. This is safe, but it means the two-worker experiment is not a real-time distributed frontier. For another session, first merge as above, then take new worker backups from the updated coordinator. Don't overwrite unmerged worker databases.

## Expected output and limitations

- `[CONTINUOUS] batch=... job=...` for each bounded job.
- `[FINISH]` and `[MEASURE]` after each normal batch.
- A single Ctrl+C triggers Scrapy graceful shutdown, then a final report with the saved observations.
- The CLI rejects partitioned `--continuous` commands that reuse `output/crawl.sqlite3`.
- This mode intentionally cannot be combined with `--verify-only`: the goal is ongoing discovery **and** verification.
- It does not force cooldown retries or ignore robots.txt. Some sites are legitimately unreachable and may remain unverified.
- This is not a hard real-time synchronization protocol; the scheduler refreshes the frontier at the **start of each batch**, and three-second pauses help avoid tight repeated scans.
