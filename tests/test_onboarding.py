"""Onboarding v2 (Fix pass 1, 3.4; core/onboarding.py, config/onboarding.yaml): one question at a time with buttons,
each answer saved at once, resumable, never asked twice, defaults on "just give me the plan", a summary to confirm."""
import pytest

from core import db, onboarding, users
from core.coach import START
from core.replies import Reply
from tests.conftest import needs_fixtures
from tests.test_replay import at, coach  # noqa: F401  (fixture)

pytestmark = needs_fixtures
from core.places import timezone_for as REAL_TZ  # noqa: E402  (the real lookup, for the test that serves responses)


@pytest.fixture(autouse=True)
def zip_lookup_works(monkeypatch):
    """The ZIP's time zone lookup answers (Chicago) unless a test says otherwise."""
    from core import places
    monkeypatch.setattr(places, "timezone_for", lambda z: "America/Chicago")

# Every step answered by pressing a button (its label comes back as their words), ZIP and long-run typed.
PRESSES = {"goal": "Half marathon", "event_date": "No date yet", "level": "Some", "days_per_week": "4",
           "minutes_per_session": "45 min", "long_session_day": "Sunday", "longest_session_min": "90 min",
           "equipment": "Gym", "run_surface": "Outdoors", "zip": "60614", "work_hours": "9am–5pm",
           "workdays": "Mon–Fri", "wake_time": "6:30am", "bedtime": "10:30pm", "preferred_time": "Morning",
           "limits": "None", "diet": "Vegetarian", "devices": "just Whoop", "caffeine_tips": "Yes",
           "ask_before_changes": "No, just do it", "consent": "I agree"}


def newcomer(coach, minute=0) -> tuple:
    person = users.get(db.add_user("777", "New"))
    reply = coach.handle_command(person, "start", at(9, minute), args="INVITE1")
    return person, reply


def key_of(reply: Reply) -> str:
    return next(s["key"] for s in onboarding.steps() if reply.text.endswith(s["ask"].strip()))


def labels(reply: Reply) -> list[str]:
    return [b.label for b in reply.buttons]


def test_a_new_person_gets_one_question_with_buttons(coach):
    _, reply = newcomer(coach)
    assert reply.text.startswith(START) and reply.text.endswith("What are you training for?")
    assert labels(reply) == ["Half marathon", "Get stronger", "Both: hybrid", "Something else"]


def test_buttons_all_the_way_through_then_the_summary_and_settings(coach):
    person, reply = newcomer(coach)
    asked = []
    for n in range(40):
        if reply.buttons and reply.buttons[0].label == onboarding.LOOKS_RIGHT:
            break
        key = key_of(reply)
        asked.append(key)
        reply = coach.handle_text(person, PRESSES[key], at(9, 1 + n))
    assert len(asked) == len(set(asked)) == len(PRESSES)                      # every step once, none twice
    assert labels(reply) == [onboarding.LOOKS_RIGHT, onboarding.CHANGE]
    assert reply.text.splitlines()[0] == "Training for a half marathon: 4 days a week, 45 min, long run 90 min on Sunday."
    assert "Up at 6:30am, bed at 10:30pm, training in the morning, work Mon–Fri 9:00am–5:00pm." in reply.text
    done = coach.handle_text(person, onboarding.LOOKS_RIGHT, at(10))
    assert done.text.startswith(onboarding.DONE_TEXT) and onboarding.state(person) in (onboarding.DONE,
                                                                                         onboarding.STARTING)
    person = users.get(person.id)
    rules = person.goals()
    assert rules["schedule"]["bedtime"] == "22:30" and rules["schedule"]["workdays"] == ["mon", "tue", "wed", "thu", "fri"]
    assert rules["caffeine_tips"] is True and person.wearable == "whoop" and not person.ask_before_changes
    assert db.profile_answers(person.id)["zip"] == "60614"


