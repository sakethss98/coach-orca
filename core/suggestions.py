"""One weekly suggestion (Commit C, 2026-12-06; config/suggestions.yaml): the plan follows how their life actually runs,
and is never changed without their yes.

Once a week, Sunday evening (through the coach-first limits and quiet hours, logged in nudge_log as
`weekly_suggestion` with its own priority), code reads the last 3 weeks (core/patterns.py: their rows only) and the
first rule that fires becomes one question with [Yes] [No], in code's words:
1. the same session moved to the same other weekday in 2 of the last 3 weeks -> that weekday from now on;
2. most sessions done 2 h+ off the planned time -> their training time moved to when they train;
3. a session type that slipped in 2 of the last 3 weeks -> a shorter version of it;
4. fewer training days done than planned, 3 weeks running -> one fewer day a week (when their range can't already
   move down: modules/goals/range_adapt.py does that);
5. more done than planned, with no pain, illness or easier days lately -> an extra easy session this week.
The question waits as a pending change (core/changes.py, kind `weekly_suggestion`). Yes: the change is stored on the
goal (so every rebuild keeps it: `service.tweaks`), the weeks after this one are rebuilt through every check
(`service.replan_future`, keep_this_week: this week stays as planned), and the next 3 days are shown with [Undo] (the days and the stored answers both go back).
No: the same suggestion isn't made again for 4 weeks. Nothing fires before 2 full weeks on the plan; at most one a
week.
"""
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from functools import lru_cache

import yaml

from core import changes, db, patterns
from core.config import ROOT
from core.replies import Button, Reply

KIND = "weekly_suggestion"
WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
BUTTONS = (Button("Yes", "yes"), Button("No", "no"))
UNDO = [{"label": "Undo", "data": "undo that plan change"}]
NOT_SAFE = "I couldn't make that change and keep the plan's safety checks, so nothing changed."


@lru_cache(maxsize=1)
def settings() -> dict:
    return yaml.safe_load((ROOT / "config" / "suggestions.yaml").read_text())


changes.TTL_BY_KIND[KIND] = timedelta(hours=settings()["answer_within_hours"])


def _label(type_key: str) -> str:
    """"run.easy" -> "easy run", "strength.lower" -> "lower-body lift" (their words for a session)."""
    discipline, kind = type_key.split(".")
    if discipline == "run":
        return {"easy": "easy run", "short": "short run", "long": "long run", "pace": "pace run"}.get(kind, "run")
    if discipline == "strength":
        return {"lower": "lower-body lift", "upper": "upper-body lift", "full": "full-body lift"}.get(kind, "lift")
    return {"intervals": "conditioning session", "mobility": "mobility session", "core": "core session",
            "cross": "cross-training session"}.get(kind, "session")


def _goal(user):
    from modules.goals import service
    found = service.active(user)
    return found[0] if found else None


def _on_plan_since(goal: dict) -> date | None:
    days = db.program_days(goal["id"])
    return min((d["date"] for d in days if d["sessions"]), default=None)


def _declined(user_id: int, key: str, now: datetime) -> bool:
    """They said no to this suggestion within the cooldown."""
    since = now - timedelta(weeks=settings()["cooldown_weeks"])
    with db.connect() as conn:
        rows = conn.execute("SELECT args_json, decided_at FROM pending_changes WHERE user_id = ? AND kind = ? AND "
                            "status = 'cancelled'", (user_id, KIND)).fetchall()
    import json
    return any(json.loads(r["args_json"]).get("key") == key and r["decided_at"]
               and datetime.fromisoformat(r["decided_at"]) >= since for r in rows)


# --- the rules (each returns {"key", "text", "change"} or None) --------------------------------------------------

