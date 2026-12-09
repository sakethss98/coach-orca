"""Goals in their own words as a mix of building blocks (onboarding v3 follow-ups, 2026-12-05): curated mixes by
their words, a drafted one clamped by code, the week placed by the rules, steering by their words with [Undo], and
"why so much mobility?" from the stored why."""
import itertools
import re
from datetime import date, timedelta

import pytest

from core import db, onboarding, users
from modules.goals import mix, profile as profiles, service, steady
from modules.goals.service import best_plan
from programs import library
from programs.profile import Profile
from programs.validate import validate_plan
from tests.conftest import call, live, needs_fixtures, say
from tests.test_replay import Chat, at, coach  # noqa: F401  (coach is a fixture)

T = library.load("half_marathon")
START = date(2026, 12, 7)


@pytest.mark.parametrize("words, name", [("learn to surf", "surf_paddle"), ("I want to paddleboard", "surf_paddle"),
                                         ("general fitness", "general_fitness"), ("get fit again", "general_fitness"),
                                         ("rock climbing", None), ("run a half", None)])
def test_curated_mixes_are_matched_by_their_words(words, name):
    assert mix.match(words) == name


def test_every_curated_mix_has_a_why_and_a_source_and_stays_in_its_clamps():
    for name in mix.config()["mixes"]:
        m = mix.curated(name)
        assert m["why"] and m["source"] and not m["drafted"]
        for block, w in m["weights"].items():
            low, high = mix.blocks()[block]["clamp"]
            assert low <= w <= high


def test_a_drafted_mix_is_clamped_and_credits_no_source():
    m = mix.drafted({"run": 9, "conditioning": 7, "mobility": -2, "juggling": 3}, "rock climbing")
    assert m["weights"]["run"] == 4 and m["weights"]["conditioning"] == 2 and m["weights"]["mobility"] == 0
    assert "juggling" not in m["weights"] and m["source"] is None and m["drafted"]
    assert mix.why(m).startswith("It's a starting mix for your goal: \u201crock climbing\u201d.")
    assert any(mix.drafted({}, "x")["weights"].values())                       # never an empty week


@pytest.mark.parametrize("days", range(1, 7))
def test_counts_use_every_day_and_keep_hard_sessions_in_check(days):
    for name in mix.config()["mixes"]:
        n_of = mix.counts(mix.curated(name)["weights"], days)
        assert sum(n_of.values()) == days
        assert n_of.get("conditioning", 0) + (1 if n_of.get("run", 0) >= 2 else 0) <= 2


MIX_PROFILES = list(itertools.product(["general_fitness", "surf_paddle", "drafted"], range(2, 7), [None, 30, 45],
                                      ["zero", "real"]))


@pytest.mark.parametrize("name, days, minutes, history", MIX_PROFILES)
def test_every_mix_gives_a_plan_that_passes_every_check(name, days, minutes, history):
    m = mix.curated(name) if name != "drafted" else mix.drafted({"strength_full": 2, "strength_upper": 2, "core": 1,
                                                                "mobility": 2, "conditioning": 1}, "rock climbing")
    hist = {"run": {"weekly": [0, 0, 0], "longest_30d": 0}} if history == "zero" else \
        {"run": {"weekly": [20, 20, 20], "longest_30d": 8}}
    a = {"persona": "mix", "mix": m, "days_per_week": days, "minutes_per_session": minutes}
    floored = profiles.new_runner_floor(T, hist, profiles.no_runs(hist.get("run")))
    p = Profile(days_per_week=days, anchor_weekday=6, minutes_per_session=minutes, easy_pace=7.5, race_pace=7.5,
                history=floored)
    plan = best_plan(steady.template(a, floored), p, START, None, {}, {})["plan"]
    assert plan is not None and plan["errors"] == []
    base = [d for d in plan["days"] if d["phase"] == "base"]
    first = min(d["week"] for d in base)
    assert sum(1 for d in base if d["week"] == first and d["sessions"]) == days     # every day they gave us


@pytest.mark.parametrize("text, moves", [
    ("more flexibility, less running", [("mobility", 1), ("run", -1)]),
    ("less running and more core", [("run", -1), ("core", 1)]),
    ("I want a surfer's physique", [("strength_full", 1)]),
    ("how are you", [])])
def test_their_words_steer_the_mix(text, moves):
    assert mix.read_steer(text) == moves


