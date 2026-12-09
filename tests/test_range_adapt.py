"""Days a week as a range (onboarding v3, part B, 2026-12-05): the plan uses the top, the coach moves toward the
bottom after a short week and back up after two steady ones, one day a week at most, in neutral words."""
from datetime import date, timedelta

import pytest

from core import reply_rules
from modules.goals import range_adapt

FULL = {"planned": 4, "done": 4, "missed": 0}
SHORT = {"planned": 4, "done": 2, "missed": 2}
MOSTLY = {"planned": 4, "done": 3, "missed": 1}


@pytest.mark.parametrize("current, low, high, weeks, after", [
    (4, 3, 4, [FULL, SHORT], 3),           # a short week: one day less
    (3, 3, 4, [FULL, SHORT], 3),           # never below the bottom
    (3, 3, 4, [FULL, FULL], 4),            # two steady weeks: one back up
    (4, 3, 4, [FULL, FULL], 4),            # never above the top
    (3, 3, 4, [SHORT, FULL], 3),           # one full week isn't two
    (4, 3, 4, [FULL, MOSTLY], 4),          # 3 of 4 (75%) and one miss: no change
    (4, 4, 4, [SHORT, SHORT], 4),          # one number, not a range: never moves
    (5, 3, 6, [FULL, {"planned": 0, "done": 0, "missed": 0}], 5),     # nothing planned last week: no change
])
def test_decide(current, low, high, weeks, after):
    assert range_adapt.decide(current, low, high, weeks) == after


def test_tally_counts_done_and_missed_only():
    monday = date(2026, 12, 7)
    days = [{"date": monday, "sessions": [{"status": "done"}, {"status": "removed"}]},
            {"date": monday + timedelta(days=2), "sessions": [{"status": "missed"}, {"status": "skipped"}]},
            {"date": monday + timedelta(days=9), "sessions": [{"status": "missed"}]}]
    assert range_adapt.tally(days, monday, monday + timedelta(days=6)) == {"planned": 2, "done": 1, "missed": 1}


def test_week_of_is_the_last_full_week():
    assert range_adapt.week_of(date(2026, 12, 10)) == (date(2026, 11, 30), date(2026, 12, 6))


@pytest.mark.parametrize("before, after", [(4, 3), (3, 4), (5, 4)])
def test_the_lines_pass_the_no_guilt_rule(before, after):
    for what in ("training days", "run days", "lift days"):
        said = range_adapt.line(before, after, what)
        assert said and not reply_rules.GUILT.search(said), said
        assert str(after) in said


def test_no_line_when_nothing_changed():
    assert range_adapt.line(4, 4) is None


def test_a_short_week_moves_a_saved_plan_to_the_bottom_of_the_range_and_says_so_once(temp_db, empty_calendar,
                                                                                         monkeypatch):
    from datetime import datetime
    from core import db, onboarding, users
    from modules.goals import service, signals
    from tests.conftest import needs_fixtures  # noqa: F401
    monkeypatch.setattr(signals, "history", lambda *a, **k: {"run": {"weekly": [16.0] * 3, "longest_30d": 6.0}})
    monkeypatch.setattr(signals, "runs", lambda *a, **k: [])
    monkeypatch.setattr(onboarding, "_worded", lambda text, facts: text)
    person = users.get(db.add_user("9003", "Range"))
    now = datetime(2026, 12, 4, 18, 10, tzinfo=person.tz)
    for key, value in {"persona": "fit", "run_days": "3-4", "minutes_per_session": 45, "weekly_miles": 10,
                       "focus": "consistent", "places": ["outdoors"], "zip": "75035", "limits": "none",
                       "wake_time": "07:00", "bedtime": "22:30", "preferred_time": "morning",
                       "work": "mon-fri 09:00-17:00", "devices": [], "consent": True}.items():
        onboarding.save(person, key, value, now)
    onboarding.plan_message(person, now, use_fixtures=True)
    goal = db.current_goal(person.id)
    service.activate(person, goal, now.date(), now, True)
    days = db.program_days(goal["id"])
    first_monday = next(d["date"] for d in days if d["date"].weekday() == 0 and d["date"] > now.date())
    week = [d for d in days if first_monday <= d["date"] < first_monday + timedelta(days=7)]
    for n, x in enumerate(x for d in week for x in d["sessions"]):
        x["status"] = "done" if n == 0 else "missed"                             # a short week
    service._save(goal, days)
    monday = first_monday + timedelta(days=7)
    later = datetime.combine(monday, now.timetz())
    said = service.adapt_range(users.get(person.id), db.get_goal(goal["id"]), monday, later, True)
    assert said and said.startswith("This week has 3 run days instead of 4") and not reply_rules.GUILT.search(said)
    assert service.answers(db.get_goal(goal["id"]))["run_days"] == 3
    assert service.adapt_range(users.get(person.id), db.get_goal(goal["id"]), monday, later, True) is None   # once
    from core import day_plan
    assert day_plan._range_note(users.get(person.id)) == f"\n{said}" and not day_plan._range_note(users.get(person.id))
