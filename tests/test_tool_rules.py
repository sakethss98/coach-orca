"""M5 Part A6, the tool rules: every tool is labelled read or write, writes that change a plan, a goal or a setting
(or delete anything) go through one confirm step unless the person turned asking off, sessions and goals come in
add / edit / remove sets checked by the plan's safety rules, a source they haven't connected says so, and the
person is always the one in the run config."""
import inspect
import json
import re
from datetime import timedelta
from pathlib import Path

import pytest
from langchain_core.messages import HumanMessage, ToolMessage

from connectors.health import NOT_CONNECTED
from core import agent, changes, db, memory, users
from modules.goals import service, sessions
from core.tools import turn
from evals.setups import history, novice_runs, set_up
from tests.conftest import call, live, needs_fixtures, say
from tests.test_replay import Chat, at, coach  # noqa: F401  (coach is a fixture)

ROOT = Path(__file__).resolve().parents[1]


def config(user, hour=9, minute=0, session_id=None):
    return {"configurable": {"user_id": user.id, "now": at(hour, minute).isoformat(), "session_id": session_id,
                             "use_fixtures": True}}


# --- labels -------------------------------------------------------------------------------------------

def test_every_agent_tool_is_labelled_read_or_write():
    unlabelled = [t.name for t in agent.all_tools() if (t.metadata or {}).get("access") not in ("read", "write")]
    assert unlabelled == []


def test_tools_that_ask_first_are_writes():
    assert all(t.metadata["access"] == "write" for t in agent.all_tools() if t.metadata.get("confirm"))
    asks = {t.name for t in agent.all_tools() if t.metadata.get("confirm")}
    assert asks == {"forget", "remove_food", "remove_workout", "end_goal"}   # deletes and ending a goal (2026-12-03)
    assert not asks & {"log_food", "edit_food", "remember"}       # adds and simple edits stay instant


def test_no_tool_takes_the_person_as_an_argument():
    """user_id comes from the run config (the chat they wrote from), never from the model."""
    for t in agent.all_tools():
        assert not {"user_id", "user", "chat_id"} & set(t.args), t.name


def test_the_tool_table_in_claude_md_matches_the_labels():
    text = (ROOT / "CLAUDE.md").read_text()
    table = text[text.index("### Agent tools"):]
    rows = dict(re.findall(r"^\| `(\w+)` \| (read|write)", table, re.M))
    labels = {t.name: t.metadata["access"] for t in agent.all_tools()}
    assert rows == labels


def test_read_tools_never_write_the_database(user, empty_calendar, patch_oura):
    """Every read tool, run on a day with food and a plan, leaves every table as it was (caches aside)."""
    patch_oura()
    db.add_food(1, "poha", {"est_calories": 300, "est_protein_g": 8}, at(8))
    bookkeeping = {"oura_cache", "oura_history_cache", "runs", "meal_suggestions", "questions_asked"}

    def snapshot():
        with db.connect() as conn:
            names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
            return {n: conn.execute(f"SELECT * FROM {n}").fetchall() for n in names if n not in bookkeeping}

    args = {"get_today": {"include_health": True}, "get_score": {"day": None}, "day_summary": {"day_text": "today"},
            "list_food": {"day": "today"}, "explain_plan": {}, "workouts": {"days_back": 7},
            "health_range": {"days_back": 7}, "food_totals": {"days_back": 7}, "training_load": {},
            "list_memory": {}, "mix_why": {}, "goal_today": {}, "goal_status": {}, "direction_check": {}, "refresh_health": {}}
    before = [dict(r) for r in snapshot()["food_log"]]
    for t in agent.all_tools():
        if t.metadata["access"] != "read" or t.name not in args:
            continue
        state = [HumanMessage("how am I doing?")]
        call_args = {**args[t.name], **({"state": state} if "state" in inspect.signature(t.func).parameters else {})}
        snap = snapshot()
        t.func(config=config(user), **call_args)
        assert snapshot() == snap, t.name
    assert [dict(r) for r in snapshot()["food_log"]] == before


# --- the confirm step -------------------------------------------------------------------------------------