def test_typed_answers_are_read_by_code(coach):
    person, reply = newcomer(coach)
    typed = {"goal": "run a half in the spring", "event_date": "Mar 1", "level": "Regularly", "days_per_week": "5 days",
             "minutes_per_session": "an hour", "long_session_day": "sat", "longest_session_min": "1.5 hours",
             "equipment": "at home", "run_surface": "both", "zip": "10001", "work_hours": "8:30 to 5",
             "workdays": "mon-thu", "wake_time": "6", "bedtime": "around 11", "preferred_time": "evening"}
    for n, (key, text) in enumerate(typed.items()):
        assert key_of(reply) == key, (key, reply.text)
        reply = coach.handle_text(person, text, at(9, 1 + n))
    a = db.profile_answers(person.id)
    assert (a["goal"], a["days_per_week"], a["minutes_per_session"], a["longest_session_min"]) == \
        ("half_marathon", 5, 60, 90)                       # their words name a goal a template covers
    assert (a["work_hours"], a["workdays"], a["wake_time"], a["bedtime"]) == \
        ("08:30-17:00", ["mon", "tue", "wed", "thu"], "06:00", "23:00")
    assert a["event_date"].endswith("-03-01")


def test_an_unclear_answer_is_asked_once_more_then_skipped_with_a_default(coach):
    person, reply = newcomer(coach)
    for text in ("Half marathon", "No date yet", "Some"):
        reply = coach.handle_text(person, text, at(9, 1))
    assert key_of(reply) == "days_per_week"
    again = coach.handle_text(person, "lots", at(9, 2))
    assert again.text.startswith(onboarding.AGAIN) and key_of(again) == "days_per_week"
    moved = coach.handle_text(person, "dunno", at(9, 3))
    assert moved.text.startswith("No problem") and key_of(moved) == "minutes_per_session"
    assert db.profile_answers(person.id)["days_per_week"] == 5                   # the default


def test_a_zip_that_isnt_one_is_asked_again(coach):
    person, reply = newcomer(coach)
    for text in ("Get stronger", "Some", "3", "30 min", "Gym"):
        reply = coach.handle_text(person, text, at(9, 1))
    assert key_of(reply) == "zip"
    again = coach.handle_text(person, "1234", at(9, 2))
    assert again.text.startswith(onboarding.AGAIN) and key_of(again) == "zip"
    assert key_of(coach.handle_text(person, "94110", at(9, 3))) == "work_hours"


def test_just_give_me_the_plan_fills_the_rest_in_one_line(coach):
    person, reply = newcomer(coach)
    for text in ("Half marathon", "No date yet"):
        reply = coach.handle_text(person, text, at(9, 1))
    skipped = coach.handle_text(person, "just give me the plan", at(9, 2))
    assert skipped.text.startswith("I'll assume 5 days a week, 60 min.") and key_of(skipped) == "zip"
    after_zip = coach.handle_text(person, "60614", at(9, 3))
    assert key_of(after_zip) == "consent"                                        # the one step that must be asked
    summary = coach.handle_text(person, "I agree", at(9, 4))
    assert labels(summary) == [onboarding.LOOKS_RIGHT, onboarding.CHANGE]
    assert db.profile_answers(person.id)["bedtime"] == "23:00"


def test_it_resumes_where_it_stopped_and_never_asks_twice(coach):
    from langgraph.checkpoint.memory import InMemorySaver
    from core.coach import Coach
    person, reply = newcomer(coach)
    for text in ("Get stronger", "Regularly"):
        reply = coach.handle_text(person, text, at(9, 1))
    later = Coach(InMemorySaver(), use_fixtures=True)                           # a restart in between
    resumed = later.handle_command(person, "start", at(18))
    assert key_of(resumed) == "days_per_week" == key_of(reply)


def test_a_message_that_isnt_an_answer_goes_to_the_agent_and_the_question_follows(coach, chat_model):
    from tests.conftest import say
    person, reply = newcomer(coach)
    reply = coach.handle_text(person, "Half marathon", at(9, 1))
    chat_model.script = [say("About 10 g of protein.")]
    answered = coach.handle_text(person, "what's left to eat today", at(9, 2))
    assert answered.text.startswith("About 10 g of protein.") and answered.text.endswith(reply.text)
    assert labels(answered) == labels(reply) and "event_date" not in db.profile_answers(person.id)


def test_change_something_at_the_end(coach):
    person, reply = newcomer(coach)
    coach.handle_text(person, "Get stronger", at(9, 1))
    coach.handle_text(person, "just give me the plan", at(9, 2))
    coach.handle_text(person, "60614", at(9, 3))
    coach.handle_text(person, "I agree", at(9, 4))
    assert coach.handle_text(person, onboarding.CHANGE, at(9, 5)).text == onboarding.CHANGE_ASK
    changed = coach.handle_text(person, "bedtime 11:30pm", at(9, 6))
    assert changed.text.startswith("Changed.") and "bed at 11:30pm" in changed.text
    assert users.get(person.id).goals()["schedule"]["bedtime"] == "23:30"


