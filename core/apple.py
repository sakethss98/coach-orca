"""POST /ingest/apple, the HTTP side of the Apple Watch adapter (connectors/apple.py does the reading).

Tokens: one per person, shown with /token; [New token] replaces it and the old one stops working at once; /delete
removes it with everything else. Stored hashed for lookup and Fernet-encrypted to show again.

Each request: the token, a size limit, a rate limit, JSON. Then the adapter by kind ("morning", "workout_ended"); the
exact same payload twice (sent_at aside) is ignored. Every request is logged in ingest_log with counts only: the body's
health values are never logged.
"""
import hashlib
import json
import logging
import secrets
from datetime import datetime, timedelta

from connectors import apple as adapter
from core import crypto, db

KINDS = ("morning", "workout_ended", "ping")      # ping: checks the token and the address; saves nothing
log = logging.getLogger(__name__)


def settings() -> dict:
    return adapter.settings()


# --- tokens ---------------------------------------------------------------------------------------------------------

def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token(user, now: datetime) -> str:
    token = secrets.token_urlsafe(24)
    db.set_ingest_token(user.id, _hash(token), crypto.encrypt(token), now)
    return token


def token_for(user, now: datetime) -> str:
    found = db.ingest_token(user.id)
    return crypto.decrypt(found["token_enc"]) if found else new_token(user, now)


def user_for(authorization: str | None) -> int | None:
    """The person a "Bearer <token>" header belongs to, or None."""
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    return db.ingest_token_user(_hash(authorization.split(None, 1)[1].strip()))


def rate_limited(user, now: datetime) -> bool:
    return db.ingests_since(user.id, now - timedelta(hours=1)) >= settings()["rate_limit_per_hour"]


# --- one payload ------------------------------------------------------------------------------------------------------

def _payload_hash(payload: dict) -> str:
    data = {k: v for k, v in payload.items() if k != "sent_at"}
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


def ingest(user, payload, now: datetime, use_fixtures: bool = False) -> dict:
    """{"status": saved | duplicate | refused | ok (a ping), "kind", "detail", "last_night" (morning), "workout" (workout_ended)}.
    Logged either way, without health values."""
    if not isinstance(payload, dict) or payload.get("kind") not in KINDS:
        db.log_ingest(user.id, None, None, "refused", "not a morning or workout_ended payload", now)
        return {"status": "refused", "detail": "not a morning or workout_ended payload"}
    if payload["kind"] == "ping":
        db.log_ingest(user.id, "ping", None, "ok", "token works", now)
        return {"status": "ok", "kind": "ping", "detail": "token works"}
    kind, digest = payload["kind"], _payload_hash(payload)
    if db.ingest_seen(user.id, kind, digest):
        db.log_ingest(user.id, kind, digest, "duplicate", "the same payload again", now)
        return {"status": "duplicate", "kind": kind, "detail": "the same payload again"}
    result = {"status": "saved", "kind": kind}
    if kind == "morning":
        read = adapter.morning(user, payload, now, use_fixtures)
        result["last_night"] = read["last_night"]
        result["detail"] = f"{len(read['days'])} day(s), {read['points']} samples" + \
            ("" if read["last_night"] else ", no sleep for last night")
    else:
        w = adapter.workout_ended(user, payload, now)
        if w is None:
            db.log_ingest(user.id, kind, digest, "duplicate", "a workout window already saved", now)
            return {"status": "duplicate", "kind": kind, "detail": "a workout window already saved"}
        result["workout"] = w
        result["detail"] = "workout saved" + ("" if w["recorded"] else ", duration not recorded")
    db.log_ingest(user.id, kind, digest, "saved", result["detail"], now)
    log.info("apple ingest: %s (user %d)", result["detail"], user.id)        # counts only, never values
    return result
