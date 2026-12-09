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
from core.labels import clock, workout_phrase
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


def question(ask: dict, missing: tuple = ("energy", "soreness", "sleep"), hint: str | None = None) -> Reply:
    if ask["kind"] == "score":
        return Reply(ask["source"]["daily_question"])
    rows = settings()["rows"]
    buttons = tuple(Button(_label(name, value), f"{name} {value}", name) for name in missing for value in rows[name])
    if len(missing) == 3:
        text = settings()["no_device_question"]
    elif set(missing) == {"energy", "soreness"} and hint is None:
        text = "Morning! How's your energy (1–5) and soreness (0–5)?"
    else:
        text = f"Got it. And your {' and '.join('sleep hours' if m == 'sleep' else m for m in missing)}?"
    return Reply(f"{text}\n{hint}" if hint else text, buttons)


def _from_watch(user, day: date, use_fixtures: bool = False) -> str | None:
    """A device that sends us sleep (Apple Watch) and is their sleep source: last night's sleep fills the sleep
    answer; a morning payload without it gets that source's line on how to make it readable. Returns the line, or
    None."""
    src = sources.for_metric(user, "sleep", use_fixtures)
    if not src or src.get("connection") != "pushed":
        return None
    found = db.health_day(user.id, day, src["key"])
    if found and found.get("sleep_hours"):
        db.set_daily_checkin(user.id, day, sleep_hours=found["sleep_hours"])
        return None
    return src.get("sync_hint") if found else None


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

def resting_hr_up(user, day: date, use_fixtures: bool = False) -> float | None:
    """How far last night's resting heart rate (from a device that sends it) is above their 7-day average, or None."""
    src = sources.for_metric(user, "resting_hr", use_fixtures)
    if not src or src.get("connection") != "pushed":
        return None
    rows = db.health_days(user.id, src["key"], day - timedelta(days=7), day)
    today = next((r["resting_hr"] for r in rows if r["day"] == day.isoformat()), None)
    before = [r["resting_hr"] for r in rows if r["day"] != day.isoformat() and r["resting_hr"] is not None]
    return round(today - sum(before) / len(before), 1) if today is not None and len(before) >= 3 else None


def band_from(row: dict | None, rhr_up: float | None = None) -> str | None:
    """push / maintain / recover from today's answer, or None (no answer yet). `rhr_up`: last night's resting heart
    rate above their average (a device that sends it): high enough, one band down."""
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
    if rhr_up is not None and rhr_up >= rule["high_resting_hr_bpm"] and band != "recover":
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
    at = (a.get("wake_time") or (user.goals().get("schedule") or {}).get("wake_time") or settings()["wake_fallback"]) \
        if when == "wake" else when
    return datetime.combine(day, time.fromisoformat(at), user.tz)


def _sent(user, day: date, kind: str) -> bool:
    return any(n["kind"] == kind for n in db.nudges_on(user.id, day, ("sent", "reply", "not_today")))


def plan_deadline(user, day: date, asked_at: datetime) -> datetime:
    """When the plan goes out with no answer: `answer_wait_min` after the question or 30 min before the earliest start
    in their window, whichever is first, but never sooner than `min_answer_min` after asking."""
    s = settings()
    answers = db.profile_answers(user.id)
    preferred = answers.get("preferred_time") or "morning"
    w = s["windows"][preferred]
    if preferred == "morning":
        wake = datetime.combine(day, time.fromisoformat(answers.get("wake_time") or "07:00"), user.tz)
        earliest = wake + timedelta(minutes=w["from_wake_min"])
    else:
        earliest = datetime.combine(day, time.fromisoformat(w[0]), user.tz)
    due = min(asked_at + timedelta(minutes=s["answer_wait_min"]), earliest - timedelta(minutes=s["before_window_min"]))
    return max(due, asked_at + timedelta(minutes=s["min_answer_min"]))


