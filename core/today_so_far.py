"""The "today so far" block (Fix pass 1, Part 3.0): built by code for every agent turn and put in the system
message, so every reply can be about their day: what they logged and when, what's left against their targets,
caffeine so far, today's session (done or not), what else they did, readiness and sleep, their bedtime, recent
workouts and the days this week with no food logged.

Reads the database and the cached wearable data only (a fetch only when nothing is cached), so it adds no wait.
Facts only, in plain words; how to use them lives in prompts/agent.md. A failure leaves the block out.
"""
import logging
from datetime import date, datetime, timedelta

from core import db
from core.day import day_bounds
from core.labels import clock

log = logging.getLogger(__name__)
ENABLED = True             # scripts/run_evals.py --no-today-block turns it off for one run (token comparisons)
FOOD_SHOWN = 10            # the latest entries listed one by one; the totals count every entry
WALK_MIN = 20              # walks under this aren't listed as workouts
NO_FOOD_DAYS = 7           # "days with no food logged" looks back this far (today not counted: it's still going)


def _num(value) -> str:
    return f"{round(value or 0):,}"


def _food_lines(user, day: date, now: datetime, body: dict) -> list[str]:
    from modules.nutrition.targets import daily_targets, nutrition_settings, remaining
    from modules.training.baseline import food_totals
    food = [e for e in db.food_between(user.id, *day_bounds(user, day)) if e["timestamp"] <= now.isoformat()]
    if not food:
        return ["- Food: nothing logged yet today."]
    shown = "; ".join(f"{clock(e['timestamp'][11:16])} {e['raw_text']} (~{_num(e['est_calories'])} kcal, "
                      f"{_num(e['est_protein_g'])} g protein)" for e in food[-FOOD_SHOWN:])
    more = f" (and {len(food) - FOOD_SHOWN} earlier)" if len(food) > FOOD_SHOWN else ""
    t = food_totals(food)
    lines = [f"- Food logged today ({len(food)}){more}: {shown}.",
             f"- So far: ~{_num(t['calories'])} kcal, {_num(t['protein_g'])} g protein, {_num(t['carbs_g'])} g carbs, "
             f"{_num(t['fiber_g'])} g fiber, {_num(t['caffeine_mg'])} mg caffeine"
             + (f", {t['alcohol_drinks']:g} alcoholic drinks" if t["alcohol_drinks"] else "") + "."]
    targets = daily_targets(body, nutrition_settings(user, day))["targets"]
    left = remaining(targets, t)
    if left is not None:
        lines.append(f"- Left today: {left['protein_g']} g protein and {left['calories']:,} kcal (targets "
                     f"{round(targets['protein_g'])} g and {round(targets['calories']):,} kcal).")
    return lines


def _no_food_days(user, day: date) -> str | None:
    days = [day - timedelta(days=n) for n in range(1, NO_FOOD_DAYS + 1)]
    first = db.first_active_day(user.id)          # days before they started using the coach don't count
    empty = [d for d in days if first is not None and d >= first
             and not db.food_between(user.id, *day_bounds(user, d))]
    if not empty:
        return None
    return "- Days in the last 7 with no food logged: " + ", ".join(f"{d:%a %b} {d.day}" for d in reversed(empty)) + "."


def _plan_lines(user, day: date) -> list[str]:
    from core.labels import workout_phrase
    lines = []
    for p in db.plans_between(user.id, day, day):
        plan = p["plan_json"] or {}
        if plan.get("workout_type") in (None, "rest"):
            lines.append("- Today's plan: rest.")
            continue
        slot = plan.get("time_slot") or ""
        when = f" at {clock(slot.split('-')[0])}" if "-" in slot else ""
        state = ("done" + (f" {clock(p['actual_start'][11:16])}–{clock(p['actual_end'][11:16])}"
                           if p.get("actual_start") and p.get("actual_end") else "")
                 if p["completed"] == 1 else "not done yet")
        lines.append(f"- Today's plan: {workout_phrase(plan['workout_type'], plan.get('duration_min'))}{when}, {state}.")
    return lines


def _program_line(user, day: date) -> str | None:
    if "goals" not in user.enabled_modules:
        return None
    from modules.goals import messages, service
    found = service.active(user)
    if not found:
        return None
    goal, template, days = found
    today = service.today_of(days, day)
    if not today:
        return None
    sessions = [x for x in today["sessions"] if x.get("status", "planned") not in ("removed",)]
    if not sessions:
        return f"- Goal program ({goal['text']}): rest day today."
    parts = [f"{messages.sessions_line(template, [x])} ({x.get('status', 'planned')})" for x in sessions]
    return f"- Goal program ({goal['text']}) today: " + "; ".join(parts) + "."


