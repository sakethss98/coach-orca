"""The Apple Watch adapter: Apple Health samples in, the neutral health rows out (health_days, device_workouts).

Today the iOS Shortcuts send the samples (core/apple.py takes the HTTP request); a native iOS app will later send the
same payloads here, so nothing after this module knows where they came from. config/apple.yaml holds the rules.

Every value arrives as a string ("45", "45 bpm", "Core", "1:00", "0.8 mi"): numbers, durations and dates are parsed
here. Samples are {start, end, value, source}, newest first, with no date filter: code picks the window.

  morning(user, payload, now)        -> {day: values} saved per day (a second payload that day: the one with more data)
  workout_ended(user, payload, now)  -> the workout (window from exercise minutes, intensity from heart rate,
                                        calories, distance), or None for a repeat of the same window
  AppleSource                        -> the saved rows, read like any other source
"""
import re
from datetime import date, datetime, time, timedelta
from functools import lru_cache

import yaml

from core import db, sources
from core.config import ROOT

SOURCE = "apple_watch"
KM_PER_MILE = 1.609344


@lru_cache(maxsize=1)
def settings() -> dict:
    return yaml.safe_load((ROOT / "config" / "apple.yaml").read_text())


# --- reading strings ----------------------------------------------------------------------------------------------

def when(value, tz) -> datetime | None:
    """ISO 8601 ("2026-12-03T06:31:12-06:00", "…Z"), or Shortcuts' "Dec 3, 2026 at 6:31 AM"; local if no offset."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace(" ", " ").replace("Z", "+00:00")
    for parse in (datetime.fromisoformat, lambda v: datetime.strptime(v, "%b %d, %Y at %I:%M %p"),
                  lambda v: datetime.strptime(v, "%b %d, %Y at %I:%M:%S %p")):
        try:
            found = parse(text)
            return found.astimezone(tz) if found.tzinfo else found.replace(tzinfo=tz)
        except ValueError:
            continue
    return None


def number(value) -> float | None:
    """"45", "45 bpm", "1,234 count", "62.5 ms" -> the number; None if there is none."""
    m = re.search(r"-?\d[\d,]*(?:\.\d+)?", str(value or ""))
    return float(m.group(0).replace(",", "")) if m else None


def km(value) -> float | None:
    """A distance in km: "0.8 km", "800 m", "0.5 mi", "0.5" (km when no unit)."""
    n = number(value)
    if n is None:
        return None
    unit = str(value).lower()
    if re.search(r"\bmi(les?)?\b", unit):
        return n * KM_PER_MILE
    if re.search(r"\d\s*m\b|\bmeters?\b", unit):
        return n / 1000
    return n


def minutes(value) -> float | None:
    """A duration in minutes: "1:00" (m:ss), "1:02:30" (h:mm:ss), "45", "45 min", "1.5 hr"."""
    text = str(value or "").strip()
    parts = text.split(":")
    if len(parts) in (2, 3) and all(p.strip().isdigit() for p in parts):
        nums = [int(p) for p in parts]
        return nums[0] * 60 + nums[1] + nums[2] / 60 if len(parts) == 3 else nums[0] + nums[1] / 60
    n = number(text)
    if n is None:
        return None
    return n * 60 if re.search(r"\b(h|hr|hrs|hours?)\b", text, re.I) else n


def _samples(raw, tz, needs_end: bool = False) -> list[dict]:
    """The samples that read: [{"start", "end", "value", "source"}] (strings kept for value and source)."""
    out = []
    for s in raw or []:
        if not isinstance(s, dict):
            continue
        start, end = when(s.get("start"), tz), when(s.get("end"), tz)
        if start is None or (needs_end and (end is None or end <= start)):
            continue
        out.append({"start": start, "end": end or start, "value": s.get("value"), "source": str(s.get("source") or "")})
    return out


def _not_copies(samples: list[dict], user, metric: str, use_fixtures: bool) -> list[dict]:
    """Samples without the copies other apps wrote of devices we read directly (Oura's app writes to Apple Health)."""
    direct = sources.read_directly(user, metric, use_fixtures)
    return [s for s in samples if not any(n in s["source"].lower() for n in direct)]


# --- the morning payload -------------------------------------------------------------------------------------------

def sleep_day(end: datetime) -> date:
    """The day a sleep belongs to: the day it ends in, counted from 6pm the evening before."""
    return end.date() + timedelta(days=1) if end.time() >= time.fromisoformat(settings()["sleep_day_starts"]) \
        else end.date()


def _sleep(samples: list[dict]) -> dict[date, dict]:
    """{day: {"sleep_hours", "bedtime", "wake", "sleep_from"}} from asleep stages only, one source per night (by
    config/sources.yaml's sleep priority: a Whoop copy beats the watch's own), overlaps merged."""
    asleep = {v.lower() for v in settings()["asleep_values"]}
    priority = sources.settings()["priority"]["sleep"]
    by_night: dict[date, dict[str, list]] = {}
    for s in samples:
        if str(s["value"] or "").strip().lower() in asleep:
            who = sources.label_of(s["source"]) or SOURCE
            by_night.setdefault(sleep_day(s["end"]), {}).setdefault(who, []).append((s["start"], s["end"]))
    out = {}
    for night, groups in by_night.items():
        who = min(groups, key=lambda k: priority.index(k) if k in priority else len(priority))
        merged = []
        for a, b in sorted(groups[who]):
            if merged and a <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], b))
            else:
                merged.append((a, b))
        out[night] = {"sleep_hours": round(sum((b - a).total_seconds() for a, b in merged) / 3600, 2),
                      "bedtime": merged[0][0].isoformat(), "wake": merged[-1][1].isoformat(), "sleep_from": who}
    return out


