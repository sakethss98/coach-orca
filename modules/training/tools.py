"""Training tools for the agent: check-in, plan, consult answer, done, manual workouts, explain.

The check-in is database state (`plans.status = awaiting_checkin`), not a paused graph: start_checkin
asks the question, submit_checkin runs the planner once the answer is known. A request the rules would
change gets one question first (`awaiting_confirm`, answered with confirm_override; unanswered for
2 hours it expires and nothing is planned). Plan messages and questions are built by code and sent as
they are (artifact {"verbatim": text}).
"""
import re
from datetime import datetime, time, timedelta
from typing import Literal

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from connectors.health import Health
from connectors.manual import ManualSource
from core import bedtime, changes, changesets, db, sources, users, voice
from core.config import CONSULT_TTL_MIN
from core.labels import clock, clock_range, oura_label, workout_label, workout_phrase
from core.timeparse import parse_clock_time
from core.tools import GroupBy, Messages, as_json, range_for, range_label, turn, with_range_args
from core.tools import READ, WRITE, access
from langchain_core.messages import HumanMessage, ToolMessage
from modules.training import checkin, history, planner, window
from modules.training.activity import OURA_MATCHES, OURA_MATCH_SLACK
from modules.training.blocks import blocks_of, default_minutes
from modules.training.messages import format_plan, format_why, readiness_line
from modules.training.schemas import DoneType
import today

PLANNER = planner.build_graph()   # no checkpointer: a planner run never pauses
CONSULT_TTL = timedelta(minutes=CONSULT_TTL_MIN)
SKIPPED = {"energy": None, "soreness": None, "note": None, "constraints": [], "label": "skipped"}


def _workouts_source(t) -> dict | None:
    """Where their workouts come from (core/sources.py), when it records workouts we can match; else None."""
    found = sources.for_metric(t.user, "workouts", t.use_fixtures)
    return found if found and found.get("marks_workouts") else None


def _not_found(src: dict | None, which: str = "") -> str:
    """"Oura doesn't have a matching workout. Oura only shares workouts the ring recorded." from their source's
    config; nothing when they have no source (there's no record to check: the offer to add it follows)."""
    if src is None:
        return ""
    note = f" {src['workouts_note']}" if src.get("workouts_note") else ""
    return f"{src['name']} doesn't have a matching workout{which}.{note} "


def expire_consults(t) -> list[dict]:
    """Questions left unanswered for 2 hours expire: no plan, nothing sent, nothing scored."""
    return db.expire_consults(t.user.id, t.now, CONSULT_TTL)


def _sync(t, refresh: bool = False) -> dict:
    """Today's Oura bundle (fetched again with `refresh`); marks plan blocks Oura already recorded."""
    health = Health(t.use_fixtures)
    if refresh:
        health.refresh(t.user, t.day, t.now)
    bundle = health.bundle(t.user, t.day, now=t.now)
    today.sync_oura_completions(t.user, t.day, bundle["workouts_by_day"], t.user.goals()["activity"])
    return bundle


RUN_TYPES = {"easy_run", "long_run"}


def _program_request(t) -> list[dict] | None:
    """Today's session from their goal plan as request blocks, when the goals module is on (else None)."""
    if "goals" not in t.user.enabled_modules:
        return None
    from modules.goals import service      # imported here: the training module works without goals
    return service.today_request(t.user, t.day)


def _with_program(request: list[dict] | None, program: list[dict] | None) -> list[dict] | None:
    """Their request, or the program's session when they named none. A run they asked for without minutes on a
    program day takes the program's run ("a run then weights" = today's easy run, then strength)."""
    if not request:
        return program
    runs = [b for b in program or [] if b["workout_type"] in RUN_TYPES]
    out = []
    for b in request:
        if b["workout_type"] in RUN_TYPES and not b.get("duration_min") and runs:
            out.append(dict(runs[0]))
        else:
            out.append(b)
    return out


