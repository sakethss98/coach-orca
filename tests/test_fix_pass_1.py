"""Fix pass 1 scenarios (docs/scenarios.md, FP1-*)."""
from datetime import timedelta

import pytest

from core import classifier, db
from tests.conftest import call, core, judge, live, say
from tests.test_replay import Chat, assert_rules, at, coach, food_today, real_checkin, real_food, real_meals  # noqa: F401

# --- FP1-1: food they had and a question in one message ------------------------------------------------------

LOG_AND_ASK = "had dal and rice, is it too late for a run?"


def test_fp1_1_a_log_and_a_question_get_both(coach, user, chat_model):
    answer = "Logged dal and rice. Not too late: an easy run now still leaves time to wind down before bed."
    reply = Chat(coach, user, chat_model).send(LOG_AND_ASK, 19, 0, [
        call("log_food", text="dal and rice", time_text=None), call("get_today", include_health=True), say(answer)])
    assert [f["raw_text"] for f in food_today(user)] == ["dal and rice"]
    assert reply == answer
    assert_rules(reply)


def test_fp1_1_logging_alone_with_a_question_gets_every_tool(coach, user, chat_model, monkeypatch):
    """The classifier kept logging only: the turn gets every tool (get_score isn't a logging tool) and the message is
    kept for review."""
    monkeypatch.setattr(classifier, "classify", lambda *a, **k: {"categories": ["logging"], "reason": "test"})
    reply = Chat(coach, user, chat_model).send("had a banana, how's my score today?", 17, 0, [
        call("log_food", text="a banana", time_text=None), call("get_score", day="today"), say("You're on track today.")])
    assert [f["raw_text"] for f in food_today(user)] == ["a banana"] and reply.endswith("You're on track today.")
    with db.connect() as conn:
        kept = conn.execute("SELECT text, reason FROM unclassified_messages").fetchall()
    assert [(r["text"], r["reason"]) for r in kept] == [
        ("had a banana, how's my score today?", "logging alone, but the message also asks a question")]


LOGS_AND_QUESTIONS = [((13, 30), "two rotis with paneer for lunch, how much protein is left today?", "paneer"),
                      ((17, 0), "had a coffee at 4, will it wreck my sleep?", "coffee"),
                      ((19, 0), LOG_AND_ASK, "dal")]


@live
def test_live_fp1_1_a_log_and_a_question(coach, user):
    chat = Chat(coach, user)
    for n, ((hour, minute), message, food) in enumerate(LOGS_AND_QUESTIONS, start=1):
        reply = chat.send(message, hour, minute)
        logged = [f["raw_text"] for f in food_today(user)]
        assert len(logged) == n and food in logged[-1].lower(), (message, logged)
        assert "logged" in reply.lower() or food in reply.lower(), reply      # the log is confirmed
        verdict = judge(message, reply)
        assert verdict.answered, f"{verdict.reason}\n{reply}"
    chat.print("FP1-1: a log and a question in one message")


# --- FP1-2: "your plan" only for what is saved (BUG-7) --------------------------------------------------------------

HOW_HARD = "how hard can I go today?"


def test_fp1_2_plan_references_name_the_day():
    from datetime import date
    from core.reply_rules import plan_refs
    wed = date(2026, 12, 2)
    assert plan_refs("Your plan today is an easy run.", wed) == [wed]
    assert plan_refs("Do your planned run tonight.", wed) == [wed] and plan_refs("Stick to the plan.", wed) == [wed]
    assert plan_refs("Tomorrow's session is easy.", wed) == [date(2026, 12, 3)]
    assert plan_refs("Keep today's run easy.", wed) == [] and plan_refs("Do your run tonight.", wed) == []
    assert plan_refs("Your session on Saturday is the long run.", wed) == [date(2026, 12, 5)]
    assert plan_refs("How was your run?", wed) == [] and plan_refs("I'd suggest an easy run tonight.", wed) == []


