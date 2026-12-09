"""The coach's review before the plan (onboarding v3, part C, 2026-12-05).

After the last question, before any plan, the coach looks at everything like a real coach would: what their data
shows, what the goal needs, whether the date fits, what was made gentler and why. Code computes every number and
writes the review itself (`code_text`); one call to our best model (job `review`) rewords it into a coach's voice
and is kept only when it has exactly the same numbers, else code's text is sent. The model never adds a number.

What they tell the review ("I'm not new, I run 15 mi a week", "my long run is 8 mi") is saved as their history,
marked as told by them (`told`), and the review is redone saying what changed.
"""
import json
import re
import time
from datetime import date, datetime, timedelta

from core import db, models
from core.config import ROOT

MILE = 1.609344
NUMBERS = re.compile(r"\d+(?::\d\d)?(?:\.\d+)?")
TOLD = "told_history"          # profile key: {"weekly_km", "longest_km", "said"}: their own words about their running


def _mi(km: float | None) -> float | None:
    return None if km is None else round(km / MILE, 1)


def _num(x) -> str:
    return f"{x:g}" if isinstance(x, float) else str(x)


def _pl(n, word: str) -> str:
    """"1 run", "3 runs", "1 week": a count with its word."""
    return f"{_num(n)} {word}{'' if n == 1 else 's'}"


def _day(d: date) -> str:
    return f"{d:%a %b} {d.day}"


def quoted(words: str) -> str:
    """Their own words, quoted as said (never pasted into a sentence of ours: "…my forearms…" reads as ours)."""
    return "\u201c" + words.strip().rstrip(".").replace("\u201c", "").replace("\u201d", "") + "\u201d"


def _hm(minutes: float) -> str:
    h, m = divmod(round(minutes), 60)
    return f"{h}:{m:02d}"


# --- what they tell us: their running in their own words ------------------------------------------------------------

RACE_VERBS = r"\b(ran|raced|did|do|does|done|finished|completed|can run|have done|i've done)\b"
# A race they're going to do is their goal, not their history ("I want to run a half in March").
FUTURE = re.compile(r"\b(want|wanna|plan\w*|hop\w+|going to|gonna|will|aim\w*|goal|train\w* for|sign\w* up|"
                    r"register\w*|next|upcoming|first)\b", re.I)
AGO_UNITS = {"day": 1, "week": 7, "month": 30, "year": 365}
NUMBER_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
                "eight": 8, "nine": 9, "ten": 10, "a couple of": 2, "a few": 3}


def read_when(text: str, today: date) -> str | None:
    """When something happened, as typed: "5weeks ago", "about 5 weeks ago", "two months ago", "last month",
    "Nov 2", "last Sunday" -> an ISO date in the past (up to 2 years back), or None."""
    words = "|".join(sorted(map(re.escape, NUMBER_WORDS), key=len, reverse=True))
    m = re.search(rf"\b(\d{{1,3}}|{words})\s*(day|week|wk|month|year|yr)s?\s*ago\b", text, re.I)
    if m:
        n = NUMBER_WORDS.get(m.group(1).lower()) or int(m.group(1))
        unit = {"wk": "week", "yr": "year"}.get(m.group(2).lower(), m.group(2).lower())
        return (today - timedelta(days=n * AGO_UNITS[unit])).isoformat()
    m = re.search(r"\blast (week(?:end)?|month|year)\b", text, re.I)
    if m:
        return (today - timedelta(days={"week": 7, "weekend": 7, "month": 30, "year": 365}[m.group(1).lower()])
                ).isoformat()
    from core.timeparse import MONTHS, WEEKDAYS, month_first, resolve_past_day
    m = re.search(r"\b(?:last\s+)?(?:" + "|".join(sorted(WEEKDAYS, key=len, reverse=True)) + r")\b|\b(?:"
                  + "|".join(MONTHS) + r")[a-z]*\.?\s+\d{1,2}\b|\b\d{1,2}/\d{1,2}\b", month_first(text), re.I)
    found = resolve_past_day(m.group(0).strip(), today) if m else None
    return found.isoformat() if found and today - timedelta(days=730) <= found <= today else None


