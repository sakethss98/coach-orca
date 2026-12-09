"""Is it in their words? A value the model read is kept only when their message holds it: the number (or the same
minutes in hours), the weekday, a word for the answer, or the text itself. Never a value the model filled in.

Moved here from modules/goals/tools.py (onboarding v4: answer_goal is gone; onboarding's model read uses it).
"""
import re

WORDS = {   # an answer only counts when their words say it (never one the model filled in)
    "equipment": {"gym": r"\bgym\b", "home": r"\bhome\b", "none": r"\b(no|none|nothing)\b"},
    "limits": {"none": r"\b(no|none|nothing|fine|healthy)\b", "saved": r"."},
    "level": {"new": r"\b(new|beginner|starting|start)\b", "some": r"\b(some|bit|sometimes|occasional\w*)\b",
              "regular": r"\b(regular\w*|often|every|most days|lots)\b"},
}


def number_said(value: float, said: str) -> bool:
    """The number, or the same minutes in hours ("2.5 hours" for 150), is in their messages."""
    if re.search(rf"(?<![\d.:]){value:g}(?![\d.:])", said):
        return True
    hours = value / 60
    return bool(re.search(rf"(?<![\d.]){hours:g}\s*(h|hr|hrs|hours?)\b", said))


def from_their_words(key: str, value, said: str) -> bool:
    """A typed answer for `key` is in their words (`said`, lowercased)."""
    if isinstance(value, (int, float)):
        return number_said(value, said)
    if key == "long_session_day":
        return value in said or value[:3] in re.findall(r"\b[a-z]{3}", said)
    if key in WORDS:
        return bool(re.search(WORDS[key].get(value, r"$^"), said))
    return True


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9:.]+", " ", text.lower())).strip()


def copied(fragment: str | None, message: str) -> bool:
    """The fragment is copied from their message (case, punctuation and spacing aside): "under 2:15hrs" from "I want
    to do it in under 2:15hrs!". An empty fragment never is."""
    if not fragment or not fragment.strip():
        return False
    f, m = _plain(fragment), _plain(message)
    return bool(f) and (f in m or f.replace(" ", "") in m.replace(" ", ""))
