"""Goal tools for the agent: set up a goal (questions two at a time, then the plan before they say yes), today's
session, how it's going, injuries and limits, and a long-term direction. Every text is built by code and sent as
is (artifact {"verbatim": text}); results carry facts only.
"""
import json
import re
from datetime import date, timedelta
from typing import Literal

from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from core import changes, db
from core.bedtime import BEDTIME_ASK
from core.timeparse import resolve_dates
from core.tools import READ, WRITE, Messages, access, as_json, turn
from programs import library
from modules.goals import direction, messages, paces, profile as profiles, service, sessions

Movement = Literal["running_impact", "jumping", "deep_knee_bend", "downhill", "overhead", "spinal_load", "grip",
                   "rotation", "swimming_shoulder"]
Weekday = Literal["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
SENT = {"sent_as_is": True}


def _sent(facts: dict, text: str) -> tuple[str, dict]:
    return as_json({**facts, **SENT}), {"verbatim": text}


def _asked_this_turn(messages_: list, names: set[str]) -> bool:
    """A question from one of these tools went out in reply to their latest message: no answer yet."""
    last_human = max((i for i, m in enumerate(messages_) if isinstance(m, HumanMessage)), default=-1)
    return any(isinstance(m, ToolMessage) and m.name in names for m in messages_[last_human + 1:])


WORDS = {   # an answer only counts when their words say it (never one the model filled in)
    "equipment": {"gym": r"\bgym\b", "home": r"\bhome\b", "none": r"\b(no|none|nothing)\b"},
    "limits": {"none": r"\b(no|none|nothing|fine|healthy)\b", "saved": r"."},
    "level": {"new": r"\b(new|beginner|starting|start)\b", "some": r"\b(some|bit|sometimes|occasional\w*)\b",
              "regular": r"\b(regular\w*|often|every|most days|lots)\b"},
}
CLOCK = re.compile(r"\d{1,2}:\d{2}(?::\d{2})?")


def _their_words(messages_: list) -> str:
    return " ".join(str(m.content) for m in messages_ if isinstance(m, HumanMessage)).lower()


def _number_said(value: float, said: str) -> bool:
    """The number, or the same minutes in hours ("2.5 hours" for 150), is in their messages."""
    if re.search(rf"(?<![\d.:]){value:g}(?![\d.:])", said):
        return True
    hours = value / 60
    return bool(re.search(rf"(?<![\d.]){hours:g}\s*(h|hr|hrs|hours?)\b", said))


def _from_their_words(key: str, value, said: str) -> bool:
    if isinstance(value, (int, float)):
        return _number_said(value, said)
    if key == "long_session_day":
        return value in said or value[:3] in re.findall(r"\b[a-z]{3}", said)
    if key in WORDS:
        return bool(re.search(WORDS[key].get(value, r"$^"), said))
    return True


def _future_day(text: str | None, today: date) -> date | None:
    found = resolve_dates(text, None, today) if text else None
    return found[0] if found and found[0] > today else None


def _next_step(t, goal: dict) -> tuple[str, dict]:
    """The next questions, or (all answered) the plan they'd get."""
    answers = service.answers(goal)
    keys = profiles.open_keys(service.template_of(goal), answers)
    if keys:
        return _sent({"goal_id": goal["id"], "asked": keys[:profiles.ASKED_AT_A_TIME]},
                     messages.ask("A few questions so the plan fits you:", keys))
    text, preview = service.proposal(t.user, db.get_goal(goal["id"]), t.day, t.now, t.use_fixtures)
    status = db.get_goal(goal["id"])["status"]
    return _sent({"goal_id": goal["id"], "status": status, "feasible": preview.get("feasible")}, text)


@access(WRITE)
@tool(response_format="content_and_artifact")
def create_goal(goal_text: str, date_text: str | None, config: RunnableConfig) -> tuple[str, dict]:
    """They want to work toward a goal ("I want to run a 10k in the spring"). goal_text: their goal in
    their own words; date_text: its date exactly as written ("May 3", "March 3 2027"), or null. Replaces a goal
    still being set up."""
    t = turn(config)
    current = db.current_goal(t.user.id)
    if current and current["status"] == "active":
        return as_json({"created": False, "reason": "a goal plan is already active", "goal": current["text"]}), {}
    db.end_goals(t.user.id)
    template = service.template_for(goal_text)
    if template is None:
        db.add_goal(t.user.id, goal_text, None, None, "no_template")
        return _sent({"created": False, "template": None}, messages.no_template(goal_text))
    goal = db.add_goal(t.user.id, goal_text, template.name, _future_day(date_text, t.day), "setting_up")
    if goal["event_date"]:
        db.set_goal_answer(goal["id"], "event_date", goal["event_date"], "user")
    start = t.day
    sig = service.signals_for(t.user, t.use_fixtures, start - timedelta(days=service.PROFILE_DAYS),
                              start - timedelta(days=1), t.now)
    service.refresh_data_answers(goal, template, sig, start)
    return _next_step(t, goal)


@access(WRITE)
@tool(response_format="content_and_artifact")
def answer_goal(messages_: Messages, config: RunnableConfig, date_text: str | None = None,
                days_per_week: int | None = None,
                minutes_per_session: int | None = None, longest_session_min: int | None = None,
                level: Literal["new", "some", "regular"] | None = None, limits: Literal["none", "saved"] | None = None,
                equipment: Literal["none", "home", "gym"] | None = None, long_session_day: Weekday | None = None,
                target_time_text: str | None = None, easy_pace_text: str | None = None) -> tuple[str, dict]:
    """Their answers to the goal questions, only what they said in their messages (never fill in an answer they
    didn't give: code keeps only answers found in their words): date_text as written; target_time_text like "1:55"
    or "none"; easy_pace_text like "6:30"; limits "none" when they have no injuries (an injury: save_limit first,
    then limits "saved")."""
    t = turn(config)
    goal = db.current_goal(t.user.id)
    if not goal or goal["status"] not in ("setting_up", "proposed", "not_feasible") or not goal["template"]:
        return as_json({"saved": False, "reason": "no goal is being set up"}), {}
    unread, not_theirs = [], []
    said = _their_words(messages_)
    given = {"days_per_week": days_per_week, "minutes_per_session": minutes_per_session,
             "longest_session_min": longest_session_min, "level": level, "limits": limits, "equipment": equipment,
             "long_session_day": long_session_day}
    for key, value in given.items():
        if value is None:
            continue
        if _from_their_words(key, value, said):
            db.set_goal_answer(goal["id"], key, value, "user")
        else:
            not_theirs.append(key)
    for key, text in (("date", date_text), ("target time", target_time_text), ("pace", easy_pace_text)):
        if text and not (text.strip().lower() in said or any(c in said for c in CLOCK.findall(text))
                         or text.strip().lower() in ("none", "no")):
            not_theirs.append(key)
    if not_theirs:
        date_text = None if "date" in not_theirs else date_text
        target_time_text = None if "target time" in not_theirs else target_time_text
        easy_pace_text = None if "pace" in not_theirs else easy_pace_text
    if date_text:
        d = _future_day(date_text, t.day)
        if d:
            db.update_goal(goal["id"], event_date=d)
            db.set_goal_answer(goal["id"], "event_date", d.isoformat(), "user")
        else:
            unread.append("date")
    if target_time_text:
        lowered = target_time_text.strip().lower()
        clock = CLOCK.search(lowered)                       # "under 1:55" -> 1:55
        minutes = paces.parse_time(clock.group(0)) if clock else None
        if lowered in ("none", "no", "no target") or minutes:
            db.set_goal_answer(goal["id"], "target_time", minutes or profiles.NO_TARGET, "user")
        else:
            unread.append("target time")
    if easy_pace_text:
        pace = profiles.parse_pace(easy_pace_text)
        if pace:
            data = db.goal_answers(goal["id"]).get("easy_pace")
            if not data or data["source"] != "data":         # their runs beat an answer
                db.set_goal_answer(goal["id"], "easy_pace", pace, "user")
        else:
            unread.append("pace")
    if unread or not_theirs:
        facts = {"saved": True, **({"could_not_read": unread} if unread else {}),
                 **({"not_in_their_words": not_theirs} if not_theirs else {})}
        if unread:
            return as_json(facts), {}
        content, artifact = _next_step(t, db.get_goal(goal["id"]))
        return as_json({**facts, **json.loads(content)}), artifact
    return _next_step(t, db.get_goal(goal["id"]))


@access(WRITE)
@tool(response_format="content_and_artifact")
def confirm_goal(choice: Literal["yes", "no"], messages_: Messages, config: RunnableConfig) -> tuple[str, dict]:
    """Their yes or no to "Set it up?" after the plan was shown."""
    t = turn(config)
    if _asked_this_turn(messages_, {"create_goal", "answer_goal"}):
        return as_json({"set_up": False, "reason": "the question was asked in this same turn: no answer yet"}), {}
    goal = db.current_goal(t.user.id)
    if not goal or goal["status"] != "proposed":
        return as_json({"set_up": False, "reason": "no plan is waiting for a yes"}), {}
    if choice == "no":
        db.update_goal(goal["id"], status="ended")
        return _sent({"set_up": False}, "No problem, nothing was set up. Tell me when you want to try another plan.")
    text = service.activate(t.user, goal, t.day, t.now, t.use_fixtures)
    return _sent({"set_up": db.get_goal(goal["id"])["status"] == "active"}, text)


@access(READ)
@tool(response_format="content_and_artifact")
def goal_today(config: RunnableConfig) -> tuple[str, dict]:
    """Today's session from their goal plan ("what's today's run?", "what's on my plan today?")."""
    t = turn(config)
    found = service.active(t.user)
    if not found:
        return as_json({"plan": None, "status": "no goal plan is set up"}), {}
    goal, template, days = found
    p, _ = service.profile_for(t.user, goal, template, days[0]["date"], t.now, t.use_fixtures)
    today = service.today_of(days, t.day)
    return _sent({"date": t.day.isoformat()}, messages.today_text(template, today, days[-1]["week"], p))


@access(READ)
@tool(response_format="content_and_artifact")
def goal_status(config: RunnableConfig) -> tuple[str, dict]:
    """How their goal plan is going ("am I on track?"): sessions done, the longest session, weeks left."""
    t = turn(config)
    found = service.active(t.user)
    if not found:
        return as_json({"plan": None, "status": "no goal plan is set up"}), {}
    goal, template, days = found
    event = date.fromisoformat(goal["event_date"]) if goal["event_date"] else None
    text = messages.status_text(template, days, t.day, event, db.program_adjustments(goal["id"]),
                                service.finish_for(t.user, goal, template, t.day, t.now, t.use_fixtures))
    if goal.get("options_json"):
        text += "\n" + messages.options_text(goal["options_json"])
    return _sent({"weeks": days[-1]["week"]}, text)


@access(WRITE)
@tool(response_format="content_and_artifact")
def save_limit(body_area: str, kind: Literal["pain", "injury", "condition"], avoid: list[Movement],
               intensity_cap: int | None, start_text: str | None, end_text: str | None,
               config: RunnableConfig) -> tuple[str, dict]:
    """Save an injury or limit to plan around ("my knee hurts, no runs for a while"): body_area in their words
    ("knee"), the movements to avoid, an effort cap 1-5 (2 easy, 3 moderate) or null, and the days as written
    (null end = until they say it's better). Plans and workouts follow it from now on."""
    t = turn(config)
    start = end = None
    if start_text or end_text:
        found = resolve_dates(start_text, end_text, t.day)
        if not found:
            return as_json({"saved": False, "could_not_read": "the days"}), {}
        start, end = found if end_text else (found[0], None)
    cap = intensity_cap if intensity_cap and 1 <= intensity_cap <= 5 else None
    db.add_limit(t.user.id, body_area.strip().lower(), kind, list(dict.fromkeys(avoid)), cap, start, end)
    goal = db.current_goal(t.user.id)
    if goal and goal["status"] == "setting_up":
        db.set_goal_answer(goal["id"], "limits", "saved", "user")
    changes = []
    found = service.active(t.user)
    if found:
        goal, template, days = found
        changes = service.apply_limits(t.user, goal, template, days, t.day, t.now, t.use_fixtures)
    return _sent({"saved": True, "plan_days_changed": len(changes)},
                 messages.limit_saved(body_area.strip().lower(), avoid, cap, end))


@changes.applies("end_limit")
def _apply_end_limit(user, args: dict, now, use_fixtures: bool) -> str:
    db.end_limits(user.id, args["limit_ids"])
    return messages.limit_ended(args["body_area"])


@access(WRITE)
@tool(response_format="content_and_artifact")
def end_limit(body_area: str, config: RunnableConfig) -> tuple[str, dict]:
    """They say an injury or limit is better ("my knee is fine now"): the limit for that body area ends.
    Code asks them to confirm first (or ends it at once if they turned that off)."""
    t = turn(config)
    matching = [x for x in db.active_limits(t.user.id) if body_area.strip().lower() in x["body_area"]]
    if not matching:
        return as_json({"ended": False, "reason": "no saved limit for that"}), {}
    area = matching[0]["body_area"]
    result = changes.propose(t, "end_limit", {"limit_ids": [x["id"] for x in matching], "body_area": area},
                             f"stop planning around your {area} and go back to your normal sessions")
    return _sent({"ended": not result["waiting"], "waiting_for_yes": result["waiting"]}, result["text"])


# --- changing the plan by hand: add / edit / remove a session, edit or end the goal -----------------

def _plan_day(text: str | None, t) -> date | None:
    found = resolve_dates(text, None, t.day) if text else None
    return found[0] if found else None


def _session_words(template, discipline: str, kind: str, amount) -> str:
    return messages.session(template, {"discipline": discipline, "type": kind, "amount": amount})


@changes.applies("program_days")
def _apply_program_days(user, args: dict, now, use_fixtures: bool) -> str:
    """Redo the change on the plan as it is now (it may have moved since the question) and save it if it still
    passes every check."""
    from core.day import day_of
    found = service.active(user)
    if not found:
        return "There's no active plan to change anymore, so nothing changed."
    goal, template, days = found
    day = day_of(user, now)
    key = tuple(args["key"]) if args.get("key") else None
    on = date.fromisoformat(args["day"])
    if args["op"] == "add":
        new_days = sessions.add(days, on, key, args.get("amount"), extra=args.get("extra", False))
    elif args["op"] == "edit":
        new_days = sessions.edit(days, on, key, date.fromisoformat(args["move_to"]) if args.get("move_to") else None,
                                 args.get("amount"))
    else:
        new_days = sessions.remove(days, on, key)
    if isinstance(new_days, str):
        return f"Nothing changed: {new_days}."
    before = [dict(d, date=d["date"].isoformat()) for d in days]
    problem = service.save_changed_days(user, goal, template, new_days, day, now, use_fixtures, args["op"],
                                        args["description"])
    if problem:
        return f"Nothing changed: {problem}."
    db.set_plan_undo(user.id, goal["id"], before, now)              # [Undo] restores the days as they were
    return f"Done: {args['done']}."


def _propose_days(t, op: str, args: dict, description: str, done: str) -> tuple[str, dict]:
    """Check the change against the plan now (refused at once if it breaks a check), then ask or apply."""
    found = service.active(t.user)
    goal, template, days = found
    key = tuple(args["key"]) if args.get("key") else None
    on = date.fromisoformat(args["day"])
    trial = (sessions.add(days, on, key, args.get("amount")) if op == "add" else
             sessions.edit(days, on, key, date.fromisoformat(args["move_to"]) if args.get("move_to") else None,
                           args.get("amount")) if op == "edit" else sessions.remove(days, on, key))
    if isinstance(trial, str):
        return as_json({"changed": False, "reason": trial}), {}
    move_to = date.fromisoformat(args["move_to"]) if args.get("move_to") else None
    if (on < t.day or (on == t.day and op != "add")) or (move_to and move_to <= t.day):
        return as_json({"changed": False, "reason": "today and earlier days can't be changed (today can only "
                                                    "gain a session)"}), {}
    p, _ = service.profile_for(t.user, goal, template, trial[0]["date"], t.now, t.use_fixtures)
    from programs.validate import validate_plan
    errors = validate_plan(trial, p, template, goal["variant"])
    if op == "add" and any(DAYS_A_WEEK in e for e in errors):
        return _offer_extra(t, goal, template, days, p, on, key, args.get("amount"))
    if errors:
        return _sent({"changed": False}, f"I can't make that change: {service._plain_error(errors[0])} "
                                         "Nothing changed.")
    result = changes.propose(t, "program_days", {**args, "op": op, "description": description, "done": done},
                             description)
    if result["waiting"] or not result["text"].startswith("Done:"):
        return _sent({"changed": not result["waiting"], "waiting_for_yes": result["waiting"]}, result["text"])
    from core import plan_view                       # applied: the next 3 days as they are now, and [Undo]
    from core import users
    text = f"{result['text']}\n{plan_view.view(users.get(t.user.id), t.now, 3, t.use_fixtures)}"
    return as_json({"changed": True, **SENT}), {"verbatim": text, "buttons": UNDO_BUTTON}


# --- an extra session past their usual days a week: good news, offered toward their goal ----------------------

DAYS_A_WEEK = "more than their days a week"      # programs/validate.py's error for their own days a week
RECOVERY_MIN = {"readiness": 20, "week": 30}       # the easy cross-training an extra becomes when it must


def _ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _extra_words(template, key: tuple[str, str], amount) -> str:
    """"an easy run (5.0 km)", "20 min of cross-training"."""
    label = template.session_type(*key).label
    size = messages.amount(template, {"discipline": key[0], "type": key[1], "amount": amount})
    if template.disciplines[key[0]].measure == "min" and size:
        return f"{size} of {label}"
    article = "an" if label[0] in "aeiou" else "a"
    return f"{article} {label} ({size})" if size else f"{article} {label}"


def _why_lighter(error: str) -> str:
    """Why the extra became easy cross-training: the check the easy version broke, in plain words."""
    if " load " in error:
        return "This week already steps up as much as is safe"
    if "the day after the" in error:
        return "The day after your long session stays light"
    if "min they have" in error:
        return "That day doesn't have time for more"
    return "To keep the week safe"


def _too_late_today(t, template, p, key: tuple[str, str], amount, words: str) -> str | None:
    """The code text when a session added today wouldn't fit before bed, else None."""
    import today as today_
    from modules.training.baseline import evening_check
    from programs.validate import minutes_of
    snap = today_.snapshot(t.user, t.now, t.use_fixtures, allow_stale=True)
    minutes = minutes_of({"discipline": key[0], "type": key[1], "amount": amount}, template, p)
    if not snap["window"]:
        return f"There's no time left today for {words}, so nothing changed."
    if not minutes:
        return None
    if not snap["evening"].get("limits"):
        return f"{BEDTIME_ASK} Nothing's added yet."
    st = template.session_type(key[0], key[1])
    cls = ("hard" if st and (st.hard or st.intensity >= 4) else
           "light" if st and st.intensity <= 2 else "moderate")
    found = evening_check([{"workout_type": "other", "duration_min": round(minutes)}], snap["window"], snap["evening"],
                          t.day, words, cls=cls)
    if "too_late_for" not in found:
        return None
    tomorrow = f" Tomorrow at {found['tomorrow'].split(' for ')[0]} would work." if found.get("tomorrow") else ""
    return f"{found['why']}, so I didn't add {words} today.{tomorrow}"


def _offer_extra(t, goal, template, days, p, on: date, key: tuple[str, str], amount) -> tuple[str, dict]:
    """A session that takes the week past their usual days a week: offered as good news toward their goal, for that
    week only (their days a week don't change), and kept easy. The safety rules pick what it can be: on a
    low-readiness day (today) or when the easy version breaks a check (the week's load, the day after the long
    session, their time), it becomes easy cross-training; if that breaks a check too, nothing is offered."""
    import today as today_
    from programs.validate import validate_plan
    reason = None
    first = sessions.easy_key(template, key)
    candidates = []
    if on == t.day:
        now = today_.band_now(t.user, t.now, t.use_fixtures)
        if now["band"] == "recover":
            r = now["readiness"]
            reason = (f"Your readiness is {r} today" if r is not None and r < now["floor"]
                      else "Your recovery numbers are down today")
            first = None
    if first:
        candidates.append((first, amount if first == key and amount else
                           sessions.default_amount(template, days, on, first)))
    rec = sessions.recovery_key(template)
    if rec and rec != first:
        candidates.append((rec, RECOVERY_MIN["readiness" if reason else "week"]))
    first_errors, errors = None, []
    for k, amt in candidates:
        trial = sessions.add(days, on, k, amt, extra=True)
        errors = validate_plan(trial, p, template, goal["variant"])
        if not errors:
            break
        first_errors = first_errors or errors
    else:          # even the lightest version breaks a check: that check is the reason
        error = (errors if candidates else ["it would grow too fast"])[0]
        return _sent({"changed": False}, f"I can't fit an extra session there: {service._plain_error(error)} "
                                         "Nothing changed.")
    words = _extra_words(template, k, amt)
    if on == t.day:                       # today: only if it still fits before bed (BUG-10)
        late = _too_late_today(t, template, p, k, amt, words)
        if late:
            return _sent({"changed": False}, late)
    if reason is None and first_errors:
        reason = _why_lighter(first_errors[0])
    week = next(d for d in trial if d["date"] == on)["week"]
    # their plan's weeks (programs/validate.py counts days in these); before the plan starts, its first week is "this"
    this_week = next((d["week"] for d in trial if d["date"] == t.day), trial[0]["week"] if t.day < trial[0]["date"]
                     else None) == week
    week_words = "this week" if this_week else \
        f"the week of {messages.day_label(min(d['date'] for d in trial if d['week'] == week))}"
    event = date.fromisoformat(goal["event_date"]) if goal.get("event_date") else None
    target = f"your {template.title.lower()}" + (f" on {event:%b} {event.day}" if event else "")
    day_words = "today" if on == t.day else messages.day_label(on)
    usual = p.days_per_week
    ask = (f"Love that you've got room for a {_ordinal(sessions.training_days(trial, week))} session {week_words}! "
           f"An extra one gets you closer to {target}: more easy time on your feet builds your base. "
           + (f"{reason}, so I'd make it {words}. " if reason else "")
           + f"Want me to add {words} {'today' if on == t.day else 'on ' + day_words}? "
             "I'll keep it easy so you stay fresh.")
    done = (f"added {words} {'today' if on == t.day else 'on ' + day_words} as an extra session that week; your "
            f"usual {usual} days a week stay the same")
    result = changes.propose(t, "program_days", {"day": on.isoformat(), "key": list(k), "amount": amt, "extra": True,
                                                 "op": "add", "description": f"add {words} as an extra session",
                                                 "done": done},
                             f"add {words} on {day_words} as an extra session", ask=ask)
    facts = {"changed": not result["waiting"], "waiting_for_yes": result["waiting"], "extra_session": True}
    return as_json({**facts, **SENT}), {"verbatim": result["text"], "asks": result["waiting"]}


UNDO_BUTTON = [["Undo", "undo that plan change"]]
UNDO_HOURS = 24


@access(WRITE)
@tool(response_format="content_and_artifact")
def undo_plan_change(config: RunnableConfig) -> tuple[str, dict]:
    """Undo their last change to their plan's schedule ([Undo] under it, "undo that", "put it back"): the coming days
    go back to how they were (days already past stay as they are). Then the next 3 days."""
    from datetime import datetime as dt
    from core import plan_view, users
    t = turn(config)
    snap = db.plan_undo(t.user.id)
    found = service.active(t.user)
    if not snap or not found or snap["goal_id"] != found[0]["id"] or \
            t.now - dt.fromisoformat(snap["created_at"]) > timedelta(hours=UNDO_HOURS):
        return _sent({"undone": False}, "There's no recent change to your plan to undo.")
    goal, _, now_days = found
    before = [dict(d, date=date.fromisoformat(d["date"])) for d in json.loads(snap["days_json"])]
    kept = [d for d in now_days if d["date"] <= t.day] + [d for d in before if d["date"] > t.day]
    db.save_program_days(goal["id"], kept)
    undo_answers = service.answers(goal).get("undo_answers")        # a weekly suggestion's stored change
    if undo_answers and undo_answers.get("at") == snap["created_at"]:
        for key, value in (undo_answers.get("goal") or {}).items():
            db.set_goal_answer(goal["id"], key, value, "user")
        for key, value in (undo_answers.get("profile") or {}).items():
            db.set_profile(t.user.id, key, value, "user", t.now)
    undo_mix = service.answers(goal).get("mix_undo")
    if undo_mix and undo_mix.get("at") == snap["created_at"] and service.answers(goal).get("mix"):
        db.set_goal_answer(goal["id"], "mix", {**service.answers(goal)["mix"], "weights": undo_mix["weights"]}, "user")
    db.clear_plan_undo(t.user.id)
    return _sent({"undone": True}, f"Undone: your plan is back as it was.\n"
                                   f"{plan_view.view(users.get(t.user.id), t.now, 3, t.use_fixtures)}")


def _no_plan() -> tuple[str, dict]:
    return as_json({"changed": False, "reason": "no active goal plan"}), {}


@access(WRITE)
@tool(response_format="content_and_artifact")
def add_session(day_text: str, session: str | None, amount: float | None,
                config: RunnableConfig) -> tuple[str, dict]:
    """Add a session to their goal plan today or on a coming day, including an extra one past their usual days a
    week ("I've got time for another run Thursday"). day_text: the day as they said it ("Thu", "today"). session:
    its type as goal_today / goal_status name it ("easy run", "lower-body strength"), or null when they named none
    ("can I fit in another workout?": code picks an easy one). amount: km or minutes they said, or null. Code
    checks it against the plan's safety rules, keeps an extra session easy, and asks first."""
    t = turn(config)
    found = service.active(t.user)
    if not found:
        return _no_plan()
    _, template, _ = found
    on = _plan_day(day_text, t)
    key = sessions.session_key(template, session) if session else sessions.easy_key(template, sessions.main_key(template))
    if on is None or key is None:
        return as_json({"changed": False, "could_not_read": "the day" if on is None else "the session"}), {}
    words = _session_words(template, *key, amount)
    return _propose_days(t, "add", {"day": on.isoformat(), "key": list(key), "amount": amount},
                         f"add {words} on {messages.day_label(on)}", f"added {words} on {messages.day_label(on)}")


ANY_DAY = re.compile(r"\b(any|another|other|free|some|a different)\b", re.I)


def _free_day_for(t, days: list[dict], template, on: date, x: dict) -> date | None:
    """The nearest coming day of the same plan week (then the next week) with nothing planned, not a day they keep
    off, where the moved session keeps every check."""
    from programs.validate import validate_plan
    goal = db.current_goal(t.user.id)
    week = next(d["week"] for d in days if d["date"] == on)
    off = t.user.goals().get("rest_days") or []
    spots = sorted((d for d in days if d["date"] > t.day and d["week"] in (week, week + 1) and d["date"] != on
                    and not any(y.get("status", "planned") == "planned" for y in d["sessions"])
                    and d["date"].strftime("%A").lower() not in off),
                   key=lambda d: (d["week"] != week, abs((d["date"] - on).days)))
    for d in spots:
        trial = sessions.edit(days, on, (x["discipline"], x["type"]), d["date"], None)
        if isinstance(trial, str):
            continue
        p, _ = service.profile_for(t.user, goal, template, trial[0]["date"], t.now, t.use_fixtures)
        if not validate_plan(trial, p, template, goal["variant"]):
            return d["date"]
    return None


@access(WRITE)
@tool(response_format="content_and_artifact")
def edit_session(day_text: str, session: str | None, move_to_text: str | None, amount: float | None,
                 config: RunnableConfig) -> tuple[str, dict]:
    """Move a planned session of their goal plan to another day and/or change its size. day_text: the day it is on
    now, as they said it. session: its type ("long run") or kind ("run", "strength"), or null for that day's only
    session. move_to_text: the new day; "another day" when they can't do it that day and name no other ("can't run
    Tuesday"): code picks a free day that keeps the plan safe; or null. amount: the new km or minutes, or null.
    Checked against the safety rules and saved at once; the reply shows the next 3 days with [Undo]."""
    t = turn(config)
    found = service.active(t.user)
    if not found:
        return _no_plan()
    _, template, days = found
    on = _plan_day(day_text, t)
    wanted = sessions.session_filter(template, session)
    move_to = _plan_day(move_to_text, t) if move_to_text else None
    if move_to_text and ANY_DAY.search(move_to_text):
        move_to = None                                         # picked below, once the session is known
    if on is None or wanted is None or (move_to_text and move_to is None and not ANY_DAY.search(move_to_text)) \
            or (not move_to_text and amount is None):
        return as_json({"changed": False, "could_not_read": "the day, the session or the change"}), {}
    day = next((d for d in days if d["date"] == on), None)
    picked = next((x for x in (day or {}).get("sessions", []) if sessions.matches(x, wanted)), None)
    if picked is None:
        return as_json({"changed": False, "reason": "no planned session like that on that day"}), {}
    if move_to_text and ANY_DAY.search(move_to_text):          # "can't run Tuesday": code picks the day
        move_to = _free_day_for(t, days, template, on, picked)
        if move_to is None:
            return _sent({"changed": False}, f"I couldn't find another day that week for it that keeps your plan "
                                             f"safe, so nothing changed.")
    words = _session_words(template, picked["discipline"], picked["type"], picked.get("amount"))
    resized = _session_words(template, picked["discipline"], picked["type"], amount) if amount is not None else None
    this = f"{messages.day_label(on)}'s {words}"
    if move_to and resized:
        ask, done = f"move {this} to {messages.day_label(move_to)} as {resized}", \
            f"{resized} on {messages.day_label(move_to)} instead of {this}"
    elif move_to:
        ask, done = f"move {this} to {messages.day_label(move_to)}", f"{this} is now on {messages.day_label(move_to)}"
    else:
        ask, done = f"change {this} to {resized}", f"{this} is now {resized}"
    return _propose_days(t, "edit", {"day": on.isoformat(), "key": [picked["discipline"], picked["type"]],
                                     "move_to": move_to.isoformat() if move_to else None, "amount": amount},
                         ask, done)


@access(WRITE)
@tool(response_format="content_and_artifact")
def remove_session(day_text: str, session: str | None, config: RunnableConfig) -> tuple[str, dict]:
    """Take a planned session off their goal plan (a coming day). session: its type ("long run") or kind ("run",
    "strength"), or null for that day's only session. Checked against the safety rules and saved at once; the reply
    shows the next 3 days with [Undo]."""
    t = turn(config)
    found = service.active(t.user)
    if not found:
        return _no_plan()
    _, template, days = found
    on = _plan_day(day_text, t)
    wanted = sessions.session_filter(template, session)
    if on is None or wanted is None:
        return as_json({"changed": False, "could_not_read": "the day or the session"}), {}
    day = next((d for d in days if d["date"] == on), None)
    picked = next((x for x in (day or {}).get("sessions", []) if sessions.matches(x, wanted)), None)
    if picked is None:
        return as_json({"changed": False, "reason": "no planned session like that on that day"}), {}
    words = _session_words(template, picked["discipline"], picked["type"], picked.get("amount"))
    return _propose_days(t, "remove", {"day": on.isoformat(), "key": [picked["discipline"], picked["type"]]},
                         f"take {messages.day_label(on)}'s {words} off your plan",
                         f"{messages.day_label(on)}'s {words} is off your plan")


@changes.applies("goal_date")
def _apply_goal_date(user, args: dict, now, use_fixtures: bool) -> str:
    from core.day import day_of
    goal = db.current_goal(user.id)
    if not goal or goal["status"] != "active":
        return "There's no active plan to change anymore, so nothing changed."
    days = db.program_days(goal["id"])
    day = day_of(user, now)
    done = [d for d in days if d["date"] <= day]
    resume = max((d["tweek"] for d in done), default=1)
    return service.rebuild(user, goal, {"kind": "later_date", "event": args["event"], "resume_week": resume},
                           day, now, use_fixtures)


@access(WRITE)
@tool(response_format="content_and_artifact")
def edit_goal(date_text: str, config: RunnableConfig) -> tuple[str, dict]:
    """Move their goal's date ("my race moved to March 8"): the rest of the plan is rebuilt for the new date (days
    already past stay). date_text exactly as written. Confirmed first; if the plan can't fit safely, nothing
    changes."""
    t = turn(config)
    goal = db.current_goal(t.user.id)
    if not goal or goal["status"] != "active":
        return as_json({"changed": False, "reason": "no active goal plan"}), {}
    event = _future_day(date_text, t.day)
    if event is None:
        return as_json({"changed": False, "could_not_read": date_text}), {}
    result = changes.propose(t, "goal_date", {"event": event.isoformat()},
                             f"move your goal date to {messages.day_label(event)} and rebuild the rest of the plan")
    return _sent({"changed": not result["waiting"], "waiting_for_yes": result["waiting"]}, result["text"])


@changes.applies("end_goal")
def _apply_end_goal(user, args: dict, now, use_fixtures: bool) -> str:
    goal = db.current_goal(user.id)
    if not goal or goal["id"] != args["goal_id"]:
        return "That plan has already ended."
    return service.end_goal(user, goal, now)


@access(WRITE, confirm=True)
@tool(response_format="content_and_artifact")
def end_goal(config: RunnableConfig) -> tuple[str, dict]:
    """End their goal plan ("stop my half marathon plan", "I'm not doing the race anymore"). Confirmed first."""
    t = turn(config)
    goal = db.current_goal(t.user.id)
    if not goal or goal["status"] in ("ended",):
        return as_json({"changed": False, "reason": "no goal plan to end"}), {}
    result = changes.propose(t, "end_goal", {"goal_id": goal["id"]}, f"end your “{goal['text']}” plan")
    return _sent({"changed": not result["waiting"], "waiting_for_yes": result["waiting"]}, result["text"])



@access(WRITE)
@tool(response_format="content_and_artifact")
def choose_plan_option(option: Literal["later_date", "skip_lighter"], messages_: Messages,
                       config: RunnableConfig) -> tuple[str, dict]:
    """Their pick after a break made the plan not fit ("move the date" = later_date, "keep the date" =
    skip_lighter)."""
    t = turn(config)
    if _asked_this_turn(messages_, {"goal_status"}):
        return as_json({"changed": False, "reason": "the question was asked in this same turn: no answer yet"}), {}
    found = service.active(t.user)
    if not found or not found[0].get("options_json"):
        return as_json({"changed": False, "reason": "no choice is waiting"}), {}
    chosen = next((o for o in found[0]["options_json"] if o["kind"] == option), None)
    if chosen is None:
        return as_json({"changed": False, "reason": "that option isn't one of the choices"}), {}
    return _sent({"changed": True}, service.rebuild(t.user, found[0], chosen, t.day, t.now, t.use_fixtures))


@access(WRITE)
@tool(response_format="content_and_artifact")
def set_direction_goal(text: str, messages_: Messages, config: RunnableConfig) -> tuple[str, dict]:
    """Their long-term direction for training, in their words ("I want to be a runner who also lifts"): code
    turns it into a few rules they can confirm. Not for a question about how it's going (direction_check)."""
    t = turn(config)
    current = db.current_direction(t.user.id)
    last = next((str(m.content) for m in reversed(messages_) if isinstance(m, HumanMessage)), "")
    if current and current["confirmed"] and last.strip().endswith("?"):
        return as_json({"saved": False, "reason": "their message asks a question and their direction rules are "
                                                  "already confirmed; nothing was replaced"}), {}
    rules = direction.propose(text, t.user.id)
    db.add_direction(t.user.id, text, {r["key"]: r["value"] for r in rules})
    return _sent({"proposed": len(rules)}, messages.direction_proposed(rules, direction.catalog()))


@access(WRITE)
@tool(response_format="content_and_artifact")
def confirm_direction_rules(choice: Literal["yes", "change"], messages_: Messages, config: RunnableConfig,
                            strength_sessions_per_week: float | None = None, min_strength_in_taper: float | None = None,
                            max_run_days_per_week: float | None = None,
                            protein_g_per_kg: float | None = None) -> tuple[str, dict]:
    """Their answer to the proposed direction rules: "yes" keeps them; "change" with the new values they gave."""
    t = turn(config)
    if _asked_this_turn(messages_, {"set_direction_goal"}):
        return as_json({"saved": False, "reason": "the question was asked in this same turn: no answer yet"}), {}
    current = db.current_direction(t.user.id)
    if not current or current["confirmed"]:
        return as_json({"saved": False, "reason": "no rules are waiting"}), {}
    rules = dict(current["rules"])
    if choice == "change":
        given = {"strength_sessions_per_week": strength_sessions_per_week, "min_strength_in_taper": min_strength_in_taper,
                 "max_run_days_per_week": max_run_days_per_week, "protein_g_per_kg": protein_g_per_kg}
        rules.update({k: direction.clamp(k, v) for k, v in given.items() if v is not None})
    db.confirm_direction(current["id"], rules)
    return _sent({"saved": True, "rules": rules}, messages.direction_confirmed(rules, direction.catalog()))


@access(READ)
@tool
def direction_check(config: RunnableConfig) -> str:
    """How they're doing against their confirmed direction rules over the last 4 weeks (facts for your answer to
    "am I training like a runner who lifts?"). Lifts, muscle and body composition aren't measured."""
    t = turn(config)
    current = db.current_direction(t.user.id)
    if not current or not current["confirmed"]:
        return as_json({"direction": None, "status": "no confirmed direction rules"})
    start = t.day - timedelta(days=28)
    sig = service.signals_for(t.user, t.use_fixtures, start, t.day, t.now)
    return as_json({"direction": current["text"],
                    "milestones": direction.milestones(current["rules"], sig, t.day, None),
                    "not_measured": "lift weights, muscle, body composition (no lift log or measurements)"})


def _day_sessions(t, day_text: str | None, session: str | None):
    """(goal, template, days, the day, its planned sessions matching `session`) or a reason."""
    found = service.active(t.user)
    if not found:
        return "no goal plan is set up"
    goal, template, days = found
    on = _plan_day(day_text, t) if day_text else t.day
    wanted = sessions.session_filter(template, session) if session else (None, None)
    if on is None or wanted is None:
        return "could not read the day or the session"
    day = next((d for d in days if d["date"] == on), None)
    picked = [x for x in (day or {}).get("sessions", []) if x.get("status", "planned") not in ("removed", "skipped",
                                                                                                  "rescheduled")
              and sessions.matches(x, wanted)]
    return goal, template, days, on, picked


def _content_of(goal, template, days, x, on):
    """A session's stored content (computed the same way if an older plan has none yet)."""
    from modules.goals import content
    if x.get("content"):
        return x["content"]
    p = profiles.build(template, service.answers(goal), {}, days[0]["date"], [])
    lifts = [y for d in days if d["week"] == next(d["week"] for d in days if d["date"] == on)
             for y in d["sessions"] if y["discipline"] == "strength"]
    return content.session_content(template, x, on, p, service.answers(goal).get("equipment"), len(lifts),
                                   next((i for i, y in enumerate(lifts) if y is x), 0),
                                   service.answers(goal).get("strength_goal"), service.answers(goal).get("run_walk"))


@access(READ)
@tool(response_format="content_and_artifact")
def session_details(day_text: str | None, session: str | None, config: RunnableConfig) -> tuple[str, dict]:
    """What's in a planned session of their goal plan ("what's in Monday's strength?", "what's my run today?"): the
    stored content, the same answer every time. day_text: the day as they said it (null = today); session: its type
    or kind ("strength", "long run"), or null for every session that day."""
    from modules.goals import content
    t = turn(config)
    found = _day_sessions(t, day_text, session)
    if isinstance(found, str):
        return as_json({"found": False, "reason": found}), {}
    goal, template, days, on, picked = found
    if not picked:
        return _sent({"found": False}, f"Nothing like that is planned for {messages.day_label(on)}.")
    text = "\n".join(content.text(_content_of(goal, template, days, x, on)) for x in picked)
    return _sent({"found": True}, f"{messages.day_label(on)}:\n{text}")


@access(WRITE)
@tool(response_format="content_and_artifact")
def swap_exercise(day_text: str | None, swap_out: str, swap_in: str, config: RunnableConfig) -> tuple[str, dict]:
    """Swap one exercise in a planned strength session for another ("swap squats for lunges on Monday"). day_text:
    the day as they said it (null = the next strength session); swap_out / swap_in: the exercises as they named them.
    Saved at once; the session is shown as it is now."""
    from modules.goals import content
    t = turn(config)
    found = _day_sessions(t, day_text, "strength")
    if isinstance(found, str):
        return as_json({"swapped": False, "reason": found}), {}
    goal, template, days, on, picked = found
    if not picked and not day_text:                       # no day said: the next strength session from today
        nxt = next((d for d in days if d["date"] >= t.day and any(x["discipline"] == "strength"
                                                                  and x.get("status", "planned") == "planned"
                                                                  for x in d["sessions"])), None)
        if nxt:
            on, picked = nxt["date"], [x for x in nxt["sessions"] if x["discipline"] == "strength"]
    if not picked:
        return _sent({"swapped": False}, f"There's no strength session planned for {messages.day_label(on)}.")
    x = picked[0]
    result = content.swap(_content_of(goal, template, days, x, on), swap_out, swap_in,
                          service.answers(goal).get("equipment"))
    if isinstance(result, str):
        return _sent({"swapped": False}, f"Nothing changed: {result}.")
    x["content"], said = result
    db.save_program_days(goal["id"], days)
    return _sent({"swapped": True}, f"Swapped: {said}.\n{messages.day_label(on)}:\n{content.text(x['content'])}")


@access(WRITE)
@tool(response_format="content_and_artifact")
def set_rest_days(days: list[Weekday], config: RunnableConfig) -> tuple[str, dict]:
    """The weekdays they keep off ("keep Sundays off", "no training on Fridays"), saved and used from now on; an empty
    list = no days off of their own (weekends are training days by default). Their plan's coming days are rebuilt
    around them, through the plan's safety checks."""
    from core import users
    t = turn(config)
    users.update_rules(t.user, {"rest_days": list(dict.fromkeys(days))})
    names = " and ".join(f"{d.title()}s" for d in dict.fromkeys(days)) or "no fixed days"
    found = service.active(t.user)
    if not found:
        return _sent({"saved": True}, f"Saved: {names} off from now on.")
    result = service.replan(users.get(t.user.id), found[0], t.day, t.now, t.use_fixtures, f"days off: {names}")
    if result["problem"]:
        return _sent({"saved": True, "replanned": False},
                     f"Saved: {names} off. Your plan stays as it was for now: {result['problem']}.")
    line = service.replan_line(result)
    return _sent({"saved": True, "replanned": True}, f"Saved: {names} off from now on. Your coming days are rebuilt "
                                                     f"around them." + (f" {line}" if line else ""))


def _latest_words(messages: list) -> str:
    """Their latest message, as they wrote it."""
    return next((str(m.content) for m in reversed(messages or []) if isinstance(m, HumanMessage)), "")


@access(WRITE)
@tool(response_format="content_and_artifact")
def adjust_mix(messages: Messages, config: RunnableConfig) -> tuple[str, dict]:
    """Their own words steering the mix of their plan ("more flexibility", "fewer runs", "I want a surfer's
    physique"): code reads more or less of which block from their message and moves each one step, within its
    limits; the coming days are rebuilt through the safety checks and the next 3 days are shown with [Undo]. Only
    when they ask for it; never offered unprompted."""
    from core import plan_view, users
    from modules.goals import mix as mixes
    t = turn(config)
    found = service.active(t.user)
    if not found:
        return _no_plan()
    goal, _, days = found
    current = service.answers(goal).get("mix")
    if not current:
        return as_json({"changed": False, "reason": "their plan isn't a mix of blocks"}), {}
    moves = mixes.read_steer(_latest_words(messages))
    if not moves:
        return as_json({"changed": False, "could_not_read": "which block to have more or less of"}), {}
    week_days = int(service.answers(goal).get("days_per_week") or 3)
    weights, done = mixes.steer(current["weights"], moves, week_days)
    if not done:
        return _sent({"changed": False}, mixes.not_moved(current["weights"], moves, week_days))
    before = [dict(d, date=d["date"].isoformat()) for d in days]
    db.set_goal_answer(goal["id"], "mix", {**current, "weights": weights}, "user")
    result = service.replan(users.get(t.user.id), db.get_goal(goal["id"]), t.day, t.now, t.use_fixtures,
                            "mix: " + ", ".join(f"{'more' if s > 0 else 'less'} {n}" for n, s in done))
    if result["problem"]:
        db.set_goal_answer(goal["id"], "mix", current, "user")
        return _sent({"changed": False}, f"I can't make that change: {result['problem']}. Nothing changed.")
    db.set_plan_undo(t.user.id, goal["id"], before, t.now)
    db.set_goal_answer(goal["id"], "mix_undo", {"weights": current["weights"], "at": t.now.isoformat(timespec="seconds")}, "code")
    said = " and ".join(f"{'more' if s > 0 else 'less'} {mixes.blocks()[n]['label']}" for n, s in done)
    said += f". Your week: {mixes.describe(weights, week_days)}"
    line = service.replan_line(result)
    said += f". {line[:-1]}" if line else ""
    text = f"Done: {said}.\n{plan_view.view(users.get(t.user.id), t.now, 3, t.use_fixtures)}"
    return as_json({"changed": True, **SENT}), {"verbatim": text, "buttons": UNDO_BUTTON}


@access(READ)
@tool(response_format="content_and_artifact")
def mix_why(config: RunnableConfig) -> tuple[str, dict]:
    """Why their plan has the mix it has ("why so much mobility?", "why no runs?"): the stored reason and its
    source (or that it's a starting mix from their goal), and their week in blocks."""
    from modules.goals import mix as mixes
    t = turn(config)
    found = service.active(t.user) or None
    goal = found[0] if found else db.current_goal(t.user.id)
    m = service.answers(goal).get("mix") if goal else None
    if not m:
        return as_json({"mix": None, "reason": "their plan isn't a mix of blocks"}), {}
    days = int(service.answers(goal).get("days_per_week") or 3)
    return _sent({"mix": m.get("title")}, f"{mixes.why(m)}\nYour week: {mixes.describe(m['weights'], days)}.")


TOOLS = [create_goal, answer_goal, confirm_goal, goal_today, goal_status, save_limit, end_limit, choose_plan_option,
         set_direction_goal, confirm_direction_rules, direction_check, add_session, edit_session, remove_session,
         edit_goal, end_goal, set_rest_days, session_details, swap_exercise, undo_plan_change, adjust_mix, mix_why]


# --- the bedtime offer on a program day: through the program's own sessions (moved, never missed) -----------------

TOMORROW_BUTTONS = [["Add", "yes"], ["Not now", "no"]]
NOT_MOVED = "OK, I won't change tomorrow's plan."


def _slot_session(template, days: list[dict], today: date, slot: dict):
    """(key, from_day, amount) for the session the bedtime rule moved: today's program session of that kind (it
    moves), else a session type the planner reads the same way (a new one); None when the template has none."""
    today_ = next((d for d in days if d["date"] == today), None)
    for x in sessions._planned(today_) if today_ else []:
        if template.session_type(x["discipline"], x["type"]).plan_as == slot["workout_type"]:
            return (x["discipline"], x["type"]), today, x.get("amount")
    for discipline, d in template.disciplines.items():
        for kind, st in d.session_types.items():
            if st.plan_as == slot["workout_type"] and not (st.event or st.hard and not st.long):
                key = (discipline, kind)
                amount = slot["duration_min"] if d.measure == "min" else sessions.default_amount(
                    template, days, date.fromisoformat(slot["day"]), key)
                return key, None, amount
    return None


def _tomorrow_plan(user, slot: dict, today: date, now, use_fixtures: bool):
    """The plan with the session on that day, the first way that passes every safety check: (goal, template, new
    days, key, from_day, amount, what happened to that day's own sessions) or None."""
    from programs.validate import validate_plan
    found = service.active(user)
    if not found:
        return None
    goal, template, days = found
    on = date.fromisoformat(slot["day"])
    picked = _slot_session(template, days, today, slot)
    if picked is None:
        return None
    key, from_day, amount = picked
    candidates = sessions.bring_to(days, on, key, amount, from_day)
    if isinstance(candidates, str):
        return None
    own = [x for d in days if d["date"] == on for x in sessions._planned(d)]
    for trial in candidates:
        p, _ = service.profile_for(user, goal, template, trial[0]["date"], now, use_fixtures)
        if validate_plan(trial, p, template, goal["variant"]):
            continue
        moved_to = next((d["date"] for d in trial if d["date"] > on and
                         any(x.get("moved_from") == on.isoformat() for x in d["sessions"])), None)
        return goal, template, trial, key, from_day, amount, own, moved_to
    return None


def _own_words(template, own: list[dict], moved_to) -> str:
    if not own:
        return ""
    words = " and ".join(_session_words(template, x["discipline"], x["type"], x.get("amount")) for x in own)
    return f" Tomorrow's {words} moves to {messages.day_label(moved_to)}." if moved_to else \
        f" It takes the place of tomorrow's {words}."


def program_tomorrow_offer(t, slot: dict, at: str) -> str | None:
    """"Move your easy run to tomorrow at 6:00am?" [Add] [Not now] for someone on a program; None when it can't be
    done safely (then no offer)."""
    built = _tomorrow_plan(t.user, slot, t.day, t.now, t.use_fixtures)
    if built is None:
        return None
    _, template, _, key, from_day, amount, own, moved_to = built
    words = _session_words(template, *key, amount)
    ask = (f"Move your {words} to tomorrow at {at}?" if from_day else f"Add {words} tomorrow at {at}?") + \
        _own_words(template, own, moved_to)
    result = changes.propose(t, "program_tomorrow", {"slot": slot, "at": at, "buttons": TOMORROW_BUTTONS,
                                                     "declined": NOT_MOVED},
                             f"put {words} on tomorrow's plan at {at}", ask=ask, always=True)
    return result["text"]


@changes.applies("program_tomorrow")
def _apply_program_tomorrow(user, args: dict, now, use_fixtures: bool) -> str:
    """Redo it on the plan as it is now, through the same checks, and save it (kind "moved")."""
    from core.day import day_of
    day = day_of(user, now)
    built = _tomorrow_plan(user, args["slot"], day, now, use_fixtures)
    if built is None:
        return "That no longer fits your plan's safety rules, so nothing changed."
    goal, template, new_days, key, from_day, amount, own, moved_to = built
    words = _session_words(template, *key, amount)
    problem = service.save_changed_days(user, goal, template, new_days, day, now, use_fixtures, "moved",
                                        f"{words} to tomorrow (bedtime)")
    if problem:
        return f"Nothing changed: {problem}."
    slot = args["slot"]
    db.set_scheduled_session(user.id, date.fromisoformat(slot["day"]), slot["workout_type"], slot["duration_min"],
                             slot.get("intensity"), slot["start"], now)          # the time; the session is the plan's
    return f"Done: your {words} is on tomorrow's plan at {args['at']}.{_own_words(template, own, moved_to)}"
