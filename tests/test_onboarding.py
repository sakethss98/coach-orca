"""Onboarding v2 (Fix pass 1, 3.4; reworked 2026-12-03; core/onboarding.py, config/onboarding.yaml): one question at a
time with a counter and buttons, typed replies read against every question still to come, a calendar for the race
date, ticks in place, and the coach's plan at the end (never without a goal)."""
import re
from datetime import UTC, date, datetime, timedelta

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
    """The ZIP's time zone lookup answers (Chicago) unless a test says otherwise; the plan's wording is code's."""
    from core import places
    monkeypatch.setattr(places, "timezone_for", lambda z: "America/Chicago")
    monkeypatch.setattr(onboarding, "_worded", lambda text, facts: text)


@pytest.fixture
def runs(patch_oura):
    """A few weeks of runs (like the goal tests), so a program has a pace and an entry week."""
    from evals.setups import history, novice_runs
    history(patch_oura(), at(9).date(), novice_runs())


# Every step answered by pressing buttons (a list = presses in a row on one message).
PRESSES = {"goal": "Both: hybrid", "event_date": "No date yet", "level": "3–4", "days_per_week": "4",
           "minutes_per_session": "60 min", "long_session_day": "Saturday", "places": ["Gym", "Outdoors", "Done"],
           "zip": "60614", "work": "Mon–Fri 9–5", "wake_time": "6:30am", "bedtime": "10:30pm",
           "preferred_time": "Morning", "notes": "Nothing", "devices": ["Oura", "Done"], "consent": "I agree"}


def newcomer(coach, minute=0) -> tuple:
    person = users.get(db.add_user("777", "New"))
    reply = coach.handle_command(person, "start", at(9, minute), args="INVITE1")
    return person, reply


def key_of(reply: Reply) -> str:
    return next(s["key"] for s in onboarding.steps() if reply.text.endswith(s["ask"].strip()))


def labels(reply: Reply) -> list[str]:
    return [b.label for b in reply.buttons]


def at_plan(reply) -> bool:
    return bool(reply.buttons) and onboarding.CHANGE in labels(reply) and not reply.text.endswith("OK?")


def through(coach, person, reply, presses, hour=9):
    """Answer until the plan message; returns (the plan message, the keys asked in order)."""
    asked, n = [], 0
    while not at_plan(reply):
        key = key_of(reply)
        asked.append(key)
        for press in presses[key] if isinstance(presses[key], list) else [presses[key]]:
            n += 1
            reply = coach.handle_text(person, press, at(hour, n))
    return reply, asked


def test_a_new_person_gets_one_question_with_a_counter_and_buttons(coach):
    _, reply = newcomer(coach)
    assert reply.text.startswith(START) and reply.text.endswith("1 of 15\nWhat are you training for?")
    assert labels(reply) == ["Half marathon", "Get stronger", "Both: hybrid", "Something else"]


def test_buttons_all_the_way_through_then_the_plan_and_settings(coach, runs):
    from modules.goals import service
    person, reply = newcomer(coach)
    plan, asked = through(coach, person, reply, PRESSES)
    assert len(asked) == len(set(asked)) == len(PRESSES)                      # every step once, none twice
    assert "caffeine_tips" not in asked and "ask_before_changes" not in asked    # not asked: defaults, said in a line
    assert labels(plan)[:2] == [onboarding.LOOKS_RIGHT, onboarding.CHANGE]
    assert plan.text.splitlines()[0] == "Mornings before work, long run Saturdays, plus strength."
    assert onboarding.DEFAULTS_LINE in plan.text
    done = coach.handle_text(person, onboarding.LOOKS_RIGHT, at(10))
    assert done.text.startswith("Your plan is set up.") and service.active(person)       # the program is live
    person = users.get(person.id)
    rules = person.goals()
    assert rules["schedule"]["bedtime"] == "22:30" and rules["schedule"]["workdays"] == ["mon", "tue", "wed", "thu", "fri"]
    assert rules["schedule"]["work_hours"] == "09:00-17:00"
    assert rules["caffeine_tips"] is True and person.wearable == "oura" and person.ask_before_changes
    a = db.profile_answers(person.id)
    assert (a["zip"], a["equipment"], a["run_surface"], a["limits"], a["diet"]) == ("60614", "gym", "outdoors",
                                                                                     "none", "none")


# --- the closing message: the plan in numbers, from the program -----------------------------------------------------

