# Operations — installation, crawling, collaboration and submission

These commands describe the **reduced experimental branch**. Run from the project root on Linux, using a unique job/campaign name for each new run. Details behind the commands are in [Technical reference](ARCHITECTURE.md); a short conceptual explanation is in [Project overview](PROJECT_OVERVIEW.md).

## Contents

1. [Install and inspect](#1-install-and-inspect)
2. [Run each crawl mode](#2-run-each-crawl-mode)
3. [Pending verification, recovery and continuous jobs](#3-pending-verification-recovery-and-continuous-jobs)
4. [Import external candidates](#4-import-external-candidates)
5. [Launch a multi-worker campaign](#5-launch-a-multi-worker-campaign)
6. [Monitor, stop and manage disk](#6-monitor-stop-and-manage-disk)
7. [Snapshot and merge independent databases](#7-snapshot-and-merge-independent-databases)
8. [Two-machine overnight work without overlap](#8-two-machine-overnight-work-without-overlap)
9. [Audit, score and final submission](#9-audit-score-and-final-submission)
10. [Troubleshooting](#10-troubleshooting)

## 1. Install and inspect

```bash
git clone https://github.com/georgeVlc/greek-website-crawler.git
cd greek-website-crawler
uv sync --locked
# Use an actual contact email address before any network crawling.
export HELLAS_USER_AGENT='GreekAcademicBot/0.1 (+mailto:YOUR_REAL_EMAIL@example.com)'
uv run --locked hellas --help
uv run --locked hellas crawl --help
uv run --locked hellas doctor
```

For tests, install the dev group if your environment does not already provide it:

```bash
uv sync --locked --group dev
uv run --locked python -m pytest -q
```

For the PDF report command, install the optional report dependency (`uv sync --locked --extra report`); `--all-extras` installs the optional analysis/notebook tools too. `uv run --locked hellas demo` exercises the four offline HTML fixtures (no network) and writes to `output/demo/`, not the live coordinator.

The default database is **`output/crawl.sqlite3`**. Every command supporting `--db PATH` can operate on another database. **Do not run two active crawlers against one database or merge a database while any worker is writing it.** `hellas doctor` opens/migrates the named database; use a read-only SQL connection for nonintrusive inspection of a truly live coordinator.

## 2. Run each crawl mode

All four modes use the *same* homepage acceptance rule. The budgets are **per bounded job**, not per campaign or lifetime. Replace the unique `--job` names when repeating a run.

| Mode | Homepage domain cap | Scheduled request cap | Depth | Intended use |
| --- | ---: | ---: | ---: | --- |
| `focused` | 12 | 180 | 2 | Trial from seed URLs; saves outbound candidates without following them |
| `balanced` | 450 | 2,400 | 3 | Conservative discovery and homepage checks |
| `targeted` | 650 | 2,500 | 2 | Greek hints plus source-productivity promotion |
| `broad` | 2,500 | 8,000 | 4 | Wide external exploration; expensive |

```bash
# Focused smoke test: use a small seed file; it does not resume saved frontier
uv run --locked hellas crawl --mode focused \
  --seeds seeds/start_urls.txt --db output/focused-pilot.sqlite3 --job focused-001

# Standard discovery (durable frontier + seeds)
uv run --locked hellas crawl --mode balanced --job balanced-001

# High-yield, Greek-hinted exploration
uv run --locked hellas crawl --mode targeted --job targeted-001

# Broad exploratory job; can generate many new candidates
uv run --locked hellas crawl --mode broad --job broad-001

# Optional source emphasis for a targeted experiment
uv run --locked hellas crawl --mode targeted \
  --focus-sources hamogelo.gr,apdattikis.gov.gr --job source-trial-001
```

The default seed file is `seeds/start_urls.txt`. A **small** `--seeds` file may contain deep directory URLs, which are fetched separately from the site's homepage. Do not feed the entire 260,867-domain Common Crawl seed file directly to `--seeds` for repeated discovery; import it once into the frontier as in §4.

## 3. Pending verification, recovery and continuous jobs

```bash
# Check previously discovered pending domains: no new links or sitemap discovery
uv run --locked hellas crawl --mode balanced --verify-only \
  --verify-pool all --max-domains 450 --job verify-001

# Limit verification to balanced-hinted or broad-only pending cohorts
uv run --locked hellas crawl --mode balanced --verify-only \
  --verify-pool balanced --max-domains 100 --job verify-balanced-001
uv run --locked hellas crawl --mode balanced --verify-only \
  --verify-pool broad-only --max-domains 100 --job verify-broad-001

# Explicit, bounded recovery of failed or due-cooldown homepages
uv run --locked hellas crawl --mode balanced --recover redirects \
  --max-domains 50 --job recover-redirects-001
uv run --locked hellas crawl --mode balanced --recover down \
  --max-domains 50 --job recover-down-001
uv run --locked hellas crawl --mode balanced --recover cooldowns \
  --max-domains 50 --job recover-cooldowns-001

# Sequential bounded discovery jobs until Ctrl+C; new job ID each batch
uv run --locked hellas crawl --mode targeted --continuous --job continuous-targeted
```

`--verify-only` chooses **strictly pending** candidates, not cooling-down ones. `--recover` needs `--max-domains` in `1..450`; it cannot be combined with `--verify-only` or `--continuous`. An expired cooldown may also be scheduled by an ordinary non-verification crawl. Ctrl+C once initiates graceful Scrapy shutdown and flushes completed SQLite observations. Per-job `JOBDIR` files help resume interrupted *named* jobs; only SQLite carries a candidate forward to a different job.

## 4. Import external candidates

Import with all other coordinator-changing processes stopped. This is a **database write** but makes no HTTP requests. Create a snapshot before adding candidates to an existing important coordinator.

```bash
# Create a fresh independent CC coordinator, preserving first-discovery provenance.
test ! -e output/cc-cohort.sqlite3
uv run --locked python scripts/ingest_candidates.py \
  seeds/commoncrawl-gr-2026.txt \
  --db output/cc-cohort.sqlite3 \
  --source-url https://commoncrawl.org/blog/host--and-domain-level-web-graphs-september-october-and-november-2026 \
  --method dataset-commoncrawl-graph \
  --run-id cc-graph-import

uv run --locked hellas doctor --db output/cc-cohort.sqlite3
uv run --locked hellas status --db output/cc-cohort.sqlite3
```

The checked-in Common Crawl candidate list was generated from a November 2026 domain graph, selecting `.gr`/`.ελ` domains and excluding a historical reference snapshot; **it is not a set of already-accepted Greek websites**. The extractor runs offline on the downloaded gzip graph:

```bash
uv run --locked python scripts/harvest_cc_graph.py \
  downloads/cc-main-2026-sep-oct-nov-domain-vertices.txt.gz \
  --exclude-db output/reference-frozen.sqlite3 \
  -o seeds/commoncrawl-gr-2026.txt \
  --pilot-output seeds/commoncrawl-gr-2026-pilot.txt --pilot-size 30
```

Use the existing checked-in seed file unless intentionally rebuilding it; the large graph gzip is not included in Git. For old OSM website tags, `scripts/harvest_osm_websites.py` needs the optional `osmium` package and a local OSM PBF. It is an acquisition tool, not a crawler. The extracted list can be passed to `scripts/ingest_candidates.py` with accurate `--source-url`, `--method` and `--run-id`.

To exclude all domains already in a **frozen, separate** reference database, the CC worktree supports a dry-run/backup-backed cleanup and an opt-in crawl guard:

```bash
uv run --locked python scripts/deduplicate_cc_pending.py \
  --cc-db output/cc-cohort.sqlite3 \
  --reference-db output/reference-frozen.sqlite3

# Only after previewing and stopping crawls:
uv run --locked python scripts/deduplicate_cc_pending.py \
  --cc-db output/cc-cohort.sqlite3 \
  --reference-db output/reference-frozen.sqlite3 --apply \
  --backup output/cc-pre-dedup.sqlite3
```

The helper preserves already-checked CC outcomes. Add `--exclude-known-db output/reference-frozen.sqlite3` to **every** future discovery/verification job to prevent new overlap. Do not use the active coordinator itself as its reference, or you'll exclude its entire frontier.

## 5. Launch a multi-worker campaign

`overnight_campaign.py` coordinates independent local worker SQLite files. Every round snapshots the stopped coordinator, starts one worker process per hash partition (`0/N` … `N-1/N`), runs that worker's bounded discovery and verification jobs in sequence, snapshots worker files, then merges them into the coordinator **after all workers stop**. It checks SQLite integrity before/after merging, maintains `rounds.csv`, and prunes old **confirmed-merged** rounds.

```bash
# Example: a bounded, two-worker discovery + verification campaign
export HELLAS_USER_AGENT='GreekAcademicBot/0.1 (+mailto:YOUR_REAL_EMAIL@example.com)'
python3 -u scripts/overnight_campaign.py \
  --campaign cc-test-001 \
  --coordinator output/cc-cohort.sqlite3 \
  --workers 2 \
  --discovery-jobs 2 --verify-jobs 2 --verify-budget 450 \
  --mode targeted --broad-every 0 \
  --retain-merged-rounds 1 --min-free-gb 24 \
  --rounds 4
```

To run verification only, use `--discovery-jobs 0`. To exclude a frozen baseline, add `--exclude-known-db output/reference-frozen.sqlite3`. To make the final discovery job broad every fourth round, use `--broad-every 4`. `--rounds 0` repeats indefinitely until stopped; choose bounded rounds before final submission. Use `--dry-run` to inspect the plan; it makes no HTTP requests or project files. Set the User-Agent **inside** a `tmux` session if using one.

**Important:** this runner uses a single per-checkout lock; you cannot run two copies simultaneously in one checkout. Use a separate Git worktree for concurrent *independent* campaigns, or stop the existing campaign. A worktree has different `output/` data and lock, but it does not provide global per-domain rate coordination. Never launch `--workers 2` on *both* machines from the same snapshot: both will fetch partitions `0/2` and `1/2`.

## 6. Monitor, stop and manage disk

```bash
# Change this name to the running campaign's --campaign
CAMPAIGN=cc-test-001
pgrep -af 'overnight_campaign.py|hellas crawl'
tail -n 10 "output/campaigns/$CAMPAIGN/rounds.csv"
find "output/campaigns/$CAMPAIGN" -name '*.log' -type f \
  -printf '%T@ %p\n' 2>/dev/null | sort -nr | head -8
df -h .
```

Use this watcher to see current homepage decisions (re-discovers log filenames when rounds rotate):

```bash
CAMPAIGN=cc-test-001
watch -n 5 "
  echo '--- RECENT EVENTS ---'
  find output/campaigns/$CAMPAIGN -type f -name '*.log' -printf '%T@ %p\\n' 2>/dev/null \\
    | sort -nr | head -3 | cut -d' ' -f2- \\
    | while IFS= read -r f; do
      echo \"== \$f ==\"
      grep -E '\\[(ACCEPT|REJECT|DOWN|BLOCKED|COOLDOWN|FINISH|MEASURE)\\]' \"\$f\" 2>/dev/null | tail -10
    done
  echo '--- FREE SPACE ---'; df -h . | tail -1
"
```

`[ACCEPT]` counts in a running job are **not** necessarily net-new unique domains; use `[MEASURE] net new Greek` per job and `rounds.csv` after coordinator merges. Old log files may disappear when `--retain-merged-rounds 1` deletes confirmed-merged rounds; this doesn't mean the database was deleted. Stop the campaign through its controlling terminal/tmux using **Ctrl+C once** and allow children to exit and a final merge to finish. Never use `kill -9` during merges; keep failed/unmerged worker databases intact. `--min-free-gb` checks **between** rounds, not continuously. During large campaigns, check disk space often and retain a backup outside round-pruning paths.

## 7. Snapshot and merge independent databases

Only merge stopped, consistent source databases. Every snapshot ZIP stores the database internally as `output/crawl.sqlite3`, **even if** its original path is `output/cc-cohort.sqlite3`. The reported ZIP location may be `output/workers/<workspace>/backups/` for non-default databases; always use the path printed by `hellas snapshot`.

```bash
# Capture a frozen source (on the machine that owns it):
uv run --locked hellas doctor --db output/cc-cohort.sqlite3
uv run --locked hellas snapshot --db output/cc-cohort.sqlite3 \
  --name cc-handoff-unique-001
# Verify the printed archive path with: unzip -tq /actual/path/to/snapshot.zip
```

After transfer, compare SHA-256 checksums. On the main machine, **work in a new directory**, not on the original coordinator:

```bash
mkdir -p output/final-merge

# Replace these paths with your three verified ZIP files.
ORIG_ZIP=/absolute/path/to/original-snapshot.zip
CC_ZIP=/absolute/path/to/commoncrawl-snapshot.zip
SOURCE_B_ZIP=/absolute/path/to/contributor-b-snapshot.zip

for file in "$ORIG_ZIP" "$CC_ZIP" "$SOURCE_B_ZIP"; do
  test -s "$file" || exit 1
  unzip -tq "$file" || exit 1
done

test ! -e output/final-merge/merged.sqlite3 || exit 1
unzip -p "$ORIG_ZIP" output/crawl.sqlite3 > output/final-merge/original.sqlite3
unzip -p "$CC_ZIP" output/crawl.sqlite3 > output/final-merge/commoncrawl.sqlite3
unzip -p "$SOURCE_B_ZIP" output/crawl.sqlite3 > output/final-merge/contributor-b.sqlite3

for db in original commoncrawl contributor-b; do
  uv run --locked hellas doctor --db "output/final-merge/$db.sqlite3" || exit 1
done

cp output/final-merge/original.sqlite3 output/final-merge/merged.sqlite3
uv run --locked hellas merge --db output/final-merge/merged.sqlite3 \
  output/final-merge/commoncrawl.sqlite3 \
  output/final-merge/contributor-b.sqlite3
uv run --locked hellas doctor --db output/final-merge/merged.sqlite3
uv run --locked hellas status --db output/final-merge/merged.sqlite3
```

The merge combines pending candidates, discoveries, observations and policy events; overlapping homepage decisions are resolved by latest `checked_at`, so the post-merge accepted count can differ from a simple union of accepted lists. **Do not report N until you inspect the merged coordinator.** Keep all source ZIPs and databases. If final submission commands require the default coordinator, replace `output/crawl.sqlite3` **only after stopping all crawls and preserving an immutable pre-replacement snapshot**.

## 8. Two-machine overnight work without overlap

Both machines must start from the **same frozen merged database**, with matching code/config and a shared *global* partition denominator. Do not run two independent orchestrators, each with a full `--workers 2` pool.

```bash
# Machine A: restore that exact merged backup to a local, separate DB
uv run --locked hellas crawl --mode targeted --continuous \
  --worker 0/2 --db output/overnight-a.sqlite3 --job overnight-a

# Machine B: same frozen baseline restored to its local, separate DB
uv run --locked hellas crawl --mode targeted --continuous \
  --worker 1/2 --db output/overnight-b.sqlite3 --job overnight-b
```

These are **examples of the crawl command only**: each named database must already be initialized by extracting the frozen baseline, and must not also be in use by another process. A worker records cross-partition discovered domains but only requests homepages it owns. After both stop, snapshot both and merge into a new copy of the pre-overnight baseline. The continuous loop doesn't automatically perform a cross-machine merge or extra verification-only passes; schedule those separately if needed. If running three workers per machine, the six global owners must be `0/6,1/6,2/6` and `3/6,4/6,5/6` with distinct worker databases; the current campaign runner does **not** support a global worker-index offset.

## 9. Audit, score and final submission

Do these on the **stopped final merged coordinator**, not on an old checkpoint. First inspect and export:

```bash
uv run --locked hellas doctor --db output/crawl.sqlite3
uv run --locked hellas status --db output/crawl.sqlite3
uv run --locked hellas export --db output/crawl.sqlite3
uv run --locked hellas analyze --db output/crawl.sqlite3
```

Then freeze the accepted list's random sample (200 domains, fixed seed from `config/project.yaml`) and live-audit it:

```bash
uv run --locked hellas sample --db output/crawl.sqlite3
uv run --locked hellas audit --db output/crawl.sqlite3
uv run --locked hellas score --db output/crawl.sqlite3
```

Do **not** interpret a successful `sample` command as an audit. Run `score` only after a **successful** audit, and rerun all three if accepted-list membership changes. `hellas audit` uses physical JSONL records correctly, so Unicode separators inside archived page text are not interpreted as extra lines. The reported `k/n` estimates live-recheck consistency, not a separate human review. The calculation is `p=k/n`, `P=N*p`, `Score=(0.75*N+0.25*P)*p`.

```bash
uv run --locked hellas prepare-submission --db output/crawl.sqlite3
# Optional PDF, after: uv sync --locked --extra report
uv run --locked hellas report --db output/crawl.sqlite3 \
  --team 'Contributor A,Contributor B' \
  --github https://github.com/georgeVlc/greek-website-crawler
```

`prepare-submission` deliberately requires the configured **default** merged coordinator and checks that sampling and scoring evidence matches its accepted-list hash. It copies final review evidence to `submission/`, which should be inspected before committing. Verify the PDF page count yourself. Source ZIPs, large datasets and SQLite databases remain outside Git.

## 10. Troubleshooting

| Symptom | Interpretation / safe next action |
| --- | --- |
| `Snapshot saved:` under `output/workers/.../backups/` | Expected for a non-default `--db`; use the printed path |
| `[DNS]` / `[TLS]` | Resolution/certificate problem; homepage fallbacks and cooldown policy apply; do not disable certificate checks |
| `[COOLDOWN]` | Temporary failure; not a non-Greek classification; `--verify-only` doesn't retry it |
| `[DOWN] redirect_cross_domain` | Website redirects to another registrable domain; conservative crawler refuses to follow |
| `[BLOCKED]` | HTTP 401/403 or robots denial; don't bypass access restrictions |
| `[MEASURE] net new Greek=...` | Difference within a worker job; compare final `rounds.csv` after merge |
| Old logs disappear | Automatic retention pruned a **previously merged** round |
| `tail: file inaccessible` | A log viewer followed a deleted round; rediscover the latest filenames |
| `database is locked` | Stop concurrent writers or active merges; do not copy live WAL files by hand |
| `ModuleNotFoundError: scripts` in tests | Run `uv run --locked python -m pytest -q`; experimental branch also sets pytest `pythonpath` |
| `sample.jsonl` decode error | Verify audit JSONL fix present, don't rewrite live SQLite; physical LF-delimited records must be parsed |
| Free disk near the campaign threshold | Stop starting new rounds; keep snapshots outside pruned paths; never delete active worker state |
| Need additional details | Full uncensored Scrapy logs and `analysis/runs/*.json` under database-specific output workspace |

For all HTTP details, frontier statuses and log-message meanings, consult [Technical reference](ARCHITECTURE.md).