def reserve(user, day: date, now: datetime, kind: str) -> int:
    """How many more important coach-first messages are still due today (config `limits.priority`): the morning
    message until it's out, the reminder while today's session is ahead, the activity check while it isn't done."""
    rank = settings()["limits"]["priority"]
    mine = rank.get(kind, 9)
    plan = (db.daily_checkin(user.id, day) or {}).get("plan_json") or {}
    still = []
    if not _sent(user, day, "day_plan"):
        still.append("day_plan")
    if plan.get("start") and not plan.get("status"):
        start = datetime.fromisoformat(plan["start"])
        from core import reminders
        if start > now and not reminders.sent_for(user, day, start):
            still.append("reminder")
        if not _sent(user, day, "activity_check"):
            still.append("activity_check")
    return sum(1 for k in still if rank.get(k, 9) < mine)


def tick(user, now: datetime, deliver, use_fixtures: bool = False) -> list[str]:
    """Send what's due (each through the limits; held ones go at a later tick). Returns the kinds sent. Only after
    onboarding is done."""
    if onboarding.state(user) != onboarding.DONE:
        return []
    from core import tone
    if tone.paused_today(user, day_of(user, now)):        # they said stop or pause today: nothing more today
        return []
    from core import day_plan
    day = day_of(user, now)
    at = send_time(user, day)
    out = []
    if at and now >= at and not _sent(user, day, "day_plan"):
        ask = asks(user, use_fixtures)
        row = db.daily_checkin(user.id, day)
        late = now - at > timedelta(minutes=settings()["late_question_min"])
        asked_signal = (user.goals().get("signal_pending") or {})
        asked_any = bool(row and row.get("asked_at")) or (asked_signal.get("kind") == "data"
                                                         and asked_signal.get("day") == day.isoformat())
        if late and not asked_any:
            # Too late for the morning question (the server wasn't running at the send time): the plan for a normal
            # day, now, and nothing asked.
            if not nudges.blocked(user, "day_plan", now) and nudges.send(
                    user, "day_plan", day_plan.build(user, now, use_fixtures), now, deliver,
                    note=f"late start: {clock(at)} send time passed"):
                out.append("day_plan")
        elif ask and missing(row, ask):
            if not (row and row.get("asked_at")):
                hint = _from_watch(user, day, use_fixtures)
                row = db.daily_checkin(user.id, day)
                if nudges.send(user, "daily_question", question(ask, missing(row, ask), hint), now, deliver):
                    db.set_daily_checkin(user.id, day, asked_at=now)
                    out.append("daily_question")
            elif now >= plan_deadline(user, day, datetime.fromisoformat(row["asked_at"])):
                # The plan that follows its own unanswered question: the 90-min gap doesn't apply to it.
                if not nudges.blocked(user, "day_plan", now, exempt=("gap",)) and nudges.send(
                        user, "day_plan", day_plan.build(user, now, use_fixtures, no_answer=True), now, deliver,
                        exempt=("gap",), note="no answer to the question"):
                    out.append("day_plan")
        elif not nudges.blocked(user, "day_plan", now, exempt=("gap",) if asked_any else ()):
            # (the plan that follows its own question isn't held by the 90-min gap: live, 2026-12-04, it waited
            # from 1:30pm to 2:45pm behind the question it followed)
            from core import body_signals         # their data says take it easy: one question first (item 7)
            asked = (user.goals().get("signal_pending") or {})
            asked_today = asked.get("kind") == "data" and asked.get("day") == day.isoformat()
            cause = None if asked_today else body_signals.data_trigger(user, now, use_fixtures)
            if cause:
                if nudges.send(user, "signal_question", body_signals.data_question(cause), now, deliver):
                    body_signals.mark_asked(user, now, cause, day)       # only once it went out
                    out.append("signal_question")
            elif asked_today and now < plan_deadline(user, day, datetime.fromisoformat(asked["asked_at"])):
                pass                              # waiting for their answer (it brings the plan)
            elif nudges.send(user, "day_plan", day_plan.build(user, now, use_fixtures), now, deliver,
                             **({"exempt": ("gap",), "note": "no answer to the question"} if asked_today else {})):
                out.append("day_plan")
    from core import food_checkins, reminders
    remind = reminders.due(user, now, use_fixtures)
    if remind:
        start = datetime.fromisoformat(db.daily_checkin(user.id, day)["plan_json"]["start"])
        if nudges.send(user, "reminder", remind, now, deliver, exempt=("gap",), note=reminders.note_for(start)):
            out.append("reminder")
    check = activity_check(user, day, now, use_fixtures)
    if check and nudges.send(user, "activity_check", check, now, deliver):
        out.append("activity_check")
    food = food_checkins.due(user, now, use_fixtures)
    if food and nudges.send(user, food[0], food[1], now, deliver):
        out.append(food[0])
    from modules.nutrition import deficit          # Lose fat / Lean and toned: one weight question a week (part E)
    if _sent(user, day, "day_plan") and not _sent(user, day, "weight_check") and deficit.weight_due(user, day) and \
            nudges.send(user, "weight_check", Reply(deficit.settings()["weekly"]["ask"]), now, deliver):
        out.append("weight_check")
    from core import suggestions                     # Sunday evening: the week's one suggestion, asked (Commit C)
    if suggestions.send(user, now, deliver, use_fixtures):
        out.append(suggestions.KIND)
    return out