def test_hybrid_on_5_days_of_45_min_lifts_get_their_own_days(coach, runs):
    """Their profile (2026-12-03): hybrid, 5 days, 45 min, long run Saturday -> each week 3 runs (the long one
    included) and 2 lifts on days of their own; a run and a lift share a day only when both fit 45 min; no
    lower-body lift the day before the long run or a hard run; no "longer sessions" offer."""
    from modules.goals import service
    person, reply = newcomer(coach)
    plan, _ = through(coach, person, reply, {**PRESSES, "days_per_week": "5", "minutes_per_session": "45 min",
                                             "long_session_day": "Saturday"})
    assert labels(plan) == [onboarding.LOOKS_RIGHT, onboarding.CHANGE], plan.text       # no session-length offer
    assert "Strength:" not in plan.text and " strength sessions." in plan.text
    goal = db.current_goal(person.id)
    days, p, short = service.planned_days(person, goal, at(9).date(), at(9), True)
    t = service.library.load(goal["template"])
    full = [w for w in sorted({d["week"] for d in days}) if days[0]["phase"] in ("base", "build")][:4]
    for w in full:
        week = [d for d in days if d["week"] == w]
        runs_ = [d for d in week if any(x["discipline"] == "run" for x in d["sessions"])]
        lifts = [d for d in week if any(x["discipline"] == "strength" for x in d["sessions"])]
        assert len(runs_) == 3 and any(d["anchor"] for d in runs_), (w, week)
        assert len(lifts) == 2 and sum(1 for d in week if d["sessions"]) == 5, (w, week)
        for d in lifts:                         # a stacked lift fits their 45 min with the run
            mins = sum(service.messages.minutes_of(x, t, p) or 0 for x in d["sessions"])
            assert len(d["sessions"]) == 1 or mins <= 45 * 1.05
        anchor = next(d["date"] for d in week if d["anchor"])
        before_long = [d for d in week if d["date"] == anchor - timedelta(days=1)]
        assert not any(x["type"] == "lower" for d in before_long for x in d["sessions"])
    assert not short


def test_a_dated_race_shows_the_plan_in_numbers_from_the_program(coach, runs):
    from modules.goals import service
    person, reply = newcomer(coach)
    race = at(9).date() + timedelta(days=120)
    plan, _ = through(coach, person, reply, {**PRESSES, "event_date": race.isoformat(), "goal": "Both: hybrid",
                                             "notes": "vegetarian"})
    goal = db.current_goal(person.id)
    days, _, _ = service.planned_days(person, goal, at(9).date(), at(9), True)
    t = service.library.load(goal["template"])
    sessions = [x for d in days for x in d["sessions"] if not t.session_type(x["discipline"], x["type"]).event]
    counts = (sum(1 for d in days if any(not t.session_type(x["discipline"], x["type"]).event for x in d["sessions"])),
              sum(1 for x in sessions if x["discipline"] == "run"),
              sum(1 for x in sessions if t.session_type(x["discipline"], x["type"]).long),
              sum(1 for x in sessions if x["discipline"] == "strength"))
    assert (f"Race day is {race:%a %b} {race.day}, 120 days from now. We're aiming for about {counts[0]} training days: "
            f"roughly {counts[1]} runs ({counts[2]} of them long)"
            + (f" and {counts[3]} strength sessions." if counts[3] else ".")) in plan.text
    lines = plan.text.splitlines()
    block = lines[lines.index("```") + 1:len(lines) - 1 - lines[::-1].index("```")]    # the next 3 days, in place
    heads = [x for x in block if " · " in x]
    assert [h.split(" · ")[1] for h in heads] == ["today", "planned", "planned"]       # of week 1 (item 6)
    assert all(len(x) <= 30 for x in block) and lines.index("```") > 1                 # the totals line stays above
    assert lines[len(lines) - lines[::-1].index("```")] == onboarding.CLOSE
    assert db.current_goal(person.id)["status"] == "proposed"                     # live only after Looks right
    from core import memory
    assert [f["text"] for f in memory.facts(person)] == ["Vegetarian"]            # their diet is a saved fact
    coach.handle_text(person, onboarding.LOOKS_RIGHT, at(10))
    assert service.active(person)[0]["event_date"] == race.isoformat()            # FP1-17: the goal is saved


