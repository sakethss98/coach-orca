"""Onboarding v3, part C (2026-12-05): the coach's review before the plan. Code computes every number and writes the
review; the model (job review) only rewords it and is kept only with the same numbers. Never a dead end: a plan, or
for a race date too soon, options that are each checked first. "I'm not new" redoes the review and says what changed.
"""
import re
from datetime import datetime, timedelta

import pytest

from core import db, onboarding, onboarding_review as review, users
from tests.conftest import live, needs_fixtures
from tests.test_onboarding import labels
from tests.test_replay import at, coach  # noqa: F401  (fixture)

NEVER = re.compile(r"safety check|grow too fast|couldn'?t make|time left", re.I)


@pytest.fixture(autouse=True)
def code_words(monkeypatch):
    from core import places
    monkeypatch.setattr(places, "timezone_for", lambda z: "America/Chicago")


def _runs(n: int, km: float, start):
    return [{"minutes": round(km * 7), "distance_km": km, "day": start - timedelta(days=2 + 3 * i)} for i in range(n)]


@pytest.fixture
def data(monkeypatch):
    """Their data, as a wearable gives it: data(history={...}, runs=[...])."""
    from modules.goals import signals

    def set_(history=None, runs=()):
        monkeypatch.setattr(signals, "history", lambda *a, **k: {k_: dict(v) for k_, v in (history or {}).items()})
        monkeypatch.setattr(signals, "runs", lambda *a, **k: list(runs))
        monkeypatch.setattr(signals, "workouts", lambda *a, **k: list(runs))
    return set_


SHARED = {"places": ["gym", "outdoors"], "zip": "75035", "work": "mon-fri 09:00-17:00", "wake_time": "07:00",
          "bedtime": "22:30", "preferred_time": "morning", "limits": "none", "devices": ["oura"], "consent": True}
LIVE_HISTORY = {"run": {"weekly": [0, 0, 0], "longest_30d": 1.67},
                "cross": {"weekly": [76, 101, 64], "longest_30d": 116},
                "strength": {"weekly": [0, 60, 0], "longest_30d": 60}}


def _person(answers: dict, phone: str = "9100"):
    person = users.get(db.add_user(phone, "Review"))
    now = datetime(2026, 12, 4, 18, 10, tzinfo=person.tz)
    db.set_onboarding(person.id, onboarding.ASKING, now)
    for key, value in {**SHARED, **answers}.items():
        onboarding.save(person, key, value, now)
    return person, now


# --- the review in code ----------------------------------------------------------------------------------------

def test_the_review_says_no_runs_plainly_and_what_the_plan_does():
    f = {"persona": "both", "goal_words": None, "changed": None, "gentler": [],
         "data": {"runs": 0, "weekly_mi": 0.0, "longest_mi": 0.0, "sessions_per_week": 3.5, "no_runs": True,
                  "device": True},
         "plan": {"runs": 3, "miles": 6.4, "lifts": 2, "build_weeks": 6, "first_week_mi": 3.5, "first_long_mi": 1.2,
                  "first_day": "Mon Dec 8"}}
    text = review.code_text(f)
    assert text.startswith("Your data shows no runs in the last 4 weeks")
    assert "I'd start with 3 easy runs and 2 lifts a week, about 3.5 mi in week 1, and build over 6 weeks to about " \
           "6.4 mi a week" in text and text.endswith("Your first session is Mon Dec 8.")


def test_a_target_with_no_runs_waits_kindly():
    f = {"persona": "race", "goal_words": None, "changed": None, "gentler": [],
         "data": {"runs": 0, "weekly_mi": 0.0, "longest_mi": 0.0, "sessions_per_week": 0, "no_runs": True},
         "race": {"date": "Sun Mar 7", "weeks_left": 13, "weeks_needed": 12, "fits": True, "target": "3:00"}}
    assert "I'd skip chasing 3:00 for now and see how the first month goes." in review.code_text(f)


