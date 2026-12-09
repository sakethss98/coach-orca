"""Onboarding v3, part A (2026-12-05): the bugs from the live test, each reproduced from user 1's answers and data
(copied here, never read from their database): the change line under every reply, the plan that failed on a wearable
with no runs and one past lift, "You've averaged 0 mi", the old goal questions beside onboarding, "No fire injuries"
saved as an injury, "7" run days not caught, the counter that jumped, and the morning question at 1:15pm."""
import re
from datetime import datetime, timedelta

import pytest

from core import db, onboarding, users
from tests.conftest import needs_fixtures
from tests.test_onboarding import labels, newcomer
from tests.test_replay import at, coach  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def code_words(monkeypatch):
    from core import places
    monkeypatch.setattr(places, "timezone_for", lambda z: "America/Chicago")
    monkeypatch.setattr(onboarding, "_worded", lambda text, facts: text)


# --- 1. the change line goes under the plan message only ---------------------------------------------------------

def test_no_change_line_under_a_reply_while_the_plan_waits(user):
    db.set_onboarding(user.id, onboarding.REVIEW, at(9))
    assert onboarding.question_now(user, after_reply=True) is None
    assert onboarding.question_now(user) is not None          # /start still shows where they are


# --- 4. no suggestion without runs -----------------------------------------------------------------------------------

@pytest.mark.parametrize("found, shown", [([], None), ([{"distance_km": 0.6, "minutes": 6, "day": None}], None),
                                          ([{"distance_km": 0.6, "minutes": 6, "day": None}] * 2, None),
                                          ([{"distance_km": 5.0, "minutes": 40, "day": None}] * 4, 3.1)])
def test_the_miles_suggestion_needs_two_runs_and_a_mile(user, monkeypatch, found, shown):
    from modules.goals import service, signals
    monkeypatch.setattr(service, "signals_for", lambda *a, **k: {})
    monkeypatch.setattr(signals, "runs", lambda *a, **k: found)
    assert onboarding._recent_miles(user) == shown


def test_with_no_runs_the_miles_question_is_plain_with_not_running_yet(user, monkeypatch):
    monkeypatch.setattr(onboarding, "_recent_miles", lambda u: None)
    db.set_profile(user.id, "persona", "both", "user")
    reply = onboarding.ask(onboarding.step_of("weekly_miles"), "", user)
    assert reply.text.endswith("About how many miles a week?") and "averaged" not in reply.text
    assert "Not running yet" in labels(reply)
    assert onboarding.parse(onboarding.step_of("weekly_miles"), "Not running yet", at(9).date()) == 0


# --- 6. injuries ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("typed, limits, diet", [
    ("No fire injuries", "none", "none"),                    # their typo, live
    ("no knee injuries", "none", "none"), ("none", "none", "none"), ("Nothing", "none", "none"),
    ("no injuries, no food restrictions", "none", "none"), ("nope", "none", "none"),
    ("bad knee", "bad knee", "none"), ("vegetarian, sore back", "sore back", "vegetarian"),
    ("no injuries but vegetarian", "none", "vegetarian"), ("no dairy", "none", "no dairy")])
def test_injuries_and_food_read_none_as_none(typed, limits, diet):
    assert onboarding._notes(typed) == {"limits": limits, "diet": diet}


def test_unclear_notes_ask_did_you_mean_no_injuries(coach):
    person, _ = newcomer(coach)
    db.set_onboarding(person.id, onboarding.ASKING, at(9))
    onboarding.save(person, "persona", "fit", at(9))
    while (step := onboarding.next_step(db.profile_answers(person.id)))["key"] != "limits":   # the defaults up to it
        onboarding.save(person, step["key"], step["default"], at(9))
    asked = coach.handle_text(person, "fire", at(9, 1))
    assert asked.text == onboarding.CONFIRM_NONE_ASK and labels(asked) == [onboarding.YES_NONE, onboarding.TYPE_IT]
    coach.handle_text(person, onboarding.YES_NONE, at(9, 2))
    assert db.profile_answers(person.id)["limits"] == "none"
    from core import memory
    assert not any("Injury" in f["text"] for f in memory.facts(users.get(person.id)))


# --- 8. out of range: why, in one line -----------------------------------------------------------------------------