def test_no_race_date_still_makes_a_program_and_shows_four_weeks(coach, runs):
    from modules.goals import service
    person, reply = newcomer(coach)
    plan, _ = through(coach, person, reply, {**PRESSES, "goal": "Half marathon"})
    assert "No race date yet, so here are your first 4 weeks:" in plan.text
    assert [line.split(":")[0] for line in plan.text.splitlines() if line.startswith("Week ") and ":" in line
            and line != "Week 1:"] == ["Week 1", "Week 2", "Week 3", "Week 4"]
    assert onboarding.CLOSE_NO_DATE in plan.text
    coach.handle_text(person, onboarding.LOOKS_RIGHT, at(10))
    assert service.active(person)                                                  # never finished without a goal


def test_the_counter_doesnt_jump_and_drops_the_race_questions_for_strength(coach):
    person, reply = newcomer(coach)
    assert "1 of 15\n" in reply.text
    assert "2 of 15\n" in coach.handle_text(person, "Half marathon", at(9, 1)).text
    db.clear_profile(person.id)
    db.set_onboarding(person.id, onboarding.ASKING, at(9, 2))
    strength = coach.handle_text(person, "Get stronger", at(9, 3))
    assert key_of(strength) == "level" and "2 of 13\n" in strength.text       # no race date or long-run day


def test_getting_stronger_gets_weekly_targets_and_a_goal(coach):
    person, reply = newcomer(coach)
    plan, _ = through(coach, person, reply, {**PRESSES, "goal": "Get stronger"})
    assert "the target is 4 strength sessions a week, about 60 min each" in plan.text
    assert db.confirmed_direction_rules(person.id)["strength_sessions_per_week"] == 4


def test_a_race_too_soon_says_whats_missing_and_a_change_rebuilds_it(coach, runs):
    person, reply = newcomer(coach)
    soon = at(9).date() + timedelta(days=10)
    plan, _ = through(coach, person, reply, {**PRESSES, "event_date": soon.isoformat()})
    assert labels(plan)[-1] == onboarding.CHANGE and plan.text.endswith(onboarding.CHANGE_ASK)   # no Looks right
    assert "Looks right" not in plan.text
    m = re.search(r"The earliest date that fits is \w+ (\w+ \d+)\.", plan.text)
    assert m and labels(plan)[0] == f"Race on {m.group(1)}"                       # one tap takes it
    again = coach.handle_text(person, onboarding.LOOKS_RIGHT, at(9, 59))       # nothing to accept: what's missing
    assert labels(again)[-1] == onboarding.CHANGE and onboarding.LOOKS_RIGHT not in labels(again)
    later = at(9).date() + timedelta(days=150)
    rebuilt = coach.handle_text(person, f"race {later:%b} {later.day}", at(10))
    assert rebuilt.text.startswith(f"Changed: race on {later:%b} {later.day}.")
    assert labels(rebuilt)[:2] == [onboarding.LOOKS_RIGHT, onboarding.CHANGE]


def test_midweek_runs_longer_than_their_time_are_capped_and_said(coach, runs):
    """45-min sessions (their live answer): the novice plan's 5-mile midweek runs take about 52 min at their pace, so
    they're capped at 45 min (lower load only); the long run isn't; the plan says so in one line."""
    from modules.goals import service
    person, reply = newcomer(coach)
    plan, _ = through(coach, person, reply, {**PRESSES, "minutes_per_session": "45 min"})
    assert labels(plan) == [onboarding.LOOKS_RIGHT, onboarding.CHANGE]
    assert "Midweek runs are capped at your 45 min; the long run builds as planned." in plan.text
    goal = db.current_goal(person.id)
    days, p, _ = service.planned_days(person, goal, at(9).date(), at(9), True)
    t = service.library.load(goal["template"])
    capped = [x for d in days for x in d["sessions"] if x.get("capped_from")]
    assert capped and all(not d["anchor"] for d in days for x in d["sessions"] if x.get("capped_from"))
    assert all(service.messages.minutes_of(x, t, p) <= 45 for x in capped)


def test_change_something_takes_typed_edits_and_rebuilds_the_plan(coach, runs):
    person, reply = newcomer(coach)
    plan, _ = through(coach, person, reply, PRESSES)
    assert coach.handle_text(person, onboarding.CHANGE, at(10)).text == onboarding.CHANGE_ASK
    changed = coach.handle_text(person, "long run Sunday", at(10, 1))
    assert changed.text.startswith("Changed: long run on Sundays.") and "long run Sundays" in changed.text
    assert labels(changed)[:2] == [onboarding.LOOKS_RIGHT, onboarding.CHANGE]
    later = coach.handle_text(person, "bedtime 10", at(10, 2))
    assert later.text.startswith("Changed: bed around 10:00pm.")
    assert users.get(person.id).goals()["schedule"]["bedtime"] == "22:00"


