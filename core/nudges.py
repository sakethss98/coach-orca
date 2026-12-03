"""Limits on every message the coach sends first (decided 2026-12-02; config/daily.yaml `limits`):
no messages in quiet hours (their bedtime to their wake time when we know them), at most 3 a day, at least 90 minutes apart, none if they wrote in the last hour, never
the same text twice a day. Every send, and every message held back, is logged in nudge_log with its reason.

`send(user, kind, reply, now, deliver)` checks, logs and calls `deliver(reply)` (the channel send plus the coach's
thread) only when allowed. A reply to their own message is not a coach-first message: it never comes through here.
"""
from datetime import datetime, time, timedelta

from core import db
from core.daily_config import settings
from core.day import day_of


def _in_quiet_hours(user, now: datetime) -> bool:
    """Between their bedtime and wake time when they told us (onboarding), else the config's quiet hours."""
    start, end = (time.fromisoformat(x) for x in settings()["limits"]["quiet_hours"])
    answers = db.profile_answers(user.id)
    bed = ((user.goals().get("schedule") or {}).get("bedtime"))
    if bed:
        start = time.fromisoformat(bed)
    if answers.get("wake_time"):
        end = time.fromisoformat(answers["wake_time"])
    t = now.time()
    return t >= start or t < end if start > end else start <= t < end


def why_not(user, text: str, now: datetime) -> str | None:
    """The reason this message can't go now, or None when it can."""
    limits = settings()["limits"]
    day = day_of(user, now)
    sent = db.nudges_on(user.id, day)
    if _in_quiet_hours(user, now):
        return "quiet hours"
    if len(sent) >= limits["max_per_day"]:
        return f"already {len(sent)} today"
    if sent and now - datetime.fromisoformat(sent[-1]["at"]) < timedelta(minutes=limits["min_gap_min"]):
        return f"the last one was under {limits['min_gap_min']} min ago"
    if any(s["text"] == text for s in sent):
        return "the same message went out today"
    wrote = db.last_user_message_at(user.id)
    if wrote and timedelta(0) <= now - wrote < timedelta(minutes=limits["skip_if_they_wrote_within_min"]):
        return f"they wrote in the last {limits['skip_if_they_wrote_within_min']} min"
    return None


def send(user, kind: str, reply, now: datetime, deliver) -> bool:
    """Send a coach-first message if the limits allow; log it either way. Returns whether it went out."""
    day = day_of(user, now)
    reason = why_not(user, reply.text, now)
    if reason:
        db.log_nudge(user.id, day, kind, reply.text, "skipped", reason, now)
        return False
    deliver(reply)
    db.log_nudge(user.id, day, kind, reply.text, "sent", "due", now)
    return True