def test_seven_run_days_says_why_then_asks_again(coach):
    person, _ = newcomer(coach)
    coach.handle_text(person, "Run to stay fit", at(9, 1))
    reply = coach.handle_text(person, "7", at(9, 2))
    assert reply.text.startswith("I keep at least one rest day a week, so 6 is the most.\n\n")
    assert reply.text.endswith(onboarding.step_of("run_days")["ask"]) and "didn't catch" not in reply.text
    assert "run_days" not in db.profile_answers(person.id)


# --- 9. one count for the path they're on --------------------------------------------------------------------------

@pytest.mark.parametrize("persona", ["race", "fit", "both", "strength", "new"])
def test_the_counter_never_changes_its_total_on_a_path(persona):
    """Answered by the defaults: 1 of N up to N of N (positions kept as ask() keeps them)."""
    answers = {"persona": persona}
    counts = []
    while (step := onboarding.next_step(answers)) is not None:
        counts.append(onboarding.counter(step, answers))
        if counts[-1]:
            key = onboarding.NUMBERED + onboarding.stage_of(step)
            answers[key] = list(answers.get(key) or []) + [step["key"]]
        answers[step["key"]] = step.get("default", "x") if step["key"] != "event_date" else "2027-03-01"
    numbered = [c for c in counts if c]
    totals = {c.split(" of ")[1] for c in numbered}
    assert len(totals) == 1, counts
    assert [int(c.split(" of ")[0]) for c in numbered] == list(range(1, len(numbered) + 1))


def test_the_first_question_has_no_counter():
    assert onboarding.counter(onboarding.step_of("persona"), {}) == ""


def test_only_follow_ups_depend_on_an_answer_other_than_the_persona():
    """no_runs is set by code in the same step as the persona (onboarding v4, 1.7), so the count still never moves."""
    for step in onboarding.steps():
        if not step.get("follow_up") and step["key"] != "persona":
            assert set((step.get("when") or {})) <= {"persona", "no_runs"}, step["key"]


# --- 7. Hybrid asks what to work on --------------------------------------------------------------------------------

def test_hybrid_isnt_asked_the_focus_and_can_change_it_in_chat(user):
    """2026-12-08: Hybrid's focus is "Stay consistent" until they say otherwise in chat."""
    assert not onboarding.applies(onboarding.step_of("focus"), {"persona": "both"})
    db.set_profile(user.id, "persona", "both", "user")
    assert onboarding._changes(user, "I want to get faster now", at(9))["focus"] == "faster"
    assert "focus" not in onboarding._changes(user, "I want to feel stronger", at(9))   # Hybrid already lifts


# --- 5. goal setup only through onboarding -------------------------------------------------------------------------

def test_no_goal_setup_tools_while_onboarding_is_open(user):
    from core import agent
    from core.tools import Turn
    db.set_onboarding(user.id, onboarding.REVIEW, at(9))
    t = Turn(user=user, now=at(9), day=at(9).date(), session_id=None, use_fixtures=True)
    tools, _, _ = agent.turn_setup(t, ["goal_program", "training"])
    assert not {tool.name for tool in tools} & agent.GOAL_SETUP_TOOLS
    assert agent._waiting_for_goal(t) == []
    db.set_onboarding(user.id, onboarding.DONE, at(9))
    tools, _, _ = agent.turn_setup(t, ["goal_program"])
    names = {tool.name for tool in tools}
    assert "create_goal" in names and not names & {"answer_goal", "confirm_goal"}   # v4: one front door


def test_the_agent_sees_the_plan_onboarding_showed(user):
    from core import agent
    from core.tools import Turn
    db.set_onboarding(user.id, onboarding.REVIEW, at(9))
    db.set_profile(user.id, onboarding.SHOWN, "Your week: 3 runs, about 6 mi, 2 lifts.", "code")
    t = Turn(user=user, now=at(9), day=at(9).date(), session_id=None, use_fixtures=True)
    prompt = agent.system_prompt(t)
    assert "Onboarding is open" in prompt and "3 runs, about 6 mi" in prompt


# --- 2/3. the live plan, end to end: a plan for every steady persona on live-like data ------------------------------

LIVE_HISTORY = {"run": {"weekly": [0, 0, 0], "longest_30d": 1.67},
                "cross": {"weekly": [76, 101, 64], "longest_30d": 116},
                "strength": {"weekly": [0, 60, 0], "longest_30d": 60}}
