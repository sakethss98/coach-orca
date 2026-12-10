"""The goals module's glue: the database and device data in, the pure engine (programs/, feasibility, generator,
adjust) in the middle, code-built text out. Tools (modules/goals/tools.py) and ingest call these.
"""
import copy
import logging
from datetime import date, datetime, timedelta

from connectors.health import Health
from core import db, memory
from programs import library
from programs.schema import Template
from modules.goals import adjust as adjusting
from modules.goals import direction, feasibility, messages, profile as profiles, steady
from modules.goals.generator import apply_limits as apply_limits_to, generate
from programs.validate import validate_plan

log = logging.getLogger(__name__)
PROFILE_DAYS = 42          # the device data a profile reads: 6 weeks before the plan starts
ADJUST_DAYS = 60           # adjustments look this far back (older days are already marked)


def template_for(text: str) -> Template | None:
    """The offered template whose `matches` words appear in their goal ("half marathon"), or None."""
    lowered = text.lower()
    return next((t for t in library.offered() if any(m.lower() in lowered for m in t.matches)), None)


def signals_for(user, use_fixtures: bool, start: date, end: date, now: datetime) -> dict:
    try:
        return Health(use_fixtures).signals(user, start, end, now)
    except Exception as e:           # no device data must never block a goal: chat workouts only
        log.warning("goal signals unavailable (%s)", type(e).__name__)
        manual = Health(use_fixtures).manual_by_day(user, start, end)
        from connectors.health import neutral_day
        return {d: neutral_day(date.fromisoformat(d), None, w) for d, w in manual.items()}


def answers(goal: dict) -> dict:
    return {k: v["value"] for k, v in db.goal_answers(goal["id"]).items()}


def refresh_data_answers(goal: dict, t: Template, sig: dict, start: date) -> None:
    """Data answers what it can, and beats an earlier answer."""
    for key, value in profiles.from_data(t, sig, start).items():
        db.set_goal_answer(goal["id"], key, value, "data")


def profile_for(user, goal: dict, t: Template, start: date, now: datetime, use_fixtures: bool):
    sig = signals_for(user, use_fixtures, start - timedelta(days=PROFILE_DAYS), start - timedelta(days=1), now)
    their = {**answers(goal), "rest_days": user.goals().get("rest_days") or []}     # days they keep off (saved)
    from core import onboarding_review
    told = onboarding_review.told_history(db.profile_answers(user.id).get(onboarding_review.TOLD))
    if told:                                      # their runs as they told it (onboarding v3's review)
        their["told_run"] = told
    return profiles.build(t, their, sig, start, db.active_limits(user.id)), sig


def replan_future(user, goal: dict, day: date, now: datetime, use_fixtures: bool, reason: str,
                  dry_run: bool = False, extra: dict | None = None, keep_this_week: bool = False) -> str | None:
    """`replan` (below), saying only why it couldn't (None when it did). Callers that tell them what happened read
    `replan` itself (the long run's new day, "from next week")."""
    return replan(user, goal, day, now, use_fixtures, reason, dry_run, extra, keep_this_week)["problem"]


def replan(user, goal: dict, day: date, now: datetime, use_fixtures: bool, reason: str, dry_run: bool = False,
           extra: dict | None = None, keep_this_week: bool = False) -> dict:
    """The coming days built again (their level now, their saved days off, their answers), saved only if the whole
    plan passes every check. Returns {"problem": None or why not (nothing changed), "from_next_week": bool,
    "long_moved": (from_day, to_day) or None}.

    Mid-week (follow-ups, 2026-12-06): the new plan is built from the start of the current plan week, so the rest of
    this week is filled from it: days already past (and today, when something on it is done) stay as they were,
    today onward is rebuilt, and every check runs on the whole plan, this week included. This week's long run never
    just disappears: it stays on its day or moves (`long_moved`, said in one line). When this week can't pass the
    checks (or would lose its long run), the old remaining sessions stay and the change starts with next week
    (`from_next_week`). `keep_this_week` asks for that directly (the weekly suggestion). `dry_run`: checked, never
    saved; `extra`: standing changes to try on top of theirs (`tweaks`; "days_per_week")."""
    old = db.program_days(goal["id"])
    this_week = next((d["week"] for d in old if d["date"] == day), None)
    if not keep_this_week and this_week is not None:
        week_start = min(d["date"] for d in old if d["week"] == this_week)
        found = _rebuild(user, goal, day, now, use_fixtures, extra, old, keep_until=None, build_from=week_start)
        if found.get("merged") is not None and not found["problem"]:
            long_from, long_to = _long_this_week(old, found["merged"], day, this_week)
            if long_from is None or long_to is not None:
                return _commit(goal, found, day, reason, dry_run, False,
                               (long_from, long_to) if long_from and long_to and long_from != long_to else None)
    last = max((d["date"] for d in old if d["week"] == this_week), default=day) if this_week is not None else day
    found = _rebuild(user, goal, day, now, use_fixtures, extra, old, keep_until=max(day, last), build_from=None)
    if found["problem"]:
        return {"problem": found["problem"], "from_next_week": False, "long_moved": None}
    return _commit(goal, found, max(day, last), reason, dry_run, this_week is not None and last > day, None)


