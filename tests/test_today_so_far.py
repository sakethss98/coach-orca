"""The "today so far" block (Fix pass 1, Part 3.0; core/today_so_far.py): their day, built by code, in every
agent turn's system message."""
from datetime import timedelta

import pytest

from core import agent, db
from core.today_so_far import block
from tests.conftest import call, needs_fixtures, say
from tests.test_replay import Chat, at, coach  # noqa: F401  (fixture)

pytestmark = needs_fixtures


def test_food_with_times_totals_and_what_is_left(user):
    db.add_food(1, "poha and chai", {"est_calories": 350, "est_protein_g": 9, "est_caffeine_mg": 40}, at(8, 5))
    db.add_food(1, "dal and 2 rotis", {"est_calories": 520, "est_protein_g": 22}, at(13, 10))
    text = block(user, at(14).date(), at(14), True)
    assert "- Food logged today (2): 8:05am poha and chai (~350 kcal, 9 g protein); 1:10pm dal and 2 rotis " \
           "(~520 kcal, 22 g protein)." in text
    assert "- So far: ~870 kcal, 31 g protein" in text and "40 mg caffeine" in text
    assert "- Left today: " in text and " g protein and " in text


def test_nothing_logged_and_the_empty_days_are_said(user):
    db.add_food(1, "oats", {"est_calories": 300}, at(8) - timedelta(days=3))   # they used the coach 3 days ago
    text = block(user, at(14).date(), at(14), True)
    assert "- Food: nothing logged yet today." in text
    empty = [line for line in text.splitlines() if line.startswith("- Days in the last 7 with no food logged")][0]
    assert empty.count(",") == 1                               # 2 and 1 days ago; nothing before they started


def test_food_later_than_now_is_not_counted(user):
    db.add_food(1, "dinner", {"est_calories": 700}, at(19))
    assert "nothing logged yet today" in block(user, at(14).date(), at(14), True)


def test_the_session_done_or_not_and_the_bedtime(user):
    plan_id = db.start_plan(1, at(9).date(), "t", at(9))
    plan = {"workout_type": "easy_run", "duration_min": 40, "time_slot": "17:30-18:10"}
    db.finish_plan(plan_id, {}, plan, plan, [], {})
    text = block(user, at(14).date(), at(14), True)
    assert "- Today's plan: a 40-min easy run at 5:30pm, not done yet." in text
    assert "- Bedtime: 11:00pm (they told us)." in text
    assert "- Wearable today: readiness " in text and "7-day avg" in text


@pytest.mark.no_bedtime
def test_no_bedtime_yet_is_said(user):
    assert "- Bedtime: not told yet." in block(user, at(14).date(), at(14), True)


def test_a_broken_part_leaves_the_block_out_never_the_reply(user, monkeypatch):
    monkeypatch.setattr(db, "food_between", lambda *a: 1 / 0)
    assert block(user, at(14).date(), at(14), True) is None


def test_every_agent_turn_sees_the_block(coach, user, chat_model):
    db.add_food(1, "poha", {"est_calories": 300, "est_protein_g": 8}, at(8))
    Chat(coach, user, chat_model).send("what's left to eat today", 10, 0, [say("About 118 g of protein.")])
    system = chat_model.seen[-1][0].content
    assert "Today so far (" in system and "8:00am poha (~300 kcal, 8 g protein)" in system
    assert agent.today_so_far.block is block
