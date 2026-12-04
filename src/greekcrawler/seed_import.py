"""Stream plain, CSV, JSONL and gzip URL sources into a deduplicated seed list."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import csv
import gzip
import json

from greekcrawler.urls import normalize_url, domain_of


def import_seeds(inputs: list[str], output: str, per_domain=2, limit=200000) -> dict:
    """Retain limited varied URLs per domain; never download source datasets automatically."""
    counts = Counter()
    seen = set()
    target = Path(output)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as dest:
        for name in inputs:
            path = Path(name)
            opening = gzip.open if path.suffix == ".gz" else open
            with opening(path, "rt", encoding="utf-8", errors="replace") as src:
                for line in src:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if line.startswith("{"):
                        try:
                            obj = json.loads(line)
                            line = obj.get("url") or obj.get("domain") or ""
                        except ValueError:
                            continue
                    elif "," in line and ("url" not in line.lower()[:5]):
                        # cSV with URL in the first field (or plain URLs with commas in paths).
                        line = next(csv.reader([line]))[0]
                    url = normalize_url(line)
                    domain = domain_of(url) if url else None
                    if not domain or url in seen or counts[domain] >= per_domain:
                        continue
                    seen.add(url)
                    counts[domain] += 1
                    dest.write(url + "\n")
                    if len(seen) >= limit:
                        return {"unique_urls": len(seen), "domains": len(counts)}
    return {"unique_urls": len(seen), "domains": len(counts)}
