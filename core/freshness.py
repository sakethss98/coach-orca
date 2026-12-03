"""Fresh wearable data (Fix pass 1, BUG-9). Every line comes from the config entry of the source their sleep and
readiness come from (config/sources.yaml, core/sources.py): no device name is written here.

A data question ("check my metrics", "how did I sleep?", "is it updated?", "I had a nap", "too late for a run?")
refetches the wearable when our last fetch is older than `max_age_min` (config/freshness.yaml), before the agent
reads anything. Then code adds, only when it applies:
- "Oura data as of 8:15pm." under a reply that states numbers from a health tool (our fetch time: Oura doesn't say
  when the ring last synced to its app, so we never claim a sync time);
- "Updated from Oura: readiness 78 → 85." when the refetch changed a number;
- the source's sync_hint when today's sleep or readiness isn't in yet, or they mention a nap before the evening;
- its nap_evening line for a nap mentioned after its nap_evening_after (Oura counts it in the next day's scores).
"""
import re
from datetime import date, datetime, time, timedelta
from functools import lru_cache

import yaml

from connectors import oura
from connectors.health import Health
from core import db, sources
from core.config import ROOT
from core.labels import clock

DATA_CATEGORIES = {"recovery_sleep", "trends_patterns"}
DATA_WORDS = re.compile(r"\b(metrics?|stats|numbers|sleep|slept|readiness|hrv|resting (heart|hr)|heart rate|"
                        r"update[sd]?|synced?|sync(ing)?|refresh|naps?|napped|too late for (a|my) (run|workout))\b",
                        re.I)
NAP = re.compile(r"\b(naps?|napped|napping)\b", re.I)
SHOWN = {"readiness_score": "readiness", "sleep_score": "sleep score", "sleep_hours": "sleep",
         "hrv_ms": "HRV", "resting_hr": "resting heart rate"}
UNITS = {"sleep_hours": " h", "hrv_ms": " ms"}
HEALTH_TOOLS = {"get_today", "refresh_health", "health_range", "day_summary"}


def source_line(fresh: dict | None, field: str, **values) -> str | None:
    """A line from the source's config entry (as_of, changed, sync_hint, nap_evening), or None if it has none."""
    entry = sources.by_key((fresh or {}).get("source"))
    text = (entry or {}).get(field)
    return text.format(**values) if text else None


@lru_cache(maxsize=1)
def settings() -> dict:
    return yaml.safe_load((ROOT / "config" / "freshness.yaml").read_text())


def wanted(message: str, categories: list[str]) -> bool:
    """A question about their wearable data (by its route, or its words)."""
    return bool(set(categories) & DATA_CATEGORIES) or bool(DATA_WORDS.search(message))


def _today(raw: dict | None, day: date, tz) -> dict:
    return oura.daily_metrics(raw, day, tz) if raw else {}


def before_answer(user, day: date, now: datetime, use_fixtures: bool) -> dict | None:
    """Refetch when our copy is older than max_age_min. Returns the facts the reply lines need:
    {"as_of": iso time of our fetch, "changed": [[name, before, after]], "missing_today": bool}, or None when no
    wearable is connected."""
    health = Health(use_fixtures)
    src = sources.for_metric(user, "readiness", use_fixtures) or sources.for_metric(user, "sleep", use_fixtures)
    if src is None or src.get("connection") != "api" or not health.connected(user):
        return None
    cache = db.get_oura_cache(user.id)
    old = _today(cache["raw"], day, user.tz) if cache else {}
    stale = cache is None or now - cache["fetched_at"] > timedelta(minutes=settings()["max_age_min"])
    if stale:
        try:
            health.refresh(user, day, now)
        except Exception:                     # a failed fetch never blocks the answer: the old copy stays
            pass
        cache = db.get_oura_cache(user.id)
    new = _today(cache["raw"], day, user.tz) if cache else {}
    changed = [[key, old.get(key), new.get(key)] for key in SHOWN
               if old.get(key) is not None and new.get(key) is not None and old[key] != new[key]]
    return {"as_of": cache["fetched_at"].isoformat() if cache else None, "changed": changed if stale else [],
            "missing_today": new.get("readiness_score") is None or new.get("sleep_score") is None,
            "source": src["key"]}


def _value(key: str, value) -> str:
    return f"{value:g}{UNITS.get(key, '')}" if isinstance(value, (int, float)) else str(value)


def _numbers(value) -> set[float]:
    """Every number in a tool result's health data (times and dates are text, so they never count)."""
    if isinstance(value, bool) or value is None:
        return set()
    if isinstance(value, (int, float)):
        return {round(float(value), 1)}
    if isinstance(value, dict):
        return set().union(*(_numbers(v) for v in value.values())) if value else set()
    if isinstance(value, list):
        return set().union(*(_numbers(v) for v in value)) if value else set()
    return set()


def health_numbers(results: list[tuple[str, dict]]) -> set[float]:
    """The numbers this turn's health tools returned: get_today's health part, the others whole."""
    found = set()
    for name, result in results:
        if name == "get_today":
            found |= _numbers(result.get("health"))
        elif name in HEALTH_TOOLS:
            found |= _numbers(result)
    return found


def states_health(reply: str, numbers: set[float]) -> bool:
    said = {round(float(n), 1) for n in re.findall(r"(?<![\d:])\d+(?:\.\d+)?(?![\d:])", reply.replace(",", ""))}
    return bool(said & numbers)


def lines(fresh: dict | None, message: str, reply: str, numbers: set[float], now: datetime, tz) -> list[str]:
    """The code lines this reply gets (none unless they apply). `numbers`: this turn's health tool numbers."""
    if fresh is None:
        return []
    out = []
    if fresh["changed"]:
        out.append(source_line(fresh, "changed", changes=", ".join(f"{SHOWN[k]} {_value(k, a)} → {_value(k, b)}"
                                                                   for k, a, b in fresh["changed"])))
    if states_health(reply, numbers) and fresh["as_of"] and "as of" not in reply.lower():
        out.append(source_line(fresh, "as_of", time=clock(datetime.fromisoformat(fresh["as_of"]).astimezone(tz))))
    after = (sources.by_key(fresh.get("source")) or {}).get("nap_evening_after")
    evening = bool(after) and now.time() >= time.fromisoformat(after)
    if NAP.search(message) and evening:
        out.append(source_line(fresh, "nap_evening"))
    elif fresh["missing_today"] or NAP.search(message):
        out.append(source_line(fresh, "sync_hint"))
    return [line for line in out if line]
