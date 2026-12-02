"""Their bedtime (decided 2026-12-02): only what they told us, saved in their rules as `schedule.bedtime` ("HH:MM").
Onboarding asks it; until then the first timing decision that needs it asks (BEDTIME_ASK), and their answer is read
by code (modules/training/window.read_bedtime) and saved here. No default, no guess from the wearable.
"""
from datetime import date, time

from core import users
from core.labels import clock
from modules.training import window

BEDTIME_ASK = "What time do you usually go to bed? I use it to keep workouts from cutting into your sleep."
ASKED = ("go to bed", "bedtime", "get to bed")


def of(user) -> time | None:
    stated = (user.goals().get("schedule") or {}).get("bedtime")
    return time.fromisoformat(stated) if stated else None


def save(user, bedtime: time) -> None:
    users.update_rules(user, {"schedule": {"bedtime": bedtime.strftime("%H:%M")}})


def confirmation(bedtime: time, day: date, tz) -> str:
    """"Got it: bed around 11:00pm. Hard workouts will end by 7:00pm, easier ones by 9:00pm, walks by 10:00pm."""
    ends = window.limits(day, bedtime, tz)
    return (f"Got it: bed around {clock(bedtime)}. Hard workouts will end by {clock(ends['hard'])}, easier ones by "
            f"{clock(ends['moderate'])}, walks by {clock(ends['light'])}.")


def asked_in(coach_text: str) -> bool:
    """The coach's last message asked for their bedtime (code's question or the coach's own words)."""
    text = coach_text.lower()
    return "?" in text and any(word in text for word in ASKED)