def _plan_reply(state: dict, t=None) -> tuple[str, dict]:
    if state.get("consult"):
        return ("Question sent to them as is: the rules would change what they asked for; their yes or no "
                "comes next."), {"verbatim": state["consult"]}
    final = state["final_plan"]
    summary = f"Plan sent to them as is: {final['workout_type']}, {final['duration_min']} min, {final['time_slot']}."
    text = format_plan(state, sources.for_metric(users.get(state["user_id"]), "workouts",
                                                 state.get("use_fixtures", False)))
    offer = _offer_tomorrow(t, state.get("overrides") or [], text) if t else None
    if offer:
        text += f"\n{offer}"
        summary += " With an offer to add it to tomorrow's plan: their yes or no comes next."
    asked = _ask_diet(state, t) if t and not offer and not final.get("follow_up") else None
    if asked:                             # one question a message: not under an offer or a rest day's own question
        return (summary + " With the question which foods they don't eat: their answer comes next.",
                {"verbatim": f"{text}\n\n{asked.text}", "buttons": [[b.label, b.data, b.row] for b in asked.buttons]})
    return summary, {"verbatim": text}


def _ask_diet(state: dict, t):
    """Their diet isn't known, so the plan names no dish: the diet question, once (code; the dish follows the
    answer), or None."""
    from core import later
    return later.food_moment(t.user, t.day, t.now, {"after_workout": {
        "remaining": state["context"]["remaining"], "protein_g": state["context"]["meal_protein_g"]}})


# --- "Add it to tomorrow's plan?" [Add] [Not now]: the session that didn't fit before bed ------------------------

TOMORROW_BUTTONS = [["Add", "yes"], ["Not now", "no"]]
NOT_ADDED = "OK, I won't add it."


def _offer_tomorrow(t, overrides: list[dict], text: str) -> str | None:
    """When the bedtime rule moved what they wanted to tomorrow, offer to put it on tomorrow's plan (code-built,
    always asked: a yes saves it, a no changes nothing)."""
    slot = next((o["tomorrow"] for o in reversed(overrides) if o.get("tomorrow")), None)
    if not slot:
        return None
    wanted = workout_phrase(slot["workout_type"], slot["duration_min"])
    at = clock(datetime.combine(datetime.fromisoformat(slot["day"]).date(), time.fromisoformat(slot["start"])))
    if "goals" in t.user.enabled_modules:
        from modules.goals import service
        if service.active(t.user):        # on a program: through its own sessions (moved, never missed), or no offer
            from modules.goals.tools import program_tomorrow_offer
            return program_tomorrow_offer(t, slot, at)
    ask = "Add it to tomorrow's plan?" if f"Tomorrow at {at}" in text else f"Add {wanted} tomorrow at {at}?"
    result = changes.propose(t, "schedule_tomorrow", {**slot, "buttons": TOMORROW_BUTTONS, "declined": NOT_ADDED},
                             f"add {wanted} to tomorrow's plan at {at}", ask=ask, always=True)
    return result["text"]


@changes.applies("schedule_tomorrow")
def _apply_tomorrow(user, args: dict, now, use_fixtures: bool) -> str:
    day = datetime.fromisoformat(args["day"]).date()
    db.set_scheduled_session(user.id, day, args["workout_type"], args["duration_min"], args.get("intensity"),
                             args["start"], now)
    at = clock(datetime.combine(day, time.fromisoformat(args["start"])))
    return f"Added: {workout_phrase(args['workout_type'], args['duration_min'])} tomorrow at {at}. " \
           f"It'll be in tomorrow's plan."