@pytest.mark.parametrize("worded, kept", [("A coach's version with 3 runs and 6.4 mi.", True),
                                          ("A coach's version with 4 runs and 6.4 mi.", False),
                                          ("A version that drops a number: 3 runs.", False)])
def test_the_models_words_are_kept_only_with_codes_numbers(user, monkeypatch, real_review, worded, kept):
    from core import models
    from langchain_core.messages import AIMessage

    class Fake:
        def invoke(self, messages):
            return AIMessage(worded)
    monkeypatch.setattr(models, "chat", lambda job, override=None: Fake())
    code = "Your usual week: 3 runs, about 6.4 mi."
    assert review.worded(user, {"x": 1}, code) == (worded if kept else code)


def test_a_failed_model_call_sends_codes_review(user, monkeypatch, real_review):
    from core import models

    def down(job, override=None):
        raise RuntimeError("provider down")
    monkeypatch.setattr(models, "chat", down)
    assert review.worded(user, {}, "Your usual week: 3 runs.") == "Your usual week: 3 runs."


# --- what they tell us -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, found", [
    ("I run 10 mi a week and my long run is 5 mi", {"weekly_km": 16.1, "longest_km": 8.0}),
    ("I'm not new, I do 25 km a week", {"weekly_km": 25.0}),
    ("my long run is 8 mi", {"longest_km": 12.9}),
    ("I ran a half last year", {"race_km": 21.1}),
    ("sounds good", None)])
def test_reading_what_they_tell_us(text, found):
    assert review.read_told(text) == found


def _week_one(person, now):
    """Week 1 of the plan they're looking at: (miles, longest run in miles)."""
    from core.day import day_of
    from modules.goals import service
    goal = db.current_goal(person.id)
    days, _, _ = service.planned_days(person, goal, day_of(person, now), now, True)
    first = min(d["week"] for d in days)
    runs = [x for d in days if d["week"] == first for x in d["sessions"] if x["discipline"] == "run"]
    return sum(x["amount"] for x in runs) / 1.609344, max((x["amount"] for x in runs), default=0) / 1.609344


@needs_fixtures
@pytest.mark.parametrize("typed", [True, False])
def test_im_not_new_sets_the_floor_and_says_got_it(temp_db, empty_calendar, data, coach, typed):
    """User 1 as they really are: Hybrid, no runs recorded ("Not running yet"), then "I run 10 mi a week and my long
    run is 5 mi": a plain "Got it", no mention of the earlier answer, and week 1 at least what they told us. Typed,
    or with the [Not running yet] button first."""
    data(history=LIVE_HISTORY)
    tapped = onboarding.parse(onboarding.step_of("weekly_miles"), "Not running yet", datetime(2026, 12, 4).date())
    person, now = _person({"persona": "both", "run_days": "5-6", "lift_days": "2-3", "minutes_per_session": 45,
                           "weekly_miles": 0 if typed else tapped, "focus": "consistent"})
    first = onboarding.plan_message(person, now, use_fixtures=True)
    assert "Your data shows no runs" in first.text and onboarding.LOOKS_RIGHT in labels(first)
    if not typed:                                    # the same words, typed after tapping [Not running yet]
        assert tapped == 0
    again = coach.handle_text(person, "I run 10 mi a week and my long run is 5 mi", now + timedelta(minutes=2))
    assert again.text.startswith("Got it, about 10 mi a week and a long run of 5 mi.\n\n"), again.text
    assert "instead of" not in again.text and "Not running" not in again.text and "build-up" not in again.text
    assert onboarding.LOOKS_RIGHT in labels(again)
    told = db.profile_answers(person.id)[review.TOLD]
    assert (told["weekly_km"], told["longest_km"]) == (16.1, 8.0)
    miles, longest = _week_one(person, now)
    assert miles >= 10 - 0.05 and longest >= 5 - 0.05, (miles, longest)


