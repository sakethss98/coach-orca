"""Every profile gets a plan, or a one-tap fix the code checked works (2026-12-03 audit).

384 profiles: weekly history 0–55 km × 3–6 days a week × 30/45/60 min sessions × a Saturday or Sunday long run ×
hybrid (2 lifts a week asked for) or not. With no race date each must give a plan that passes every check. Against a
race 10 weeks out each must give a plan, or a later date (the earliest that fits) where a plan does.
"""
import dataclasses
import itertools
from datetime import date, timedelta

import pytest

from modules.goals.service import best_plan
from programs import library
from programs.profile import Profile

T = library.load("half_marathon")
START = date(2026, 12, 7)
HYBRID = {"base": 2, "build": 2, "peak": 2}
PROFILES = list(itertools.product([0, 8, 15, 22, 30, 38, 45, 55], [3, 4, 5, 6], [30, 45, 60], [5, 6], [False, True]))


def profile(weekly, days, minutes, anchor) -> Profile:
    history = {"run": {"weekly": [weekly] * 3, "longest_30d": round(weekly * 0.4, 1)}} if weekly else {}
    return Profile(days_per_week=days, anchor_weekday=anchor, minutes_per_session=minutes, easy_pace=6.5,
                   race_pace=6.0, history=history)


def test_there_are_384_profiles():
    assert len(PROFILES) == 384


@pytest.mark.parametrize("weekly, days, minutes, anchor, hybrid", PROFILES)
def test_no_race_date_always_gives_a_plan(weekly, days, minutes, anchor, hybrid):
    p = profile(weekly, days, minutes, anchor)
    best = best_plan(T, p, START, None, HYBRID if hybrid else {}, {})
    assert best["plan"] is not None and best["plan"]["errors"] == [], best["first"]
    days_ = best["plan"]["days"]
    for w in {d["week"] for d in days_}:                        # every week keeps a rest day
        assert sum(1 for d in days_ if d["week"] == w and d["sessions"]) <= 6


@pytest.mark.parametrize("weekly, days, minutes, anchor, hybrid", PROFILES[::3])
def test_a_race_10_weeks_out_gives_a_plan_or_an_earliest_date_that_works(weekly, days, minutes, anchor, hybrid):
    p = profile(weekly, days, minutes, anchor)
    race = START + timedelta(days=70 + (anchor - (START + timedelta(days=70)).weekday()) % 7)
    best = best_plan(T, p, START, race, HYBRID if hybrid else {}, {})
    if best["plan"] is not None:
        return
    a = best["first"]
    assert not a["feasible"] and a["earliest_event"], a                      # a later date, not a dead end
    later = best_plan(T, dataclasses.replace(p), START, a["earliest_event"], HYBRID if hybrid else {}, {})
    assert later["plan"] is not None, later["first"]                          # [Race on <date>] works


# --- every persona (2026-12-04): run to stay fit (each focus), run + lift, get stronger (with and without runs), new
PERSONAS = [("fit", "consistent"), ("fit", "faster"), ("fit", "longer"), ("fit", "stronger"), ("both", None),
            ("strength", "yes"), ("strength", "no"), ("new", None)]
PERSONA_PROFILES = list(itertools.product(PERSONAS, [0, 8, 15, 22, 30, 38, 45, 55], [3, 4, 5, 6], [30, 45, 60]))


def test_there_are_768_persona_profiles():
    assert len(PERSONA_PROFILES) == 768


@pytest.mark.parametrize("persona, weekly, days, minutes", PERSONA_PROFILES)
def test_every_persona_always_gives_a_plan(persona, weekly, days, minutes):
    from modules.goals import steady
    kind, extra = persona
    history = {"run": {"weekly": [weekly] * 3, "longest_30d": round(weekly * 0.4, 1)}} if weekly else {}
    a = {"persona": kind, "run_days": days if kind in ("fit", "both") else None, "weekly_km": 24.0,
         "focus": extra if kind == "fit" else None, "long_cap_km": 16.0,
         "lift_days": days if kind == "strength" else None, "easy_runs": extra if kind == "strength" else None,
         "days_per_week": days}
    lifts = 2 if kind == "both" or extra == "stronger" else 0
    total = min(6, days + lifts if kind in ("fit", "both") else days + (2 if extra == "yes" else 0)
                if kind == "strength" else days)
    p = Profile(days_per_week=total, anchor_weekday=6, minutes_per_session=minutes, easy_pace=6.5, race_pace=6.0,
                history=history)
    best = best_plan(steady.template(a, history), p, START, None, steady.lifts_wanted(a), {})
    assert best["plan"] is not None and best["plan"]["errors"] == [], best["first"]
    sessions = [x for d in best["plan"]["days"] for x in d["sessions"]]
    assert sessions and all(x["type"] != "race_test" for x in sessions)          # no race-effort sessions
    assert best["plan"]["days"][-1]["date"] > START + timedelta(days=7 * 7)       # weeks ahead, rolling