def read_told(text: str, today: date | None = None) -> dict | None:
    """Their running in their words: {"weekly_km", "longest_km", "pace_min_km", "race_km", "race_minutes",
    "race_date"} (only what they said), or None. "I run 10 mi a week and my long run is 5 mi", "I do 25 km a week",
    "I ran a half last year", "I already do a half marathon in 3:45hrs", "a half in 3:45, 5 weeks ago" (onboarding
    v4: their verbs, glued units like "13miles" and "5weeks ago", a race with its time and when)."""
    from core.timeparse import read_duration
    found = {}
    m = re.search(r"(\d+(?:\.\d+)?)\s*-?\s*(mi|miles?|km|k)\b\s*(?:a|per|/|each|every)\s*week", text, re.I)
    if m:
        n = float(m.group(1))
        found["weekly_km"] = round(n if m.group(2).lower().startswith("k") else n * MILE, 1)
    m = re.search(r"long(?:est)? run[^.,;]*?(\d+(?:\.\d+)?)\s*(mi|miles?|km|k)\b", text, re.I)
    if m:
        n = float(m.group(1))
        found["longest_km"] = round(n if m.group(2).lower().startswith("k") else n * MILE, 1)
    m = re.search(r"\b(\d{1,2}):(\d\d)\s*(?:min(?:utes?)?\s*)?(?:/|per|a)\s*(mi|mile|km)\b", text, re.I) or \
        re.search(r"\b(\d{1,2}):(\d\d)\s*(?:min(?:utes?)?\s*)?(mi|mile|km)?\s*pace\b", text, re.I)
    if m:                                     # their easy pace ("10:30 a mile", "6:00/km", "11:00 pace" = per mile)
        per = int(m.group(1)) + int(m.group(2)) / 60
        km = (m.group(3) or "mi").lower() == "km"
        found["pace_min_km"] = round(per if km else per / MILE, 2)
    m = re.search(RACE_VERBS + r"[^.?!]*?\b(ultra|half(?: marathon)?|marathon|10\s?k|5\s?k)\b", text, re.I) or \
        re.search(r"\b(a|the|my)\s+(ultra|half(?: marathon)?|marathon|10\s?k|5\s?k)\b(?=[^.?!]*?\b(?:in|at)\s+\d)",
                  text, re.I)        # "a half in 3:45, 5 weeks ago": a race with its time is one they've done
    if m and FUTURE.search(re.split(r"[.?!;]", text[:m.end()])[-1]):
        m = None
    if m:
        word = m.group(2).lower().replace(" ", "")
        found["race_km"] = {"ultra": 50.0, "marathon": 42.2, "10k": 10.0, "5k": 5.0}.get(
            word, 21.1 if word.startswith("half") else None)
        after = text[m.end():]
        t = re.search(r"\b(?:in|at|with|time(?: of)?)\s+(?:about\s+|around\s+|under\s+)?(\d{1,2}(?::\d{2}){1,2}\s*"
                      r"(?:h|hr|hrs|hours?)?|\d+(?:\.\d+)?\s*(?:h|hr|hrs|hours?|min|mins|minutes)\b)", after, re.I)
        minutes = read_duration(t.group(1)) if t else None
        if minutes:
            found["race_minutes"] = minutes
        if today is not None:
            own = re.split(r"[.?!;]", text[:m.start()])[-1]       # its own sentence: never the event's date
            when = read_when(after, today) or read_when(own, today)
            if when:
                found["race_date"] = when
    return found or None


def ack(told: dict) -> str:
    """"Got it, about 10 mi a week." (and the long run and pace when they gave them): what they told us, in one line,
    before the plan; the earlier answer isn't mentioned (onboarding v3 follow-ups)."""
    bits = ([f"about {_num(_mi(told['weekly_km']))} mi a week"] if told.get("weekly_km") else []) + \
        ([f"a long run of {_num(_mi(told['longest_km']))} mi"] if told.get("longest_km") else [])
    if told.get("pace_min_km"):
        per_mi = told["pace_min_km"] * MILE
        bits.append(f"{int(per_mi)}:{round(per_mi % 1 * 60):02d} a mile")
    return "Got it, " + (", ".join(bits[:-1]) + " and " + bits[-1] if len(bits) > 1 else bits[0]) + "." if bits \
        else ""


RACE_QUALIFIES_DAYS = 84     # ours: a race they tell us about predicts their finish while it's under 12 weeks old
RACE_BASE_DAYS = 30          # ours: past this, a race isn't where their long run starts (this month's running is)


def _race_age(told: dict, today: date | None) -> int | None:
    """Days since the race they told us about (None without a date or a day to count from)."""
    if not told.get("race_date") or today is None:
        return None
    return (today - date.fromisoformat(told["race_date"])).days