NOT_SHOWN = re.compile(r"safety check|grow too fast|couldn'?t make|time left", re.I)


def _answers(persona: str) -> dict:
    shared = {"places": ["gym", "outdoors"], "zip": "75035", "work": "mon-fri 09:00-17:00", "wake_time": "07:00",
              "bedtime": "22:30", "preferred_time": "morning", "limits": "none", "devices": ["oura"],
              "consent": True}
    own = {"fit": {"run_days": 6, "weekly_miles": 0, "focus": "consistent"},
           "both": {"run_days": 6, "weekly_miles": 0, "focus": "consistent"},
           "strength": {"lift_days": 4, "strength_focus": "overall", "easy_runs": "yes"},
           "new": {"days_per_week": 4, "minutes_per_session": 30}}[persona]
    return {"persona": persona, **own, **shared}


@needs_fixtures
@pytest.mark.parametrize("persona", ["fit", "both", "strength", "new"])
@pytest.mark.parametrize("history", ["live", "nothing", "zero_runs"])
def test_every_steady_persona_gets_a_plan_on_live_like_data(temp_db, empty_calendar, monkeypatch, persona, history):
    from modules.goals import signals
    found = {"live": LIVE_HISTORY, "nothing": {}, "zero_runs": {"run": {"weekly": [0, 0, 0], "longest_30d": 0}}}
    monkeypatch.setattr(signals, "history", lambda *a, **k: {k_: dict(v) for k_, v in found[history].items()})
    monkeypatch.setattr(signals, "runs", lambda *a, **k: [])
    person = users.get(db.add_user("9001", "Live"))
    now = datetime(2026, 12, 4, 18, 10, tzinfo=person.tz)
    for key, value in _answers(persona).items():
        onboarding.save(person, key, value, now)
    reply = onboarding.plan_message(person, now, use_fixtures=True)
    assert onboarding.LOOKS_RIGHT in labels(reply), reply.text
    assert not NOT_SHOWN.search(reply.text), reply.text
    assert db.current_goal(person.id)["status"] == "proposed"


# --- 10. the morning question and the plan, on time ----------------------------------------------------------------

def _set_up_daily(user, monkeypatch, asks):
    from core import daily
    db.set_onboarding(user.id, onboarding.DONE, at(6))
    db.set_profile(user.id, "wake_time", "07:00", "user")
    db.set_profile(user.id, "preferred_time", "morning", "user")
    monkeypatch.setattr(daily, "asks", lambda u, f=False: asks)
    from core import day_plan
    from core.replies import Reply
    monkeypatch.setattr(day_plan, "build", lambda *a, **k: Reply("Today: a 30-min walk at 5:00pm."))


def test_a_late_start_skips_the_morning_question_and_sends_the_plan(user, monkeypatch):
    from core import daily
    _set_up_daily(user, monkeypatch, asks={"kind": "feel"})
    sent = []
    now = at(7).replace(hour=13, minute=15)                     # the server started at 1:04pm, live
    out = daily.tick(user, now, lambda r: sent.append(r.text))
    assert out[:1] == ["day_plan"] and "daily_question" not in out and sent[0].startswith("Today:")
    row = db.nudges_on(user.id, now.date(), ("sent",))[0]
    assert "late start" in (row["reason"] or "")


def test_on_time_the_question_comes_first(user, monkeypatch):
    from core import daily
    _set_up_daily(user, monkeypatch, asks={"kind": "feel"})
    out = daily.tick(user, at(7).replace(hour=7, minute=15), lambda r: None)
    assert out[:1] == ["daily_question"]


def test_the_plan_after_a_signal_question_is_not_held_by_the_90_min_gap(user, monkeypatch):
    from core import body_signals, daily
    from core.replies import Reply
    _set_up_daily(user, monkeypatch, asks=None)
    monkeypatch.setattr(body_signals, "data_trigger", lambda *a, **k: "Short night (5.6 h).")
    monkeypatch.setattr(body_signals, "data_question", lambda cause: Reply(f"{cause} How do you feel?"))
    asked_at = at(7).replace(hour=7, minute=15)
    assert daily.tick(user, asked_at, lambda r: None)[:1] == ["signal_question"]
    deadline = daily.plan_deadline(user, asked_at.date(), asked_at)
    assert deadline - asked_at < timedelta(minutes=90)
    out = daily.tick(users.get(user.id), deadline + timedelta(minutes=1), lambda r: None)
    assert "day_plan" in out                                    # not held until 90 min after the question