def _overnight(samples: list[dict], night: dict | None, day: date, tz) -> list[float]:
    """Values from last night: inside the sleep (an hour either side), else 6pm the evening before to noon."""
    if night:
        a = datetime.fromisoformat(night["bedtime"]) - timedelta(hours=1)
        b = datetime.fromisoformat(night["wake"]) + timedelta(hours=1)
    else:
        a = datetime.combine(day - timedelta(days=1), time(18), tz)
        b = datetime.combine(day, time(12), tz)
    return [n for s in samples if a <= s["start"] <= b and (n := number(s["value"])) is not None]


def _steps(samples: list[dict], has_watch: bool) -> dict[date, int]:
    """Steps per day from one device only, never summed across devices: the watch's when they have one, else the
    device that counted the most that day."""
    by_day: dict[date, dict[str, float]] = {}
    for s in samples:
        n = number(s["value"])
        if n is not None:
            device = by_day.setdefault(s["start"].date(), {})
            device[s["source"]] = device.get(s["source"], 0) + n
    out = {}
    for d, devices in by_day.items():
        watch = [k for k in devices if "watch" in k.lower()]
        pick = watch[0] if has_watch and watch else max(devices, key=devices.get)
        out[d] = round(devices[pick])
    return out


def morning(user, payload: dict, now: datetime, use_fixtures: bool = False) -> dict:
    """Read a morning payload and save each day it covers (a day already saved with more data stays).
    {"days": {day: values}, "last_night": bool (sleep for last night was there), "points": n}."""
    tz = user.tz
    sleep = _sleep(_not_copies(_samples(payload.get("sleep"), tz, True), user, "sleep", use_fixtures))
    hrv = _not_copies(_samples(payload.get("hrv"), tz), user, "hrv", use_fixtures)
    rhr = _not_copies(_samples(payload.get("resting_hr"), tz), user, "resting_hr", use_fixtures)
    steps = _steps(_not_copies(_samples(payload.get("steps"), tz), user, "activity", use_fixtures),
                   SOURCE in sources.devices(user))
    today = sleep_day(now)
    days = {d: dict(v) for d, v in sleep.items()}
    for d in {today, *days}:
        night = days.get(d)
        h, r = _overnight(hrv, night, d, tz), _overnight(rhr, night, d, tz)
        if h:
            days.setdefault(d, {})["hrv_ms"] = round(sum(h) / len(h), 1)
        if r:
            days.setdefault(d, {})["resting_hr"] = min(r)              # the overnight low
    for d, n in steps.items():
        days.setdefault(d, {})["steps"] = n
    points = len(payload.get("sleep") or []) + len(hrv) + len(rhr) + len(payload.get("steps") or [])
    for d, values in days.items():
        db.set_health_day(user.id, d, SOURCE, values, points, now)
    if today not in days:                     # a payload came for today, even with nothing readable in it
        db.set_health_day(user.id, today, SOURCE, {}, 0, now)
    return {"days": {d.isoformat(): v for d, v in days.items()}, "last_night": bool(sleep.get(today)),
            "points": points}


