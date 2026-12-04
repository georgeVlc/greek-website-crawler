"""Clear tests for the standalone analysis export and its interpretation limits."""

import csv
import json
from pathlib import Path

from greekcrawler.analysis import analyze_exports, failure_category, parse_scrapy_logs


def write_csv(path: Path, fields: list[str], rows: list[dict]):
    """Build small exported CSV fixtures instead of needing a live crawler."""
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def test_analysis_reports_pending_eligibility_and_first_discovery_run(tmp_path):
    """The report separates balanced-eligible backlog from broad-only backlog."""
    exports = tmp_path / "exports"
    exports.mkdir()
    (exports / "summary.json").write_text(json.dumps({"accepted_domains_N": 1}), encoding="utf-8")
    write_csv(exports / "domains.csv",
              ["domain", "decision", "checked_at", "greek_share", "error", "status_code"],
              [{"domain": "a.gr", "decision": "greek", "checked_at": "2026-12-01",
                "greek_share": 0.8, "error": "", "status_code": 200},
               {"domain": "b.com", "decision": "unverified", "checked_at": "",
                "greek_share": "", "error": "", "status_code": ""},
               {"domain": "c.gr", "decision": "unverified", "checked_at": "",
                "greek_share": "", "error": "", "status_code": ""}])
    write_csv(exports / "frontier_pending.csv",
              ["domain", "balanced_ok", "source_domain", "discovery_method"],
              [{"domain": "b.com", "balanced_ok": 0, "source_domain": "hub.gr",
                "discovery_method": "hyperlink"},
               {"domain": "c.gr", "balanced_ok": 1, "source_domain": "hub.gr",
                "discovery_method": "hyperlink"}])
    write_csv(exports / "source_provenance.csv",
              ["domain", "source_url", "discovery_method", "run_id", "discovered_at"],
              [{"domain": "a.gr", "source_url": "", "discovery_method": "seed",
                "run_id": "first", "discovered_at": "2026-12-01"},
               {"domain": "b.com", "source_url": "https://hub.gr/", "discovery_method": "hyperlink",
                "run_id": "second", "discovered_at": "2026-12-02"},
               {"domain": "c.gr", "source_url": "https://hub.gr/", "discovery_method": "hyperlink",
                "run_id": "second", "discovered_at": "2026-12-02"}])
    write_csv(exports / "source_yield.csv",
              ["source", "candidates", "checked", "accepted", "yield"],
              [{"source": "hub.gr", "candidates": 2, "checked": 0,
                "accepted": 0, "yield": ""}])
    result = analyze_exports(exports, tmp_path / "logs", tmp_path / "analysis")
    assert result["overview"]["candidate_domains"] == 3
    assert result["overview"]["pending_balanced_eligible"] == 1
    assert result["overview"]["pending_broad_only"] == 1
    assert {r["run"]: r["new_domains"] for r in result["discovery_by_run"]} == {
        "first": 1, "second": 2,
    }
    assert (tmp_path / "analysis" / "crawl_analysis.md").is_file()
    assert json.loads((tmp_path / "analysis" / "crawl_analysis.json").read_text())["overview"]["accepted_greek"] == 1


def test_failures_are_grouped_without_confusing_greek_rejection_with_network_failure():
    """The 50% Greek rule and network-related failures receive different labels."""
    assert failure_category({"decision": "not_greek", "error": ""}) == "below_50_percent_greek"
    assert failure_category({"decision": "blocked", "error": "robots_disallowed"}) == "robots_disallowed"
    assert failure_category({"decision": "down", "error": "DNS lookup failed"}) == "dns_failure"
    assert failure_category({"decision": "blank", "error": ""}) == "no_visible_words"


def test_log_parser_reads_scrapy_depth_and_requests_not_just_event_markers(tmp_path):
    """Log-based depth, robots counts and retries appear without requiring a database."""
    path = tmp_path / "crawl.log"
    path.write_text("""2026-12-04 [web] INFO: [START] mode=balanced worker=0/1
2026-12-04 [scrapy.statscollectors] INFO: Dumping Scrapy stats:
{'downloader/request_count': 99, 'request_depth_max': 6,
 'robotstxt/forbidden': 3, 'retry/count': 2}
2026-12-04 [web] INFO: [FINISH] reason=finished
""", encoding="utf-8")
    stats = parse_scrapy_logs(tmp_path)[0]["scrapy"]
    assert stats["downloader/request_count"] == 99
    assert stats["request_depth_max"] == 6
    assert stats["robotstxt/forbidden"] == 3
    assert stats["retry/count"] == 2
