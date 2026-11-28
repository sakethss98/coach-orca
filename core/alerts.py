"""Error alerts to the admin (user 1's chat): the exception type and a short context, never a secret, at most one
per kind per hour (alerts_sent). Alerts held back in that hour are counted and mentioned in the next one.

The always-on process sets the sender (`set_sender`) at boot; without one (tests, scripts) alerts are only logged.
A failure to alert never raises: alerting must not break the thing that failed.
"""
import logging
from datetime import datetime, timedelta, timezone

from core import db
from core.config import redact

PER_KIND = timedelta(hours=1)
CONTEXT_MAX = 200
log = logging.getLogger(__name__)
_sender = None          # callable(text) that delivers to the admin's chat


def set_sender(send) -> None:
    global _sender
    _sender = send


def _short(context: str) -> str:
    text = redact(" ".join(str(context).split()))
    return text if len(text) <= CONTEXT_MAX else text[:CONTEXT_MAX - 1] + "…"


def alert(kind: str, context: str, now: datetime | None = None) -> bool:
    """Send "⚠️ {kind}: {context}" unless this kind was sent in the last hour. Returns whether it was sent.
    `kind` is a short fixed label (an exception type, "sync failed: oura"); `context` says where it happened."""
    now = now or datetime.now(timezone.utc)
    try:
        held = db.alert_due(kind, now, PER_KIND)
        if held is None:
            return False
        text = f"⚠️ {kind}: {_short(context)}" + (f" ({held} more since the last alert)" if held else "")
        log.warning("alert: %s", text)
        if _sender is not None:
            _sender(text)
        return True
    except Exception as e:                      # never let alerting break the caller
        log.error("alert could not be sent (%s)", type(e).__name__)
        return False


def exception(error: BaseException, where: str, now: datetime | None = None) -> bool:
    """An alert for an exception: its type, and where it happened (never its message: it may hold a url)."""
    return alert(type(error).__name__, where, now)
