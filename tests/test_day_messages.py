"""The coach-first day on a fake clock (2026-12-04): the reminder 15 min before the session (move, skip), food
check-ins, the cap of 4 with its priority (morning > reminder > post-workout or activity check > food)."""
from datetime import timedelta

import pytest

from core import daily, db, food_checkins, nudges, onboarding, reminders, users
from tests.conftest import needs_fixtures
from tests.test_replay import Chat, at, coach  # noqa: F401  (fixture)

pytestmark = needs_fixtures


@pytest.fixture
def person(user):
    """Onboarded, no device (the morning question), up 6:30, bed 10:30pm, no calendar or work in the way."""
    db.set_onboarding(user.id, onboarding.DONE, at(6))
    users.update_rules(user, {"caffeine_tips": False, "schedule": {"bedtime": "22:30", "wake_time": "06:30",
                                                                    "preferred_time": "evening"}})
    for key, value in {"wake_time": "06:30", "bedtime": "22:30", "preferred_time": "evening", "work": "none"}.items():
        onboarding.save(user, key, value, at(6))
    db.set_setting(user.id, "wearable", "none")
    return users.get(user.id)


def plan_at(person, hh, mm=0, minutes=40, kind="easy_run", words="a 40-min easy run", status=None):
    plan = {"type": kind, "session": words, "start": at(hh, mm).isoformat(), "minutes": minutes}
    db.set_daily_checkin(person.id, at(9).date(), plan_json={**plan, **({"status": status} if status else {})})


def morning_done(person):
    """The morning question was answered and the plan went out as the reply."""
    db.log_nudge(person.id, at(9).date(), "daily_question", "How's your energy?", "sent", "due", at(6, 30))
    db.log_nudge(person.id, at(9).date(), "day_plan", "Today: ...", "reply", "after their answer", at(6, 40))


def logs_food(person, days_back=1):
    db.add_food(person.id, "poha", {"entry_type": "meal", "est_calories": 400, "est_protein_g": 12},
                at(8) - timedelta(days=days_back))


# --- the reminder ----------------------------------------------------------------------------------------------

def test_the_reminder_15_minutes_before_with_ready_move_skip(person):
    plan_at(person, 18)
    morning_done(person)
    sent = []
    assert "reminder" not in daily.tick(person, at(17, 30), sent.append)              # not yet
    assert "reminder" in daily.tick(person, at(17, 45), sent.append)
    reminder = sent[-1]
    assert reminder.text == "Your 40-min easy run is at 6:00pm."
    assert [b.label for b in reminder.buttons] == ["Ready", "Move it", "Skip today"]
    assert "reminder" not in daily.tick(person, at(17, 50), sent.append)               # once per start


def test_no_reminder_when_the_session_is_already_done(person):
    plan_at(person, 18, status="done")
    morning_done(person)
    assert reminders.due(person, at(17, 45)) is None
    assert "reminder" not in daily.tick(person, at(17, 45), lambda r: None)


def test_skip_today_marks_it_skipped(coach, person, chat_model):
    plan_at(person, 18)
    reply = Chat(coach, person, chat_model).send(reminders.SKIP, 17, 46)
    assert reply.startswith("Skipped for today.")
    assert db.daily_checkin(person.id, at(9).date())["plan_json"]["status"] == "skipped"
    assert reminders.due(person, at(17, 50)) is None


def test_move_it_offers_only_times_that_fit_and_a_move_takes_the_reminder_with_it(coach, person, chat_model):
    plan_at(person, 18)
    chat = Chat(coach, person, chat_model)
    offered = chat.send(reminders.MOVE, 17, 46)
    assert offered == "These fit your day:" and len(chat.buttons) == 2
    from core import day_plan
    cutoff = day_plan.cutoff(person, at(9).date(), "easy_run")                  # 8:30pm: 2 h before a 10:30pm bed
    for label in chat.buttons:
        start = reminders._time_of(label, at(9).date(), person.tz, at(17, 46))
        assert start > at(17, 46) and start + timedelta(minutes=40) <= cutoff
    late = chat.send("move my run to 8pm", 17, 47)
    assert late.startswith("8:00pm is past your cutoff for a 40-min easy run before bed (7:50pm is the latest "
                           "start).") and "The nearest time that fits is" in late
    moved = chat.send("move my run to 6:30pm", 17, 48)
    assert moved == "Moved to 6:30pm. Have a light snack around 5:00pm, like a banana or toast." or \
        moved.startswith("Moved to 6:30pm. If you're hungry")
    assert reminders.due(person, at(18, 10)) is None                              # not at the old time
    assert reminders.due(person, at(18, 15)).text == "Your 40-min easy run is at 6:30pm."


