"""The menu commands, button presses and the never-silent rule (Fix pass 1, Part 2.1; core/commands.py,
channels/base.py, channels/telegram.py)."""
import asyncio
import sqlite3
from datetime import timedelta
from types import SimpleNamespace

from langgraph.checkpoint.memory import InMemorySaver

from channels import telegram as tg
from channels.base import NO_REPLY, Inbound, receive
from core import alerts, commands, db, users
from core.coach import Coach
from core.commands import DELETE_ASK, DELETE_DONE, DELETE_EXPIRED, DELETE_KEPT, NON_TEXT
from core.replies import Button
from tests.conftest import needs_fixtures
from tests.test_replay import at, coach, food_today  # noqa: F401  (fixture)

pytestmark = needs_fixtures


class Recorder:
    name = "telegram"

    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    async def send(self, address, text, buttons=None):
        if self.fail:
            raise ConnectionError("telegram is down")
        self.sent.append((address, text, [(b.label, b.data) for b in buttons or []]))


def say(coach, address, body, message_id, hour=9, minute=0, channel=None):
    channel = channel or Recorder()
    inbound = Inbound("telegram", address, message_id, at(hour, minute), text=body)
    return asyncio.run(receive(coach, channel, inbound)), channel


def sam(chat="222"):
    return users.get(db.add_user(chat, "Sam"))


def me():
    with sqlite3.connect(db._db_path) as conn:
        conn.execute("UPDATE users SET telegram_chat_id = '111' WHERE id = 1")
    return users.default()


# --- each command answers, empty or not ----------------------------------------------------------------------------

def test_empty_states_say_so_and_offer_the_next_step(coach):
    sam()
    reply, channel = say(coach, "222", "/plan", "p1")
    assert reply == "No plan for today yet." and channel.sent[0][2] == [("Plan a workout", "want to work out now"),
                                                                        ("Set a goal", "I want to set a goal")]
    reply, channel = say(coach, "222", "/goals", "g1")
    assert reply == "No goal yet. Want to set one?" and channel.sent[0][2] == [("Set a goal", "I want to set a goal")]
    reply, _ = say(coach, "222", "/memory", "m1")
    assert reply.startswith("Nothing saved yet.")
    reply, _ = say(coach, "222", "/today", "t1", hour=8)
    assert "Food: nothing logged yet." in reply and "Workout: nothing planned yet." in reply


def test_today_and_memory_show_what_is_there(coach):
    user = me()
    db.add_food(1, "poha and chai", {"est_calories": 350, "est_protein_g": 9}, at(8))
    reply, _ = say(coach, "111", "/today", "t2", hour=10)
    assert "Food: 1 entry, about 350 kcal and 9 g protein" in reply and "Readiness" in reply
    reply, _ = say(coach, "111", "/memory", "m2")
    assert reply.startswith("What I know about you:\n- ") and "id" not in reply.lower().split()
    assert user.id == 1


def test_settings_show_their_settings_and_no_ask_first_switch(coach):
    sam()
    reply, channel = say(coach, "222", "/settings", "s1")
    assert "Time zone: America/Chicago" in reply and "Ask before" not in reply       # the setting is gone (2026-12-03)


def test_help_lists_the_menu():
    user = SimpleNamespace(enabled_modules=())
    from core.coach import help_text
    assert help_text(user).endswith(commands.menu_lines()) and "/delete" in help_text(user)


# --- never silent ------------------------------------------------------------------------------------------------------

def test_unknown_and_admin_commands_get_the_menu_for_everyone_else(coach):
    sam()
    for n, command in enumerate(("/nosuch", "/status", "/crash")):
        reply, _ = say(coach, "222", command, f"u{n}")
        assert reply.startswith(f"I don't have {command}.") and "/plan: today's workout" in reply


def test_a_photo_or_sticker_gets_a_short_answer(coach):
    sam()
    reply = asyncio.run(receive(coach, Recorder(), Inbound("telegram", "222", "x1", at(9))))
    assert reply == NON_TEXT


