"""Onboarding v4, Commit 2: plan first, setup after (planning/onboarding_v4_prompt.md). Before the plan only the goal
questions, how much they run (when nothing is recorded), injuries and, for people who lift, where they train; the
storage text is on the plan with one button [Looks right, I agree]; right after it three quick ones (ZIP, wake time,
devices), then when to start; bedtime, work hours and diet are asked later, once each, by code."""
import re
from datetime import date, datetime, time, timedelta

import pytest

from core import daily, db, later, onboarding, plan_view, users
from tests.conftest import needs_fixtures
from tests.test_onboarding import key_of, labels, newcomer
from tests.test_replay import at, coach  # noqa: F401  (fixture)

pytestmark = needs_fixtures
RACE_DAY = (at(9).date() + timedelta(days=120)).isoformat()


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    from core import places
    monkeypatch.setattr(places, "timezone_for", lambda z: "America/Chicago")
    monkeypatch.setattr(onboarding, "_worded", lambda text, facts: text)
    monkeypatch.setattr(onboarding, "_device_body", lambda user: {})       # no device profile: body inputs asked


@pytest.fixture
def no_runs(monkeypatch):
    monkeypatch.setattr(onboarding, "_runs_lately", lambda user: [])


def source_of(person, key: str) -> str:
    with db.connect() as conn:
        return conn.execute("SELECT source FROM profile WHERE user_id = ? AND key = ?", (person.id, key)).fetchone()[0]


def walk(coach, person, reply, presses: dict) -> tuple:
    """Answer every question until the plan; returns (the plan, raw keys asked, numbered keys asked)."""
    raw, numbered, n = [], [], 0
    while not (reply.buttons and onboarding.CHANGE in labels(reply)):
        key = key_of(reply)
        raw.append(key)
        if re.search(r"\b\d+ of \d+\n", reply.text):
            numbered.append(key)
        for press in presses[key] if isinstance(presses[key], list) else [presses[key]]:
            n += 1
            reply = coach.handle_text(person, press, at(9, n))
        assert n < 40, raw
    return reply, raw, numbered


LOW = {"running_now": "Under 5 mi a week", "longest_recent": "Under 3 mi", "running_check": "Yes"}   # under a mile
# No runs recorded but a 10-mile run this month (2026-12-09): the recent-race question instead of the under-a-mile check
# (never both), with no second question for the race's day.
LONG = {"running_now": "Under 5 mi a week", "longest_recent": "10+ mi", "recent_race": "Half marathon"}
PATHS = {
    "race, no runs, 10+ mi longest, a recent race": ({"persona": "Race on a date", "event_date": RACE_DAY,
                                                      "days_per_week": "5–6", "minutes_per_session": "45 min",
                                                      "long_session_day": "Sunday", "limits": "Nothing", **LONG},
                                                     True, 7),
    "fit, feel stronger, 10+ mi longest": ({"persona": "Run to stay fit", "run_days": "5–6",
                                            "minutes_per_session": "45 min", "focus": "Feel stronger",
                                            "places": ["Gym", "Done"], "limits": "Nothing", **LONG}, True, 6),
    "fit, run longer, 10+ mi longest": ({"persona": "Run to stay fit", "run_days": "5–6",
                                         "minutes_per_session": "45 min", "focus": "Run longer", "long_cap": "13 mi",
                                         "limits": "Nothing", **LONG}, True, 6),
    "hybrid, 10+ mi longest": ({"persona": "Hybrid style: Run + Lift", "run_days": "5–6", "lift_days": "2–3",
                                "minutes_per_session": "45 min", "places": ["Gym", "Done"], "limits": "Nothing",
                                **LONG}, True, 6),
    "new to exercise, 10+ mi longest": ({"persona": "New to exercise", "days_per_week": "5–6",
                                         "minutes_per_session": "30 min", "limits": "Nothing", **LONG}, True, 6),
    "race, no runs, under a mile a run": ({"persona": "Race on a date", "event_date": RACE_DAY, "days_per_week": "5–6",
                                           "minutes_per_session": "45 min", "long_session_day": "Sunday",
                                           "limits": "Nothing", **LOW}, True, 7),
    "race, runs recorded, a recent race": ({"persona": "Race on a date", "event_date": RACE_DAY,
                                            "days_per_week": "5–6", "recent_race": "Half marathon",
                                            "recent_race_date": "2 weekends ago", "minutes_per_session": "45 min",
                                            "long_session_day": "Sunday", "limits": "Nothing"}, False, 7),
    "fit, feel stronger": ({"persona": "Run to stay fit", "run_days": "5–6", "minutes_per_session": "45 min",
                            "focus": "Feel stronger", "places": ["Gym", "Done"], "limits": "Nothing", **LOW}, True, 6),
    "fit, run longer": ({"persona": "Run to stay fit", "run_days": "5–6", "minutes_per_session": "45 min",
                         "focus": "Run longer", "long_cap": "8 mi", "limits": "Nothing", **LOW}, True, 6),
    "hybrid": ({"persona": "Hybrid style: Run + Lift", "run_days": "5–6", "lift_days": "2–3",
                "minutes_per_session": "45 min", "places": ["Gym", "Done"], "limits": "Nothing", **LOW}, True, 6),
    "get stronger, lose fat": ({"persona": "Get stronger", "lift_days": "2–3", "strength_goal": "Lose fat",
                                "body_inputs": "150 lb, 5'6, 34, female", "easy_runs": "No runs",
                                "places": ["Gym", "Done"], "limits": "Nothing"}, True, 6),
    "new to exercise": ({"persona": "New to exercise", "days_per_week": "5–6", "minutes_per_session": "30 min",
                         "limits": "Nothing", **LOW}, True, 6),
}


