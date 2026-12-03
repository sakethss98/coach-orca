"""Apple Watch through iOS Shortcuts (core/apple.py, POST /ingest/apple): sample payloads in, all math in code."""
import asyncio
import json
import threading
from datetime import timedelta

import pytest

from core import apple, commands, daily, db, onboarding, post_workout, users
from core.replies import Reply
from tests.conftest import needs_fixtures
from tests.test_replay import at, coach  # noqa: F401  (fixture)

pytestmark = needs_fixtures


def iso(h, m=0, day_back=0):
    return (at(h, m) - timedelta(days=day_back)).isoformat()


MORNING = {
    "kind": "morning", "sent_at": iso(6, 40),
    "sleep": [
        {"start": iso(22, 30, 1), "end": iso(23, 0, 1), "value": "InBed"},          # in bed: not sleep
        {"start": iso(23, 0, 1), "end": iso(2, 0), "value": "Core"},
        {"start": iso(1, 30), "end": iso(3, 0), "value": "Deep"},                    # overlaps the one before
        {"start": iso(3, 0), "end": iso(3, 20), "value": "Awake"},                   # awake: not sleep
        {"start": iso(3, 20), "end": iso(6, 20), "value": "REM"},
    ],
    "hrv": [{"start": iso(2), "value": 50}, {"start": iso(4), "value": 60}, {"start": iso(12, 0, 1), "value": 90}],
    "resting_hr": [{"start": iso(5), "value": 55}, {"start": iso(6), "value": 52}],
    "steps": [
        {"start": iso(8, 0, 1), "end": iso(8, 30, 1), "value": 3000},               # the iPhone
        {"start": iso(8, 5, 1), "end": iso(8, 25, 1), "value": 2800},               # the Watch, the same walk
        {"start": iso(12, 0, 1), "end": iso(12, 10, 1), "value": 1000},
    ],
}
LOCKED = {"kind": "morning", "sent_at": iso(6, 40)}                                   # a locked phone: nothing readable
WORKOUT = {"kind": "workout", "sent_at": iso(8, 0),
           "workout": {"type": "Outdoor Run", "start": iso(7, 0), "end": iso(7, 42), "duration_min": 42,
                       "active_kcal": 410, "distance_km": 6.8}}


@pytest.fixture
def watcher(user):
    p = users.get(db.add_user("801", "A"))
    db.set_setting(p.id, "wearable", "apple_watch")
    for k, v in {"preferred_time": "morning", "wake_time": "06:30", "bedtime": "22:30"}.items():
        db.set_profile(p.id, k, v)
        onboarding.apply(users.get(p.id), k, v)
    db.set_onboarding(p.id, onboarding.DONE, at(6))
    return users.get(p.id)


def test_sleep_is_asleep_samples_only_without_overlaps_on_a_6pm_to_6pm_day(watcher):
    days = apple.morning(MORNING, watcher.tz, at(6, 40))
    today = days[at(6).date()]
    assert today["sleep_hours"] == pytest.approx(7.0)          # 23:00-3:00 merged (4 h) + 3:20-6:20 (3 h)
    assert today["bedtime"] == iso(23, 0, 1) and today["wake"] == iso(6, 20)
    assert today["hrv_ms"] == 55.0                             # while asleep only (not yesterday noon's 90)
    assert today["resting_hr"] == 52                           # the latest
    assert days[at(6).date() - timedelta(days=1)]["steps"] == 4000      # iPhone + Watch counted once


def test_an_empty_locked_phone_payload_saves_nothing_and_never_fails(watcher):
    result = apple.ingest(watcher, LOCKED, at(6, 40))
    assert result["status"] == "saved" and result["no_sleep"] is True and result["days"] == {}
    broken = {"kind": "morning", "sleep": [{"start": "garbage"}, "not a dict", {"value": "Core"}],
              "steps": [{"start": iso(9), "end": iso(9, 5), "value": "12 count"}]}
    assert apple.ingest(watcher, broken, at(9, 10))["status"] == "saved"
    assert db.apple_day(watcher.id, at(9).date())["steps"] == 12


def test_a_workout_is_saved_and_named_ours():
    w = apple.workout(WORKOUT, at(7).tzinfo)
    assert (w["workout_type"], w["minutes"], w["distance_km"]) == ("easy_run", 42, 6.8)
    long = apple.workout({"workout": {**WORKOUT["workout"], "duration_min": 95, "end": iso(8, 35)}}, at(7).tzinfo)
    assert long["workout_type"] == "long_run"
    assert apple.workout({"workout": {"type": "Running"}}, at(7).tzinfo) is None          # no times: nothing


