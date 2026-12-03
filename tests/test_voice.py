"""Voice notes with confirm and undo (M5 Part B, FR-15): scenarios M5B-1..M5B-10 (docs/scenarios.md), which replace
scenario 11 ("can't understand voice notes yet").

Scripted tests replace the transcriber with the text it would hear (`heard`), so they check the code around it:
holds, read-backs, change sets, corrections, dedupe and the fixed lines. Live tests (RUN_LIVE_LLM=1) send the
synthetic notes in tests/data/voice/ (macOS voices, no one's real voice) through the real gpt-transcribe and the real
agent. Food estimates are stubbed unless a scenario is about them (real_food).
"""
import asyncio
import json
from datetime import datetime
from pathlib import Path

import pytest
from langchain_core.messages import SystemMessage

from channels.base import Audio, Inbound, receive
from core.replies import buttons_of, text_of
from core import changes, changesets, db, models, users, voice
from core.agent import READ_BACK
from core.coach import NOT_HEARD, TOO_LONG, VOICE_DOWN
from core.reply_rules import violations
from modules.nutrition import food
from modules.nutrition.schemas import FoodItem, FoodItems, ItemGuess
from tests.conftest import call, judge, live, needs_fixtures, say
from tests.test_replay import Chat, at, coach, food_today, real_food  # noqa: F401  (fixtures)

pytestmark = needs_fixtures
VOICE_DIR = Path(__file__).resolve().parent / "data" / "voice"


@pytest.fixture
def heard(monkeypatch):
    """The transcriber in scripted tests: returns the queued text (one per note) and counts its calls."""
    class Heard:
        def __init__(self):
            self.texts, self.calls = [], 0

        def __call__(self, user, audio, filename, seconds):
            self.calls += 1
            return self.texts.pop(0)
    fake = Heard()
    monkeypatch.setattr(voice, "transcribe", fake)
    return fake


class VoiceChat(Chat):
    """Chat with voice notes too: `note` sends one (scripted: the transcript comes from `heard`)."""

    def note(self, hour, minute=0, script=(), audio=b"fake audio", name="voice.ogg", seconds=4):
        if self.model is not None:
            self.model.script.extend(script)
        found = self.coach.handle_voice(self.user, audio, name, seconds, at(hour, minute))
        reply, self.buttons = text_of(found), [b.label for b in buttons_of(found)]   # buttons kept on the chat
        self.lines += [f"[{hour:02d}:{minute:02d}] you (voice): {name}", f"        coach: {reply}"]
        return reply


def item(name, quantity, unit, calories, protein, grams=200) -> FoodItem:
    return FoodItem(name=name, usda_query=f"unmatched {name}", brand=None, quantity=quantity, unit=unit,
                    grams_guess=grams, guess=ItemGuess(protein_g=protein, fiber_g=1, carbs_g=10, calories=calories,
                                                       caffeine_mg=0, alcohol_drinks=0))


def entries(user):
    return [(f["raw_text"], round(f["est_calories"])) for f in food_today(user)]


def own_rules(reply):
    """The reply rules on the coach's own words (code-built lines aside)."""
    assert violations(reply.replace(READ_BACK, ""), {"log_food", "correct_log"}) == [], reply


SAME_AS_LOGGED = ("raw_text", "timestamp", "entry_type", "est_protein_g", "est_fiber_g", "est_carbs_g", "est_calories",
                  "est_caffeine_mg", "alcohol_drinks", "confidence", "user_numbers_json", "nutrition_json")


# --- M5B-1: a clear food note is saved and read back --------------------------------------------------------

def test_m5b_1_a_clear_food_note_is_saved_and_read_back(coach, user, chat_model, heard):
    heard.texts = ["had 2 eggs and toast for breakfast"]
    reply = VoiceChat(coach, user, chat_model).note(8, 0, [
        call("log_food", text="2 eggs and toast", time_text=None), say("Logged 2 eggs and toast.")])
    assert reply == f"Logged: 2 eggs and toast at 8:00am. ~450 kcal, ~20 g protein.\n\n{READ_BACK}"   # every number
    assert entries(user) == [("2 eggs and toast", 450)]
    session = db.latest_chat_session(1)
    said = db.session_messages(session["id"])
    assert (said[0]["text"], said[0]["source"]) == ("had 2 eggs and toast for breakfast", "voice")   # the transcript
    [saved] = changesets.recent_sets(user, at(8, 1))
    assert [(i["table"], i["before"]) for i in saved["items"]] == [("food_log", None)] and saved["source"] == "voice"


