"""Onboarding v4, Commit 1 (planning/onboarding_v4_prompt.md): one front door for every goal, their words read (code
first, then the model, kept only in their words), a second value said as a change, how much they run asked when the
data has none, and the review's weeks explained. The race and times here are test data only."""
import re
import sys
from datetime import date, timedelta

import pytest

from core import db, onboarding, onboarding_review as review, users
from core.onboarding_words import OnboardingWords
from core.timeparse import read_duration
from evals.setups import history, novice_runs, set_up
from tests.conftest import call, live, needs_fixtures, say
from tests.test_replay import Chat, at, coach  # noqa: F401  (coach is a fixture)

pytestmark = needs_fixtures
GOAL = "I want to run a half marathon on Feb 15 2027"


@pytest.fixture(autouse=True)
def scratch(temp_db):
    """Every test here runs on a scratch database (never oura_coach.db)."""
    return temp_db


@pytest.fixture(autouse=True)
def zip_known(monkeypatch):
    from core import places
    monkeypatch.setattr(places, "timezone_for", lambda z: "America/Chicago")
    monkeypatch.setattr(onboarding, "_worded", lambda text, facts: text)


@pytest.fixture
def no_runs(monkeypatch):
    """No runs recorded (no device, or a device with none): how much they run is asked (1.7)."""
    monkeypatch.setattr(onboarding, "_runs_lately", lambda user: [])


def labels(reply) -> list[str]:
    return [b.label for b in reply.buttons]


def words(**fields) -> OnboardingWords:
    """The model's reading: every field null except the ones given."""
    return OnboardingWords(**{name: fields.get(name) for name in OnboardingWords.model_fields})


def onboarded_person(minute: int = 0):
    """Someone set up before (every setup answer given, a goal plan running or not): only goal questions are new."""
    from evals.setups import SETUP
    person = users.get(db.add_user(f"55{minute}", "Set up"))
    now = at(8, minute)
    for key, value in SETUP.items():
        onboarding.save(person, key, value, now)
    db.set_profile(person.id, "zip", "60614", "user", now)
    db.set_onboarding(person.id, onboarding.DONE, now)
    return person


# --- 1.1 one front door ------------------------------------------------------------------------------------------

def test_a_goal_asked_mid_chat_reaches_start_goal(coach, user, chat_model, monkeypatch):
    seen = []
    real = onboarding.start_goal

    def spy(user_, words_, now, use_fixtures=False):
        seen.append(words_)
        return real(user_, words_, now, use_fixtures)
    monkeypatch.setattr(onboarding, "start_goal", spy)
    first = Chat(coach, user, chat_model).send(GOAL, 9, 0, [call("create_goal", goal_text="half marathon"), say("")])
    assert seen == [GOAL]                                  # their own sentence, not the model's summary of it
    assert onboarding.state(user) == onboarding.ASKING and first.endswith("How many days a week can you train?")


def test_the_old_questionnaire_tools_are_gone():
    from core import agent
    names = {t.name for t in agent.all_tools()}
    assert "create_goal" in names and not names & {"answer_goal", "confirm_goal"}
    from modules.goals import profile, tools
    assert not any(hasattr(profile, x) for x in ("CORE", "QUESTIONS", "ASKED_AT_A_TIME", "open_keys", "needed"))
    assert not hasattr(tools, "_next_step") and not hasattr(agent, "SET_UP")


def test_with_a_plan_running_a_new_goal_asks_first_then_replaces_it(coach, user, chat_model, patch_oura):
    history(patch_oura(), at(9).date(), novice_runs())
    old = set_up(user, at(9).date())
    chat = Chat(coach, user, chat_model)
    asked = chat.send(GOAL, 9, 0, [call("create_goal", goal_text=GOAL), say("")])
    assert asked == onboarding.REPLACE_ASK.format(goal=old["text"]) and chat.buttons == ["Replace it", "Keep it"]
    assert asked.endswith("Replace it? Your current plan stops now.")
    assert db.get_goal(old["id"])["status"] == "active"                # nothing changes before their yes
    started = chat.send("yes", 9, 2)                                   # [Replace it] sends "yes": decided in code
    assert db.get_goal(old["id"])["status"] == "ended" and onboarding.state(user) == onboarding.ASKING
    assert started.endswith("How many days a week can you train?") and chat.buttons == ["2–3", "3–4", "4–5", "5–6"]


