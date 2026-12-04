"""Readable checks for the exact official homepage Greek-word definition."""

import pytest
from greekcrawler.greek import check_html, greek_stats


@pytest.mark.parametrize("text,expected", [
    pytest.param("Γεια κόσμε hello world", "greek", id="half_greek_is_accepted"),
    pytest.param("Γεια hello world", "not_greek", id="below_half_is_rejected"),
    pytest.param("Καλημέρα φίλοι", "greek", id="greek_only_is_accepted"),
])
def test_50_percent_homepage_rule(text, expected):
    """The official cutoff is inclusive: Greek words / all alphabetic words >= 0.5."""
    assert greek_stats(text)["decision"] == expected


def test_english_fraternity_with_greek_letters_is_not_a_greek_website():
    """A few Greek characters in an English college page do not make it Greek."""
    stats = greek_stats("Alpha Beta Gamma ΑΒΓ college fraternity society")
    assert stats["decision"] == "not_greek"


def test_script_style_and_html_markup_are_ignored():
    """JavaScript and style text must not contaminate the visible homepage word count."""
    html = "<style>english english</style><p>Γεια φίλοι</p><script>hidden hidden</script>"
    text, stats = check_html(html)
    assert (stats["word_count"], stats["greek_word_count"]) == (2, 2)
    assert "hidden" not in text


def test_blank_homepages_are_excluded():
    """A page containing no readable words is blank, not Greek or non-Greek."""
    assert check_html("<html><script>hidden text</script></html>")[1]["decision"] == "blank"


def test_greeklish_is_not_in_the_approved_unicode_ranges():
    """Greek written with Latin letters is outside the assignment's explicit definition."""
    assert greek_stats("kalimera paidia simera")["greek_word_count"] == 0


def test_combining_greek_accent_is_normalized_before_word_counting():
    """Equivalent composed and decomposed accented Greek spelling gets the same result."""
    assert greek_stats("καλημε\u0301ρα κόσμε")["greek_word_count"] == 2
