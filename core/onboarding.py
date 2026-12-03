"""Onboarding v2 (Fix pass 1, 3.4): code asks, one question per message, from config/onboarding.yaml.

Each answer is saved the moment it's given (table profile), so it resumes where it stopped and never asks twice:
the next question is the first step that applies (its `when`) and has no answer yet. A button press arrives as the
button's label (channels read it like typed words); typed answers are read by code per step kind. An answer code
can't read is asked once more; a message that isn't an answer at all (a question, a food log) goes to the agent and
the question follows its reply. "Just give me the plan" fills the rest with defaults, said in one line. At the end:
a short summary and [Looks right] [Change something].

Some answers also set what the rest of the coach reads: bedtime (core/bedtime.py), the wearable and ask-first
settings, caffeine tips, work hours, workdays, wake time and preferred training time (their rules' `schedule`).
"""
import re
from datetime import date, datetime, time
from functools import lru_cache

import yaml

from core import bedtime as bedtime_mod
from core import db, users
from core.config import ROOT
from core.labels import clock
from core.replies import Button, Reply

ASKING, REVIEW, DONE, PENDING = "asking", "review", "done", "pending"   # pending: the admin restarted it
STARTING = "starting"          # set up: waiting for [Start today] [Start tomorrow]
START_TODAY, START_TOMORROW = "Start today", "Start tomorrow"
START_ASK = "When do you want to start?"
FIRST_PLAN = "Your first plan comes tomorrow at {time}."
LOOKS_RIGHT, CHANGE = "Looks right", "Change something"
NOT_ANSWER = object()          # not an answer to the question (a question of theirs, a food log…): the agent's
UNCLEAR = object()             # an answer code couldn't read: asked once more
MAX_FREE_WORDS = 12            # their own words as an answer (a goal, an injury): at most this long, no "?"
# A message that reads like something else (a question, a log): the agent answers it, then the question again.
ELSEWHERE = re.compile(r"^\s*(what|whats|what's|how|when|why|where|who|can|could|should|is|are|do|does|did|will|"
                       r"i had|had|just had|ate|i ate|log|remember|plan|want)\b", re.I)
# A goal in their own words that a template covers.
GOAL_WORDS = {"half_marathon": r"\bhalf\b|21(\.1)? ?k|13\.1", "strength": r"strong|lift|muscle|gym",
              "hybrid": r"hybrid|both"}
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
AGAIN = "Sorry, I didn't catch that. "


@lru_cache(maxsize=1)
def settings() -> dict:
    return yaml.safe_load((ROOT / "config" / "onboarding.yaml").read_text())


def steps() -> list[dict]:
    return settings()["steps"]


def state(user) -> str | None:
    found = db.onboarding_state(user.id)
    return found["status"] if found else None


def active(user) -> bool:
    return state(user) in (ASKING, REVIEW, STARTING)


# --- which question is next ---------------------------------------------------------------------------------------

def applies(step: dict, answers: dict) -> bool:
    """`when: {goal: [half_marathon, hybrid]}` = asked only for those answers; `{work_hours: {not: [none]}}` = asked
    unless that answer was given."""
    for key, rule in (step.get("when") or {}).items():
        value = answers.get(key)
        if isinstance(rule, dict):
            if value in rule.get("not", []):
                return False
        elif value not in rule:
            return False
    return True


def next_step(answers: dict) -> dict | None:
    return next((s for s in steps() if s["key"] not in answers and applies(s, answers)), None)


def ask(step: dict, prefix: str = "") -> Reply:
    buttons = tuple(Button(label, label) for label in (step.get("buttons") or {}))
    return Reply(f"{prefix}{step['ask']}", buttons)


# --- reading an answer ---------------------------------------------------------------------------------------------

def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9:]+", " ", text.lower().replace("–", "-")).strip()


def _button(step: dict, text: str):
    for label, value in (step.get("buttons") or {}).items():
        if _norm(text) in (_norm(label), _norm(str(value))):
            return value
    return None


SPOKEN_MINUTES = [(r"\b(an?|one) hour and a half\b|\bhour and a half\b", 90), (r"\bhalf an? hour\b", 30),
                  (r"\b(an?|one) hour\b", 60), (r"\btwo hours\b", 120)]