def same_move(user, today: date) -> dict | None:
    weeks = settings()["rules"]["same_move"]["weeks"]
    seen = defaultdict(set)
    for m in patterns.moves(user.id, today, settings()["look_back_weeks"]):
        if m["from"] != m["to"]:
            seen[(m["type"], m["from"], m["to"])].add(m["week"])
    found = [(k, len(w)) for k, w in seen.items() if len(w) >= weeks]
    if not found:
        return None
    (type_key, a, b), _ = max(found, key=lambda kw: kw[1])
    return {"key": f"move:{type_key}:{a}:{b}", "change": {"move": {"type": type_key, "from": a, "to": b}},
            "done": f"Done: your {_label(type_key)} is on {WEEKDAY_NAMES[b]}s from next week.",
            "text": f"Your {WEEKDAY_NAMES[a]} {_label(type_key)} keeps landing on {WEEKDAY_NAMES[b]}. Want it on "
                    f"{WEEKDAY_NAMES[b]}s from now on?"}


TIMES = (("morning", 4, 11), ("lunch", 11, 15), ("evening", 15, 24))


def _slot(hour: int) -> str:
    return next(name for name, lo, hi in TIMES if lo <= hour < hi)


def time_off(user, today: date) -> dict | None:
    r = settings()["rules"]["time_off"]
    t = patterns.timing(user.id, today, settings()["look_back_weeks"])
    if t["compared"] < r["min_days"] or t["off_2h"] / t["compared"] < r["share"]:
        return None
    hour, _ = Counter(a.hour for _, a in t["pairs"]).most_common(1)[0]
    slot = _slot(hour)
    if slot == (db.profile_answers(user.id).get("preferred_time") or ""):
        return None                                   # already their time: the day plan's start is the issue
    planned, _ = Counter(p.hour for p, _ in t["pairs"]).most_common(1)[0]
    from core.labels import clock
    return {"key": f"time:{slot}", "change": {"preferred_time": slot},
            "done": f"Done: your sessions are planned for the {slot} from now on.",
            "text": f"Most of your sessions happen around {clock(time(hour, 0))}, not the {clock(time(planned, 0))} "
                    f"planned. Want your sessions planned for the {slot} from now on?"}


def skipped_type(user, today: date) -> dict | None:
    r = settings()["rules"]["skipped_type"]
    weeks = patterns._weeks(today, settings()["look_back_weeks"])
    slipped = defaultdict(set)
    for n, (start, end) in enumerate(weeks):
        for x in patterns.program_sessions(user.id, start, min(end, today - timedelta(days=1))):
            if x["status"] in patterns.SLIPPED and not x["optional"]:
                slipped[f"{x['discipline']}.{x['type']}"].add(n)
    found = [k for k, w in slipped.items() if len(w) >= r["weeks"] and not k.endswith(".long")]
    if not found:
        return None
    key = max(found, key=lambda k: len(slipped[k]))
    goal = _goal(user)
    if goal is None:
        return None
    from modules.goals import service
    t = service.template_of(goal)
    discipline, kind = key.split(".")
    if discipline not in t.disciplines:
        return None
    coming = [x.get("amount") or 0 for d in db.program_days(goal["id"]) if d["date"] > today for x in d["sessions"]
              if x["discipline"] == discipline and x["type"] == kind]
    if not coming:
        return None
    now_amount = max(coming)
    if t.disciplines[discipline].measure == "min":
        cap, said = float(r["shorter_min"]), f"{r['shorter_min']} min"
    else:
        cap = round(now_amount * r["shorter_km_share"], 1)
        from core import units
        said = units.distance(cap)
    if cap >= now_amount:
        return None
    return {"key": f"shorter:{key}", "change": {"shorter": {key: cap}},
            "done": f"Done: your {_label(key)} is about {said} from next week.",
            "text": f"Your {_label(key)} slipped in {len(slipped[key])} of the last {len(weeks)} weeks. Want a shorter "
                    f"version, about {said}, from now on?"}