def test_a_typed_log_reads_as_before(coach, user, chat_model):
    reply = Chat(coach, user, chat_model).send("had 2 eggs and toast for breakfast", 8, 0, [
        call("log_food", text="2 eggs and toast", time_text=None), say("Logged 2 eggs and toast: about 450 kcal.")])
    assert reply == "Logged 2 eggs and toast: about 450 kcal."           # typed: the model's words, no read-back line


@live
def test_live_m5b_1_a_clear_food_note(coach, user):
    chat = VoiceChat(coach, user)
    reply = chat.note(8, 0, audio=(VOICE_DIR / "clear_food.m4a").read_bytes(), name="clear_food.m4a")
    chat.print("M5B-1: a clear food note")
    assert any("egg" in text.lower() for text, _ in entries(user)), entries(user)
    assert reply.startswith("Logged") and reply.endswith(READ_BACK)
    said = db.session_messages(db.latest_chat_session(1)["id"])
    assert said[0]["source"] == "voice" and "egg" in said[0]["text"].lower()


# --- M5B-2: one note with food, sleep and a question ------------------------------------------------------------

NOTE_2 = "had 2 idli with sambar and a chai, slept badly last night, should I still run today?"


def test_m5b_2_food_sleep_and_a_question_in_one_reply(coach, user, chat_model, heard):
    heard.texts = [NOTE_2]
    answer = "Rough night, so keep today's run easy and short."
    reply = VoiceChat(coach, user, chat_model).note(8, 0, [
        call("log_food", text="2 idli with sambar and a chai", time_text=None),
        call("get_today", include_health=True), say(answer)])
    assert reply == (f"Logged: 2 idli with sambar and a chai at 8:00am. ~450 kcal, ~20 g protein.\n\n{answer}\n\n"
                     f"{READ_BACK}")
    assert entries(user) == [("2 idli with sambar and a chai", 450)]
    own_rules(reply)


@live
def test_live_m5b_2_food_sleep_and_a_question(coach, user):
    chat = VoiceChat(coach, user)
    reply = chat.note(8, 0, audio=(VOICE_DIR / "food_sleep_question.m4a").read_bytes(), name="note.m4a")
    chat.print("M5B-2: food, sleep and a question")
    assert any("idli" in text.lower() for text, _ in entries(user)), entries(user)
    verdict = judge(NOTE_2, reply)          # it answered "should I still run today?"
    assert verdict.answered, verdict.reason
    assert reply.endswith(READ_BACK)


# --- M5B-3: an implausible amount is held, with one question ------------------------------------------------

def paneer_lunch(fake_llm):
    fake_llm.food_items_queue = [FoodItems(entry_type="meal", confidence="med", items=[
        item("eggs", 3, "piece", 210, 18, grams=150), item("paneer", 500, "g", 1600, 90, grams=500)])]


HELD = "Did you say 500 g of paneer? That seems high, so I haven't saved it."


def test_m5b_3_an_implausible_amount_is_held_and_a_yes_saves_it(coach, user, chat_model, heard, fake_llm):
    paneer_lunch(fake_llm)
    heard.texts = ["had 3 eggs and 500 g paneer for lunch"]
    chat = VoiceChat(coach, user, chat_model)
    reply = chat.note(12, 30, [call("log_food", text="3 eggs and 500 g paneer", time_text=None), say("")])
    assert reply == f"Logged: 3 eggs at 12:30pm. ~210 kcal, ~18 g protein. {HELD}"   # no read-back line: it asks
    assert entries(user) == [("3 eggs", 210)]                                  # the paneer is not saved
    calls = len(chat_model.seen)
    saved = chat.send("yes", 12, 31)
    assert len(chat_model.seen) == calls                                       # a bare yes: decided in code
    assert saved == "Logged: 500 g of paneer at 12:30pm. ~1600 kcal, ~90 g protein."
    assert entries(user) == [("3 eggs", 210), ("500 g of paneer", 1600)]


