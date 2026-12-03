"""When someone is rude to the coach (Fix pass 1, 3.3; config/abuse.yaml, skills/rude.md).

Code finds abuse aimed at the coach (a word list; the classifier's "rude" label adds the skill too) and counts it per
day. The model words the answer from the rude skill: one calm line that sets the boundary, owning a recent mistake of
the coach's if there was one, then straight back to the next step. It never offers to stop the plan first; "pause" or
"stop" is honored at once, in code. The second time in a day: a second boundary line, short replies until a message
that isn't rude, and an alert to the admin.

Facts the model gets: `coach_mistake` (the coach asked the same thing twice in the last 6 messages, or they corrected
something it saved), `rude_today` (how many times today), `short_mode`.
"""
import re
from datetime import date, datetime
from functools import lru_cache

import yaml

from core import db, users
from core.config import ROOT
from core.replies import Button, Reply

PAUSE = re.compile(r"^\s*(please\s+)?(stop|pause|pause\s+(today|for today|messages)|stop\s+(for\s+)?today|"
                   r"stop\s+messaging\s+me|leave\s+me\s+alone(\s+today)?|take\s+a\s+break|no\s+more\s+messages"
                   r"(\s+today)?)\W*$", re.I)
RESUME = re.compile(r"^\s*(keep\s+going|resume|start\s+again|carry\s+on|let'?s\s+(keep\s+going|go))\W*$", re.I)
PAUSED_TEXT = "Done. No more messages from me today. I'll be back tomorrow morning; message me any time before that."
STOP_IN = re.compile(r"\b(stop|pause|leave\s+me\s+alone|no\s+more\s+messages)\b", re.I)
BOUNDARY = "Let's keep it respectful."
KEEP_GOING_TEXT = "Good. I'm here when you need me."
BUTTONS = (Button("Keep going", "keep going"), Button("Pause today", "pause today"))


@lru_cache(maxsize=1)
def settings() -> dict:
    return yaml.safe_load((ROOT / "config" / "abuse.yaml").read_text())


def is_rude(text: str) -> bool:
    return any(re.search(p, text, re.I) for p in settings()["aimed_at_coach"])


def note(user, day: date, rude: bool, now: datetime) -> dict:
    """Count today's rude messages (a message that isn't rude ends short mode). Returns {"rude_today",
    "short_mode", "alert"}."""
    state = (user.goals().get("tone") or {})
    count = state.get("count", 0) if state.get("day") == day.isoformat() else 0
    if rude:
        count += 1
    short = rude and count >= 2
    users.update_rules(user, {"tone": {"day": day.isoformat(), "count": count, "short_mode": short}})
    return {"rude_today": count, "short_mode": short, "alert": rude and count == settings()["alert_after"]}


def short_mode(user) -> bool:
    return bool((user.goals().get("tone") or {}).get("short_mode"))


def coach_mistake(messages: list[dict]) -> bool:
    """The coach asked the same question twice in the last 6 messages ({"role", "text"}), or they said it got
    something wrong."""
    recent = messages[-6:]
    asked = [m["text"].strip().lower() for m in recent if m["role"] == "assistant" and m["text"].strip().endswith("?")]
    repeated = len(asked) != len(set(asked))
    corrected = any(m["role"] == "user" and re.search(r"\b(already (told|said|answered)|i just said|that'?s wrong|"
                                                      r"not what i said|you('re| are) wrong)\b", m["text"], re.I)
                    for m in recent)
    return repeated or corrected


def paused_today(user, day: date) -> bool:
    return (user.goals().get("paused_on")) == day.isoformat()


def pause(user, day: date) -> Reply:
    """Their "stop" or "pause": no more coach-first messages today, at once."""
    users.update_rules(user, {"paused_on": day.isoformat()})
    return Reply(PAUSED_TEXT)


def stop_asked(text: str) -> bool:
    """A whole "stop" / "pause", or a rude message that asks to stop ("shut up and stop messaging me"): honored."""
    return bool(PAUSE.match(text) or (is_rude(text) and STOP_IN.search(text)))


def keep_going(user) -> Reply:
    users.update_rules(user, {"paused_on": None})
    return Reply(KEEP_GOING_TEXT)