# --- food check-ins ----------------------------------------------------------------------------------------------

def test_someone_who_never_logs_food_gets_no_food_check_ins(person):
    assert food_checkins.due(person, at(13, 45)) is None
    assert food_checkins.due(person, at(17, 30)) is None


def test_no_lunch_by_1_30pm(person):
    logs_food(person)
    db.add_food(person.id, "oats", {"entry_type": "meal", "est_calories": 350, "est_protein_g": 10}, at(7, 30))
    plan_at(person, 17)
    assert food_checkins.due(person, at(13, 0)) is None
    kind, reply = food_checkins.due(person, at(13, 30))
    assert reply.text == ("Haven't seen lunch yet. Log it, or grab something with about 25 g protein before your "
                          "5:00pm run.")


def test_protein_under_half_by_5pm_names_one_of_their_own_foods(person, monkeypatch):
    monkeypatch.setattr(food_checkins, "protein_target", lambda *a: 110)
    for back in (1, 2, 3):
        db.add_food(person.id, "greek yogurt", {"entry_type": "snack", "est_calories": 150, "est_protein_g": 20},
                    at(15) - timedelta(days=back))
    db.add_food(person.id, "toast", {"entry_type": "meal", "est_calories": 300, "est_protein_g": 8}, at(12))
    kind, reply = food_checkins.due(person, at(17, 5))
    assert reply.text.startswith("You're at 8 g of protein, under half of your 110 g.")
    assert reply.text.endswith("Your usual greek yogurt would add about 20 g.")


# --- the cap of 4 and the priority ---------------------------------------------------------------------------------

def test_a_full_day_hits_the_cap_and_the_food_check_in_gives_way(person):
    logs_food(person)
    plan_at(person, 18)
    sent = []
    morning_done(person)
    db.log_nudge(person.id, at(9).date(), "post_workout", "Nice one.", "sent", "due", at(9, 0))
    daily.tick(person, at(13, 45), sent.append)                  # lunch check: room only for the reminder + check
    food = [n for n in db.nudges_on(person.id, at(9).date(), "held") if n["kind"] == "food_checkin"]
    assert food and food[0]["reason"] == "keeping room for 2 more important today" and not sent
    assert "reminder" in daily.tick(person, at(17, 45), sent.append)                 # 3 of 4
    db.set_daily_checkin(person.id, at(9).date(), plan_json={
        **db.daily_checkin(person.id, at(9).date())["plan_json"]})
    assert "activity_check" in daily.tick(person, at(19, 15), sent.append)          # 4 of 4
    assert len(db.nudges_on(person.id, at(9).date())) == 4
    assert nudges.why_not(person, "anything", at(19, 20)) == "already 4 today"
    assert daily.tick(person, at(19, 30), sent.append) == []


def test_pause_stops_every_coach_first_message(person):
    users.update_rules(person, {"paused_on": at(9).date().isoformat()})
    assert nudges.why_not(users.get(person.id), "x", at(12)) == "paused today"


def test_no_protein_check_in_without_food_targets(person):
    logs_food(person)
    assert food_checkins.protein_target(person, at(17, 5), False) is None        # no age, weight, height: no targets
    assert food_checkins.due(person, at(17, 5)) is None


def test_no_reminder_when_the_plan_itself_just_named_the_time(person):
    plan_at(person, 18)
    db.log_nudge(person.id, at(9).date(), "day_plan", "Today: ...", "sent", "no answer", at(17, 30))
    assert reminders.due(person, at(17, 45)) is None