def test_a_delete_always_asks_first(coach, user, chat_model):
    entry = db.add_food(1, "poha", {"est_calories": 300}, at(8))
    reply = Chat(coach, users.default(), chat_model).send("remove the poha", 9, 0, [
        call("list_food", day="today"), call("remove_food", entry_ids=[entry["id"]]), say("")])
    assert reply == "I'll remove poha (8:00am) from your log. OK?" and db.food_by_ids(1, [entry["id"]])


def test_a_bare_no_cancels_and_nothing_changes(coach, user, chat_model):
    entry = db.add_food(1, "poha", {"est_calories": 300}, at(8))
    chat = Chat(coach, user, chat_model)
    chat.send("remove the poha", 9, 0, [call("list_food", day="today"), call("remove_food", entry_ids=[entry["id"]]),
                                        say("")])
    calls = len(chat_model.seen)
    assert chat.send("no", 9, 1) == changes.CANCELLED and len(chat_model.seen) == calls     # code, no model call
    assert db.food_by_ids(1, [entry["id"]])


def test_a_change_expires_after_two_hours_and_a_late_yes_changes_nothing(coach, user, chat_model):
    entry = db.add_food(1, "poha", {"est_calories": 300}, at(8))
    chat = Chat(coach, user, chat_model)
    chat.send("remove the poha", 9, 0, [call("list_food", day="today"), call("remove_food", entry_ids=[entry["id"]]),
                                        say("")])
    assert changes.waiting(user, at(10, 59)) is not None and changes.waiting(user, at(11, 1)) is None
    chat.send("yes", 11, 5, [say("Sorry, what are you saying yes to?")])          # the model answers, nothing runs
    assert db.food_by_ids(1, [entry["id"]])


def test_a_longer_yes_reaches_the_agent_which_confirms_with_the_tool(coach, user, chat_model):
    entry = db.add_food(1, "poha", {"est_calories": 300}, at(8))
    chat = Chat(coach, user, chat_model)
    chat.send("remove the poha", 9, 0, [call("list_food", day="today"), call("remove_food", entry_ids=[entry["id"]]),
                                        say("")])
    reply = chat.send("yes please, go ahead and remove it", 9, 1, [call("confirm_change", choice="yes"), say("")])
    assert reply == "Removed poha (8:00am) from your log." and db.food_by_ids(1, [entry["id"]]) == []


def test_confirm_change_refuses_in_the_same_turn_as_the_question(coach, user, chat_model):
    entry = db.add_food(1, "poha", {"est_calories": 300}, at(8))
    Chat(coach, user, chat_model).send("remove the poha", 9, 0, [
        call("list_food", day="today"), call("remove_food", entry_ids=[entry["id"]]),
        call("confirm_change", choice="yes"), say("")])
    assert db.food_by_ids(1, [entry["id"]])           # the model can't say yes for them


# --- sessions and goals: add / edit / remove, through the safety checks -------------------------------------

@pytest.fixture
def plan(patch_oura, user):
    raw = patch_oura()
    history(raw, at(9).date(), novice_runs())
    goal = set_up(user, at(9).date())
    return goal


def _day_with(goal, kind):
    return next(d for d in db.program_days(goal["id"]) if d["date"] > at(9).date() + timedelta(days=1)
                and any(x["type"] == kind for x in d["sessions"]))


def _free_day_same_week(goal, day):
    """A coming day of the same plan week with nothing on it (moving within a week keeps the week's load)."""
    return next(d for d in db.program_days(goal["id"]) if d["week"] == day["week"] and d["date"] != day["date"]
                and not d["sessions"] and d["date"] > at(9).date() + timedelta(days=1))


def _single_run_day(goal):
    """A coming day with one easy-type run and nothing else on it."""
    return next(d for d in db.program_days(goal["id"]) if d["date"] > at(9).date() + timedelta(days=1)
                and [x["type"] for x in d["sessions"]] in (["short"], ["easy"]))


@needs_fixtures
def test_moving_a_session_is_saved_at_once_and_said(coach, user, chat_model, plan):
    run_day = _single_run_day(plan)
    kind = run_day["sessions"][0]["type"]
    free = _free_day_same_week(plan, run_day)
    chat = Chat(coach, user, chat_model)
    done = chat.send("move my run to the free day", 9, 0, [
        call("edit_session", day_text=f"{run_day['date']:%b} {run_day['date'].day}", session=f"run.{kind}",
             move_to_text=f"{free['date']:%b} {free['date'].day}", amount=None), say("")])
    assert done.startswith("Done: ") and changes.waiting(user, at(9, 1)) is None       # plan changes: no question
    assert not any(x["type"] == kind for x in _day(plan, run_day["date"])["sessions"])
    assert any(x["type"] == kind for x in _day(plan, free["date"])["sessions"])