@pytest.mark.parametrize("path", PATHS)
def test_questions_before_the_plan_numbered_and_raw(coach, monkeypatch, path):
    """Numbered at most 7 for a race and 6 for every other persona; every message they answer at most 9."""
    presses, empty, limit = PATHS[path]
    if empty:
        monkeypatch.setattr(onboarding, "_runs_lately", lambda user: [])
    person, reply = newcomer(coach)
    plan, raw, numbered = walk(coach, person, reply, presses)
    assert len(numbered) <= limit and len(raw) <= 9, (raw, numbered)
    assert numbered and set(numbered) <= set(raw)
    assert onboarding.CHANGE in labels(plan)               # the plan, or a race date's options (no plan until a tap)
    if "recent_race" in presses and empty:
        assert "recent_race" in raw and not {"running_check", "recent_race_date"} & set(raw)


def test_a_10_mile_run_with_nothing_recorded_asks_about_a_recent_race(coach, no_runs):
    """Its day isn't asked: it counts as last weekend (the most recovery), said in one line with how to correct it,
    and the plan starts with easy recovery weeks; their own date replaces it."""
    person, reply = newcomer(coach)
    for n, press in enumerate(("Hybrid style: Run + Lift", "3–4", "2–3", "45 min", "10–20 mi", "10+ mi")):
        reply = coach.handle_text(person, press, at(9, n))
    assert key_of(reply) == "recent_race"
    reply = coach.handle_text(person, "Half marathon", at(9, 10))
    assert reply.text.startswith("I'll count that race as last weekend when I plan your recovery. If it was earlier, "
                                 "tell me, like “I ran the half 2 weeks ago”.")
    a = db.profile_answers(person.id)
    assert a["recent_race"] == 21.1 and source_of(person, "recent_race_date") == "default"
    today = at(9).date()
    assert 0 <= (today - date.fromisoformat(a["recent_race_date"])).days <= 6
    for n, press in enumerate(("Gym", "Done", "Nothing")):
        reply = coach.handle_text(person, press, at(9, 11 + n))
    assert "easy recovery week" in reply.text and onboarding.CHANGE in labels(reply)
    again = coach.handle_text(person, "I ran the half 2 weeks ago", at(9, 20))          # their date wins
    a = db.profile_answers(person.id)
    assert a["recent_race_date"] == (today - timedelta(days=14)).isoformat()
    assert "easy recovery week" not in again.text                         # two weeks for a half: already over


