"""Source-agnostic messages (decided 2026-12-02; config/sources.yaml, core/sources.py): every code-written line takes
the source from the person's data, per metric, and names only sources they have connected.

The same messages for four people: an Oura user, a Whoop user who types their recovery, someone with no device,
and someone whose workouts come from one source and sleep from another (a second source added as a config entry
only, to show a new source needs no code change)."""
import copy

import pytest

from core import commands, db, freshness, sources, users
from modules.training import tools as training_tools
from modules.training.messages import done_prompt, format_why
from tests.conftest import needs_fixtures
from tests.test_replay import at

pytestmark = needs_fixtures

STRAVA = {"name": "Strava", "connection": "api", "provides": ["workouts"], "marks_workouts": True,
          "workouts_note": "Strava only has the activities you recorded or synced to it."}


@pytest.fixture
def people(user, monkeypatch):
    """{"oura", "whoop", "none", "two"} -> a user. "two" has sleep and readiness from Oura and workouts from a
    second source that exists only as a config entry."""
    config = copy.deepcopy(sources.settings())
    config["sources"]["strava"] = STRAVA
    monkeypatch.setattr(sources, "settings", lambda: config)
    whoop = users.get(db.add_user("301", "W"))
    db.set_setting(whoop.id, "wearable", "whoop")
    none = users.get(db.add_user("302", "N"))
    db.set_setting(none.id, "wearable", "none")
    two = users.get(db.add_user("303", "T"))
    db.set_setting(two.id, "wearable", "oura")
    users.update_rules(two, {"sources": {"workouts": "strava"}})
    real = sources._has
    monkeypatch.setattr(sources, "_has", lambda u, key, entry, fixtures: (key == "strava" and u.id == two.id)
                        or real(u, key, entry, fixtures))
    return {"oura": users.get(user.id), "whoop": users.get(whoop.id), "none": users.get(none.id),
            "two": users.get(two.id)}


def messages_for(person) -> dict[str, str]:
    """The code-written lines that depend on where the data comes from."""
    workouts = sources.for_metric(person, "workouts", True)
    fresh_source = sources.for_metric(person, "readiness", True) or sources.for_metric(person, "sleep", True)
    fresh = {"as_of": at(8, 15).isoformat(), "changed": [], "missing_today": True,
             "source": fresh_source["key"] if fresh_source and fresh_source.get("connection") == "api" else None}
    plan_id = db.start_plan(person.id, at(9).date(), "t", at(9))
    plan = {"workout_type": "easy_run", "duration_min": 40, "time_slot": "09:00-09:40"}
    db.finish_plan(plan_id, {}, plan, plan, [], {"comparison": {
        k: {"today": 70, "avg_7d": 72} for k in ("readiness_score", "hrv_ms", "resting_hr", "sleep_score")},
        "oura_band": {"plain": "steady"}, "band": {"changed_by_checkin": False, "plain": ""}})
    return {
        "plan's last line": done_prompt(workouts),
        "no matching workout": training_tools._not_found(training_tools._workouts_source(
            type("T", (), {"user": person, "use_fixtures": True})())) + "Want me to add it with a time?",
        "sync hint": " ".join(freshness.lines(fresh if fresh["source"] else None, "check my metrics",
                                              "Nothing for today yet.", set(), at(9), person.tz)),
        "why": format_why(db.get_plan(plan_id), sources.name(person, "readiness", True)).splitlines()[3],
        "settings": next(x for x in commands.settings_reply(person, True).text.splitlines() if x.startswith("- Your data")),
    }


def test_an_oura_user_hears_oura(people):
    m = messages_for(people["oura"])
    assert m["plan's last line"] == "Tell me when you're done, or I'll mark it from Oura when it records it."
    assert m["no matching workout"].startswith("Oura doesn't have a matching workout. Oura only shares workouts")
    assert m["sync hint"] == "Open the Oura app so it syncs, then ask me again."
    assert m["why"].startswith("Oura: readiness 70")
    assert m["settings"] == "- Your data: sleep, readiness, workouts, activity, body from Oura"


def test_a_whoop_user_who_types_recovery_never_hears_oura(people):
    m = messages_for(people["whoop"])
    assert m["plan's last line"] == "Tell me when you're done and I'll mark it."
    assert m["no matching workout"] == "Want me to add it with a time?"          # no record to check: no device named
    assert m["sync hint"] == ""                                                   # typed numbers: nothing to sync
    assert m["why"].startswith("Whoop: readiness 70")
    assert m["settings"].startswith("- Your data: readiness from Whoop; no source for sleep, workouts")


def test_someone_with_no_device_hears_what_we_do_instead(people):
    m = messages_for(people["none"])
    assert m["plan's last line"] == "Tell me when you're done and I'll mark it."
    assert m["no matching workout"] == "Want me to add it with a time?"
    assert m["sync hint"] == "" and m["why"].startswith("Your data: ")
    assert m["settings"].startswith("- Your data: nothing connected (/connect)")


def test_workouts_and_sleep_from_two_sources_name_each_for_its_own_metric(people):
    m = messages_for(people["two"])
    assert m["plan's last line"] == "Tell me when you're done, or I'll mark it from Strava when it records it."
    assert m["no matching workout"].startswith("Strava doesn't have a matching workout. Strava only has")
    assert m["sync hint"] == "Open the Oura app so it syncs, then ask me again."           # sleep: still Oura
    assert m["why"].startswith("Oura: readiness 70")
    assert m["settings"] == "- Your data: sleep, readiness, activity, body from Oura; workouts from Oura and Strava"


@pytest.mark.parametrize("who", ["oura", "whoop", "none", "two"])
def test_nobody_hears_a_source_they_dont_have(people, who):
    person = people[who]
    allowed = sources.names(person, True)
    text = " ".join(messages_for(person).values())
    for name in sources.all_device_names() - allowed:
        assert name not in text, (who, name)


def test_a_reply_naming_a_device_they_dont_have_breaks_a_rule():
    from core.reply_rules import TurnFacts, violations
    facts = TurnFacts(device_names=frozenset({"Oura"}))
    assert any("names Garmin" in p for p in violations("Your Garmin will catch it.", set(), facts=facts))
    assert any("names Whoop" in p for p in violations("Check your Whoop app.", set(), facts=facts))
    assert not violations("Oura has your sleep.", set(), facts=facts)


def test_adding_a_source_is_a_config_entry():
    """No message text in code names a device: every name comes from config/sources.yaml (scanned)."""
    import ast
    import pathlib
    import re
    names = re.compile(r"\b(" + "|".join(re.escape(n) for n in sorted(sources.all_device_names())) + r")\b")
    allowed = {"core/db.py", "connectors/oura.py", "connectors/tokens.py", "server.py"}   # errors, schema, CLI help
    found = []
    for path in [*pathlib.Path("core").glob("*.py"), *pathlib.Path("modules").rglob("*.py"),
                 *pathlib.Path("channels").glob("*.py"), pathlib.Path("today.py")]:
        if str(path) in allowed:
            continue
        tree = ast.parse(path.read_text())
        docs = {id(n.body[0].value) for n in ast.walk(tree)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)) and n.body
                and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
        found += [f"{path}:{n.lineno}" for n in ast.walk(tree) if isinstance(n, ast.Constant)
                  and isinstance(n.value, str) and id(n) not in docs and names.search(n.value)]
    assert found == []


def test_today_block_says_where_the_data_comes_from(people):
    from core.today_so_far import block
    text = block(people["two"], at(14).date(), at(14), True)
    assert "- Where their data comes from: sleep, readiness, activity, body from Oura; workouts from Oura and Strava." in text
