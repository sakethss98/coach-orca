"""Everything known about one user's day, at a given moment: Oura, calendar, food, activity, targets.

Shared by the planner graph and chat, so they all see the same numbers. Device data comes from
the connector layer (connectors.health, cached 10 min); the database is read fresh.
"Today" is core.day.day_of(user, now): Oura's main sleep decides where a day starts.

Reading never writes (M5 tool rules). `sync_oura_completions` marks a plan done when Oura recorded it
(idempotent); it runs in the write paths only: each message's ingest (`sync_quietly`), the planner, mark_done
and the final daily scores.
"""
import logging
from datetime import date, datetime, time, timedelta

from connectors.calendar_feed import calendar_for, fixture_calendar, plan_window, schedule_for
from connectors.health import Health
from connectors.oura import latest_day, load_fixtures
from core import db, memory
from core.config import DAY_START_HOUR, TZ
from core.day import day_bounds, day_of
from modules.nutrition.targets import daily_targets, nutrition_settings, recent_food, remaining
from modules.training import activity
from modules.training import window as window_mod
from modules.training.baseline import compute_baseline, effective_band, food_totals

DAILY_ACTIVITY_KEYS = ["activity_score", "steps", "active_calories", "high_activity_min", "medium_activity_min"]


def fixtures_now(at: time | None = None, tz=TZ) -> datetime:
    """Fixtures mode: "today" is the newest fixture day; the clock time is now (or `at`)."""
    clock = at or datetime.now(tz).time().replace(second=0, microsecond=0)
    return datetime.combine(latest_day(load_fixtures()), clock, tz)


def _hm(dt: datetime) -> str:
    return dt.strftime("%H:%M")


# --- remote data (connectors) -----------------------------------------------

def fetch_oura(user, day: date, use_fixtures: bool, now: datetime | None = None, allow_stale: bool = False) -> dict:
    """Oura metrics for today + the 7 days before, body data, Oura and manual workouts by day."""
    return Health(use_fixtures).bundle(user, day, now=now, allow_stale=allow_stale)


def fetch_schedule(user, day: date, use_fixtures: bool) -> dict:
    calendar, source = fixture_calendar() if use_fixtures else calendar_for(user)
    sched = schedule_for(calendar, day, user.tz)
    tomorrow = schedule_for(calendar, day + timedelta(days=1), user.tz)      # the same feed: no second fetch
    return {
        "busy": [[_hm(s), _hm(e), title] for s, e, title in sched["busy"]],
        "all_day": sched["all_day"],
        "free": [[_hm(s), _hm(e)] for s, e in sched["free"]],
        "busy_tomorrow": [[_hm(s), _hm(e)] for s, e, _ in tomorrow["busy"]],
        "source": source,
    }


# --- local data (database) + deterministic math ------------------------------

def _at(day: date, hhmm: str, tz) -> datetime:
    return datetime.combine(day, time.fromisoformat(hhmm), tz)


def bedtime_of(goals: dict) -> time | None:
    """The bedtime they told us (their rules' schedule.bedtime, "HH:MM"), else None: never a default or a guess."""
    stated = (goals.get("schedule") or {}).get("bedtime")
    return time.fromisoformat(stated) if stated else None


def window_now(schedule: dict, day: date, now: datetime, bedtime: time | None = None) -> list[str] | None:
    """From now (or the current event's end) to the next event, or to the light cutoff before their bedtime
    (23:59 without one)."""
    tz = now.tzinfo
    busy = [(_at(day, s, tz), _at(day, e, tz)) for s, e, _ in schedule["busy"]]
    window = plan_window(busy, now, _at(day, f"{DAY_START_HOUR:02d}:00", tz), window_mod.day_end(day, bedtime, tz))
    return [_hm(window[0]), _hm(window[1])] if window else None