def test_no_recent_race_question_under_10_miles_or_when_they_told_a_race(coach, no_runs):
    person, reply = newcomer(coach)
    for n, press in enumerate(("New to exercise", "2–3", "30 min", "10–20 mi", "6–9 mi")):
        reply = coach.handle_text(person, press, at(9, n))
    assert key_of(reply) == "limits"
    other = users.get(db.add_user("993", "Told"))
    onboarding.start_goal(other, "I ran a half last month, I want to run to stay fit", at(9))
    onboarding.save(other, "told_race_when", "recent", at(9))
    onboarding.save(other, "longest_recent", 12, at(9))
    assert db.profile_answers(other.id)[onboarding.LONG_RUNS] is False


def test_a_goal_in_their_own_words_is_under_the_limits_too(coach):
    person, reply = newcomer(coach)
    plan, raw, numbered = walk(coach, person, reply, {"persona": "rock climbing",
                                                      "goal_more": "climb harder routes", "days_per_week": "3–4",
                                                      "minutes_per_session": "45 min", "places": ["Gym", "Done"],
                                                      "limits": "Nothing"})
    assert len(numbered) <= 6 and len(raw) <= 9, (raw, numbered)


def test_the_count_starts_at_one_after_their_sentence_gave_the_date(coach, no_runs):
    """Only the questions this person is asked are counted: the date their sentence gave isn't one of them."""
    person = users.get(db.add_user("990", "Seed"))
    reply = onboarding.start_goal(person, "I want to run a half marathon on Feb 15 2027", at(9))
    assert re.search(r"\n1 of (\d+)\n", reply.text), reply.text
    total = int(re.search(r"\n1 of (\d+)\n", reply.text).group(1))
    positions = []
    for n, press in enumerate(("3–4", "45 min", "Sunday", "5–10 mi", "3–5 mi")):
        m = re.search(r"\n(\d+) of (\d+)\n", reply.text)
        if m:
            positions.append((int(m.group(1)), int(m.group(2))))
        reply = coach.handle_text(person, press, at(9, n + 1))
    assert [p for p, _ in positions] == list(range(1, len(positions) + 1)) and {t for _, t in positions} == {total}


def test_no_setup_question_comes_before_the_plan(coach, no_runs):
    person, reply = newcomer(coach)
    _, raw, _ = walk(coach, person, reply, {"persona": "New to exercise", "days_per_week": "2–3",
                                            "minutes_per_session": "30 min", "running_now": "Not yet",
                                            "limits": "Nothing"})
    later_or_after = {s["key"] for s in onboarding.steps() if onboarding.stage_of(s) != "plan"}
    assert not set(raw) & later_or_after and "consent" not in raw and "notes" not in raw
    assert not any(s["key"] in ("consent", "notes") for s in onboarding.steps())


# --- consent on the plan message ------------------------------------------------------------------------------------

def test_the_storage_text_is_right_above_the_button_after_the_plan_and_one_button_agrees(coach, no_runs):
    person, reply = newcomer(coach)
    plan, _, _ = walk(coach, person, reply, {"persona": "New to exercise", "days_per_week": "2–3",
                                             "minutes_per_session": "30 min", "running_now": "Not yet",
                                             "limits": "Nothing"})
    consent = onboarding.settings()["consent_text"].strip()
    assert plan.text.endswith(consent) and plan.text.count(consent) == 1
    assert plan.text.index("```") < plan.text.index(consent)                  # after the plan and the 3-day view
    assert labels(plan)[0] == onboarding.LOOKS_RIGHT_AGREE and "I agree" not in labels(plan)[1:]
    assert "consent" not in db.profile_answers(person.id)
    coach.handle_text(person, onboarding.LOOKS_RIGHT_AGREE, at(10))
    a = db.profile_answers(person.id)
    assert a["consent"] is True and source_of(person, "consent") == "user"


def test_someone_who_agreed_before_sees_looks_right_and_no_storage_text(coach):
    from evals.setups import SETUP
    person = users.get(db.add_user("991", "Set up"))
    for key, value in SETUP.items():
        onboarding.save(person, key, value, at(8))
    db.set_onboarding(person.id, onboarding.DONE, at(8))
    for press in ("I want to get stronger",):
        reply = onboarding.start_goal(person, press, at(9))
    for press in ("2–3", "Build muscle", "No runs"):
        reply = coach.handle_text(person, press, at(9, 1))
    assert labels(reply)[0] == onboarding.LOOKS_RIGHT
    assert onboarding.settings()["consent_text"].strip() not in reply.text