def test_their_pace_is_read_and_level_follows_what_they_told():
    assert review.read_told("about 15 mi a week at 10:30 a mile")["pace_min_km"] == round(10.5 / 1.609344, 2)
    assert review.read_told("20 km a week, 6:00/km")["pace_min_km"] == 6.0
    assert review.told_level({"weekly_km": 16.1}) == "some" and review.told_level({"weekly_km": 30}) == "regular"
    assert review.ack({"weekly_km": 16.1}) == "Got it, about 10 mi a week."


@needs_fixtures
def test_a_past_race_alone_asks_how_much_they_run_now(temp_db, empty_calendar, data, coach):
    data(history={})
    person, now = _person({"persona": "fit", "run_days": "3-4", "minutes_per_session": 45, "weekly_miles": 10,
                           "focus": "consistent"})
    onboarding.plan_message(person, now, use_fixtures=True)
    asked = coach.handle_text(person, "I ran a half last year", now + timedelta(minutes=2))
    assert asked.text == review.ASK_CURRENT


# --- race dates: a plan when it fits, checked options when it doesn't ----------------------------------------------

def _race(weeks: int, history: dict, data, runs=(), target=None, phone="9200"):
    data(history=history, runs=runs)
    person, now = _person({"persona": "race", "event_date": (datetime(2026, 12, 4).date() + timedelta(weeks=weeks))
                           .isoformat(), "days_per_week": "3-4", "minutes_per_session": 60,
                           "long_session_day": "sunday", **({"target_time": target} if target else {})}, phone)
    return person, now, onboarding.plan_message(person, now, use_fixtures=True)


@needs_fixtures
def test_a_date_that_fits_is_the_plan_with_no_options(temp_db, empty_calendar, data):
    runner = {"run": {"weekly": [30, 32, 34], "longest_30d": 14}}
    _, _, reply = _race(20, runner, data, runs=_runs(12, 8.0, datetime(2026, 12, 4).date()))
    assert labels(reply)[:2] == [onboarding.LOOKS_RIGHT, onboarding.CHANGE] and "so the date works" in reply.text
    assert "My pick" not in reply.text


@needs_fixtures
def test_a_date_too_soon_gets_checked_options_and_a_pick_never_a_dead_end(temp_db, empty_calendar, data, coach):
    person, now, reply = _race(12, {}, data, target=180)
    assert not NEVER.search(reply.text) and onboarding.LOOKS_RIGHT not in labels(reply)
    assert onboarding.OPTIONS["finish"] in labels(reply) and onboarding.OPTIONS["conditioning"] in labels(reply)
    assert any(x.startswith("Race on ") for x in labels(reply)) and labels(reply)[-1] == onboarding.CHANGE
    assert re.search(r"the long run builds first, only as far as is safe, to about [\d.]+ mi by race week", reply.text)
    assert "Runs are run-walk from the start: run 4 min, walk 1 min, repeated." in reply.text     # newer runner
    assert "My pick: Same date, finish strong, because you're newer to running" in reply.text
    assert "More running in a short time raises injury risk, more so for newer runners" in reply.text
    for n, option in enumerate((onboarding.OPTIONS["finish"], onboarding.OPTIONS["conditioning"])):
        picked = coach.handle_text(person, option, now + timedelta(minutes=2 + n))
        assert labels(picked)[:2] == [onboarding.LOOKS_RIGHT, onboarding.CHANGE], picked.text
        assert re.search(r"Keeping \w+ \w+ \d+, the long run builds first and gets to about [\d.]+ mi "
                         r"\(about (\d+ h \d\d|\d+ min) at your pace\) by race week", picked.text)   # v4: in time too
        assert picked.text.count("Runs are run-walk from the start: run 4 min, walk 1 min, repeated.") == 1
        assert picked.text.index("run-walk from the start") < picked.text.index("```")      # main text, not a footnote
        goal = db.current_goal(person.id)
        assert goal["status"] == "proposed" and goal["template"] in ("finish", "finish_conditioning")
    later = next(b for b in reply.buttons if b.label.startswith("Race on "))
    moved = coach.handle_text(person, later.data, now + timedelta(minutes=5))
    assert labels(moved)[:2] == [onboarding.LOOKS_RIGHT, onboarding.CHANGE] and "so the date works" in moved.text


