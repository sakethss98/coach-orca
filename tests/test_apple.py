"""Apple Watch (connectors/apple.py, core/apple.py, POST /ingest/apple): sample payloads as the shortcuts send them
(strings, units inside values, newest first, no date filter), multi-device rules, and the endpoint."""
import asyncio
import json
import threading
from datetime import timedelta

import pytest

from connectors import apple as adapter
from core import apple, commands, daily, db, onboarding, sources, users
from core.workout_merge import merge
from tests.conftest import needs_fixtures
from tests.test_replay import at, coach  # noqa: F401  (fixture)

pytestmark = needs_fixtures
WATCH = "Sam's Apple Watch"


def iso(h, m=0, day_back=0):
    return (at(h, m) - timedelta(days=day_back)).isoformat()


def sample(start, end, value, source=WATCH):
    return {"start": start, "end": end, "value": value, "source": source}


def newest_first(samples):
    return sorted(samples, key=lambda s: s["start"], reverse=True)


MORNING = {
    "kind": "morning", "sent_at": iso(6, 40),
    "sleep": newest_first([
        sample(iso(22, 30, 1), iso(23, 0, 1), "In Bed"),
        sample(iso(23, 0, 1), iso(2, 0), "Core"),
        sample(iso(1, 30), iso(3, 0), "Deep"),                          # overlaps the one before
        sample(iso(3, 0), iso(3, 20), "Awake"),
        sample(iso(3, 20), iso(6, 20), "REM"),
        sample(iso(23, 0, 3), iso(6, 0, 2), "Core"),                    # two nights ago: another day
    ]),
    "hrv": newest_first([sample(iso(2), iso(2), "50 ms"), sample(iso(4), iso(4), "60 ms"),
                         sample(iso(12, 0, 1), iso(12, 0, 1), "90 ms")]),
    "resting_hr": newest_first([sample(iso(5), iso(5), "55 bpm"), sample(iso(6), iso(6), "52 bpm")]),
    "steps": newest_first([sample(iso(8, 0, 1), iso(8, 30, 1), "3,000 count", "Sam's iPhone"),
                           sample(iso(8, 5, 1), iso(8, 25, 1), "2,800 count"),
                           sample(iso(12, 0, 1), iso(12, 10, 1), "1,000 count")]),
}
LOCKED = {"kind": "morning", "sent_at": iso(6, 40), "sleep": [], "hrv": [], "resting_hr": [], "steps": []}


def minutes_of(start_h, start_m, n):
    t = at(start_h, start_m)
    return newest_first([sample((t + timedelta(minutes=i)).isoformat(), (t + timedelta(minutes=i + 1)).isoformat(),
                                "1:00") for i in range(n)])


def workout(kind="run", start=(7, 0), n=42, sent=(7, 43), hr="152 count/min", dist="0.2 mi"):
    t = at(*start)
    return {"kind": "workout_ended", "workout_type": kind, "sent_at": iso(*sent),
            "exercise_minutes": minutes_of(*start, n),
            "heart_rate": newest_first([sample((t + timedelta(minutes=i)).isoformat(),
                                               (t + timedelta(minutes=i)).isoformat(), hr) for i in range(0, n, 5)]),
            "active_energy": newest_first([sample((t + timedelta(minutes=i)).isoformat(),
                                                  (t + timedelta(minutes=i + 1)).isoformat(), "10 kcal")
                                           for i in range(n)]),
            "distance": newest_first([sample((t + timedelta(minutes=i)).isoformat(),
                                             (t + timedelta(minutes=i + 1)).isoformat(), dist) for i in range(n)])}


def person(chat: str, devices: list[str], **answers):
    p = users.get(db.add_user(chat, "P"))
    users.update_rules(p, {"devices": devices})
    db.set_setting(p.id, "wearable", devices[0] if devices else "none")
    for k, v in {"preferred_time": "morning", "wake_time": "06:30", "bedtime": "22:30", **answers}.items():
        db.set_profile(p.id, k, v)
        onboarding.apply(users.get(p.id), k, v)
    db.set_onboarding(p.id, onboarding.DONE, at(6))
    return users.get(p.id)


