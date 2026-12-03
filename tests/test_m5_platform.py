"""M5 Part A: the platform under the coach. Per-user secrets (encrypted), invites, per-user rules, alerts at most
once per kind per hour, nightly backups (keep 7, off the host), checkpoint pruning, the admin's /status, messages
the coach sends first, the moved-database guard, the Telegram webhook secret, and two people kept apart."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from starlette.testclient import TestClient

from connectors import tokens
from core import alerts, crypto, db, maintenance, memory, status, users
from core.coach import Coach
from tests.conftest import call, say
from tests.test_replay import Chat, at, coach  # noqa: F401  (coach is a fixture)

UTC = timezone.utc


# --- secrets at rest -----------------------------------------------------------------------------------

def test_tokens_are_stored_encrypted_and_read_back(temp_db):
    tokens.save(1, "oura", "access-123", "refresh-456", None)
    with db.connect() as conn:
        row = dict(conn.execute("SELECT * FROM wearable_connections WHERE user_id = 1").fetchone())
    assert "access-123" not in json.dumps(row) and "refresh-456" not in json.dumps(row)
    pair = tokens.get(1, "oura")
    assert (pair.access, pair.refresh) == ("access-123", "refresh-456") and "123" not in repr(pair)


def test_a_wrong_key_says_the_secret_is_unreadable(temp_db, monkeypatch):
    tokens.save(1, "oura", "access-123", "refresh-456", None)
    monkeypatch.setenv("COACH_SECRET_KEY", "b3RoZXIta2V5LW90aGVyLWtleS1vdGhlci1rZXktMTI=")
    crypto.reset()
    try:
        with pytest.raises(crypto.SecretUnreadable):
            tokens.get(1, "oura")
    finally:
        monkeypatch.undo()
        crypto.reset()


def test_a_calendar_link_is_per_person_and_encrypted(temp_db):
    from connectors.calendar_feed import calendar_for
    sam = users.get(db.add_user("222", "Sam"))
    cal, source = calendar_for(sam)
    assert source.startswith("none") and not list(cal.walk("VEVENT"))       # no calendar: the whole day is free
    db.set_calendar_url_enc(sam.id, crypto.encrypt("https://example.invalid/private.ics"))
    assert "private.ics" not in (db.calendar_url_enc(sam.id) or "")


# --- people ---------------------------------------------------------------------------------------------

def test_an_invite_code_makes_one_new_user_once(temp_db):
    db.add_invite("abc123", "a friend")
    first = db.use_invite("abc123", "555", "Alex")
    assert first is not None and users.for_telegram_chat("555").id == first
    assert db.use_invite("abc123", "666", "Someone else") is None          # used
    assert db.use_invite("nope", "777") is None                            # unknown
    db.add_invite("def456")
    assert db.use_invite("def456", "555") is None                          # that chat is already a user


def test_a_new_person_starts_from_the_shared_rules_and_their_own_answers_go_on_top(temp_db):
    sam = users.get(db.add_user("222", "Sam"))
    rules = sam.goals()
    assert rules["nutrition"]["diet"] is None and rules["nutrition"]["deficit_kcal"] == 0
    users.update_rules(sam, {"nutrition": {"diet": "vegan"}, "schedule": {"rest_days_per_week": 2}})
    rules = users.get(sam.id).goals()
    assert rules["nutrition"]["diet"] == "vegan" and rules["schedule"]["rest_days_per_week"] == 2
    assert rules["nutrition"]["protein_g_per_kg"] == 1.6 and rules["schedule"]["readiness_floor"] == 70
    assert users.default().goals()["nutrition"]["diet"] == "vegetarian"     # user 1: goals.yaml, untouched


def test_two_people_never_see_each_others_rows(coach, user, chat_model):
    """The same questions from two people, each with their own food, facts and workouts."""
    sam = users.get(db.add_user("222", "Sam"))
    db.add_food(1, "poha", {"est_calories": 300, "est_protein_g": 8}, at(8))
    db.add_food(sam.id, "idli sambar", {"est_calories": 350, "est_protein_g": 10}, at(8))
    memory.remember(sam, "Allergic to peanuts", "diet")
    chat = Chat(coach, sam, chat_model)
    chat.send("what did I eat today?", 12, 0, [call("list_food", day="today"), say("Idli sambar.")])
    chat.send("how much protein this week?", 12, 1, [call("food_totals", nutrients=["protein_g"], days_back=7),
                                                     say("About 10 g.")])
    seen = " ".join(str(m.content) for call_ in chat_model.seen for m in call_)
    assert "idli sambar" in seen and "poha" not in seen and "Vegetarian" not in seen
    assert db.latest_chat_session(1) is None


# --- alerts ----------------------------------------------------------------------------------------------

def test_an_alert_goes_out_once_per_kind_per_hour_and_counts_the_ones_held(temp_db, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-secret-value")
    sent = []
    alerts.set_sender(sent.append)
    try:
        t0 = datetime(2026, 11, 27, 9, 0, tzinfo=UTC)
        assert alerts.alert("RuntimeError", "the nightly backup", t0)
        assert not alerts.alert("RuntimeError", "the nightly backup", t0 + timedelta(minutes=10))
        assert not alerts.alert("RuntimeError", "again", t0 + timedelta(minutes=50))
        assert alerts.alert("KeyError", "a Telegram message handler", t0 + timedelta(minutes=50))   # another kind
        assert alerts.alert("RuntimeError", "key sk-test-secret-value in it", t0 + timedelta(minutes=61))
    finally:
        alerts.set_sender(None)
    assert sent[0] == "⚠️ RuntimeError: the nightly backup"
    assert sent[-1] == "⚠️ RuntimeError: key [redacted] in it (2 more since the last alert)"


def test_an_exception_alert_names_its_type_never_its_message(temp_db):
    sent = []
    alerts.set_sender(sent.append)
    try:
        alerts.exception(ValueError("https://x.invalid/?token=abc"), "the sync job")
    finally:
        alerts.set_sender(None)
    assert sent == ["⚠️ ValueError: the sync job"]


# --- backups and pruning ---------------------------------------------------------------------------------

def test_a_backup_copies_both_databases_keeps_seven_and_uploads(temp_db, tmp_path, monkeypatch):
    monkeypatch.setattr(maintenance, "BACKUP_DIR", tmp_path / "backups")
    checkpoints = tmp_path / "checkpoints.db"
    sqlite3.connect(checkpoints).close()
    db.add_food(1, "poha", {"est_calories": 300}, at(8))
    uploads = []
    monkeypatch.setattr(maintenance, "upload", lambda folder, remote: uploads.append((folder.name, remote)))
    for night in range(9):
        result = maintenance.backup(datetime(2026, 11, 1 + night, 3, 30, tzinfo=UTC), checkpoints, "spaces:coach")
    folders = sorted(p.name for p in (tmp_path / "backups").iterdir())
    assert len(folders) == 7 and folders[-1] == "20261109-033000"
    copy = sqlite3.connect(result["folder"] / db.db_path().name)
    assert copy.execute("SELECT raw_text FROM food_log").fetchall() == [("poha",)]
    assert (result["folder"] / "checkpoints.db").exists() and result["uploaded"] and len(uploads) == 9
    assert db.last_backup()["uploaded"] == 1


def _a_backed_up_night(tmp_path, monkeypatch):
    monkeypatch.setattr(maintenance, "BACKUP_DIR", tmp_path / "backups")
    checkpoints = tmp_path / "checkpoints.db"
    conn = sqlite3.connect(checkpoints)
    conn.execute("CREATE TABLE checkpoints (thread_id TEXT)")
    conn.execute("INSERT INTO checkpoints VALUES ('session-1')")
    conn.commit()
    conn.close()
    tokens.save(1, "oura", "access-123", "refresh-456", None)
    db.add_food(1, "poha", {"est_calories": 300}, at(8))
    return maintenance.backup(datetime(2026, 11, 1, 3, 30, tzinfo=UTC), checkpoints, "")["folder"]


def test_a_restore_drill_proves_the_night_runs_and_leaves_the_live_files_alone(temp_db, tmp_path, monkeypatch):
    folder = _a_backed_up_night(tmp_path, monkeypatch)
    db.add_food(1, "after the backup", {"est_calories": 100}, at(9))
    report = maintenance.check_restore(folder, db.db_path().name)
    assert report["ok"] and report["integrity"] == "ok" and report["migrated"]
    assert report["secrets"] >= 2 and (report["unreadable"], report["threads"]) == (0, 1)   # tokens + calendar link
    assert report["counts"]["food_log"] == 1 and len(db.food_between(1, at(0), at(23))) == 2   # live untouched


def test_a_restore_drill_with_another_key_says_the_tokens_wont_decrypt(temp_db, tmp_path, monkeypatch):
    folder = _a_backed_up_night(tmp_path, monkeypatch)
    monkeypatch.setenv("COACH_SECRET_KEY", "b3RoZXIta2V5LW90aGVyLWtleS1vdGhlci1rZXktMTI=")
    crypto.reset()
    try:
        report = maintenance.check_restore(folder, db.db_path().name)
        n = report["secrets"]
        assert not report["ok"] and n >= 2 and report["problems"] == [f"{n} of {n} stored secrets don't decrypt with this key"]
    finally:
        monkeypatch.undo()
        crypto.reset()


def test_applying_a_restore_keeps_the_live_files_aside(temp_db, tmp_path, monkeypatch):
    folder = _a_backed_up_night(tmp_path, monkeypatch)
    db.add_food(1, "after the backup", {"est_calories": 100}, at(9))
    live_checkpoints = tmp_path / "live_checkpoints.db"
    sqlite3.connect(live_checkpoints).close()
    kept = maintenance.apply_restore(folder, db.db_path(), live_checkpoints, datetime(2026, 11, 2, 8, 0),
                                     db.db_path().name)
    assert [k.name for k in kept] == [f"{db.db_path().stem}.before-restore-20261102-080000.db",
                                      "live_checkpoints.before-restore-20261102-080000.db"]
    assert [f["raw_text"] for f in db.food_between(1, at(0), at(23))] == ["poha"]
    aside = sqlite3.connect(kept[0])
    assert aside.execute("SELECT COUNT(*) FROM food_log").fetchone()[0] == 2


def test_the_key_fingerprint_never_shows_the_key(monkeypatch):
    key = "b3RoZXIta2V5LW90aGVyLWtleS1vdGhlci1rZXktMTI="
    monkeypatch.setenv("COACH_SECRET_KEY", key)
    printed = maintenance.key_fingerprint()
    assert len(printed) == 12 and printed not in key and key[:6] not in printed


def test_without_a_remote_the_backup_stays_local_and_says_so(temp_db, tmp_path, monkeypatch):
    monkeypatch.setattr(maintenance, "BACKUP_DIR", tmp_path / "backups")
    result = maintenance.backup(datetime(2026, 11, 1, tzinfo=UTC), tmp_path / "none.db", "")
    assert not result["uploaded"] and "host only" in result["detail"]


def test_old_chat_checkpoints_are_pruned_and_recent_ones_kept(temp_db, tmp_path):
    from langgraph.checkpoint.sqlite import SqliteSaver
    path = tmp_path / "checkpoints.db"
    conn = sqlite3.connect(path, check_same_thread=False)
    saver = SqliteSaver(conn)
    saver.setup()
    old = db.add_chat_session(1, datetime(2026, 9, 1, 9, tzinfo=UTC), "session-1-202609010900")
    new = db.add_chat_session(1, datetime(2026, 11, 20, 9, tzinfo=UTC), "session-1-202611200900")
    for thread in (old["thread_id"], new["thread_id"]):
        conn.execute("INSERT INTO checkpoints (thread_id, checkpoint_ns, checkpoint_id) VALUES (?, '', 'x')", (thread,))
    conn.commit()
    assert maintenance.prune_checkpoints(path, datetime(2026, 11, 27, tzinfo=UTC)) == 1
    left = [r[0] for r in conn.execute("SELECT thread_id FROM checkpoints")]
    conn.close()
    assert left == ["session-1-202611200900"]


# --- /status ----------------------------------------------------------------------------------------------

def test_status_lists_uptime_syncs_backup_jobs_and_mcp(temp_db):
    now = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
    tokens.save(1, "oura", "a", "r", None)
    db.mark_sync(1, "oura", None, now - timedelta(minutes=20))
    db.add_backup("20261127-033000", True, None, now - timedelta(hours=8))
    text = status.build(now - timedelta(days=2, hours=3), [("nightly backup", now + timedelta(hours=15))], now,
                        {"gssi": True, "usda": False})
    assert text.splitlines()[0] == "Up 2d 3h 0m."
    assert "- user 1 oura: 20 min ago" in text and "Last backup: 8 h ago, off the host." in text
    assert "- nightly backup: Sat 03:00 UTC" in text and text.endswith("MCP: gssi up, usda down.")
    assert "Coach day (every 15 min): hasn't run yet." in text
    db.set_meta("coach_day_last", (now - timedelta(minutes=7)).isoformat())
    assert "Coach day (every 15 min): last ran 7 min ago." in status.build(now, [], now, {})
    for secret in ("a", "r"):
        assert f" {secret} " not in text


def test_status_is_the_admins_only(temp_db):
    coach_ = Coach()
    sam = users.get(db.add_user("222", "Sam"))
    assert "secret" not in coach_.handle_command(sam, "status", at(9), lambda: "secret status").text   # the menu
    assert coach_.handle_command(users.default(), "status", at(9), lambda: "the status").text == "the status"
    with pytest.raises(RuntimeError):
        coach_.handle_command(users.default(), "crash", at(9))      # the admin's forced error (the alert test)
    assert coach_.handle_command(sam, "crash", at(9)).text.startswith("I don't have /crash.")


# --- the coach speaks first -------------------------------------------------------------------------------

def test_a_message_the_coach_sends_first_is_in_the_thread_when_they_answer(coach, user, chat_model):
    coach.handle_event(user, "Your plan for today is ready. Want to check in?", at(7, 0))
    chat = Chat(coach, user, chat_model)
    chat.send("sure, what is it?", 7, 5, [say("Let's start with how you feel.")])
    seen = chat_model.seen[-1]
    assert any(isinstance(m, AIMessage) and "Your plan for today is ready" in str(m.content) for m in seen)
    assert [m.content for m in seen if isinstance(m, HumanMessage)] == ["sure, what is it?"]
    session = db.latest_chat_session(1)
    assert [m["role"] for m in db.session_messages(session["id"], 10)] == ["assistant", "user", "assistant"]


# --- the moved-database guard, the webhook secret ---------------------------------------------------------

def test_a_database_marked_as_moved_refuses_to_run(temp_db):
    import server
    server.check_not_moved()
    db.set_meta("moved_to", "the host on 2026-11-28")
    with pytest.raises(server.MovedError):
        server.check_not_moved()


def test_the_telegram_webhook_needs_the_secret(temp_db):
    import server

    class FakeQueue:
        def __init__(self):
            self.items = []

        async def put(self, item):
            self.items.append(item)

    class FakeApp:
        bot = None
        update_queue = FakeQueue()

    app = FakeApp()
    client = TestClient(server.web_app(app, "s3cret", datetime.now(UTC)))
    assert client.get("/healthz").json()["ok"] is True
    assert client.post("/webhooks/telegram", json={"update_id": 1}).status_code == 403
    assert client.post("/webhooks/telegram", json={"update_id": 1},
                       headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"}).status_code == 403
    ok = client.post("/webhooks/telegram", json={"update_id": 1}, headers={"X-Telegram-Bot-Api-Secret-Token": "s3cret"})
    assert ok.status_code == 200 and len(app.update_queue.items) == 1


def test_the_tokenizer_loads_without_the_network(monkeypatch):
    import importlib
    import socket

    def no_network(*args, **kwargs):
        raise OSError("no network in this test")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.delenv("TIKTOKEN_CACHE_DIR", raising=False)
    import tiktoken.registry
    monkeypatch.setattr(tiktoken.registry, "ENCODINGS", {})
    from mcp_servers.gssi import index
    importlib.reload(index)
    assert len(index.ENCODING.encode("hello world")) == 2
