"""The time window for a workout offered now (Fix pass 1, BUG-10). Pure: code picks every time, never the model.

A session offered now must end by the earlier of today's plan window (the next event, or 21:00) and bedtime minus
a buffer (config/schedule.yaml: 45 min after an easy or moderate session, 2 h after a hard one). Bedtime: the one
they told us, else their usual one from the wearable's history, else 22:30. A session fits when the time left is at
least its minutes + 10 min warm-up + 15 min. When it doesn't, the offer is a 10-15 min walk or mobility now (only if
there's time) and tomorrow's best start inside their preferred training time (default 06:00-08:00).
"""
from datetime import date, datetime, time, timedelta
from functools import lru_cache

import yaml

from core.config import ROOT

HARD_TYPES = {"HIIT", "long_run"}
STEP_MIN = 15                  # tomorrow's start is on the quarter hour


@lru_cache(maxsize=1)
def settings() -> dict:
    return yaml.safe_load((ROOT / "config" / "schedule.yaml").read_text())


def is_hard(workout_type: str, intensity: int | None = None) -> bool:
    return workout_type in HARD_TYPES or (intensity or 0) >= 4


def bedtime_at(day: date, bedtime: time, tz) -> datetime:
    """Tonight's bedtime as a moment: a time before noon is after midnight (1:25am -> the next day)."""
    return datetime.combine(day + timedelta(days=1) if bedtime < time(12) else day, bedtime, tz)


def bedtime_of(stated: str | None, usual: datetime | None) -> tuple[time, str]:
    """(bedtime, where it came from): stated > usual from their wearable > the config default."""
    if stated:
        return time.fromisoformat(stated), "stated"
    if usual is not None:
        return usual.time().replace(second=0, microsecond=0), "usual"
    return time.fromisoformat(settings()["default_bedtime"]), "default"


def latest_end(day: date, bedtime: time, tz, hard: bool) -> datetime:
    """The latest a session can end tonight: bedtime minus the buffer."""
    buffer = settings()["buffer_min"]["hard" if hard else "easy"]
    return bedtime_at(day, bedtime, tz) - timedelta(minutes=buffer)


def fits(start: datetime, end: datetime, minutes: int) -> bool:
    s = settings()
    return end - start >= timedelta(minutes=minutes + s["warm_up_min"] + s["margin_min"])


def short_option(start: datetime, end: datetime) -> int | None:
    """Minutes of a short walk or mobility that fit now (with the warm-up and margin), or None."""
    for minutes in sorted(settings()["short_option_min"], reverse=True):
        if fits(start, end, minutes - settings()["warm_up_min"]):     # a walk needs no warm-up of its own
            return minutes
    return None


def tomorrow_best(day: date, busy: list[tuple[datetime, datetime]], minutes: int, tz) -> datetime | None:
    """The first start inside their preferred time tomorrow where the session fits between events, or None."""
    first, last = (time.fromisoformat(x) for x in settings()["preferred"])
    tomorrow = day + timedelta(days=1)
    start, stop = datetime.combine(tomorrow, first, tz), datetime.combine(tomorrow, last, tz)
    while start <= stop:                       # a start inside the range (the session may run past its end)
        end = start + timedelta(minutes=minutes)
        if all(end <= b_start or start >= b_end for b_start, b_end in busy):
            return start
        start += timedelta(minutes=STEP_MIN)
    return None


def evening(day: date, now: datetime, window_end: datetime, bedtime: time, tz) -> dict:
    """The ends a session offered now must meet: {"easy": datetime, "hard": datetime} (the earlier of the plan
    window's end and bedtime minus each buffer)."""
    return {"easy": min(window_end, latest_end(day, bedtime, tz, hard=False)),
            "hard": min(window_end, latest_end(day, bedtime, tz, hard=True))}
