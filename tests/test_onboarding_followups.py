"""Onboarding v3 follow-ups (2026-12-05): Hybrid spare days back to runs, a race kept close with the long run first,
one count of time to the race. (Told history: tests/test_onboarding_review.py; goals in their own words and the
chat window: their own files.)"""
import itertools
from datetime import date, timedelta

import pytest

from core import onboarding, onboarding_review as review
from modules.goals import profile as profiles, steady
from modules.goals.service import best_plan
from programs import library
from programs.profile import Profile

T = library.load("half_marathon")
START = date(2026, 12, 7)
HISTORIES = {"zero": {"run": {"weekly": [0, 0, 0], "longest_30d": 0}},
             "real": {"run": {"weekly": [16, 17, 16], "longest_30d": 8}},
             "one_lift": {"run": {"weekly": [10, 10, 10], "longest_30d": 5},
                          "strength": {"weekly": [0, 60, 0], "longest_30d": 60}}}
HYBRID = list(itertools.product([3, 4, 5, 6], [2, 3], [30, 45, 60], sorted(HISTORIES)))


def _hybrid(run_days, lift_days, minutes, history):
    a = {"persona": "both", "run_days": run_days, "lift_days": lift_days, "weekly_km": 0.0, "focus": "consistent"}
    floored = profiles.new_runner_floor(T, history, profiles.no_runs(history.get("run")))
    days = min(6, run_days + lift_days)
    p = Profile(days_per_week=days, anchor_weekday=6, minutes_per_session=minutes, easy_pace=7.5, race_pace=7.5,
                history=floored)
    best = best_plan(steady.template(a, floored), p, START, None, steady.lifts_wanted(a), {})
    return a, days, best["plan"]


@pytest.mark.parametrize("run_days, lift_days, minutes, history", HYBRID)
def test_hybrid_spare_days_go_back_to_runs_and_the_review_counts_the_plan(run_days, lift_days, minutes, history):
    a, asked, plan = _hybrid(run_days, lift_days, minutes, HISTORIES[history])
    assert plan is not None and plan["errors"] == []
    off = {x["week"]: x for x in plan["spare_off"]}
    for w in sorted({d["week"] for d in plan["days"]}):
        used = sum(1 for d in plan["days"] if d["week"] == w and d["sessions"])
        assert used == asked or (used < asked and w in off), (w, used, asked, off)    # every day used, or said why
    facts = review.plan_facts(T, plan["days"], None)
    usual = [x for d in plan["days"] for x in d["sessions"]
             if d["week"] == min(d2["week"] for d2 in plan["days"] if d2["phase"] == "base")] \
        if any(d["phase"] == "base" for d in plan["days"]) else None
    if usual is not None:
        assert facts["runs"] == sum(1 for x in usual if x["discipline"] == "run")
        assert facts["lifts"] == sum(1 for x in usual if x["discipline"] == "strength")
    for line in onboarding._fewer_than_asked({**a, "persona": "both"}, facts):
        if "lift" in line:
            assert f"with {facts['lifts']} lift" in line                      # the plan's lifts, never their ask


def test_six_days_hybrid_gives_four_runs_and_two_lifts():
    """The live case: 6 run days and 2 lift days, about 10 mi a week: 4 runs + 2 lifts, no empty day."""
    a = {"persona": "both", "run_days": 6, "lift_days": 2, "weekly_km": 16.1, "focus": "consistent"}
    history = {"run": {"weekly": [16.1] * 3, "longest_30d": 8.0}}
    p = Profile(days_per_week=6, anchor_weekday=6, minutes_per_session=45, easy_pace=7.5, race_pace=7.5,
                history=history)
    plan = best_plan(steady.template(a, history), p, START, None, steady.lifts_wanted(a), {})["plan"]
    for w in (2, 3):
        these = [x for d in plan["days"] if d["week"] == w for x in d["sessions"]]
        assert sum(1 for x in these if x["discipline"] == "run") == 4
        assert sum(1 for x in these if x["discipline"] == "strength") == 2


# --- finish strong: the long run first, run-walk said from week 1 -------------------------------------------------

@pytest.mark.parametrize("history, weeks", list(itertools.product(["zero", "real"], [6, 8, 10, 12, 14])))
def test_finish_strong_grows_the_long_run_before_the_weekly_miles(history, weeks):
    weeks_ = steady.race_weeks({"days_per_week": 4}, HISTORIES[history], weeks, 21.1)
    training = weeks_[:-1]
    longs = [max(s.amount for s in w.sessions if s.type == "long") for w in training]
    totals = [sum(s.amount for s in w.sessions if s.discipline == "run") for w in training]
    assert longs.index(max(longs)) <= totals.index(max(totals))          # race-ready long run first
    for w in training:
        assert all(s.amount <= steady.MID_MAX_KM for s in w.sessions if s.type == "easy")   # midweek short and easy
    for before, after in zip(totals, totals[1:]):
        assert after <= before * 1.25 + 0.05
    race = date(2027, 3, 7)
    floored = profiles.new_runner_floor(T, HISTORIES[history], history == "zero")
    p = Profile(days_per_week=4, anchor_weekday=6, minutes_per_session=None, easy_pace=7.5, race_pace=7.5,
                history=floored)
    t = steady.race_template({"days_per_week": 4}, floored, weeks)
    start = race - timedelta(days=7 * weeks - 1)
    assert best_plan(t, p, start, race, {}, {})["plan"] is not None


