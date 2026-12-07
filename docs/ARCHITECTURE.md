# Technical reference — architecture and implementation

This reference follows the inspected project source, including redirect recovery, the current campaign runner, custom-coordinator snapshots, the JSONL line-reader fix and frozen-reference domain exclusions. For a concise introduction see [Project overview](PROJECT_OVERVIEW.md); for runnable commands see [Operations](OPERATIONS.md). Use the index or [file map](#17-source-file-map) to locate an implementation.

## Index

1. [What the system produces](#1-what-the-system-produces)
2. [End-to-end data flow](#2-end-to-end-data-flow)
3. [Configuration and launch](#3-configuration-and-launch)
4. [Domain identity and URL normalization](#4-domain-identity-and-url-normalization)
5. [Scheduling, fetches and Scrapy limits](#5-scheduling-fetches-and-scrapy-limits)
6. [HTTP results, redirects and network errors](#6-http-results-redirects-and-network-errors)
7. [Homepage classification](#7-homepage-classification)
8. [Link discovery, sitemaps and modes](#8-link-discovery-sitemaps-and-modes)
9. [Frontier ranking and retry eligibility](#9-frontier-ranking-and-retry-eligibility)
10. [SQLite schema and persistence](#10-sqlite-schema-and-persistence)
11. [Worker ownership and merge semantics](#11-worker-ownership-and-merge-semantics)
12. [Campaign orchestration and lifecycle](#12-campaign-orchestration-and-lifecycle)
13. [Seed and dataset ingestion](#13-seed-and-dataset-ingestion)
14. [Exports, sample, audit, score and report](#14-exports-sample-audit-score-and-report)
15. [Observability and generated files](#15-observability-and-generated-files)
16. [Limits, risks and invariants](#16-limits-risks-and-invariants)
17. [Source-file map](#17-source-file-map)
18. [Terminal and log message reference](#18-terminal-and-log-message-reference)
19. [Testing, safe cleanup and compatibility](#19-testing-safe-cleanup-and-compatibility)

## 1. What the system produces

The unit of discovery and scoring is **one registrable domain**, not a URL, page, or subdomain. For example `www.news.gr`, `blog.news.gr`, and `https://news.gr/article` all map to `news.gr`. Candidate domains are *not* automatically accepted. The only route into the exported accepted list is a successfully fetched homepage with a valid HTML response and a Greek-word share of at least **0.50**, calculated from its extracted text.

The persistent coordinator is normally `output/crawl.sqlite3`. It holds discovered candidates, homepage decisions, compressed homepage texts, event history and provenance. The generated list is `output/exports/accepted_domains.txt`, one domain per line. A second, reproducible pipeline draws a random sample, rechecks live homepages and computes the official Part A score.

**A candidate is an opportunity; an acceptance is a validated latest homepage decision.** The count of checked *candidates* is not a measure of accepted-list precision.

## 2. End-to-end data flow

```text
seeds / prior SQLite frontier / imported bulk datasets
       |
       v
URL normalization and registrable-domain identity
       |
       v
candidate event --> SQLite discoveries + frontier (deduplicated by domain)
       |
       v
mode eligibility, source rank, per-run budgets, worker ownership
       |
       v
Scrapy request scheduler -> downloader (robots, domain slot, retries, timeout)
       |
       +--> homepage: alternate hosts/schemes, bounded same-domain redirects
       |          |
       |          +--> HTTP 200 HTML -> extract text -> count words -> decision
       |          +--> blocked / down / blank / temporary cooldown
       |
       +--> seed page / internal page / sitemap -> extract links -> more candidates
       |
       v
SQLite pipeline -> domains (latest state), observations (history), frontier (status)
       |
       +--> independent workers -> snapshots -> coordinator merge
       |
       v
export -> random sample + saved text -> live audit -> score -> submission
```

There are **two queues**. `frontier` in SQLite is the durable queue of domains that may be checked in *future* jobs. Scrapy's `JOBDIR` is the lower-level scheduler queue for requests already assigned to *one* named job; it exists to resume that interrupted job and is not the global domain frontier. Never reuse an old `JOBDIR` for a new job name or different partition.

## 3. Configuration and launch

`config/project.yaml` is the shared source of crawl policy: mode budgets, default seeds and database, sample seed and size, network limits, priority and cooldown settings, source exclusions, and the 0.50 qualification threshold. `src/greekcrawler/config.py` validates critical constraints (threshold exactly 0.5; per-domain interval at least one second), identifies the project root and assigns an isolated workspace to each non-default worker database. A short configuration hash is stored with observations.

`hellas` is the Python command entry point implemented by `src/greekcrawler/cli.py`. For `hellas crawl`, the CLI builds a Scrapy subprocess (`python -m scrapy crawl web`), supplies mode, worker shard, run ID and database via spider args/settings, and captures detailed output in a job-specific log. `run_metrics.py` records before/after measurements even when a crawl ends early. The CLI supports bounded single jobs and `--continuous` (a succession of bounded jobs using unique IDs); the separate overnight orchestrator manages *rounds and merges*.

**Default budgets from `config/project.yaml`** (values are per job, not global):

| Mode | Discovery depth | Max scheduled requests | Max homepage domains | Max internal pages/domain | Outbound policy |
| --- | ---: | ---: | ---: | ---: | --- |
| `focused` | 2 | 180 | 12 | 12 | Save external leads, don't follow them |
| `balanced` | 3 | 2,400 | 450 | 4 | Greek hints |
| `targeted` | 2 | 2,500 | 650 | 2 | Greek hints plus trusted sources/suffixes |
| `broad` | 4 | 8,000 | 2,500 | 3 | All eligible candidates |

Scrapy's own `request_depth_max` is **not** the application's separate `crawl_depth` used to enforce the discovery budgets.

## 4. Domain identity and URL normalization

`urls.py`:

- Keeps HTTP(S) only; rejects malformed hosts, embedded credentials, non-public/IP website identities and unsupported schemes.
- Normalizes host case, default ports, fragments and common tracking parameters (`utm_*`, `fbclid`, etc.). Meaningful query parameters are retained for discovery pages.
- Uses `tldextract` and the bundled public suffix list snapshot to derive a registrable domain; strips conventional leading `www.` and avoids counting a subdomain separately.
- Includes a limited public-suffix-root fallback (for example `gov.gr` itself) so such a site can be evaluated on the homepage rather than excluded by parsing alone.
- Defines worker ownership by SHA-256 of the **normalized registrable domain**, then modulo the global partition count.

For homepage verification, `homepage_candidates(domain)` builds four fallback URLs in this order:

1. `https://domain/`
2. `https://www.domain/`
3. `http://domain/`
4. `http://www.domain/`

The website still counts only once even if multiple variants are attempted. A DNS failure on a hostname is remembered so the same unresolved host need not be retried under HTTP.

## 5. Scheduling, fetches and Scrapy limits

`spiders/web.py` is the main Scrapy spider. At startup it loads saved source yields, pre-existing checked domains, policy exclusions, active cooldowns, candidate ranks and worker-specific eligible candidates. It schedules seed homepages and, for *deep seed URLs*, the directory page itself. It then reserves part of the domain budget for already known pending sites; the remaining slots are left available for **new discoveries** from fetched pages.

`settings.py` defines network behavior; `spiders/domain_slot.py` enforces registered-domain slots and blocks local/private-IP destinations:

- `ROBOTSTXT_OBEY=True`; robots-denied homepages are recorded as `blocked`, not forced through by changing user agent or protocol.
- `CONCURRENT_REQUESTS=12` overall, `CONCURRENT_REQUESTS_PER_DOMAIN=1`, and `DOWNLOAD_DELAY=1.25` seconds, **for a single Scrapy process**. The domain downloader slot is the normalized registrable domain, so subdomains share its rate limit.
- `DOWNLOAD_TIMEOUT=18` seconds, `DOWNLOAD_MAXSIZE=5 MiB`, and `RETRY_TIMES=1` for the configured transient HTTP error set.
- Cookies disabled; TLS certificate validation stays enabled; meta-refresh redirect handling is disabled so it cannot bypass worker ownership.
- Homepage requests get high priority; seed directory pages, sitemaps and ordinary internal pages follow their configured priorities.

The domain budget counts **homepages scheduled for checking**, not the number of HTTP requests. Redirect hops, host/scheme fallbacks, robots requests, page visits, retries and sitemap requests can add network traffic. Requested URLs are deduplicated within the job, and Scrapy also maintains its request fingerprint queue. A requested resource may time out or be ignored without creating a successful check.

**Politeness across machines:** There is no shared global rate limiter. Each independent Scrapy process applies the delay locally. To meet the assignment's global one-request-per-second-per-domain rule, parallel crawls must own **disjoint registrable domains**, or use an external shared limiter not included here.

## 6. HTTP results, redirects and network errors

The spiders set `handle_httpstatus_all=True`, which also inhibits Scrapy's normal automatic redirects. Therefore redirects are intentionally handled in application code, not by blindly enabling Scrapy's redirect middleware:

- `redirects.py` resolves `Location` against the current URL, normalizes it, verifies that the **registrable destination domain is unchanged**, detects loops, and limits the chain to four hops.
- `web.py` and `audit.py` explicitly schedule permitted same-domain 301/302/303/307/308 hops through the ordinary Scrapy downloader. Cross-domain redirects are *not fetched* as the original domain's homepage (avoids partition crossover). This is a conservative false-negative trade-off.
- A redirect that cannot be scheduled, loops or leaves the domain eventually tries another homepage variant; outcomes such as `redirect_cross_domain`, `redirect_limit` and `redirect_not_scheduled` remain diagnostically visible.

On the discovery spider, terminal/status handling is roughly:

| Condition | Behavior |
| --- | --- |
| HTTP 200 with HTML on the expected registrable domain | Extract and classify the homepage |
| HTTP 301/302/303/307/308 | Follow bounded, same-domain chain or fall back |
| HTTP 429 | `cooldown` (`Retry-After` considered) |
| HTTP 500/502/503/504/522/524 | Scrapy retry if configured, then `cooldown` |
| HTTP 401/403 or robots denial | `blocked`; do not bypass |
| DNS / timeout / TLS / network error | Try a distinct permitted homepage variant, then cooldown if all fail |
| Other non-200, wrong-domain or non-HTML response | Try remaining variants; if exhausted, mark `down` |
| HTTP 200 HTML with zero words | `blank` (not accepted) |

Other errors on a page or sitemap are recorded without turning that source into a qualified website. When the request budget is exhausted before a homepage decision, the spider can leave it pending instead of falsely marking it down.

`policy.py` implements configured exclusions, source penalties and retry backoff: each repeated temporary failure doubles the base cooldown until the configured 24-hour cap; a server-supplied longer `Retry-After` is honored. Example base delays: server error/DNS 3,600s, timeout/network 1,800s, TLS 7,200s, HTTP 429 21,600s.

`--verify-only` checks strictly pending records, **not cooldown rows**. Ordinary startup candidate selection can include cooldowns whose `cooldown_until` has expired, and `--recover cooldowns` explicitly targets due cooldowns. `--recover redirects` and `--recover down` target historically terminal down decisions not previously attempted in that recovery category. Hard exclusions or robots blocks are not silently rechecked or relabeled.

## 7. Homepage classification

`greek.py` implements the assignment's deterministic rule:

1. Parse HTML with BeautifulSoup; discard `script`, `style`, `head`, `template`, `noscript`, `svg`, and elements with `hidden` or `aria-hidden="true"`.
2. Flatten remaining text, normalize to Unicode NFC, and find word sequences using `regex`'s Unicode `\p{L}+` (letters only; numbers/punctuation delimit words).
3. Count a word as Greek **only if every letter** belongs to U+0370–U+03FF or U+1F00–U+1FFF.
4. `greek_share = greek_word_count / word_count`. `word_count == 0` is `blank`; otherwise `greek` if `share >= 0.5`, else `not_greek`.

This is performed on homepage HTML **only**. The `html lang` attribute, a `.gr` TLD, and the Greek content of articles may inform discovery but **do not** determine acceptance. A failed network request is not counted as a Greek-word rejection.

Known limitation: simple HTML parsing does not apply all CSS rules. Text hidden by `display:none` in inline styles or external stylesheets may still be counted; dynamic JavaScript-rendered content is not necessarily present. The live audit uses the *same* classifier and therefore is not an independent test of those systematic extraction limitations.

## 8. Link discovery, sitemaps and modes

The discovery spider examines `a[href]` links from successfully fetched homepages, seed pages and permitted internal pages. It normalizes each target, extracts its registrable domain, and records the candidate and provenance even if the current mode, depth, budget or worker cannot fetch it now. If the current website is Greek, the anchor label contains Greek words, the target ends in `.gr`, or the link looks Greek-localized (`/el/`, `/gr/`), the candidate can receive `balanced_ok` eligibility. A seed is also an eligible starting point.

The spider optionally tries `sitemap.xml` on the **successful homepage's actual host**. It supports sitemap indexes and lists, bounded by configured sitemap-file, URL and response-size limits. A sitemap URL may yield more candidates; it does not itself make any website Greek.

| Execution path | Reads saved frontier? | Reads seed URLs? | Discovers links? | What is checked? |
| --- | --- | --- | --- | --- |
| `focused` | Not as startup backlog | Yes | Yes, bounded; external leads saved | Small seed neighborhood |
| `balanced` | Yes, Greek-hinted eligible | Yes | Yes, Greek-hinted | Eligible candidates + new links |
| `targeted` | Yes, promoted subset | Yes | Yes, targeted | Greek hints, strong sources and preferred suffixes |
| `broad` | Yes, broadest pool | Yes | Yes | Wide frontier and link network |
| `--verify-only --verify-pool balanced` | Strict pending, hinted | No | No | Pending eligible subset |
| `--verify-only --verify-pool broad-only` | Strict pending, unhinted | No | No | Pending non-eligible subset |
| `--verify-only --verify-pool all` | All strict pending | No | No | Entire pending pool, subject to budget |
| `--recover redirects|down|cooldowns` | Selected failure cohort | No | No | Explicit retries, separate from verification |

`--continuous` reruns ordinary discovery jobs with new job IDs on **one partition**, but does not merge other machines or alternate verification modes. The campaign orchestrator handles that higher-level workflow.

## 9. Frontier ranking and retry eligibility

`storage.pending_candidates()` returns pending candidates plus *due* cooldown records, ranked by base discovery priority and a smoothed historical yield from the **first recorded source**. Its score incorporates a source-yield bonus and configurable source penalties; sorted ties use first-seen time and domain. `frontier_queue.select_startup()` spreads startup picks across sources, with a soft source cap. The optional `--focus-sources` reserves some slots for specified discovery sources without changing Greek qualification or permanently mutating the frontier.

`targeted` can promote candidates outside ordinary `balanced` eligibility if a source has at least four verified checks and high acceptance yield (configured >=65%), or if a domain uses a favored suffix. `broad` relaxes those acquisition heuristics. Neither mode relaxes the **50% homepage rule**.

A checked/terminal domain is ordinarily not automatically revisited by a new link. Seed homepages are a special case and may be checked again; this is useful for revisiting link hubs but can waste requests if huge seed lists are supplied every job. Use the bulk importer for large datasets rather than passing them repeatedly as `--seeds`.

## 10. SQLite schema and persistence

`storage.py` creates and migrates a SQLite database (current `PRAGMA user_version=4`) and is the Scrapy item pipeline. SQLite WAL mode permits efficient transaction handling; **do not copy a live `.sqlite3` file with ordinary `cp`** if a writer might still be active. `hellas snapshot` uses SQLite's backup API to produce a transactionally consistent archive.

| Table | Identity and content | Why it exists |
| --- | --- | --- |
| `domains` | One row per registrable domain; latest homepage URL/text (gzip blob), counts, Greek share, decision/status/error, metadata, checked timestamp | Current classification and export source |
| `frontier` | One row per candidate; first discovery, priority, `balanced_ok`, status, `cooldown_until`, `failure_count`, exclusion reason | Durable pending/cooldown scheduling and provenance |
| `discoveries` | Historical candidate links and seed/dataset origins with unique `discovery_id` | Who found what and when |
| `observations` | Historical page/homepage/sitemap outcomes with unique `origin_id`, run ID, response/decision/error | Auditable per-run event history and recovery provenance |
| `policy_events` | Recorded exclusion events, deduplicated by domain/event/reason/run; restorations are reflected in frontier state | Explain intentional skips |

The writer emits `candidate`, `policy_skip`, `homepage`, `page` and `sitemap` items. Candidate events upsert the frontier without discarding existing classification; homepage events insert into `observations`, update the current `domains` result and update the frontier state. Text is stored gzip-compressed, enabling reproducible sampling without refetching.

**State distinction:** `frontier.status` is `pending`, `cooldown`, `skipped`, or `done`. `domains.decision` may be `unverified`, `greek`, `not_greek`, `blank`, `blocked`, `down`, or `cooldown`. These two fields serve different purposes: an eligible frontier row can be unchecked despite having discovery provenance, and a homepage outcome may be transient.

The pipeline commits after every 50 items and at spider close; interrupted crawls can leave already committed useful events. A temporary cooldown refresh does **not** erase a previously accepted Greek text/decision, although the attempt is still recorded in the historical observations. When merging, terminal homepage decisions and cooldown status are reconciled as described below.

## 11. Worker ownership and merge semantics

`urls.shard_of(domain, W)` is:

```text
int.from_bytes(SHA256(domain UTF-8)[:8], 'big') % W
```

Valid owners are `0/W` through `(W-1)/W`. For a given **global** W, only the matching worker may fetch that domain; all workers may discover and record leads for other owners. Each worker writes its own SQLite database and its own logs/JOBDIR/output workspace. Cross-worker discoveries become actionable only after a merge/redistribution cycle or an explicit `handoffs`/`import-handoffs` exchange.

`hellas merge --db COORDINATOR WORKER_DB...` is implemented in `storage.py`:

- For the latest domain record, newer `checked_at` wins; unchanged/stale entries do not replace the coordinator's current record.
- Discoveries and observations are unioned using immutable UUIDs (`discovery_id`, `origin_id`) so re-merging the same snapshot does not replicate event history. Local integer `id` values are not copied as global identities.
- Frontier rows retain earliest source metadata, maximum priority/eligibility and combined policy/cooldown state. A winning terminal homepage check takes precedence over pending/older cooldown frontier status.
- Merges require **stopped worker copies** and should be preceded by a coordinator backup; merging is a write to the coordinator.

**Cross-machine boundary:** Two copies of `overnight_campaign.py --workers 2`, one per computer, will both run `0/2` and `1/2` and duplicate work. To process one common snapshot without overlap, assign globally disjoint partitions (`0/2` on Machine A and `1/2` on Machine B) using independent worker databases and explicit `hellas crawl --worker` commands. The local campaign wrapper does not implement a global worker-index offset. Alternatively, keep genuinely disjoint source cohorts. A frozen `--exclude-known-db` can guard new discovery and scheduling, but only relative to the reference's snapshot time. Neither approach installs a network-wide rate limiter.

The reconciliation code preserves explicitly skipped `reference_known` rows even if the historical latest homepage result remains `cooldown`. This is necessary because per-cohort deduplication can mark unverified or temporarily failed domains skipped, and a later worker merge would otherwise restore their old cooldown state. The original source databases should remain untouched during final consolidation.

## 12. Campaign orchestration and lifecycle

`scripts/overnight_campaign.py` (v2) is a Linux/macOS orchestration wrapper around the existing `hellas` CLI, not an alternative crawler. Its main steps:

1. Acquire a local `fcntl` lock (`output/campaigns/.campaign.lock`) to block another orchestrator in the same checkout; this **does not** lock out arbitrary manual CLI commands or another computer.
2. Verify the coordinator with SQLite `quick_check` and record counts.
3. At each round, check free disk, create a **coordinator snapshot**, and extract one identical database per worker.
4. Run W workers concurrently (threads supervising subprocesses). Within each worker, run a configured number of **sequential** discovery jobs followed by verification jobs (`--verify-only --verify-pool all`). All jobs have unique IDs.
5. Wait for all workers to stop; take consistent worker snapshots, extract merge copies, merge into coordinator, run `doctor`, save `manifest.json` and append to `rounds.csv`.
6. Optionally prune *old, confirmed merged* round artifacts via `--retain-merged-rounds`, wait a configured interval, and repeat with a **new shared baseline**.

`--broad-every N` makes the final discovery job broad every Nth round. `--rounds 0` means run indefinitely. A verification-only campaign uses `--discovery-jobs 0` (supported in the inspected implementation). The orchestrator assumes local worker indexes `0/W ... (W-1)/W`; it **does not currently support a global partition offset** for splitting an automated campaign across machines.

When Ctrl+C is handled, active jobs are asked to shut down gracefully and their saved results can be merged if no worker errors occurred. On errors the campaign leaves the round state for manual inspection instead of merging blindly. A crash or force kill can leave an *unmerged* round: restarting under a new campaign label without examining those worker databases may strand results.

The primary space users are `output/campaigns/<campaign>/round-NNNN` and the database-specific `output/workers/...` workspaces. The campaign runner reads the actual `Snapshot saved:` path and records it in the round manifest; a custom-coordinator snapshot need not be under `output/backups/`. `--retain-merged-rounds` removes **older confirmed-merged** round files, their worker workspaces and related snapshots after the merge succeeds. The newest retained rounds and unrelated historical data are not removed. Disk checks occur between rounds, not continuously.

## 13. Seed and dataset ingestion

`seeds/start_urls.txt` is the small default seed list. Other curated lists can be passed via `--seeds`. Directory pages with non-root paths are fetched directly in addition to the website homepage, allowing outgoing links to be discovered from the intended member list.

`scripts/ingest_candidates.py` inserts bulk candidate domains with provenance into the durable frontier **without network traffic**. It filters malformed domains, policy exclusions and known records; never bulk-import into an actively merging coordinator. The source and ingest run are recorded with each candidate. Related acquisition scripts:

- `scripts/harvest_osm_websites.py`: extracts `website`/`contact:website` URLs from a local Greece OpenStreetMap PBF (optional `osmium` package).
- `scripts/harvest_cc_graph.py`: streams the compressed Common Crawl domain-vertices file, reconstructs dot-separated reversed domains (e.g. `gr.example` becomes `example.gr`), restricts to Greek TLDs, deduplicates against a frozen reference SQLite database and writes both a complete seed list and deterministic pilot list. It does **not** make live requests.
- `scripts/deduplicate_cc_pending.py`: previews overlap against a frozen read-only reference, optionally snapshots the CC coordinator and marks its still-pending/cooldown known domains as skipped. It never removes accepted homepage decisions. The spider's matching `--exclude-known-db` guard prevents subsequent discovery from revisiting that reference cohort.
- `seeds/start_urls.txt`, `seeds/osm-greece.txt`, `seeds/commoncrawl-gr-2026.txt` and `seeds/commoncrawl-gr-2026-pilot.txt`: the surviving checked-in seed inputs. Large list imports belong in the durable frontier, not repeated seed-page loops.

An older online Common Crawl CDX lookup command and a redundant seed-file conversion command are **not included in this reduced branch**. The project uses the offline domain graph extractor and the provenance-preserving SQLite importer instead. Historical curated mini-list experiments are retained in Git history, not in this checkout.

## 14. Exports, sample, audit, score and report

`results.py` exports only domains with latest `decision='greek'`, HTTP 200, at least one word and `greek_share >= 0.5`. `hellas export` also writes diagnostic CSVs and summary JSON (source yields, frontier, decisions and run histories). `hellas analyze` uses these exports and available logs to create Markdown/JSON diagnostics.

`hellas sample` draws a **uniform random sample without replacement** from all accepted domains using `random.Random(seed).sample(...)`. The size and seed come from `config/project.yaml` (currently size 200, seed 3352606), and it saves **each original homepage text** in `output/sample/sample.jsonl`. It records N, n and a SHA-256 fingerprint of the full accepted-domain list, making stale samples detectable later.

`hellas audit` runs `spiders/audit.py` on those sampled domains. It fetches fresh homepages, tries the same host/scheme variants and bounded same-domain redirects, then recomputes the Greek share with the **same `greek.py` implementation**. A down or blocked sampled site fails the live check. `hellas score` treats absent or unsuccessful live audit outcomes as failures, writes a per-domain `sample_results.csv`, and calculates:

```text
p = k / n
P = N * p
Score = (0.75 * N + 0.25 * P) * p
```

This tests current site accessibility and consistency; it is **not fully independent of the original extraction algorithm**. Blank pages are excluded from the accepted list; if an accepted domain is blank during a later live audit, investigate and reconcile before freezing final evidence. A previously computed sample/score becomes stale if accepted-list membership changes, even when N stays constant.

`hellas prepare-submission` runs only on the merged default coordinator and verifies the accepted-list fingerprint plus a live score, then copies reviewed accepted domains and sample evidence to the Git-trackable `submission/` directory. `hellas report --team ... --github ...` uses `report/approach.txt` and generated results to produce a PDF. The assignment requires the notebook (`notebooks/assignment2_partA.ipynb`) and a report of at most three pages; verify the PDF page count yourself.

## 15. Observability and generated files

| Path | Meaning | Retention |
| --- | --- | --- |
| `output/crawl.sqlite3` | Authoritative merged coordinator | **Keep and back up** |
| `output/campaigns/<name>/round-NNNN/` | Per-round worker databases, merge copies, manifests, supervisor logs | Remove only after successful merge; v2 can prune |
| `output/campaigns/<name>/rounds.csv` | Per-round coordinator count changes | Keep for crawl narrative |
| `output/workers/<db-name>-<hash>/` | Per-worker Scrapy logs, run metrics, JOBDIR and worker snapshots | Old merged jobs can be archived/pruned |
| `output/backups/*.zip` | SQLite API snapshots with DB and selected exports/evidence | Keep significant checkpoints, delete redundant ones deliberately |
| `output/jobs/` | Default DB's per-job Scrapy resume queue | Keep for interrupted jobs only |
| `output/exports/` | Accepted domains and provenance/diagnostics | Regenerate after final merge |
| `output/sample/` | Random sample, live audit, score | Recreate after accepted-list changes |
| `output/analysis/` | Source-yield, run reports, log-derived diagnostics | Useful for report/optimization |
| `submission/` | Frozen, reviewed final evidence | Intended for Git submission |

`[ACCEPT]`, `[REJECT]`, `[DOWN]`, `[BLOCKED]`, `[COOLDOWN]`, `[QUEUE]`, `[DISCOVER]`, `[FINISH]` and `[MEASURE]` are operational events, not all equivalent counters. In particular, `[ACCEPT]` events in worker logs can include existing domains, while net growth is measured against the shared baseline and becomes authoritative only after a completed merge.

## 16. Limits, risks and invariants

- **Exact qualification rule:** do not loosen 0.50 or substitute a `.gr` heuristic for homepage classification.
- **No global politeness coordination:** even separate Common Crawl and verification cohorts can fetch the same domain when discovered through links; there is no shared one-request-per-second-per-domain limiter.
- **Conservative redirects:** cross-domain HTTP redirects are not followed, even if they lead to a legitimate Greek website; such sites may be missed until independently discovered under their destination domain.
- **Non-rendering text extractor:** hidden CSS, consent notices, bot challenges and JavaScript-only pages can bias a deterministic check. The audit shares its extraction code, so review borderline sites separately.
- **Source heuristics can bias throughput:** high ranked sites and source diversity govern which candidates are checked first, not the Greek threshold; historical yields may be stale or selection-biased.
- **Expected errors are not language failures:** DNS/TLS/timeout/HTTP errors, robots blocks, blank pages, and temporary cooldowns deserve different operational responses.
- **Merge recency is timestamp-based:** conflicting updates from overlapping workers may overwrite one another; preventing duplicate domain ownership is more reliable than trusting conflict resolution.
- **Output can grow rapidly:** retain snapshots deliberately, watch disk headroom, and keep successful merge manifests. A low-disk guard checks between rounds, not continuously during each round.
- **Reproducibility requires matched versions:** config, domain normalization, worker partition denominator, source code and sample seed should match the recorded run.
- **Intermediate snapshots are not final results:** a published `n15591` release contains that frozen coordinator; live campaigns and newer reports do not mutate a GitHub Release asset.

## 17. Source-file map

The path names below are repository-relative; this table maps the reduced branch, not obsolete experimental scripts. Files marked optional require their extras to be installed.

| File / directory | Responsibility and main entry points |
| --- | --- |
| `README.md` | Entry point, scope and documentation links |
| `docs/PROJECT_OVERVIEW.md` | Concise conceptual overview |
| `docs/ARCHITECTURE.md` | Technical mechanics and source map |
| `docs/OPERATIONS.md` | Runnable lifecycle commands and safety checklist |
| `config/project.yaml` | All run modes, network/policy/qualification limits, sources, sample seed and DB path |
| `pyproject.toml`, `uv.lock`, `.python-version` | Package entry point, Python dependencies and reproducible environment |
| `scrapy.cfg` | Scrapy application configuration |
| `src/greekcrawler/cli.py` | `hellas` CLI; crawl subprocess, bounded jobs, continuous loop, export/audit/score/merge/snapshot commands |
| `src/greekcrawler/config.py` | YAML loader, project root, validation, config hash, worker workspace naming |
| `src/greekcrawler/urls.py` | URL normalization, registrable domains, homepage alternatives, hash partition |
| `src/greekcrawler/greek.py` | HTML text extraction, Unicode word counting, >=0.50 decision |
| `src/greekcrawler/redirects.py` | Safe bounded same-domain HTTP redirect following and diagnostics |
| `src/greekcrawler/policy.py` | Host exclusions, source penalties, targeted promotion, exponential cooldown logic |
| `src/greekcrawler/frontier_queue.py` | Source-diverse ranked startup candidate selection |
| `src/greekcrawler/settings.py` | Scrapy network limits, middleware, retry and SQLite pipeline registration |
| `src/greekcrawler/spiders/web.py` | Main discovery and homepage-check spider; seeds, links, sitemap, HTTP results and errors |
| `src/greekcrawler/spiders/audit.py` | Live random-sample recheck using the same classification rule |
| `src/greekcrawler/spiders/domain_slot.py` | Domain-shared throttling slot, private-target rejection, configured skip application |
| `src/greekcrawler/storage.py` | SQLite schema/migrations, item persistence, frontier and recovery selection, source reports, merge |
| `src/greekcrawler/collaboration.py` | Consistent ZIP snapshots, integrity doctor, pending handoff import/export, submission freeze |
| `src/greekcrawler/run_metrics.py` | Per-job starting baseline and post-job accepted/check/cooldown gains |
| `src/greekcrawler/results.py` | Accepted list/CSV exports, random sampling, live score calculation |
| `src/greekcrawler/analysis.py` | Aggregate diagnostic JSON/Markdown and available crawl-log parsing |
| `src/greekcrawler/console.py` | Compact human-readable Scrapy console event filtering |
| `src/greekcrawler/report.py` | PDF report/figure generation from final score and exports |
| `scripts/overnight_campaign.py` | Local concurrent worker rounds; snapshots, merge, manifests, safe retention (v2) |
| `scripts/ingest_candidates.py` | One-time bulk domain import to SQLite with provenance, no crawling |
| `scripts/harvest_osm_websites.py` | Offline OSM PBF website-tag extraction |
| `scripts/harvest_cc_graph.py` | Offline Common Crawl reversed-domain extraction, frozen-reference deduplication and deterministic pilot list |
| `scripts/deduplicate_cc_pending.py` | Dry-run / backup-backed reference-domain cleanup for the independent CC frontier |
| `seeds/` | Default and curated URL lists, plus generated domain candidate input files |
| `examples/site/` | Offline Greek-check demonstration fixtures |
| `tests/` | Unit and spider tests for rule, URL/domain handling, policy, crawl modes, partition/merge and recovery |
| `notebooks/assignment2_partA.ipynb` | Assignment notebook for sample/score/figures |
| `report/approach.txt` | Narrative input to PDF report generator |
| `submission/` | Reviewed, Git-trackable final accepted list and sample evidence |
| `.github/workflows/ci.yml` | Repository CI workflow |
| `output/` | Entire local-generated state (databases, backups, logs, campaigns, exports, sample); Git-ignored |

## 18. Terminal and log message reference

`cli.run_spider()` captures the **full Scrapy output** to the database-specific `logs/<job>.log`; `console.CompactConsole` filters the terminal for significant events. Some detailed `[REDIRECT]`, `[HOME-FALLBACK]`, `[FRONTIER-PLAN]` and `[INVALID-URL]` messages may appear only in the full log; this does not mean they were not recorded.

| Marker / field | Emitted by | Meaning / how to interpret it |
| --- | --- | --- |
| `[START]` | `web.start()` | Run mode, worker owner, eligible pending domains or seed count |
| `[POLICY]` | `web.start()` | Previously skipped/restored and currently cooling domains loaded from DB |
| `[EXCLUDE]` | `web.start()` | A separate frozen database of known domains was loaded; guard active |
| `[FRONTIER-PLAN]` | `web.start()` | Number eligible, selected from the startup queue and source-focus share |
| `[FRONTIER]` | `web.start()` | Startup queue size; some domain budget reserved for newly found links |
| `[DISCOVER]` | `web._save_candidate()` | A candidate was recorded, **not** necessarily checked or accepted |
| `[QUEUE]` | `web._discover()` | A website's homepage request was scheduled |
| `[SEED-PAGE]` | `web.start()` | A deep directory URL was separately scheduled after its homepage |
| `[REDIRECT]` / `[REDIRECT-STOP]` | spider | In-domain redirect hop scheduled / redirected request refused (loop, foreign domain, limit, missing location) |
| `[HOME-FALLBACK]` | spider | Transport failure caused a different homepage host/scheme variant to be tried |
| `[ACCEPT]` | spider | HTTP-200 HTML homepage has nonzero word count and Greek share ≥ 0.5 |
| `[REJECT]` | spider | HTTP-200 HTML homepage classified `not_greek` or `blank`; not a transport failure |
| `[BLOCKED]` | spider | HTTP 401/403 or robots denial; not evidence of non-Greek content |
| `[DOWN]` | spider | Homepage alternatives exhausted after non-HTML, non-success or disallowed redirect outcome |
| `[COOLDOWN]` | spider | Temporary network/server/rate-limit failure; emits reason, failure number and retry delay |
| `[DEFER]` | spider | Request/domain budget reached without a terminal homepage decision; candidate may stay pending |
| `[SKIP]` / `[INVALID-DOMAIN]` | spider | Policy/exclusion or invalid candidate; preserved as skipped evidence |
| `[DNS]` / `[TLS]` / `[RETRY]` / `[SIZE]` | `console.py` | Compact diagnostics; inspect complete Scrapy log for specific exceptions |
| `[ERROR]` / `[SCRAPY]` | spider / console | Fetch or asynchronous error; read full log if a job fails |
| `[FINISH]` | `web.closed()` | Job-level request/candidate/classification and error **event** counts |
| `[MEASURE]` | `run_metrics.py` via CLI | Start-cohort comparisons and net accepted growth for that **worker job** |
| `ROUND N MERGED` | orchestrator | Coordinator has absorbed all stopped workers of that round; authoritative round growth |
| `PRUNE round-...` | orchestrator | Old confirmed-merged round data was deleted to recover disk; current coordinator unaffected |

`[MEASURE] outcomes=...` counts initial-cohort homepages with an observation, while `classified=...` counts actual language-classified homepages. `accepted=...` in that line is the number currently accepted *within the original eligible cohort*; `net new Greek=...` is the change in accepted membership across the whole job. `[FINISH] greek=...` counts Greek acceptance events **during that job**, which may include domains already accepted in a previous database snapshot; do not sum it across workers to estimate the globally unique total. The reliable final N is `hellas doctor`/`hellas status` on the **stopped merged coordinator**.

## 19. Testing, safe cleanup and compatibility

The project includes fast offline regression tests for URL validation, Unicode classification, source policy, retries/cooldowns, domain slots, DNS/TLS and redirect fallbacks, discovery queue budgets, verification-only and recovery flows, SQLite snapshots/merges, reference exclusions, random sampling, and collaboration. The most valuable tests are those guarding actual past failure modes; they remain even in the reduced branch. Use `uv run --locked python -m pytest -q` after each refactor and at least one bounded crawl against a disposable independent SQLite file before promoting the branch to `main`.

Removed from this experimental branch: the old CDX lookup command/module, a duplicate CLI seed-file converter, an older recovery-inspection helper, an obsolete manual disk-cleanup script that assumed the default database's snapshot location, and three historical tiny curated seed lists. These removals do **not** change the four crawler modes, SQLite schema, registered-domain partitioning, explicit recovery, audits, report generation, or the current Common Crawl bulk importer. Git history retains the removed scripts and lists if they prove useful again.

The uploaded review archive intentionally omitted the large committed seed list, `uv.lock`, the demo HTML examples and some repository metadata; this experimental **patch** changes only listed tracked paths. Apply it on a separate branch in a **complete Git checkout**, rather than replacing your entire working tree with the review archive.