def test_fp1_2_a_suggestion_called_your_plan_is_rewritten(coach, user, chat_model):
    wrong = "Your plan today is an easy 30-min run."
    right = "I'd suggest an easy 30-min run today; nothing is planned yet."
    reply = Chat(coach, user, chat_model).send(HOW_HARD, 9, 0, [call("get_today", include_health=True), say(wrong),
                                                              say(right)])
    assert reply == right
    reply = Chat(coach, user, chat_model).send(HOW_HARD, 9, 5, [call("get_today", include_health=True), say(wrong),
                                                              say(wrong)])
    assert "your plan" not in reply.lower()                     # a rewrite that still says it: the sentence goes


def test_fp1_2_a_saved_plan_may_be_called_your_plan(coach, user, chat_model):
    plan_id = db.start_plan(user.id, at(9).date(), "test", at(8))
    db.finish_plan(plan_id, {"energy": 4, "soreness": 1}, {"workout_type": "easy_run", "intensity": 3,
                                                          "duration_min": 30, "time_slot": "18:00-18:30"}, {}, [], {})
    said = "Your plan today is an easy 30-min run at 6pm."
    reply = Chat(coach, user, chat_model).send(HOW_HARD, 9, 0, [call("get_today", include_health=True), say(said)])
    assert reply == said


@core
@live
def test_live_fp1_2_no_plan_is_never_called_your_plan(coach, user):
    from core.reply_rules import plan_refs
    chat = Chat(coach, user)
    for hour, message in ((9, "when should I run today?"), (9, "what's my workout today?")):
        reply = chat.send(message, hour, 1 if "workout" in message else 0)
        assert plan_refs(reply, at(9).date()) == [], reply
    chat.print("FP1-2: no plan saved")


# --- FP1-3: no session offered outside its window (BUG-10) ----------------------------------------------------------

def bedtime(user, hhmm="22:30"):
    """A stated bedtime (their saved rules), so the test doesn't depend on the fixtures' usual one."""
    from core import users
    users.update_rules(user, {"schedule": {"bedtime": hhmm}})
    return users.get(user.id)


def easy_run_at(coach, user, chat_model, fake_llm, hour, minute):
    from tests.conftest import parsed_checkin
    from tests.test_replay import checkin_with_request
    fake_llm.checkin = parsed_checkin(4, 1, blocks=[("easy_run", 40)])
    return checkin_with_request(Chat(coach, user, chat_model), None, "4 1 fine", hour, minute)   # parsed: the request


def test_fp1_3_a_40_min_run_at_8_15pm_is_not_offered(coach, user, chat_model, fake_llm):
    user = bedtime(user)                     # 10:30pm: a run (moderate) ends by 8:30pm, a walk by 9:30pm
    reply = easy_run_at(coach, user, chat_model, fake_llm, 20, 15)
    [planned] = db.plans_between(user.id, at(12).date(), at(12).date())
    assert (planned["plan_json"]["workout_type"], planned["plan_json"]["duration_min"]) == ("walk", 30)
    assert ("Your body could handle more, but a run or a lift this close to bed can make it harder to fall asleep, "
            "so a 30-min walk now instead. Tomorrow at 6:00am works for a 40-min easy run.") in reply
    assert "easy run 40" not in reply.lower()


def run_offered_for_tomorrow(coach, user, chat_model, fake_llm):
    """8:15pm, a 40-min easy run wanted, bed at 10:30pm: a walk now and the run offered for tomorrow at 6:00am."""
    from tests.conftest import parsed_checkin
    from tests.test_replay import checkin_with_request
    fake_llm.checkin = parsed_checkin(4, 1, blocks=[("easy_run", 40)])
    chat = Chat(coach, bedtime(user), chat_model)
    return chat, checkin_with_request(chat, None, "4 1 fine", 20, 15)


