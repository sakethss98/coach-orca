"""What we learn from how someone lives with the plan (Commit B, 2026-12-06): seven questions answered from the rows
we already store, read-only. Counts and their own words only: nothing is written, nothing is stored as a label about
the person, and nothing is inferred about health, mood or eating patterns. Every read is one person's rows.

`scripts/person_patterns.py` prints the answers; the weekly suggestion (core/suggestions.py) reads the same counts.

1. Do they do the planned sessions? done / skipped / moved / done differently, per week (program days, workouts)
2. Which ones slip? by session type and weekday
3. When do they actually train vs when it was planned? (the day plan's start vs the workout's start)
4. How steadily do they log food? days with a log out of 7; which meals are usually missing
5. What do they eat most; how often do they reach their protein target?
6. Which coach-first messages get a reply or a tap within 2 h, and which are ignored?
7. What have they asked for more or less of, in their own words?
"""
import json
from collections import Counter
from datetime import date, datetime, time, timedelta

from core import db

WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
DONE, SLIPPED, MOVED = {"done"}, {"skipped", "missed"}, {"rescheduled", "moved"}
OFF_BY_MIN = 120                 # "off the planned time": 2 h or more (the weekly suggestion's rule 2 too)
REPLY_WITHIN = timedelta(hours=2)
MEALS = {"breakfast": (4, 11), "lunch": (11, 15), "dinner": (17, 23)}   # by the hour eaten (ours)

# What the rows can't answer well yet, and the smallest change that would (listed, never added without a go-ahead).
GAPS = [
    ("2, 7: an exercise they swapped", "swap_exercise saves the new content and leaves no trace of the swap",
     "add `swapped: [out, in, date]` to the session's stored content"),
    ("1, 3: a workout done from the plan with no device", "a workout said in chat without a time has no start",
     "keep the reported time on manual_workouts (already a column) whenever they give one; ask once when they don't"),
    ("3: the planned time of a program session never sent as a day plan", "only the day plan stores a start "
     "(daily_checkins.plan_json); a day with no day plan has no planned time", "store the planned start on the "
     "program session when the day plan picks it"),
    ("6: a button tap vs typed words", "a tap reaches us as their typed words (the button's data), so taps and "
     "typing can't be told apart", "keep `source = button` on the messages row, as voice notes keep `voice`"),
    ("7: an onboarding answer changed in chat", "profile keeps only the latest value of each answer",
     "keep the earlier value in the change set (`changesets.record`) when update_my_answer saves a new one"),
]


def _span(user_id: int, start: date, end: date) -> tuple[datetime, datetime]:
    """Their local start of `start` to the end of `end` (food times carry their UTC offset)."""
    from core import users
    tz = users.get(user_id).tz
    return datetime.combine(start, time.min, tz), datetime.combine(end + timedelta(days=1), time.min, tz)


def _weeks(today: date, n: int) -> list[tuple[date, date]]:
    """The last n 7-day windows ending today, oldest first: [(start, end)]."""
    return [(today - timedelta(days=7 * k + 6), today - timedelta(days=7 * k)) for k in range(n - 1, -1, -1)]


def program_sessions(user_id: int, start: date, end: date) -> list[dict]:
    """Every program session of their goals between start and end: {"date", "discipline", "type", "status",
    "moved_from", "added", "optional"}. One person's goals only."""
    with db.connect() as conn:
        rows = conn.execute("SELECT pd.date, pd.sessions_json FROM program_days pd JOIN goals g ON g.id = pd.goal_id "
                            "WHERE g.user_id = ? AND pd.date BETWEEN ? AND ? ORDER BY pd.date",
                            (user_id, start.isoformat(), end.isoformat())).fetchall()
    out = []
    for r in rows:
        for x in json.loads(r["sessions_json"]):
            out.append({"date": date.fromisoformat(r["date"]), "discipline": x["discipline"], "type": x["type"],
                        "status": x.get("status", "planned"), "moved_from": x.get("moved_from"),
                        "added": bool(x.get("added")), "optional": bool(x.get("optional"))})
    return out


def workouts(user_id: int, start: date, end: date) -> list[dict]:
    """Their workouts from chat and devices: {"date", "start" (datetime), "type", "source"}. One person's rows."""
    lo, hi = start.isoformat(), (end + timedelta(days=1)).isoformat()
    with db.connect() as conn:
        manual = conn.execute("SELECT workout_type, start FROM manual_workouts WHERE user_id = ? AND start >= ? AND "
                              "start < ?", (user_id, lo, hi)).fetchall()
        device = conn.execute("SELECT workout_type, start, source FROM device_workouts WHERE user_id = ? AND "
                              "start >= ? AND start < ?", (user_id, lo, hi)).fetchall()
    out = [{"type": r["workout_type"], "start": datetime.fromisoformat(r["start"]), "source": "chat"} for r in manual]
    out += [{"type": r["workout_type"], "start": datetime.fromisoformat(r["start"]), "source": r["source"]}
            for r in device]
    for w in out:
        w["date"] = w["start"].date()
    return sorted(out, key=lambda w: w["start"])


