"""Politeness + safety: registered-domain slots and private-address refusal."""
from urllib.parse import urlsplit
import ipaddress
from scrapy.exceptions import IgnoreRequest
from greekcrawler.urls import domain_of
from greekcrawler.config import load_config
from greekcrawler.policy import skip_reason


class RegisteredDomainSlot:
    """Apply network safety, skip policies and a shared per-domain downloader slot."""

    def __init__(self):
        """Load the same exclusion policy that the spider uses."""
        self.policy = load_config()["policy"]

    def process_request(self, request, spider=None):
        """Keep private IPs out and consistently assign the registrable-domain slot."""
        host = urlsplit(request.url).hostname or ""
        if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
            raise IgnoreRequest("Local target excluded")
        try:
            if not ipaddress.ip_address(host).is_global:
                raise IgnoreRequest("Non-public IP target excluded")
        except ValueError:
            pass
        domain = domain_of(request.url)
        if domain:
            reason = skip_reason(domain, self.policy)
            # only discovery traffic is excluded; the official sample audit is independent.
            if reason and request.meta.get('kind') in ('homepage', 'page', 'sitemap'):
                raise IgnoreRequest(reason)
            request.meta["download_slot"] = domain
        return None
