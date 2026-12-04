"""Item 7: the next 3 days adjusted from what their body says (core/body_signals.py): one question first, code
decides, the 3 days shown with one line of why; going up with a hype call when it's safe."""
from datetime import datetime, time, timedelta

import pytest

from core import body_signals, daily, db, onboarding, users
from tests.conftest import needs_fixtures
from tests.test_replay import Chat, at, coach  # noqa: F401  (fixture)

pytestmark = needs_fixtures


def done_onboarding(user, caffeine=False):
    db.set_onboarding(user.id, onboarding.DONE, at(6))
    users.update_rules(user, {"caffeine_tips": caffeine, "schedule": {"bedtime": "23:00", "wake_time": "06:30",
                                                                       "preferred_time": "morning"}})
    for key, value in {"wake_time": "06:30", "bedtime": "23:00", "preferred_time": "morning"}.items():
        db.set_profile(user.id, key, value, "user", at(6))
    return users.get(user.id)


def block(text):
    lines = text.splitlines()
    return lines[lines.index("```") + 1:len(lines) - 1 - lines[::-1].index("```")]


def test_a_sore_back_gets_one_question_then_easier_days(coach, user, chat_model):
    user = done_onboarding(user)
    chat = Chat(coach, user, chat_model)
    asked = chat.send("my back is sore", 9, 0)
    assert asked == "How sore are you?" and chat.buttons == ["A little", "Quite sore", "Very sore"]
    assert chat_model.seen == []                                            # code, no model call
    adjusted = chat.send("Very sore", 9, 1)
    assert adjusted.startswith("Because you're sore, today is a 30-min walk, and the next days ease back in.")
    days = block(adjusted)
    assert days[0].endswith("· today") and "Walk" in days[1]
    assert db.day_adjust(user.id, at(9).date())["session"]["type"] == "walk"
    assert db.day_adjust(user.id, at(9).date() + timedelta(days=1))               # tomorrow eases back in


def test_a_little_sore_keeps_the_plan(coach, user, chat_model):
    user = done_onboarding(user)
    chat = Chat(coach, user, chat_model)
    chat.send("legs are a bit sore today", 9, 0)
    kept = chat.send("A little", 9, 1)
    assert kept.startswith("Good. Your plan stays as it is") and db.day_adjust(user.id, at(9).date()) is None


def test_a_fever_means_rest_with_when_to_see_a_doctor(coach, user, chat_model):
    user = done_onboarding(user)
    rest = Chat(coach, user, chat_model).send("I have a fever", 9, 0)
    assert rest.startswith("Because you're unwell, and rest gets you back sooner, today is a rest day")
    assert "Rest day" in block(rest)[1]
    assert rest.endswith(f"{body_signals.SEE_SICK}\n{body_signals.MEDICAL}")         # never trimmed: code's lines
    assert db.day_adjust(user.id, at(9).date() + timedelta(days=1))["session"]["rest"]


def test_red_flags_say_get_care_now(coach, user, chat_model):
    user = done_onboarding(user)
    reply = Chat(coach, user, chat_model).send("chest pain and I feel sick", 9, 0)
    assert reply.startswith(body_signals.GET_CARE)


def test_a_question_goes_to_the_agent_not_this_flow():
    assert body_signals.detect("my knee hurts, should I run?") is None
    assert body_signals.detect("no pain today") is None
    assert body_signals.detect("my knee hurts") == {"kind": "pain", "area": "knee"}


def test_a_short_night_asks_first_in_the_morning_then_an_easier_day(coach, user, chat_model, patch_oura):
    raw = patch_oura()
    day = at(9).date().isoformat()
    next(r for r in raw["sleep"]["data"] if r["day"] == day and r["type"] == "long_sleep")["total_sleep_duration"] = \
        5 * 3600 + 1200                                                         # 5.3 h
    user = done_onboarding(user)
    db.set_setting(user.id, "wearable", "oura")
    user = users.get(user.id)
    sent = []
    assert daily.tick(user, at(6, 45), sent.append, True) == ["signal_question"]
    assert sent[0].text == "Short night (5.3 h). How do you feel?"
    assert daily.tick(users.get(user.id), at(7, 0), sent.append, True) == []        # waiting for their answer
    reply = Chat(coach, users.get(user.id), chat_model).send("A bit tired", 7, 5)
    assert reply.startswith("Because short night (5.3 h), today is")
    assert db.day_adjust(user.id, at(9).date()) is not None
    assert daily.tick(users.get(user.id), at(8, 0), sent.append, True) == []        # the answer brought the plan


def test_feeling_great_on_a_push_day_raises_todays_run_with_caffeine_before_the_cutoff(coach, user, chat_model,
                                                                                    patch_oura):
    patch_oura(readiness=92)
    user = done_onboarding(user, caffeine=True)
    db.set_scheduled_session(user.id, at(9).date(), "easy_run", 40, 3, "10:00", at(6))
    reply = Chat(coach, users.get(user.id), chat_model).send("feeling great today", 9, 0)
    assert reply.startswith("You're primed. Add 1.5 mi to today's run: about 55 min in all.")
    assert "a coffee or an energy drink around 9:15am" in reply and "before your 5:00pm caffeine cutoff" in reply
    assert db.day_adjust(user.id, at(9).date())["kind"] == "great"


def test_no_caffeine_line_without_caffeine_tips(coach, user, chat_model, patch_oura):
    patch_oura(readiness=92)
    user = done_onboarding(user, caffeine=False)
    db.set_scheduled_session(user.id, at(9).date(), "easy_run", 40, 3, "10:00", at(6))
    reply = Chat(coach, users.get(user.id), chat_model).send("feeling great today", 9, 0)
    assert reply.startswith("You're primed.") and "coffee" not in reply


def test_a_hype_call_is_blocked_by_the_weeks_load(user, patch_oura):
    """On a program day whose week is already at its safe load, feeling great keeps today as planned."""
    from evals.setups import history, novice_runs, set_up
    raw = patch_oura()
    history(raw, at(9).date(), novice_runs())
    goal = set_up(user, at(9).date())
    user = done_onboarding(user)
    blocked = []
    for d in db.program_days(goal["id"]):
        run = [x for x in d["sessions"] if x["discipline"] == "run" and x["type"] in ("easy", "long")]
        if not run or d["date"] <= at(9).date():
            continue
        now = datetime.combine(d["date"], time(6, 0), user.tz)
        why = body_signals._why_not_raise(user, d["date"], now, True)
        if why == "This week is already at its safe limit":
            reply = body_signals.hype(user, now, True)
            blocked.append(reply.text)
            assert db.day_adjust(user.id, d["date"]) is None
            break
    assert blocked and blocked[0].startswith("Love the energy. This week is already at its safe limit, so today "
                                             "stays as planned")