def _kind(session_type: str, discipline: str) -> str:
    """A session or workout in plain words, so a planned one and a done one compare: run / strength / other."""
    if discipline == "run" or session_type in ("easy_run", "long_run", "running"):
        return "run"
    if discipline == "strength" or session_type == "strength":
        return "strength"
    return "other"


def follow_through(user_id: int, today: date, weeks: int = 4) -> list[dict]:
    """1. Per week: planned (counted sessions up to yesterday), done, skipped (skipped or missed), moved, done
    differently (a slipped session on a day they did another kind of workout)."""
    out = []
    for start, end in _weeks(today, weeks):
        last = min(end, today - timedelta(days=1))
        sessions = [x for x in program_sessions(user_id, start, last)
                    if not x["optional"] and x["status"] != "removed"]
        done_days = {}
        for w in workouts(user_id, start, last):
            done_days.setdefault(w["date"], set()).add(_kind(w["type"], ""))
        slipped = [x for x in sessions if x["status"] in SLIPPED]
        differently = [x for x in slipped if done_days.get(x["date"], set()) - {_kind(x["type"], x["discipline"])}]
        out.append({"from": start, "to": end, "planned": len(sessions),
                    "done": sum(1 for x in sessions if x["status"] in DONE),
                    "skipped": len(slipped) - len(differently), "done_differently": len(differently),
                    "moved": sum(1 for x in sessions if x["status"] in MOVED)})
    return out


def slips(user_id: int, today: date, weeks: int = 4) -> dict:
    """2. Skipped or missed sessions by session type and by weekday: {"by_type": {type: (slipped, planned)},
    "by_weekday": {Mon: (slipped, planned)}}."""
    sessions = [x for x in program_sessions(user_id, today - timedelta(days=7 * weeks - 1), today - timedelta(days=1))
                if not x["optional"] and x["status"] not in ("removed", "rescheduled", "moved")]
    by_type, by_day = Counter(), Counter()
    planned_type, planned_day = Counter(), Counter()
    for x in sessions:
        key, day = f"{x['discipline']}.{x['type']}", WEEKDAYS[x["date"].weekday()]
        planned_type[key] += 1
        planned_day[day] += 1
        if x["status"] in SLIPPED:
            by_type[key] += 1
            by_day[day] += 1
    return {"by_type": {k: (by_type[k], planned_type[k]) for k in planned_type},
            "by_weekday": {d: (by_day[d], planned_day[d]) for d in WEEKDAYS if planned_day[d]}}


def moves(user_id: int, today: date, weeks: int = 3) -> list[dict]:
    """Sessions moved from one day to another: {"week" (0 = the oldest window), "type", "from", "to"} (weekdays)."""
    out = []
    for n, (start, end) in enumerate(_weeks(today, weeks)):
        for x in program_sessions(user_id, start, end):
            if x["moved_from"]:
                out.append({"week": n, "type": f"{x['discipline']}.{x['type']}",
                            "from": date.fromisoformat(x["moved_from"]).weekday(), "to": x["date"].weekday()})
    return out