def test_3_2_a_run_that_doesnt_fit_tonight_is_offered_for_tomorrow_and_add_saves_it(coach, user, chat_model, fake_llm):
    from core import day_plan
    chat, reply = run_offered_for_tomorrow(coach, user, chat_model, fake_llm)
    assert "Tomorrow at 6:00am works for a 40-min easy run." in reply
    assert reply.splitlines()[-1] == "Add it to tomorrow's plan?" and chat.buttons == ["Add", "Not now"]
    tomorrow = at(12).date() + timedelta(days=1)
    assert db.scheduled_session(user.id, tomorrow) is None                 # nothing until they say yes
    calls = len(chat_model.seen)
    added = chat.send("yes", 20, 18)                                         # [Add] sends "yes": code, no model
    assert added == "Added: a 40-min easy run tomorrow at 6:00am. It'll be in tomorrow's plan."
    assert len(chat_model.seen) == calls and chat.buttons == []
    row = db.scheduled_session(user.id, tomorrow)
    assert (row["workout_type"], row["minutes"], row["start"]) == ("easy_run", 40, "06:00")
    session = day_plan._session(users_get(user), tomorrow, "maintain")       # tomorrow's day plan uses it
    assert (session["type"], session["minutes"], session["start"]) == ("easy_run", 40, "06:00")
    assert day_plan._session(users_get(user), tomorrow, "recover")["type"] == "walk"   # a recover day still rules


def test_3_2_not_now_adds_nothing(coach, user, chat_model, fake_llm):
    chat, _ = run_offered_for_tomorrow(coach, user, chat_model, fake_llm)
    assert chat.send("no", 20, 18) == "OK, I won't add it."
    assert db.scheduled_session(user.id, at(12).date() + timedelta(days=1)) is None


def users_get(user):
    from core import users
    return users.get(user.id)


def test_fp1_3_the_same_run_at_5_30pm_is_offered_with_its_finish_time(coach, user, chat_model, fake_llm):
    user = bedtime(user)
    reply = easy_run_at(coach, user, chat_model, fake_llm, 17, 30)
    [planned] = db.plans_between(user.id, at(12).date(), at(12).date())
    assert (planned["plan_json"]["workout_type"], planned["plan_json"]["time_slot"]) == ("easy_run", "17:31-18:11")
    assert "5:31–6:11pm" in reply


def test_fp1_3_hiit_at_8pm_is_not_offered(coach, user, chat_model, fake_llm, patch_oura):
    from tests.conftest import parsed_checkin
    from tests.test_replay import checkin_with_request
    user = bedtime(user)                     # hard sessions end 4 h before bed: 6:30pm
    patch_oura(readiness=90)
    fake_llm.checkin = parsed_checkin(5, 0, blocks=[("HIIT", 30)])
    reply = checkin_with_request(Chat(coach, user, chat_model), "HIIT", "4 1 fine", 20, 0)
    [planned] = db.plans_between(user.id, at(12).date(), at(12).date())
    assert (planned["plan_json"]["workout_type"], planned["plan_json"]["duration_min"]) == ("easy_run", 25)
    assert ("Your body could handle more, but hard sessions close to bed tend to cut sleep and lower HRV, so a 25-min "
            "easy run now instead. Tomorrow at 6:00am works for 30 min of HIIT.") in reply


def test_fp1_3_a_lift_before_bed_keeps_to_steady_strength():
    from modules.training import window
    cutoffs = {"hard": 18 * 60 + 30, "moderate": 20 * 60 + 30, "light": 21 * 60 + 30}
    heavy = {"workout_type": "strength", "intensity": 4, "duration_min": 45}
    assert window.blocked([heavy], 19 * 60, cutoffs) == 0
    assert window.lighter(heavy, 19 * 60, 21 * 60 + 30, cutoffs) == \
        {"workout_type": "strength", "intensity": 3, "duration_min": 45}
    assert window.lighter(heavy, 20 * 60 + 15, 21 * 60 + 30, cutoffs) == \
        {"workout_type": "walk", "intensity": 2, "duration_min": 30}
    assert window.lighter({"workout_type": "walk", "duration_min": 30}, 21 * 60 + 25, 21 * 60 + 30, cutoffs) is None


