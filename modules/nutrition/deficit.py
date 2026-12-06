"""Food targets for Get stronger's "Lose fat" and "Lean and toned" (onboarding v3, part E, 2026-12-05). Every number
is in config/fat_loss.yaml with its source; code does the math, the model never does.

- The deficit: a share of maintenance (BMR x activity factor) up to a cap (20% / 500 kcal, or 10% / 250 kcal), and
  calories never below BMR (modules/nutrition/targets.py keeps that floor). Protein 2.0 g/kg.
- The day: half the deficit on a long-run or hard day; none on a day they're sick; halved for 7 days after they
  mention dizziness, fainting or feeling unwell.
- The week: their weights (their device, or the weekly question) ease it by 100 kcal after a week losing over 1% of
  body weight, deepen it by 100 kcal after 3 weeks with nothing lost, never past the cap or under half the start.
"""
import re
from datetime import date, timedelta
from functools import lru_cache

import yaml

from core.config import ROOT

GOALS = ("lose_fat", "lean")


@lru_cache(maxsize=1)
def settings() -> dict:
    return yaml.safe_load((ROOT / "config" / "fat_loss.yaml").read_text())


def goal_of(user) -> str | None:
    """Their fat-loss goal ("lose_fat" or "lean") from their rules, or None."""
    found = (user.goals().get("nutrition") or {}).get("goal_deficit")
    return found if found in GOALS else None


def start_kcal(goal: str, maintenance: float) -> int:
    conf = settings()["goals"][goal]
    return round(min(conf["share"] * maintenance, conf["cap_kcal"]))


def clamp(goal: str, maintenance: float, adjust: int) -> int:
    """The deficit with its weekly adjustments, within the cap and never under half of where it started."""
    conf = settings()["goals"][goal]
    base = start_kcal(goal, maintenance)
    top = min(conf["cap_kcal"], conf["share"] * maintenance)
    return round(max(base * settings()["weekly"]["floor_share"], min(base + adjust, top)))


# --- the day ------------------------------------------------------------------------------------------------------

def sick(user, day: date) -> bool:
    from core import db
    found = db.day_adjust(user.id, day)
    return bool(found and found["kind"] == "ill")


def eased(user, day: date) -> bool:
    until = (user.goals().get("nutrition") or {}).get("deficit_eased_until")
    return bool(until and day <= date.fromisoformat(until))


def hard_day(user, day: date) -> bool:
    """A long run or a hard session planned that day (their program, else today's day plan)."""
    try:
        from modules.goals import service
        found = service.active(user)
        if found:
            _, t, days = found
            today = service.today_of(days, day) or {}
            if any(t.session_type(x["discipline"], x["type"]).long or t.session_type(x["discipline"], x["type"]).hard
                   for x in today.get("sessions", []) if not x.get("optional")):
                return True
        from core import db
        plan = (db.daily_checkin(user.id, day) or {}).get("plan_json") or {}
        return plan.get("type") in ("long_run", "HIIT")
    except Exception:
        return False


def kcal_for(user, maintenance: float, day: date | None) -> int | None:
    """Today's deficit in kcal for their goal, or None without one."""
    goal = goal_of(user)
    if not goal:
        return None
    adjust = int((user.goals().get("nutrition") or {}).get("deficit_adjust_kcal") or 0)
    kcal = clamp(goal, maintenance, adjust)
    if day is not None:
        if sick(user, day):
            return 0
        if eased(user, day):
            kcal = round(kcal / 2)
        if hard_day(user, day):
            kcal = round(kcal * settings()["hard_day_share"])
    return kcal


UNWELL = None


def unwell(text: str) -> bool:
    global UNWELL
    UNWELL = UNWELL or re.compile(rf"\b({settings()['unwell_words']})\b", re.I)
    return bool(UNWELL.search(text or ""))


def note_unwell(user, text: str, day: date) -> bool:
    """They mention dizziness, fainting or feeling unwell while on a deficit: halved for the next days. True when
    it was eased now."""
    from core import users
    if not goal_of(user) or not unwell(text):
        return False
    until = day + timedelta(days=settings()["unwell_halve_days"] - 1)
    users.update_rules(user, {"nutrition": {"deficit_eased_until": until.isoformat()}})
    return True


# --- the week -----------------------------------------------------------------------------------------------------

def weekly_step(weights: list[dict], today: date) -> int:
    """+step (deepen), -step (ease) or 0 from their weights (oldest first, {"day", "kg"}). Pure."""
    w = settings()["weekly"]
    if len(weights) < 2:
        return 0
    last = weights[-1]
    week_ago = [x for x in weights if x["day"] <= last["day"] - timedelta(days=6)]
    if week_ago:
        before = week_ago[-1]
        days = (last["day"] - before["day"]).days or 7
        lost_pct = (before["kg"] - last["kg"]) / before["kg"] * 100 * 7 / days
        if lost_pct > w["fast_loss_pct"]:
            return -w["step_kcal"]
    stall = [x for x in weights if x["day"] <= last["day"] - timedelta(days=7 * w["stall_weeks"] - 1)]
    if stall and last["kg"] >= stall[-1]["kg"]:
        return w["step_kcal"]
    return 0


