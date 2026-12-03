"""Changing planned program sessions by hand: add, edit (move, resize) and remove (M5 tool rules: write tools come
in add / edit / remove sets). Pure functions over the plan's days; the tools (modules/goals/tools.py) run them
through the confirm step (core/changes.py) and the same safety checks as every plan (programs/validate.py), so a
change that breaks a check is never saved.
"""
import copy
from datetime import date

from programs.schema import Template


def session_key(t: Template, said: str) -> tuple[str, str] | None:
    """("run", "easy") for "run.easy", "easy", or a label like "easy run"; None if it names no session type."""
    said = said.strip().lower()
    if "." in said:
        discipline, kind = said.split(".", 1)
        if discipline in t.disciplines and kind in t.disciplines[discipline].session_types:
            return discipline, kind
    for discipline, d in t.disciplines.items():
        for kind, st in d.session_types.items():
            if said in (kind, st.label.lower()) and not st.event:
                return discipline, kind
    return None


DISCIPLINE_WORDS = {"run": ("run", "runs", "jog"), "strength": ("strength", "lift", "lifting", "weights", "gym"),
                    "cross": ("cross", "cross-training", "cross training")}


def session_filter(t: Template, said: str | None) -> tuple[str | None, str | None] | None:
    """(discipline, type) a session they named matches: a type ("long run" -> run, long), or only a discipline
    ("my run" -> run, None: that day's session of it). (None, None) for nothing named; None when it names nothing
    in this template."""
    if not said:
        return None, None
    key = session_key(t, said)
    if key:
        return key
    word = said.strip().lower()
    for discipline in t.disciplines:
        if word == discipline or word in DISCIPLINE_WORDS.get(discipline, ()):
            return discipline, None
    return None


def matches(session: dict, wanted: tuple[str | None, str | None]) -> bool:
    discipline, kind = wanted
    return (discipline is None or session["discipline"] == discipline) and (kind is None or session["type"] == kind)


def _day(days: list[dict], day: date) -> dict | None:
    return next((d for d in days if d["date"] == day), None)


def _index(d: dict, key: tuple[str, str] | None) -> int | None:
    """The planned session of this type that day (the first one when key is None)."""
    planned = [i for i, x in enumerate(d["sessions"]) if x.get("status", "planned") == "planned"]
    if key is None:
        return planned[0] if planned else None
    return next((i for i in planned if (d["sessions"][i]["discipline"], d["sessions"][i]["type"]) == key), None)


def add(days: list[dict], day: date, key: tuple[str, str], amount: float | None,
        extra: bool = False) -> list[dict] | str:
    """A new planned session on `day` (a day inside the plan), or why not. `extra`: a session past their usual
    days a week, for that week only (programs/validate.py doesn't count it against their days a week)."""
    days = copy.deepcopy(days)
    d = _day(days, day)
    if d is None:
        return "that day isn't in your plan"
    session = {"discipline": key[0], "type": key[1], "amount": amount, "status": "planned", "added": True}
    if extra:
        session["extra"] = True
    d["sessions"].append(session)
    return days


# --- an extra session: kept easy -------------------------------------------------------------------------

EASY_MAX_INTENSITY = 3      # "I'll keep it easy": the template's easy sessions (easy run 3, short run 2, cross 2)


def _is_easy(st) -> bool:
    return not (st.hard or st.long or st.event or st.pace == "race") and st.intensity <= EASY_MAX_INTENSITY


def easy_key(t: Template, key: tuple[str, str]) -> tuple[str, str]:
    """The session they asked for if it is easy, else the easiest session of the same discipline."""
    discipline, kind = key
    if _is_easy(t.session_type(discipline, kind)):
        return key
    easy = [(st.intensity, k) for k, st in t.disciplines[discipline].session_types.items() if _is_easy(st)]
    return (discipline, min(easy)[1]) if easy else recovery_key(t) or key


def main_key(t: Template) -> tuple[str, str]:
    """The template's main session (its first discipline's first type): what "another workout" means."""
    discipline = next(iter(t.disciplines))
    return discipline, next(iter(t.disciplines[discipline].session_types))


