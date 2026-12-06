#!/usr/bin/env python3
"""Stream Common Crawl domain-graph vertices and retain Greek-TLD registered domains.

Expected input: CC Nov 2026 domain-vertices.txt.gz: id<TAB>reversed_domain<TAB>num_hosts.
No network calls; download the public dataset separately. Runs in constant input memory
(except for the unique resulting domain set).
"""
from __future__ import annotations
import argparse
import gzip
from pathlib import Path
from greekcrawler.urls import domain_of


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("vertices_gz")
    p.add_argument("-o", "--output", required=True)
    args = p.parse_args()
    seen: set[str] = set()
    total = 0
    with gzip.open(args.vertices_gz, "rt", encoding="utf-8", errors="replace") as src:
        for line in src:
            total += 1
            fields = line.rstrip("\n").split("\t")
            if len(fields) < 2:
                continue
            rev = fields[1].strip()
            if "," not in rev:
                continue
            labels = rev.split(",")
            if labels[0].lower() not in ("gr", "xn--qxam"):
                continue
            domain = domain_of(".".join(reversed(labels)))
            if domain and domain.endswith((".gr", ".xn--qxam")):
                seen.add(domain)
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as f:
        for d in sorted(seen):
            f.write(f"https://{d}/\n")
    print(f"Read {total:,} graph lines; wrote {len(seen):,} unique domains to {out}")

if __name__ == "__main__":
    main()