def fewer_days(user, today: date) -> dict | None:
    weeks = settings()["rules"]["fewer_days"]["weeks"]
    goal = _goal(user)
    if goal is None:
        return None
    from modules.goals import service
    a = service.answers(goal)
    if a.get("range_key") and int(a.get(a["range_key"]) or 0) > int(a.get("range_low") or 0):
        return None                       # their range can still move down on its own (range_adapt)
    current = int(a.get("days_per_week") or 0)
    if current <= 2:
        return None
    done_less = []
    for start, end in patterns._weeks(today, weeks):
        sessions = patterns.program_sessions(user.id, start, min(end, today - timedelta(days=1)))
        planned = {x["date"] for x in sessions if not x["optional"] and x["status"] not in ("removed", "rescheduled")}
        did = {x["date"] for x in sessions if x["status"] == "done"} | \
            {w["date"] for w in patterns.workouts(user.id, start, end)}
        done_less.append(bool(planned) and len(did) < len(planned))
    if not all(done_less):
        return None
    return {"key": f"days:{current - 1}", "change": {"days_per_week": current - 1},
            "done": f"Done: {current - 1} training days a week from next week.",
            "text": f"The last {weeks} weeks each had fewer training days done than the {current} planned. Want to "
                    f"plan {current - 1} days a week from now on?"}


def more_done(user, today: date) -> dict | None:
    r = settings()["rules"]["more_done"]
    goal = _goal(user)
    if goal is None:
        return None
    quiet_from = today - timedelta(days=r["quiet_days"])
    with db.connect() as conn:
        easier = conn.execute("SELECT COUNT(*) FROM day_adjust WHERE user_id = ? AND day >= ?",
                              (user.id, quiet_from.isoformat())).fetchone()[0]
    if easier or db.active_limits(user.id):
        return None                       # pain, illness or an easier day lately: no extra
    for start, end in patterns._weeks(today, r["weeks"]):
        planned = {x["date"] for x in patterns.program_sessions(user.id, start, end)
                   if not x["optional"] and x["status"] != "removed"}
        did = {w["date"] for w in patterns.workouts(user.id, start, end)}
        if not planned or len(did) <= len(planned):
            return None
    return {"key": "extra", "change": {"extra": True},
            "text": "You've been fitting in more than the plan, and nothing says you need it easier. Want an extra "
                    "easy session this week?"}


RULES = (same_move, time_off, skipped_type, fewer_days, more_done)


def passes(user, change: dict, today: date, now: datetime, use_fixtures: bool = False) -> bool:
    """Would the change keep every safety check? Checked before asking (a rebuild, never saved), so a yes is never
    met with "I couldn't". A training time or an extra session doesn't rebuild the plan (the extra is checked when
    it's added)."""
    from modules.goals import service
    if "move" not in change and "shorter" not in change and "days_per_week" not in change:
        return True
    goal = _goal(user)
    return goal is not None and service.replan_future(user, goal, today, now, use_fixtures, "check", dry_run=True,
                                                      extra=change, keep_this_week=True) is None


def check(user, today: date, now: datetime, use_fixtures: bool = False) -> dict | None:
    """The week's one suggestion: the first rule (in priority order) that fires, wasn't declined lately, and keeps
    every safety check."""
    for rule in RULES:
        found = rule(user, today)
        if found and not _declined(user.id, found["key"], now) and \
                passes(user, found["change"], today, now, use_fixtures):
            return {**found, "rule": rule.__name__}
    return None


def due(user, now: datetime) -> bool:
    """Sunday evening, 2 full weeks on an active plan, and none sent in the last 6 days."""
    from core.day import day_of
    s = settings()
    after = time.fromisoformat(s["send"]["after"])
    if now.weekday() != s["send"]["weekday"] or now.time() < after:
        return False
    goal = _goal(user)
    since = _on_plan_since(goal) if goal else None
    if since is None or (day_of(user, now) - since).days < s["start_after_days"]:
        return False
    day = day_of(user, now)
    return not any(n["kind"] == KIND for k in range(7)
                   for n in db.nudges_on(user.id, day - timedelta(days=k), ("sent", "reply")))


def send(user, now: datetime, deliver, use_fixtures: bool = False) -> bool:
    """Ask the week's suggestion when one is due and fires, through the coach-first limits. The question waits as a
    pending change only once it went out."""
    from core import nudges
    from core.day import day_of
    if not due(user, now):
        return False
    found = check(user, day_of(user, now), now, use_fixtures)
    if not found:
        return False
    if not nudges.send(user, KIND, Reply(found["text"], BUTTONS), now, deliver):
        return False
    db.add_pending_change(user.id, None, KIND, {**found, "asked": found["text"],
                                                "declined": "OK, I'll leave it as it is."}, found["text"], now)
    return True


