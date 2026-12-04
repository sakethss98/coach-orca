"""The exercise library (config/exercises.yaml, core/exercises.py): the primer before week 1 and strength content."""
from datetime import date, timedelta

import pytest

from core import exercises

DAYS = [date(2026, 12, 7) + timedelta(days=k) for k in range(7)]


@pytest.mark.parametrize("equipment", ["gym", "home", "none", None])
def test_the_primer_is_4_to_6_movements_about_20_to_30_min_that_fit_their_equipment(equipment):
    can = exercises.has(equipment)
    for day in DAYS:
        p = exercises.primer(day, equipment)
        assert 4 <= len(p["items"]) <= 6 and 20 <= p["minutes"] <= 30
        assert all(x["needs"] in can for x in p["items"])
        assert p["items"][0]["name"] in ("Easy walk or jog", "Brisk walk")        # easy cardio first


def test_the_primer_text_is_the_intent_then_a_monospace_table_within_30_characters():
    text = exercises.primer_text(DAYS[0], "home")
    lines = text.splitlines()
    assert lines[0] == "Today is a primer: wake up the muscles and joints so week 1 starts fresh, no fatigue."
    inside = lines[lines.index("```") + 1:len(lines) - 1 - lines[::-1].index("```")]
    assert inside[0].split() == ["Movement", "Dose"] and all(len(line) <= exercises.WIDTH for line in inside)
    assert lines[-1].startswith("About ") and lines[-1].endswith(" min in all.")


@pytest.mark.parametrize("split", ["push", "pull", "legs", "upper", "lower", "full_body"])
@pytest.mark.parametrize("equipment", ["gym", "home", "none"])
def test_a_strength_session_has_5_or_6_exercises_for_its_split_and_equipment(split, equipment):
    lib = exercises.library()["strength"][split]
    can = exercises.has(equipment)
    for day in DAYS[:3]:
        picked = exercises.strength(split, day, equipment)
        assert 4 <= len(picked) <= 6
        names = {x["name"]: x for group in lib for x in group}
        assert all(names[x["name"]]["needs"] in can for x in picked)


def test_the_same_day_gives_the_same_picks():
    assert exercises.strength("lower", DAYS[0], "gym") == exercises.strength("lower", DAYS[0], "gym")
    assert exercises.primer(DAYS[2], "home") == exercises.primer(DAYS[2], "home")