def race_recent(told: dict | None, today: date | None) -> bool:
    """The race they told us about was in the last 12 weeks: its date says so, or, with no date, they tapped
    [In the last 3 months] when asked "When was that?" (`race_recent`). No date and no answer = not recent
    (2026-12-08: a race with no date never feeds the prediction)."""
    if not told or not told.get("race_km"):
        return False
    age = _race_age(told, today)
    if age is not None:
        return 0 <= age <= RACE_QUALIFIES_DAYS
    return told.get("race_recent") is True


def told_race_run(told: dict | None, today: date | None) -> dict | None:
    """The race they told us about as a run the finish prediction can use ({"minutes", "distance_km", "told": True}):
    with its distance and time, and in the last 12 weeks (`race_recent`)."""
    if not told or not told.get("race_minutes") or not race_recent(told, today):
        return None
    return {"minutes": float(told["race_minutes"]), "distance_km": float(told["race_km"]), "told": True}


def told_level(told: dict | None, today: date | None = None) -> str | None:
    """Their level from what they told us: some, or regular from about 15 mi a week (ours); a race in the last 12
    weeks (`race_recent`) is at least some. None without either."""
    if not told:
        return None
    race = "some" if race_recent(told, today) else None
    if not (told.get("weekly_km") or told.get("longest_km")):
        return race
    weekly = told.get("weekly_km") or (told.get("longest_km") or 0) * 2.5
    return "regular" if weekly >= 24 else "some"


def race_not_base_line(told: dict | None, today: date | None) -> str | None:
    """"You finished a half 5 weeks ago, so the distance isn't new. Your long run restarts from what you've done this
    month." for a race they told us about that's over 30 days old; else None."""
    age = _race_age(told or {}, today)
    if age is None or age <= RACE_BASE_DAYS or not told.get("race_km"):
        return None
    km = float(told["race_km"])
    race = "a marathon" if km >= 42 else "a half" if km >= 21 else f"a {km:g}K"
    weeks = round(age / 7)
    ago = f"{weeks} weeks ago" if weeks < 9 else f"{round(age / 30)} months ago" if age < 365 else "over a year ago"
    return (f"You finished {race} {ago}, so the distance isn't new. Your long run restarts from what you've done this "
            f"month.")


def save_told(user, told: dict, text: str, now: datetime) -> dict:
    """Their told running, merged with what they told before (later words win), kept with their words."""
    before = db.profile_answers(user.id).get(TOLD) or {}
    merged = {**before, **{k: v for k, v in told.items() if v is not None}, "said": text.strip()[:160]}
    db.set_profile(user.id, TOLD, merged, "told", now)
    return merged


def told_history(told: dict | None) -> dict | None:
    """Their told running as a run history the plan reads ({"weekly", "longest_30d"}), or None. A long run they
    didn't give is about a third of their week (the plans' own long-run share)."""
    if not told or not told.get("weekly_km"):
        if told and told.get("longest_km"):
            return {"weekly": [round(told["longest_km"] * 2.5, 1)] * 3, "longest_30d": told["longest_km"]}
        return None
    weekly = float(told["weekly_km"])
    return {"weekly": [weekly] * 3, "longest_30d": float(told.get("longest_km") or round(weekly * 0.35, 1))}


ASK_CURRENT = "Nice. How many miles a week are you running these days, and how long is your long run?"


# --- the facts: code's numbers --------------------------------------------------------------------------------------

def data_facts(user, day: date, now: datetime, use_fixtures: bool) -> dict:
    """What their data shows over the last 4 weeks (runs, miles, longest, sessions a week), and what they told us."""
    from modules.goals import service, signals
    out = {"runs": 0, "weekly_mi": 0.0, "longest_mi": 0.0, "sessions_per_week": 0.0, "no_runs": True}
    try:
        t = service.template_for("half marathon")
        sig = service.signals_for(user, use_fixtures, day - timedelta(days=30), day, now)
        kinds = sorted({k for d in t.disciplines.values() if d.measure == "km" for k in d.kinds})
        runs = [r for r in signals.runs(sig, kinds, day - timedelta(days=28), day) if r.get("distance_km")]
        every = sum(len(signals.workouts(sig, d.kinds, day - timedelta(days=28), day)) for d in t.disciplines.values())
        out.update(runs=len(runs), weekly_mi=_mi(sum(r["distance_km"] for r in runs) / 4) or 0.0,
                   longest_mi=_mi(max((r["distance_km"] for r in runs), default=0)) or 0.0,
                   sessions_per_week=round(every / 4, 1), no_runs=not runs)
    except Exception:
        pass
    try:
        from core import sources
        out["device"] = bool(sources.connected(user, use_fixtures))
    except Exception:
        out["device"] = False
    told = db.profile_answers(user.id).get(TOLD)
    if told:
        out["told"] = {"weekly_mi": _mi(told.get("weekly_km")), "longest_mi": _mi(told.get("longest_km")),
                       "race": told.get("race_km"), "said": told.get("said")}
    return out