def test_keep_it_leaves_the_plan_running(coach, user, chat_model, patch_oura):
    history(patch_oura(), at(9).date(), novice_runs())
    old = set_up(user, at(9).date())
    chat = Chat(coach, user, chat_model)
    chat.send(GOAL, 9, 0, [call("create_goal", goal_text=GOAL), say("")])
    assert chat.send("no", 9, 2) == onboarding.REPLACE_KEPT and db.get_goal(old["id"])["status"] == "active"


def test_the_set_a_goal_button_and_the_empty_states_start_the_goal_questions_in_code(coach, user, chat_model):
    from core.commands import GOAL_BUTTON
    goals = coach.handle_command(user, "goals", at(9))
    plan = coach.handle_command(user, "plan", at(9))
    assert GOAL_BUTTON in goals.buttons and GOAL_BUTTON in plan.buttons
    reply = coach.handle_text(user, GOAL_BUTTON.data, at(9, 1))         # no agent turn: nothing scripted
    assert reply.text.endswith("What are you here for?") and onboarding.state(user) == onboarding.ASKING
    assert not chat_model.seen


def test_a_reply_saying_there_is_no_plan_gets_set_a_goal(user):
    from core import agent
    from core.commands import GOAL_BUTTON
    from core.tools import Turn
    db.set_onboarding(user.id, onboarding.DONE, at(9))
    t = Turn(user=user, now=at(9), day=at(9).date(), session_id=None, use_fixtures=True)
    assert agent.question_buttons(t, "You don't have a plan yet. Setting a goal builds one.") == \
        [{"label": GOAL_BUTTON.label, "data": GOAL_BUTTON.data}]
    assert agent.question_buttons(t, "Easy run today.") is None


# --- 1.3 start_goal, reset, people never set up ----------------------------------------------------------------

def test_a_second_goal_for_someone_set_up_asks_only_goal_questions(coach):
    person = onboarded_person()
    reply = onboarding.start_goal(person, "I want to get stronger", at(9))
    assert onboarding.settings()["heads_up"] not in reply.text              # they've done the setup
    assert reply.text.startswith("Got it: getting stronger.")
    asked = []
    for press in ("2–3", "Build muscle", "No runs"):
        asked.append(next(s["key"] for s in onboarding.steps() if reply.text.endswith(s["ask"].strip())))
        count = re.search(r"(\d+) of (\d+)", reply.text)
        assert count and count.group(2) == "3"                              # the goal questions only
        reply = coach.handle_text(person, press, at(9, len(asked)))
    assert asked == ["lift_days", "strength_goal", "easy_runs"] and onboarding.CHANGE in labels(reply)
    done = coach.handle_text(person, onboarding.LOOKS_RIGHT, at(9, 10))
    assert onboarding.apple_ask() not in done.text and not db.profile_answers(person.id).get(onboarding.GOAL_ONLY)


def test_a_new_goal_clears_the_old_goal_answers_and_keeps_the_rest():
    person = onboarded_person()
    for key, value in (("persona", "race"), ("event_date", "2027-03-01"), ("target_time", 150),
                       ("days_per_week", "3-4"), ("race_option", "finish")):
        onboarding.save(person, key, value, at(8, 30))
    onboarding.start_goal(person, "", at(9))
    a = db.profile_answers(person.id)
    assert not {"persona", "event_date", "target_time", "days_per_week", "days_per_week_range", "race_option"} & set(a)
    assert a["bedtime"] == "22:30" and a["zip"] == "60614" and a["devices"] == ["oura"]


def test_reset_leaves_onboarding_pending_so_it_starts_at_their_next_message(user, monkeypatch):
    from scripts import reset_onboarding
    db.set_onboarding(user.id, onboarding.DONE, at(8))
    monkeypatch.setattr(sys, "argv", ["reset_onboarding.py", "--user", str(user.id), "--yes"])
    reset_onboarding.main()
    assert onboarding.state(user) == onboarding.PENDING and onboarding.needs_start(user)