def _day(goal, d):
    return next(x for x in db.program_days(goal["id"]) if x["date"] == d)


@needs_fixtures
def test_a_change_that_breaks_a_safety_check_is_refused_and_nothing_is_saved(coach, user, chat_model, plan):
    long_day = _day_with(plan, "long")
    before = db.program_days(plan["id"])
    reply = Chat(coach, user, chat_model).send("make my long run 30 km", 9, 0, [
        call("edit_session", day_text=f"{long_day['date']:%b} {long_day['date'].day}", session="long run",
             move_to_text=None, amount=30), say("")])
    assert reply.startswith("I can't make that change: ") and reply.endswith("Nothing changed.")
    assert db.program_days(plan["id"]) == before and changes.waiting(user, at(9, 1)) is None


@needs_fixtures
def test_removing_a_session_is_at_once_and_ending_the_goal_asks_first(coach, user, chat_model, plan):
    kind = "upper" if any(x["type"] == "upper" for d in db.program_days(plan["id"]) for x in d["sessions"]
                          if d["date"] > at(9).date() + timedelta(days=1)) else "lower"
    strength = _day_with(plan, kind)
    label = "upper-body strength" if kind == "upper" else "lower-body strength"
    chat = Chat(coach, user, chat_model)
    done = chat.send("drop that strength session", 9, 0, [
        call("remove_session", day_text=f"{strength['date']:%b} {strength['date'].day}", session=label), say("")])
    assert done.startswith("Done: ") and label in done                                    # a plan change: at once
    assert not any(x["type"] == kind and x.get("status", "planned") == "planned"
                   for x in _day(plan, strength["date"])["sessions"])
    ended = chat.send("stop my half marathon plan", 9, 2, [call("end_goal"), say("")])
    assert ended == "I'll end your “half marathon” plan. OK?" and db.get_goal(plan["id"])["status"] == "active"
    assert chat.send("yes", 9, 3).startswith("Done: your “half marathon” plan is ended.")
    assert db.get_goal(plan["id"])["status"] == "ended"


# --- an extra session past their usual days a week: offered as good news ---------------------------------------

EXTRA = ("Love that you've got room for a 6th session this week! An extra one gets you closer to your half marathon on "
         "Feb 15: more easy time on your feet builds your base.")
KEEP_EASY = "I'll keep it easy so you stay fresh."


def _sessions_on(goal, d):
    return [x for x in _day(goal, d)["sessions"] if x.get("status", "planned") == "planned"]


def _friday_of_week_1(goal):
    """The plan's first Friday: week 1 already has their 5 training days, and Friday is free (not the novice rest
    day before Sunday's long run)."""
    return next(d["date"] for d in db.program_days(goal["id"]) if d["week"] == 1 and d["date"].weekday() == 4
                and d["date"] > at(9).date() and not d["sessions"])


@needs_fixtures
def test_an_extra_session_is_offered_toward_their_goal_and_added_for_that_week_only(coach, user, chat_model, plan):
    friday = _friday_of_week_1(plan)
    before = {d["date"]: d["sessions"] for d in db.program_days(plan["id"]) if d["week"] > 1}
    chat = Chat(coach, user, chat_model)
    asked = chat.send("I've got time for an extra easy run on Friday", 9, 0, [
        call("add_session", day_text="Friday", session="easy run", amount=None), say("")])
    assert asked.startswith(EXTRA) and asked.endswith(KEEP_EASY) and "Want me to add " in asked
    assert _sessions_on(plan, friday) == []                                     # nothing until their yes
    done = chat.send("yes", 9, 1)
    assert done.startswith("Done: added ") and "your usual 5 days a week stay the same" in done
    added = _sessions_on(plan, friday)
    assert len(added) == 1 and added[0]["extra"] is True
    assert sessions.training_days(db.program_days(plan["id"]), 1) == 6
    assert service.answers(db.get_goal(plan["id"]))["days_per_week"] == 5                    # their usual days don't change
    assert {d["date"]: d["sessions"] for d in db.program_days(plan["id"]) if d["week"] > 1} == before


