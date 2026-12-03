"""The coach's day (Fix pass 1): the daily question, the day plan, the activity check. The coach always asks; it
never waits for them to write first. Every message it sends first goes through core/nudges.py's limits.

- Daily question: a source with a score but no sync (config/sources.yaml `daily_question`, e.g. Whoop) asks for the
  score ("62", "62%", "recovery 62"); no device score at all asks how they feel (energy 1-5, soreness 0-5) and how
  they slept, in one message with a row of buttons each; a source that syncs a score (Oura) asks nothing.
- The answer is read by code; once complete, the day plan follows as the reply. No answer by `answer_wait_min`: the
  plan goes out for a normal day, saying so.
- After the planned session's time: "Did you get your easy run in?" [Done] [Skipped] [Did something else].
"""
import re
from datetime import date, datetime, time, timedelta

from core import db, nudges, onboarding, sources
from core.daily_config import bands, settings
from core.day import day_of
from core.labels import workout_phrase
from core.replies import Button, Reply

# --- what to ask ------------------------------------------------------------------------------------------------------

def asks(user, use_fixtures: bool = False) -> dict | None:
    """{"kind": "score", "source": …} or {"kind": "feel"}; None when a synced source gives the score."""
    src = sources.for_metric(user, "readiness", use_fixtures)
    if src and src.get("daily_question"):
        return {"kind": "score", "source": src}
    if src is None:
        return {"kind": "feel"}
    return None


def question(ask: dict, missing: tuple = ("energy", "soreness", "sleep")) -> Reply:
    if ask["kind"] == "score":
        return Reply(ask["source"]["daily_question"])
    rows = settings()["rows"]
    buttons = tuple(Button(_label(name, value), f"{name} {value}", name) for name in missing for value in rows[name])
    text = settings()["no_device_question"] if len(missing) == 3 else \
        f"Got it. And your {' and '.join('sleep hours' if m == 'sleep' else m for m in missing)}?"
    return Reply(text, buttons)


def _label(name: str, value) -> str:
    return {"energy": f"⚡{value}", "soreness": f"💪{value}", "sleep": f"😴{value}h"}[name]


# --- reading the answer -----------------------------------------------------------------------------------------------

LABELED = re.compile(r"\b(energy|soreness|sore|sleep|slept)\D{0,12}?(\d+(?:\.\d+)?)", re.I)


def read(ask: dict, text: str) -> dict | None:
    """The values in their words, or None if there are none. Score: 0-100. Feel: energy 1-5, soreness 0-5, sleep
    hours 0-14, labeled ("energy 4", "slept 6.5") or bare in that order ("4 2 7")."""
    if ask["kind"] == "score":
        m = re.fullmatch(r"\s*(?:my\s+)?(?:\w+\s+)?(?:recovery|score)?\s*(?:is|was|of|:)?\s*(\d{1,3})\s*%?\s*\.?\s*", text,
                         re.I)
        value = int(m.group(1)) if m else None
        return {"score": value} if value is not None and 0 <= value <= 100 else None
    found = {}
    for word, number in LABELED.findall(text):
        key = {"sore": "soreness", "slept": "sleep"}.get(word.lower(), word.lower())
        found[key] = float(number)
    if not found:
        bare = re.fullmatch(r"\s*(\d)\s*[, ]\s*(\d)(?:\s*[, ]\s*(\d+(?:\.\d+)?))?\s*", text)
        if bare:
            found = {"energy": float(bare.group(1)), "soreness": float(bare.group(2))}
            if bare.group(3):
                found["sleep"] = float(bare.group(3))
    ok = {"energy": (1, 5), "soreness": (0, 5), "sleep": (0, 14)}
    clean = {k: (int(v) if k != "sleep" else v) for k, v in found.items() if ok[k][0] <= v <= ok[k][1]}
    return clean or None


def missing(row: dict | None, ask: dict) -> tuple:
    if ask["kind"] == "score":
        return () if row and row.get("score") is not None else ("score",)
    names = {"energy": "energy", "soreness": "soreness", "sleep": "sleep_hours"}
    return tuple(n for n, col in names.items() if not row or row.get(col) is None)


