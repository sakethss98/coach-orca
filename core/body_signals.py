"""The next 3 days, adjusted from what their body says (item 7, 2026-12-03). Code decides every change; the texts are
code's.

Triggers:
- Their words (a short statement, not a question): pain (with where), soreness, a headache, a fever or feeling sick,
  or feeling great.
- Their data at the morning send time: low readiness, a short night, or a hard day before (strain).

One short question first, with buttons (none for feeling sick: that's rest, and none for feeling great), then the 3
days rebuilt as day overrides (table day_adjust; the day plan and the 3-day view read them) and shown with one line
of why. Pain and illness add the medical line and when to see someone; red-flag words (chest pain, trouble breathing,
fainting) say to get care now. Never trimmed: these are code's lines, not the model's.

Going up: feeling great (or the device saying push in the morning) raises today's run by 1.5 mi when every safety
rule still holds (the week's load, no hard day after a hard day, no pain or illness lately), with caffeine only before
their cutoff and only with caffeine tips on. The existing "Still want to go hard?" question stays for wanting hard on
an easy day.
"""
import json
import re
from datetime import date, datetime, time, timedelta

from core import db, users
from core.day import day_of
from core.labels import clock, workout_phrase
from core.replies import Button, Reply

MEDICAL = "General guidance, not medical advice."
SEE_PAIN = "See a doctor or physio if it's sharp or getting worse, swells, goes numb or tingly, or lasts past 1–2 weeks."
SEE_SICK = "See a doctor if the fever lasts past 3 days, or you have chest pain, tightness or trouble breathing."
GET_CARE = "Chest pain, trouble breathing or fainting: get medical care now."
RED_FLAG = re.compile(r"\b(chest (pain|tight\w*)|can'?t breathe|trouble breathing|short(ness)? of breath|faint\w*|"
                      r"passed out)\b", re.I)
TRIGGERS = [
    ("ill", re.compile(r"\b(fever\w*|flu|a cold|sick|ill|covid|stomach bug|throwing up|vomit\w*|nause\w*)\b", re.I)),
    ("headache", re.compile(r"\b(headache|migraine)\b", re.I)),
    ("pain", re.compile(r"\b(pain|hurts?|hurting|injur\w*|tweak\w*|pulled|strain(ed)?|sprain\w*)\b", re.I)),
    ("sore", re.compile(r"\b(sore|stiff|achy|aching|doms)\b", re.I)),
    ("great", re.compile(r"\b(feel(?:ing)?\s+(?:great|amazing|awesome|strong|fantastic|fresh|unstoppable)|"
                         r"full of energy|ready to go|on fire)\b", re.I)),
]
NOT = re.compile(r"\b(no|not|isn'?t|aren'?t|don'?t|without)\s+(\w+\s+){0,2}(pain|sore|sick|hurt|injur|fever|headache)",
                 re.I)
AREAS = ["lower back", "back", "knee", "ankle", "shin", "foot", "calf", "hamstring", "hip", "quad", "glute", "achilles",
         "shoulder", "neck", "wrist", "elbow", "legs", "leg"]
LEG_AREAS = {"lower back", "back", "knee", "ankle", "shin", "foot", "calf", "hamstring", "hip", "quad", "glute",
             "achilles", "legs", "leg"}
MAX_WORDS = 16
PENDING_HOURS = 3

QUESTIONS = {
    "pain": ("Sorry about your {area}. How is it?",
             [("Mild, I can move fine", "mild"), ("Hurts when I move", "moving"), ("Sharp or getting worse", "sharp")]),
    "sore": ("How sore are you?", [("A little", "little"), ("Quite sore", "quite"), ("Very sore", "very")]),
    "headache": ("How bad is the headache?", [("Light", "light"), ("Bad", "bad")]),
    "data": ("{cause} How do you feel?", [("Fresh", "fresh"), ("A bit tired", "tired"), ("Wiped", "wiped")]),
}
# answer -> how the next 3 days change: today, tomorrow, the day after (keep / easier / easy / rest)
LEVELS = {("pain", "mild"): ("easier", "keep", "keep"), ("pain", "moving"): ("easy", "easier", "keep"),
          ("pain", "sharp"): ("rest", "easy", "easier"), ("sore", "little"): ("keep", "keep", "keep"),
          ("sore", "quite"): ("easier", "keep", "keep"), ("sore", "very"): ("easy", "easier", "keep"),
          ("headache", "light"): ("easier", "keep", "keep"), ("headache", "bad"): ("rest", "keep", "keep"),
          ("ill", None): ("rest", "rest", "easy"), ("data", "fresh"): ("keep", "keep", "keep"),
          ("data", "tired"): ("easier", "keep", "keep"), ("data", "wiped"): ("easy", "easier", "keep")}
