"""Random-sample live homepage audit, with the exact official 50% Greek rule."""
from __future__ import annotations

import json
from pathlib import Path
import scrapy

from greekcrawler.greek import check_html
from greekcrawler.urls import homepage_candidates, domain_of
from greekcrawler.redirects import REDIRECT_STATUSES, same_domain_redirect


class SampleAuditSpider(scrapy.Spider):
    """Revisit selected homepage domains; failed or inaccessible sites fail the check."""

    name = "audit"
    custom_settings = {"ITEM_PIPELINES": {}, "LOG_LEVEL": "INFO"}

    def __init__(self, sample="output/sample/sample.jsonl", **kwargs):
        """Read the immutable sampled domains and their original homepage text."""
        super().__init__(**kwargs)
        # Read physical JSONL records, not Unicode text line boundaries.
        with Path(sample).open(encoding="utf-8") as handle:
            self.records = [json.loads(line) for line in handle if line.strip()]

    async def start(self):
        """Submit one homepage request per sampled registrable domain."""
        for row in self.records:
            yield self._request(row["domain"], 0)

    def _request(self, domain, candidate, *, url=None, redirect_chain=()):
        """Try homepage variants, tracking in-domain redirects and audit ownership."""
        url = url or homepage_candidates(domain)[candidate]
        return scrapy.Request(url, callback=self.parse_home, errback=self.on_error,
                              meta={"sample_domain": domain, "candidate": candidate,
                                    "redirect_chain": redirect_chain,
                                    "handle_httpstatus_all": True}, dont_filter=True)

    def _retry_or_fail(self, domain, candidate, status=None, reason=None):
        """Emit one final failure only after normal homepage variants are exhausted."""
        if candidate < 3:
            yield self._request(domain, candidate + 1)
        else:
            yield {"domain": domain, "url": homepage_candidates(domain)[candidate],
                   "live_status": status, "live_ok": False, "decision": "down",
                   "word_count": 0, "greek_word_count": 0,
                   "greek_share": None, "reason": reason or "unavailable"}

    def parse_home(self, response):
        """Classify the *current* homepage, not an internal article or language metadata."""
        domain = response.meta["sample_domain"]
        content_type = response.headers.get(b"Content-Type", b"").decode("latin1").lower()
        if response.status in REDIRECT_STATUSES:
            target, chain, error = same_domain_redirect(
                response.url, response.headers.get(b"Location"), domain,
                tuple(response.meta.get("redirect_chain", ())),
                self.crawler.settings.getint("REDIRECT_MAX_TIMES", 4),
            )
            if target:
                yield self._request(domain, response.meta["candidate"], url=target,
                                    redirect_chain=chain)
            else:
                yield from self._retry_or_fail(domain, response.meta["candidate"],
                                               response.status, error)
            return
        if response.status in (401, 403, 429):
            yield {"domain": domain, "url": response.url, "live_status": response.status,
                   "live_ok": False, "decision": "blocked", "reason": "access_or_rate_limited"}
            return
        if response.status != 200 or "html" not in content_type or domain_of(response.url) != domain:
            yield from self._retry_or_fail(domain, response.meta["candidate"], response.status,
                                           "unavailable_or_non_html")
            return
        text, stats = check_html(response.text)
        yield {"domain": domain, "url": response.url, "live_status": 200,
               "live_ok": stats["word_count"] > 0, "reason": "checked_homepage",
               "text": text, **stats}

    def on_error(self, failure):
        """Do not bypass robots restrictions; record them as an unverified failure."""
        meta = failure.request.meta
        domain = meta["sample_domain"]
        message = failure.getErrorMessage()[:250]
        if "robots" in message.lower():
            yield {"domain": domain, "url": failure.request.url, "live_ok": False,
                   "decision": "blocked", "reason": message}
        else:
            yield from self._retry_or_fail(domain, meta["candidate"], reason=message)
