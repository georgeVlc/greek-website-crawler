# Project overview — Hellas Greek website crawler

*A concise project overview; detailed implementation and commands are in [Technical reference](ARCHITECTURE.md) and [Operations](OPERATIONS.md).*

## 1. Purpose and output

The project implements a reproducible procedure for finding Greek-language websites on the public web. The unit of observation is a **registrable website domain**, not each page or subdomain. Candidates can originate from initial URL lists, structured data (such as OpenStreetMap), the Common Crawl domain graph, sitemaps and hyperlinks followed from previously fetched sites. A candidate is not accepted merely because its address ends in `.gr`, because it was found by a Greek source, or because some internal article is in Greek: the crawler must retrieve its homepage and classify the homepage text.

The official decision rule is intentionally simple and auditable. After parsing the returned HTML and excluding selected non-content elements, the crawler tokenizes Unicode alphabetic words. A word is Greek only if all of its letters belong to the specified Greek Unicode ranges. A nonempty HTTP-200 HTML homepage is accepted when at least **50%** of its words are Greek. This deterministic approach avoids an opaque machine-learning classifier and makes each decision explainable through stored word counts, Greek share, original URL and timestamp.

The principal submission artifact is a list of unique accepted domains. Additional evidence includes the full domain frontier, discovery provenance, error and HTTP outcome records, random sample text, live recheck results, a reproducible score and a short PDF report. The accepted list is a point-in-time result: websites can change language, become unreachable or start redirecting after the original crawl.

## 2. System at a glance

The system has four connected stages. **Acquisition** converts seed URLs or external datasets into domain candidates. **Discovery** fetches homepages and selected internal pages and sitemaps, extracting links whose registrable domains become new candidates. **Verification** tries each candidate's homepage variations and evaluates the Greek-word rule. **Evidence and collaboration** persist decisions, merge independently crawled partitions, export results, and draw and recheck a random sample.

Scrapy supplies asynchronous HTTP downloading, robots handling, timeouts, retries and request scheduling. Python modules supply normalization, domain partition ownership, prioritization, classification and explicit redirect handling. SQLite stores the durable shared research state. The Scrapy `JOBDIR` is separate: it is only a resumable request queue for one named job and cannot replace the SQLite frontier across new jobs and worker merges.

The four discovery modes differ in **breadth, not qualification rules**. `focused` is a tiny seed-site trial, `balanced` is conservative discovery and checking, `targeted` prioritizes likely Greek sites and productive discovery sources, and `broad` explores widely. A `--verify-only` run spends its quota on previously saved *pending* domains without following links; `--recover` explicitly revisits particular failed cohorts. Continuous mode repeats bounded jobs with fresh identifiers. A campaign runner coordinates several local, independent worker databases and merges them after each completed round.

## 3. Reliable networking and accountable decisions

Each website has four homepage candidates, tried in order: HTTPS bare host, HTTPS `www`, HTTP bare host and HTTP `www`. An unavailable DNS hostname can be skipped for later protocol variants; TLS certificate errors are not bypassed. HTTP redirects (301, 302, 303, 307 and 308) are followed manually for at most four hops and only within the original registrable domain. A cross-domain redirect is recorded as a failure for the original site, rather than silently fetching a different worker's site. HTTP-200 HTML may be classified; 401/403 and robots denials are blocked; 429 and configured transient server errors are temporarily cooled down. A persistent transport problem is recorded distinctly from a non-Greek homepage.

Each Scrapy process limits requests to one at a time per registrable domain and delays them by 1.25 seconds; the overall concurrency budget is configurable. **Separate processes or machines do not share a global rate limiter.** Multiple independent campaigns must partition their target domains or otherwise coordinate overlapping hosts. Domain ownership uses a stable SHA-256 hash modulo the global worker count, which can divide work between computers when all workers use the same denominator and the same starting snapshot.

## 4. Database and repeatability

The database keeps five complementary tables: `frontier` (candidate and scheduling state), `domains` (latest homepage decision, compressed text and metadata), `observations` (append-only fetch history), `discoveries` (link provenance) and `policy_events` (exclusion history). Common frontier states are `pending`, `cooldown`, `skipped` and `done`. These states are not interchangeable with homepage decisions such as `greek`, `not_greek`, `blank`, `blocked` and `down`. Repeated or temporarily failed requests must not be interpreted as negative language decisions.

Workers use **separate SQLite files**. To merge, stop all workers, produce consistent SQLite backup ZIPs, extract them into separate databases, and merge into a backed-up coordinator or a *new copy* of it. The merger deduplicates discovery and observation events by UUID and selects the latest homepage decision by `checked_at`, so overlapping worker fetches are a source of avoidable conflict. The campaign runner automates snapshotting, round merge, integrity checks and retention of only confirmed merged history. Its per-checkout lock prevents two campaign runners from using the same checkout simultaneously; a separate Git worktree was used for concurrent verification and Common Crawl campaigns.

The database and crawl logs are local research artifacts under Git-ignored `output/`. Code and seed lists are version-controlled; large graph downloads and snapshots should not be. Snapshots contain `output/crawl.sqlite3` inside the ZIP even when the source coordinator has a custom filename, and the snapshot path itself is derived from that coordinator's output workspace.

## 5. Sampling, evaluation and known limitations

From the sorted accepted-domain list, the project chooses a uniform pseudo-random sample without replacement using a configured seed. It stores the sampled domains, **archived homepage texts** and a SHA-256 fingerprint of the complete accepted list. The live audit revisits each sampled homepage with the same network and Greek-classification rules, so an unavailable sampled website fails the live check. With `N` accepted domains, `n` audited samples and `k` successful live checks, the estimate and official score are:

```text
p = k / n
P = N × p
Score = (0.75 × N + 0.25 × P) × p
```

Any new merge or crawl that changes accepted-list membership invalidates the previously drawn sample and score, even if the total count happens to stay equal. The final audit must therefore follow the final merge. The audit measures **live recheck consistency and reachability**, not independent human-verified language precision, because it reuses the same extraction/classification implementation.

The system also has deliberate limitations. It does not render JavaScript, and CSS-only hidden text can still influence extraction. Conservative cross-domain redirects may create false negatives. A `.gr` domain is a useful discovery hint but not a guarantee of Greek content, and datasets often contain dead hosts. The priority heuristic and existing seeds influence which sites get checked first. Lastly, per-domain politeness is enforced inside one Scrapy process, not globally across independent machines.

## 6. Practical workflow

The usual operational path is to install with `uv`, set a contact-bearing User-Agent, import seeds into a **stopped** coordinator, perform a bounded crawl or campaign, inspect `[MEASURE]`/`[FINISH]` events, snapshot successful rounds, and merge only stopped databases. When acquisition is complete, run `hellas export`, `hellas sample`, `hellas audit`, `hellas score`, and finally prepare submission evidence from the default merged coordinator. Full commands, including two-machine partitioning and safe recovery, are in [Operations](OPERATIONS.md); the precise message and database semantics are in [Technical reference](ARCHITECTURE.md).