def test_a_typed_yes_at_the_plan_agrees_too(coach, no_runs):
    person, reply = newcomer(coach)
    walk(coach, person, reply, {"persona": "New to exercise", "days_per_week": "2–3", "minutes_per_session": "30 min",
                                "running_now": "Not yet", "limits": "Nothing"})
    coach.handle_text(person, "looks good", at(10))
    assert db.profile_answers(person.id)["consent"] is True and source_of(person, "consent") == "typed"


# --- the three after it -------------------------------------------------------------------------------------------

def test_three_after_looks_right_then_when_to_start(coach, no_runs):
    person, reply = newcomer(coach)
    walk(coach, person, reply, {"persona": "New to exercise", "days_per_week": "2–3", "minutes_per_session": "30 min",
                                "running_now": "Not yet", "limits": "Nothing"})
    reply = coach.handle_text(person, onboarding.LOOKS_RIGHT_AGREE, at(12))
    assert reply.text.startswith("Your plan is set up.\n\nThree quick ones so I message you at the right time.")
    asked = []
    for n, press in enumerate(("60614", "6–7am", ["Oura", "Done"])):
        asked.append((key_of(reply), re.search(r"\b(\d) of 3\n", reply.text).group(1)))
        assert onboarding.START_ASK not in reply.text                        # no start offer before the ZIP
        for p in press if isinstance(press, list) else [press]:
            reply = coach.handle_text(person, p, at(12, n + 1))
    assert asked == [("zip", "1"), ("wake_time", "2"), ("devices", "3")]
    assert reply.text.endswith(onboarding.START_ASK) and onboarding.state(person) == onboarding.STARTING


def test_a_zip_that_moves_today_to_another_date_rebuilds_the_plan(coach, no_runs, monkeypatch):
    """Onboarding near midnight: the plan went live on Central's date; their ZIP is in another time zone where it's
    already the next day, so the plan is rebuilt from their own today."""
    from core import places
    from modules.goals import service
    rebuilt = []
    monkeypatch.setattr(service, "replan", lambda user, goal, day, now, fx, reason, **k: rebuilt.append(day))
    person, reply = newcomer(coach)
    walk(coach, person, reply, {"persona": "New to exercise", "days_per_week": "2–3", "minutes_per_session": "30 min",
                                "running_now": "Not yet", "limits": "Nothing"})
    late = datetime.combine(at(9).date(), time(22, 30), person.tz)
    coach.handle_text(person, onboarding.LOOKS_RIGHT_AGREE, late)
    monkeypatch.setattr(places, "timezone_for", lambda z: "Asia/Tokyo")    # 10:30pm Central = the next day there
    monkeypatch.setattr(places, "known", lambda z: True)
    for n, press in enumerate(("60614", "6–7am", "None")):
        coach.handle_text(person, press, late + timedelta(minutes=n + 1))
    assert users.get(person.id).tz.key == "Asia/Tokyo"
    assert rebuilt and rebuilt[0] == at(9).date() + timedelta(days=1)


# --- asked later, once each -----------------------------------------------------------------------------------------

@pytest.mark.no_bedtime
def test_bedtime_is_asked_under_the_first_day_plan_and_never_again(user):
    from core import day_plan
    first = day_plan.build(user, at(9), True, word=False)
    assert first.text.endswith(later._question("bedtime")[0])
    again = day_plan.build(user, at(10), True, word=False)                   # the same day, rebuilt: still there
    assert again.text.endswith(later._question("bedtime")[0])
    tomorrow = day_plan.build(user, at(9) + timedelta(days=1), True, word=False)
    assert later._question("bedtime")[0] not in tomorrow.text                # never again, answered or not


