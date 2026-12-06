# Automatic three-worker Greek crawler campaign

Based on the uploaded source and your installed redirect-recovery patch. This script **orchestrates the existing `hellas` CLI**; it does not change the crawler's HTTP, robots, domain ownership, or Greek-word logic.

## Install once

From the repository root, copy `scripts/overnight_campaign.py` into your project's `scripts/` directory. It requires Python 3.10+ and Linux/macOS (`fcntl` is used for single-campaign locking). Your original Scrapy/uv environment should already work.

Set a real contact-bearing user agent before crawling:

```bash
export HELLAS_USER_AGENT='GreekAcademicBot/0.1 (+mailto:YOUR_REAL_EMAIL@example.com)'
uv run --locked hellas doctor
```

**Do not run other crawlers, audit, merges or candidate imports against `output/crawl.sqlite3` while the campaign is active.** The script locks out another copy of itself, not unrelated manual commands. Keep `seconds_per_domain: 1.25` and `ROBOTSTXT_OBEY=True`.

## Preview the commands (no HTTP or files created)

```bash
python3 scripts/overnight_campaign.py --dry-run \
  --campaign osm-plan --workers 3 --discovery-jobs 3 \
  --verify-jobs 1 --verify-budget 450 --broad-every 4
```

## Start a real campaign

Use `tmux` so closing the terminal does not terminate your multi-day process:

```bash
# If tmux is installed:
tmux new -s hellas-night
# In that tmux session:
export HELLAS_USER_AGENT='GreekAcademicBot/0.1 (+mailto:YOUR_REAL_EMAIL@example.com)'
python3 -u scripts/overnight_campaign.py \
  --campaign osm-night-01 \
  --workers 3 \
  --discovery-jobs 3 --verify-jobs 1 \
  --verify-budget 450 \
  --mode targeted \
  --broad-every 4 \
  --rounds 0
```

Detach tmux with **Ctrl+B, then D**. Reattach with `tmux attach -t hellas-night`. To stop, attach and press **Ctrl+C once**, then allow the current Scrapy processes to shut down. The script merges completed partial worker results before exiting (unless a command failed). No force-kill or SIGKILL.

Use a new campaign ID each time; the program refuses to overwrite an existing campaign directory. Each round creates one coordinator baseline ZIP, three brand-new worker DBs, and unique per-worker per-job IDs.

## Work pattern

Each worker (0/3, 1/3, 2/3) does **three `targeted` discovery jobs followed by one `--verify-only --verify-pool all` job**. These four jobs run sequentially within a worker, while the three workers operate concurrently. Every 4th round, its final discovery job uses `broad` mode. Each verification job can check at most 450 pending domains, respecting its partition.

At the end of each round the script:
1. Waits for every worker to stop.
2. Takes a transactionally consistent `hellas snapshot` of each worker.
3. Extracts database-only copies from these snapshots.
4. Calls `hellas merge --db output/crawl.sqlite3 ...` on the stopped copies.
5. Calls `hellas doctor`, reports new candidates and accepted Greek sites.
6. Creates a **fresh identical baseline from the merged coordinator** for the next round.

This handoff is important: cross-worker discoveries do not become visible to their correct owners until the next round. The script does not use `--continuous`, since that would prevent the targeted verification/merge phases.

## OSM-specific notes

Your 2,000 OSM candidates are already in the coordinator frontier. **Do not pass `seeds/osm-greece.txt` as `--seeds`**; that would repeatedly reread bulk candidates as seed pages. The script uses the usual small curated seed file configured in `config/project.yaml` unless `--seeds` is set to a SMALL directory hub list. To verify both Greek-hinted and other pending candidates it uses `--verify-pool all`.

`--verify-only` does **not** retry still-in-cooldown domains. It deliberately checks only pending records. Separate `--recover cooldowns` jobs may be run after pausing and merging the campaign; do not interleave unrelated workers against the coordinator.

## Monitoring

The main console prints job starts/finishes, `[MEASURE]` summaries, and per-round gains. Detailed output is in:

- `output/campaigns/<campaign>/round-0001/logs/*.log`
- `output/campaigns/<campaign>/round-0001/manifest.json`
- `output/campaigns/<campaign>/rounds.csv`
- Standard CLI `output/workers/.../logs/` and `analysis/runs/`
- `output/backups/<campaign>-r0001-baseline.zip`

For example:

```bash
column -s, -t < output/campaigns/osm-night-01/rounds.csv
uv run --locked hellas status --db output/crawl.sqlite3
```

`status` on the coordinator shows only the **last completed merge**, not work still running in the worker DBs.

## Tuning

- `--discovery-jobs 2`: faster merge / faster cross-worker handoffs.
- `--verify-jobs 2`: clear a large imported backlog faster.
- `--mode balanced`: more conservative discovery.
- `--mode broad`: broad discovery every job, often expensive with poor yield.
- `--broad-every 0`: disable periodic broad jobs (default).
- `--rounds 3`: stop automatically after three merged rounds; zero repeats indefinitely.
- `--between-jobs 3`: preserve an inter-job pause beyond normal per-domain delays.
- `--idle-seconds 600`: when the frontier is empty and a round finds no new candidates/accepted sites, slow down instead of hammering the same seed hubs.
- `--min-free-gb 3`: refuse to start another round with under 3 GiB free disk space. Larger buffers are sensible for huge snapshots.

You can also run a shorter two-round pilot first:

```bash
python3 -u scripts/overnight_campaign.py --campaign osm-pilot-01 \
  --workers 3 --discovery-jobs 2 --verify-jobs 1 \
  --verify-budget 450 --rounds 2
```

## Crash or failed worker

If a job unexpectedly fails, the script requests graceful shutdown of the other workers, marks that round `failed_before_merge` and **does not automatically merge it**. It retains all worker database paths in `output/campaigns/<campaign>/round-NNNN/`. Do not start a second campaign until confirming there are no old crawler processes. After checking `PRAGMA quick_check` or `hellas doctor` for each stopped worker, you can recover its partial results by merging those worker DBs manually (or snapshotting them first), then start a *new* campaign ID from the resulting coordinator. Merging existing snapshots twice is designed to be idempotent, but avoid rewriting a live database.

```bash
# Example ONLY for a stopped and inspected failed round:
uv run --locked hellas snapshot --name before-manual-salvage
uv run --locked hellas merge --db output/crawl.sqlite3 \
  output/campaigns/osm-night-01/round-0002/worker-0.sqlite3 \
  output/campaigns/osm-night-01/round-0002/worker-1.sqlite3 \
  output/campaigns/osm-night-01/round-0002/worker-2.sqlite3
uv run --locked hellas doctor
```

**Disk caution:** Multi-day campaigns retain multiple full SQLite snapshots, worker databases and logs. Monitor `df -h` and `du -sh output/campaigns output/backups output/workers`. Archive/delete older *fully merged* rounds only after verifying a newer coordinator backup; do not delete the live round.

## Finishing

After the campaign fully stops and merges:

```bash
uv run --locked hellas doctor
uv run --locked hellas status
uv run --locked hellas export
uv run --locked hellas sample
uv run --locked hellas audit
uv run --locked hellas score
uv run --locked hellas snapshot --name final-after-overnight
```

Any new accepted domains invalidate the old 4,575-domain sample fingerprint. Always sample and audit from the final merged database; avoid treating a stale score as your submission score.
