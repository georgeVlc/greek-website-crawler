"""Normalize web URLs and identify websites under the public suffix list."""

from __future__ import annotations

from hashlib import sha256
import ipaddress
import re
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import tldextract

# use a bundled public suffix snapshot for repeatable results on both machines.
_extract = tldextract.TLDExtract(suffix_list_urls=(), include_psl_private_domains=False)
TRACKING_KEYS = {"fbclid", "gclid", "msclkid", "igshid", "ref_src"}
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")


def valid_hostname(host: str) -> bool:
    """Reject unsafe DNS hosts before Scrapy constructs a request."""
    if not host or any(unicodedata.category(char)[0] in "CZ" for char in host):
        return False
    try:
        ascii_host = host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return False
    return (len(ascii_host) <= 253 and all(
        _HOST_LABEL.fullmatch(label) for label in ascii_host.split(".")
    ))


def normalize_url(raw: str) -> str | None:
    """Normalize web links while retaining query parameters that identify pages."""
    raw = raw.strip()
    if not raw:
        return None
    if "://" not in raw:
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", raw):
            return None
        raw = "https://" + raw
    try:
        parts = urlsplit(raw)
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
            return None
        if parts.username or parts.password:
            return None
        host = parts.hostname.lower().rstrip(".")
        if not valid_hostname(host):
            return None
        port = parts.port
        if port and not ((parts.scheme.lower() == "https" and port == 443)
                         or (parts.scheme.lower() == "http" and port == 80)):
            host = f"{host}:{port}"
        query = urlencode([
            (key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if not key.lower().startswith("utm_") and key.lower() not in TRACKING_KEYS
        ], doseq=True)
        return urlunsplit((parts.scheme.lower(), host, parts.path or "/", query, ""))
    except (ValueError, TypeError):
        return None


def domain_of(url: str) -> str | None:
    """Return the website identity, including an accessible public-suffix root.

    Strip an ordinary leading www *before* public suffix extraction, so public
    suffix roots such as gov.gr are not misidentified as the site www.gov.gr.
    """
    normalized = normalize_url(url)
    if not normalized:
        return None
    host = urlsplit(normalized).hostname
    if not host:
        return None
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        pass

    # www is a conventional hostname prefix, not an independently counted site.
    while host.startswith("www."):
        host = host[4:]
    if "." not in host or host == "localhost":
        return None
    parts = _extract(host)
    registered = parts.top_domain_under_public_suffix.lower()
    if registered:
        return registered

    # a public suffix may itself host a website, such as gov.gr.
    # only a successful homepage fetch can make this candidate count as Greek.
    if parts.suffix and host == parts.suffix.lower():
        return host
    return None


def homepage_candidates(domain: str) -> list[str]:
    """Generate HTTPS/HTTP homepage fallbacks without creating www.www hosts."""
    canonical_host = domain
    while canonical_host.startswith("www."):
        canonical_host = canonical_host[4:]
    hosts = [canonical_host, f"www.{canonical_host}"]
    return [f"{scheme}://{host}/" for scheme in ("https", "http") for host in hosts]


def shard_of(domain: str, shards: int) -> int:
    """Assign a registrable domain to one deterministic worker across machines."""
    if shards < 1:
        raise ValueError("shards must be positive")
    return int.from_bytes(sha256(domain.encode("utf-8")).digest()[:8], "big") % shards
