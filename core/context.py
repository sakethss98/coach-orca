"""What the agent sees of the conversation (onboarding v3 follow-ups, 2026-12-05; config/context.yaml).

Before: only the current chat session (a new one after 15 quiet minutes), from its 5th-last user message; someone
who came back 2 hours later with "and what about Saturday?" lost the thread. Now the messages the model sees are
built from the messages table: a rolling 24 hours across session boundaries, capped at 30 messages and about 3,000
tokens, the oldest dropped first. The current session's own thread (with this session's tool calls and results,
which the edit tools need) comes last, as before; the earlier sessions come before it as plain text.

Lean: a long coach message (a plan, a recipe, the 3-day view, meal ideas) is its first line + "(sent in full)" in
the history (the tools can fetch them again); their own messages and short coach replies stay as written.
Sessions stay for bookkeeping: a pending yes/no, the check-in and consult expiry. This window never revives an
expired question or change (code decides those), and a bare "yes" 12+ h later still gets the "do you mean…" check.

A reply to one of the coach's messages (Telegram's reply / swipe) brings that message in by name ("They're replying
to your message from today at 2:10pm: …"), whatever its age; older than 24 hours, with the message before and after.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache

import yaml
from langchain_core.messages import AIMessage, HumanMessage

from core import db
from core.config import ROOT
from core.labels import clock


ENABLED = True       # scripts/run_evals.py --session-context turns it off for one run (the before of a cost report)


@lru_cache(maxsize=1)
def settings() -> dict:
    return yaml.safe_load((ROOT / "config" / "context.yaml").read_text())


@dataclass(frozen=True)
class Quoted:
    """The coach's message they replied to: its text and when it was sent (and the chat app's id, when known)."""
    text: str
    sent_at: datetime | None = None
    platform_id: str | None = None


def tokens(text: str) -> int:
    """About how many tokens (4 characters a token, as the config says)."""
    return len(text) // 4 + 4


def lean(row: dict) -> str:
    """A message as the history holds it: a long coach message is its first line + "(sent in full)"."""
    text = row["text"]
    s = settings()
    if row["role"] == "assistant" and (len(text) > s["long_chars"] or "```" in text):
        first = next((line for line in text.splitlines() if line.strip()), "").strip()
        return f"{first} {s['sent_in_full']}"
    return text


def _count(thread: list) -> tuple[int, int]:
    """Messages and tokens of the current session's thread (their messages and the coach's words only)."""
    texts = [str(m.content) for m in thread if isinstance(m, (HumanMessage, AIMessage)) and m.content]
    return len(texts), sum(tokens(t) for t in texts)


def earlier(user_id: int, session_id: int | None, now: datetime, thread: list) -> list:
    """The messages of earlier sessions within the window, as Human/AI messages, oldest first: what is left of the
    caps once the current thread is counted, the oldest dropped first."""
    if session_id is None or not ENABLED:
        return []
    s = settings()
    rows = db.messages_since(user_id, now - timedelta(hours=s["context_hours"]), before_session=session_id)
    used_n, used_t = _count(thread)
    kept, n, t = [], used_n, used_t
    for row in reversed(rows):                       # newest first, so the oldest are the ones dropped
        text = lean(row)
        if n + 1 > s["context_messages"] or t + tokens(text) > s["context_tokens"]:
            break
        kept.append((row["role"], text))
        n, t = n + 1, t + tokens(text)
    kept.reverse()
    while kept and kept[0][0] == "assistant" and len(kept) > 1 and kept[1][0] == "assistant":
        kept.pop(0)
    return [HumanMessage(text) if role == "user" else AIMessage(text) for role, text in kept]


def _when(sent: datetime, now: datetime) -> str:
    sent = sent.astimezone(now.tzinfo) if now.tzinfo and sent.tzinfo else sent
    day = ("today" if sent.date() == now.date() else "yesterday" if (now.date() - sent.date()).days == 1
           else f"{sent:%a %b} {sent.day}")
    return f"{day} at {clock(sent)}"


def quoted_lines(user_id: int, quoted: Quoted | None, now: datetime) -> list[str]:
    """The system message's lines for a reply to one of the coach's messages: which one, and when it is older than
    the window, the message before and after it too."""
    if quoted is None or not quoted.text:
        return []
    found = db.message_by_platform_id(user_id, quoted.platform_id) if quoted.platform_id else None
    sent = quoted.sent_at or (datetime.fromisoformat(found["ts"]) if found else None)
    cut = db.context_from(user_id)
    if cut and (sent is None or sent < cut):               # from before a fresh reset: not context any more
        return []
    when = f" from {_when(sent, now)}" if sent else ""
    lines = [f"They're replying to your message{when}: {quoted.text[:600]!r}. Their message is about that one."]
    old = sent is not None and now - sent > timedelta(hours=settings()["context_hours"])
    if old and found:
        around = [m for m in db.messages_around(user_id, found["id"]) if m["id"] != found["id"]]
        for m in around:
            who = "They" if m["role"] == "user" else "You"
            lines.append(f"{'Before' if m['id'] < found['id'] else 'After'} it, {who.lower()} said: {lean(m)[:400]!r}")
    return lines