def _rebuild(user, goal: dict, day: date, now: datetime, use_fixtures: bool, extra: dict | None, old: list[dict],
             keep_until: date | None, build_from: date | None) -> dict:
    """A new plan merged with the days kept: {"problem", "merged", "best"}. `build_from`: the plan is built from the
    start of this week and taken from today on (past days, and today when something on it is done, kept);
    `keep_until`: every old day through it is kept and the plan is built from the day after (the old way)."""
    import dataclasses
    t = template_of(goal)
    start = build_from or _start(keep_until or day)
    event = date.fromisoformat(goal["event_date"]) if goal["event_date"] else None
    p, _ = profile_for(user, goal, t, start, now, use_fixtures)
    if extra and extra.get("days_per_week"):
        p = dataclasses.replace(p, days_per_week=int(extra["days_per_week"]))
    t = _with_history(goal, t, p)
    rules = db.confirmed_direction_rules(user.id)
    best = best_plan(t, p, start, event, strength_for(user, goal), direction.days_by_discipline(rules),
                     recovery_for(goal, start))
    if best["plan"] is None:
        return {"problem": "the plan wouldn't fit before your race that way" if not best["a"]["feasible"] else
                "it wouldn't pass the plan's safety checks", "merged": None, "best": best}
    plan = best["plan"]
    if build_from is not None:
        today = next((d for d in old if d["date"] == day), None)
        today_done = bool(today) and any(x.get("status") in ("done", "skipped") for x in today["sessions"])
        cut = day if today_done else day - timedelta(days=1)        # kept: through yesterday, or today when done
        past = [d for d in old if d["date"] <= cut]
        first_new = next((d for d in plan["days"] if d["date"] > cut), None)
        old_week = next((d["week"] for d in old if first_new and d["date"] == first_new["date"]), None)
        if first_new is None or old_week is None:
            return {"problem": "it wouldn't pass the plan's safety checks", "merged": None, "best": best}
        offset = old_week - first_new["week"]
        coming = tweaks(goal, [{**d, "week": d["week"] + offset} for d in plan["days"] if d["date"] > cut], extra)
        weeks_before = {d["week"] for d in past if d["week"] < old_week}
    else:
        past = [d for d in old if d["date"] <= keep_until]
        offset = max((d["week"] for d in past), default=0)
        coming = tweaks(goal, [{**d, "week": d["week"] + offset} for d in plan["days"] if d["date"] > keep_until],
                        extra)
        weeks_before = {d["week"] for d in past}
    merged = past + coming
    # Weeks already finished were planned under their days a week then (fewer now must not fail them); the week in
    # progress and the coming ones are checked against the new count.
    before = max((sum(1 for d in past if d["week"] == w and d["sessions"]) for w in weeks_before), default=0)
    held = dataclasses.replace(p, days_per_week=max(p.days_per_week, before))
    finished = max(weeks_before, default=0)          # weeks wholly past were checked when they were planned
    errors = [e for e in validate_plan(merged, held, t, goal["variant"]) if _week_of_error(e) is None
              or _week_of_error(e) > finished]
    if plan["errors"] or errors:
        return {"problem": "it wouldn't pass the plan's safety checks", "merged": None, "best": best}
    return {"problem": None, "merged": merged, "best": best}


def _week_of_error(error: str) -> int | None:
    """The plan week a validator error is about ("plan week 3: …"), or None."""
    import re
    m = re.match(r"plan week (\d+)\b", error)
    return int(m.group(1)) if m else None


def _long_this_week(old: list[dict], merged: list[dict], day: date, week: int) -> tuple[date | None, date | None]:
    """This week's long run still to come: (its day in the old plan, its day in the new one, or None when it's
    gone). (None, None) when this week had none left."""
    def long_day(days):
        return next((d["date"] for d in days if d["week"] == week and d["date"] >= day for x in d["sessions"]
                     if x["discipline"] == "run" and x["type"] == "long"
                     and x.get("status", "planned") == "planned"), None)
    return long_day(old), long_day(merged)


