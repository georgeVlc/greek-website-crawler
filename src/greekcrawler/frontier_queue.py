"""choose diverse, reproducible startup homepage checks from the ranked frontier."""

from __future__ import annotations

from collections import Counter, defaultdict, deque


def select_startup(rows, slots: int, *, source_cap: int = 20,
                   focus_sources: tuple[str, ...] = (),
                   focus_fraction: float = 0.75,
                   focus_source_cap: int = 80) -> list[dict]:
    """Select ready candidates while avoiding one source monopolizing a job.

    incoming rows retain the existing smoothed-yield, priority and age ordering.
    a requested source-focused experiment reserves part of the startup budget
    for its first-discovery sources. the remaining slots preserve broad coverage.
    the caps are soft: if needed, a final pass fills available startup slots.
    """
    slots = max(0, int(slots))
    if not slots:
        return []
    source_cap = max(1, int(source_cap))
    focus_source_cap = max(1, int(focus_source_cap))
    focus_fraction = min(1.0, max(0.0, float(focus_fraction)))
    sources = tuple(dict.fromkeys(source.lower() for source in focus_sources if source))
    selected = []
    chosen = set()
    count = Counter()

    def add(row):
        """Preserve the ranked candidate's original metadata and identity."""
        domain = row["domain"]
        if domain in chosen or len(selected) >= slots:
            return False
        chosen.add(domain)
        selected.append(row)
        count[row.get("source_domain") or "[unknown]"] += 1
        return True

    # an explicitly focused run samples all listed sources, not just the
    # single source whose candidates happen to have the highest current rank.
    focus_queues = defaultdict(deque)
    if sources:
        for row in rows:
            if row.get("source_domain") in sources:
                focus_queues[row["source_domain"]].append(row)
        reserve = min(slots, int(slots * focus_fraction))
        while len(selected) < reserve:
            progress = False
            for source in sources:
                if len(selected) >= reserve:
                    break
                queue = focus_queues[source]
                if queue and count[source] < focus_source_cap:
                    progress |= add(queue.popleft())
            if not progress:
                break

    # the general pool retains global ranking, but each source is initially
    # limited to a small number of startup slots, leaving room for others.
    for row in rows:
        source = row.get("source_domain") or "[unknown]"
        if len(selected) >= slots:
            break
        if count[source] < source_cap:
            add(row)

    # never waste available slots solely because too few sources were found.
    for row in rows:
        if len(selected) >= slots:
            break
        add(row)
    return selected
