"""A rebuild mid-week keeps the week (follow-ups, 2026-12-06; `service.replan`): days off, an answer changed in chat,
a mix steered, a range change, each on a Wednesday, a Thursday and a Saturday. Days already past stay as they were,
the rest of this week is filled from the new plan, every check runs on the whole plan, and this week's long run never
just disappears: it stays, moves with a line saying where, or the change starts next week."""
from datetime import datetime, time, timedelta

import pytest

from core import db, users
from evals.setups import history, novice_runs, set_up
from modules.goals import range_adapt, service
from programs.validate import validate_plan
from tests.conftest import needs_fixtures
from tests.test_replay import at

pytestmark = needs_fixtures
WED = at(9).date()                                  # the fixtures' day is a Wednesday
DAYS = {"Wednesday": WED, "Thursday": WED + timedelta(days=1), "Saturday": WED + timedelta(days=3)}


@pytest.fixture
def plan(patch_oura, user):
    raw = patch_oura()
    start = WED - timedelta(days=22)
    history(raw, start, novice_runs())
    return user, set_up(user, start)


def _days_off(user, goal):
    users.update_rules(user, {"rest_days": ["friday"]})


def _answer_changed(user, goal):                    # update_my_answer: "only 4 days a week now"
    db.set_goal_answer(goal["id"], "days_per_week", 4, "user")


def _range_change(user, goal):                      # range_adapt: one day down within their range
    db.set_goal_answer(goal["id"], "range_key", "days_per_week", "user")
    db.set_goal_answer(goal["id"], "range_low", 4, "user")
    db.set_goal_answer(goal["id"], "range_high", 5, "user")
    db.set_goal_answer(goal["id"], "days_per_week", 4, "code")


TRIGGERS = {"days off": _days_off, "an answer changed": _answer_changed, "a range change": _range_change}


def _check(user, goal, before, result, day):
    after = db.program_days(goal["id"])
    assert result["problem"] is None, result
    assert [d for d in after if d["date"] < day] == [d for d in before if d["date"] < day]     # the past stays
    week = next(d["week"] for d in before if d["date"] == day)
    old_rest = [d for d in before if d["week"] == week and d["date"] >= day]
    new_rest = [d for d in after if d["week"] == week and d["date"] >= day]
    if result["from_next_week"]:
        assert new_rest == old_rest                                      # this week as planned; next week changes
        assert service.replan_line(result) == "This week stays as planned; the change starts from next week."
    elif any(d["sessions"] for d in old_rest):
        assert any(d["sessions"] for d in new_rest)                       # filled from the new plan, never emptied
    old_long = next((d["date"] for d in old_rest for x in d["sessions"] if x["type"] == "long"), None)
    new_long = next((d["date"] for d in new_rest for x in d["sessions"] if x["type"] == "long"), None)
    if old_long:                                                          # the weekend long run never just vanishes
        assert new_long is not None
        if new_long != old_long:
            assert result["long_moved"] == (old_long, new_long)
            assert service.replan_line(result) == f"Your long run this week moves from {old_long:%A} to {new_long:%A}."
    t = service.template_of(db.get_goal(goal["id"]))
    p, _ = service.profile_for(user, goal, t, after[0]["date"], at(9), True)
    import dataclasses
    p = dataclasses.replace(p, days_per_week=max(p.days_per_week, 5))     # earlier weeks were planned at 5
    assert validate_plan(after, p, t, goal["variant"]) == []


@pytest.mark.parametrize("trigger", sorted(TRIGGERS))
@pytest.mark.parametrize("weekday", sorted(DAYS))
def test_a_mid_week_rebuild_keeps_the_week(plan, trigger, weekday):
    user, goal = plan
    day = DAYS[weekday]
    now = datetime.combine(day, time(12, 0), user.tz)
    before = db.program_days(goal["id"])
    TRIGGERS[trigger](user, goal)
    result = service.replan(user, db.get_goal(goal["id"]), day, now, True, trigger)
    _check(user, goal, before, result, day)


@pytest.fixture
def mix_plan(temp_db, empty_calendar, patch_oura):
    from modules.goals import mix
    from tests.test_goal_mixes import _onboard
    from core import onboarding
    patch_oura()
    person = users.get(db.add_user("9601", "Mixer"))
    start = WED - timedelta(days=15)
    _onboard(person, datetime.combine(start, time(9), person.tz), "learn to surf", days="4-5")
    goal = db.current_goal(person.id)
    service.activate(person, goal, start, datetime.combine(start, time(9), person.tz), True)
    db.set_onboarding(person.id, onboarding.DONE, at(9))
    assert mix.match("learn to surf")
    return person, db.get_goal(goal["id"])


@pytest.mark.parametrize("weekday", sorted(DAYS))
def test_a_mix_steered_mid_week_keeps_the_week(mix_plan, weekday):
    from modules.goals import mix
    person, goal = mix_plan
    day = DAYS[weekday]
    before = db.program_days(goal["id"])
    current = service.answers(goal)["mix"]
    weights, done = mix.steer(current["weights"], mix.read_steer("more flexibility, less running"), 5)
    db.set_goal_answer(goal["id"], "mix", {**current, "weights": weights}, "user")
    result = service.replan(person, db.get_goal(goal["id"]), day, datetime.combine(day, time(12), person.tz), True,
                            "mix")
    assert result["problem"] is None
    after = db.program_days(goal["id"])
    assert [d for d in after if d["date"] < day] == [d for d in before if d["date"] < day]
    week = next(d["week"] for d in before if d["date"] == day)
    if not result["from_next_week"] and any(d["sessions"] for d in before if d["week"] == week and d["date"] >= day):
        assert any(d["sessions"] for d in after if d["week"] == week and d["date"] >= day)


def test_sunday_off_on_a_wednesday_keeps_the_long_run(plan):
    """Their long run is on Sunday and they say Sundays off: the long day is theirs to choose separately (the generator
    keeps it, `_off_days`), so this week's long run survives on Sunday; it never just disappears."""
    user, goal = plan
    before = db.program_days(goal["id"])
    users.update_rules(user, {"rest_days": ["sunday"]})
    result = service.replan(user, db.get_goal(goal["id"]), WED, at(12), True, "days off: Sundays")
    _check(user, goal, before, result, WED)
    sunday = WED + timedelta(days=4)
    long_now = [x for d in db.program_days(goal["id"]) if d["date"] == sunday for x in d["sessions"] if x["type"] == "long"]
    assert long_now or result["long_moved"] or result["from_next_week"]


def test_the_range_line_says_next_week_when_this_week_is_kept():
    assert range_adapt.line(5, 4, next_week=True).startswith("Next week has 4 training days instead of 5")
    assert range_adapt.line(4, 5, next_week=True) == "Two steady weeks in a row, so next week goes up to 5 training days."