def _minutes(text: str) -> int | None:
    for pattern, minutes in SPOKEN_MINUTES:
        if re.search(pattern, text, re.I):
            return minutes
    m = re.search(r"(\d+(?:\.\d+)?)\s*(h|hr|hrs|hours?)\b", text, re.I)
    if m:
        extra = re.search(r"(\d+)\s*(m|min|mins|minutes)\b", text[m.end():], re.I)
        return round(float(m.group(1)) * 60) + (int(extra.group(1)) if extra else 0)
    m = re.search(r"\b(\d{1,3})\b", text)
    return int(m.group(1)) if m else None


def _clock(text: str, evening: bool = False) -> time | None:
    m = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?", text, re.I)
    if not m:
        return None
    hour, minute, half = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower().replace(".", "")
    if hour > 23 or minute > 59:
        return None
    if half == "pm" and hour < 12:
        hour += 12
    elif half == "am" and hour == 12:
        hour = 0
    elif not half and evening and 1 <= hour <= 11:
        hour += 12
    return time(hour, minute)


def _hours(text: str) -> str | None:
    """"9-5", "8:30am to 5pm", "9am–6pm" -> "09:00-17:00" (a bare end hour before the start hour is pm)."""
    parts = re.split(r"\s*(?:-|–|to|until|till)\s*", text.strip(), maxsplit=1)
    if len(parts) != 2:
        return None
    start, end = _clock(parts[0]), _clock(parts[1])
    if not start or not end:
        return None
    if end <= start and end.hour < 12:
        end = time(end.hour + 12, end.minute)
    return f"{start:%H:%M}-{end:%H:%M}" if end > start else None


def _days(text: str) -> list[str] | None:
    """"Mon Tue Thu", "monday to friday", "mon-fri" -> ["mon", "tue", ...]."""
    span = re.search(r"\b(mon|tue|wed|thu|fri|sat|sun)\w*\s*(?:-|–|to|through|thru)\s*(mon|tue|wed|thu|fri|sat|sun)",
                     text, re.I)
    if span:
        a, b = DAY_KEYS.index(span.group(1).lower()), DAY_KEYS.index(span.group(2).lower())
        return [DAY_KEYS[i % 7] for i in range(a, a + (b - a) % 7 + 1)]
    return [key for key in DAY_KEYS if re.search(rf"\b{key}", text, re.I)] or None


def parse(step: dict, text: str, today: date):
    """The value for this step from their words, UNCLEAR, or NOT_ANSWER."""
    pressed = _button(step, text)
    if pressed is not None:
        return pressed
    kind, low, high = step["kind"], *(step.get("range") or [None, None])
    words = len(text.split())
    elsewhere = "?" in text or words > MAX_FREE_WORDS or bool(ELSEWHERE.search(text))
    unread = NOT_ANSWER if elsewhere or (words > 6 and kind not in ("choice_or_text", "text")) else UNCLEAR
    if kind in ("choice_or_text", "text"):
        if unread is NOT_ANSWER:
            return NOT_ANSWER
        if step["key"] == "goal":            # "run a half in the spring" is the half-marathon goal
            return next((g for g, words_ in GOAL_WORDS.items() if re.search(words_, text, re.I)), text.strip())
        return text.strip()
    if kind == "number":
        m = re.search(r"\b(\d{1,2})\b", text)
        value = int(m.group(1)) if m else None
    elif kind == "minutes":
        value = _minutes(text)
    elif kind == "date":
        from core.timeparse import resolve_dates
        found = resolve_dates(text, None, today) if re.search(r"\d|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec",
                                                               text, re.I) else None
        value = found[0].isoformat() if found and found[0] > today else None
    elif kind == "weekday":
        value = next((d for d in WEEKDAYS if re.search(rf"\b{d[:3]}", text, re.I)), None)
    elif kind == "zip":
        from core import places
        m = re.fullmatch(r"\s*(\d{5})(?:-\d{4})?\s*", text)
        value = m.group(1) if m and places.known(m.group(1)) else None
    elif kind == "hours":
        value = _hours(text)
    elif kind == "days":
        value = _days(text)
    elif kind == "time":
        found = _clock(text)
        value = f"{found:%H:%M}" if found else None
    elif kind == "bedtime":
        from modules.training.window import read_bedtime
        found = read_bedtime(text)
        value = f"{found:%H:%M}" if found else None
    else:            # choice: only a button's words
        value = None
    if value is None:
        return unread
    if isinstance(value, int) and low is not None and not low <= value <= high:
        return UNCLEAR
    return value


