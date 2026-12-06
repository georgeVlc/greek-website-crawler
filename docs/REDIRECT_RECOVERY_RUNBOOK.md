# Redirect recovery — three workers, bounded jobs, safe merge

This guide applies to the **patched** crawler, not the original archive. Run from the real project root (where `pyproject.toml` and `uv.lock` are available). Commands use Bash/Linux and your existing installed `uv` workflow.

## Behavior of this patch

* HTTP 301/302/303/307/308 redirects are followed by **both** crawl and sample-audit spiders, but only within the original registrable domain. At most four HTTP hops are followed per homepage variant; loops, missing/unsafe `Location` headers, foreign domains and request-budget exhaustion use the existing fallback behavior. Every new request passes Scrapy's robots/politeness middleware. Meta-refresh automatic redirection is disabled to prevent a hidden cross-partition fetch.
* `crawl --recover redirects` retries terminal `down` rows whose latest saved status is a 3xx. `--recover down` retries other `down` rows. Neither retries `not_greek`, `blank`, or `blocked`. `crawl --recover cooldowns` retries only existing cooldown rows at/past their scheduled eligibility time. Those pools are **mutually exclusive** with `--verify-only`, discovery seeds, and `--continuous`. Recovery does no discovery.
* A terminal failure tried under `recovery-redirects` (or `recovery-down`) is not selected repeatedly in later jobs of the **same pool**, even when still down with a redirect status. Bounded jobs, separate `JOBDIR`s, deterministic shard ownership and run metrics remain in place. Start with a small pilot.
* Selection order for the two terminal-failure pools is deterministic pseudorandom order based on SHA256, then filtered by worker. Each worker gets a roughly representative subset of its owned failures.

## 0. Stop crawlers and install the patch

```bash
set -euo pipefail
# Stop all old crawlers. Confirm no Scrapy processes still write to the DB:
pgrep -af 'scrapy crawl|hellas crawl' || true
# Apply the patch from the same directory containing src/, tests/, docs/:
patch -p1 --dry-run < /path/to/redirect_recovery.patch
patch -p1 < /path/to/redirect_recovery.patch
uv sync --locked --all-extras
uv run --locked pytest -q tests/test_redirect_recovery.py tests/test_dns_homepage_fallback.py tests/test_verification_only.py tests/test_teamwork.py
uv run --locked hellas doctor
```

Ensure `HELLAS_USER_AGENT` is set to your real contact before any HTTP requests:

```bash
export HELLAS_USER_AGENT='GreekWebsiteResearchBot/0.1 (+mailto:YOUR_REAL_EMAIL)'
```

**IMPORTANT:** Apply the **same exact patch and code revision** to every machine. Do not copy uncommitted code/database state between machines ad hoc.

## 1. Create a safe baseline and three worker databases

The coordinator must be idle. Its `output/crawl.sqlite3` stays untouched during recovery.

```bash
set -euo pipefail
uv run --locked hellas snapshot --name rr26-baseline
unzip -t output/backups/rr26-baseline.zip
mkdir -p output
for w in 0 1 2; do
  db="output/worker-$w.sqlite3"
  if test -e "$db"; then echo "Already exists: $db -- do not overwrite"; exit 1; fi
  unzip -p output/backups/rr26-baseline.zip output/crawl.sqlite3 > "$db"
  uv run --locked hellas doctor --db "$db"
done
uv run --locked python scripts/recovery_inspect.py --db output/crawl.sqlite3
```

If you are on separate machines, transfer **the same baseline snapshot** to each machine (privately, because it contains retained homepage text) and create only that machine's own worker DB. All workers must use `--worker INDEX/3`, not `INDEX/2` or `0/1`.

## 2. Pilot: 20 redirect failures *per worker*

Run these simultaneously on three terminals/machines; each command runs one bounded job and terminates:

```bash
# Worker 0
uv run --locked hellas crawl --mode balanced --recover redirects \
  --max-domains 20 --worker 0/3 --db output/worker-0.sqlite3 --job rr26-w0-pilot
# Worker 1
uv run --locked hellas crawl --mode balanced --recover redirects \
  --max-domains 20 --worker 1/3 --db output/worker-1.sqlite3 --job rr26-w1-pilot
# Worker 2
uv run --locked hellas crawl --mode balanced --recover redirects \
  --max-domains 20 --worker 2/3 --db output/worker-2.sqlite3 --job rr26-w2-pilot
```

Inspect results after the three jobs stop. Individual workspace folders are printed in the logs and live beneath `output/workers/`.