def test_steering_moves_whole_sessions_inside_the_clamps():
    w = mix.curated("surf_paddle")["weights"]
    after, done = mix.steer(w, mix.read_steer("more flexibility, less running"), 4)
    assert done == [("run", -1), ("mobility", 1)]
    assert mix.counts(after, 4).get("mobility") == 2 and "run" not in mix.counts(after, 4)
    top = {**w, "mobility": 3}
    _, nothing = mix.steer(top, [("mobility", 1)], 2)
    assert nothing == [] or mix.counts(_, 2)["mobility"] > mix.counts(top, 2).get("mobility", 0)


def test_session_content_for_the_new_blocks_lists_movements():
    from modules.goals import content
    t = steady.template({"persona": "mix", "mix": mix.curated("surf_paddle"), "days_per_week": 4}, {})
    p = Profile(days_per_week=4, anchor_weekday=6, minutes_per_session=45, easy_pace=7.5, race_pace=7.5, history={})
    for discipline, type_ in (("mobility", "mobility"), ("mobility", "core"), ("conditioning", "intervals")):
        c = content.session_content(t, {"discipline": discipline, "type": type_, "amount": 30.0}, START, p, None)
        assert c["kind"] == "routine" and 4 <= len(c["exercises"]) <= 6
        assert "```" in content.text(c)
    full = content.session_content(t, {"discipline": "strength", "type": "full", "amount": 40.0}, START, p, "gym")
    assert full["split"] == "full_body"


# --- onboarding and chat ---------------------------------------------------------------------------------------

SHARED = {"equipment": "gym", "zip": "75035", "work": "mon-fri 09:00-17:00", "wake_time": "06:30", "bedtime": "22:30",
          "preferred_time": "morning", "limits": "none", "devices": ["none"], "consent": True, "time_zone":
          "America/Chicago"}


def _onboard(person, now, goal_words, days="3-4", minutes=45):
    db.set_onboarding(person.id, onboarding.ASKING, now)
    db.set_profile(person.id, "goal_text", goal_words, "code", now)
    onboarding.save(person, "persona", onboarding.persona_of(goal_words) or "other", now)
    if onboarding.persona_of(goal_words) is None:
        onboarding.save(person, "goal_more", "climb harder routes without my forearms giving out", now)
    for key, value in {"days_per_week": days, "minutes_per_session": minutes, **SHARED}.items():
        onboarding.save(person, key, value, now)
    return onboarding.plan_message(person, now, use_fixtures=True)


@needs_fixtures
def test_learn_to_surf_gets_the_surf_mix_not_a_running_plan(temp_db, empty_calendar, coach):
    person = users.get(db.add_user("9301", "Surfer"))
    reply = _onboard(person, at(9), "learn to surf")
    assert onboarding.LOOKS_RIGHT in [b.label for b in reply.buttons]
    assert "Paddling is about half of a surf session (Mendez-Villanueva & Bishop, 2005); the mix is ours." in reply.text
    assert "Based on" not in reply.text
    goal = db.current_goal(person.id)
    m = service.answers(goal)["mix"]
    assert m["name"] == "surf_paddle"
    days, _, _ = service.planned_days(person, goal, at(9).date(), at(9), True)
    kinds = {x["discipline"] for d in days for x in d["sessions"]}
    assert {"strength", "mobility"} <= kinds and "Your week: " in reply.text


@needs_fixtures
def test_a_goal_with_no_curated_mix_gets_a_drafted_one_said_as_a_starting_mix(temp_db, empty_calendar, coach,
                                                                               monkeypatch):
    monkeypatch.setattr(onboarding, "_draft_weights", lambda user, words: {"strength_upper": 3, "core": 2,
                                                                          "mobility": 2, "run": 0})
    person = users.get(db.add_user("9302", "Climber"))
    reply = _onboard(person, at(9), "rock climbing")
    m = service.answers(db.current_goal(person.id))["mix"]
    assert m["drafted"] and m["source"] is None and m["weights"]["strength_upper"] == 3
    # their first-person words are quoted, never pasted into our sentence ("…my forearms…" read as ours)
    quoted = "\u201cclimb harder routes without my forearms giving out\u201d"
    assert f"It's a starting mix for your goal: {quoted}." in reply.text and "Based on" not in reply.text
    assert f"Your goal, in your words: {quoted}." in reply.text
    assert not re.search(r"(?<!\u201c)climb harder routes without my forearms(?![^\u201d]*\u201d)", reply.text)


