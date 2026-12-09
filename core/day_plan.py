"""The day plan message (Fix pass 1): built in code, worded by the model, three short lines with buttons.

Code decides every fact: today's session (their goal program's, else what the day's band steers to), the best start
inside their preferred training time, their work hours and workdays, their calendar and the bedtime cutoffs, what to
eat before it, the caffeine cutoff from their bedtime (only if they asked for caffeine tips), and the weather at that
time only when it changes the plan. The model only rewords those three lines; if its version changes a number or a
time, or runs long, code's own text goes instead.
"""
import re
from datetime import date, datetime, time, timedelta

from core import db, sources, weather, workdays
from core.daily_config import settings
from core.day import day_of
from core.labels import clock, workout_phrase
from core.replies import Button, Reply
from modules.training import window
from modules.training.blocks import DEFAULT_MINUTES

STEP = timedelta(minutes=15)
EFFORT = {"push": "a hard day is fine", "maintain": "a steady day", "recover": "keep it easy"}
EASY = {"walk", "mobility", "yoga", "rest"}
BUTTONS = (Button("Sounds good", "sounds good"), Button("Change it", "I want to change today's plan"))


def _band(user, day: date, now: datetime, use_fixtures: bool) -> tuple[str, str]:
    """(band, why in a few words): from today's answer, else their synced device, else a normal day."""
    from core import daily
    row = db.daily_checkin(user.id, day)
    band = daily.band_from(row, daily.resting_hr_up(user, day, use_fixtures))
    if band and row.get("score") is not None:
        return band, f"recovery {row['score']:g}%"
    if band:
        sleep = f", {row['sleep_hours']:g} h sleep" if row.get("sleep_hours") is not None else ""
        return band, f"energy {row['energy']}, soreness {row['soreness']}{sleep}"
    src = sources.for_metric(user, "readiness", use_fixtures)
    if src and src.get("connection") == "api":
        import today as today_
        snap = today_.snapshot(user, now, use_fixtures, allow_stale=True)
        readiness = snap["oura"]["today"].get("readiness_score")
        return snap["band"]["band"], f"readiness {readiness}" if readiness is not None else "no readiness yet"
    return "maintain", ""


WEEKDAY_KEYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
REST_DAY = {"type": "rest", "minutes": 0, "label": "a rest day", "rest": True}


def _session(user, day: date, band: str, adjusted: bool = True) -> dict:
    """{"type", "minutes", "label"}: a session they added for this day ("Add it to tomorrow's plan?" [Add]; with
    "start"), else today's program session (a hard one becomes a walk on a recover day), else the band's steer."""
    if adjusted:                                         # what their body said changed this day (core/body_signals)
        changed = db.day_adjust(user.id, day)
        if changed:
            return changed["session"]
    added = db.scheduled_session(user.id, day)
    blocks = None
    if day.weekday() in [WEEKDAY_KEYS.index(d) for d in (user.goals().get("rest_days") or []) if d in WEEKDAY_KEYS] \
            and not added:
        return REST_DAY                                  # a day they keep off
    if "goals" in user.enabled_modules:
        from modules.goals import service
        blocks = service.today_request(user, day)
        if not blocks and not added and service.active(user) and not service.before_week_one(user, day):
            return REST_DAY                              # their program's rest day: not a workout from the steer
    if blocks and not (band == "recover" and any(b["workout_type"] not in EASY for b in blocks)):
        kind = min(blocks, key=lambda b: window.CLASSES.index(window.intensity_class(b["workout_type"])))
        minutes = sum(b.get("duration_min") or DEFAULT_MINUTES.get(b["workout_type"], 30) for b in blocks)
        label = " then ".join(workout_phrase(b["workout_type"], b.get("duration_min")) for b in blocks)
        found = {"type": kind["workout_type"], "minutes": minutes, "label": label}
        return {**found, "start": added["start"]} if added else found     # on a program the time is all it adds
    if added and not blocks and not (band == "recover" and added["workout_type"] not in EASY):
        return {"type": added["workout_type"], "minutes": added["minutes"],
                "label": workout_phrase(added["workout_type"], added["minutes"]), "start": added["start"]}
    steer = {"push": "long_run" if day.weekday() >= 5 else "HIIT", "maintain": "easy_run", "recover": "walk"}[band]
    if "goals" in user.enabled_modules and service.before_week_one(user, day):
        from core import exercises                       # before week 1: a primer, an easy day, never HIIT
        p = exercises.primer(day, db.profile_answers(user.id).get("equipment"))
        return {"type": "mobility", "minutes": p["minutes"], "label": f"a {p['minutes']}-min primer", "primer": True}
    return {"type": steer, "minutes": DEFAULT_MINUTES[steer], "label": workout_phrase(steer, DEFAULT_MINUTES[steer])}


def _at(day: date, hhmm: str, tz) -> datetime:
    return datetime.combine(day, time.fromisoformat(hhmm), tz)


