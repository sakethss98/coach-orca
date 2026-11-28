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


def _day(days: list[dict], day: date) -> dict | None:
    return next((d for d in days if d["date"] == day), None)


def _index(d: dict, key: tuple[str, str] | None) -> int | None:
    """The planned session of this type that day (the first one when key is None)."""
    planned = [i for i, x in enumerate(d["sessions"]) if x.get("status", "planned") == "planned"]
    if key is None:
        return planned[0] if planned else None
    return next((i for i in planned if (d["sessions"][i]["discipline"], d["sessions"][i]["type"]) == key), None)


def add(days: list[dict], day: date, key: tuple[str, str], amount: float | None) -> list[dict] | str:
    """A new planned session on `day` (a day inside the plan), or why not."""
    days = copy.deepcopy(days)
    d = _day(days, day)
    if d is None:
        return "that day isn't in your plan"
    d["sessions"].append({"discipline": key[0], "type": key[1], "amount": amount, "status": "planned", "added": True})
    return days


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