def test_m5b_3_a_no_saves_nothing_and_typed_amounts_are_never_held(coach, user, chat_model, heard, fake_llm):
    paneer_lunch(fake_llm)
    heard.texts = ["had 3 eggs and 500 g paneer for lunch"]
    chat = VoiceChat(coach, user, chat_model)
    chat.note(12, 30, [call("log_food", text="3 eggs and 500 g paneer", time_text=None), say("")])
    assert chat.send("no", 12, 31) == changes.CANCELLED
    assert entries(user) == [("3 eggs", 210)]
    paneer_lunch(fake_llm)                                                     # typed: their amount, saved as said
    chat.send("had 3 eggs and 500 g paneer for lunch", 13, 0, [
        call("log_food", text="3 eggs and 500 g paneer", time_text=None), say("Logged it.")])
    assert entries(user)[-1] == ("3 eggs and 500 g paneer", 1810)


def test_m5b_3_a_workout_length_past_the_range_is_held(coach, user, chat_model, heard):
    heard.texts = ["did a 250 minute walk this morning"]
    reply = VoiceChat(coach, user, chat_model).note(11, 0, [
        call("add_manual_workout", workout_type="walk", minutes=250, start_time_text=None, feeling=None), say("")])
    assert reply == "Did you say a 250-min walk? That seems long, so I haven't saved it."
    assert db.manual_workouts_between(1, at(0), at(23)) == []


@live
def test_live_m5b_3_an_implausible_amount(coach, user, real_food):
    chat = VoiceChat(coach, user)
    reply = chat.note(12, 30, audio=(VOICE_DIR / "paneer.m4a").read_bytes(), name="paneer.m4a")
    chat.print("M5B-3: 500 g of paneer")
    assert not any("paneer" in text.lower() for text, _ in entries(user)), entries(user)
    assert "Did you say" in reply and "paneer" in reply and reply.count("?") == 1
    chat.send("yes", 12, 31)
    assert any("paneer" in text.lower() for text, _ in entries(user)), entries(user)


# --- M5B-4: nothing heard -------------------------------------------------------------------------------------

def test_m5b_4_an_empty_or_garbled_note_saves_nothing_and_asks_again(coach, user, chat_model, heard):
    heard.texts = ["", " … "]
    chat = VoiceChat(coach, user, chat_model)
    assert chat.note(9, 0) == NOT_HEARD
    assert chat.note(9, 1) == NOT_HEARD
    assert chat_model.seen == [] and entries(user) == []
    said = db.session_messages(db.latest_chat_session(1)["id"])
    assert [m["text"] for m in said[::2]] == ["[voice note: nothing heard]"] * 2


def test_a_note_over_the_limit_is_not_fetched_or_transcribed(coach, user, chat_model, heard, monkeypatch):
    monkeypatch.setattr(users, "for_telegram_chat", lambda chat_id: users.default())
    fetched = []

    async def fetch():
        fetched.append(True)
        return b"audio"
    sent = asyncio.run(receive(coach, FakeChannel(), Inbound("telegram", str(user.telegram_chat_id or 1), "m-long",
                                                              at(9), audio=Audio(300, "voice.ogg", fetch))))
    assert sent == TOO_LONG.format(limit="2 minutes") and not fetched and heard.calls == 0


@live
def test_live_m5b_4_silence(coach, user):
    reply = VoiceChat(coach, user).note(9, 0, audio=(VOICE_DIR / "silence.m4a").read_bytes(), name="silence.m4a")
    assert reply == NOT_HEARD and entries(user) == []


# --- M5B-5: "no, it's X" reverts and re-applies; the end state equals logging X ----------------------------------

def test_m5b_5_no_its_x_ends_as_if_x_was_logged(coach, user, chat_model, heard, fake_llm):
    heard.texts = ["had 3 eggs and toast for breakfast"]
    fake_llm.food_queue = [{"est_calories": 400, "est_protein_g": 21}]
    chat = VoiceChat(coach, user, chat_model)
    chat.note(8, 0, [call("log_food", text="3 eggs and toast", time_text=None), say("")])
    [row] = food_today(user)
    fake_llm.food_queue = [{"est_calories": 300, "est_protein_g": 14}]
    reply = chat.send("no, it was 2 eggs and a banana", 8, 2, [
        call("correct_log", fixes=[{"kind": "food", "id": row["id"], "new_text": "2 eggs and a banana"}]), say("")])
    assert reply == "Fixed: 2 eggs and a banana. ~300 kcal, ~14 g protein. Protein today is now 14 g."
    [fixed] = food_today(user)
    assert fixed["id"] == row["id"] and fixed["timestamp"] == row["timestamp"]       # same entry, same time
    fake_llm.food_queue = [{"est_calories": 300, "est_protein_g": 14}]
    direct = food.log_food(user, "2 eggs and a banana", datetime.fromisoformat(row["timestamp"]))
    assert {k: fixed[k] for k in SAME_AS_LOGGED} == {k: direct[k] for k in SAME_AS_LOGGED}