@needs_fixtures
def test_no_to_an_extra_session_changes_nothing(coach, user, chat_model, plan):
    friday = _friday_of_week_1(plan)
    chat = Chat(coach, user, chat_model)
    asked = chat.send("can I squeeze in another session on Friday?", 9, 0, [
        call("add_session", day_text="Friday", session=None, amount=None), say("")])       # no type named
    assert asked.startswith(EXTRA)
    assert chat.send("no", 9, 1) == changes.CANCELLED and _sessions_on(plan, friday) == []


@needs_fixtures
def test_an_extra_session_on_a_low_readiness_day_is_easy_cross_training(coach, user, chat_model, patch_oura):
    raw = patch_oura()
    history(raw, at(9).date(), novice_runs())
    next(r for r in raw["daily_readiness"]["data"] if r["day"] == at(9).date().isoformat())["score"] = 55
    goal = set_up(user, at(9).date() - timedelta(days=1))                   # today is the plan's first day, a rest day
    chat = Chat(coach, user, chat_model)
    asked = chat.send("I have time for one more session today, add an easy run?", 9, 0, [
        call("add_session", day_text="today", session="easy run", amount=None), say("")])
    assert asked.startswith(EXTRA)
    assert "Your readiness is 55 today, so I'd make it 20 min of cross-training." in asked
    assert "Want me to add 20 min of cross-training today?" in asked
    chat.send("yes", 9, 1)
    assert [(x["type"], x["amount"], x["extra"]) for x in _sessions_on(goal, at(9).date())] == [("cross", 20, True)]


@needs_fixtures
def test_an_extra_session_today_too_close_to_bedtime_is_not_offered(coach, user, chat_model, patch_oura):
    """Fix pass 1, BUG-10: with a 10:30pm bedtime even a walk ends by 9:30pm, so nothing is offered at 9:45pm."""
    from core import users as users_
    raw = patch_oura()
    history(raw, at(9).date(), novice_runs())
    goal = set_up(user, at(9).date() - timedelta(days=1))
    users_.update_rules(user, {"schedule": {"bedtime": "22:30"}})
    reply = Chat(coach, users_.get(user.id), chat_model).send(
        "I have time for one more session today, add an easy run?", 21, 45, [
            call("add_session", day_text="today", session="easy run", amount=None), say("")])
    assert reply.startswith("There's no time left today for") and reply.endswith("so nothing changed.")
    assert _sessions_on(goal, at(9).date()) == []


@needs_fixtures
def test_an_extra_session_that_breaks_a_safety_rule_is_not_offered(coach, user, chat_model, plan):
    long_day = next(d["date"] for d in db.program_days(plan["id"]) if d["week"] == 1 and d.get("anchor"))
    saturday = long_day - timedelta(days=1)         # novice: rest the day before the long run
    reply = Chat(coach, user, chat_model).send("add a run on Saturday", 9, 0, [
        call("add_session", day_text=f"{saturday:%b} {saturday.day}", session="easy run", amount=None), say("")])
    assert reply == ("I can't fit an extra session there: the day before your long session stays a rest day. "
                     "Nothing changed.")
    assert _sessions_on(plan, saturday) == [] and changes.waiting(user, at(9, 1)) is None


def test_an_extra_session_counts_for_every_safety_check_but_their_days_a_week():
    from programs import library
    from programs.validate import _per_week
    t = library.load("half_marathon")
    week = {"n": 1, "days": {i: [{"discipline": "run", "type": "easy"}] for i in range(5)}}
    week["days"][5] = [{"discipline": "cross", "type": "cross", "extra": True}]
    assert _per_week(t, [week], 5, "their days a week", "plan") == []           # 6 days, one of them extra
    week["days"][6] = [{"discipline": "cross", "type": "cross", "extra": True}]
    assert any("rest day" in e for e in _per_week(t, [week], 5, "their days a week", "plan"))   # still 1 rest day
    week["days"][5] = [{"discipline": "cross", "type": "cross"}]
    del week["days"][6]
    assert any("their days a week" in e for e in _per_week(t, [week], 5, "their days a week", "plan"))


