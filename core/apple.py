"""Apple Watch through iOS Shortcuts (minimal M5 D2): POST /ingest/apple with their own token, raw samples in, all
math here (config/apple.yaml).

  morning: {"kind": "morning", "sent_at", "sleep": [{start, end, value}], "hrv": [{start, value}],
            "resting_hr": [{start, value}], "steps": [{start, end, value}]}
  workout: {"kind": "workout", "sent_at", "workout": {type, start, end, duration_min, active_kcal, distance_km}}

Any field may be missing or empty (a locked phone, no watch): what's there is used, the rest left out; a payload never
fails as a whole. Sleep = asleep samples only, overlaps merged, a sleep day running 6pm to 6pm. Steps from the iPhone
and the Watch overlap: overlapping samples count once (the larger). The same kind and data twice (sent_at aside) is
ignored. Tokens: one per person, shown with /token; [New token] replaces it (the old one stops working).
"""
import hashlib
import json
import secrets
from datetime import date, datetime, time, timedelta
from functools import lru_cache

import yaml

from core import crypto, db
from core.config import ROOT

KINDS = ("morning", "workout")


@lru_cache(maxsize=1)
def settings() -> dict:
    return yaml.safe_load((ROOT / "config" / "apple.yaml").read_text())


# --- tokens ---------------------------------------------------------------------------------------------------------

def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token(user, now: datetime) -> str:
    token = secrets.token_urlsafe(24)
    db.set_ingest_token(user.id, _hash(token), crypto.encrypt(token), now)
    return token


def token_for(user, now: datetime) -> str:
    found = db.ingest_token(user.id)
    return crypto.decrypt(found["token_enc"]) if found else new_token(user, now)


def user_for(authorization: str | None) -> int | None:
    """The person a "Bearer <token>" header belongs to, or None."""
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    return db.ingest_token_user(_hash(authorization.split(None, 1)[1].strip()))


# --- reading samples --------------------------------------------------------------------------------------------------

