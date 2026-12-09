"""The next 3 days (or this week), built in code each time it's shown (2026-12-03): from their program plus today's
state (the readiness band and what they said, sessions done, missed or moved, their edits). Today is firm (the day
plan's own call); the days after are as planned and can still shift. A monospace block, at most 30 characters a line.

  view(user, now, days=3)    -> text (a header, then the block)
  week(user, now)            -> this week, Monday to Sunday, the same way (past days ✓ done / missed)
"""
from datetime import date, datetime, time, timedelta

from core import db, exercises
from core.day import day_of
from core.labels import clock

WIDTH = exercises.WIDTH
SHORT = {"easy run": "Easy run", "short easy run": "Short run", "long run": "Long run", "run at goal race pace":
         "Pace run", "test race": "Test race", "cross-training": "Cross-train", "half marathon": "Race day",
         "legs strength": "Legs", "push strength": "Push", "pull strength": "Pull", "upper body strength": "Upper body",
         "lower body strength": "Lower body", "full body strength": "Full body", "upper-body strength": "Upper body",
         "lower-body strength": "Lower body", "walk": "Walk", "easy_run": "Easy run", "HIIT": "HIIT",
         "long_run": "Long run", "strength": "Strength", "mobility": "Mobility", "rest": "Rest day"}


def _short(label: str) -> str:
    """A label short enough for the 30-character view: "a 30-min walk" -> "Walk", "Upper body strength" -> "Upper
    body"."""
    import re
    label = re.sub(r"^(an?|the)\s+", "", label.strip(), flags=re.I)
    label = re.sub(r"^\d+[- ]?min(utes)?\s+(of\s+)?", "", label, flags=re.I)
    label = re.sub(r"\s+plus\s+.*$", "+", label)                       # a raised run: "Easy run+"
    for key, short in SHORT.items():
        if label.lower().rstrip("+").startswith(key.lower()):
            return short + ("+" if label.endswith("+") else "")
    words = label.split()
    return " ".join(words[:2])[:11].capitalize()


def _program(user):
    if "goals" not in user.enabled_modules:
        return None
    from modules.goals import service
    return service.active(user)


def _sessions_on(user, found, day: date) -> list[dict]:
    """[{label, minutes, status}] for one day from their program: planned, done, moved or missed (skipped, removed and
    rescheduled ones aren't shown)."""
    if not found:
        return []
    goal, t, days = found
    out = []
    for d in days:
        if d["date"] != day:
            continue
        for x in d["sessions"]:
            status = x.get("status", "planned")
            if status in ("skipped", "removed", "rescheduled"):
                continue
            c = x.get("content") or {}
            minutes = c.get("minutes") or (x.get("amount") if t.disciplines[x["discipline"]].measure == "min" else None)
            label = c.get("type") or t.session_type(x["discipline"], x["type"]).label
            out.append({"label": _short(label), "minutes": minutes, "status": status,
                        "moved": bool(x.get("moved_from")), "plan_as": t.session_type(x["discipline"], x["type"]).plan_as})
    return out


def wake_known(user) -> bool:
    """They told us when they wake (the after stage asks it): until then the view shows no clock times (onboarding
    v4, Commit 2), since every start is placed from it."""
    return bool(db.profile_answers(user.id).get("wake_time") or (user.goals().get("schedule") or {}).get("wake_time"))


def _time(user, day: date, minutes: int | None, kind: str | None, use_fixtures: bool,
          now: datetime | None = None) -> str:
    """Its start: the first time that fits their day (from now, for today); none until their wake time is known."""
    from core import day_plan
    if not wake_known(user):
        return ""
    try:
        at = day_plan.best_start(user, day, now or datetime.combine(day, time(0), user.tz), minutes or 30,
                                 kind or "easy_run", use_fixtures)
    except Exception:
        at = None
    return clock(at) if at else ""


def _line(at: str, label: str, minutes: int | None, mark: str = "") -> str:
    tail = f"{minutes} min" if minutes else ""
    head = f"{at:>7} " if at else "        "
    room = WIDTH - len(head) - len(tail) - len(mark) - 1
    return (head + f"{label[:room]:<{room}} " + tail + mark).rstrip()[:WIDTH]


