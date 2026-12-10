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


# --- live-like histories (onboarding v3, 2026-12-05) -------------------------------------------------------------
# The live onboarding failed where every swept profile passed: a wearable with no runs gives weeks of 0 (not an empty
# history), walks and hikes give cross-training minutes, and one 60-min lift in the weeks before made 2 lifts of 40 min
# "33% over". These are the histories a real wearable gives.
LIVE_LIKE = {
    "nothing": {},
    "zero_runs": {"run": {"weekly": [0, 0, 0], "longest_30d": 0}},
    "one_short_run_weeks_ago": {"run": {"weekly": [0, 0, 0], "longest_30d": 1.67}},
    "walks_and_hikes": {"cross": {"weekly": [76, 101, 64], "longest_30d": 116}},
    "one_lift": {"strength": {"weekly": [0, 60, 0], "longest_30d": 60}},
    "a_run_a_week": {"run": {"weekly": [5.0, 4.8, 5.2], "longest_30d": 5.2}},
    "lifter_no_runs": {"strength": {"weekly": [90, 120, 90], "longest_30d": 60}},
    "everything_small": {"run": {"weekly": [0, 3.2, 0], "longest_30d": 3.2}, "cross": {"weekly": [40, 0, 30],
                         "longest_30d": 40}, "strength": {"weekly": [30, 0, 0], "longest_30d": 30}},
}
STEADY = [("fit", "consistent"), ("fit", "faster"), ("fit", "longer"), ("both", "consistent"), ("both", "faster"),
          ("strength", "yes"), ("strength", "no"), ("new", None)]
LIVE_PROFILES = list(itertools.product(STEADY, sorted(LIVE_LIKE), [3, 4, 5, 6], [None, 45], [None, 0.0]))


def test_there_are_1024_live_like_profiles():
    assert len(LIVE_PROFILES) == 1024


def _steady_plan(kind, extra, history, days, minutes, weekly_km, start=START):
    from modules.goals import profile as profiles, steady
    a = {"persona": kind, "run_days": days if kind in ("fit", "both") else None, "weekly_km": weekly_km,
         "focus": extra if kind in ("fit", "both") else None, "long_cap_km": 16.0,
         "lift_days": days if kind == "strength" else None, "easy_runs": extra if kind == "strength" else None,
         "days_per_week": days}
    lifts = 2 if kind == "both" else 0
    total = min(6, days + lifts if kind in ("fit", "both") else days + (2 if extra == "yes" else 0)
                if kind == "strength" else days)
    floored = profiles.new_runner_floor(T, history, profiles.no_runs(history.get("run")))   # as onboarding does
    p = Profile(days_per_week=total, anchor_weekday=6, minutes_per_session=minutes, easy_pace=7.5, race_pace=7.5,
                history=floored)
    return best_plan(steady.template(a, floored), p, start, None, steady.lifts_wanted(a), {})


@pytest.mark.parametrize("persona, history, days, minutes, weekly_km", LIVE_PROFILES)
def test_live_like_histories_always_give_a_plan(persona, history, days, minutes, weekly_km):
    kind, extra = persona
    best = _steady_plan(kind, extra, LIVE_LIKE[history], days, minutes, weekly_km)
    assert best["plan"] is not None and best["plan"]["errors"] == [], best["first"]
    for x in (x for d in best["plan"]["days"] for x in d["sessions"] if x["discipline"] == "strength"):
        assert x["amount"] >= 30                                            # a trimmed lift is never under 30 min