def _commit(goal: dict, found: dict, day: date, reason: str, dry_run: bool, from_next_week: bool,
            long_moved) -> dict:
    if not dry_run:
        db.update_goal(goal["id"], variant=found["best"]["variant"], preview_json=found["best"]["a"])
        _save(goal, found["merged"])
        db.add_program_adjustments(goal["id"], [{"day": day, "kind": "replanned", "reason": reason}])
    return {"problem": None, "from_next_week": from_next_week, "long_moved": long_moved}


def replan_line(result: dict) -> str:
    """The one line a rebuild adds: where this week's long run went, or that the change starts next week."""
    if result.get("from_next_week"):
        return "This week stays as planned; the change starts from next week."
    moved = result.get("long_moved")
    if moved:
        return f"Your long run this week moves from {moved[0]:%A} to {moved[1]:%A}."
    return ""


def recovery_for(goal: dict, start: date) -> list[float]:
    """Easy recovery weeks after a race they ran lately (their answers recent_race_km and recent_race_date)."""
    a = answers(goal)
    race_day = a.get("recent_race_date")
    return feasibility.recovery(a.get("recent_race_km"), date.fromisoformat(race_day) if race_day else None, start)


def template_of(goal: dict) -> Template:
    """The goal's template: a library one by name, a steady plan's, built again from its answers
    (modules/goals/steady.py), or a race date kept with a gentler build (its weeks stored when it was made)."""
    if goal["template"] == steady.NAME:
        return steady.template(answers(goal))
    if goal["template"] in steady.RACE_OPTIONS:
        return steady.race_template_of(goal["template"], answers(goal)["finish_weeks"])
    return library.load(goal["template"])


def _with_history(goal: dict, t: Template, p) -> Template:
    """A steady plan's weeks start from their recent runs: its template built again with their history."""
    return steady.template(answers(goal), p.history) if goal["template"] == steady.NAME else t


def strength_for(user, goal: dict) -> dict:
    """Lifts a week per phase: a steady plan's own (run + lift, feel stronger), else their confirmed rules."""
    if goal["template"] == steady.NAME:
        return steady.lifts_wanted(answers(goal))
    return direction.strength_by_phase(db.confirmed_direction_rules(user.id))


ROLL_WHEN_DAYS = 21


def roll_forward(user, day: date, now: datetime, use_fixtures: bool) -> bool:
    """A steady plan never ends: when fewer than 3 weeks are left, the next weeks are added from where the plan is
    (its last 3 weeks as history), through every check. True when weeks were added."""
    found = active(user)
    if not found or found[0]["template"] != steady.NAME:
        return False
    goal, _, days = found
    if not days or (days[-1]["date"] - day).days >= ROLL_WHEN_DAYS:
        return False
    a = answers(goal)
    weeks = sorted({d["week"] for d in days})[-3:]
    loads = [sum(x.get("amount") or 0 for d in days if d["week"] == w for x in d["sessions"]
                 if x["discipline"] == "run" and x.get("status", "planned") not in ("removed", "rescheduled"))
             for w in weeks]
    longest = max((x.get("amount") or 0 for d in days[-30:] for x in d["sessions"] if x["discipline"] == "run"),
                  default=0)
    history = {"run": {"weekly": loads, "longest_30d": longest}}
    t = steady.template(a, history)
    start = days[-1]["date"] + timedelta(days=1)
    p, _ = profile_for(user, goal, t, start, now, use_fixtures)
    t = _with_history(goal, t, p)
    p.history = {**p.history, **history}
    plan = generate(t, steady.NAME, p, start, None, 1, 0, steady.lifts_wanted(a))
    offset = max(d["week"] for d in days)
    merged = days + tweaks(goal, [{**d, "week": d["week"] + offset} for d in plan["days"]
                                  if d["date"] > days[-1]["date"]])
    if plan["errors"] or validate_plan(merged, p, t, steady.NAME):
        log.warning("a steady plan couldn't roll forward (%s)", (plan["errors"] or ["checks"])[0][:60])
        return False
    _save(goal, merged)
    db.add_program_adjustments(goal["id"], [{"day": day, "kind": "rolled", "reason": "the next weeks added"}])
    return True


