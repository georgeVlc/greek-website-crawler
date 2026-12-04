"""Explainable URL grouping and normalization tests."""

from greekcrawler.urls import normalize_url, domain_of, shard_of


def test_www_and_blog_subdomains_count_as_one_greek_website():
    """The assignment counts a registrable domain once, regardless of subdomains."""
    assert domain_of("https://blog.news.gr/a") == "news.gr"
    assert domain_of("https://www.news.gr/") == "news.gr"


def test_public_suffixes_are_respected_for_multi_part_domains():
    """The site bbc.co.uk must not be reduced to the unrelated 'co.uk' suffix."""
    assert domain_of("https://x.bbc.co.uk/page") == "bbc.co.uk"


def test_tracking_parameters_and_fragments_do_not_duplicate_urls():
    """Tracking labels disappear, but the meaningful article ID remains."""
    assert normalize_url("https://www.news.gr/a?utm_source=x&id=3#title") == "https://www.news.gr/a?id=3"


def test_non_web_schemes_and_ip_hosts_are_excluded():
    """Email links and raw IP addresses are not valid competition website domains."""
    assert normalize_url("mailto:hello@example.com") is None
    assert domain_of("https://127.0.0.1/") is None


def test_two_machine_shard_assignment_is_stable():
    """The same registered domain always belongs to the same worker across machines."""
    assert shard_of("news.gr", 2) in (0, 1)
    assert shard_of("news.gr", 2) == shard_of("news.gr", 2)


def test_public_suffix_roots_are_not_forced_to_have_a_subdomain(monkeypatch):
    """The root gov.gr must not become www.gov.gr even though gov.gr is a public suffix."""
    from types import SimpleNamespace
    import greekcrawler.urls as urls

    def extract(host):
        """Simulate the public suffix list's unusual gov.gr entry."""
        if host == "gov.gr":
            return SimpleNamespace(suffix="gov.gr", top_domain_under_public_suffix="")
        if host == "minedu.gov.gr":
            return SimpleNamespace(suffix="gov.gr", top_domain_under_public_suffix=host)
        return SimpleNamespace(suffix="gr", top_domain_under_public_suffix=host)

    monkeypatch.setattr(urls, "_extract", extract)
    assert urls.domain_of("https://gov.gr/") == "gov.gr"
    assert urls.domain_of("https://www.gov.gr/") == "gov.gr"
    assert urls.domain_of("https://www.www.gov.gr/") == "gov.gr"
    assert urls.domain_of("https://www.minedu.gov.gr/") == "minedu.gov.gr"


def test_homepage_fallbacks_never_create_double_www():
    """A repeated www prefix is removed before constructing fallback hostnames."""
    from greekcrawler.urls import homepage_candidates

    assert homepage_candidates("www.gov.gr") == [
        "https://gov.gr/", "https://www.gov.gr/",
        "http://gov.gr/", "http://www.gov.gr/",
    ]
    assert "www.www." not in " ".join(homepage_candidates("www.www.gov.gr"))