# === Part B: the questions ===========================================================================================

@pytest.mark.parametrize("pressed, saved", [("Before 5am", "05:00"), ("5–6am", "06:00"), ("6–7am", "07:00"),
                                            ("7–8am", "08:00"), ("6:20am", "06:20")])
def test_wake_ranges_send_at_their_end_and_a_typed_time_wins(pressed, saved):
    assert onboarding.parse(onboarding.step_of("wake_time"), pressed, at(9).date()) == saved


@pytest.mark.parametrize("pressed, saved", [("10:45pm", "22:45"), ("around 11", "23:00"), ("midnight", "00:00")])
def test_a_typed_bedtime_is_read(pressed, saved):
    """Bedtime is asked later, under the first day plan (onboarding v4, Commit 2): typed, no buttons."""
    assert onboarding.parse(onboarding.step_of("bedtime"), pressed, at(9).date()) == saved


@pytest.mark.parametrize("typed, goal", [("Build muscle", "muscle"), ("Lose fat", "lose_fat"),
                                         ("Lean and toned", "lean"), ("Lift heavier", "heavier"),
                                         ("I want to bulk up", "muscle"), ("drop some weight", "lose_fat"),
                                         ("get more toned", "lean"), ("hit a new PR on squats", "heavier")])
def test_the_get_stronger_goal_by_button_or_words(typed, goal):
    assert onboarding.parse(onboarding.step_of("strength_goal"), typed, at(9).date()) == goal


def test_the_get_stronger_goal_sets_sets_and_reps():
    from core import exercises
    day = at(9).date()
    plain = exercises.strength("legs", day, "gym")
    heavy = exercises.strength("legs", day, "gym", goal="heavier")
    toned = exercises.strength("legs", day, "gym", goal="lean")
    assert heavy[0]["dose"] == "4–5 × 3–6" and toned[0]["dose"] == "3 × 12–15"
    assert [x["name"] for x in heavy] == [x["name"] for x in plain]            # the same lifts, other doses
    holds = [x for x in plain if "s" in x["dose"].split("×")[-1] or "/side" in x["dose"]]
    assert all(h in heavy for h in holds)                                     # holds and per-side work keep theirs


def test_hybrid_plans_its_lift_days_top_and_runs_its_focus():
    from modules.goals import steady
    a = {"persona": "both", "run_days": 3, "lift_days": 3, "weekly_km": 24.0, "focus": "faster"}
    assert steady.lifts_wanted(a) == {"build_up": 3, "base": 3}
    weeks = steady.weeks_for(a, {"run": {"weekly": [24.0] * 3, "longest_30d": 9.0}})
    base = next(w for w in weeks if w.phase == "base" and not w.lighter)
    assert any(x.type == "pace" for x in base.sessions)                        # get faster: one quicker run


def test_hybrid_and_fit_ask_how_long_a_session_is():
    for persona in ("fit", "both"):
        assert onboarding.applies(onboarding.step_of("minutes_per_session"), {"persona": persona})


def test_ranges_show_as_ranges_in_what_they_see():
    assert onboarding.got_it({"run_days": {"low": 3, "high": 4}}) == "Got it: running 3–4 days a week."
    assert onboarding.got_it({"days_per_week": {"low": 4, "high": 4}}) == "Got it: 4 days a week."


@needs_fixtures
def test_the_range_is_saved_on_the_goal_for_the_weekly_change(temp_db, empty_calendar, monkeypatch):
    from modules.goals import service, signals
    monkeypatch.setattr(signals, "history", lambda *a, **k: {})
    monkeypatch.setattr(signals, "runs", lambda *a, **k: [])
    person = users.get(db.add_user("9002", "Range"))
    now = datetime(2026, 12, 4, 18, 10, tzinfo=person.tz)
    for key, value in {**_answers("fit"), "run_days": "3-4"}.items():
        onboarding.save(person, key, value, now)
    onboarding.plan_message(person, now, use_fixtures=True)
    a = service.answers(db.current_goal(person.id))
    assert (a["range_key"], a["range_low"], a["range_high"], a["run_days"]) == ("run_days", 3, 4, 4)
