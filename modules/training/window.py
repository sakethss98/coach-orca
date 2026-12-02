"""The last-workout cutoff before bed (Fix pass 1, BUG-10; decided 2026-12-02). Pure: code picks every time, never
the model.

Bedtime comes only from what they told us (`schedule.bedtime` in their rules: onboarding, or their answer the first
time a timing decision needs it, read by `read_bedtime`). There is no default, no guess from the wearable and no
fixed end of the day: without a bedtime the coach asks for it before timing a session.

A session offered now must end by bedtime minus a cutoff that depends on how hard it is (config/schedule.yaml, with
sources): hard 4 h, moderate 2 h, light 1 h. When it doesn't fit, they get one line of why and a lighter option now
(an easy run or steady strength, else a walk) if one fits, and tomorrow's best start inside their preferred time.
Times are minutes since midnight on the plan's day; every limit is capped at 23:59 (a session never runs past it).
"""
import re
from datetime import date, datetime, time, timedelta
from functools import lru_cache

import yaml

from core.config import ROOT

CLASSES = ("hard", "moderate", "light")          # hardest first
HARD_TYPES = {"HIIT", "long_run"}
LIGHT_TYPES = {"walk", "mobility", "yoga", "rest"}
STEP_MIN = 15                  # tomorrow's start is on the quarter hour
LAST_MINUTE = 23 * 60 + 59


@lru_cache(maxsize=1)
def settings() -> dict:
    return yaml.safe_load((ROOT / "config" / "schedule.yaml").read_text())


def intensity_class(workout_type: str, intensity: int | None = None) -> str:
    """hard (HIIT, long run, effort 4-5), light (walk, mobility, yoga) or moderate (everything else)."""
    if workout_type in HARD_TYPES or (intensity or 0) >= 4:
        return "hard"
    if workout_type in LIGHT_TYPES:
        return "light"
    return "moderate"


def is_hard(workout_type: str, intensity: int | None = None) -> bool:
    return intensity_class(workout_type, intensity) == "hard"


def why(cls: str) -> str:
    return settings()["why"][cls]


# --- bedtime ---------------------------------------------------------------------------------------------------------

_TIME = re.compile(r"\b(midnight)\b|\b(\d{1,2})(?:[:.](\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?(?![\d:])", re.I)
_FILLER = re.compile(r"\b(i|usually|normally|around|about|at|by|ish|go|goes|to|bed|sleep|lights|out|typically|"
                     r"most|nights|night|sleeping|asleep|fall|get|in|the|it's|its|is|my|bedtime|maybe|probably|"
                     r"roughly|or|so|like|tonight)\b|[~,.!-]", re.I)


def read_bedtime(text: str, whole: bool = False) -> time | None:
    """The bedtime in their words: "11pm", "10:30", "around 11", "midnight", "1am", "22:30". A bare number is read
    inside 8pm-3am: 8-11 is the evening, 12 is midnight, 1-3 is after midnight; 4-7 is unclear (None: asked again). `whole`: the message must be only
    the time (with words like "usually around"), so a longer message is never read as a bedtime."""
    found = list(_TIME.finditer(text or ""))
    if len(found) != 1:
        return None
    m = found[0]
    if whole and _FILLER.sub(" ", (text[:m.start()] + text[m.end():])).strip():
        return None
    if m.group(1):
        return time(0, 0)
    hour, minute, half = int(m.group(2)), int(m.group(3) or 0), (m.group(4) or "").lower().replace(".", "")
    if hour > 23 or minute > 59:
        return None
    if half:
        if hour == 0 or hour > 12:
            return None
        hour = hour % 12 + (12 if half == "pm" else 0)
    elif hour <= 12:
        if hour == 12:
            hour = 0
        elif 8 <= hour <= 11:
            hour += 12
        elif not 0 <= hour <= 3:
            return None
    return time(hour, minute)


def bedtime_at(day: date, bedtime: time, tz) -> datetime:
    """Tonight's bedtime as a moment: a time before noon is after midnight (1:25am -> the next day)."""
    return datetime.combine(day + timedelta(days=1) if bedtime < time(12) else day, bedtime, tz)


def limits(day: date, bedtime: time, tz) -> dict[str, datetime]:
    """The latest a session of each class may end tonight: bedtime minus its cutoff, capped at 23:59."""
    cap = datetime.combine(day, time(23, 59), tz)
    return {c: min(bedtime_at(day, bedtime, tz) - timedelta(hours=settings()["cutoff_before_bed_h"][c]), cap)
            for c in CLASSES}


def day_end(day: date, bedtime: time | None, tz) -> datetime:
    """When today's time for any workout ends: the light cutoff before bed, else 23:59 (no bedtime yet)."""
    if bedtime is None:
        return datetime.combine(day, time(23, 59), tz)
    return limits(day, bedtime, tz)["light"]


# --- fitting a session before bed ------------------------------------------------------------------------------------

def blocked(blocks: list[dict], start: int, cutoffs: dict[str, int]) -> int | None:
    """The index of the first block (run back to back from `start`) that ends after its class's cutoff, or None."""
    t = start
    for i, b in enumerate(blocks):
        t += b["duration_min"]
        if t > cutoffs[intensity_class(b["workout_type"], b.get("intensity"))]:
            return i
    return None


def lighter(block: dict, start: int, end: int, cutoffs: dict[str, int]) -> dict | None:
    """A lighter session that fits now (before `end`, the plan window's end, and its own cutoff), or None.
    Moderate first (steady strength for a lift, else an easy run), then a walk (mobility stays mobility)."""
    s = settings()["lighter"]
    cls = intensity_class(block["workout_type"], block.get("intensity"))
    start_ = start
    for option in CLASSES[CLASSES.index(cls) + 1:]:
        room = (min(cutoffs[option], end) - start_) // 5 * 5        # whole 5 minutes
        if option == "moderate":
            minutes = min(block["duration_min"], room)
            kind = "strength" if block["workout_type"] == "strength" else "easy_run"
            if minutes >= s["moderate_min"]:
                return {"workout_type": kind, "intensity": 3, "duration_min": minutes}
        else:
            minutes = min(block["duration_min"], s["light_max"], room)
            kind = "mobility" if block["workout_type"] in ("mobility", "yoga") else "walk"
            if minutes >= s["light_min"]:
                return {"workout_type": kind, "intensity": 2, "duration_min": minutes}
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


def to_min(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def cutoffs_of(evening: dict) -> dict[str, int]:
    return {c: to_min(evening["limits"][c]) for c in CLASSES}
