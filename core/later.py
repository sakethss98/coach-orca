"""Setup answers asked later (onboarding v4, Commit 2: plan first, setup after). Each one has a default (or nothing)
until code first needs it, then it is asked once, by code, and never again:

- bedtime: under the first day plan (no bedtime = no cutoff, no guess; core/bedtime.BEDTIME_ASK);
- work hours: under a day plan on a later day than the first (not told = no work block, never "not working");
- diet: at the first food moment: before the first meal ideas (the ideas follow the answer), under a workout plan's
  food line (which names no dish until they answer), or under their first food log (none told = none assumed:
  modules/nutrition/diet.py).

The first morning asks at most one of them: every day plan carries at most one. Their answer (a tap or typed words)
is read by code and saved through onboarding.save, so it sets what the onboarding answer sets. A reply code can't
read goes to the agent as usual, and the question isn't asked again.
"""
from datetime import date, datetime, timedelta

from core import db, users
from core.replies import Button, Reply

ASKED = "_later_asked"        # {key: the day it was asked}: once per person (a plan rebuilt that day still has it)
WAITING = "_later_waiting"    # {"key", "at", "then"}: the question their next message may answer
WAIT_HOURS = 24
ROW = "later"


def _answers(user) -> dict:
    return db.profile_answers(user.id)


def known(user, key: str) -> bool:
    """They told us already (in onboarding, in chat, or in their rules)."""
    rules = users.get(user.id).goals()
    a = _answers(user)
    if key == "bedtime":
        return bool((rules.get("schedule") or {}).get("bedtime"))
    if key == "work":
        return "work" in a or bool((rules.get("schedule") or {}).get("work_hours"))
    if key == "diet":
        from modules.nutrition import diet
        return diet.told(user) is not None
    return key in a


def _asked_on(user, key: str) -> date | None:
    found = (_answers(user).get(ASKED) or {}).get(key)
    return date.fromisoformat(found) if found else None


def _mark(user, key: str, day: date, now: datetime, then: dict | None = None) -> None:
    asked = dict(_answers(user).get(ASKED) or {})
    asked.setdefault(key, day.isoformat())
    db.set_profile(user.id, ASKED, asked, "code", now)
    db.set_profile(user.id, WAITING, {"key": key, "at": now.isoformat(), "then": then}, "code", now)


def _due(user, key: str, day: date) -> bool:
    """Not known, and not asked before (or asked today: the same day plan, rebuilt)."""
    if known(user, key):
        return False
    asked = _asked_on(user, key)
    return asked is None or asked == day


def _question(key: str) -> tuple[str, tuple[Button, ...]]:
    from core import onboarding
    if key == "bedtime":
        from core.bedtime import BEDTIME_ASK
        return BEDTIME_ASK, ()
    step = onboarding.step_of(key)
    return step["ask"], tuple(Button(label, label, ROW) for label in step.get("buttons") or {})


FIRST_PLAN = "_first_day_plan"     # the day their first day plan went out (work hours wait for a later day)


def for_day_plan(user, day: date, now: datetime) -> tuple[str, tuple[Button, ...]] | None:
    """The one later question under today's day plan: bedtime first; work hours on a later day than the first plan.
    None when there's nothing to ask."""
    a = _answers(user)
    first = a.get(FIRST_PLAN)
    if not first:
        db.set_profile(user.id, FIRST_PLAN, day.isoformat(), "code", now)
        first = day.isoformat()
    for key in ("bedtime", "work"):
        if key == "work" and day <= date.fromisoformat(first):
            continue
        if _due(user, key, day):
            _mark(user, key, day, now)
            return _question(key)
    return None


def food_moment(user, day: date, now: datetime, then: dict | None = None) -> Reply | None:
    """The diet question at the first food moment (`then`: the meal ideas, or the dish after their workout, to give
    once they've answered), once."""
    if known(user, "diet") or _asked_on(user, "diet") is not None:
        return None
    _mark(user, "diet", day, now, then)
    return Reply(*_question("diet"))


def _waiting(user, now: datetime) -> dict | None:
    w = _answers(user).get(WAITING)
    if not w or now - datetime.fromisoformat(w["at"]) > timedelta(hours=WAIT_HOURS):
        return None
    return w


def _read(key: str, text: str, today: date):
    """Their answer by code: a button's value or their words; None when it doesn't read as one."""
    from core import onboarding
    if key == "bedtime":
        from modules.training.window import read_bedtime
        found = read_bedtime(text) if len(text.split()) <= 6 and "?" not in text else None
        return f"{found:%H:%M}" if found else None
    value = onboarding.parse(onboarding.step_of(key), text, today)
    return None if value in (onboarding.NOT_ANSWER, onboarding.UNCLEAR) else value


def is_answer(user, text: str, now: datetime) -> bool:
    w = _waiting(user, now)
    return bool(w) and _read(w["key"], text, now.date()) is not None


def answer(user, text: str, now: datetime, use_fixtures: bool = False) -> Reply | None:
    """Save their answer to the waiting question and say so in one line (meal ideas follow a diet answer that was
    asked before them); None when it isn't one (the question is dropped: asked once)."""
    from core import onboarding
    w = _waiting(user, now)
    if not w:
        return None
    db.set_profile(user.id, WAITING, None, "code", now)
    value = _read(w["key"], text, now.date())
    if value is None:
        return None
    onboarding.save(user, w["key"], value, now)
    user = users.get(user.id)
    value = db.profile_answers(user.id).get(w["key"], value)        # as saved ("Mon–Fri 9–5" read into days, hours)
    if w["key"] == "bedtime":
        from datetime import time
        from core import bedtime
        from core.day import day_of
        return Reply(bedtime.confirmation(time.fromisoformat(value), day_of(user, now), user.tz))
    line = onboarding.got_it({w["key"]: value})
    then = w.get("then")
    if w["key"] == "diet" and then and "after_workout" in then:        # the dish the plan left out
        from core.day import day_of
        from modules.nutrition import diet, targets
        meal, day = then["after_workout"], day_of(user, now)
        dish = targets.fallback_meal(meal["remaining"], diet.told(user), day, (), meal["protein_g"])
        return Reply(line if dish == targets.no_dish(meal["protein_g"]) else f"{line}\n\nAfter your workout: {dish}.")
    if w["key"] == "diet" and then:
        from core.day import day_of
        from modules.nutrition import meals
        ideas = meals.suggest(user, day_of(user, now), now, use_fixtures, then.get("meal"), then.get("ingredients"),
                              then.get("constraints"), None)
        return Reply(f"{line}\n\n{ideas['text']}")
    return Reply(line)
