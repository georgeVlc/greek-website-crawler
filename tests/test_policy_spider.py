"""Spider scheduling checks without sending network traffic."""

import pytest

scrapy = pytest.importorskip('scrapy')

from greekcrawler.spiders.web import GreekWebSpider
from greekcrawler.spiders.domain_slot import RegisteredDomainSlot


def test_discovering_excluded_domain_keeps_provenance_without_fetching_it():
    """A social link becomes one candidate and one skip event, not an HTTP request."""
    spider = GreekWebSpider(mode='balanced')
    outputs = list(spider._discover('https://www.instagram.com/page',
                                     'https://hub.gr/', 'hyperlink', 1))
    assert [item['kind'] for item in outputs] == ['candidate', 'policy_skip']
    assert spider.request_count == 0


def test_new_external_deep_page_only_queues_homepage_first():
    """The homepage must be verified before an external article is fetched."""
    spider = GreekWebSpider(mode='broad')
    outputs = list(spider._discover('https://new-site.gr/some/article',
                                     'https://hub.gr/', 'hyperlink', 1))
    requests = [item for item in outputs if isinstance(item, scrapy.Request)]
    assert len(requests) == 1
    assert requests[0].url == 'https://new-site.gr/'
    assert requests[0].priority >= spider.scheduling['homepage_priority']


def test_internal_pages_queue_only_after_homepage_verification():
    """Internal links use a lower priority after the homepage has been processed."""
    spider = GreekWebSpider(mode='broad')
    spider.seed_domains.add('known.gr')
    spider.homepage_verified.add('known.gr')
    outputs = list(spider._discover('https://known.gr/article',
                                     'https://known.gr/', 'hyperlink', 1))
    requests = [item for item in outputs if isinstance(item, scrapy.Request)]
    assert len(requests) == 2
    priorities = {req.meta['kind']: req.priority for req in requests}
    assert priorities['homepage'] > priorities['page']


def test_excluded_hosts_are_not_blocked_in_official_sample_audit():
    """Scheduling exclusions must not interfere with required random verification."""
    class Request:
        url = 'https://instagram.com/'
        meta = {'sample_domain': 'instagram.com'}

    middleware = RegisteredDomainSlot()
    assert middleware.process_request(Request()) is None
