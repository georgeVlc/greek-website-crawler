# source-diverse balanced replay patch

This **additive patch** fixes a scheduling bottleneck; it does not change the homepage
Greek-word rule, SQLite records, robots compliance, cooldowns or shards.

## Why

All 461 domains first discovered via secaplas.gr (173), pac.gr (111),
synddel.gr (97) and sekee.gr (80) are balanced-eligible yet stayed pending.
Previously the crawler globally ranked eligible candidates and scheduled only
70% of the mode's domain cap from that ranked list. Heavy sources could
monopolize slots; source diversity was missing.

## Changes

- pending candidates are still globally scored from smoothed observed source yield,
  discovery method and configured source penalties.
- regular startup is **source-diverse**: initially allow 20 domains per source;
  if too few sources exist, fill remaining slots rather than wasting capacity.
- optional `--focus-sources` reserves 75% of the startup slots equally among named
  first-discovery sources. This is a one-job experiment, not a global blacklist,
  seed replacement or persistent database change.
- the candidate selector examines the full ready eligible pool, rather than only
  the global top 3 × mode domain cap. This matters when source groups rank lower.
- selected and focused counts are written in the crawl log as `[FRONTIER-PLAN]`.
- the spider still reserves the other 30% of its domain budget for NEW discoveries.

## Install in the project root (after taking a backup)

```bash
uv run hellas snapshot --name before-source-priority
unzip -o ~/Downloads/greek-crawler-source-priority-patch.zip -d .
uv run pytest -v
uv run hellas doctor
```

## Run the four directory experiment

```bash
uv run hellas crawl --mode balanced --job directories-focused-01 \
  --focus-sources secaplas.gr,pac.gr,synddel.gr,sekee.gr
uv run hellas analyze
cat output/analysis/runs/directories-focused-01.md
```

At `max_domains=450`, the startup quota is ~315 domains, minus any seed
homepages scheduled at startup. About 75% of the remaining slots are reserved
for the four named source cohorts, up to 80 each. Existing pending candidates
are still subject to the same robots, cooldown, domain ownership and request
limits as before.

A run's accepted totals include other discoveries and do not by themselves
measure the yield of the four sources. Read per-source checked/Greek counts
in `output/analysis/crawl_analysis.md` after the run. For exact run-specific
attribution, inspect the `observations` table, not a first-discovery cohort total.

## Configuration

`config/project.yaml` now has `frontier.startup_source_cap`,
`frontier.focus_source_fraction`, and `frontier.focus_source_cap`. Only change
these if the team agrees on the next experiment. Do not edit the DB manually.

## Rollback

The patch is only 6 files, no schema migration or new dependencies. If you
wish to rollback, revert the patch commit in Git, leaving the database intact.
Use a new job name on the next experiment.