@pytest.mark.not_onboarded
def test_someone_never_set_up_starts_with_the_goal_in_their_first_message(coach, chat_model):
    person = users.get(db.add_user("881", "New"))
    reply = coach.handle_text(person, "I want to run a half marathon on 1st March in under 2:30hrs", at(9))
    a = db.profile_answers(person.id)
    assert (a["persona"], a["event_date"], a["target_time"]) == ("race", "2027-03-01", 150)
    assert onboarding.settings()["heads_up"] in reply.text
    assert "Got it: a half marathon, race on Mar 1, aiming for 2:30." in reply.text
    assert not chat_model.seen                                              # code only


@pytest.mark.not_onboarded
def test_a_first_message_that_is_a_log_is_logged_then_onboarding_starts(coach, chat_model):
    person = users.get(db.add_user("882", "New"))
    chat = Chat(coach, person, chat_model)
    reply = chat.send("had 2 eggs and toast", 9, 0, [call("log_food", text="2 eggs and toast", time_text=None),
                                                       say("Logged 2 eggs and toast: about 450 kcal.")])
    assert len(db.food_between(person.id, at(0), at(23))) == 1                # logged, never dropped
    assert reply.startswith("Logged") and onboarding.settings()["heads_up"] in reply
    assert reply.endswith("What are you here for?") and onboarding.state(person) == onboarding.ASKING


@pytest.mark.not_onboarded
def test_a_first_message_that_is_a_question_is_answered_then_onboarding_starts(coach, chat_model):
    person = users.get(db.add_user("883", "New"))
    reply = Chat(coach, person, chat_model).send("is coffee ok before a run", 9, 0,
                                                 [say("Yes, an hour before is fine for most people.")])
    assert reply.startswith("Yes, an hour before is fine") and reply.endswith("What are you here for?")


# --- 1.4 one reader for durations and dates ---------------------------------------------------------------------

def test_reads_their_words():
    """The six phrases from the Dec 5-6 chat (paraphrased around them), each read by the reader that owns it."""
    today = at(9).date()
    race = {"persona": "race", "goal": "half_marathon"}
    assert onboarding.extract_all("a half marathon in under 2:30hrs", race, today, seed=True)["target_time"] == 150
    assert onboarding.extract_all("Under 3hrs", race, today, changing=True)["target_time"] == 180
    assert onboarding.extract_all("sub 3", race, today)["target_time"] == 180
    assert onboarding._miles("13miles") == 13 and review.read_told("13miles a week")["weekly_km"] == 20.9
    assert onboarding._past("About 5weeks ago", today) == (today - timedelta(days=35)).isoformat()
    assert review.read_told("a half in 3:45, 5weeks ago", today)["race_date"] == \
        (today - timedelta(days=35)).isoformat()
    assert onboarding.extract_all("half marathon on 1st March", race, today)["event_date"] == f"{today.year + 1}-03-01"


@pytest.mark.parametrize("typed, minutes", [("2:30", 150), ("2:30hrs", 150), ("under 3hrs", 180), ("3 hours", 180),
                                            ("sub 3", 180), ("2.5 hours", 150), ("2h30", 150), ("3 hr 15", 195),
                                            ("1:55:30", 116), ("25:30", 26), ("sub 50", 50), ("45 min", 45)])
def test_read_duration(typed, minutes):
    assert read_duration(typed) == minutes


@pytest.mark.parametrize("typed", ["half marathon in 3 months", "13miles", "in bed by 10:30", "March 1"])
def test_read_duration_reads_no_time_where_there_is_none(typed):
    assert onboarding._target_time(typed) is None


def test_a_race_they_did_is_history_and_a_race_they_want_is_their_goal():
    today = at(9).date()
    done = review.read_told("I already do a half marathon in 3:45hrs", today)
    assert done == {"race_km": 21.1, "race_minutes": 225}
    assert onboarding._target_time("I already do a half marathon in 3:45hrs") is None
    assert review.read_told("I want to run a half in March", today) is None
    assert review.read_told("I ran a 10k on Nov 2 in 55 min", date(2026, 12, 8)) == \
        {"race_km": 10.0, "race_minutes": 55, "race_date": "2026-11-02"}


# --- 1.5 the model read: every seed, kept only in their words --------------------------------------------------