def tweaks(goal: dict, days: list[dict], extra: dict | None = None) -> list[dict]:
    """Their standing changes from a weekly suggestion they said yes to (core/suggestions.py), applied to newly
    built days, so every rebuild keeps them (the caller validates the result):
    - `weekday_moves` [{"type": "run.easy", "from": 1, "to": 2}]: that session lands on the other weekday of its
      plan week when that day holds nothing of its discipline;
    - `shorter` {"strength.lower": 30}: that session at most this long (its measure: minutes or km). Lower load only."""
    import copy
    a = answers(goal)
    moves = (a.get("weekday_moves") or []) + ([extra["move"]] if extra and extra.get("move") else [])
    shorter = {**(a.get("shorter") or {}), **((extra or {}).get("shorter") or {})}
    if not moves and not shorter:
        return days
    days = copy.deepcopy(days)
    by_date = {d["date"]: d for d in days}
    for m in moves:
        discipline, type_ = m["type"].split(".")
        for d in days:
            if d["date"].weekday() != m["from"]:
                continue
            target = by_date.get(d["date"] + timedelta(days=m["to"] - m["from"]))
            if target is None or target["week"] != d["week"] or \
                    any(x["discipline"] == discipline for x in target["sessions"]):
                continue
            found = [x for x in d["sessions"] if x["discipline"] == discipline and x["type"] == type_]
            for x in found:
                d["sessions"].remove(x)
                target["sessions"].append(x)
    for key, cap in shorter.items():
        discipline, type_ = key.split(".")
        for d in days:
            for x in d["sessions"]:
                if x["discipline"] == discipline and x["type"] == type_ and (x.get("amount") or 0) > cap:
                    x.setdefault("capped_from", x["amount"])
                    x["amount"] = float(cap)
                    x.pop("content", None)              # its content is filled again for the new length
    return days


def _save(goal: dict, days: list[dict]) -> None:
    """Every save of a plan's days: each session gets its content first (a run's type, minutes and effort; a lift's
    split and exercises for their equipment), once: content already stored stays (modules/goals/content.py)."""
    from modules.goals import content
    t = template_of(goal)
    their = answers(goal)
    p = profiles.build(t, their, {}, days[0]["date"] if days else date.today(), [])
    db.save_program_days(goal["id"], content.fill(t, days, p, their.get("equipment"), their.get("strength_goal"),
                                                  their.get("run_walk")))


def _start(day: date) -> date:
    return day + timedelta(days=1)      # a plan starts tomorrow


def best_plan(t: Template, p, start: date, event: date | None, strength: dict, max_days: dict,
              recovery: list[float] | tuple = ()) -> dict:
    """The plan for this profile, trying every plan level (variant) before giving up: the one their level picks
    first, then the others. {"variant", "a" (assess), "plan" (generate's result) or None, "first" (the preferred
    variant's assess, for what's missing when none fits)}. Pure (2026-12-03 audit: a date that one level can't
    make may suit another, and a level that can't fit their days falls back to one that can)."""
    preferred = feasibility.choose_variant(t, profiles_facts(t, p))
    first = None                        # the preferred level's outcome: what's missing when no level fits
    for variant in [preferred] + [v for v in t.variants if v != preferred]:
        a = feasibility.assess(t, variant, p.history, start, event, p.anchor_weekday, recovery)
        try:
            plan = None if not a["feasible"] else generate(
                t, variant, p, start, event, a["entry_week"], a["extra_weeks"], strength, max_days=max_days,
                build_up=a.get("build_up") or (), recovery=a.get("recovery") or ())
        except library.NotApproved as e:        # a template built from their answers that breaks a check is no plan
            log.warning("a built template didn't pass the checks (%s)", str(e)[:120])      # (the caller's ladder goes on)
            plan = {"errors": [str(e)]}
        if plan and not plan["errors"]:
            return {"variant": variant, "a": a, "plan": plan, "first": first or a}
        if first is None:
            first = a if plan is None else {**a, "errors": plan["errors"]}
    return {"variant": preferred, "a": first, "plan": None, "first": first}


