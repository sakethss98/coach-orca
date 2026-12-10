"""scripts/reset_onboarding.py --fresh (2026-12-09): one person becomes a new user, except for connections and history;
the chat context starts over; a backup first, nothing without --yes, every cleared item printed; --copy leaves the real
database alone."""
import sys
from datetime import datetime, timedelta

import pytest
import yaml

from core import commands, context, db, memory, onboarding, users
from core.config import ROOT
from core.context import Quoted
from scripts import reset_onboarding
from tests.conftest import call, needs_fixtures, say
from tests.test_replay import Chat, at, coach  # noqa: F401  (fixture)

NEW_RULES = yaml.safe_load((ROOT / "config" / "coaching_defaults.yaml").read_text())


def run(monkeypatch, *args) -> None:
    monkeypatch.setattr(sys, "argv", ["reset_onboarding.py", *map(str, args)])
    reset_onboarding.main()


def fill(user) -> None:
    """User 1 as they'd be: set up, a goal, rules, facts, waiting things, and history to keep."""
    now = datetime.now(user.tz)
    today = now.date()
    onboarding.save(user, "bedtime", "22:30", now)
    onboarding.save(user, "diet", "vegetarian", now)
    db.set_profile(user.id, "_later_asked", {"work": today.isoformat()}, "code", now)
    goal = db.add_goal(user.id, "half marathon", "half_marathon", today + timedelta(days=90), "active")
    db.set_goal_answer(goal["id"], "days_per_week", 4, "user")
    direction = db.add_direction(user.id, "get stronger", {"strength_sessions_per_week": 2})
    db.confirm_direction(direction["id"], direction["rules"])
    memory.remember(user, "Prefers morning runs", "preference")
    with db.connect() as conn:
        conn.execute("INSERT INTO questions_asked (user_id, question, asked_at) VALUES (?, 'weight', ?)",
                     (user.id, now.isoformat()))
        conn.execute("INSERT INTO nudge_log (user_id, day, kind, text, status, reason, at) VALUES (?, ?, 'morning', "
                     "'Hi', 'sent', '', ?)", (user.id, (today - timedelta(days=3)).isoformat(), now.isoformat()))
        conn.execute("INSERT INTO pending_changes (user_id, kind, args_json, description, created_at, status) VALUES "
                     "(?, 'forget', '{}', 'forget the eggs', ?, 'waiting')", (user.id, now.isoformat()))
        conn.execute("INSERT INTO plans (user_id, date, status, source) VALUES (?, ?, 'awaiting_confirm', 'planned')",
                     (user.id, today.isoformat()))
    db.add_food(user.id, "poha", {"est_calories": 300, "est_protein_g": 8}, now - timedelta(days=2))
    db.add_manual_workout(user.id, "easy_run", now - timedelta(days=2), now - timedelta(days=2, minutes=-30), 30, None)


def count(table: str, user_id: int, where: str = "1 = 1") -> int:
    with db.connect() as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE user_id = ? AND {where}", (user_id,)).fetchone()[0]


