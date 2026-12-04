# acquisition v2 — curated pilot seeds and deep-link scheduling

This **small pilot** uses 11 new source URLs from the team's 110-row web-research list, not all entries.
The original list reports `R?` for every robots check and does not measure distinct outbound
registrable domains, so **do not call it a fully verified crawl-permission list**.
The shortlist was checked through live indexed pages for visible outbound website links;
access, page contents and crawling permissions may change. The spider still obeys robots.txt.

## why the source change matters

The original crawler reads the full seed URL but schedules only its registrable-domain
homepage first. An explicit directory path like `https://pac.gr/members/` is normally lost
at startup because it is not considered an internal page until the homepage is verified.
This patch enqueues that *exact seed path* separately as `kind=page`, while the homepage
remains the only place where Greek eligibility is judged. It respects Scrapy robots,
rate-limiting, request budgets, duplicate filtering and the normal domain partition.
Root-only seeds behave as before.

## installation

From the GitHub project root, after a database snapshot and with no running crawls:

```bash
unzip -o ~/Downloads/greek-crawler-acquisition-v2-pilot.zip -d .
uv run pytest -v
uv run hellas doctor
```

This patch **does not modify `seeds/start_urls.txt`, your SQLite database, or your lockfile**.
The alternate seed file contains only new discovery sources, while the spider also
continues from the persistent SQLite frontier.
All 110 researched sources are preserved in `docs/acquisition_v2_seed_inventory.tsv`.
The pilot file is tracked separately in `seeds/acquisition_v2_pilot.txt`.

## run a measured pilot

```bash
uv run hellas snapshot --name before-seed-pilot
uv run hellas crawl --mode balanced --seeds seeds/acquisition_v2_pilot.txt --job acq-v2-seeds-01
uv run hellas analyze
cat output/analysis/runs/acq-v2-seeds-01.md
uv run hellas status
```

On an existing database, the run-specific **net new accepted** and source-yield reports
matter more than a raw list of discoveries. Repeated seeds still fetch homepages, but
known-domain deduplication prevents multiple distinct website counts.

## important cautions

- robot.txt eligibility and service terms must be rechecked before bulk page extraction.
- a source URL need not pass the Greek-word rule to be useful; every resulting domain
  must independently pass the *homepage* test.
- avoid treating the `seed` discovery method as a source-quality guarantee.
- Wikipedia is absent from the provided 110 entries. Add its API/dump-based
  external-link acquisition as a separate phase, after this pilot. Do not rely on
  crawling `wikipedia.org` with a large number of article URL seeds.
- high-volume business registries like UHC/ACCI are deferred until we establish
  that their public records actually expose website URLs and their policies allow collection.
- this is a **seed pilot and bug fix**, not the full Acquisition v2 ranking overhaul.