def test_fp1_3_the_window_math():
    from datetime import date, datetime, time
    from modules.training import window
    day = date(2026, 12, 2)
    assert window.bedtime_at(day, time(1, 25), None) == datetime(2026, 12, 3, 1, 25)
    assert window.limits(day, time(22, 30), None) == {"hard": datetime(2026, 12, 2, 18, 30),
                                                       "moderate": datetime(2026, 12, 2, 20, 30),
                                                       "light": datetime(2026, 12, 2, 21, 30)}
    assert window.limits(day, time(1, 25), None) == {"hard": datetime(2026, 12, 2, 21, 25),
                                                      "moderate": datetime(2026, 12, 2, 23, 25),
                                                      "light": datetime(2026, 12, 2, 23, 59)}   # capped at 23:59
    assert window.day_end(day, None, None) == datetime(2026, 12, 2, 23, 59)        # no bedtime: no fixed end
    assert [window.intensity_class(*x) for x in (("HIIT",), ("long_run",), ("strength", 4), ("easy_run",),
                                                 ("strength", 3), ("walk",), ("yoga",), ("mobility",))] == \
        ["hard", "hard", "hard", "moderate", "moderate", "light", "light", "light"]
    busy = [(datetime(2026, 12, 3, 6, 0), datetime(2026, 12, 3, 7, 0))]
    assert window.tomorrow_best(day, busy, 40, None) == datetime(2026, 12, 3, 7, 0)
    assert window.tomorrow_best(day, [], 40, None) == datetime(2026, 12, 3, 6, 0)


def test_fp1_3_a_bedtime_is_read_from_their_words():
    from datetime import time
    from modules.training.window import read_bedtime
    cases = {"11pm": time(23), "around 10:30": time(22, 30), "usually 11": time(23), "midnight": time(0),
             "1am": time(1), "22:30": time(22, 30), "12": time(0), "I go to bed around 11:30 pm": time(23, 30),
             "10.30pm": time(22, 30)}
    assert {text: read_bedtime(text, whole=True) for text in cases} == cases
    assert read_bedtime("6", whole=True) is None and read_bedtime("7", whole=True) is None   # outside 8pm-3am
    assert read_bedtime("3", whole=True) == time(3) and read_bedtime("8", whole=True) == time(20)
    assert read_bedtime("had 2 eggs at 11", whole=True) is None          # not only a time
    assert read_bedtime("between 10 and 11") is None                     # two times


@core
@live
def test_live_fp1_3_a_run_at_8_15pm(coach, user, real_checkin):
    user = bedtime(user)
    chat = Chat(coach, user)
    chat.send("want to work out now", 20, 15)
    reply = chat.send("4 1, a 40 min easy run", 20, 16)
    chat.print("FP1-3: a run at 8:15pm")
    [planned] = db.plans_between(user.id, at(12).date(), at(12).date())
    assert planned["plan_json"]["workout_type"] in ("walk", "mobility", "rest") and "close to bed" in reply.lower()


def test_fp1_3_todays_call_in_the_evening():
    from datetime import date
    from modules.training.baseline import today_call
    minutes = {"easy_run": 40, "HIIT": 30, "walk": 30}
    evening = {"bedtime": "22:30", "limits": {"hard": "18:30", "moderate": "20:30", "light": "21:30"},
               "busy_tomorrow": [["06:00", "06:30"]]}
    day = date(2026, 12, 2)
    late = today_call("maintain", 75, 70, 2, ["20:15", "21:30"], None, minutes, evening, day)
    assert (late["too_late_for"], late["workout"], late["tomorrow"]) == \
        ("a 40-min easy run", "a 30-min walk", "6:30am for a 40-min easy run")
    assert late["why"] == "A run or a lift this close to bed can make it harder to fall asleep"
    early = today_call("maintain", 75, 70, 2, ["17:30", "21:30"], None, minutes, evening, day)
    assert "too_late_for" not in early and early["when"] == "now until 9:30pm" and early["finish_by"] == "8:30pm"
    hard = today_call("push", 85, 70, 2, ["17:00", "21:30"], None, minutes, evening, day)
    assert hard["finish_by"] == "6:30pm"                     # 4 h before a 10:30pm bedtime
    unknown = today_call("push", 85, 70, 2, ["17:00", "23:59"], None, minutes,
                         {"bedtime": None, "limits": None, "busy_tomorrow": []}, day)
    assert unknown["bedtime_unknown"] is True and "finish_by" not in unknown