def _activity_lines(user, day: date, oura: dict) -> list[str]:
    import today as today_
    from modules.training.activity import describe
    items = today_.day_activity(user, day, oura, user.goals()["activity"])
    lines = []
    done_today = [describe(i) for i in items[day.isoformat()] if i["source"] not in ("plan", "both")]
    if done_today:
        lines.append("- Also done today: " + "; ".join(done_today) + ".")
    recent = []
    for n in range(1, 7):
        d = day - timedelta(days=n)
        for i in items[d.isoformat()]:
            if i["is_walk"] and (i["minutes"] or 0) < WALK_MIN:
                continue                       # short walks aren't workouts (the walk rule)
            ran = "run" in i["label"].lower() or i["is_walk"]
            from core import units
            km = f", {units.distance(i['km'])}" if ran and (i.get("km") or 0) >= 1 else ""
            recent.append(f"{d:%a} {describe(i)}{km}")
    lines.append("- Workouts in the 6 days before: " + ("; ".join(recent) if recent else "none recorded") + ".")
    return lines


def _health_line(oura: dict, floor: int, source: str) -> str | None:
    from modules.training.baseline import compute_baseline
    if not oura.get("today"):
        return None
    c = compute_baseline(oura["today"], oura["history"], floor)["comparison"]
    parts = []
    for key, name, unit in (("readiness_score", "readiness", ""), ("sleep_score", "sleep score", ""),
                            ("hrv_ms", "HRV", " ms"), ("resting_hr", "resting HR", " bpm")):
        m = c.get(key) or {}
        if m.get("today") is None:
            continue
        avg = f" (7-day avg {m['avg_7d']:g}{unit})" if m.get("avg_7d") is not None else ""
        parts.append(f"{name} {m['today']:g}{unit}{avg}")
    hours = oura["today"].get("sleep_hours")
    if hours:
        parts.append(f"slept {hours:.1f} h")
    return (f"- {source} today: " + ", ".join(parts) + ".") if parts else f"- {source} today: nothing for today yet."


def _day_lines(user, day: date, now: datetime) -> list[str]:
    """Their answer to today's question, the day plan sent, work today, and the weather now and at the session."""
    from core import weather, workdays
    out = []
    row = db.daily_checkin(user.id, day) or {}
    if row.get("score") is not None:
        out.append(f"- They said today's recovery is {row['score']:g}%.")
    elif row.get("energy") is not None:
        sleep = f", slept {row['sleep_hours']:g} h" if row.get("sleep_hours") is not None else ""
        out.append(f"- They said today: energy {row['energy']} of 5, soreness {row['soreness']} of 5{sleep}.")
    plan = row.get("plan_json")
    if plan:
        status = {"done": ", done", "skipped": ", skipped"}.get(plan.get("status"), "")
        out.append(f"- The day plan you sent: {plan['session']} at {clock(datetime.fromisoformat(plan['start']))}"
                   f"{status}.")
    work = workdays.today(user.goals(), day)
    if work["working"] is True:
        hours = work["hours"]
        when = "hours vary" if hours == "varies" else "–".join(clock(x) for x in hours.split("-")) if hours else ""
        out.append(f"- Work today: yes{', ' + when if when else ''}.")
    elif work["working"] is False:
        out.append(f"- Work today: no ({work['why']}).")
    zip_code = db.profile_answers(user.id).get("zip")
    now_line = weather.line(weather.at(zip_code, now, now)) if zip_code else None
    if now_line:
        out.append(f"- Weather now: {now_line}.")
        if plan:
            start = datetime.fromisoformat(plan["start"])
            then = weather.at(zip_code, start, now)
            meant = weather.meaning(then)
            if then and start > now:
                out.append(f"- Weather at {clock(start)}: {weather.line(then)}"
                           + (f" ({'; '.join(m['fact'] for m in meant)})" if meant else "") + ".")
    return out


def block(user, day: date, now: datetime, use_fixtures: bool) -> str | None:
    """The block, or None when it can't be built (never blocks a reply)."""
    if not ENABLED:
        return None
    try:
        import today as today_
        from core import bedtime
        goals = user.goals()
        from core import sources
        lines = [f"Today so far ({now:%a %b} {now.day}, {clock(now)}; facts from code):",
                 f"- Where their data comes from: {sources.summary(user, use_fixtures)}. Name only these sources."]
        oura = None
        try:
            oura = today_.fetch_oura(user, day, use_fixtures, now, allow_stale=True)
        except Exception as e:        # no wearable or a failed fetch: the rest of the block still helps
            log.info("today-so-far: no wearable data (%s)", type(e).__name__)
        if "nutrition" in user.enabled_modules:
            lines += _food_lines(user, day, now, (oura or {}).get("body") or {})
            empty = _no_food_days(user, day)
            if empty:
                lines.append(empty)
        if "training" in user.enabled_modules:
            lines += _plan_lines(user, day) or ["- Today's plan: none saved."]
            program = _program_line(user, day)
            if program:
                lines.append(program)
            if oura is not None:
                lines += _activity_lines(user, day, oura)
            known = bedtime.of(user)
            lines.append(f"- Bedtime: {clock(known)} (they told us)." if known else "- Bedtime: not told yet.")
            lines += _day_lines(user, day, now)
        source = sources.name(user, "readiness", use_fixtures) or sources.name(user, "sleep", use_fixtures)
        if oura is not None and source:
            health = _health_line(oura, goals["schedule"]["readiness_floor"], source)
            if health:
                lines.append(health)
        return "\n".join(lines)
    except Exception as e:
        log.warning("today-so-far block failed: %s", type(e).__name__)
        return None
