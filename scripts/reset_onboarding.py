"""Reset one person's onboarding answers and goal; onboarding starts again at their next message (the state is left
pending, like /onboard: onboarding v4, after the Dec 5 reset deleted the row and the next chat never entered
onboarding). Backs up the database first.

    python scripts/reset_onboarding.py --user 1            # shows what would be deleted (nothing changes)
    python scripts/reset_onboarding.py --user 1 --yes      # backs up, deletes, prints the counts

Deleted: their onboarding answers (profile), their goals with each goal's answers, program days
and adjustments, their direction goals and rules, sessions added for a later day (scheduled_sessions), the facts and
limits onboarding saved from their injuries answer ("Injury or limit to plan around: …"), the day adjustments and the
undo copy, and today's coach-first log (so today's messages can go again). In their rules: the waiting body-signal
question, the range note, the fat-loss settings and the body numbers onboarding set. Kept: everything else (wearable
connections, food, workouts, plans, chats, other saved facts, settings). Stop the server first.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import db  # noqa: E402

# (table, how its rows belong to the person)
ROWS = [
    ("goal_answers", "goal_id IN (SELECT id FROM goals WHERE user_id = ?)"),
    ("program_days", "goal_id IN (SELECT id FROM goals WHERE user_id = ?)"),
    ("program_adjustments", "goal_id IN (SELECT id FROM goals WHERE user_id = ?)"),
    ("goals", "user_id = ?"),
    ("direction_rules", "direction_id IN (SELECT id FROM direction_goals WHERE user_id = ?)"),
    ("direction_goals", "user_id = ?"),
    ("scheduled_sessions", "user_id = ?"),
    ("profile", "user_id = ?"),
    ("memory", "user_id = ? AND text LIKE 'Injury or limit to plan around:%'"),
    ("limits", "user_id = ?"),
    ("day_adjust", "user_id = ?"),
    ("plan_undo", "user_id = ?"),
    ("nudge_log", "user_id = ? AND day >= date('now', 'localtime')"),
]
RULES_CLEARED = {"signal_pending": None, "range_note": None, "body": None,
                 "nutrition": {"goal_deficit": None, "deficit_adjust_kcal": None, "deficit_checked": None,
                               "deficit_eased_until": None}}


def counts(user_id: int) -> dict[str, int]:
    with db.connect() as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t} WHERE {where}", (user_id,)).fetchone()[0]
                for t, where in ROWS if t in tables}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--user", type=int, required=True)
    p.add_argument("--yes", action="store_true", help="really delete (after a backup)")
    a = p.parse_args()
    found = counts(a.user)
    print(f"User {a.user}: " + ", ".join(f"{t} {n}" for t, n in found.items()))
    if not a.yes:
        print("Nothing deleted. Run again with --yes to back up and delete these rows.")
        return
    backup = db.backup_db()
    print(f"Backed up to {backup}")
    with db.connect() as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        for table, where in ROWS:
            if table in tables:
                conn.execute(f"DELETE FROM {table} WHERE {where}", (a.user,))
    from datetime import datetime
    from core import onboarding, users
    user = users.get(a.user)
    users.update_rules(user, RULES_CLEARED)
    db.set_onboarding(a.user, onboarding.PENDING, datetime.now(user.tz))     # asked again at their next message
    print("Deleted: " + ", ".join(f"{t} {n}" for t, n in found.items() if n) + ". Onboarding starts at their next "
          "message.")


if __name__ == "__main__":
    main()
