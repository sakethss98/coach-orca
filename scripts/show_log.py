"""Print what the coach sent first (nudge_log: sent, held, dropped, with the reason) and what the Apple shortcuts sent
(ingest_log: saved, duplicate, refused, ping; counts only, never health values).

Usage: python scripts/show_log.py [--nudges | --ingest] [--last 20] [--user 1] [--demo]
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import db  # noqa: E402
from core.config import DEMO_DB_PATH  # noqa: E402


def rows(sql: str, args: tuple) -> list:
    try:
        with db.connect() as conn:
            return list(reversed(conn.execute(sql, args).fetchall()))
    except db.sqlite3.OperationalError as e:            # read-only: never creates or migrates anything
        print(f"({e}: start the server once and it creates the table)")
        return []


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--nudges", action="store_true", help="only nudge_log")
    p.add_argument("--ingest", action="store_true", help="only ingest_log")
    p.add_argument("--last", type=int, default=20)
    p.add_argument("--user", type=int)
    p.add_argument("--demo", action="store_true", help="read demo.db (server.py --fixtures)")
    a = p.parse_args()
    if a.demo:
        db.set_db_path(DEMO_DB_PATH)
    where, args = ("WHERE user_id = ?", (a.user,)) if a.user else ("", ())
    try:
        last_day = db.get_meta("coach_day_last")
    except db.sqlite3.OperationalError:
        last_day = None
    print(f"coach day job last ran: {last_day or 'never'} (UTC)")
    if not a.ingest:
        print(f"\n--- nudge_log (last {a.last}) ---")
        for r in rows(f"SELECT * FROM nudge_log {where} ORDER BY id DESC LIMIT ?", args + (a.last,)):
            first = r["text"].splitlines()[0][:70] if r["text"] else ""
            print(f"{r['at'][:16]}  user {r['user_id']}  {r['kind']:<15} {r['status']:<8} {r['reason']}  | {first}")
    if not a.nudges:
        print(f"\n--- ingest_log (last {a.last}) ---")
        for r in rows(f"SELECT * FROM ingest_log {where} ORDER BY id DESC LIMIT ?", args + (a.last,)):
            print(f"{r['received_at'][:19]}  user {r['user_id'] or '-'}  {r['kind'] or '-':<14} {r['status']:<9} "
                  f"{r['detail'] or ''}")


if __name__ == "__main__":
    main()