@needs_fixtures
def test_a_kept_date_goes_live_and_the_optional_sessions_stay_optional(temp_db, empty_calendar, data, coach):
    from modules.goals import service
    person, now, _ = _race(8, {}, data, phone="9201")
    coach.handle_text(person, onboarding.OPTIONS["conditioning"], now + timedelta(minutes=1))
    coach.handle_text(person, onboarding.LOOKS_RIGHT, now + timedelta(minutes=2))
    goal, t, days = service.active(users.get(person.id))
    optional = [x for d in days for x in d["sessions"] if x.get("optional")]
    assert optional and all(x["discipline"] == "cross" and x["intensity"] <= 2 for x in optional)
    race = [d for d in days for x in d["sessions"] if t.session_type(x["discipline"], x["type"]).event]
    assert race and race[0]["date"].isoformat() == goal["event_date"]


@needs_fixtures
@pytest.mark.parametrize("weeks", [3, 6, 10, 16, 30])
@pytest.mark.parametrize("history", ["nothing", "zero_runs", "live", "runner"])
def test_every_race_date_and_history_ends_in_a_plan_or_options(temp_db, empty_calendar, data, coach, weeks, history):
    found = {"nothing": {}, "zero_runs": {"run": {"weekly": [0, 0, 0], "longest_30d": 0}}, "live": LIVE_HISTORY,
             "runner": {"run": {"weekly": [30, 32, 34], "longest_30d": 14}}}[history]
    runs = _runs(12, 8.0, datetime(2026, 12, 4).date()) if history == "runner" else ()
    person, now, reply = _race(weeks, found, data, runs=runs, phone=f"93{weeks}")
    assert not NEVER.search(reply.text), reply.text
    if onboarding.LOOKS_RIGHT in labels(reply):
        return
    for n, b in enumerate(b for b in reply.buttons if b.label != onboarding.CHANGE):
        picked = coach.handle_text(person, b.data, now + timedelta(minutes=1 + n))
        assert onboarding.LOOKS_RIGHT in labels(picked) and not NEVER.search(picked.text), (b.label, picked.text)


# --- live: the model words the review and keeps every number ------------------------------------------------------

@live
@needs_fixtures
def test_live_the_review_keeps_codes_numbers(temp_db, empty_calendar, data, real_review):
    data(history=LIVE_HISTORY)
    person, now = _person({"persona": "both", "run_days": "5-6", "lift_days": "2-3", "minutes_per_session": 45,
                           "weekly_miles": 0, "focus": "consistent"}, "9400")
    reply = onboarding.plan_message(person, now, use_fixtures=True)
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM runs WHERE kind = 'onboarding_review' ORDER BY id DESC").fetchone()
    assert row and row["job"] == "review"
    first = reply.text.split("\n\n")[0]
    code = __import__("json").loads(row["input_json"])["code"]
    assert sorted(review.NUMBERS.findall(first)) == sorted(review.NUMBERS.findall(code))
    print("\n" + reply.text)


def test_the_models_words_never_pick_for_them():
    """A date too soon: the review says what the options are; the model may not decide for them ("I'd set your
    sights on Apr 24 instead"). Its words are dropped for code's."""
    code = "Sat Feb 20 is 10 weeks away, and building up safely takes 19. The earliest date that fits is Sat Apr 24."
    assert review.picks("…19 to build up safely. I'd set your sights on Sat Apr 24 instead.", code)
    assert not review.picks("Sat Feb 20 is 10 weeks away; building up safely takes 19. The earliest that fits is "
                            "Sat Apr 24.", code)