@pytest.mark.parametrize("args", ["", "SOMECODE"])
def test_people_already_using_the_coach_are_not_asked_again(coach, user, args):
    reply = coach.handle_command(user, "start", at(9), args=args)
    assert reply.text == START and onboarding.state(user) is None


def test_a_dated_half_marathon_becomes_a_program_and_diet_a_fact(coach, patch_oura):
    from core import memory
    from evals.setups import history, novice_runs
    from modules.goals import service
    history(patch_oura(), at(9).date(), novice_runs())               # a few weeks of runs, like the goal tests
    person, reply = newcomer(coach)
    presses = {**PRESSES, "event_date": "Mar 1", "devices": "Oura only", "days_per_week": "4", "minutes_per_session": "60 min", "longest_session_min": "2 h"}
    for n in range(40):
        if reply.buttons and reply.buttons[0].label == onboarding.LOOKS_RIGHT:
            break
        reply = coach.handle_text(person, presses[key_of(reply)], at(9, 1 + n))
    done = coach.handle_text(person, onboarding.LOOKS_RIGHT, at(10))
    assert done.text.startswith(onboarding.DONE_TEXT)
    found = service.active(person)
    assert found and found[0]["event_date"].endswith("-03-01") and found[2]           # the plan's days are saved
    assert [f["text"] for f in memory.facts(person)] == ["Vegetarian"]


def test_no_date_means_no_program_yet(coach):
    from modules.goals import service
    person, reply = newcomer(coach)
    for n, text in enumerate(("Half marathon", "No date yet", "just give me the plan", "60614", "I agree")):
        reply = coach.handle_text(person, text, at(9, n + 1))
    assert coach.handle_text(person, onboarding.LOOKS_RIGHT, at(9, 10)).text.startswith(onboarding.DONE_TEXT)
    assert service.active(person) is None


def test_the_zip_sets_their_time_zone(coach, monkeypatch):
    import json
    from core import places
    monkeypatch.setattr(places, "timezone_for", REAL_TZ)
    from pathlib import Path
    from core import weather
    data = Path(__file__).parent / "data" / "nws" / "points.json"
    points = json.loads(data.read_text())
    points["properties"]["timeZone"] = "America/Denver"
    monkeypatch.setattr(weather, "_get", lambda url: points)
    person, reply = newcomer(coach)
    for text in ("Get stronger", "Some", "3", "30 min", "Gym"):
        reply = coach.handle_text(person, text, at(9, 1))
    coach.handle_text(person, "80202", at(9, 2))
    assert users.get(person.id).tz.key == "America/Denver"


def test_when_the_time_zone_lookup_fails_twice_it_asks_with_buttons(coach, monkeypatch):
    from core import places
    calls = []
    monkeypatch.setattr(places, "timezone_for", lambda z: calls.append(z))          # the lookup fails every time
    person, reply = newcomer(coach)
    for text in ("Get stronger", "Some", "3", "30 min", "Gym"):
        reply = coach.handle_text(person, text, at(9, 1))
    asked = coach.handle_text(person, "60614", at(9, 2))
    assert len(calls) == 2 and key_of(asked) == "time_zone"                          # one retry, then ask
    assert labels(asked) == ["Central", "Eastern", "Mountain", "Pacific", "Other"]
    other = coach.handle_text(person, "Other", at(9, 3))
    assert key_of(other) == "time_zone_other"
    coach.handle_text(person, "Arizona", at(9, 4))
    assert users.get(person.id).tz.key == "America/Phoenix"


def test_the_admin_can_run_onboarding_again_for_one_person(coach, user):
    from core.coach import Coach  # noqa: F401
    from sqlite3 import connect
    with connect(db._db_path) as conn:
        conn.execute("UPDATE users SET telegram_chat_id = '111' WHERE id = 1")
    me = users.default()
    first = coach.handle_command(me, "onboard", at(9))
    assert first.text.endswith("What are you training for?")                         # the admin, right away
    person, _ = newcomer(coach)
    coach.handle_text(person, "Get stronger", at(9, 1))
    said = coach.handle_command(me, "onboard", at(9, 2), args=str(person.id))
    assert said.text == f"Onboarding restarts for user {person.id} at their next message."
    assert db.profile_answers(person.id) == {}
    asked = coach.handle_text(person, "hi", at(9, 3))                                # not read as an answer
    assert asked.text.endswith("What are you training for?") and db.profile_answers(person.id) == {}
    refused = coach.handle_command(person, "onboard", at(9, 4))
    assert refused.text.startswith("I don't have /onboard.")                         # not for anyone else



