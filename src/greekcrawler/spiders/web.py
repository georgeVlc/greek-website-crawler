"""Discover Greek website candidates and verify their homepages with Part A rules."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

import scrapy

from greekcrawler.config import config_hash, load_config
from greekcrawler.greek import check_html, is_greek_word
from greekcrawler.storage import (connect, pending_candidates, recovery_candidates,
                                 sync_policy, source_report)
from greekcrawler.urls import domain_of, homepage_candidates, normalize_url, shard_of
from greekcrawler.policy import (cooldown_base, cooldown_delay, skip_reason,
                                 source_is_productive, targeted_candidate)
from greekcrawler.frontier_queue import select_startup
from greekcrawler.redirects import REDIRECT_STATUSES, same_domain_redirect


class GreekWebSpider(scrapy.Spider):
    """Use a persistent domain frontier and an independent polite Scrapy request queue."""

    name = "web"

    def __init__(self, seeds="seeds/start_urls.txt", mode="balanced", run_id="run-1",
                 shards=1, shard=0, focus_sources="", verify_only="0",
                 verify_pool="balanced", max_domains="", recover="", exclude_known_db="", **kwargs):
        """Load shared crawl budgets and deterministic domain ownership."""
        super().__init__(**kwargs)
        self.config = load_config()
        if mode not in self.config["discovery"]:
            raise ValueError(f"Unknown discovery mode: {mode}")
        self.limits = dict(self.config["discovery"][mode])
        # verification uses the balanced request budget but never discovers links.
        flag = str(verify_only).strip().lower()
        if flag not in ("0", "1", "false", "true", "no", "yes"):
            raise ValueError("verify_only must be true or false")
        self.verify_only = flag in ("1", "true", "yes")
        self.recover = str(recover).strip().lower()
        self.exclude_known_db = str(exclude_known_db).strip()
        self.excluded_known: set[str] = set()
        if self.recover not in ("", "redirects", "down", "cooldowns"):
            raise ValueError("recover must be redirects, down, or cooldowns")
        if self.recover and self.verify_only:
            raise ValueError("--recover and --verify-only are mutually exclusive")
        if self.recover and mode != "balanced":
            raise ValueError("--recover requires balanced mode")
        self.verify_pool = str(verify_pool).strip().lower()
        if self.verify_pool not in ("balanced", "broad-only", "all"):
            raise ValueError("verify_pool must be balanced, broad-only or all")
        if self.verify_only and mode != "balanced":
            raise ValueError("--verify-only requires balanced mode")
        if not self.verify_only and self.verify_pool != "balanced":
            raise ValueError("--verify-pool requires --verify-only")
        if str(max_domains).strip():
            requested = int(max_domains)
            if not (self.verify_only or self.recover) or not 1 <= requested <= self.limits["max_domains"]:
                raise ValueError("--max-domains requires --verify-only or --recover and a number within the mode budget")
            self.limits["max_domains"] = requested
        self.frontier_settings = self.config["frontier"]
        self.policy = self.config["policy"]
        self.scheduling = self.config["scheduling"]
        self.mode = mode
        self.run_id = run_id
        # focus is opt-in and affects startup order, never Greek qualification.
        supplied = [value.strip() for value in str(focus_sources).split(",") if value.strip()]
        self.focus_sources = tuple(dict.fromkeys(domain_of(value) for value in supplied))
        if None in self.focus_sources:
            raise ValueError("--focus-sources requires valid registrable domain names")
        self.config_hash = config_hash(self.config)
        self.policy_version = self.config["project"]["policy_version"]
        self.shards, self.shard = int(shards), int(shard)
        if self.shards < 1 or not 0 <= self.shard < self.shards:
            raise ValueError("Expected 0 <= shard < shards")
        self.seeds = Path(seeds)
        self.domain_count = 0
        self.request_count = 0
        self.page_counts = Counter()
        self.home_scheduled = set()
        self.scheduled_urls = set()
        self.seen_candidates = set()
        self.sitemap_counts = Counter()
        self.seed_domains = set()
        self.approved_domains = set()
        self.known_checked = set()
        self.outcomes = Counter()
        self.loaded_pending = 0
        self.homepage_verified = set()
        self.active_cooldowns = set()
        self.skipped_domains = set()
        self.policy_skips = 0
        self.failure_counts = {}
        self.targeted_sources = {}
        self.targeted_settings = self.config.get("targeted", {})
        self.targeted_promoted = 0

    async def start(self):
        """Load saved candidates before starting fresh seed discovery.

        A Scrapy JOBDIR resumes unfinished requests within one job. SQLite holds
        unvisited domains across *different* jobs, modes and restarts.
        """
        db_path = self.crawler.settings.get("HELLAS_DB", self.config["project"]["database"])
        if self.exclude_known_db:
            baseline = Path(self.exclude_known_db).resolve()
            if baseline == Path(db_path).resolve():
                raise ValueError("--exclude-known-db cannot equal the active worker database")
            if not baseline.is_file():
                raise FileNotFoundError(f"Reference database not found: {baseline}")
            with sqlite3.connect(baseline.as_uri() + "?mode=ro", uri=True) as reference:
                self.excluded_known = {row[0] for row in reference.execute(
                    "SELECT domain FROM domains UNION SELECT domain FROM frontier")}
            if not self.excluded_known:
                raise ValueError("Reference database has no domains")
            self.logger.info("[EXCLUDE] frozen reference=%s known=%d",
                             baseline, len(self.excluded_known))
        db = connect(db_path)
        changes = sync_policy(db, self.policy, self.run_id)
        self.known_checked = {r[0] for r in db.execute(
            """SELECT domain FROM domains WHERE checked_at IS NOT NULL
               AND decision NOT IN ('cooldown','unverified','skipped')""")}
        # source yields and previous failures are read once per job, not per link.
        self.targeted_sources = {r["source"]: r for r in source_report(db, limit=None)}
        self.failure_counts = {r["domain"]: int(r["failure_count"]) for r in db.execute(
            "SELECT domain, failure_count FROM frontier WHERE failure_count > 0")}
        self.skipped_domains = {r[0] for r in db.execute(
            "SELECT domain FROM frontier WHERE status='skipped'")}
        self.active_cooldowns = {r[0] for r in db.execute(
            "SELECT domain FROM frontier WHERE status='cooldown' AND cooldown_until > ?",
            (datetime.now(timezone.utc).isoformat(timespec='seconds'),))}
        self.logger.info("[POLICY] pre-existing skipped=%d restored=%d cooling=%d",
                         changes['skipped'], changes['restored'], len(self.active_cooldowns))
        pending = []
        malformed = []
        if self.mode != "focused":
            candidates = (recovery_candidates(db, self.recover) if self.recover else
                          pending_candidates(db, self.frontier_settings["source_yield_bonus"],
                                             self.policy.get('source_penalties', {})))
            for row in candidates:
                if row["domain"] in self.excluded_known:
                    continue
                if shard_of(row["domain"], self.shards) != self.shard:
                    continue
                if self.verify_only:
                    # avoid cooldown retries in a verification experiment: only
                    # strictly pending candidates are part of its frozen cohort.
                    if row["status"] != "pending":
                        continue
                    if self.verify_pool == "balanced" and not row["balanced_ok"]:
                        continue
                    if self.verify_pool == "broad-only" and row["balanced_ok"]:
                        continue
                elif not self.recover and self.mode == "balanced" and not row["balanced_ok"]:
                    continue
                if not self.verify_only and self.mode == "targeted" and not targeted_candidate(
                        dict(row), self.targeted_sources, self.targeted_settings):
                    continue
                # legacy candidate rows can contain malformed DNS hostnames.
                # mark them skipped rather than aborting the whole spider.
                if domain_of(f"https://{row['domain']}/") != row["domain"]:
                    malformed.append(dict(row))
                    continue
                pending.append(dict(row))
                if self.mode == "targeted" and not row["balanced_ok"]:
                    self.targeted_promoted += 1
        db.close()

        for row in malformed:
            domain = row["domain"]
            self.skipped_domains.add(domain)
            self.policy_skips += 1
            self.logger.warning("[INVALID-DOMAIN] skipping frontier entry %r", domain)
            yield self._record(
                "policy_skip", domain, row["candidate_url"], row["source_url"],
                row["discovery_method"] or "frontier", reason="malformed_domain")

        if self.verify_only or self.recover:
            # no seeds, discovery pages or candidate events in this path. using
            # the full budget converts backlog into checked homepage decisions.
            chosen = (pending[:self.limits["max_domains"]] if self.recover else
                      select_startup(
                          pending, self.limits["max_domains"],
                          source_cap=self.frontier_settings.get("startup_source_cap", 20),
                          focus_sources=self.focus_sources,
                          focus_fraction=self.frontier_settings.get("focus_source_fraction", 0.75),
                          focus_source_cap=self.frontier_settings.get("focus_source_cap", 80),
                      ))
            self.logger.info(
                "[START] mode=%s pool=%s worker=%d/%d eligible=%d max_domains=%d",
                "recovery" if self.recover else "verify-only",
                self.recover or self.verify_pool, self.shard, self.shards,
                len(pending), self.limits["max_domains"])
            self.logger.info("[FRONTIER-PLAN] eligible=%d selected=%d focus=%s focused=%d",
                             len(pending), len(chosen), ",".join(self.focus_sources) or "none",
                             sum(r.get("source_domain") in self.focus_sources for r in chosen))
            for row in chosen:
                domain = row["domain"]
                if domain in self.home_scheduled or (domain in self.known_checked and not self.recover):
                    continue
                request = self._home_request(
                    domain, 0, row["source_url"], row["discovery_method"] or "frontier",
                    0, priority=int(row["rank"]))
                if request is None:
                    continue
                self.home_scheduled.add(domain)
                self.domain_count += 1
                self.loaded_pending += 1
                yield request
            self.logger.info("[FRONTIER] %s queued=%d reserved_for_new=0 requests=%d",
                             "recovery" if self.recover else "verify-only",
                             self.loaded_pending, self.request_count)
            return

        seeds = []
        for raw in self.seeds.read_text(encoding="utf-8").splitlines():
            text = raw.strip()
            if text and not text.startswith("#"):
                url = normalize_url(text)
                domain = domain_of(url) if url else None
                if domain and domain not in self.excluded_known:
                    seeds.append(url)
                    self.seed_domains.add(domain)
        self.logger.info("[START] mode=%s worker=%d/%d seeds=%d pending_available=%d "
                         "targeted_broad_promoted=%d",
                         self.mode, self.shard, self.shards, len(seeds), len(pending),
                         self.targeted_promoted)
        for url in seeds:
            for item in self._discover(url, parent=None, method="seed", depth=0, balanced_ok=True):
                yield item

            # a seed can point directly at a directory or member-list page. the
            # homepage check alone cannot discover links on that deeper page.
            # schedule it separately as a non-counting page, with the usual
            # robots policy, domain delay, request budget and page cap applied.
            domain = domain_of(url)
            parts = urlsplit(url)
            is_deep_seed = parts.path not in ("", "/") or bool(parts.query)
            if (is_deep_seed and domain in self.home_scheduled
                    and self.page_counts[domain] < self.limits["max_pages_per_domain"]):
                meta = self._base_meta("page", domain, None, "seed", 0)
                request = self._request(url, self.parse_page, meta,
                                        priority=self.scheduling.get("seed_page_priority", 500))
                if request:
                    self.page_counts[domain] += 1
                    self.logger.info("[SEED-PAGE] queued=%s", url)
                    yield request

        # reserve a fraction of the per-run domain budget for NEW links discovered
        # while parsing responses. Otherwise the saved backlog consumes all slots,
        # and a new domain cannot be checked until a later job.
        startup_cap = max(1, int(self.limits["max_domains"] *
                                 self.frontier_settings.get("startup_pending_fraction", 0.70)))
        # source-diverse selection avoids starvation by giant directory lists.
        # focus_sources adds a measured, temporary priority boost without any
        # SQL rewrite or permanent database mutation.
        slots = max(0, startup_cap - self.domain_count)
        chosen = select_startup(
            pending, slots,
            source_cap=self.frontier_settings.get("startup_source_cap", 20),
            focus_sources=self.focus_sources,
            focus_fraction=self.frontier_settings.get("focus_source_fraction", 0.75),
            focus_source_cap=self.frontier_settings.get("focus_source_cap", 80),
        )
        self.logger.info("[FRONTIER-PLAN] eligible=%d selected=%d focus=%s focused=%d",
                         len(pending), len(chosen), ",".join(self.focus_sources) or "none",
                         sum(r.get("source_domain") in self.focus_sources for r in chosen))
        for row in chosen:
            if self.domain_count >= startup_cap:
                break
            domain = row["domain"]
            if domain in self.home_scheduled or domain in self.known_checked:
                continue
            # replay the homepage, not the original deep link used to discover it.
            self.loaded_pending += 1
            for item in self._discover(f"https://{domain}/", row["source_url"],
                                       row["discovery_method"] or "frontier", 0,
                                       balanced_ok=bool(row["balanced_ok"]),
                                       priority=int(row["rank"])):
                yield item
        self.logger.info("[FRONTIER] resumed=%d reserved_for_new=%d queued_requests=%d",
                         self.loaded_pending,
                         max(0, self.limits["max_domains"] - self.domain_count),
                         self.request_count)

    def _base_meta(self, kind, domain, parent, method, depth):
        """Preserve discovery origin and depth across requests and failures."""
        return {"kind": kind, "website": domain, "parent_url": parent,
                "discovery_method": method, "crawl_depth": depth,
                "handle_httpstatus_all": True}

    def _request(self, url, callback, meta, priority=0):
        """Queue a URL only when the current request budget allows it."""
        key = normalize_url(url)
        if not key or key in self.scheduled_urls:
            return None
        if self.request_count >= self.limits["max_requests"]:
            return None
        try:
            request = scrapy.Request(url=key, callback=callback, errback=self.on_error,
                                     meta=meta, priority=priority, dont_filter=False)
        except ValueError as exc:
            # one bad URL must never stop all remaining queued homepages.
            self.logger.warning("[INVALID-URL] ignored %r: %s", key, exc)
            return None
        self.request_count += 1
        self.scheduled_urls.add(key)
        return request

    def _priority(self, method, greek_source=False):
        """Compute a stable initial priority from shared configuration."""
        base = self.frontier_settings.get(f"{method}_priority",
                                          self.frontier_settings["hyperlink_priority"])
        return base + (self.frontier_settings["greek_page_bonus"] if greek_source else 0)

    def _save_candidate(self, domain, url, parent, method, balanced_ok):
        """Store a candidate and apply hard exclusions before scheduling requests."""
        if domain in self.excluded_known:
            return
        self.seen_candidates.add(domain)
        eligible = bool(balanced_ok or domain.endswith('.gr') or domain in self.seed_domains)
        yield self._record('candidate', domain, url, parent, method,
                           priority=self._priority(method, balanced_ok), balanced_ok=eligible)
        reason = skip_reason(domain, self.policy)
        if reason and domain not in self.skipped_domains:
            self.skipped_domains.add(domain)
            self.policy_skips += 1
            self.logger.info('[SKIP] domain=%s reason=%s', domain, reason)
            yield self._record('policy_skip', domain, url, parent, method, reason=reason)
        if len(self.seen_candidates) <= 10 or len(self.seen_candidates) % 500 == 0:
            self.logger.info('[DISCOVER] domain=%s via=%s total=%d',
                             domain, method, len(self.seen_candidates))

    def _discover(self, url, parent, method, depth, balanced_ok=False, priority=None):
        """Save every new candidate, even if this job cannot visit it yet."""
        domain = domain_of(url)
        if not domain or domain in self.excluded_known:
            return
        if domain not in self.seen_candidates:
            if len(self.seen_candidates) >= self.config['crawl']['max_candidates_per_run']:
                return
            yield from self._save_candidate(domain, url, parent, method, balanced_ok)
        if domain in self.skipped_domains or domain in self.active_cooldowns:
            return

        # candidates owned by another worker remain pending for a later handoff.
        if shard_of(domain, self.shards) != self.shard:
            return
        if balanced_ok:
            self.approved_domains.add(domain)
        if not self._allow_domain(url, domain, parent):
            return
        if domain in self.known_checked and method != "seed":
            return
        if domain not in self.home_scheduled:
            if self.domain_count >= self.limits["max_domains"]:
                return
            self.home_scheduled.add(domain)
            self.domain_count += 1
            req = self._home_request(domain, 0, parent, method, depth,
                                     priority=priority or self._priority(method, balanced_ok))
            if req:
                yield req
                if self.domain_count <= 10 or self.domain_count % 100 == 0:
                    self.logger.info("[QUEUE] domain=%s scheduled=%d", domain, self.domain_count)

        if (depth <= self.limits['depth'] and domain in self.homepage_verified
                and self.page_counts[domain] < self.limits['max_pages_per_domain']):
            # external deep links are deferred; homepages get checked before articles.
            if urlsplit(url).path not in ('', '/') or urlsplit(url).query:
                meta = self._base_meta('page', domain, parent, method, depth)
                request = self._request(url, self.parse_page, meta,
                                        priority=self.scheduling['internal_page_priority'])
                if request:
                    self.page_counts[domain] += 1
                    yield request

    def _allow_domain(self, url, domain, parent=None):
        """Apply focused/balanced/broad traversal rules without deleting candidates."""
        if domain in self.seed_domains or domain in self.approved_domains or domain in self.home_scheduled:
            return True
        policy = self.limits["external_links"]
        if policy == "none":
            return False
        if policy == "all":
            return True
        if policy == "targeted":
            source = domain_of(parent) if parent else None
            if source_is_productive(source, self.targeted_sources, self.targeted_settings):
                return True
            if any(domain.endswith(suffix) for suffix in
                   self.targeted_settings.get("preferred_suffixes", [".gr", ".cy"])):
                return True
        url_lower = url.lower()
        return domain.endswith(".gr") or "/el/" in url_lower or "/gr/" in url_lower

    def _home_request(self, domain, index, parent, method, depth, priority=100):
        """Try root, www and HTTP candidates while preserving one domain identity."""
        urls = homepage_candidates(domain)
        if index >= len(urls):
            return None
        meta = self._base_meta("homepage", domain, parent, method, depth)
        meta["home_index"] = index
        return self._request(urls[index], self.parse_homepage, meta,
                             priority=self.scheduling['homepage_priority'] + priority)

    def _record(self, kind, domain, url, parent, method, **extra):
        """Create an observation carrying the exact crawl configuration metadata."""
        return {"kind": kind, "domain": domain, "url": url,
                "parent_url": parent, "discovery_method": method,
                "run_id": self.run_id,
                "discovery_mode": (f"recovery-{self.recover}" if self.recover
                                   else "verify-only" if self.verify_only else self.mode),
                "config_hash": self.config_hash, "policy_version": self.policy_version,
                **extra}

    def _follow_http_redirect(self, response, callback):
        """Follow only same-domain 3xx, subject to loop, request and hop limits.

        http status handling stays in the spider: automatic RedirectMiddleware
        would otherwise hide failures or fetch another worker's domains.
        Every hop goes through Scrapy's robots check and per-domain downloader slot.
        """
        meta = response.meta
        target, chain, error = same_domain_redirect(
            response.url, response.headers.get(b"Location"), meta["website"],
            tuple(meta.get("redirect_chain", ())),
            self.crawler.settings.getint("REDIRECT_MAX_TIMES", 4),
        )
        if error:
            self.logger.info("[REDIRECT-STOP] domain=%s status=%s reason=%s url=%s",
                             meta["website"], response.status, error, response.url)
            return None, error
        # Do not copy downloader-internal state such as retry counters,
        # download slots, latency or Scrapy depth into a fresh redirected request.
        retained = ("kind", "website", "parent_url", "discovery_method",
                    "crawl_depth", "home_index", "dns_failed_hosts",
                    "handle_httpstatus_all")
        next_meta = {key: meta[key] for key in retained if key in meta}
        next_meta["redirect_chain"] = chain
        request = self._request(target, callback, next_meta,
                                priority=self.scheduling["homepage_priority"])
        if request is None:
            # Budget exhaustion keeps the domain retryable; duplicates/loops
            # move to the next homepage variant if capacity remains.
            return None, "redirect_not_scheduled"
        self.logger.info("[REDIRECT] domain=%s %s => %s",
                         meta["website"], response.url, request.url)
        return request, None

    def parse_homepage(self, response):
        """Apply the assignment's exact word rule to homepages only."""
        domain = response.meta["website"]
        content_type = response.headers.get(b"Content-Type", b"").decode("latin1").lower()
        valid = response.status == 200 and "html" in content_type and domain_of(response.url) == domain
        if response.status in REDIRECT_STATUSES:
            request, error = self._follow_http_redirect(response, self.parse_homepage)
            if request:
                yield request
            else:
                yield from self._failed_home(response.meta, response.url, response.status, error)
            return
        if response.status == 429:
            yield from self._cooldown(response.meta, response.request.url, 'rate_limited',
                                      response.status, response.headers.get(b'Retry-After'))
            return
        if response.status in (500, 502, 503, 504, 522, 524):
            yield from self._cooldown(response.meta, response.request.url, 'server_error',
                                      response.status)
            return
        if response.status in (401, 403):
            self.outcomes["blocked"] += 1
            self.logger.warning("[BLOCKED] %s HTTP %d", domain, response.status)
            yield self._record("homepage", domain, response.request.url,
                               response.meta.get("parent_url"), response.meta["discovery_method"],
                               final_url=response.url, status_code=response.status,
                               decision="blocked", error="access_or_rate_limited")
            return
        if not valid:
            yield from self._failed_home(response.meta, response.url, response.status,
                                         "unavailable_or_non_html")
            return
        text, stats = check_html(response.text,
                                 self.config["qualification"]["min_greek_word_share"])
        self.outcomes[stats["decision"]] += 1
        self.homepage_verified.add(domain)
        self.failure_counts.pop(domain, None)
        label = "ACCEPT" if stats["decision"] == "greek" else "REJECT"
        self.logger.info("[%s] %s greek=%d/%d share=%s", label, domain,
                         stats["greek_word_count"], stats["word_count"],
                         f"{stats['greek_share']:.1%}" if stats["greek_share"] is not None else "blank")
        yield self._record("homepage", domain, response.request.url,
                           response.meta.get("parent_url"), response.meta["discovery_method"],
                           final_url=response.url, status_code=response.status,
                           html_lang=response.css("html::attr(lang)").get(),
                           title=response.css("title::text").get(), text=text, **stats)
        if self.verify_only or self.recover:
            return
        yield from self._links(response, parent_is_greek=stats["decision"] == "greek")
        if self.limits["sitemap"]:
            yield from self._queue_sitemap(domain, response.url)

    def _cooldown(self, meta, url, reason, status=None, retry_after=None):
        """Defer temporary failures rather than marking them permanently checked."""
        domain = meta['website']
        self.active_cooldowns.add(domain)
        self.outcomes['cooldown'] += 1
        retry_seconds = 0
        if retry_after:
            raw = retry_after.decode('ascii', errors='ignore') if isinstance(retry_after, bytes) else str(retry_after)
            if raw.isdigit():
                retry_seconds = int(raw)
            else:
                try:
                    date = parsedate_to_datetime(raw)
                    retry_seconds = max(0, int((date - datetime.now(timezone.utc)).total_seconds()))
                except (ValueError, TypeError, OverflowError):
                    pass
        previous = self.failure_counts.get(domain, 0)
        actual_delay = cooldown_delay(reason, previous, self.policy, retry_seconds)
        self.failure_counts[domain] = previous + 1
        self.logger.warning('[COOLDOWN] domain=%s reason=%s failure=%d delay=%ss',
                            domain, reason, previous + 1, actual_delay)
        yield self._record('homepage', domain, url, meta.get('parent_url'),
                           meta.get('discovery_method'), final_url=url,
                           status_code=status, error=reason, decision='cooldown',
                           cooldown_seconds=cooldown_base(reason, self.policy),
                           max_cooldown_seconds=self.policy['max_cooldown_seconds'],
                           retry_after_seconds=retry_seconds)

    def _next_home_request(self, meta):
        """Try the next untried variant; DNS failure applies to both URL schemes."""
        domain = meta["website"]
        failed_hosts = set(meta.get("dns_failed_hosts", ()))
        urls = homepage_candidates(domain)
        for index in range(meta.get("home_index", 0) + 1, len(urls)):
            # Retrying the same unresolved host over HTTP cannot fix DNS.
            if urlsplit(urls[index]).hostname in failed_hosts:
                continue
            request = self._home_request(domain, index, meta.get("parent_url"),
                                         meta["discovery_method"],
                                         meta.get("crawl_depth", 0))
            if request:
                request.meta["dns_failed_hosts"] = tuple(sorted(failed_hosts))
                return request
        return None

    def _failed_home(self, meta, url, status, reason):
        """Try alternate homepages; don't mark a budget-limited check as down."""
        req = self._next_home_request(meta)
        if req:
            yield req
        elif self.request_count < self.limits["max_requests"]:
            self.outcomes["down"] += 1
            self.logger.warning("[DOWN] %s reason=%s", meta["website"], reason)
            yield self._record("homepage", meta["website"], url, meta.get("parent_url"),
                               meta["discovery_method"], final_url=url,
                               status_code=status, error=reason, decision="down")
        else:
            self.logger.info("[DEFER] %s remains pending (request budget reached)",
                             meta["website"])

    def parse_page(self, response):
        """Follow links on internal pages without counting those pages as websites."""
        if response.status in REDIRECT_STATUSES:
            request, _ = self._follow_http_redirect(response, self.parse_page)
            if request:
                yield request
            return
        domain = response.meta["website"]
        yield self._record("page", domain, response.request.url,
                           response.meta.get("parent_url"), response.meta["discovery_method"],
                           final_url=response.url, status_code=response.status)
        if response.status != 200 or "html" not in response.headers.get(b"Content-Type", b"").decode("latin1"):
            return
        _, stats = check_html(response.text)
        yield from self._links(response, parent_is_greek=stats["decision"] == "greek")

    def _links(self, response, parent_is_greek):
        """Store outbound domains even when the current mode cannot visit them."""
        if self.verify_only:
            return
        depth = response.meta.get("crawl_depth", 0) + 1
        parent_domain = response.meta["website"]
        for anchor in response.css("a[href]"):
            target = normalize_url(response.urljoin(anchor.attrib.get("href", "")))
            destination = domain_of(target) if target else None
            if not destination:
                continue
            external = destination != parent_domain
            label = " ".join(anchor.css("::text").getall())
            greek_label = any(is_greek_word(word) for word in label.split())
            hinted = (destination.endswith(".gr") or greek_label or parent_is_greek
                      or "/el/" in target.lower() or "/gr/" in target.lower())
            # in focused mode we still save external candidates for a future broader run.
            if depth > self.limits["depth"] or (external and self.limits["external_links"] == "none"):
                if (destination not in self.seen_candidates and
                        len(self.seen_candidates) < self.config['crawl']['max_candidates_per_run']):
                    yield from self._save_candidate(destination, target, response.url,
                                                    'hyperlink', hinted)
                continue
            yield from self._discover(target, response.url, "hyperlink", depth,
                                      balanced_ok=hinted if external else False)

    def _queue_sitemap(self, domain, parent_url):
        """Try the conventional sitemap path within the configured budget."""
        if self.verify_only:
            return
        if self.sitemap_counts[domain] >= self.config["crawl"]["max_sitemap_files_per_domain"]:
            return
        self.sitemap_counts[domain] += 1
        meta = self._base_meta("sitemap", domain, parent_url, "sitemap", 0)
        # A working homepage may be on www while the bare hostname has no DNS.
        # Request the sitemap from the actual successful host and scheme.
        parts = urlsplit(parent_url)
        sitemap_url = f"{parts.scheme}://{parts.netloc}/sitemap.xml"
        req = self._request(sitemap_url, self.parse_sitemap, meta,
                            priority=self.scheduling['sitemap_priority'])
        if req:
            yield req

    def parse_sitemap(self, response):
        """Read sitemap indexes and URL lists with an explicit size cap."""
        if response.status in REDIRECT_STATUSES:
            request, _ = self._follow_http_redirect(response, self.parse_sitemap)
            if request:
                yield request
            return
        domain = response.meta["website"]
        yield self._record("sitemap", domain, response.request.url,
                           response.meta.get("parent_url"), "sitemap",
                           final_url=response.url, status_code=response.status)
        if response.status != 200:
            return
        try:
            root = ET.fromstring(response.body)
        except ET.ParseError:
            return
        is_index = root.tag.endswith("sitemapindex")
        limit = self.config["crawl"]["max_sitemap_urls"]
        for index, element in enumerate(root.iter()):
            if index > 2 * limit:
                break
            if not element.tag.endswith("loc") or not element.text:
                continue
            target = normalize_url(element.text)
            if not target:
                continue
            if is_index:
                nested = domain_of(target)
                if nested == domain and self.sitemap_counts[domain] < self.config["crawl"]["max_sitemap_files_per_domain"]:
                    self.sitemap_counts[domain] += 1
                    meta = self._base_meta("sitemap", domain, response.url, "sitemap", 0)
                    req = self._request(target, self.parse_sitemap, meta,
                                        priority=self.scheduling['sitemap_priority'])
                    if req:
                        yield req
            else:
                yield from self._discover(target, response.url, "sitemap", 1, balanced_ok=True)

    def _network_homepage_fallback(self, meta, failed_url, reason):
        """Try alternate homepage URLs before deferring a transient host failure.

        The bare host and www can have different DNS, TLS and server behavior.
        This does not bypass a robots denial or a 429 rate limit: those are
        handled separately and remain terminal/temporarily deferred.
        """
        failed_hosts = set(meta.get("dns_failed_hosts", ()))
        if reason == "dns_failure":
            failed_hosts.add(urlsplit(failed_url).hostname)
        # Carry failed DNS hostnames across fallbacks so we don't retry a
        # nonexistent hostname using a different protocol.
        meta = {**meta, "dns_failed_hosts": tuple(sorted(failed_hosts))}
        request = self._next_home_request(meta)
        if request:
            self.logger.info("[HOME-FALLBACK] domain=%s reason=%s to=%s",
                             meta["website"], reason, request.url)
            yield request
        elif self.request_count < self.limits["max_requests"]:
            yield from self._cooldown(meta, failed_url, reason)
        else:
            self.logger.info("[DEFER] %s remains pending (fallback budget reached)",
                             meta["website"])

    def on_error(self, failure):
        """Record network failures without bypassing robots.txt restrictions."""
        request = failure.request
        meta = request.meta
        domain = meta.get("website") or domain_of(request.url)
        if not domain:
            return
        reason = failure.getErrorMessage()[:250]
        if meta.get("kind") == "homepage":
            if 'excluded_domain:' in reason:
                # a redirect may point at an excluded host; record that policy outcome.
                matched = reason.split('excluded_domain:', 1)[-1].split()[0]
                self.logger.info('[SKIP] redirected domain=%s reason=%s', domain, matched)
                yield self._record('policy_skip', domain, request.url,
                                   meta.get('parent_url'), meta.get('discovery_method'),
                                   reason='excluded_domain:' + matched)
            elif "robots.txt" in reason.lower() or "forbidden by robots" in reason.lower():
                self.outcomes["blocked"] += 1
                self.logger.warning("[BLOCKED] %s robots.txt", domain)
                yield self._record("homepage", domain, request.url,
                                   meta.get("parent_url"), meta.get("discovery_method"),
                                   final_url=request.url, error="robots_disallowed", decision="blocked")
            elif 'dns' in reason.lower() or 'resolve' in reason.lower() or 'lookup' in reason.lower():
                yield from self._network_homepage_fallback(meta, request.url, 'dns_failure')
            elif 'timeout' in reason.lower() or 'timed out' in reason.lower():
                yield from self._network_homepage_fallback(meta, request.url, 'timeout')
            elif 'certificate' in reason.lower() or 'tls' in reason.lower() or 'ssl' in reason.lower():
                # Try a hostname with its own valid certificate; never disable TLS checking.
                yield from self._network_homepage_fallback(meta, request.url, 'tls_error')
            else:
                yield from self._network_homepage_fallback(meta, request.url, 'network_error')
        else:
            self.logger.warning("[ERROR] %s %s", request.url, reason)
            yield self._record(meta.get("kind", "page"), domain, request.url,
                               meta.get("parent_url"), meta.get("discovery_method"), error=reason)

    def closed(self, reason):
        """Show a concise summary when Scrapy finishes or stops the job."""
        # Cooldowns are temporary failures, not homepage-language verifications.
        classified = sum(self.outcomes[k] for k in ('greek', 'not_greek', 'blank'))
        self.logger.info('[FINISH] reason=%s requests=%d candidates=%d classified=%d '
                         'greek=%d down=%d blocked=%d cooldown=%d skipped=%d promoted=%d',
                         reason, self.request_count, len(self.seen_candidates), classified,
                         self.outcomes['greek'], self.outcomes['down'],
                         self.outcomes['blocked'], self.outcomes['cooldown'],
                         self.policy_skips, self.targeted_promoted)
