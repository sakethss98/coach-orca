"""Core agent tools (saved memory, today's data, Oura refresh) and the helpers every tool uses.

Tools get who/when from the run config (`configurable`: user_id, now, session_id, use_fixtures),
never from globals or a tool argument, so one process can serve several users. Tool results are short JSON for
the model; text the person should see exactly as built goes in the artifact as {"verbatim": text}.

Every agent tool is labelled read or write (`@access`, M5 tool rules; the table is in CLAUDE.md). A read tool
changes nothing the person sees (caches and the coach's own bookkeeping aside); a write tool's result is what it
changed. Writes that change a plan, a goal or a setting, or delete anything, go through core/changes.propose.
"""
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Annotated, Literal

from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langgraph.prebuilt import InjectedState
from pydantic import BaseModel, Field

from connectors.health import NOT_CONNECTED, Health
from core import bedtime as bedtime_
from core import changes, changesets, db, history, memory, reply_rules, score, sources, users
from core.day import day_of
from core.labels import clock
from core.timeparse import resolve_dates, resolve_past_day, resolve_range
from modules.registry import enabled_modules
from modules.training.baseline import today_call
from modules.training.blocks import DEFAULT_MINUTES
import today   # the shared day view (root module, also used by the training planner)


READ, WRITE = "read", "write"


def access(kind: str, confirm: bool = False):
    """Label a tool read or write (put it above @tool). `confirm`: the write goes through core/changes.propose."""
    if kind not in (READ, WRITE):
        raise ValueError(kind)

    def label(t):
        t.metadata = {**(t.metadata or {}), "access": kind, "confirm": confirm}
        return t
    return label


SENT = {"sent_as_is": True}


@dataclass(frozen=True)
class Turn:
    user: users.User
    now: datetime
    day: date
    session_id: int | None
    use_fixtures: bool
    source: str = "text"        # "voice": their message is a transcribed voice note (core/voice.py)

    @property
    def voice(self) -> bool:
        return self.source == "voice"


def turn(config: RunnableConfig) -> Turn:
    c = config["configurable"]
    user = users.get(c["user_id"])
    now = datetime.fromisoformat(c["now"])
    return Turn(user, now, day_of(user, now), c.get("session_id"), bool(c.get("use_fixtures")),
                c.get("source") or "text")


# A tool argument of this type receives the conversation so far (hidden from the model).
Messages = Annotated[list, InjectedState("messages")]


def as_json(data) -> str:
    return json.dumps(data, default=str)


def ids_shown(messages: list, tool_names: set[str]) -> set[int]:
    """Entry ids that appeared in this conversation's results of these tools."""
    found = set()
    for m in messages:
        if isinstance(m, ToolMessage) and m.name in tool_names:
            found |= {int(i) for i in re.findall(r'"id": (\d+)', str(m.content))}
    return found


GroupBy = Literal["weekday", "week"] | None
# How every range tool reads its days (the same words in each tool's description).
RANGE_ARGS = ("days_back: a number of days ending today (\"over the last week\" / \"past 7 days\" = 7), or null. "
              "start_text / end_text: the days exactly as they said them (\"this week\", \"last week\", \"this month\", "
              "\"Oct 1\" to \"Oct 10\"), or null. group_by: \"weekday\" or \"week\" for patterns, or null.")


def with_range_args(func):
    """Appends RANGE_ARGS to a tool's description (put it under @tool), so each range tool explains them."""
    func.__doc__ = func.__doc__.rstrip() + "\n    " + RANGE_ARGS
    return func


def range_for(t: Turn, days_back: int | None, start_text: str | None, end_text: str | None):
    """(start, end, note) of the range they asked about, or a result explaining it couldn't be read."""
    found = resolve_range(days_back, start_text, end_text, t.day)
    if found is None:
        return {"could_not_read": [start_text, end_text], "reason": "not days that can be read, or in the future"}
    return found


def range_label(start: date, end: date) -> str:
    return f"{start:%a %b} {start.day}" if start == end else f"{start:%a %b} {start.day} to {end:%a %b} {end.day}"


# --- saved memory -------------------------------------------------------------

