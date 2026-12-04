# Project mechanics — end-to-end technical reference

This file is written for a teammate who has not seen the crawler before.
It describes the *actual* implementation and its boundaries; it is not a
proposal for future features.

## 1. Scope and official acceptance rule

**Website identity** is the registrable domain under the bundled Public
Suffix List. `www` and internal paths do not create extra counted websites.
The homepage is the root page fetched via HTTPS root, HTTPS www, HTTP root,
then HTTP www fallbacks, preserving that single domain identity. A genuine
public-suffix root, such as `gov.gr`, can be a website itself.

We count consecutive Unicode letters as words (`regex` `\\p{L}+`). A word
is Greek only when **every** letter is in `U+0370–03FF` or
`U+1F00–1FFF`. Normalize Unicode to NFC before counting. If `W=0`,
classify `blank`; otherwise `G/W >= 0.50` means `greek`. HTML tags, scripts,
styles, heads, templates, hidden content and SVG are excluded. Mixed
Greek+Latin words are *not* counted as entirely Greek. The `html lang`
attribute is informative only.

**Nothing in discovery mode, TLD preferences, source yield or skip policy
changes that rule.** A website ending in `.gr` is merely a stronger *candidate*.

## 2. Lifecycle overview

```text
seeds/start_urls.txt / import / handoff
                  │
                  ▼
       URL normalization + PSL identity
                  │
                  ▼
      candidate + discovery provenance
                  │
                  ▼
      SQLite frontier (pending)
                  │
      ┌───────────┼──────────────────────┐
      │           │                      │
      ▼           ▼                      ▼
  excluded    cooldown             eligible
  skipped     temporary                │
                                        ▼
                   priority + worker hash + crawl budgets
                                        │
                                        ▼
                        Scrapy polite request scheduler
                                        │
                           GET website homepage
                                        │
                                        ▼
                  actual homepage text → Greek-word rule
                                        │
             ┌──────────────────────────┼──────────────────┐
             ▼                          ▼                  ▼
         accepted                 rejected/blank      error/blocked
             │                          │                  │
             └──────────────────────────┼──────────────────┘
                                        ▼
                      observations + latest domains row
                                        │
                         follow hyperlinks/sitemaps
                         (within budgets and robots)
                                        │
                                        └──→ NEW candidates
```

### Important: two distinct queues

- **SQLite `frontier`** is durable across *different* jobs, modes and restarts.
  A domain may be discovered without ever receiving a homepage request.
- **Scrapy `JOBDIR`** records *scheduled* request fingerprints/queue state to
  resume the **same interrupted job**. It is not a backup or shareable queue.
  Never reuse a JOBDIR for unrelated experiments or after changing Scrapy
  versions. Stop with Ctrl+C and restart the exact same `--job`, `--mode`,
  `--worker`, `--db` and seed parameters to resume.

### What happens when a crawl starts

1. `cli.main` moves to the known project root, reads YAML, and stores the
   eligible starting cohort for later measurement in `output/analysis/runs/`.
2. Scrapy starts `GreekWebSpider`; it connects to the selected SQLite DB,
   migrates it in place, synchronizes skip rules and reads saved source yields.
3. It reads seeds and queues those **owned by this worker**.
4. It ranks eligible pending frontier domains by stored priority plus smoothed
   source yield and configured source penalties.
5. It queues a **bounded** share of that backlog (`startup_pending_fraction`
   default 70% of `max_domains`), leaving room for new domains discovered on
   live pages **in this same run**. This corrects the former starvation issue.
6. As responses arrive, each homepage is classified exactly once for this
   scheduled attempt. Hyperlinks and bounded sitemaps may add more candidate
   domains. Ordinary internal pages are lower-priority than new homepages.
7. On closure, observations are flushed; `cli` records a comparison with the
   exact initial eligible cohort. The crawl log is saved separately.

### Why a discovery can remain unchecked

Some domains are outside the current mode, belong to another worker, are on
cooldown, were excluded, or arrived after the domain/request budget filled.
They **remain in `frontier`**; they are not counted as accepted or rejected
until a homepage is successfully classified (or a terminal failure is saved).
`balanced_ok` retains whether the candidate qualified for balanced replay.

## 3. Source file map

