"""What each program session holds (modules/goals/content.py): runs (type, minutes, effort), strength (split and
5-6 exercises from the library), stored once, swapped on request."""
from datetime import date

from modules.goals import content
from programs import library
from programs.profile import Profile

T = library.load("half_marathon")
P = Profile(days_per_week=5, anchor_weekday=5, minutes_per_session=45, easy_pace=6.5, race_pace=6.0)
DAY = date(2026, 12, 8)


def test_a_run_has_its_type_minutes_and_effort():
    c = content.session_content(T, {"discipline": "run", "type": "long", "amount": 9.6}, DAY, P, "gym")
    assert (c["kind"], c["type"], c["minutes"]) == ("run", "long run", 62) and "easy" in c["effort"]
    assert content.text(c) == "Long run, 62 min: easy and steady: slow enough to chat."


def test_strength_is_a_split_with_5_or_6_exercises_for_their_equipment():
    gym = content.session_content(T, {"discipline": "strength", "type": "lower", "amount": 40}, DAY, P, "gym")
    home = content.session_content(T, {"discipline": "strength", "type": "lower", "amount": 40}, DAY, P, "home")
    assert gym["split"] == "lower" and 5 <= len(gym["exercises"]) <= 6
    assert gym["exercises"][0]["name"] == "Back squat" and home["exercises"][0]["name"] == "Goblet squat"


def test_the_split_follows_lifts_a_week():
    assert content.split_for("lower", 1, 0) == "full_body"
    assert [content.split_for("upper", 2, 0), content.split_for("lower", 2, 1)] == ["upper", "lower"]
    assert [content.split_for("lower", 3, i) for i in range(3)] == ["legs", "push", "pull"]


def test_content_is_filled_once_and_kept():
    days = [{"date": DAY, "week": 1, "sessions": [{"discipline": "strength", "type": "lower", "amount": 40}]},
            {"date": DAY.replace(day=10), "week": 1, "sessions": [{"discipline": "run", "type": "easy", "amount": 5}]}]
    content.fill(T, days, P, "gym")
    first = days[0]["sessions"][0]["content"]
    first["exercises"][0] = {"name": "Leg press", "dose": "3 × 10"}                 # an earlier swap
    content.fill(T, days, P, "home")
    assert days[0]["sessions"][0]["content"]["exercises"][0]["name"] == "Leg press"   # stored: never re-picked


def test_swap_squats_for_lunges_keeps_the_sets():
    c = content.session_content(T, {"discipline": "strength", "type": "lower", "amount": 40}, DAY, P, "gym")
    new, said = content.swap(c, "squats", "lunges", "gym")
    assert said == "Back squat → Walking lunges (3 × 8)"            # not the reverse lunges already in it
    assert new["exercises"][0] == {"name": "Walking lunges", "dose": "3 × 8"}
    assert content.swap(c, "bench press", "dips", "gym") == "there's no bench press in that session"
    run = content.session_content(T, {"discipline": "run", "type": "easy", "amount": 5}, DAY, P, "gym")
    assert content.swap(run, "squats", "lunges", "gym") == "that session has no exercises to swap"
