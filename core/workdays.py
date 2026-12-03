"""Whether today is a workday for them, and their hours (Fix pass 1). From their onboarding answers: work hours and
workdays (their rules' schedule); a holiday in config/holidays.yaml is a day off; a day they said otherwise in chat
(their rules' `work_days_said`: {"2026-12-24": true}) wins over both.
"""
import calendar
from datetime import date
from functools import lru_cache

import yaml

from core.config import ROOT

DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


@lru_cache(maxsize=1)
def _holidays() -> list[dict]:
    return yaml.safe_load((ROOT / "config" / "holidays.yaml").read_text())["holidays"]


def holiday(day: date) -> str | None:
    """The holiday's name on this date, or None."""
    for h in _holidays():
        if h["month"] != day.month:
            continue
        if "day" in h and h["day"] == day.day:
            return h["name"]
        if "weekday" in h and DAY_KEYS[day.weekday()] == h["weekday"]:
            last = calendar.monthrange(day.year, day.month)[1]
            nth = (day.day - 1) // 7 + 1
            if (h["nth"] == "last" and day.day + 7 > last) or h["nth"] == nth:
                return h["name"]
    return None


def today(rules: dict, day: date) -> dict:
    """{"working": bool | None, "hours": "09:00-17:00" | "varies" | None, "why": str}. working None = they didn't
    tell us (no work hours answer)."""
    schedule = rules.get("schedule") or {}
    hours = schedule.get("work_hours")
    said = (rules.get("work_days_said") or {}).get(day.isoformat())
    if said is not None:
        return {"working": bool(said), "hours": hours if said else None, "why": "they said so"}
    if hours in (None,):
        return {"working": None, "hours": None, "why": "not told"}
    if hours == "none":
        return {"working": False, "hours": None, "why": "not working"}
    name = holiday(day)
    if name:
        return {"working": False, "hours": None, "why": name}
    days = schedule.get("workdays") or DAY_KEYS[:5]
    working = DAY_KEYS[day.weekday()] in days
    return {"working": working, "hours": hours if working else None, "why": "workday" if working else "day off"}
