"""Onboarding v2 (Fix pass 1, 3.4; reworked 2026-12-03; personas 2026-12-04; core/onboarding.py, config/onboarding.yaml,
config/personas.yaml): "What are you here for?" first, each persona's own questions, the shared ones, one question at
a time with a counter and buttons, typed replies read against every question still to come, a calendar for the race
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
SHARED = {"places": ["Gym", "Outdoors", "Done"], "limits": "Nothing", "told_race_when": "In the last 3 months",
          "running_now": "10–20 mi", "longest_recent": "6–9 mi", "running_check": "Yes"}
# After [Looks right, I agree] (onboarding v4, Commit 2): the three after-stage questions.
AFTER = {"zip": "60614", "wake_time": "6:30am", "devices": ["Oura", "Done"], "time_zone": "Central"}
RACE_DAY = (at(9).date() + timedelta(days=120)).isoformat()
RACE = {"persona": "Race on a date", "event_date": RACE_DAY, "days_per_week": "3–4",
        "minutes_per_session": "60 min", "long_session_day": "Saturday", **SHARED}
FIT = {"persona": "Run to stay fit", "run_days": "2–3", "minutes_per_session": "45 min", "weekly_miles": "15 mi",
       "focus": "Stay consistent", "long_cap": "10 mi", **SHARED}
BOTH = {"persona": "Hybrid style: Run + Lift", "run_days": "2–3", "lift_days": "1–2", "minutes_per_session": "60 min",
        "weekly_miles": "15 mi", "focus": "Stay consistent", **SHARED}
STRENGTH = {"persona": "Get stronger", "lift_days": "2–3", "strength_goal": "Build muscle", "easy_runs": "No runs",
            **SHARED}
NEW = {"persona": "New to exercise", "days_per_week": "2–3", "minutes_per_session": "30 min", **SHARED}
PRESSES = RACE
# Presses on the way to the ZIP question, per persona.
TO_ZIP = ("Get stronger", "2–3", "Build muscle", "No runs", "Gym", "Done", "Nothing", "Looks right, I agree")


def newcomer(coach, minute=0) -> tuple:
    person = users.get(db.add_user(f"777{minute or ''}", "New"))
    reply = coach.handle_command(person, "start", at(9, minute), args="INVITE1")
    return person, reply


def key_of(reply: Reply) -> str:
    if reply.text.endswith("Keep that?") and "You've averaged" in reply.text:
        return "weekly_miles"                                         # the miles question, from their data
    return next(s["key"] for s in onboarding.steps()
                if re.search(re.escape(s["ask"].strip()).replace(re.escape("{weekly}"), r"[\d.]+") + "$", reply.text))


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


def test_a_new_person_gets_the_heads_up_then_what_are_you_here_for_with_buttons(coach):
    _, reply = newcomer(coach)
    assert reply.text.startswith(START) and reply.text.endswith("What are you here for?")
    assert onboarding.settings()["heads_up"] in reply.text
    assert not re.search(r"\d+ of \d+", reply.text)                       # the path isn't known yet: no counter
    assert labels(reply) == ["Race on a date", "Run to stay fit", "Get stronger", "Hybrid style: Run + Lift",
                             "New to exercise"]


@pytest.mark.parametrize("typed, persona", [("I want to run a half in the spring", "race"),
                                            ("just stay fit and healthy", "fit"), ("get stronger", "strength"),
                                            ("run and lift", "both"), ("I'm a total beginner", "new"),
                                            ("rock climbing", "other"),
                                            ("learn to surf", "mix")])
def test_typed_goals_map_to_a_persona(coach, typed, persona):
    person, _ = newcomer(coach)
    coach.handle_text(person, typed, at(9, 1))
    assert db.profile_answers(person.id)["persona"] == persona


def after_stage(coach, person, reply, hour=10):
    """Answer the after-stage questions (ZIP, wake time, devices); returns (the reply after them, the keys asked)."""
    asked, n = [], 0
    while onboarding.state(person) == onboarding.AFTER:
        key = key_of(reply)
        asked.append(key)
        for press in AFTER[key] if isinstance(AFTER[key], list) else [AFTER[key]]:
            n += 1
            reply = coach.handle_text(person, press, at(hour, n))
    return reply, asked


@pytest.mark.no_bedtime
def test_race_buttons_all_the_way_through_then_the_plan_and_settings(coach, runs):
    """Plan first, setup after (onboarding v4, Commit 2): the goal questions and injuries, the plan with the storage
    text and [Looks right, I agree], then three quick ones (ZIP, wake time, devices), then when to start."""
    from modules.goals import service
    person, reply = newcomer(coach)
    plan, asked = through(coach, person, reply, RACE)
    assert len(asked) == len(set(asked))                                     # every step once, none twice
    assert asked == ["persona", "event_date", "days_per_week", "minutes_per_session", "long_session_day", "limits"]
    assert labels(plan)[:2] == [onboarding.LOOKS_RIGHT_AGREE, onboarding.CHANGE]
    assert plan.text.endswith(onboarding.settings()["consent_text"].strip())   # the storage text right above the button
    review = plan.text.split("\n\n")[0]                                       # the coach's review first
    assert review.startswith("Your last 4 weeks: ") and "so the date works." in review
    assert onboarding.DEFAULTS_LINE in plan.text and "Race day is " in plan.text
    done = coach.handle_text(person, onboarding.LOOKS_RIGHT_AGREE, at(10))
    assert done.text.startswith("Your plan is set up.\n\nThree quick ones so I message you at the right time.")
    assert service.active(person) and db.profile_answers(person.id)["consent"] is True
    assert re.search(r"1 of 3\n", done.text)
    end, after = after_stage(coach, person, done)
    assert after == ["zip", "wake_time", "devices"]
    assert end.text.endswith(onboarding.START_ASK) or "Your first plan comes tomorrow" in end.text
    person = users.get(person.id)
    rules = person.goals()
    assert "bedtime" not in rules["schedule"] and "work_hours" not in rules["schedule"]    # asked later, not assumed
    assert rules["schedule"]["wake_time"] == "06:30"
    assert rules["caffeine_tips"] is True and person.wearable == "oura"
    a = db.profile_answers(person.id)
    assert (a["zip"], a["equipment"], a["run_surface"], a["limits"]) == ("60614", "gym", "outdoors", "none")
    assert "diet" not in a and "work" not in a


def test_only_the_race_persona_asks_for_a_date(coach):
    for presses in (FIT, BOTH, STRENGTH, NEW):
        person, reply = newcomer(coach)
        _, asked = through(coach, person, reply, presses)
        assert "event_date" not in asked, presses["persona"]
        with db.connect() as conn:
            conn.execute("DELETE FROM users WHERE id = ?", (person.id,))


def test_no_race_date_means_running_to_stay_fit(coach):
    person, _ = newcomer(coach)
    coach.handle_text(person, "Race on a date", at(9, 1))
    switched = coach.handle_text(person, "no date yet", at(9, 2))
    assert switched.text.startswith(onboarding.NO_DATE_LINE) and key_of(switched) == "run_days"
    assert db.profile_answers(person.id)["persona"] == "fit"


# --- each persona's plan and closing message ---------------------------------------------------------------------

def _steady_week(person):
    from modules.goals import service
    goal = db.current_goal(person.id)
    days, _, _ = service.planned_days(person, goal, at(9).date(), at(9), True)
    w = min(d["week"] for d in days if d["phase"] == "base")
    return goal, days, [x for d in days if d["week"] == w for x in d["sessions"]]


def test_run_to_stay_fit_suggests_their_miles_and_gets_a_steady_week(coach, runs):
    person, reply = newcomer(coach)
    reply = coach.handle_text(person, "Run to stay fit", at(9, 1))
    coach.handle_text(person, "3", at(9, 2))
    miles = coach.handle_text(person, "45 min", at(9, 3))
    m = re.search(r"You've averaged (\d+) mi a week\. Keep that\?", miles.text)
    assert m and labels(miles)[0] == f"Keep {m.group(1)} mi"                     # from their last 4 weeks
    plan, _ = through(coach, person, miles, {**FIT, "weekly_miles": labels(miles)[0], "focus": "Get faster"})
    goal, days, week = _steady_week(person)
    runs_ = [x for x in week if x["discipline"] == "run"]
    assert goal["template"] == "steady" and goal["event_date"] is None and len(runs_) == 3
    assert sum(1 for x in runs_ if x["type"] == "pace") == 1                    # get faster: one quicker run
    assert re.search(r"Your week: 3 runs, about [\d.]+ mi\.", plan.text)
    assert "We'll keep you consistent and work on getting faster." in plan.text
    assert "Race day" not in plan.text and "```" in plan.text                     # no countdown; the 3 days
    lighter = sorted({d["week"] for d in days if d["phase"] == "base"})
    assert any(any(d["week"] == w for d in days) for w in lighter)


def test_run_longer_grows_the_long_run_to_their_cap(coach, runs):
    from modules.goals import service
    person, reply = newcomer(coach)
    plan, _ = through(coach, person, reply, {**FIT, "focus": "Run longer", "long_cap": "10 mi"})
    goal, days, _ = _steady_week(person)
    t = service.template_of(goal)
    longs = [x["amount"] for d in days for x in d["sessions"] if t.session_type(x["discipline"], x["type"]).long]
    assert max(longs) <= 10 * 1.609344 + 0.1 and longs[-2] > longs[0]
    assert "build your long run up to 10 mi" in plan.text


def test_hybrid_is_steady_runs_plus_their_lift_days(coach, runs):
    person, reply = newcomer(coach)
    plan, _ = through(coach, person, reply, BOTH)
    _, _, week = _steady_week(person)
    assert sum(1 for x in week if x["discipline"] == "run") == 3
    assert sum(1 for x in week if x["discipline"] == "strength") == 2
    assert re.search(r"Your week: 3 runs, about [\d.]+ mi, 2 lifts\.", plan.text)
    assert "We'll keep your runs and lifts steady week by week." in plan.text
    assert db.profile_answers(person.id)["lift_days_range"] == {"low": 1, "high": 2}     # the top is planned


def test_get_stronger_is_strength_led_with_runs_only_if_wanted(coach):
    person, reply = newcomer(coach)
    plan, asked = through(coach, person, reply, STRENGTH)
    assert asked[:4] == ["persona", "lift_days", "strength_goal", "easy_runs"]
    _, _, week = _steady_week(person)
    assert sum(1 for x in week if x["discipline"] == "strength") == 3
    assert not [x for x in week if x["discipline"] == "run"]                    # no runs: they said so
    assert "Your week: 3 lifts." in plan.text and "We'll build your strength week by week." in plan.text
    other, reply = newcomer(coach, 5)
    through(coach, other, reply, {**STRENGTH, "easy_runs": "Yes, easy runs"})
    _, _, week = _steady_week(other)
    assert all(x["type"] == "easy" for x in week if x["discipline"] == "run") and \
        sum(1 for x in week if x["discipline"] == "run") == 2


def test_new_to_exercise_builds_up_then_steady(coach):
    person, reply = newcomer(coach)
    plan, _ = through(coach, person, reply, NEW)
    goal, days, _ = _steady_week(person)
    phases = [d["phase"] for d in days if d["sessions"]]
    assert phases[0] == "build_up" and "base" in phases
    assert re.search(r"build over \d+ weeks? to about [\d.]+ mi a week", plan.text), plan.text   # in the review
    assert "We'll start gently and build up, then keep you steady." in plan.text


def test_a_goal_in_their_own_words_asks_once_more_then_gets_a_mix(coach):
    """A goal no path or curated mix names is asked about once; their words then make a mix of building blocks
    (drafted: onboarding v3 follow-ups), with New to exercise's questions."""
    person, reply = newcomer(coach)
    more = coach.handle_text(person, "rock climbing", at(9, 1))
    assert more.text == onboarding.step_of("goal_more")["ask"]                    # once, with no counter
    plan, asked = through(coach, person, coach.handle_text(person, "climb harder routes", at(9, 2)), NEW)
    a = db.profile_answers(person.id)
    assert a["persona"] == "mix" and a["mix"]["drafted"] and asked[0] == "days_per_week"
    assert a["goal_text"] == "rock climbing; climb harder routes"
    assert labels(plan)[:2] == [onboarding.LOOKS_RIGHT_AGREE, onboarding.CHANGE]
    assert "It's a starting mix for your goal: \u201cclimb harder routes\u201d." in plan.text


