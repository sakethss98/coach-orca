"""After onboarding (2026-12-03 audit): change any answer in chat, /memory lists them, logged workouts edited or
removed on any day, one device stopped without /delete."""
from datetime import timedelta

from core import apple, commands, db, onboarding, users
from tests.conftest import call, needs_fixtures, say
from tests.test_replay import Chat, at, coach  # noqa: F401  (fixture)
from tests.test_tool_rules import plan  # noqa: F401  (fixture)

pytestmark = needs_fixtures


def answered(user):
    for key, value in {"wake_time": "06:30", "bedtime": "23:00", "days_per_week": 5, "minutes_per_session": 45,
                       "zip": "60614", "long_session_day": "saturday"}.items():
        onboarding.save(user, key, value, at(6))
    onboarding.save(user, "work", {"days": ["mon", "tue", "wed", "thu", "fri"], "hours": "09:00-17:00"}, at(6))
    return users.get(user.id)


def test_change_an_answer_in_chat_confirms_in_one_line(coach, user, chat_model):
    user = answered(user)
    chat = Chat(coach, user, chat_model)
    work = chat.send("I work 8-4 now", 9, 0, [call("update_my_answer", text="I work 8-4 now"), say("")])
    assert work == "Updated: work Mon–Fri 8:00am–4:00pm."
    assert users.get(user.id).goals()["schedule"]["work_hours"] == "08:00-16:00"
    zipped = chat.send("new ZIP 75034", 9, 1, [call("update_my_answer", text="new ZIP 75034"), say("")])
    assert zipped == "Updated: ZIP 75034." and db.profile_answers(user.id)["zip"] == "75034"


def test_fewer_days_rebuilds_the_plan_and_shows_the_next_3_days(coach, user, chat_model, plan):
    chat = Chat(coach, users.get(user.id), chat_model)
    reply = chat.send("only 4 days a week now", 9, 0, [call("update_my_answer", text="only 4 days a week now"),
                                                       say("")])
    assert reply.startswith("Updated: 4 days a week.") and "Your next 3 days:" in reply
    from modules.goals import service
    assert service.answers(db.get_goal(plan["id"]))["days_per_week"] == 4
    for w in {d["week"] for d in db.program_days(plan["id"]) if d["date"] > at(9).date() + timedelta(days=7)}:
        assert sum(1 for d in db.program_days(plan["id"]) if d["week"] == w and d["sessions"]) <= 4


def test_memory_lists_their_answers_each_changeable(user):
    user = answered(user)
    text = commands.memory_text(user, at(9))
    assert "Your answers:" in text and "- 5 days a week" in text and "- Work Mon–Fri 9:00am–5:00pm" in text
    assert 'Change any of them by telling me, like "I work 8-4 now"' in text


def test_a_logged_workout_is_edited_or_removed_any_day_and_only_theirs(coach, user, chat_model):
    from connectors.manual import ManualSource
    old = at(9) - timedelta(days=3)
    w = ManualSource().add_workout(user, "walk", old.replace(hour=7), old.replace(hour=7, minute=30), 30, None)
    chat = Chat(coach, user, chat_model)
    edited = chat.send("my walk 3 days ago was 45 min", 9, 0, [
        call("edit_workout", day_text="3 days ago", workout="walk", minutes=45, start_time_text=None, new_type=None),
        say("")])
    assert edited.startswith("Updated: 45-min walk") or edited.startswith("Updated: 45 min")
    sam = users.get(db.add_user("222", "Sam"))
    db.delete_manual_workout(w["id"], sam.id)                                      # someone else's id: nothing
    assert db.manual_workouts_between(user.id, old.replace(hour=0), old.replace(hour=23))
    asked = chat.send("delete that walk from 3 days ago", 9, 1, [
        call("remove_workout", day_text="3 days ago", workout="walk"), say("")])
    assert asked.startswith("I'll remove ") and asked.endswith("from your log. OK?")   # a delete: asked first
    assert chat.send("yes", 9, 2).startswith("Removed ")
    assert not db.manual_workouts_between(user.id, old.replace(hour=0), old.replace(hour=23))


def test_stop_using_one_device_without_delete(coach, user, chat_model):
    users.update_rules(user, {"devices": ["oura", "whoop", "apple_watch"]})
    token = apple.token_for(user, at(9))
    chat = Chat(coach, users.get(user.id), chat_model)
    done = chat.send("stop using my Whoop", 9, 0, [call("stop_device", device="Whoop"), say("")])
    assert done == "Done: I won't use your Whoop anymore. What it already gave stays (/delete removes everything)."
    assert users.get(user.id).goals()["devices"] == ["oura", "apple_watch"]
    chat.send("I don't wear the watch anymore", 9, 1, [call("stop_device", device="Apple Watch"), say("")])
    assert apple.user_for(f"Bearer {token}") is None                                # the shortcuts stop at once
    assert users.get(user.id).goals()["devices"] == ["oura"] and users.get(user.id).wearable == "oura"
