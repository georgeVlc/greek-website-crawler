"""Implement the exact Greek-word and >=50% homepage rule from Part A, Section 1."""
from __future__ import annotations

import unicodedata
from bs4 import BeautifulSoup
import regex

LETTERS = regex.compile(r"\p{L}+")


def extract_text(html: str) -> str:
    """Remove script/style and non-visible markup, then flatten page text."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(("script", "style", "head", "template", "noscript", "svg")):
        tag.decompose()
    # a hidden element is not visible homepage content.
    for tag in soup.select("[hidden], [aria-hidden='true']"):
        tag.decompose()
    return " ".join(soup.stripped_strings)


def is_greek_word(word: str) -> bool:
    """Every letter must lie in U+0370-03FF or U+1F00-1FFF (not Greeklish)."""
    return bool(word) and all(0x0370 <= ord(ch) <= 0x03FF or
                              0x1F00 <= ord(ch) <= 0x1FFF for ch in word)


def greek_stats(text: str, threshold: float = 0.5) -> dict:
    """Count alphabetic words, Greek words and the exact assignment acceptance rule."""
    normalized = unicodedata.normalize("NFC", text)
    words = LETTERS.findall(normalized)
    greek = sum(is_greek_word(word) for word in words)
    count = len(words)
    share = greek / count if count else None
    return {"word_count": count, "greek_word_count": greek,
            "greek_share": share, "decision":
            "blank" if count == 0 else "greek" if share >= threshold else "not_greek"}


def check_html(html: str, threshold: float = 0.5) -> tuple[str, dict]:
    """Return visible text and an auditable Greek classification."""
    text = extract_text(html)
    return text, greek_stats(text, threshold)