def _today_lines(user, now: datetime, use_fixtures: bool) -> list[str]:
    """Today, firm: the day plan's own call (their band, the program, an added session, their days off), done or not."""
    from core import day_plan
    day = day_of(user, now)
    row = db.daily_checkin(user.id, day) or {}
    plan = row.get("plan_json")
    try:
        f = day_plan.facts(user, now, use_fixtures)
    except Exception:
        f = None
    if plan and plan.get("status") == "done":
        return [_line("", _short(plan.get("label") or plan.get("type") or "session"), plan.get("minutes"), " ✓")]
    if not f or f["session"].get("rest"):
        return [_line("", "Rest day", None)]
    s = f["session"]
    at = (clock(f["start"]) if f["start"] else "no time") if wake_known(user) else ""
    return [_line(at, _short(s["label"]), s["minutes"])]


def _day_lines(user, found, day: date, use_fixtures: bool, past: bool = False) -> list[str]:
    changed = None if past else db.day_adjust(user.id, day)      # what their body said changed this day
    if changed:
        s = changed["session"]
        if s.get("rest"):
            return [_line("", "Rest day", None)]
        return [_line(_time(user, day, s["minutes"], s["type"], use_fixtures), _short(s["label"]), s["minutes"])]
    sessions = _sessions_on(user, found, day)
    rest_days = user.goals().get("rest_days") or []
    if not sessions:
        added = db.scheduled_session(user.id, day)
        if added:
            return [_line(clock(datetime.combine(day, time.fromisoformat(added["start"]))) if added["start"] else "",
                          _short(added["workout_type"]), added["minutes"])]
        return [_line("", "Rest day" if found or day.strftime("%A").lower() in rest_days else "Planned on the day",
                      None)]
    lines = []
    for s in sessions:
        if past:
            mark = " ✓" if s["status"] == "done" else " ✗" if s["status"] in ("missed", "planned") else ""
            lines.append(_line("", s["label"], s["minutes"], mark))
        else:
            at = _time(user, day, s["minutes"], s["plan_as"], use_fixtures) if s is sessions[0] else ""
            lines.append(_line(at, s["label"], s["minutes"], " (moved)" if s["moved"] else ""))
    return lines


def _proposed_today(user, found, today: date, use_fixtures: bool, now: datetime | None = None) -> list[str]:
    """Today on a plan not live yet (the end of onboarding): its session today, else the primer when week 1 starts
    later."""
    lines = _day_lines(user, found, today, use_fixtures)
    if lines and "Rest day" not in lines[0]:
        return lines
    first = next((d["date"] for d in found[2] if d["sessions"]), None)
    if first and first > today:
        from core import exercises
        p = exercises.primer(today, db.profile_answers(user.id).get("equipment"))
        at = _time(user, today, p["minutes"], "mobility", use_fixtures, now)
        return [_line(at, "Primer", p["minutes"])]
    return lines


def _block(user, now: datetime, days: list[date], use_fixtures: bool, found=None) -> str:
    """found: (goal, template, days) of a plan not live yet (onboarding); else their active program."""
    proposed = found is not None
    found = found or _program(user)
    today = day_of(user, now)
    lines = []
    for d in days:
        when = "today" if d == today else "done" if d < today else "planned"
        lines.append(f"{d:%a %b} {d.day} · {when}")
        if d == today:
            lines += _proposed_today(user, found, d, use_fixtures, now) if proposed else \
                _today_lines(user, now, use_fixtures)
        else:
            lines += _day_lines(user, found, d, use_fixtures, past=d < today)
    return "```\n" + "\n".join(lines) + "\n```"


SHIFT = "Today is set; the days after can shift with how you're doing."


def block(user, now: datetime, days: int = 3, use_fixtures: bool = False, found=None) -> str:
    """Just the monospace block of the next `days` days (onboarding puts it under its totals line)."""
    today = day_of(user, now)
    return _block(user, now, [today + timedelta(days=k) for k in range(days)], use_fixtures, found)


def view(user, now: datetime, days: int = 3, use_fixtures: bool = False) -> str:
    """The next `days` days from today: today firm, the rest as planned (they can shift)."""
    return f"Your next {days} days:\n{block(user, now, days, use_fixtures)}\n{SHIFT}"


def week(user, now: datetime, use_fixtures: bool = False) -> str:
    """This week, Monday to Sunday: past days done or missed, today firm, the rest as planned."""
    today = day_of(user, now)
    monday = today - timedelta(days=today.weekday())
    body = _block(user, now, [monday + timedelta(days=k) for k in range(7)], use_fixtures)
    return f"Your week:\n{body}\n{SHIFT}"