@access(WRITE)
@tool
def remember(fact: str, kind: str, start_text: str | None, end_text: str | None, config: RunnableConfig,
             keep_light: Literal["light", "very_light"] | None = None) -> str:
    """Save a fact the person explicitly asked you to remember.

    kind: goal, diet, preference, instruction, or context (temporary, usually with dates).
    start_text / end_text: the first and last day exactly as written ("Thu", "Sat", "tomorrow"), or null.
    keep_light: "light" when they want training kept light while it applies ("traveling, keep it light": no
    HIIT or long runs), "very_light" when only walking, mobility or rest makes sense ("I'm sick"), else null.
    """
    t = turn(config)
    start = end = None
    if start_text or end_text:
        dates = resolve_dates(start_text, end_text, t.day)
        if dates is None:
            return as_json({"saved": False, "could_not_read": [start_text, end_text],
                            "reason": "the dates can't be read, so nothing was saved"})
        start, end = dates
    fact_row = memory.remember(t.user, fact, kind, start, end, keep_light)
    changesets.record(t.user, t.now, "memory", fact_row["id"], None, fact_row)
    return as_json({"saved": True, "id": fact_row["id"], "fact": memory.describe(fact_row),
                    **({"workouts_kept_light": True} if fact_row["intensity_cap"] else {})})


# Words that make removing several facts at once clearly what they asked for.
FORGET_SEVERAL = re.compile(r"\b(both|all|every|everything|them)\b", re.I)


def _quoted(texts: list[str]) -> str:
    quoted = [f"“{x}”" for x in texts]
    return quoted[0] if len(quoted) == 1 else ", ".join(quoted[:-1]) + " and " + quoted[-1]


@changes.applies("forget")
def _apply_forget(user, args: dict, now, use_fixtures: bool) -> str:
    removed = memory.forget(user, args["memory_ids"])
    return f"Forgot {_quoted([memory.describe(f) for f in removed])}." if removed else "Nothing was saved there anymore."


@access(WRITE, confirm=True)
@tool(response_format="content_and_artifact")
def forget(memory_ids: list[int], state: Messages, config: RunnableConfig) -> tuple[str, dict]:
    """Remove saved facts by id (ids are listed with the saved facts). Code asks them to confirm first (or removes
    at once if they turned that off) and sends the text as is.
    If several facts could match what they said, list them and ask which instead of calling this."""
    t = turn(config)
    last = next((str(m.content) for m in reversed(state) if isinstance(m, HumanMessage)), "")
    if len(set(memory_ids)) > 1 and not FORGET_SEVERAL.search(last):
        return as_json({"removed": [], "reason": "several facts match and the message doesn't say all of them; "
                                                 "nothing was removed"}), {}
    found = [f for f in memory.facts(t.user) if f["id"] in set(memory_ids)]
    if not found:
        return as_json({"removed": [], "reason": "No saved fact with those ids."}), {}
    ids = [f["id"] for f in found]
    result = changes.propose(t, "forget", {"memory_ids": ids}, f"forget {_quoted([memory.describe(f) for f in found])}")
    return as_json({"waiting_for_yes": result["waiting"], "removed": [] if result["waiting"] else
                    [memory.describe(f) for f in found], **SENT}), {"verbatim": result["text"]}


@access(READ)
@tool
def list_memory(config: RunnableConfig) -> str:
    """What is saved about the person: undated facts and dated ones that haven't ended (upcoming included).
    Facts whose dates have passed are not shown."""
    t = turn(config)
    return as_json([{"id": f["id"], "fact": memory.describe(f)} for f in memory.current(t.user, t.day)])


# --- today's data -------------------------------------------------------------

@access(READ)
@tool
def get_today(include_health: bool, state: Messages, config: RunnableConfig) -> str:
    """Today so far: food eaten (with ids), totals, daily targets and what is left, today's plans and
    workouts. include_health: true to also get readiness, sleep, HRV, steps (fetches Oura if needed)."""
    t = turn(config)
    snap = today.snapshot(t.user, t.now, t.use_fixtures, allow_stale=not include_health)
    data = {
        "food_today": snap["food_today"],
        "food_totals_today": snap["food_totals"]["today"],
        "targets": snap["targets"]["targets"] or snap["targets"]["reason"],
        "left_today": snap["remaining"],
        "plans_today": [{"workout": (p["plan_json"] or {}).get("workout_type"),
                         "time": (p["plan_json"] or {}).get("time_slot"),
                         "done": p["completed"] == 1} for p in snap["plans_today"]],
        "activity_today": snap["activity_today"],
    }
    if include_health and not Health(t.use_fixtures).connected(t.user):
        data["health"] = {"connected": False, "connect_with": "/connect"}
    elif include_health:
        o = snap["oura"]["today"]
        data["health"] = {
            "readiness": o["readiness_score"], "sleep_score": o["sleep_score"], "sleep_hours": o["sleep_hours"],
            "hrv_ms": o["hrv_ms"], "resting_hr": o["resting_hr"], "steps": o["steps"],
            "how_hard_today": snap["band"]["plain"],
            "today_call": _today_call(t, snap, state),
            "bedtime": clock(stated) if (stated := bedtime_.of(t.user)) else None,      # what they told us
            "usual_bedtime": clock(bed) if (bed := score.usual_bedtime_of(t.user, snap["oura"])) else None,
            "lights_out_tonight": _lights_out(t, bed),
            "vs_usual": {k: {"today": v["today"], "usual": v["avg_7d"]}
                         for k, v in snap["baseline"]["comparison"].items()},
        }
    return as_json(data)


