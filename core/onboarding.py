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
import logging

log = logging.getLogger(__name__)

FIXTURES: ContextVar[bool] = ContextVar("onboarding_fixtures", default=False)   # this message's data mode (the coach's)
NOW: ContextVar = ContextVar("onboarding_now", default=None)                     # and its time

ASKING, REVIEW, DONE, PENDING = "asking", "review", "done", "pending"   # pending: the admin restarted it
STARTING = "starting"          # set up: waiting for [Start today] [Start tomorrow]
AFTER = "after"                # [Looks right, I agree] tapped: the after-stage questions (ZIP, wake time, devices)
APPLE = "apple"                # set up, Apple Watch picked: waiting for [Now] [Later]
START_TODAY, START_TOMORROW = "Start today", "Start tomorrow"
START_ASK = "When do you want to start?"
FIRST_PLAN = "Your first plan comes tomorrow at {time}."
LOOKS_RIGHT, CHANGE = "Looks right", "Change something"
LOOKS_RIGHT_AGREE = "Looks right, I agree"     # consent is on the plan message, right above this button
APPLE_NOW, APPLE_LATER = "Now", "Later"


def apple_ask() -> str:
    """"Set up Apple Watch now or later?": the device's name from config/sources.yaml (no device name in code)."""
    from core import sources
    return f"Set up {sources.by_key('apple_watch')['name']} now or later?"
APPLE_LATER_TEXT = "Send /token whenever you're ready."
NOT_ANSWER = object()          # not an answer to the question (a question of theirs, a food log…): the agent's
UNCLEAR = object()             # an answer code couldn't read: asked once more


class OutOfRange:
    """A number outside the question's range ("7" run days): said why in one line, then asked again."""
    def __init__(self, value, low, high):
        self.value, self.low, self.high = value, low, high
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
    """A typed goal -> a persona ("run a half in the spring" -> race, "get stronger" -> strength; a goal a curated
    mix names, "learn to surf" or "general fitness", -> mix); None if none fits."""
    from modules.goals import mix as mixes
    if mixes.match(text):
        return "mix"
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
    return state(user) in (ASKING, REVIEW, AFTER, STARTING, APPLE)


# --- which question is next ---------------------------------------------------------------------------------------

def applies(step: dict, answers: dict) -> bool:
    """`when: {goal: [half_marathon, hybrid]}` = asked only for those answers; `{work_hours: {not: [none]}}` = asked
    unless that answer was given. `when_any: [{…}, {…}]` = asked when any one of them holds."""
    if step.get("when_any") and not any(applies({"when": w}, answers) for w in step["when_any"]):
        return False
    for key, rule in (step.get("when") or {}).items():
        value = answers.get(key)
        if isinstance(rule, dict) and "min" in rule:               # {days_per_week: {min: 5}}: a number at least this
            if not isinstance(value, (int, float)) or value < rule["min"]:
                return False
        elif isinstance(rule, dict):
            if value is None or value in rule.get("not", []):      # asked only once that answer is in, and not one of these
                return False
        elif value not in rule:
            return False
    return True


GOAL_ONLY = "_goal_only"       # a new goal for someone already set up (start_goal): only goal questions are asked


def _in_scope(step: dict, answers: dict) -> bool:
    """Every step, or for a new goal (GOAL_ONLY) the goal questions and the follow-ups their answers add."""
    return not answers.get(GOAL_ONLY) or step.get("scope") == "goal" or bool(step.get("follow_up"))


def stage_of(step: dict) -> str:
    """plan (before the plan, the default), after (right after [Looks right, I agree]) or later (core/later.py)."""
    return step.get("stage", "plan")


def _stage(user) -> str:
    return "after" if state(user) == AFTER else "plan"


def next_step(answers: dict, stage: str = "plan") -> dict | None:
    return next((s for s in steps() if stage_of(s) == stage and s["key"] not in answers and applies(s, answers)
                 and _in_scope(s, answers)), None)


def _counted(step: dict, answers: dict) -> bool:
    """A question counts toward the total when it applies, or when it depends only on questions not answered yet
    that count themselves (the race date before the goal is picked), so the total doesn't jump as they answer.
    Questions behind a flag code sets (the time zone when a lookup fails) count only once they apply."""
    if applies(step, answers) or step.get("when_any"):
        return applies(step, answers)
    keys = list((step.get("when") or {}).keys())
    known = {s["key"]: s for s in steps()}
    if not keys or not all(k in known and k not in answers and "default" in known[k] and _counted(known[k], answers)
                           for k in keys):
        return False
    assumed = {**answers, **{k: known[k]["default"] for k in keys}}     # their likely answer: the question's default
    return applies(step, assumed)


NUMBERED = "_numbered_"     # + stage: the numbered questions shown so far, in order (the counter's positions)


def numbered(step: dict, answers: dict) -> bool:
    """A question with a number: not the first one (what they're here for), not a follow-up an answer adds."""
    if step["key"] == "persona" or step.get("follow_up"):
        return False
    return not (step.get("follow_up_when") and applies({"when": step["follow_up_when"]}, answers))


def counter(step: dict, answers: dict) -> str:
    """"1 of 6": this question's place among the numbered questions this person is asked in this stage (onboarding v4,
    Commit 2). What their goal sentence or a typed reply already answered isn't counted, so the first one shown is
    1; the total drops only when a reply answers a later question too. No number before the path is known, or for
    a follow-up."""
    if not numbered(step, answers) or not answers.get("persona"):
        return ""
    stage = stage_of(step)
    shown = list(answers.get(NUMBERED + stage) or [])
    rest = [s for s in steps() if stage_of(s) == stage and s["key"] != step["key"] and s["key"] not in shown
            and s["key"] not in answers and numbered(s, answers) and _in_scope(s, answers) and _counted(s, answers)]
    position = shown.index(step["key"]) + 1 if step["key"] in shown else len(shown) + 1
    return f"{position} of {max(position, len(shown) + (step['key'] not in shown) + len(rest))}"


def _shown_numbered(user, step: dict, answers: dict) -> None:
    """Keep the order numbered questions were shown in (once each)."""
    key = NUMBERED + stage_of(step)
    shown = list(answers.get(key) or [])
    if counter(step, answers) and step["key"] not in shown:
        db.set_profile(user.id, key, shown + [step["key"]], "code")


def _head(prefix: str, step: dict, answers: dict) -> str:
    """The prefix, the counter (when the question has one) and the question, one per line."""
    count = counter(step, answers)
    return f"{prefix}{count}\n{step['ask']}" if count else f"{prefix}{step['ask']}"


def _today(user) -> date:
    from core.day import day_of
    return day_of(user, datetime.now(user.tz))


def ask(step: dict, prefix: str = "", user=None, today: date | None = None, edit: bool = False) -> Reply:
    """The question with its counter and buttons: a calendar for the race date, ticks for several answers."""
    answers = db.profile_answers(user.id) if user else {}
    text = _head(prefix, step, answers)
    if user:
        _shown_numbered(user, step, answers)
    if step["kind"] == "date":
        today = today or (_today(user) if user else date.today())
        return Reply(text, calendar(today, today.replace(day=1)), edit=edit)
    if step["kind"] == "multi":
        return Reply(text, _ticks(step, answers.get(PICKING) or []), edit=edit)
    if step["key"] == "weekly_miles" and user:                     # their last 4 weeks, when there are runs in them
        avg = _recent_miles(user)
        if avg:
            near = sorted({max(2, round(avg * 0.75)), round(avg * 1.25)} - {round(avg)})
            return Reply(_head(prefix, {**step, "ask": f"You've averaged {round(avg)} mi a week. Keep that?"},
                               answers),
                         (Button(f"Keep {round(avg)} mi", f"{round(avg)} mi"),
                          *(Button(f"{n} mi", f"{n} mi") for n in near)), edit=edit)
    if step["key"] == "running_check":
        text = text.replace("{weekly}", f"{float(answers.get('running_now') or 0):g}")
    shown = (step.get("buttons_for") or {}).get(answers.get("persona")) or step.get("buttons") or {}
    return Reply(text, tuple(Button(label, label) for label in shown), edit=edit)


def _runs_lately(user) -> list[dict]:
    """Their recorded runs over the last 4 weeks ([] without any, or when their data can't be read)."""
    try:
        from modules.goals import service, signals
        now = NOW.get() or datetime.now(user.tz)
        day = now.date()
        sig = service.signals_for(user, FIXTURES.get(), day - timedelta(days=28), day, now)
        t = service.template_for("half marathon")
        kinds = sorted({k for d in t.disciplines.values() if d.measure == "km" for k in d.kinds})
        return [r for r in signals.runs(sig, kinds, day - timedelta(days=28), day) if r.get("distance_km")]
    except Exception:
        return []


SUGGEST_MIN_RUNS, SUGGEST_MIN_MILES = 2, 1      # ours: a suggestion needs real runs behind it, never "0 mi a week"


def _recent_miles(user) -> float | None:
    """Their average miles a week over the last 4 weeks of recorded runs; None unless there are at least 2 runs and
    the average is at least 1 mile (with no runs to go by, the question is asked plainly)."""
    try:
        from modules.goals import service, signals
        now = NOW.get() or datetime.now(user.tz)
        day = now.date()
        sig = service.signals_for(user, FIXTURES.get(), day - timedelta(days=28), day, now)
        t = service.template_for("half marathon")
        kinds = sorted({k for d in t.disciplines.values() if d.measure == "km" for k in d.kinds})
        found = [r for r in signals.runs(sig, kinds, day - timedelta(days=28), day) if r.get("distance_km")]
    except Exception:
        return None
    miles = round(sum(r["distance_km"] for r in found) / 4 / 1.609344, 1)
    return miles if len(found) >= SUGGEST_MIN_RUNS and miles >= SUGGEST_MIN_MILES else None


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
EATS_ALL = re.compile(r"\s*(no limits?|(i('ll| will)? ?(can )?eat )?(everything|anything|it all|all foods?))\W*", re.I)
DIET_FACTS = {"vegetarian": "Vegetarian", "vegan": "Vegan", "pescatarian": "Pescatarian"}   # as saved facts
DIET_WORDS = {"vegan": "vegan", "vegetarian": "vegetarian", "pescatarian": "pescatarian"}


NEGATED = re.compile(r"^\s*(no|none|nothing|nope|nah|zero|not really|not any)\b", re.I)
# Words that only name the topic ("no injuries", "no food restrictions", "no allergies"): negated, they mean none.
GENERIC = re.compile(r"\b(food|foods|diet|allerg\w*|restrictions?|preferences?|injur\w*|pain|limits?|issues?|"
                     r"problems?|concerns?)\b", re.I)
NONE_NOTES = {"limits": "none", "diet": "none"}
CONFIRM_NONE = "_confirm_none"           # "Did you mean no injuries?" is waiting for their answer
CONFIRM_NONE_ASK = "Did you mean no injuries?"
YES_NONE, TYPE_IT = "Yes, none", "Let me type it"
TYPE_IT_ASK = 'Type them in a few words, like "bad left knee".'


def _notes(text: str):
    """Injuries and food in one answer -> {"limits", "diet"} ("none" for either one not mentioned). "None",
    "nothing", "no", and "no … injuries" with any words between mean none (onboarding v3: "No fire injuries", a typo,
    was saved as an injury live); "no dairy" is still a food preference. None when it reads as neither."""
    if re.fullmatch(r"\s*(nothing|none|no|nope|nah|all good|no restrictions|n/?a)\W*", text, re.I):
        return dict(NONE_NOTES)
    clauses = [c.strip() for c in re.split(r"[,;.]|\band\b|\balso\b|\bbut\b", text) if c.strip()]
    negated = [c for c in clauses if NEGATED.search(c) and not FOOD.search(GENERIC.sub(" ", c))]
    kept = [c for c in clauses if c not in negated]
    food = [c for c in kept if FOOD.search(c)]
    body = [c for c in kept if BODY.search(c) and c not in food]
    if not food and not body:
        return dict(NONE_NOTES) if negated else None
    diet = next((v for k, v in DIET_WORDS.items() if any(re.search(rf"\b{k}\b", c, re.I) for c in food)), None) \
        or (", ".join(food) if food else "none")
    return {"limits": ", ".join(body) if body else "none", "diet": diet}


