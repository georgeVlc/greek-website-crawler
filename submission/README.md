# Frozen submission artifacts

This directory is intentionally tracked by Git. It starts without crawl results.

After the final crawl, run `uv run hellas export`, `uv run hellas sample`,
`uv run hellas audit`, and `uv run hellas score`. Check the audit and only then
run `uv run hellas prepare-submission` to place the **reviewed** accepted-domain
list and reproducible sample/homepage-text evidence here.

Never commit incomplete sample evidence, unreviewed output, private API keys,
random local SQLite databases, or Scrapy JOBDIR files. The final notebook and
three-page PDF report are managed separately in `notebooks/` and `output/report/`.
