"""Their goal sentence (and a typed answer code couldn't read) read by the model, kept only in their words
(onboarding v4, 1.5).

Code reads first (core/onboarding.extract_all, onboarding_review.read_told, timeparse.read_duration); one structured
call (job `parse`) then copies the parts of their message that say each thing (OnboardingWords: every field is text
from their message, or null). Code turns each part into a value with the same readers and keeps it only when that
text is in their message (core/their_words.copied); code's own values always win. A failed call reads nothing.
Logged as a `runs` row like every structured call.
"""
import logging
import re
from datetime import date

from pydantic import BaseModel, Field

from core import their_words
from core.config import ROOT
from core.timeparse import month_first, read_duration

log = logging.getLogger(__name__)
MILE = 1.609344


class OnboardingWords(BaseModel):
    """Parts of their message, each copied exactly as they wrote it, or null when the message doesn't say it."""
    goal_words: str | None = Field(description="what they want to do, in their words (\"run a half marathon\"); "
                                               "else null")
    event_name: str | None = Field(description="the race or event's name as written (\"the Austin half\"); else null")
    event_date_text: str | None = Field(description="the event's date as written (\"1st March\", \"Mar 1\"); else null")
    target_time_text: str | None = Field(description="the finish time they're aiming for, as written (\"under 2:15hrs\","
                                                     " \"sub 3\"); else null")
    days_text: str | None = Field(description="how many days a week they can train, as written; else null")
    minutes_text: str | None = Field(description="how long a usual session can be, as written; else null")
    long_day: str | None = Field(description="the weekday for their long run, as written; else null")
    weekly_miles_text: str | None = Field(description="how much they run a week now, as written (\"10 mi a week\"); "
                                                      "else null")
    longest_run_text: str | None = Field(description="their longest recent run, as written; else null")
    race_distance: str | None = Field(description="a race they've already done: its distance as written (\"a half\", "
                                                  "\"13miles\"); else null")
    race_time_text: str | None = Field(description="that race's finish time as written (\"3:45hrs\"); else null")
    race_when_text: str | None = Field(description="when they ran that race, as written (\"5weeks ago\"); else null")
    injuries_text: str | None = Field(description="an injury or pain they mention, as written; else null")


def read(user, text: str) -> OnboardingWords | None:
    """The model's reading of their message (job parse), or None when the call fails."""
    from core import llm
    try:
        return llm.structured_call("onboarding_words", OnboardingWords, (ROOT / "prompts" / "onboarding_words.md")
                                   .read_text(), text[:600], user.id, job="parse")
    except Exception as e:                  # the model failing never stops onboarding: code's reading stands
        log.warning("onboarding words read failed (%s)", type(e).__name__)
        return None


def distance_km(text: str | None) -> float | None:
    """"10 mi", "13miles", "a 15-mile week", "24 km", "5k" -> km (miles unless they say km)."""
    if not text:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*-?\s*(kilomet\w*|km|k|miles?|mi)?(?![\d.])", text, re.I)
    if not m:
        return None
    n = float(m.group(1))
    unit = (m.group(2) or "mi").lower()
    return round(n if unit.startswith("k") else n * MILE, 1)


RACES = [(r"\bultra\b", 50.0), (r"(?<!half )\bmarathon\b|26\.2|42(\.2)?\s*k", 42.2),
         (r"\bhalf\b|13(\.1)?\s*mi|21(\.1)?\s*k", 21.1), (r"\b10\s*k\b|6\.2\s*mi", 10.0), (r"\b5\s*k\b|3\.1\s*mi", 5.0)]


def race_km(text: str | None) -> float | None:
    """A race's distance in their words: "a half" / "13miles" -> 21.1, "marathon" -> 42.2, "10k" -> 10."""
    if not text:
        return None
    return next((km for pattern, km in RACES if re.search(pattern, text, re.I)), None)


def to_answers(words: OnboardingWords | None, message: str, today: date, persona: str | None) -> dict:
    """{"answers": {profile key: value}, "told": {told_history key: value}, "event_name", "goal_words", "limits"}:
    each part converted by code, kept only when it's copied from their message."""
    from core import onboarding as ob
    from core import onboarding_review as review
    out: dict = {"answers": {}, "told": {}}
    if words is None:
        return out

    def theirs(field: str) -> str | None:
        value = getattr(words, field)
        return value if their_words.copied(value, message) else None
    if theirs("goal_words"):
        out["goal_words"] = words.goal_words.strip()
    if theirs("event_name"):
        out["event_name"] = words.event_name.strip()
    if (t := theirs("event_date_text")) and (d := ob._date(month_first(t), today)):
        out["answers"]["event_date"] = d
    if (t := theirs("target_time_text")) and (n := read_duration(t)):
        out["answers"]["target_time"] = n
    if (t := theirs("days_text")) and (r := ob._range(t)):
        key = ob.RANGE_OF.get(persona or "", "days_per_week")
        out["answers"][key] = r if r["low"] != r["high"] else r["high"]
    if (t := theirs("minutes_text")) and (n := read_duration(t) or ob._minutes(t)) and 15 <= n <= 240:
        out["answers"]["minutes_per_session"] = n
    if (t := theirs("long_day")) and (d := next((x for x in ob.WEEKDAYS if re.search(rf"\b{x[:3]}", t, re.I)),
                                                None)):
        out["answers"]["long_session_day"] = d
    if (t := theirs("weekly_miles_text")) and (km := distance_km(t)) is not None:
        out["told"]["weekly_km"] = km
    if (t := theirs("longest_run_text")) and (km := distance_km(t)) is not None:
        out["told"]["longest_km"] = km
    if (t := theirs("race_distance")) and (km := race_km(t)):
        out["told"]["race_km"] = km
        if (rt := theirs("race_time_text")) and (n := read_duration(rt)):
            out["told"]["race_minutes"] = n
        if (rw := theirs("race_when_text")) and (when := review.read_when(rw, today)):
            out["told"]["race_date"] = when
    if t := theirs("injuries_text"):
        out["limits"] = t.strip()
    return out
