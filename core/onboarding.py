"""Onboarding v2 (Fix pass 1, 3.4; reworked 2026-12-03): code asks, one question per message, from
config/onboarding.yaml, and ends with the coach's plan.

Each answer is saved the moment it's given (table profile), so it resumes where it stopped and never asks twice: the
next question is the first step that applies (its `when`) and has no answer yet, shown with a counter ("4 of 15").
A button press arrives as the button's data (channels read it like typed words). A typed answer is read against
every question still to come, not only this one: each one it answers is saved and skipped, confirmed in one line
("Got it: 5 days a week."). An answer code can't read is asked once more; a message that isn't an answer at all (a
question, a food log) goes to the agent and the question follows its reply. "Just give me the plan" fills the rest
with defaults, said in one line.

The race date is an inline calendar (‹ › change the month in place, past days can't be picked) or typed. Several
answers at once (devices, where they train) are ticked in place on the same message, then Done.

At the end, never without a goal: the program is built (a half marathon, with or without a date; hybrid adds
strength) or, without a template, weekly targets from a direction goal; or, when it can't be built as asked, what's
missing, plainly. The closing message is the plan, built in code (the model only words it): what shaped it, the
plan in numbers, week 1 day by day, a coach line, the two defaults not asked; [Looks right] [Change something].
After Looks right: the program goes live, Apple Watch now or later (when they picked it), then start today or
tomorrow.
"""
import calendar as calendar_mod
import re
from datetime import date, datetime, time, timedelta
from functools import lru_cache

import yaml

from core import bedtime as bedtime_mod
from core import db, users
from core.config import ROOT
from core.labels import clock
from core.replies import Button, Reply
from contextvars import ContextVar

FIXTURES: ContextVar[bool] = ContextVar("onboarding_fixtures", default=False)   # this message's data mode (the coach's)
NOW: ContextVar = ContextVar("onboarding_now", default=None)                     # and its time

ASKING, REVIEW, DONE, PENDING = "asking", "review", "done", "pending"   # pending: the admin restarted it
STARTING = "starting"          # set up: waiting for [Start today] [Start tomorrow]
APPLE = "apple"                # set up, Apple Watch picked: waiting for [Now] [Later]
START_TODAY, START_TOMORROW = "Start today", "Start tomorrow"
START_ASK = "When do you want to start?"
FIRST_PLAN = "Your first plan comes tomorrow at {time}."
LOOKS_RIGHT, CHANGE = "Looks right", "Change something"
APPLE_NOW, APPLE_LATER = "Now", "Later"


def apple_ask() -> str:
    """"Set up Apple Watch now or later?": the device's name from config/sources.yaml (no device name in code)."""
    from core import sources
    return f"Set up {sources.by_key('apple_watch')['name']} now or later?"
APPLE_LATER_TEXT = "Send /token whenever you're ready."
NOT_ANSWER = object()          # not an answer to the question (a question of theirs, a food log…): the agent's
UNCLEAR = object()             # an answer code couldn't read: asked once more
MAX_FREE_WORDS = 12            # their own words as an answer (a goal, an injury): at most this long, no "?"
# A message that reads like something else (a question, a log): the agent answers it, then the question again.
ELSEWHERE = re.compile(r"^\s*(what|whats|what's|how|when|why|where|who|can|could|should|is|are|do|does|did|will|"
                       r"i had|had|just had|ate|i ate|log|remember|plan|want)\b", re.I)
# A goal in their own words that a template covers.
@lru_cache(maxsize=1)
def personas() -> dict:
    """config/personas.yaml: each persona's label, builder and closing line, and the words that pick one."""
    return yaml.safe_load((ROOT / "config" / "personas.yaml").read_text())


def persona_of(text: str) -> str | None:
    """A typed goal -> a persona ("run a half in the spring" -> race, "get stronger" -> strength); None if none fits."""
    return next((key for key, words in personas()["words"].items() if re.search(words, text, re.I)), None)


def race_goal(text: str) -> str:
    """The race in their words: a marathon has no program yet (weekly targets and a note); anything else is the half."""
    return "marathon" if re.search(r"(?<!half )\bmarathon\b|42(\.2)? ?k|26\.2", text, re.I) and not \
        re.search(r"\bhalf\b", text, re.I) else "half_marathon"
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
AGAIN = "Sorry, I didn't catch that. "
NO_DATE_LINE = "No date yet, so let's start with running to stay fit. Tell me the date when you have one."
PICKING = "_picking"           # the ticks so far on a multi-select question
DONE_BUTTON = "Done"
CALENDAR = "cal:"              # a calendar press: "cal:2027-01" shows that month (in place)
MONTHS_AHEAD = 12
LEVEL_GOAL = {"new": "new", "some": "some", "regular": "regular", "regular_5": "regular"}   # the goal engine's words
DEFAULT_PACE = {"new": 8.1, "some": 7.5, "regular": 6.5}   # min per km (13:00, 12:00, 10:28 per mile): until runs show


@lru_cache(maxsize=1)
def settings() -> dict:
    return yaml.safe_load((ROOT / "config" / "onboarding.yaml").read_text())


def steps() -> list[dict]:
    return settings()["steps"]


def step_of(key: str) -> dict:
    return next(s for s in steps() if s["key"] == key)


def state(user) -> str | None:
    found = db.onboarding_state(user.id)
    return found["status"] if found else None


def active(user) -> bool:
    return state(user) in (ASKING, REVIEW, STARTING, APPLE)


# --- which question is next ---------------------------------------------------------------------------------------

def applies(step: dict, answers: dict) -> bool:
    """`when: {goal: [half_marathon, hybrid]}` = asked only for those answers; `{work_hours: {not: [none]}}` = asked
    unless that answer was given."""
    for key, rule in (step.get("when") or {}).items():
        value = answers.get(key)
        if isinstance(rule, dict):
            if value is None or value in rule.get("not", []):      # asked only once that answer is in, and not one of these
                return False
        elif value not in rule:
            return False
    return True


def next_step(answers: dict) -> dict | None:
    return next((s for s in steps() if s["key"] not in answers and applies(s, answers)), None)


def _counted(step: dict, answers: dict) -> bool:
    """A question counts toward the total when it applies, or when it depends only on questions not answered yet
    that count themselves (the race date before the goal is picked), so the total doesn't jump as they answer.
    Questions behind a flag code sets (the time zone when a lookup fails) count only once they apply."""
    if applies(step, answers):
        return True
    keys = list((step.get("when") or {}).keys())
    known = {s["key"]: s for s in steps()}
    if not keys or not all(k in known and k not in answers and "default" in known[k] and _counted(known[k], answers)
                           for k in keys):
        return False
    assumed = {**answers, **{k: known[k]["default"] for k in keys}}     # their likely answer: the question's default
    return applies(step, assumed)


def counter(step: dict, answers: dict) -> str:
    """"4 of 15": this question's place among the ones that apply to them."""
    ours = [s for s in steps() if _counted(s, answers) or s["key"] == step["key"]]
    return f"{ours.index(step) + 1} of {len(ours)}"


def _today(user) -> date:
    from core.day import day_of
    return day_of(user, datetime.now(user.tz))


def ask(step: dict, prefix: str = "", user=None, today: date | None = None, edit: bool = False) -> Reply:
    """The question with its counter and buttons: a calendar for the race date, ticks for several answers."""
    answers = db.profile_answers(user.id) if user else {}
    text = f"{prefix}{counter(step, answers)}\n{step['ask']}"
    if step["kind"] == "date":
        today = today or (_today(user) if user else date.today())
        return Reply(text, calendar(today, today.replace(day=1)), edit=edit)
    if step["kind"] == "multi":
        return Reply(text, _ticks(step, answers.get(PICKING) or []), edit=edit)
    if step["key"] == "weekly_miles" and user:                     # their last 4 weeks, when there are any
        avg = _recent_miles(user)
        if avg:
            near = sorted({max(2, round(avg * 0.75)), round(avg * 1.25)} - {round(avg)})
            return Reply(f"{prefix}{counter(step, answers)}\nYou've averaged {round(avg)} mi a week. Keep that?",
                         (Button(f"Keep {round(avg)} mi", f"{round(avg)} mi"),
                          *(Button(f"{n} mi", f"{n} mi") for n in near)), edit=edit)
    return Reply(text, tuple(Button(label, label) for label in (step.get("buttons") or {})), edit=edit)


def _recent_miles(user) -> float | None:
    """Their average miles a week over the last 4 weeks of recorded runs (None without any)."""
    try:
        from modules.goals import service, signals
        now = NOW.get() or datetime.now(user.tz)
        day = now.date()
        sig = service.signals_for(user, FIXTURES.get(), day - timedelta(days=28), day, now)
        t = service.template_for("half marathon")
        kinds = sorted({k for d in t.disciplines.values() if d.measure == "km" for k in d.kinds})
        km = sum(r.get("distance_km") or 0 for r in signals.runs(sig, kinds, day - timedelta(days=28), day))
    except Exception:
        return None
    return round(km / 4 / 1.609344, 1) if km else None


