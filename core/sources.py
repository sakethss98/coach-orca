"""Where each person's data comes from, per metric (decided 2026-12-02; config/sources.yaml).

Message text never hard-codes a device or app name. It asks this module which source supplies a metric for this
person (a workout names where workouts come from, sleep and readiness where those come from; one person can have
different sources for different metrics) and uses that source's config lines (its sync hint, its nap rule). A source
is named only when it's in config (supported) and this person has it connected. No source for a metric: None, and
the message says what the coach will do instead.

Which source wins for a metric: their own choice (their rules' `sources: {metric: key}`) when it's connected and
provides the metric, else the first connected source in config order that provides it.
"""
from functools import lru_cache

import yaml

from core.config import ROOT

METRICS = ("sleep", "readiness", "workouts", "activity", "body")


@lru_cache(maxsize=1)
def settings() -> dict:
    return yaml.safe_load((ROOT / "config" / "sources.yaml").read_text())


def entries() -> dict[str, dict]:
    return settings()["sources"]


def _has(user, key: str, entry: dict, use_fixtures: bool) -> bool:
    if entry.get("connection") == "typed":
        return user.wearable == key
    if use_fixtures:                  # fixtures stand in for one source, for anyone who didn't pick another
        return key == settings().get("fixtures") and user.wearable in (None, key)
    from connectors import tokens
    return tokens.connected(user.id, key)


def connected(user, use_fixtures: bool = False) -> list[str]:
    """The supported sources this person has connected, in config order."""
    return [key for key, entry in entries().items() if _has(user, key, entry, use_fixtures)]


def for_metric(user, metric: str, use_fixtures: bool = False) -> dict | None:
    """The source entry ({"key", "name", lines…}) that supplies `metric` for this person, or None."""
    have = connected(user, use_fixtures)
    chosen = ((user.goals().get("sources") or {}).get(metric))
    order = ([chosen] if chosen in have else []) + have
    for key in order:
        entry = entries()[key]
        if metric in entry.get("provides", []):
            return {"key": key, **entry}
    return None


def name(user, metric: str, use_fixtures: bool = False) -> str | None:
    found = for_metric(user, metric, use_fixtures)
    return found["name"] if found else None


def by_key(key: str | None) -> dict | None:
    """A source entry by its key (a record says where it came from: done_by "oura"), or None."""
    entry = entries().get(key or "")
    return {"key": key, **entry} if entry else None


def names(user, use_fixtures: bool = False) -> set[str]:
    """The names of the sources this person has connected (the only ones a reply may name)."""
    return {entries()[key]["name"] for key in connected(user, use_fixtures)}


def summary(user, use_fixtures: bool = False) -> str:
    """"sleep, readiness, workouts, activity and body from Oura" / "readiness from Whoop; nothing for sleep,
    workouts…" for the system message, so the coach names only what they have."""
    by_source, missing = {}, []
    for metric in METRICS:
        found = for_metric(user, metric, use_fixtures)
        if found:
            by_source.setdefault(found["name"], []).append(metric)
        else:
            missing.append(metric)
    parts = [f"{', '.join(ms)} from {src}" for src, ms in by_source.items()]
    if missing:
        parts.append(f"no source for {', '.join(missing)} (they tell you)")
    return "; ".join(parts)


def all_device_names() -> set[str]:
    """Every device or app name a reply might use: the supported ones and common ones we don't support yet. A reply
    naming one this person hasn't connected breaks a reply rule."""
    return {e["name"] for e in entries().values()} | set(settings().get("other_names", []))
