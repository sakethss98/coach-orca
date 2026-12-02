"""Change sets (M5 Part B, FR-15): everything saved from one of their messages (food entries, manual workouts, saved
facts) shares a change set, with each row's state before and after. Typed and spoken messages work the same way.

"No, it's 2 eggs and a banana" or "it's 30 cal" (`correct`) fixes what was saved from one message in one database transaction:
a corrected food entry becomes what logging the corrected words would have saved (same id, same time), an undone row
goes back to its state before the message (an added row is removed), missed food is added at that time, and every
item they didn't correct stays as it was. The estimates are made before the transaction, so a failure changes
nothing. Totals are recomputed in code from the rows afterwards; wearable data is never touched.

Which message: the one whose items the coach names (ids from the tool results, or the saved items listed in the system
message for their latest message, `latest_for_prompt`), within config/voice.yaml `correction_window_hours`. When a
corrected food has the same dish as another recent entry and their words don't say which, code asks which.
"""
import json
import re
from datetime import datetime, timedelta

from core import db
from core.labels import clock

KIND_TABLE = {"food": "food_log", "workout": "manual_workouts", "fact": "memory"}
TABLE_KIND = {v: k for k, v in KIND_TABLE.items()}
# Their words single out one of two same-dish entries: a time ("the 8am one", "at 1") or a position ("the second",
# "breakfast"). A bare number is the new amount ("no, it was 3 eggs"), never a pick.
SINGLES_OUT = re.compile(r"\b\d{1,2}(:\d{2})?\s*(am|pm|o'?clock)\b|\bat \d|\b(both|all|first|second|third|last|latest|"
                         r"earlier|other|morning|afternoon|evening|breakfast|lunch|dinner|snack)\b", re.I)
FAILED = "I couldn't fix that, so your log is as it was."
WHICH = "Which one did you mean: {options}?"
PLAN_NOTE = "Your {time} workout plan used the old entry, so it may change if you ask for a new plan."
FOOD_COLUMNS = ("entry_type", "est_protein_g", "est_fiber_g", "est_carbs_g", "est_calories", "est_caffeine_mg",
                "alcohol_drinks", "confidence")


def window() -> timedelta:
    from core import voice
    return timedelta(hours=voice.settings()["correction_window_hours"])


def record(user, now: datetime, table: str, row_id: int, before: dict | None, after: dict | None) -> None:
    """Note one write in the change set of their latest message (made on the first write from it)."""
    set_id = db.change_set_for(user.id, db.latest_user_message(user.id), now)
    db.add_change_item(user.id, set_id, table, row_id, before, after)


def _live(item: dict) -> dict | None:
    """The row as it is now, when the change set still describes it (None once it was removed)."""
    return db.current_row(item["table"], item["user_id"], item["row_id"]) if item.get("after") else None


def recent_sets(user, now: datetime, exclude_message: int | None = None) -> list[dict]:
    """Change sets within the window, newest first, without the one of the message being answered."""
    sets = db.change_sets_since(user.id, now - window())
    for s in sets:
        for item in s["items"]:
            item["user_id"] = user.id
    return [s for s in sets if exclude_message is None or s["message_id"] != exclude_message]


def describe(table: str, row: dict) -> str:
    if table == "food_log":
        return f"{row['raw_text']} ({clock(row['timestamp'][11:16])})"
    if table == "manual_workouts":
        return f"{row['workout_type']} {row.get('minutes') or ''} min ({clock(row['start'][11:16])})".replace("  ", " ")
    return row["text"]


def latest_for_prompt(user, now: datetime, current_message: int | None, session_id: int | None) -> str | None:
    """One line for the system message: what was saved from their latest earlier message, with ids, when that
    message was in an earlier chat session (within one session the ids are in the conversation), so a correction
    after a new session still knows what to fix."""
    sets = recent_sets(user, now, current_message)
    if not sets or sets[0]["chat_session_id"] == session_id:
        return None
    s = sets[0]
    rows = [(item["table"], _live(item)) for item in s["items"]]
    shown = [f"{TABLE_KIND[t]} {r['id']}: {describe(t, r)}" for t, r in rows if r]
    if not shown:
        return None
    return (f"Saved from their message at {clock(datetime.fromisoformat(s['created_at']))} "
            f"({'voice note' if s['source'] == 'voice' else 'typed'}): " + "; ".join(shown) + ".")