# --- a source they haven't connected ------------------------------------------------------------------------

def test_a_person_with_no_wearable_gets_the_connect_line_not_an_empty_result(coach, temp_db, chat_model):
    sam = users.get(db.add_user("222", "Sam"))
    db.set_setting(sam.id, "wearable", "none")
    sam = users.get(sam.id)
    reply = Chat(coach, sam, chat_model).send("how did I sleep this week?", 9, 0, [
        call("health_range", metrics=["sleep_hours"], days_back=7), say("")])
    assert reply == NOT_CONNECTED and "/connect" in reply
    result = json.loads(next(m.content for m in reversed(chat_model.seen[-1]) if isinstance(m, ToolMessage)))
    assert result["connected"] is False


READ_ARGS = {"session_details": {"day_text": None, "session": None}, "plan_ahead": {"scope": "next_days"}, "get_today": {"include_health": True}, "get_score": {"day": None}, "day_summary": {"day_text": "today"},
             "list_food": {"day": "today"}, "explain_plan": {}, "workouts": {"days_back": 7},
             "health_range": {"days_back": 7}, "food_totals": {"days_back": 7}, "training_load": {},
             "list_memory": {}, "mix_why": {}, "goal_today": {}, "goal_status": {}, "direction_check": {}, "refresh_health": {},
             "suggest_meal": {"meal": "dinner", "ingredients": None, "constraints": None},
             "fueling_plan": {"day_text": "Saturday", "minutes": 75}, "food_source": {"entry_id": 1, "food": None}}


def test_every_read_tool_shows_a_second_person_only_their_own_data(user, empty_calendar, patch_oura, fake_llm):
    """User 1 has food, facts, a manual workout and a goal; Sam asks every read tool. Nothing of user 1's shows."""
    from connectors.manual import ManualSource
    patch_oura()
    db.add_food(1, "zzpoha one", {"est_calories": 300, "est_protein_g": 8, "entry_type": "meal"}, at(8))
    memory.remember(user, "zzmarker fact", "preference")
    ManualSource().add_workout(user, "walk", at(7), at(7, 40), 40, "zzfelt great")
    db.add_goal(1, "zzgoal text", "half_marathon", None, "setting_up")
    sam = users.get(db.add_user("222", "Sam"))
    db.add_food(sam.id, "idli", {"est_calories": 200, "est_protein_g": 6, "entry_type": "meal"}, at(8))
    covered = set()
    for t in agent.all_tools():
        if t.metadata["access"] != "read" or t.name not in READ_ARGS:
            continue
        params = inspect.signature(t.func).parameters
        state = [HumanMessage("how am I doing?")]
        kwargs = {**READ_ARGS[t.name], **{k: state for k in ("state", "messages_") if k in params}}
        out = t.func(config=config(sam), **kwargs)
        text = json.dumps(out, default=str)
        assert "zz" not in text, (t.name, text[:300])
        covered.add(t.name)
    reads = {t.name for t in agent.all_tools() if t.metadata["access"] == "read"} - {"search_gssi", "food_facts",
                                                                                     "meal_recipe"}
    assert reads <= covered, reads - covered       # every read tool that touches their data was asked


def test_turn_reads_the_person_from_the_run_config_only(temp_db):
    sam = users.get(db.add_user("222", "Sam"))
    assert turn(config(sam)).user.id == sam.id
    memory.remember(sam, "Allergic to peanuts", "diet")
    assert [f["text"] for f in memory.facts(users.default())] == ["Vegetarian, eats eggs", "Prefers Indian food"]


# --- live (RUN_LIVE_LLM=1): the same scenarios against the real model ------------------------------------

@live
def test_live_m5a_1_a_delete_waits_for_yes(coach, user):
    db.add_food(1, "poha", {"est_calories": 300}, at(8))
    chat = Chat(coach, user)
    asked = chat.send("remove the poha", 9, 0)
    still_there = bool(db.food_between(1, at(0), at(23)))
    done = chat.send("yes", 9, 1)
    chat.print("M5A-1: a delete waits for their yes")
    assert asked == "I'll remove poha (8:00am) from your log. OK?" and still_there
    assert done == "Removed poha (8:00am) from your log." and not db.food_between(1, at(0), at(23))