def test_every_seed_is_read_by_the_model_and_codes_values_win(words_read):
    person = onboarded_person()
    text = "I want to run the Riverside half on 1st March, under 2:30hrs"
    words_read.queue.append(words(goal_words="run the Riverside half", event_name="the Riverside half",
                                  event_date_text="1st March", target_time_text="under 2:45"))  # not their words
    onboarding.start_goal(person, text, at(9))
    a = db.profile_answers(person.id)
    assert words_read.calls == [text]                                      # change 1: always, not only on a miss
    assert a["event_name"] == "the Riverside half" and a["target_time"] == 150     # code's 2:30 wins


def test_the_model_fills_what_code_did_not_read_and_nothing_outside_their_words(words_read):
    person = onboarded_person()
    text = "signing up for the Lakeshore half on Mar 7, Sundays suit the long one best"
    words_read.queue.append(words(goal_words="signing up for the Lakeshore half", event_name="the Lakeshore half",
                                  long_day="Sundays", days_text="4 days a week", injuries_text="bad knee"))
    reply = onboarding.start_goal(person, text, at(9))
    a = db.profile_answers(person.id)
    assert a["persona"] == "race" and a["event_name"] == "the Lakeshore half"
    assert a["long_session_day"] == "sunday" and "long run on Sundays" in reply.text     # code didn't read it
    assert "days_per_week" not in a and onboarding.TOLD_LIMITS not in a     # "4 days a week", "bad knee": not said


def test_an_unclear_typed_answer_is_read_by_the_model_and_kept_only_in_their_words(coach, words_read):
    person = onboarded_person()
    onboarding.start_goal(person, "I want to run a half marathon", at(9))
    words_read.queue.append(words(event_date_text="Mar 13"))                # not in their message
    reply = coach.handle_text(person, "Saturday before St Patrick's", at(9, 1))
    assert words_read.calls[-1] == "Saturday before St Patrick's"
    assert "event_date" not in db.profile_answers(person.id) and reply.text.startswith(onboarding.AGAIN)


# --- 1.6 a second value is saved and said -------------------------------------------------------------------------

def test_a_second_target_time_is_saved_and_said(coach):
    person = onboarded_person()
    onboarding.start_goal(person, "I want to run a half marathon on Feb 15 2027 in under 2:30hrs", at(9))
    reply = coach.handle_text(person, "Under 3hrs", at(9, 1))
    assert reply.text.startswith("Changed: aiming for 3:00 (was 2:30).")
    assert db.profile_answers(person.id)["target_time"] == 180
    assert reply.text.endswith("How many days a week can you train?")       # then the open question again


# --- 1.7 how much they run, when the data has none ------------------------------------------------------------

def test_no_runs_recorded_asks_how_much_they_run(coach, no_runs):
    person = onboarded_person()
    reply = onboarding.start_goal(person, GOAL, at(9))
    for press in ("3–4", "45 min", "Saturday"):
        reply = coach.handle_text(person, press, at(9, 1))
    assert reply.text.endswith("How much are you running these days?")
    assert labels(reply) == ["Not yet", "Under 5 mi a week", "5–10 mi", "10–20 mi", "20+ mi"]
    reply = coach.handle_text(person, "10–20 mi", at(9, 5))
    assert reply.text.endswith("Your longest run in the last month?") and not re.search(r"\d+ of \d+", reply.text)
    coach.handle_text(person, "Under 3 mi", at(9, 6))
    told = db.profile_answers(person.id)["told_history"]
    assert told["weekly_km"] == round(10 * 1.609344, 1) and told["longest_km"] == round(2 * 1.609344, 1)


def test_a_typed_number_wins_over_the_buttons_bottom(coach, no_runs):
    person = onboarded_person()
    onboarding.start_goal(person, GOAL, at(9))
    for press in ("3–4", "45 min", "Saturday"):
        coach.handle_text(person, press, at(9, 1))
    coach.handle_text(person, "about 7 miles", at(9, 5))
    assert db.profile_answers(person.id)["running_now"] == 7