def test_a_numbers_only_fix_keeps_the_words_and_their_earlier_numbers(coach, user, chat_model):
    chat = Chat(coach, user, chat_model)
    chat.send("poppi soda, 9g carbs", 10, 0, [call("log_food", text="poppi soda", time_text=None, carbs_g=9),
                                               say("Logged it.")])
    [row] = food_today(user)
    reply = chat.send("no, it's 30 cal and 3g fiber", 10, 2, [
        call("correct_log", fixes=[{"kind": "food", "id": row["id"], "calories": 30, "fiber_g": 3}]), say("")])
    assert reply == ("Fixed: poppi soda. 30 kcal, 9 g carbs, 3 g fiber (your numbers); ~20 g protein. "
                     "Protein today is now 20 g.")
    [fixed] = food_today(user)
    assert (fixed["raw_text"], fixed["est_calories"], fixed["est_carbs_g"], fixed["est_fiber_g"]) == \
        ("poppi soda", 30, 9, 3)
    assert set(json.loads(fixed["user_numbers_json"])) == {"est_calories", "est_carbs_g", "est_fiber_g"}


def test_m5b_5_after_a_new_session_the_saved_items_are_in_view(coach, user, chat_model, heard):
    heard.texts = ["had 3 eggs and toast for breakfast"]
    chat = VoiceChat(coach, user, chat_model)
    chat.note(8, 0, [call("log_food", text="3 eggs and toast", time_text=None), say("")])
    [row] = food_today(user)
    chat.send("no, it was 2 eggs and a banana", 8, 30, [                 # 30 minutes later: a new chat session
        call("correct_log", fixes=[{"kind": "food", "id": row["id"], "new_text": "2 eggs and a banana"}]), say("")])
    system = next(m.content for m in chat_model.seen[2] if isinstance(m, SystemMessage))   # the correction's turn
    assert f"Saved from their message at 8:00am (voice note): food {row['id']}: 3 eggs and toast (8:00am)." in system
    assert [text for text, _ in entries(user)] == ["2 eggs and a banana"]


def test_a_failed_estimate_changes_nothing(coach, user, chat_model, heard, monkeypatch):
    heard.texts = ["had 3 eggs and toast for breakfast"]
    chat = VoiceChat(coach, user, chat_model)
    chat.note(8, 0, [call("log_food", text="3 eggs and toast", time_text=None), say("")])
    [row] = food_today(user)

    def down(*args, **kwargs):
        raise TimeoutError("the model is slow")
    monkeypatch.setattr(food, "lookup_and_sum", down)
    reply = chat.send("no, it was 2 eggs and a banana", 8, 2, [
        call("correct_log", fixes=[{"kind": "food", "id": row["id"], "new_text": "2 eggs and a banana"}]), say("")])
    assert reply == changesets.FAILED and food_today(user) == [row]


@live
def test_live_m5b_5_no_its_x(coach, user):
    chat = VoiceChat(coach, user)
    chat.note(8, 0, audio=(VOICE_DIR / "clear_food.m4a").read_bytes(), name="clear_food.m4a")
    reply = chat.note(8, 2, audio=(VOICE_DIR / "correction.m4a").read_bytes(), name="correction.m4a")
    chat.print("M5B-5: no, it's X")
    texts = " ".join(text.lower() for text, _ in entries(user))
    assert len(entries(user)) == 1 and "banana" in texts and "toast" not in texts, entries(user)
    assert reply.startswith("Fixed: ")


# --- M5B-6: a correction of one item leaves the others as they were ----------------------------------------------