@live
@needs_fixtures
def test_live_m5a_3_change_the_plan_by_hand(coach, user, plan):
    run_day = _single_run_day(plan)
    kind = run_day["sessions"][0]["type"]
    free = _free_day_same_week(plan, run_day)
    long_day = _day_with(plan, "long")
    chat = Chat(coach, user)
    when = lambda d: f"{d['date']:%A %b} {d['date'].day}"           # a weekday alone means the next one
    moved = chat.send(f"move my run on {when(run_day)} to {when(free)}", 9, 0)
    big = chat.send(f"make my long run on {when(long_day)} 30 km", 9, 2)
    chat.print("M5A-3: change the plan by hand")
    assert moved.startswith("Done: ") and "Your next 3 days:" in moved                 # at once, with the 3 days
    assert any(x["type"] == kind for x in _day(plan, free["date"])["sessions"])
    long_before = next(x["amount"] for x in long_day["sessions"] if x["type"] == "long")
    assert "Nothing changed" in big
    assert next(x["amount"] for x in _day(plan, long_day["date"])["sessions"] if x["type"] == "long") == long_before


@live
def test_live_m5a_4_no_wearable(coach, temp_db):
    sam = users.get(db.add_user("222", "Sam"))
    db.set_setting(sam.id, "wearable", "none")
    chat = Chat(coach, users.get(sam.id))
    reply = chat.send("how did I sleep this week?", 9, 0)
    chat.print("M5A-4: no wearable")
    assert "/connect" in reply


@live
@needs_fixtures
def test_live_m5a_5_an_extra_session_is_good_news(coach, user, plan):
    friday = _friday_of_week_1(plan)
    chat = Chat(coach, user)
    asked = chat.send("I've got time for an extra easy run on Friday", 9, 0)
    added = chat.send("yes", 9, 1)
    chat.print("M5A-5: an extra session past their days a week")
    assert asked.startswith(EXTRA) and KEEP_EASY in asked
    assert added.startswith("Done: added ") and "your usual 5 days a week stay the same" in added
    assert [x["extra"] for x in _sessions_on(plan, friday)] == [True]


@live
@needs_fixtures
def test_live_m5a_6_an_extra_session_on_a_rest_day(coach, user, patch_oura):
    raw = patch_oura()
    history(raw, at(9).date(), novice_runs())
    next(r for r in raw["daily_readiness"]["data"] if r["day"] == at(9).date().isoformat())["score"] = 55
    set_up(user, at(9).date() - timedelta(days=1))
    chat = Chat(coach, user)
    asked = chat.send("I have time for one more session today, can you add an easy run?", 9, 0)
    chat.print("M5A-6: an extra session on a low-readiness day")
    assert asked.startswith(EXTRA) and "Your readiness is 55 today, so I'd make it 20 min of cross-training." in asked


# --- 3.2: the bedtime offer on a program day goes through the program's own sessions (moved, never missed) -------

