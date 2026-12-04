"""Food check-ins (2026-12-04): only for people who logged food in the last 3 days, at most one a day, lowest in the
coach-first priority (core/nudges.py). Code picks the food and the numbers; the texts are code's.

- No lunch by 1:30pm (or 3.5 h after their last meal when that's later): "Haven't seen lunch
  yet. Log it, or grab something with about 25 g protein before your 5:00pm lift."
- Protein under half of today's target by 5pm: one food to fix it, from their own logged foods ("You're at 38 g of
  protein, under half of your 110 g. Your usual Greek yogurt would add about 20 g.").
"""
from collections import Counter
from datetime import date, datetime, time, timedelta

from core import db
from core.day import day_of
from core.labels import clock
from core.replies import Reply

LOGGED_WITHIN = timedelta(days=3)
LUNCH_BY, LUNCH_FROM, LUNCH_UNTIL = time(13, 30), time(11, 30), time(15, 30)
AFTER_LAST_MEAL = timedelta(hours=3, minutes=30)
PROTEIN_BY, PROTEIN_UNTIL = time(17, 0), time(20, 0)
LUNCH_PROTEIN_G = 25
MEAL_KCAL = 250
PROTEIN_FOOD_MIN_G = 15


def _meals(entries: list[dict]) -> list[dict]:
    return [e for e in entries if e.get("entry_type") == "meal" or (e.get("est_calories") or 0) >= MEAL_KCAL]


def due(user, now: datetime, use_fixtures: bool = False) -> tuple[str, Reply] | None:
    """(kind, the message) when one is due now, else None."""
    if not db.food_between(user.id, now - LOGGED_WITHIN, now):
        return None                                             # they don't log food: no check-ins
    day = day_of(user, now)
    if any(n["kind"] == "food_checkin" for n in db.nudges_on(user.id, day, ("sent",))):
        return None                                             # at most one a day
    start = datetime.combine(day, time(0), user.tz)
    today = db.food_between(user.id, start, now)
    return _lunch(user, day, today, now, use_fixtures) or _protein(user, day, today, now, use_fixtures)


def _lunch(user, day: date, today: list[dict], now: datetime, use_fixtures: bool) -> tuple[str, Reply] | None:
    from_ = datetime.combine(day, LUNCH_FROM, user.tz)
    meals = _meals(today)
    if any(datetime.fromisoformat(m["timestamp"]) >= from_ - timedelta(minutes=30) for m in meals):
        return None                                             # lunch is in
    last = max((datetime.fromisoformat(m["timestamp"]) for m in meals), default=None)
    due_at = max(datetime.combine(day, LUNCH_BY, user.tz), last + AFTER_LAST_MEAL if last else from_)   # a late
    #                                                                     breakfast moves it later, never earlier
    if not (due_at <= now < datetime.combine(day, LUNCH_UNTIL, user.tz)):
        return None
    session = _later_session(user, day, now)
    tail = f" before your {clock(session[0])} {session[1]}" if session else ""
    return "food_checkin", Reply(f"Haven't seen lunch yet. Log it, or grab something with about {LUNCH_PROTEIN_G} g "
                                 f"protein{tail}.")


def _later_session(user, day: date, now: datetime) -> tuple[datetime, str] | None:
    plan = (db.daily_checkin(user.id, day) or {}).get("plan_json")
    if not plan or not plan.get("start") or plan.get("status"):
        return None
    start = datetime.fromisoformat(plan["start"])
    if start <= now:
        return None
    words = plan["session"].removeprefix("a ").removeprefix("an ").split()
    kind = {"strength": "lift", "lift": "lift", "HIIT": "HIIT"}.get(words[-1], words[-1])
    return start, kind


def _protein(user, day: date, today: list[dict], now: datetime, use_fixtures: bool) -> tuple[str, Reply] | None:
    if not (datetime.combine(day, PROTEIN_BY, user.tz) <= now < datetime.combine(day, PROTEIN_UNTIL, user.tz)):
        return None
    target = protein_target(user, now, use_fixtures)
    so_far = round(sum(e.get("est_protein_g") or 0 for e in today))
    if not target or so_far >= target / 2:
        return None
    food = their_protein_food(user, now)
    fix = (f"Your usual {food['name']} would add about {food['protein_g']} g." if food else
           "Something with about 25 g, like Greek yogurt, tofu or eggs, would close a good part of the gap.")
    return "food_checkin", Reply(f"You're at {so_far} g of protein, under half of your {round(target)} g. {fix}")


def protein_target(user, now: datetime, use_fixtures: bool) -> float | None:
    """Today's protein target (g), or None when they have no food targets (no age, weight, height or sex)."""
    try:
        import today as today_
        targets = today_.snapshot(user, now, use_fixtures, allow_stale=True)["targets"]["targets"]
        return (targets or {}).get("protein_g")
    except Exception:
        return None


def their_protein_food(user, now: datetime) -> dict | None:
    """Their most-logged food with at least 15 g protein in the last 30 days: {"name", "protein_g"} (the protein as
    they usually log it), or None."""
    entries = [e for e in db.food_between(user.id, now - timedelta(days=30), now)
               if (e.get("est_protein_g") or 0) >= PROTEIN_FOOD_MIN_G]
    if not entries:
        return None
    from modules.nutrition.fueling_foods import clean
    names = Counter(clean(e["raw_text"]).lower() for e in entries)
    name = max(names, key=lambda n: (names[n], max(e["timestamp"] for e in entries if clean(e["raw_text"]).lower() == n)))
    grams = [e["est_protein_g"] for e in entries if clean(e["raw_text"]).lower() == name]
    return {"name": name, "protein_g": round(sorted(grams)[len(grams) // 2])}