def proposal(user, goal: dict, day: date, now: datetime, use_fixtures: bool) -> tuple[str, dict]:
    """(text, preview) once every question is answered: the plan they'd get, or why it doesn't fit yet."""
    t = template_of(goal)
    start = _start(day)
    event = date.fromisoformat(goal["event_date"]) if goal["event_date"] else None
    p, sig = profile_for(user, goal, t, start, now, use_fixtures)
    t = _with_history(goal, t, p)
    rules = db.confirmed_direction_rules(user.id)
    best = best_plan(t, p, start, event, strength_for(user, goal), direction.days_by_discipline(rules),
                     recovery_for(goal, start))
    variant, a, plan = best["variant"], best["a"], best["plan"]
    if plan is None and not a["feasible"]:
        db.update_goal(goal["id"], status="not_feasible", variant=variant, preview_json=a, asked_at=now.isoformat())
        return messages.not_feasible(t, a, event), a
    if plan is None:
        db.update_goal(goal["id"], status="not_feasible", variant=variant, preview_json=a)
        return ("I couldn't make a plan that keeps every safety check with these answers: "
                + _plain_error(a["errors"][0]) + " Can you give me a bit more time per session or day?"), a
    finish = None
    if t.event and t.event.measure == "km":
        kinds = sorted({k for d in t.disciplines.values() if d.measure == "km" for k in d.kinds})
        from modules.goals import signals as signals_
        runs = signals_.runs(sig, kinds, start - timedelta(days=PROFILE_DAYS), start - timedelta(days=1))
        runs = runs + told_runs(user, start)
        target = answers(goal).get("target_time")
        finish = feasibility.predict_finish(runs, t.event.amount, target if isinstance(target, (int, float)) else None)
    db.update_goal(goal["id"], status="proposed", variant=variant, preview_json=a, asked_at=now.isoformat())
    note = messages.strength_short(plan["strength_short"], db.confirmed_direction_rules(user.id), p.days_per_week)
    return messages.preview(t, variant, a, event, plan["days"], p, finish, note), a


def finish_for(user, goal: dict, t: Template, day: date, now: datetime, use_fixtures: bool) -> dict | None:
    """The finish-time prediction for a race goal from their recent runs (and their target, if any), or None when
    the goal has no distance to predict."""
    if not (t.event and t.event.measure == "km"):
        return None
    try:
        start = _start(day)
        _, sig = profile_for(user, goal, t, start, now, use_fixtures)
        kinds = sorted({k for d in t.disciplines.values() if d.measure == "km" for k in d.kinds})
        from modules.goals import signals as signals_
        runs = signals_.runs(sig, kinds, start - timedelta(days=PROFILE_DAYS), start - timedelta(days=1))
        runs = runs + told_runs(user, start)
        target = answers(goal).get("target_time")
        return feasibility.predict_finish(runs, t.event.amount, target if isinstance(target, (int, float)) else None)
    except Exception:
        return None


def told_runs(user, day: date) -> list[dict]:
    """A race they told us about (its distance and time, under 12 weeks old) as a run the finish prediction can use
    (onboarding v4, 1.7); [] without one."""
    from core import onboarding_review
    run = onboarding_review.told_race_run(db.profile_answers(user.id).get(onboarding_review.TOLD), day)
    return [run] if run else []


def _plain_error(error: str) -> str:
    """A validator error in plain words for them (the time per session is the one they can change)."""
    if "min they have" in error:
        return error.split(": ", 1)[1].replace("they have", "you have") + "."
    if "fewer than" in error or "no rest day" in error:
        return "it would leave no rest day that week."
    if "the day before the long" in error:
        return "the day before your long session stays a rest day."
    if "the day after the" in error:
        return "the day after your long session stays light."
    if "the template's maximum" in error:
        return "that would be more training days in a week than this plan allows."
    if "hard sessions" in error:
        return "that would be too many hard sessions in one week."
    return "it would grow too fast for the time left."


def profiles_facts(t: Template, p) -> dict:
    from modules.goals.signals import facts
    return facts(t, p.history, p.days_per_week)


def planned_days(user, goal: dict, day: date, now: datetime, use_fixtures: bool):
    """(the days the proposed plan would have, the plan profile, the weeks short of lifts), not saved: what
    onboarding's plan message shows before their yes (activate generates the same plan)."""
    t = template_of(goal)
    start = _start(day)
    event = date.fromisoformat(goal["event_date"]) if goal["event_date"] else None
    p, _ = profile_for(user, goal, t, start, now, use_fixtures)
    t = _with_history(goal, t, p)
    a = goal["preview_json"]
    plan = generate(t, goal["variant"], p, start, event, a["entry_week"], a["extra_weeks"],
                    strength_for(user, goal),
                    max_days=direction.days_by_discipline(db.confirmed_direction_rules(user.id)),
                    build_up=a.get("build_up") or (), recovery=a.get("recovery") or ())
    return plan["days"], p, plan["strength_short"]


