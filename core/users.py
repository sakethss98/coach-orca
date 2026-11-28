"""Who is talking: a user and their settings (time zone, enabled modules, goal template, cutoffs).

Every channel resolves its sender to a `User` first; everything below works on that user. The user's id always
comes from the run config (the chat they wrote from), never from a tool argument.
"""
import json
from dataclasses import dataclass
from datetime import time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from core import db
from core.config import ROOT

DEFAULT_USER_ID = 1   # the first user: the Telegram chat in .env (the admin)


def merged(base: dict, extra: dict) -> dict:
    """`extra` on top of `base`, nested dicts merged key by key (lists and values replaced)."""
    out = dict(base)
    for key, value in extra.items():
        out[key] = merged(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


@dataclass(frozen=True)
class User:
    id: int
    telegram_chat_id: str | None
    tz: ZoneInfo
    enabled_modules: tuple[str, ...]
    goal_template: str
    goal_rigor: str
    score_cutoff: time
    goals_path: Path
    session_gap: timedelta
    ask_before_changes: bool = True
    wearable: str | None = None          # oura / whoop / apple / google / none; None = not asked yet

    def goals(self) -> dict:
        """Their coaching rules: their rules file (goals.yaml for user 1, config/coaching_defaults.yaml for everyone
        else), read fresh each time, with their own saved rules (user_rules) on top."""
        return merged(yaml.safe_load(self.goals_path.read_text()), db.get_user_rules(self.id))


def get(user_id: int) -> User:
    row = db.get_user_row(user_id)
    if row is None:
        raise LookupError(f"No user {user_id}")
    return User(
        id=row["id"],
        telegram_chat_id=row["telegram_chat_id"],
        tz=ZoneInfo(row["timezone"]),
        enabled_modules=tuple(json.loads(row["enabled_modules"])),
        goal_template=row["goal_template"],
        goal_rigor=row["goal_rigor"],
        score_cutoff=time.fromisoformat(row["score_cutoff"]),
        goals_path=ROOT / row["goals_path"],
        session_gap=timedelta(minutes=row["session_gap_min"]),
        ask_before_changes=bool(row.get("ask_before_changes", 1)),
        wearable=row.get("wearable"),
    )


def update_rules(user: User, changes: dict) -> None:
    """Merge `changes` into their saved rules ({"nutrition": {"diet": "vegan"}})."""
    db.set_user_rules(user.id, merged(db.get_user_rules(user.id), changes))


def for_telegram_chat(chat_id) -> User | None:
    """The user behind a Telegram chat, or None for a chat we don't know."""
    user_id = db.user_id_for_telegram_chat(str(chat_id))
    return get(user_id) if user_id is not None else None


def default() -> User:
    return get(DEFAULT_USER_ID)
