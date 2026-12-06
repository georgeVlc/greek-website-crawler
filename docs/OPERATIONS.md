# Operations — Common Crawl Greek-domain campaign

This is the complete workflow for crawling the **new Common Crawl `.gr`/`.ελ` domain list** on a separate machine while another machine verifies its older frontier. No crawler-code changes or domain-exclusion patch are required. Run commands from the repository root on Linux.

## Index

1. [Install](#1-install)
2. [Get the seed list](#2-get-the-seed-list)
3. [Quick pilot (optional)](#3-quick-pilot-optional)
4. [Run the full campaign](#4-run-the-full-campaign)
5. [Monitor and stop](#5-monitor-and-stop)
6. [Snapshot and merge results](#6-snapshot-and-merge-results)
7. [Generate the list from Common Crawl (only if needed)](#7-generate-the-list-from-common-crawl-only-if-needed)

## 1. Install

Install Git, [uv](https://docs.astral.sh/uv/), Python (via uv), and optionally `tmux`. Clone the **updated branch containing the Common Crawl seed list and extractor**:

```bash
git clone https://github.com/georgeVlc/greek-website-crawler.git
cd greek-website-crawler
uv sync --locked --all-extras
export HELLAS_USER_AGENT='GreekAcademicBot-CC/0.1 (+mailto:YOUR_REAL_EMAIL@example.com)'
```

Use a real contact address. The two computers can use the same address; this does **not** coordinate their request rates.

## 2. Get the seed list

The seed list is intended to be **committed to Git** after generation on the first machine. It contains `.gr` and `.ελ` domains not found in the **frozen December 6 reference database** (136,346 then-known candidates). After cloning:

```bash
test -s seeds/commoncrawl-gr-2026.txt
wc -l seeds/commoncrawl-gr-2026.txt
```

If the list is not in the repository yet, stop here; first generate and publish it using [§7](#7-generate-the-list-from-common-crawl-only-if-needed). **Do not download the 1 GiB graph on every machine if the generated list is already available.**

Create a new, empty SQLite coordinator for this cohort and import the domains **once**, without fetching anything:

```bash
test ! -e output/cc-cohort.sqlite3
uv run --locked python scripts/ingest_candidates.py \
  seeds/commoncrawl-gr-2026.txt \
  --db output/cc-cohort.sqlite3 \
  --source-url https://commoncrawl.org/blog/host--and-domain-level-web-graphs-september-october-and-november-2026 \
  --method dataset-commoncrawl-graph \
  --run-id cc-graph-2026-import
uv run --locked hellas doctor --db output/cc-cohort.sqlite3
uv run --locked hellas status --db output/cc-cohort.sqlite3
```

`output/cc-cohort.sqlite3` must **not** be `output/crawl.sqlite3` from the other campaign. The imported candidates are pending, not automatically Greek. Do **not** supply the huge seed file through `hellas crawl --seeds`: the database now holds the frontier.

## 3. Quick pilot (optional)

For an isolated 30-domain smoke test, create a **different** database and use the small committed pilot file:

```bash
uv run --locked python scripts/ingest_candidates.py \
  seeds/commoncrawl-gr-2026-pilot.txt \
  --db output/cc-pilot.sqlite3 \
  --source-url https://commoncrawl.org/blog/host--and-domain-level-web-graphs-september-october-and-november-2026 \
  --method dataset-commoncrawl-graph --run-id cc-pilot-import
uv run --locked hellas crawl --mode balanced --verify-only \
  --verify-pool all --max-domains 30 \
  --db output/cc-pilot.sqlite3 --job cc-pilot-01
uv run --locked hellas status --db output/cc-pilot.sqlite3
```

The first pilot tested **30 domains: 15 Greek, 6 nonacceptances, 9 cooldowns**; SQLite integrity passed. That is a smoke test, not a forecast of the full dataset's yield. If rerunning the pilot, use new database/job names, or skip it and proceed to the full campaign.

## 4. Run the full campaign

`overnight_campaign.py` uses **three workers in parallel**, each on its own database. For each round, a worker runs **two targeted discovery jobs and two verification-only jobs**, sequentially. After all workers stop, the orchestrator merges them into `output/cc-cohort.sqlite3` and starts the next round from that merged state. Every fourth round makes the last discovery job `broad`.

For an unattended run, start `tmux` (optional but recommended) and set the User-Agent **inside the tmux session**:

```bash
tmux new -s cc-crawl
export HELLAS_USER_AGENT='GreekAcademicBot-CC/0.1 (+mailto:YOUR_REAL_EMAIL@example.com)'
python3 -u scripts/overnight_campaign.py \
  --campaign cc-graph-2026-01 \
  --coordinator output/cc-cohort.sqlite3 \
  --workers 3 \
  --discovery-jobs 2 --verify-jobs 2 --verify-budget 450 \
  --mode targeted --broad-every 4 \
  --retain-merged-rounds 1 --min-free-gb 8 --rounds 0
```

`--rounds 0` repeats until you stop it. Detach from tmux with **Ctrl+B, then D**. Never reuse the same `--campaign` name for a new campaign. Keep at least several GiB of extra disk capacity: baseline snapshots, worker copies, logs and merge copies temporarily consume space before old *merged* rounds are pruned. The space check runs between rounds, not continuously.

**Important:** The initial novel list excludes the frozen reference only. Without a cross-machine exclusion guard, discovery links may revisit domains the other machine knows (and some new domains may have been added to the main frontier since the snapshot). Both machines must respect the assignment's **aggregate maximum of one request per second per domain**; separate SQLite databases, partitions, and User-Agent strings do not enforce a global limit. Coordinate/avoid overlapping hosts if necessary. No merge is performed while either machine is actively writing.

## 5. Monitor and stop

In a second terminal:

```bash
# Round-level totals (updated after each completed merge)
tail -f output/campaigns/cc-graph-2026-01/rounds.csv

# Live/current job output (most recent worker logs)
find output/campaigns/cc-graph-2026-01 -type f -name '*.log' \
  -printf '%T@ %p\n' | sort -nr | head -3

df -h .
```

The coordinator's `hellas status --db output/cc-cohort.sqlite3` shows only **completed merged rounds**, not workers still running.

To stop, return to the tmux session (`tmux attach -t cc-crawl`) and press **Ctrl+C once**. Wait for the worker shutdown and the `ROUND ... MERGED` or `Campaign stopped` messages. Do not `kill -9` the workers or delete an unmerged round. Then check:

```bash
pgrep -af 'hellas crawl|overnight_campaign.py' || true
uv run --locked hellas doctor --db output/cc-cohort.sqlite3
uv run --locked hellas status --db output/cc-cohort.sqlite3
```

If a job fails and the round does **not** merge, keep its worker databases and manifest for investigation; do not assume they are already in the coordinator.

## 6. Snapshot and merge results

On the **Common Crawl machine**, after its campaign has stopped and local rounds have merged:

```bash
uv run --locked hellas snapshot \
  --db output/cc-cohort.sqlite3 \
  --name cc-graph-2026-handoff
find output/workers -type f -name 'cc-graph-2026-handoff.zip' -print
```

Transfer that ZIP to the main machine as `output/incoming/cc-graph-2026-handoff.zip` (using SCP, a shared drive, or a release asset). The archive contains the cohort's **merged coordinator**, not just one worker.

On the **main machine**, wait until the **original verification campaign has also stopped and finished its final merge**. Then run:

```bash
mkdir -p output/incoming
unzip -t output/incoming/cc-graph-2026-handoff.zip
unzip -p output/incoming/cc-graph-2026-handoff.zip \
  output/crawl.sqlite3 > output/incoming/cc-graph-2026.sqlite3
uv run --locked hellas doctor --db output/incoming/cc-graph-2026.sqlite3
uv run --locked hellas snapshot --name before-cc-graph-merge
uv run --locked hellas merge --db output/crawl.sqlite3 \
  output/incoming/cc-graph-2026.sqlite3
uv run --locked hellas doctor
uv run --locked hellas status
```

Keep the handoff ZIP and pre-merge backup until the coordinator is validated. The merge deduplicates domain identities, but overlapping records may have competing latest decisions; review merged counts and status before regenerating exports, samples or scores.

## 7. Generate the list from Common Crawl (only if needed)

Run this **once on the machine that publishes the seed file**, using the published frozen snapshot. There is no need to change the crawler or the running verification campaign:

```bash
mkdir -p downloads output
# Download the frozen baseline (GitHub CLI installed and authenticated if needed):
gh release download crawler-data-2026-12-06-n15591 \
  --repo georgeVlc/greek-website-crawler \
  --pattern post-osm-15591-safe.zip --dir downloads
unzip -p downloads/post-osm-15591-safe.zip \
  output/crawl.sqlite3 > output/reference-15591.sqlite3
curl -fL --retry 5 -C - \
  'https://data.commoncrawl.org/projects/hyperlinkgraph/cc-main-2026-sep-oct-nov/domain/cc-main-2026-sep-oct-nov-domain-vertices.txt.gz' \
  -o downloads/cc-main-2026-sep-oct-nov-domain-vertices.txt.gz
gzip -t downloads/cc-main-2026-sep-oct-nov-domain-vertices.txt.gz
uv run --locked python scripts/harvest_cc_graph.py \
  downloads/cc-main-2026-sep-oct-nov-domain-vertices.txt.gz \
  --exclude-db output/reference-15591.sqlite3 \
  -o seeds/commoncrawl-gr-2026.txt \
  --pilot-output seeds/commoncrawl-gr-2026-pilot.txt \
  --pilot-size 30
wc -l seeds/commoncrawl-gr-2026*.txt
du -h seeds/commoncrawl-gr-2026*.txt
```

The graph stores reversed domain names; `harvest_cc_graph.py` reconstructs them and produces ordinary `https://domain/` lines. It removes all domains present in the frozen 136,346-candidate baseline (not just the 15,591 accepted Greek domains).

Publish the generated list and script so other machines can follow §§1–6. **Check the text-file size before Git commit:** GitHub rejects normal Git files above 100 MiB, and large seed lists are better shipped as compressed release assets if necessary. The raw `.gz` graph, reference SQLite file, and local campaign databases must stay outside Git (`downloads/` and `output/` are ignored).