# --- saving: the answer, and what it sets for the rest of the coach --------------------------------------------------

def apply(user, key: str, value) -> None:
    """Settings other parts read, set from an answer."""
    if key == "bedtime" and value:
        bedtime_mod.save(user, time.fromisoformat(value))
    elif key == "devices":
        picked = [d for d in value if d != "none"]
        users.update_rules(user, {"devices": picked})
        db.set_setting(user.id, "wearable", picked[0] if picked else "none")
    elif key == "ask_before_changes":
        db.set_setting(user.id, "ask_before_changes", int(bool(value)))
    elif key == "caffeine_tips":
        users.update_rules(user, {"caffeine_tips": bool(value)})
    elif key in ("work_hours", "workdays", "wake_time", "preferred_time"):
        users.update_rules(user, {"schedule": {key: value}})
    elif key == "zip":
        from core import places
        tz = places.timezone_for(value) or places.timezone_for(value)        # one retry, then we ask: never a guess
        if tz:
            db.set_setting(user.id, "timezone", tz)
        else:
            db.set_profile(user.id, "time_zone_needed", True, "code")
    elif key in ("time_zone", "time_zone_other") and value != "other":
        db.set_setting(user.id, "timezone", value)


def reset(user, now: datetime) -> None:
    """Onboarding again (admin): their answers are cleared; settings and rules they set stay until answered anew."""
    db.clear_profile(user.id)
    db.set_onboarding(user.id, PENDING, now)


def save(user, key: str, value, now: datetime, source: str = "user") -> None:
    db.set_profile(user.id, key, value, source, now)
    apply(users.get(user.id), key, value)


# --- the conversation ------------------------------------------------------------------------------------------------

def start(user, now: datetime, intro: str = "") -> Reply:
    db.set_onboarding(user.id, ASKING, now)
    step = next_step(db.profile_answers(user.id))
    return ask(step, f"{intro}\n\n" if intro else "") if step else summary(user, now)


def _defaults(user, now: datetime) -> list[str]:
    """Fill every remaining step that has a default; returns what was assumed, in plain words."""
    assumed = []
    while True:
        answers = db.profile_answers(user.id)
        step = next_step(answers)
        if step is None or "default" not in step:
            return assumed
        save(user, step["key"], step["default"], now, source="default")
        label = next((lb for lb, v in (step.get("buttons") or {}).items() if v == step["default"]), None)
        if label and step["key"] in ("days_per_week", "minutes_per_session", "bedtime", "wake_time"):
            assumed.append({"days_per_week": f"{label} days a week", "minutes_per_session": label,
                            "bedtime": f"bed at {label}", "wake_time": f"up at {label}"}[step["key"]])


def _skip_optional(user, now: datetime) -> dict | None:
    """After "give me the plan": the next step still needed (required ones, or ones without a default)."""
    answers = db.profile_answers(user.id)
    while True:
        step = next_step(answers)
        if step is None or step.get("required") or "default" not in step:
            return step
        answers[step["key"]] = step["default"]


def handle(user, text: str, now: datetime, use_fixtures: bool = False) -> Reply | None:
    """Their message while onboarding is open: the next question, the summary, or None (not an answer: the agent
    answers it, and coach.py adds the question after its reply)."""
    if state(user) == REVIEW:
        return _review(user, text, now, use_fixtures)
    if state(user) == STARTING:
        return _start_when(user, text, now, use_fixtures)
    answers = db.profile_answers(user.id)
    step = next_step(answers)
    if step is None:
        return summary(user, now)
    if re.search(settings()["just_the_plan"], text, re.I):
        db.set_profile(user.id, "_defaults", True, "user", now)       # the rest too, after any question asked now
        assumed = _defaults(user, now)
        nxt = next_step(db.profile_answers(user.id))
        said = f"I'll assume {', '.join(assumed)}. You can change anything later." if assumed else \
            "I'll use sensible defaults. You can change anything later."
        return ask(nxt, f"{said}\n\n") if nxt else summary(user, now, said)
    if step["kind"] == "multi":
        return _multi(user, step, text, now)
    value = parse(step, text, now.date())
    if value is NOT_ANSWER:
        return None
    if value is UNCLEAR:
        retries = (db.onboarding_state(user.id) or {}).get("retries", 0)
        if retries >= 1 and ("default" in step or not step.get("required")):
            if "default" in step:
                save(user, step["key"], step["default"], now, source="default")
            else:
                db.set_profile(user.id, step["key"], None, "skipped", now)
            db.set_onboarding(user.id, ASKING, now)
            nxt = next_step(db.profile_answers(user.id))
            return ask(nxt, "No problem, I'll skip that one for now.\n\n") if nxt else summary(user, now)
        db.set_onboarding(user.id, ASKING, now, retries + 1)
        return ask(step, AGAIN)
    save(user, step["key"], value, now)
    db.set_onboarding(user.id, ASKING, now)
    if db.profile_answers(user.id).get("_defaults"):
        _defaults(user, now)
    nxt = next_step(db.profile_answers(user.id))
    return ask(nxt) if nxt else summary(user, now)