@pytest.mark.no_bedtime
def test_a_typed_bedtime_under_the_day_plan_is_saved_by_code(user):
    from core import day_plan
    day_plan.build(user, at(9), True, word=False)
    assert later.is_answer(user, "10:30", at(9, 5))
    reply = later.answer(user, "10:30", at(9, 5))
    assert reply.text.startswith("Got it, bed around 10:30pm.")
    assert users.get(user.id).goals()["schedule"]["bedtime"] == "22:30"
    assert not later.is_answer(user, "11", at(9, 6))                          # asked once: nothing waits now


def test_work_hours_wait_for_a_later_day_and_one_question_a_plan(user):
    from core import day_plan
    first = day_plan.build(user, at(9), True, word=False)                     # bedtime known (23:00): nothing
    assert later._question("work")[0] not in first.text
    second = day_plan.build(user, at(9) + timedelta(days=1), True, word=False)
    assert second.text.endswith(later._question("work")[0])
    assert [b.label for b in second.buttons if b.row == later.ROW] == ["Mon–Fri 9–5", "It varies", "Not working"]
    reply = later.answer(user, "Mon–Fri 9–5", at(9) + timedelta(days=1, minutes=5))
    assert reply.text == "Got it: work Mon–Fri 9:00am–5:00pm."
    assert users.get(user.id).goals()["schedule"]["work_hours"] == "09:00-17:00"
    third = day_plan.build(user, at(9) + timedelta(days=2), True, word=False)
    assert later._question("work")[0] not in third.text


@pytest.mark.no_bedtime
def test_the_first_morning_asks_at_most_one(user):
    from core import day_plan
    plan = day_plan.build(user, at(9), True, word=False)
    asked = [k for k in ("bedtime", "work", "diet") if later._question(k)[0] in plan.text]
    assert asked == ["bedtime"]


def test_diet_is_asked_before_the_first_meal_ideas_then_the_ideas_follow(temp_db, monkeypatch):
    from modules.nutrition import meals
    user = users.get(db.add_user("992", "No diet told"))        # coaching defaults: no diet
    shown = []
    monkeypatch.setattr(meals, "suggest", lambda *a: shown.append(a) or {"text": "1. Paneer wrap · ~30 g protein",
                                                                          "options": []})
    asked = later.food_moment(user, at(9).date(), at(9), {"meal": "dinner", "ingredients": None, "constraints": None})
    assert asked.text == onboarding.step_of("diet")["ask"]
    assert [b.label for b in asked.buttons] == ["No limits", "Vegetarian", "Vegan", "Pescatarian"]
    reply = later.answer(user, "Vegetarian", at(9, 1))
    assert reply.text == "Got it: vegetarian.\n\n1. Paneer wrap · ~30 g protein" and shown[0][4] == "dinner"
    from core import memory
    assert any(f["text"] == "Vegetarian" for f in memory.facts(user))
    assert later.food_moment(user, at(9).date(), at(9, 2)) is None            # never again


def test_a_first_food_log_is_what_triggers_the_diet_question():
    import json
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from core.coach import _logged_food
    saved = [HumanMessage("had eggs"), AIMessage("", tool_calls=[{"name": "log_food", "args": {}, "id": "1"}]),
             ToolMessage(json.dumps({"saved": True}), tool_call_id="1", name="log_food")]
    refused = saved[:2] + [ToolMessage(json.dumps({"saved": False}), tool_call_id="1", name="log_food")]
    assert _logged_food(saved) and not _logged_food(refused)
    assert not _logged_food(saved + [HumanMessage("thanks")])                    # only this turn's


# --- defaults that matter until asked ----------------------------------------------------------------------------

def test_the_morning_message_goes_out_at_seven_until_wake_time_is_known(user):
    db.delete_profile_keys(user.id, ["wake_time"])
    users.update_rules(user, {"schedule": {"wake_time": None}})
    at_ = daily.send_time(users.get(user.id), at(9).date())
    assert at_.time() == time(7, 0)                                               # ours: config wake_fallback
    onboarding.save(user, "wake_time", "06:00", at(9))
    assert daily.send_time(users.get(user.id), at(9).date()).time() == time(6, 0)


def test_the_three_days_show_no_clock_times_until_wake_time_is_known(user, monkeypatch):
    users.update_rules(user, {"schedule": {"wake_time": None}})
    db.delete_profile_keys(user.id, ["wake_time"])
    assert not plan_view.wake_known(users.get(user.id))
    assert plan_view._time(users.get(user.id), at(9).date(), 40, "easy_run", True) == ""
    onboarding.save(user, "wake_time", "06:00", at(9))
    assert plan_view.wake_known(users.get(user.id))