def plan_facts(t, days: list[dict], p) -> dict:
    """The plan in numbers: a usual week's runs, miles and lifts (its first steady week, else its last), the
    build-up weeks, week 1's miles and long run, and its first session day."""
    weeks = sorted({d["week"] for d in days})
    steady = sorted({d["week"] for d in days if d["phase"] in ("base", "build", "peak")})
    training = [w for w in weeks if not any(x["discipline"] == "run" and t.session_type("run", x["type"]).event
                                            for d in days if d["week"] == w for x in d["sessions"])
                and not any(d["phase"] == "taper" for d in days if d["week"] == w)]
    usual = steady[0] if steady else (training[-1] if training else weeks[-1])   # never the race week
    first = weeks[0]

    def of(w, cond):
        return [x for d in days if d["week"] == w for x in d["sessions"] if cond(x)]
    runs = of(usual, lambda x: x["discipline"] == "run" and not t.session_type("run", x["type"]).event)
    lifts = of(usual, lambda x: x["discipline"] == "strength")
    first_runs = of(first, lambda x: x["discipline"] == "run" and not t.session_type("run", x["type"]).event)
    longs = [x for x in first_runs if t.session_type("run", x["type"]).long]
    start = next((d["date"] for d in days if d["sessions"]), None)

    def training_days(w):
        return sum(1 for d in days if d["week"] == w and any(not x.get("optional") for x in d["sessions"]))

    def optional_days(w):
        return sum(1 for d in days if d["week"] == w and d["sessions"] and all(x.get("optional") for x in d["sessions"]))
    return {"days": training_days(usual), "first_days": training_days(first), "optional_days": optional_days(usual),
            "first_optional": optional_days(first), "runs": len(runs), "miles": _mi(sum(x.get("amount") or 0 for x in runs)), "lifts": len(lifts),
            "build_weeks": len({d["week"] for d in days if d["phase"] == "build_up"}),
            "first_week_mi": _mi(sum(x.get("amount") or 0 for x in first_runs)),
            "first_long_mi": _mi(max((x.get("amount") or 0 for x in longs), default=0)) if longs else None,
            "first_day": _day(start) if start else None}


def race_time(days: list[dict], race_day: date) -> dict:
    """The one count of time to the race every message uses (onboarding v3 follow-ups: one message said both "10
    weeks" and "77 days"): the plan's weeks, race week included. Days before week 1 begins (the plan starts
    mid-week) are a short first week: {"weeks": full weeks, "short_first": days in it (0 = none),
    "words": "10 weeks" | "a short first week, then 10 full weeks"}."""
    weeks = sorted({d["week"] for d in days if d["date"] <= race_day})
    anchor1 = next((d["date"] for d in days if d["week"] == weeks[0] and d["anchor"]), None) if weeks else None
    lead = len([d for d in days if anchor1 and d["date"] < anchor1 - timedelta(days=6)])
    full = len(weeks)
    words = f"a short first week, then {full} full weeks" if lead else _pl(full, "week")
    return {"weeks": full, "short_first": lead, "words": words}


def longest_by(t, days: list[dict], race_day: date) -> float | None:
    """The longest run the plan reaches before race day (miles)."""
    longs = [x.get("amount") or 0 for d in days if d["date"] < race_day for x in d["sessions"]
             if x["discipline"] == "run" and t.session_type("run", x["type"]).long]
    return _mi(max(longs)) if longs else None


# --- the review in code's words ----------------------------------------------------------------------------------