PICKING = "_picking"


def _multi(user, step: dict, text: str, now: datetime) -> Reply | None:
    """Several answers to one question: each press adds one (shown back), Done or None ends it; typed names all at
    once end it too. Picking Apple Watch brings its token and the setup guide."""
    buttons = step["buttons"]
    answers = db.profile_answers(user.id)
    picked = list(answers.get(PICKING) or [])
    pressed = _button(step, text)
    if pressed is None:
        named = [v for label, v in buttons.items() if v not in ("done", "none")
                 and re.search(rf"\b{re.escape(label.split('/')[0])}\b", text, re.I)]
        if not named and not re.search(r"\b(none|nothing|no)\b", text, re.I):
            return None if ELSEWHERE.search(text) or "?" in text else ask(step, AGAIN)
        pressed, picked = "done", named
    if pressed not in ("done", "none"):
        if pressed not in picked:
            picked.append(pressed)
        db.set_profile(user.id, PICKING, picked, "user", now)
        names = [label for label, v in buttons.items() if v in picked]
        return ask(step, f"Picked: {', '.join(names)}.\n")
    chosen = [] if pressed == "none" else picked
    save(user, step["key"], chosen, now)
    db.set_profile(user.id, PICKING, None, "user", now)
    nxt = next_step(db.profile_answers(user.id))
    extra = ""
    if "apple_watch" in chosen:
        from core import apple, commands
        token = apple.token_for(user, now)
        guide = apple_guide_url()
        extra = commands.token_text(token) + (f"\nSetup guide: {guide}" if guide else "") + "\n\n"
    return ask(nxt, extra) if nxt else Reply(extra + summary(user, now).text, summary(user, now).buttons)


def apple_guide_url() -> str | None:
    """None where the address doesn't serve the guide (the Mac's ingest-only tunnel): no broken link is sent."""
    from core import public
    return public.guide_url()


def question_now(user) -> Reply | None:
    """The open question (to repeat after the agent answered something else), or None."""
    if state(user) == STARTING:
        return Reply(START_ASK, (Button(START_TODAY, START_TODAY), Button(START_TOMORROW, START_TOMORROW)))
    if state(user) == REVIEW:
        return Reply(REVIEW_ASK, (Button(LOOKS_RIGHT, LOOKS_RIGHT), Button(CHANGE, CHANGE)))
    step = next_step(db.profile_answers(user.id)) if state(user) == ASKING else None
    return ask(step) if step else None


# --- the end: a short summary to confirm ---------------------------------------------------------------------------

REVIEW_ASK = "Does that look right?"
CHANGE_ASK = 'What should I change? Say it like "4 days a week" or "bedtime 11:30pm".'
DONE_TEXT = "You're set. I'll send your plan for the day each morning, and you can message me any time."
GOALS = {"half_marathon": "a half marathon", "strength": "getting stronger", "hybrid": "a half marathon plus strength",
         "other": "your goal"}


def _when(value: str | None) -> str:
    return clock(value) if value else "?"


def summary(user, now: datetime, said: str = "") -> Reply:
    a = db.profile_answers(user.id)
    goal = GOALS.get(a.get("goal"), a.get("goal") or "your goal")
    race = f" on {date.fromisoformat(a['event_date']):%b} {date.fromisoformat(a['event_date']).day}" \
        if a.get("event_date") not in (None, "none") else ""
    week = f"{a.get('days_per_week', '?')} days a week, {a.get('minutes_per_session', '?')} min"
    long_day = f", long run {a['longest_session_min']} min on {a['long_session_day'].title()}" \
        if a.get("long_session_day") and a.get("longest_session_min") else ""
    lines = [f"Training for {goal}{race}: {week}{long_day}.",
             f"Up at {_when(a.get('wake_time'))}, bed at {_when(a.get('bedtime'))}, training in the "
             f"{a.get('preferred_time', 'morning')}" + (f", work {_work(a)}" if a.get("work_hours") not in (None, "none") else "")
             + ".",
             REVIEW_ASK]
    db.set_onboarding(user.id, REVIEW, now)
    return Reply("\n".join(([said] if said else []) + lines), (Button(LOOKS_RIGHT, LOOKS_RIGHT), Button(CHANGE, CHANGE)))