def test_my_exact_live_case_gives_a_gentle_plan():
    """User 1 on 2026-12-04: Both (run + lift), 6 run days, "0 mi", no session length, a Sunday long run, and the
    history their Oura data gave (no runs in 3 weeks, one 1.67 km run, hikes, one 60-min lift)."""
    from modules.goals import profile as profiles, steady
    history = {"run": {"weekly": [0, 0, 0], "longest_30d": 1.67},
               "cross": {"weekly": [76, 101, 64], "longest_30d": 116},
               "strength": {"weekly": [0, 60, 0], "longest_30d": 60}}
    a = {"persona": "both", "run_days": 6, "weekly_km": 0.0, "days_per_week": 6, "level": "regular",
         "long_session_day": "sunday", "equipment": "gym"}
    floored = profiles.new_runner_floor(T, history, True)                 # no runs lately: level "new"
    p = Profile(days_per_week=6, anchor_weekday=6, minutes_per_session=None, easy_pace=7.78, race_pace=7.78,
                history=floored)
    best = best_plan(steady.template(a, floored), p, date(2026, 12, 5), None, steady.lifts_wanted(a), {})
    assert best["plan"] is not None and best["plan"]["errors"] == [], best["first"]
    first = [x for d in best["plan"]["days"] if d["week"] == 1 for x in d["sessions"]]
    runs = [x for x in first if x["discipline"] == "run"]
    lifts = [x for x in first if x["discipline"] == "strength"]
    assert sum(x["amount"] for x in runs) <= 4.8 * 1.25 + 0.05               # from about a mile at a time
    assert len(lifts) == 2 and sum(x["amount"] for x in lifts) <= 60 * 1.25 + 0.05     # 2 lifts, within 25%


def test_no_runs_lately_means_a_new_runner_start():
    from modules.goals import profile as profiles
    zeros = {"run": {"weekly": [0, 0, 0], "longest_30d": 0}}
    assert profiles.new_runner_floor(T, zeros)["run"] == {"weekly": [4.8], "longest_30d": 1.6}   # a device: no runs
    assert profiles.new_runner_floor(T, {}, new=True)["run"] == {"weekly": [4.8], "longest_30d": 1.6}
    assert profiles.new_runner_floor(T, {}) == {}                 # no device and their word that they run: as before
    kept = {"run": {"weekly": [5.0, 4.8, 5.2], "longest_30d": 5.2}}
    assert profiles.new_runner_floor(T, kept, new=True) == kept              # real runs stay as they are


# --- what they tap when no runs are recorded (2026-12-09) --------------------------------------------------------
# Every pair of the two running questions' buttons. "10–20 mi" a week with "10+ mi" gave a Hybrid plan with no runs at
# all (the told long run took the whole week), and "20+ mi" with a short longest run passed no check.
MILE = 1.609344
TAPPED = list(itertools.product([("fit", "consistent"), ("fit", "faster"), ("fit", "longer"), ("fit", "stronger"),
                                 ("both", "consistent"), ("new", None)],
                                [3, 5, 10, 20], [2, 3, 6, 10], [3, 4, 5, 6], [30, 45, 60]))


def test_there_are_1152_tapped_profiles():
    assert len(TAPPED) == 1152


@pytest.mark.parametrize("persona, weekly_mi, long_mi, days, minutes", TAPPED)
def test_every_pair_of_running_buttons_gives_a_plan_with_runs_every_week(persona, weekly_mi, long_mi, days, minutes):
    from modules.goals import steady
    kind, focus = persona
    week, longest = weekly_mi * MILE, long_mi * MILE
    history = {"run": {"weekly": [week] * 3, "longest_30d": longest}}
    lifts = 2 if kind == "both" or focus == "stronger" else 0
    a = {"persona": kind, "run_days": days, "weekly_km": week, "focus": focus, "long_cap_km": 16.0, "lift_days": lifts,
         "days_per_week": min(6, days + lifts), "told_weekly_km": week, "told_long_km": longest}
    p = Profile(days_per_week=min(6, days + lifts), anchor_weekday=6, minutes_per_session=minutes, easy_pace=6.5,
                race_pace=6.0, history=history)
    best = best_plan(steady.template(a, history), p, START, None, steady.lifts_wanted(a), {})
    assert best["plan"] is not None and best["plan"]["errors"] == [], best["first"]
    by_week = {}
    for d in best["plan"]["days"]:
        by_week.setdefault(d["week"], []).extend(x for x in d["sessions"] if x["discipline"] == "run")
    assert all(by_week.values()), {w: len(x) for w, x in by_week.items()}
    for runs in by_week.values():
        total, top = sum(x["amount"] for x in runs), max(x["amount"] for x in runs)
        assert top <= longest * 1.25 ** len(by_week) + 0.1 and (len(runs) == 1 or top < total)