# --- the workout-ended payload ---------------------------------------------------------------------------------------

def _window(samples: list[dict], sent_at: datetime) -> tuple[datetime, datetime] | None:
    """The last continuous run of exercise minutes ending near sent_at: (start, end), or None."""
    s = settings()["workout"]
    near = sent_at + timedelta(minutes=s["near_sent_at_min"])
    spans = sorted((x["start"], x["end"]) for x in samples if x["start"] <= near)
    if not spans:
        return None
    end_start, end = spans[-1]
    if sent_at - end > timedelta(minutes=s["ended_within_min"]):
        return None
    start = end_start
    for a, b in reversed(spans[:-1]):
        if start - b > timedelta(minutes=s["gap_min"]):
            break
        start = min(start, a)
    return start, end


def _intensity(avg_hr: float | None) -> str | None:
    t = settings()["workout"]["heart_rate"]
    if avg_hr is None:
        return None
    return "hard" if avg_hr >= t["hard_bpm"] else "moderate" if avg_hr >= t["moderate_bpm"] else "light"


def workout_ended(user, payload: dict, now: datetime) -> dict | None:
    """The workout in a workout_ended payload, saved; None for a repeat of a window already saved. The type is
    theirs (the shortcut that fired): never guessed or asked. No exercise minutes: sent_at is the end and the
    duration wasn't recorded."""
    tz = user.tz
    sent_at = when(payload.get("sent_at"), tz) or now
    kind = settings()["workout"]["types"].get(str(payload.get("workout_type") or "other").strip().lower(), "other")
    span = _window(_samples(payload.get("exercise_minutes"), tz, True), sent_at)
    start, end = span if span else (sent_at, sent_at)
    recorded = span is not None
    mins = round((end - start).total_seconds() / 60) if recorded else None
    for w in db.device_workouts_between(user.id, start - timedelta(seconds=1), end + timedelta(seconds=1)):
        if w["source"] == SOURCE and w["start"] == start.isoformat() and w["end"] == end.isoformat():
            return None                                           # the same window again
    inside = (lambda x: start <= x["start"] <= end) if recorded else (lambda x: x["start"] <= sent_at)
    hr = [n for x in _samples(payload.get("heart_rate"), tz) if inside(x) and (n := number(x["value"])) is not None]
    kcal = [n for x in _samples(payload.get("active_energy"), tz) if inside(x) and (n := number(x["value"])) is not None]
    dist = [k for x in _samples(payload.get("distance"), tz) if inside(x) and (k := km(x["value"])) is not None]
    if kind == "easy_run" and mins and mins >= settings()["workout"]["long_run_min"]:
        kind = "long_run"
    avg = round(sum(hr) / len(hr), 1) if hr else None
    w = {"workout_type": kind, "start": start, "end": end, "minutes": mins, "avg_hr": avg,
         "max_hr": max(hr) if hr else None, "intensity": _intensity(avg), "kcal": round(sum(kcal)) if kcal else None,
         "distance_km": round(sum(dist), 2) if dist else None, "recorded": recorded}
    return {**db.add_device_workout(user.id, SOURCE, w, now), "recorded": recorded}


# --- read back like any other source --------------------------------------------------------------------------------

class AppleSource:
    """The saved rows, read like other sources (sleep, HRV, resting HR, steps per day; workouts)."""

    def day(self, user, day: date) -> dict | None:
        return db.health_day(user.id, day, SOURCE)

    def workouts(self, user, start: datetime, end: datetime) -> list[dict]:
        return db.device_workouts_between(user.id, start, end)
