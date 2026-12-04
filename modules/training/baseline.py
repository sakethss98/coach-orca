"""Deterministic comparisons: today vs the 7-day baseline, readiness band, food sums.

Pure functions only (no I/O), so they are easy to unit test.
"""
from datetime import date, timedelta

from core.labels import PLAIN_METRIC, clock, workout_phrase

# How far from the 7-day average counts as "above"/"below".
# ("points", n) = absolute difference, ("percent", n) = relative difference.
THRESHOLDS = {
    "readiness_score": ("points", 5),
    "sleep_score": ("points", 5),
    "hrv_ms": ("percent", 10),
    "resting_hr": ("points", 3),
}

# The status that means "worse than usual" for each metric. Lower resting HR is better.
WORSE_STATUS = {"readiness_score": "below", "sleep_score": "below", "hrv_ms": "below", "resting_hr": "above"}

FOOD_SUM_FIELDS = {
    "protein_g": "est_protein_g",
    "fiber_g": "est_fiber_g",
    "carbs_g": "est_carbs_g",
    "calories": "est_calories",
    "caffeine_mg": "est_caffeine_mg",
    "alcohol_drinks": "alcohol_drinks",
}


def metric_status(value, avg, kind: str, amount: float) -> str:
    if value is None or avg is None:
        return "missing"
    margin = amount if kind == "points" else avg * amount / 100
    if value > avg + margin:
        return "above"
    if value < avg - margin:
        return "below"
    return "normal"


def compare(today: dict, history: list[dict]) -> dict:
    """For each tracked metric: today's value, 7-day average (None values skipped), delta, status."""
    result = {}
    for metric, (kind, amount) in THRESHOLDS.items():
        values = [d[metric] for d in history if d.get(metric) is not None]
        avg = round(sum(values) / len(values), 1) if values else None
        value = today.get(metric)
        result[metric] = {
            "today": value,
            "avg_7d": avg,
            "delta": round(value - avg, 1) if value is not None and avg is not None else None,
            "days_in_avg": len(values),
            "status": metric_status(value, avg, kind, amount),
        }
    return result


def _plain_list(metrics: list[str]) -> str:
    names = [PLAIN_METRIC[m] for m in metrics]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def readiness_band(comparison: dict, readiness_floor: int) -> dict:
    """Deterministic training band from the baseline comparison.

    recover:  readiness below the floor, or 2+ metrics worse than their 7-day average
    push:     readiness and HRV normal or above, and no metric worse than average
    maintain: everything in between (including missing readiness or HRV)
    `reason` is technical (logs, run.py); `plain` is for chat.
    """
    readiness = comparison["readiness_score"]["today"]
    worse = [m for m, status in WORSE_STATUS.items() if comparison[m]["status"] == status]

    if readiness is not None and readiness < readiness_floor:
        return {"band": "recover", "reason": f"readiness {readiness} is below the floor of {readiness_floor}",
                "plain": f"Readiness is {readiness} today, too low for a hard day."}
    if len(worse) >= 2:
        return {"band": "recover", "reason": f"{len(worse)} metrics worse than baseline: {', '.join(worse)}",
                "plain": f"Your {_plain_list(worse)} are worse than usual."}
    if not worse and all(comparison[m]["status"] in {"normal", "above"} for m in ("readiness_score", "hrv_ms")):
        return {"band": "push", "reason": "readiness and HRV normal or above, nothing worse than baseline",
                "plain": "Your readiness and HRV look good."}
    if worse:
        return {"band": "maintain", "reason": f"mixed: {worse[0]} worse than baseline",
                "plain": f"Your {_plain_list(worse[:1])} is worse than usual."}
    return {"band": "maintain", "reason": "mixed: readiness or HRV missing",
            "plain": "Some of your recovery data is missing."}


BAND_ORDER = ["recover", "maintain", "push"]   # lowest to highest

# "How hard can I go today?": one recommendation, decided in code from the effective band (the same steer as the plan
# prompt: HIIT on weekdays, a long run on weekends on a push day). An alternative is worth offering only on a borderline
# day: readiness less than the readiness status threshold (5 points) from their floor.
BAND_EFFORT = {"push": "hard", "maintain": "moderate", "recover": "easy"}
EASY_TYPES = {"walk", "mobility", "rest"}


