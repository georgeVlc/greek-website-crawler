# Greek website crawler — overnight campaign orchestrator

Copy `scripts/overnight_campaign.py` into your crawler project's `scripts/` directory.

## Quick start

```bash
export HELLAS_USER_AGENT='GreekAcademicBot/0.1 (+mailto:YOUR_REAL_EMAIL@example.com)'
uv run --locked hellas doctor
python3 scripts/overnight_campaign.py --dry-run --campaign trial-plan
python3 -u scripts/overnight_campaign.py \
  --campaign osm-night-01 --workers 3 \
  --mode targeted --discovery-jobs 3 \
  --verify-jobs 1 --verify-budget 450 \
  --broad-every 4 --rounds 0
```

This orchestrates 3 concurrent workers, each performing 3 bounded discovery jobs and one pure verification job, then snapshots, merges, and redistributes the merged coordinator to 3 fresh workers. Repeats until graceful Ctrl+C. A unique campaign ID is mandatory for each new run.

Detailed instructions, operation, monitoring, recovery, storage caveats and shutdown: `docs/OVERNIGHT_CAMPAIGN.md`.

The orchestrator uses the existing `hellas` CLI and SQLite backup/merge functions. It does NOT directly modify `src/greekcrawler/` or disable politeness, robots handling, cooldowns, TLS verification, or rate limits.
