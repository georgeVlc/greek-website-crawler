# Greek website crawler — teammate setup, continuous crawling and merge

This guide covers a **two-person, two-computer** session using the current `hellas` CLI. One person is the **coordinator** (worker `0/2`); the other is the **teammate** (worker `1/2`). Run every command from the `greek-website-crawler` project root unless stated otherwise. Examples are for **Linux/Bash**.

**Key idea:** GitHub tracks code, tests, configuration and documentation. A **private GitHub Release asset** shares the starting SQLite snapshot. Each worker crawls into a **different local SQLite file**; tomorrow we stop both, take consistent snapshots and merge them into the coordinator's original database. Never commit live SQLite files or copy a running SQLite database directly.

Repository: `georgeVlc/greek-website-crawler` (private; coordinator must invite teammate with access).

## 0. Prerequisites and rules

- Install Git, GitHub CLI (`gh`) and [`uv`](https://docs.astral.sh/uv/getting-started/installation/). Python 3.12 is installed through `uv` below. Authenticate GitHub with `gh auth login --web --git-protocol https` and check `gh auth status`.
- Both people use the **same Git commit**, `config/project.yaml`, seed files, and `--worker` denominator (`/2`). Do not change the worker count in the middle of a session.
- Use a truthful user agent containing your own contact address in **each shell** before network crawling; the application does not automatically load `.env`.

Set the user agent on each computer before running a network crawl:

```bash
export HELLAS_USER_AGENT='GreekAcademicBot/0.1 (+mailto:YOUR_REAL_EMAIL@example.com)'
```

- **No simultaneous unpartitioned crawl** (`0/1`) or final audit while the two partitioned crawlers are running. Each worker uses its own per-registrable-domain downloader delay; the two machines do not share a global rate limiter. Domain ownership reduces overlap but redirects can cross domains. Observe network logs and keep the configured 1.25-second domain delay and `ROBOTSTXT_OBEY=True`.
- The acceptance rule is **homepage only**; at least 50% Greek-only Unicode-letter words, grouped by one registrable domain. DNS failures, blocked pages, timeouts, cooldowns and blank pages are **not** accepted Greek websites. The final independent audit happens **after** merging.
- The code's per-run budgets are intentional. `--continuous` repeats bounded jobs and stops on Ctrl+C; it does not disable politeness or retries.

## 1. Coordinator: push the updated source to GitHub

Stop all running crawlers, then verify the checkout and tests:

```bash
cd ~/Documents/projects/school_projects/greek-website-crawler
uv sync --locked --all-extras
uv run --locked pytest -q
uv run --locked hellas doctor

git status --short
git check-ignore -v output/crawl.sqlite3   # should say output/ is ignored
```

Place this guide in `docs/COLLABORATION_QUICKSTART.md`. Stage and **review** files before pushing:

```bash
git add -A
git diff --cached --check
git diff --cached --stat
git status --short
# STOP if you see output/, a .sqlite3 file, .env, credentials, or unwanted files.
git commit -m "Add continuous partition crawling and teammate workflow"
git push -u origin HEAD
```

If `git ls-files output/` prints any tracked database/output paths, remove them from Git's **index** before committing (`git rm --cached PATH`), not from disk. Do not `git add -f` the database. If you have not authenticated, run `gh auth login --web --git-protocol https` and `gh auth setup-git` first.

## 2. Coordinator: share **one consistent starting database**

Create a snapshot after the crawl has stopped. **Use a fresh name** if the example name already exists:

```bash
uv run --locked hellas snapshot --name team-baseline-2026-12-05
unzip -t output/backups/team-baseline-2026-12-05.zip
```

Publish the ZIP as an asset of a **private GitHub Release**, not as a Git commit. Verify that the repository is private before uploading the retained homepage text (the next command should output `true`):

```bash
gh repo view georgeVlc/greek-website-crawler --json isPrivate --jq .isPrivate
gh release create crawler-baseline-2026-12-05 \
  output/backups/team-baseline-2026-12-05.zip \
  --repo georgeVlc/greek-website-crawler \
  --target "$(git rev-parse HEAD)" \
  --title "Private crawler starting snapshot — 2026-12-05" \
  --notes "Same starting frontier for workers 0/2 and 1/2. Keep private."
```

The release tag also pins the matching source commit. The repo must remain private and the teammate must have access. Snapshot archives contain retained homepage content; do not make this a public data release without a separate review.

Now create your **worker database** from the snapshot. **Keep `output/crawl.sqlite3` unchanged** as the coordinator database for tomorrow's merge:

```bash
mkdir -p output
test ! -e output/worker-0.sqlite3 || { echo 'worker-0.sqlite3 exists: do not overwrite'; exit 1; }
unzip -p output/backups/team-baseline-2026-12-05.zip output/crawl.sqlite3 \
  > output/worker-0.sqlite3
uv run --locked hellas doctor --db output/worker-0.sqlite3
```

## 3. Teammate: clone, install and download the **same snapshot**

The coordinator must invite the teammate to the private GitHub repository; the invite must be accepted. On the teammate's computer:

```bash
gh auth login --web --git-protocol https   # once per machine
gh repo clone georgeVlc/greek-website-crawler
cd greek-website-crawler
git checkout crawler-baseline-2026-12-05  # use the source version from the release

uv python install 3.12
uv sync --locked --all-extras
uv run --locked pytest -q

mkdir -p output/backups
gh release download crawler-baseline-2026-12-05 \
  --repo georgeVlc/greek-website-crawler \
  --pattern 'team-baseline-2026-12-05.zip' \
  --dir output/backups
unzip -t output/backups/team-baseline-2026-12-05.zip

test ! -e output/worker-1.sqlite3 || { echo 'worker-1.sqlite3 exists: do not overwrite'; exit 1; }
unzip -p output/backups/team-baseline-2026-12-05.zip output/crawl.sqlite3 \
  > output/worker-1.sqlite3
uv run --locked hellas doctor --db output/worker-1.sqlite3
uv run --locked hellas status --db output/worker-1.sqlite3
```

Set `HELLAS_USER_AGENT` with the teammate's **own real contact email** before starting any crawl. Never copy a `.venv/` folder between machines. It is normal that the Git clone has no data until the snapshot is extracted.

## 4. Start partitioned, continuous acquisition

Start the two commands **on the two different computers** and leave them running until ready to stop. `targeted` both discovers new candidate domains and verifies eligible homepages.

**Coordinator (`0/2`):**

```bash
uv run --locked hellas crawl \
  --mode targeted --continuous --worker 0/2 \
  --db output/worker-0.sqlite3 --job team-crawl
```

**Teammate (`1/2`):**

```bash
uv run --locked hellas crawl \
  --mode targeted --continuous --worker 1/2 \
  --db output/worker-1.sqlite3 --job team-crawl
```

Each batch receives a distinct internal job ID and retains its own log/comparison report under `output/workers/...`. **Press Ctrl+C once** to request a graceful stop; allow Scrapy to finish its shutdown before sharing or merging anything. Never run two crawlers against the same SQLite file.

**Limitation:** a worker saves discovered domains owned by the other worker, but the other worker does **not** receive them live. The new candidates become available after merging and starting the next shared round. Do not expect both workers' accepted counts simply to add: they share the same starting dataset.

### Other supported crawl modes (run as a *single* worker, or supply your partition flags)

| Command suffix | Purpose |
| --- | --- |
| `crawl --mode focused --job smoke-01` | Small, bounded seed smoke test |
| `crawl --mode balanced --job balanced-01` | Greek-hinted acquisition and homepage checks |
| `crawl --mode targeted --job targeted-01` | Balanced plus selected broader leads; good default for acquisition |
| `crawl --mode broad --job broad-01` | Widest discovery; can create low-yield backlog |
| `crawl --verify-only --verify-pool balanced --max-domains 450 --job verify-01` | Verify saved balanced-eligible pending homepages, **no discovery** |
| `crawl --verify-only --verify-pool broad-only --max-domains 450 --job verify-broad-01` | Verify unhinted pending homepages separately |
| `crawl --verify-only --verify-pool all --max-domains 450 --job verify-all-01` | Verify either pending pool |

Prefix these commands with `uv run --locked hellas`. For a partitioned crawl, add `--worker 0/2 --db output/worker-0.sqlite3` or `--worker 1/2 --db output/worker-1.sqlite3` and avoid overlapping sessions. `--max-domains` is available only in verification-only mode and currently caps at **450**. `--continuous` is for acquisition, **not** `--verify-only`.

Monitor each worker's results without stopping their database:

```bash
uv run --locked hellas status --db output/worker-1.sqlite3
uv run --locked hellas analyze --db output/worker-1.sqlite3
```

The coordinator should substitute `worker-0.sqlite3`. DNS errors and cooldowns are not necessarily bugs; inspect the run logs and classified counts. Do not bypass robots restrictions, TLS checks or 429 responses.

## 5. Teammate: stop and share the results snapshot

After Ctrl+C completes and **no crawler is active**, the teammate runs:

```bash
uv run --locked hellas doctor --db output/worker-1.sqlite3
uv run --locked hellas snapshot \
  --db output/worker-1.sqlite3 --name teammate-w1-2026-12-06
```

For an explicit `--db`, the snapshot is stored beneath the worker's own `output/workers/.../backups/` path, printed by the command. Upload that ZIP as a **new asset** to the existing private release:

```bash
FRIEND_SNAPSHOT="$(find output/workers -type f \
  -path '*/backups/teammate-w1-2026-12-06.zip' -print -quit)"
test -n "$FRIEND_SNAPSHOT" && test -f "$FRIEND_SNAPSHOT"
gh release upload crawler-baseline-2026-12-05 "$FRIEND_SNAPSHOT" \
  --repo georgeVlc/greek-website-crawler
```

If the friend does not have permission to upload release assets, privately transfer this ZIP to the coordinator instead (not through a Git commit). Use a new snapshot name each round.

## 6. Coordinator: stop, download, merge and validate

**Both** workers must have stopped. First preserve the coordinator's current data and local worker results:

```bash
uv run --locked hellas snapshot --name before-team-merge-2026-12-06
uv run --locked hellas snapshot \
  --db output/worker-0.sqlite3 --name owner-w0-2026-12-06

mkdir -p output/incoming
gh release download crawler-baseline-2026-12-05 \
  --repo georgeVlc/greek-website-crawler \
  --pattern 'teammate-w1-2026-12-06.zip' --dir output/incoming

unzip -t output/incoming/teammate-w1-2026-12-06.zip
unzip -p output/incoming/teammate-w1-2026-12-06.zip output/crawl.sqlite3 \
  > output/incoming/teammate-w1-2026-12-06.sqlite3

uv run --locked hellas merge --db output/crawl.sqlite3 \
  output/worker-0.sqlite3 \
  output/incoming/teammate-w1-2026-12-06.sqlite3

uv run --locked hellas doctor
uv run --locked hellas analyze
uv run --locked hellas status
uv run --locked hellas snapshot --name after-team-merge-2026-12-06
```

`merge` deduplicates registrable-domain records and history events and keeps the most recent homepage decision. **Do not overwrite** `output/crawl.sqlite3` with a teammate's database; only merge into it. If you run another round, produce a **new shared baseline snapshot** from the merged coordinator database and distribute two fresh worker copies. Do not overwrite or mix yesterday's unmerged worker files.

## 7. End-of-project audit (coordinator only)

Do the final evaluation **after** all crawling and merging. The reported “Greek accepted” count is not the independent audit precision.

```bash
uv run --locked hellas export
uv run --locked hellas sample
uv run --locked hellas audit
uv run --locked hellas score
uv run --locked hellas prepare-submission
```

The sample must use a fixed seed and at least 200 accepted domains (or all when fewer than 200); a live audit must verify their homepages independently. Only the reviewed/frozen `submission/` artifacts should be committed to Git. `output/`, `.sqlite3`, `.env`, logs, `.venv/` and active Scrapy queues stay private and outside Git.

## Troubleshooting checklist

- **`--continuous` not recognized:** the source update was not pushed/pulled; run `git log -1 --oneline` and `uv run --locked hellas crawl --help` on both machines.
- **No data after cloning:** download the private release asset and extract the embedded `output/crawl.sqlite3` into your worker DB path.
- **`gh` access denied:** accept the private repo invitation; authenticate with an account that has repository access. Publishing a release asset also requires sufficient write permission.
- **`--max-domains must be 1..450`:** normal in verification-only mode; the configured cap is 450 per job. Continuous acquisition does not use this flag.
- **Lots of DNS/cooldown results:** check if only the bare domain fails while `www` works, and inspect fallback logs. Do not equate cooldown with a Greek-language rejection.
- **Ctrl+C / partial results:** wait for shutdown, then take a snapshot; current observations are already persisted in SQLite.
- **Merge questions:** check that input DBs come from stopped workers, that the coordinator was backed up, and that both workers shared the **same original baseline** and partition denominator.