def save(user, day: date, ask: dict, values: dict, now: datetime) -> dict:
    cols = {"energy": "energy", "soreness": "soreness", "sleep": "sleep_hours", "score": "score"}
    row = db.set_daily_checkin(user.id, day, **{cols[k]: v for k, v in values.items()})
    if ask["kind"] == "score":
        row = db.set_daily_checkin(user.id, day, score_source=ask["source"]["key"])
    if not missing(row, ask):
        row = db.set_daily_checkin(user.id, day, answered_at=now)
    return row


# --- the band from their answer ----------------------------------------------------------------------------------------

def band_from(row: dict | None) -> str | None:
    """push / maintain / recover from today's answer, or None (no answer yet)."""
    if not row:
        return None
    if row.get("score") is not None and row.get("score_source"):
        tiers = bands().get(sources.by_key(row["score_source"]).get("bands") or row["score_source"])
        if tiers:
            return "push" if row["score"] >= tiers[0] else "maintain" if row["score"] >= tiers[1] else "recover"
    if row.get("energy") is None or row.get("soreness") is None:
        return None
    rule = bands()["checkin"]
    sleep = row.get("sleep_hours")
    if row["energy"] <= rule["recover_if"]["energy_at_most"] or row["soreness"] >= rule["recover_if"]["soreness_at_least"]:
        band = "recover"
    elif (row["energy"] >= rule["push_if"]["energy_at_least"] and row["soreness"] <= rule["push_if"]["soreness_at_most"]
          and sleep is not None and sleep >= rule["push_if"]["sleep_hours_at_least"]):
        band = "push"
    else:
        band = "maintain"
    if sleep is not None and sleep < rule["short_sleep_hours"] and band != "recover":
        band = {"push": "maintain", "maintain": "recover"}[band]
    return band


# --- their reply to a daily question (agent.ingest, code only) ----------------------------------------------------------

def open_question(user, now: datetime, use_fixtures: bool = False) -> dict | None:
    """Today's daily question when it was asked and isn't fully answered: {"ask", "row"}, else None."""
    ask = asks(user, use_fixtures)
    if ask is None:
        return None
    row = db.daily_checkin(user.id, day_of(user, now))
    if not row or not row.get("asked_at") or not missing(row, ask):
        return None
    return {"ask": ask, "row": row}


def answer(user, text: str, now: datetime, use_fixtures: bool = False) -> Reply | None:
    """Their answer to the open daily question: the next part asked, or the day plan once it's complete. None when
    the message isn't an answer (the agent handles it)."""
    found = open_question(user, now, use_fixtures)
    if not found:
        return None
    values = read(found["ask"], text)
    if not values:
        return None
    day = day_of(user, now)
    row = save(user, day, found["ask"], values, now)
    still = missing(row, found["ask"])
    if still:
        return question(found["ask"], still)
    from core import day_plan
    plan = day_plan.build(user, now, use_fixtures)
    db.log_nudge(user.id, day, "day_plan", plan.text, "reply", "after their answer", now)
    return plan


# --- the tick: what's due for one person now ---------------------------------------------------------------------------

def send_time(user, day: date) -> datetime | None:
    a = db.profile_answers(user.id)
    when = settings()["send_at"].get(a.get("preferred_time") or "morning")
    at = a.get("wake_time") if when == "wake" else when
    return datetime.combine(day, time.fromisoformat(at), user.tz) if at else None


def _sent(user, day: date, kind: str) -> bool:
    return any(n["kind"] == kind for n in db.nudges_on(user.id, day, ("sent", "reply")))


