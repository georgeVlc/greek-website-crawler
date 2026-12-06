"""Bounded HTTP redirects without leaving the website's registrable domain.

Scrapy requests in this project use handle_httpstatus_all=True so its built-in
RedirectMiddleware *does not* follow the response. Both spiders handle the
3xx response explicitly, preserving partition ownership and robots checks.
"""

from urllib.parse import urljoin

from greekcrawler.urls import domain_of, normalize_url

REDIRECT_STATUSES = frozenset((301, 302, 303, 307, 308))


def same_domain_redirect(url: str, location: str | bytes | None, domain: str,
                         chain: tuple[str, ...] = (), max_hops: int = 4):
    """Return (next_url, updated_chain, error); never return a foreign URL.

    ``chain`` includes the starting URL and each successfully followed URL.
    Count a redirect as one hop, even if the hostname/scheme stays unchanged.
    """
    previous = tuple(chain) or (normalize_url(url) or url,)
    if not location:
        return None, previous, "redirect_missing_location"
    if isinstance(location, bytes):
        location = location.decode("latin-1")
    target = normalize_url(urljoin(url, location.strip()))
    if not target:
        return None, previous, "redirect_invalid_location"
    if domain_of(target) != domain:
        return None, previous, "redirect_cross_domain"
    if target in previous:
        return None, previous, "redirect_loop"
    if len(previous) - 1 >= max_hops:
        return None, previous, "redirect_limit"
    return target, (*previous, target), None