def _find(sets: list[dict], table: str, row_id: int) -> tuple[dict, dict] | None:
    """(change set, item) that saved this row, newest first."""
    for s in sets:
        for item in reversed(s["items"]):
            if item["table"] == table and item["row_id"] == row_id:
                return s, item
    return None


def _same_dish_elsewhere(sets: list[dict], row: dict) -> list[dict]:
    """Other live food entries of the same dish in the two latest change sets."""
    from modules.nutrition.targets import dish_key
    key, others = dish_key(row["raw_text"]), []
    for s in sets[:2]:
        for item in s["items"]:
            other = _live(item) if item["table"] == "food_log" else None
            if other and other["id"] != row["id"] and dish_key(other["raw_text"]) == key and other not in others:
                others.append(other)
    return others


def _food_fields(found: dict, stated: dict) -> dict:
    return {**{k: found["fields"][k] for k in FOOD_COLUMNS}, **stated,
            "nutrition_json": json.dumps(found["items"], default=str), "user_numbers_json": json.dumps(sorted(stated))}


def correct(t, fixes: list[dict], add_food: list[str], message: str) -> dict:
    """Fix what was saved from one of their messages. `fixes`: [{"kind", "id", "new_text" | None, "undo",
    "numbers" {calories, protein_g, ...}}]. Returns {"fixed": bool, "text": code-built text to send as is, ...}."""
    from modules.nutrition import food
    current = db.latest_user_message(t.user.id)
    sets = recent_sets(t.user, t.now, current["id"] if current else None)
    if not sets:
        return {"fixed": False, "reason": "nothing was saved from their messages in the last "
                                          f"{window().total_seconds() / 3600:.0f} hours, so nothing was changed"}
    targets = []
    for fix in fixes:
        table = KIND_TABLE[fix["kind"]]
        found = _find(sets, table, fix["id"])
        if found is None:
            return {"fixed": False, "reason": f"{fix['kind']} {fix['id']} was not saved from one of their messages in "
                                              "the last day, so nothing was changed"}
        targets.append((fix, table, *found))
    chosen = {s["id"] for _, _, s, _ in targets} or {sets[0]["id"]}
    if len(chosen) > 1:
        return {"fixed": False, "reason": "these were saved from different messages; nothing was changed"}
    change_set = next(s for s in sets if s["id"] in chosen)

    # Two same-dish entries and their words don't say which: ask (code-built), change nothing.
    for fix, table, _, item in targets:
        row = _live(item)
        if row is None:
            return {"fixed": False, "reason": f"{fix['kind']} {fix['id']} is already gone; nothing was changed"}
        if table == "food_log" and not SINGLES_OUT.search(message):
            others = _same_dish_elsewhere(sets, row)
            if others:
                options = " or ".join(describe(table, r) for r in [row, *others])
                return {"fixed": False, "asked_which": True, "text": WHICH.format(options=options)}
        if table != "food_log" and not fix.get("undo"):
            return {"fixed": False, "reason": f"a {fix['kind']} can only be undone here; nothing was changed"}

    # Every estimate first (model + USDA), so the transaction below can't fail halfway.
    ops, said = [], []
    when = _set_food_time(change_set)
    try:
        for fix, table, _, item in targets:
            row = _live(item)
            if fix.get("undo"):
                name = describe(table, row).rsplit(" (", 1)[0]
                if item["before"] is None:
                    ops.append({"op": "delete", "table": table, "id": row["id"], "item": item["id"]})
                    said.append(f"Removed {name}.")
                else:
                    ops.append({"op": "restore", "table": table, "id": row["id"], "item": item["id"],
                                "fields": item["before"]})
                    said.append(f"{name} is back to {describe(table, item['before']).rsplit(' (', 1)[0]}.")
                continue
            # Numbers they stated, earlier and now, win (as in edit_food); a new description replaces the old one.
            # Re-estimated from the words + their numbers: the entry logging those would have saved.
            given = food.stated(fix.get("numbers"))
            if not fix.get("new_text") and not given:
                return {"fixed": False, "reason": f"nothing to change for {fix['kind']} {fix['id']}; nothing was "
                                                  "changed"}
            text = (fix.get("new_text") or row["raw_text"]).strip()
            stated = {c: row[c] for c in food.user_numbers(row)} | given if not fix.get("new_text") else given
            found = food.lookup_and_sum(t.user, text, datetime.fromisoformat(row["timestamp"]).date(), stated)
            text = food.clean_name(text, found["read"], found.get("dish"))
            ops.append({"op": "update", "table": table, "id": row["id"], "item": item["id"],
                        "fields": {"raw_text": text, **_food_fields(found, stated),
                                   "updated_at": t.now.isoformat(timespec="seconds")}})
        for text in add_food:
            found = food.lookup_and_sum(t.user, text, when.date())
            text = food.clean_name(text, found["read"], found.get("dish"))
            ops.append({"op": "insert", "table": "food_log", "row": {
                "timestamp": when.isoformat(timespec="seconds"), "raw_text": text.strip(), **_food_fields(found, {}),
                "logged_at": t.now.isoformat(timespec="seconds")}})
        before_day = _food_day(t, when)
        new_ids = db.apply_correction(t.user.id, change_set["id"], ops, t.now)
    except Exception:
        return {"fixed": False, "failed": True, "text": FAILED}

    from modules.nutrition.messages import confirm_entry
    for n, op in enumerate(ops):        # every saved number read back, theirs marked as theirs
        if op["op"] == "update":
            said.append(confirm_entry(db.current_row("food_log", t.user.id, op["id"]), verb="Fixed"))
        elif op["op"] == "insert":
            said.append(confirm_entry(db.current_row("food_log", t.user.id, new_ids[n]), verb="Added"))
    text = " ".join(said)
    after_day = _food_day(t, when)
    if any(op["table"] == "food_log" for op in ops):
        from modules.training.baseline import food_totals
        protein = food_totals(after_day)["protein_g"]
        label = "today" if when.date() == t.day else f"on {when:%a}"
        text += f" Protein {label} is now {protein:.0f} g."
        text += "".join(f" {note}" for note in _plans_affected(t, before_day, after_day, when))
    return {"fixed": True, "text": text, "set_message_at": change_set["created_at"],
            "entries": [op["id"] if op["op"] != "insert" else new_ids[n] for n, op in enumerate(ops)]}


