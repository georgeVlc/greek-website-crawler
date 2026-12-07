# Hellas — Greek website crawler

Hellas is a Scrapy + SQLite crawler for discovering **distinct registrable website domains** and checking whether their **homepages contain at least 50% Greek words**. It saves the complete candidate frontier, preserves per-request provenance, runs bounded or continuous crawls, supports distributed domain partitions, and produces reproducible sampling and scoring evidence for Assignment 2, Part A.

## Install

```bash
git clone https://github.com/georgeVlc/greek-website-crawler.git
cd greek-website-crawler
uv sync --locked
export HELLAS_USER_AGENT='GreekAcademicBot/0.1 (+mailto:YOUR_REAL_EMAIL@example.com)'
uv run --locked hellas doctor
```

## Try it

```bash
# Bounded discovery + homepage verification
uv run --locked hellas crawl --mode targeted --job trial-001

# Verify saved pending candidates without following links
uv run --locked hellas crawl --mode balanced --verify-only \
  --verify-pool all --max-domains 100 --job verify-001

uv run --locked hellas status
uv run --locked hellas export
```

All commands above use `output/crawl.sqlite3` unless `--db PATH` is supplied. **Do not point two active crawler processes at the same SQLite coordinator.** Use an independent database for each worker and merge only after its processes stop.

## Documentation

- **[Project overview](docs/PROJECT_OVERVIEW.md)** — concise 2–3-page explanation of goals, workflow, design and limitations.
- **[Operations](docs/OPERATIONS.md)** — exact commands for every crawl mode, bulk imports, campaigns, snapshots, merging, auditing and submission.
- **[Technical reference](docs/ARCHITECTURE.md)** — detailed mechanics: HTTP/DNS/TLS/redirects, request handling, Greek classification, SQL schema, frontier status, partitioning, logs and source map.

## Useful entry points

| Entry point | Purpose |
| --- | --- |
| `config/project.yaml` | Modes, budgets, policy, sample settings |
| `src/greekcrawler/cli.py` | `hellas` command-line interface |
| `src/greekcrawler/spiders/web.py` | Discovery and homepage checks |
| `src/greekcrawler/storage.py` | SQLite frontier, observations and merges |
| `scripts/ingest_candidates.py` | Bulk import without fetching |
| `scripts/harvest_cc_graph.py` | Generate Common Crawl Greek-TLD seeds |
| `scripts/overnight_campaign.py` | Partitioned local workers with stop/merge/retention |

`output/` holds local SQLite databases, backups, logs, campaigns, exports and audit evidence; it is Git-ignored. **Do not commit SQLite files or downloaded crawl data.** Publish reviewed snapshots as explicit release assets. The frozen [December 6 baseline release](https://github.com/georgeVlc/greek-website-crawler/releases/tag/crawler-data-2026-12-06-n15591) is historic, not a live coordinator.
