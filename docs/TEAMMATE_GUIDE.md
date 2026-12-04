# Teammate guide — install, crawl, inspect, collaborate

No prior knowledge of the project is assumed. The crawler is a Python command
called `hellas`; all project configuration is in `config/project.yaml`.

## A. First-time setup (Windows or Linux)

**Prerequisites:** Git, `uv`, an internet connection for package installation,
and access to the shared GitHub repository. Do **not** copy another person's
`.venv/` folder, local SQLite database, Scrapy job queue or user-agent email.

```bash
# Linux shell — after cloning the repo
cd greek-website-crawler
uv python install 3.12
uv sync --locked --all-extras
uv run --locked pytest
uv run --locked hellas demo
uv run --locked hellas doctor
```

```powershell
# Windows PowerShell — commands are otherwise the same
Set-Location greek-website-crawler
uv python install 3.12
uv sync --locked --all-extras
uv run --locked pytest
uv run --locked hellas demo
uv run --locked hellas doctor
```

`uv` can be installed from https://docs.astral.sh/uv/getting-started/installation/.
`uv.lock` specifies exact tested dependency resolutions; `--locked` refuses
uncommitted package upgrades. On a normal update, run `git pull` followed by
`uv sync --locked --all-extras`. The demo uses four local HTML files and
writes only `output/demo/`, not the live database.

**Contact information for live requests** (choose your own; do not commit it):

```bash
# Linux — only in this shell session
export HELLAS_USER_AGENT='GreekAcademicBot/0.1 (+mailto:YOUR_EMAIL@example.com)'
```

```powershell
# Windows — only in this PowerShell session
$env:HELLAS_USER_AGENT='GreekAcademicBot/0.1 (+mailto:YOUR_EMAIL@example.com)'
```

## B. Quick tests and local inspection

```console
uv run hellas --help
uv run hellas doctor
uv run hellas status
uv run hellas analyze
```

`doctor` checks SQLite integrity and installed imports. A new clone without
shared data will have zero candidates. That is expected; Git excludes local
research databases. `status` prints pending and accepted domain counts and
source yields. `analyze` writes `output/analysis/crawl_analysis.md` and `.json`
and exports the current database to `output/exports/`.

If a command crashes, first inspect `output/logs/<job>-<mode>-<worker>.log`.
Routine network/DNS errors do **not** mean the spider has crashed. Errors
inside `web.start`, like `IndexError`/`sqlite3.OperationalError`, do require
investigation. Never delete the database to fix a Python error.

## C. Basic single-worker crawl

```console
uv run hellas crawl --mode focused --job smoke-01
uv run hellas crawl --mode balanced --job balanced-01
uv run hellas analyze
uv run hellas crawl --mode targeted --job targeted-01
uv run hellas analyze
uv run hellas snapshot --name after-targeted-01
```

Choose a new job name for each experiment. Use the same name only to resume
an interrupted identical crawl. Ctrl+C is the preferred way to stop; don't
share/merge while the crawler is still writing to SQLite.

Four initial seeds in `seeds/start_urls.txt` are a starting point, not the
Greek-web dataset. The spider discovers domains by links/sitemaps and saves
unvisited ones to SQLite. New seeds may be imported or distributed later;
see `PROJECT_MECHANICS.md` before adding large data sources.

## D. Three machines, three non-overlapping domain partitions

For team collaboration, agree on **one shared number of workers**, e.g. `3`.
The worker index is stable across jobs. Each machine checks only its own
hash-assigned domains. Never run `--worker 0/1` alongside 0/3, 1/3 and 2/3:
the unpartitioned worker may revisit their sites and violate politeness.

| Person/machine | Worker index | Example local DB |
|---|---|---|
| Coordinator workstation | `0/3` | `output/crawl.sqlite3` (existing main DB) |
| Teammate's laptop | `1/3` | `output/worker1.sqlite3` |
| Third machine | `2/3` | `output/worker2.sqlite3` |

**Coordinator (machine 0):**

```bash
uv run hellas crawl --mode balanced --worker 0/3 --job w0-balanced-01
uv run hellas handoffs --worker 1/3
uv run hellas handoffs --worker 2/3
```

It writes `output/handoffs/to-1of3.jsonl` and `to-2of3.jsonl`. Send those
small JSONL files directly to their owners. Each contains the original
source URL, first discovery method and balanced eligibility.

**Teammate (machine 1):**