def _date(text: str, today: date):
    from core.timeparse import month_first
    text = month_first(text)                          # "1st March", "the 1st of March" -> "Mar 1"
    m = re.search(r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2}(?:st|nd|rd|th)?"
                  r"(?:,?\s+20\d\d)?\b|\b\d{1,2}/\d{1,2}\b", text, re.I)
    if m and m.group(0) != text.strip():              # "on Mar 1", "race is March 1st": the date in it
        text = m.group(0).replace(",", "")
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
    unread = NOT_ANSWER if elsewhere or (words > 6 and kind not in ("choice_or_text", "limits", "diet", "work")) \
        else UNCLEAR
    if kind == "choice_or_text":
        if unread is NOT_ANSWER:
            return NOT_ANSWER
        if step["key"] == "persona":         # their own words -> a persona ("run a half in the spring" -> race)
            return persona_of(text) or "other"
        return text.strip()
    if kind == "number":
        m = re.search(r"\b(\d{1,2})\b", text)
        value = int(m.group(1)) if m else None
    elif kind == "range":
        value = _range(text)
        if value and low is not None and not (low <= value["low"] and value["high"] <= high):
            return OutOfRange(value["high"] if value["high"] > high else value["low"], low, high)
    elif kind == "strength_goal":
        value = next((v for pattern, v in STRENGTH_GOAL_WORDS if re.search(pattern, text, re.I)), None)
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
    elif kind == "limits":
        found = None if elsewhere else _notes(text)
        value = found["limits"] if found else None
    elif kind == "diet":
        found = None if elsewhere else dict(NONE_NOTES) if EATS_ALL.fullmatch(text) else _notes(text)
        value = found["diet"] if found else None
    elif kind == "past_date":
        value = _past(text, today)
    elif kind == "race_when":
        value = _race_when_words(text, today)
    elif kind == "distance":
        value = _miles(text)
    elif kind == "time":
        found = _clock(text)
        value = f"{found:%H:%M}" if found else None
    elif kind == "bedtime":
        from modules.training.window import read_bedtime
        found = read_bedtime(text)
        value = f"{found:%H:%M}" if found else None
    elif kind == "body":
        from modules.nutrition import deficit
        value = deficit.read_inputs(text) or None
    elif step["key"] == "level":
        value = _level(text)
    else:            # choice: only a button's words
        value = None
    if value is None:
        return unread
    if isinstance(value, (int, float)) and not isinstance(value, bool) and low is not None and \
            not low <= value <= high:
        return OutOfRange(value, low, high)
    return value


def out_of_range_line(step: dict, found: OutOfRange) -> str:
    """Why that number doesn't work, in one line (config `too_high` / `too_low`, else a plain default)."""
    if found.value > found.high:
        return step.get("too_high") or f"{_fmt(found.high)} is the most I plan for here."
    return step.get("too_low") or f"{_fmt(found.low)} is the least I plan for here."


def _fmt(n) -> str:
    return f"{n:g}" if isinstance(n, float) else str(n)


def _range(text: str) -> dict | None:
    """"3-4", "3–4", "3 or 4", "3 to 4 days" -> {"low": 3, "high": 4}; "4" -> 4-4; "5+" -> 5-6."""
    t = text.replace("–", "-")
    m = re.search(r"\b(\d)\s*(?:-|to|or)\s*(\d)\b", t, re.I)
    if m:
        a, b = sorted((int(m.group(1)), int(m.group(2))))
        return {"low": a, "high": b}
    m = re.search(r"\b(\d)\s*\+", t)
    if m:
        return {"low": int(m.group(1)), "high": max(int(m.group(1)), 6)}
    m = re.search(r"\b(\d{1,2})\b", t)
    return {"low": int(m.group(1)), "high": int(m.group(1))} if m else None


# Their goal for Get stronger in their words (first match wins); a button sends the value itself.
STRENGTH_GOAL_WORDS = [(r"\b(lose|losing|lost|fat|weight|cut|cutting|slim|leaner body)\b", "lose_fat"),
                       (r"\b(lean|tone|toned|toning|define|defined)\b", "lean"),
                       (r"\b(heav\w*|strong\w*|pr|prs|max|1rm|power\w*)\b", "heavier"),
                       (r"\b(muscle\w*|bulk\w*|size|mass|build|grow|hypertrophy)\b", "muscle")]


def _miles(text: str) -> float | None:
    """"15", "15 mi", "a 15-mile week", "keep 15 mi", "24 km" -> miles (km converted)."""
    if re.search(r"\b(not running|don'?t run|no running|none|zero|nothing)\b", text, re.I):
        return 0
    m = re.search(r"(\d+(?:\.\d+)?)\s*-?\s*(kilomet\w*|km|k|miles?|mi)?(?![\d.])", text, re.I)   # "13miles" too
    if not m:
        return None
    n = float(m.group(1))
    return round(n / 1.609344, 1) if (m.group(2) or "").lower().startswith("k") else n


def _past(text: str, today: date) -> str | None:
    """A race day lately: a button ("weekend_2" = the Sunday two weekends back) or their words ("Nov 29", "2 weeks
    ago", "last Sunday"); within the last 5 weeks."""
    m = re.fullmatch(r"\s*weekend_(\d)\s*", text)
    if m:
        sunday = today - timedelta(days=(today.weekday() + 1) % 7)
        return (sunday - timedelta(days=7 * (int(m.group(1)) - 1))).isoformat()
    m = re.search(r"\b(\d|one|two|three|four|five)\s*weeks?\s+ago\b", text, re.I)
    if m:
        n = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}.get(m.group(1).lower()) or int(m.group(1))
        return (today - timedelta(days=7 * n)).isoformat()
    if re.search(r"\blast week(end)?\b", text, re.I):
        return (today - timedelta(days=7)).isoformat()
    from core.timeparse import resolve_past_day
    found = resolve_past_day(text, today)
    return found.isoformat() if found and today - timedelta(days=RECENT_RACE_DAYS) <= found <= today else None


RECENT_RACE_DAYS = 35       # a race this recent is the recent-race answer (easy recovery weeks first)


def _race_when_words(text: str, today: date) -> str | None:
    """When a race they told us about was, in their words: a date or "5 weeks ago" (its day), "3 months ago",
    "this year" / "lately" (recent), "last year" / "a while ago" (older)."""
    from core import onboarding_review as review
    m = re.search(r"\b(\d{1,2}|one|two|three|four|five|six)\s*months?\s+ago\b", text, re.I)
    if m:
        n = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}.get(m.group(1).lower()) or int(m.group(1))
        return "recent" if n <= 2 else "older"
    m = re.search(r"\b(\d{1,2})\s*weeks?\s+ago\b", text, re.I)
    if m:
        return (today - timedelta(days=7 * int(m.group(1)))).isoformat()
    if re.search(r"\b(last year|years? ago|a while( ago| back)?|long( time)? ago|ages ago|before|older)\b", text, re.I):
        return "older"                       # words first: "last year" is no date of ours to make up
    if re.search(r"\b(recent(ly)?|lately|this (month|fall|spring|summer)|last month|few weeks|just did)\b",
                 text, re.I):
        return "recent"
    return _past(text, today) or review.read_when(text, today)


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


TARGET_CUE = re.compile(r"\b(in under|under|sub|below|break(?:ing)?|target(?: time)?(?: of)?|goal(?: time)?(?: of)?|"
                        r"aim(?:ing)? for|finish(?:ing)? in|in)\b", re.I)


def _target_time(text: str) -> int | None:
    """Their target finish time in minutes: "in under 2:15hrs", "Under 3hrs", "sub 3", "aiming for 2:15", "in 2.5
    hours" (timeparse.read_duration after a cue word). A time for a race they already did ("I did a half in 3:45")
    is their history, not a target (onboarding_review.read_told reads it)."""
    from core import onboarding_review as review
    from core.timeparse import read_duration
    for cue in TARGET_CUE.finditer(text):
        before = re.split(r"[.?!;,]", text[:cue.start()])[-1]
        if re.search(review.RACE_VERBS, before, re.I) and not review.FUTURE.search(before):
            continue                                        # "I already do a half marathon in 3:45hrs"
        rest = text[cue.end():]
        if not re.match(r"\s*(?:-\s*)?(?:about |around |under |less than |roughly )?\d", rest, re.I):
            continue                                        # the time comes right after the cue ("in bed by 10:30")
        window = text[cue.start():cue.end() + 14]
        if cue.group(1).lower() == "in" and not re.search(r"\d:\d\d|\d\s*(h|hr|hrs|hours?)\b", window, re.I):
            continue                                        # "in 3 months", "in March": not a time
        found = read_duration(window)
        if found and 10 <= found <= 600:
            return found
    return None


def extract_all(text: str, answers: dict, today: date, current: str | None = None, changing: bool = False,
                seed: bool = False) -> dict:
    """{key: value} for every question still to come that their words answer, by cue words ("5 days a week", "long
    run on Sundays", "bed at 10:30", "up at 6", "mornings", a ZIP, "vegetarian", "bad knee", "gym and outdoors",
    "I wear an Oura", "race on Mar 1", "on 1st March"). A question to them is never read this way, except their
    goal sentence (`seed`: "Can you get me ready for a half on 1st March?" is still their goal)."""
    from core.timeparse import month_first
    if not seed and ("?" in text or ELSEWHERE.search(text)):
        return {}
    text = month_first(text)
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
    if notes and (notes["limits"] != "none" or current == "limits"):
        found["limits"] = notes["limits"]
    if notes and notes["diet"] != "none":
        found["diet"] = notes["diet"]
    if m := _first(r"\b(ran|raced|did|finished|completed|have done|i've done)\b[^.?!]*?\b(ultra|half(?: marathon)?|"
                   r"marathon|10\s?k|5\s?k)\b", text):
        word = m.group(2).lower()
        found["recent_race"] = RACE_KM["half" if word.startswith("half") else word.replace(" ", "")]
        when = _past(text, today)
        if when:
            found["recent_race_date"] = when
    if (target := _target_time(text)) is not None:
        found["target_time"] = target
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
            and (k in ALWAYS_READ or stage_of(step_of(k)) != "plan" or applies(step_of(k), {**answers, **found}))}


# Read from their words whatever was asked: a race they mention at any level, a target time (not a question of its
# own: "half marathon under 1:50").
ALWAYS_READ = {"recent_race", "recent_race_date", "target_time", "rest_days", "places"}


def _n(v) -> str:
    """A count or a range for people: 4, or "3–4"."""
    if isinstance(v, dict):
        return f"{v['low']}–{v['high']}" if v["low"] != v["high"] else str(v["high"])
    return str(v)


SAID = {"days_per_week": lambda v: f"{_n(v)} days a week", "minutes_per_session": lambda v: f"{v}-min sessions",
        "long_session_day": lambda v: f"long run on {v.title()}s", "event_date": lambda v: f"race on {_day_label(v)}",
        "bedtime": lambda v: f"bed around {clock(v)}", "wake_time": lambda v: f"up at {clock(v)}",
        "preferred_time": lambda v: f"training at {v}" if v == "lunch" else f"training in the {v}",
        "zip": lambda v: f"ZIP {v}", "level": lambda v: {"new": "new to training", "some": "training 1–2 days now",
                                                         "regular": "training 3–4 days now",
                                                         "regular_5": "training 5+ days now"}[v],
        "work": lambda v: _work_words(v), "limits": lambda v: "nothing to plan around" if v == "none" else
        f"planning around {v}", "diet": lambda v: "no food limits" if v == "none" else v, "places": lambda v: " and ".join(v),
        "devices": lambda v: ", ".join(_device_label(d) for d in v) or "no device",
        "goal": lambda v: {"half_marathon": "a half marathon", "hybrid": "a half marathon plus strength",
                           "marathon": "a marathon", "strength": "getting stronger"}.get(v, v),
        "recent_race": lambda v: "no race lately" if v == "none" else f"a {_race_words(v)} lately",
        "recent_race_date": lambda v: f"raced on {_day_label(v)}",
        "target_time": lambda v: f"aiming for {int(v) // 60}:{int(v) % 60:02d}",
        "rest_days": lambda v: " and ".join(f"{d.title()}s" for d in v) + " off",
        "persona": lambda v: personas()["personas"].get(v, {}).get("label", v).lower(),
        "run_days": lambda v: f"running {_n(v)} days a week", "goal_more": lambda v: f"your goal: {v}",
        "strength_goal": lambda v: {"muscle": "building muscle", "lose_fat": "losing fat", "lean": "lean and toned",
                                    "heavier": "lifting heavier"}.get(v, v), "weekly_miles": lambda v: f"about {v:g} mi a week",
        "focus": lambda v: {"consistent": "staying consistent", "faster": "getting faster", "longer": "running longer",
                            "stronger": "feeling stronger"}.get(v, v),
        "long_cap": lambda v: f"a long run up to {v:g} mi", "lift_days": lambda v: f"lifting {_n(v)} days a week",
        "strength_focus": lambda v: {"overall": "overall strength", "upper": "upper body", "lower": "lower body",
                                     "muscle": "building muscle"}.get(v, v),
        "easy_runs": lambda v: "easy runs too" if v == "yes" else "no runs",
        "_persona": lambda v: PERSONA_WORDS.get(v) or personas()["personas"].get(v, {}).get("label", v).lower()}
# Their path, as the "Got it:" line after their goal sentence says it.
PERSONA_WORDS = {"fit": "running to stay fit", "both": "running and lifting", "strength": "getting stronger",
                 "new": "starting to exercise", "mix": "your own goal"}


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


