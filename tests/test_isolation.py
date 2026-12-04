"""User isolation across every table (2026-12-03 re-run after items 1-7 and the audit): every table holding a
person's data is keyed by user_id or hangs off a row that is; /delete removes all of one person's rows and none of
anyone else's. A new table that holds a person's data without either fails here."""
import sqlite3

from core import db

# Tables with no user_id of their own: children (removed through their parent) or nothing about a person.
CHILDREN = {"direction_rules": ("direction_id", "direction_goals"), "goal_answers": ("goal_id", "goals"),
            "program_adjustments": ("goal_id", "goals"), "program_days": ("goal_id", "goals"),
            "plan_blocks_done": ("plan_id", "plans")}
NOT_PERSONAL = {"alerts_sent", "backups", "meta", "sqlite_sequence", "weather_cache", "users", "invites"}


def _tables(conn):
    return [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]


def _columns(conn, table):
    return list(conn.execute(f'PRAGMA table_info("{table}")'))


def _value(col_type: str, n: int):
    t = (col_type or "").upper()
    return n if "INT" in t else float(n) if "REAL" in t else f"v{n}"


def _insert(conn, table, fixed: dict, n: int) -> int:
    row = dict(fixed)
    for cid, name, col_type, notnull, default, pk in _columns(conn, table):
        if name in row or (pk and "INT" in (col_type or "").upper() and name == "id"):
            continue
        row[name] = _value(col_type, n * 100 + cid)
    cur = conn.execute(f'INSERT OR IGNORE INTO "{table}" ({", ".join(row)}) VALUES ({", ".join("?" * len(row))})',
                       list(row.values()))
    return cur.lastrowid


def test_every_table_is_keyed_by_user_or_a_parent_or_holds_nothing_personal(temp_db):
    with db.connect() as conn:
        for table in _tables(conn):
            names = [c[1] for c in _columns(conn, table)]
            assert "user_id" in names or table in CHILDREN or table in NOT_PERSONAL, \
                f"{table}: holds rows with no user_id, no parent and isn't listed as not personal"


def test_delete_removes_every_row_of_one_person_and_none_of_anyone_elses(temp_db):
    a, b = db.add_user("111", "A"), db.add_user("222", "B")
    with db.connect() as conn:
        parents = {}
        for user in (a, b):
            for k, table in enumerate(t for t in _tables(conn) if t not in CHILDREN and t not in NOT_PERSONAL
                                      and "user_id" in [c[1] for c in _columns(conn, t)]):
                fixed = {"user_id": user}
                if table == "users":
                    continue
                row_id = _insert(conn, table, fixed, user * 1000 + k)
                if table in ("goals", "direction_goals", "plans"):
                    parents[(user, table)] = row_id
            for child, (column, parent) in CHILDREN.items():
                _insert(conn, child, {column: parents[(user, parent)]}, user * 1000 + 900)
    before_b = _counts(b, parents)
    db.delete_user_data(a)
    after_a, after_b = _counts(a, parents), _counts(b, parents)
    assert all(n == 0 for n in after_a.values()), {t: n for t, n in after_a.items() if n}
    assert after_b == before_b and all(n >= 1 for n in after_b.values())


def _counts(user, parents) -> dict:
    with db.connect() as conn:
        out = {}
        for table in _tables(conn):
            names = [c[1] for c in _columns(conn, table)]
            if "user_id" in names and table not in NOT_PERSONAL:
                out[table] = conn.execute(f'SELECT COUNT(*) FROM "{table}" WHERE user_id = ?', (user,)).fetchone()[0]
        for child, (column, parent) in CHILDREN.items():
            out[child] = conn.execute(f'SELECT COUNT(*) FROM "{child}" WHERE {column} = ?',
                                      (parents[(user, parent)],)).fetchone()[0]
    return out