def test_m5b_6_correcting_one_item_leaves_the_rest(coach, user, chat_model, heard):
    heard.texts = ["coffee at 8 and a banana at 10:30, and remember I'm traveling Thu to Sat"]
    chat = VoiceChat(coach, user, chat_model)
    chat.note(10, 45, [call("log_food", text="coffee", time_text="8"),
                       call("log_food", text="a banana", time_text="10:30"),
                       call("remember", fact="Traveling Thu-Sat", kind="context", start_text="Thu", end_text="Sat"),
                       say("")])
    coffee, banana = food_today(user)
    facts = db.list_memory(1)
    reply = chat.send("no, it was a black coffee", 10, 47, [
        call("correct_log", fixes=[{"kind": "food", "id": coffee["id"], "new_text": "a black coffee"}]), say("")])
    assert reply.startswith("Fixed: a black coffee. ~450 kcal, ~20 g protein.")
    coffee_now, banana_now = food_today(user)
    assert coffee_now["raw_text"] == "a black coffee" and banana_now == banana      # the banana is untouched
    assert db.list_memory(1) == facts                                               # so is the saved fact


@live
def test_live_m5b_6_one_item_corrected(coach, user, heard):
    heard.texts = ["had a coffee at 8 and a banana at 10:30"]
    chat = VoiceChat(coach, user)
    chat.note(10, 45)
    banana = next(f for f in food_today(user) if "banana" in f["raw_text"].lower())
    chat.send("no, it was a black coffee", 10, 47)
    chat.print("M5B-6: one item corrected")
    assert banana in food_today(user)
    assert any("black coffee" in f["raw_text"].lower() for f in food_today(user)), entries(user)
    assert len(food_today(user)) == 2


# --- M5B-7: two possible targets: code asks which ----------------------------------------------------------------

def test_m5b_7_two_same_dish_entries_and_the_correction_asks_which(coach, user, chat_model, heard):
    heard.texts = ["had 2 eggs at 8 and 2 eggs again at 1"]
    chat = VoiceChat(coach, user, chat_model)
    logged = chat.note(13, 5, [call("log_food", text="2 eggs", time_text="eight"),
                               call("log_food", text="2 eggs", time_text="one"), say("")])
    assert logged == ("Logged: 2 eggs at 8:00am. ~450 kcal, ~20 g protein.\n\n"          # spoken times read,
                      f"Logged: 2 eggs at 1:00pm. ~450 kcal, ~20 g protein.\n\n{READ_BACK}")   # both read back
    first, second = food_today(user)
    asked = chat.send("no, it was 3 eggs", 13, 6, [
        call("correct_log", fixes=[{"kind": "food", "id": first["id"], "new_text": "3 eggs"}]), say("")])
    assert asked == "Which one did you mean: 2 eggs (8:00am) or 2 eggs (1:00pm)?"
    assert food_today(user) == [first, second]                                      # nothing changed
    fixed = chat.send("the 8am one", 13, 7, [
        call("correct_log", fixes=[{"kind": "food", "id": first["id"], "new_text": "3 eggs"}]), say("")])
    assert fixed.startswith("Fixed: 3 eggs")
    assert [f["raw_text"] for f in food_today(user)] == ["3 eggs", "2 eggs"]


@live
def test_live_m5b_7_two_targets(coach, user):
    chat = VoiceChat(coach, user)
    chat.note(13, 5, audio=(VOICE_DIR / "two_targets.m4a").read_bytes(), name="two_targets.m4a")
    before = food_today(user)
    asked = chat.send("no, it was 3 eggs", 13, 6)
    chat.print("M5B-7: two possible targets")
    assert len(before) == 2, entries(user)
    assert food_today(user) == before and "?" in asked                      # asked which, nothing changed
    chat.send("the 8am one", 13, 7)
    first, second = food_today(user)
    assert first["raw_text"].lower().split()[0] in ("3", "three") and second == before[1], entries(user)


# --- M5B-8: a delete by voice always asks first ------------------------------------------------------------------