# --- the morning payload ----------------------------------------------------------------------------------------------

def test_sleep_hrv_resting_hr_and_steps_from_strings(user):
    w = person("801", ["apple_watch"])
    result = apple.ingest(w, MORNING, at(6, 40))
    day = db.health_day(w.id, at(6).date(), "apple_watch")
    assert result["last_night"] is True
    assert day["sleep_hours"] == pytest.approx(7.0)                    # 23:00-3:00 merged + 3:20-6:20, no awake/in bed
    assert (day["bedtime"], day["wake"], day["sleep_from"]) == (iso(23, 0, 1), iso(6, 20), "apple_watch")
    assert day["hrv_ms"] == 55.0 and day["resting_hr"] == 52             # overnight only; the overnight low
    yesterday = db.health_day(w.id, at(6).date() - timedelta(days=1), "apple_watch")
    assert yesterday["steps"] == 3800                                   # the watch only, never iPhone + watch


def test_an_empty_locked_phone_payload_asks_how_they_slept(user):
    w = person("802", ["apple_watch"])
    result = apple.ingest(w, LOCKED, at(6, 40))
    assert result["status"] == "saved" and result["last_night"] is False
    box = []
    daily.tick(w, at(6, 45), box.append)
    assert box[0].text.endswith("Open Health once after you wake so I can read last night.")
    assert {b.row for b in box[0].buttons} == {"energy", "soreness", "sleep"}


def test_with_last_nights_sleep_only_energy_and_soreness_are_asked(user):
    w = person("803", ["apple_watch"])
    apple.ingest(w, MORNING, at(6, 40))
    box = []
    daily.tick(w, at(6, 45), box.append)
    assert box[0].text == "Morning! How's your energy (1–5) and soreness (0–5)?"
    assert db.daily_checkin(w.id, at(6).date())["sleep_hours"] == pytest.approx(7.0)


def test_two_morning_payloads_on_one_day_keep_the_one_with_more_data(user):
    w = person("804", ["apple_watch"])
    apple.ingest(w, MORNING, at(6, 40))
    catch_up = {**LOCKED, "sent_at": iso(9), "sleep": MORNING["sleep"][:1]}
    apple.ingest(w, catch_up, at(9))
    assert db.health_day(w.id, at(6).date(), "apple_watch")["sleep_hours"] == pytest.approx(7.0)


def test_oura_sleep_copied_into_apple_health_is_dropped_and_whoop_sleep_is_used(user):
    copied = {**LOCKED, "sleep": [sample(iso(23, 30, 1), iso(6, 0), "Asleep", "Oura")]}
    ring = person("805", ["oura", "apple_watch"])
    apple.ingest(ring, copied, at(6, 40), use_fixtures=True)
    assert not (db.health_day(ring.id, at(6).date(), "apple_watch") or {}).get("sleep_hours")   # we read Oura directly
    strap = person("806", ["whoop", "apple_watch"])
    apple.ingest(strap, {**copied, "sleep": [sample(iso(23, 30, 1), iso(6, 0), "Asleep", "WHOOP")]}, at(6, 40))
    day = db.health_day(strap.id, at(6).date(), "apple_watch")
    assert day["sleep_hours"] == pytest.approx(6.5) and day["sleep_from"] == "whoop"         # which source won


# --- the workout_ended payload ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind, ours", [("run", "easy_run"), ("strength", "strength"), ("hiit", "HIIT"),
                                        ("other", "other")])
def test_each_workout_type_is_taken_as_sent(user, kind, ours):
    w = person(f"81{len(kind)}", ["apple_watch"])
    saved = apple.ingest(w, workout(kind), at(7, 45))["workout"]
    assert saved["workout_type"] == ours and saved["start"] == at(7, 0) and saved["end"] == at(7, 42)
    assert (saved["minutes"], saved["intensity"], saved["kcal"]) == (42, "hard", 420)
    assert saved["distance_km"] == pytest.approx(42 * 0.2 * adapter.KM_PER_MILE, abs=0.01)