def evening_now(schedule: dict, day: date, now: datetime, goals: dict) -> tuple[list[str] | None, dict]:
    """(the plan window, the bedtime facts the policy and today_call use: {"bedtime" "HH:MM" or None, "limits"
    {class: "HH:MM"}, "busy_tomorrow"}). Without a bedtime there are no limits: the tools ask for it first."""
    bedtime = bedtime_of(goals)
    facts = {"bedtime": bedtime.strftime("%H:%M") if bedtime else None, "limits": None,
             "busy_tomorrow": schedule.get("busy_tomorrow", [])}
    if bedtime is not None:
        facts["limits"] = {c: _hm(t) for c, t in window_mod.limits(day, bedtime, now.tzinfo).items()}
    return window_now(schedule, day, now, bedtime), facts


def _public(item: dict) -> dict:
    """An activity item with times as HH:MM strings (for state, prompts and replies)."""
    return {
        "source": item["source"], "activity": item["activity"], "label": item["label"], "minutes": item["minutes"],
        "start": _hm(item["start"]) if item["start"] else None,
        "end": _hm(item["end"]) if item["end"] else None,
        "hard": item["hard"], "feeling": item["feeling"],
    }


def day_activity(user, day: date, oura: dict, rules: dict) -> dict[str, list[dict]]:
    """Merged activity items (Oura + done plans + manual workouts) for today and the 6 days before."""
    plans = db.plans_between(user.id, day - timedelta(days=6), day)
    result = {}
    for i in range(7):
        key = (day - timedelta(days=i)).isoformat()
        bounds = day_bounds(user, day - timedelta(days=i))
        from_oura = activity.merge_devices(
            activity.oura_items(oura["workouts_by_day"].get(key, []), rules)
            + activity.device_items(db.device_workouts_between(user.id, *bounds), rules))
        mine = (activity.session_items([p for p in plans if p["date"] == key], rules)
                + activity.manual_items(oura.get("manual_by_day", {}).get(key, []), rules))
        result[key] = activity.merge_activity(from_oura, mine)
    return result


def sync_oura_completions(user, day: date, oura_workouts_by_day: dict, rules: dict) -> list[tuple[int, int]]:
    """Mark blocks of today's open plans done when Oura recorded a matching workout around the
    block's planned time, with Oura's times. Returns the (plan id, block index) pairs it marked."""
    from_oura = activity.oura_items(oura_workouts_by_day.get(day.isoformat(), []), rules)
    done = []
    for plan, index, workout in activity.match_open_plans(db.open_plans(user.id, day), from_oura, user.tz):
        db.mark_block_done(plan["id"], index, workout["start"], workout["end"], workout["minutes"], "oura",
                           workout["end"])
        done.append((plan["id"], index))
    return done


MEAL_IDEA_DAYS = 5     # a dish suggested in the last 5 days (today included) is not suggested again


def recent_meal_ideas(user, day: date) -> list[str]:
    return [s["dish"] for s in db.meal_suggestions_since(user.id, day - timedelta(days=MEAL_IDEA_DAYS - 1))]


def food_on(user, day: date) -> list[dict]:
    """Food eaten on `day` (Oura-defined day bounds)."""
    return db.food_between(user.id, *day_bounds(user, day))


def sync_quietly(user, now: datetime, use_fixtures: bool) -> None:
    """At each message (before any tool reads): mark plan blocks the device already recorded, from cached device
    data (a fetch only when nothing is cached). A failure never blocks the message."""
    try:
        day = day_of(user, now)
        oura = fetch_oura(user, day, use_fixtures, now, allow_stale=True)
        sync_oura_completions(user, day, oura["workouts_by_day"], user.goals()["activity"])
    except Exception as e:
        logging.getLogger(__name__).warning("Syncing device completions failed: %s", type(e).__name__)


