"""Limits on every message the coach sends first (decided 2026-12-02; config/daily.yaml `limits`):
no messages in quiet hours (their bedtime to their wake time when we know them) or on a day they paused, at most 4 a
day (2026-12-04; a lower-priority message only when the more important ones still due keep their room: the morning
message, then the reminder, then the post-workout or activity check, then a food check-in), at least 90 minutes apart
(not the reminder), none if they wrote in the last hour, never the same text twice a day. A message held back is delayed, not dropped: it goes out at a later tick once the limits
allow (dropped only if quiet hours begin first). Every send, hold and drop is logged in nudge_log with its reason.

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


def why_not(user, text: str | None, now: datetime, exempt: tuple = (), reserve: int = 0) -> str | None:
    """The reason this message can't go now, or None when it can. `text` None: every check but the same-text one.
    `exempt`: checks that don't apply ("gap": the plan that follows its own unanswered question, the reminder).
    `reserve`: more important messages still due today (core/daily.reserve) that must keep their room under the cap."""
    from core import tone
    limits = settings()["limits"]
    day = day_of(user, now)
    sent = db.nudges_on(user.id, day)
    if _in_quiet_hours(user, now):
        return "quiet hours"
    if tone.paused_today(user, day):
        return "paused today"
    if len(sent) >= limits["max_per_day"]:
        return f"already {len(sent)} today"
    if reserve and len(sent) + reserve >= limits["max_per_day"]:
        return f"keeping room for {reserve} more important today"
    if "gap" not in exempt and sent and \
            now - datetime.fromisoformat(sent[-1]["at"]) < timedelta(minutes=limits["min_gap_min"]):
        return f"the last one was under {limits['min_gap_min']} min ago"
    if text is not None and any(s["text"] == text for s in sent):
        return "the same message went out today"
    wrote = db.last_user_message_at(user.id)
    if wrote and timedelta(0) <= now - wrote < timedelta(minutes=limits["skip_if_they_wrote_within_min"]):
        return f"they wrote in the last {limits['skip_if_they_wrote_within_min']} min"
    return None


def _logged(user, day, kind: str, status: str) -> list[dict]:
    return [n for n in db.nudges_on(user.id, day, status) if n["kind"] == kind]


def hold(user, kind: str, text: str, reason: str, now: datetime) -> None:
    """A message the limits hold back is delayed, not dropped: logged once as held (it goes out at a later tick).
    Held until quiet hours start: logged once as dropped (the day is over for it)."""
    day = day_of(user, now)
    if reason == "quiet hours" and _logged(user, day, kind, "held"):
        if not _logged(user, day, kind, "dropped"):
            db.log_nudge(user.id, day, kind, text, "dropped", "still held when quiet hours began", now)
        return
    if not _logged(user, day, kind, "held"):
        db.log_nudge(user.id, day, kind, text, "held", reason, now)


def blocked(user, kind: str, now: datetime, exempt: tuple = (), reserve: int = 0) -> str | None:
    """Checked before a message is built (building a day plan costs a model call): the reason it can't go now, held
    and logged; or None."""
    reason = why_not(user, None, now, exempt, reserve)
    if reason:
        hold(user, kind, "", reason, now)
    return reason


def send(user, kind: str, reply, now: datetime, deliver, exempt: tuple = (), note: str | None = None,
         reserve: int | None = None) -> bool:
    """Send a coach-first message if the limits allow; else it's held (logged). Returns whether it went out.
    reserve: more important messages still due today (None: worked out here from today's plan)."""
    day = day_of(user, now)
    if reserve is None:
        from core import daily
        reserve = daily.reserve(user, day, now, kind)
    reason = why_not(user, reply.text, now, exempt, reserve)
    if reason:
        hold(user, kind, reply.text, reason, now)
        return False
    held = _logged(user, day, kind, "held")
    deliver(reply)
    db.log_nudge(user.id, day, kind, reply.text, "sent",
                 f"after being held ({held[0]['reason']})" if held else (note or "due"), now)
    return True
