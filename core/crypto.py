"""Encryption at rest for secrets we store per user (wearable tokens, calendar links).

The key is COACH_SECRET_KEY from the environment (the host's secret store). Without it, a key is made once
in data/secret.key (gitignored, owner-only), so a local run works without editing .env. Moving the database
to another machine means moving this key too (README "Host setup"): without it the stored tokens can't be read.
"""
import os
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

from core.config import ROOT, env_optional

KEY_FILE = ROOT / "data" / "secret.key"


class SecretUnreadable(RuntimeError):
    """A stored secret can't be decrypted (the key changed). The person has to connect again."""


@lru_cache(maxsize=1)
def _fernet() -> Fernet:
    key = env_optional("COACH_SECRET_KEY")
    if key is None:
        if not KEY_FILE.exists():
            KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(Fernet.generate_key())
        key = KEY_FILE.read_text().strip()
    return Fernet(key.encode() if isinstance(key, str) else key)


def reset() -> None:
    """Forget the cached key (tests set their own)."""
    _fernet.cache_clear()


def encrypt(value: str | None) -> str | None:
    return _fernet().encrypt(value.encode()).decode() if value is not None else None


def decrypt(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return _fernet().decrypt(value.encode()).decode()
    except InvalidToken as e:
        raise SecretUnreadable("A stored secret can't be read with this key.") from e
