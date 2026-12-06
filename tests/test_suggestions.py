"""One weekly suggestion (Commit C, 2026-12-06; core/suggestions.py): each rule, the cooldown, the 2-week start, quiet
hours, isolation, and the whole way through: asked Sunday evening, yes, the next 3 days with [Undo], undone."""
from datetime import date, datetime, time, timedelta

import pytest

from core import changes, db, nudges, patterns, suggestions, users
from evals.setups import history, novice_runs, set_up
from modules.goals import service
from programs.validate import validate_plan
from tests.conftest import call, needs_fixtures, say
from tests.test_replay import Chat, at, coach  # noqa: F401  (coach is a fixture)

pytestmark = needs_fixtures
TODAY = at(9).date()                       # the fixtures' day (a Wednesday)
STARTED = TODAY - timedelta(days=22)       # 3 weeks on the plan


@pytest.fixture
def planned(patch_oura, user):
    raw = patch_oura()
    history(raw, STARTED, novice_runs())
    goal = set_up(user, STARTED)
    return user, goal


def _days(goal):
    return db.program_days(goal["id"])


def _windows():
    return patterns._weeks(TODAY, 3)


def _edit(goal, change):
    """Change past program days in place (as adjust or the person would have) and save them."""
    days = _days(goal)
    change(days)
    db.save_program_days(goal["id"], days)


def _first(days, start, end, pred):
    return next(((d, x) for d in days if start <= d["date"] <= end and d["date"] < TODAY for x in d["sessions"]
                 if pred(d, x)), (None, None))


def _move_runs(goal, windows):
    """In each given window, the Thursday easy run moves to the free Friday (as edit_session does)."""
    def change(days):
        by = {d["date"]: d for d in days}
        for n in windows:
            start, end = _windows()[n]
            d, x = _first(days, start, end - timedelta(days=1), lambda d, x: x["discipline"] == "run" and
                          x["type"] in ("easy", "short") and not by.get(d["date"] + timedelta(days=1), {}).get(
                              "sessions") and d["date"].weekday() == 3)
            assert d is not None, "no Thursday run with a free Friday in that window"
            x["status"] = "rescheduled"
            by[d["date"] + timedelta(days=1)]["sessions"].append({**x, "status": "done", "moved_from":
                                                                  d["date"].isoformat()})
    _edit(goal, change)


def test_rule_1_the_same_move_two_weeks_in_three(planned):
    user, goal = planned
    _move_runs(goal, (1, 2))
    found = suggestions.same_move(user, TODAY)
    assert found["text"] == "Your Thursday easy run keeps landing on Friday. Want it on Fridays from now on?"


def test_rule_1_once_is_not_a_pattern(planned):
    user, goal = planned
    _move_runs(goal, (1,))
    assert suggestions.same_move(user, TODAY) is None


def test_rule_2_trained_two_hours_off_the_planned_time(planned):
    user, _ = planned
    db.set_profile(user.id, "preferred_time", "morning", "user", at(9))
    for back in (2, 5, 9):
        day = TODAY - timedelta(days=back)
        start = datetime.combine(day, time(7, 0), user.tz)
        db.set_daily_checkin(user.id, day, plan_json={"type": "run", "session": "easy run", "minutes": 40,
                                                      "start": start.isoformat()})
        db.add_device_workout(user.id, "apple", {"workout_type": "easy_run", "start": start.replace(hour=18),
                                                 "end": start.replace(hour=18, minute=40), "minutes": 40}, at(9))
    found = suggestions.time_off(user, TODAY)
    assert found["text"] == ("Most of your sessions happen around 6:00pm, not the 7:00am planned. Want your sessions "
                             "planned for the evening from now on?")


def test_rule_3_a_type_that_slips_gets_a_shorter_version(planned):
    user, goal = planned
    kind = next(x for d in _days(goal) if d["date"] > TODAY for x in d["sessions"]
                if x["type"] not in ("long", "race") and x["discipline"] == "run")["type"]

    def change(days):
        for n in (0, 1):
            start, end = _windows()[n]
            d, x = _first(days, start, end, lambda d, x: x["discipline"] == "run" and x["type"] == kind)
            x["status"] = "missed"
    _edit(goal, change)
    found = suggestions.skipped_type(user, TODAY)
    assert found and "slipped in 2 of the last 3 weeks. Want a shorter version, about" in found["text"]
    assert found["change"]["shorter"][f"run.{kind}"] > 0


def test_rule_4_fewer_days_done_three_weeks_running(planned):
    user, goal = planned

    def change(days):
        for d in days:
            if d["date"] < TODAY:
                for i, x in enumerate(d["sessions"]):
                    x["status"] = "done" if i == 0 and d["date"].weekday() in (1, 6) else "missed"
    _edit(goal, change)
    found = suggestions.fewer_days(user, TODAY)
    assert found and found["text"].startswith("The last 3 weeks each had fewer training days done than the 5 planned")
    assert found["change"] == {"days_per_week": 4}