def tick(user, now: datetime, deliver, use_fixtures: bool = False) -> list[str]:
    """Send what's due (each through the limits). Returns the kinds sent. Only after onboarding is done."""
    if onboarding.state(user) != onboarding.DONE:
        return []
    day = day_of(user, now)
    at = send_time(user, day)
    out = []
    if at and now >= at and not _sent(user, day, "day_plan"):
        ask = asks(user, use_fixtures)
        row = db.daily_checkin(user.id, day)
        if ask and missing(row, ask):
            if not (row and row.get("asked_at")):
                if nudges.send(user, "daily_question", question(ask), now, deliver):
                    db.set_daily_checkin(user.id, day, asked_at=now)
                    out.append("daily_question")
            elif now >= datetime.fromisoformat(row["asked_at"]) + timedelta(minutes=settings()["answer_wait_min"]):
                from core import day_plan
                if nudges.send(user, "day_plan", day_plan.build(user, now, use_fixtures, no_answer=True), now, deliver):
                    out.append("day_plan")
        else:
            from core import day_plan
            if nudges.send(user, "day_plan", day_plan.build(user, now, use_fixtures), now, deliver):
                out.append("day_plan")
    check = activity_check(user, day, now)
    if check and nudges.send(user, "activity_check", check, now, deliver):
        out.append("activity_check")
    return out


def activity_check(user, day: date, now: datetime) -> Reply | None:
    """After the day plan's session time (+ a wait): did it happen? None if not due, done, or already asked."""
    row = db.daily_checkin(user.id, day)
    plan = (row or {}).get("plan_json")
    if not plan or not plan.get("start") or _sent(user, day, "activity_check"):
        return None
    end = datetime.fromisoformat(plan["start"]) + timedelta(minutes=plan["minutes"] +
                                                            settings()["activity_check_after_min"])
    if now < end or _done_today(user, day, plan):
        return None
    s = settings()
    session = plan["session"].removeprefix("a ").removeprefix("an ")
    return Reply(s["activity_question"].format(session=session),
                 tuple(Button(label, f"{data} {plan['type']}") for label, data in s["activity_buttons"].items()))


def _done_today(user, day: date, plan: dict) -> bool:
    """A workout of that type is already recorded today (a plan marked done, or one they added)."""
    for p in db.plans_between(user.id, day, day):
        if p["completed"] == 1:
            return True
    from connectors.manual import ManualSource
    return bool(ManualSource().workouts(user, day))


# --- their answer to the activity check (buttons "done easy_run", "skipped easy_run", "other easy_run") ------------------

ACTIVITY = re.compile(r"^(done|skipped|other) ([a-zA-Z_]+)$")
DONE_TEXT = "Nice work. Logged {session} at {time}."
SKIPPED_TEXT = "No problem. I'll plan tomorrow with that in mind."
OTHER_TEXT = 'What did you do instead? Tell me like "30-min walk at 6pm".'


def activity_answer(user, text: str, now: datetime) -> Reply | None:
    """A press on the activity check's buttons, read by code; None for anything else."""
    m = ACTIVITY.match(text.strip())
    if not m:
        return None
    day = day_of(user, now)
    row = db.daily_checkin(user.id, day) or {}
    plan = row.get("plan_json")
    if not plan:
        return None
    if m.group(1) == "done":
        from connectors.manual import ManualSource
        start = datetime.fromisoformat(plan["start"])
        ManualSource().add_workout(user, plan["type"], start, start + timedelta(minutes=plan["minutes"]),
                                   plan["minutes"], None)
        db.set_daily_checkin(user.id, day, plan_json={**plan, "status": "done"})
        from core.labels import clock
        return Reply(DONE_TEXT.format(session=plan["session"], time=clock(start)))
    if m.group(1) == "skipped":
        db.set_daily_checkin(user.id, day, plan_json={**plan, "status": "skipped"})
        return Reply(SKIPPED_TEXT)
    return Reply(OTHER_TEXT)


def is_code_answer(user, text: str, now: datetime, use_fixtures: bool = False) -> bool:
    """Their message is an answer code handles: an activity-check button, or the open daily question's answer."""
    if ACTIVITY.match(text.strip()) and (db.daily_checkin(user.id, day_of(user, now)) or {}).get("plan_json"):
        return True
    found = open_question(user, now, use_fixtures)
    return bool(found and read(found["ask"], text))
