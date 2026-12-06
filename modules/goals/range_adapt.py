"""Days a week as a range (onboarding v3, 2026-12-05): they pick "3–4 days", the plan uses the top, and the coach
moves toward the bottom when weeks go short and back up when they're steady, one day a week at most. Pure.

Last full week (Monday to Sunday before this one), its planned sessions (removed, moved or paused ones aside):
- under 70% done, or 2+ missed: one day less, down to the bottom of their range;
- every one done, two weeks in a row: one day back up, to the top.
The line they see says what changed and why in neutral words (the no-guilt rule: never "you missed").
"""
from datetime import date, timedelta

DONE_SHARE = 0.7               # ours: the same 70% as a session counted done (modules/goals/adjust.py)
MISSES_DOWN = 2                # ours: two missed sessions in a week also mean one day less
STEADY_WEEKS_UP = 2            # ours: two full weeks in a row bring a day back
COUNTED = ("done", "missed")   # a session that was planned and its day has passed


def week_of(day: date) -> tuple[date, date]:
    """Monday..Sunday of the week before `day`'s week."""
    monday = day - timedelta(days=day.weekday())
    return monday - timedelta(days=7), monday - timedelta(days=1)


def tally(days: list[dict], first: date, last: date) -> dict:
    """{"planned", "done", "missed"} for one week of program days."""
    xs = [x for d in days if first <= d["date"] <= last for x in d["sessions"]
          if x.get("status", "planned") in COUNTED]
    done = sum(1 for x in xs if x["status"] == "done")
    return {"planned": len(xs), "done": done, "missed": len(xs) - done}


def decide(current: int, low: int, high: int, weeks: list[dict]) -> int:
    """The days a week for the coming week, from the last weeks' tallies (oldest first; the last = last week)."""
    if low >= high or not weeks or not weeks[-1]["planned"]:
        return current
    last = weeks[-1]
    if (last["done"] < DONE_SHARE * last["planned"] or last["missed"] >= MISSES_DOWN) and current > low:
        return current - 1
    steady = weeks[-STEADY_WEEKS_UP:]
    if len(steady) == STEADY_WEEKS_UP and all(w["planned"] and w["done"] == w["planned"] for w in steady) \
            and current < high:
        return current + 1
    return current


def line(before: int, after: int, what: str = "training days", next_week: bool = False) -> str | None:
    """The one line under the next day plan, or None when nothing changed. Neutral words only. `next_week`: this week
    couldn't change safely, so the change starts next week."""
    when = "Next week" if next_week else "This week"
    if after < before:
        return (f"{when} has {after} {what} instead of {before}, to fit how last week went. We'll add one back "
                f"once the weeks feel steady.")
    if after > before:
        return f"Two steady weeks in a row, so {when.lower()} goes up to {after} {what}."
    return None
