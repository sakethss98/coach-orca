"""What we learn (Commit B, 2026-12-06): the seven questions from one person's rows, read-only, and the model cost per
person. A seeded person; a second person whose rows must never show."""
import json
from datetime import date, datetime, timedelta

import pytest

from core import db, patterns, users

TODAY = date(2026, 12, 6)                    # a Sunday


def _at(day: date, hour: int, minute: int = 0, user=None):
    return datetime.combine(day, datetime.min.time(), (user or users.default()).tz).replace(hour=hour, minute=minute)


def _seed(user, secret: str = "") -> dict:
    """Three weeks of a plan: Tue easy run, Thu lower-body lift (slips), Sat long run; week 2's Tue run moved to Wed;
    a run done on one slipped Thursday; day plans at 7:00 trained at 10:00; food some days; a morning message
    answered once."""
    goal = db.add_goal(user.id, f"{secret}plan", "steady", None, "active")
    days = []
    for n, monday in enumerate(TODAY - timedelta(days=d) for d in (20, 13, 6)):
        for k in range(7):
            day = monday + timedelta(days=k)
            sessions = []
            if k == 1:
                sessions = [{"discipline": "run", "type": "easy", "amount": 5.0,
                             "status": "rescheduled" if n == 1 else "done"}]
            if k == 2 and n == 1:
                sessions = [{"discipline": "run", "type": "easy", "amount": 5.0, "status": "done",
                             "moved_from": (day - timedelta(days=1)).isoformat()}]
            if k == 3:
                sessions = [{"discipline": "strength", "type": "lower", "amount": 40.0, "status": "skipped"}]
            if k == 5:
                sessions = [{"discipline": "run", "type": "long", "amount": 8.0, "status": "done"}]
            days.append({"date": day, "week": n + 1, "tweek": 1, "phase": "base", "anchor": k == 6,
                         "sessions": sessions})
    db.save_program_days(goal["id"], days)
    thursday = TODAY - timedelta(days=17)
    db.add_manual_workout(user.id, "easy_run", _at(thursday, 18, user=user), _at(thursday, 18, 40, user), 40, None)
    for back in (2, 4, 9):
        day = TODAY - timedelta(days=back)
        db.set_daily_checkin(user.id, day, plan_json={"type": "run", "session": "easy run", "minutes": 40,
                                                      "start": _at(day, 7, user=user).isoformat()})
        db.add_device_workout(user.id, "apple", {"workout_type": "easy_run", "start": _at(day, 10, user=user),
                                                 "end": _at(day, 10, 40, user), "minutes": 40}, _at(day, 11, user=user))
    for back, hour, text in ((1, 8, f"{secret}oats"), (1, 13, f"{secret}dal and rice"), (2, 8, f"{secret}oats"),
                             (8, 19, f"{secret}paneer wrap")):
        db.add_food(user.id, text, {"entry_type": "meal", "est_protein_g": 30, "est_calories": 500},
                    _at(TODAY - timedelta(days=back), hour, user=user))
    for back, answered in ((1, True), (2, False)):
        day = TODAY - timedelta(days=back)
        db.log_nudge(user.id, day, "day_plan", f"{secret}Your plan", "sent", "send time", _at(day, 7, user=user))
        if answered:
            session = db.add_chat_session(user.id, _at(day, 7, 30, user), f"s-{user.id}-{back}")
            db.add_message(user.id, session["id"], _at(day, 7, 30, user), "user", f"{secret}Sounds good")
    db.add_memory(user.id, f"{secret}more stretching please", "preference")
    return goal


@pytest.fixture
def two(temp_db):
    me = users.default()
    other = users.get(db.add_user("7100", "Other"))
    _seed(me)
    _seed(other, secret="zz")
    db.add_food(other.id, "zz extra", {"entry_type": "meal", "est_protein_g": 5}, _at(TODAY - timedelta(days=3), 9))
    return me, other


def test_1_planned_sessions_done_skipped_moved_and_done_differently(two):
    me, _ = two
    weeks = patterns.follow_through(me.id, TODAY, 3)
    assert [w["planned"] for w in weeks] == [3, 4, 3]
    assert weeks[0]["done_differently"] == 1 and weeks[0]["skipped"] == 0           # a run on the slipped Thursday
    assert weeks[1]["moved"] == 1 and weeks[1]["done"] == 2 and weeks[1]["skipped"] == 1


def test_2_what_slips_by_type_and_weekday(two):
    s = patterns.slips(two[0].id, TODAY, 3)
    assert s["by_type"]["strength.lower"] == (3, 3) and s["by_type"]["run.long"] == (0, 3)
    assert s["by_weekday"]["Thu"] == (3, 3)


def test_3_planned_vs_actual_start(two):
    t = patterns.timing(two[0].id, TODAY, 3)
    assert t["compared"] == 3 and t["median_off_min"] == 180 and t["off_2h"] == 3


def test_4_and_5_food_log_days_meals_missing_most_eaten_and_protein(two):
    me, _ = two
    f = patterns.food_logging(me.id, TODAY, 3)
    assert [w["days_logged"] for w in f["weeks"]] == [0, 1, 2] and f["meal_missing"]["lunch"] == 2
    m = patterns.food_most(me.id, TODAY, 3, targets_for=lambda day: 50)
    assert m["top"][0] == ("oats", 2) and (m["protein_reached"], m["protein_days_known"]) == (1, 3)


def test_6_coach_first_messages_answered_within_two_hours(two):
    assert patterns.nudge_replies(two[0].id, TODAY, 3) == {"day_plan": (1, 2)}


def test_7_what_they_asked_for_in_their_words(two):
    assert ("saved fact", "more stretching please") in patterns.asked_for(two[0].id, TODAY, 3)


def test_the_report_reads_only_their_rows_and_writes_nothing(two, monkeypatch):
    from scripts import person_patterns
    me, _ = two
    monkeypatch.setattr(person_patterns, "_protein_target", lambda user: (lambda day: None))
    tables = ["program_days", "food_log", "nudge_log", "messages", "memory", "runs", "daily_checkins", "profile"]
    with db.connect() as conn:
        before = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
    text = person_patterns.report(me.id, 3, TODAY)
    with db.connect() as conn:
        after = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
    assert before == after                                                          # nothing written
    assert "zz" not in text and "oats" in text                                      # one person's rows only
    assert "Gaps" in text and all(fix in text for _, _, fix in patterns.GAPS)


def test_person_cost_counts_their_calls_and_leaves_out_the_judge(two):
    from scripts import person_cost
    me, other = two
    db.log_run("agent", "gpt-6.1-terra", {}, {}, me.id, job="agent", input_tokens=10_000, output_tokens=200)
    db.log_run("judge", "gpt-6.2-sol", {}, {}, me.id, job="judge", input_tokens=10_000, output_tokens=200)
    db.log_run("agent", "gpt-6.1-terra", {}, {}, other.id, job="agent", input_tokens=99_000, output_tokens=200)
    c = person_cost.costs(me.id, 7, datetime.now())
    assert c["calls"] == 1 and round(c["total"], 4) == round(10_000 / 1e6 * 1.00 + 200 / 1e6 * 5.00, 4)
    assert "agent" in person_cost.report(me.id, 7) and "judge" not in person_cost.report(me.id, 7)