@access(WRITE)
@tool(response_format="content_and_artifact")
def start_checkin(request_text: str | None, config: RunnableConfig) -> tuple[str, dict]:
    """Start a workout check-in: asks energy (1-5) and soreness (0-5). Use when they want a workout now.
    request_text: the workout they asked for, exactly as written ("HIIT", "run + strength"), or null."""
    t = turn(config)
    expire_consults(t)
    try:
        readiness = _sync(t)["today"]["readiness_score"]
    except Exception:     # no Oura data must never block a check-in
        readiness = None
    if planner.is_late(t.user, t.day, t.now):     # too late to train: no question, straight to rest
        return _plan_reply(planner.run_plan(PLANNER, t.user, t.now, t.use_fixtures, SKIPPED), t)
    db.start_plan(t.user.id, t.day, planner.new_thread_id(t.now), t.now, t.session_id,
                  {"text": request_text} if request_text else None)
    if bedtime.of(t.user) is None:               # timing a session needs their bedtime: asked once, then saved
        return _ask_bedtime()
    text = f"{readiness_line(readiness)}\n{planner.CHECKIN_QUESTION}"
    return "Check-in question sent to them as is. Wait for their answer.", {"verbatim": text}


def _ask_bedtime() -> tuple[str, dict]:
    return ("Bedtime question sent to them as is; the check-in question follows their answer.",
            {"verbatim": bedtime.BEDTIME_ASK})


def checkin_question(t) -> str:
    """The check-in question with today's readiness line (sent after their bedtime answer, when a check-in waits)."""
    try:
        readiness = _sync(t)["today"]["readiness_score"]
    except Exception:
        readiness = None
    return f"{readiness_line(readiness)}\n{planner.CHECKIN_QUESTION}"


@access(WRITE)
@tool(response_format="content_and_artifact")
def submit_checkin(answer: str, config: RunnableConfig) -> tuple[str, dict]:
    """Their answer to the check-in question, exactly as they wrote it ("4 2 slept badly", "skip",
    "5 0 give me run + strength"). Plans a workout for right now."""
    t = turn(config)
    expire_consults(t)
    pending = db.pending_plan(t.user.id)
    plan_id = pending["id"] if pending and pending["date"] == t.day.isoformat() else None
    if bedtime.of(t.user) is None:
        if plan_id is None:
            db.start_plan(t.user.id, t.day, planner.new_thread_id(t.now), t.now, t.session_id, None)
        return _ask_bedtime()
    request_text = ((pending["requested_json"] or {}).get("text") if plan_id else None)
    try:
        parsed = checkin.parse(answer, request_text, t.user.id)
    except checkin.CheckinError as e:
        return as_json({"planned": False, "reason": str(e)}), {}
    parsed["request"] = _with_program(parsed["request"], _program_request(t))
    answered = parsed["energy"] is not None or parsed["soreness"] is not None
    answer_ = {k: parsed[k] for k in ("energy", "soreness", "note", "constraints")}
    answer_["label"] = "just now" if answered else "skipped"
    return _plan_reply(planner.run_plan(PLANNER, t.user, t.now, t.use_fixtures, answer_, plan_id,
                                        request=parsed["request"]), t)


@access(WRITE)
@tool(response_format="content_and_artifact")
def plan_workout(request: str | None, config: RunnableConfig) -> tuple[str, dict]:
    """Plan a workout for right now without asking the check-in questions again (reuses today's latest
    check-in, if any). request: the workout they asked for, exactly as written ("strength"), or null."""
    t = turn(config)
    expire_consults(t)
    if bedtime.of(t.user) is None and not planner.is_late(t.user, t.day, t.now):
        db.start_plan(t.user.id, t.day, planner.new_thread_id(t.now), t.now, t.session_id,
                      {"text": request} if request else None)
        return _ask_bedtime()
    latest = db.latest_checkin(t.user.id, t.day)
    if latest:
        answer = {"energy": latest["energy"], "soreness": latest["soreness"], "note": request or latest["note"],
                  "constraints": [], "label": f"from what you told me at {clock(latest['checkin_at'][11:16])}"}
    else:
        answer = {**SKIPPED, "note": request}
    blocks = checkin.parse("", request, t.user.id)["request"] if request else None
    blocks = _with_program(blocks, _program_request(t))
    return _plan_reply(planner.run_plan(PLANNER, t.user, t.now, t.use_fixtures, answer, request=blocks), t)


