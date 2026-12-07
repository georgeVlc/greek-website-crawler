"""Verify accepted domains, random sampling, live audits and the official score."""

import json
from greekcrawler.greek import greek_stats
from greekcrawler.storage import connect, save_observation, get_homepage_text
from greekcrawler.results import export_results, draw_sample, score_sample


def make_small_database(path):
    """Build a small reproducible set of Greek and blank homepages for the test."""
    db = connect(path)
    for number in range(3):
        text = "Γεια σας φίλοι και καλώς ήρθατε"
        save_observation(db, {
            "kind": "homepage", "domain": f"greek{number}.gr",
            "url": f"https://greek{number}.gr/", "status_code": 200,
            "text": text, **greek_stats(text),
        })
    save_observation(db, {
        "kind": "homepage", "domain": "blank.gr", "url": "https://blank.gr/",
        "status_code": 200, "text": "", **greek_stats(""),
    })
    db.commit()
    return db


def test_domain_export_excludes_blank_homepages(tmp_path):
    """The submission file must list only accepted, nonempty domains without paths."""
    db = make_small_database(tmp_path / "local.db")
    db.close()
    summary = export_results(str(tmp_path / "local.db"), str(tmp_path / "exports"))
    lines = (tmp_path / "exports/accepted_domains.txt").read_text().splitlines()
    assert summary["accepted_domains_N"] == 3
    assert lines == ["greek0.gr", "greek1.gr", "greek2.gr"]


def test_homepage_text_is_saved_as_recoverable_compressed_data(tmp_path):
    """Each sampled site keeps the text originally observed by the crawler."""
    db = make_small_database(tmp_path / "local.db")
    row = db.execute("SELECT * FROM domains WHERE domain='greek0.gr'").fetchone()
    assert "Γεια σας φίλοι" in get_homepage_text(row)
    db.close()


def test_random_sample_is_repeatable_and_includes_all_when_under_200(tmp_path):
    """The same seed selects the same domains and preserves original text when N is small."""
    db = make_small_database(tmp_path / "local.db")
    db.close()
    first = draw_sample(str(tmp_path / "local.db"), str(tmp_path / "sample1"), seed=12, size=200)
    second = draw_sample(str(tmp_path / "local.db"), str(tmp_path / "sample2"), seed=12, size=200)
    assert first["n"] == 3
    assert (tmp_path / "sample1/sample_domains.txt").read_bytes() == (
        tmp_path / "sample2/sample_domains.txt").read_bytes()
    assert "original_text" in (tmp_path / "sample1/sample.jsonl").read_text()


def test_live_audit_scores_current_homepages_not_historical_predictions(tmp_path):
    """A sampled site that now serves English fails even if it was previously Greek."""
    db = make_small_database(tmp_path / "local.db")
    db.close()
    folder = tmp_path / "sample"
    draw_sample(str(tmp_path / "local.db"), str(folder), seed=12, size=200)
    audit = folder / "audit.jsonl"
    with audit.open("w", encoding="utf-8") as file:
        for line in (folder / "sample.jsonl").read_text(encoding="utf-8").splitlines():
            domain = json.loads(line)["domain"]
            text = "Hello everyone" if domain == "greek1.gr" else "Γεια σας φίλοι"
            stats = greek_stats(text)
            file.write(json.dumps({"domain": domain, "live_ok": True, "live_status": 200,
                                   "decision": stats["decision"], "text": text}) + "\n")
    score = score_sample(str(folder), str(audit))
    assert (score["N"], score["n"], score["k"]) == (3, 3, 2)
    assert abs(score["P"] - 2) < 1e-10
    assert abs(score["Score"] - 11/6) < 1e-10


def test_jsonl_sample_with_unicode_line_separators_scores(tmp_path):
    """U+2028 and U+2029 inside homepage text must not split JSONL records."""
    db = make_small_database(tmp_path / "local.db")
    db.close()
    folder = tmp_path / "sample"
    draw_sample(str(tmp_path / "local.db"), str(folder), seed=12, size=200)
    sample_file = folder / "sample.jsonl"
    with sample_file.open(encoding="utf-8") as handle:
        rows = [json.loads(line) for line in handle]
    rows[0]["original_text"] += "\u2028ελληνικά\u2029ελληνικά\u0085ελληνικά"
    with sample_file.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    audit_path = folder / "audit.jsonl"
    with audit_path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps({
                "domain": row["domain"], "live_ok": True, "live_status": 200,
                "decision": "greek", "text": "Γεια σας φίλοι\u2028κόσμε\u2029",
            }, ensure_ascii=False) + "\n")
    result = score_sample(str(folder), str(audit_path))
    assert result["n"] == 3
    assert result["k"] == 3
