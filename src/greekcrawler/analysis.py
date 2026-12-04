"""Summarize crawl exports and Scrapy logs without modifying the crawl database."""

from __future__ import annotations

from collections import Counter, defaultdict
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import re

from greekcrawler.config import load_config
from greekcrawler.policy import targeted_candidate


# keep these Scrapy counters separate from our own spider-level metrics.
SCRAPY_METRICS = (
    "downloader/request_count", "downloader/response_count", "elapsed_time_seconds",
    "request_depth_max", "robotstxt/forbidden", "retry/count",
    "scheduler/enqueued", "item_scraped_count", "downloader/exception_count",
)


def read_csv(path: Path) -> list[dict]:
    """Load one existing export as dictionaries; missing optional exports are empty."""
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def as_int(value) -> int:
    """Convert CSV integer fields, including empty fields, for counting."""
    return int(float(value)) if value not in (None, "") else 0


def as_float(value) -> float | None:
    """Preserve missing proportions rather than treating them as zero."""
    return float(value) if value not in (None, "") else None


def failure_category(row: dict) -> str:
    """Group homepage failures by recorded decision and error text."""
    decision = row.get("decision", "")
    error = (row.get("error") or "").lower()
    if decision == "not_greek":
        return "below_50_percent_greek"
    if decision == "cooldown":
        return "temporary_failure_in_cooldown"
    if decision == "blank":
        return "no_visible_words"
    if "robots" in error:
        return "robots_disallowed"
    if "dns" in error or "resolve" in error or "lookup" in error:
        return "dns_failure"
    if "timeout" in error or "timed out" in error:
        return "timeout"
    if decision == "blocked":
        return "access_or_rate_limited"
    if decision == "down":
        return "unavailable_or_non_html"
    return "other_failure"


def parse_scrapy_logs(folder: Path) -> list[dict]:
    """Extract the last completed run's Scrapy statistics from each log file.

    Scrapy's request_depth_max is a downloader metric, not our custom depth limit.
    Earlier runs are not recoverable if their log files were removed.
    """
    reports = []
    for path in sorted(folder.glob("*.log")) if folder.exists() else []:
        content = path.read_text(encoding="utf-8", errors="replace")
        # a named job may have multiple appended executions; use its latest section.
        chunks = re.split(r"(?m)^--- \d{4}-\d{2}-\d{2}T[^\n]+ ---\s*$", content)
        last = chunks[-1]
        metrics = {}
        for name in SCRAPY_METRICS:
            matches = re.findall(r"['\"]" + re.escape(name) + r"['\"]\s*:\s*([0-9.]+)", last)
            if matches:
                metrics[name] = float(matches[-1]) if "." in matches[-1] else int(matches[-1])
        starts = re.findall(r"\[START\]\s+([^\n]+)", last)
        finishes = re.findall(r"\[FINISH\]\s+([^\n]+)", last)
        reports.append({
            "log": path.name,
            "start": starts[-1].strip() if starts else None,
            "finish": finishes[-1].strip() if finishes else None,
            "scrapy": metrics,
        })
    return reports


