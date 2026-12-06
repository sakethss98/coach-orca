"""Onboarding v3, part E (2026-12-05): food targets for Get stronger's Lose fat and Lean and toned, from
config/fat_loss.yaml (sources there). Code does the math: the cap, the BMR floor, half on hard days, none when sick,
halved after dizziness, a step a week from their weights, and the inputs asked once when nothing gives them."""
from datetime import date, datetime, timedelta

import pytest

from core import db, memory, onboarding, reply_rules, users
from modules.nutrition import deficit, targets
from tests.conftest import needs_fixtures
from tests.test_onboarding import labels
from tests.test_replay import at, coach  # noqa: F401  (fixture)

BODY = {"age": 34, "weight_kg": 68.0, "height_cm": 168.0, "sex": "female"}


def _goal(user, goal="lose_fat"):
    users.update_rules(user, {"nutrition": {"goal_deficit": goal}})
    return users.get(user.id)


@pytest.mark.parametrize("goal, maintenance, cut", [("lose_fat", 2000, 400), ("lose_fat", 3000, 500),
                                                    ("lean", 2000, 200), ("lean", 3000, 250)])
def test_the_share_and_the_cap(goal, maintenance, cut):
    assert deficit.clamp(goal, maintenance, 0) == cut


def test_steps_stay_within_the_cap_and_never_under_half_the_start():
    assert deficit.clamp("lose_fat", 2000, 300) == 400          # the cap for 2000 kcal: 20% = 400
    assert deficit.clamp("lose_fat", 2000, -300) == 200         # half of the 400 it started at


def test_targets_use_the_deficit_and_2_g_per_kg_never_under_bmr(user):
    user = _goal(user)
    found = targets.daily_targets(BODY, targets.nutrition_settings(user, None))
    bmr, cut = found["inputs"]["bmr"], found["inputs"]["deficit_kcal"]
    assert found["targets"]["protein_g"] == round(68 * 2.0)
    assert found["targets"]["calories"] >= bmr and 0 < cut <= 500


def test_a_sick_day_has_no_deficit_and_a_hard_day_half(user, monkeypatch):
    user = _goal(user)
    day = at(9).date()
    full = targets.daily_targets(BODY, targets.nutrition_settings(user, day))["inputs"]["deficit_kcal"]
    monkeypatch.setattr(deficit, "hard_day", lambda u, d: True)
    half = targets.daily_targets(BODY, targets.nutrition_settings(user, day))["inputs"]["deficit_kcal"]
    assert half == pytest.approx(full / 2, abs=1)
    db.set_day_adjust(user.id, day, "ill", {"type": "rest"}, at(9))
    assert targets.daily_targets(BODY, targets.nutrition_settings(user, day))["inputs"]["deficit_kcal"] == 0


def test_dizzy_on_a_deficit_halves_it_for_7_days_and_gets_the_medical_line(user):
    user = _goal(user)
    day = at(9).date()
    before = targets.daily_targets(BODY, targets.nutrition_settings(user, day))["inputs"]["deficit_kcal"]
    assert deficit.note_unwell(user, "felt a bit dizzy after my lift", day)
    user = users.get(user.id)
    for d in (day, day + timedelta(days=6)):
        assert targets.daily_targets(BODY, targets.nutrition_settings(user, d))["inputs"]["deficit_kcal"] == \
            pytest.approx(before / 2, abs=1)
    assert not deficit.eased(user, day + timedelta(days=7))
    assert reply_rules.mentions_illness("felt a bit dizzy after my lift")      # the medical line comes with it


def test_no_deficit_without_their_goal(user):
    assert not deficit.note_unwell(user, "dizzy", at(9).date())
    found = targets.daily_targets(BODY, targets.nutrition_settings(user, None))
    assert found["inputs"]["deficit_kcal"] == user.goals()["nutrition"]["deficit_kcal"]


def _w(*pairs):
    start = date(2026, 11, 1)
    return [{"day": start + timedelta(days=d), "kg": kg} for d, kg in pairs]


@pytest.mark.parametrize("weights, step", [
    (_w((0, 70.0), (7, 69.0)), -100),                     # 1.4% in a week: eased
    (_w((0, 70.0), (7, 69.6)), 0),                        # 0.6%: as it is
    (_w((0, 70.0), (7, 70.1), (14, 70.0), (21, 70.2)), 100),   # nothing lost in 3 weeks: deepened
    (_w((0, 70.0)), 0)])                                  # one weight: nothing to compare
