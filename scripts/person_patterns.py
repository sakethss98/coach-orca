"""The seven questions about how one person lives with the plan (core/patterns.py), printed. Read-only: nothing is
written or logged, no device is fetched (protein targets use the device data already cached). Counts and their own
words only. Run locally.

    python scripts/person_patterns.py --user 1 [--weeks 4]
"""
import argparse
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import db, patterns, users  # noqa: E402


def _protein_target(user):
    """Their protein target for a day from cached device data and their rules (no fetch), or None."""
    from connectors.oura import body_metrics
    from modules.nutrition.targets import daily_targets, nutrition_settings
    cache = db.get_oura_cache(user.id)
    body = body_metrics(cache["raw"]) if cache else {}

    def target(day: date):
        found = daily_targets(body, nutrition_settings(user, day))["targets"]
        return found["protein_g"] if found else None
    return target


def report(user_id: int, weeks: int, today: date | None = None) -> str:
    user = users.get(user_id)
    today = today or datetime.now(user.tz).date()
    lines = [f"User {user_id}, the {weeks} weeks to {today:%a %b} {today.day} (counts and their words only)", ""]

    lines.append("1. Planned sessions, per week (done / skipped / done differently / moved, of planned):")
    for w in patterns.follow_through(user_id, today, weeks):
        lines.append(f"   {w['from']:%b %d}-{w['to']:%b %d}: {w['done']} / {w['skipped']} / {w['done_differently']} / "
                     f"{w['moved']} of {w['planned']}")
    s = patterns.slips(user_id, today, weeks)
    lines.append("2. What slips (skipped or missed, of planned):")
    lines.append("   by type: " + (", ".join(f"{k} {a}/{b}" for k, (a, b) in sorted(s["by_type"].items())) or "none"))
    lines.append("   by weekday: " + (", ".join(f"{k} {a}/{b}" for k, (a, b) in s["by_weekday"].items()) or "none"))
    t = patterns.timing(user_id, today, weeks)
    lines.append(f"3. Planned vs actual start: {t['compared']} days compared" +
                 (f", typically {t['median_off_min']} min apart, {t['off_2h']} of them 2 h or more" if t["compared"]
                  else "") + ".")
    if t["compared"]:
        lines.append("   planned hours: " + ", ".join(f"{h}:00 ×{n}" for h, n in sorted(t["planned_hours"].items())))
        lines.append("   actual hours:  " + ", ".join(f"{h}:00 ×{n}" for h, n in sorted(t["actual_hours"].items())))
    f = patterns.food_logging(user_id, today, weeks)
    lines.append("4. Food log days, per week: " + ", ".join(f"{w['days_logged']}/7" for w in f["weeks"]) +
                 f"; on the {f['days_logged']} logged days, missing: " +
                 ", ".join(f"{m} {n}" for m, n in f["meal_missing"].items()))
    m = patterns.food_most(user_id, today, weeks, _protein_target(user))
    lines.append("5. Most logged: " + (", ".join(f"\"{name}\" ×{n}" for name, n in m["top"]) or "nothing") + ".")
    lines.append(f"   protein target reached on {m['protein_reached']} of {m['protein_days_known']} logged days with a "
                 f"target" + ("" if m["protein_days_known"] else " (no target without a body weight)") + ".")
    r = patterns.nudge_replies(user_id, today, weeks)
    lines.append("6. Coach-first messages answered within 2 h (answered/sent): " +
                 (", ".join(f"{k} {a}/{b}" for k, (a, b) in sorted(r.items())) or "none sent"))
    asked = patterns.asked_for(user_id, today, weeks)
    lines.append("7. What they asked for, in their words:")
    lines += [f"   {where}: \"{words}\"" for where, words in asked] or ["   nothing yet"]
    lines += ["", "Gaps (what the rows can't answer well, and the smallest change that would):"]
    lines += [f"- {q}: {why}. Fix: {fix}." for q, why, fix in patterns.GAPS]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--user", type=int, required=True)
    ap.add_argument("--weeks", type=int, default=4)
    args = ap.parse_args()
    print(report(args.user, args.weeks))


if __name__ == "__main__":
    main()