@needs_fixtures
def test_on_a_program_add_moves_the_session_to_tomorrow_and_nothing_is_missed(coach, user, plan):
    from datetime import datetime, time
    from types import SimpleNamespace
    from core.day import day_of
    from modules.goals.tools import program_tomorrow_offer
    from programs.validate import validate_plan
    days = db.program_days(plan["id"])
    by_date = {d["date"]: d for d in days}
    run_day = next(d for d in days if d["date"] > at(9).date() + timedelta(days=1)
                   and [x["type"] for x in d["sessions"]] in (["short"], ["easy"])
                   and by_date.get(d["date"] + timedelta(days=1), {}).get("sessions"))
    kind, tomorrow = run_day["sessions"][0]["type"], run_day["date"] + timedelta(days=1)
    own = [(x["discipline"], x["type"]) for x in by_date[tomorrow]["sessions"]]
    person = users.get(user.id)
    now = datetime.combine(run_day["date"], time(20, 15), person.tz)
    t = SimpleNamespace(user=person, day=day_of(person, now), now=now, use_fixtures=True, session_id="s", voice=False)
    slot = {"day": tomorrow.isoformat(), "start": "06:00", "workout_type": "easy_run", "duration_min": 40,
            "intensity": 3}
    ask = program_tomorrow_offer(t, slot, "6:00am")
    assert ask.startswith("Move your ") and " to tomorrow at 6:00am?" in ask
    assert agent.question_buttons(t, ask) == [{"label": "Add", "data": "yes"}, {"label": "Not now", "data": "no"}]
    assert db.program_days(plan["id"]) == days                                 # nothing until their yes
    done = changes.decide(t, "yes")["text"]
    assert done.startswith("Done: your ") and "is on tomorrow's plan at 6:00am." in done
    after = {d["date"]: d for d in db.program_days(plan["id"])}
    assert not [x for x in after[run_day["date"]]["sessions"] if x["type"] == kind]   # moved off today, not missed
    [moved] = [x for x in after[tomorrow]["sessions"] if x.get("moved_from") == run_day["date"].isoformat()]
    assert moved["type"] == kind and moved.get("status", "planned") == "planned"
    for key in own:      # tomorrow's own session: moved to a free day that week, or replaced (never missed)
        later = [x for d in after.values() if d["date"] > tomorrow for x in d["sessions"]
                 if (x["discipline"], x["type"]) == key and x.get("moved_from") == tomorrow.isoformat()]
        replaced = [x for x in after[tomorrow]["sessions"] if (x["discipline"], x["type"]) == key
                    and x.get("status") == "rescheduled"]
        assert later or replaced
    assert all(x.get("status") != "missed" for d in after.values() for x in d["sessions"])
    goal, template, saved = service.active(person)
    p, _ = service.profile_for(person, goal, template, saved[0]["date"], now, True)
    assert validate_plan(saved, p, template, goal["variant"]) == []              # load and safety rules hold
    assert db.scheduled_session(person.id, tomorrow)["start"] == "06:00"         # tomorrow's day plan keeps the time


@needs_fixtures
def test_on_a_program_not_now_changes_nothing(coach, user, plan):
    from datetime import datetime, time
    from types import SimpleNamespace
    from core.day import day_of
    from modules.goals.tools import NOT_MOVED, program_tomorrow_offer
    days = db.program_days(plan["id"])
    run_day = next(d for d in days if d["date"] > at(9).date() + timedelta(days=1)
                   and [x["type"] for x in d["sessions"]] in (["short"], ["easy"]))
    person = users.get(user.id)
    now = datetime.combine(run_day["date"], time(20, 15), person.tz)
    t = SimpleNamespace(user=person, day=day_of(person, now), now=now, use_fixtures=True, session_id="s", voice=False)
    slot = {"day": (run_day["date"] + timedelta(days=1)).isoformat(), "start": "06:00", "workout_type": "easy_run",
            "duration_min": 40, "intensity": 3}
    assert program_tomorrow_offer(t, slot, "6:00am")
    assert changes.decide(t, "no")["text"] == NOT_MOVED and db.program_days(plan["id"]) == days


@needs_fixtures
def test_keep_sundays_off_is_saved_and_the_coming_days_rebuilt(coach, user, chat_model, plan):
    chat = Chat(coach, user, chat_model)
    done = chat.send("keep Sundays off from now on", 9, 0, [call("set_rest_days", days=["sunday"]), say("")])
    assert done == "Saved: Sundays off from now on. Your coming days are rebuilt around them."
    assert users.get(user.id).goals()["rest_days"] == ["sunday"]
    after = db.program_days(plan["id"])
    assert not [d for d in after if d["date"] > at(9).date() and d["date"].weekday() == 6 and d["sessions"]
                and not d["anchor"]]
    from core import day_plan
    sunday = next(d["date"] for d in after if d["date"] > at(9).date() and d["date"].weekday() == 6)
    assert day_plan._session(users.get(user.id), sunday, "push")["type"] == "rest"   # the day plan rests too


# --- item 5: a fully built plan: content stored, asked about, swapped ------------------------------------------

@needs_fixtures
def test_every_session_is_stored_with_its_content_when_the_plan_is_made(user, plan):
    for d in db.program_days(plan["id"]):
        for x in d["sessions"]:
            c = x["content"]
            if x["discipline"] == "strength":
                assert c["split"] in ("lower", "upper", "full_body", "legs", "push", "pull") and \
                    5 <= len(c["exercises"]) <= 6
            elif x["discipline"] == "run":
                assert c["kind"] == "run" and c["effort"]