UNWELL_CALL = {"effort": "easy", "workout": "rest, or an easy 20-min walk if you feel up to it", "from_program": False,
               "when": "today", "borderline": False, "unwell": True}


def _lights_out(t, usual) -> str | None:
    """Lights out tonight: 30 min before their usual (measured) bedtime, and never later than the bedtime they told
    us (2026-12-03: a stated 11pm with a measured 1:25am is lights out by 11pm, not 12:45am). Compared as minutes
    after 6pm, so 1:25am is later than 11pm."""
    found = score.lights_out(usual) if usual else None
    stated = bedtime_.of(t.user)

    def evening(x) -> int:
        return (x.hour * 60 + x.minute - 18 * 60) % (24 * 60)
    if stated and (found is None or evening(found) > evening(stated)):
        return clock(stated)
    return clock(found) if found else None


def _today_call(t, snap: dict, messages: list) -> dict:
    """What to do today, by code: their program's session, else the band's steer (modules/training/baseline). If they
    said in this conversation that they're sick, in pain or injured, the day is easy whatever the ring says (safety)."""
    if any(isinstance(m, HumanMessage) and reply_rules.mentions_illness(str(m.content)) for m in messages):
        return UNWELL_CALL
    program, easy_only = None, False
    if "goals" in t.user.enabled_modules:
        from modules.goals import service
        program = service.today_request(t.user, t.day)
        easy_only = service.before_week_one(t.user, t.day)
    return today_call(snap["band"]["band"], snap["oura"]["today"]["readiness_score"],
                      snap["goals"]["schedule"]["readiness_floor"], t.day.weekday(), snap["window"], program,
                      DEFAULT_MINUTES, snap.get("evening"), t.day, easy_only=easy_only)


@access(READ)
@tool(response_format="content_and_artifact")
def refresh_health(config: RunnableConfig) -> tuple[str, dict]:
    """Fetch their wearable again right now. Says whether anything new came in, today's readiness and workouts, and
    where they came from (source)."""
    t = turn(config)
    health = Health(t.use_fixtures)
    if not health.connected(t.user):
        return as_json({"connected": False, **SENT}), {"verbatim": NOT_CONNECTED}
    changed = health.refresh(t.user, t.day, t.now)
    workouts = health.oura.workouts(t.user, t.day)
    result = {"anything_new": changed, "readiness": health.readiness(t.user, t.day)["score"],
              "readiness_source": sources.name(t.user, "readiness", t.use_fixtures),
              "workouts_source": sources.name(t.user, "workouts", t.use_fixtures),
              "device_workouts_today": [{"activity": w["activity"], "start": w["start"][11:16],
                                         "end": w["end"][11:16]} for w in workouts]}
    src = sources.for_metric(t.user, "workouts", t.use_fixtures)
    if not workouts and src and src.get("workouts_note"):
        result["device_note"] = src["workouts_note"]
    return as_json(result), {}


@access(READ)
@tool
def get_score(day: str | None, config: RunnableConfig) -> str:
    """Their daily score ("how's my day?", "how did yesterday go?"): 0-100, the breakdown, and how it
    compares to their own recent average. day: the day exactly as they said it, or null for today."""
    t = turn(config)
    d = resolve_past_day(day, t.day)
    if d is None:
        return as_json({"score": None, "could_not_read": day})
    result = score.get_score(t.user, d, t.now, t.use_fixtures)
    return as_json({
        "day": f"{d:%A %b} {d.day}", "final": result["final"], "headline": result["headline"],
        "parts": [{("detail" if k == "note" else k): v for k, v in p.items()} for p in result["parts"]],
        "left_out": [f"{p['name']} ({p['note']})" for p in result["left_out"]],
        "still_helps_today": result["next"],
    })