def _busy(user, day: date, now: datetime, use_fixtures: bool, rules: dict) -> list[tuple[datetime, datetime]]:
    """Their calendar, and their work hours on a workday."""
    out = []
    work = workdays.today(rules, day)
    if work["working"] and work["hours"] and work["hours"] not in ("varies",):
        start, end = work["hours"].split("-")
        out.append((_at(day, start, user.tz), _at(day, end, user.tz)))
    try:
        import today as today_
        for s, e, _ in today_.fetch_schedule(user, day, use_fixtures)["busy"]:
            out.append((_at(day, s, user.tz), _at(day, e, user.tz)))
    except Exception:
        pass                                     # no calendar: their work hours still count
    return out


def best_start(user, day: date, now: datetime, minutes: int, kind: str, use_fixtures: bool) -> datetime | None:
    """The first quarter hour in their preferred window (then anywhere later today) where the session fits: free of
    work (a lunch session may use the lunch break) and calendar events, and ending by its cutoff before bed."""
    rules, answers = user.goals(), db.profile_answers(user.id)
    preferred = answers.get("preferred_time") or "morning"
    w = settings()["windows"][preferred]
    wake = _at(day, answers.get("wake_time") or "07:00", user.tz)
    if preferred == "morning":
        first, last = wake + timedelta(minutes=w["from_wake_min"]), wake + timedelta(minutes=w["to_wake_min"])
    else:
        first, last = _at(day, w[0], user.tz), _at(day, w[1], user.tz)
    bed = (rules.get("schedule") or {}).get("bedtime")
    limit = window.limits(day, time.fromisoformat(bed), user.tz)[window.intensity_class(kind)] if bed \
        else window.day_end(day, None, user.tz)            # no bedtime (onboarding asks it): no cutoff guessed
    busy = _busy(user, day, now, use_fixtures, rules)
    if preferred == "lunch":
        busy = [(s, e) for s, e in busy if not (s <= first and e >= last)]      # the lunch break is theirs
    earliest = max(now + STEP, wake) if day == day_of(user, now) else wake

    def fits(start: datetime) -> bool:
        end = start + timedelta(minutes=minutes)
        return end <= limit and all(end <= s or start >= e for s, e in busy)

    def scan(a: datetime, b: datetime) -> datetime | None:
        start = max(a, earliest)
        start = start.replace(minute=(start.minute // 15) * 15, second=0, microsecond=0)
        start = start if start >= max(a, earliest) else start + STEP
        while start <= b:
            if fits(start):
                return start
            start += STEP
        return None
    return scan(first, last) or scan(earliest, limit)


def cutoff(user, day: date, kind: str) -> datetime:
    """When a session of this kind must end before their bed (no bedtime yet: the end of the day)."""
    bed = (user.goals().get("schedule") or {}).get("bedtime")
    return window.limits(day, time.fromisoformat(bed), user.tz)[window.intensity_class(kind)] if bed \
        else window.day_end(day, None, user.tz)


def fits_at(user, day: date, start: datetime, minutes: int, kind: str, use_fixtures: bool) -> str | None:
    """Why a session can't start then ("past your cutoff", "you're busy then"), or None when it fits."""
    end = start + timedelta(minutes=minutes)
    if end > cutoff(user, day, kind):
        return "past_cutoff"
    if any(not (end <= s or start >= e) for s, e in _busy(user, day, start, use_fixtures, user.goals())):
        return "busy"
    return None


def free_starts(user, day: date, now: datetime, minutes: int, kind: str, use_fixtures: bool, count: int = 2,
                after: datetime | None = None) -> list[datetime]:
    """The next `count` quarter hours after now (or `after`) where the session fits their day and ends by its cutoff
    before bed."""
    start = max(after or now, now) + STEP
    start = start.replace(minute=(start.minute // 15) * 15, second=0, microsecond=0) + STEP
    limit, out = cutoff(user, day, kind), []
    while start + timedelta(minutes=minutes) <= limit and len(out) < count:
        if fits_at(user, day, start, minutes, kind, use_fixtures) is None:
            out.append(start)
            start += timedelta(minutes=60)          # options an hour apart at least
        else:
            start += STEP
    return out


def facts(user, now: datetime, use_fixtures: bool = False, no_answer: bool = False) -> dict:
    day = day_of(user, now)
    band, why = _band(user, day, now, use_fixtures)
    session = _session(user, day, band)
    start = None if session.get("rest") else best_start(user, day, now, session["minutes"], session["type"],
                                                         use_fixtures)
    if session.get("start"):                  # the time they said yes to, while it's still ahead
        chosen = _at(day, session["start"], user.tz)
        start = chosen if chosen > now else start
    answers, rules = db.profile_answers(user.id), user.goals()
    out = {"day": day.isoformat(), "band": band, "why": why, "session": session, "start": start,
           "no_answer": no_answer, "eat": None, "caffeine_by": None, "weather": []}
    if start:
        wake = _at(day, answers.get("wake_time") or "07:00", user.tz)
        eat = settings()["eat_before"]
        out["eat"] = eat["snack"] if start - wake <= timedelta(minutes=eat["soon_after_wake_min"]) else eat["meal"]
        out["weather"] = weather.meaning(weather.at(answers.get("zip"), start, now))
    bed = (rules.get("schedule") or {}).get("bedtime")
    if rules.get("caffeine_tips") and bed:
        from modules.nutrition import fueling
        stop = fueling.rules()["caffeine_sleep"]["stop_hours_before_bed"]
        out["caffeine_by"] = window.bedtime_at(day, time.fromisoformat(bed), user.tz) - timedelta(hours=stop)
    return out


def text(f: dict) -> str:
    """Three short lines from the facts (code's own wording)."""
    s = f["session"]
    lines = []
    reason = f" ({f['why']}, so {EFFORT[f['band']]})" if f["why"] else ""
    if f["no_answer"]:
        lines.append(settings()["no_answer_line"])
    if f["start"]:
        lines.append(f"Today: {s['label']} at {clock(f['start'])}{reason}.")
        eat = f"Eat {f['eat']}."
        caffeine = f" No caffeine after {clock(f['caffeine_by'])}." if f["caffeine_by"] else ""
        lines.append(eat + caffeine)
    elif s.get("rest"):
        lines.append("Today is a rest day. An easy walk is fine if you feel like moving.")
    else:
        lines.append(f"There's no good time for {s['label']} today, so rest{reason}.")
        if f["caffeine_by"]:
            lines.append(f"No caffeine after {clock(f['caffeine_by'])}.")
    if f["weather"]:
        lines.append(f"Weather then: {f['weather'][0]['fact']}.")
    return "\n".join(lines)


NUMBERS = re.compile(r"\d+(?::\d\d)?")


def _worded(code_text: str, user) -> str:
    """The model's rewording of code's lines, kept only if it has exactly the same numbers and times, at most 3 lines
    and 45 words; else code's text."""
    try:
        from core.agent import make_model
        from langchain_core.messages import HumanMessage, SystemMessage
        prompt = ("Reword this day plan for a coaching chat: warm, short, plain words, at most 3 lines. Keep every "
                  "number, time and workout exactly; add nothing.")
        out = make_model().invoke([SystemMessage(prompt), HumanMessage(code_text)])
        worded = out.content if isinstance(out.content, str) else "".join(
            b.get("text", "") for b in out.content if isinstance(b, dict))
        worded = worded.strip()
    except Exception:
        return code_text
    same = sorted(NUMBERS.findall(worded)) == sorted(NUMBERS.findall(code_text))
    short = len([x for x in worded.splitlines() if x.strip()]) <= 3 and len(worded.split()) <= 45
    return worded if worded and same and short else code_text


def build(user, now: datetime, use_fixtures: bool = False, no_answer: bool = False, word: bool = True) -> Reply:
    """The day plan Reply, saved as today's plan (the activity check and "your plan" read it)."""
    hype = ""
    if not db.day_adjust(user.id, day_of(user, now)) and _band(user, day_of(user, now), now, use_fixtures)[0] == "push":
        from core import body_signals              # the device says push: raise today's run when it's safe
        line = body_signals.hype_line(user, now, use_fixtures)
        hype = f"{line}\n" if line else ""
    f = facts(user, now, use_fixtures, no_answer)
    code_text = text(f)
    primer = ""
    if f["session"].get("primer"):                   # the intent line and the movements: code's, never reworded
        from core import exercises
        primer = "\n" + exercises.primer_text(date.fromisoformat(f["day"]),
                                               db.profile_answers(user.id).get("equipment"))
    if f["start"]:
        db.set_daily_checkin(user.id, date.fromisoformat(f["day"]),
                             plan_json={"type": f["session"]["type"], "session": f["session"]["label"],
                                        "start": f["start"].isoformat(), "minutes": f["session"]["minutes"]})
    from core import later                         # one setup answer asked later, at most (bedtime first)
    asked = later.for_day_plan(user, date.fromisoformat(f["day"]), now)
    return Reply(hype + (_worded(code_text, user) if word else code_text) + primer + _optional_note(user, now, f, use_fixtures)
                 + _range_note(user) + (f"\n\n{asked[0]}" if asked else ""), BUTTONS + (asked[1] if asked else ()))


OPTIONAL_LINE = ("Optional if you feel good: {minutes} min of easy {label} (bike, elliptical or mobility), off your "
                 "feet.")


def _optional_note(user, now: datetime, f: dict, use_fixtures: bool) -> str:
    """Today's optional conditioning (a race date kept with extra conditioning), only when today's band is
    maintain or push and today's session found its time: code's line."""
    if "goals" not in user.enabled_modules or not f.get("start"):
        return ""
    from modules.goals import service
    extra = service.optional_today(user, day_of(user, now))
    if not extra or _band(user, day_of(user, now), now, use_fixtures)[0] not in ("maintain", "push"):
        return ""
    return "\n" + OPTIONAL_LINE.format(minutes=extra[0]["minutes"], label=extra[0]["label"])


def _range_note(user) -> str:
    """The line about this week's days when the coach moved them within their range (modules/goals/range_adapt.py):
    once, under the next day plan, code's words."""
    from core import users
    note = (user.goals().get("range_note") or {}).get("text")
    if not note:
        return ""
    users.update_rules(user, {"range_note": None})
    return f"\n{note}"