```powershell
# Place the coordinator's JSONL at output\incoming\to-1of3.jsonl
uv run hellas import-handoffs output/incoming/to-1of3.jsonl --worker 1/3 --db output/worker1.sqlite3
uv run hellas crawl --mode balanced --worker 1/3 --db output/worker1.sqlite3 --job w1-balanced-01
uv run hellas status --db output/worker1.sqlite3
uv run hellas analyze --db output/worker1.sqlite3
uv run hellas snapshot --db output/worker1.sqlite3 --name w1-round1
```

**Third machine (machine 2):** same commands, replacing `1/3` with `2/3`,
`worker1` with `worker2`, and `w1` with `w2`.

**Do not clone/copy the coordinator's active SQLite database onto another
machine and run simultaneous crawls on the same ownership partition.** The
teammate/third machine can start with an empty local DB plus JSONL handoffs.
The stable domain hash prevents planned URL overlap, but **the local queues
are not synchronized automatically**. New off-shard candidates discovered by
other workers need a later handoff exchange.

### Returning findings to the coordinator

Worker 1 stops its crawl and sends the the path printed by `hellas snapshot` (for an explicit `--db`, it lives
under `output/workers/<worker-db>-<hash>/backups/`).
Its manifest includes a hash of the consistent SQLite backup.

The coordinator extracts the **snapshot's embedded** `output/crawl.sqlite3`
into a *different* local filename, e.g. `output/incoming/worker1-round1.sqlite3`.
Don't overwrite `output/crawl.sqlite3` with the worker's file.

```bash
mkdir -p output/incoming
unzip -p output/backups/w1-round1.zip output/crawl.sqlite3 > output/incoming/worker1-round1.sqlite3
uv run hellas merge output/incoming/worker1-round1.sqlite3
uv run hellas doctor
uv run hellas analyze
```

On Windows, the coordinator can use `Expand-Archive` into a temporary directory
and pass the extracted `.sqlite3` path to `hellas merge`.

If another snapshot of the same worker is merged later, records use stable
unique IDs, so repeat imports do not inflate observations/discoveries.
**For safety, stop the coordinator crawl while merging.** After a merge, export
new handoffs for each owner so pending domains discovered by one teammate can
be processed by the correct other worker.

Do not change `3` to `2` partway through active jobs. To repartition, stop
all jobs, merge their databases, then start **new job names and JOBDIRs** with
the new worker count, and redistribute fresh handoffs.

## E. Failure/restore checklist

- **No uv executable:** install uv from the official website, restart shell.
- **Cannot import `greekcrawler`:** run `uv sync --locked --all-extras` in
  the root containing `pyproject.toml`; ensure `src/greekcrawler/src` is absent.
- **Missing `config/project.yaml`:** you are not in the project root or have
  extracted a ZIP inside another folder.
- **Missing contact user agent:** set `HELLAS_USER_AGENT` in the same shell.
- **DNS failure / 429 / timeout:** expected site failures; cooldown handles
  temporary problems. Do not circumvent robots or TLS checks.
- **Spider `start_error`:** open the crawl log and read the complete traceback.
  The terminal only presents the brief warning.
- **Network crawl stopped mid-run:** use the exact same `--job` and worker to
  resume the incomplete Scrapy `JOBDIR`, if code/dependency versions match.
- **Database concern:** stop crawls; use `hellas doctor` and your last `snapshot`
  backup. Never replace the DB without first safeguarding it.
- **Merge concern:** the imported file must be a *stopped worker's snapshot*;
  use `--db` to target the intended coordinator DB and inspect after merging.
- **Windows Git CRLF:** `.gitattributes` keeps Python source with LF endings;
  Git/uv handle Python paths and dependencies cross-platform.

## F. Final deliverables

Do not draw the **final** random sample until crawling, handoffs and merging
are complete. In the coordinator repository with the final accepted-domain DB:

```console
uv run hellas export
uv run hellas sample
uv run hellas audit
uv run hellas score
uv run hellas prepare-submission
uv run hellas report --team "Person A, Person B" --github "https://github.com/georgeVlc/greek-website-crawler"
```

The project notebook needs actual `output/sample/` and `output/crawl.sqlite3`.
Verify that the sample contains at least 200 uniformly drawn accepted domains
(or every domain when N < 200), that the live audit results exist, and that
`N`, `n`, `k`, `P`, Score and seed agree across notebook/report/JSON.

Then commit the validated `submission/` evidence and notebook; attach the
required PDF separately. Make sure the GitHub repository is accessible to the
assessors. There is no automatic cloud sync or background crawling.
