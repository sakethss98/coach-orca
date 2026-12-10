"""Reset one person's onboarding answers and goal; onboarding starts again at their next message (the state is left
pending, like /onboard: onboarding v4, after the Dec 5 reset deleted the row and the next chat never entered
onboarding). Backs up the database first. Stop the server first.

    python scripts/reset_onboarding.py --user 1                    # shows what would be cleared (nothing changes)
    python scripts/reset_onboarding.py --user 1 --yes              # backs up, clears, prints what was cleared
    python scripts/reset_onboarding.py --user 1 --fresh            # a new user, except connections and history (shown)
    python scripts/reset_onboarding.py --user 1 --fresh --yes      # … backs up and does it
    python scripts/reset_onboarding.py --user 1 --fresh --yes --copy /tmp/try.db    # on a copy; the real one is only read

Cleared without --fresh: their onboarding answers (profile), their goals with each goal's answers, program days
and adjustments, their direction goals and rules, limits, sessions added for a later day (scheduled_sessions), the
facts onboarding saved from their injuries answer ("Injury or limit to plan around: …"), the day adjustments and the
undo copy, and today's coach-first log (so today's messages can go again). In their rules: the waiting body-signal
question, the range note, the fat-loss settings and the body numbers onboarding set. Kept: everything else.

--fresh also clears: every saved memory fact, all their saved rules (user_rules), waiting yes/no changes, the
asked-once questions, the whole coach-first log, and today's waiting or undone plan and check-in. Their rules file becomes
config/coaching_defaults.yaml (the per-person setting user_settings.goals_path; goals.yaml itself is never edited), and
the chat context starts now: messages stay in the table, but none from before the reset is read as context
(db.context_from). Kept: wearable connections and tokens, the calendar link, the Apple Watch token, food, workouts,
past plans and scores, body weights they logged, the messages themselves, time zone, admin.
"""
import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import db  # noqa: E402

KEEP_CUT = f"key != '{db.CONTEXT_FROM}'"          # an earlier --fresh reset's chat cut stays
# (table, how its rows belong to the person)
GOAL_ROWS = [
    ("goal_answers", "goal_id IN (SELECT id FROM goals WHERE user_id = ?)"),
    ("program_days", "goal_id IN (SELECT id FROM goals WHERE user_id = ?)"),
    ("program_adjustments", "goal_id IN (SELECT id FROM goals WHERE user_id = ?)"),
    ("goals", "user_id = ?"),
    ("direction_rules", "direction_id IN (SELECT id FROM direction_goals WHERE user_id = ?)"),
    ("direction_goals", "user_id = ?"),
    ("scheduled_sessions", "user_id = ?"),
    ("profile", f"user_id = ? AND {KEEP_CUT}"),
    ("limits", "user_id = ?"),
    ("day_adjust", "user_id = ?"),
    ("plan_undo", "user_id = ?"),
]
ROWS = GOAL_ROWS + [
    ("memory", "user_id = ? AND text LIKE 'Injury or limit to plan around:%'"),
    ("nudge_log", "user_id = ? AND day >= date('now', 'localtime')"),
]
FRESH_ROWS = GOAL_ROWS + [
    ("memory", "user_id = ?"),
    ("user_rules", "user_id = ?"),
    ("pending_changes", "user_id = ?"),
    ("questions_asked", "user_id = ?"),
    ("nudge_log", "user_id = ?"),
    ("daily_checkins", "user_id = ? AND day >= date('now', 'localtime')"),
]
# Today's plan still waiting or not done: closed (the row stays, as history), so a new user starts with no plan.
OPEN_PLANS = ("user_id = ? AND (status IN ('awaiting_checkin', 'awaiting_confirm') OR (status = 'planned' AND "
              "completed IS NULL AND date >= date('now', 'localtime') AND "
              "id NOT IN (SELECT plan_id FROM plan_blocks_done)))")
NEW_USER_RULES = "config/coaching_defaults.yaml"
RULES_CLEARED = {"signal_pending": None, "range_note": None, "body": None,
                 "nutrition": {"goal_deficit": None, "deficit_adjust_kcal": None, "deficit_checked": None,
                               "deficit_eased_until": None}}
# What one cleared row says, for the printed list (the rest of its columns left out).
SHOWN = {"goal_answers": ("key", "value"), "program_days": ("date",), "program_adjustments": ("day", "kind", "reason"),
         "goals": ("text", "event_date", "status"), "direction_rules": ("key", "value_json"), "direction_goals": ("text",),
         "scheduled_sessions": ("day", "workout_type", "minutes"), "profile": ("key", "value_json"),
         "limits": ("body_area", "kind"), "day_adjust": ("day", "kind"), "plan_undo": ("created_at",),
         "memory": ("kind", "text"), "pending_changes": ("description", "status"), "questions_asked": ("question",),
         "nudge_log": ("day", "kind", "status"), "daily_checkins": ("day",)}