def _offered_to_add_this_turn(messages: list) -> bool:
    """mark_done found nothing in Oura in reply to their latest message, so it asked whether to add the workout:
    they haven't answered yet (adding it now would invent its time)."""
    last_human = max((i for i, m in enumerate(messages) if isinstance(m, HumanMessage)), default=-1)
    return any(isinstance(m, ToolMessage) and m.name == "mark_done" and isinstance(m.artifact, dict)
               and m.artifact.get("offered_add") for m in messages[last_human + 1:])


def _asked_this_turn(messages: list) -> bool:
    """The question was sent in reply to their latest message: they haven't answered it yet."""
    last_human = max((i for i, m in enumerate(messages) if isinstance(m, HumanMessage)), default=-1)
    return any(isinstance(m, ToolMessage) and m.name in ("submit_checkin", "plan_workout")
               for m in messages[last_human + 1:])


@access(WRITE)
@tool(response_format="content_and_artifact")
def confirm_override(choice: Literal["yes", "no"], messages: Messages, config: RunnableConfig) -> tuple[str, dict]:
    """Their yes or no to the workout question ("I'd suggest a 30-min walk instead. Still want HIIT?"):
    "yes" = plan what they asked for anyway, "no" = plan the suggestion (also when they pick the suggestion,
    e.g. "ok, the walk"). Also for a yes/no to a question that expired (it tells them)."""
    t = turn(config)
    if _asked_this_turn(messages):
        return as_json({"planned": False, "reason": "the question was asked in this same turn: no answer yet"}), {}
    expire_consults(t)
    pending = db.pending_confirm(t.user.id)
    if pending is None:
        if db.expired_consult(t.user.id, t.day):
            return ("Sent to them as is: the question expired.",
                    {"verbatim": "That question expired, so nothing was planned. Want a workout now?"})
        return as_json({"planned": False, "reason": "no question is waiting"}), {}
    return _plan_reply(planner.answer_consult(PLANNER, t.user, t.now, t.use_fixtures, pending, choice), t)


def _offer(workout_type: str | None, minutes: int | None, start) -> str:
    """"Want me to add 49 min of HIIT at 10:37am?" from what they said, or a plain "with a time?"."""
    if workout_type is None:
        return "Want me to add it with a time?"
    return f"Want me to add {workout_phrase(workout_type, minutes)}{f' at {clock(start)}' if start else ''}?"


def _oura_saw(t, workout_type: str | None, start) -> dict | None:
    """Today's Oura workout that matches what they said they did (type, and time when they gave one)."""
    allowed = OURA_MATCHES.get(workout_type) if workout_type else None
    for w in Health(t.use_fixtures).oura.workouts(t.user, t.day):
        begin = datetime.fromisoformat(w["start"])
        if allowed is not None and w["activity"] not in allowed:
            continue
        if start is None or abs(begin - start) <= OURA_MATCH_SLACK:
            return w
    return None


