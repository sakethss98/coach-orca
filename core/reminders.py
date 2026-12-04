"""The reminder 15 minutes before today's session (2026-12-04), and moving or skipping it.

"Your 40-min easy run is at 6:00pm." [Ready] [Move it] [Skip today], at the session's current time (a move moves
it); none when it's already done or skipped, or when the day plan itself went out within 45 min of the start. [Move it] offers the next 2 times that fit their day and end by the
session's cutoff before bed; "move my run to 6pm" (typed) moves it straight there, or says it's past the cutoff and
offers the nearest time that fits. The confirmation rebuilds the food advice for the new time ("Moved to 6:00pm.
Have a light snack around 4:30pm, like a banana or toast."). [Skip today] marks it skipped (the program's missed-
session rules handle the rest). Code decides everything; the texts are code's.
"""
import re
from datetime import date, datetime, time, timedelta

from core import db
from core.day import day_of
from core.labels import clock
from core.replies import Button, Reply

BEFORE = timedelta(minutes=15)
SNACK_BEFORE = timedelta(minutes=90)
PLAN_COVERS = timedelta(minutes=45)      # a plan sent this close to the start is its reminder
READY, MOVE, SKIP = "ready for today's session", "move today's session", "skip today's session"
BUTTONS = (Button("Ready", READY), Button("Move it", MOVE), Button("Skip today", SKIP))
SNACK = "a banana or toast"
MOVE_TO = re.compile(r"\b(?:move|push|shift|change)\b[^?]*?\b(?:to|at|for)\s+(\d{1,2}(?::\d{2})?\s*(?:am|pm)?|noon)\b",
                     re.I)
DAY_WORDS = re.compile(r"\b(mon|tue|wed|thu|fri|sat|sun)\w*|\btomorrow\b|\bnext\b", re.I)


def _plan(user, day: date) -> dict | None:
    plan = (db.daily_checkin(user.id, day) or {}).get("plan_json")
    return plan if plan and plan.get("start") else None


def _what(plan: dict) -> str:
    return plan["session"].removeprefix("a ").removeprefix("an ")


def due(user, now: datetime, use_fixtures: bool = False) -> Reply | None:
    """The reminder when it's time (15 min before the session's current start), once per start; None if not due,
    done or skipped."""
    from core import daily
    day = day_of(user, now)
    plan = _plan(user, day)
    if not plan or plan.get("status"):
        return None
    start = datetime.fromisoformat(plan["start"])
    if not (start - BEFORE <= now < start) or sent_for(user, day, start):
        return None
    if any(n["kind"] == "day_plan" and datetime.fromisoformat(n["at"]) >= start - PLAN_COVERS
           for n in db.nudges_on(user.id, day, ("sent", "reply"))):
        return None                                      # the plan itself just named the time
    end = start + timedelta(minutes=plan["minutes"])
    if daily._done_today(user, day, plan) or daily._synced_match(user, day, start, end, use_fixtures):
        return None                                      # already done: no reminder
    return Reply(f"Your {_what(plan)} is at {clock(start)}.", BUTTONS)


def note_for(start: datetime) -> str:
    return f"for {start:%H:%M}"


def sent_for(user, day: date, start: datetime) -> bool:
    return any(n["kind"] == "reminder" and n["reason"].endswith(note_for(start))
               for n in db.nudges_on(user.id, day, ("sent",)))


# --- their answer: ready, move, skip -------------------------------------------------------------------------------

def is_answer(user, text: str, now: datetime) -> bool:
    """A press of the reminder's buttons, or "move my run to 6pm" for today's session (a time, no other day)."""
    if not _plan(user, day_of(user, now)):
        return False
    t = text.strip().lower()
    return t in (READY, MOVE, SKIP) or t.startswith("move it to ") or \
        bool(MOVE_TO.search(text) and not DAY_WORDS.search(text))


def answer(user, text: str, now: datetime, use_fixtures: bool = False) -> Reply:
    day = day_of(user, now)
    plan = _plan(user, day)
    t = text.strip().lower()
    if t == READY:
        return Reply(f"Have a great {_what(plan).split()[-1]}. Tell me when you're done.")
    if t == SKIP:
        db.set_daily_checkin(user.id, day, plan_json={**plan, "status": "skipped"})
        return Reply("Skipped for today. No problem: your plan adjusts around it.")
    if t == MOVE:
        return options(user, plan, day, now, use_fixtures)
    m = MOVE_TO.search(text) or re.search(r"move it to (.+)$", text, re.I)
    return move(user, plan, day, now, _time_of(m.group(1), day, user.tz, now), use_fixtures)