def test_no_exercise_minutes_means_sent_at_is_the_end_and_no_duration(user):
    w = person("820", ["apple_watch"])
    saved = apple.ingest(w, {**workout("strength"), "exercise_minutes": []}, at(7, 45))["workout"]
    assert saved["end"] == at(7, 43) and saved["minutes"] is None and saved["recorded"] is False


def test_a_repeated_workout_payload_is_ignored(user):
    w = person("821", ["apple_watch"])
    assert apple.ingest(w, workout(), at(7, 45))["status"] == "saved"
    assert apple.ingest(w, {**workout(), "sent_at": iso(7, 50)}, at(7, 50))["status"] == "duplicate"
    resent = {**workout(), "heart_rate": [], "sent_at": iso(7, 52)}                  # other data, the same window
    assert apple.ingest(w, resent, at(7, 52))["status"] == "duplicate"


def test_apple_and_oura_recording_the_same_run_are_one_workout_with_one_message(user, patch_oura, coach):
    patch_oura(workouts=[("running", "07:02", "07:40")])
    w = person("822", ["oura", "apple_watch"])
    saved = apple.ingest(w, workout(), at(7, 45), use_fixtures=True)["workout"]
    import today
    items = today.day_activity(w, at(7).date(), today.fetch_oura(w, at(7).date(), True, at(8)),
                               w.goals()["activity"])[at(7).date().isoformat()]
    runs = [i for i in items if i["minutes"] >= 30]
    assert len(runs) == 1 and runs[0]["source"] == "apple_watch" and runs[0]["also_from"] == ["oura"]
    from core import post_workout
    assert post_workout.first_time(w, saved, at(7, 45)) is True
    assert post_workout.first_time(w, {"start": iso(7, 2), "end": iso(7, 40)}, at(8)) is False   # Oura's copy


def test_a_chat_log_over_a_device_workout_is_merged_and_gets_no_second_message(user):
    from core import post_workout
    w = person("823", ["apple_watch"])
    saved = apple.ingest(w, workout(), at(7, 45))["workout"]
    post_workout.first_time(w, saved, at(7, 45))
    chat = {"source": "manual", "workout_type": "easy_run", "start": iso(7, 5), "end": iso(7, 40)}
    assert len(merge([{**saved, "source": "apple_watch"}, chat])) == 1
    assert post_workout.first_time(w, chat, at(8)) is False


# --- choices, tokens, the endpoint -----------------------------------------------------------------------------------

def test_one_source_per_metric_and_an_override_in_chat(user, coach, chat_model):
    from tests.conftest import call, say
    from tests.test_replay import Chat
    w = person("824", ["oura", "apple_watch"])
    assert sources.for_metric(w, "sleep", True)["key"] == "oura"                       # the ring before the watch
    assert sources.for_metric(w, "activity", True)["key"] == "apple_watch"             # steps: the watch
    reply = Chat(coach, w, chat_model).send("take my sleep from the watch instead of the ring", 9, 0, [
        call("set_data_source", metric="sleep", device="watch"), say("")])
    assert reply == "Got it: sleep from your Apple Watch from now on."
    assert sources.for_metric(users.get(w.id), "sleep", True)["key"] == "apple_watch"


def test_a_token_writes_only_to_its_own_person_and_delete_revokes_it(user, coach):
    a, b = person("825", ["apple_watch"]), person("826", ["apple_watch"])
    token_a = apple.token_for(a, at(9))
    assert apple.user_for(f"Bearer {token_a}") == a.id != b.id
    apple.ingest(users.get(apple.user_for(f"Bearer {token_a}")), MORNING, at(6, 40))
    assert db.health_day(b.id, at(6).date(), "apple_watch") is None
    new = commands.token_reply(a, "new", at(9)).text.splitlines()[1]
    assert apple.user_for(f"Bearer {token_a}") is None and apple.user_for(f"Bearer {new}") == a.id
    db.delete_user_data(a.id)
    assert apple.user_for(f"Bearer {new}") is None