def test_devices_are_picked_several_at_once_and_apple_watch_brings_its_token(coach, monkeypatch):
    person, reply = newcomer(coach)
    for text in ("Get stronger", "just give me the plan", "60614"):
        reply = coach.handle_text(person, text, at(9, 1))
    db.set_profile(person.id, "_defaults", None)               # answer the rest by hand from here
    for key in ("work_hours", "workdays", "wake_time", "bedtime", "preferred_time", "limits", "diet"):
        db.set_profile(person.id, key, "none" if key in ("limits", "diet") else None)
    db.set_profile(person.id, "work_hours", "none")
    db.set_profile(person.id, "wake_time", "07:00")
    db.set_profile(person.id, "bedtime", "23:00")
    db.set_profile(person.id, "preferred_time", "morning")
    from core import onboarding as ob
    ob.db.set_profile(person.id, "devices", None)
    with db.connect() as conn:
        conn.execute("DELETE FROM profile WHERE user_id = ? AND key = 'devices'", (person.id,))
    asked = ob.ask(next(s for s in ob.steps() if s["key"] == "devices"))
    assert [b.label for b in asked.buttons] == ["Oura", "Whoop", "Apple Watch", "Fitbit/Pixel", "None", "Done"]
    first = coach.handle_text(person, "Oura", at(9, 5))
    assert first.text.startswith("Picked: Oura.")
    second = coach.handle_text(person, "Apple Watch", at(9, 6))
    assert second.text.startswith("Picked: Oura, Apple Watch.")
    from core import public
    monkeypatch.setattr(public, "settings", lambda: {"base_url": "https://coach.example.org", "serves": "all"})
    done = coach.handle_text(person, "Done", at(9, 7))
    assert done.text.startswith("Your shortcut token")
    assert "Shortcut address: https://coach.example.org/ingest/apple" in done.text
    assert "Setup guide: https://coach.example.org/guide/apple" in done.text
    person = users.get(person.id)
    assert person.goals()["devices"] == ["oura", "apple_watch"] and person.wearable == "oura"



# --- the first day: [Start today] [Start tomorrow] --------------------------------------------------------------------

def finished(coach, hour, minute=0):
    """A person who goes through onboarding (defaults, wake 7:00, bed 11:00pm, no device) and says Looks right at
    hour:minute; returns (person, the reply to Looks right)."""
    person, _ = newcomer(coach)
    for text in ("Get stronger", "just give me the plan", "60614", "I agree"):
        coach.handle_text(person, text, at(hour, minute))
    return person, coach.handle_text(person, onboarding.LOOKS_RIGHT, at(hour, minute))


def test_late_evening_says_when_the_first_plan_comes(coach):
    person, reply = finished(coach, 21, 30)                   # bed 11pm: no session fits before its cutoff
    assert reply.text.endswith("Your first plan comes tomorrow at 7:00am.") and not reply.buttons
    assert onboarding.state(person) == onboarding.DONE
    from core import daily
    assert daily.tick(users.get(person.id), at(21, 45), lambda r: None) == []      # nothing more today


def test_midday_offers_today_and_start_today_asks_right_away(coach):
    person, reply = finished(coach, 12)
    assert reply.text.endswith(onboarding.START_ASK)
    assert [b.label for b in reply.buttons] == [onboarding.START_TODAY, onboarding.START_TOMORROW]
    started = coach.handle_text(person, onboarding.START_TODAY, at(12, 1))
    assert started.text.startswith("Morning! How's your energy") and onboarding.state(person) == onboarding.DONE
    from core import daily
    assert daily.tick(users.get(person.id), at(12, 30), lambda r: None) == []      # asked once, not again


def test_early_morning_and_a_typed_start_tomorrow(coach):
    person, reply = finished(coach, 5, 30)
    assert reply.buttons and reply.text.endswith(onboarding.START_ASK)
    later = coach.handle_text(person, "start my plan tomorrow", at(5, 31))
    assert later.text == "Your first plan comes tomorrow at 7:00am."
    from core import daily
    assert daily.tick(users.get(person.id), at(7, 0), lambda r: None) == []        # not today: tomorrow it is