def recovery_key(t: Template) -> tuple[str, str] | None:
    """The template's easy recovery session (cross-training), timed in minutes: what a low-readiness day or a full
    week still allows."""
    for discipline, d in t.disciplines.items():
        for kind, st in d.session_types.items():
            if st.recovery and st.intensity <= 2 and d.measure == "min":
                return discipline, kind
    return None


def default_amount(t: Template, days: list[dict], day: date, key: tuple[str, str]) -> float | None:
    """An amount when they gave none: the smallest of that session type in that plan week, else in the plan, else
    the type's own length."""
    week = next((d["week"] for d in days if d["date"] == day), None)
    for scope in ([d for d in days if d["week"] == week], days):
        amounts = [x["amount"] for d in scope for x in d["sessions"]
                   if (x["discipline"], x["type"]) == key and x.get("amount")]
        if amounts:
            return min(amounts)
    st = t.session_type(*key)
    return st.default_min or (30 if t.disciplines[key[0]].measure == "min" else None)


def training_days(days: list[dict], week: int) -> int:
    return sum(1 for d in days if d["week"] == week
               and any(x.get("status", "planned") not in ("skipped", "rescheduled", "removed") for x in d["sessions"]))


def edit(days: list[dict], day: date, key: tuple[str, str] | None, move_to: date | None,
         amount: float | None) -> list[dict] | str:
    """Move a planned session to another plan day and/or change its amount, or why not."""
    days = copy.deepcopy(days)
    d = _day(days, day)
    if d is None:
        return "that day isn't in your plan"
    i = _index(d, key)
    if i is None:
        return "there's no planned session like that on that day"
    session = d["sessions"][i]
    if amount is not None:
        session["amount"] = amount
    if move_to is not None and move_to != day:
        target = _day(days, move_to)
        if target is None:
            return "the new day isn't in your plan"
        d["sessions"].pop(i)
        target["sessions"].append(session)
    return days


def remove(days: list[dict], day: date, key: tuple[str, str] | None) -> list[dict] | str:
    """Take a planned session off the plan, or why not. It stays in the day as "removed": never shown or planned
    again, but still counted as load by the safety checks (like a missed session), so dropping one never makes a
    later week look like a jump."""
    days = copy.deepcopy(days)
    d = _day(days, day)
    if d is None:
        return "that day isn't in your plan"
    i = _index(d, key)
    if i is None:
        return "there's no planned session like that on that day"
    d["sessions"][i]["status"] = "removed"
    return days


# --- a session brought to a day (the bedtime offer: "Add it to tomorrow's plan?") ---------------------------------

def _planned(d: dict) -> list[dict]:
    return [x for x in d["sessions"] if x.get("status", "planned") == "planned"]


def bring_to(days: list[dict], on: date, key: tuple[str, str], amount: float | None,
             from_day: date | None = None) -> list[list[dict]] | str:
    """The plans that put a `key` session on `on`, best first, or why not. With `from_day` (today), that day's
    session of this type moves (marked `moved_from`: never missed); else a new one is added. When `on` has planned
    sessions of its own, they either move to the next day that week with nothing planned (first choice) or are
    replaced (status "rescheduled": not missed, not load). The caller validates each and takes the first that
    passes."""
    base = copy.deepcopy(days)
    if _day(base, on) is None:
        return "that day isn't in your plan"
    source = _day(base, from_day) if from_day else None
    i = _index(source, key) if source else None
    if i is not None:
        session = source["sessions"].pop(i)
        session["moved_from"] = from_day.isoformat()
    else:
        session = {"discipline": key[0], "type": key[1], "amount": amount, "status": "planned", "added": True}
    target = _day(base, on)
    own = _planned(target)
    if not own:
        target["sessions"].append(session)
        return [base]
    candidates = []
    free = next((d for d in base if d["week"] == target["week"] and d["date"] > on and not _planned(d)), None)
    if free is not None:
        moved = copy.deepcopy(base)
        t, f = _day(moved, on), _day(moved, free["date"])
        for x in _planned(t):
            x["moved_from"] = on.isoformat()
            f["sessions"].append(x)
        t["sessions"] = [x for x in t["sessions"] if x.get("status", "planned") != "planned"] + [session]
        candidates.append(moved)
    replaced = copy.deepcopy(base)
    t = _day(replaced, on)
    for x in _planned(t):
        x["status"] = "rescheduled"
    t["sessions"].append(session)
    candidates.append(replaced)
    return candidates