def got_it(found: dict) -> str:
    """"Got it: 5 days a week, long run on Sundays." for what a typed reply answered ("" when none of it can be
    said: never "Got it: .")."""
    parts = [x for x in (SAID[k](v) for k, v in found.items() if k in SAID) if x]
    return "Got it: " + ", ".join(parts) + "." if parts else ""


# --- saving: the answer, and what it sets for the rest of the coach --------------------------------------------------

def apply(user, key: str, value) -> None:
    """Settings other parts read, set from an answer."""
    if key == "persona" and value == "mix" and not db.profile_answers(user.id).get("mix"):
        db.set_profile(user.id, "mix", mix_for(user, db.profile_answers(user.id).get("goal_text") or ""), "code")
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
    elif key == "diet":                         # food targets, meal ideas and fallbacks read it (none = none assumed)
        users.update_rules(user, {"nutrition": {"diet": None if value in (None, "none") else value}})
        _remember_notes(user, {"diet": value}, answered=True)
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
    elif key == "strength_goal":                  # Lose fat / Lean and toned set the food targets (part E)
        from modules.nutrition import deficit
        users.update_rules(user, {"nutrition": {"goal_deficit": value if value in deficit.GOALS else None}})
        if value in deficit.GOALS:
            known = deficit.body_inputs(users.get(user.id), _device_body(user))
            db.set_profile(user.id, "body_needed", not all(known.values()), "code")
    elif key == "body_inputs" and isinstance(value, dict):
        from core import memory
        if value.get("weight_kg"):
            memory.save_body_weight(user, value["weight_kg"])
        users.update_rules(user, {"body": {k: v for k, v in value.items() if k != "weight_kg"}})


def _device_body(user) -> dict:
    """Age, weight, height and sex from their device's profile ({} without one)."""
    try:
        from connectors.health import Health
        now = NOW.get() or datetime.now(user.tz)
        return Health(FIXTURES.get()).bundle(user, now.date(), now=now, allow_stale=True)["body"] or {}
    except Exception:
        return {}


def reset(user, now: datetime) -> None:
    """Onboarding again (admin): their answers are cleared; settings and rules they set stay until answered anew."""
    db.clear_profile(user.id)
    db.set_onboarding(user.id, PENDING, now)


RANGE_SUFFIX = "_range"


def save(user, key: str, value, now: datetime, source: str = "user") -> None:
    step = next((s for s in steps() if s["key"] == key), None)
    if step and step["kind"] == "range":           # the top under the key (what the plan reads), the range beside it
        found = value if isinstance(value, dict) else _range(str(value)) if not isinstance(value, int) else \
            {"low": value, "high": value}
        db.set_profile(user.id, key + RANGE_SUFFIX, found, source, now)
        value = found["high"]
    if key == "goal_more":                         # their own goal: their words pick the path, else their data does
        db.set_profile(user.id, key, value, source, now)
        said = str(value or "").strip()
        if said:
            first = db.profile_answers(user.id).get("goal_text") or ""
            db.set_profile(user.id, "goal_text", f"{first}; {said}".strip("; ")[:160], "code", now)
        mapped = persona_of(said) if said else None
        if mapped == "race":
            db.set_profile(user.id, "goal", race_goal(said), "code", now)
        save(user, "persona", mapped or "mix", now, "code")      # any other goal: a mix of building blocks
        return
    if key in RUNNING_KEYS:
        _save_running(user, key, value, now, source)
        return
    if key == RACE_WHEN:
        _save_race_when(user, value, now, source)
        return
    if key == "work" and isinstance(value, str) and value not in ("varies", "none"):
        value = _work(value)                         # a button's "mon-fri 09:00-17:00"
    if key == "limits" and value in (None, "none"):
        told = db.profile_answers(user.id).get(TOLD_LIMITS)            # an injury from their goal sentence
        if told:
            value = told
    db.set_profile(user.id, key, value, source, now)
    if key == "recent_race" and value not in (None, "none"):
        a = db.profile_answers(user.id)
        if a.get(LONG_RUNS) and not a.get("recent_race_date"):     # its day isn't asked there (config): last weekend
            db.set_profile(user.id, "recent_race_date", _past("weekend_1", now.date()), "default", now)
    apply(users.get(user.id), key, value)
    if key == "persona":                             # 1.7: no runs recorded -> how much they run is asked
        db.set_profile(user.id, "no_runs", not _runs_lately(user), "code", now)


RUNNING_KEYS = ("running_now", "longest_recent", "running_check")
TOLD_LIMITS = "_told_limits"          # an injury named in their goal sentence, kept for the injuries question
UNDER_A_MILE = "under_a_mile"         # their weekly miles over their run days is under a mile a run: asked once
LONG_RUNS = "long_runs_lately"        # no runs recorded, longest run 10+ mi: the recent-race question is asked
LONG_RUN_MI = 10                      # ours: the [10+ mi] button
RACE_WHEN = "told_race_when"          # "When was that?" for a race they told us they did, with no date: asked once
RACE_UNDATED = "told_race_undated"    # the flag that asks it (code)


def _flag_undated_race(user, now: datetime) -> bool:
    """A race they told us they did with no date, and "When was that?" not answered yet: the flag that asks it next.
    True when it's set."""
    from core import onboarding_review as review
    told = db.profile_answers(user.id).get(review.TOLD) or {}
    undated = bool(told.get("race_km")) and not told.get("race_date") and "race_recent" not in told
    db.set_profile(user.id, RACE_UNDATED, undated, "code", now)
    return undated


def _save_race_when(user, value, now: datetime, source: str) -> None:
    """Their answer to "When was that?": [In the last 3 months] = recent (feeds the prediction), [Longer ago] (and
    the default) = not, a date = the race's date (its age decides)."""
    from core import onboarding_review as review
    db.set_profile(user.id, RACE_WHEN, value, source, now)
    told = dict(db.profile_answers(user.id).get(review.TOLD) or {})
    if value in ("recent", "older"):
        told["race_recent"] = value == "recent"
    elif value:
        told["race_date"] = value
        told.pop("race_recent", None)
        if "recent_race" not in db.profile_answers(user.id):
            _recent_race_from(user, told, now, source)
    db.set_profile(user.id, review.TOLD, told, "told", now)
    db.set_profile(user.id, RACE_UNDATED, False, "code", now)


def _recent_race_from(user, told: dict, now: datetime, source: str) -> None:
    """A race they told us about with its date, in the last 5 weeks, is the recent-race answer too: easy recovery
    weeks first, counted from that date."""
    when = told.get("race_date")
    if told.get("race_km") and when and (now.date() - date.fromisoformat(when)).days <= RECENT_RACE_DAYS:
        db.set_profile(user.id, "recent_race", told["race_km"], source, now)
        db.set_profile(user.id, "recent_race_date", when, source, now)


def _race_when_line(value, today: date) -> str:
    if value == "recent":
        return "Got it: in the last 3 months."
    if value == "older":
        return "Got it: longer ago, so I'll go by your running now."
    return f"Got it: that race was {_ago(value, today)}."


def _run_days(a: dict) -> int | None:
    days = a.get("run_days") if persona(a) in ("fit", "both") else a.get("days_per_week")
    return int(days) if isinstance(days, (int, float)) and days else None


def _save_running(user, key: str, value, now: datetime, source: str) -> None:
    """How much they run now (no runs recorded): saved as what they told us (told_history), the same way "I run 10 mi
    a week" at the review is; for Run to stay fit and Hybrid it is also their weekly miles. Under a mile a run asks
    once whether that's right ([It's more] asks the question again)."""
    from core import onboarding_review as review
    db.set_profile(user.id, key, value, source, now)
    a = db.profile_answers(user.id)
    if key == "running_check":
        db.set_profile(user.id, UNDER_A_MILE, False, "code", now)
        if value == "more":
            db.delete_profile_keys(user.id, ["running_now", "longest_recent"])
        return
    miles = float(value or 0)
    if key == "running_now":
        review.save_told(user, {"weekly_km": round(miles * 1.609344, 1) if miles else None},
                         f"{miles:g} mi a week" if miles else "not running yet", now)
        if persona(a) in ("fit", "both"):
            save(user, "weekly_miles", miles, now, "code")
        days = _run_days(a)
        if miles and days and miles / days < 1 and "running_check" not in a:
            db.set_profile(user.id, UNDER_A_MILE, True, "code", now)
    else:
        long = miles >= LONG_RUN_MI
        told_race = bool((a.get(review.TOLD) or {}).get("race_km"))        # they told us about a race already
        db.set_profile(user.id, LONG_RUNS, long and not told_race, "code", now)
        if long:                         # a 10-mile run this month: "under a mile a run?" makes no sense to ask
            db.set_profile(user.id, UNDER_A_MILE, False, "code", now)
        review.save_told(user, {"longest_km": round(miles * 1.609344, 1) if miles else None},
                         f"longest run {miles:g} mi", now)


# --- the conversation ------------------------------------------------------------------------------------------------

def start(user, now: datetime, intro: str = "", use_fixtures: bool = False) -> Reply:
    """The heads-up (how long, and that typing works anywhere), then the first question still to answer."""
    db.set_onboarding(user.id, ASKING, now)
    step = next_step(db.profile_answers(user.id), _stage(user))
    head = "\n\n".join(x for x in (intro, settings()["heads_up"]) if x)
    return ask(step, f"{head}\n\n", user, now.date()) if step else plan_message(user, now, use_fixtures)


# --- one front door: every goal is set up here (onboarding v4) ---------------------------------------------------

# A new goal asks these again; every other answer (where they live, their days, devices…) and what they told us
# about their running stay. Flags and code-set values that belong to the old goal go with them.
GOAL_CLEARED = ("goal", "goal_text", "target_time", "race_option", "race_earliest", "_review_facts", "_shown",
                "event_name", "no_runs", UNDER_A_MILE, LONG_RUNS, "weekly_km", "long_cap_km", "mix", "body_needed", "_defaults",
                TOLD_LIMITS, "_confirm_none", "_picking", GOAL_ONLY, "_race_when_from_review", NUMBERED + "plan",
                NUMBERED + "after")
REPLACE_ASK = "You have a plan for \u201c{goal}\u201d. Replace it? Your current plan stops now."
REPLACE_BUTTONS = [["Replace it", "yes"], ["Keep it", "no"]]
REPLACE_KEPT = "OK, your plan stays as it is."
# Their message reads as a goal (not a log, not a question about something else): a goal word and a path it names.
GOAL_INTENT = re.compile(r"\b(want|wanna|would like|i'?d like|hop(e|ing)|plan(ning)?|trying|try|goal|aim\w*|"
                         r"train(ing)? for|sign(ed)? up|register\w*|help me|get me|get (fit|stronger|in shape|back)|"
                         r"lose|build|start(ing)?|ready for)\b", re.I)
LOG_WORDS = re.compile(r"\b(had|ate|eaten|drank|log|logged|just (did|ran|finished))\b", re.I)


def reads_as_goal(text: str) -> bool:
    """"I want to run a half marathon in March", "help me get stronger": their goal, said in their own words."""
    return bool(GOAL_INTENT.search(text) and persona_of(text) and not LOG_WORDS.search(text))


def goal_keys() -> list[str]:
    return [s["key"] for s in steps() if s.get("scope") == "goal"]


def needs_start(user) -> bool:
    """Onboarding starts at their next message: a known person who never started it (no row, no answers), or one
    whose onboarding was restarted (/onboard, scripts/reset_onboarding.py: pending)."""
    return state(user) == PENDING or (state(user) is None and not db.profile_answers(user.id))


def start_goal(user, words: str, now: datetime, use_fixtures: bool = False) -> Reply:
    """A new goal, from their words (or none: the first question). The goal questions' answers are cleared and asked
    again; every other answer stays (someone already set up gets only the goal questions, with a counter of those).
    Their sentence is read first by code, then by the model (1.5); what was read is said in one line, then the next
    question with its buttons. The current goal, if any is still being set up, is ended (an active plan is replaced
    only through REPLACE_ASK)."""
    FIXTURES.set(use_fixtures)
    NOW.set(now)
    answers = db.profile_answers(user.id)
    others = [s["key"] for s in steps() if s.get("scope") != "goal" and s["key"] in answers]
    db.delete_profile_keys(user.id, [k for k in answers if k in goal_keys() or k in GOAL_CLEARED
                                     or k.endswith(RANGE_SUFFIX)])
    goal = db.current_goal(user.id)
    if goal and goal["status"] != "active":
        db.end_goals(user.id)
    if others:
        db.set_profile(user.id, GOAL_ONLY, True, "code", now)
    db.set_onboarding(user.id, ASKING, now)
    said = _seed(user, words, now) if words and words.strip() else ""
    head = "\n\n".join(x for x in (None if others else settings()["heads_up"], said) if x)
    step = next_step(db.profile_answers(user.id), _stage(user))
    if step is None:
        return plan_message(user, now, use_fixtures, said)
    return ask(step, f"{head}\n\n" if head else "", user, now.date())