HARD = {"HIIT", "long_run"}


def detect(text: str) -> dict | None:
    """{"kind", "area"} when a short statement of theirs is about their body (not a question, not negated)."""
    if "?" in text or len(text.split()) > MAX_WORDS or NOT.search(text):
        return None
    for kind, pattern in TRIGGERS:
        if pattern.search(text):
            area = next((a for a in AREAS if re.search(rf"\b{a}\b", text, re.I)), None)
            if kind == "sore" and area is None and re.search(r"\bthroat\b", text, re.I):
                return {"kind": "ill", "area": None}
            return {"kind": kind, "area": area}
    return None


# --- the 3 days, adjusted ---------------------------------------------------------------------------------------

def _base(user, day: date, band: str) -> dict:
    """The session that day would have (the day plan's own pick)."""
    from core import day_plan
    return day_plan._session(user, day, band, adjusted=False)


def _change(s: dict, level: str, area: str | None) -> dict | None:
    """The session at a lower level, or None to keep it."""
    if level == "keep" or s.get("rest"):
        return None
    if level == "rest":
        return {"type": "rest", "minutes": 0, "label": "a rest day", "rest": True}
    legs = area in LEG_AREAS
    if level == "easy":
        kind, minutes = ("mobility", 20) if legs and area != "back" else ("walk", 30)
        return {"type": kind, "minutes": minutes, "label": workout_phrase(kind, minutes)}
    minutes = max(20, round((s.get("minutes") or 30) * 0.7 / 5) * 5)            # easier: shorter and easy
    if s["type"] == "strength" and legs:
        return {"type": "mobility", "minutes": 20, "label": workout_phrase("mobility", 20)}
    kind = "easy_run" if s["type"] in HARD or s["type"] == "easy_run" else s["type"]
    if legs and kind == "easy_run":
        kind = "walk"
    return {"type": kind, "minutes": minutes, "label": workout_phrase(kind, minutes)}


WHY = {"pain": "your {area} needs a lighter few days", "sore": "you're sore", "headache": "of the headache",
       "ill": "you're unwell, and rest gets you back sooner", "data": "{cause_short}"}


def adjust(user, now: datetime, kind: str, answer: str | None, area: str | None = None, cause: str = "",
           use_fixtures: bool = False) -> Reply:
    """Rebuild the next 3 days for this answer (code's levels), save them as day overrides and show them."""
    from core import plan_view
    today = day_of(user, now)
    band = _band(user, now, use_fixtures)
    levels = LEVELS[(kind, answer)]
    changed = []
    for k, level in enumerate(levels):
        day = today + timedelta(days=k)
        s = _change(_base(user, day, band if k == 0 else "maintain"), level, area)
        if s:
            db.set_day_adjust(user.id, day, kind, s, now)
            changed.append((k, s))
        else:
            db.clear_day_adjust(user.id, day)
    reason = WHY[kind].format(area=area or "body", cause_short=cause.rstrip(".").lower() or "of last night")
    if not changed:
        lines = [f"Good. Your plan stays as it is; warm up well and ease in."]
    else:
        first = changed[0]
        when = {0: "today", 1: "tomorrow", 2: "the day after"}[first[0]]
        what = "is a rest day" if first[1].get("rest") else f"is {first[1]['label']}"
        lines = [f"Because {reason}, {when} {what}" + (", and the next days ease back in." if len(changed) > 1 else ".")]
    users.update_rules(user, {"signal_pending": None})
    text = "\n".join(lines) + "\n" + plan_view.view(users.get(user.id), now, 3, use_fixtures)
    tail = []
    if kind == "pain" and answer in ("moving", "sharp") and area:
        tail.append(f"Want me to plan around your {area} until it's better?")   # yes -> save_limit (the agent)
    if kind in ("pain", "ill"):
        tail.append(SEE_PAIN if kind == "pain" else SEE_SICK)
        tail.append(MEDICAL)
    return Reply(text + ("\n" + "\n".join(tail) if tail else ""))