@pytest.mark.no_bedtime
def test_fresh_makes_them_a_new_user_and_keeps_connections_and_history(user, monkeypatch, capsys, temp_db):
    fill(user)
    other = users.get(db.add_user("777", "Someone else"))
    memory.remember(other, "Vegan", "diet")
    goals_file = (ROOT / "goals.yaml").read_text()
    with db.connect() as conn:
        conn.execute("INSERT OR REPLACE INTO wearable_connections (user_id, source, access_enc, refresh_enc, status, "
                     "updated_at) VALUES (1, 'oura', 'x', 'y', 'ok', '2026-12-09')")
    run(monkeypatch, "--user", 1, "--fresh")                                  # shown only
    shown = capsys.readouterr().out
    assert "Nothing cleared" in shown and memory.facts(user) and db.current_goal(1)
    for item in ("diet · Vegetarian", "preference · Prefers morning runs", "half marathon", "days_per_week · 4",
                 "strength_sessions_per_week", "bedtime · \"22:30\"", "forget the eggs", "weight", "morning · sent",
                 "awaiting_confirm", "goals.yaml -> config/coaching_defaults.yaml"):
        assert item in shown, item

    run(monkeypatch, "--user", 1, "--fresh", "--yes")
    out = capsys.readouterr().out
    assert "Backed up to" in out and list(temp_db.parent.glob("test.backup-*.db"))
    fresh = users.get(1)
    assert fresh.goals() == NEW_RULES and users.get(1).goals_path.name == "coaching_defaults.yaml"
    assert memory.facts(fresh) == [] and db.current_goal(1) is None and db.current_direction(1) is None
    assert {k for k in db.profile_answers(1)} == {db.CONTEXT_FROM}
    now = datetime.now(fresh.tz)
    assert commands.memory_text(fresh, now).startswith("Nothing saved yet.")
    assert commands.goals_reply(fresh, now, False).text == "No goal yet. Want to set one?"
    assert "Rules:   the same as a new user" in out
    for table in ("user_rules", "nudge_log", "pending_changes", "questions_asked", "limits", "day_adjust", "plan_undo"):
        assert count(table, 1) == 0, table
    assert count("plans", 1, "status = 'abandoned'") == 1 and db.pending_confirm(1) is None
    assert count("food_log", 1) == count("manual_workouts", 1) == count("wearable_connections", 1) == 1     # kept
    assert onboarding.state(fresh) == onboarding.PENDING and onboarding.needs_start(fresh)
    assert fresh.wearable == user.wearable and (ROOT / "goals.yaml").read_text() == goals_file
    assert [f["text"] for f in memory.facts(other)] == ["Vegan"]                        # no one else's


@pytest.mark.no_bedtime
def test_on_a_copy_the_real_database_is_only_read(user, monkeypatch, capsys, temp_db, tmp_path):
    fill(user)
    before = temp_db.read_bytes()
    run(monkeypatch, "--user", 1, "--fresh", "--yes", "--copy", tmp_path / "try.db")
    assert "/goals:  No goal yet." in capsys.readouterr().out
    assert memory.facts(users.get(1)) == []                                   # the copy
    db.set_db_path(temp_db)
    assert temp_db.read_bytes() == before and len(memory.facts(users.get(1))) == 4


@pytest.fixture
def real_dates(coach):
    coach._fixture_day = None


@needs_fixtures
def test_nothing_from_before_the_reset_is_read_as_context(coach, user, chat_model, real_dates):
    """A minute later: a new session and thread, none of the earlier messages, no "your last message", no saved items
    to correct, and a reply to an old message doesn't bring it in. The messages stay in the table."""
    chat = Chat(coach, user, chat_model)
    chat.send("had 2 eggs and toast", 9, 0, [call("log_food", text="2 eggs and toast", time_text=None),
                                              say("Logged 2 eggs and toast.")])
    chat.send("what should I eat before tomorrow's long run?", 9, 1, [say("Toast with jam. Want a time for it?")])
    db.start_context_at(1, at(9, 2))
    kept = count("messages", 1)
    chat.send("and what about Saturday?", 9, 3, [say("Same idea on Saturday.")])
    seen = chat_model.seen[-1]
    texts = " ".join(str(m.content) for m in seen)
    assert "long run?" not in texts and "Toast with jam" not in texts and "Saved from their message" not in texts
    assert "Your last message before this conversation" not in texts
    assert count("messages", 1) == kept + 2
    assert context.quoted_lines(1, Quoted("Toast with jam.", at(9, 1)), at(9, 4)) == []
    chat.send("is that still right?", 9, 4, [say("Yes.")])                    # after the cut it works as always
    assert "Same idea on Saturday." in " ".join(str(m.content) for m in chat_model.seen[-1])


def test_the_chat_cut_outlives_a_later_onboarding_reset(user):
    db.start_context_at(1, at(9))
    onboarding.reset(user, at(10))
    assert db.context_from(1) == at(9) and onboarding.needs_start(user)