def goal_front_door(t, words: str) -> Reply:
    """Every goal request outside onboarding (the agent's create_goal, the [Set a goal] button): with a plan running,
    "Replace it?" first (their yes ends it and starts the new goal; no keeps it); else start_goal."""
    from core import changes
    from modules.goals import service
    found = service.active(t.user) if "goals" in t.user.enabled_modules else None
    if found:
        goal = found[0]
        result = changes.propose(t, "replace_goal", {"words": words, "buttons": REPLACE_BUTTONS,
                                                     "declined": REPLACE_KEPT},
                                 f"replace your plan for \u201c{goal['text']}\u201d",
                                 ask=REPLACE_ASK.format(goal=goal["text"]))
        return Reply(result["text"], tuple(Button(label, data) for label, data in REPLACE_BUTTONS))
    return start_goal(t.user, words, t.now, t.use_fixtures)


def _apply_replace(user, args: dict, now: datetime, use_fixtures: bool) -> str:
    """Their yes to "Replace it?": the running plan ends now, and the new goal's questions start."""
    from modules.goals import service
    found = service.active(user)
    if found:
        service.end_goal(user, found[0], now)
    return start_goal(user, args.get("words") or "", now, use_fixtures).text


def _register_replace() -> None:
    from core import changes
    changes.applies("replace_goal")(_apply_replace)


_register_replace()


def _seed(user, text: str, now: datetime) -> str:
    """Their goal sentence read into answers: code first (the path, extract_all, read_told), then the model fills
    what code didn't read (onboarding_words, every value checked against their words). Saved; one line says what was
    read ("Got it: a half marathon, aiming for 2:15.")."""
    from core import onboarding_review as review
    from core import onboarding_words as words_
    today = now.date()
    p = persona_of(text)
    model = words_.to_answers(words_.read(user, text), text, today, p)
    if p is None and model.get("goal_words"):
        p = persona_of(model["goal_words"])
    shown: dict = {}
    if p:
        if p == "race":
            db.set_profile(user.id, "goal", race_goal(text), "code", now)
        db.set_profile(user.id, "goal_text", text.strip()[:80], "code", now)
        save(user, "persona", p, now)
        shown["goal" if p == "race" else "_persona"] = race_goal(text) if p == "race" else p
    if model.get("event_name"):
        db.set_profile(user.id, "event_name", model["event_name"], "user", now)
    answers = db.profile_answers(user.id)
    code = extract_all(text, answers, today, seed=True) if p else {}
    code.pop("persona", None)
    found = {**{k: v for k, v in model["answers"].items() if k not in code and _seedable(k, answers)}, **code}
    told = {**model["told"], **(review.read_told(text, today) or {})}            # code's reading wins
    if told.get("race_km") and not told.get("race_date") and "recent_race_date" not in found:
        found.pop("recent_race", None)     # a race with no date: "When was that?" asks once (not "When was it?" too)
    for key, value in found.items():
        save(user, key, value, now)
    if told:
        _save_told_bits(user, told, text, now)
    if model.get("limits"):
        db.set_profile(user.id, TOLD_LIMITS, model["limits"], "user", now)
    shown.update({k: v for k, v in found.items() if k in SAID})
    return _got_it_told(got_it(shown), told)


def _seedable(key: str, answers: dict) -> bool:
    step = next((s for s in steps() if s["key"] == key), None)
    return key in ALWAYS_READ or (step is not None and applies(step, answers))


def _save_told_bits(user, told: dict, text: str, now: datetime) -> None:
    """What they told us about their running, saved as told_history; it also answers the running questions it
    covers (weekly miles, the longest run), so those aren't asked."""
    from core import onboarding_review as review
    review.save_told(user, told, text, now)
    _flag_undated_race(user, now)
    a = db.profile_answers(user.id)
    if told.get("weekly_km") and "running_now" not in a:
        save(user, "running_now", round(told["weekly_km"] / 1.609344, 1), now, "told")
    if told.get("longest_km") and "longest_recent" not in a:
        save(user, "longest_recent", round(told["longest_km"] / 1.609344, 1), now, "told")


def _got_it_told(line: str, told: dict) -> str:
    """The "Got it:" line with what they told us about their running added ("a half in 3:45 before")."""
    from core import onboarding_review as review
    bits = []
    if told.get("weekly_km"):
        bits.append(f"about {review._num(review._mi(told['weekly_km']))} mi a week")
    if told.get("race_km"):
        race = _race_words(told["race_km"])
        took = f" in {review._hm(told['race_minutes'])}" if told.get("race_minutes") else ""
        bits.append(f"a {race}{took} already done")
    if not bits:
        return line
    if not line:
        return "Got it: " + ", ".join(bits) + "."
    return line[:-1] + ", " + ", ".join(bits) + "."


def _defaults(user, now: datetime) -> list[str]:
    """Fill every remaining step that has a default; returns what was assumed, in plain words."""
    assumed = []
    while True:
        answers = db.profile_answers(user.id)
        step = next_step(answers, _stage(user))
        if step is None or "default" not in step:
            return assumed
        save(user, step["key"], step["default"], now, source="default")
        label = next((lb for lb, v in (step.get("buttons") or {}).items() if v == step["default"]), None)
        if label and step["key"] in ("days_per_week", "minutes_per_session", "bedtime", "wake_time"):
            assumed.append({"days_per_week": f"{label} days a week", "minutes_per_session": label,
                            "bedtime": f"bed at {label}", "wake_time": f"up at {label}"}[step["key"]])


def handle(user, text: str, now: datetime, use_fixtures: bool = False) -> Reply | None:
    """Their message while onboarding is open: the next question, the plan, or None (not an answer: the agent
    answers it, and coach.py adds the question after its reply). A goal answer given again with a new value is
    saved and said first ("Changed: aiming for 3:00 (was 2:15).", 1.6)."""
    asking = state(user) in (ASKING, AFTER)
    changed = _changed(user, text, now) if asking else ""
    told, rest = _told_while_asking(user, text, now) if asking else ("", text)
    step = next_step(db.profile_answers(user.id), _stage(user)) if asking else None
    only_changed = bool(changed) and step is not None and parse(step, rest, now.date()) in (UNCLEAR, NOT_ANSWER)
    if (rest != text and not re.search(r"\d", rest)) or only_changed:   # it only told us about their running, or
        reply = question_now(user)                                    # only changed an answer: the question again
    else:
        reply = _handle(user, rest, now, use_fixtures)
    said = "\n\n".join(x for x in (changed, told) if x)
    if not said:
        return reply
    if reply is None:
        reply = question_now(user) or Reply("")
    return Reply(f"{said}\n\n{reply.text}".strip(), reply.buttons, reply.edit)


# What their running is, said while a question is open: removed before the question's own answer is read ("I already
# do a half marathon in 3:45hrs" isn't 3 days a week).
TOLD_BITS = re.compile(r"\d+(?::\d\d)+\s*(?:h|hr|hrs|hours?)?|\d+(?:\.\d+)?\s*-?\s*(?:mi|miles?|km|k)\b\s*(?:a|per|/|each|"
                       r"every)\s*week|\d+(?:\.\d+)?\s*-?\s*(?:mi|miles?|km|k)\b|\d+\s*weeks?\s*ago", re.I)
BARE_RACE = re.compile(r"\s*(?:about |a |the |it'?s |its )?(13(?:\.1)?|26(?:\.2)?)\s*-?\s*mi(?:les?)?\W*|"
                       r"\s*(?:about |a |the )?(21(?:\.1)?|42(?:\.2)?)\s*-?\s*k(?:m)?\W*", re.I)


def _told_while_asking(user, text: str, now: datetime) -> tuple[str, str]:
    """Their running in their words while a question is open (onboarding v4, T1): a race they did with its time
    ("I already do a half marathon in 3:45hrs"), its distance alone ("13miles"), when it was ("About 5weeks ago"),
    their weekly miles. Saved as told_history; returns the line that says so and their text without those parts.
    ("", text) when it tells nothing, or when it is the open question's own answer (a distance to a distance
    question, a date to a date question, a button)."""
    from core import onboarding_review as review
    answers = db.profile_answers(user.id)
    step = next_step(answers, _stage(user))
    if step is None or _button(step, text) is not None or text.startswith(CALENDAR):
        return "", text
    today = now.date()
    if "recent_race" in extract_all(text, answers, today, step["key"]):
        return "", text                                # "I ran a marathon 2 weeks ago": the recent-race question's
    told = dict(review.read_told(text, today) or {})
    before = answers.get(review.TOLD) or {}
    if step["kind"] == "race_when" and (m := BARE_RACE.fullmatch(text)):      # "13miles": the race, not when
        told = {"race_km": 21.1 if (m.group(1) or "").startswith("13") or (m.group(2) or "").startswith("21")
                else 42.2}
    elif step["kind"] in ("distance", "past_date", "date", "race_when"):
        told = {k: v for k, v in told.items() if k in ("race_km", "race_minutes")}
    elif m := BARE_RACE.fullmatch(text):
        told["race_km"] = 21.1 if (m.group(1) or "").startswith("13") or (m.group(2) or "").startswith("21") else 42.2
    elif before.get("race_km") and not before.get("race_date") and len(text.split()) <= 5:
        when = review.read_when(text, today)
        if when:
            told["race_date"] = when
    if not told:
        return "", text
    _save_told_bits(user, told, text, now)
    if set(told) == {"race_date"}:
        return f"Got it: that race was {_ago(told['race_date'], today)}.", ""
    if set(told) == {"race_km"} and before.get("race_km") == told["race_km"]:
        return f"Got it: {'a half marathon' if told['race_km'] < 42 else 'a marathon'}.", ""   # its distance again
    return _got_it_told("", told), TOLD_BITS.sub(" ", text)


def _ago(iso: str, today: date) -> str:
    days = (today - date.fromisoformat(iso)).days
    return f"{round(days / 7)} weeks ago" if days >= 14 else f"{days} days ago" if days != 1 else "yesterday"


def _changed(user, text: str, now: datetime) -> str:
    """A goal question they already answered, answered again with a different value: saved, and the line that says
    so (""), never from a button press or a question to them."""
    answers = db.profile_answers(user.id)
    step = next_step(answers, _stage(user))
    if step is not None and _button(step, text) is not None:
        return ""
    found = extract_all(text, answers, now.date(), step["key"] if step else None, changing=True)
    goal = set(goal_keys()) | {"target_time"}
    new = {k: v for k, v in found.items() if k in goal and k in answers and answers[k] is not None
           and answers[k] != v}
    for key, value in new.items():
        save(user, key, value, now)
    return ("Changed: " + ", ".join(f"{SAID[k](v)} (was {_was(k, answers[k])})" for k, v in new.items()
                                    if k in SAID) + ".") if new else ""


def _was(key: str, value) -> str:
    """The earlier value, short: "2:15", "Mar 1", "4", "Saturdays"."""
    if key == "target_time":
        return f"{int(value) // 60}:{int(value) % 60:02d}"
    if key == "event_date":
        return _day_label(value)
    if key in ("days_per_week", "run_days", "lift_days"):
        return _n(value)
    if key == "long_session_day":
        return f"{value.title()}s"
    if key == "minutes_per_session":
        return f"{value} min"
    if key in ("bedtime", "wake_time"):
        return clock(value)
    if key in ("zip", "preferred_time"):
        return str(value)
    return SAID[key](value) if key in SAID else str(value)


def _model_read(user, text: str, step: dict, answers: dict, now: datetime) -> dict:
    """A typed answer code left unclear, read by the model (1.5): {key: value} kept only in their words, the
    current question's first. Their running goes to told_history (the running questions it covers count)."""
    from core import onboarding_words as words_
    model = words_.to_answers(words_.read(user, text), text, now.date(), persona(answers))
    if model["told"]:
        _save_told_bits(user, model["told"], text, now)
    found = {k: v for k, v in model["answers"].items() if _seedable(k, answers) and k not in answers}
    if model.get("limits"):
        db.set_profile(user.id, TOLD_LIMITS, model["limits"], "user", now)
    return found