def code_text(f: dict) -> str:
    """The review from the facts, honest and specific, with the why. Every number here is code's."""
    d, p = f["data"], f.get("plan") or {}
    lines = []
    told = d.get("told") or {}
    if f.get("changed"):
        lines.append(f["changed"])
    if f.get("goal_words"):
        lines.append(f"Your goal, in your words: {quoted(f['goal_words'])}. I'll start you on a plan you can keep.")
    if (told.get("weekly_mi") or told.get("longest_mi")) and f.get("told_ack"):
        pass                                  # their words were just acknowledged in one line above the review
    elif told.get("weekly_mi") or told.get("longest_mi"):
        bits = ([f"about {_num(told['weekly_mi'])} mi a week"] if told.get("weekly_mi") else []) + \
            ([f"a long run of {_num(told['longest_mi'])} mi"] if told.get("longest_mi") else [])
        lines.append(f"Going by what you told me ({' and '.join(bits)}), I'll plan from there.")
    elif f.get("mix") and (d["no_runs"] or not f["mix"]["runs"]):
        pass                                  # a mix: the running is a small part, said in the week's line
    elif d["no_runs"] and f["persona"] != "strength" and d.get("device"):
        lines.append("Your data shows no runs in the last 4 weeks, so you're newer to running or coming back to it. "
                     "I'll start with short, easy runs and build from there.")
    elif d["no_runs"] and f["persona"] != "strength":
        lines.append("I don't have any runs from you yet, so I'll start with short, easy runs and build from there. "
                     "If you already run, tell me how much and I'll redo this.")
    elif not d["no_runs"]:
        lines.append(f"Your last 4 weeks: {_pl(d['runs'], 'run')}, about {_num(d['weekly_mi'])} mi a week, "
                     f"longest {_num(d['longest_mi'])} mi.")
    race = f.get("race")
    kept = (race or {}).get("kept")
    if f.get("race_not_base"):
        lines.append(f["race_not_base"])
    if race and race.get("fits") is False:
        lines.append(f"{race['date']} is {_pl(race['weeks_left'], 'week')} away, and building up safely from where "
                     f"you are takes {race['weeks_needed']}{breakdown(race)}. The earliest date that fits is "
                     f"{race['earliest']}.")
    elif p and f.get("mix"):
        lines.append(f["mix"]["why"])
    elif p:
        easy = f"{p['runs']} easy run{'s' if p['runs'] != 1 else ''}" if p["runs"] else ""
        week = f"{p['runs']} run{'s' if p['runs'] != 1 else ''}" if p["runs"] else ""
        lift = f"{p['lifts']} lift{'s' if p['lifts'] != 1 else ''}" if p["lifts"] else ""
        both = " and ".join(x for x in (easy, lift) if x)
        usual = " and ".join(x for x in ((lift, easy) if f["persona"] == "strength" else (week, lift)) if x)
        if kept and p["runs"]:
            lines.append(f"I'd start with {both} a week, about {_num(p['first_week_mi'])} mi in week 1, building to "
                         f"about {_num(p['miles'])} mi a week before race week.")
        elif p["build_weeks"] >= 2 and p["runs"] and f["persona"] != "strength":
            lines.append(f"I'd start with {both} a week, about {_num(p['first_week_mi'])} mi in week 1, and build "
                         f"over {_pl(p['build_weeks'], 'week')} to about {_num(p['miles'])} mi a week before adding "
                         f"anything harder.")
        elif usual:
            lines.append(f"Your week: {usual}" + (f", about {_num(p['miles'])} mi" if p["runs"] else "") + ".")
    if kept:
        took = f" ({race['longest_time']} at your pace)" if race.get("longest_time") else ""
        lines.append(f"Keeping {race['date']}, the long run builds first and gets to about "
                     f"{_num(kept['long_mi'] or 0)} mi{took} by race week, with short, easy midweek runs.")
        if kept.get("conditioning"):
            lines.append("On top of the running, easy bike, elliptical and mobility sessions are there on days that "
                         "allow them, off your feet.")
    elif race and race.get("fits"):
        lines.append(f"Race day is {race['date']}, {race.get('time') or _pl(race['weeks_left'], 'week')} out, so "
                     f"the date works.")
        if race.get("longest_mi") and race.get("longest_time"):
            lines.append(f"Your longest run gets to about {_num(race['longest_mi'])} mi, {race['longest_time']} at "
                         f"your pace.")
    if race and race.get("target"):
        if race.get("predicted") and race.get("within"):
            lines.append(f"Your recent runs point to about {race['predicted']}, so {race['target']} is within reach.")
        elif race.get("predicted"):
            lines.append(f"Your recent runs point to about {race['predicted']}, so I'd hold {race['target']} loosely "
                         f"and see how the first month goes. We'll raise the target when your runs say you're "
                         f"ready.")
        else:
            lines.append(f"I'd skip chasing {race['target']} for now and see how the first month goes. We'll set a "
                         f"target when your runs say you're ready.")
    for why in f.get("gentler") or []:
        lines.append(why)
    if f.get("deficit"):
        lines.append(f["deficit"])
    if p.get("first_day") and not (race and race.get("fits") is False):
        lines.append(f"Your first session is {p['first_day']}.")
    return " ".join(lines)


