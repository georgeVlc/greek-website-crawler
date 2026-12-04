"""Quiet terminal log rendering while preserving the original Scrapy log unchanged."""

from __future__ import annotations

import re
from urllib.parse import urlsplit


EVENT = re.compile(r"\[(?:ACCEPT|REJECT|DOWN|BLOCKED|SKIP|COOLDOWN|POLICY|ERROR|"
                   r"DISCOVER|QUEUE|FRONTIER|FINISH|START|DEFER)\]")
LOG_LINE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \[")
URL = re.compile(r"(?:https?://[^\s>]+|hostname lookup:\s*[^\s.]+(?:\.[^\s.]+)+)")


class CompactConsole:
    """Translate expected network failures to one-line terminal diagnostics."""

    def __init__(self):
        """Track duplicates from both retries and robots.txt downloader messages."""
        self.seen = set()

    def _short_error(self, line: str) -> str | None:
        """Classify common network errors while retaining the full line on disk."""
        lower = line.lower()
        if "dns lookup failed" in lower or "cannotresolvehosterror" in lower:
            label = "DNS"
        elif "certificate is not valid" in lower or "verificationerror" in lower:
            label = "TLS"
        elif "exceeded download_maxsize" in lower or "ignored response" in lower and "decompress" in lower:
            label = "SIZE"
        elif "gave up retrying" in lower:
            label = "RETRY"
        else:
            return None
        urls = URL.findall(line)
        location = urls[0] if urls else "requested site"
        if label == "TLS" and location == "requested site":
            match = re.search(r'hostname ["\']([^"\']+)["\']', line)
            if match:
                location = match.group(1)
        if location.startswith("hostname lookup:"):
            location = location.partition(":")[2].strip()
        elif location.startswith("http"):
            location = urlsplit(location.rstrip(".,")).hostname or location
        key = (label, location)
        if key in self.seen:
            return ""
        self.seen.add(key)
        descriptions = {
            "DNS": "name could not be resolved",
            "TLS": "invalid TLS certificate",
            "SIZE": "response exceeded configured size limit",
            "RETRY": "request failed after retries",
        }
        return f"[{label}] {location} — {descriptions[label]} (details in crawl log)"

    def render(self, line: str) -> str | None:
        """Show concise events; hide only routine Scrapy traceback detail on terminal."""
        text = line.rstrip("\n")
        if EVENT.search(text):
            return text
        if LOG_LINE.match(text):
            compact = self._short_error(text)
            if compact is not None:
                return compact or None
            if "scrapy.core.engine" in text and ("Closing spider" in text or "Spider opened" in text):
                return text
            if " ERROR:" in text or " CRITICAL:" in text:
                if "Error downloading" in text or "Retrying" in text:
                    return None
                return f"[SCRAPY] {text.split('] ', 1)[-1]} (details in crawl log)"
            return None
        # multiline tracebacks, verbose startup and Scrapy stats remain in the file.
        return None