def _handle(user, text: str, now: datetime, use_fixtures: bool = False) -> Reply | None:
    if state(user) == REVIEW:
        return _review(user, text, now, use_fixtures)
    if state(user) == APPLE:
        return _apple(user, text, now, use_fixtures)
    if state(user) == STARTING:
        return _start_when(user, text, now, use_fixtures)
    if state(user) not in (ASKING, AFTER):
        return None
    FIXTURES.set(use_fixtures)
    NOW.set(now)
    answers = db.profile_answers(user.id)
    step = next_step(answers, _stage(user))
    if step is None:
        return _stage_end(user, now, use_fixtures)
    today = now.date()
    if step["key"] == "event_date" and re.search(r"\b(no date|not sure|don'?t know|no race|none yet|not yet)\b",
                                                 text, re.I):
        save(user, "persona", "fit", now)              # no undated race plans: running to stay fit until a date comes
        nxt = next_step(db.profile_answers(user.id), _stage(user))
        return ask(nxt, NO_DATE_LINE + "\n\n", user, today)
    if re.search(settings()["just_the_plan"], text, re.I):
        for key, value in extract_all(re.sub(settings()["just_the_plan"], " ", text, flags=re.I), answers, today,
                                      step["key"]).items():
            save(user, key, value, now)                                # what else they said in it counts first
        db.set_profile(user.id, "_defaults", True, "user", now)       # the rest too, after any question asked now
        assumed = _defaults(user, now)
        nxt = next_step(db.profile_answers(user.id), _stage(user))
        said = f"I'll assume {', '.join(assumed)}. You can change anything later." if assumed else \
            "I'll use sensible defaults. You can change anything later."
        return ask(nxt, f"{said}\n\n", user, today) if nxt else _stage_end(user, now, use_fixtures, said)
    if step["kind"] == "date" and text.startswith(CALENDAR):          # ‹ › : another month, in place
        month = date.fromisoformat(text[len(CALENDAR):] + "-01")
        return Reply(f"{counter(step, answers)}\n{step['ask']}", calendar(today, month), edit=True)
    if step["kind"] == "multi":
        return _multi(user, step, text, now, use_fixtures)
    if step["key"] == "limits" and answers.get(CONFIRM_NONE):      # "Did you mean no injuries?" waits
        db.set_profile(user.id, CONFIRM_NONE, None, "code", now)
        if _norm(text) == _norm(YES_NONE) or re.fullmatch(r"\s*(yes|yep|yeah|y|right|correct|yes none)\W*", text,
                                                            re.I):
            return _saved_many(user, {"limits": "none"}, now, use_fixtures, confirm=False)
        if _norm(text) == _norm(TYPE_IT):
            return Reply(TYPE_IT_ASK)
    value = parse(step, text, today)
    if isinstance(value, OutOfRange):                  # "7" run days: why, in one line, then the question again
        return ask(step, f"{out_of_range_line(step, value)}\n\n", user, today)
    if step["key"] == "limits" and value is UNCLEAR and not extract_all(text, answers, today, step["key"]):
        db.set_profile(user.id, CONFIRM_NONE, True, "code", now)
        return Reply(CONFIRM_NONE_ASK, (Button(YES_NONE, YES_NONE), Button(TYPE_IT, TYPE_IT)))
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
    if value is UNCLEAR and not pressed:              # code couldn't read it: the model reads it, in their words only
        read = _model_read(user, text, step, answers, now)
        if step["key"] in read:
            value = read.pop(step["key"])
            return _saved_many(user, {step["key"]: value, **read}, now, use_fixtures, confirm=bool(read))
        if read or step["key"] in db.profile_answers(user.id):
            return _saved_many(user, read, now, use_fixtures)
    if value is UNCLEAR:
        retries = (db.onboarding_state(user.id) or {}).get("retries", 0)
        if retries >= 1 and ("default" in step or not step.get("required")):
            if "default" in step:
                save(user, step["key"], step["default"], now, source="default")
            else:
                db.set_profile(user.id, step["key"], None, "skipped", now)
            db.set_onboarding(user.id, state(user), now)
            nxt = next_step(db.profile_answers(user.id), _stage(user))
            return ask(nxt, "No problem, I'll skip that one for now.\n\n", user, today) if nxt else \
                _stage_end(user, now, use_fixtures)
        db.set_onboarding(user.id, state(user), now, retries + 1)
        return ask(step, AGAIN, user, today)
    if step["key"] == RACE_WHEN:
        return _race_when_answered(user, value, found, now, use_fixtures)
    if step["key"] == "recent_race" and value != "none" and answers.get(LONG_RUNS) and \
            "recent_race_date" not in found:
        return _saved_many(user, {step["key"]: value, **found}, now, use_fixtures, said=RACE_LAST_WEEKEND.format(
            race={21.1: "half", 42.2: "marathon"}.get(value, f"{value:g}K" if isinstance(value, (int, float)) else "race")))
    return _saved_many(user, {step["key"]: value, **found}, now, use_fixtures, confirm=bool(found))


FROM_REVIEW = "_race_when_from_review"     # "When was that?" asked at the review: the review is redone after it


def _race_when_answered(user, value, found: dict, now: datetime, use_fixtures: bool) -> Reply:
    """Their answer to "When was that?" said in one line, then the next question; asked at the review, the review
    redone (or how much they run now, when the race is all they told)."""
    from core import onboarding_review as review
    for key, v in {RACE_WHEN: value, **found}.items():
        save(user, key, v, now)
    line = _race_when_line(value, now.date())
    a = db.profile_answers(user.id)
    if a.get(FROM_REVIEW):
        db.set_profile(user.id, FROM_REVIEW, None, "code", now)
        db.set_onboarding(user.id, REVIEW, now)
        told = a.get(review.TOLD) or {}
        if not told.get("weekly_km") and not told.get("longest_km"):
            return Reply(f"{line}\n\n{review.ASK_CURRENT}")
        return plan_message(user, now, use_fixtures, line, told_ack=True)
    db.set_onboarding(user.id, ASKING, now)
    nxt = next_step(a, _stage(user))
    return ask(nxt, f"{line}\n\n", user, now.date()) if nxt else _stage_end(user, now, use_fixtures, line)


RACE_LAST_WEEKEND = ("I'll count that race as last weekend when I plan your recovery. If it was earlier, tell me, like "
                     "\u201cI ran the {race} 2 weeks ago\u201d.")


def _saved_many(user, found: dict, now: datetime, use_fixtures: bool, confirm: bool = True, said: str = "") -> Reply:
    """Save every answer read (each one sets what it sets), say so in one line (`said`: code's own line instead), then
    the next question."""
    for key, value in found.items():
        save(user, key, value, now)
    db.set_onboarding(user.id, state(user) if state(user) == AFTER else ASKING, now)
    if db.profile_answers(user.id).get("_defaults") and _stage(user) == "plan":
        _defaults(user, now)
    nxt = next_step(db.profile_answers(user.id), _stage(user))
    said = f"{said}\n\n" if said else f"{got_it(found)}\n\n" if confirm and got_it(found) else ""
    return ask(nxt, said, user, now.date()) if nxt else _stage_end(user, now, use_fixtures, said.strip())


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


def question_now(user, after_reply: bool = False) -> Reply | None:
    """The open question (to repeat after the agent answered something else), or None. `after_reply`: under the
    agent's reply to something else. The plan's own buttons are on the plan message, so nothing is added under
    replies while it waits (onboarding v3: "What should I change?" was added to every reply, even to "why")."""
    if state(user) == STARTING:
        return Reply(START_ASK, (Button(START_TODAY, START_TODAY), Button(START_TOMORROW, START_TOMORROW)))
    if state(user) == APPLE:
        return Reply(apple_ask(), (Button(APPLE_NOW, APPLE_NOW), Button(APPLE_LATER, APPLE_LATER)))
    if state(user) == REVIEW:
        if after_reply:
            return None
        goal = db.current_goal(user.id)
        if goal and goal["status"] != "proposed" and goal["status"] != "active":    # nothing to accept yet
            return Reply(CHANGE_ASK, (Button(CHANGE, CHANGE),))
        return Reply(REVIEW_ASK, review_buttons(user))
    answers = db.profile_answers(user.id)
    step = next_step(answers, _stage(user)) if state(user) in (ASKING, AFTER) else None
    if step and step["key"] == "limits" and answers.get(CONFIRM_NONE):
        return Reply(CONFIRM_NONE_ASK, (Button(YES_NONE, YES_NONE), Button(TYPE_IT, TYPE_IT)))
    return ask(step, "", user) if step else None


SHOWN = "_shown"          # the last plan message onboarding sent (the agent answers "why?" from it)


def shown_plan(user) -> str | None:
    return db.profile_answers(user.id).get(SHOWN)


# --- the end: the coach's plan (code-built, worded by the model) ---------------------------------------------------

REVIEW_ASK = "Does that look right?"
REVIEW_BUTTONS = (Button(LOOKS_RIGHT, LOOKS_RIGHT), Button(CHANGE, CHANGE))
CONSENT = "consent"


def consented(user) -> bool:
    return bool(db.profile_answers(user.id).get(CONSENT))


def review_buttons(user) -> tuple[Button, ...]:
    """[Looks right, I agree] until they've agreed (the storage text is on the plan message), then [Looks right]."""
    first = LOOKS_RIGHT if consented(user) else LOOKS_RIGHT_AGREE
    return (Button(first, first), Button(CHANGE, CHANGE))


def _with_consent(user, text: str) -> str:
    """The plan, then the storage text right above [Looks right, I agree], until they've agreed (config
    `consent_text`)."""
    return text if consented(user) else f"{text}\n\n{settings()['consent_text'].strip()}"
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


def _remember_notes(user, a: dict, answered: bool = False) -> None:
    """Diet and limits become saved facts (once: a second onboarding doesn't repeat them)."""
    from core import memory
    if answered and a.get("diet"):             # a new answer replaces the diet fact an earlier one saved
        memory.forget(user, [f["id"] for f in memory.facts(user) if f["kind"] == "diet" and f["text"] in
                             DIET_FACTS.values() and f["text"] != DIET_FACTS.get(a["diet"])])
    have = {f["text"] for f in memory.facts(user)}
    if a.get("diet") not in (None, "none"):
        diet = DIET_FACTS.get(a["diet"], a["diet"])
        if diet not in have:
            memory.remember(user, diet, "diet")
    if a.get("limits") not in (None, "none"):
        fact = f"Injury or limit to plan around: {a['limits']}"
        if fact not in have:
            memory.remember(user, fact, "context")


def plan_message(user, now: datetime, use_fixtures: bool = False, said: str = "", changed="",
                 told_ack: bool = False) -> Reply:
    """The plan message (below), kept so a question about it ("why?") is answered from what they saw."""
    reply = _plan_message(user, now, use_fixtures, said, changed, told_ack)
    db.set_profile(user.id, SHOWN, reply.text, "code", now)
    return reply


def _shorter_long_run(data: dict, plan: dict) -> list[str]:
    """Their told long run is most of their week, so the plan's starts shorter (steady.LONG_SHARE_MAX): said."""
    told, first = (data.get("told") or {}).get("longest_mi"), plan.get("first_long_mi")
    if not told or not first or told - first < 1:
        return []
    from core.onboarding_review import _num
    return [f"Your long run starts at about {_num(first)} mi instead of {_num(told)}, so a "
            f"{_num(plan['first_week_mi'])}-mi week still has its other runs."]