@access(WRITE)
@tool(response_format="content_and_artifact")
def mark_done(feeling: str | None, messages: Messages, config: RunnableConfig, workout_type: DoneType | None = None,
              minutes: int | None = None, start_time_text: str | None = None) -> tuple[str, dict]:
    """They did a workout: today's planned one ("done", "did the run") or another ("I did 49 min HIIT at 10:37").
    Only their device's record counts here: fetches it again and marks what it recorded, with its times; when it
    doesn't have it (or they have no device), it says so and offers to add it (then add_manual_workout on their
    yes). feeling: how it
    felt, or null. workout_type, minutes, start_time_text: what they said they did, exactly as said, or null.
    The text is sent to them as is."""
    t = turn(config)
    src = _workouts_source(t)
    if src is not None:
        _sync(t, refresh=True)
    stated_start = parse_clock_time(start_time_text, t.now)
    plan = next((p for p in reversed(db.plans_between(t.user.id, t.day, t.day))
                 if (p["plan_json"] or {}).get("workout_type") != "rest"), None)
    if plan is None:
        seen = _oura_saw(t, workout_type, stated_start) if src else None
        if seen:
            say = (f"{src['name']} has it: {oura_label(seen['activity']).lower()} "
                   f"{clock_range(seen['start'][11:16], seen['end'][11:16])}.")
        else:
            say = f"{_not_found(src)}{_offer(workout_type, minutes, stated_start)}"
        return (as_json({"done": [], "no_plan_today": True, "device_has_it": seen is not None, "say": say,
                         "sent_as_is": True}),
                {"verbatim": say, "wrote": False, "offered_add": seen is None})
    if feeling:
        db.set_feeling(plan["id"], feeling)
    p, done = plan["plan_json"], plan["blocks_done"]
    labels = [workout_label(b["workout_type"], p.get("split_day")) for b in blocks_of(p)]
    if not done and plan["completed"] == 1:      # an older plan marked done as a whole
        done = {0: {"start": plan["actual_start"], "end": plan["actual_end"], "done_by": plan["done_by"]}}
    result = {
        "done": [{"workout": labels[i], "time": clock_range(d["start"][11:16], d["end"][11:16]),
                  "from_device": sources.by_key(d["done_by"]) is not None} for i, d in sorted(done.items())],
        "feeling": feeling,
    }
    said = []
    if result["done"]:
        by = {i: sources.by_key(d["done_by"]) for i, d in done.items()}
        said.append("Marked done: " + ", ".join(
            f"{labels[i]} {clock_range(d['start'][11:16], d['end'][11:16])}"
            + (f" (from {by[i]['name']})" if by[i] else "") for i, d in sorted(done.items())) + ".")
    missing = [labels[i] for i in range(len(labels)) if i not in done]
    if missing:
        result["not_found"] = missing
        offer = _offer(workout_type, minutes, stated_start)
        which = "" if len(labels) == 1 else f" for the {' and '.join(missing).lower()}"
        said.append(f"{_not_found(src, which)}{offer}")
    their = next((str(m.content) for m in reversed(messages) if isinstance(m, HumanMessage)), "")
    if result["done"] and not missing and not FOOD_ASK.search(their):     # they asked about food: that answer covers it
        from core import post_workout
        last = max(done.items(), key=lambda kv: kv[1]["end"])
        b = blocks_of(p)[last[0]]
        w_start, w_end = datetime.fromisoformat(last[1]["start"]), datetime.fromisoformat(last[1]["end"])
        if post_workout.first_time(t.user, {"start": w_start, "end": w_end}, t.now):
            after = post_workout.build(t.user, {"workout_type": b["workout_type"],
                                                "minutes": round((w_end - w_start).total_seconds() / 60),
                                                "end": w_end}, t.now, t.use_fixtures)
            said.append(after.text.split("\n", 1)[1])        # what to eat and drink next (the praise is the "Marked done")
    if result["done"] and not missing and not feeling:
        said.append("How did it feel?")
    result["say"] = " ".join(said)
    result["sent_as_is"] = True
    return as_json(result), {"verbatim": result["say"], "wrote": bool(result["done"]) or bool(feeling),
                             "offered_add": bool(missing)}


HELD_WORKOUT = "Did you say {workout}? That seems long, so I haven't saved it."


@changes.applies("add_held_workout")
def _apply_held_workout(user, args: dict, now, use_fixtures: bool) -> str:
    w = ManualSource().add_workout(user, args["workout_type"], datetime.fromisoformat(args["start"]),
                                   datetime.fromisoformat(args["end"]), args["minutes"], args["feeling"])
    changesets.record(user, now, "manual_workouts", w["id"], None, w)
    return f"Added {workout_phrase(args['workout_type'], args['minutes']).removeprefix('a ').removeprefix('an ')} " \
           f"({clock_range(args['start'][11:16], args['end'][11:16])})."