def test_the_endpoint_logs_without_health_values_and_sends_the_message_once(user, coach):
    from server import apple_ingest

    class Channel:
        name = "telegram"
        sent = []

        async def send(self, address, text, buttons=None):
            self.sent.append(text)

    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    w = person("827", ["apple_watch"])
    channel = Channel()
    handle = apple_ingest(coach, channel, loop, True)
    token = apple.token_for(w, at(9))
    code, body = asyncio.run(handle(f"Bearer {token}", json.dumps(workout()).encode(), at(7, 45)))
    assert (code, body["status"]) == (200, "saved") and len(channel.sent) == 1
    assert channel.sent[0].splitlines()[-1].startswith("In the next hour: 20–25 g protein")
    asyncio.run(handle(f"Bearer {token}", json.dumps({**workout(), "sent_at": iso(7, 47)}).encode(), at(7, 47)))
    assert len(channel.sent) == 1                                                       # the same window: no repeat
    assert asyncio.run(handle("Bearer wrong", b"{}"))[0] == 401
    assert asyncio.run(handle(f"Bearer {token}", b"not json"))[0] == 400
    with db.connect() as conn:
        details = " ".join(r["detail"] or "" for r in conn.execute("SELECT detail FROM ingest_log"))
    assert "152" not in details and "kcal" not in details and "bpm" not in details      # counts only
    loop.call_soon_threadsafe(loop.stop)


# --- the Mac's tunnel: only POST /ingest/apple; the address in config/public.yaml ----------------------------------

def test_the_tunnel_listener_serves_only_ingest_and_the_guide(user, coach):
    from starlette.testclient import TestClient
    from server import apple_ingest, ingest_only_app

    class Channel:
        name = "telegram"

        async def send(self, address, text, buttons=None):
            pass

    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    client = TestClient(ingest_only_app(apple_ingest(coach, Channel(), loop, True)))
    for method, path in [("get", "/healthz"), ("post", "/webhooks/telegram"), ("get", "/status"), ("get", "/"),
                         ("get", "/ingest/apple"), ("get", "/admin")]:
        assert getattr(client, method)(path).status_code in (404, 405), path
    guide = client.get("/guide/apple")
    assert guide.status_code == 200 and guide.text.startswith("# Apple Watch")                # static, no data
    assert client.post("/ingest/apple", headers={"Authorization": "Bearer wrong"}, content=b"{}").status_code == 401
    w = person("828", ["apple_watch"])
    token = apple.token_for(w, at(9))
    ok = client.post("/ingest/apple", headers={"Authorization": f"Bearer {token}"}, json={"kind": "ping"})
    assert ok.status_code == 200 and ok.json() == {"status": "ok", "detail": "token works"}
    with db.connect() as conn:
        logged = [tuple(r) for r in conn.execute("SELECT user_id, kind, status FROM ingest_log ORDER BY id")]
    assert logged[-2:] == [(None, None, "refused"), (w.id, "ping", "ok")]
    assert db.health_day(w.id, at(9).date(), "apple_watch") is None              # a ping saves nothing
    loop.call_soon_threadsafe(loop.stop)


def test_the_token_reply_names_the_address_from_config(user, monkeypatch):
    from core import public
    w = person("829", ["apple_watch"])
    monkeypatch.setattr(public, "settings", lambda: {"base_url": "https://some-words.trycloudflare.com/"})
    text = commands.token_reply(w, "", at(9)).text
    assert text.splitlines()[-1] == "Shortcut address: https://some-words.trycloudflare.com/ingest/apple"
    assert public.guide_url() == "https://some-words.trycloudflare.com/guide/apple"
    monkeypatch.setattr(public, "settings", lambda: {"base_url": ""})
    assert commands.token_reply(w, "", at(9)).text.splitlines()[-1] == commands.NO_ADDRESS
    assert public.guide_url() is None                                                        # no broken link