def test_an_empty_reply_becomes_a_fallback_and_alerts_the_admin(coach, monkeypatch):
    sam()
    sent = []
    alerts.set_sender(sent.append)
    monkeypatch.setattr(Coach, "handle_text", lambda *a, **k: "")
    try:
        reply, channel = say(coach, "222", "hello?", "e1")
    finally:
        alerts.set_sender(None)
    assert reply == NO_REPLY and channel.sent[0][1] == NO_REPLY
    assert sent and sent[0].startswith("⚠️ no_reply")


def test_a_failed_send_alerts_the_admin(coach):
    sam()
    sent = []
    alerts.set_sender(sent.append)
    try:
        say(coach, "222", "/memory", "f1", channel=Recorder(fail=True))
    finally:
        alerts.set_sender(None)
    assert sent and sent[0].startswith("⚠️ ConnectionError")


# --- buttons -------------------------------------------------------------------------------------------------------------

def test_a_button_press_is_read_like_their_typed_words():
    query = SimpleNamespace(id="99", data="want to work out now", message=None)
    update = SimpleNamespace(callback_query=query, effective_chat=SimpleNamespace(id=222),
                             effective_user=SimpleNamespace(first_name="Sam"))
    event = tg.pressed(update)
    assert (event.address, event.message_id, event.text) == ("222", "cb:99", "want to work out now")


def test_buttons_go_in_rows_of_two():
    buttons = [Button(str(n), str(n)) for n in range(1, 6)]
    assert [len(row) for row in tg.keyboard(buttons[:2])] == [2]
    assert [len(row) for row in tg.keyboard(buttons)] == [2, 2, 1]


def test_the_telegram_menu_lists_the_commands():
    names = [name for name, _ in tg.MENU]
    assert names == ["start", "today", "plan", "goals", "memory", "settings", "help", "delete"]


# --- /delete ---------------------------------------------------------------------------------------------------------

