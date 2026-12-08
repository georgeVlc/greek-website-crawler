# Greek website crawler

Scrapy + SQLite crawler for **Assignment 2, Part A**. The crawler finds distinct registrable domains, inspects each homepage, and accepts it when **at least 50% of its words are Greek** under the assignment's Unicode rule. It supports persistent discovery, bounded crawl modes, independent workers, database merging, and reproducible sample/audit/score output.

## Start here

- **[Submission notebook](notebooks/assignment2_partA.ipynb)** — from the repository root, run `uv sync --locked --all-extras` followed by `uv run --locked jupyter lab notebooks/assignment2_partA.ipynb`. Select the project’s Python kernel and **Run All**. The notebook uses the [included crawl evidence](submission/) to draw the 200-domain sample, compute the saved-homepage score, and generate three figures. Only the optional live audit contacts websites. The annotated figures notebook uses an earlier local dataset.
- **[Run the Common Crawl campaign](docs/OPERATIONS.md)** — short, complete workflow: install, import the new `.gr` seed list, run a pilot, start an automated discovery + verification campaign, monitor, stop, and transfer/merge its results.
- **[Architecture and source-file map](docs/ARCHITECTURE.md)** — indexed explanation of fetching, network failures, redirects, classification, scheduling, SQLite, partitioning, merging, and where each part is implemented.

### Quick installation

```bash
git clone https://github.com/georgeVlc/greek-website-crawler.git
cd greek-website-crawler
uv sync --locked --all-extras
export HELLAS_USER_AGENT='GreekAcademicBot/0.1 (+mailto:YOUR_EMAIL@example.com)'
```

For the current Common Crawl workflow, use **a new, separate SQLite database** as shown in [Operations](docs/OPERATIONS.md). Do not import its candidates into an actively running verification coordinator.

### Essential commands

```bash
# Bounded discovery + homepage verification
uv run --locked hellas crawl --mode targeted --job targeted-001

# Check previously discovered pending domains (without discovering more)
uv run --locked hellas crawl --mode balanced --verify-only \
  --verify-pool all --max-domains 450 --job verify-001

uv run --locked hellas status
uv run --locked hellas doctor
```

The commands above use the **default** database (`output/crawl.sqlite3`); pass `--db PATH` to work on a separate dataset. The long-running, multi-worker command for the new Common Crawl cohort is in [Operations](docs/OPERATIONS.md#4-run-the-full-campaign).

Generated data, logs, SQLite databases and snapshots live under `output/` and are excluded from Git. Share frozen SQLite snapshots as release assets, not commits. The published intermediate baseline is [15,591 Greek domains (December 6, 2026)](https://github.com/georgeVlc/greek-website-crawler/releases/tag/crawler-data-2026-12-06-n15591); it is not the current live coordinator.