def with_minutes(user, goal: dict, day: date, now: datetime, use_fixtures: bool, minutes: int) -> dict:
    """The plan they'd get with `minutes` per session (nothing saved): {"ok": it passes every check, "short": the
    weeks short of lifts}. Onboarding offers the first length that works, never a guess."""
    import dataclasses
    t = template_of(goal)
    start = _start(day)
    event = date.fromisoformat(goal["event_date"]) if goal["event_date"] else None
    p, _ = profile_for(user, goal, t, start, now, use_fixtures)
    t = _with_history(goal, t, p)
    p = dataclasses.replace(p, minutes_per_session=minutes)
    rules = db.confirmed_direction_rules(user.id)
    best = best_plan(t, p, start, event, strength_for(user, goal), direction.days_by_discipline(rules),
                     recovery_for(goal, start))
    return {"ok": best["plan"] is not None, "short": best["plan"]["strength_short"] if best["plan"] else []}


def activate(user, goal: dict, day: date, now: datetime, use_fixtures: bool) -> str:
    """Generate the plan they said yes to and save its days."""
    t = template_of(goal)
    start = _start(day)
    event = date.fromisoformat(goal["event_date"]) if goal["event_date"] else None
    p, _ = profile_for(user, goal, t, start, now, use_fixtures)
    t = _with_history(goal, t, p)
    a = goal["preview_json"]
    plan = generate(t, goal["variant"], p, start, event, a["entry_week"], a["extra_weeks"],
                    strength_for(user, goal),
                    max_days=direction.days_by_discipline(db.confirmed_direction_rules(user.id)),
                    build_up=a.get("build_up") or (), recovery=a.get("recovery") or ())
    if plan["errors"]:
        return "Something changed since I showed you the plan, so nothing was set up. Ask me again to rebuild it."
    _save(goal, plan["days"])
    db.update_goal(goal["id"], status="active", asked_at=None)
    if plan["changes"]:
        db.add_program_adjustments(goal["id"], [{"day": start, "kind": "built", "reason": c} for c in plan["changes"]])
    return messages.set_up(t, plan["days"], event)


def active(user) -> tuple[dict, Template, list[dict]] | None:
    goal = db.current_goal(user.id)
    if not goal or goal["status"] != "active":
        return None
    return goal, template_of(goal), db.program_days(goal["id"])


def paused_ranges(user, day: date) -> list[tuple[date, date, str]]:
    """Dated saved facts that ask to keep it light ("traveling Thu-Sat, keep it light") pause those days."""
    return [(date.fromisoformat(f["start_date"]), date.fromisoformat(f["end_date"]), f["text"])
            for f in memory.current(user, day) if f.get("intensity_cap") and f.get("start_date") and f.get("end_date")]


def apply_limits(user, goal: dict, t: Template, days: list[dict], day: date, now: datetime,
                 use_fixtures: bool) -> list[str]:
    """A limit saved after the plan was made: future days swap or drop what it rules out (the generator's rule),
    and the plan must still pass validate_plan; returns the changes (nothing is saved on an error)."""
    p, _ = profile_for(user, goal, t, days[0]["date"], now, use_fixtures)
    future = copy.deepcopy(days)
    changes = []
    for d in future:
        if d["date"] > day and d["sessions"]:
            week = _OneDay(d)
            changes += apply_limits_to(t, p, week)
            d["sessions"] = week.days[d["date"]]
    errors = validate_plan(future, p, t, goal["variant"])
    if errors:
        return []
    _save(goal, future)
    if changes:
        db.add_program_adjustments(goal["id"], [{"day": day, "kind": "limit", "reason": c} for c in changes])
    return changes


class _OneDay:
    """A day in the shape the generator's limit rule reads."""
    def __init__(self, d: dict):
        self.days = {d["date"]: [x for x in d["sessions"]]}


def adjust_quietly(user, now: datetime, day: date, use_fixtures: bool) -> None:
    """Run the adjustment rules on the active plan (from ingest, like the daily score). Never blocks a message."""
    try:
        found = active(user)
        if not found:
            return
        if roll_forward(user, day, now, use_fixtures):
            found = active(user)
        goal, t, days = found
        if not days:
            return
        start = max(days[0]["date"], day - timedelta(days=ADJUST_DAYS))
        sig = signals_for(user, use_fixtures, start, day, now)
        p, _ = profile_for(user, goal, t, days[0]["date"], now, use_fixtures)
        result = adjusting.adjust(days, sig, day, t, p, goal["variant"], paused=paused_ranges(user, day))
        if result["errors"]:
            if goal.get("options_json") != result["options"]:
                db.update_goal(goal["id"], options_json=result["options"])
            return
        if result["changes"]:
            _save(goal, result["days"])
            db.add_program_adjustments(goal["id"], result["changes"])
        elif result["days"] != days:
            _save(goal, result["days"])
        adapt_range(user, db.get_goal(goal["id"]), day, now, use_fixtures)
    except Exception as e:
        log.warning("goal adjustments skipped (%s)", type(e).__name__)