HealthMetric = Literal["readiness", "sleep_score", "sleep_hours", "hrv", "resting_hr", "steps"]


@access(READ)
@tool(response_format="content_and_artifact")
@with_range_args
def health_range(config: RunnableConfig, metrics: list[HealthMetric] | None = None, days_back: int | None = None,
                 start_text: str | None = None, end_text: str | None = None, group_by: GroupBy = None,
                 compare_days: bool = False) -> tuple[str, dict]:
    """Readiness, sleep, HRV, resting heart rate and steps over a range of days, with averages ("how did I sleep
    this week?"). compare_days: true to get the best and worst day and what was different about each ("which
    night this month was my best sleep, and what was different?"). metrics: which ones, or null for readiness and
    sleep. At most the last 90 days."""
    t = turn(config)
    health = Health(t.use_fixtures)
    if not health.connected(t.user):
        return as_json({"connected": False, **SENT}), {"verbatim": NOT_CONNECTED}
    found = range_for(t, days_back, start_text, end_text)
    if isinstance(found, dict):
        return as_json(found), {}
    start, end, note = found
    first = start - timedelta(days=1)           # the day before the range: what led into its first night
    by_day = health.history(t.user, first, end, t.now)
    features = None
    if compare_days:
        days = [first + timedelta(days=i) for i in range((end - first).days + 1)]
        summaries = {m.name: m.daily_summaries(t.user, days, by_day) for m in enabled_modules(t.user, health=health)}
        features = {d.isoformat(): history.features(d, by_day, summaries.get("training"), summaries.get("nutrition"))
                    for d in days[1:]}
    result = history.summarize(by_day, start, end, list(metrics or []), group_by, features)
    return as_json({"range": range_label(start, end), **({"coverage": note} if note else {}), **result}), {}


@access(READ)
@tool
def day_summary(day_text: str, config: RunnableConfig) -> str:
    """What happened on one day: food totals, workouts and plans, readiness and sleep, and the final score
    if there is one ("summarize Oct 6"). day_text: the day exactly as they said it."""
    t = turn(config)
    d = resolve_past_day(day_text, t.day)
    if d is None:
        return as_json({"day": None, "could_not_read": day_text})
    health = Health(t.use_fixtures)
    m = health.history(t.user, d, d, t.now)[d.isoformat()]
    summaries = {mod.name: mod.daily_summaries(t.user, [d], {d.isoformat(): m})[d.isoformat()]
                 for mod in enabled_modules(t.user, health=health)}
    data = {"day": range_label(d, d), **({"status": "today, still going"} if d == t.day else {}),
            "readiness": m["readiness_score"], "sleep_score": m["sleep_score"], "sleep_hours": m["sleep_hours"],
            "hrv_ms": m["hrv_ms"], "resting_hr": m["resting_hr"], "steps": m["steps"]}
    if "nutrition" in summaries:
        f = summaries["nutrition"]
        data["food"] = ({"entries": f["entries"], "kcal": round(f["calories"]), "protein_g": round(f["protein_g"]),
                         "carbs_g": round(f["carbs_g"]), "fiber_g": round(f["fiber_g"])}
                        if f["entries"] else "nothing logged")
    if "training" in summaries:
        data["training"] = summaries["training"]
    stored = db.get_daily_score(t.user.id, d)
    data["score"] = stored["score"] if stored and stored["final"] else None
    return as_json(data)


# --- the confirm step and the setting behind it (core/changes.py) ---------------

@access(WRITE)
@tool(response_format="content_and_artifact")
def confirm_change(choice: Literal["yes", "no"], state: Messages, config: RunnableConfig) -> tuple[str, dict]:
    """Their answer to the coach's "I'll <change>. OK?" when it is more than a bare yes or no ("yes go ahead",
    "no keep it"). Applies or cancels the waiting change; code sends the result as is."""
    if _asked_in_this_turn(state):
        return as_json({"changed": False, "reason": "the question was asked in this same turn: no answer yet"}), {}
    result = changes.decide(turn(config), choice)
    return as_json({"changed": result["applied"], **SENT}), {"verbatim": result["text"]}


DATA_METRICS = {"sleep": "sleep", "steps": "activity", "hrv": "hrv", "resting_hr": "resting_hr",
                "readiness": "readiness"}
METRIC_WORDS = {"sleep": "sleep", "steps": "steps", "hrv": "HRV", "resting_hr": "resting heart rate",
                "readiness": "readiness"}