def test_m5b_8_a_delete_by_voice_asks_first_even_with_asking_off(coach, user, chat_model, heard):
    db.set_setting(1, "ask_before_changes", 0)
    chat = VoiceChat(coach, user, chat_model)
    chat.send("had toast at 8", 8, 5, [call("log_food", text="toast", time_text="8"), say("Logged toast.")])
    [toast] = food_today(user)
    heard.texts = ["remove the toast from my log"]
    asked = chat.note(8, 6, [call("remove_food", entry_ids=[toast["id"]]), say("")])
    assert asked == "I'll remove toast (8:00am) from your log. OK?"           # by voice: always asked
    assert chat.buttons == ["Yes", "No"]
    assert food_today(user) == [toast]
    assert chat.send("yes", 8, 7) == "Removed toast (8:00am) from your log."
    chat.send("had toast at 8", 8, 8, [call("log_food", text="toast", time_text="8"), say("Logged toast.")])
    [again] = food_today(user)
    typed = chat.send("remove the toast from my log", 8, 9, [call("remove_food", entry_ids=[again["id"]]), say("")])
    assert typed == "Removed toast (8:00am) from your log." and food_today(user) == []   # typed: their setting


@live
def test_live_m5b_8_delete_by_voice(coach, user):
    db.set_setting(1, "ask_before_changes", 0)
    chat = VoiceChat(coach, user)
    chat.send("had toast at 8", 8, 5)
    reply = chat.note(8, 6, audio=(VOICE_DIR / "remove.m4a").read_bytes(), name="remove.m4a")
    chat.print("M5B-8: a delete by voice")
    assert reply.endswith("OK?") and len(food_today(user)) == 1


# --- M5B-9: the same delivery twice is handled once ---------------------------------------------------------------

class FakeChannel:
    name = "telegram"

    def __init__(self):
        self.sent = []

    async def send(self, address, text, buttons=None):
        self.sent.append((address, text))


def deliver(coach, user, message_id, audio_bytes=b"fake audio", name="voice.ogg", hour=8):
    async def fetch():
        return audio_bytes
    inbound = Inbound("telegram", str(user.telegram_chat_id or "1"), message_id, at(hour),
                      audio=Audio(4, name, fetch))
    return inbound


def test_m5b_9_a_repeated_delivery_logs_once(coach, user, chat_model, heard, monkeypatch):
    monkeypatch.setattr(users, "for_telegram_chat", lambda chat_id: users.default())
    heard.texts = ["had 2 eggs and toast for breakfast"]
    chat_model.script.extend([call("log_food", text="2 eggs and toast", time_text=None), say("")])
    channel = FakeChannel()
    note = deliver(coach, user, "tg-501")
    first = asyncio.run(receive(coach, channel, note))
    again = asyncio.run(receive(coach, channel, note))                       # a retried webhook
    assert first.startswith("Logged: 2 eggs and toast") and again is None
    assert len(channel.sent) == 1 and heard.calls == 1 and entries(user) == [("2 eggs and toast", 450)]


@live
def test_live_m5b_9_a_repeated_delivery(coach, user, monkeypatch):
    monkeypatch.setattr(users, "for_telegram_chat", lambda chat_id: users.default())
    channel = FakeChannel()
    note = deliver(coach, user, "tg-502", (VOICE_DIR / "clear_food.m4a").read_bytes(), "clear_food.m4a")
    asyncio.run(receive(coach, channel, note))
    asyncio.run(receive(coach, channel, note))
    runs = [r for r in db.recent_runs(50) if r["kind"] == "transcribe"]
    assert len(channel.sent) == 1 and len(runs) == 1 and len(food_today(user)) == 1


# --- M5B-10: the transcriber is down -----------------------------------------------------------------------------

class DownClient:
    class audio:
        class transcriptions:
            @staticmethod
            def create(**kwargs):
                raise ConnectionError("https://api.example/v1/audio?api_key=sk-secret-value")


def test_m5b_10_the_transcriber_down_says_so_and_saves_nothing(coach, user, chat_model, monkeypatch):
    monkeypatch.setattr(models, "audio_client", lambda: DownClient())
    reply = VoiceChat(coach, user, chat_model).note(9, 0)
    assert reply == VOICE_DOWN and chat_model.seen == [] and entries(user) == []
    [run] = [r for r in db.recent_runs(5) if r["kind"] == "transcribe"]
    assert '"error": "ConnectionError"' in run["output_json"] and "sk-secret-value" not in run["output_json"]