def test_rule_5_more_done_than_planned_with_nothing_saying_easier(planned):
    user, goal = planned
    for back in range(1, 14):
        day = TODAY - timedelta(days=back)
        db.add_manual_workout(user.id, "walk", datetime.combine(day, time(12), user.tz),
                              datetime.combine(day, time(12, 30), user.tz), 30, None)
    assert suggestions.more_done(user, TODAY)["text"].startswith("You've been fitting in more than the plan")
    db.set_day_adjust(user.id, TODAY - timedelta(days=2), "easier", {"type": "walk"}, at(9))     # a sore day lately
    assert suggestions.more_done(user, TODAY) is None
    with db.connect() as conn:
        conn.execute("DELETE FROM day_adjust WHERE user_id = ?", (user.id,))
    db.add_limit(user.id, "knee", "pain", ["running_impact"], None, TODAY - timedelta(days=3), None)
    assert suggestions.more_done(user, TODAY) is None                                     # pain: no extra


def _adjusted(user) -> bool:
    with db.connect() as conn:
        return bool(conn.execute("SELECT COUNT(*) FROM day_adjust WHERE user_id = ?", (user.id,)).fetchone()[0])


def test_rules_go_in_priority_order(planned):
    user, goal = planned
    _move_runs(goal, (1, 2))
    db.set_profile(user.id, "preferred_time", "morning", "user", at(9))
    assert suggestions.check(user, TODAY, at(9))["rule"] == "same_move"


def test_nothing_before_two_full_weeks_and_only_sunday_evening(patch_oura, user):
    raw = patch_oura()
    history(raw, TODAY - timedelta(days=10), novice_runs())
    set_up(user, TODAY - timedelta(days=10))                               # 9 days on the plan
    sunday = TODAY + timedelta(days=(6 - TODAY.weekday()) % 7)
    assert not suggestions.due(user, datetime.combine(sunday, time(18, 30), user.tz))
    assert not suggestions.due(user, datetime.combine(sunday + timedelta(days=7), time(17, 30), user.tz))
    assert not suggestions.due(user, datetime.combine(sunday + timedelta(days=8), time(18, 30), user.tz))  # Monday
    assert suggestions.due(user, datetime.combine(sunday + timedelta(days=7), time(18, 30), user.tz))


def snap_before(user):
    """The days as they were at the yes (the undo snapshot)."""
    import json
    return [dict(d, date=date.fromisoformat(d["date"])) for d in json.loads(db.plan_undo(user.id)["days_json"])]


def _sunday_now(user):
    sunday = TODAY + timedelta(days=(6 - TODAY.weekday()) % 7)
    return datetime.combine(sunday, time(18, 30), user.tz)


def test_quiet_hours_hold_it_and_nothing_waits(planned):
    user, goal = planned
    _move_runs(goal, (1, 2))
    late = _sunday_now(user).replace(hour=23, minute=45)                     # past their 23:00 bedtime
    sent = []
    assert suggestions.send(user, late, sent.append) is False and not sent
    assert changes.waiting(user, late) is None
    assert any(n["kind"] == suggestions.KIND for n in db.nudges_on(user.id, late.date(), ("held", "dropped")))


def test_one_a_week_and_a_no_blocks_it_for_4_weeks(planned):
    user, goal = planned
    _move_runs(goal, (1, 2))
    now = _sunday_now(user)
    sent = []
    assert suggestions.send(user, now, sent.append) and len(sent) == 1
    assert [b.label for b in sent[0].buttons] == ["Yes", "No"]
    assert not suggestions.send(user, now + timedelta(minutes=30), sent.append)           # once a week
    t = type("T", (), {"user": user, "now": now + timedelta(minutes=5), "day": now.date(), "session_id": None,
                       "use_fixtures": True, "voice": False})
    assert changes.decide(t, "no")["text"] == "OK, I'll leave it as it is."
    assert suggestions.check(user, TODAY, now + timedelta(days=7)) is None or \
        suggestions.check(user, TODAY, now + timedelta(days=7))["rule"] != "same_move"     # blocked
    assert suggestions.check(user, TODAY, now + timedelta(days=29))["rule"] == "same_move"  # back after 4 weeks


def test_isolation_another_persons_moves_never_fire_for_them(planned, patch_oura):
    user, goal = planned
    other = users.get(db.add_user("7200", "Other"))
    other_goal = set_up(other, STARTED)
    _move_runs(other_goal, (1, 2))
    assert suggestions.same_move(other, TODAY) is not None
    assert suggestions.same_move(user, TODAY) is None and suggestions.check(user, TODAY, at(9)) is None or \
        suggestions.check(user, TODAY, at(9))["rule"] != "same_move"


