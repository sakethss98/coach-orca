"""Per-user wearable tokens: decrypted only here, refreshed under a lock.

Oura refresh tokens are single-use, so two threads must never refresh the same pair. `refreshing(user_id, source,
stale_access)` holds one lock per (user, source) and re-reads the stored pair inside it: if another thread already
refreshed (the access token changed), the caller just retries with the new one instead of spending the refresh token
again. A new pair is saved in one statement before anything else happens.
"""
import threading
from contextlib import contextmanager
from dataclasses import dataclass

from core import crypto, db
from core.config import env_optional

_locks: dict[tuple[int, str], threading.Lock] = {}
_locks_guard = threading.Lock()


class NotConnected(RuntimeError):
    """This person hasn't connected that source (or it was revoked)."""


@dataclass(frozen=True)
class Tokens:
    access: str
    refresh: str | None
    expires_at: str | None

    def __repr__(self) -> str:          # never print a token
        return "Tokens(…)"


def _lock(user_id: int, source: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault((user_id, source), threading.Lock())


def seed_first_user() -> None:
    """User 1's Oura pair from .env, the first time only (a fresh database). Afterwards SQLite is the source."""
    access, refresh = env_optional("OURA_ACCESS_TOKEN"), env_optional("OURA_REFRESH_TOKEN")
    if access and refresh and db.get_connection(1, "oura") is None:
        db.save_connection(1, "oura", crypto.encrypt(access), crypto.encrypt(refresh), None)


def connected(user_id: int, source: str) -> bool:
    row = db.get_connection(user_id, source)
    return row is not None and row["status"] != "revoked" and row["access_enc"] is not None


def get(user_id: int, source: str) -> Tokens:
    if user_id == 1 and source == "oura":
        seed_first_user()
    row = db.get_connection(user_id, source)
    if row is None or row["status"] == "revoked" or row["access_enc"] is None:
        raise NotConnected(f"{source} is not connected")
    return Tokens(crypto.decrypt(row["access_enc"]), crypto.decrypt(row["refresh_enc"]), row["expires_at"])


def save(user_id: int, source: str, access: str, refresh: str | None, expires_at: str | None,
         scopes: str | None = None) -> None:
    db.save_connection(user_id, source, crypto.encrypt(access), crypto.encrypt(refresh), expires_at, scopes)


@contextmanager
def refreshing(user_id: int, source: str, stale_access: str):
    """with refreshing(...) as current: `current` is None when the caller must refresh now (still holding the
    lock), or the newer Tokens another thread already saved (then don't refresh: retry with them)."""
    with _lock(user_id, source):
        current = get(user_id, source)
        yield None if current.access == stale_access else current