def _plan_message(user, now: datetime, use_fixtures: bool = False, said: str = "", changed="",
                  told_ack: bool = False) -> Reply:
    """The coach's review, then the plan: the totals line, the next 3 days, [Looks right] [Change something]
    (onboarding v3). Never a dead end: when it can't be built as asked, a gentler plan that can, said plainly; a race
    date too soon gets the options that keep it or move it, each checked first."""
    from core import onboarding_review as review
    from core.day import day_of
    FIXTURES.set(use_fixtures)
    NOW.set(now)
    user = users.get(user.id)
    a = db.profile_answers(user.id)
    _set_defaults_not_asked(user, now)
    _remember_notes(user, a)
    db.set_onboarding(user.id, REVIEW, now)
    day = day_of(user, now)
    if "goals" not in user.enabled_modules:
        return Reply(_with_consent(user, "\n\n".join(x for x in (said, DONE_TEXT) if x)), review_buttons(user))
    if "places" not in a:                        # personas that don't lift: the default, not asked (said in chat)
        save(user, "places", step_of("places")["default"], now, "default")
        a = db.profile_answers(user.id)
    builder = builder_of(a)
    gentler: list[str] = []
    kept = builder == "race" and a.get(OPTION_KEY) in OPTIONS
    if kept:
        built = _build_kept_date(user, a, day, now, use_fixtures, a[OPTION_KEY] == "conditioning")
    elif builder in ("race", "steady"):
        built = (_build_program if builder == "race" else _build_steady)(user, a, day, now, use_fixtures)
        if isinstance(built, str) and builder == "race":
            preview = (db.current_goal(user.id) or {}).get("preview_json") or {}
            if preview.get("earliest_event"):
                return _race_options(user, a, day, now, use_fixtures, said, changed)
    if builder in ("race", "steady") and isinstance(built, str):
        try:
            built, gentler = _ladder(user, a, day, now, use_fixtures, builder, built)
        except RuntimeError as e:             # never seen (the sweep): weekly targets, still a plan, and an alert
            log.warning("onboarding ladder found no plan (%s)", str(e)[:80])
            builder = "targets"
    data = review.data_facts(user, day, now, use_fixtures)
    rf = {"persona": persona(a), "goal_words": _goal_words(a), "data": data, "gentler": gentler,
          "changed": None if callable(changed) else changed or None, "told_ack": told_ack,
          "race_not_base": review.race_not_base_line(a.get(review.TOLD), day)}
    if builder in ("race", "steady") and not isinstance(built, str):
        goal, t, days, p, _ = built
        rf["plan"] = review.plan_facts(t, days, p)
        rf["gentler"] = gentler + _fewer_than_asked(a, rf["plan"]) + \
            (_shorter_long_run(data, rf["plan"]) if builder == "steady" else [])
        m = _service().answers(goal).get("mix")
        if m:                    # a goal in their own words: why this mix (its reason, or a starting mix)
            from modules.goals import mix as mixes
            rf["mix"] = {"why": mixes.config()["mixes"][m["name"]]["why"] if not m.get("drafted") else
                         "No published plan fits it exactly, so I weighted the blocks from your goal.",
                         "runs": bool(m["weights"].get("run"))}
        if builder == "race":
            rf["race"] = _race_facts(user, goal, t, days, day, now, use_fixtures, a, kept)
        facts = (_program_facts if builder == "race" else _steady_facts)(user, a, built, day, now, use_fixtures)
    else:
        facts = _targets_facts(user, a, day, now, use_fixtures)
    deficit = _deficit_line(user, a)
    if deficit:
        rf["deficit"] = deficit
    if callable(changed):                          # what their words changed, from code's numbers before and after
        rf["changed"] = changed({"plan": rf.get("plan"), "race": rf.get("race")})
    code = review.code_text(rf)
    db.set_profile(user.id, REVIEW_FACTS, {"plan": rf.get("plan"), "race": rf.get("race")}, "code", now)
    text = review.worded(user, rf, code) + "\n\n" + plan_text(facts, review=True).replace(
        BLOCK, facts.get("block") or "").replace("\n\n", "\n")
    buttons = review_buttons(user)
    if facts.get("later"):                      # their date kept: the full program's later date, one tap away
        later = facts["later"]
        buttons = buttons + (Button(f"Race on {later:%b} {later.day}", f"race {later:%b} {later.day}"),)
    return Reply("\n\n".join(x for x in (said, _with_consent(user, text.strip())) if x), buttons)


OPTION_KEY = "race_option"           # their tap on a race date that comes too soon: finish | conditioning
OPTIONS = {"finish": "Same date, finish strong", "conditioning": "Same date, extra conditioning"}
REVIEW_FACTS = "_review_facts"       # the last review's plan and race numbers (what a redo compares against)


def mix_for(user, words: str) -> dict:
    """Their goal in their own words as a mix (modules/goals/mix.py): a curated one their words name, else a drafted
    one (one structured call, job template_draft: weights over the block list only, clamped by code; a failed call:
    an even starting mix). Their words are kept."""
    from modules.goals import mix as mixes
    name = mixes.match(words)
    if name:
        return {**mixes.curated(name), "words": words}
    try:
        weights = _draft_weights(user, words)
    except Exception as e:                       # the model failing never stops onboarding: an even starting mix
        log.warning("mix draft failed (%s)", type(e).__name__)
        weights = {"run": 1, "strength_full": 1, "conditioning": 1, "mobility": 1, "core": 1}
    return mixes.drafted(weights, words.split(";")[-1].strip() or words)


def _draft_weights(user, words: str) -> dict:
    """The model's weights for their goal, from the block list only (job template_draft)."""
    from pydantic import BaseModel, Field
    from core import llm
    from modules.goals import mix as mixes
    fields = {name: (int, Field(ge=0, le=b["clamp"][1], description=b["label"])) for name, b in mixes.blocks().items()}
    from pydantic import create_model
    Weights = create_model("MixWeights", **fields)
    blocks = "\n".join(f"- {name}: {b['label']} (0 to {b['clamp'][1]})" for name, b in mixes.blocks().items())
    system = (ROOT / "prompts" / "mix_draft.md").read_text().replace("{blocks}", blocks)
    found = llm.structured_call("mix_draft", Weights, system, words[:300], user.id, job="template_draft")
    return found.model_dump()


def _goal_words(a: dict) -> str | None:
    """Their own goal, when they gave one in words that matched no path (asked once more), or a mix's."""
    if persona(a) == "mix" and a.get("goal_text"):
        return str(a["goal_text"]).split(";")[-1].strip() or None
    if a.get("goal_more") is None or not a.get("goal_text"):
        return None
    return str(a["goal_text"]).split(";")[0].strip() or None


def _fewer_than_asked(a: dict, plan: dict) -> list[str]:
    """What the plan holds that's less than they asked, and why, in one line each. Every count is read from the
    built plan (onboarding v3 follow-ups: the review said 3 lift days beside a plan with 2)."""
    out = []
    p = persona(a)
    asked = a.get("run_days") if p in ("fit", "both") else None
    if asked and plan["runs"] < int(asked) and plan["runs"]:
        shown = _n(a.get(f"run_days{RANGE_SUFFIX}") or asked)
        lifts = plan["lifts"] if p == "both" else 0
        out.append(f"You asked for {shown} run days; with " +
                   (f"{lifts} lift {'day' if lifts == 1 else 'days'} and " if lifts else "") +
                   f"a rest day each week, {plan['runs']} runs fit for now.")
    days = _days_asked(a)
    which = "usual" if days and plan.get("days") is not None and plan["days"] < days else \
        "first" if days and plan.get("first_days") is not None and plan["first_days"] < days else None
    if which:
        n = plan["days"] if which == "usual" else plan["first_days"]
        easy = plan.get("optional_days" if which == "usual" else "first_optional") or 0
        what = "A usual week" if which == "usual" else "Week 1"
        if easy:            # the day isn't empty: an optional easy walk or mobility session, no run load
            out.append(f"{what} has {n} training days and {easy} optional {_n_min()}-min walk or mobility "
                       f"{'session' if easy == 1 else 'sessions'}: another run would grow your running faster than "
                       f"is safe, so that day stays easy for now.")
        else:
            out.append(f"{what} has {n} training days, not {days}: another run would grow your running faster than "
                       f"is safe, so that day stays off for now.")
    return out


def _n_min() -> int:
    from modules.goals import generator
    return generator.SPARE_EASY_MIN


def _days_asked(a: dict) -> int | None:
    """The training days a week they gave us (the top of each range): runs + lifts for Hybrid, at most 6."""
    p = persona(a)
    if p == "both" and a.get("run_days"):
        return min(6, int(a["run_days"]) + int(a.get("lift_days") or 2))
    return None


def _race_facts(user, goal, t, days, day: date, now: datetime, use_fixtures: bool, a: dict, kept: bool) -> dict:
    """The race in numbers: its date, weeks out, weeks the plan needs, the target and the finish prediction; for a
    date kept with a gentler build, the long run it reaches by race week."""
    from core import onboarding_review as review
    from modules.goals import service
    event = date.fromisoformat(goal["event_date"])
    preview = goal.get("preview_json") or {}
    out = {"date": review._day(event), "weeks_left": preview.get("weeks_left"),
           "weeks_needed": preview.get("weeks_needed"), "fits": True}
    if kept:
        rw = service.answers(goal).get("run_walk")
        out["kept"] = {"long_mi": review.longest_by(t, days, event), "conditioning": a.get(OPTION_KEY) ==
                       "conditioning", "run_walk": content_words(rw) if rw else None}
    out["time"] = review.race_time(days, event)["words"]
    longest = review.longest_by(t, days, event)
    pace = service.answers(goal).get("easy_pace")
    if longest:                                       # the longest run in time at their pace ("about 2 h 40")
        out["longest_mi"] = longest
        out["longest_time"] = review.run_time(longest * review.MILE * float(pace)) if pace else None
    target = a.get("target_time")
    if isinstance(target, (int, float)):
        out["target"] = review._hm(target)
        finish = service.finish_for(user, goal, t, day, now, use_fixtures) or {}
        if finish.get("predicted_minutes"):
            out["predicted"] = review._hm(finish["predicted_minutes"])
            out["within"] = bool(finish.get("within"))
    return out


def _ladder(user, a: dict, day: date, now: datetime, use_fixtures: bool, builder: str, why: str):
    """It didn't build as asked: gentler versions until one does, each said in one line. Longer sessions when theirs
    are too short for the plan, then the bottom of their days range, then (steady) the gentlest start or (race) their
    date kept with a gentler build. Every rung goes through the same generator and checks."""
    build = _build_program if builder == "race" else _build_steady
    m = TOO_LITTLE_TIME.search(why)
    if m:
        need = _length_that_works(user, day, now, use_fixtures, int(m.group(1)), False)
        if need:
            tried = build(user, {**a, "minutes_per_session": need}, day, now, use_fixtures)
            if not isinstance(tried, str):
                save(user, "minutes_per_session", need, now, "code")
                return tried, [f"Some of your sessions need up to {m.group(1)} min, so I set sessions to {need} "
                               f"min. Tell me if that's too long."]
    key = RANGE_OF.get(persona(a))
    found = a.get(f"{key}{RANGE_SUFFIX}") if key else None
    if found and found["low"] < found["high"]:
        tried = build(user, {**a, key: found["low"]}, day, now, use_fixtures)
        if not isinstance(tried, str):
            return tried, [f"I planned {found['low']} days a week, the bottom of your range, so the first weeks stay "
                           f"within what's safe to build. We'll add a day when the weeks are steady."]
    if builder == "race" and a.get("event_date"):
        tried = _build_kept_date(user, a, day, now, use_fixtures, False)
        if not isinstance(tried, str):
            return tried, ["I kept your date with a gentler build, so finishing strong is the goal."]
    gentlest = {**a, "persona": "new" if persona(a) == "new" else persona(a), "run_days": 3, "lift_days": 2,
                "weekly_km": 0.0, "days_per_week": 3, "focus": "consistent"}
    tried = _build_steady(user, gentlest, day, now, use_fixtures)
    if not isinstance(tried, str):
        return tried, ["I started you gentler than you asked: 3 easy days a week, building from short runs. We'll "
                       "add more as the weeks go well."]
    raise RuntimeError(f"no plan at any rung: {why}")


def _kept_profile(user, a: dict, day: date, now: datetime, use_fixtures: bool):
    """Their plan profile for a kept race date, without saving anything (the half-marathon template's view)."""
    from modules.goals import profile as profiles, service
    base = service.template_for("half marathon")
    start = day + timedelta(days=1)
    sig = service.signals_for(user, use_fixtures, start - timedelta(days=service.PROFILE_DAYS),
                              start - timedelta(days=1), now)
    their = {k: a[k] for k in GOAL_ANSWERS if a.get(k) is not None}
    level = level_from_data(user, day, now, use_fixtures)
    told_pace = (a.get(review_told_key()) or {}).get("pace_min_km")
    their.update(level=level, rest_days=user.goals().get("rest_days") or [])
    their["easy_pace"] = told_pace or profiles.from_data(base, sig, start).get("easy_pace") or DEFAULT_PACE[level]
    from core import onboarding_review as review
    told = review.told_history(a.get(review.TOLD))
    if told:
        their["told_run"] = told
    return profiles.build(base, their, sig, start, db.active_limits(user.id)), their, start


def _preview_kept(user, a: dict, day: date, now: datetime, use_fixtures: bool, conditioning: bool) -> dict | None:
    """A kept-date plan, built and checked but not saved: {"long_mi"} when it passes, else None."""
    from core import onboarding_review as review
    from modules.goals import feasibility, service, steady
    try:
        p, their, start = _kept_profile(user, a, day, now, use_fixtures)
        event = date.fromisoformat(a["event_date"])
        t = steady.race_template(their, p.history, feasibility.weeks_until(start, event, p.anchor_weekday),
                                 conditioning)
        best = service.best_plan(t, p, start, event, {}, {})
    except Exception:
        return None
    if best["plan"] is None:
        return None
    return {"long_mi": review.longest_by(t, best["plan"]["days"], event)}


def _build_kept_date(user, a: dict, day: date, now: datetime, use_fixtures: bool, conditioning: bool):
    """Their race date kept with a gentler build (`steady.race_template`), proposed: (goal, template, days, profile,
    short), or why not."""
    from modules.goals import feasibility, service, steady
    p, their, start = _kept_profile(user, a, day, now, use_fixtures)
    event = date.fromisoformat(a["event_date"])
    t = steady.race_template(their, p.history, feasibility.weeks_until(start, event, p.anchor_weekday), conditioning)
    db.end_goals(user.id)
    goal = db.add_goal(user.id, "Finish your half marathon", t.name, event, "setting_up")
    for key, value in their.items():
        if key not in ("told_run", "rest_days"):
            db.set_goal_answer(goal["id"], key, value, "user")
    db.set_goal_answer(goal["id"], "limits", "none" if a.get("limits") in (None, "none") else "saved", "user")
    db.set_goal_answer(goal["id"], "target_time", "none", "user")
    db.set_goal_answer(goal["id"], "finish_weeks", [w.model_dump() for w in t.variants[t.name].weeks], "code")
    rw = _run_walk(user, a, day, now, use_fixtures)
    if rw:
        db.set_goal_answer(goal["id"], "run_walk", rw, "code")
    _save_range(goal["id"], "race", a)
    text, _ = service.proposal(user, db.get_goal(goal["id"]), day, now, use_fixtures)
    goal = db.get_goal(goal["id"])
    if goal["status"] != "proposed":
        return text
    days, profile, short = service.planned_days(user, goal, day, now, use_fixtures)
    return goal, service.template_of(goal), days, profile, short


