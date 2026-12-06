#!/usr/bin/env python3
"""Extract unique registrable homepage candidates from a Geofabrik Greece/Cyprus PBF.

Usage: uv run --with osmium python scripts/harvest_osm_websites.py \
  downloads/greece-latest.osm.pbf -o seeds/osm-greece-domains.txt

Outputs httpS homepage URLs, never reuses OSM POI page paths. No web requests.
Requires `osmium` (pyosmium) and the existing project's `greekcrawler` package.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

import osmium
from greekcrawler.urls import domain_of

KEYS = ("website", "contact:website", "url", "contact:url")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("pbf")
    p.add_argument("-o", "--output", required=True)
    p.add_argument("--greek-tld-only", action="store_true", help="Only .gr/.ελ/.cy: higher-yield pilot")
    args = p.parse_args()

    class Websites(osmium.SimpleHandler):
        def __init__(self):
            super().__init__()
            self.domains: set[str] = set()
            self.total_urls = 0

        def extract(self, obj):
            for k in KEYS:
                raw = obj.tags.get(k)
                if not raw:
                    continue
                for item in raw.split(";"):
                    item = item.strip()
                    if not item:
                        continue
                    self.total_urls += 1
                    domain = domain_of(item)
                    if domain and (not args.greek_tld_only or domain.endswith((".gr", ".xn--qxam", ".cy"))):
                        self.domains.add(domain)

        def node(self, obj): self.extract(obj)
        def way(self, obj): self.extract(obj)
        def relation(self, obj): self.extract(obj)

    handler = Websites()
    handler.apply_file(args.pbf, locations=False)
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as f:
        for domain in sorted(handler.domains):
            f.write(f"https://{domain}/\n")
    print(f"Scanned {handler.total_urls:,} website tag values; "+
          f"wrote {len(handler.domains):,} unique domains to {out}")


if __name__ == "__main__":
    main()