@needs_fixtures
def test_a_strength_question_gets_the_same_stored_answer_and_a_swap_edits_it(coach, user, chat_model, plan):
    lift = next(d for d in db.program_days(plan["id"]) if d["date"] > at(9).date()
                and any(x["discipline"] == "strength" and "squat" in x["content"]["exercises"][0]["name"].lower()
                        for x in d["sessions"]))
    day = f"{lift['date']:%b} {lift['date'].day}"
    chat = Chat(coach, user, chat_model)
    first = chat.send("what's in Monday's strength?", 9, 0, [call("session_details", day_text=day,
                                                                      session="strength"), say("")])
    again = chat.send("what's in Monday's strength?", 9, 1, [call("session_details", day_text=day,
                                                                      session="strength"), say("")])
    assert first == again and "```" in first and "strength, about " in first
    stored = next(x for x in lift["sessions"] if x["discipline"] == "strength")["content"]
    old = stored["exercises"][0]["name"]
    swapped = chat.send("swap squats for lunges", 9, 2, [call("swap_exercise", day_text=day, swap_out="squats",
                                                              swap_in="lunges"), say("")])
    assert swapped.startswith(f"Swapped: {old} → ") and "lunges" in swapped.lower()
    after = next(x for d in db.program_days(plan["id"]) if d["date"] == lift["date"] for x in d["sessions"]
                 if x["discipline"] == "strength")["content"]
    assert after["exercises"][0]["name"] != old and after["exercises"][1:] == stored["exercises"][1:]
    shown = chat.send("what's in Monday's strength?", 9, 3, [call("session_details", day_text=day,
                                                                      session="strength"), say("")])
    assert after["exercises"][0]["name"] in shown                                        # the swap is what's stored


# --- item 6: the next 3 days, this week, a move with [Undo] ----------------------------------------------------

def _block(text):
    lines = text.splitlines()
    return lines[lines.index("```") + 1:len(lines) - 1 - lines[::-1].index("```")]


@needs_fixtures
def test_the_next_3_days_today_firm_then_planned_within_30_characters(coach, user, chat_model, plan):
    shown = Chat(coach, user, chat_model).send("what's the plan for the next few days?", 9, 0, [
        call("plan_ahead", scope="next_days"), say("")])
    block = _block(shown)
    heads = [x for x in block if " · " in x]
    assert [h.split(" · ")[1] for h in heads] == ["today", "planned", "planned"] and all(len(x) <= 30 for x in block)
    assert shown.startswith("Your next 3 days:") and shown.endswith("can shift with how you're doing.")
    week = Chat(coach, user, chat_model).send("what does this week look like?", 9, 1, [
        call("plan_ahead", scope="this_week"), say("")])
    assert [h.split(" · ")[0][:3] for h in _block(week) if " · " in h] == ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat",
                                                                           "Sun"]


@needs_fixtures
def test_cant_run_that_day_moves_it_at_once_shows_3_days_and_undo_puts_it_back(coach, user, chat_model, plan):
    run_day = _single_run_day(plan)
    kind = run_day["sessions"][0]["type"]
    before = db.program_days(plan["id"])
    chat = Chat(coach, user, chat_model)
    moved = chat.send("can't run Tuesday", 9, 0, [
        call("edit_session", day_text=f"{run_day['date']:%b} {run_day['date'].day}", session=f"run.{kind}",
             move_to_text="another day", amount=None), say("")])
    assert moved.startswith("Done: ") and "Your next 3 days:" in moved and chat.buttons == ["Undo"]
    assert not any(x["type"] == kind for x in _day(plan, run_day["date"])["sessions"])   # moved at once
    undone = chat.send("undo that plan change", 9, 1, [call("undo_plan_change"), say("")])
    assert undone.startswith("Undone: your plan is back as it was.")
    after = {d["date"]: d["sessions"] for d in db.program_days(plan["id"])}
    assert all(after[d["date"]] == d["sessions"] for d in before if d["date"] > at(9).date())
    again = chat.send("undo that plan change", 9, 2, [call("undo_plan_change"), say("")])
    assert again == "There's no recent change to your plan to undo."