def test_under_a_mile_a_run_is_asked_once(coach, no_runs):
    person = onboarded_person()
    onboarding.start_goal(person, GOAL, at(9))
    for press in ("5–6", "No", "45 min", "Saturday"):
        coach.handle_text(person, press, at(9, 1))
    reply = coach.handle_text(person, "Under 5 mi a week", at(9, 5))           # 3 mi over 6 days
    assert reply.text.endswith("Your longest run in the last month?")
    reply = coach.handle_text(person, "Under 3 mi", at(9, 6))
    assert reply.text.endswith("That's under a mile a run. Is 3 mi a week right?")
    assert labels(reply) == ["Yes", "It's more"]
    reply = coach.handle_text(person, "It's more", at(9, 7))
    assert reply.text.endswith("How much are you running these days?")        # asked again, never the check
    reply = coach.handle_text(person, "10–20 mi", at(9, 8))
    assert "under a mile" not in reply.text


def test_a_told_race_predicts_the_finish_while_its_recent_and_isnt_the_long_run_base_after_30_days():
    """A dated race: its age decides (12 weeks for the prediction, 30 days for the long-run base)."""
    today = date(2026, 12, 8)
    recent = {"race_km": 21.1, "race_minutes": 225, "race_date": "2026-11-03"}
    assert review.told_race_run(recent, today) == {"minutes": 225.0, "distance_km": 21.1, "told": True}
    assert review.told_race_run({**recent, "race_date": "2026-08-01"}, today) is None      # over 12 weeks
    assert review.told_level(recent, today) == "some"
    assert review.race_not_base_line(recent, today) == ("You finished a half 5 weeks ago, so the distance isn't new. "
                                                        "Your long run restarts from what you've done this month.")
    assert review.race_not_base_line({**recent, "race_date": "2026-11-20"}, today) is None
    assert review.told_history(recent) is None                              # a race is never their weekly base


# --- 1.8 the review explains its numbers ------------------------------------------------------------------------

def test_the_review_says_what_the_weeks_needed_are_made_of():
    race = {"date": "Sun Mar 1", "weeks_left": 12, "weeks_needed": 19, "fits": False, "earliest": "Sun Apr 19",
            "build_weeks": 7, "recovery_weeks": 0, "program_weeks": 12, "from_mi": 5}
    text = review.code_text({"data": {"no_runs": False, "runs": 4, "weekly_mi": 5.0, "longest_mi": 3.0},
                             "persona": "race", "race": race})
    assert "building up safely from where you are takes 19: 7 build-up weeks from about 5 mi a week, then the " \
           "12-week program." in text
    assert review.breakdown({**race, "build_weeks": 0}) == ""
    assert review.run_time(160) == "about 2 h 40" and review.run_time(48) == "about 50 min"


# --- T1's lines, typed while a question is open ----------------------------------------------------------------

def test_their_running_said_mid_questions_is_history_not_an_answer(coach):
    person = onboarded_person()
    onboarding.start_goal(person, "I want to run a half marathon on Feb 15 2027", at(9))
    reply = coach.handle_text(person, "I already do a half marathon in 3:45hrs", at(9, 1))
    a = db.profile_answers(person.id)
    assert "days_per_week" not in a                                  # "3:45" is not 3 days a week
    assert a["told_history"]["race_km"] == 21.1 and a["told_history"]["race_minutes"] == 225
    assert reply.text.startswith("Got it: a half marathon in 3:45 already done.")
    assert reply.text.endswith("When was that?")                     # no date: asked once, right away
    assert labels(reply) == ["In the last 3 months", "Longer ago"]
    reply = coach.handle_text(person, "13miles", at(9, 2))             # its distance again: nothing new
    assert reply.text.endswith("When was that?")
    reply = coach.handle_text(person, "About 5weeks ago", at(9, 3))
    assert db.profile_answers(person.id)["told_history"]["race_date"] == (at(9).date() - timedelta(days=35)).isoformat()
    assert reply.text.startswith("Got it: that race was 5 weeks ago.")
    assert reply.text.endswith("How many days a week can you train?")
    assert "days_per_week" not in db.profile_answers(person.id)


# --- a told race with no date is not recent (2026-12-08) ---------------------------------------------------------