# --- the race date: an inline calendar ---------------------------------------------------------------------------

def _month(d: date, delta: int) -> date:
    m = d.month - 1 + delta
    return date(d.year + m // 12, m % 12 + 1, 1)


def calendar(today: date, month: date) -> tuple[Button, ...]:
    """A month grid: ‹ month › on top (in place), the weekdays, the days (past ones can't be picked: "·"), then
    [No date yet]. A day's press is its date."""
    first, last = today.replace(day=1), _month(today.replace(day=1), MONTHS_AHEAD)
    month = min(max(month, first), last)
    here = f"{CALENDAR}{month:%Y-%m}"                  # a press that changes nothing (a past day, a blank)
    prev, nxt = _month(month, -1), _month(month, 1)
    rows = [Button("‹" if month > first else "·", f"{CALENDAR}{prev:%Y-%m}" if month > first else here, "nav"),
            Button(f"{month:%B %Y}", here, "nav"),
            Button("›" if month < last else "·", f"{CALENDAR}{nxt:%Y-%m}" if month < last else here, "nav")]
    rows += [Button(d, here, "days") for d in ("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")]
    for i, week in enumerate(calendar_mod.Calendar(0).monthdatescalendar(month.year, month.month)):
        for d in week:
            pickable = d.month == month.month and d > today
            rows.append(Button(str(d.day) if pickable else "·", d.isoformat() if pickable else here, f"w{i}"))
    no_date = next((label for label, v in (step_of("event_date").get("buttons") or {}).items() if v == "none"), None)
    if no_date:
        rows.append(Button(no_date, no_date, "none"))
    return tuple(rows)


# --- several answers on one question: ticked in place ------------------------------------------------------------

def _ticks(step: dict, picked: list) -> tuple[Button, ...]:
    """Two to a row, ✓ on the ones picked, and Done alone on the last row (full width)."""
    out = []
    for i, (label, value) in enumerate(step["buttons"].items()):
        out.append(Button(f"✓ {label}" if value in picked else label, label, f"r{i // 2}"))
    out.append(Button(DONE_BUTTON, DONE_BUTTON, "done"))
    return tuple(out)


# --- reading an answer ---------------------------------------------------------------------------------------------

def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9:+]+", " ", text.lower().replace("–", "-").replace("✓", "")).strip()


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
    m = re.search(r"(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)\s*(?:-|–|to|until|till)\s*(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)",
                  text, re.I)
    if not m:
        return None
    start, end = _clock(m.group(1)), _clock(m.group(2))
    if not start or not end:
        return None
    if start.hour < 6 and not re.search(r"am", m.group(1), re.I):           # "1-9": afternoon shift
        start = time(start.hour + 12, start.minute)
    if end <= start and end.hour < 12:
        end = time(end.hour + 12, end.minute)
    return f"{start:%H:%M}-{end:%H:%M}" if end > start else None


DAY_SPAN = re.compile(r"\b(mon|tue|wed|thu|fri|sat|sun)\w*\s*(?:-|–|to|through|thru)\s*(mon|tue|wed|thu|fri|sat|sun)\w*",
                      re.I)


def _days(text: str) -> list[str] | None:
    """"Mon Tue Thu", "monday to friday", "mon-fri", "weekdays" -> ["mon", "tue", ...]."""
    if re.search(r"\bweekdays\b", text, re.I):
        return DAY_KEYS[:5]
    span = DAY_SPAN.search(text)
    if span:
        a, b = DAY_KEYS.index(span.group(1).lower()), DAY_KEYS.index(span.group(2).lower())
        return [DAY_KEYS[i % 7] for i in range(a, a + (b - a) % 7 + 1)]
    return [key for key in DAY_KEYS if re.search(rf"\b{key}", text, re.I)] or None


def _work(text: str):
    """"Sun–Thu 8–4", "mon-fri 09:00-17:00", "9 to 5" -> {"days", "hours"}; "varies" / "none" kept."""
    if re.search(r"\b(varies|shifts?|irregular|depends)\b", text, re.I):
        return "varies"
    if re.search(r"\b(not working|don'?t work|retired|unemployed|student|no work)\b", text, re.I):
        return "none"
    days = _days(text)
    rest = DAY_SPAN.sub(" ", text)
    rest = re.sub(r"\b(mon|tue|wed|thu|fri|sat|sun)\w*\b|\bweekdays\b", " ", rest, flags=re.I)
    hours = _hours(rest)
    if not hours:
        return None
    return {"days": days or DAY_KEYS[:5], "hours": hours}


FOOD = re.compile(r"\b(vegetarian|vegan|pescatarian|eat|eats|food|diet|meat|pork|beef|fish|dairy|lactose|gluten|nut|"
                  r"allerg\w*|keto|halal|kosher|paleo|egg|eggs)\b", re.I)
BODY = re.compile(r"\b(knee|ankle|back|hip|shoulder|achilles|shin|foot|feet|plantar|hamstring|calf|neck|wrist|elbow|"
                  r"injur\w*|pain|surgery|sprain\w*|tendon\w*|asthma|heart|pregnan\w*|it band)\b", re.I)
DIET_WORDS = {"vegan": "vegan", "vegetarian": "vegetarian", "pescatarian": "pescatarian"}


def _notes(text: str):
    """Injuries and food in one answer -> {"limits", "diet"} ("none" for either one not mentioned)."""
    if re.fullmatch(r"\s*(nothing|none|no|nope|nah|all good|no restrictions)\W*", text, re.I):
        return {"limits": "none", "diet": "none"}
    clauses = [c.strip() for c in re.split(r"[,;.]|\band\b|\balso\b", text) if c.strip()]
    food = [c for c in clauses if FOOD.search(c)]
    body = [c for c in clauses if BODY.search(c) and c not in food]
    if not food and not body:
        return None
    diet = next((v for k, v in DIET_WORDS.items() if any(re.search(rf"\b{k}\b", c, re.I) for c in food)), None) \
        or (", ".join(food) if food else "none")
    return {"limits": ", ".join(body) if body else "none", "diet": diet}


def _date(text: str, today: date):
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text.strip()):
        found = date.fromisoformat(text.strip())
    else:
        from core.timeparse import resolve_dates
        found = resolve_dates(text, None, today)[0] if re.search(
            r"\d|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec", text, re.I) and resolve_dates(text, None, today) \
            else None
    return found.isoformat() if found and found > today else None


def parse(step: dict, text: str, today: date):
    """The value for this step from their words, UNCLEAR, or NOT_ANSWER."""
    pressed = _button(step, text)
    if pressed is not None:
        return _past(pressed, today) if step["kind"] == "past_date" else pressed
    kind, low, high = step["kind"], *(step.get("range") or [None, None])
    words = len(text.split())
    elsewhere = "?" in text or words > MAX_FREE_WORDS or bool(ELSEWHERE.search(text))
    unread = NOT_ANSWER if elsewhere or (words > 6 and kind not in ("choice_or_text", "notes", "work")) else UNCLEAR
    if kind == "choice_or_text":
        if unread is NOT_ANSWER:
            return NOT_ANSWER
        if step["key"] == "persona":         # their own words -> a persona ("run a half in the spring" -> race)
            return persona_of(text) or "other"
        return text.strip()
    if kind == "number":
        m = re.search(r"\b(\d{1,2})\b", text)
        value = int(m.group(1)) if m else None
    elif kind == "minutes":
        value = _minutes(text)
    elif kind == "date":
        value = _date(text, today)
    elif kind == "weekday":
        value = next((d for d in WEEKDAYS if re.search(rf"\b{d[:3]}", text, re.I)), None)
    elif kind == "zip":
        from core import places
        m = re.fullmatch(r"\s*(\d{5})(?:-\d{4})?\s*", text)
        value = m.group(1) if m and places.known(m.group(1)) else None
    elif kind == "work":
        value = _work(text)
    elif kind == "notes":
        value = None if elsewhere else _notes(text)
    elif kind == "past_date":
        value = _past(text, today)
    elif kind == "distance":
        value = _miles(text)
    elif kind == "time":
        found = _clock(text)
        value = f"{found:%H:%M}" if found else None
    elif kind == "bedtime":
        from modules.training.window import read_bedtime
        found = read_bedtime(text)
        value = f"{found:%H:%M}" if found else None
    elif step["key"] == "level":
        value = _level(text)
    else:            # choice: only a button's words
        value = None
    if value is None:
        return unread
    if isinstance(value, int) and low is not None and not low <= value <= high:
        return UNCLEAR
    return value


def _miles(text: str) -> float | None:
    """"15", "15 mi", "a 15-mile week", "keep 15 mi", "24 km" -> miles (km converted)."""
    m = re.search(r"(\d+(?:\.\d+)?)\s*(km|k|kilomet\w*)?\b", text, re.I)
    if not m:
        return None
    n = float(m.group(1))
    return round(n / 1.609344, 1) if m.group(2) else n


