"""The message after a workout (Fix pass 1): praise matched to the day, then what to eat and drink in the next hour
from what's left today. Built in code; source-agnostic (no device named). Sent right after a workout arrives from
Apple Shortcuts or is logged in chat; a workout that arrives hours late still gets it, worded for then, not "just now".
"""
from datetime import datetime, timedelta

from core import db
from core.day import day_of
from core.labels import clock, workout_phrase
from core.replies import Reply
from modules.training import window

LATE = timedelta(hours=2)
AFTER = "In the next hour: {protein} and water{carbs}."


def praise(planned: dict | None, done_type: str, minutes: int, late: bool, end: datetime) -> str:
    did = workout_phrase(done_type, minutes)
    when = f" ({clock(end)})" if late else ""
    if not planned:
        return f"Your {did.removeprefix('a ').removeprefix('an ')}{when} is in. Nice."
    planned_cls = window.intensity_class(planned["type"])
    done_cls = window.intensity_class(done_type)
    if planned_cls == "hard" and done_cls == "hard":
        return f"Strong work: you got the hard one in{when}."
    if planned_cls != "hard" and done_cls != "hard":
        return f"Nice, you kept the easy day easy{when}."
    if done_cls == "hard":
        return f"That {did.removeprefix('a ').removeprefix('an ')}{when} was harder than planned, so keep the rest of today light."
    return f"An easier {did.removeprefix('a ').removeprefix('an ')}{when} than planned is still a good day's work."


def food_line(user, now: datetime, use_fixtures: bool, hard: bool) -> str:
    """What to eat and drink in the next hour, from what's left today (the fueling rule's 20–25 g protein; carbs for
    a hard session)."""
    try:
        import today as today_
        snap = today_.snapshot(user, now, use_fixtures, allow_stale=True)
        left = snap.get("remaining") or {}
    except Exception:
        left = {}
    protein = "20–25 g protein"
    if left.get("protein_g") is not None:
        protein += f" (you have about {left['protein_g']} g left today)"
    carbs = ", plus some carbs" if hard else ""
    return AFTER.format(protein=protein, carbs=carbs)


def build(user, workout: dict, now: datetime, use_fixtures: bool = False) -> Reply:
    day = day_of(user, now)
    planned = (db.daily_checkin(user.id, day) or {}).get("plan_json")
    end = workout["end"] if isinstance(workout["end"], datetime) else datetime.fromisoformat(workout["end"])
    late = now - end > LATE
    hard = window.intensity_class(workout["workout_type"]) == "hard"
    if planned and planned.get("status") is None:
        db.set_daily_checkin(user.id, day, plan_json={**planned, "status": "done"})
    return Reply(f"{praise(planned, workout['workout_type'], workout['minutes'], late, end)}\n"
                 f"{food_line(user, now, use_fixtures, hard)}")
