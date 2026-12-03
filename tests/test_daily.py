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
    assert tick(p, 6, 45) == ([], [])                                           # asked once
    plan = coach.handle_text(p, "62%", at(6, 50))
    assert plan.text.splitlines()[0] == "Today: a 30-min walk at 7:15am (recovery 62%, so keep it easy)."
    assert plan.text.splitlines()[1].startswith("Eat a light snack 30–60 min before")
    assert [b.label for b in plan.buttons] == ["Sounds good", "Change it"]
    assert tick(p, 8) == ([], [])                                               # the plan went out as the reply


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


def test_no_answer_means_a_normal_day_saying_so(coach):
    p = person("none", "904")
    tick(p, 6, 30)
    assert tick(p, 7, 30) == ([], [])                                           # still waiting
    kinds, sent = tick(p, 8, 0)
    assert kinds == ["day_plan"]
    lines = sent[0].text.splitlines()
    assert lines[0] == "No answer from you yet, so I planned a normal day." and lines[1].startswith("Today: a 40-min easy run")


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
    kinds, sent = tick(p, 9, 30)
    assert kinds == ["activity_check"] and sent[0].text == "Did you get your 30-min walk in?"
    assert [b.label for b in sent[0].buttons] == ["Done", "Skipped", "Did something else"]
    done = coach.handle_text(p, sent[0].buttons[0].data, at(9, 31))
    assert done.text == "Nice work. Logged a 30-min walk at 7:15am."
    from connectors.manual import ManualSource
    assert len(ManualSource().workouts(p, at(9).date())) == 1


# --- the limits ---------------------------------------------------------------------------------------------------------

def test_limits_quiet_hours_three_a_day_ninety_minutes_apart_once_each_and_not_after_they_wrote(temp_db):
    p = person("none", "908")
    box = Outbox()
    say = lambda text, h, m=0: nudges.send(p, "test", Reply(text), at(h, m), box)       # noqa: E731
    assert not say("too early", 6, 0)                                            # before their 6:30 wake time
    assert say("first", 7) and not say("second", 8)                              # 90 minutes apart
    assert not say("first", 9)                                                   # never the same message twice
    assert say("second", 9) and say("third", 11) and not say("fourth", 13)       # at most 3 a day
    reasons = [n["reason"] for n in db.nudges_on(p.id, at(9).date(), "skipped")]
    assert reasons == ["quiet hours", "the last one was under 90 min ago", "the same message went out today",
                       "already 3 today"]
    q = person("none", "909")
    from core import chat_sessions
    session, _ = chat_sessions.touch(q, at(12))
    chat_sessions.log(q, session, at(12), "user", "hi")
    assert not nudges.send(q, "test", Reply("hello"), at(12, 30), box)          # they wrote in the last hour
    assert db.nudges_on(q.id, at(12).date(), "skipped")[0]["reason"] == "they wrote in the last 60 min"


def test_nothing_before_onboarding_is_done(temp_db):
    p = users.get(db.add_user("910", "New"))
    assert tick(p, 9) == ([], [])