# --- the race date: a calendar ------------------------------------------------------------------------------------

def test_the_race_date_is_a_calendar_with_months_in_place_and_no_past_days(coach):
    person, reply = newcomer(coach)
    asked = coach.handle_text(person, "Half marathon", at(9, 1))
    assert key_of(asked) == "event_date"
    today = at(9).date()
    nav = [b for b in asked.buttons if b.row == "nav"]
    assert [b.label for b in nav] == ["·", f"{today:%B %Y}", "›"]                  # no going back before this month
    past = [b for b in asked.buttons if b.row.startswith("w") and b.label == str(today.day)]
    assert not past                                                               # today and earlier can't be picked
    assert labels(asked)[-1] == "No date yet"
    nxt = coach.handle_text(person, nav[2].data, at(9, 2))
    month = date(today.year + today.month // 12, today.month % 12 + 1, 1)
    assert nxt.edit and [b.label for b in nxt.buttons if b.row == "nav"][1] == f"{month:%B %Y}"
    pick = next(b for b in nxt.buttons if b.row.startswith("w") and b.label == "15")
    saved = coach.handle_text(person, pick.data, at(9, 3))
    assert db.profile_answers(person.id)["event_date"] == month.replace(day=15).isoformat()
    assert key_of(saved) == "level" and not saved.edit


def test_a_typed_race_date_works_too(coach):
    person, _ = newcomer(coach)
    coach.handle_text(person, "Half marathon", at(9, 1))
    coach.handle_text(person, "Mar 1", at(9, 2))
    assert db.profile_answers(person.id)["event_date"].endswith("-03-01")


# --- typed answers: read against every question still to come -----------------------------------------------------

def test_5_days_a_week_to_how_often_do_you_train_now_works(coach):
    person, _ = newcomer(coach)
    for text in ("Half marathon", "No date yet"):
        reply = coach.handle_text(person, text, at(9, 1))
    assert key_of(reply) == "level"
    got = coach.handle_text(person, "5 days a week", at(9, 2))
    assert got.text.startswith("Got it: ") and "5 days a week" in got.text.splitlines()[0]
    a = db.profile_answers(person.id)
    assert (a["level"], a["days_per_week"]) == ("regular_5", 5) and key_of(got) == "recent_race"   # 5+: a race lately?


def test_one_typed_reply_fills_every_question_it_answers(coach):
    person, _ = newcomer(coach)
    for text in ("Half marathon", "No date yet", "3–4"):
        reply = coach.handle_text(person, text, at(9, 1))
    assert key_of(reply) == "days_per_week"
    got = coach.handle_text(person, "4 days, long run on Sundays, I'm up at 6 and in bed by 10:30, vegetarian",
                            at(9, 2))
    assert got.text.splitlines()[0] == ("Got it: 4 days a week, long run on Sundays, bed around 10:30pm, up at "
                                        "6:00am, vegetarian.")
    a = db.profile_answers(person.id)
    assert (a["days_per_week"], a["long_session_day"], a["wake_time"], a["bedtime"], a["diet"]) == \
        (4, "sunday", "06:00", "22:30", "vegetarian")
    assert key_of(got) == "minutes_per_session"                                     # the rest are skipped later
    nxt = coach.handle_text(person, "45 min", at(9, 3))
    assert key_of(nxt) == "places"


def test_typed_answers_are_read_by_code(coach):
    person, reply = newcomer(coach)
    typed = {"goal": "run a half in the spring", "event_date": "Mar 1", "level": "twice a week",
             "days_per_week": "5", "minutes_per_session": "an hour", "long_session_day": "sat",
             "places": "gym and outdoors", "zip": "10001", "work": "Sun–Thu 8–4", "wake_time": "6",
             "bedtime": "around 11", "preferred_time": "evening", "notes": "bad left knee, and I'm vegan"}
    for n, (key, text) in enumerate(typed.items()):
        assert key_of(reply) == key, (key, reply.text)
        reply = coach.handle_text(person, text, at(9, 1 + n))
    a = db.profile_answers(person.id)
    assert (a["goal"], a["level"], a["days_per_week"], a["minutes_per_session"]) == ("half_marathon", "some", 5, 60)
    assert (a["work_hours"], a["workdays"], a["wake_time"], a["bedtime"]) == \
        ("08:00-16:00", ["sun", "mon", "tue", "wed", "thu"], "06:00", "23:00")
    assert (a["equipment"], a["run_surface"], a["limits"], a["diet"]) == ("gym", "outdoors", "bad left knee", "vegan")
    assert a["event_date"].endswith("-03-01")


def test_an_unclear_answer_is_asked_once_more_then_skipped_with_a_default(coach):
    person, reply = newcomer(coach)
    for text in ("Half marathon", "No date yet", "3–4"):
        reply = coach.handle_text(person, text, at(9, 1))
    assert key_of(reply) == "days_per_week"
    again = coach.handle_text(person, "lots", at(9, 2))
    assert again.text.startswith(onboarding.AGAIN) and key_of(again) == "days_per_week"
    moved = coach.handle_text(person, "dunno", at(9, 3))
    assert moved.text.startswith("No problem") and key_of(moved) == "minutes_per_session"
    assert db.profile_answers(person.id)["days_per_week"] == 5                   # the default


def test_a_zip_that_isnt_one_is_asked_again(coach):
    person, reply = newcomer(coach)
    for text in ("Get stronger", "3–4", "3", "30 min", "Gym", "Done"):
        reply = coach.handle_text(person, text, at(9, 1))
    assert key_of(reply) == "zip"
    again = coach.handle_text(person, "1234", at(9, 2))
    assert again.text.startswith(onboarding.AGAIN) and key_of(again) == "zip"
    assert key_of(coach.handle_text(person, "94110", at(9, 3))) == "work"


def test_just_give_me_the_plan_fills_the_rest_in_one_line(coach, runs):
    person, reply = newcomer(coach)
    for text in ("Half marathon", "No date yet"):
        reply = coach.handle_text(person, text, at(9, 1))
    skipped = coach.handle_text(person, "just give me the plan", at(9, 2))
    assert skipped.text.startswith("I'll assume 5 days a week, 60 min.") and key_of(skipped) == "zip"
    after_zip = coach.handle_text(person, "60614", at(9, 3))
    assert key_of(after_zip) == "consent"                                        # the one step that must be asked
    plan = coach.handle_text(person, "I agree", at(9, 4))
    assert labels(plan)[:2] == [onboarding.LOOKS_RIGHT, onboarding.CHANGE]
    assert db.profile_answers(person.id)["bedtime"] == "23:00"


def test_it_resumes_where_it_stopped_and_never_asks_twice(coach):
    from langgraph.checkpoint.memory import InMemorySaver
    from core.coach import Coach
    person, reply = newcomer(coach)
    for text in ("Get stronger", "3–4"):
        reply = coach.handle_text(person, text, at(9, 1))
    later = Coach(InMemorySaver(), use_fixtures=True)                           # a restart in between
    resumed = later.handle_command(person, "start", at(18))
    assert key_of(resumed) == "days_per_week" == key_of(reply)


def test_a_message_that_isnt_an_answer_goes_to_the_agent_and_the_question_follows(coach, chat_model):
    from tests.conftest import say
    person, reply = newcomer(coach)
    reply = coach.handle_text(person, "Get stronger", at(9, 1))
    chat_model.script = [say("About 10 g of protein.")]
    answered = coach.handle_text(person, "what's left to eat today", at(9, 2))
    assert answered.text.startswith("About 10 g of protein.") and answered.text.endswith(reply.text)
    assert labels(answered) == labels(reply) and "level" not in db.profile_answers(person.id)


@pytest.mark.parametrize("args", ["", "SOMECODE"])
def test_people_already_using_the_coach_are_not_asked_again(coach, user, args):
    reply = coach.handle_command(user, "start", at(9), args=args)
    assert reply.text == START and onboarding.state(user) is None


def test_the_zip_sets_their_time_zone(coach, monkeypatch):
    import json
    from pathlib import Path
    from core import places, weather
    monkeypatch.setattr(places, "timezone_for", REAL_TZ)
    points = json.loads((Path(__file__).parent / "data" / "nws" / "points.json").read_text())
    points["properties"]["timeZone"] = "America/Denver"
    monkeypatch.setattr(weather, "_get", lambda url: points)
    person, reply = newcomer(coach)
    for text in ("Get stronger", "3–4", "3", "30 min", "Gym", "Done"):
        reply = coach.handle_text(person, text, at(9, 1))
    coach.handle_text(person, "80202", at(9, 2))
    assert users.get(person.id).tz.key == "America/Denver"


def test_when_the_time_zone_lookup_fails_twice_it_asks_with_buttons(coach, monkeypatch):
    from core import places
    calls = []
    monkeypatch.setattr(places, "timezone_for", lambda z: calls.append(z))          # the lookup fails every time
    person, reply = newcomer(coach)
    for text in ("Get stronger", "3–4", "3", "30 min", "Gym", "Done"):
        reply = coach.handle_text(person, text, at(9, 1))
    asked = coach.handle_text(person, "60614", at(9, 2))
    assert len(calls) == 2 and key_of(asked) == "time_zone"                          # one retry, then ask
    assert labels(asked) == ["Central", "Eastern", "Mountain", "Pacific", "Other"]
    other = coach.handle_text(person, "Other", at(9, 3))
    assert key_of(other) == "time_zone_other"
    coach.handle_text(person, "Arizona", at(9, 4))
    assert users.get(person.id).tz.key == "America/Phoenix"


def test_the_admin_can_run_onboarding_again_for_one_person(coach, user):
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


# --- several answers on one message: ticked in place -------------------------------------------------------------

def to_devices(coach):
    person, reply = newcomer(coach)
    for text in ("Get stronger", "just give me the plan", "60614"):
        reply = coach.handle_text(person, text, at(9, 1))
    db.set_profile(person.id, "_defaults", None)
    with db.connect() as conn:
        conn.execute("DELETE FROM profile WHERE user_id = ? AND key IN ('devices', 'consent')", (person.id,))
    return person


def test_devices_tick_in_place_with_done_on_its_own_row(coach):
    person = to_devices(coach)
    asked = onboarding.ask(onboarding.step_of("devices"), "", person)
    assert asked.text.endswith("What do you wear or use to track sleep and workouts?\nTap all that apply, then Done.")
    assert labels(asked) == ["Oura", "Whoop", "Apple Watch", "Garmin", "Fitbit/Pixel", "None", "Done"]
    assert [b.row for b in asked.buttons].count("done") == 1 and asked.buttons[-1].row == "done"
    ticked = coach.handle_text(person, "Oura", at(9, 5))
    assert ticked.edit and labels(ticked)[:2] == ["✓ Oura", "Whoop"]                # the same message, ticked
    both = coach.handle_text(person, "Garmin", at(9, 6))
    assert "✓ Garmin" in labels(both) and "✓ Oura" in labels(both)
    untick = coach.handle_text(person, "Oura", at(9, 7))
    assert labels(untick)[0] == "Oura" and "✓ Garmin" in labels(untick)
    coach.handle_text(person, "Oura", at(9, 8))
    done = coach.handle_text(person, "Done", at(9, 9))
    assert not done.edit and key_of(done) == "consent"
    person = users.get(person.id)
    assert person.goals()["devices"] == ["garmin", "oura"] and person.wearable == "oura"


def test_garmin_alone_means_workouts_from_chat(coach):
    person = to_devices(coach)
    coach.handle_text(person, "Garmin", at(9, 5))
    coach.handle_text(person, "Done", at(9, 6))
    person = users.get(person.id)
    assert person.goals()["devices"] == ["garmin"] and person.wearable == "none"
    from core import status
    assert "Devices picked: garmin 1." in status.build(datetime.now(UTC), [], datetime.now(UTC), {})   # demand


def test_apple_watch_is_set_up_after_looks_right_now_or_later(coach, monkeypatch):
    from core import public
    monkeypatch.setattr(public, "settings", lambda: {"base_url": "https://coach.example.org"})
    person = to_devices(coach)
    coach.handle_text(person, "Apple Watch", at(9, 5))
    consent = coach.handle_text(person, "Done", at(9, 6))
    assert "token" not in consent.text.lower()                                     # not during onboarding
    plan = coach.handle_text(person, "I agree", at(9, 7))
    apple = coach.handle_text(person, onboarding.LOOKS_RIGHT, at(9, 8))
    assert apple.text.endswith(onboarding.apple_ask()) and labels(apple) == ["Now", "Later"]
    now = coach.handle_text(person, "Now", at(9, 9))
    assert now.text.startswith("Your shortcut token")
    assert "Shortcut address: https://coach.example.org/ingest/apple" in now.text
    assert "Setup guide: https://coach.example.org/guide/apple" in now.text
    assert plan and onboarding.state(person) in (onboarding.STARTING, onboarding.DONE)


def test_apple_watch_later_says_how(coach):
    person = to_devices(coach)
    coach.handle_text(person, "Apple Watch", at(9, 5))
    coach.handle_text(person, "Done", at(9, 6))
    coach.handle_text(person, "I agree", at(9, 7))
    coach.handle_text(person, onboarding.LOOKS_RIGHT, at(9, 8))
    later = coach.handle_text(person, "Later", at(9, 9))
    assert later.text.startswith(onboarding.APPLE_LATER_TEXT)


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


def test_before_week_one_start_today_is_a_primer_never_hiit(coach, runs, monkeypatch):
    """The program's first session is days away and readiness says push (HIIT by the usual steer): today is easy."""
    from core import day_plan
    from modules.goals import service
    monkeypatch.setattr(day_plan, "_worded", lambda text, user: text)
    person, reply = newcomer(coach)
    through(coach, person, reply, {**PRESSES, "goal": "Half marathon"}, hour=11)
    offered = coach.handle_text(person, onboarding.LOOKS_RIGHT, at(11, 30))
    assert offered.text.endswith(onboarding.START_ASK) and service.before_week_one(person, at(11).date())
    started = coach.handle_text(person, onboarding.START_TODAY, at(11, 31))
    assert "HIIT" not in started.text and "-min primer at " in started.text, started.text
    assert "Today is a primer: wake up the muscles and joints so week 1 starts fresh, no fatigue." in started.text
    lines = started.text.splitlines()
    table = lines[lines.index("```") + 1:len(lines) - 1 - lines[::-1].index("```")]
    assert table[0].split() == ["Movement", "Dose"] and 5 <= len(table) <= 7 and all(len(x) <= 30 for x in table)


def test_a_new_runner_gets_build_up_weeks_counted_in_the_plan(coach):
    """Testers may be new runners: "Not yet" and nothing recorded -> easy build-up weeks from about a mile up to
    week 1's long run, counted in the plan; week 1 lines are the first build-up week's (short) runs."""
    from modules.goals import service
    person, reply = newcomer(coach)
    plan, _ = through(coach, person, reply, {**PRESSES, "goal": "Half marathon", "level": "Not yet",
                                             "devices": ["None"]})
    m = re.search(r"It starts with (\d+) easy build-up weeks that grow your long run from ([\d.]+ mi) to 4 mi", plan.text)
    assert m and int(m.group(1)) >= 3, plan.text
    goal = db.current_goal(person.id)
    days, _, _ = service.planned_days(person, goal, at(9).date(), at(9), True)
    assert [d["phase"] for d in days if d["sessions"]][0] == "build_up"
    coach.handle_text(person, onboarding.LOOKS_RIGHT, at(10))
    assert service.active(person)


# --- the experienced end: a recent race, their level, goals without a template -------------------------------------

def test_5_plus_days_asks_about_a_recent_race_and_starts_with_recovery_weeks(coach, runs):
    """A half marathon 2 weekends ago: about a week of easy running per 10 km, counted from the race date."""
    from modules.goals import service
    person, reply = newcomer(coach)
    presses = {**PRESSES, "goal": "Half marathon", "level": "5+", "recent_race": "Half marathon",
               "recent_race_date": "2 weekends ago", "days_per_week": "5"}
    plan, asked = through(coach, person, reply, presses)
    assert asked[asked.index("level") + 1:asked.index("level") + 3] == ["recent_race", "recent_race_date"]
    m = re.search(r"It starts with (\d) easy recovery weeks? after your race", plan.text)
    assert m, plan.text
    goal = db.current_goal(person.id)
    days, _, _ = service.planned_days(person, goal, at(9).date(), at(9), True)
    first = [d for d in days if d["sessions"]]
    assert first[0]["phase"] == "recovery"
    t = service.library.load(goal["template"])
    assert all(not (t.session_type(x["discipline"], x["type"]).long or t.session_type(x["discipline"], x["type"]).hard)
               for d in days if d["phase"] == "recovery" for x in d["sessions"])       # easy running, not zero
    assert any(x["discipline"] == "run" for d in days if d["phase"] == "recovery" for x in d["sessions"])


def test_a_race_they_mention_is_read_at_any_level(coach):
    person, _ = newcomer(coach)
    for text in ("Half marathon", "No date yet"):
        coach.handle_text(person, text, at(9, 1))
    got = coach.handle_text(person, "3–4 days, and I ran a marathon 2 weeks ago", at(9, 2))
    a = db.profile_answers(person.id)
    assert (a["level"], a["recent_race"]) == ("regular", 42.2)
    assert a["recent_race_date"] == (at(9).date() - timedelta(days=14)).isoformat()
    assert "a marathon lately" in got.text.splitlines()[0]


def test_recovery_is_a_week_per_10_km_from_the_race_date():
    from modules.goals.feasibility import recovery
    start = date(2026, 12, 7)
    assert len(recovery(42.2, start - timedelta(days=7), start)) == 3                # 4 weeks from the race
    assert len(recovery(21.1, start - timedelta(days=14), start)) == 0               # 2 weeks: already over
    assert len(recovery(10, start - timedelta(days=2), start)) == 1
    assert recovery(None, None, start) == [] and all(0 < f < 1 for f in recovery(42.2, start, start))


def test_a_marathon_has_no_template_yet_weekly_targets_from_their_level_and_a_note(coach):
    person, reply = newcomer(coach)
    plan, asked = through(coach, person, reply, {**PRESSES, "goal": "I want to run a marathon", "level": "3–4",
                                                 "long_session_day": "Sunday"})
    assert "event_date" in asked and "long_session_day" in asked                    # still a race: its date asked
    assert "A full program for a marathon is coming; I'll tell you when it's ready." in plan.text
    assert re.search(r"your weekly targets: 4 runs, about [\d.]+ mi in all, with a long run around [\d.]+ mi on "
                     r"Sundays", plan.text), plan.text
    assert labels(plan) == [onboarding.LOOKS_RIGHT, onboarding.CHANGE]
    coach.handle_text(person, onboarding.LOOKS_RIGHT, at(10))
    assert db.current_direction(person.id)["text"] == "a marathon"                       # never without a goal


def test_a_time_goal_is_kept(coach, runs):
    person, reply = newcomer(coach)
    reply = coach.handle_text(person, "half marathon under 1:50", at(9, 1))
    assert db.profile_answers(person.id)["target_time"] == 110 and key_of(reply) == "event_date"
    plan, _ = through(coach, person, reply, {**PRESSES, "goal": "Half marathon"})
    assert service_answers(person)["target_time"] == 110


def service_answers(person):
    from modules.goals import service
    return service.answers(db.current_goal(person.id))


# --- weekends are training days; their own days off ------------------------------------------------------------

def test_weekends_are_training_days_in_their_plan(coach, runs):
    """Their profile (hybrid, 5 days, 45 min, long run Saturday): Saturday and Sunday are training days every week
    (Sunday an upper-body lift: no leg load the day after the long run), rest days on weekdays."""
    from modules.goals import service
    person, reply = newcomer(coach)
    through(coach, person, reply, {**PRESSES, "days_per_week": "5", "minutes_per_session": "45 min"})
    goal = db.current_goal(person.id)
    days, _, _ = service.planned_days(person, goal, at(9).date(), at(9), True)
    weeks = [w for w in sorted({d["week"] for d in days}) if any(d["phase"] in ("base", "build") and d["week"] == w
                                                                   for d in days)]
    for w in weeks[1:5]:                                   # full weeks (the first may start mid-week)
        week = {d["date"].weekday(): d for d in days if d["week"] == w}
        assert week[5]["sessions"] and week[6]["sessions"], (w, week)
        assert all(x["type"] == "upper" or x["discipline"] == "cross" for x in week[6]["sessions"])
        assert all(not week[d]["sessions"] for d in range(7) if d not in (5, 6) and not week[d]["sessions"])


def test_sundays_off_typed_in_onboarding_is_saved_and_kept(coach, runs):
    from modules.goals import service
    person, _ = newcomer(coach)
    coach.handle_text(person, "Both: hybrid", at(9, 1))
    got = coach.handle_text(person, "no date yet, and I keep Sundays off", at(9, 2))
    assert users.get(person.id).goals()["rest_days"] == ["sunday"] and "Sundays off" in got.text
    reply = coach.handle_text(person, "No date yet", at(9, 3)) if key_of(got) == "event_date" else got
    through(coach, person, reply, PRESSES)
    days, _, _ = service.planned_days(person, db.current_goal(person.id), at(9).date(), at(9), True)
    assert not [d for d in days if d["date"].weekday() == 6 and d["sessions"] and not d["anchor"]]