def test_the_weekly_step(weights, step):
    assert deficit.weekly_step(weights, weights[-1]["day"]) == step


def test_a_saved_weight_runs_the_weekly_check_once_a_week(user, monkeypatch):
    user = _goal(user)
    today = datetime.now(user.tz).date()
    db.add_body_weight(user.id, today - timedelta(days=7), 70.0, "them")
    memory.save_body_weight(user, 69.0)                              # 1.4% down: eased, said in the next day plan
    rules = users.get(user.id).goals()
    assert rules["nutrition"]["deficit_adjust_kcal"] == -100 and "eased your calorie deficit" in \
        rules["range_note"]["text"]
    memory.save_body_weight(users.get(user.id), 68.0)                # the same week: no second step
    assert users.get(user.id).goals()["nutrition"]["deficit_adjust_kcal"] == -100


@pytest.mark.parametrize("text, found", [
    ("150 lb, 5'6, 34, female", {"weight_kg": 68.0, "height_cm": 167.6, "age": 34, "sex": "female"}),
    ("68 kg 170 cm 34 m", {"weight_kg": 68.0, "height_cm": 170.0, "age": 34, "sex": "male"}),
    ("I'm 29 and 5 ft 10", {"height_cm": 177.8, "age": 29}),
    ("skip", {})])
def test_reading_their_body_in_one_line(text, found):
    assert deficit.read_inputs(text) == found


# --- onboarding: the inputs asked once, the review's line ----------------------------------------------------------

@pytest.fixture
def no_device_body(monkeypatch):
    monkeypatch.setattr(onboarding, "_device_body", lambda user: {})


def _to_strength_goal(coach, phone):
    from tests.test_onboarding import newcomer
    person, _ = newcomer(coach, phone)
    coach.handle_text(person, "Get stronger", at(9, 1))
    coach.handle_text(person, "1–2", at(9, 2))
    return person, coach.handle_text(person, "Lose fat", at(9, 3))


@needs_fixtures
def test_lose_fat_with_nothing_to_compute_from_asks_once_then_the_review_says_the_deficit(coach, no_device_body):
    from core import places
    places.timezone_for = lambda z: "America/Chicago"
    person, asked = _to_strength_goal(coach, 1)
    assert asked.text == deficit.settings()["inputs_ask"] and labels(asked) == ["Skip"]       # no counter: a follow-up
    coach.handle_text(person, "150 lb, 5'6, 34, female", at(9, 4))
    assert users.get(person.id).goals()["body"] == {"height_cm": 167.6, "age": 34, "sex": "female"}
    assert memory.body_weight(users.get(person.id)) == 68.0
    reply = onboarding.plan_message(users.get(person.id), at(9, 30), use_fixtures=True)
    assert "To lose fat, I've set you about " in reply.text and "kcal a day under maintenance, with protein at 2 g " \
                                                              "per kg to keep your muscle." in reply.text
    from modules.goals import service
    assert service.answers(db.current_goal(person.id))["lift_days"] == 2        # 1 asked: dieting keeps 2 lifts


@needs_fixtures
def test_skipping_the_inputs_means_no_calorie_target_said_plainly(coach, no_device_body):
    from core import places
    places.timezone_for = lambda z: "America/Chicago"
    person, _ = _to_strength_goal(coach, 2)
    coach.handle_text(person, "Skip", at(9, 4))
    reply = onboarding.plan_message(users.get(person.id), at(9, 30), use_fixtures=True)
    assert deficit.settings()["no_inputs_line"] in reply.text


def test_the_weekly_weight_question_on_mondays_with_no_weight_lately(user):
    user = _goal(user)
    monday = date(2026, 12, 7)
    assert deficit.weight_due(user, monday) and not deficit.weight_due(user, monday + timedelta(days=1))
    db.add_body_weight(user.id, monday - timedelta(days=2), 68.0, "them")
    assert not deficit.weight_due(user, monday)
    assert "your weight" in deficit.settings()["weekly"]["ask"]       # so their answer is saved by code