| File | Responsibility |
|---|---|
| `src/greekcrawler/cli.py` | User-facing commands; Scrapy subprocess; run measurements |
| `config.py` | Root paths, YAML loading, invariant checks, config fingerprint |
| `urls.py` | URL normalization, Public Suffix List domains, homepage variants, stable shard hash |
| `greek.py` | HTML-to-visible-text extraction; exact Unicode word counting |
| `policy.py` | Skips, source penalties, cooldown/backoff, targeted promotion |
| `storage.py` | Schema migration, observations, frontier, merge, Scrapy SQLite pipeline |
| `collaboration.py` | JSONL handoffs, safe SQLite snapshots, doctor, submission freeze |
| `settings.py` | Scrapy limits: robots, delay, concurrency, retries, byte cap |
| `console.py` | Compact colored terminal events; full logs preserved |
| `spiders/web.py` | Candidate discovery, scheduling, homepage checks, links and sitemap parsing |
| `spiders/domain_slot.py` | Shared per-domain download slots, IP/localhost and policy protections |
| `spiders/audit.py` | Independent live revisit of uniformly sampled domains |
| `run_metrics.py` | Freeze starting cohort; per-job before/after comparison |
| `results.py` | Accepted-domain export, random sample, scoring and CSV/JSON output |
| `analysis.py` | Aggregate diagnostic Markdown and machine-readable JSON |
| `seed_import.py` | Stream line-based/CSV/JSONL/gz archives into deduplicated URL seeds |
| `commoncrawl.py` | Bounded lookup for URLs from **already-known** domains (not global mining) |
| `report.py` | Plot and render an at-most-three-page report using live score files |
| `notebooks/assignment2_partA.ipynb` | Submission notebook; recomputes score and figures from outputs |
| `tests/` | Offline tests for word rule, persistence, modes, merge and collaboration |

The `uv.lock` file specifies resolved Python dependencies for Linux/Windows.
`pyproject.toml` is the package/dependency source of truth. `scrapy.cfg`
points Scrapy at `greekcrawler.settings`.

## 4. One database per worker: schema and relationships

`output/crawl.sqlite3` is the default worker database, **not** a remote service.
SQLite uses WAL for efficient local writes. Each machine must keep its own
local filesystem copy while crawling; no two machines should write through
an SMB/shared drive or copy a live SQLite file with an ordinary file command.

| Table | Primary role | Important fields |
|---|---|---|
| `frontier` | One row for every candidate website | `domain` PK, source, first_seen, `balanced_ok`, status, priority, cooldown |
| `domains` | One row per website, including the **latest** homepage result | domain PK, decision, status_code, word counts, Greek share, gzipped homepage text, checked_at |
| `discoveries` | Historical first-link records by run/source | domain, source_url, method, run_id, `discovery_id` |
| `observations` | Historical request/page/homepage outcomes | url, domain, kind, error/status, run_id, decision, `origin_id` |
| `policy_events` | Auditable changes caused by configured hard skips | domain, event_type, reason, run_id, applied_at |

`domains.homepage_text` is **gzip-compressed UTF-8 visible text**; it is not
full HTML. Its SHA-256 accompanies the record. The original homepage text is
retained to reproduce the acceptance decision and the random sample.

`discoveries.discovery_id` and `observations.origin_id` are stable unique
identifiers. The migration adds IDs to legacy history once. They make repeated
imports of the **same worker database** idempotent. Local row `id` values are
not carried across workers. Merges also retain pending-only candidates and
reconcile frontier status with the latest winning homepage result.

### Frontier states

- `pending` — eligible for a later attempt, subject to mode/worker/priority.
- `skipped` — excluded by explicit configuration; **not** deemed non-Greek.
- `cooldown` — temporary network failure. Retry only after timestamp has passed.
- `done` — latest homepage decision terminal (Greek, non-Greek, blank, blocked, down).

A later *explicit refresh* can update a previously terminal homepage result;
by default earlier checks are not repeatedly fetched during discovery.
`source_report` gives first-discovery credit only; provenance retains other
observations. The per-run acceptance history is exact only for post-history-
tracking runs; legacy observations did not record every decision.

### Safe migrations

`connect()` creates missing tables and adds columns without erasing old
rows. Legacy observations and discoveries receive unique merge IDs. SQLite
`PRAGMA user_version` tracks migration revision. Before migrating an important
DB, stop crawls and run `hellas snapshot --name pre-upgrade` or make a SQLite
backup. `hellas doctor` checks SQLite integrity, not the correctness of every
saved homepage.

## 5. Identity, domains and worker ownership

`normalize_url` accepts HTTP(S), drops fragments and common tracking query
parameters, rejects credential URLs and invalid ports. `domain_of` removes a
leading conventional `www`, then queries a **bundled Public Suffix List** via
`tldextract` (no network fetch). This handles `.co.uk`, `*.gov.gr` and special
PSL-root websites. A hostname is not a country classifier.

`shard_of(domain, N)` uses the first 8 bytes of SHA-256 modulo `N`. Every
machine must use the **same code, `N`, and snapshot of the Public Suffix List**.
For `N=3`, exactly one worker (0, 1 or 2) is responsible for a registrable
domain. Off-shard discoveries are saved but not fetched locally. The
`download_slot` middleware shares the per-domain delay across `www` and other
subdomains. Robots.txt is obeyed, and untrusted local/private literal IPs are
excluded. Avoid running multiple 0/1 crawls concurrently across machines:
that bypasses domain ownership and can violate per-domain politeness.

## 6. Modes and scheduling

The shared `config/project.yaml` controls budgets and policies.

| Mode | External link handling | Use |
|---|---|---|
| `focused` | Save external candidates but do not fetch them | Quick smoke tests |
| `balanced` | Greek-hinted links and domains | Main acquisition |
| `targeted` | Balanced plus broad-only from good sources or favored suffixes | Conservative extra reach |
| `broad` | All permitted candidate links | Expensive exploration |

