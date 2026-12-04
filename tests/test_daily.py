"""The coach's day (core/daily.py, core/day_plan.py, core/nudges.py) with a fake clock: the daily question, the day
plan after the answer (or a normal day without one), the activity check, and the limits on coach-first messages."""
from datetime import timedelta

import pytest

from core import daily, day_plan, db, nudges, onboarding, users
from core.replies import Reply
from tests.conftest import needs_fixtures
from tests.test_replay import at, coach  # noqa: F401  (fixture)

pytestmark = needs_fixtures

ANSWERS = {"goal": "strength", "preferred_time": "morning", "wake_time": "06:30", "bedtime": "22:30",
           "work_hours": "09:00-17:00", "workdays": ["mon", "tue", "wed", "thu", "fri"]}


@pytest.fixture(autouse=True)
def code_wording(monkeypatch):
    """The model's rewording is left out here (code's own three lines are checked)."""
    monkeypatch.setattr(day_plan, "_worded", lambda text, user: text)


def person(wearable: str, chat: str, **answers):
    p = users.get(db.add_user(chat, "P"))
    db.set_setting(p.id, "wearable", wearable)
    for key, value in {**ANSWERS, **answers}.items():
        db.set_profile(p.id, key, value)
        onboarding.apply(users.get(p.id), key, value)
    db.set_onboarding(p.id, onboarding.DONE, at(6))
    return users.get(p.id)


class Outbox:
    def __init__(self):
        self.sent: list[Reply] = []

    def __call__(self, reply):
        self.sent.append(reply)


def tick(p, hour, minute=0):
    box = Outbox()
    kinds = daily.tick(users.get(p.id), at(hour, minute), box, use_fixtures=True)
    return kinds, box.sent


def test_a_whoop_user_is_asked_for_recovery_then_gets_the_plan(coach):
    p = person("whoop", "901")
    assert tick(p, 6, 15) == ([], [])                                           # before wake time: nothing
    kinds, sent = tick(p, 6, 30)
    assert kinds == ["daily_question"] and sent[0].text == "Morning! What's your Whoop recovery % today?"
    assert tick(p, 6, 40) == ([], [])                                           # asked once
    plan = coach.handle_text(p, "62%", at(6, 44))
    assert plan.text.splitlines()[0] == "Today: a 30-min walk at 7:00am (recovery 62%, so keep it easy)."
    assert plan.text.splitlines()[1].startswith("Eat a light snack 30–60 min before")
    assert [b.label for b in plan.buttons] == ["Sounds good", "Change it"]
    assert tick(p, 7, 20) == ([], [])                                           # the plan went out as the reply


def test_no_device_one_message_with_a_row_of_buttons_each(coach):
    p = person("none", "902")
    kinds, sent = tick(p, 6, 30)
    q = sent[0]
    assert q.text.startswith("Morning! How's your energy (1–5) and soreness (0–5)")
    assert [b.row for b in q.buttons] == ["energy"] * 5 + ["soreness"] * 6 + ["sleep"] * 5
    after_energy = coach.handle_text(p, "energy 4", at(6, 40))                  # a button press
    assert after_energy.text == "Got it. And your soreness and sleep hours?"
    assert {b.row for b in after_energy.buttons} == {"soreness", "sleep"}
    coach.handle_text(p, "soreness 1", at(6, 41))
    plan = coach.handle_text(p, "sleep 7.5", at(6, 42))
    assert plan.text.startswith("Today: 30 min of HIIT at 7:00am (energy 4, soreness 1, 7.5 h sleep, so a hard day")


def test_typed_all_at_once_works_too(coach):
    p = person("none", "903")
    tick(p, 6, 30)
    plan = coach.handle_text(p, "2 4 5", at(6, 35))
    assert plan.text.startswith("Today: a 30-min walk at 7:00am (energy 2, soreness 4, 5 h sleep, so keep it easy)")


def test_no_answer_the_plan_goes_30_min_before_the_window_or_after_90_min_whichever_is_first(coach):
    """Wake 6:30, window from 7:00: 30 min before it is 6:30, the moment it's asked, so the floor of 15 min wins."""
    p = person("none", "904")
    tick(p, 6, 30)
    assert tick(p, 6, 40) == ([], [])                                           # still waiting
    kinds, sent = tick(p, 6, 45)
    assert kinds == ["day_plan"]
    lines = sent[0].text.splitlines()
    assert lines[0] == "No answer from you yet, so I planned a normal day." and lines[1].startswith("Today: a 40-min easy run at 7:00am")
    assert db.nudges_on(p.id, at(9).date())[-1]["reason"] == "no answer to the question"   # sent despite the gap
    later = person("none", "911", wake_time="05:00")                            # window from 5:30: 90 min wins
    assert daily.plan_deadline(later, at(9).date(), at(5)) == at(5)  + timedelta(minutes=15)
    lunch = person("none", "912", preferred_time="lunch")                       # asked 10:00, window 11:30
    assert daily.plan_deadline(lunch, at(9).date(), at(10)) == at(11)          # 30 min before it, not 11:30


def test_a_synced_device_gets_the_plan_straight_away(coach):
    p = person("oura", "905")
    kinds, sent = tick(p, 6, 30)
    assert kinds == ["day_plan"] and sent[0].text.startswith("Today: ")
    assert "readiness" in sent[0].text.splitlines()[0]


def test_work_hours_and_a_lunch_trainer(coach):
    p = person("none", "906", preferred_time="lunch")
    db.set_daily_checkin(p.id, at(9).date(), energy=3, soreness=1, sleep_hours=7, answered_at=at(9))
    plan = day_plan.build(p, at(10), use_fixtures=True, word=False)
    assert plan.text.startswith("Today: a 40-min easy run at 11:30am")           # the lunch break, inside work hours