def day_context(user, day: date, now: datetime, oura: dict, schedule: dict, band: str, goals: dict) -> dict:
    """`band` is today's effective band (after the check-in); the walk rule uses it. Reads only."""
    rules = goals["activity"]
    items = day_activity(user, day, oura, rules)
    today_items = items[day.isoformat()]
    yesterday_items = items[(day - timedelta(days=1)).isoformat()]
    previous_days = [items[(day - timedelta(days=i)).isoformat()] for i in range(1, 7)]

    food_today = food_on(user, day)
    totals = {"yesterday": food_totals(food_on(user, day - timedelta(days=1))), "today": food_totals(food_today)}
    window, evening = evening_now(schedule, day, now, goals)
    targets = daily_targets(oura["body"], nutrition_settings(user, day))

    return {
        "now": _hm(now),
        "window": window,
        "evening": evening,
        "activity_today": [_public(i) for i in today_items],
        "activity_yesterday": [_public(i) for i in yesterday_items],
        "worked_out_today": activity.worked_out(today_items, band, rules),
        "yesterday_hard": activity.hard_reason(yesterday_items),
        "hard_days_prev6": sum(1 for d in previous_days if activity.hard_reason(d)),
        "oura_activity_today": {k: oura["today"].get(k) for k in DAILY_ACTIVITY_KEYS},
        "workout_records_fetched": oura["workout_records_fetched"],
        "food_today": [
            {"id": e["id"], "time": e["timestamp"][11:16], "text": e["raw_text"], "calories": e["est_calories"],
             "protein_g": e["est_protein_g"]}
            for e in food_today
        ],
        "food_totals": totals,
        "targets": targets,
        "remaining": remaining(targets["targets"], totals["today"]),
        "recent_food": recent_food(food_today, now),
        "saved_memory": memory.for_prompt(user, day),
        "context_caps": memory.intensity_caps(user, day),
        "limits": [{"body_area": x["body_area"], "avoid": x["avoid"], "cap": x["intensity_cap"]}
                   for x in db.active_limits(user.id, day)],
        "recent_meal_ideas": recent_meal_ideas(user, day),
        "first_plan_today": db.count_planned(user.id, day) == 0,
        "next_split_day": activity.next_split_day(db.done_strength_plans(user.id), goals["strength"]["split"]),
        "plans_today": db.plans_between(user.id, day, day),
        "manual_today": oura.get("manual_by_day", {}).get(day.isoformat(), []),
    }


def _daily_band(user, day: date, band: dict, use_fixtures: bool) -> dict:
    """Without a synced device score, today's answer to the daily question sets the band (core/daily.py)."""
    from core import daily, sources
    src = sources.for_metric(user, "readiness", use_fixtures)
    if src and src.get("connection") == "api":
        return band
    found = daily.band_from(db.daily_checkin(user.id, day))
    if found is None:
        return band
    plain = {"push": "You feel good today.", "maintain": "A steady day today.",
             "recover": "You said you're not at your best today, so keep it easy."}[found]
    return {**band, "band": found, "reason": f"their answer today ({found})", "plain": plain}


def snapshot(user, now: datetime, use_fixtures: bool, allow_stale: bool = False) -> dict:
    """View of the user's day at `now` (for questions). `allow_stale` reuses any cached Oura data
    instead of fetching (for food questions, which only need body data for the targets)."""
    goals = user.goals()
    # Fetch first: the fetch fills the Oura cache that day_of reads to find where the day starts.
    oura = fetch_oura(user, now.date(), use_fixtures, now, allow_stale)
    day = day_of(user, now)
    if day != now.date():
        oura = fetch_oura(user, day, use_fixtures, now, allow_stale)
    schedule = fetch_schedule(user, day, use_fixtures)
    baseline = compute_baseline(oura["today"], oura["history"], goals["schedule"]["readiness_floor"])
    latest = db.latest_checkin(user.id, day)
    band = effective_band(baseline["band"], latest, goals["checkin"])
    band = _daily_band(user, day, band, use_fixtures)
    return {
        "day": day.isoformat(),
        "oura": oura,
        "schedule": schedule,
        "baseline": baseline,
        "band": band,
        "goals": goals,
        **day_context(user, day, now, oura, schedule, band["band"], goals),
    }


def band_now(user, now: datetime, use_fixtures: bool) -> dict:
    """Today's effective band (after the check-in) and readiness, for a write that sizes a session today."""
    snap = snapshot(user, now, use_fixtures)
    return {"band": snap["band"]["band"], "readiness": snap["baseline"]["comparison"]["readiness_score"]["today"],
            "floor": snap["goals"]["schedule"]["readiness_floor"]}