def _set_food_time(change_set: dict) -> datetime:
    """When the food of that message was eaten (its first food entry), else when the message came in."""
    for item in change_set["items"]:
        if item["table"] == "food_log" and (item["after"] or item["before"]):
            return datetime.fromisoformat((item["after"] or item["before"])["timestamp"])
    return datetime.fromisoformat(change_set["created_at"])


def _food_day(t, when: datetime) -> list[dict]:
    import today as today_view
    from core.day import day_of
    return today_view.food_on(t.user, day_of(t.user, when))


def _plans_affected(t, before: list[dict], after: list[dict], when: datetime) -> list[str]:
    """Today's open plans made after that food whose food rule (goals.yaml recent_food_caps) reads differently now."""
    from modules.nutrition.targets import recent_food
    from modules.training.policy import food_cap
    caps = t.user.goals()["recent_food_caps"]
    notes = []
    for plan in db.plans_between(t.user.id, t.day, t.day):
        if plan["status"] != "planned" or plan.get("completed") == 1 or not plan.get("checkin_at"):
            continue
        made = datetime.fromisoformat(plan["checkin_at"])
        if made < when:
            continue
        old, new = food_cap(recent_food(before, made), caps), food_cap(recent_food(after, made), caps)
        if (old or (None,))[0] != (new or (None,))[0]:
            notes.append(PLAN_NOTE.format(time=clock(made)))
    return notes