def test_no_diet_told_means_none_assumed_in_the_fueling_foods():
    from modules.nutrition import fueling, fueling_foods
    rules = fueling.rules()["foods"]
    assert fueling_foods.pick([], rules, None, False)["dinner"]["food"] == rules["any"]["dinner"]
    assert fueling_foods.pick([], rules, "vegetarian", False)["dinner"]["food"] == rules["vegetarian"]["dinner"]
    import inspect
    from core import reminders
    assert '"vegetarian"' not in inspect.getsource(reminders._their_snack)


def test_work_not_told_is_absent_never_not_working(coach, no_runs):
    person, reply = newcomer(coach)
    walk(coach, person, reply, {"persona": "New to exercise", "days_per_week": "2–3", "minutes_per_session": "30 min",
                                "running_now": "Not yet", "limits": "Nothing"})
    a = db.profile_answers(person.id)
    assert "work" not in a and "work_hours" not in a and "default" not in onboarding.step_of("work")


# --- diet: asked, never assumed (2026-12-09) ---------------------------------------------------------------------

def test_a_plan_names_no_dish_and_asks_their_diet_once_then_names_one(coach, chat_model, temp_db):
    from tests.conftest import call, say
    from tests.test_replay import Chat
    person = users.get(db.add_user("997", "No diet told"))
    users.update_rules(person, {"schedule": {"bedtime": "23:00"}})
    chat = Chat(coach, users.get(person.id), chat_model)
    plan = chat.send("plan it without asking", 7, 0, [call("plan_workout", request=None), say("")])
    ask = onboarding.step_of("diet")["ask"]
    assert re.search(r"After: A meal with (about \d+ g|some) protein", plan) and "Paneer" not in plan, plan
    assert plan.endswith(ask) and chat.buttons == ["No limits", "Vegetarian", "Vegan", "Pescatarian"]
    again = chat.send("plan it without asking", 7, 1, [call("plan_workout", request=None), say("")])
    assert ask not in again and "A meal with" in again                          # once; still no dish
    answer = chat.send("No limits", 7, 2)
    assert answer.startswith("Got it: no food limits.\n\nAfter your workout: ")
    assert not re.search("paneer|katori|chapati", answer, re.I)
    told = chat.send("plan it without asking", 7, 3, [call("plan_workout", request=None), say("")])
    assert "A meal with" not in told and ask not in told


def test_a_rest_plan_with_its_own_question_leaves_the_dish_out_and_doesnt_ask(coach, chat_model, temp_db):
    from tests.conftest import call, say
    from tests.test_replay import Chat
    person = users.get(db.add_user("998", "Late"))
    users.update_rules(person, {"schedule": {"bedtime": "22:00"}})
    plan = Chat(coach, users.get(person.id), chat_model).send(
        "plan it without asking", 21, 45, [call("plan_workout", request=None), say("")])
    assert "meal with" in plan and onboarding.step_of("diet")["ask"] not in plan
    assert later._asked_on(person, "diet") is None                               # still to ask, at the next food moment


def test_a_long_run_as_big_as_their_week_still_gives_a_plan_with_runs(coach, no_runs):
    """"10–20 mi" a week and "10+ mi" longest (the 2026-12-09 transcript): the plan had 3 lifts and no runs at all."""
    person, reply = newcomer(coach)
    plan, _, _ = walk(coach, person, reply, {"persona": "Hybrid style: Run + Lift", "run_days": "3–4",
                                             "lift_days": "2–3", "minutes_per_session": "45 min",
                                             "running_now": "10–20 mi", "longest_recent": "10+ mi", "recent_race": "No",
                                             "places": ["Gym", "Done"], "limits": "Nothing"})
    assert re.search(r"Your week: \d runs?, about 9\.9 mi, 3 lifts\.", plan.text), plan.text
    assert "Your long run starts at about 6 mi instead of 10, so a 9.9-mi week still has its other runs." in plan.text