def _past(text: str, today: date) -> str | None:
    """A race day lately: a button ("weekend_2" = the Sunday two weekends back) or their words ("Nov 29", "2 weeks
    ago", "last Sunday"); within the last 5 weeks."""
    m = re.fullmatch(r"\s*weekend_(\d)\s*", text)
    if m:
        sunday = today - timedelta(days=(today.weekday() + 1) % 7)
        return (sunday - timedelta(days=7 * (int(m.group(1)) - 1))).isoformat()
    m = re.search(r"\b(\d|one|two|three|four|five)\s+weeks?\s+ago\b", text, re.I)
    if m:
        n = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}.get(m.group(1).lower()) or int(m.group(1))
        return (today - timedelta(days=7 * n)).isoformat()
    if re.search(r"\blast week(end)?\b", text, re.I):
        return (today - timedelta(days=7)).isoformat()
    from core.timeparse import resolve_past_day
    found = resolve_past_day(text, today)
    return found.isoformat() if found and today - timedelta(days=35) <= found <= today else None


RACE_KM = {"marathon": 42.2, "ultra": 50.0, "half": 21.1, "10k": 10.0, "10 k": 10.0, "5k": 5.0, "5 k": 5.0}


def _level(text: str) -> str | None:
    """"How often do you train now?": "not yet", "twice a week", "3 days", "5 days a week"."""
    if re.search(r"\b(not yet|never|don'?t|haven'?t|none|zero|no)\b", text, re.I):
        return "new"
    m = re.search(r"\b([0-7])\b|\b(once|twice)\b", text, re.I)
    if not m:
        return None
    n = int(m.group(1)) if m.group(1) else {"once": 1, "twice": 2}[m.group(2).lower()]
    return "new" if n == 0 else "some" if n <= 2 else "regular" if n <= 4 else "regular_5"


# --- a typed reply, read against every question still to come ----------------------------------------------------

def _first(pattern: str, text: str):
    return re.search(pattern, text, re.I)


def extract_all(text: str, answers: dict, today: date, current: str | None = None, changing: bool = False) -> dict:
    """{key: value} for every question still to come that their words answer, by cue words ("5 days a week", "long
    run on Sundays", "bed at 10:30", "up at 6", "mornings", a ZIP, "vegetarian", "bad knee", "gym and outdoors",
    "I wear an Oura", "race on Mar 1"). A question to them is never read this way."""
    if "?" in text or ELSEWHERE.search(text):
        return {}
    found: dict = {}
    if m := _first(r"\b([1-7])\s*(?:x|times|days?)\s*(?:a|per|/|each)?\s*week\b|\b([1-7])\s*days\b", text):
        found["days_per_week"] = int(m.group(1) or m.group(2))
        if current == "level":         # "5 days a week" to "How often do you train now?" answers both
            found["level"] = _level(m.group(0))
    if m := _first(r"\brun(?:ning)?\s+([1-6])\s*(?:days?|times)|\b([1-6])\s*runs?\s*(?:a|per)\s*week", text):
        found["run_days"] = int(m.group(1) or m.group(2))
    if m := _first(r"\b(\d{1,3}(?:\.\d)?)\s*(mi|miles|km|k)\s*(?:a|per|/)\s*week", text):
        found["weekly_miles"] = _miles(m.group(0))
    if m := _first(r"\blift(?:ing)?\s+([1-5])\s*(?:days?|times)", text):
        found["lift_days"] = int(m.group(1))
    if m := _first(r"\b(\d{2,3})\s*(?:min|mins|minutes)\b(?![^.,]*\blong\b)|\b(an? hour|hour and a half)\b"
                   r"(?=[^.,]*\b(session|workout|a day|each)\b)", text):
        found["minutes_per_session"] = _minutes(m.group(0))
    if m := _first(r"\blong (?:run|day|session)s?\b[^.,]*?\b(mon|tue|wed|thu|fri|sat|sun)\w*|"
                   r"\b(mon|tue|wed|thu|fri|sat|sun)\w*\s+long\b", text):
        day = (m.group(1) or m.group(2)).lower()
        found["long_session_day"] = next(d for d in WEEKDAYS if d.startswith(day))
    if m := _first(r"\b(?:race|half|marathon|event)\b[^.,]*?\b(?:on|is|in)\s+([a-z]{3,9}\.? \d{1,2}|\d{1,2}/\d{1,2})",
                   text):
        value = _date(m.group(1), today)
        if value:
            found["event_date"] = value
    if m := _first(r"\b(?:bed|sleep)\w*\s*(?:at|around|by|about)?\s*(\d{1,2}(?::\d{2})?\s*(?:am|pm)?|midnight)", text):
        from modules.training.window import read_bedtime
        bt = read_bedtime(m.group(1))
        if bt:
            found["bedtime"] = f"{bt:%H:%M}"
    if m := _first(r"\b(?:wake|woke|get up|i'?m up|up)\w*\s*(?:at|around|by|about)\s*(\d{1,2}(?::\d{2})?\s*(?:am)?)",
                   text):
        wake = _clock(m.group(1))
        if wake:
            found["wake_time"] = f"{wake:%H:%M}"
    if m := _first(r"\b(mornings?|before work|early)\b|\b(lunch|midday|noon)\b|\b(evenings?|after work|nights?)\b",
                   text):
        found["preferred_time"] = "morning" if m.group(1) else "lunch" if m.group(2) else "evening"
    if m := re.search(r"(?<!\d)(\d{5})(?!\d)", text):
        from core import places
        if places.known(m.group(1)):
            found["zip"] = m.group(1)
    if _first(r"\bwork\w*\b", text) or current == "work":
        work = _work(text)
        if work:
            found["work"] = work
    places_ = [v for word, v in (("gym", "gym"), ("home", "home"), ("outdoors|outside|roads?|trails?|park", "outdoors"),
                                 ("treadmill", "treadmill")) if _first(rf"\b({word})\b", text)]
    if places_ and (current == "places" or _first(r"\b(train|run|work out|lift)\b", text)):
        found["places"] = places_
    notes = _notes(text) if (FOOD.search(text) or BODY.search(text)) else None
    if notes:
        found["notes"] = notes
    if m := _first(r"\b(ran|raced|did|finished|completed)\b[^.?!]*?\b(ultra|half(?: marathon)?|marathon|"
                   r"10\s?k|5\s?k)\b", text):
        word = m.group(2).lower()
        found["recent_race"] = RACE_KM["half" if word.startswith("half") else word.replace(" ", "")]
        when = _past(text, today)
        if when:
            found["recent_race_date"] = when
    if m := _first(r"\b(?:under|sub|in|break|target(?: time)?(?: of)?|goal(?: time)?(?: of)?)\s*(\d):(\d{2})\b", text):
        found["target_time"] = int(m.group(1)) * 60 + int(m.group(2))
    off = re.findall(r"\b(mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?s?\s+off\b|"
                     r"\bno (?:training|workouts?|runs?) on (mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?s?\b",
                     text, re.I)
    if off:
        found["rest_days"] = [next(d for d in WEEKDAYS if d.startswith((a or b).lower()[:3])) for a, b in off]
    named = [v for label, v in step_of("devices")["buttons"].items() if v not in ("none",)
             and re.search(rf"\b{re.escape(label.split('/')[0])}\b", text, re.I)]
    if named and (current == "devices" or _first(r"\b(wear|use|have|track|got)\b", text)):
        found["devices"] = named
    return {k: v for k, v in found.items() if v is not None and (changing or k not in answers)
            and (k in ALWAYS_READ or applies(step_of(k), {**answers, **found}))}


# Read from their words whatever was asked: a race they mention at any level, a target time (not a question of its
# own: "half marathon under 1:50").
ALWAYS_READ = {"recent_race", "recent_race_date", "target_time", "rest_days"}


SAID = {"days_per_week": lambda v: f"{v} days a week", "minutes_per_session": lambda v: f"{v}-min sessions",
        "long_session_day": lambda v: f"long run on {v.title()}s", "event_date": lambda v: f"race on {_day_label(v)}",
        "bedtime": lambda v: f"bed around {clock(v)}", "wake_time": lambda v: f"up at {clock(v)}",
        "preferred_time": lambda v: f"training at {v}" if v == "lunch" else f"training in the {v}",
        "zip": lambda v: f"ZIP {v}", "level": lambda v: {"new": "new to training", "some": "training 1–2 days now",
                                                         "regular": "training 3–4 days now",
                                                         "regular_5": "training 5+ days now"}[v],
        "work": lambda v: _work_words(v), "notes": lambda v: _notes_words(v), "places": lambda v: " and ".join(v),
        "devices": lambda v: ", ".join(_device_label(d) for d in v) or "no device",
        "goal": lambda v: {"half_marathon": "a half marathon", "hybrid": "a half marathon plus strength",
                           "marathon": "a marathon", "strength": "getting stronger"}.get(v, v),
        "recent_race": lambda v: "no race lately" if v == "none" else f"a {_race_words(v)} lately",
        "recent_race_date": lambda v: f"raced on {_day_label(v)}",
        "target_time": lambda v: f"aiming for {int(v) // 60}:{int(v) % 60:02d}",
        "rest_days": lambda v: " and ".join(f"{d.title()}s" for d in v) + " off",
        "persona": lambda v: personas()["personas"].get(v, {}).get("label", v).lower(),
        "run_days": lambda v: f"running {v} days a week", "weekly_miles": lambda v: f"about {v:g} mi a week",
        "focus": lambda v: {"consistent": "staying consistent", "faster": "getting faster", "longer": "running longer",
                            "stronger": "feeling stronger"}.get(v, v),
        "long_cap": lambda v: f"a long run up to {v:g} mi", "lift_days": lambda v: f"lifting {v} days a week",
        "strength_focus": lambda v: {"overall": "overall strength", "upper": "upper body", "lower": "lower body",
                                     "muscle": "building muscle"}.get(v, v),
        "easy_runs": lambda v: "easy runs too" if v == "yes" else "no runs"}