@access(WRITE)
@tool(response_format="content_and_artifact")
def add_manual_workout(workout_type: DoneType, minutes: int | None, start_time_text: str | None,
                       feeling: str | None, messages: Messages, config: RunnableConfig) -> tuple[str, dict]:
    """Add exercise their device did not record ("did a 30 min walk at 6", or the time they give after
    "… doesn't have a matching workout"), or any workout when they have no device. Exercise only. If today's plan has a part of this type that
    isn't done, it marks that part done. minutes: as they said, or null (a usual length for the type is
    assumed). start_time_text: when it started, exactly as written, or null (it just ended)."""
    t = turn(config)
    if _offered_to_add_this_turn(messages):
        return as_json({"added": False, "reason": "mark_done asked them in this same turn whether to add it: no "
                                                  "answer yet"}), {}
    length = timedelta(minutes=minutes or default_minutes(workout_type))
    start = parse_clock_time(start_time_text, t.now)
    if start is None:
        end = t.now
        start = end - length
    else:
        end = start + length
    if t.voice and minutes and minutes > voice.settings()["plausible"]["workout_minutes"]:
        # A voice note can be misheard (50 for 15): a length past config/voice.yaml is asked about, not saved.
        workout = workout_phrase(workout_type, minutes)          # "a 250-min walk", "250 min of HIIT"
        ask = HELD_WORKOUT.format(workout=workout)
        args = {"workout_type": workout_type, "minutes": minutes, "feeling": feeling,
                "start": start.isoformat(timespec="seconds"), "end": end.isoformat(timespec="seconds")}
        text = changes.propose(t, "add_held_workout", args, f"add {workout}", ask=ask, always=True)["text"]
        return as_json({"added": False, "held_not_saved": workout, "sent_as_is": True}), \
            {"verbatim": text}
    open_plan = db.latest_open_plan(t.user.id, t.day)
    if open_plan:
        blocks = blocks_of(open_plan["plan_json"])
        index = next((i for i, b in enumerate(blocks)
                      if b["workout_type"] == workout_type and i not in open_plan["blocks_done"]), None)
        if index is not None:
            db.mark_block_done(open_plan["id"], index, start, end, round(length.total_seconds() / 60), "chat",
                               t.now, feeling)
            return as_json({"added": True, "completed_planned": True, "workout": workout_label(workout_type),
                            "minutes": minutes, "time": clock_range(start, end), "sent_as_is": True}), \
                _after_workout(t, workout_type, round(length.total_seconds() / 60), end)
    w = ManualSource().add_workout(t.user, workout_type, start, end, minutes, feeling)
    changesets.record(t.user, t.now, "manual_workouts", w["id"], None, w)
    return as_json({"added": True, "id": w["id"], "workout": workout_label(workout_type),
                    "minutes": minutes, "time": clock_range(start, end), "sent_as_is": True}), \
        _after_workout(t, workout_type, minutes or round(length.total_seconds() / 60), end)


FOOD_ASK = re.compile(r"\b(eat|food|meal|snack|hungry|protein|drink)\b", re.I)


def _after_workout(t, workout_type: str, minutes: int, end) -> dict:
    """The post-workout message (core/post_workout.py) as code-built text of the reply: a workout logged in chat."""
    from core import post_workout
    start = end - timedelta(minutes=minutes or 0)
    if not post_workout.first_time(t.user, {"start": start, "end": end}, t.now):
        return {}                        # a device already sent this workout, and it got the message then
    reply = post_workout.build(t.user, {"workout_type": workout_type, "minutes": minutes, "end": end}, t.now,
                               t.use_fixtures)
    return {"verbatim": reply.text}