# --- their yes ----------------------------------------------------------------------------------------------------

@changes.applies(KIND)
def apply(user, args: dict, now: datetime, use_fixtures: bool) -> str:
    """Store the change on the goal (or their answers), rebuild the coming days through every check, show the next 3
    days. When the rebuild doesn't pass, everything goes back and nothing changed."""
    from core import onboarding, plan_view, users
    from core.day import day_of
    from modules.goals import service
    goal = _goal(user)
    if goal is None:
        return "There's no active plan to change, so nothing changed."
    a = service.answers(goal)
    day = day_of(user, now)
    days_before = db.program_days(goal["id"])
    change = args["change"]
    old_goal, old_profile = {}, {}
    if "move" in change:
        old_goal["weekday_moves"] = a.get("weekday_moves")
        db.set_goal_answer(goal["id"], "weekday_moves", (a.get("weekday_moves") or []) + [change["move"]], "user")
    if "shorter" in change:
        old_goal["shorter"] = a.get("shorter")
        db.set_goal_answer(goal["id"], "shorter", {**(a.get("shorter") or {}), **change["shorter"]}, "user")
    if "days_per_week" in change:
        old_goal["days_per_week"] = a.get("days_per_week")
        db.set_goal_answer(goal["id"], "days_per_week", change["days_per_week"], "user")
    if "preferred_time" in change:
        old_profile["preferred_time"] = db.profile_answers(user.id).get("preferred_time")
        onboarding.save(users.get(user.id), "preferred_time", change["preferred_time"], now)
    if "extra" in change:
        text = _extra(user, goal, day, now, use_fixtures)
        if text is None:
            return NOT_SAFE
    else:
        problem = service.replan_future(users.get(user.id), db.get_goal(goal["id"]), day, now, use_fixtures,
                                        f"weekly suggestion: {args['key']}", keep_this_week=True)
        if problem:
            for key, value in old_goal.items():
                db.set_goal_answer(goal["id"], key, value, "user")
            for key, value in old_profile.items():
                db.set_profile(user.id, key, value, "user", now)
            return NOT_SAFE
        text = args["done"]
    snap_at = now.isoformat(timespec="seconds")
    db.set_plan_undo(user.id, goal["id"], [dict(d, date=d["date"].isoformat()) for d in days_before], now)
    db.set_goal_answer(goal["id"], "undo_answers", {"at": snap_at, "goal": old_goal, "profile": old_profile}, "code")
    return f"{text}\n{plan_view.view(users.get(user.id), now, 3, use_fixtures)}"


def _extra(user, goal: dict, day: date, now: datetime, use_fixtures: bool) -> str | None:
    """An extra easy session on the first free day left this week (the existing extra-session path: for this week
    only, checked by the plan's rules)."""
    from programs.validate import validate_plan
    from modules.goals import service, sessions
    t = service.template_of(goal)
    days = db.program_days(goal["id"])
    key = next(((d, k) for d in t.disciplines for k, st in t.disciplines[d].session_types.items()
                if d == "run" and k == "easy"), None) or next(
        ((d, k) for d in t.disciplines for k, st in t.disciplines[d].session_types.items() if st.recovery), None)
    if key is None:
        return None
    week = next((d["week"] for d in days if d["date"] > day), None)
    for d in [x for x in days if x["date"] > day and x["week"] == week and not x["sessions"]]:
        trial = sessions.add(days, d["date"], key, sessions.default_amount(t, days, d["date"], key), extra=True)
        if isinstance(trial, str):
            continue
        p, _ = service.profile_for(user, goal, t, trial[0]["date"], now, use_fixtures)
        if not validate_plan(trial, p, t, goal["variant"]):
            service._save(goal, trial)
            return f"Done: an extra {_label('.'.join(key))} on {d['date']:%A}, this week only."
    return None