RANGE_KEYS = {"days_per_week": "training days", "run_days": "run days", "lift_days": "lift days"}


def adapt_range(user, goal: dict, day: date, now: datetime, use_fixtures: bool) -> str | None:
    """Once a week, their days within the range they picked (modules/goals/range_adapt.py): fewer after a short
    week, one back after two steady ones. The coming days are rebuilt and checked (nothing changes when they don't
    pass); never inside a race's last week. Returns the line for their next day plan (also saved for it), or None."""
    from modules.goals import range_adapt
    a = answers(goal)
    key = a.get("range_key")
    if key not in RANGE_KEYS or a.get("range_low") is None or a.get(key) is None:
        return None
    monday = day - timedelta(days=day.weekday())
    if a.get("range_checked") == monday.isoformat():
        return None                                               # already decided this week
    days = db.program_days(goal["id"])
    if goal["event_date"] and date.fromisoformat(goal["event_date"]) - day <= timedelta(days=7):
        return None
    weeks = []
    for back in range(range_adapt.STEADY_WEEKS_UP, 0, -1):
        first, last = range_adapt.week_of(day - timedelta(days=7 * (back - 1)))
        weeks.append(range_adapt.tally(days, first, last))
    current = int(a[key])
    new = range_adapt.decide(current, int(a["range_low"]), int(a["range_high"]), weeks)
    db.set_goal_answer(goal["id"], "range_checked", monday.isoformat(), "code")
    if new == current:
        return None
    db.set_goal_answer(goal["id"], key, new, "code")
    if key != "days_per_week" and goal["template"] == steady.NAME:          # their total days follow
        total = int(a.get("days_per_week") or current) + new - current
        db.set_goal_answer(goal["id"], "days_per_week", max(1, min(6, total)), "code")
    result = replan(user, db.get_goal(goal["id"]), day, now, use_fixtures, f"{key} {current} -> {new}")
    if result["problem"]:                                                    # it didn't pass: their days stay as they were
        db.set_goal_answer(goal["id"], key, current, "code")
        if key != "days_per_week" and goal["template"] == steady.NAME:
            db.set_goal_answer(goal["id"], "days_per_week", a.get("days_per_week"), "code")
        return None
    said = range_adapt.line(current, new, RANGE_KEYS[key], next_week=result["from_next_week"])
    moved = replan_line(result) if result.get("long_moved") else ""
    said = f"{said} {moved}".strip()
    from core import users
    users.update_rules(user, {"range_note": {"text": said, "day": day.isoformat()}})
    return said


def today_of(days: list[dict], day: date) -> dict | None:
    return next((d for d in days if d["date"] == day), None)


def before_week_one(user, day: date) -> bool:
    """A program is set up but its first session is still ahead: today is an easy day (never HIIT), 2026-12-03."""
    found = active(user)
    if not found:
        return False
    first = next((d["date"] for d in found[2] if any(x.get("status", "planned") == "planned" for x in d["sessions"])),
                 None)
    return first is not None and day < first


def today_request(user, day: date) -> list[dict] | None:
    """Today's program sessions as the planner's request blocks ([{workout_type, duration_min}]), or None."""
    found = active(user)
    if not found:
        return None
    goal, t, days = found
    today = today_of(days, day)
    if not today:
        return None
    blocks = []
    for x in today["sessions"]:
        st = t.session_type(x["discipline"], x["type"])
        if x.get("status", "planned") != "planned" or not st.plan_as or x.get("optional"):
            continue
        minutes = x.get("minutes") or (x["amount"] if t.disciplines[x["discipline"]].measure == "min" else None)
        if minutes is None and x.get("amount") and t.disciplines[x["discipline"]].measure == "km":
            pace = answers(goal).get("easy_pace")
            minutes = round(x["amount"] * pace) if pace else None
        blocks.append({"workout_type": st.plan_as, "duration_min": round(minutes) if minutes else None})
    return blocks or None


def optional_today(user, day: date) -> list[dict]:
    """Today's optional sessions (extra conditioning, off their feet): [{"minutes", "label"}]."""
    found = active(user)
    if not found:
        return []
    goal, t, days = found
    today = today_of(days, day)
    return [{"minutes": round(x.get("amount") or 30), "label": t.session_type(x["discipline"], x["type"]).label}
            for x in (today or {}).get("sessions", []) if x.get("optional") and x.get("status", "planned") == "planned"]