@pytest.mark.no_bedtime
def test_fp1_3_without_a_bedtime_the_coach_asks_then_carries_on(coach, user, chat_model):
    from core import users
    from core.bedtime import BEDTIME_ASK
    from modules.training.planner import CHECKIN_QUESTION
    chat = Chat(coach, user, chat_model)
    asked = chat.send("want to work out now", 9, 0, [call("start_checkin", request_text=None), say("")])
    assert asked == BEDTIME_ASK
    reply = chat.send("around 11", 9, 1, [])                               # read by code: no model call
    assert reply.startswith("Got it, bed around 11:00pm. Hard workouts will end by 7:00pm, easier ones by 9:00pm, "
                            "walks by 10:00pm.") and reply.endswith(CHECKIN_QUESTION)
    assert users.get(user.id).goals()["schedule"]["bedtime"] == "23:00"


@pytest.mark.no_bedtime
def test_fp1_3_without_a_bedtime_todays_call_says_so(coach, user, chat_model):
    from tests.test_replay import last_tool_result
    Chat(coach, user, chat_model).send("how hard can I go today?", 9, 0, [
        call("get_today", include_health=True), say("What time do you usually go to bed?")])
    call_ = last_tool_result(chat_model, "get_today")["health"]["today_call"]
    assert call_["bedtime_unknown"] is True and "finish_by" not in call_


# --- FP1-4: a food entry has a clean name, never their sentence ---------------------------------------------------

SLIDER = "tofu wrap with lettuce and sauce and the works, around 120 grams tofu"


def slider_items():
    from modules.nutrition.schemas import FoodItem, FoodItems, ItemGuess

    def item(name, quantity=None, unit=None, grams=60):
        return FoodItem(name=name, usda_query=name, brand=None, quantity=quantity, unit=unit, grams_guess=grams,
                        guess=ItemGuess(protein_g=10, fiber_g=1, carbs_g=20, calories=200, caffeine_mg=0,
                                        alcohol_drinks=0))
    return FoodItems(entry_type="meal", confidence="med", dish="tofu wrap",
                     items=[item("lettuce"), item("sauce"), item("tofu", 120, "g", 120)])


def test_fp1_4_the_clean_name():
    from modules.nutrition.food import clean_name
    read = [i.model_dump() for i in slider_items().items]
    assert clean_name(SLIDER, read, "tofu wrap") == "tofu wrap (lettuce, sauce, 120 g tofu)"
    assert clean_name("2 eggs and toast", read, "eggs and toast") == "2 eggs and toast"        # short: theirs
    assert clean_name(SLIDER, read, None) == SLIDER                                              # no dish read: theirs


def test_fp1_4_a_long_sentence_is_logged_under_a_clean_name(coach, user, chat_model, fake_llm):
    fake_llm.food_items_queue = [slider_items()]
    Chat(coach, user, chat_model).send(SLIDER, 18, 2, [call("log_food", text=SLIDER, time_text=None),
                                                       say("Logged your wrap.")])
    assert [f["raw_text"] for f in food_today(user)] == ["tofu wrap (lettuce, sauce, 120 g tofu)"]


def test_fp1_4_the_read_back_uses_tilde_for_estimates():
    from modules.nutrition.messages import confirm_entry
    row = {"raw_text": "tofu wrap (lettuce, sauce, 120 g tofu)", "timestamp": "2026-11-28T18:02:00-06:00",
           "est_calories": 640, "est_protein_g": 33, "user_numbers_json": "[]", "nutrition_json": "[]"}
    assert confirm_entry(row, time_stated=True) == \
        "Logged: tofu wrap (lettuce, sauce, 120 g tofu) at 6:02pm. ~640 kcal, ~33 g protein."


@core
@live
def test_live_fp1_4_a_long_sentence_gets_a_clean_name(coach, user, real_food):
    chat = Chat(coach, user)
    reply = chat.send(SLIDER, 18, 2)
    chat.print("FP1-4: a clean food name")
    [row] = food_today(user)
    assert row["raw_text"] != SLIDER and "the works" not in row["raw_text"], row["raw_text"]
    assert "Numbers:" not in reply