def _time_of(text: str, day: date, tz, now: datetime) -> datetime | None:
    """"6pm", "18:30", "noon" -> that time today; a bare "6" or "6:30" is the next one after now (am, else pm)."""
    if text.strip().lower() == "noon":
        return datetime.combine(day, time(12), tz)
    m = re.match(r"\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", text, re.I)
    if not m:
        return None
    h, mins, half = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()
    if h > 23 or mins > 59:
        return None
    if half:
        h = (h % 12) + (12 if half == "pm" else 0)
        return datetime.combine(day, time(h, mins), tz)
    options_ = [datetime.combine(day, time(x, mins), tz) for x in ((h, h + 12) if h < 12 else (h,)) if x < 24]
    return next((o for o in options_ if o > now), options_[-1])


def options(user, plan: dict, day: date, now: datetime, use_fixtures: bool) -> Reply:
    """[Move it]: the next 2 times that fit (their day, the cutoff before bed)."""
    from core import day_plan
    found = day_plan.free_starts(user, day, now, plan["minutes"], plan["type"], use_fixtures)
    if not found:
        return Reply(f"There's no later time today that fits your {_what(plan)} before your cutoff for bed. "
                     f"Skip today instead?", (Button("Skip today", SKIP),))
    return Reply("These fit your day:", tuple(Button(clock(t), f"move it to {clock(t)}") for t in found))


def move(user, plan: dict, day: date, now: datetime, to: datetime | None, use_fixtures: bool) -> Reply:
    """Move today's session to that time when it fits (the reminder moves with it); else why, and the nearest that
    fits."""
    from core import day_plan
    if to is None or to <= now:
        return options(user, plan, day, now, use_fixtures)
    why = day_plan.fits_at(user, day, to, plan["minutes"], plan["type"], use_fixtures)
    if why:
        found = day_plan.free_starts(user, day, now, plan["minutes"], plan["type"], use_fixtures, count=1,
                                     after=to - timedelta(hours=3))
        nearest = min(found, key=lambda t: abs(t - to)) if found else None
        said = (f"{clock(to)} is past your cutoff for a {_what(plan)} before bed "
                f"({clock(day_plan.cutoff(user, day, plan['type']) - timedelta(minutes=plan['minutes']))} is the "
                f"latest start)." if why == "past_cutoff" else f"You're busy at {clock(to)}.")
        if not nearest:
            return Reply(f"{said} Nothing later today fits, so skip today?", (Button("Skip today", SKIP),))
        return Reply(f"{said} The nearest time that fits is {clock(nearest)}.",
                     (Button(f"Move to {clock(nearest)}", f"move it to {clock(nearest)}"), Button("Keep it", READY)))
    db.set_daily_checkin(user.id, day, plan_json={**plan, "start": to.isoformat()})
    return Reply(f"Moved to {clock(to)}. {_food_line(user, to, now)}")


def _food_line(user, start: datetime, now: datetime) -> str:
    """What to eat before the new time: a light snack about 90 minutes before (from their own snacks when they log
    them), or "eat when you like" when that's already past."""
    snack_at = start - SNACK_BEFORE
    food = _their_snack(user, now) or SNACK
    if snack_at <= now:
        return f"If you're hungry, keep it light: {food}."
    return f"Have a light snack around {clock(snack_at)}, like {food}."


def _their_snack(user, now: datetime) -> str | None:
    """Their most-logged light snack of the last 30 days (fueling_foods' rules), or None."""
    try:
        from modules.nutrition import fueling, fueling_foods
        rules = fueling.rules()["foods"]
        entries = db.food_between(user.id, now - timedelta(days=rules["pick"]["look_back_days"]), now)
        diet = (user.goals().get("nutrition") or {}).get("diet") or "vegetarian"
        snack = fueling_foods.pick(entries, rules, diet if diet in rules else "vegetarian", False)["snack"]
        return fueling_foods.phrase(snack) if snack["usual"] else None
    except Exception:
        return None
