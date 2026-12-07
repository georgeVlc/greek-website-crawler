"""SQLite observations, durable candidate frontier, and worker database merging."""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
from hashlib import sha256
from pathlib import Path
import gzip
import sqlite3
from uuid import uuid4

from greekcrawler.urls import domain_of
from greekcrawler.policy import skip_reason, source_penalty, cooldown_delay


def utc_now() -> str:
    """Use a portable UTC timestamp in every stored observation."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: str | Path) -> sqlite3.Connection:
    """Open one worker's database and migrate older databases in place."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS domains (
          domain TEXT PRIMARY KEY,
          homepage_url TEXT,
          homepage_text BLOB,
          word_count INTEGER,
          greek_word_count INTEGER,
          greek_share REAL,
          decision TEXT DEFAULT 'unverified',
          status_code INTEGER,
          error TEXT,
          title TEXT,
          html_lang TEXT,
          text_sha256 TEXT,
          discovered_from TEXT,
          discovery_method TEXT,
          run_id TEXT,
          discovery_mode TEXT,
          config_hash TEXT,
          policy_version TEXT,
          checked_at TEXT
        );
        CREATE TABLE IF NOT EXISTS observations (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          url TEXT, final_url TEXT, domain TEXT,
          kind TEXT, status_code INTEGER, error TEXT,
          parent_url TEXT, discovery_method TEXT,
          run_id TEXT, discovery_mode TEXT,
          fetched_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_observations_domain ON observations(domain);
        CREATE TABLE IF NOT EXISTS discoveries (
          domain TEXT, source_url TEXT, discovery_method TEXT,
          run_id TEXT, discovery_mode TEXT, discovered_at TEXT,
          UNIQUE(domain, source_url, discovery_method, run_id)
        );
        CREATE TABLE IF NOT EXISTS frontier (
          domain TEXT PRIMARY KEY,
          candidate_url TEXT NOT NULL,
          source_url TEXT,
          source_domain TEXT,
          discovery_method TEXT,
          source_run_id TEXT,
          source_mode TEXT,
          priority INTEGER NOT NULL DEFAULT 0,
          balanced_ok INTEGER NOT NULL DEFAULT 0,
          status TEXT NOT NULL DEFAULT 'pending',
          first_seen TEXT NOT NULL,
          last_seen TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_frontier_status_priority
          ON frontier(status, priority DESC);
        CREATE TABLE IF NOT EXISTS policy_events (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          domain TEXT NOT NULL,
          event_type TEXT NOT NULL,
          reason TEXT NOT NULL,
          run_id TEXT NOT NULL,
          source_domain TEXT,
          applied_at TEXT NOT NULL,
          UNIQUE(domain, event_type, reason, run_id)
        );
    """)
    # existing databases may predate the frontier: preserve every domain and its result.
    if db.execute("PRAGMA user_version").fetchone()[0] < 2:
        db.execute("""INSERT OR IGNORE INTO frontier
          (domain,candidate_url,source_url,source_domain,discovery_method,
           source_run_id,source_mode,priority,balanced_ok,status,first_seen,last_seen)
          SELECT domain, 'https://' || domain || '/', discovered_from, NULL,
                 COALESCE(discovery_method,'legacy'), run_id, discovery_mode, 30,
                 CASE WHEN domain LIKE '%.gr' THEN 1 ELSE 0 END,
                 CASE WHEN checked_at IS NULL THEN 'pending' ELSE 'done' END,
                 COALESCE(checked_at, ?), COALESCE(checked_at, ?)
          FROM domains""", (utc_now(), utc_now()))
        db.execute("PRAGMA user_version=2")
    # add policy state and per-homepage decisions to databases from earlier runs.
    columns = {row[1] for row in db.execute("PRAGMA table_info(frontier)")}
    for name, declaration in (
        ("skip_reason", "TEXT"), ("cooldown_until", "TEXT"),
        ("failure_count", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if name not in columns:
            db.execute(f"ALTER TABLE frontier ADD COLUMN {name} {declaration}")
    observation_columns = {row[1] for row in db.execute("PRAGMA table_info(observations)")}
    for name, declaration in (("decision", "TEXT"), ("greek_share", "REAL")):
        if name not in observation_columns:
            db.execute(f"ALTER TABLE observations ADD COLUMN {name} {declaration}")
    # Stable event identifiers make repeated cross-machine imports idempotent.
    # Legacy rows are assigned identifiers once; later backups retain them.
    for table, field in (("observations", "origin_id"),
                         ("discoveries", "discovery_id")):
        fields = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
        if field not in fields:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {field} TEXT")
        missing = db.execute(f"SELECT rowid FROM {table} WHERE {field} IS NULL")
        for (rowid,) in missing:
            db.execute(f"UPDATE {table} SET {field}=? WHERE rowid=?",
                       (uuid4().hex, rowid))
        db.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS idx_{table}_{field} "
                   f"ON {table}({field})")
    db.execute("PRAGMA user_version=4")
    db.commit()
    return db


def save_observation(db: sqlite3.Connection, item: dict) -> None:
    """Record provenance and page checks without losing pending candidate domains."""
    kind = item.get("kind", "page")
    domain = item.get("domain")
    now = item.get("fetched_at") or utc_now()
    if not domain:
        return

    if kind == "policy_skip":
        # the policy event can arrive before its candidate item in an async pipeline.
        source_url = item.get('parent_url')
        db.execute("INSERT OR IGNORE INTO domains(domain) VALUES(?)", (domain,))
        db.execute("""INSERT OR IGNORE INTO frontier
          (domain,candidate_url,source_url,source_domain,discovery_method,
           source_run_id,source_mode,priority,balanced_ok,status,first_seen,last_seen)
          VALUES(?,?,?,?,?,?,?,0,0,'skipped',?,?)""",
          (domain, item.get('url') or f'https://{domain}/', source_url,
           domain_of(source_url) if source_url else None,
           item.get('discovery_method'), item.get('run_id'),
           item.get('discovery_mode'), now, now))
        reason = item["reason"]
        db.execute("""UPDATE frontier SET status='skipped', skip_reason=?,
                   cooldown_until=NULL, last_seen=?
                   WHERE domain=? AND status != 'done'""", (reason, now, domain))
        db.execute("""INSERT OR IGNORE INTO policy_events
            (domain,event_type,reason,run_id,source_domain,applied_at)
            VALUES(?,?,?,?,?,?)""",
            (domain, "skip", reason, item.get("run_id") or "[unknown]",
             domain_of(item.get("parent_url")) if item.get("parent_url") else None, now))
        return

    if kind in ("candidate", "discovery"):
        source_url = item.get("parent_url")
        method = item.get("discovery_method")
        db.execute("""INSERT OR IGNORE INTO discoveries
            (domain,source_url,discovery_method,run_id,discovery_mode,discovered_at,discovery_id)
            VALUES(?,?,?,?,?,?,?)""",
            (domain, source_url, method, item.get("run_id"), item.get("discovery_mode"), now,
             uuid4().hex))
        db.execute("INSERT OR IGNORE INTO domains(domain) VALUES(?)", (domain,))
        db.execute("""INSERT INTO frontier
            (domain,candidate_url,source_url,source_domain,discovery_method,
             source_run_id,source_mode,priority,balanced_ok,status,first_seen,last_seen)
            VALUES(?,?,?,?,?,?,?,?,?,'pending',?,?)
            ON CONFLICT(domain) DO UPDATE SET
              last_seen=excluded.last_seen,
              priority=MAX(frontier.priority, excluded.priority),
              balanced_ok=MAX(frontier.balanced_ok, excluded.balanced_ok)""",
            (domain, item.get("url") or f"https://{domain}/", source_url,
             domain_of(source_url) if source_url else None, method,
             item.get("run_id"), item.get("discovery_mode"),
             int(item.get("priority", 0)), int(bool(item.get("balanced_ok"))), now, now))
        return

    db.execute("""INSERT INTO observations
        (url,final_url,domain,kind,status_code,error,parent_url,discovery_method,
         run_id,discovery_mode,fetched_at,decision,greek_share,origin_id)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (item.get("url"), item.get("final_url"), domain, kind, item.get("status_code"),
         item.get("error"), item.get("parent_url"), item.get("discovery_method"),
         item.get("run_id"), item.get("discovery_mode"), now,
         item.get("decision"), item.get("greek_share"), uuid4().hex))
    if kind != "homepage":
        return

    # A failed refresh must not erase a previously accepted homepage's text
    # and classification. Keep the transient attempt in observations above.
    if item.get("decision") == "cooldown":
        existing = db.execute("SELECT decision FROM domains WHERE domain=?", (domain,)).fetchone()
        if existing and existing["decision"] == "greek":
            return

    text = item.get("text", "")
    db.execute("""INSERT INTO domains
        (domain,homepage_url,homepage_text,word_count,greek_word_count,
         greek_share,decision,status_code,error,title,html_lang,text_sha256,
         discovered_from,discovery_method,run_id,discovery_mode,config_hash,
         policy_version,checked_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(domain) DO UPDATE SET
          homepage_url=excluded.homepage_url, homepage_text=excluded.homepage_text,
          word_count=excluded.word_count, greek_word_count=excluded.greek_word_count,
          greek_share=excluded.greek_share, decision=excluded.decision,
          status_code=excluded.status_code, error=excluded.error,
          title=excluded.title, html_lang=excluded.html_lang,
          text_sha256=excluded.text_sha256, discovered_from=excluded.discovered_from,
          discovery_method=excluded.discovery_method, run_id=excluded.run_id,
          discovery_mode=excluded.discovery_mode, config_hash=excluded.config_hash,
          policy_version=excluded.policy_version, checked_at=excluded.checked_at""",
        (domain, item.get("final_url") or item.get("url"), gzip.compress(text.encode("utf-8")),
         item.get("word_count", 0), item.get("greek_word_count", 0),
         item.get("greek_share"), item.get("decision", "down"), item.get("status_code"),
         item.get("error"), item.get("title"), item.get("html_lang"),
         sha256(text.encode("utf-8")).hexdigest() if text else None,
         item.get("parent_url"), item.get("discovery_method"), item.get("run_id"),
         item.get("discovery_mode"), item.get("config_hash"), item.get("policy_version"), now))
    # a direct homepage observation (such as the offline demo) also gets a frontier row.
    db.execute("""INSERT OR IGNORE INTO frontier
        (domain,candidate_url,source_url,source_domain,discovery_method,
         source_run_id,source_mode,priority,balanced_ok,status,first_seen,last_seen)
        VALUES(?,?,?,?,?,?,?,0,1,'done',?,?)""",
        (domain, item.get("url") or f"https://{domain}/", item.get("parent_url"),
         domain_of(item["parent_url"]) if item.get("parent_url") else None,
         item.get("discovery_method"), item.get("run_id"), item.get("discovery_mode"), now, now))
    if item.get("decision") == "cooldown":
        # exponential backoff; the next job may retry once this timestamp passes.
        row = db.execute("SELECT failure_count FROM frontier WHERE domain=?", (domain,)).fetchone()
        failures = int(row["failure_count"]) if row else 0
        # reuse the same exponential formula displayed in the spider's log.
        backoff_policy = {
            "cooldown_seconds": {item.get("error") or "network_error":
                                 int(item.get("cooldown_seconds", 1800))},
            "max_cooldown_seconds": int(item.get("max_cooldown_seconds", 86400)),
        }
        delay = cooldown_delay(item.get("error") or "network_error", failures,
                               backoff_policy, int(item.get("retry_after_seconds", 0)))
        until = (datetime.fromisoformat(now) + timedelta(seconds=delay)).isoformat(timespec="seconds")
        db.execute("""UPDATE frontier SET status='cooldown', cooldown_until=?,
                   failure_count=failure_count+1, skip_reason=NULL, last_seen=?
                   WHERE domain=?""", (until, now, domain))
    else:
        # the official homepage decision is terminal unless a later explicit refresh runs.
        db.execute("""UPDATE frontier SET status='done',cooldown_until=NULL,
                   skip_reason=NULL,failure_count=0,last_seen=? WHERE domain=?""",
                   (now, domain))


def get_homepage_text(record: sqlite3.Row | dict) -> str:
    """Decompress the homepage text needed for reproducible random sampling."""
    compressed = record["homepage_text"]
    return gzip.decompress(compressed).decode("utf-8") if compressed else ""


def sync_policy(db: sqlite3.Connection, policy: dict, run_id: str) -> dict:
    """Apply a changed skip list to saved candidates and restore newly permitted ones."""
    skipped = restored = 0
    now = utc_now()
    # include the existing skip reason so policy changes can be detected.
    for row in db.execute("""SELECT domain,status,source_domain,skip_reason FROM frontier
                            WHERE status IN ('pending','skipped')""").fetchall():
        reason = skip_reason(row["domain"], policy)
        if reason and row["status"] != "skipped":
            db.execute("""UPDATE frontier SET status='skipped', skip_reason=?,last_seen=?
                          WHERE domain=?""", (reason, now, row["domain"]))
            db.execute("""INSERT OR IGNORE INTO policy_events
              (domain,event_type,reason,run_id,source_domain,applied_at)
              VALUES(?,?,?,?,?,?)""",
              (row["domain"], "skip", reason, run_id,
               row["source_domain"], now))
            skipped += 1
        elif (not reason and row["status"] == "skipped"
              and (row["skip_reason"] or "").startswith("excluded_domain:")):
            # Restore only exclusions removed from config. Malformed domains
            # are intrinsically invalid and must remain skipped across jobs.
            db.execute("""UPDATE frontier SET status='pending',skip_reason=NULL,last_seen=?
                          WHERE domain=?""", (now, row["domain"]))
            restored += 1
        elif reason and row["status"] == "skipped" and row["skip_reason"] != reason:
            db.execute("UPDATE frontier SET skip_reason=? WHERE domain=?",
                       (reason, row["domain"]))
    db.commit()
    return {"skipped": skipped, "restored": restored}


def pending_candidates(db: sqlite3.Connection, bonus: int = 60,
                       source_penalties: dict | None = None):
    """Prioritize ready pending domains, respecting cooldown and source penalties."""
    now = utc_now()
    rows = db.execute("""
        WITH yields AS (
          SELECT f.source_domain AS source, COUNT(*) AS checked,
            SUM(CASE WHEN d.decision='greek' AND d.status_code=200
                           AND d.word_count>0 AND d.greek_share>=0.5
                      THEN 1 ELSE 0 END) AS accepted
          FROM frontier f JOIN domains d ON d.domain=f.domain
          WHERE f.source_domain IS NOT NULL AND d.checked_at IS NOT NULL
            AND d.decision NOT IN ('cooldown','skipped')
          GROUP BY f.source_domain
        )
        SELECT f.*, f.priority + CAST(? *
          (COALESCE(y.accepted,0)+1.0)/(COALESCE(y.checked,0)+2.0) AS INTEGER) AS rank
        FROM frontier f LEFT JOIN yields y ON f.source_domain=y.source
        WHERE f.status='pending' OR (f.status='cooldown' AND f.cooldown_until <= ?)
    """, (bonus, now)).fetchall()
    policy = {"source_penalties": source_penalties or {}}
    ranked = []
    for row in rows:
        entry = dict(row)
        entry["rank"] -= source_penalty(entry["source_domain"], policy)
        ranked.append(entry)
    return sorted(ranked, key=lambda r: (-r["rank"], r["first_seen"], r["domain"]))


def recovery_candidates(db: sqlite3.Connection, pool: str) -> list[dict]:
    """Return a stable one-time retry cohort, without altering the frontier.

    Terminal failures are attempted at most once per recovery pool. This makes
    repeated bounded jobs progress instead of retrying the same redirect loops.
    Due cooldowns obey their existing retry timestamp and may recur only after
    another cooldown expires. No 'not_greek', blank, blocked, or robots row is
    implicitly reclassified or selected by this function.
    """
    if pool not in ("redirects", "down", "cooldowns"):
        raise ValueError(f"Unknown recovery pool: {pool}")
    if pool == "cooldowns":
        rows = db.execute("""
            SELECT f.* FROM frontier f
            WHERE f.status='cooldown'
              AND (f.cooldown_until IS NULL OR f.cooldown_until <= ?)
        """, (utc_now(),)).fetchall()
    else:
        redirects = "d.status_code IN (301,302,303,307,308)"
        condition = redirects if pool == "redirects" else f"(d.status_code IS NULL OR NOT ({redirects}))"
        rows = db.execute(f"""
            SELECT f.* FROM frontier f JOIN domains d ON d.domain=f.domain
            WHERE f.status='done' AND d.decision='down'
              AND ({condition})
              AND NOT EXISTS (
                SELECT 1 FROM observations o
                WHERE o.domain=f.domain AND o.kind='homepage'
                  AND o.discovery_mode=?
              )
        """, (f"recovery-{pool}",)).fetchall()
    # Deterministic pseudo-random order for representative pilot batches.
    # SHA also yields a stable selection across worker machines.
    return sorted(({**dict(row), "rank": 0} for row in rows),
                  key=lambda row: sha256(f"{pool}:{row['domain']}".encode()).digest())


def source_report(db: sqlite3.Connection, limit: int | None = 15) -> list[dict]:
    """Count verified Greek websites attributed to each first discovery source."""
    rows = db.execute("""
        SELECT COALESCE(f.source_domain, '[seed / import]') AS source,
          COUNT(*) AS candidates,
          SUM(CASE WHEN f.status='skipped' THEN 1 ELSE 0 END) AS skipped,
          SUM(CASE WHEN f.status='cooldown' THEN 1 ELSE 0 END) AS cooldown,
          SUM(CASE WHEN d.checked_at IS NOT NULL AND
                            d.decision NOT IN ('cooldown','skipped') THEN 1 ELSE 0 END) AS checked,
          SUM(CASE WHEN d.decision='greek' AND d.status_code=200
                        AND d.word_count>0 AND d.greek_share>=0.5
                   THEN 1 ELSE 0 END) AS accepted
        FROM frontier f LEFT JOIN domains d ON d.domain=f.domain
        GROUP BY COALESCE(f.source_domain, '[seed / import]')
        ORDER BY accepted DESC, checked DESC, candidates DESC, source
        LIMIT ?
    """, (limit if limit is not None else -1,)).fetchall()
    return [{**dict(row), "yield": round(row["accepted"] / row["checked"], 3)
             if row["checked"] else None} for row in rows]


def database_status(db: sqlite3.Connection, source_limit: int = 12) -> dict:
    """Summarize pending candidates, checked domains and productive sources."""
    counts = dict(db.execute("SELECT status, COUNT(*) FROM frontier GROUP BY status").fetchall())
    checked = db.execute("SELECT COUNT(*) FROM domains WHERE checked_at IS NOT NULL").fetchone()[0]
    greek = db.execute("""SELECT COUNT(*) FROM domains WHERE decision='greek'
       AND status_code=200 AND word_count>0 AND greek_share>=0.5""").fetchone()[0]
    return {"candidate_domains": sum(counts.values()), "pending": counts.get("pending", 0),
            "skipped": counts.get("skipped", 0), "cooldown": counts.get("cooldown", 0),
            "checked": checked, "accepted_greek": greek,
            "sources": source_report(db, source_limit)}


def _merge_one(dst: sqlite3.Connection, src: sqlite3.Connection) -> None:
    """Merge one stopped worker's records without duplicating event history.

    Homepage state uses the latest observed check; discovery/event histories are
    unioned by immutable UUIDs. A domain can exist in the frontier before it is
    verified, so create its placeholder domains row if necessary.
    """
    for row in src.execute("SELECT * FROM domains"):
        record = dict(row)
        old = dst.execute("SELECT checked_at FROM domains WHERE domain=?",
                          (record["domain"],)).fetchone()
        if old and (old["checked_at"] or "") >= (record["checked_at"] or ""):
            continue
        keys = list(record)
        dst.execute(f"INSERT OR REPLACE INTO domains ({','.join(keys)}) "
                    f"VALUES ({','.join('?' for _ in keys)})", list(record.values()))

    for table, uid in (("discoveries", "discovery_id"),
                       ("observations", "origin_id")):
        # `id` is a local AUTOINCREMENT key and must never be copied between DBs.
        for row in src.execute(f"SELECT * FROM {table}"):
            record = dict(row)
            record.pop("id", None)
            keys = list(record)
            dst.execute(f"INSERT OR IGNORE INTO {table} ({','.join(keys)}) "
                        f"VALUES ({','.join('?' for _ in keys)})", list(record.values()))

    for row in src.execute("SELECT * FROM frontier"):
        incoming = dict(row)
        domain = incoming["domain"]
        existing = dst.execute("SELECT * FROM frontier WHERE domain=?", (domain,)).fetchone()
        if existing is None:
            keys = list(incoming)
            dst.execute(f"INSERT INTO frontier ({','.join(keys)}) "
                        f"VALUES ({','.join('?' for _ in keys)})", list(incoming.values()))
        else:
            previous = dict(existing)
            earlier = incoming if incoming["first_seen"] < previous["first_seen"] else previous
            # Status is recomputed below from the winning homepage decision.
            priority = max(previous["priority"], incoming["priority"])
            balanced = max(previous["balanced_ok"], incoming["balanced_ok"])
            failure_count = max(previous["failure_count"], incoming["failure_count"])
            last_seen = max(previous["last_seen"], incoming["last_seen"])
            until = max(previous["cooldown_until"] or "", incoming["cooldown_until"] or "") or None
            status = ("done" if "done" in (previous["status"], incoming["status"])
                      else "skipped" if "skipped" in (previous["status"], incoming["status"])
                      else "cooldown" if "cooldown" in (previous["status"], incoming["status"])
                      else "pending")
            dst.execute("""UPDATE frontier SET candidate_url=?, source_url=?, source_domain=?,
                discovery_method=?, source_run_id=?, source_mode=?, first_seen=?,
                last_seen=?, priority=?, balanced_ok=?, failure_count=?,
                cooldown_until=?, skip_reason=?, status=? WHERE domain=?""",
                (earlier["candidate_url"], earlier["source_url"], earlier["source_domain"],
                 earlier["discovery_method"], earlier["source_run_id"], earlier["source_mode"],
                 earlier["first_seen"], last_seen, priority, balanced, failure_count,
                 until, previous["skip_reason"] or incoming["skip_reason"], status, domain))

    for row in src.execute("SELECT * FROM policy_events"):
        r = dict(row)
        dst.execute("""INSERT OR IGNORE INTO policy_events
          (domain,event_type,reason,run_id,source_domain,applied_at)
          VALUES(?,?,?,?,?,?)""", (r["domain"], r["event_type"], r["reason"],
                                    r["run_id"], r["source_domain"], r["applied_at"]))

    # Every pending candidate must remain visible to exports and source-yield reports.
    dst.execute("INSERT OR IGNORE INTO domains(domain) SELECT domain FROM frontier")
    # A terminal homepage check wins over an older pending/skipped/cooldown state.
    dst.execute("""UPDATE frontier SET status='done', cooldown_until=NULL,skip_reason=NULL
        WHERE domain IN (SELECT domain FROM domains WHERE checked_at IS NOT NULL
          AND decision NOT IN ('unverified','cooldown','skipped'))""")
    # Conversely, a newer transient homepage result must remain retryable.
    # An explicit frozen-reference exclusion must survive worker merges even
    # when a historical homepage decision is still 'cooldown'.
    dst.execute("""UPDATE frontier SET status='cooldown' WHERE domain IN
        (SELECT domain FROM domains WHERE decision='cooldown')
        AND NOT (status='skipped' AND skip_reason='reference_known')""")
    dst.execute("""UPDATE frontier SET cooldown_until=NULL
        WHERE status='skipped' AND skip_reason='reference_known'""")


def merge_databases(target: str, inputs: list[str]) -> None:
    """Atomically merge stopped workers' SQLite backups into the coordinator DB.

    Re-importing the same backup cannot double-count observations or discoveries.
    Never pass an active database: create a SQLite snapshot on the worker first.
    """
    target_path = Path(target).resolve()
    sources = [Path(p).resolve() for p in inputs]
    if len(set(sources)) != len(sources) or target_path in sources:
        raise ValueError("Source databases must be distinct from each other and the target")
    for source in sources:
        if not source.is_file():
            raise FileNotFoundError(f"Worker database not found: {source}")
    dst = connect(target_path)
    try:
        for source in sources:
            src = connect(source)
            try:
                with dst:
                    _merge_one(dst, src)
            finally:
                src.close()
    finally:
        dst.close()


class SQLitePipeline:
    """Write Scrapy observations to one SQLite database, with periodic commits."""

    @classmethod
    def from_crawler(cls, crawler):
        """Use the database path provided by the project CLI."""
        return cls(crawler.settings.get("HELLAS_DB", "output/crawl.sqlite3"))

    def __init__(self, path):
        """Initialize this worker's database connection."""
        self.db = connect(path)
        self.count = 0

    def process_item(self, item, spider=None):
        """Persist a single record; commit periodically for crash safety."""
        save_observation(self.db, dict(item))
        self.count += 1
        if self.count % 50 == 0:
            self.db.commit()
        return item

    def close_spider(self, spider=None):
        """Flush pending observations at the end of the run."""
        self.db.commit()
        self.db.close()