def test_the_activity_check_after_the_session_and_its_buttons(coach):
    p = person("whoop", "907")
    tick(p, 6, 30)
    coach.handle_text(p, "62", at(6, 50))                                       # walk 7:15-7:45
    assert tick(p, 8, 0) == ([], [])                                            # not yet: 30 min after it ends
    kinds, sent = tick(p, 9, 30)                                                # (their answer at 6:50: over an hour)
    assert kinds == ["activity_check"] and sent[0].text == "Did you get your 30-min walk in?"
    assert [b.label for b in sent[0].buttons] == ["Done", "Skipped", "Did something else"]
    done = coach.handle_text(p, sent[0].buttons[0].data, at(9, 31))
    assert done.text.splitlines() == ["Nice work. Logged a 30-min walk at 7:15am.",
                                      "In the next hour: 20–25 g protein and water."]     # no body data: no targets
    from connectors.manual import ManualSource
    assert len(ManualSource().workouts(p, at(9).date())) == 1


# --- the limits ---------------------------------------------------------------------------------------------------------

def test_limits_quiet_hours_four_a_day_ninety_minutes_apart_once_each_and_not_after_they_wrote(temp_db):
    p = person("none", "908")
    box = Outbox()
    say = lambda kind, text, h, m=0: nudges.send(p, kind, Reply(text), at(h, m), box)       # noqa: E731
    assert not say("a", "too early", 6, 0)                                       # before their 6:30 wake time
    assert say("b", "first", 7) and not say("c", "second", 8)                    # 90 minutes apart
    assert not say("d", "first", 9)                                              # never the same message twice
    assert say("c", "second", 9) and say("e", "third", 11)
    assert not say("f", "fourth", 13)                                            # the morning plan is still to come
    db.log_nudge(p.id, at(9).date(), "day_plan", "Today: ...", "reply", "after their answer", at(13, 10))
    assert say("f", "fourth", 14, 45) and not say("g", "fifth", 16, 30)        # at most 4 a day
    held = {n["kind"]: n["reason"] for n in db.nudges_on(p.id, at(9).date(), "held")}
    assert held == {"a": "quiet hours", "c": "the last one was under 90 min ago", "d": "the same message went out today",
                    "f": "keeping room for 1 more important today", "g": "already 4 today"}
    assert db.nudges_on(p.id, at(9).date())[1]["reason"] == "after being held (the last one was under 90 min ago)"
    q = person("none", "909")
    from core import chat_sessions
    session, _ = chat_sessions.touch(q, at(12))
    chat_sessions.log(q, session, at(12), "user", "hi")
    assert not nudges.send(q, "test", Reply("hello"), at(12, 30), box)          # they wrote in the last hour
    assert db.nudges_on(q.id, at(12).date(), "held")[0]["reason"] == "they wrote in the last 60 min"


def test_a_plan_sent_as_their_reply_is_not_a_coach_first_message(coach):
    p = person("whoop", "913")
    tick(p, 6, 30)                                                              # the question: coach-first, 1 of 3
    coach.handle_text(p, "62", at(6, 50))                                       # the plan: a reply
    assert [n["kind"] for n in db.nudges_on(p.id, at(9).date())] == ["daily_question"]
    assert [n["kind"] for n in db.nudges_on(p.id, at(9).date(), "reply")] == ["day_plan"]
    assert nudges.why_not(p, "something else", at(8, 5)) is None                # their answer at 6:50 is over an hour
                                                                                # ago, and the reply took no slot


def test_a_held_activity_check_goes_once_the_hour_has_passed_or_is_dropped_at_quiet_hours(coach):
    from core import chat_sessions
    p = person("whoop", "914")
    tick(p, 6, 30)
    coach.handle_text(p, "62", at(6, 50))                                       # walk 7:15-7:45; check from 8:15
    session, _ = chat_sessions.touch(p, at(8, 10))
    chat_sessions.log(p, session, at(8, 10), "user", "thanks")                  # they wrote at 8:10
    assert tick(p, 8, 30) == ([], [])                                           # held: they wrote in the last hour
    assert db.nudges_on(p.id, at(9).date(), "held")[0]["kind"] == "activity_check"
    kinds, _ = tick(p, 9, 15)
    assert kinds == ["activity_check"]
    assert db.nudges_on(p.id, at(9).date())[-1]["reason"] == "after being held (they wrote in the last 60 min)"
    q = person("whoop", "915", bedtime="21:00")
    tick(q, 6, 30)
    coach.handle_text(q, "62", at(6, 50))
    session, _ = chat_sessions.touch(q, at(20, 30))
    chat_sessions.log(q, session, at(20, 30), "user", "hi")
    for h, m in ((20, 45), (21, 15)):
        tick(q, h, m)
    dropped = db.nudges_on(q.id, at(9).date(), "dropped")
    assert [n["kind"] for n in dropped] == ["activity_check"] and dropped[0]["reason"] == "still held when quiet hours began"


def test_a_synced_workout_over_the_planned_session_marks_it_done_without_asking(coach, patch_oura):
    patch_oura(workouts=[("walking", "07:20", "07:50")])
    p = person("oura", "916")
    tick(p, 6, 30)                                                              # Oura: the plan straight away
    plan = db.daily_checkin(p.id, at(9).date())["plan_json"]
    kinds, sent = tick(p, 10)
    assert "activity_check" not in kinds
    done = db.daily_checkin(p.id, at(9).date())["plan_json"]
    assert done["status"] == "done" and done["done_by"] == "oura" and plan["start"]


def test_nothing_before_onboarding_is_done(temp_db):
    p = users.get(db.add_user("910", "New"))
    assert tick(p, 9) == ([], [])