def _run_walk(user, a: dict, day: date, now: datetime, use_fixtures: bool) -> dict | None:
    """Run-walk intervals for a kept date when they're newer to running (no runs recorded and nothing told, or under
    about 10 mi a week), else None (steady.run_walk_for)."""
    from core import onboarding_review as review
    from modules.goals import steady
    data = review.data_facts(user, day, now, use_fixtures)
    told = data.get("told") or {}
    weekly = told.get("weekly_mi") or data["weekly_mi"]
    return steady.run_walk_for(weekly or 0, data["no_runs"] and not told)


OPTION_LINES = {
    "finish": "{label}: the long run builds first, only as far as is safe, to about {long} mi by race week; midweek "
              "runs stay short and easy.{walk} {gap}",
    "conditioning": "{label}: the same running, plus easy bike, elliptical, strength and mobility work that adds no "
                    "running load, with a short second session on days that allow it. More running in a short time "
                    "raises injury risk, more so for newer runners, so the extra work is off your feet.",
    "later": "{label}: the full program, with the time to build up properly."}
PICK_WHY = {"finish": "you're newer to running, so finishing comfortably comes first",
            "conditioning": "you're close to the level the program needs, so the extra fitness can come off your feet",
            "later": "your date is less than half the time the program needs"}
NEWER_MI = __import__("modules.goals.steady", fromlist=["NEWER_MI"]).NEWER_MI   # config/finish_strong.yaml


def _race_options(user, a: dict, day: date, now: datetime, use_fixtures: bool, said: str = "",
                  changed="") -> Reply:
    """A race date that comes too soon: the review, then 2-3 options each built and checked first (their date with
    a finish-strong build, their date with extra conditioning, the earliest date that fits), the coach's pick
    marked with one line of why. No plan until they tap one; nothing is picked for them."""
    from core import onboarding_review as review
    preview = (db.current_goal(user.id) or {}).get("preview_json") or {}
    earliest = preview["earliest_event"]
    earliest = earliest if isinstance(earliest, date) else date.fromisoformat(str(earliest))
    event = date.fromisoformat(a["event_date"])
    data = review.data_facts(user, day, now, use_fixtures)
    rf = {"persona": "race", "goal_words": None, "data": data,
          "race": {"date": review._day(event), "weeks_left": preview.get("weeks_left"),
                   "weeks_needed": preview.get("weeks_needed"), "fits": False, "earliest": review._day(earliest),
                   **_weeks_parts(preview, data)},
          "race_not_base": review.race_not_base_line(a.get(review.TOLD), day)}
    rf["changed"] = (changed({"plan": None, "race": rf["race"]}) if callable(changed) else changed) or None
    shown = {}
    finish = _preview_kept(user, a, day, now, use_fixtures, False)
    if finish and finish["long_mi"]:
        rw = _run_walk(user, a, day, now, use_fixtures)
        walk = f" Runs are run-walk from the start: {content_words(rw)}." if rw else ""
        shown["finish"] = OPTION_LINES["finish"].format(label=OPTIONS["finish"], long=f"{finish['long_mi']:g}",
                                                        walk=walk, gap=gap_line(finish["long_mi"]) or
                                                        "Race at an easy pace, and finishing strong is the goal.")
    if _preview_kept(user, a, day, now, use_fixtures, True):
        shown["conditioning"] = OPTION_LINES["conditioning"].format(label=OPTIONS["conditioning"])
    later = f"Race on {earliest:%b} {earliest.day}"
    db.set_profile(user.id, RACE_EARLIEST, earliest.isoformat(), "code", now)    # the later date, beside a kept one
    shown["later"] = OPTION_LINES["later"].format(label=later)
    told = data.get("told") or {}
    weekly = told.get("weekly_mi") or data["weekly_mi"]
    needed, left = preview.get("weeks_needed") or 0, preview.get("weeks_left") or 0
    pick = "later" if needed > 2 * left else "finish" if (data["no_runs"] and not told) or weekly < NEWER_MI else \
        "conditioning"
    pick = pick if pick in shown else "later"
    code = review.code_text(rf)
    words = review.worded(user, rf, code)
    labels = {"finish": OPTIONS["finish"], "conditioning": OPTIONS["conditioning"], "later": later}
    lines = [f"• {line}" for line in shown.values()]
    text = "\n\n".join([words, "\n".join(lines), f"My pick: {labels[pick]}, because {PICK_WHY[pick]}."])
    buttons = tuple(Button(labels[k], labels[k] if k != "later" else f"race {earliest:%b} {earliest.day}")
                    for k in shown) + (Button(CHANGE, CHANGE),)
    db.set_profile(user.id, REVIEW_FACTS, {"race": rf["race"]}, "code", now)
    return Reply("\n\n".join(x for x in (said, text) if x), buttons)


def _weeks_parts(preview: dict, data: dict) -> dict:
    """What the weeks needed are made of (feasibility.assess): build-up, recovery and program weeks, and the weekly
    miles the build-up starts from (what they told us, else their recorded runs; none = "where you are")."""
    build, recovery = len(preview.get("build_up") or []), len(preview.get("recovery") or [])
    needed = preview.get("weeks_needed") or 0
    told = data.get("told") or {}
    start = told.get("weekly_mi") or (data.get("weekly_mi") if not data.get("no_runs") else None)
    return {"build_weeks": build, "recovery_weeks": recovery, "program_weeks": needed - build - recovery or None,
            "from_mi": round(start) if start and start >= 1 else start or None}


RACE_EARLIEST = "race_earliest"     # the earliest date the full program fits (offered again beside a kept date)
HALF_MI = 13.1


def gap_line(long_mi: float | None, race_mi: float = HALF_MI) -> str | None:
    """"Your longest run before race day is about 4.6 mi; the race is 13.1 mi. Run-walk the whole race; finishing
    is the goal." when the plan's longest run is shorter than the race (finish strong), else None."""
    if not long_mi or long_mi >= race_mi:
        return None
    return (f"Your longest run before race day is about {long_mi:g} mi; the race is {race_mi:g} mi. Run-walk the "
            f"whole race; finishing is the goal.")


def content_words(rw: dict) -> str:
    from modules.goals import content
    return content.run_walk_words(rw)


def _deficit_line(user, a: dict) -> str | None:
    """The review's line about food targets for Lose fat or Lean and toned (part E); None otherwise."""
    from modules.nutrition import deficit
    return deficit.review_line(users.get(user.id), a, _device_body(user))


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


STEADY_ANSWERS = ("run_days", "weekly_km", "focus", "long_cap_km", "lift_days", "strength_focus", "strength_goal",
                  "easy_runs", "minutes_per_session", "equipment", "persona", "mix")
RANGE_OF = {"race": "days_per_week", "new": "days_per_week", "mix": "days_per_week", "fit": "run_days", "both": "run_days",
            "strength": "lift_days"}         # the range the coach adjusts week by week, per persona


def _save_range(goal_id: int, p: str, a: dict) -> None:
    """The range they picked for the count that shapes their week (modules/goals/range_adapt.py reads it)."""
    key = RANGE_OF.get(p)
    found = a.get(f"{key}{RANGE_SUFFIX}") if key else None
    if found:
        db.set_goal_answer(goal_id, "range_key", key, "user")
        db.set_goal_answer(goal_id, "range_low", int(found["low"]), "user")
        db.set_goal_answer(goal_id, "range_high", int(found["high"]), "user")


def mixes_starting(words: str) -> str:
    from modules.goals import mix as mixes
    return mixes.starting(words)


def _service():
    from modules.goals import service
    return service


def review_told_key() -> str:
    from core import onboarding_review as review
    return review.TOLD


