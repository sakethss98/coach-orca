"""Fresh wearable data (Fix pass 1, BUG-9; core/freshness.py): refetch on a data question when our copy is over
15 minutes old, "as of" under health numbers, what changed, the sync hint and the evening-nap note."""
import copy
from datetime import datetime, time, timedelta

from connectors import oura
from core import db, freshness
from core.sources import entries

OURA = entries()["oura"]                       # the lines come from the source's config entry
AS_OF, NAP_EVENING, SYNC_HINT = OURA["as_of"], OURA["nap_evening"], OURA["sync_hint"]
from tests.conftest import call, needs_fixtures, say
from tests.test_replay import Chat, coach  # noqa: F401  (fixture)

pytestmark = needs_fixtures

RAW = oura.load_fixtures()
DAY = oura.latest_day(RAW)


def at(hour, minute=0, tz=None):
    from core.users import default
    return datetime.combine(DAY, time(hour, minute), tz or default().tz)


def readiness(raw, day=DAY):
    return oura.daily_metrics(raw, day)["readiness_score"]


def cached(user, minutes_ago, readiness_score):
    """Our copy, fetched `minutes_ago`, with today's readiness set to `readiness_score`."""
    raw = copy.deepcopy(RAW)
    for record in raw["daily_readiness"]["data"]:
        if record["day"] == DAY.isoformat():
            record["score"] = readiness_score
    now = at(9)
    db.save_oura_cache(user.id, DAY - timedelta(days=7), DAY + timedelta(days=1), raw, now - timedelta(minutes=minutes_ago))


def test_a_stale_copy_is_refetched_and_the_change_is_said(user):
    real = readiness(RAW)
    cached(user, 30, real - 7)
    fresh = freshness.before_answer(user, DAY, at(9), use_fixtures=True)
    assert fresh["changed"] == [["readiness_score", real - 7, real]]
    assert readiness(db.get_oura_cache(user.id)["raw"]) == real
    lines = freshness.lines(fresh, "check my metrics", f"Readiness is {real} today.", {float(real)}, at(9), user.tz)
    assert lines == [f"Updated from Oura: readiness {real - 7} → {real}.", AS_OF.format(time="9:00am")]


def test_a_fresh_copy_is_not_refetched(user):
    cached(user, 5, 42)
    fresh = freshness.before_answer(user, DAY, at(9), use_fixtures=True)
    assert fresh["changed"] == [] and readiness(db.get_oura_cache(user.id)["raw"]) == 42
    assert datetime.fromisoformat(fresh["as_of"]) == at(9) - timedelta(minutes=5)


def test_as_of_only_under_health_numbers(user):
    fresh = {"as_of": at(8, 15).isoformat(), "changed": [], "missing_today": False, "source": "oura"}
    assert freshness.lines(fresh, "how did I sleep?", "Sleep score 78, a solid night.", {78.0}, at(9), user.tz) == \
        [AS_OF.format(time="8:15am")]
    assert freshness.lines(fresh, "how did I sleep?", "An easy 30-min run is fine.", {78.0}, at(9), user.tz) == []
    assert freshness.lines(fresh, "how did I sleep?", "Sleep 78, as of this morning.", {78.0}, at(9), user.tz) == []


def test_missing_today_gets_the_sync_hint(user):
    fresh = freshness.before_answer(user, DAY + timedelta(days=1), at(9), use_fixtures=True)
    assert fresh["missing_today"]
    assert freshness.lines(fresh, "check my metrics", "Nothing for today yet.", set(), at(9), user.tz) == [SYNC_HINT]


def test_a_nap_before_the_evening_gets_the_sync_hint_and_after_it_the_nap_note(user):
    fresh = {"as_of": at(9).isoformat(), "changed": [], "missing_today": False, "source": "oura"}
    assert freshness.lines(fresh, "I had a nap, is it updated?", "Readiness is 80.", set(), at(15), user.tz) == \
        [SYNC_HINT]
    assert freshness.lines(fresh, "I had a nap, is it updated?", "Readiness is 80.", set(), at(20, 15), user.tz) == \
        [NAP_EVENING]


def test_only_data_questions_refetch():
    assert freshness.wanted("check my metrics", ["other"]) and freshness.wanted("too late for a run?", ["training"])
    assert freshness.wanted("anything", ["recovery_sleep"])
    assert not freshness.wanted("had poha and chai", ["logging"])


def test_no_wearable_no_lines(user, monkeypatch):
    monkeypatch.setattr(freshness.Health, "connected", lambda self, u: False)
    assert freshness.before_answer(user, DAY, at(9), use_fixtures=True) is None
    assert freshness.lines(None, "check my metrics", "Readiness 80.", {80.0}, at(9), user.tz) == []


def test_a_data_question_in_chat_gets_as_of_and_what_changed(coach, user, chat_model):
    real = readiness(RAW)
    cached(user, 30, real - 7)
    reply = Chat(coach, user, chat_model).send("How did I sleep this week?", 9, 0, [
        call("get_today", include_health=True), say(f"Readiness is {real} today, up from your week.")])
    assert reply.splitlines()[-2:] == [f"Updated from Oura: readiness {real - 7} → {real}.",
                                       AS_OF.format(time="9:00am")]


def test_a_code_line_takes_one_of_the_three(coach, user, chat_model, patch_oura):
    """2026-12-02: the 3 lines are what they see. The sync hint is code's, so the model gets 2."""
    raw = patch_oura()
    for endpoint in ("daily_readiness", "daily_sleep"):
        raw[endpoint]["data"] = [r for r in raw[endpoint]["data"] if r["day"] != DAY.isoformat()]
    three = "Nothing for today yet.\nYesterday looked steady.\nAn easy day is a safe bet."
    two = "Nothing for today yet.\nAn easy day is a safe bet."
    reply = Chat(coach, user, chat_model).send("check my metrics", 9, 0, [
        call("get_today", include_health=True), say(three), say(two)])
    assert reply.splitlines() == ["Nothing for today yet.", "An easy day is a safe bet.", SYNC_HINT]
    asked = chat_model.seen[-1][-1].content
    assert "has 3 lines (max 2: code adds 1 line of its own)" in asked