def test_a_goal_in_their_own_words_that_names_one_maps_to_it(coach):
    person, _ = newcomer(coach)
    coach.handle_text(person, "rock climbing", at(9, 1))
    coach.handle_text(person, "honestly just get stronger", at(9, 2))
    assert db.profile_answers(person.id)["persona"] == "strength"


def test_a_steady_plan_rolls_forward_with_no_end(coach, runs):
    from modules.goals import service
    person, reply = newcomer(coach)
    through(coach, person, reply, FIT)
    coach.handle_text(person, onboarding.LOOKS_RIGHT, at(10))
    days = db.program_days(db.current_goal(person.id)["id"])
    near_end = days[-1]["date"] - timedelta(days=10)
    from datetime import datetime, time
    assert service.roll_forward(users.get(person.id), near_end, datetime.combine(near_end, time(9), person.tz), True)
    more = db.program_days(db.current_goal(person.id)["id"])
    assert more[-1]["date"] > days[-1]["date"] + timedelta(days=21)
    assert not service.roll_forward(users.get(person.id), at(9).date(), at(9), True)   # weeks left: nothing added


# --- the race persona's program ----------------------------------------------------------------------------------

def test_a_dated_race_shows_the_plan_in_numbers_from_the_program(coach, runs):
    from modules.goals import service
    person, reply = newcomer(coach)
    race = date.fromisoformat(RACE_DAY)
    plan, _ = through(coach, person, reply, {**RACE, "limits": "vegetarian"})     # food said there: saved too
    goal = db.current_goal(person.id)
    days, _, _ = service.planned_days(person, goal, at(9).date(), at(9), True)
    t = service.template_of(goal)
    sessions = [x for d in days for x in d["sessions"] if not t.session_type(x["discipline"], x["type"]).event]
    counts = (sum(1 for d in days if any(not t.session_type(x["discipline"], x["type"]).event for x in d["sessions"])),
              sum(1 for x in sessions if x["discipline"] == "run"),
              sum(1 for x in sessions if t.session_type(x["discipline"], x["type"]).long),
              sum(1 for x in sessions if x["discipline"] == "strength"))
    from core import onboarding_review as review
    found = review.race_time(days, race)
    span = found["words"] if found["short_first"] else f"{found['words']} away"
    assert "days from now" not in plan.text and "120" not in plan.text
    assert (f"Race day is {race:%a %b} {race.day}: {span}. We're aiming for about {counts[0]} training days: "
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


def test_a_race_too_soon_says_whats_missing_and_a_change_rebuilds_it(coach, runs):
    person, reply = newcomer(coach)
    soon = at(9).date() + timedelta(days=10)
    plan, _ = through(coach, person, reply, {**RACE, "event_date": soon.isoformat()})
    assert labels(plan)[-1] == onboarding.CHANGE and onboarding.LOOKS_RIGHT not in labels(plan)   # options first
    m = re.search(r"The earliest date that fits is \w+ (\w+ \d+)\.", plan.text)
    assert m and f"Race on {m.group(1)}" in labels(plan) and "My pick: " in plan.text      # one tap takes it
    again = coach.handle_text(person, onboarding.LOOKS_RIGHT, at(9, 59))       # nothing to accept: the options again
    assert labels(again)[-1] == onboarding.CHANGE and onboarding.LOOKS_RIGHT not in labels(again)
    later = at(9).date() + timedelta(days=150)
    rebuilt = coach.handle_text(person, f"race {later:%b} {later.day}", at(10))
    assert rebuilt.text.startswith(f"Changed: race on {later:%b} {later.day} (was ")      # v4: the earlier value too
    assert labels(rebuilt)[:2] == [onboarding.LOOKS_RIGHT_AGREE, onboarding.CHANGE]


def test_midweek_runs_longer_than_their_time_are_capped_and_said(coach, runs):
    """45-min sessions: the novice plan's 5-mile midweek runs take about 52 min at their pace, so they're capped at
    45 min (lower load only); the long run isn't; the plan says so in one line."""
    from modules.goals import service
    person, reply = newcomer(coach)
    plan, _ = through(coach, person, reply, {**RACE, "minutes_per_session": "45 min"})
    assert labels(plan) == [onboarding.LOOKS_RIGHT_AGREE, onboarding.CHANGE]
    assert "Midweek runs are capped at your 45 min; the long run builds as planned." in plan.text
    goal = db.current_goal(person.id)
    days, p, _ = service.planned_days(person, goal, at(9).date(), at(9), True)
    t = service.template_of(goal)
    capped = [x for d in days for x in d["sessions"] if x.get("capped_from")]
    assert capped and all(not d["anchor"] for d in days for x in d["sessions"] if x.get("capped_from"))
    assert all(service.messages.minutes_of(x, t, p) <= 45 for x in capped)


def test_change_something_takes_typed_edits_and_rebuilds_the_plan(coach, runs):
    person, reply = newcomer(coach)
    plan, _ = through(coach, person, reply, RACE)
    assert coach.handle_text(person, onboarding.CHANGE, at(10)).text == onboarding.CHANGE_ASK
    changed = coach.handle_text(person, "long run Sunday", at(10, 1))
    assert changed.text.startswith("Changed: long run on Sundays (was Saturdays).")
    assert service_answers(person)["long_session_day"] == "sunday"
    assert labels(changed)[:2] == [onboarding.LOOKS_RIGHT_AGREE, onboarding.CHANGE]
    later = coach.handle_text(person, "bedtime 10", at(10, 2))
    assert later.text.startswith("Changed: bed around 10:00pm.")            # never asked before: nothing it "was"
    assert users.get(person.id).goals()["schedule"]["bedtime"] == "22:00"


# --- the race date: a calendar ------------------------------------------------------------------------------------

def test_the_race_date_is_a_calendar_with_months_in_place_and_no_past_days(coach):
    person, reply = newcomer(coach)
    asked = coach.handle_text(person, "Race on a date", at(9, 1))
    assert key_of(asked) == "event_date"
    today = at(9).date()
    nav = [b for b in asked.buttons if b.row == "nav"]
    assert [b.label for b in nav] == ["·", f"{today:%B %Y}", "›"]                  # no going back before this month
    past = [b for b in asked.buttons if b.row.startswith("w") and b.label == str(today.day)]
    assert not past and "No date yet" not in labels(asked)                     # a race has a date
    nxt = coach.handle_text(person, nav[2].data, at(9, 2))
    month = date(today.year + today.month // 12, today.month % 12 + 1, 1)
    assert nxt.edit and [b.label for b in nxt.buttons if b.row == "nav"][1] == f"{month:%B %Y}"
    pick = next(b for b in nxt.buttons if b.row.startswith("w") and b.label == "15")
    saved = coach.handle_text(person, pick.data, at(9, 3))
    assert db.profile_answers(person.id)["event_date"] == month.replace(day=15).isoformat()
    assert key_of(saved) == "days_per_week" and not saved.edit


def test_a_typed_race_date_works_too(coach):
    person, _ = newcomer(coach)
    coach.handle_text(person, "Race on a date", at(9, 1))
    coach.handle_text(person, "Mar 1", at(9, 2))
    assert db.profile_answers(person.id)["event_date"].endswith("-03-01")


# --- typed answers: read against every question still to come -----------------------------------------------------

def test_days_a_week_is_a_range_and_5_plus_asks_about_a_recent_race(coach):
    person, _ = newcomer(coach)
    for text in ("Race on a date", RACE_DAY):
        reply = coach.handle_text(person, text, at(9, 1))
    assert key_of(reply) == "days_per_week" and labels(reply) == ["2–3", "3–4", "4–5", "5–6"]
    got = coach.handle_text(person, "5–6", at(9, 2))
    a = db.profile_answers(person.id)
    assert (a["days_per_week"], a["days_per_week_range"]) == (6, {"low": 5, "high": 6})      # the plan uses the top
    assert key_of(got) == "recent_race" and not re.search(r"\d+ of \d+", got.text)        # a follow-up: no count


@pytest.mark.parametrize("typed, found", [("4", {"low": 4, "high": 4}), ("3 or 4", {"low": 3, "high": 4}),
                                          ("4-5 days", {"low": 4, "high": 5}), ("5+", {"low": 5, "high": 6})])
def test_typed_ranges(typed, found):
    assert onboarding.parse(onboarding.step_of("days_per_week"), typed, at(9).date()) == found


def test_one_typed_reply_fills_every_question_it_answers(coach):
    person, _ = newcomer(coach)
    for text in ("Race on a date", RACE_DAY):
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
    assert key_of(nxt) == "limits"                     # a race doesn't lift: where they train isn't asked


def test_typed_answers_are_read_by_code(coach, runs):
    person, reply = newcomer(coach)
    typed = {"persona": "run a half in the spring", "event_date": "Mar 1", "days_per_week": "4",
             "minutes_per_session": "an hour", "long_session_day": "sat", "limits": "bad left knee, and I'm vegan"}
    for n, (key, text) in enumerate(typed.items()):
        assert key_of(reply) == key, (key, reply.text)
        reply = coach.handle_text(person, text, at(9, 1 + n))
    reply = coach.handle_text(person, onboarding.LOOKS_RIGHT, at(9, 10))
    for n, (key, text) in enumerate({"zip": "10001", "wake_time": "6"}.items()):    # the after stage, typed
        assert key_of(reply) == key, (key, reply.text)
        reply = coach.handle_text(person, text, at(9, 11 + n))
    a = db.profile_answers(person.id)
    assert (a["persona"], a["goal"], a["days_per_week"], a["minutes_per_session"]) == ("race", "half_marathon", 4, 60)
    assert (a["zip"], a["wake_time"], a["limits"], a["diet"]) == ("10001", "06:00", "bad left knee", "vegan")
    assert onboarding.parse(onboarding.step_of("work"), "Sun–Thu 8–4", at(9).date()) == \
        {"days": ["sun", "mon", "tue", "wed", "thu"], "hours": "08:00-16:00"}          # asked later, read the same
    assert a["event_date"].endswith("-03-01")


def test_typed_miles_and_run_days_for_staying_fit(coach):
    person, _ = newcomer(coach)
    coach.handle_text(person, "Run to stay fit", at(9, 1))
    got = coach.handle_text(person, "I run 4 days, about 20 miles a week", at(9, 2))
    a = db.profile_answers(person.id)
    assert (a["run_days"], a["weekly_miles"], a["weekly_km"]) == (4, 20.0, 32.2)
    assert key_of(got) == "minutes_per_session"


def test_an_unclear_answer_is_asked_once_more_then_skipped_with_a_default(coach):
    person, reply = newcomer(coach)
    for text in ("Race on a date", RACE_DAY):
        reply = coach.handle_text(person, text, at(9, 1))
    assert key_of(reply) == "days_per_week"
    again = coach.handle_text(person, "lots", at(9, 2))
    assert again.text.startswith(onboarding.AGAIN) and key_of(again) == "days_per_week"
    moved = coach.handle_text(person, "dunno", at(9, 3))
    assert moved.text.startswith("No problem") and key_of(moved) == "minutes_per_session"
    assert db.profile_answers(person.id)["days_per_week"] == 4                   # the default


def test_a_zip_that_isnt_one_is_asked_again(coach):
    person, reply = newcomer(coach)
    for text in TO_ZIP:
        reply = coach.handle_text(person, text, at(9, 1))
    assert key_of(reply) == "zip"
    again = coach.handle_text(person, "1234", at(9, 2))
    assert again.text.startswith(onboarding.AGAIN) and key_of(again) == "zip"
    assert key_of(coach.handle_text(person, "94110", at(9, 3))) == "wake_time"


def test_just_give_me_the_plan_fills_the_rest_in_one_line(coach, runs):
    person, reply = newcomer(coach)
    for text in ("Race on a date", RACE_DAY):
        reply = coach.handle_text(person, text, at(9, 1))
    skipped = coach.handle_text(person, "just give me the plan, I wear an Oura", at(9, 2))
    assert skipped.text.startswith("I'll assume 3–4 days a week, 45 min.")
    assert labels(skipped)[:2] == [onboarding.LOOKS_RIGHT_AGREE, onboarding.CHANGE]     # the plan, consent on it
    assert db.profile_answers(person.id)["devices"] == ["oura"]          # read with it: their runs give the level
    assert "consent" not in db.profile_answers(person.id)                # recorded only by the tap, as always
    after = coach.handle_text(person, onboarding.LOOKS_RIGHT_AGREE, at(9, 3))
    assert db.profile_answers(person.id)["consent"] is True and key_of(after) == "zip"
    wake = coach.handle_text(person, "60614", at(9, 4))
    assert key_of(wake) == "wake_time"                                   # devices were read: not asked again
    coach.handle_text(person, "6–7am", at(9, 5))
    assert "bedtime" not in db.profile_answers(person.id)                # asked later, never assumed


def test_it_resumes_where_it_stopped_and_never_asks_twice(coach):
    from langgraph.checkpoint.memory import InMemorySaver
    from core.coach import Coach
    person, reply = newcomer(coach)
    for text in ("Get stronger", "2–3"):
        reply = coach.handle_text(person, text, at(9, 1))
    later = Coach(InMemorySaver(), use_fixtures=True)                           # a restart in between
    resumed = later.handle_command(person, "start", at(18))
    assert key_of(resumed) == "strength_goal" == key_of(reply)


def test_a_message_that_isnt_an_answer_goes_to_the_agent_and_the_question_follows(coach, chat_model):
    from tests.conftest import say
    person, reply = newcomer(coach)
    reply = coach.handle_text(person, "Get stronger", at(9, 1))
    chat_model.script = [say("About 10 g of protein.")]
    answered = coach.handle_text(person, "what's left to eat today", at(9, 2))
    assert answered.text.startswith("About 10 g of protein.") and answered.text.endswith(reply.text)
    assert labels(answered) == labels(reply) and "lift_days" not in db.profile_answers(person.id)


@pytest.mark.parametrize("args", ["", "SOMECODE"])
def test_people_already_using_the_coach_are_not_asked_again(coach, user, args):
    db.set_onboarding(user.id, onboarding.DONE, at(8))          # set up before: never asked again
    reply = coach.handle_command(user, "start", at(9), args=args)
    assert reply.text == START and onboarding.state(user) == onboarding.DONE


def test_the_admin_with_no_onboarding_row_starts_it_like_anyone(coach, user):
    """Onboarding v4: no exception for user 1 (the Dec 5 chat: the row was gone and nothing started it)."""
    reply = coach.handle_command(user, "start", at(9), args="SOMECODE")
    assert reply.text.startswith(START) and onboarding.state(user) == onboarding.ASKING


def test_the_zip_sets_their_time_zone(coach, monkeypatch):
    import json
    from pathlib import Path
    from core import places, weather
    monkeypatch.setattr(places, "timezone_for", REAL_TZ)
    points = json.loads((Path(__file__).parent / "data" / "nws" / "points.json").read_text())
    points["properties"]["timeZone"] = "America/Denver"
    monkeypatch.setattr(weather, "_get", lambda url: points)
    person, reply = newcomer(coach)
    for text in TO_ZIP:
        reply = coach.handle_text(person, text, at(9, 1))
    coach.handle_text(person, "80202", at(9, 2))
    assert users.get(person.id).tz.key == "America/Denver"


def test_when_the_time_zone_lookup_fails_twice_it_asks_with_buttons(coach, monkeypatch):
    from core import places
    calls = []
    monkeypatch.setattr(places, "timezone_for", lambda z: calls.append(z))          # the lookup fails every time
    person, reply = newcomer(coach)
    for text in TO_ZIP:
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
    assert first.text.endswith("What are you here for?")                         # the admin, right away
    person, _ = newcomer(coach)
    coach.handle_text(person, "Get stronger", at(9, 1))
    said = coach.handle_command(me, "onboard", at(9, 2), args=str(person.id))
    assert said.text == f"Onboarding restarts for user {person.id} at their next message."
    assert db.profile_answers(person.id) == {}
    asked = coach.handle_text(person, "hi", at(9, 3))                                # not read as an answer
    assert asked.text.endswith("What are you here for?") and db.profile_answers(person.id) == {}
    refused = coach.handle_command(person, "onboard", at(9, 4))
    assert refused.text.startswith("I don't have /onboard.")                         # not for anyone else


# --- several answers on one message: ticked in place -------------------------------------------------------------

def to_devices(coach):
    """Through the plan and [Looks right, I agree] to the devices question (the last after-stage one)."""
    person, reply = newcomer(coach)
    for text in ("Get stronger", "just give me the plan", onboarding.LOOKS_RIGHT_AGREE, "60614", "6–7am"):
        reply = coach.handle_text(person, text, at(9, 1))
    assert key_of(reply) == "devices", reply.text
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
    assert not done.edit and onboarding.state(person) in (onboarding.STARTING, onboarding.DONE)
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
    apple = coach.handle_text(person, "Done", at(9, 6))                           # the last after-stage answer
    assert "token" not in apple.text.lower().split(onboarding.apple_ask().lower())[0]
    assert apple.text.endswith(onboarding.apple_ask()) and labels(apple) == ["Now", "Later"]
    plan = True
    now = coach.handle_text(person, "Now", at(9, 9))
    assert now.text.startswith("Your shortcut token")
    assert "Shortcut address: https://coach.example.org/ingest/apple" in now.text
    assert "Setup guide: https://coach.example.org/guide/apple" in now.text
    assert plan and onboarding.state(person) in (onboarding.STARTING, onboarding.DONE)


def test_apple_watch_later_says_how(coach):
    person = to_devices(coach)
    coach.handle_text(person, "Apple Watch", at(9, 5))
    coach.handle_text(person, "Done", at(9, 6))
    later = coach.handle_text(person, "Later", at(9, 9))
    assert later.text.startswith(onboarding.APPLE_LATER_TEXT)


# --- the first day: [Start today] [Start tomorrow] --------------------------------------------------------------------

def finished(coach, hour, minute=0):
    """A person who goes through onboarding (defaults, bed 11:00pm, no device) and says Looks right at hour:minute,
    then the three after-stage answers (wake 7:00); returns (person, the reply after the last one)."""
    person, _ = newcomer(coach)
    for text in ("Get stronger", "just give me the plan", onboarding.LOOKS_RIGHT_AGREE, "60614", "6–7am"):
        coach.handle_text(person, text, at(hour, minute))
    return person, coach.handle_text(person, "None", at(hour, minute))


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
    through(coach, person, reply, RACE, hour=11)
    agreed = coach.handle_text(person, onboarding.LOOKS_RIGHT, at(11, 30))
    offered, _ = after_stage(coach, person, agreed, hour=11)
    assert offered.text.endswith(onboarding.START_ASK) and service.before_week_one(person, at(11).date())
    started = coach.handle_text(person, onboarding.START_TODAY, at(11, 31))
    assert "HIIT" not in started.text and "-min primer at " in started.text, started.text
    assert "Today is a primer: wake up the muscles and joints so week 1 starts fresh, no fatigue." in started.text
    lines = started.text.splitlines()
    table = lines[lines.index("```") + 1:len(lines) - 1 - lines[::-1].index("```")]
    assert table[0].split() == ["Movement", "Dose"] and 5 <= len(table) <= 7 and all(len(x) <= 30 for x in table)


def test_a_new_runner_gets_build_up_weeks_counted_in_the_plan(coach, monkeypatch):
    """Testers may be new runners: "Not yet" and nothing recorded -> easy build-up weeks from about a mile up to
    week 1's long run, counted in the plan; week 1 lines are the first build-up week's (short) runs."""
    from modules.goals import service
    monkeypatch.setattr(onboarding, "_runs_lately", lambda user: [])          # no runs recorded
    person, reply = newcomer(coach)
    db.set_setting(person.id, "wearable", "none")              # no device (asked after the plan): nothing recorded
    later = (at(9).date() + timedelta(days=200)).isoformat()                    # room for the build-up weeks
    plan, _ = through(coach, person, reply, {**RACE, "event_date": later, "running_now": "Not yet"})
    assert "I don't have any runs from you yet" in plan.text                    # no device: nothing to go by
    m = re.search(r"build over (\d+) weeks to about", plan.text)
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
    presses = {**RACE, "recent_race": "Half marathon", "recent_race_date": "2 weekends ago", "days_per_week": "5–6"}
    plan, asked = through(coach, person, reply, presses)
    i = asked.index("days_per_week")
    assert asked[i + 1:i + 3] == ["recent_race", "recent_race_date"]
    m = re.search(r"It starts with (\d) easy recovery weeks? after your race", plan.text)
    assert m, plan.text
    goal = db.current_goal(person.id)
    days, _, _ = service.planned_days(person, goal, at(9).date(), at(9), True)
    first = [d for d in days if d["sessions"]]
    assert first[0]["phase"] == "recovery"
    t = service.template_of(goal)
    assert all(not (t.session_type(x["discipline"], x["type"]).long or t.session_type(x["discipline"], x["type"]).hard)
               for d in days if d["phase"] == "recovery" for x in d["sessions"])       # easy running, not zero
    assert any(x["discipline"] == "run" for d in days if d["phase"] == "recovery" for x in d["sessions"])


def test_a_race_they_mention_is_read_at_any_level(coach):
    person, _ = newcomer(coach)
    for text in ("Race on a date", RACE_DAY):
        coach.handle_text(person, text, at(9, 1))
    got = coach.handle_text(person, "3–4 days, and I ran a marathon 2 weeks ago", at(9, 2))
    a = db.profile_answers(person.id)
    assert (a["days_per_week_range"], a["recent_race"]) == ({"low": 3, "high": 4}, 42.2)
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
    plan, asked = through(coach, person, reply, {**RACE, "persona": "I want to run a marathon",
                                                 "long_session_day": "Sunday"})
    assert "event_date" in asked and "long_session_day" in asked                    # still a race: its date asked
    assert "A full program for a marathon is coming; I'll tell you when it's ready." in plan.text
    assert re.search(r"your weekly targets: [34] runs, about [\d.]+ mi in all, with a long run around [\d.]+ mi on "
                     r"Sundays", plan.text), plan.text
    assert labels(plan) == [onboarding.LOOKS_RIGHT_AGREE, onboarding.CHANGE]
    coach.handle_text(person, onboarding.LOOKS_RIGHT, at(10))
    assert db.current_direction(person.id)["text"] == "a marathon"                       # never without a goal


def test_a_time_goal_is_kept(coach, runs):
    person, reply = newcomer(coach)
    reply = coach.handle_text(person, "half marathon under 1:50", at(9, 1))
    assert db.profile_answers(person.id)["target_time"] == 110 and key_of(reply) == "event_date"
    plan, _ = through(coach, person, reply, RACE)
    assert service_answers(person)["target_time"] == 110


def service_answers(person):
    from modules.goals import service
    return service.answers(db.current_goal(person.id))


# --- weekends are training days; their own days off ------------------------------------------------------------

def test_weekends_are_training_days_in_their_plan(coach, runs):
    """Run + lift (their profile now): Saturday and Sunday are training days every steady week, rest on weekdays."""
    from modules.goals import service
    person, reply = newcomer(coach)
    through(coach, person, reply, BOTH)
    goal = db.current_goal(person.id)
    days, _, _ = service.planned_days(person, goal, at(9).date(), at(9), True)
    weeks = sorted({d["week"] for d in days if d["phase"] == "base"})
    for w in weeks[1:4]:                                   # full weeks (the first may start mid-week)
        week = {d["date"].weekday(): d for d in days if d["week"] == w}
        assert week[5]["sessions"] and week[6]["sessions"], (w, week)


def test_sundays_off_typed_in_onboarding_is_saved_and_kept(coach, runs):
    from modules.goals import service
    person, _ = newcomer(coach)
    coach.handle_text(person, "Both: run + lift", at(9, 1))
    got = coach.handle_text(person, "3 days, and I keep Sundays off", at(9, 2))
    assert users.get(person.id).goals()["rest_days"] == ["sunday"] and "Sundays off" in got.text
    through(coach, person, got, BOTH)
    days, _, _ = service.planned_days(person, db.current_goal(person.id), at(9).date(), at(9), True)
    assert not [d for d in days if d["date"].weekday() == 6 and d["sessions"] and not d["anchor"]]