def _race_words(km) -> str:
    km = float(km)
    return "marathon" if km >= 42 else "half marathon" if km >= 21 else f"{km:g}K race"


def _day_label(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d:%b} {d.day}"


def _device_label(value: str) -> str:
    return next(label for label, v in step_of("devices")["buttons"].items() if v == value)


def _work_words(v) -> str:
    if v in ("varies", "none"):
        return "work hours vary" if v == "varies" else "not working"
    days = v["days"]
    span = "Mon–Fri" if days == DAY_KEYS[:5] else ", ".join(d.title() for d in days)
    return f"work {span} {'–'.join(clock(x) for x in v['hours'].split('-'))}"


def _notes_words(v) -> str:
    parts = ([f"planning around {v['limits']}"] if v["limits"] != "none" else []) + \
        ([v["diet"]] if v["diet"] != "none" else [])
    return " and ".join(parts) or "nothing to plan around"


def got_it(found: dict) -> str:
    """"Got it: 5 days a week, long run on Sundays." for what a typed reply answered."""
    return "Got it: " + ", ".join(SAID[k](v) for k, v in found.items() if k in SAID) + "."


# --- saving: the answer, and what it sets for the rest of the coach --------------------------------------------------

def apply(user, key: str, value) -> None:
    """Settings other parts read, set from an answer."""
    if key == "persona":                               # the goal the plan builders read
        current = db.profile_answers(user.id).get("goal")
        goal = (current if current in ("half_marathon", "marathon") else "half_marathon") if value == "race" else value
        db.set_profile(user.id, "goal", goal, "code")
        return
    if key in ("weekly_miles", "long_cap") and value is not None:
        db.set_profile(user.id, "weekly_km" if key == "weekly_miles" else "long_cap_km",
                       round(float(value) * 1.609344, 1), "code")
        return
    if key == "bedtime" and value:
        bedtime_mod.save(user, time.fromisoformat(value))
    elif key == "devices":
        from core import sources
        picked = [d for d in value if d != "none"]
        users.update_rules(user, {"devices": picked})
        known = [d for d in picked if (sources.by_key(d) or {}).get("connection") not in (None, "none")]
        db.set_setting(user.id, "wearable", known[0] if known else "none")
    elif key == "caffeine_tips":
        users.update_rules(user, {"caffeine_tips": bool(value)})
    elif key == "rest_days":
        users.update_rules(user, {"rest_days": list(value)})
    elif key in ("wake_time", "preferred_time"):
        users.update_rules(user, {"schedule": {key: value}})
    elif key == "work":
        hours = value if value in ("varies", "none") else value["hours"]
        days = None if value in ("varies", "none") else value["days"]
        users.update_rules(user, {"schedule": {"work_hours": hours, "workdays": days}})
        db.set_profile(user.id, "work_hours", hours, "code")
        if days:
            db.set_profile(user.id, "workdays", days, "code")
    elif key == "notes":
        db.set_profile(user.id, "limits", value["limits"], "code")
        db.set_profile(user.id, "diet", value["diet"], "code")
    elif key == "places":
        equipment = "gym" if "gym" in value else "home" if "home" in value else "none"
        surface = "both" if {"outdoors", "treadmill"} <= set(value) else "treadmill" if "treadmill" in value \
            else "outdoors"
        db.set_profile(user.id, "equipment", equipment, "code")
        db.set_profile(user.id, "run_surface", surface, "code")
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
    if key == "work" and isinstance(value, str) and value not in ("varies", "none"):
        value = _work(value)                         # a button's or the default's "mon-fri 09:00-17:00"
    elif key == "notes" and isinstance(value, str):
        value = _notes(value) or {"limits": value, "diet": "none"}
    db.set_profile(user.id, key, value, source, now)
    apply(users.get(user.id), key, value)


# --- the conversation ------------------------------------------------------------------------------------------------

def start(user, now: datetime, intro: str = "", use_fixtures: bool = False) -> Reply:
    db.set_onboarding(user.id, ASKING, now)
    step = next_step(db.profile_answers(user.id))
    return ask(step, f"{intro}\n\n" if intro else "", user, now.date()) if step else \
        plan_message(user, now, use_fixtures)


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


def handle(user, text: str, now: datetime, use_fixtures: bool = False) -> Reply | None:
    """Their message while onboarding is open: the next question, the plan, or None (not an answer: the agent
    answers it, and coach.py adds the question after its reply)."""
    if state(user) == REVIEW:
        return _review(user, text, now, use_fixtures)
    if state(user) == APPLE:
        return _apple(user, text, now, use_fixtures)
    if state(user) == STARTING:
        return _start_when(user, text, now, use_fixtures)
    FIXTURES.set(use_fixtures)
    NOW.set(now)
    answers = db.profile_answers(user.id)
    step = next_step(answers)
    if step is None:
        return plan_message(user, now, use_fixtures)
    today = now.date()
    if step["key"] == "event_date" and re.search(r"\b(no date|not sure|don'?t know|no race|none yet|not yet)\b",
                                                 text, re.I):
        save(user, "persona", "fit", now)              # no undated race plans: running to stay fit until a date comes
        nxt = next_step(db.profile_answers(user.id))
        return ask(nxt, NO_DATE_LINE + "\n\n", user, today)
    if re.search(settings()["just_the_plan"], text, re.I):
        db.set_profile(user.id, "_defaults", True, "user", now)       # the rest too, after any question asked now
        assumed = _defaults(user, now)
        nxt = next_step(db.profile_answers(user.id))
        said = f"I'll assume {', '.join(assumed)}. You can change anything later." if assumed else \
            "I'll use sensible defaults. You can change anything later."
        return ask(nxt, f"{said}\n\n", user, today) if nxt else plan_message(user, now, use_fixtures, said)
    if step["kind"] == "date" and text.startswith(CALENDAR):          # ‹ › : another month, in place
        month = date.fromisoformat(text[len(CALENDAR):] + "-01")
        return Reply(f"{counter(step, answers)}\n{step['ask']}", calendar(today, month), edit=True)
    if step["kind"] == "multi":
        return _multi(user, step, text, now, use_fixtures)
    value = parse(step, text, today)
    pressed = _button(step, text) is not None or step["kind"] == "date" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", text)
    if step["key"] == "persona" and not pressed and value not in (NOT_ANSWER, UNCLEAR):
        if value == "race":
            db.set_profile(user.id, "goal", race_goal(text), "code", now)   # a marathon: targets until a program exists
        db.set_profile(user.id, "goal_text", text.strip()[:80], "code", now)
    found = {} if pressed else extract_all(text, answers, today, step["key"])
    if value in (NOT_ANSWER, UNCLEAR) and step["key"] in found:
        value = found[step["key"]]
    found.pop(step["key"], None)
    if value in (NOT_ANSWER, UNCLEAR) and found:
        return _saved_many(user, found, now, use_fixtures)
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
            return ask(nxt, "No problem, I'll skip that one for now.\n\n", user, today) if nxt else \
                plan_message(user, now, use_fixtures)
        db.set_onboarding(user.id, ASKING, now, retries + 1)
        return ask(step, AGAIN, user, today)
    return _saved_many(user, {step["key"]: value, **found}, now, use_fixtures, confirm=bool(found))


def _saved_many(user, found: dict, now: datetime, use_fixtures: bool, confirm: bool = True) -> Reply:
    """Save every answer read (each one sets what it sets), say so in one line, then the next question."""
    for key, value in found.items():
        save(user, key, value, now)
    db.set_onboarding(user.id, ASKING, now)
    if db.profile_answers(user.id).get("_defaults"):
        _defaults(user, now)
    nxt = next_step(db.profile_answers(user.id))
    said = f"{got_it(found)}\n\n" if confirm else ""
    return ask(nxt, said, user, now.date()) if nxt else plan_message(user, now, use_fixtures, said.strip())