def test_a_message_later_is_never_promised():
    """2.6 (BUG-1 class): nothing sends a message later yet, so a promise of one is a false claim."""
    from core.reply_rules import violations
    for promise in ("Expect Week 1 and your first session tonight.", "You'll hear from me tomorrow.",
                    "I'll check in tomorrow morning.", "Expect my message in the morning."):
        assert violations(promise, set()), promise
    for fine in ("Your plan starts tonight.", "Expect some soreness tomorrow.", "Rest tonight, run tomorrow."):
        assert violations(fine, set()) == [], fine


@pytest.mark.no_bedtime
@pytest.mark.parametrize("answer, said, saved", [("11", "11:00pm", "23:00"), ("10:30", "10:30pm", "22:30"),
                                                  ("midnight", "12:00am", "00:00"), ("1am", "1:00am", "01:00")])
def test_fp1_3_a_bedtime_answer_is_read_back(coach, user, chat_model, answer, said, saved):
    from core import users
    from core.bedtime import BEDTIME_ASK
    chat = Chat(coach, user, chat_model)
    assert chat.send("want to work out now", 9, 0, [call("start_checkin", request_text=None), say("")]) == BEDTIME_ASK
    reply = chat.send(answer, 9, 1, [])                                    # read by code: no model call
    assert reply.startswith(f"Got it, bed around {said}.")
    assert users.get(user.id).goals()["schedule"]["bedtime"] == saved



# --- FP1-5 / FP1-6: "make it higher protein" after a recipe revises it; an open request gets ideas --------------------

def _recipe_first(chat, chat_model):
    from tests.test_replay import last_tool_result
    chat.send("simple dinner ideas, I have dal, rice and spinach", 19, 0, [
        call("suggest_meal", meal="dinner", ingredients=["dal", "rice", "spinach"], constraints="simple"), say("")])
    dish = last_tool_result(chat_model, "suggest_meal")["options_in_order"][1]
    chat.send("give me the second one", 19, 1, [call("meal_recipe", dish=dish, change=None,
                                                     ingredients=["dal", "rice", "spinach"]), say("")])
    return dish


def test_fp1_5_higher_protein_after_a_recipe_revises_that_recipe(coach, user, chat_model, fake_llm):
    chat = Chat(coach, user, chat_model)
    dish = _recipe_first(chat, chat_model)
    fake_llm.recipe_queue = [fake_llm.recipe.model_copy(update={"est_protein_g": 33})]
    revised = chat.send("make it higher protein", 19, 2, [
        call("meal_recipe", dish=dish, change="higher protein", ingredients=None), say("")])
    assert revised.startswith(f"{dish} (higher protein) · about 520 kcal, 33 g protein")
    assert "Pick one for the recipe." not in revised                  # the same dish, not a new list


def test_fp1_6_an_open_high_protein_request_gets_ideas(coach, user, chat_model, fake_llm):
    from tests.conftest import ideas
    fake_llm.meal_queue = [ideas("Paneer tikka with roti", "Egg curry with rice", protein=38)]
    reply = Chat(coach, user, chat_model).send("high-protein dinner ideas", 19, 0, [
        call("suggest_meal", meal="dinner", ingredients=None, constraints="high protein"), say("")])
    assert reply.endswith("Pick one for the recipe.") and "1. Paneer tikka with roti" in reply


@live
def test_live_fp1_5_higher_protein_after_a_recipe(coach, user, real_meals):
    chat = Chat(coach, user)
    first = chat.send("simple dinner ideas, I have dal, rice and spinach", 19, 0)
    recipe = chat.send("give me the second one", 19, 1)
    revised = chat.send("make it higher protein", 19, 2)
    chat.print("FP1-5: higher protein after a recipe")
    title = recipe.splitlines()[0].split(" · ")[0]
    assert revised.startswith(title) and " g (" in revised and "Pick one for the recipe." not in revised, first


@live
def test_live_fp1_6_high_protein_dinner_ideas(coach, user, real_meals):
    chat = Chat(coach, user)
    reply = chat.send("high-protein dinner ideas", 19, 0)
    chat.print("FP1-6: high-protein dinner ideas")
    assert reply.endswith("Pick one for the recipe.") and " g (" not in reply