```bash
for w in 0 1 2; do
  uv run --locked python scripts/recovery_inspect.py \
    --db "output/worker-$w.sqlite3" --worker "$w/3" --job-prefix "rr26-w$w-"
  uv run --locked hellas status --db "output/worker-$w.sqlite3"
done
```

Compare the recovery observations and measured `net new Greek` counts; do **not** sum each worker's total Greek count, because all three started from the same baseline.

## 3. Scale only if pilot results are promising

The following schedules up to three more bounded jobs of 200 redirect-failure domains **per worker**, in parallel on a single computer (each worker's jobs run sequentially). Stop earlier when you have exhausted the pool or the observed recovery yield is too low.

```bash
pids=()
for w in 0 1 2; do
  (
    set -e
    for j in 1 2 3; do
      uv run --locked hellas crawl --mode balanced --recover redirects \
        --max-domains 200 --worker "$w/3" --db "output/worker-$w.sqlite3" \
        --job "rr26-w$w-full$j"
    done
  ) &
  pids+=("$!")
done
for pid in "${pids[@]}"; do wait "$pid" || exit 1; done
```

A worker may have fewer than 200 remaining eligible redirects; an empty recovery job is harmless but not useful. Every `--job` name **must be new**: it is used for a Scrapy `JOBDIR` as well as comparison baselines.

Optionally retry nonredirect `down` outcomes and **only already-due** cooldowns; keep these cohorts separate:

```bash
# Examples for worker 0; repeat with w=1 and w=2 with unique job names.
uv run --locked hellas crawl --mode balanced --recover down \
  --max-domains 50 --worker 0/3 --db output/worker-0.sqlite3 --job rr26-w0-otherdown1
uv run --locked hellas crawl --mode balanced --recover cooldowns \
  --max-domains 100 --worker 0/3 --db output/worker-0.sqlite3 --job rr26-w0-due1
```

A 403/robots-blocked website must not be bypassed. A homepage classified as `not_greek` by the assignment's exact threshold is not a redirect-recovery candidate. Do not run full new acquisition concurrently with recovery on the same worker DB.

## 4. Stop → snapshot each worker → merge into coordinator

**All three workers must be stopped before snapshots and merge.** Do not `cp` an open WAL-mode SQLite database. Use the existing snapshot command, which uses SQLite's backup API.

```bash
set -euo pipefail
# Snapshot the coordinator before merging (it is still the untouched baseline):
uv run --locked hellas snapshot --name rr26-before-merge

for w in 0 1 2; do
  uv run --locked hellas doctor --db "output/worker-$w.sqlite3"
  uv run --locked python scripts/recovery_inspect.py \
    --db "output/worker-$w.sqlite3" --worker "$w/3" --job-prefix "rr26-w$w-"
  uv run --locked hellas snapshot --db "output/worker-$w.sqlite3" --name "rr26-w$w-final"
done

mkdir -p output/merge
for w in 0 1 2; do
  snap="$(find output/workers -type f -path "*/backups/rr26-w$w-final.zip" -print -quit)"
  test -n "$snap" && test -f "$snap" || { echo "Missing snapshot for w$w"; exit 1; }
  unzip -t "$snap" || exit 1
  unzip -p "$snap" output/crawl.sqlite3 > "output/merge/worker-$w-final.sqlite3" || exit 1
done

uv run --locked hellas merge --db output/crawl.sqlite3 \
  output/merge/worker-0-final.sqlite3 \
  output/merge/worker-1-final.sqlite3 \
  output/merge/worker-2-final.sqlite3
uv run --locked hellas doctor
uv run --locked python scripts/recovery_inspect.py --db output/crawl.sqlite3
uv run --locked hellas status
uv run --locked hellas export
```

If the workers run on separate machines, privately transfer each stopped worker's snapshot ZIP, unzip the embedded `output/crawl.sqlite3` to **distinct** coordinator-side merge filenames, then run the same `merge` and validation commands. If any merge/integrity issue arises, restore from the coordinator pre-merge backup rather than trying ad hoc destructive SQL operations.

The inspector prints integrity, decision/status counts, remaining redirect failures, unattempted recovery backlog, due vs future cooldowns, missing frontier/domain rows, and recovery decisions. With `--worker` and `--job-prefix`, it also verifies that newly checked homepages belong to that worker's shard.

## 5. Final follow-up

After the merged coordinator database is satisfactory, re-run the final export, uniform sample, independent live audit and score on **that exact database**, then prepare submission evidence. Do not reuse a pre-recovery sample or score file. Keep the report's statistics consistent with the final snapshot.
