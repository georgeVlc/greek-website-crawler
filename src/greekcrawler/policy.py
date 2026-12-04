"""Shared, explainable scheduling policy; never changes the official Greek word rule."""

from __future__ import annotations


def matching_domain(domain: str, patterns: list[str] | tuple[str, ...]) -> str | None:
    """Match one host or all its subdomains without substring false positives."""
    host = (domain or "").lower().strip(".")
    for raw in patterns:
        pattern = str(raw).lower().strip().strip(".")
        if pattern and (host == pattern or host.endswith("." + pattern)):
            return pattern
    return None


def skip_reason(domain: str, policy: dict) -> str | None:
    """Give an auditable hard-exclusion reason for one destination domain."""
    matched = matching_domain(domain, policy.get("skip_domains", []))
    return f"excluded_domain:{matched}" if matched else None


def source_penalty(source: str | None, policy: dict) -> int:
    """Deprioritize a discovery source without discarding its candidates."""
    source = (source or "").lower()
    for domain, penalty in policy.get("source_penalties", {}).items():
        if matching_domain(source, [domain]):
            return max(0, int(penalty))
    return 0


def cooldown_base(reason: str, policy: dict) -> int:
    """Choose a configurable retry delay for a temporary network failure."""
    defaults = policy.get("cooldown_seconds", {})
    return int(defaults.get(reason, defaults.get("network_error", 3600)))


def cooldown_delay(reason: str, previous_failures: int, policy: dict,
                   retry_after_seconds: int = 0) -> int:
    """Double each repeated failure's delay, capped unless the server requires longer."""
    base = max(1, cooldown_base(reason, policy))
    ceiling = max(base, int(policy.get("max_cooldown_seconds", 86400)))
    local_delay = min(ceiling, base * (2 ** min(max(previous_failures, 0), 16)))
    # retry-after is a server requirement and must not be reduced by our local cap.
    return max(local_delay, int(retry_after_seconds))


def source_is_productive(source: str | None, sources: dict, settings: dict) -> bool:
    """Use sufficiently sampled source yield, not unreliable one-off successes."""
    stats = sources.get(source or "", {})
    checks = int(stats.get("checked", 0))
    return (checks >= int(settings.get("min_source_checks", 4))
            and stats.get("yield") is not None
            and float(stats["yield"]) >= float(settings.get("min_source_yield", 0.65)))


def targeted_candidate(row: dict, sources: dict, settings: dict) -> bool:
    """Promote balanced candidates plus plausible non-Greek-TLD links from good sources."""
    if row.get("balanced_ok"):
        return True
    host = (row.get("domain") or "").lower()
    if any(host.endswith(suffix) for suffix in settings.get("preferred_suffixes", [".gr", ".cy"])):
        return True
    return source_is_productive(row.get("source_domain"), sources, settings)
