"""What one person costs in model calls (Commit B, 2026-12-06): per day and per job, from the runs table, priced by
config/models.yaml (`models.run_cost`). Judge runs and eval runs are left out (they're ours, not theirs). Read-only.

    python scripts/person_cost.py --user 1 [--days 7]
"""
import argparse
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import db, models, users  # noqa: E402

LEFT_OUT_JOBS = ("judge",)
LEFT_OUT_KINDS = ("judge", "eval")


def costs(user_id: int, days: int, now: datetime) -> dict:
    """{"by_day": {date: $}, "by_job": {job: ($, calls)}, "total", "calls", "unpriced"} over the last `days` days."""
    since = (now - timedelta(days=days)).isoformat(timespec="seconds")
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM runs WHERE user_id = ? AND created_at >= ? ORDER BY id",
                            (user_id, since)).fetchall()
    by_day, by_job, unpriced = defaultdict(float), defaultdict(lambda: [0.0, 0]), 0
    for r in rows:
        if (r["job"] or "") in LEFT_OUT_JOBS or any((r["kind"] or "").startswith(k) for k in LEFT_OUT_KINDS):
            continue
        cost = models.run_cost(r)
        if cost is None:
            unpriced += 1
            continue
        by_day[r["created_at"][:10]] += cost
        by_job[r["job"] or r["kind"]][0] += cost
        by_job[r["job"] or r["kind"]][1] += 1
    total = sum(by_day.values())
    return {"by_day": dict(sorted(by_day.items())), "by_job": {k: tuple(v) for k, v in by_job.items()},
            "total": total, "calls": sum(v[1] for v in by_job.values()), "unpriced": unpriced}


def report(user_id: int, days: int, now: datetime | None = None) -> str:
    now = now or datetime.now(users.get(user_id).tz)
    c = costs(user_id, days, now)
    lines = [f"User {user_id}, the last {days} days: ${c['total']:.4f} in {c['calls']} model calls"
             + (f" ({c['unpriced']} calls with no price or usage, left out)" if c["unpriced"] else ""), "", "Per day:"]
    lines += [f"  {d}  ${v:.4f}" for d, v in c["by_day"].items()] or ["  none"]
    active = len(c["by_day"])
    if active:
        lines.append(f"  about ${c['total'] / active:.4f} a day on the {active} days with calls")
    lines += ["", "Per job:"]
    lines += [f"  {job:16} ${v:.4f}  ({n} calls)" for job, (v, n) in sorted(c["by_job"].items(), key=lambda kv: -kv[1][0])]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--user", type=int, required=True)
    ap.add_argument("--days", type=int, default=7)
    args = ap.parse_args()
    print(report(args.user, args.days))


if __name__ == "__main__":
    main()
