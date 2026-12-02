"""Fix pass 1 scenarios (docs/scenarios.md, FP1-*)."""
from core import classifier, db
from tests.conftest import call, judge, live, say
from tests.test_replay import Chat, assert_rules, coach, food_today  # noqa: F401  (fixtures)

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
