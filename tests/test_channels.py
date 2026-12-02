"""The channel layer (M5 Part B, channels/base.py): one receive() for every chat app, and the Telegram adapter.

The adapter only turns an update into an Inbound and sends text; who the sender is, invites, repeats, commands,
voice notes, text and failures are handled the same way for any channel.
"""
import asyncio
import sqlite3
from types import SimpleNamespace

import pytest

from channels import telegram as tg
from channels.base import FAILED, Audio, Button, Inbound, command_of, receive
from core import alerts, db, users
from tests.conftest import call, needs_fixtures, say
from tests.test_replay import at, coach  # noqa: F401  (fixture)

pytestmark = needs_fixtures


class FakeChannel:
    name = "telegram"

    def __init__(self):
        self.sent = []

    async def send(self, address, text, buttons=None):
        self.sent.append((address, text))


def text(address, body, message_id="m1", hour=9):
    return Inbound("telegram", address, message_id, at(hour), text=body, first_name="Sam")


def run(coach, inbound, channel=None, status=None):
    channel = channel or FakeChannel()
    return asyncio.run(receive(coach, channel, inbound, status)), channel


def test_commands_are_read_from_the_first_word():
    assert command_of("/help") == "help" and command_of("/start@coachbot abc") == "start"
    assert command_of("had eggs") is None and command_of(None) is None


def test_an_unknown_chat_gets_no_reply_and_an_invite_makes_a_user(coach):
    reply, channel = run(coach, text("555", "hello"))
    assert reply is None and channel.sent == []
    reply, _ = run(coach, text("555", "/start not-a-code", "m2"))
    assert reply is None
    db.add_invite("ok-code", "test")
    reply, channel = run(coach, text("555", "/start ok-code", "m3"))
    assert reply and channel.sent == [("555", reply)]
    sam = users.for_telegram_chat("555")
    assert sam is not None and sam.id != users.DEFAULT_USER_ID


def test_a_repeated_text_message_is_answered_once(coach, chat_model):
    me = str(users.default().telegram_chat_id or "1")
    with sqlite3.connect(db._db_path) as conn:          # user 1's chat, so receive() knows the sender
        conn.execute("UPDATE users SET telegram_chat_id = ? WHERE id = 1", (me,))
    chat_model.script.extend([call("log_food", text="2 eggs and toast", time_text=None), say("Logged it.")])
    channel = FakeChannel()
    first, _ = run(coach, text(me, "had 2 eggs and toast for breakfast", "tg-9"), channel)
    again, _ = run(coach, text(me, "had 2 eggs and toast for breakfast", "tg-9"), channel)
    assert first == "Logged it." and again is None and len(channel.sent) == 1
    assert len(db.food_between(1, at(0), at(23))) == 1


def test_an_unknown_command_gets_the_menu_and_a_failure_alerts_the_admin(coach, monkeypatch):
    me = str(users.default().telegram_chat_id or "1")
    with sqlite3.connect(db._db_path) as conn:
        conn.execute("UPDATE users SET telegram_chat_id = ? WHERE id = 1", (me,))
    reply, _ = run(coach, text(me, "/nosuch", "c1"))
    assert reply.startswith("I don't have /nosuch. Here's what I do have:") and "/today: your day so far" in reply
    sent = []
    alerts.set_sender(sent.append)
    try:
        reply, channel = run(coach, text(me, "/crash", "c2"))      # the admin's forced error
    finally:
        alerts.set_sender(None)
    assert reply == FAILED.format(error="RuntimeError") and channel.sent == [(me, reply)]
    assert sent and sent[0].startswith("⚠️ RuntimeError")


# --- the Telegram adapter ----------------------------------------------------------------------------------

def update(**message):
    defaults = {"message_id": 7, "date": at(9), "text": None, "voice": None, "audio": None}
    return SimpleNamespace(effective_message=SimpleNamespace(**{**defaults, **message}),
                           effective_chat=SimpleNamespace(id=1234), effective_user=SimpleNamespace(first_name="Ana"))


def test_telegram_updates_become_inbound_messages():
    typed = tg.inbound(update(text="had poha"))
    assert (typed.channel, typed.address, typed.message_id, typed.text, typed.audio) == \
        ("telegram", "1234", "7", "had poha", None)
    note = tg.inbound(update(voice=SimpleNamespace(duration=12)))
    assert note.audio.seconds == 12 and note.audio.filename == "voice.ogg"
    file = tg.inbound(update(audio=SimpleNamespace(duration=30, file_name=None, mime_type="audio/mpeg")))
    assert file.audio.filename == "audio.mp3"


def test_telegram_sends_html_with_buttons_when_given():
    sent = []

    class Bot:
        async def send_message(self, **kwargs):
            sent.append(kwargs)
    asyncio.run(tg.TelegramChannel(Bot()).send("1234", "a < b", [Button("👍", "up")]))
    [message] = sent
    assert message["chat_id"] == 1234 and message["text"] == "a &lt; b"
    assert message["reply_markup"].inline_keyboard[0][0].callback_data == "up"
    asyncio.run(tg.TelegramChannel(Bot()).send("1234", "plain"))
    assert sent[1]["reply_markup"] is None


# --- the migration of the Part B columns ------------------------------------------------------------------

def test_part_b_columns_are_added_to_an_older_database_after_a_backup(temp_db):
    with sqlite3.connect(temp_db) as conn:
        conn.execute("ALTER TABLE messages DROP COLUMN source")
        conn.execute("ALTER TABLE runs DROP COLUMN audio_seconds")
    db.init_db()
    with sqlite3.connect(temp_db) as conn:
        assert "source" in {r[1] for r in conn.execute("PRAGMA table_info(messages)")}
        assert "audio_seconds" in {r[1] for r in conn.execute("PRAGMA table_info(runs)")}
    assert list(temp_db.parent.glob("test.backup-*.db")), "migrated without a backup"


@pytest.mark.parametrize("table", ["inbound_seen", "change_sets", "change_items"])
def test_the_new_tables_belong_to_a_user(temp_db, table):
    with sqlite3.connect(temp_db) as conn:
        assert "user_id" in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