def _band(user, now: datetime, use_fixtures: bool) -> str:
    from core import day_plan
    try:
        return day_plan._band(user, day_of(user, now), now, use_fixtures)[0]
    except Exception:
        return "maintain"


# --- their words: the question, the answer ------------------------------------------------------------------

def handle(user, text: str, now: datetime, use_fixtures: bool = False) -> Reply | None:
    """A body signal in their message: the question (with buttons), rest for feeling sick, or the hype call. None
    when the message isn't one (the agent answers it)."""
    found = detect(text)
    if not found:
        return None
    red = RED_FLAG.search(text)
    if found["kind"] == "ill" or red:
        reply = adjust(user, now, "ill", None, use_fixtures=use_fixtures)
        return Reply(f"{GET_CARE}\n{reply.text}") if red else reply
    if found["kind"] == "great":
        return hype(user, now, use_fixtures)
    ask, buttons = QUESTIONS[found["kind"]]
    users.update_rules(user, {"signal_pending": {"kind": found["kind"], "area": found["area"],
                                                 "asked_at": now.isoformat()}})
    return Reply(ask.format(area=found["area"] or "body"), tuple(Button(label, label) for label, _ in buttons))


def busy(user, text: str, now: datetime) -> bool:
    """Another question of the coach's is waiting (a check-in, the workout question, a change, a goal's questions),
    or the message reads like a check-in answer ("3 1 sore throat"): that flow answers it, not this one."""
    from core import changes
    goal = db.current_goal(user.id)
    return bool(re.match(r"^\s*\d", text) or db.pending_plan(user.id) or changes.waiting(user, now)
                or (goal and goal["status"] in ("setting_up", "proposed")))


def pending(user, now: datetime) -> dict | None:
    p = user.goals().get("signal_pending")
    if not p or now - datetime.fromisoformat(p["asked_at"]) > timedelta(hours=PENDING_HOURS):
        return None
    return p


def answer(user, text: str, now: datetime, use_fixtures: bool = False, dry_run: bool = False):
    """Their answer to the question (a button, or the same words): the 3 days rebuilt. None when it isn't one.
    dry_run: only whether it is one."""
    p = pending(user, now)
    if not p:
        return None
    kind = p["kind"]
    options = QUESTIONS["data" if kind == "data" else kind][1]
    norm = text.strip().lower()
    picked = next((value for label, value in options if norm in (label.lower(), value)), None)
    if picked is None:
        picked = next((value for label, value in options if value in norm.split()), None)
    if picked is None:
        return None
    if dry_run:
        return True
    reply = adjust(user, now, kind, picked, p.get("area"), p.get("cause", ""), use_fixtures)
    if kind == "data":                     # the morning's plan went out as this reply: the day job sends no other
        db.log_nudge(user.id, day_of(user, now), "day_plan", reply.text, "reply", "after the morning question", now)
    return reply


# --- their data, in the morning ------------------------------------------------------------------------------

SHORT_SLEEP_H = 6.0


def data_trigger(user, now: datetime, use_fixtures: bool = False) -> str | None:
    """Why to ask first this morning ("Short night (5.4 h).", "Your readiness is 58, lower than usual.", "Big day
    yesterday."), or None."""
    try:
        import today as today_
        snap = today_.snapshot(user, now, use_fixtures, allow_stale=True)
    except Exception:
        return None
    oura = (snap.get("oura") or {}).get("today") or {}
    sleep_h, readiness = oura.get("sleep_hours"), oura.get("readiness_score")
    floor = (snap.get("goals") or {}).get("schedule", {}).get("readiness_floor", 70)
    if sleep_h and sleep_h < SHORT_SLEEP_H:
        return f"Short night ({sleep_h:.1f} h)."
    if readiness is not None and readiness < floor:
        return f"Your readiness is {readiness}, lower than usual."
    if snap.get("yesterday_hard") and readiness is not None and readiness < floor + 10:
        return "Big day yesterday."
    return None


def data_question(cause: str) -> Reply:
    ask, buttons = QUESTIONS["data"]
    return Reply(ask.format(cause=cause), tuple(Button(label, label) for label, _ in buttons))


def mark_asked(user, now: datetime, cause: str, day: date) -> None:
    users.update_rules(user, {"signal_pending": {"kind": "data", "area": None, "cause": cause,
                                                 "asked_at": now.isoformat(), "day": day.isoformat()}})


# --- going up: the hype call ----------------------------------------------------------------------------------