def activity_check(user, day: date, now: datetime, use_fixtures: bool = False) -> Reply | None:
    """After the day plan's session time (+ a wait): did it happen? None if not due, done, or already asked. A
    workout their device synced that overlaps the planned session marks it done first, and nothing is asked."""
    row = db.daily_checkin(user.id, day)
    plan = (row or {}).get("plan_json")
    if not plan or not plan.get("start") or plan.get("status") or _sent(user, day, "activity_check"):
        return None
    start = datetime.fromisoformat(plan["start"])
    end = start + timedelta(minutes=plan["minutes"])
    if now < end + timedelta(minutes=settings()["activity_check_after_min"]) or _done_today(user, day, plan):
        return None
    synced = _synced_match(user, day, start, end, use_fixtures)
    if synced:
        db.set_daily_checkin(user.id, day, plan_json={**plan, "status": "done", "done_by": synced["source"],
                                                      "actual_start": synced["start"], "actual_end": synced["end"]})
        return None
    s = settings()
    session = plan["session"].removeprefix("a ").removeprefix("an ")
    return Reply(s["activity_question"].format(session=session),
                 tuple(Button(label, f"{data} {plan['type']}") for label, data in s["activity_buttons"].items()))


SYNC_SLACK = timedelta(minutes=60)


def _synced_match(user, day: date, start: datetime, end: datetime, use_fixtures: bool) -> dict | None:
    """A workout their synced source recorded overlapping the planned session (± an hour), or None."""
    src = sources.for_metric(user, "workouts", use_fixtures)
    if not src or not src.get("marks_workouts"):
        return None
    try:
        from connectors.health import Health
        workouts = Health(use_fixtures).oura.workouts(user, day)
    except Exception:
        return None
    for w in workouts:
        w_start, w_end = datetime.fromisoformat(w["start"]), datetime.fromisoformat(w["end"])
        if w_start < end + SYNC_SLACK and w_end > start - SYNC_SLACK:
            return {"source": src["key"], "start": w["start"], "end": w["end"]}
    return None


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


def activity_answer(user, text: str, now: datetime, use_fixtures: bool = False) -> Reply | None:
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
        from core import post_workout
        from core.labels import clock
        after = post_workout.food_line(user, now, use_fixtures,
                                       post_workout.window.intensity_class(plan["type"]) == "hard")
        return Reply(f"{DONE_TEXT.format(session=plan['session'], time=clock(start))}\n{after}")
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