def found_rows(user_id: int, rows) -> dict[str, list[str]]:
    """{table: one line per row that would be cleared}."""
    out = {}
    with db.connect() as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        for table, where in rows:
            if table not in tables:
                continue
            found = conn.execute(f"SELECT * FROM {table} WHERE {where}", (user_id,)).fetchall()
            if table == "user_rules":
                out[table] = [f"{k}: {json.dumps(v, ensure_ascii=False)}" for r in found
                              for k, v in json.loads(r["rules_json"]).items()]
            else:
                out[table] = [" · ".join(str(r[c]) for c in SHOWN[table] if r[c] is not None)[:160] for r in found]
    return out


def open_plans(user_id: int) -> list[str]:
    with db.connect() as conn:
        return [f"{r['date']} · {r['status']}" for r in
                conn.execute(f"SELECT date, status FROM plans WHERE {OPEN_PLANS}", (user_id,))]


def clear(user_id: int, rows, fresh: bool, now: datetime) -> None:
    """One transaction for the rows; then the settings that go with them."""
    from core import onboarding, users
    with db.connect() as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        for table, where in rows:
            if table in tables:
                conn.execute(f"DELETE FROM {table} WHERE {where}", (user_id,))
        if fresh:
            conn.execute(f"UPDATE plans SET status = 'abandoned' WHERE {OPEN_PLANS}", (user_id,))
            conn.execute("UPDATE user_settings SET goals_path = ? WHERE user_id = ?", (NEW_USER_RULES, user_id))
    if fresh:
        db.start_context_at(user_id, now)
    else:
        users.update_rules(users.get(user_id), RULES_CLEARED)
    db.set_onboarding(user_id, onboarding.PENDING, now)                # asked again at their next message


def show_result(user_id: int, now: datetime) -> bool:
    """After --fresh: what /memory and /goals answer now, and whether their rules are a new user's."""
    import yaml
    from core import commands, users
    from core.config import ROOT
    user = users.get(user_id)
    same = user.goals() == yaml.safe_load((ROOT / NEW_USER_RULES).read_text())
    print(f"/memory: {commands.memory_text(user, now)}")
    print(f"/goals:  {commands.goals_reply(user, now, False).text}")
    print(f"Rules:   {'the same as a new user' if same else 'NOT the same as a new user'} ({user.goals_path.name}, "
          f"{len(db.get_user_rules(user_id))} saved rules on top)")
    return same


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--user", type=int, required=True)
    p.add_argument("--yes", action="store_true", help="really clear (after a backup)")
    p.add_argument("--fresh", action="store_true", help="a new user, except connections and history")
    p.add_argument("--copy", type=Path, help="work on a copy of the database at this path; the real one is only read")
    a = p.parse_args()
    if a.copy:
        import sqlite3
        src, dst = sqlite3.connect(f"file:{db.db_path()}?mode=ro", uri=True), sqlite3.connect(a.copy)
        src.backup(dst)
        src.close(), dst.close()
        db.set_db_path(a.copy)
        print(f"Working on a copy: {a.copy}")
    from core import users
    user = users.get(a.user)
    rows = FRESH_ROWS if a.fresh else ROWS
    found, plans = found_rows(a.user, rows), open_plans(a.user) if a.fresh else []
    print(f"User {a.user}, {'fresh: a new user except connections and history' if a.fresh else 'onboarding and goals'}:")
    for table, lines in found.items():
        print(f"  {table}: {len(lines)}")
        for line in lines:
            print(f"    - {line}")
    if a.fresh:
        print(f"  plans closed (kept as history): {len(plans)}")
        for line in plans:
            print(f"    - {line}")
        print(f"  rules file: {user.goals_path.name} -> {NEW_USER_RULES}")
        print("  chat context: starts now (the messages stay, none from before is read)")
    if not a.yes:
        print("Nothing cleared. Run again with --yes to back up and clear this.")
        return
    print(f"Backed up to {db.backup_db()}")
    now = datetime.now(user.tz)
    clear(a.user, rows, a.fresh, now)
    print("Cleared. Onboarding starts at their next message.")
    if a.fresh and not show_result(a.user, now):
        sys.exit("Their rules don't match a new user's.")


if __name__ == "__main__":
    main()