All modes apply HTTP timeout, compressed response-size cap, robots obedience,
1.25s download delay per registrable domain, and URL/depth/domain budgets.
High-priority homepage requests precede ordinary internal pages, which are
only explored after a homepage verification during the current run.
Sitemaps have separate small limits. Scrapy's `request_depth_max` is **not**
the crawler's own `crawl_depth`; it may count internally chained requests.

`pending_candidates` sorts by stored candidate priority plus a smoothed
success ratio `(accepted+1)/(checked+2)` times `source_yield_bonus`, minus
configured source penalties. This prioritizes promising link sources without
changing the official 50% classifier. A source must have enough completed
checks before its yield can promote a broad-only candidate in targeted mode.

**Caveat:** first-link source yields are observational, not causal. A 100%
yield from two checks is weaker evidence than 90% from fifty checks.

## 7. Failures, exclusions and cooldowns

- Configured social-network skips avoid discovery traffic, preserving the
  skipped candidate and skip reason. Auditing never skips sampled websites.
- `403/401`, robots restrictions and repeated unavailable/non-HTML outcomes
  are recorded without bypassing restrictions.
- Temporary DNS, TLS, timeout, rate limit and server failures enter cooldown.
  Their delays grow exponentially on repeat failures, subject to a local cap;
  longer HTTP `Retry-After` directives take precedence.
- `console.py` compresses routine network failures on the terminal, while
  `output/logs/<job>-<mode>-<worker>.log` retains full Scrapy tracebacks.
- Download-size warnings for large compressed sitemaps are safeguards, not
  evidence of a Python crash.

## 8. Persistence, exports, analysis and measurements

`hellas export` reads SQLite but **does not crawl or reclassify**. It writes:

- `output/exports/accepted_domains.txt` — exact accepted list (one per line).
- `domains.csv` — current latest decisions, shares and errors.
- `source_provenance.csv` — discovery sources and methods.
- `frontier_pending.csv`, `frontier_policy.csv` — unvisited, skipped and cooling.
- `source_yield.csv`, `policy_events.csv` — acquisition yield and skip history.
- `run_acceptances.csv`, `run_checks.csv` — supported per-run homepage histories.
- `summary.json` — accepted count and current status counts.

`hellas analyze` first invokes `export`, then builds
`output/analysis/crawl_analysis.md` and `.json`; **these cumulative reports
are replaced on each invocation**. `output/analysis/runs/<job>.baseline.json`
freezes the pre-crawl eligible set; `<job>.json/.md` describe actual progress
from that same cohort and are individually retained. New discoveries in a
single run are distinct from newly *accepted* domains in that run.

`hellas snapshot --name LABEL` captures a transactionally consistent SQLite
backup plus existing exports, analysis and sample evidence in
`output/backups/LABEL.zip`. It omits `.venv`, Scrapy queue state and logs.
Snapshots and databases are Git-ignored. Coordinate their transfer directly.

## 9. Final uniform sample and score

After the final merged crawl is frozen:

1. `hellas export` writes the accepted-domain list, N.
2. `hellas sample` draws a *uniform, reproducible* sample using the fixed YAML
   seed and a Python `random.Random(seed).sample` of sorted accepted domains.
   At least 200 are drawn, or all if N < 200. It stores original visible text
   for each sampled homepage in `output/sample/sample.jsonl`.
3. `hellas audit` independently revisits the selected homepages; failed,
   blocked, blank and unavailable sites fail verification. It writes
   `output/sample/audit.jsonl` without modifying discovery/acceptance SQLite.
4. `hellas score` recomputes Greek shares from archived and live text and
   stores N, n, k, P and Score. No offline-only estimate may masquerade as
   final scoring.
5. `hellas prepare-submission` refuses stale N or non-live scoring and copies
   the accepted list and sample evidence to Git-trackable `submission/`.
6. Run notebook and `hellas report` with two team names/GitHub URL to produce
   the required notebook/PDF. Inspect the PDF: the report must fit 3 pages.

If crawling or merging changes N after drawing the sample, redo sample, audit,
score and `prepare-submission` from the final database. Verify the final list,
random seed, notebook counts and report all agree.

## 10. Intentional limits and follow-up work

- There is **no** automatic global discovery of every Greek domain; current
  `commoncrawl.py` searches known seed domains only. FineWeb2/Wikipedia/global
  Common Crawl enrichment is the next acquisition phase.
- A small `.gr` preference helps prioritization but does not prove Greek.
- Unchecked pending records are never submission results.
- Currently only the latest homepage classification is stored in `domains`;
  `observations` stores history but legacy rows may lack decision detail.
- Multiple workers must use partition ownership and data handoffs, **not** a
  simultaneous shared SQLite file.

For exact commands see [Teammate guide](TEAMMATE_GUIDE.md) and
[GitHub/data guide](GITHUB_AND_DATA.md).