def _multi(user, step: dict, text: str, now: datetime, use_fixtures: bool) -> Reply | None:
    """Several answers to one question: each press ticks (or unticks) one on the same message; Done or None ends
    it; typed names all at once end it too."""
    buttons = step["buttons"]
    answers = db.profile_answers(user.id)
    picked = list(answers.get(PICKING) or [])
    pressed = "done" if _norm(text) == _norm(DONE_BUTTON) else _button(step, text)
    if pressed is None:
        found = extract_all(text, answers, now.date(), step["key"])
        named = found.pop(step["key"], None)
        if named is None and re.search(r"\b(none|nothing|no|nope)\b", text, re.I):
            named = []
        if named is None:
            if found:
                return _saved_many(user, found, now, use_fixtures)
            return None if ELSEWHERE.search(text) or "?" in text else ask(step, AGAIN, user)
        db.set_profile(user.id, PICKING, None, "user", now)
        return _saved_many(user, {step["key"]: named, **found}, now, use_fixtures)
    if pressed not in ("done", "none"):
        picked = [p for p in picked if p != pressed] if pressed in picked else picked + [pressed]
        db.set_profile(user.id, PICKING, picked, "user", now)
        return ask(step, "", user, edit=True)
    chosen = [] if pressed == "none" else picked
    db.set_profile(user.id, PICKING, None, "user", now)
    if pressed == "done" and not chosen and "default" in step:
        chosen = step["default"]
    return _saved_many(user, {step["key"]: chosen}, now, use_fixtures, confirm=False)


def apple_guide_url() -> str | None:
    """None until config/public.yaml has an address: no broken link is sent."""
    from core import public
    return public.guide_url()


def question_now(user) -> Reply | None:
    """The open question (to repeat after the agent answered something else), or None."""
    if state(user) == STARTING:
        return Reply(START_ASK, (Button(START_TODAY, START_TODAY), Button(START_TOMORROW, START_TOMORROW)))
    if state(user) == APPLE:
        return Reply(apple_ask(), (Button(APPLE_NOW, APPLE_NOW), Button(APPLE_LATER, APPLE_LATER)))
    if state(user) == REVIEW:
        goal = db.current_goal(user.id)
        if goal and goal["status"] != "proposed" and goal["status"] != "active":    # nothing to accept yet
            return Reply(CHANGE_ASK, (Button(CHANGE, CHANGE),))
        return Reply(REVIEW_ASK, REVIEW_BUTTONS)
    step = next_step(db.profile_answers(user.id)) if state(user) == ASKING else None
    return ask(step, "", user) if step else None


# --- the end: the coach's plan (code-built, worded by the model) ---------------------------------------------------

REVIEW_ASK = "Does that look right?"
REVIEW_BUTTONS = (Button(LOOKS_RIGHT, LOOKS_RIGHT), Button(CHANGE, CHANGE))
CHANGE_ASK = 'What should I change? Say it like "long run Sunday", "bedtime 10:30" or "4 days a week".'
DONE_TEXT = "You're set. I'll send your plan for the day each morning, and you can message me any time."
DEFAULTS_LINE = "I'll add caffeine timing tips; tell me anytime if you'd rather not have them."
CLOSE = "We'll build it week by week, and I'll adjust as we go. Let's get you to that start line."
CLOSE_NO_DATE = "Tell me your race date when you have one and I'll fit the plan to it."
GOALS = {"half_marathon": "a half marathon", "strength": "getting stronger", "hybrid": "a half marathon plus strength",
         "marathon": "a marathon", "other": "your goal"}
RACE_GOALS = ("half_marathon", "hybrid")
FIRST_WEEKS = 4


def _set_defaults_not_asked(user, now: datetime) -> None:
    for key, value in settings()["defaults_not_asked"].items():
        db.set_profile(user.id, key, value, "default", now)
        apply(users.get(user.id), key, value)


def _remember_notes(user, a: dict) -> None:
    """Diet and limits become saved facts (once: a second onboarding doesn't repeat them)."""
    from core import memory
    have = {f["text"] for f in memory.facts(user)}
    if a.get("diet") not in (None, "none"):
        diet = {"vegetarian": "Vegetarian", "vegan": "Vegan", "pescatarian": "Pescatarian"}.get(a["diet"], a["diet"])
        if diet not in have:
            memory.remember(user, diet, "diet")
    if a.get("limits") not in (None, "none"):
        fact = f"Injury or limit to plan around: {a['limits']}"
        if fact not in have:
            memory.remember(user, fact, "context")


def plan_message(user, now: datetime, use_fixtures: bool = False, said: str = "") -> Reply:
    """The goal, built (a program for a race goal, dated or not; weekly targets otherwise), and the plan in one
    message: [Looks right] [Change something]. When it can't be built as asked: what's missing, plainly."""
    from core.day import day_of
    user = users.get(user.id)
    a = db.profile_answers(user.id)
    _set_defaults_not_asked(user, now)
    _remember_notes(user, a)
    db.set_onboarding(user.id, REVIEW, now)
    day = day_of(user, now)
    if "goals" not in user.enabled_modules:
        return Reply("\n\n".join(x for x in (said, DONE_TEXT) if x), REVIEW_BUTTONS)
    builder = builder_of(a)
    if builder in ("race", "steady"):
        built = (_build_program if builder == "race" else _build_steady)(user, a, day, now, use_fixtures)
        if isinstance(built, str):       # it doesn't fit as asked: what's missing, plainly (and they change it)
            why, fixes = _missing(built, user, day, now, use_fixtures)
            return Reply("\n\n".join(x for x in (said, why) if x), fixes)
        facts = (_program_facts if builder == "race" else _steady_facts)(user, a, built, day, now, use_fixtures)
    else:
        facts = _targets_facts(user, a, day, now, use_fixtures)
    code_text = plan_text(facts)
    head, _, tail = code_text.partition(BLOCK)
    text = _worded(head.rstrip("\n"), facts)            # the model words what's above the block; the rest is code's
    if facts.get("block"):
        text = f"{text}\n{facts['block']}{tail}"
    elif tail:
        text = f"{text}{tail}"
    return Reply("\n\n".join(x for x in (said, text) if x), REVIEW_BUTTONS)


def persona(a: dict) -> str:
    """Their persona; answers from before personas map over (a half or hybrid goal = a race; get stronger = strength)."""
    if a.get("persona"):
        return a["persona"]
    return {"half_marathon": "race", "hybrid": "race", "marathon": "race", "strength": "strength"}.get(a.get("goal"),
                                                                                                      "other")


def builder_of(a: dict) -> str:
    """race (a dated program; a marathon has no template yet: targets), steady, or targets (config/personas.yaml)."""
    p = persona(a)
    builder = personas()["personas"].get(p, {}).get("builder", "targets")
    if builder == "race" and a.get("goal") == "marathon":
        return "targets"
    return builder


STEADY_ANSWERS = ("run_days", "weekly_km", "focus", "long_cap_km", "lift_days", "strength_focus", "easy_runs",
                  "minutes_per_session", "equipment", "persona")


def _build_steady(user, a: dict, day: date, now: datetime, use_fixtures: bool):
    """A steady plan (run to stay fit, run + lift, get stronger, new to exercise: modules/goals/steady.py), proposed
    from these answers. (goal, template, days, profile, short) or why it can't be built as asked."""
    from modules.goals import service, steady
    db.end_goals(user.id)
    p = persona(a)
    goal = db.add_goal(user.id, steady.TITLES.get(p, "Your plan"), steady.NAME, None, "setting_up")
    for key in STEADY_ANSWERS:
        if a.get(key) is not None:
            db.set_goal_answer(goal["id"], key, a[key], "user")
    db.set_goal_answer(goal["id"], "persona", p, "user")
    lifts = int(a.get("lift_days") or 0) if p == "strength" else (2 if p == "both" or a.get("focus") == "stronger"
                                                                  else 0)
    runs = (2 if a.get("easy_runs") == "yes" else 0) if p == "strength" else \
        int(a.get("days_per_week") or 3) if p == "new" else int(a.get("run_days") or 3)
    db.set_goal_answer(goal["id"], "days_per_week", min(6, runs + lifts) if p != "new" else runs, "user")
    db.set_goal_answer(goal["id"], "long_session_day", a.get("long_session_day") or "sunday", "user")
    db.set_goal_answer(goal["id"], "level", "new" if p == "new" else "some", "user")
    db.set_goal_answer(goal["id"], "limits", "none" if a.get("limits") in (None, "none") else "saved", "user")
    t = service.template_of(db.get_goal(goal["id"]))
    sig = service.signals_for(user, use_fixtures, day - timedelta(days=service.PROFILE_DAYS), day, now)
    service.refresh_data_answers(db.get_goal(goal["id"]), t, sig, day + timedelta(days=1))
    if service.answers(db.get_goal(goal["id"])).get("easy_pace") is None:
        db.set_goal_answer(goal["id"], "easy_pace", DEFAULT_PACE["new" if p == "new" else "some"], "default")
    text, _ = service.proposal(user, db.get_goal(goal["id"]), day, now, use_fixtures)
    goal = db.get_goal(goal["id"])
    if goal["status"] != "proposed":
        return text
    days, profile, short = service.planned_days(user, goal, day, now, use_fixtures)
    return goal, service.template_of(goal), days, profile, short