def breakdown(race: dict) -> str:
    """": 7 build-up weeks from about 5 mi a week, then the 12-week program" (onboarding v4, 1.8): what the weeks
    needed are made of, from feasibility.assess. "" when the plan is the program alone."""
    b, r, pw = race.get("build_weeks") or 0, race.get("recovery_weeks") or 0, race.get("program_weeks")
    if not (b or r) or not pw:
        return ""
    parts = [f"{_pl(r, 'easy recovery week')} after your race"] if r else []
    if b:
        start = f"about {_num(race['from_mi'])} mi a week" if race.get("from_mi") else "where you are"
        parts.append(f"{_pl(b, 'build-up week')} from {start}")
    return ": " + ", ".join(parts) + f", then the {pw}-week program"


def run_time(minutes: float | None) -> str | None:
    """"about 2 h 40" (or "about 50 min") for a run's length in time."""
    if not minutes:
        return None
    h, m = divmod(int(round(minutes / 5) * 5), 60)
    return f"about {h} h {m:02d}" if h else f"about {m} min"


# --- the model's words ---------------------------------------------------------------------------------------------

def _prompt() -> str:
    return (ROOT / "prompts" / "onboarding_review.md").read_text()


def worded(user, f: dict, code: str) -> str:
    """The review in the coach's voice (job `review`), kept only when its numbers are exactly code's; else code's
    text. A failed call never blocks onboarding."""
    try:
        from langchain_core.messages import HumanMessage, SystemMessage
        started = time.perf_counter()
        messages = [SystemMessage(_prompt()),
                    HumanMessage(f"Facts (code's, JSON):\n{json.dumps(f, default=str)}\n\nReview to reword:\n{code}")]
        out = models.chat("review").invoke(messages)
        text = out.content if isinstance(out.content, str) else "".join(
            b.get("text", "") for b in out.content if isinstance(b, dict))
        text = text.strip()
        db.log_run("onboarding_review", models.model_name("review"), {"facts": f, "code": code}, text, user.id,
                   job="review", **models.usage_row(out), latency_ms=round((time.perf_counter() - started) * 1000))
    except Exception:
        return code
    same = sorted(NUMBERS.findall(text)) == sorted(NUMBERS.findall(code))
    return text if text and same and not picks(text, code) else code


PICK = re.compile(r"\binstead\b|\b(I['’]d|I would|you should|let['’]s)\s+(set|pick|go|choose|recommend|suggest|aim|"
                  r"move|switch|target)\b|\bset your sights\b", re.I)


def picks(text: str, code: str) -> bool:
    """The model's wording picks or recommends for them where code's review doesn't (the options and the coach's
    pick come after the review; a date too soon is never decided for them): "I'd set your sights on Apr 24 instead"."""
    return bool(PICK.search(text)) and not PICK.search(code)


def _told_words(told: dict) -> str:
    bits = ([f"about {_num(_mi(told['weekly_km']))} mi a week"] if told.get("weekly_km") else []) + \
        ([f"a {_num(_mi(told['longest_km']))} mi long run"] if told.get("longest_km") else [])
    return " and ".join(bits)


def what_changed(before: dict, after: dict, told: dict) -> str:
    """What their words changed, first in the redone review: the build-up weeks, week 1, the race date."""
    words = _told_words(told)
    b, a = before.get("plan") or {}, after.get("plan") or {}
    rb, ra = before.get("race") or {}, after.get("race") or {}
    parts = []
    if rb.get("fits") is False and ra.get("fits"):
        parts.append(f"{ra['date']} now fits")
    if b and a and b.get("build_weeks") != a.get("build_weeks"):
        parts.append("you skip the build-up weeks" if not a.get("build_weeks") else
                     f"the build-up is {a['build_weeks']} weeks instead of {b['build_weeks']}")
    if b and a and b.get("first_week_mi") != a.get("first_week_mi") and a.get("first_week_mi"):
        parts.append(f"week 1 is about {_num(a['first_week_mi'])} mi instead of {_num(b['first_week_mi'])}")
    if rb.get("fits") is False and ra.get("fits") is False and rb.get("earliest") != ra.get("earliest"):
        parts.append(f"the earliest date that fits is now {ra['earliest']}")
    if not parts:
        return f"Thanks: with {words}, the plan stays as it was, since it already starts where you are."
    return f"With {words}, " + ", and ".join(parts) + "."