def _work(a: dict) -> str:
    hours = a.get("work_hours")
    days = a.get("workdays") or []
    when = "varies" if hours == "varies" else "–".join(clock(x) for x in hours.split("-")) if hours else "?"
    span = "Mon–Fri" if days == DAY_KEYS[:5] else ", ".join(d.title() for d in days) if days else ""
    return f"{span} {when}".strip()


def _review(user, text: str, now: datetime, use_fixtures: bool = False) -> Reply | None:
    if _norm(text) == _norm(LOOKS_RIGHT) or re.fullmatch(r"\s*(yes|yep|yeah|looks (right|good)|correct|ok|okay)\W*",
                                                          text, re.I):
        db.set_onboarding(user.id, DONE, now)
        done = finish(users.get(user.id), now, use_fixtures)
        return _offer_start(users.get(user.id), done, now, use_fixtures)
    if _norm(text) == _norm(CHANGE):
        return Reply(CHANGE_ASK)
    for step in steps():                 # "bedtime 11:30pm", "4 days a week": a change to one answer
        words_ = CHANGE_WORDS.get(step["key"])
        if not words_ or not applies(step, db.profile_answers(user.id)) or not re.search(words_, text, re.I):
            continue
        value = parse(step, re.sub(words_, " ", text, flags=re.I).strip() or text, now.date())
        if value not in (NOT_ANSWER, UNCLEAR):
            save(user, step["key"], value, now)
            return summary(user, now, "Changed.")
    return None


CHANGE_WORDS = {"days_per_week": r"days? a week|days per week", "minutes_per_session": r"min(utes)? (a|per) session",
                "bedtime": r"bed ?time|go to bed", "wake_time": r"wake|get up", "zip": r"zip", "work_hours": r"work hours",
                "preferred_time": r"train(ing)? (in the )?(morning|lunch|evening)", "long_session_day": r"long run day"}


def _change_words(step: dict) -> str:
    return CHANGE_WORDS.get(step["key"], "")


# --- after "Looks right": the answers become what the coach works from ---------------------------------------------

def finish(user, now: datetime, use_fixtures: bool = False) -> Reply:
    """Diet and limits become saved facts; a dated half marathon (or hybrid) becomes a goal program built from these
    answers, its first week shown; hybrid adds strength rules. Without a date there's no program: each day is
    planned as it comes."""
    a = db.profile_answers(user.id)
    if a.get("diet") not in (None, "none"):
        from core import memory
        memory.remember(user, {"vegetarian": "Vegetarian", "vegan": "Vegan"}.get(a["diet"], a["diet"]), "diet")
    if a.get("limits") not in (None, "none"):
        from core import memory
        memory.remember(user, f"Injury or limit to plan around: {a['limits']}", "context")
    if "goals" not in user.enabled_modules:
        return Reply(DONE_TEXT)
    if a.get("goal") == "hybrid":
        d = db.add_direction(user.id, "a runner who lifts", {"strength_sessions_per_week": 2})
        db.confirm_direction(d["id"], d["rules"])
    if a.get("goal") in ("half_marathon", "hybrid") and a.get("event_date") not in (None, "none"):
        return Reply(_program(user, a, now, use_fixtures))
    return Reply(DONE_TEXT)


GOAL_ANSWERS = ("event_date", "days_per_week", "minutes_per_session", "longest_session_min", "level", "equipment",
                "long_session_day")