def analyze_exports(exports: str | Path = "output/exports",
                    logs: str | Path = "output/logs",
                    destination: str | Path = "output/analysis") -> dict:
    """Create Markdown and JSON analysis from existing CSVs and Scrapy log statistics.

    Call `hellas export` first to refresh CSVs. This function never crawls, samples,
    reclassifies or changes the database; it only describes available evidence.
    """
    exports, logs, destination = Path(exports), Path(logs), Path(destination)
    summary_path = exports / "summary.json"
    if not summary_path.is_file():
        raise FileNotFoundError(f"Missing {summary_path}; run 'uv run hellas export' first")
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    domains = read_csv(exports / "domains.csv")
    pending = read_csv(exports / "frontier_pending.csv")
    sources = read_csv(exports / "source_yield.csv")
    provenance = read_csv(exports / "source_provenance.csv")
    policy_frontier = read_csv(exports / "frontier_policy.csv")
    policy_events = read_csv(exports / "policy_events.csv")
    run_acceptances = read_csv(exports / "run_acceptances.csv")
    run_checks = read_csv(exports / "run_checks.csv")
    decision_counts = Counter(row.get("decision") or "unknown" for row in domains)
    checked = [r for r in domains if r.get("checked_at")]
    greek = [r for r in checked if r.get("decision") == "greek"]
    rejected = [r for r in checked if r.get("decision") not in ("greek", "unverified")]
    failures = Counter(failure_category(row) for row in rejected)
    code_counts = Counter(str(as_int(r.get("status_code"))) for r in checked if r.get("status_code"))
    eligible = Counter("balanced_eligible" if as_int(r.get("balanced_ok")) else "broad_only"
                       for r in pending)
    pending_sources = Counter(row.get("source_domain") or "[seed / import]" for row in pending)
    pending_methods = Counter(row.get("discovery_method") or "unknown" for row in pending)
    policy_states = Counter(r.get('status') or 'unknown' for r in policy_frontier)
    skip_reasons = Counter(r.get('skip_reason') or 'unknown' for r in policy_frontier
                           if r.get('status') == 'skipped')
    policy_skip_events = [r for r in policy_events if r.get('event_type') == 'skip']
    skips_by_run = Counter(r.get('run_id') or '[unknown]' for r in policy_skip_events)
    # one policy skip event is at most an estimate of one avoided homepage request.
    estimated_avoided = len(policy_skip_events)
    cooling = sorted((r for r in policy_frontier if r.get('status') == 'cooldown'),
                     key=lambda r: r.get('cooldown_until') or '')
    new_acceptances_by_run = Counter(r.get('first_accepted_run') or '[unknown]'
                                    for r in run_acceptances)
    checks_by_run = defaultdict(set)
    for r in run_checks:
        if r.get('domain'):
            checks_by_run[r.get('run_id') or '[unknown]'].add(r['domain'])
    run_efficiency = []
    for run in sorted(set(checks_by_run) | set(new_acceptances_by_run)):
        checks = len(checks_by_run.get(run, set()))
        first = new_acceptances_by_run[run]
        run_efficiency.append({
            'run': run, 'homepage_domains_checked': checks,
            'new_accepted': first,
            'new_accepted_per_100_checks': round(100 * first/checks, 2) if checks else None,
            'policy_skips': skips_by_run[run],
        })
    run_efficiency.sort(key=lambda r: (-r['new_accepted'], r['run']))

    # first discovery of each distinct domain is used for discovery-by-run accounting.
    first_discoveries = {}
    for row in sorted(provenance, key=lambda r: (r.get("discovered_at") or "",
                                                  r.get("run_id") or "")):
        if row.get("domain"):
            first_discoveries.setdefault(row["domain"], row)
    latest_decision = {row["domain"]: row.get("decision") for row in domains}
    cohorts = defaultdict(lambda: {"new_domains": 0, "currently_greek": 0,
                                   "currently_checked": 0, "methods": Counter()})
    for domain, record in first_discoveries.items():
        run = record.get("run_id") or "[unknown]"
        cohort = cohorts[run]
        cohort["new_domains"] += 1
        cohort["methods"][record.get("discovery_method") or "unknown"] += 1
        if latest_decision.get(domain) == "greek":
            cohort["currently_greek"] += 1
        if latest_decision.get(domain) not in (None, "unverified"):
            cohort["currently_checked"] += 1
    by_run = [{"run": key, **values, "methods": dict(values["methods"])}
              for key, values in sorted(cohorts.items(),
                                        key=lambda v: v[1]["new_domains"], reverse=True)]

    source_rows = [{"source": r["source"], "candidates": as_int(r.get("candidates")),
                    "checked": as_int(r.get("checked")), "accepted": as_int(r.get("accepted")),
                    "yield": as_float(r.get("yield")),
                    "pending": pending_sources.get(r["source"], 0),
                    "skipped": as_int(r.get('skipped')),
                    "cooldown": as_int(r.get('cooldown')),
                    "nonqualifying": as_int(r.get("checked")) - as_int(r.get("accepted"))}
                   for r in sources]
    # rank by absolute accepted domains, not unreliable 100% yields from tiny samples.
    top_sources = sorted(source_rows, key=lambda r: (-r["accepted"], -r["checked"]))[:12]
    failure_hotspots = sorted((r for r in source_rows if r["checked"]),
                              key=lambda r: (-r["nonqualifying"], -r["checked"]))[:10]
    pending_hotspots = pending_sources.most_common(10)
    near_misses = sorted((r for r in rejected if r.get("decision") == "not_greek"
                          and as_float(r.get("greek_share")) is not None),
                         key=lambda r: as_float(r["greek_share"]), reverse=True)[:5]
    run_logs = parse_scrapy_logs(logs)
    # prefer the latest completed per-job comparison over guessed before/after totals.
    measurements = sorted((p for p in (destination / "runs").glob("*.json")
                           if not p.name.endswith(".baseline.json")),
                          key=lambda p: p.stat().st_mtime)
    latest_run = None
    if measurements:
        latest_run = json.loads(measurements[-1].read_text(encoding="utf-8"))
    # a targeted run includes balanced-eligible rows and selected broad-only rows.
    source_index = {r["source"]: {"checked": r["checked"], "yield": r["yield"]}
                    for r in source_rows}
    target_settings = load_config().get("targeted", {})
    targeted_broad = sum(targeted_candidate({**r, "balanced_ok": 0}, source_index,
                                             target_settings)
                         for r in pending if not as_int(r.get("balanced_ok")))
    n_checked = len(checked)
    n_pending = len(pending)
    n_greek = len(greek)
    insights = []
    if policy_states['skipped']:
        insights.append(f"{policy_states['skipped']:,} domains excluded by the current policy; "
                        "they remain recorded but are not classified as non-Greek.")
    if policy_states['cooldown']:
        insights.append(f"{policy_states['cooldown']:,} domains are cooling down; "
                        "a future run can retry them after their scheduled time.")
    if n_pending > n_checked:
        insights.append(f"Verification backlog: {n_pending:,} pending versus {n_checked:,} checked; "
                        "prioritize homepage checks before adding more discovery inputs.")
    if eligible["broad_only"]:
        insights.append(f"{eligible['broad_only']:,} pending candidates lack the balanced-mode hint; "
                        "they may need broad mode or an explicit seed, not simply another balanced run.")
    if pending_hotspots and pending_hotspots[0][1] > n_pending * 0.10:
        insights.append(f"Pending candidates concentrate at {pending_hotspots[0][0]} "
                        f"({pending_hotspots[0][1]:,}); review that source's likely Greek yield.")
    if failures["robots_disallowed"]:
        insights.append(f"{failures['robots_disallowed']} checked homepages were blocked by robots; "
                        "don't retry them in ways that bypass site restrictions.")
    if run_logs and any(r["scrapy"].get("request_depth_max", 0) > 0 for r in run_logs):
        insights.append("Scrapy request_depth_max reflects Scrapy middleware depth, not necessarily "
                        "the application's separate discovery-depth counter.")

    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "overview": {
            "candidate_domains": len(domains), "checked": n_checked, "accepted_greek": n_greek,
            "pending": n_pending, "pending_balanced_eligible": eligible["balanced_eligible"],
            "pending_broad_only": eligible["broad_only"],
            "pending_targeted_broad_candidates": targeted_broad,
            "pending_targeted_total": eligible["balanced_eligible"] + targeted_broad,
            "checked_acceptance_rate": round(n_greek / n_checked, 4) if n_checked else None,
        },
        "decisions": dict(decision_counts), "failure_reasons": dict(failures),
        "homepage_http_statuses": dict(code_counts), "discovery_by_run": by_run,
        "discovery_events": len(provenance), "distinct_discovered_domains": len(first_discoveries),
        "top_sources": top_sources, "source_nonqualifying_hotspots": failure_hotspots,
        "policy": {
            "skipped_domains": policy_states['skipped'],
            "cooldown_domains": policy_states['cooldown'],
            "skip_reasons": dict(skip_reasons),
            "skip_events_by_run": dict(skips_by_run),
            "estimated_homepage_requests_avoided": estimated_avoided,
            "estimate_method": "one hypothetical homepage check per recorded policy skip event; not measured network savings",
            "cooldown_queue": [{"domain": r.get('domain'), "retry_at": r.get('cooldown_until'),
                                "failures": as_int(r.get('failure_count'))} for r in cooling[:20]],
        },
        "run_efficiency": run_efficiency,
        "pending_by_method": dict(pending_methods),
        "pending_source_hotspots": [{"source": s, "pending": n} for s, n in pending_hotspots],
        "highest_greek_share_rejections": [
            {"domain": r["domain"], "greek_share": as_float(r["greek_share"])}
            for r in near_misses],
        "runs_from_logs": run_logs, "latest_run_comparison": latest_run,
        "insights": insights,
        "limitations": [
            "Checked outcomes are the latest stored homepage decisions, not a full decision history.",
            "Greek counts by discovery run describe currently accepted domains in each first-discovery cohort, not when acceptance first occurred.",
            "Source yield credits the first discovery source; other linking sources may have contributed.",
            "HTTP and crawl-depth details depend on available logs and may omit earlier runs.",
            "Checked acceptance rate is not the assignment's random-sample k/n.",
            "New acceptances by run require post-patch observation decisions; old observations have no decision history.",
            "The avoided-request number is a one-request-per-skip estimate, not measured saved network requests.",
            "Source yield is conditional on the candidates actually checked; no causal before/after comparison is implied.",
        ],
    }
    destination.mkdir(parents=True, exist_ok=True)
    (destination / "crawl_analysis.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    lines = ["# Greek website crawler — acquisition analysis", "",
             f"Generated (UTC): {report['generated_at_utc']}", "",
             "## Overview", "",
             "| Measure | Value |", "|---|---:|",
             f"| Candidate domains | {len(domains):,} |",
             f"| Checked homepages | {n_checked:,} |",
             f"| Accepted Greek domains | {n_greek:,} |",
             f"| Pending homepages | {n_pending:,} |",
             f"| Pending eligible for balanced replay | {eligible['balanced_eligible']:,} |",
             f"| Pending not yet balanced-eligible | {eligible['broad_only']:,} |",
             f"| Broad-only candidates promoted by targeted criteria | {targeted_broad:,} |",
             f"| Total pending eligible for targeted mode | {eligible['balanced_eligible']+targeted_broad:,} |",
             f"| Skipped by current policy | {policy_states['skipped']:,} |",
             f"| In cooldown | {policy_states['cooldown']:,} |",
             f"| Checked acceptance rate | {n_greek / n_checked:.1%} |" if n_checked
             else "| Checked acceptance rate | n/a |", "",
             "## Latest homepage decisions", "",
             "| Decision | Domains |", "|---|---:|"]
    for k, v in decision_counts.most_common():
        lines.append(f"| {k} | {v:,} |")
    lines += ["", "## Rejection and failure reasons", "", "| Reason | Domains |", "|---|---:|"]
    for k, v in failures.most_common():
        lines.append(f"| {k} | {v:,} |")
    lines += ["", "## Discovery cohorts (first seen during run)", "",
              "| Run | New unique domains | Currently checked | Currently Greek | Methods |",
              "|---|---:|---:|---:|---|"]
    for row in by_run:
        methods = ", ".join(f"{k}:{v}" for k, v in sorted(row["methods"].items()))
        lines.append(f"| {row['run']} | {row['new_domains']:,} | "
                     f"{row['currently_checked']:,} | {row['currently_greek']:,} | {methods} |")
    lines += ["", "## New Greek acceptances per run (observation-based)", "",
              "Historical observations without stored decisions cannot be reconstructed; newly tracked runs are exact.",
              "", "| Run | Homepage domains checked | Newly accepted Greek | New Greek / 100 checks | Policy skips |",
              "|---|---:|---:|---:|---:|"]
    for row in run_efficiency:
        rate = (f"{row['new_accepted_per_100_checks']:.1f}"
                if row['new_accepted_per_100_checks'] is not None else 'n/a')
        lines.append(f"| {row['run']} | {row['homepage_domains_checked']:,} | "
                     f"{row['new_accepted']:,} | {rate} | {row['policy_skips']:,} |")
    lines += ["", "## Configured exclusions and temporary cooldowns", "",
              f"Currently skipped: **{policy_states['skipped']:,}** domains; "
              f"in cooldown: **{policy_states['cooldown']:,}** domains.",
              f"Estimated hypothetical homepage requests avoided from recorded skips: "
              f"**{estimated_avoided:,}** (not actual measured requests).", "",
              "| Policy reason | Currently skipped domains |", "|---|---:|"]
    for reason, count in skip_reasons.most_common():
        lines.append(f"| {reason} | {count:,} |")
    lines += ["", "### Cooldown queue (next eligible times)", "",
              "| Domain | Retry at (UTC) | Failures |", "|---|---|---:|"]
    for row in cooling[:20]:
        lines.append(f"| {row.get('domain')} | {row.get('cooldown_until') or 'n/a'} | "
                     f"{as_int(row.get('failure_count'))} |")
    lines += ["", "## First-discovery sources (yield on checked destinations after filtering)", "",
              "| Source | Found | Checked | Greek | Yield | Pending | Skipped | Cooldown |",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for row in top_sources:
        val = f"{row['yield']:.1%}" if row["yield"] is not None else "n/a"
        lines.append(f"| {row['source']} | {row['candidates']:,} | {row['checked']:,} | "
                     f"{row['accepted']:,} | {val} | {row['pending']:,} | "
                     f"{row['skipped']:,} | {row['cooldown']:,} |")
    lines += ["", "## Sources with the most nonqualifying checks", "",
              "Nonqualifying = checked minus accepted; this includes non-Greek, blank, blocked and down homepages.",
              "", "| Source | Checked | Nonqualifying |", "|---|---:|---:|"]
    for row in failure_hotspots:
        lines.append(f"| {row['source']} | {row['checked']:,} | {row['nonqualifying']:,} |")
    lines += ["", "## Highest Greek-share nonqualifying homepages", "",
              "| Domain | Greek share |", "|---|---:|"]
    for row in report["highest_greek_share_rejections"]:
        lines.append(f"| {row['domain']} | {row['greek_share']:.1%} |")
    lines += ["", "## Pending by acquisition method", "", "| Method | Pending |", "|---|---:|"]
    for method, count in pending_methods.most_common():
        lines.append(f"| {method} | {count:,} |")
    lines += ["", "## Pending by eligibility and active policy", "",
              "| Category | Domains |", "|---|---:|",
              f"| Pending, balanced eligible | {eligible['balanced_eligible']:,} |",
              f"| Pending, not balanced eligible | {eligible['broad_only']:,} |",
              f"| Of these, targeted mode also eligible | {targeted_broad:,} |",
              f"| Skipped by policy | {policy_states['skipped']:,} |",
              f"| In cooldown | {policy_states['cooldown']:,} |", "",
              "## HTTP status codes for latest checked homepages", "", "| Status | Count |", "|---|---:|"]
    for status, count in code_counts.most_common():
        lines.append(f"| {status} | {count:,} |")
    lines += ["", "## Pending candidate concentrations", "",
              "| Source | Pending domains |", "|---|---:|"]
    for row in report["pending_source_hotspots"]:
        lines.append(f"| {row['source']} | {row['pending']:,} |")
    lines += ["", "## Crawl logs (latest execution per log)", "",
              "Scrapy's `request_depth_max` is **not** necessarily the application's configured discovery depth.",
              "", "| Log | Downloader requests | Scrapy max depth | Robots denied | Retries | Elapsed (s) |",
              "|---|---:|---:|---:|---:|---:|"]
    for row in run_logs:
        s = row["scrapy"]
        def stat(key):
            return str(s.get(key, "n/a"))
        lines.append(f"| {row['log']} | {stat('downloader/request_count')} | "
                     f"{stat('request_depth_max')} | {stat('robotstxt/forbidden')} | "
                     f"{stat('retry/count')} | {stat('elapsed_time_seconds')} |")
    if latest_run:
        lines += ["", "## Most recent measured run", "",
                  f"Run: **{latest_run['job']}** · Mode: **{latest_run['mode']}**", "",
                  "| Metric | Value |", "|---|---:|",
                  f"| Eligible pending at start | {latest_run['initial_eligible_pending']:,} |",
                  f"| Of these, checked | {latest_run['initial_pending_checked_this_run']:,} |",
                  f"| Of these, accepted Greek | {latest_run['initial_pending_accepted_greek']:,} |",
                  f"| Net growth in accepted Greek domains | {latest_run['new_accepted_greek_net']:,} |",
                  f"| Homepage checks in this run | {latest_run['homepage_domains_checked_this_run']:,} |"]
    lines += ["", "## Data-backed observations", ""]
    lines += [f"- {text}" for text in insights] or ["- No automatic observations available."]
    lines += ["", "## Interpretation limits", ""]
    lines += [f"- {text}" for text in report["limitations"]]
    (destination / "crawl_analysis.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report