def today_call(band: str, readiness: int | None, floor: int, weekday: int, window: list[str] | None,
               program: list[dict] | None, minutes: dict, evening: dict | None = None,
               day: date | None = None, easy_only: bool = False) -> dict:
    """{"effort", "workout" (plain words), "when", "borderline", "from_program"}, and in the evening "finish_by",
    or "too_late_for" + "tomorrow" when the session doesn't fit before bed (modules/training/window.py, BUG-10).
    program: today's goal-program sessions ([{workout_type, duration_min}]) — they are the recommendation; the
    band's steer is only the fallback. On a recovery day a hard program session gives way to a walk (the program
    moves it). minutes: default lengths."""
    def phrase(workout_type, mins=None):
        return workout_phrase(workout_type, mins or minutes.get(workout_type, 30))

    if program and not (band == "recover" and any(b["workout_type"] not in EASY_TYPES for b in program)):
        blocks = [{"workout_type": b["workout_type"], "duration_min": b.get("duration_min") or
                   minutes.get(b["workout_type"], 30)} for b in program]
        from_program = True
    else:
        steer = {"push": "long_run" if weekday >= 5 else "HIIT", "maintain": "easy_run", "recover": "walk"}[band]
        if easy_only:                            # before their program's week 1: an easy day, never HIIT
            steer = "walk" if band == "recover" else "easy_run"
        blocks, from_program = [{"workout_type": steer, "duration_min": minutes.get(steer, 30)}], False
    workout = " then ".join(phrase(b["workout_type"], b["duration_min"]) for b in blocks)
    points = THRESHOLDS["readiness_score"][1]
    call = {"effort": BAND_EFFORT[band], "workout": workout, "from_program": from_program,
            "when": f"now until {clock(window[1])}" if window else "no free time left today",
            "borderline": readiness is not None and abs(readiness - floor) < points}
    if evening is not None and not evening.get("limits"):
        call.update(bedtime_unknown=True, when="now (their bedtime isn't known yet)")
    elif window and evening and day:
        call.update(evening_check(blocks, window, evening, day, workout))
    return call


def evening_check(blocks: list[dict], window: list[str], evening: dict, day: date, workout: str,
                  cls: str | None = None) -> dict:
    """The bedtime check for a session offered now (modules/training/window.py): {"bedtime_unknown": True} (no
    bedtime yet: ask for it before naming a time), {} (fits; "when" already says the window's end), {"finish_by"}
    (fits, but must end before the window's end), or {"too_late_for", "why", "workout" (a lighter option now, or
    "rest"), "when", "tomorrow"}. `cls`: the session's class given by the caller (a program session), else from the
    blocks."""
    from datetime import datetime, time
    from modules.training import window as w
    if not evening.get("limits"):
        return {"bedtime_unknown": True}
    cutoffs = w.cutoffs_of(evening)
    if cls is not None:
        cutoffs = {c: cutoffs[cls] for c in cutoffs}       # every block held to the caller's class
    start, end = w.to_min(window[0]), w.to_min(window[1])
    first = w.blocked(blocks, start, cutoffs)
    if first is None:
        classes = [cls or w.intensity_class(b["workout_type"], b.get("intensity")) for b in blocks]
        finish = min(cutoffs[c] for c in classes)
        return {"finish_by": clock(f"{finish // 60:02d}:{finish % 60:02d}")} if finish < end else {}
    block = blocks[first]
    block_cls = cls or w.intensity_class(block["workout_type"], block.get("intensity"))
    total = sum(b["duration_min"] for b in blocks)
    busy = [(datetime.combine(day + timedelta(days=1), time.fromisoformat(s)),
             datetime.combine(day + timedelta(days=1), time.fromisoformat(e))) for s, e in evening["busy_tomorrow"]]
    tomorrow = w.tomorrow_best(day, busy, total, None)
    option = w.lighter({**block, "intensity": 4 if block_cls == "hard" else block.get("intensity")}, start, end,
                       w.cutoffs_of(evening))
    return {"too_late_for": workout, "why": w.why(block_cls),
            "workout": workout_phrase(option["workout_type"], option["duration_min"]) if option else "rest",
            "when": "now" if option else "tonight",
            "tomorrow": f"{clock(tomorrow)} for {workout}" if tomorrow else None}


def effective_band(oura_band: dict, checkin: dict | None, rules: dict) -> dict:
    """The Oura band, lowered (never raised) by the check-in.

    rules = goals.yaml `checkin`: recover_if / down_one_if, each {energy_at_most, soreness_at_least}.
    Either value meeting recover_if -> recover; else either meeting down_one_if -> one level down.
    Values that were not given are ignored.
    """
    checkin = checkin or {}
    energy, soreness = checkin.get("energy"), checkin.get("soreness")

    def hits(rule: dict) -> list[str]:
        found = []
        if energy is not None and energy <= rule["energy_at_most"]:
            found.append(f"energy {energy}")
        if soreness is not None and soreness >= rule["soreness_at_least"]:
            found.append(f"soreness {soreness}")
        return found

    oura = oura_band["band"]
    level = BAND_ORDER.index(oura)
    reasons = hits(rules["recover_if"])
    if reasons:
        level = 0
    else:
        reasons = hits(rules["down_one_if"])
        if reasons:
            level = max(level - 1, 0)
    band = BAND_ORDER[level]
    changed = band != oura
    said = " and ".join(reasons)
    return {
        "band": band,
        "oura_band": oura,
        "changed_by_checkin": changed,
        "reason": f"check-in ({said}) lowers {oura} to {band}" if changed else oura_band["reason"],
        "plain": (f"You said {said}, so " + ("today is a recovery day." if band == "recover"
                                               else "no hard session today.")) if changed else oura_band["plain"],
    }


def food_totals(entries: list[dict]) -> dict:
    """Sum the estimated nutrition of a list of food_log rows."""
    totals = {"entries": len(entries)}
    for key, column in FOOD_SUM_FIELDS.items():
        totals[key] = round(sum(e.get(column) or 0 for e in entries), 1)
    return totals


def compute_baseline(today: dict, history: list[dict], readiness_floor: int) -> dict:
    comparison = compare(today, history)
    return {"comparison": comparison, "band": readiness_band(comparison, readiness_floor)}
