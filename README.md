# Greek Website Crawler — MSc Practical Data Science, Assignment 2 Part A

A reproducible, polite **Scrapy + SQLite** project for discovering distinct
website domains whose **homepage** contains at least 50% Greek-letter words.
Includes a persistent candidate frontier, structured provenance, quality
checks, team handoffs, random sampling, live re-auditing, and final score/PDF
support. Python **3.12**, `uv`, Linux and Windows.

> **Start here:** [Teammate quickstart](docs/TEAMMATE_GUIDE.md) ·
> [Full project mechanics](docs/PROJECT_MECHANICS.md) ·
> [GitHub, backups & merging](docs/GITHUB_AND_DATA.md) ·
> [Change log](CHANGELOG.md)

## Install on either OS

1. Clone the repository (or extract the source ZIP into an **empty** folder).
2. Install [uv](https://docs.astral.sh/uv/getting-started/installation/).
3. In the project root, run:

```console
uv python install 3.12
uv sync --locked --all-extras
uv run --locked pytest
uv run --locked hellas demo
uv run --locked hellas doctor
```

`uv.lock` is committed. Never copy a `.venv` between Linux and Windows.
No network calls are made by `pytest`, `demo` or `doctor`.

For **live crawling**, set a truthful contact-bearing user agent before running
Scrapy:

```bash
# Linux
export HELLAS_USER_AGENT='GreekAcademicBot/0.1 (+mailto:YOUR_EMAIL@example.com)'
```

```powershell
# Windows PowerShell
$env:HELLAS_USER_AGENT = 'GreekAcademicBot/0.1 (+mailto:YOUR_EMAIL@example.com)'
```

The variable is read directly from the environment; `.env` is not loaded
implicitly and must not be committed.

## Everyday workflow

```console
uv run hellas status
uv run hellas crawl --mode focused --job smoke-01
uv run hellas crawl --mode balanced --job balanced-01
uv run hellas analyze
uv run hellas crawl --mode targeted --job targeted-01
uv run hellas analyze
uv run hellas snapshot --name baseline-20261204
```

`hellas analyze` refreshes exports automatically. Run-specific comparisons live
in `output/analysis/runs/<job>.md` for the main DB (worker-specific databases
use their own `output/workers/.../analysis/runs/`); cumulative analysis is overwritten in
`output/analysis/crawl_analysis.md`. Every new experiment should use a **new**
`--job` name. Only reuse a name when intentionally resuming an incomplete job.

## Common commands

| Command | Purpose |
|---|---|
| `hellas status` | View the database's checked/Greek/pending and source yields |
| `hellas analyze` | Refresh CSV/JSON exports and a compact diagnostic report |
| `hellas crawl --mode balanced --job NAME` | Check Greek-hinted pending domains, find new ones |
| `hellas crawl --mode targeted --job NAME` | Check balanced plus selected broader candidates |
| `hellas crawl --mode broad --job NAME` | Check broadest permitted candidate pool |
| `hellas doctor` | Validate local SQLite integrity, lockfile and imports |
| `hellas snapshot --name NAME` | Consistent SQLite backup with essential research outputs |
| `hellas handoffs --worker 1/3` | Export pending candidates owned by worker 1 |
| `hellas import-handoffs FILE --worker 1/3` | Import another worker's candidates with source metadata |
| `hellas merge FILE.sqlite3` | Merge stopped workers into this local coordinator DB |
| `hellas sample` / `audit` / `score` | Perform final uniform sample and **live** scoring |
| `hellas prepare-submission` | Freeze validated domain/sample evidence for Git |
| `hellas report --team 'A,B' --github URL` | Generate PDF after live audit |

Every database-reading command involved in collaboration accepts
`--db output/myworker.sqlite3`; otherwise it uses the configured default
`output/crawl.sqlite3`. An alternative database gets its own artifacts under
`output/workers/<database-stem>-<hash>/` (analysis, logs, jobs, backups), so
**two workers on one computer** do not overwrite each other's reports.

## Verification-only crawling (no new candidate discovery)

Once the saved frontier is large, use the existing source-diverse scheduler to
**verify pending homepages without collecting more hyperlinks or sitemaps**:

```bash
uv run hellas crawl --verify-only --verify-pool balanced \
  --max-domains 450 --job verify-balanced-01
```

Use `--verify-pool broad-only` to compare candidates without balanced hints, or
`--verify-pool all` to include both pools. No seeds are read, and the full
homepage budget is available for pending domains. The job comparison reports
the before/after pending and candidate counts. See
[verification-only patch notes](VERIFY_ONLY_PATCH_NOTES.md).

## What counts as a Greek website?

A site is identified by its registrable website domain (one per line). We
fetch its homepage, strip invisible/script/style content, split Unicode-letter
runs into words, and accept it only if at least half the words have letters
*exclusively* in Greek Unicode ranges `U+0370–03FF` or `U+1F00–1FFF`.
Blank, unavailable and blocked homepages do not count as accepted domains.
The classifier never uses the TLD, nationality, language tag or ML guesses as
an acceptance criterion.

**Official verification:** sample at least 200 accepted domains uniformly at
random; retain the homepage text and fixed seed; re-fetch their homepages.
With list size `N`, sample size `n`, and re-verified successes `k`:

`p=k/n`, `P=N*p`, `Score=(0.75*N + 0.25*P)*p`.

## Repository and data policy

Git contains **source, tests, docs, config, curated seeds, uv.lock, and
explicitly frozen `submission/` evidence**. It excludes `.venv`, local SQLite
files, logs, live queue state and exploratory outputs via `.gitignore`.

Existing research databases are **not deleted** or overwritten during setup.
Transfer them with `hellas snapshot`, not Git. To continue from an older local
project, copy `output/crawl.sqlite3` into the new checkout's `output/` directory
**after stopping the old crawler**, then run `hellas doctor`.

The uploaded research database was inspected during cleanup and held 765
accepted Greek domains at that snapshot. That number is **not prepackaged
into the code repository**; it remains a data artifact, not code. Keep the
accompanying research ZIP safe if migrating computers.

## Before publishing

Read [GitHub, backups & merging](docs/GITHUB_AND_DATA.md). A private repo is
appropriate during development; ensure the graders can access it before the
assignment deadline. Review `git status` carefully: never commit `.env`, a
live database, personal logs or `.venv`.