def _steady_facts(user, a: dict, built, day: date, now: datetime, use_fixtures: bool) -> dict:
    """Their usual week in numbers (a steady week of the plan: runs, miles, lifts) and the next 3 days; no race."""
    from core import units
    from modules.goals import messages as goal_messages
    goal, t, days, p, short = built
    steady_weeks = sorted({d["week"] for d in days if d["phase"] == "base"})
    week = steady_weeks[0] if steady_weeks else max(d["week"] for d in days)
    sessions = [x for d in days if d["week"] == week for x in d["sessions"]]
    runs = [x for x in sessions if x["discipline"] == "run"]
    lifts = [x for x in sessions if x["discipline"] == "strength"]
    build = len({d["week"] for d in days if d["phase"] == "build_up"})
    longs = [x for d in days for x in d["sessions"] if t.session_type(x["discipline"], x["type"]).long]
    return {"kind": "steady", "persona": persona(a), "shaped": _shaped(a), "runs": len(runs),
            "miles": units.distance(sum(x.get("amount") or 0 for x in runs)), "lifts": len(lifts),
            "focus": a.get("focus"), "build_weeks": build,
            "long_cap": goal_messages.amount(t, {"discipline": "run", "amount": a.get("long_cap_km")})
            if a.get("long_cap_km") else None,
            "capped_at": p.minutes_per_session if any(x.get("capped_from") for d in days for x in d["sessions"])
            else None, "block": _three_days(user, goal, t, days, p, now, use_fixtures), "has_long": bool(longs)}


TOO_LITTLE_TIME = re.compile(r"(\d+) min of training, more than the (\d+) min")


LONGEST_OFFER = 180