def test_run_walk_is_for_newer_runners_and_named_with_its_intervals():
    assert steady.run_walk_for(0, True) == {"run": 4, "walk": 1}
    assert steady.run_walk_for(6, False) == {"run": 4, "walk": 1}
    assert steady.run_walk_for(15, False) is None
    from modules.goals import content
    c = content.session_content(T, {"discipline": "run", "type": "easy", "amount": 3.0}, START,
                                Profile(days_per_week=4, anchor_weekday=6, minutes_per_session=None, easy_pace=7.5,
                                        race_pace=7.5, history={}), None, run_walk={"run": 4, "walk": 1})
    assert c["effort"].endswith("run 4 min, walk 1 min, repeated")
    f = {"kind": "program", "shaped": "", "event": date(2027, 2, 20), "race_time": "11 weeks", "training_days": 30,
         "runs": 30, "long": 10, "strength": 0, "weekly": [], "run_walk": "run 4 min, walk 1 min, repeated"}
    text = onboarding.plan_text(f, review=True)
    assert "Runs are run-walk from the start: run 4 min, walk 1 min, repeated." in text
    assert text.index("run-walk") < text.index(onboarding.BLOCK)


# --- one count for time to the race ------------------------------------------------------------------------------

def _days(start: date, anchor1: date, weeks: int):
    out, d = [], start
    end = anchor1 + timedelta(days=7 * (weeks - 1))
    while d <= end:
        n = 1 if d <= anchor1 else (d - anchor1 - timedelta(days=1)).days // 7 + 2
        out.append({"date": d, "week": n, "anchor": (d - anchor1).days % 7 == 0 and d >= anchor1,
                    "sessions": [{"discipline": "run"}] if d >= anchor1 - timedelta(days=6) else []})
        d += timedelta(days=1)
    return out


def test_time_to_the_race_is_one_count_and_says_a_short_first_week():
    race = date(2027, 2, 21)
    whole = _days(date(2026, 12, 14), date(2026, 12, 20), 10)
    assert review.race_time(whole, race)["words"] == "10 weeks"
    partial = _days(date(2026, 12, 10), date(2026, 12, 20), 10)
    assert review.race_time(partial, race)["words"] == "a short first week, then 10 full weeks"
    f = {"kind": "program", "shaped": "", "event": race, "race_time": "a short first week, then 10 full weeks",
         "training_days": 40, "runs": 40, "long": 10, "strength": 0, "weekly": []}
    text = onboarding.plan_text(f, review=True)
    assert "Race day is Sun Feb 21: a short first week, then 10 full weeks." in text       # tidied (commit A)
    assert "from now" not in text and "days" not in text.split("Race day")[1].split(".")[0]


def test_finish_strong_says_the_gap_and_offers_the_later_date():
    """Commit A, item 1: a kept date whose longest run is shorter than the race says so plainly, beside the later
    date."""
    assert onboarding.gap_line(4.6) == ("Your longest run before race day is about 4.6 mi; the race is 13.1 mi. "
                                        "Run-walk the whole race; finishing is the goal.")
    assert onboarding.gap_line(13.5) is None and onboarding.gap_line(None) is None
    f = {"kind": "program", "shaped": "", "event": date(2027, 2, 20), "race_time": "11 weeks away",
         "training_days": 29, "runs": 29, "long": 9, "strength": 0, "weekly": [], "gap": onboarding.gap_line(4.6),
         "later": date(2027, 4, 24)}
    text = onboarding.plan_text(f, review=True)
    gap = text.index("Your longest run before race day is about 4.6 mi")
    assert text.index("Or race on Apr 24, with the time to build up properly.") == text.index("\n", gap) + 1


def test_a_blocked_hybrid_day_is_an_optional_easy_session_not_an_empty_day():
    """Commit A, item 4: zero runs recorded, 6 run days + 2 lift days: a day the growth limit keeps free of a run
    holds an optional walk or mobility session (no run load, no training day), said in one line."""
    from modules.goals import generator
    a, asked, plan = _hybrid(6, 2, 45, HISTORIES["zero"])
    optional = [x for d in plan["days"] for x in d["sessions"] if x.get("optional")]
    assert optional and all(x["discipline"] == "cross" and 20 <= x["amount"] <= 30 for x in optional)
    for w in {d["week"] for d in plan["days"]}:
        used = [d for d in plan["days"] if d["week"] == w and d["sessions"]]
        assert len(used) <= asked and len(used) <= 6
    facts = review.plan_facts(T, plan["days"], None)
    lines = onboarding._fewer_than_asked({**a, "persona": "both"}, facts)
    if facts["optional_days"]:
        assert any(f"optional {generator.SPARE_EASY_MIN}-min walk or mobility session" in x for x in lines), lines
    assert all("plan's usual week" not in x for x in lines)


def test_run_walk_and_the_newer_runner_line_live_in_config_marked_ours():
    """Commit A, item 5: 4:1 is our choice, in config with an `ours:` label, and the code reads it from there."""
    from core.config import ROOT
    text = (ROOT / "config" / "finish_strong.yaml").read_text()
    head = text.split("run_walk:")[0].strip().splitlines()[-2]
    assert head.startswith("# ours") and "run_walk: {run_min: 4, walk_min: 1}" in text
    assert steady.RUN_WALK == {"run": 4, "walk": 1} and steady.NEWER_MI == onboarding.NEWER_MI == 10