def test_a_told_race_with_no_date_never_feeds_the_prediction_unless_they_say_its_recent():
    today = date(2026, 12, 8)
    undated = {"race_km": 21.1, "race_minutes": 225}
    assert review.told_race_run(undated, today) is None and review.told_level(undated, today) is None
    assert review.told_race_run({**undated, "race_recent": False}, today) is None
    assert review.told_race_run({**undated, "race_recent": True}, today) == {"minutes": 225.0, "distance_km": 21.1,
                                                                            "told": True}
    assert review.told_level({**undated, "race_recent": True}, today) == "some"
    assert review.told_race_run({**undated, "race_date": "2026-09-01"}, today) is None    # 14 weeks: a date decides
    assert onboarding._race_when_words("3 months ago", today) == "older"
    assert onboarding._race_when_words("2 months ago", today) == "recent"
    assert onboarding._race_when_words("last year", today) == "older"
    assert onboarding._race_when_words("5weeks ago", today) == "2026-11-03"


@pytest.mark.parametrize("press, recent", [("In the last 3 months", True), ("Longer ago", False)])
def test_when_was_that_is_asked_once_and_only_a_recent_race_predicts(coach, press, recent):
    person = onboarded_person()
    reply = onboarding.start_goal(person, "I want to run a half marathon on Feb 15 2027. I did a half in 3:45 before",
                                  at(9))
    assert reply.text.endswith("When was that?")
    assert labels(reply) == ["In the last 3 months", "Longer ago"]
    reply = coach.handle_text(person, press, at(9, 1))
    told = db.profile_answers(person.id)["told_history"]
    assert told["race_recent"] is recent
    assert reply.text.endswith("How many days a week can you train?")
    from modules.goals import service
    assert bool(service.told_runs(person, at(9).date())) is recent
    reply = coach.handle_text(person, "I ran a half in 3:45", at(9, 2))     # the same race again: not asked twice
    assert "When was that?" not in reply.text


def test_when_was_that_at_the_review_then_the_review_again(coach):
    person = onboarded_person()
    reply = onboarding.start_goal(person, GOAL, at(9))
    for press in ("3–4", "45 min", "Saturday", "5–10 mi", "3–5 mi"):
        reply = coach.handle_text(person, press, at(9, 1))
    assert onboarding.state(person) == onboarding.REVIEW, reply.text
    reply = coach.handle_text(person, "I'm not new, I ran a half marathon in 2:10", at(9, 5))
    assert reply.text.endswith("When was that?") and labels(reply) == ["In the last 3 months", "Longer ago"]
    reply = coach.handle_text(person, "Longer ago", at(9, 6))
    assert reply.text.startswith("Got it: longer ago")
    assert onboarding.LOOKS_RIGHT in labels(reply) or onboarding.CHANGE in labels(reply)   # the review again
    assert onboarding.state(person) == onboarding.REVIEW
    assert not service_told(person)                                 # not recent: no prediction from it


def test_when_was_that_for_a_race_alone_at_the_review_then_how_much_they_run(coach, monkeypatch):
    person = onboarded_person()
    monkeypatch.setattr(onboarding, "_runs_lately", lambda user: [{"day": "2026-12-01"}])    # runs recorded
    onboarding.start_goal(person, GOAL, at(9))
    for press in ("5–6", "No", "45 min", "Saturday"):
        coach.handle_text(person, press, at(9, 1))
    db.set_onboarding(person.id, onboarding.REVIEW, at(9, 4))
    reply = coach.handle_text(person, "I ran a half marathon in 2:10", at(9, 5))
    assert reply.text.endswith("When was that?")
    reply = coach.handle_text(person, "In the last 3 months", at(9, 6))
    assert reply.text == "Got it: in the last 3 months.\n\n" + review.ASK_CURRENT   # the race alone
    assert onboarding.state(person) == onboarding.REVIEW and service_told(person)


def service_told(person) -> list:
    from modules.goals import service
    return service.told_runs(person, at(9).date())


@live
def test_live_the_model_reads_a_goal_sentence_in_their_words():
    """1.5 live: the parse job copies parts of their message; code converts and keeps only what's in it."""
    from core import onboarding_words
    person = users.get(db.add_user("884", "Live"))
    text = "signing up for the Lakeshore half on the 1st of March, hoping to finish in under 2:15hrs"
    found = onboarding_words.to_answers(onboarding_words.read(person, text), text, at(9).date(), "race")
    assert found["answers"].get("target_time") == 135 and found["answers"].get("event_date", "").endswith("-03-01")
    assert "lakeshore" in (found.get("event_name") or "").lower()