def test_yes_moves_the_coming_days_shows_3_days_and_undo_puts_it_back(coach, chat_model, planned, monkeypatch):
    user, goal = planned
    _move_runs(goal, (1, 2))
    monkeypatch.setitem(suggestions.settings()["send"], "weekday", at(9).weekday())     # the fixtures' day: "Sunday"
    monkeypatch.setitem(suggestions.settings()["send"], "after", "08:00")
    before = _days(goal)
    asked = []

    def deliver(reply):
        asked.append(reply)
        coach.handle_event(user, reply.text, at(9))
    assert suggestions.send(user, at(9), deliver)
    chat = Chat(coach, user, chat_model)
    done = chat.send("yes", 9, 5)
    assert done.startswith("Done: your easy run is on Fridays from next week.\nYour next 3 days:"), done
    assert chat.buttons == ["Undo"]
    after = _days(goal)
    moves = service.answers(db.get_goal(goal["id"]))["weekday_moves"]
    discipline, kind = moves[0]["type"].split(".")
    this_week = next(d["week"] for d in after if d["date"] == TODAY)
    kept = [d for d in after if TODAY < d["date"] and d["week"] == this_week]
    assert {d["date"]: d["sessions"] for d in kept} == {d["date"]: d["sessions"] for d in snap_before(user)
                                                         if d["date"] in {k["date"] for k in kept}}    # this week stays
    coming = [d for d in after if d["date"] > TODAY + timedelta(days=1) and d["week"] != this_week]
    assert not any(d["date"].weekday() == 3 and any(x["discipline"] == discipline and x["type"] == kind
                                                    for x in d["sessions"]) and
                   not any(y["discipline"] == discipline for y in next(
                       (e for e in after if e["date"] == d["date"] + timedelta(days=1)), {"sessions": []})["sessions"])
                   for d in coming)
    t = service.template_of(goal)
    p, _ = service.profile_for(user, goal, t, after[0]["date"], at(9), True)
    assert validate_plan(after, p, t, goal["variant"]) == []
    import json
    snap = {date.fromisoformat(d["date"]): d["sessions"]                      # the days as they were at the yes
            for d in json.loads(db.plan_undo(user.id)["days_json"])}
    assert {d: x for d, x in snap.items() if d > TODAY} != {d["date"]: d["sessions"] for d in after if d["date"] > TODAY}
    chat.send("undo that plan change", 9, 7, [call("undo_plan_change"), say("")])
    assert service.answers(db.get_goal(goal["id"])).get("weekday_moves") is None
    restored = {d["date"]: d["sessions"] for d in _days(goal) if d["date"] > TODAY}
    assert restored == {d: x for d, x in snap.items() if d > TODAY}
    assert before is not None


def test_yes_to_a_shorter_version_caps_the_coming_sessions_and_a_rebuild_keeps_it(planned):
    user, goal = planned

    def change(days):
        for n in (0, 1):
            start, end = _windows()[n]
            d, x = _first(days, start, end, lambda d, x: x["discipline"] == "strength" and x["type"] == "lower")
            x["status"] = "missed"                     # missed sessions still count as load (the safety checks)
    _edit(goal, change)
    found = suggestions.skipped_type(user, TODAY)
    assert suggestions.passes(user, found["change"], TODAY, at(9), True)
    assert found["text"] == ("Your lower-body lift slipped in 2 of the last 3 weeks. Want a shorter version, about 30 "
                             "min, from now on?")
    db.add_pending_change(user.id, None, suggestions.KIND, {**found, "asked": found["text"]}, found["text"], at(9))
    t = type("T", (), {"user": user, "now": at(9, 5), "day": TODAY, "session_id": None, "use_fixtures": True,
                       "voice": False})
    done = changes.decide(t, "yes")
    assert done["applied"] and done["text"].startswith("Done: your lower-body lift is about 30 min from next week.")
    lifts = [x for d in _days(goal) if d["date"] > TODAY + timedelta(days=1) for x in d["sessions"]
             if x["discipline"] == "strength" and x["type"] == "lower"]
    assert lifts and all(x["amount"] <= 30 for x in lifts)
    assert service.replan_future(user, db.get_goal(goal["id"]), TODAY, at(9, 10), True, "test") is None
    assert all(x["amount"] <= 30 for d in _days(goal) if d["date"] > TODAY + timedelta(days=1) for x in d["sessions"]
               if x["discipline"] == "strength" and x["type"] == "lower")                  # every rebuild keeps it


def test_a_suggestion_that_would_break_a_safety_check_is_never_asked(planned):
    """Their Wednesday lower-body lift landed on Saturday twice, but a leg lift the day before the long run breaks the
    template's rule: the move is checked first (a dry run, nothing saved), fails, and isn't asked."""
    user, goal = planned

    def change(days):
        by = {d["date"]: d for d in days}
        for n in (0, 1):
            start, end = _windows()[n]
            d, x = _first(days, start, end, lambda d, x: x["discipline"] == "strength" and x["type"] == "lower"
                          and d["date"].weekday() == 2 and not by[d["date"] + timedelta(days=3)]["sessions"])
            d["sessions"].remove(x)
            by[d["date"] + timedelta(days=3)]["sessions"].append({**x, "status": "done",
                                                                  "moved_from": d["date"].isoformat()})
    _edit(goal, change)
    found = suggestions.same_move(user, TODAY)
    assert found and found["change"]["move"] == {"type": "strength.lower", "from": 2, "to": 5}
    before = _days(goal)
    assert not suggestions.passes(user, found["change"], TODAY, at(9), True)
    found_now = suggestions.check(user, TODAY, at(9), True)
    assert found_now is None or found_now["key"] != found["key"]
    assert _days(goal) == before                                                      # the check saved nothing