def weekly_check(user, today: date) -> str | None:
    """Once a week, from their saved weights: the deficit eased or deepened by a step (saved in their rules), and the
    line for their next day plan. None when nothing changed."""
    from core import db, users
    goal = goal_of(user)
    if not goal:
        return None
    nutrition = user.goals().get("nutrition") or {}
    monday = today - timedelta(days=today.weekday())
    if nutrition.get("deficit_checked") == monday.isoformat():
        return None
    users.update_rules(user, {"nutrition": {"deficit_checked": monday.isoformat()}})
    step = weekly_step(db.body_weights(user.id, today - timedelta(days=7 * settings()["weekly"]["stall_weeks"] + 7)),
                       today)
    if not step:
        return None
    users.update_rules(user, {"nutrition": {"deficit_adjust_kcal": int(nutrition.get("deficit_adjust_kcal") or 0)
                                            + step}})
    said = ("You lost over 1% of your weight last week, so I eased your calorie deficit by 100 kcal a day to keep "
            "your energy up." if step < 0 else
            "Your weight has held steady for 3 weeks, so your calorie deficit goes up by 100 kcal a day, within your "
            "cap.")
    users.update_rules(user, {"range_note": {"text": said, "day": today.isoformat()}})
    return said


def weight_due(user, today: date) -> bool:
    """The weekly weight question is due: on the configured weekday, with no weight saved in the last 6 days."""
    from core import db
    w = settings()["weekly"]
    if not goal_of(user) or today.strftime("%A").lower() != w["ask_weekday"]:
        return False
    return not db.body_weights(user.id, today - timedelta(days=6))


# --- onboarding -------------------------------------------------------------------------------------------------

def body_inputs(user, body: dict) -> dict:
    """Weight, height, age and sex for the math: their device's, else what they told us (rules `body`, the saved
    weight)."""
    from core import memory
    told = user.goals().get("body") or {}
    return {"weight_kg": body.get("weight_kg") or memory.body_weight(user) or told.get("weight_kg"),
            "height_cm": body.get("height_cm") or told.get("height_cm"),
            "age": body.get("age") or told.get("age"), "sex": body.get("sex") or told.get("sex")}


def review_line(user, a: dict, body: dict) -> str | None:
    """The review's one line about their food targets for Lose fat or Lean and toned, numbers from code."""
    from modules.nutrition.targets import daily_targets, nutrition_settings
    goal = a.get("strength_goal")
    if goal not in GOALS:
        return None
    conf = settings()["goals"][goal]
    found = daily_targets(body_inputs(user, body), nutrition_settings(user, None))
    if not found["targets"]:
        return settings()["no_inputs_line"]
    return (f"{conf['words'][:1].upper() + conf['words'][1:]}, I've set you about {found['inputs']['deficit_kcal']} "
            f"kcal a day under maintenance, with protein at {conf['protein_g_per_kg']:g} g per kg to keep your "
            f"muscle.")


def read_inputs(text: str) -> dict:
    """"150 lb, 5'6, 34, female" / "68 kg 170 cm 34 m": only what they said, converted to kg and cm."""
    out = {}
    m = re.search(r"(\d{2,3}(?:\.\d)?)\s*(kg|kgs|kilos?|lb|lbs|pounds?)\b", text, re.I)
    if m:
        n = float(m.group(1))
        out["weight_kg"] = round(n if m.group(2).lower().startswith("k") else n / 2.20462, 1)
    m = re.search(r"\b([4-7])\s*(?:'|ft|feet|foot)\s*(\d{1,2})?\s*(?:\"|in|inches)?", text, re.I)
    if m:
        out["height_cm"] = round((int(m.group(1)) * 12 + int(m.group(2) or 0)) * 2.54, 1)
    m = re.search(r"\b(1\d{2}|2[0-2]\d)\s*cm\b", text, re.I) or re.search(r"\b(1\.\d{1,2})\s*m\b", text, re.I)
    if m:
        v = float(m.group(1))
        out["height_cm"] = round(v * 100 if v < 3 else v, 1)
    rest = re.sub(r"\d{2,3}(?:\.\d)?\s*(kg|kgs|kilos?|lb|lbs|pounds?)\b|\b[4-7]\s*(?:'|ft|feet|foot)\s*\d{0,2}\s*"
                  r"(?:\"|in|inches)?|\b\d{3}\s*cm\b|\b1\.\d{1,2}\s*m\b", " ", text, flags=re.I)
    m = re.search(r"\b(1[3-9]|[2-8]\d)\b(?:\s*(?:y|yo|yrs?|years?)(?:\s*old)?)?", rest, re.I)
    if m:
        out["age"] = int(m.group(1))
    if re.search(r"\b(female|woman)\b|(?<![\w'’])f\b", text, re.I):         # "f" alone, never the m in "I'm"
        out["sex"] = "female"
    elif re.search(r"\b(male|man)\b|(?<![\w'’])m\b", text, re.I):
        out["sex"] = "male"
    return out
