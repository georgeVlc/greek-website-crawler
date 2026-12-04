"""Optional polite Common Crawl CDX lookup for a small set of known seed domains."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import json
import time

from greekcrawler.urls import normalize_url, domain_of


API = "https://index.commoncrawl.org"


def discover_urls(domains_file: str, output: str, index_count=2, per_domain=100,
                  delay=2.0, user_agent="GreekAcademicResearch/0.1 (contact: update-me)"):
    """Use a few indexed-host queries, not a bulk TLD scrape; respect API rate limits."""
    if delay < 1:
        raise ValueError("Please space Common Crawl index queries by at least 1 second")
    with urlopen(Request(API + "/collinfo.json", headers={"User-Agent": user_agent}), timeout=20) as response:
        indexes = [row["id"] for row in json.load(response)[:index_count]]
    domains = []
    for row in Path(domains_file).read_text(encoding="utf-8").splitlines():
        row = row.strip()
        if row and not row.startswith("#"):
            domain = domain_of(row)
            if domain and domain not in domains:
                domains.append(domain)
    dest = Path(output)
    dest.parent.mkdir(parents=True, exist_ok=True)
    seen = set()
    count = 0
    with dest.open("w", encoding="utf-8") as file:
        for domain in domains:
            gathered = 0
            for index in indexes:
                time.sleep(delay)
                query = urlencode({"url": f"*.{domain}", "output": "json", "filter": "status:200"})
                url = f"{API}/{index}-index?{query}"
                try:
                    with urlopen(Request(url, headers={"User-Agent": user_agent}), timeout=35) as response:
                        for line in response:
                            try:
                                candidate = normalize_url(json.loads(line).get("url", ""))
                            except ValueError:
                                continue
                            if candidate and candidate not in seen and domain_of(candidate) == domain:
                                seen.add(candidate)
                                file.write(candidate + "\n")
                                count += 1
                                gathered += 1
                            if gathered >= per_domain:
                                break
                except Exception as error:
                    # a rate-limited archive is not a reason to hammer the index.
                    print(f"Skipped {domain} in {index}: {type(error).__name__}: {error}")
                if gathered >= per_domain:
                    break
    return {"seed_domains":len(domains), "indexes":indexes, "imported_urls":count}
