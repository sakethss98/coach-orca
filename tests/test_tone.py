"""When someone is rude to the coach (Fix pass 1, 3.3; core/tone.py, skills/rude.md)."""
from core import alerts, daily, db, onboarding, tone, users
from core.replies import Reply
from tests.conftest import needs_fixtures, say
from tests.test_replay import Chat, at, coach  # noqa: F401  (fixture)

pytestmark = needs_fixtures


def system_of(chat_model) -> str:
    return chat_model.seen[-1][0].content


def test_only_abuse_aimed_at_the_coach_counts():
    assert tone.is_rude("you're useless") and tone.is_rude("shut up") and tone.is_rude("stupid bot")
    assert not tone.is_rude("today's run was fucking hard") and not tone.is_rude("I feel useless today")


def test_rude_out_of_nowhere(coach, user, chat_model):
    chat_model.script = [say("Not cool. I'm on your side here. Next up: an easy run this evening.")]
    reply = coach.handle_text(user, "you're useless", at(9))
    text = reply.text if isinstance(reply, Reply) else reply
    assert text.startswith("Not cool.")
    assert not isinstance(reply, Reply) or not reply.buttons      # no pause offer: pause only when they ask
    assert "Tone: rude_today 1, coach_mistake false, short_mode false." in system_of(chat_model)


def test_after_a_coach_mistake_it_owns_it_and_no_buttons(coach, user, chat_model):
    chat = Chat(coach, user, chat_model)
    for minute in (0, 1):
        chat.send("what's left to eat today", 9, minute, [say("Which meal are you planning next?")])
    chat_model.script = [say("Fair, I asked you the same thing twice. That's on me. Let's keep it respectful though.")]
    reply = coach.handle_text(user, "screw this, I already told you my days", at(9, 2))
    assert "coach_mistake true" in system_of(chat_model)
    assert not isinstance(reply, Reply) or not reply.buttons


def test_stop_and_pause_are_honored_at_once_and_keep_going_resumes(coach, user):
    users.update_rules(user, {})
    db.set_onboarding(user.id, onboarding.DONE, at(6))
    for key, value in {"preferred_time": "morning", "wake_time": "06:30"}.items():
        db.set_profile(user.id, key, value)
    paused = coach.handle_text(user, "pause today", at(9))
    assert paused.text == tone.PAUSED_TEXT
    assert daily.tick(users.get(user.id), at(10), lambda r: None, use_fixtures=True) == []
    resumed = coach.handle_text(user, "keep going", at(10, 5))
    assert resumed.text == tone.KEEP_GOING_TEXT and not tone.paused_today(users.get(user.id), at(10).date())


def test_the_second_time_is_short_and_alerts_the_admin(coach, user, chat_model):
    sent = []
    alerts.set_sender(sent.append)
    try:
        chat_model.script = [say("Not cool. Next up: an easy run tonight.")]
        coach.handle_text(user, "you're useless", at(9))
        chat_model.script = [say("Let's keep it respectful.\nYour easy run is still on for tonight."),
                             say("Respectful, please. Easy run tonight.")]
        second = coach.handle_text(user, "shut up you stupid bot", at(9, 5))
    finally:
        alerts.set_sender(None)
    text = second.text if isinstance(second, Reply) else second
    assert any("short_mode true" in call[0].content for call in chat_model.seen) and len(text.splitlines()) == 1
    assert [s for s in sent if s.startswith("⚠️ abuse")] and len([s for s in sent if "abuse" in s]) == 1
    chat_model.script = [say("Lunch is up to you.")]
    coach.handle_text(user, "what's left to eat today", at(9, 10))                  # not rude: short mode ends
    assert not tone.short_mode(users.get(user.id))


def test_rude_and_asking_to_stop_is_honored_at_once(coach, user):
    reply = coach.handle_text(user, "shut up and stop messaging me today", at(9))
    assert reply.text == f"{tone.BOUNDARY} {tone.PAUSED_TEXT}"
    assert tone.paused_today(users.get(user.id), at(9).date())