def _length_that_works(user, day: date, now: datetime, use_fixtures: bool, start_at: int, lifts: bool) -> int | None:
    """The first session length (15-min steps from start_at) whose plan passes every check, with every lift placed
    when `lifts`: what a one-tap fix offers. None when none does."""
    from modules.goals import service
    goal = db.current_goal(user.id)
    if not goal:
        return None
    for minutes in range(-(-start_at // 15) * 15, LONGEST_OFFER + 1, 15):
        tried = service.with_minutes(user, goal, day, now, use_fixtures, minutes)
        if tried["ok"] and not (lifts and any(s["placed"] < s["wanted"] for s in tried["short"]
                                              if s["phase"] in ("base", "build", "peak"))):
            return minutes
    return None


def _missing(why: str, user=None, day=None, now=None, use_fixtures=False) -> tuple[str, tuple[Button, ...]]:
    """What's missing, plainly, and the fix. Time per session short: "Some of your runs need up to 47 min, and you
    have 45. Want sessions up to 60 min?" [Sessions up to 60 min] (the next quarter hour above) [Change something].
    Anything else: the reason, how to change it, [Change something]."""
    m = TOO_LITTLE_TIME.search(why)
    need = _length_that_works(user, day, now, use_fixtures, int(m.group(1)), False) if m and user else None
    if m and need:
        needs, have = int(m.group(1)), int(m.group(2))
        return (f"Some of your sessions need up to {needs} min, and you have {have}. Want sessions up to {need} min, "
                f"or change something else?",
                (Button(f"Sessions up to {need} min", f"{need} min a session"), Button(CHANGE, CHANGE)))
    goal = db.current_goal(user.id) if user else None
    earliest = ((goal or {}).get("preview_json") or {}).get("earliest_event")
    if earliest:                                          # too soon: [Race on Dec 27] takes the earliest that fits
        d = earliest if isinstance(earliest, date) else date.fromisoformat(str(earliest))
        return f"{why}\n\n{CHANGE_ASK}", (Button(f"Race on {d:%b} {d.day}", f"race {d:%b} {d.day}"),
                                          Button(CHANGE, CHANGE))
    return f"{why}\n\n{CHANGE_ASK}", (Button(CHANGE, CHANGE),)


GOAL_ANSWERS = ("days_per_week", "minutes_per_session", "longest_session_min", "equipment", "long_session_day")


def _build_program(user, a: dict, day: date, now: datetime, use_fixtures: bool):
    """A proposed half-marathon program from these answers (hybrid: with strength rules), dated or not. Returns
    (goal, template, days, plan profile) or, when it can't be built as asked, why in plain words."""
    from modules.goals import direction, service
    db.end_goals(user.id)
    if a["goal"] == "hybrid" and not db.confirmed_direction_rules(user.id).get("strength_sessions_per_week"):
        d = db.add_direction(user.id, "a runner who lifts", {"strength_sessions_per_week": 2})
        db.confirm_direction(d["id"], d["rules"])
    template = service.template_for("half marathon")
    event = date.fromisoformat(a["event_date"]) if a.get("event_date") not in (None, "none") else None
    goal = db.add_goal(user.id, GOALS[a["goal"]], template.name, event, "setting_up")
    for key in GOAL_ANSWERS:
        if a.get(key) is not None:
            db.set_goal_answer(goal["id"], key, a[key], "user")
    db.set_goal_answer(goal["id"], "level", LEVEL_GOAL.get(a.get("level"), "some"), "user")
    db.set_goal_answer(goal["id"], "limits", "none" if a.get("limits") in (None, "none") else "saved", "user")
    db.set_goal_answer(goal["id"], "target_time", a.get("target_time") or "none", "user")
    if a.get("recent_race") not in (None, "none") and a.get("recent_race_date"):
        db.set_goal_answer(goal["id"], "recent_race_km", float(a["recent_race"]), "user")
        db.set_goal_answer(goal["id"], "recent_race_date", a["recent_race_date"], "user")
    sig = service.signals_for(user, use_fixtures, day - timedelta(days=service.PROFILE_DAYS), day, now)
    service.refresh_data_answers(goal, template, sig, day + timedelta(days=1))
    if service.answers(db.get_goal(goal["id"])).get("easy_pace") is None:     # no runs yet: a starting pace
        db.set_goal_answer(goal["id"], "easy_pace", DEFAULT_PACE[LEVEL_GOAL.get(a.get("level"), "some")], "default")
    text, _ = service.proposal(user, db.get_goal(goal["id"]), day, now, use_fixtures)
    goal = db.get_goal(goal["id"])
    if goal["status"] != "proposed":
        return text
    days, profile, short = service.planned_days(user, goal, day, now, use_fixtures)
    return goal, template, days, profile, short


def _program_facts(user, a: dict, built, day: date, now: datetime, use_fixtures: bool) -> dict:
    from modules.goals import messages as goal_messages
    goal, t, days, p, short = built
    event = date.fromisoformat(goal["event_date"]) if goal["event_date"] else None
    weeks = sorted({d["week"] for d in days})
    scope = days if event else [d for d in days if d["week"] in weeks[:FIRST_WEEKS]]

    def count(cond):
        return sum(1 for d in scope for x in d["sessions"] if cond(x, t.session_type(x["discipline"], x["type"])))
    runs = count(lambda x, st: x["discipline"] == "run" and not st.event)
    weekly = []
    if not event:
        for w in weeks[:FIRST_WEEKS]:
            these = [x for d in days if d["week"] == w for x in d["sessions"]]
            long_ = [x for x in these if t.session_type(x["discipline"], x["type"]).long]
            weekly.append({"week": len(weekly) + 1,
                           "runs": sum(1 for x in these if x["discipline"] == "run"),
                           "long": goal_messages.amount(t, long_[0]) if long_ else None,
                           "strength": sum(1 for x in these if x["discipline"] == "strength")})
    return {"kind": "program", "shaped": _shaped(a), "event": event, "days_left": (event - day).days if event else None,
            "training_days": sum(1 for d in scope if any(not t.session_type(x["discipline"], x["type"]).event
                                                         for x in d["sessions"])),
            "runs": runs, "long": count(lambda x, st: st.long), "strength": count(lambda x, st: x["discipline"] ==
                                                                                 "strength"),
            "weekly": weekly, "block": _three_days(user, goal, t, days, p, now, use_fixtures),
            "capped_at": p.minutes_per_session if any(x.get("capped_from") for d in days for x in d["sessions"])
            else None,
            "build_up": _build_up_facts(t, goal, days),
            "recovery": len((goal.get("preview_json") or {}).get("recovery") or []),
            "lifts_short": _lifts_short(a, short)}


def _build_up_facts(t, goal: dict, days: list[dict]) -> dict | None:
    """{"weeks", "from", "to"} when the plan starts with build-up weeks: how many, and the long run they grow from
    and to (week 1's), in their units. None otherwise."""
    from modules.goals import messages as goal_messages
    weeks = len((goal.get("preview_json") or {}).get("build_up") or [])
    if not weeks:
        return None
    longs = [x for d in days if d["anchor"] for x in d["sessions"] if t.session_type(x["discipline"], x["type"]).long]
    if len(longs) <= weeks:
        return {"weeks": weeks, "from": None, "to": None}
    return {"weeks": weeks, "from": goal_messages.amount(t, longs[0]), "to": goal_messages.amount(t, longs[weeks])}


def _lifts_short(a: dict, short: list[dict]) -> dict | None:
    """Hybrid with fewer lifts than asked (a run plus a lift doesn't fit their time, or the days are full):
    {"wanted", "placed", "needed_min", "have_min"} for the plan's line and its one-tap fix; None when they fit."""
    if a.get("goal") != "hybrid":
        return None
    misses = [s for s in short if s["phase"] in ("base", "build", "peak") and s["placed"] < s["wanted"]]
    if not misses:
        return None
    fewest = min(misses, key=lambda s: s["placed"])
    timed = next((s["time"] for s in misses if s["time"]), None)
    return {"wanted": fewest["wanted"], "placed": fewest["placed"],
            "needed_min": timed["needed_min"] if timed else None, "have_min": timed["limit_min"] if timed else None}


BLOCK = "<3 days>"


def _three_days(user, goal, t, days: list[dict], p, now: datetime, use_fixtures: bool) -> str:
    """The next 3 days of the plan they're about to say yes to (core/plan_view.py), in place of week 1."""
    from core import plan_view
    from modules.goals import content
    filled = content.fill(t, [dict(d, sessions=[dict(x) for x in d["sessions"]]) for d in days], p,
                          db.profile_answers(user.id).get("equipment"))
    return plan_view.block(user, now, 3, use_fixtures, found=(goal, t, filled))


def _week_one(user, t, days: list[dict], p, now: datetime, use_fixtures: bool) -> list[str]:
    """"Mon Dec 7 · easy run, 3 mi (about 33 min) · 6:30am" for each day of the plan's first week with a session."""
    from core import day_plan
    from modules.goals import messages as goal_messages
    first = min(d["week"] for d in days)
    lines = []
    for d in (d for d in days if d["week"] == first and d["sessions"]):
        words = " + ".join(goal_messages.session(t, x, p) for x in d["sessions"])
        minutes = sum(goal_messages.minutes_of(x, t, p) or (t.session_type(x["discipline"], x["type"]).default_min
                                                            or 30) for x in d["sessions"])
        kind = t.session_type(d["sessions"][0]["discipline"], d["sessions"][0]["type"]).plan_as or "easy_run"
        try:
            at = day_plan.best_start(user, d["date"], datetime.combine(d["date"], time(0), user.tz), round(minutes),
                                     kind, use_fixtures)
        except Exception:
            at = None
        lines.append(f"{d['date']:%a %b} {d['date'].day} · {words}" + (f" · {clock(at)}" if at else ""))
    return lines


def _shaped(a: dict) -> str:
    """What shaped the plan, only the parts that matter: "Mornings before work, long run Saturdays, plus strength"."""
    works = a.get("work_hours") not in (None, "none", "varies")
    when = {"morning": "Mornings" + (" before work" if works else ""), "lunch": "Lunchtime sessions",
            "evening": "Evenings" + (" after work" if works else "")}.get(a.get("preferred_time"), "")
    parts = [when] if when else []
    if a.get("long_session_day") and persona(a) == "race":
        parts.append(f"long run {a['long_session_day'].title()}s")
    if a.get("goal") == "hybrid" or persona(a) == "both":
        parts.append("plus strength")
    if a.get("limits") not in (None, "none"):
        parts.append(f"working around your {a['limits']}")
    text = ", ".join(parts)
    return text[:1].upper() + text[1:] if text else ""


LEVEL_RUNS = {"new": 3, "some": 3, "regular": 4, "regular_5": 5}               # ours: runs a week by level
LEVEL_KM = {"new": (8, 2.5), "some": (15, 5), "regular": (25, 10), "regular_5": (40, 16)}   # (week, long) when unknown


def _recent_running(user, day: date, now: datetime, use_fixtures: bool) -> tuple[float, float]:
    """(their highest week of the last 3, their longest run in 30 days) in km, from their data; (0, 0) without."""
    try:
        from modules.goals import service, signals
        t = service.template_for("half marathon")
        sig = service.signals_for(user, use_fixtures, day - timedelta(days=service.PROFILE_DAYS), day, now)
        run = signals.history(sig, day + timedelta(days=1), t).get("run") or {}
        return max(run.get("weekly", [])[-3:], default=0), run.get("longest_30d") or 0
    except Exception:
        return 0, 0


def _targets_facts(user, a: dict, day: date, now: datetime, use_fixtures: bool) -> dict:
    """No program template for this goal: a direction goal and weekly targets for the first 4 weeks from their level
    and recent training (never below it), with a note that a full program is coming."""
    days_ = int(a.get("days_per_week") or 3)
    minutes = int(a.get("minutes_per_session") or 45)
    level = a.get("level") or "some"
    if a.get("goal") == "strength":
        rules = {"strength_sessions_per_week": min(days_, 4)}
        d = db.add_direction(user.id, "getting stronger", rules)
        db.confirm_direction(d["id"], d["rules"])
        return {"kind": "targets", "shaped": _shaped(a), "goal": GOALS["strength"], "per_week": min(days_, 4),
                "minutes": minutes, "strength": True}
    db.add_direction(user.id, GOALS.get(a.get("goal")) if a.get("goal") in GOALS and a.get("goal") != "other"
                     else str(a.get("goal_text") or "your goal"), {})
    weekly, longest = _recent_running(user, day, now, use_fixtures)
    default_week, default_long = LEVEL_KM.get(level, LEVEL_KM["some"])
    race = a.get("recent_race") not in (None, "none") and a.get("recent_race_date")
    from modules.goals import feasibility
    rest = feasibility.recovery(float(a["recent_race"]), date.fromisoformat(a["recent_race_date"]),
                                day + timedelta(days=1)) if race else []
    label = GOALS.get(a.get("goal")) if a.get("goal") in GOALS and a.get("goal") != "other" else \
        (a.get("goal_text") or "your goal")
    return {"kind": "targets", "shaped": _shaped(a), "goal": label,
            "per_week": min(days_, LEVEL_RUNS.get(level, 3)), "minutes": minutes, "strength": False,
            "week_km": max(weekly, default_week), "long_km": max(longest, default_long),
            "long_day": a.get("long_session_day"), "recovery_weeks": len(rest)}


def plan_text(f: dict) -> str:
    """The closing message from code's facts: every count and date is the program's."""
    lines = [f"{f['shaped']}."] if f["shaped"] else []
    if f["kind"] == "program":
        if f["event"]:
            lines.append(f"Race day is {f['event']:%a %b} {f['event'].day}, {f['days_left']} days from now. "
                         f"We're aiming for about {f['training_days']} training days: roughly {f['runs']} runs "
                         f"({f['long']} of them long)" + (f" and {f['strength']} strength sessions." if f["strength"]
                                                          else "."))
        else:
            lines.append(f"No race date yet, so here are your first {FIRST_WEEKS} weeks: about {f['training_days']} "
                         f"training days, {f['runs']} runs ({f['long']} long)" +
                         (f" and {f['strength']} strength sessions." if f["strength"] else "."))
            lines += [f"Week {w['week']}: {w['runs']} runs" + (f" (long {w['long']})" if w["long"] else "") +
                      (f", {w['strength']} strength" if w["strength"] else "") for w in f["weekly"]]
        r = f.get("recovery")
        if r:
            lines.append(f"It starts with {r} easy recovery week{'s' if r > 1 else ''} after your race (easy runs "
                         f"only), then picks up at your level.")
        b = f.get("build_up")
        if b:
            lines.append(f"It starts with {b['weeks']} easy build-up week{'s' if b['weeks'] > 1 else ''}"
                         + (f" that grow your long run from {b['from']} to {b['to']}, where week 1 begins."
                            if b["from"] else ", so week 1 starts within reach."))
        if f.get("capped_at"):
            lines.append(f"Midweek runs are capped at your {f['capped_at']} min; the long run builds as planned.")
        short = f.get("lifts_short")
        if short and short["needed_min"]:
            lines.append(f"Strength: {short['placed']} of your {short['wanted']} lifts a week fit some weeks: the "
                         f"other would share a day with a run, and the two need about {short['needed_min']} min of "
                         f"your {short['have_min']}.")
        elif short:
            lines.append(f"Strength: {short['placed']} of your {short['wanted']} lifts a week fit, because your "
                         f"training days are full. Another training day would fit them.")
        lines.append(BLOCK)                            # the next 3 days (code's block, never reworded)
        lines.append(CLOSE if f["event"] else CLOSE_NO_DATE)
    elif f["kind"] == "steady":
        parts = [f"{f['runs']} run{'s' if f['runs'] != 1 else ''}, about {f['miles']}" if f["runs"] else "",
                 f"{f['lifts']} lift{'s' if f['lifts'] != 1 else ''}" if f["lifts"] else ""]
        lines.append("Your week: " + ", ".join(x for x in parts if x) + ".")
        if f["build_weeks"]:
            lines.append(f"It starts with {f['build_weeks']} easy build-up week{'s' if f['build_weeks'] > 1 else ''} "
                         f"to get you there.")
        if f.get("capped_at"):
            lines.append(f"Midweek runs are capped at your {f['capped_at']} min.")
        lines.append(BLOCK)
        close = personas()["personas"].get(f["persona"], {}).get("close", "We'll build it week by week.")
        focus = {"faster": " and work on getting faster",
                 "longer": f" and build your long run up to {f['long_cap']}" if f.get("long_cap") else
                 " and build your long run", "stronger": " and build strength alongside your runs"}.get(f["focus"], "")
        lines.append(close.format(and_focus=focus))
    elif f["strength"]:
        lines.append(f"There's no full program for {f['goal']} yet, so for your first {FIRST_WEEKS} weeks the target is "
                     f"{f['per_week']} strength sessions a week, about {f['minutes']} min each. I'll plan each one on "
                     f"the day.")
        lines.append("We'll build it week by week, and I'll adjust as we go.")
    else:
        from core import units
        if f.get("recovery_weeks"):
            lines.append(f"First, {f['recovery_weeks']} easy recovery week{'s' if f['recovery_weeks'] > 1 else ''} "
                         f"after your race: easy runs only.")
        on = f" on {f['long_day'].title()}s" if f.get("long_day") else ""
        lines.append(f"A full program for {f['goal']} is coming; I'll tell you when it's ready. Until then, your "
                     f"weekly targets: {f['per_week']} runs, about {units.distance(f['week_km'])} in all, with a long "
                     f"run around {units.distance(f['long_km'])}{on}. I'll plan each one on the day.")
        lines.append("We'll build it week by week, and I'll adjust as we go.")
    lines.append(DEFAULTS_LINE)
    return "\n".join(lines)


NUMBERS = re.compile(r"\d+(?::\d\d)?")


def _worded(code_text: str, facts: dict) -> str:
    """The model words the plan's lines above the 3-day block; kept only if every number, date and time is the same;
    else code's text. Failing wording never blocks onboarding."""
    try:
        from core.agent import make_model
        from langchain_core.messages import HumanMessage, SystemMessage
        prompt = ("Reword this training plan message for a coaching chat: warm, confident, plain words. Keep the "
                  "line breaks; keep every number, date and time; add nothing and drop nothing.")
        out = make_model().invoke([SystemMessage(prompt), HumanMessage(code_text)])
        worded = out.content if isinstance(out.content, str) else "".join(
            b.get("text", "") for b in out.content if isinstance(b, dict))
        worded = worded.strip()
    except Exception:
        return code_text
    same_numbers = sorted(NUMBERS.findall(worded)) == sorted(NUMBERS.findall(code_text))
    return worded if worded and same_numbers else code_text


def _review(user, text: str, now: datetime, use_fixtures: bool = False) -> Reply | None:
    """[Looks right]: the program goes live, then Apple Watch now or later (if they picked it), then when to start.
    [Change something] or a typed change ("long run Sunday", "bedtime 10:30"): saved, and the plan rebuilt."""
    goal = db.current_goal(user.id)
    can_accept = goal is None or goal["status"] == "proposed"
    if can_accept and (_norm(text) == _norm(LOOKS_RIGHT) or re.fullmatch(
            r"\s*(yes|yep|yeah|looks (right|good)|correct|ok|okay|perfect|great)\W*", text, re.I)):
        return _accepted(user, now, use_fixtures)
    if _norm(text) == _norm(CHANGE):
        return Reply(CHANGE_ASK)
    if not can_accept and (_norm(text) == _norm(LOOKS_RIGHT) or re.fullmatch(
            r"\s*(yes|yep|yeah|looks (right|good)|ok|okay)\W*", text, re.I)):
        return plan_message(user, now, use_fixtures)        # nothing to accept yet: what's missing, again
    found = _changes(user, text, now)
    if not found:
        return None
    for key, value in found.items():
        save(user, key, value, now)
    return plan_message(user, now, use_fixtures, got_it({k: v for k, v in found.items() if k in SAID}).replace(
        "Got it:", "Changed:"))


CHANGE_WORDS = {"days_per_week": r"days? a week|days per week", "minutes_per_session": r"min(utes)? (a|per) session",
                "bedtime": r"bed ?time|go to bed", "wake_time": r"wake|get up", "zip": r"zip",
                "preferred_time": r"train(ing)? (in the )?(morning|lunch|evening)"}


def _changes(user, text: str, now: datetime) -> dict:
    """A typed change at the plan: any answer it gives (read like an answer), plus the long run's length ("long run
    2 hours") and the race date ("race Mar 15", "no date")."""
    answers = db.profile_answers(user.id)
    found = extract_all(text, answers, now.date(), changing=True)
    found = {k: v for k, v in found.items() if answers.get(k) != v}
    if m := re.search(r"\blong (?:run|day|session)s?\b[^.,]*?(\d+(?:\.\d+)?\s*(?:h|hr|hours?|min|minutes)|an? hour"
                      r"(?: and a half)?)", text, re.I):
        found["longest_session_min"] = _minutes(m.group(1))
    if re.search(r"\b(race|date|event)\b", text, re.I) and (value := _date(re.sub(r"\b(race|date|event|on|is)\b", " ",
                                                                                   text, flags=re.I), now.date())):
        found["event_date"] = value
    if re.search(r"\bno (race )?date\b", text, re.I):
        found["event_date"] = "none"
    for key, words_ in CHANGE_WORDS.items():          # "bedtime 10:30", "4 days a week"
        if key not in found and re.search(words_, text, re.I):
            value = parse(step_of(key), re.sub(words_, " ", text, flags=re.I).strip() or text, now.date())
            if value not in (NOT_ANSWER, UNCLEAR):
                found[key] = value
    return found


def _accepted(user, now: datetime, use_fixtures: bool) -> Reply:
    from core.day import day_of
    from modules.goals import service
    goal = db.current_goal(user.id)
    note = ""
    if goal and goal["status"] == "proposed":
        service.activate(user, goal, day_of(user, now), now, use_fixtures)
        note = "Your plan is set up."
    user = users.get(user.id)
    if "apple_watch" in (user.goals().get("devices") or []):
        db.set_onboarding(user.id, APPLE, now)
        return Reply("\n\n".join(x for x in (note, apple_ask()) if x),
                     (Button(APPLE_NOW, APPLE_NOW), Button(APPLE_LATER, APPLE_LATER)))
    db.set_onboarding(user.id, DONE, now)
    return _offer_start(user, Reply(note or DONE_TEXT), now, use_fixtures)


def _apple(user, text: str, now: datetime, use_fixtures: bool) -> Reply | None:
    """[Now]: the token, the shortcut address and the guide. [Later]: how to get it when ready. Then when to start."""
    if _norm(text) == _norm(APPLE_NOW) or re.search(r"\b(now|yes|sure|ok)\b", text, re.I):
        from core import apple, commands
        guide = apple_guide_url()
        said = commands.token_text(apple.token_for(user, now)) + (f"\nSetup guide: {guide}" if guide else "")
    elif _norm(text) == _norm(APPLE_LATER) or re.search(r"\b(later|not now|no|skip)\b", text, re.I):
        said = APPLE_LATER_TEXT
    else:
        return None
    db.set_onboarding(user.id, DONE, now)
    return _offer_start(users.get(user.id), Reply(said), now, use_fixtures)


def finish(user, now: datetime, use_fixtures: bool = False) -> Reply:
    """Kept for callers of the old flow: the plan message (the program is built there)."""
    return plan_message(user, now, use_fixtures)


# --- the first day: start today (if there's still time) or tomorrow -----------------------------------------------

TODAY_WORDS = re.compile(r"\b(today|now|right away|tonight)\b", re.I)
TOMORROW_WORDS = re.compile(r"\b(tomorrow|tmrw|in the morning)\b", re.I)


def _first_plan_at(user, now: datetime) -> str:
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
    """[Start today] [Start tomorrow] when today still has time for a session; else when the first plan comes."""
    user = users.get(user.id)
    if can_start_today(user, now, use_fixtures):
        db.set_onboarding(user.id, STARTING, now)
        return Reply(f"{done.text}\n\n{START_ASK}",
                     (Button(START_TODAY, START_TODAY), Button(START_TOMORROW, START_TOMORROW)))
    db.set_onboarding(user.id, DONE, now)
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
    ask_ = daily.asks(user, use_fixtures)
    if ask_:
        hint = daily._from_watch(user, day, use_fixtures)
        row = db.daily_checkin(user.id, day)
        still = daily.missing(row, ask_)
        if still:
            db.set_daily_checkin(user.id, day, asked_at=now)
            q = daily.question(ask_, still, hint)
            db.log_nudge(user.id, day, "daily_question", q.text, "reply", "they started today", now)
            return q
    plan = day_plan.build(user, now, use_fixtures)
    db.log_nudge(user.id, day, "day_plan", plan.text, "reply", "they started today", now)
    return plan