@access(READ)
@tool(response_format="content_and_artifact")
def explain_plan(config: RunnableConfig) -> tuple[str, dict]:
    """The full reasoning, numbers and rule changes behind today's latest plan ("why?")."""
    t = turn(config)
    return "Explanation sent to them as is.", {"verbatim": format_why(db.latest_planned(t.user.id, t.day),
                                                                      sources.name(t.user, "readiness", t.use_fixtures),
                                                                      sources.summary(t.user, t.use_fixtures))}


@access(READ)
@tool
@with_range_args
def workouts(config: RunnableConfig, days_back: int | None = None, start_text: str | None = None,
             end_text: str | None = None, group_by: GroupBy = None) -> str:
    """Workouts over a range of days (Oura, added in chat, and planned ones done), with totals, run distance and
    the longest run ("what has my training looked like the last 2 weeks?"). group_by "weekday" answers "which
    days do I usually skip workouts?". At most the last 90 days."""
    t = turn(config)
    found = range_for(t, days_back, start_text, end_text)
    if isinstance(found, dict):
        return as_json(found)
    start, end, note = found
    health, rules = Health(t.use_fixtures), t.user.goals()["activity"]
    plans = history.plans_by_day(t.user, start, end)
    items = history.activity_by_day(t.user, start, end, health.history(t.user, start, end, t.now),
                                    health.manual_by_day(t.user, start, end), rules, plans)
    result = history.summarize(items, plans, rules, t.day, group_by)
    return as_json({"range": range_label(start, end), **({"coverage": note} if note else {}), **result})


@access(READ)
@tool
def training_load(config: RunnableConfig, weeks: int = 4) -> str:
    """Their training load by week (Mon-Sun), computed by code: minutes, run km, hard days and the longest session
    each week, and this week so far against the highest of the 3 weeks before ("am I doing too much?",
    "how much did I train this month?"). weeks: how many weeks back, 1-12 (default 4)."""
    t = turn(config)
    weeks = max(1, min(int(weeks or 4), 12))
    monday = t.day - timedelta(days=t.day.weekday())
    start = monday - timedelta(weeks=weeks - 1)
    health, rules = Health(t.use_fixtures), t.user.goals()["activity"]
    plans = history.plans_by_day(t.user, start, t.day)
    items = history.activity_by_day(t.user, start, t.day, health.history(t.user, start, t.day, t.now),
                                    health.manual_by_day(t.user, start, t.day), rules, plans)
    return as_json({"range": range_label(start, t.day), **history.load(items, rules, t.day),
                    **({} if health.connected(t.user) else {"wearable": "not connected: chat-logged workouts only"})})


def after_bedtime(t, bedtime_: time) -> str:
    """Save their bedtime and say what it means; when a check-in was waiting for it, its question follows."""
    bedtime.save(t.user, bedtime_)
    text = bedtime.confirmation(bedtime_, t.day, t.user.tz)
    pending = db.pending_plan(t.user.id)
    if pending and pending["date"] == t.day.isoformat():
        text += "\n" + checkin_question(t)
    return text


@access(WRITE)
@tool(response_format="content_and_artifact")
def save_bedtime(time_text: str, config: RunnableConfig) -> tuple[str, dict]:
    """Save their usual bedtime when they tell it ("I go to bed around 11", "usually 10:30pm", "midnight").
    time_text: the time exactly as they wrote it. Workouts are timed to end well before it. The text is sent to
    them as is."""
    t = turn(config)
    found = window.read_bedtime(time_text)
    if found is None:
        return as_json({"saved": False, "could_not_read": time_text}), {}
    return as_json({"saved": True, "bedtime": found.strftime("%H:%M"), "sent_as_is": True}), \
        {"verbatim": after_bedtime(t, found), "wrote": True}


# --- their logged workouts: edit or remove any time (2026-12-03 audit: not only within 24 hours) ----------------