def _program(user, a: dict, now: datetime, use_fixtures: bool) -> str:
    from datetime import timedelta
    from core.day import day_of
    from modules.goals import service
    day = day_of(user, now)
    db.end_goals(user.id)
    template = service.template_for("half marathon")
    goal = db.add_goal(user.id, GOALS[a["goal"]], template.name, date.fromisoformat(a["event_date"]), "setting_up")
    for key in GOAL_ANSWERS:
        if a.get(key) is not None:
            db.set_goal_answer(goal["id"], key, a[key], "user")
    db.set_goal_answer(goal["id"], "limits", "none" if a.get("limits") in (None, "none") else "saved", "user")
    db.set_goal_answer(goal["id"], "target_time", "none", "user")
    sig = service.signals_for(user, use_fixtures, day - timedelta(days=service.PROFILE_DAYS), day, now)
    service.refresh_data_answers(goal, template, sig, day + timedelta(days=1))
    text, _ = service.proposal(user, db.current_goal(user.id), day, now, use_fixtures)
    goal = db.current_goal(user.id)
    if goal["status"] != "proposed":
        return text                       # it doesn't fit as asked: the choices, in code (answer_goal takes it from here)
    return f"{DONE_TEXT}\n\n{service.activate(user, goal, day, now, use_fixtures)}"



# --- the first day: start today (if there's still time) or tomorrow -----------------------------------------------

TODAY_WORDS = re.compile(r"\b(today|now|right away|tonight)\b", re.I)
TOMORROW_WORDS = re.compile(r"\b(tomorrow|tmrw|in the morning)\b", re.I)


def _first_plan_at(user, now: datetime) -> str:
    from datetime import timedelta
    from core import daily
    from core.day import day_of
    at = daily.send_time(user, day_of(user, now) + timedelta(days=1))
    return clock(at) if at else "your wake time"


def can_start_today(user, now: datetime, use_fixtures: bool = False) -> bool:
    """There's still time today for the session today's plan would have (before its bedtime cutoff)."""
    from core import day_plan
    try:
        return day_plan.facts(user, now, use_fixtures)["start"] is not None
    except Exception:
        return False


def _offer_start(user, done: Reply, now: datetime, use_fixtures: bool) -> Reply:
    """After "Looks right": [Start today] [Start tomorrow] when today still has time for a session; else when the
    first plan comes."""
    user = users.get(user.id)
    if can_start_today(user, now, use_fixtures):
        db.set_onboarding(user.id, STARTING, now)
        return Reply(f"{done.text}\n\n{START_ASK}",
                     (Button(START_TODAY, START_TODAY), Button(START_TOMORROW, START_TOMORROW)))
    _not_today(user, now)
    return Reply(f"{done.text}\n\n{FIRST_PLAN.format(time=_first_plan_at(user, now))}")


def _not_today(user, now: datetime) -> None:
    """Nothing more today: the day's question and plan count as given (the coach's day starts tomorrow)."""
    from core.day import day_of
    day = day_of(user, now)
    for kind in ("daily_question", "day_plan"):
        db.log_nudge(user.id, day, kind, "", "not_today", "they start tomorrow", now)


def _start_when(user, text: str, now: datetime, use_fixtures: bool) -> Reply | None:
    """[Start today]: today's question (or plan) right away, as the reply. [Start tomorrow] (or "start my plan
    tomorrow"): when the first plan comes. Anything else: the agent, then the question again."""
    today_, tomorrow = TODAY_WORDS.search(text), TOMORROW_WORDS.search(text)
    if _norm(text) == _norm(START_TOMORROW) or (tomorrow and not today_):
        db.set_onboarding(user.id, DONE, now)
        _not_today(user, now)
        return Reply(FIRST_PLAN.format(time=_first_plan_at(user, now)))
    if _norm(text) == _norm(START_TODAY) or (today_ and not tomorrow):
        db.set_onboarding(user.id, DONE, now)
        return _today_now(user, now, use_fixtures)
    return None


def _today_now(user, now: datetime, use_fixtures: bool) -> Reply:
    from core import daily, day_plan
    from core.day import day_of
    user = users.get(user.id)                     # onboarding just set their devices and settings
    day = day_of(user, now)
    ask = daily.asks(user, use_fixtures)
    if ask:
        hint = daily._from_watch(user, day, use_fixtures)
        row = db.daily_checkin(user.id, day)
        still = daily.missing(row, ask)
        if still:
            db.set_daily_checkin(user.id, day, asked_at=now)
            q = daily.question(ask, still, hint)
            db.log_nudge(user.id, day, "daily_question", q.text, "reply", "they started today", now)
            return q
    plan = day_plan.build(user, now, use_fixtures)
    db.log_nudge(user.id, day, "day_plan", plan.text, "reply", "they started today", now)
    return plan