def _dt(value, tz) -> datetime | None:
    """ISO 8601 (what the shortcut is set to send), or Shortcuts' "Dec 2, 2026 at 6:31 AM"; local time if no offset."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace(" ", " ")
    for parse in (datetime.fromisoformat, lambda v: datetime.strptime(v, "%b %d, %Y at %I:%M %p"),
                  lambda v: datetime.strptime(v, "%b %d, %Y at %I:%M:%S %p")):
        try:
            found = parse(text)
            return found.astimezone(tz) if found.tzinfo else found.replace(tzinfo=tz)
        except ValueError:
            continue
    return None


def _number(value) -> float | None:
    try:
        return float(str(value).split()[0].replace(",", ""))
    except (ValueError, IndexError):
        return None


def sleep_day(end: datetime) -> date:
    """The day a sleep belongs to: the day it ends in, counted from 6pm the evening before."""
    starts = time.fromisoformat(settings()["sleep_day_starts"])
    return end.date() + timedelta(days=1) if end.time() >= starts else end.date()


def sleep(samples: list, tz) -> dict[date, dict]:
    """{day: {"sleep_hours", "bedtime", "wake"}} from asleep samples (in bed and awake left out), overlaps merged."""
    asleep = {v.lower() for v in settings()["asleep_values"]}
    spans = []
    for s in samples or []:
        if not isinstance(s, dict) or str(s.get("value", "")).strip().lower() not in asleep:
            continue
        a, b = _dt(s.get("start"), tz), _dt(s.get("end"), tz)
        if a and b and b > a:
            spans.append((a, b))
    by_day: dict[date, list] = {}
    for a, b in sorted(spans):
        merged = by_day.setdefault(sleep_day(b), [])
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return {d: {"sleep_hours": round(sum((b - a).total_seconds() for a, b in m) / 3600, 2),
                "bedtime": m[0][0].isoformat(), "wake": m[-1][1].isoformat()} for d, m in by_day.items()}


def steps(samples: list, tz) -> dict[date, int]:
    """Steps per day; samples that overlap (the iPhone and the Watch counting the same walk) count once, the larger."""
    kept = []
    for s in sorted((s for s in samples or [] if isinstance(s, dict)), key=lambda s: str(s.get("start"))):
        a, b, n = _dt(s.get("start"), tz), _dt(s.get("end"), tz), _number(s.get("value"))
        if not (a and b and n is not None):
            continue
        if kept and a < kept[-1][1]:
            if n > kept[-1][2]:
                kept[-1] = (a, b, n)
            continue
        kept.append((a, b, n))
    out: dict[date, int] = {}
    for a, _, n in kept:
        out[a.date()] = out.get(a.date(), 0) + round(n)
    return out


def _points(samples: list, tz) -> list[tuple[datetime, float]]:
    out = []
    for s in samples or []:
        when, n = _dt((s or {}).get("start"), tz), _number((s or {}).get("value"))
        if when and n is not None:
            out.append((when, n))
    return sorted(out)


def morning(payload: dict, tz, now: datetime) -> dict[date, dict]:
    """{day: values} from a morning payload: sleep, HRV (the average while asleep, else all of that day's), resting
    heart rate (the latest), steps."""
    days = {d: dict(v) for d, v in sleep(payload.get("sleep"), tz).items()}
    hrv, rhr = _points(payload.get("hrv"), tz), _points(payload.get("resting_hr"), tz)
    for d, v in days.items():
        night = [n for t, n in hrv if datetime.fromisoformat(v["bedtime"]) <= t <= datetime.fromisoformat(v["wake"])]
        if night:
            v["hrv_ms"] = round(sum(night) / len(night), 1)
    for t, n in rhr:
        days.setdefault(t.date(), {})["resting_hr"] = n           # the latest one of the day wins (sorted)
    for d, n in steps(payload.get("steps"), tz).items():
        days.setdefault(d, {})["steps"] = n
    return days


def workout(payload: dict, tz) -> dict | None:
    """{"workout_type", "start", "end", "minutes", "active_kcal", "distance_km", "apple_type"}, or None."""
    w = payload.get("workout") or {}
    start, end = _dt(w.get("start"), tz), _dt(w.get("end"), tz)
    minutes = _number(w.get("duration_min"))
    if start and not end and minutes:
        end = start + timedelta(minutes=minutes)
    if not (start and end and end > start):
        return None
    minutes = round(minutes) if minutes else round((end - start).total_seconds() / 60)
    apple_type = str(w.get("type") or "").strip().lower()
    kind = settings()["workout_types"].get(apple_type, "other")
    if kind == "easy_run" and minutes >= settings()["long_run_min"]:
        kind = "long_run"
    return {"workout_type": kind, "start": start, "end": end, "minutes": minutes, "apple_type": apple_type or None,
            "active_kcal": _number(w.get("active_kcal")), "distance_km": _number(w.get("distance_km"))}


# --- one payload ------------------------------------------------------------------------------------------------------

def _payload_hash(payload: dict) -> str:
    data = {k: v for k, v in payload.items() if k != "sent_at"}
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


def ingest(user, payload, now: datetime) -> dict:
    """Save what a payload holds. {"status": saved | duplicate | refused, "kind", "detail", "days" (morning),
    "workout" (workout), "no_sleep" (a morning payload without sleep)}. Logged either way."""
    if not isinstance(payload, dict) or payload.get("kind") not in KINDS:
        db.log_ingest(user.id, None, None, "refused", "not a morning or workout payload", now)
        return {"status": "refused", "detail": "not a morning or workout payload"}
    kind, digest = payload["kind"], _payload_hash(payload)
    if db.ingest_seen(user.id, kind, digest):
        db.log_ingest(user.id, kind, digest, "duplicate", "the same data again", now)
        return {"status": "duplicate", "kind": kind, "detail": "the same data again"}
    result = {"status": "saved", "kind": kind}
    if kind == "morning":
        days = morning(payload, user.tz, now)
        db.set_apple_day(user.id, sleep_day(now), {}, now)     # a morning payload came, even with nothing readable
        for d, values in days.items():
            db.set_apple_day(user.id, d, values, now)
        today = sleep_day(now)
        result["days"] = {d.isoformat(): v for d, v in days.items()}
        result["no_sleep"] = not (days.get(today) or {}).get("sleep_hours")
        result["detail"] = f"{len(days)} day(s)" + (", no sleep for today" if result["no_sleep"] else "")
    else:
        w = workout(payload, user.tz)
        if w is None:
            result["detail"] = "no usable workout (start and end needed)"
        else:
            from connectors.manual import ManualSource
            row = ManualSource().add_workout(user, w["workout_type"], w["start"], w["end"], w["minutes"], None)
            result["workout"] = {**w, "id": row["id"]}
            result["detail"] = f"{w['workout_type']} {w['minutes']} min"
    db.log_ingest(user.id, kind, digest, "saved", result["detail"], now)
    return result


def rate_limited(user, now: datetime) -> bool:
    return db.ingests_since(user.id, now - timedelta(hours=1)) >= settings()["rate_limit_per_hour"]