RAISE_KM = 2.414              # 1.5 mi
RAISE_MIN = 15
CAFFEINE_BEFORE_MIN = 45


def _recent_body_trouble(user, today: date) -> bool:
    return any(r["kind"] in ("pain", "ill", "sore", "headache")
               for r in db.day_adjusts_between(user.id, today - timedelta(days=3), today + timedelta(days=2)))


def hype(user, now: datetime, use_fixtures: bool = False) -> Reply:
    """They feel great (or the device says push): raise today's run by 1.5 mi when it stays safe; caffeine only
    before their cutoff with caffeine tips on. Blocked: said plainly, today stays as planned."""
    from core import day_plan
    today = day_of(user, now)
    f = day_plan.facts(user, now, use_fixtures)
    s = f["session"]
    if s.get("rest") or s["type"] not in ("easy_run", "long_run"):
        return Reply(f"Love that. You're primed: make today's {s['label'].removeprefix('a ')} count."
                     if not s.get("rest") else "Love that. Today's a rest day, so bank the energy for tomorrow.")
    blocked = _why_not_raise(user, today, now, use_fixtures)
    if blocked:
        return Reply(f"Love the energy. {blocked}, so today stays as planned: {s['label'].removeprefix('a ')}.")
    from core import units
    raised = {**s, "minutes": s["minutes"] + RAISE_MIN, "raised_km": RAISE_KM,
              "label": f"{s['label'].removeprefix('a ').removeprefix('an ')} plus {units.distance(RAISE_KM)}"}
    db.set_day_adjust(user.id, today, "great", raised, now)
    lines = [f"You're primed. Add {units.distance(RAISE_KM)} to today's run: about {raised['minutes']} min in all."]
    coffee = _caffeine_line(user, today, f["start"], raised["minutes"])
    if coffee:
        lines.append(coffee)
    return Reply("\n".join(lines))


def _why_not_raise(user, today: date, now: datetime, use_fixtures: bool) -> str | None:
    if _recent_body_trouble(user, today):
        return "With the pain or illness you had lately, more isn't the move"
    try:
        import today as today_
        if today_.snapshot(user, now, use_fixtures, allow_stale=True).get("yesterday_hard"):
            return "Yesterday was a hard day, and two in a row isn't safe"
    except Exception:
        pass
    if "goals" in user.enabled_modules:
        from modules.goals import service
        from programs.validate import validate_plan
        found = service.active(user)
        if found:
            goal, t, days = found
            trial = [dict(d, sessions=[dict(x) for x in d["sessions"]]) for d in days]
            run = next((x for d in trial if d["date"] == today for x in d["sessions"]
                        if t.disciplines[x["discipline"]].measure == "km" and x.get("amount")), None)
            if run:
                run["amount"] += RAISE_KM
                p, _ = service.profile_for(user, goal, t, trial[0]["date"], now, use_fixtures)
                errors = [e for e in validate_plan(trial, p, t, goal["variant"]) if "min they have" not in e]
                if errors:
                    return "This week is already at its safe limit"
    return None


def _caffeine_line(user, today: date, start: datetime | None, minutes: int) -> str | None:
    rules = user.goals()
    bed = (rules.get("schedule") or {}).get("bedtime")
    if not rules.get("caffeine_tips") or not bed or not start:
        return None
    from modules.nutrition import fueling
    from modules.training import window
    cutoff = window.bedtime_at(today, time.fromisoformat(bed), user.tz) - timedelta(
        hours=fueling.rules()["caffeine_sleep"]["stop_hours_before_bed"])
    have_at = start - timedelta(minutes=CAFFEINE_BEFORE_MIN)
    if have_at >= cutoff:
        return None
    return (f"If you like, a coffee or an energy drink around {clock(have_at)} gives it an edge; that's before your "
            f"{clock(cutoff)} caffeine cutoff.")


def hype_line(user, now: datetime, use_fixtures: bool = False) -> str | None:
    """The morning's hype when the device says push: the raise (saved) in one line, or None when today isn't a run or
    it can't go up safely (the plan then says what it says)."""
    from core import day_plan
    s = day_plan.facts(user, now, use_fixtures)["session"]
    if s.get("rest") or s["type"] not in ("easy_run", "long_run") or _why_not_raise(user, day_of(user, now), now,
                                                                                      use_fixtures):
        return None
    return hype(user, now, use_fixtures).text.splitlines()[0].replace("You're primed.", "Your body says go: you're "
                                                                       "primed.")