def test_delete_asks_then_removes_everything_about_them_and_nobody_else(coach, chat_model):
    person = sam()
    me()
    db.add_food(person.id, "toast", {"est_calories": 200}, at(8))
    db.add_food(1, "poha", {"est_calories": 300}, at(8))
    db.add_unclassified(person.id, at(8), "a message for review", "test")
    db.add_unclassified(1, at(8), "mine", "test")
    with db.connect() as conn:
        conn.execute("INSERT INTO runs (user_id, created_at, kind, model, input_json) VALUES (?, ?, 'agent', 'm', 'x')",
                     (person.id, at(8).isoformat()))
    assert say(coach, "222", "hello", "d0")[0].startswith("Hi")     # the code greeting: a thread with a checkpoint
    with db.connect() as conn:
        thread = conn.execute("SELECT thread_id FROM chat_sessions WHERE user_id = ?", (person.id,)).fetchone()[0]
    assert coach.agent.checkpointer.get_tuple({"configurable": {"thread_id": thread}}) is not None
    with db.connect() as conn:
        threads = [r["thread_id"] for r in conn.execute("SELECT thread_id FROM chat_sessions WHERE user_id = ?",
                                                        (person.id,))]
    reply, channel = say(coach, "222", "/delete", "d1", minute=1)
    assert reply == DELETE_ASK and [b for _, b in channel.sent[0][2]] == ["/delete yes", "/delete no"]
    reply, _ = say(coach, "222", "/delete yes", "d2", minute=2)
    assert reply == DELETE_DONE and users.for_telegram_chat("222") is None
    with db.connect() as conn:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        for table in tables:
            columns = {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
            if "user_id" in columns:
                assert conn.execute(f'SELECT COUNT(*) FROM "{table}" WHERE user_id = ?', (person.id,)).fetchone()[0] \
                    == 0, table
        assert conn.execute("SELECT COUNT(*) FROM unclassified_messages WHERE user_id = 1").fetchone()[0] == 1
    assert [f["raw_text"] for f in food_today(users.default())] == ["poha"]          # user 1 untouched
    assert threads and all(coach.agent.checkpointer.get_tuple({"configurable": {"thread_id": t}}) is None
                           for t in threads)
    reply, _ = say(coach, "222", "hello again", "d3", minute=3)
    assert reply is None                                          # a stranger now: no reply


def test_delete_needs_a_recent_question_and_no_keeps_everything(coach):
    sam()
    reply, _ = say(coach, "222", "/delete yes", "x1")
    assert reply == DELETE_EXPIRED
    say(coach, "222", "/delete", "x2", hour=9)
    reply, _ = say(coach, "222", "/delete yes", "x3", hour=9, minute=30)
    assert reply == DELETE_EXPIRED and users.for_telegram_chat("222") is not None
    say(coach, "222", "/delete", "x4", hour=10)
    reply, _ = say(coach, "222", "/delete no", "x5", hour=10, minute=1)
    assert reply == DELETE_KEPT and users.for_telegram_chat("222") is not None


def test_the_admin_cant_delete_from_chat(coach):
    me()
    reply, _ = say(coach, "111", "/delete", "a1")
    assert reply == commands.DELETE_ADMIN


def test_delete_window_is_ten_minutes():
    assert commands.DELETE_WINDOW == timedelta(minutes=10)
    assert isinstance(Coach(InMemorySaver()).agent.checkpointer, InMemorySaver)


# --- the model provider failing (no credit, quota, outage) -------------------------------------------------------------

def _no_credit():
    import httpx
    import openai
    response = httpx.Response(429, request=httpx.Request("POST", "https://api.openai.com/v1/responses"))
    return openai.RateLimitError("You have no credits remaining", response=response,
                                 body={"code": "insufficient_quota", "message": "You have no credits remaining"})


def test_a_failed_model_call_gets_a_fixed_line_and_alerts_the_admin(coach, monkeypatch):
    from core.coach import MODEL_DOWN
    from core import models
    sam()
    sent = []
    alerts.set_sender(sent.append)

    def fail(*a, **k):
        try:
            raise _no_credit()
        except Exception as e:
            raise RuntimeError("wrapped by the graph") from e
    monkeypatch.setattr(coach.agent, "invoke", fail)
    try:
        reply, channel = say(coach, "222", "how did I sleep?", "m1")
    finally:
        alerts.set_sender(None)
    assert reply == MODEL_DOWN and channel.sent[0][1] == MODEL_DOWN
    assert sent == ["⚠️ model_down: RateLimitError insufficient_quota (user 2)"]
    assert models.unavailable(ValueError("our bug")) is None


def test_after_a_save_the_fixed_line_says_it_was_saved(coach, monkeypatch):
    from core import changesets
    from core.coach import MODEL_DOWN_SAVED
    person = sam()

    def save_then_fail(*a, **k):
        row = db.add_food(person.id, "toast", {"est_calories": 200}, at(9))
        changesets.record(person, at(9), "food_log", row["id"], None, row)
        raise _no_credit()
    monkeypatch.setattr(coach.agent, "invoke", save_then_fail)
    alerts.set_sender(lambda text: None)
    try:
        reply, _ = say(coach, "222", "had toast, what's left for protein?", "m2")
    finally:
        alerts.set_sender(None)
    assert reply == MODEL_DOWN_SAVED


def test_our_own_bug_still_gets_the_failed_line(coach, monkeypatch):
    from channels.base import FAILED
    sam()
    monkeypatch.setattr(coach.agent, "invoke", lambda *a, **k: (_ for _ in ()).throw(KeyError("x")))
    alerts.set_sender(lambda text: None)
    try:
        reply, _ = say(coach, "222", "hi there, plan me something", "m3")
    finally:
        alerts.set_sender(None)
    assert reply == FAILED.format(error="KeyError")
