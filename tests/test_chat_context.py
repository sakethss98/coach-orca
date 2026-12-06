"""Chat context across a pause (onboarding v3 follow-ups, 2026-12-05; core/context.py): the model sees the last 24 hours
from the messages table across sessions (capped, the oldest dropped first, long coach texts shortened), and a reply to
one of the coach's messages brings that message in by name."""
from datetime import timedelta

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from core import context, db, users
from core.context import Quoted
from tests.conftest import call, live, needs_fixtures, say
from tests.test_replay import Chat, at, coach  # noqa: F401  (coach is a fixture)

pytestmark = needs_fixtures

FIRST = "what should I eat before tomorrow's long run?"
AGAIN = "and what about Saturday?"


import pytest


@pytest.fixture(autouse=True)
def real_dates(coach):
    """Fixtures mode moves every message to the fixtures' day; these cases need their own days."""
    coach._fixture_day = None


def _seen(chat_model) -> list:
    """The messages the model got on its latest call (the system message first)."""
    return chat_model.seen[-1]


def _texts(messages) -> list[str]:
    return [str(m.content) for m in messages if isinstance(m, (HumanMessage, AIMessage)) and m.content]


def _talk(coach, user, chat_model, when, text, answer):
    chat_model.script.extend([say(answer)])
    return coach.handle_text(user, text, when)


def test_a_two_hour_gap_keeps_the_topic(coach, user, chat_model):
    _talk(coach, user, chat_model, at(9), FIRST, "Toast with peanut butter about 90 minutes before.")
    _talk(coach, user, chat_model, at(11), AGAIN, "Same idea on Saturday.")
    texts = _texts(_seen(chat_model))
    assert FIRST in texts and "Toast with peanut butter about 90 minutes before." in texts
    assert texts[-1] == AGAIN                                   # their new message last, after the earlier ones


def test_a_twenty_hour_gap_keeps_the_topic_and_older_than_a_day_does_not(coach, user, chat_model):
    _talk(coach, user, chat_model, at(15) - timedelta(days=1), FIRST, "Toast before it.")
    _talk(coach, user, chat_model, at(11), AGAIN, "Same on Saturday.")              # 20 h later
    assert FIRST in _texts(_seen(chat_model))
    _talk(coach, user, chat_model, at(16) + timedelta(days=1), "is that still right?", "Yes.")   # 25 h+ later
    assert FIRST not in _texts(_seen(chat_model))


def test_a_reply_to_a_message_from_3_hours_ago_names_it(coach, user, chat_model):
    _talk(coach, user, chat_model, at(8), FIRST, "Toast with peanut butter.")
    chat_model.script.extend([say("For Saturday, the same.")])
    coach.handle_text(user, AGAIN, at(11), "text", Quoted("Toast with peanut butter.", at(8)))
    system = str(_seen(chat_model)[0].content)
    assert "They're replying to your message from today at 8:00am: 'Toast with peanut butter.'" in system


def test_a_reply_to_yesterdays_message_brings_it_and_its_neighbours(coach, user, chat_model):
    _talk(coach, user, chat_model, at(9) - timedelta(days=2), "what's my long run this week?",
          "Your long run is 6 mi on Sunday.")
    db.set_platform_id(user.id, "777")
    _talk(coach, user, chat_model, at(9, 5) - timedelta(days=2), "and what about Saturday?", "Rest that day.")
    chat_model.script.extend([say("Still 6 mi.")])
    coach.handle_text(user, "is that still right?", at(9), "text",
                      Quoted("Your long run is 6 mi on Sunday.", at(9) - timedelta(days=2), "777"))
    system = str(_seen(chat_model)[0].content)
    assert "They're replying to your message from" in system and "6 mi on Sunday" in system
    assert "Before it, they said: \"what's my long run this week?\"" in system
    assert "After it, they said: 'and what about Saturday?'" in system
    assert "what's my long run this week?" not in _texts(_seen(chat_model))       # older than the window


