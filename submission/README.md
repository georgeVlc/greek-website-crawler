# Frozen crawl evidence

The [submission notebook](../notebooks/assignment2_partA.ipynb) reads these files directly. The snapshot contains 48,153 accepted domains from the 8 December 2026 merged crawl.

| File | Contents |
| --- | --- |
| `accepted_domains.txt` | Full sampling population in alphabetical order, one domain per line. |
| `sample_domains.txt` | The 200 domains in draw order, using seed 3352606. |
| `sample.jsonl` | One record per sampled domain with the homepage URL, crawl timestamp, and extracted homepage text. |
| `crawl_records.csv.gz` | One row per domain, ordered by domain, with the recorded decision, HTTP status, word count, Greek-word share, and discovery method from the SQLite `domains` table. |
| `sampling.json` | Population and sample sizes, seed, release tag, and SHA-256 checksums for the source database, accepted list, sample texts, and compressed crawl records. |

The full database is also available as a [release asset](https://github.com/georgeVlc/greek-website-crawler/releases/tag/combined-overnight-20261208). Run All uses the files in this directory. It writes the per-domain checks and report figures under `output/notebook-combined-20261208/`.
