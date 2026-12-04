"""User-facing commands for one end-to-end assignment workflow.

All default paths and limits are shared through config/project.yaml.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from greekcrawler.config import PROJECT_ROOT, load_config, workspace_for_db
from greekcrawler.console import CompactConsole


def demo() -> None:
    """Classify four saved HTML examples without launching Scrapy or using the network."""
    from greekcrawler.greek import check_html
    from greekcrawler.storage import connect, save_observation

    folder = PROJECT_ROOT / "output" / "demo"
    folder.mkdir(parents=True, exist_ok=True)
    db = connect(folder / "demo.sqlite3")
    print("\nOffline demo: official homepage Greek-word rule\n")
    for file in sorted((PROJECT_ROOT / "examples" / "site").glob("*.html")):
        text, stats = check_html(file.read_text(encoding="utf-8"))
        domain = f"{file.stem}.demo.test"
        save_observation(db, {
            "kind": "homepage", "domain": domain,
            "url": f"https://{domain}/", "final_url": f"https://{domain}/",
            "status_code": 200, "text": text, "discovery_method": "offline_fixture",
            "discovery_mode": "demo", "run_id": "demo", "policy_version": "partA",
            **stats,
        })
        print(f"{file.name:<22} {stats['decision']:<11} "
              f"{stats['greek_word_count']}/{stats['word_count']} Greek words")
    db.commit()
    db.close()
    print("\nSaved: output/demo/demo.sqlite3 (demo data only)")


def run_spider(name: str, cfg: dict, *, spider_args=None, output=None, job=None,
               db=None, workspace="output") -> None:
    """Run the Scrapy spider with the same project config and a named output location."""
    user_agent = os.getenv("HELLAS_USER_AGENT", cfg["project"]["user_agent"])
    if "REPLACE_WITH_YOUR_EMAIL" in user_agent:
        raise SystemExit("Set HELLAS_USER_AGENT with your real contact before using the network")

    command = [sys.executable, "-m", "scrapy", "crawl", name, "-s", f"USER_AGENT={user_agent}"]
    for key, value in (spider_args or {}).items():
        command.extend(["-a", f"{key}={value}"])
    if db:
        command.extend(["-s", f"HELLAS_DB={db}"])
    if job:
        job_dir = Path(workspace) / "jobs" / job
        job_dir.mkdir(parents=True, exist_ok=True)
        command.extend(["-s", f"JOBDIR={job_dir}"])
    if output:
        Path(output).parent.mkdir(parents=True, exist_ok=True)
        command.extend(["-O", output])
    # keep Scrapy logs on screen and write a plain-text copy for later debugging.
    log_name = re.sub(r"[^a-zA-Z0-9_.-]", "_", job or name)
    log_file = Path(workspace) / "logs" / f"{log_name}.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    colors = {"[ACCEPT]": "\033[32m", "[REJECT]": "\033[33m",
              "[DOWN]": "\033[31m", "[BLOCKED]": "\033[31m",
              "[SKIP]": "\033[35m", "[COOLDOWN]": "\033[33m", "[POLICY]": "\033[35m",
              "[ERROR]": "\033[31m", "[DISCOVER]": "\033[36m",
              "[QUEUE]": "\033[34m", "[FRONTIER]": "\033[35m",
              "[FINISH]": "\033[1m", "[START]": "\033[1m"}
    colors.update({"[DNS]": "\033[31m", "[TLS]": "\033[31m", "[SIZE]": "\033[33m",
                   "[RETRY]": "\033[33m", "[SCRAPY]": "\033[31m"})
    color_enabled = sys.stdout.isatty() and not os.getenv("NO_COLOR")
    compact = CompactConsole()
    with log_file.open("a", encoding="utf-8") as saved:
        saved.write(f"\n--- {datetime.now(timezone.utc).isoformat()} {name} ---\n")
        with subprocess.Popen(command, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, errors="replace",
                              bufsize=1) as process:
            for line in process.stdout:
                saved.write(line)
                shown = compact.render(line)
                if shown is None:
                    continue
                marker = next((tag for tag in colors if tag in shown), None)
                if color_enabled and marker:
                    print(f"{colors[marker]}{shown}\033[0m")
                else:
                    print(shown)
            code = process.wait()
        if code:
            raise SystemExit(f"Crawl failed (exit code {code}); inspect {log_file} "
                             "for the complete traceback")
    print(f"Saved crawl log: {log_file}")


def parse_worker(value: str) -> tuple[int, int]:
    """Parse optional two-machine ownership such as 0/2 or 1/2."""
    index, total = map(int, value.split("/"))
    if total < 1 or not 0 <= index < total:
        raise ValueError("Use --worker INDEX/TOTAL, e.g. 0/2 or 1/2")
    return index, total


def main(argv=None) -> None:
    """Run a command; all paths are resolved relative to this project, not the terminal."""
    # this is the only change of directory; both linux and windows behave identically.
    os.chdir(PROJECT_ROOT)
    parser = argparse.ArgumentParser(prog="hellas", description="Greek Website Crawl — Assignment 2")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="Explain the four offline example classifications")

    crawl = sub.add_parser("crawl", help="Discover domains and check their homepages")
    crawl.add_argument("--mode", choices=("focused", "balanced", "targeted", "broad"))
    crawl.add_argument("--seeds", help="Alternative seed file (default: shared YAML)")
    crawl.add_argument("--worker", default="0/1", help="Optional domain partition: 0/2 or 1/2")
    crawl.add_argument("--job", help="Optional stable job name for restart/resume")
    crawl.add_argument("--focus-sources", default="",
                       help="Prioritize pending candidates attributed to comma-separated source domains")

    sub.add_parser("export", help="Export one accepted domain per line")
    sub.add_parser("status", help="Inspect pending URLs, accepted domains and productive sources")
    sub.add_parser("analyze", help="Export and summarize discovery, failures and crawl logs")
    sub.add_parser("doctor", help="Check the local installation and database integrity")
    sub.add_parser("sample", help="Sample domains randomly, retaining their homepage texts")
    sub.add_parser("prepare-submission", help="Freeze live-audited evidence into tracked submission/")
    sub.add_parser("audit", help="Revisit sampled websites; sites that are down fail")
    sub.add_parser("score", help="Calculate official N, n, k, P and Score from live audit")
    merge = sub.add_parser("merge", help="Merge other workers' databases into the main database")
    merge.add_argument("databases", nargs="+", help="Database files to merge")
    handoff = sub.add_parser("handoffs", help="Export pending domain handoffs for another worker")
    handoff.add_argument("--worker", required=True, help="Recipient: 0/2 or 1/2")
    receive = sub.add_parser("import-handoffs", help="Import JSONL handoffs while retaining provenance")
    receive.add_argument("files", nargs="+", help="Handoff JSONL files from teammate")
    receive.add_argument("--worker", required=True, help="This worker: 0/2 or 1/2")
    snap = sub.add_parser("snapshot", help="Back up SQLite and key research outputs as ZIP")
    snap.add_argument("--name", required=True, help="Unique snapshot label, e.g. worker0-dec04")
    imported = sub.add_parser("import-seeds", help="Import plain-text / CSV / JSONL / gzip URLs")
    imported.add_argument("files", nargs="+")
    sub.add_parser("commoncrawl", help="Find extra URLs from known seed domains")

    report = sub.add_parser("report", help="Generate the three-page PDF after scoring")
    report.add_argument("--team", required=True, help="Comma-separated team names")
    report.add_argument("--github", required=True, help="Repository HTTPS URL")

    # CLI database override is useful for independent workers on one computer.
    # The project default remains output/crawl.sqlite3 unless --db is specified.
    for key in ("crawl", "export", "status", "analyze", "doctor", "sample",
                "merge", "handoffs", "import-handoffs", "snapshot", "prepare-submission",
                "audit", "score", "report"):
        sub.choices[key].add_argument("--db", help="Override active SQLite database path")

    args = parser.parse_args(argv)
    if args.command == "demo":
        demo()
        return

    cfg = load_config()
    project = cfg["project"]
    db = getattr(args, "db", None) or project["database"]
    work = workspace_for_db(db, project["database"])

    if args.command == "crawl":
        index, total = parse_worker(args.worker)
        mode = args.mode or project["default_mode"]
        seeds = args.seeds or project["seed_file"]
        # a named job resumes the same crawl; unnamed runs get a fresh timestamp.
        job = args.job or datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        # snapshot the precise pre-run frontier; keep it unchanged on JOBDIR resumes.
        from greekcrawler.run_metrics import start_measurement, finish_measurement
        measurements = work / "analysis" / "runs"
        baseline = start_measurement(db, job, mode, cfg, index, total, folder=measurements)
        run_spider("web", cfg, spider_args={"mode": mode, "seeds": seeds,
            "run_id": job, "shard": index, "shards": total,
            "focus_sources": args.focus_sources},
            job=f"{job}-{mode}-{index}of{total}", db=db, workspace=work)
        results = finish_measurement(db, baseline, folder=measurements)
        print(f"[MEASURE] starting eligible={results['initial_eligible_pending']} "
              f"checked={results['initial_pending_checked_this_run']} "
              f"accepted={results['initial_pending_accepted_greek']} "
              f"net new Greek={results['new_accepted_greek_net']}")
        print(f"Finished job {job}; detailed comparison in {measurements}/")
    elif args.command == "export":
        from greekcrawler.results import export_results
        print(json.dumps(export_results(db, folder=work / "exports"), indent=2))
    elif args.command == "analyze":
        from greekcrawler.results import export_results
        from greekcrawler.analysis import analyze_exports
        export_results(db, folder=work / "exports")
        analysis = analyze_exports(exports=work / "exports", logs=work / "logs",
                                   destination=work / "analysis")
        print(f"Analysis saved to {work / 'analysis' / 'crawl_analysis.md'}")
        print(f"Checked: {analysis['overview']['checked']} | "
              f"Greek: {analysis['overview']['accepted_greek']} | "
              f"Pending: {analysis['overview']['pending']}")
    elif args.command == "status":
        from itertools import islice
        from greekcrawler.storage import connect, database_status, pending_candidates
        database = connect(db)
        status = database_status(database)
        pending = list(islice(pending_candidates(
            database, cfg["frontier"]["source_yield_bonus"],
            cfg["policy"].get("source_penalties", {})),
            cfg["frontier"]["status_preview_size"]))
        print(f"\nCandidate domains: {status['candidate_domains']} | "
              f"Pending: {status['pending']} | Skipped: {status['skipped']} | "
              f"Cooldown: {status['cooldown']} | Checked: {status['checked']} | "
              f"Accepted Greek: {status['accepted_greek']}")
        print("\nSources (first discovery gets the credit):")
        print(f"{'source':<35} {'found':>7} {'checked':>8} {'Greek':>7} {'yield':>8}")
        for row in status["sources"]:
            value = f"{row['yield']:.1%}" if row["yield"] is not None else "—"
            print(f"{row['source'][:35]:<35} {row['candidates']:>7} "
                  f"{row['checked']:>8} {row['accepted']:>7} {value:>8}")
        print("\nHighest-priority unvisited domains:")
        for row in pending:
            print(f"  {row['domain']:<39} rank={row['rank']:>3} "
                  f"via={row['source_domain'] or row['discovery_method']}")
        database.close()
    elif args.command == "prepare-submission":
        if Path(db).resolve() != Path(project["database"]).resolve():
            raise SystemExit("Prepare submission only from the merged coordinator database")
        from greekcrawler.collaboration import prepare_submission
        print(json.dumps(prepare_submission(db), indent=2))
    elif args.command == "sample":
        from greekcrawler.results import draw_sample
        print(json.dumps(draw_sample(db, str(work / "sample"),
              project["sample_seed"], project["sample_size"]), indent=2))
    elif args.command == "audit":
        run_spider("audit", cfg, spider_args={"sample": str(work / "sample" / "sample.jsonl")},
                   output=str(work / "sample" / "audit.jsonl"), workspace=work)
    elif args.command == "score":
        from greekcrawler.results import score_sample
        print(json.dumps(score_sample(str(work / "sample"),
                                     str(work / "sample" / "audit.jsonl")), indent=2))
    elif args.command == "merge":
        from greekcrawler.storage import merge_databases
        merge_databases(db, args.databases)
        print(f"Merged {len(args.databases)} databases into {db}")
    elif args.command == "handoffs":
        from greekcrawler.collaboration import export_handoffs
        index, total = parse_worker(args.worker)
        print(json.dumps(export_handoffs(db, index, total, folder=work / "handoffs"), indent=2))
    elif args.command == "import-handoffs":
        from greekcrawler.collaboration import import_handoffs
        index, total = parse_worker(args.worker)
        print(json.dumps(import_handoffs(db, args.files, index, total), indent=2))
    elif args.command == "snapshot":
        from greekcrawler.collaboration import snapshot
        print("Snapshot saved:", snapshot(db, args.name, folder=work / "backups",
                                         workspace=work))
    elif args.command == "doctor":
        from greekcrawler.collaboration import doctor
        report = doctor(db)
        print(json.dumps(report, indent=2))
        if report["sqlite_integrity"] != "ok":
            raise SystemExit("Database integrity check failed")
    elif args.command == "import-seeds":
        from greekcrawler.seed_import import import_seeds
        settings = cfg["import"]
        print(json.dumps(import_seeds(args.files, "seeds/imported.txt",
              settings["per_domain"], settings["limit"]), indent=2))
    elif args.command == "commoncrawl":
        from greekcrawler.commoncrawl import discover_urls
        user_agent = os.getenv("HELLAS_USER_AGENT", project["user_agent"])
        if "REPLACE_WITH_YOUR_EMAIL" in user_agent:
            raise SystemExit("Set a contact-bearing HELLAS_USER_AGENT first")
        c = cfg["commoncrawl"]
        print(json.dumps(discover_urls(project["seed_file"], "seeds/commoncrawl.txt",
              c["indexes"], c["per_domain"], c["delay_seconds"], user_agent), indent=2))
    elif args.command == "report":
        from greekcrawler.report import make_pdf
        out = str(work / "report" / "assignment2_report.pdf")
        make_pdf(str(work / "sample"), str(work / "exports"),
                 out, args.team, args.github, "report/approach.txt")
        print("Saved report:", out)


if __name__ == "__main__":
    main()