@access(WRITE)
@tool(response_format="content_and_artifact")
def set_data_source(metric: Literal["sleep", "steps", "hrv", "resting_hr", "readiness"], device: str,
                    config: RunnableConfig) -> tuple[str, dict]:
    """They want one kind of data from a particular device of theirs ("use my Apple Watch for sleep", "take steps
    from Oura"). metric: which data; device: the device exactly as they named it. Confirmed in one line, sent as is."""
    t = turn(config)
    have = sources.connected(t.user, t.use_fixtures)
    said = set(re.findall(r"[a-z]+", device.lower()))
    key = next((k for k, e in sources.entries().items() if k in have and said & set(e.get("aliases", []))), None)
    if key is None:
        return as_json({"set": False, "reason": "not a device they have connected", "device": device}), {}
    entry = sources.entries()[key]
    internal = DATA_METRICS[metric]
    if internal not in entry.get("provides", []):
        return as_json({"set": False, "reason": f"{entry['name']} doesn't give {METRIC_WORDS[metric]}"}), {}
    users.update_rules(t.user, {"sources": {internal: key}})
    text = f"Got it: {METRIC_WORDS[metric]} from your {entry['name']} from now on."
    return as_json({"set": True, "sent_as_is": True}), {"verbatim": text, "wrote": True}


def _asked_in_this_turn(messages: list) -> bool:
    """A confirm question went out in reply to their latest message: no answer yet."""
    last_human = max((i for i, m in enumerate(messages) if isinstance(m, HumanMessage)), default=-1)
    return any(isinstance(m, ToolMessage) and isinstance(m.artifact, dict)
               and (m.artifact.get("asks") or changes.is_question(m.artifact.get("verbatim") or ""))
               for m in messages[last_human + 1:])


# --- fixing what was saved from one message ("no, it's X") ---------------------------------------

class Fix(BaseModel):
    kind: Literal["food", "workout", "fact"]
    id: int = Field(description="the id of the saved food entry, workout or fact (from its tool result, or the "
                                "saved items listed for their latest message)")
    new_text: str | None = Field(None, description="food only: what they really had, in full, from their "
                                                   "first words and the correction (\"2 eggs and a banana\"), "
                                                   "or null when only numbers change")
    undo: bool = Field(False, description="true when it shouldn't have been saved at all")
    calories: float | None = None
    protein_g: float | None = None
    carbs_g: float | None = None
    fiber_g: float | None = None
    caffeine_mg: float | None = None


@access(WRITE)
@tool(response_format="content_and_artifact")
def correct_log(fixes: list[Fix], state: Messages, config: RunnableConfig,
                add_food: list[str] | None = None) -> tuple[str, dict]:
    """Fix what you saved from one of their recent messages when they say you got it wrong ("no, it's 2 eggs and a
    banana", "that's not what I said, it was 200 g", "I didn't say toast"). Everything is fixed at once: what they
    didn't correct stays as it was, and the totals are worked out again. fixes: one per saved item they correct.
    add_food: food from that message that wasn't saved, in their words, or null. Calories, protein_g, carbs_g,
    fiber_g, caffeine_mg in a fix: only numbers they stated. The text is sent to them as is."""
    t = turn(config)
    found = changesets.correct(t, [_fix_args(f) for f in fixes], list(add_food or []), _last_human_text(state))
    if "text" not in found:
        return as_json(found), {}
    facts = {k: v for k, v in found.items() if k != "text"} | {"sent_as_is": True}
    return as_json(facts), {"verbatim": found["text"]}


FIX_NUMBERS = ("calories", "protein_g", "carbs_g", "fiber_g", "caffeine_mg")


def _fix_args(fix) -> dict:
    """A Fix as changesets.correct reads it: the stated numbers under "numbers"."""
    f = (fix if isinstance(fix, Fix) else Fix(**fix)).model_dump()
    return {**{k: v for k, v in f.items() if k not in FIX_NUMBERS}, "numbers": {k: f[k] for k in FIX_NUMBERS}}


def _last_human_text(messages: list) -> str:
    return next((str(m.content) for m in reversed(messages) if isinstance(m, HumanMessage)), "")


@access(READ)
@tool(response_format="content_and_artifact")
def plan_ahead(scope: Literal["next_days", "this_week"], config: RunnableConfig) -> tuple[str, dict]:
    """Their plan ahead, built from their program and today's state: "what's the plan for the next few days?",
    "what's coming up?" = next_days (today and the 2 days after); "this week" / "my week" = this_week (Monday to
    Sunday). Sent as is."""
    from core import plan_view
    t = turn(config)
    text = plan_view.week(t.user, t.now, t.use_fixtures) if scope == "this_week" else \
        plan_view.view(t.user, t.now, 3, t.use_fixtures)
    return as_json({"shown": scope, **SENT}), {"verbatim": text}


