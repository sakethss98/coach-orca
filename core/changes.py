"""One confirm step for changes (M5 tool rules; since 2026-12-03 only where it matters): deletes (a saved fact,
food entries) and ending a goal wait for their yes; so do offers (a question by nature: "Add it to tomorrow's
plan?") and anything from a voice note (a misheard word never deletes or changes anything). Every other change (a
plan or a goal changed, a session moved) is applied at once and the reply says what changed. The "ask before
changing my plan" setting is gone.

A write tool calls `propose(t, kind, args, description)`. When it asks, the change waits in pending_changes and code
sends "I'll {description}. OK?" (or the offer's own question) as is. Their bare yes or no is decided by code at the
next message (`agent.decide_change`, no model call); a longer answer reaches the agent, which calls the
`confirm_change` tool. A change waits 2 hours, then expires with nothing changed.

Each kind has one apply function, registered with @applies(kind) by the module that owns the data. It does the
change and returns the code-built sentence that says what changed.
"""
import re
from datetime import timedelta
from typing import Callable

from core import db

CHANGE_TTL = timedelta(hours=2)
YES = re.compile(r"^\s*(yes|yeah|yep|yup|sure|ok|okay|ok sure|do it|go ahead|please do|y)[\s!.]*$", re.I)
NO = re.compile(r"^\s*(no|nope|nah|n|don'?t|cancel|leave it|never mind|nevermind)[\s!.]*$", re.I)
CANCELLED = "OK, nothing changed."
NOTHING_WAITING = "There's no change waiting for a yes."
EXPIRED = "That question expired, so nothing was changed."

APPLY: dict[str, Callable] = {}
# A change asked in a coach-first message waits longer: the weekly suggestion goes out Sunday evening and may be
# answered the next morning (core/suggestions.py, config/suggestions.yaml `answer_within_hours`).
TTL_BY_KIND: dict[str, timedelta] = {}
# Deletes and ending a goal: always asked first (2026-12-03). Plan changes aren't.
ALWAYS_ASK = {"forget", "remove_food", "remove_workout", "end_goal"}


def applies(kind: str):
    """Register the function that applies a change of this kind: (user, args, now, use_fixtures) -> sentence."""
    def register(func):
        APPLY[kind] = func
        return func
    return register


def question(description: str) -> str:
    return f"I'll {description}. OK?"


def is_question(text: str) -> bool:
    """Text built by question()."""
    return text.startswith("I'll ") and text.endswith(". OK?")


def propose(t, kind: str, args: dict, description: str, ask: str | None = None, always: bool = False) -> dict:
    """Ask first (a delete, ending a goal, an offer, a voice note) or apply now. Returns {"waiting": bool, "text":
    what to send as is}.
    `ask`: a code-built question in place of "I'll {description}. OK?" (an offer, like an extra session).
    `always`: ask whatever the setting (a value held from a voice note). From a voice note every change asks first:
    a misheard word must never delete something or change a plan or goal (FR-15)."""
    if kind not in APPLY:
        raise KeyError(f"No apply function for change {kind!r}")
    if not (kind in ALWAYS_ASK or ask or always or getattr(t, "voice", False)):
        return {"waiting": False, "text": APPLY[kind](t.user, args, t.now, t.use_fixtures)}
    db.add_pending_change(t.user.id, t.session_id, kind, {**args, "asked": ask} if ask else args, description, t.now)
    return {"waiting": True, "text": ask or question(description)}


def asked(change: dict) -> str:
    """The question the coach sent about this change."""
    return change["args"].get("asked") or question(change["description"])


def waiting(user, now) -> dict | None:
    """The change waiting for their yes (expired ones are closed first)."""
    db.expire_changes(user.id, now, CHANGE_TTL, TTL_BY_KIND)
    return db.waiting_change(user.id)


def decide(t, choice: str) -> dict:
    """Apply (yes) or cancel (no) the waiting change. Returns {"decided": kind or None, "applied": bool, "text"}."""
    change = waiting(t.user, t.now)
    if change is None:
        return {"decided": None, "applied": False, "text": NOTHING_WAITING}
    if choice != "yes":
        db.decide_change(change["id"], "cancelled", t.now)
        return {"decided": change["kind"], "applied": False, "text": change["args"].get("declined") or CANCELLED}
    text = APPLY[change["kind"]](t.user, change["args"], t.now, t.use_fixtures)
    db.decide_change(change["id"], "applied", t.now)
    return {"decided": change["kind"], "applied": True, "text": text}


def bare_answer(message: str) -> str | None:
    """"yes" / "no" when the whole message is a bare yes or no, else None."""
    if YES.match(message):
        return "yes"
    if NO.match(message):
        return "no"
    return None