def copy_days(days: list[dict]) -> list[dict]:
    return copy.deepcopy(days)


def rebuild(user, goal: dict, option: dict, day: date, now: datetime, use_fixtures: bool) -> str:
    """Their pick after a break: the rest of the plan again from the last week they completed, with a later date
    or without the lighter weeks. Days already past stay as they were. Validated before anything is saved."""
    t = template_of(goal)
    old = db.program_days(goal["id"])
    start = _start(day)
    event = option["event"] if option["kind"] == "later_date" else date.fromisoformat(goal["event_date"])
    if isinstance(event, str):
        event = date.fromisoformat(event)
    p, _ = profile_for(user, goal, t, start, now, use_fixtures)
    t = _with_history(goal, t, p)
    skip = tuple(option.get("skip_weeks") or ())
    kept_weeks = len([n for n in range(option["resume_week"], len(t.variants[goal["variant"]].weeks) + 1)
                      if n not in skip])
    extra = max(0, feasibility.weeks_until(start, event, p.anchor_weekday) - kept_weeks)
    plan = generate(t, goal["variant"], p, start, event, option["resume_week"], extra,
                    strength_for(user, goal), skip,
                    direction.days_by_discipline(db.confirmed_direction_rules(user.id)))
    past = [d for d in old if d["date"] <= day]
    offset = max((d["week"] for d in past), default=0)
    future = [{**d, "week": d["week"] + offset} for d in plan["days"] if d["date"] > day]
    merged = past + future
    if plan["errors"] or validate_plan(merged, p, t, goal["variant"]):
        return "I couldn't fit the rest of the plan safely that way, so nothing changed. Want the other option?"
    _save(goal, merged)
    db.update_goal(goal["id"], event_date=event, options_json=None)
    db.add_program_adjustments(goal["id"], [{"day": day, "kind": option["kind"],
                                             "reason": f"back after a break: from week {option['resume_week']}"}])
    first = next((d for d in future if d["sessions"]), None)
    when = f" Next session: {messages.day_label(first['date'])}, {messages.sessions_line(t, first['sessions'])}." \
        if first else ""
    return (f"Done: the plan picks up from week {option['resume_week']}"
            + (f", with the date moved to {messages.day_label(event)}." if option["kind"] == "later_date"
               else ", skipping the lighter weeks.") + when)


def _only_added(before: list[dict] | None, after: list[dict]) -> bool:
    """Today may gain a session (an extra one they have room for); what was already on it stays as it was."""
    before = before or []
    return after[:len(before)] == before and all(x.get("added") for x in after[len(before):])


def _moved_away(before: list[dict] | None, after: list[dict], new_days: list[dict], day: date) -> bool:
    """Today may also lose a session that moved to a later day (marked moved_from today): it's moved, not missed."""
    before = before or []
    gone = [x for x in before if x not in after]
    later = [x for d in new_days if d["date"] > day for x in d["sessions"] if x.get("moved_from") == day.isoformat()]
    return all(x in before for x in after) and len(gone) == len(later) and bool(gone)


def save_changed_days(user, goal: dict, t: Template, new_days: list[dict], day: date, now: datetime,
                      use_fixtures: bool, kind: str, reason: str) -> str | None:
    """Save days changed by hand (add / edit / remove a session) once they pass validate_plan; else the first check
    they break, in plain words (nothing saved). Days already past can't change."""
    old = {d["date"]: d for d in db.program_days(goal["id"])}
    for d in new_days:
        before = old.get(d["date"], {}).get("sessions")
        if d["date"] <= day and d["sessions"] != before and not (
                d["date"] == day and (_only_added(before, d["sessions"]) or _moved_away(before, d["sessions"],
                                                                                     new_days, day))):
            return "days that have already started can't be changed"
    p, _ = profile_for(user, goal, t, new_days[0]["date"], now, use_fixtures)
    errors = validate_plan(new_days, p, t, goal["variant"])
    if errors:
        return _plain_error(errors[0])
    _save(goal, new_days)
    db.add_program_adjustments(goal["id"], [{"day": day, "kind": kind, "reason": reason}])
    return None


def end_goal(user, goal: dict, now: datetime) -> str:
    db.update_goal(goal["id"], status="ended", options_json=None)
    return f"Done: your “{goal['text']}” plan is ended. Your past sessions stay in your history."