def timing(user_id: int, today: date, weeks: int = 4) -> dict:
    """3. The day plan's start vs when they actually trained that day (the workout nearest it): {"compared",
    "median_off_min", "off_2h", "planned_hours": Counter, "actual_hours": Counter, "pairs": [(planned, actual)]}."""
    start = today - timedelta(days=7 * weeks - 1)
    with db.connect() as conn:
        rows = conn.execute("SELECT day, plan_json FROM daily_checkins WHERE user_id = ? AND day BETWEEN ? AND ? "
                            "AND plan_json IS NOT NULL", (user_id, start.isoformat(), today.isoformat())).fetchall()
    done = workouts(user_id, start, today)
    pairs = []
    for r in rows:
        planned = (json.loads(r["plan_json"]) or {}).get("start")
        if not planned:
            continue
        planned = datetime.fromisoformat(planned)
        same_day = [w["start"] for w in done if w["date"] == planned.date()]
        if same_day:
            actual = min(same_day, key=lambda s: abs((s - planned).total_seconds()))
            pairs.append((planned, actual))
    offs = sorted(abs((a - p).total_seconds()) / 60 for p, a in pairs)
    return {"compared": len(pairs), "median_off_min": round(offs[len(offs) // 2]) if offs else None,
            "off_2h": sum(1 for o in offs if o >= OFF_BY_MIN),
            "planned_hours": Counter(p.hour for p, _ in pairs), "actual_hours": Counter(a.hour for _, a in pairs),
            "pairs": pairs}


def food_logging(user_id: int, today: date, weeks: int = 4) -> dict:
    """4. Days with a food log out of 7, per week, and how often each meal is missing on days they logged."""
    per_week, logged_days = [], {}
    for start, end in _weeks(today, weeks):
        rows = db.food_between(user_id, *_span(user_id, start, end))
        days = {}
        for e in rows:
            when = datetime.fromisoformat(e["timestamp"])
            days.setdefault(when.date(), []).append(when.hour)
        logged_days.update(days)
        per_week.append({"from": start, "to": end, "days_logged": len(days)})
    missing = {meal: sum(1 for hours in logged_days.values() if not any(lo <= h < hi for h in hours))
               for meal, (lo, hi) in MEALS.items()}
    return {"weeks": per_week, "days_logged": len(logged_days), "meal_missing": missing}


def food_most(user_id: int, today: date, weeks: int = 4, targets_for=None) -> dict:
    """5. Their most-logged foods (as they wrote them, grouped by dish) and on how many logged days they reached
    their protein target (`targets_for(day)` -> grams or None; None = no target known)."""
    from modules.nutrition.targets import dish_key
    start = today - timedelta(days=7 * weeks - 1)
    rows = db.food_between(user_id, *_span(user_id, start, today))
    names: dict[str, Counter] = {}
    protein: Counter = Counter()
    for e in rows:
        key = dish_key(e["raw_text"]) or e["raw_text"].lower()
        names.setdefault(key, Counter())[e["raw_text"]] += 1
        protein[datetime.fromisoformat(e["timestamp"]).date()] += e["est_protein_g"] or 0
    top = sorted(names.items(), key=lambda kv: -sum(kv[1].values()))[:5]
    reached, known = 0, 0
    for day, grams in protein.items():
        target = targets_for(day) if targets_for else None
        if target:
            known += 1
            reached += grams >= target
    return {"top": [(c.most_common(1)[0][0], sum(c.values())) for _, c in top], "protein_days_known": known,
            "protein_reached": reached, "days_logged": len(protein)}


def nudge_replies(user_id: int, today: date, weeks: int = 4) -> dict:
    """6. Coach-first messages sent, by kind, and how many got a reply or a tap within 2 h: {kind: (answered,
    sent)}."""
    start = today - timedelta(days=7 * weeks - 1)
    with db.connect() as conn:
        sent = conn.execute("SELECT kind, at FROM nudge_log WHERE user_id = ? AND status = 'sent' AND day BETWEEN ? "
                            "AND ?", (user_id, start.isoformat(), today.isoformat())).fetchall()
        theirs = [datetime.fromisoformat(r["ts"]) for r in conn.execute(
            "SELECT ts FROM messages WHERE user_id = ? AND role = 'user'", (user_id,)).fetchall()]
    out: dict[str, list[int]] = {}
    for r in sent:
        at = datetime.fromisoformat(r["at"])
        answered = any(at < ts <= at + REPLY_WITHIN for ts in theirs)
        found = out.setdefault(r["kind"], [0, 0])
        found[0] += answered
        found[1] += 1
    return {k: tuple(v) for k, v in out.items()}


def asked_for(user_id: int, today: date, weeks: int = 4) -> list[tuple[str, str]]:
    """7. What they asked for more or less of, in their words: (where, their words) from saved facts, the mix they
    steered, days off, sessions they added or took off. No reading between the lines."""
    start = today - timedelta(days=7 * weeks - 1)
    out = []
    with db.connect() as conn:
        for r in conn.execute("SELECT text FROM memory WHERE user_id = ? AND created_at >= ? ORDER BY id",
                              (user_id, start.isoformat())).fetchall():
            out.append(("saved fact", r["text"]))
        for r in conn.execute("SELECT a.reason FROM program_adjustments a JOIN goals g ON g.id = a.goal_id WHERE "
                              "g.user_id = ? AND a.kind = 'replanned' AND a.created_at >= ? ORDER BY a.id",
                              (user_id, start.isoformat())).fetchall():
            out.append(("plan change", r["reason"]))
    for x in program_sessions(user_id, start, today + timedelta(days=28)):
        if x["added"]:
            out.append(("session added", f"{x['discipline']}.{x['type']} on {x['date']:%a %b} {x['date'].day}"))
        if x["status"] == "removed":
            out.append(("session taken off", f"{x['discipline']}.{x['type']} on {x['date']:%a %b} {x['date'].day}"))
    rules = db.get_user_rules(user_id)
    if (rules or {}).get("rest_days"):
        out.append(("days off", ", ".join(d.title() for d in rules["rest_days"])))
    return out