def test_the_same_payload_twice_is_ignored(watcher):
    assert apple.ingest(watcher, WORKOUT, at(8))["status"] == "saved"
    again = {**WORKOUT, "sent_at": iso(8, 5)}                                         # only sent_at differs
    assert apple.ingest(watcher, again, at(8, 5))["status"] == "duplicate"
    from connectors.manual import ManualSource
    assert len(ManualSource().workouts(watcher, at(8).date())) == 1


def test_tokens_new_token_revokes_the_old_and_the_rate_limit(watcher):
    first = apple.token_for(watcher, at(9))
    assert apple.token_for(watcher, at(9)) == first and apple.user_for(f"Bearer {first}") == watcher.id
    reply = commands.token_reply(watcher, "new", at(9))
    second = reply.text.splitlines()[1]
    assert second != first and apple.user_for(f"Bearer {first}") is None and apple.user_for(f"Bearer {second}") == watcher.id
    assert [b.data for b in reply.buttons] == ["/token new"]
    for n in range(apple.settings()["rate_limit_per_hour"]):
        db.log_ingest(watcher.id, "morning", str(n), "saved", "", at(9, 0))
    assert apple.rate_limited(watcher, at(9, 30)) and not apple.rate_limited(watcher, at(10, 30))


def test_watch_sleep_fills_the_sleep_answer_and_no_sleep_adds_the_line(watcher, user):
    apple.ingest(watcher, MORNING, at(6, 40))
    box = []
    daily.tick(watcher, at(6, 45), box.append)
    assert box[0].text == "Morning! How's your energy (1–5) and soreness (0–5)?"            # sleep came from the watch
    assert {b.row for b in box[0].buttons} == {"energy", "soreness"}
    other = users.get(db.add_user("802", "B"))
    db.set_setting(other.id, "wearable", "apple_watch")
    for k, v in {"preferred_time": "morning", "wake_time": "06:30", "bedtime": "22:30"}.items():
        db.set_profile(other.id, k, v)
    db.set_onboarding(other.id, onboarding.DONE, at(6))
    apple.ingest(users.get(other.id), LOCKED, at(6, 40))
    box = []
    daily.tick(users.get(other.id), at(6, 45), box.append)
    assert box[0].text.endswith("Open Health once after you wake so the shortcut can read it.")
    assert {b.row for b in box[0].buttons} == {"energy", "soreness", "sleep"}


# --- the post-workout message ---------------------------------------------------------------------------------------

def test_praise_matches_the_day_and_late_arrivals_say_when():
    hard_plan, easy_plan = {"type": "HIIT"}, {"type": "easy_run"}
    end = at(7, 42)
    assert post_workout.praise(hard_plan, "HIIT", 30, False, end) == "Strong work: you got the hard one in."
    assert post_workout.praise(easy_plan, "easy_run", 40, False, end) == "Nice, you kept the easy day easy."
    assert post_workout.praise(None, "easy_run", 42, False, end) == "Your 42-min easy run is in. Nice."
    assert post_workout.praise(easy_plan, "easy_run", 40, True, end) == "Nice, you kept the easy day easy (7:42am)."
    assert "just now" not in post_workout.praise(None, "walk", 30, True, end)


def test_an_apple_workout_gets_the_post_workout_message_through_the_endpoint(watcher, coach):
    from server import apple_ingest

    class Channel:
        name = "telegram"
        sent = []

        async def send(self, address, text, buttons=None):
            self.sent.append(text)

    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    with db.connect() as conn:
        conn.execute("UPDATE users SET telegram_chat_id = '801' WHERE id = ?", (watcher.id,))
    channel = Channel()
    handle = apple_ingest(coach, channel, loop, True)
    token = apple.token_for(watcher, at(9))
    code, body = asyncio.run(handle(f"Bearer {token}", json.dumps(WORKOUT).encode(), at(8)))
    assert (code, body["status"]) == (200, "saved")
    assert channel.sent and channel.sent[0].splitlines()[1].startswith("In the next hour: 20–25 g protein")
    assert asyncio.run(handle("Bearer wrong", b"{}"))[0] == 401
    assert asyncio.run(handle(f"Bearer {token}", b"not json"))[0] == 400
    with db.connect() as conn:
        statuses = [r["status"] for r in conn.execute("SELECT status FROM ingest_log").fetchall()]
    assert statuses.count("refused") == 2 and "saved" in statuses
    loop.call_soon_threadsafe(loop.stop)
    assert isinstance(post_workout.build(watcher, {**apple.workout(WORKOUT, watcher.tz)}, at(9)), Reply)