PLAN_KEYS = {"days_per_week", "minutes_per_session", "long_session_day", "places", "rest_days", "longest_session_min",
             "focus"}


@access(WRITE)
@tool(response_format="content_and_artifact")
def update_my_answer(text: str, config: RunnableConfig) -> tuple[str, dict]:
    """They change something they told the coach when they started ("I work 8-4 now", "new ZIP 75034", "only 4 days a
    week now", "bedtime 10:30", "long run on Sundays", "I train at home now"). text: their words exactly. Code reads
    it, saves it and confirms in one line; when it changes how their plan is built (days, minutes, long-run day, where
    they train) the plan's coming days are rebuilt and the next 3 days shown. Sent as is."""
    from core import onboarding, plan_view
    t = turn(config)
    found = onboarding._changes(t.user, text, t.now)
    if not found:
        return as_json({"changed": False, "could_not_read": "which answer or the new value"}), {}
    for key, value in found.items():
        onboarding.save(t.user, key, value, t.now)
    said = onboarding.got_it({k: v for k, v in found.items() if k in onboarding.SAID}).replace("Got it:", "Updated:")
    user = users.get(t.user.id)
    if set(found) & PLAN_KEYS and "goals" in user.enabled_modules:
        from modules.goals import service
        active = service.active(user)
        if active:
            goal = active[0]
            a = db.profile_answers(user.id)
            for key in ("days_per_week", "minutes_per_session", "long_session_day", "equipment",
                        "longest_session_min", "focus"):
                if a.get(key) is not None:
                    db.set_goal_answer(goal["id"], key, a[key], "user")
            result = service.replan(user, db.get_goal(goal["id"]), t.day, t.now, t.use_fixtures,
                                    f"their answers changed: {', '.join(found)}")
            line = service.replan_line(result)
            said += (f" Your plan stays as it was: {result['problem']}." if result["problem"] else
                     (f" {line}" if line else "") + "\n" + plan_view.view(users.get(user.id), t.now, 3,
                                                                         t.use_fixtures))
    return as_json({"changed": True, **SENT}), {"verbatim": said, "wrote": True}


@access(WRITE)
@tool(response_format="content_and_artifact")
def stop_device(device: str, config: RunnableConfig) -> tuple[str, dict]:
    """Stop using one of their devices ("stop using my Whoop", "I don't wear the watch anymore"), without /delete:
    nothing more is read from it; what it already gave stays. device: as they named it. Said in one line."""
    t = turn(config)
    said = set(re.findall(r"[a-z]+", device.lower()))
    key = next((k for k, e in sources.entries().items() if said & set(e.get("aliases", [k]) + [k])), None)
    mine = t.user.goals().get("devices") or []
    if key is None or (key not in mine and key not in sources.connected(t.user, t.use_fixtures)):
        return as_json({"stopped": False, "reason": "not a device of theirs", "device": device}), {}
    left = [d for d in mine if d != key]
    users.update_rules(t.user, {"devices": left})
    rules_sources = {m: k for m, k in (t.user.goals().get("sources") or {}).items() if k != key}
    users.update_rules(t.user, {"sources": rules_sources or None})
    db.revoke_connection(t.user.id, key)
    if key == "apple_watch":
        db.delete_ingest_token(t.user.id)               # the shortcuts stop working at once
    known = [d for d in left if (sources.by_key(d) or {}).get("connection") not in (None, "none")]
    db.set_setting(t.user.id, "wearable", known[0] if known else "none")
    name = sources.entries()[key]["name"]
    return as_json({"stopped": True, **SENT}), {
        "verbatim": f"Done: I won't use your {name} anymore. What it already gave stays (/delete removes everything).",
        "wrote": True}


CORE_TOOLS = [remember, forget, list_memory, get_today, get_score, refresh_health, health_range, day_summary,
              correct_log, set_data_source, plan_ahead, update_my_answer, stop_device]
CONFIRM_TOOL = confirm_change      # offered only while a change waits for their yes (agent.turn_setup)
CORE_HELP = ['"remember I eat eggs", "forget that", "what do you know about me?"',
             '"how\'s my day?": your score so far, against your own recent average',
             '"what\'s left to eat today?", "update my data"',
             'a voice note instead of typing; "no, it was 2 eggs and a banana" fixes what I saved']