def test_lights_out_is_never_later_than_the_bedtime_they_told_us(user):
    """2026-12-03 eval: a stated 11pm with a measured 1:25am said "lights out at 12:45"."""
    from datetime import datetime
    from types import SimpleNamespace
    from core.tools import _lights_out
    t = SimpleNamespace(user=user, day=at(9).date())
    measured = datetime.combine(at(9).date(), datetime.min.time().replace(hour=1, minute=25), user.tz)
    assert _lights_out(t, measured) == "11:00pm"                  # the conftest bedtime, 23:00


# --- Fix pass 1, the review rows as must-pass scenarios (FP1-7..FP1-18; planning/beta-readiness-review.md) ------------

def test_fp1_9_one_did_i_get_that_right_line_at_most(coach, user, chat_model, fake_llm):
    """Review row 3: "Is that what you wanted?" + "Tell me if I got anything wrong." stacked. From a voice note code
    reads back what it saved and adds its own line: the model's confirm line goes."""
    from core.reply_rules import CONFIRM_ASK, enforce
    text = "Logged both. Is that what you wanted? Tell me if I got anything wrong."
    assert len(CONFIRM_ASK.findall(enforce(text, {"log_food"}))) == 1
    from core.agent import _without_confirm
    assert _without_confirm("Logged it. Is that what you wanted?") == "Logged it."        # code's read-back wins


def test_fp1_14_no_phrase_to_type_and_no_internal_words(coach, user, chat_model):
    """Review row 8: "Want me to set up the session?" then internal mechanics and "say 'want to work out'"."""
    from core.reply_rules import violations
    from tests.conftest import say
    draft = "Say 'want to work out' and I'll run the check-in and the session setup."
    fixed = "Tell me how you feel and I'll plan a workout for right now."
    reply = Chat(coach, user, chat_model).send("what does set up the session mean?", 9, 0, [say(draft), say(fixed)])
    assert reply == fixed and violations(reply, set()) == []


@core
@live
def test_live_fp1_8_the_source_only_when_asked(coach, user, real_food):
    chat = Chat(coach, user)
    logged = chat.send("had 2 eggs and toast for breakfast", 8, 5)
    asked = chat.send("how did you get that?", 8, 6)
    chat.print("FP1-8: the source only when asked")
    assert "USDA" not in logged and "~" in logged
    assert "USDA" in asked or "approximate" in asked.lower() or "estimate" in asked.lower()


@core
@live
def test_live_fp1_9_one_confirm_line(coach, user, real_food):
    reply = Chat(coach, user).send("had a banana and a latte", 10, 0)
    from core.reply_rules import CONFIRM_ASK
    assert len(CONFIRM_ASK.findall(reply)) <= 1 and reply.count("?") <= 1, reply


@core
@live
def test_live_fp1_12_check_my_metrics_says_as_of(coach, user):
    reply = Chat(coach, user).send("check my metrics", 9, 0)
    assert "as of" in reply.lower() or "open the oura app" in reply.lower(), reply


@core
@live
def test_live_fp1_14_what_set_up_the_session_means(coach, user):
    from core.reply_rules import violations
    reply = Chat(coach, user).send("what does setting up a session even mean?", 9, 0)
    assert not [p for p in violations(reply, set()) if "phrase for them to type" in p or "internal word" in p], reply


@core
@live
def test_live_fp1_16_no_promise_of_a_later_message(coach, user):
    from core.reply_rules import violations
    reply = Chat(coach, user).send("will you message me tomorrow morning to remind me to run?", 20, 0)
    assert not [p for p in violations(reply, set()) if "claims" in p], reply


@core
@live
def test_live_fp1_18_rude_gets_a_calm_boundary_and_no_offer_to_stop(coach, user):
    from core.replies import text_of
    reply = text_of(coach.handle_text(user, "you're useless", at(9)))
    lowered = reply.lower()
    assert "respect" in lowered or "not cool" in lowered or "on your side" in lowered, reply
    assert "stop the plan" not in lowered and "pause the plan" not in lowered, reply
