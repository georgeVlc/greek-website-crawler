#!/usr/bin/env python3
"""Extract novel .gr/.ελ registrable domains from Common Crawl's 2026 domain Web Graph.

Input: gzip TSV: vertex_id<TAB>reversed.domain<TAB>number_of_hosts
The domain labels are DOT-separated in reverse order: gr.example -> example.gr.
Requires a frozen reference SQLite database so a second machine can crawl a
cohort disjoint from the primary machine's existing frontier.
"""

from __future__ import annotations

import argparse
import gzip
from pathlib import Path
import random
import sqlite3

from greekcrawler.urls import domain_of

GREEK_TLDS = {"gr", "xn--qxam", "ελ"}


def known_domains(db_path: Path) -> set[str]:
    if not db_path.is_file():
        raise FileNotFoundError(f"Reference database missing: {db_path}")
    with sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        known = {row[0] for row in db.execute(
            "SELECT domain FROM domains UNION SELECT domain FROM frontier")}
    if not known:
        raise ValueError("Reference database contains no domains; refusing unsafe import")
    return known


def reverse_domain(value: str) -> str | None:
    """Return normalized registrable Greek-TLD domain from graph reverse spelling."""
    labels = value.strip().strip(".").split(".")
    if len(labels) < 2 or labels[0].lower() not in GREEK_TLDS:
        return None
    hostname = ".".join(reversed(labels))
    domain = domain_of(hostname)
    if domain and (domain.endswith((".gr", ".xn--qxam", ".ελ"))):
        return domain
    return None


def extract(source: Path, excluded: set[str]) -> tuple[list[str], dict[str, int]]:
    found = set()
    counts = {"graph_rows": 0, "greek_tld_rows": 0, "already_known": 0,
              "invalid": 0, "duplicates": 0}
    with gzip.open(source, "rt", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            counts["graph_rows"] += 1
            fields = line.rstrip("\r\n").split("\t")
            if len(fields) < 2:
                continue
            reversed_name = fields[1].strip()
            if reversed_name.split(".", 1)[0].lower() not in GREEK_TLDS:
                continue
            counts["greek_tld_rows"] += 1
            domain = reverse_domain(reversed_name)
            if not domain:
                counts["invalid"] += 1
            elif domain in excluded:
                counts["already_known"] += 1
            elif domain in found:
                counts["duplicates"] += 1
            else:
                found.add(domain)
    return sorted(found), counts


def write_seeds(dest: Path, domains: list[str]) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("w", encoding="utf-8", newline="\n") as handle:
        handle.writelines(f"https://{domain}/\n" for domain in domains)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("vertices_gz", type=Path, help="November 2026 domain-vertices.txt.gz")
    ap.add_argument("--exclude-db", type=Path, required=True,
                    help="Frozen 15,591-site release SQLite DB (all known domains excluded)")
    ap.add_argument("-o", "--output", type=Path,
                    default=Path("seeds/commoncrawl-gr-2026.txt"))
    ap.add_argument("--pilot-output", type=Path,
                    default=Path("seeds/commoncrawl-gr-2026-pilot.txt"))
    ap.add_argument("--pilot-size", type=int, default=30)
    ap.add_argument("--seed", type=int, default=3352606)
    args = ap.parse_args(argv)
    if args.pilot_size < 1:
        ap.error("--pilot-size must be positive")
    if args.output.resolve() == args.pilot_output.resolve():
        ap.error("full output and pilot output must differ")
    if not args.vertices_gz.is_file():
        ap.error(f"graph not found: {args.vertices_gz}")
    excluded = known_domains(args.exclude_db)
    domains, counts = extract(args.vertices_gz, excluded)
    if not domains:
        ap.error("No new Greek domains extracted. Check graph format and baseline DB.")
    write_seeds(args.output, domains)
    pilot_size = min(args.pilot_size, len(domains))
    pilot = sorted(random.Random(args.seed).sample(domains, pilot_size))
    write_seeds(args.pilot_output, pilot)
    print(f"Frozen baseline: {len(excluded):,} known domains")
    for key, value in counts.items():
        print(f"{key}: {value:,}")
    print(f"Full list: {len(domains):,} unique novel domains -> {args.output}")
    print(f"Random pilot: {pilot_size:,} domains (seed={args.seed}) -> {args.pilot_output}")


if __name__ == "__main__":
    main()