@needs_fixtures
def test_a_failed_draft_still_gives_a_plan(temp_db, empty_calendar, coach, monkeypatch):
    def down(user, words):
        raise RuntimeError("provider down")
    monkeypatch.setattr(onboarding, "_draft_weights", down)
    person = users.get(db.add_user("9303", "Climber"))
    reply = _onboard(person, at(9), "rock climbing")
    assert onboarding.LOOKS_RIGHT in [b.label for b in reply.buttons]


@pytest.fixture
def surf_plan(temp_db, empty_calendar, coach):
    from modules.goals import service as svc
    person = users.get(db.add_user("9304", "Surfer"))
    _onboard(person, at(9), "learn to surf", days="4-5")
    goal = db.current_goal(person.id)
    svc.activate(person, goal, at(9).date(), at(9), True)
    db.set_onboarding(person.id, onboarding.DONE, at(9))
    return person, db.get_goal(goal["id"])


@needs_fixtures
def test_more_flexibility_less_running_rebuilds_the_days_with_undo(coach, chat_model, surf_plan):
    person, goal = surf_plan
    before = db.program_days(goal["id"])
    chat = Chat(coach, person, chat_model)
    done = chat.send("more flexibility, less running", 9, 0, [call("adjust_mix"), say("")])
    assert done.startswith("Done: less running and more mobility and flexibility. Your week: ")
    assert chat.buttons == ["Undo"]
    after = db.program_days(goal["id"])
    coming = [x for d in after if d["date"] > at(9).date() + timedelta(days=7) for x in d["sessions"]]
    assert not any(x["discipline"] == "run" for x in coming)
    t = service.template_of(db.get_goal(goal["id"]))
    p, _ = service.profile_for(person, db.get_goal(goal["id"]), t, after[0]["date"], at(9), True)
    assert validate_plan(after, p, t, goal["variant"]) == []
    chat.send("undo that plan change", 9, 5, [call("undo_plan_change"), say("")])
    assert db.program_days(goal["id"]) == before
    assert service.answers(db.get_goal(goal["id"]))["mix"]["weights"]["run"] == 1


@needs_fixtures
def test_why_so_much_mobility_is_answered_from_the_stored_why(coach, chat_model, surf_plan):
    person, _ = surf_plan
    chat = Chat(coach, person, chat_model)
    said = chat.send("why so much mobility?", 9, 0, [call("mix_why"), say("")])
    assert said.startswith("Paddling is about half of a surf session (Mendez-Villanueva & Bishop, 2005); the mix is "
                           "ours. Upper-body endurance")


@needs_fixtures
def test_a_look_in_their_words_steers_toward_strength_and_nothing_else_changes(coach, chat_model, surf_plan):
    person, goal = surf_plan
    chat = Chat(coach, person, chat_model)
    said = chat.send("I want a surfer's physique", 9, 0, [call("adjust_mix"), say("")])
    assert said.startswith("Done: more full-body strength. Your week: ")
    weights = service.answers(db.get_goal(goal["id"]))["mix"]["weights"]
    assert weights["strength_full"] == 1 and weights["mobility"] == mix.curated("surf_paddle")["weights"]["mobility"]
    unread = Chat(coach, person, chat_model).send("change up my plan a bit", 9, 5, [call("adjust_mix"), say("Which part: more or less of something?")])
    assert service.answers(db.get_goal(goal["id"]))["mix"]["weights"] == weights and "Done" not in unread


@live
@needs_fixtures
def test_live_fp1_33_their_words_steer_the_mix(coach, surf_plan):
    person, goal = surf_plan
    chat = Chat(coach, person)
    done = chat.send("more flexibility, less running", 9, 0)
    why = chat.send("why so much mobility?", 9, 2)
    chat.print("FP1-33: their words steer the mix")
    assert done.startswith("Done: less running and more mobility and flexibility. Your week: "), done
    assert "Paddling is about half of a surf session" in why, why


def test_words_that_change_nothing_say_why():
    """Rock climbing's drafted mix has no running and mobility at its most for 4 days: said plainly (Commit A)."""
    w = mix.clamp({"strength_upper": 3, "strength_full": 2, "mobility": 3, "conditioning": 1, "core": 1})
    moves = mix.read_steer("more flexibility, less running")
    after, done = mix.steer(w, moves, 4)
    assert done == []
    assert mix.not_moved(w, moves, 4) == ("Your plan has no running, and mobility and flexibility is already as much "
                                          "as your 4 days hold, so nothing changed.")