def _logged(t, day_text: str | None, workout: str | None) -> list[dict]:
    """Their chat-logged workouts on that day (today when none said), of that type when they named one."""
    from core.timeparse import resolve_past_day
    day = resolve_past_day(day_text, t.day) if day_text else t.day
    if day is None:
        return []
    start = datetime.combine(day, time(0), t.user.tz)
    found = db.manual_workouts_between(t.user.id, start, start + timedelta(days=1))
    words = (workout or "").lower().replace("_", " ")
    return [w for w in found if not words or words in w["workout_type"].replace("_", " ").lower()
            or w["workout_type"].replace("_", " ").lower() in words]


def _workout_words(w: dict) -> str:
    return (f"{workout_phrase(w['workout_type'], w.get('minutes')).removeprefix('a ').removeprefix('an ')} "
            f"({clock_range(str(w['start'])[11:16], str(w['end'])[11:16])}, {str(w['start'])[:10]})")


@access(WRITE)
@tool(response_format="content_and_artifact")
def edit_workout(day_text: str | None, workout: DoneType | None, minutes: int | None, start_time_text: str | None,
                 new_type: DoneType | None, config: RunnableConfig) -> tuple[str, dict]:
    """Change a workout they logged in chat, on any day ("my walk yesterday was 45 min", "Monday's run was HIIT").
    day_text: the day as they said it (null = today); workout: its type as logged (null = that day's only one);
    minutes / start_time_text / new_type: what changes (null = unchanged). Saved at once, said in one line."""
    t = turn(config)
    found = _logged(t, day_text, workout)
    if len(found) != 1:
        return as_json({"changed": False, "reason": "no logged workout like that" if not found else
                        "more than one: ask which (the time)"}), {}
    w = found[0]
    start = datetime.fromisoformat(str(w["start"]))
    if start_time_text:
        at = parse_clock_time(start_time_text, datetime.combine(start.date(), time(23, 59), t.user.tz))
        if at is None:
            return as_json({"changed": False, "could_not_read": "the time"}), {}
        start = at
    length = minutes or w.get("minutes") or round((datetime.fromisoformat(str(w["end"])) - start).total_seconds() / 60)
    fields = {"start": start, "end": start + timedelta(minutes=length), "minutes": length,
              "workout_type": new_type or w["workout_type"]}
    db.update_manual_workout(t.user.id, w["id"], fields)
    after = {**w, **fields, "start": fields["start"].isoformat(), "end": fields["end"].isoformat()}
    return as_json({"changed": True, "sent_as_is": True}), {"verbatim": f"Updated: {_workout_words(after)}.",
                                                            "wrote": True}


@changes.applies("remove_workout")
def _apply_remove_workout(user, args: dict, now, use_fixtures: bool) -> str:
    db.delete_manual_workout(args["id"], user.id)
    return f"Removed {args['words']} from your log."


@access(WRITE, confirm=True)
@tool(response_format="content_and_artifact")
def remove_workout(day_text: str | None, workout: DoneType | None, config: RunnableConfig) -> tuple[str, dict]:
    """Remove a workout they logged in chat, on any day ("delete yesterday's walk"). day_text: the day as they said
    it (null = today); workout: its type (null = that day's only one). A delete: asked first."""
    t = turn(config)
    found = _logged(t, day_text, workout)
    if len(found) != 1:
        return as_json({"removed": False, "reason": "no logged workout like that" if not found else
                        "more than one: ask which (the time)"}), {}
    words = _workout_words(found[0])
    result = changes.propose(t, "remove_workout", {"id": found[0]["id"], "words": words},
                             f"remove {words} from your log")
    return as_json({"waiting_for_yes": result["waiting"], "sent_as_is": True}), {"verbatim": result["text"]}


TOOLS = [start_checkin, submit_checkin, plan_workout, confirm_override, mark_done, add_manual_workout, explain_plan,
         edit_workout, remove_workout,
         workouts, training_load, save_bedtime]