def level_from_data(user, day: date, now: datetime, use_fixtures: bool) -> str:
    """How much they run now, from their recorded runs over 4 weeks (onboarding v3: no longer a question): none =
    new, under 8 = some, else regular. What they told us at the review wins over "none" (follow-ups, 2026-12-05)."""
    from core import onboarding_review as review
    from modules.goals import service, signals
    told = review.told_level(db.profile_answers(user.id).get(review.TOLD), day)
    try:
        t = service.template_for("half marathon")
        sig = service.signals_for(user, use_fixtures, day - timedelta(days=28), day, now)
        kinds = sorted({k for d in t.disciplines.values() if d.measure == "km" for k in d.kinds})
        n = len([r for r in signals.runs(sig, kinds, day - timedelta(days=28), day) if r.get("distance_km")])
    except Exception:
        n = 0
    found = "new" if n == 0 else "some" if n < 8 else "regular"
    order = ("new", "some", "regular")
    return max(found, told, key=order.index) if told else found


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
    _save_range(goal["id"], p, a)
    _save_recent_race(goal["id"], a)
    lifts = int(a.get("lift_days") or 0) if p == "strength" else int(a.get("lift_days") or 2) if p == "both" else \
        (2 if a.get("focus") == "stronger" else 0)
    from modules.nutrition import deficit
    if a.get("strength_goal") in deficit.GOALS and lifts < deficit.settings()["min_lifts"]:
        lifts = deficit.settings()["min_lifts"]                  # dieting keeps at least 2 lifts (muscle)
        db.set_goal_answer(goal["id"], "lift_days", lifts, "code")
    runs = (2 if a.get("easy_runs") == "yes" else 0) if p == "strength" else \
        int(a.get("days_per_week") or 3) if p in ("new", "mix") else int(a.get("run_days") or 3)
    if p == "mix":
        lifts = 0
        db.set_goal_answer(goal["id"], "mix", a.get("mix") or mix_for(user, a.get("goal_text") or ""), "user")
    db.set_goal_answer(goal["id"], "days_per_week", min(6, runs + lifts) if p not in ("new", "mix") else runs, "user")
    db.set_goal_answer(goal["id"], "long_session_day", a.get("long_session_day") or "sunday", "user")
    from core import onboarding_review as review
    told = a.get(review.TOLD) or {}
    level = review.told_level(told, day) or ("new" if p == "new" or p == "mix" and not _runs_lately(user) else "some")
    db.set_goal_answer(goal["id"], "level", level, "user")
    for key, value in (("told_weekly_km", told.get("weekly_km")), ("told_long_km", told.get("longest_km"))):
        if value:                         # week 1 never below what they told us (steady.weeks_for)
            db.set_goal_answer(goal["id"], key, float(value), "told")
    db.set_goal_answer(goal["id"], "limits", "none" if a.get("limits") in (None, "none") else "saved", "user")
    t = service.template_of(db.get_goal(goal["id"]))
    sig = service.signals_for(user, use_fixtures, day - timedelta(days=service.PROFILE_DAYS), day, now)
    service.refresh_data_answers(db.get_goal(goal["id"]), t, sig, day + timedelta(days=1))
    if told.get("pace_min_km"):                                       # their pace when they gave one
        db.set_goal_answer(goal["id"], "easy_pace", float(told["pace_min_km"]), "told")
    elif service.answers(db.get_goal(goal["id"])).get("easy_pace") is None:
        db.set_goal_answer(goal["id"], "easy_pace", DEFAULT_PACE[level], "default")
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
    recovery = len({d["week"] for d in days if d["phase"] == "recovery"})
    longs = [x for d in days for x in d["sessions"] if t.session_type(x["discipline"], x["type"]).long]
    m = _service().answers(goal).get("mix")
    mix_facts = None
    if m:
        from modules.goals import mix as mixes
        mix_facts = {"week": mixes.describe_sessions(sessions),
                     "supports": mixes.supports(m), "words": m.get("words") if m.get("drafted") else None}
    return {"kind": "steady", "persona": persona(a), "shaped": _shaped(a), "runs": len(runs), "mix": mix_facts,
            "miles": units.distance(sum(x.get("amount") or 0 for x in runs)), "lifts": len(lifts),
            "focus": a.get("focus"), "build_weeks": build, "recovery": recovery,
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


def _save_recent_race(goal_id: int, a: dict) -> None:
    """A race they ran lately, on the goal: the plan starts with easy recovery weeks (service.recovery_for)."""
    if a.get("recent_race") not in (None, "none") and a.get("recent_race_date"):
        db.set_goal_answer(goal_id, "recent_race_km", float(a["recent_race"]), "user")
        db.set_goal_answer(goal_id, "recent_race_date", a["recent_race_date"], "user")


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
    level = LEVEL_GOAL.get(a.get("level")) or level_from_data(user, day, now, use_fixtures)
    db.set_goal_answer(goal["id"], "level", level, "user")
    db.set_goal_answer(goal["id"], "limits", "none" if a.get("limits") in (None, "none") else "saved", "user")
    db.set_goal_answer(goal["id"], "target_time", a.get("target_time") or "none", "user")
    _save_range(goal["id"], "race", a)
    _save_recent_race(goal["id"], a)
    sig = service.signals_for(user, use_fixtures, day - timedelta(days=service.PROFILE_DAYS), day, now)
    service.refresh_data_answers(goal, template, sig, day + timedelta(days=1))
    told_pace = (a.get(review_told_key()) or {}).get("pace_min_km")
    if told_pace:                                                           # their pace when they gave one
        db.set_goal_answer(goal["id"], "easy_pace", float(told_pace), "told")
    elif service.answers(db.get_goal(goal["id"])).get("easy_pace") is None:   # no runs yet: a starting pace
        db.set_goal_answer(goal["id"], "easy_pace", DEFAULT_PACE[level], "default")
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
    from core import onboarding_review as review
    rw = _service().answers(goal).get("run_walk")
    from modules.goals import steady
    gap = later = None
    if event and goal["template"] in steady.RACE_OPTIONS:      # their date kept: the gap said plainly, the later date
        gap = gap_line(review.longest_by(t, days, event))
        found = db.profile_answers(user.id).get(RACE_EARLIEST)
        later = date.fromisoformat(found) if gap and found else None
    span = review.race_time(days, event) if event else None
    return {"kind": "program", "shaped": _shaped(a), "event": event, "days_left": (event - day).days if event else None,
            "race_time": (span["words"] if span["short_first"] else f"{span['words']} away") if span else None,
            "gap": gap, "later": later,
            "run_walk": content_words(rw) if rw else None,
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
    answers = db.profile_answers(user.id)
    filled = content.fill(t, [dict(d, sessions=[dict(x) for x in d["sessions"]]) for d in days], p,
                          answers.get("equipment"), answers.get("strength_goal"),
                          _service().answers(goal).get("run_walk") if goal else None)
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
    level = a.get("level") or level_from_data(user, day, now, use_fixtures)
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


def _recovery_line(weeks: int) -> str:
    return (f"It starts with {weeks} easy recovery week{'s' if weeks > 1 else ''} after your race (easy runs only), "
            f"then picks up at your level.")


def plan_text(f: dict, review: bool = False) -> str:
    """The closing message from code's facts: every count and date is the program's. Under the coach's review
    (onboarding v3) what shaped it and the build-up weeks are left out: the review says them, with the why."""
    lines = [f"{f['shaped']}."] if f["shaped"] and not review else []
    if f["kind"] == "program":
        if f["event"]:
            lines.append(f"Race day is {f['event']:%a %b} {f['event'].day}: {f['race_time']}. "
                         f"We're aiming for about {f['training_days']} training days: roughly {f['runs']} runs "
                         f"({f['long']} of them long)" + (f" and {f['strength']} strength sessions." if f["strength"]
                                                          else "."))
        else:
            lines.append(f"No race date yet, so here are your first {FIRST_WEEKS} weeks: about {f['training_days']} "
                         f"training days, {f['runs']} runs ({f['long']} long)" +
                         (f" and {f['strength']} strength sessions." if f["strength"] else "."))
            lines += [f"Week {w['week']}: {w['runs']} runs" + (f" (long {w['long']})" if w["long"] else "") +
                      (f", {w['strength']} strength" if w["strength"] else "") for w in f["weekly"]]
        if f.get("run_walk"):
            lines.append(f"Runs are run-walk from the start: {f['run_walk']}.")
        if f.get("gap"):
            lines.append(f["gap"])
            if f.get("later"):
                lines.append(f"Or race on {f['later']:%b} {f['later'].day}, with the time to build up properly.")
        if f.get("recovery"):
            lines.append(_recovery_line(f["recovery"]))
        b = f.get("build_up")
        if b and not review:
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
    elif f["kind"] == "steady" and f.get("mix"):            # a goal in their own words: the mix, and its basis
        lines.append(f"Your week: {f['mix']['week']}.")
        if f["mix"].get("supports"):            # what the source supports; the weights are ours (never "Based on")
            lines.append(f["mix"]["supports"])
        elif f["mix"].get("words"):
            lines.append(mixes_starting(f["mix"]["words"]))
        if f.get("capped_at") and f["runs"]:
            lines.append(f"Midweek runs are capped at your {f['capped_at']} min.")
        lines.append(BLOCK)
        lines.append(personas()["personas"]["mix"]["close"])
    elif f["kind"] == "steady":
        parts = [f"{f['runs']} run{'s' if f['runs'] != 1 else ''}, about {f['miles']}" if f["runs"] else "",
                 f"{f['lifts']} lift{'s' if f['lifts'] != 1 else ''}" if f["lifts"] else ""]
        lines.append("Your week: " + ", ".join(x for x in parts if x) + ".")
        if f.get("recovery"):
            lines.append(_recovery_line(f["recovery"]))
        if f["build_weeks"] and not review:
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
    if can_accept and (_norm(text) in (_norm(LOOKS_RIGHT), _norm(LOOKS_RIGHT_AGREE)) or re.fullmatch(
            r"\s*(yes|yep|yeah|looks (right|good)|correct|ok|okay|perfect|great|i agree)\W*", text, re.I)):
        return _accepted(user, now, use_fixtures, typed=_norm(text) not in (_norm(LOOKS_RIGHT),
                                                                         _norm(LOOKS_RIGHT_AGREE)))
    if _norm(text) == _norm(CHANGE):
        return Reply(CHANGE_ASK)
    if not can_accept and (_norm(text) in (_norm(LOOKS_RIGHT), _norm(LOOKS_RIGHT_AGREE)) or re.fullmatch(
            r"\s*(yes|yep|yeah|looks (right|good)|ok|okay)\W*", text, re.I)):
        return plan_message(user, now, use_fixtures)        # nothing to accept yet: the options again
    for key, label in OPTIONS.items():                       # a race date too soon: their pick of the options
        if _norm(text) == _norm(label):
            db.set_profile(user.id, OPTION_KEY, key, "user", now)
            return plan_message(user, now, use_fixtures)
    told = _told(user, text, now, use_fixtures)
    if told is not None:
        return told
    found = _changes(user, text, now)
    if not found:
        return None
    before = db.profile_answers(user.id)
    for key, value in found.items():
        save(user, key, value, now)
    if "event_date" in found:                                # a new date: the options start over
        db.set_profile(user.id, OPTION_KEY, None, "code", now)
    said = [SAID[k](v) + (f" (was {_was(k, before[k])})" if before.get(k) not in (None, "none") and k in SAID
                          else "") for k, v in found.items() if k in SAID and v != "none"]
    return plan_message(user, now, use_fixtures, "Changed: " + ", ".join(said) + "." if said else "")


def _told(user, text: str, now: datetime, use_fixtures: bool = False) -> Reply | None:
    """"I'm not new, I run 15 mi a week" / "my long run is 8 mi" at the review: saved as their history (told by
    them), the review redone, and what changed said first. A past race alone asks how much they run now (a race last
    year isn't this month's fitness). None when their words tell nothing about their running."""
    from core import onboarding_review as review
    found = review.read_told(text, now.date())
    if not found:
        return None
    a = db.profile_answers(user.id)
    before = a.get(REVIEW_FACTS) or {}
    merged = review.save_told(user, found, text, now)
    _recent_race_from(user, found, now, "told")
    if _flag_undated_race(user, now):                # a race with no date: "When was that?" first, then the review
        db.set_profile(user.id, FROM_REVIEW, True, "code", now)
        db.set_onboarding(user.id, ASKING, now)
        step = next(s for s in steps() if s["key"] == RACE_WHEN)
        ack = review.ack(found) or _got_it_told("", found)
        return ask(step, f"{ack}\n\n" if ack else "", user, now.date())
    if not merged.get("weekly_km") and not merged.get("longest_km"):
        return Reply(review.ASK_CURRENT)
    week = merged.get("weekly_km") or review.told_history(merged)["weekly"][-1]
    if persona(a) in ("fit", "both") and float(a.get("weekly_km") or 0) < week:
        save(user, "weekly_miles", round(week / 1.609344, 1), now, "told")   # replaces "Not running yet"
    return plan_message(user, now, use_fixtures, review.ack(found), told_ack=True)


FOCUS_WORDS = re.compile(r"\b(get(ting)? faster|speed|run(ning)? longer|longer runs?|stay(ing)? consistent|"
                         r"consisten(t|cy)|feel(ing)? stronger)\b", re.I)
FOCUS_OF = {r"faster|speed": "faster", r"longer": "longer", r"consisten": "consistent", r"stronger": "stronger"}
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
    if persona(answers) in ("fit", "both") and (m := FOCUS_WORDS.search(text)):   # Hybrid isn't asked (2026-12-08)
        focus = next(v for k, v in FOCUS_OF.items() if re.search(k, m.group(0), re.I))
        if focus != "stronger" or persona(answers) == "fit":
            found["focus"] = focus
    for key, words_ in CHANGE_WORDS.items():          # "bedtime 10:30", "4 days a week"
        if key not in found and re.search(words_, text, re.I):
            value = parse(step_of(key), re.sub(words_, " ", text, flags=re.I).strip() or text, now.date())
            if value not in (NOT_ANSWER, UNCLEAR):
                found[key] = value
    return found


def _accepted(user, now: datetime, use_fixtures: bool, typed: bool = False) -> Reply:
    """[Looks right, I agree]: consent recorded (the storage text was on the plan message), the program goes live,
    then the after-stage questions ("Three quick ones…": ZIP, wake time, devices; not for a new goal of someone set
    up), then Apple Watch now or later, then when to start."""
    from core.day import day_of
    from modules.goals import service
    if not consented(user):
        db.set_profile(user.id, CONSENT, True, "typed" if typed else "user", now)
    goal = db.current_goal(user.id)
    note = ""
    if goal and goal["status"] == "proposed":
        service.activate(user, goal, day_of(user, now), now, use_fixtures)
        note = "Your plan is set up."
    user = users.get(user.id)
    goal_only = bool(db.profile_answers(user.id).get(GOAL_ONLY))
    db.delete_profile_keys(user.id, [GOAL_ONLY])         # a new goal for someone set up: their setup is done
    db.set_profile(user.id, PLAN_DAY, day_of(user, now).isoformat(), "code", now)
    step = None if goal_only else next_step(db.profile_answers(user.id), "after")
    if step is not None:
        db.set_onboarding(user.id, AFTER, now)
        intro = "\n\n".join(x for x in (note, settings()["after_intro"]) if x)
        return ask(step, f"{intro}\n\n", user, now.date())
    return _after_done(user, now, use_fixtures, note, apple=not goal_only)


PLAN_DAY = "_plan_day"      # the day the plan went live on, in the time zone they had then


def _stage_end(user, now: datetime, use_fixtures: bool, said: str = "") -> Reply:
    """No question left in this stage: the plan (before it), or what comes after the after stage."""
    if state(user) == AFTER:
        return _after_done(user, now, use_fixtures, said)
    return plan_message(user, now, use_fixtures, said)


def _after_done(user, now: datetime, use_fixtures: bool, said: str = "", apple: bool = True) -> Reply:
    """After the after stage: their day in their own time zone, then Apple Watch now or later (if they picked it),
    then when to start."""
    _new_day(user, now, use_fixtures)
    user = users.get(user.id)
    if apple and "apple_watch" in (user.goals().get("devices") or []):
        db.set_onboarding(user.id, APPLE, now)
        return Reply("\n\n".join(x for x in (said, apple_ask()) if x),
                     (Button(APPLE_NOW, APPLE_NOW), Button(APPLE_LATER, APPLE_LATER)))
    db.set_onboarding(user.id, DONE, now)
    return _offer_start(user, Reply(said or DONE_TEXT), now, use_fixtures)


def _new_day(user, now: datetime, use_fixtures: bool) -> None:
    """Their ZIP moved them to a time zone where today is another date than the one the plan went live on (near
    midnight): the plan is rebuilt from their own today (this week's checks run again)."""
    from core.day import day_of
    from modules.goals import service
    was = db.profile_answers(user.id).get(PLAN_DAY)
    user = users.get(user.id)
    day = day_of(user, now)
    if not was or was == day.isoformat():
        return
    db.set_profile(user.id, PLAN_DAY, day.isoformat(), "code", now)
    try:
        active = service.active(user)
        if active:
            service.replan(user, active[0], day, now, use_fixtures, "their time zone")
    except Exception as e:                       # never blocks the setup: the plan stays as built
        log.warning("replan after the time zone failed (%s)", type(e).__name__)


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