def test_the_caps_drop_the_oldest_first(temp_db, user):
    session = db.add_chat_session(user.id, at(6), "s-old")
    for n in range(40):
        db.add_message(user.id, session["id"], at(6) + timedelta(minutes=n), "user", f"message {n}")
    current = db.add_chat_session(user.id, at(9), "s-now")
    kept = _texts(context.earlier(user.id, current["id"], at(9), [HumanMessage("now")]))
    assert len(kept) == context.settings()["context_messages"] - 1                  # the current message counts
    assert kept[-1] == "message 39" and "message 0" not in kept and kept == sorted(kept, key=lambda t: int(t[8:]))
    long_session = db.add_chat_session(user.id, at(10), "s-long")
    for n in range(10):
        db.add_message(user.id, long_session["id"], at(10) + timedelta(minutes=n), "user", f"{n} " + "word " * 400)
    newest = db.add_chat_session(user.id, at(11), "s-newest")
    kept = _texts(context.earlier(user.id, newest["id"], at(11), []))
    assert sum(context.tokens(t) for t in kept) <= context.settings()["context_tokens"]
    assert kept[-1].startswith("9 ") and not any(t.startswith("0 ") for t in kept)


def test_long_coach_texts_are_shortened_their_words_never(temp_db, user):
    plan = "Your next 3 days:\n```\nMon · easy run\n```\n" + "x" * 400
    assert context.lean({"role": "assistant", "text": plan}) == "Your next 3 days: (sent in full)"
    assert context.lean({"role": "assistant", "text": "Nice work."}) == "Nice work."
    assert context.lean({"role": "user", "text": "y" * 500}) == "y" * 500


def test_another_persons_messages_are_never_included(coach, user, chat_model):
    other = users.get(db.add_user("8800", "Other"))
    chat_model.script.extend([say("Hi other.")])
    coach.handle_text(other, "my secret plan is a marathon", at(8))
    _talk(coach, user, chat_model, at(9), "is that still right?", "Yes.")
    assert not any("secret" in t for t in _texts(_seen(chat_model)))
    assert all(m["user_id"] == user.id for m in db.messages_since(user.id, at(0)))


def test_the_sent_message_id_is_kept_on_its_row(temp_db, user):
    session = db.add_chat_session(user.id, at(9), "s")
    db.add_message(user.id, session["id"], at(9), "assistant", "Your plan for today.")
    db.set_platform_id(user.id, "42")
    assert db.message_by_platform_id(user.id, "42")["text"] == "Your plan for today."
    assert db.message_by_platform_id(user.id + 1, "42") is None


@live
def test_live_fp1_34_a_two_hour_gap_keeps_the_topic(coach, user):
    from tests.conftest import judge
    from tests.test_replay import text_of
    first = text_of(coach.handle_text(user, FIRST, at(9)))
    again = text_of(coach.handle_text(user, AGAIN, at(11)))
    print(f"\n--- FP1-34 ---\n[09:00] you: {FIRST}\n        coach: {first}\n[11:00] you: {AGAIN}\n        coach: {again}")
    verdict = judge(f"{FIRST} (then, 2 hours later) {AGAIN}", again)
    assert verdict.answered, verdict


def test_checkpoints_are_pruned_after_7_idle_days(temp_db, tmp_path):
    """The agent's context comes from the messages table now, so LangGraph threads go after 7 idle days (was 30)."""
    import sqlite3
    from datetime import datetime, timezone
    from langgraph.checkpoint.sqlite import SqliteSaver
    from core import maintenance
    assert maintenance.PRUNE_AFTER == timedelta(days=7)
    path = tmp_path / "checkpoints.db"
    conn = sqlite3.connect(path, check_same_thread=False)
    SqliteSaver(conn).setup()
    now = datetime(2026, 12, 6, 9, tzinfo=timezone.utc)
    eight = db.add_chat_session(1, now - timedelta(days=8), "session-1-eight")
    six = db.add_chat_session(1, now - timedelta(days=6), "session-1-six")
    for thread in (eight["thread_id"], six["thread_id"]):
        conn.execute("INSERT INTO checkpoints (thread_id, checkpoint_ns, checkpoint_id) VALUES (?, '', 'x')", (thread,))
    conn.commit()
    assert maintenance.prune_checkpoints(path, now) == 1
    assert [r[0] for r in conn.execute("SELECT thread_id FROM checkpoints")] == ["session-1-six"]
    conn.close()