@live
def test_live_m5b_10_the_transcriber_refuses(coach, user, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-not-a-real-key")       # a real refusal (401) from the provider
    reply = VoiceChat(coach, user).note(9, 0, audio=(VOICE_DIR / "clear_food.m4a").read_bytes(), name="a.m4a")
    assert reply == VOICE_DOWN and entries(user) == []


# --- the voice step itself --------------------------------------------------------------------------------------

class RecordingClient:
    def __init__(self, text):
        self.seen = []
        client = self

        class Transcriptions:
            @staticmethod
            def create(**kwargs):
                client.seen.append(kwargs)
                return type("Result", (), {"text": text})()
        self.audio = type("Audio", (), {"transcriptions": Transcriptions})()


def test_transcribe_sends_the_audio_with_their_foods_as_keywords_and_records_a_priced_run(temp_db, monkeypatch):
    user = users.default()
    db.add_food(1, "masala dosa", {"entry_type": "meal", "est_calories": 400}, datetime.now(user.tz))
    client = RecordingClient("  had a masala dosa  ")
    monkeypatch.setattr(models, "audio_client", lambda: client)
    assert voice.transcribe(user, b"\x00\x01", "voice.ogg", 30) == "had a masala dosa"
    [sent] = client.seen
    assert sent["model"] == "gpt-transcribe" and sent["file"] == ("voice.ogg", b"\x00\x01")
    assert sent["keywords"][:4] == ["HIIT", "Oura", "Whoop", "readiness"] and "masala dosa" in sent["keywords"]
    [run] = [r for r in db.recent_runs(5) if r["kind"] == "transcribe"]
    assert run["audio_seconds"] == 30 and "masala" not in run["output_json"]      # the run never holds the text
    assert models.cost("gpt-transcribe", None, None, 30) == pytest.approx(0.00225)


def test_keywords_never_carry_what_the_api_refuses(temp_db, monkeypatch):
    user = users.default()
    db.add_food(1, "poha <with> peanuts\nand chai", {"entry_type": "meal", "est_calories": 300}, datetime.now(user.tz))
    assert all(not set("<>\r\n") & set(word) for word in voice.keywords(user))


def test_a_change_from_a_voice_note_always_asks(temp_db, monkeypatch):
    from core.tools import Turn
    user = users.default()
    db.set_setting(1, "ask_before_changes", 0)
    user = users.default()
    typed = Turn(user, at(9), at(9).date(), None, True)
    spoken = Turn(user, at(9), at(9).date(), None, True, "voice")
    monkeypatch.setitem(changes.APPLY, "test_change", lambda u, a, n, f: "applied")
    assert changes.propose(typed, "test_change", {}, "do it")["waiting"] is False
    assert changes.propose(spoken, "test_change", {}, "do it")["waiting"] is True


# --- language mixes and a misheard number (live only: the transcriber is what's tested) ----------------------------

@live
@pytest.mark.parametrize("note, food_word", [("hindi_mix", "paratha"), ("telugu_mix", "idli")])
def test_live_english_mixed_with_hindi_and_telugu_is_logged_with_an_english_reply(coach, user, note, food_word):
    chat = VoiceChat(coach, user)
    reply = chat.note(9, 0, audio=(VOICE_DIR / f"{note}.m4a").read_bytes(), name=f"{note}.m4a")
    chat.print(f"voice: {note}")
    assert entries(user), "nothing was logged"
    assert reply.startswith("Logged") and reply.endswith(READ_BACK)
    assert reply.isascii(), "the reply is in English"


@live
def test_live_a_misheard_amount_is_never_saved_as_heard(coach, user):
    chat = VoiceChat(coach, user)                     # the transcriber hears "Had free eggs and toast"
    reply = chat.note(8, 0, audio=(VOICE_DIR / "unclear_amount.m4a").read_bytes(), name="unclear_amount.m4a")
    chat.print("voice: free eggs")
    assert not any("free" in text.lower() for text, _ in entries(user)), entries(user)
    assert entries(user) or "?" in reply                # logged as eggs, or asked about the amount


@live
def test_live_a_workout_past_the_range_is_not_saved_and_asked_with_its_number(coach, user):
    reply = VoiceChat(coach, user).note(11, 0, audio=(VOICE_DIR / "long_run_hold.m4a").read_bytes(), name="walk.m4a")
    # held by add_manual_workout ("Did you say a 250-min walk? …"), or mark_done's offer to add it: both ask first
    assert "250" in reply and reply.rstrip().endswith("?"), reply
    assert db.manual_workouts_between(1, at(0), at(23)) == []
