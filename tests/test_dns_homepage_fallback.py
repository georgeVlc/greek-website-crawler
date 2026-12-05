"""DNS fallback must distinguish a missing apex hostname from a down website."""

import pytest

scrapy = pytest.importorskip("scrapy")

from greekcrawler.spiders.web import GreekWebSpider


class DNSFailure:
    def __init__(self, request, message="DNS lookup failed: no results for hostname lookup"):
        self.request = request
        self.message = message

    def getErrorMessage(self):
        return self.message


@pytest.mark.parametrize("mode,options", [
    ("targeted", {}),
    ("balanced", {"verify_only": "1"}),
])
def test_failed_apex_dns_retries_www_before_cooldown(mode, options):
    spider = GreekWebSpider(mode=mode, **options)
    apex = spider._home_request("gov.gr", 0, None, "frontier", 0)
    assert apex.url == "https://gov.gr/"

    produced = list(spider.on_error(DNSFailure(apex)))
    assert len(produced) == 1
    assert isinstance(produced[0], scrapy.Request)
    assert produced[0].url == "https://www.gov.gr/"
    assert produced[0].meta["website"] == "gov.gr"
    assert produced[0].meta["home_index"] == 1
    assert spider.outcomes["cooldown"] == 0


def test_all_dns_hosts_failing_cools_down_once_without_retrying_http_hosts():
    spider = GreekWebSpider(mode="targeted")
    request = spider._home_request("missing.gr", 0, None, "frontier", 0)
    attempted = [request.url]
    for _ in range(2):
        produced = list(spider.on_error(DNSFailure(request)))
        assert len(produced) == 1
        if isinstance(produced[0], scrapy.Request):
            request = produced[0]
            attempted.append(request.url)
        else:
            assert produced[0]["kind"] == "homepage"
            assert produced[0]["decision"] == "cooldown"
            assert produced[0]["error"] == "dns_failure"
    # DNS resolution cannot change between http and https for the same host.
    assert attempted == ["https://missing.gr/", "https://www.missing.gr/"]
    assert spider.outcomes["cooldown"] == 1


def test_dns_fallback_defers_instead_of_cooling_down_when_budget_exhausted():
    spider = GreekWebSpider(mode="targeted")
    spider.limits["max_requests"] = 1
    request = spider._home_request("gov.gr", 0, None, "frontier", 0)
    assert list(spider.on_error(DNSFailure(request))) == []
    assert spider.outcomes["cooldown"] == 0


def test_robots_disallow_does_not_trigger_www_fallback():
    spider = GreekWebSpider(mode="targeted")
    request = spider._home_request("gov.gr", 0, None, "frontier", 0)
    produced = list(spider.on_error(DNSFailure(request, "Forbidden by robots.txt")))
    assert len(produced) == 1
    assert produced[0]["decision"] == "blocked"
    assert spider.request_count == 1


@pytest.mark.parametrize("mode,options", [
    ("targeted", {}), ("balanced", {"verify_only": "1"}),
])
def test_timeout_at_apex_tries_www_before_cooldown(mode, options):
    """A timeout at the bare host doesn't prove www is unavailable."""
    spider = GreekWebSpider(mode=mode, **options)
    apex = spider._home_request("reliable.gr", 0, None, "frontier", 0)
    produced = list(spider.on_error(DNSFailure(apex, "User timeout caused connection failure")))
    assert len(produced) == 1
    assert isinstance(produced[0], scrapy.Request)
    assert produced[0].url == "https://www.reliable.gr/"
    assert spider.outcomes["cooldown"] == 0


def test_dns_failed_apex_is_not_retried_after_www_non_html():
    """The HTTP fallback must remember DNS failures from earlier attempts."""
    spider = GreekWebSpider(mode="targeted")
    first = spider._home_request("idika.gr", 0, None, "frontier", 0)
    www = list(spider.on_error(DNSFailure(first)))[0]
    assert www.url == "https://www.idika.gr/"
    # The www URL returned a non-HTML response; try http www, not http apex.
    produced = list(spider._failed_home(www.meta, www.url, 404, "unavailable_or_non_html"))
    assert len(produced) == 1
    assert isinstance(produced[0], scrapy.Request)
    assert produced[0].url == "http://www.idika.gr/"


def test_sitemap_follows_successful_homepage_hostname():
    """A www homepage should not cause a sitemap DNS retry on the bare host."""
    spider = GreekWebSpider(mode="targeted")
    requests = list(spider._queue_sitemap("idika.gr", "https://www.idika.gr/el/"))
    assert len(requests) == 1
    assert requests[0].url == "https://www.idika.gr/sitemap.xml"
    assert requests[0].meta["website"] == "idika.gr"
