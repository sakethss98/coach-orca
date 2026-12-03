"""Weather for a ZIP (core/weather.py) from saved National Weather Service responses (tests/data/nws/): the hour,
°F and mph, what it means, the hourly cache, and nothing at all when the call fails."""
import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from core import places, weather

NWS = Path(__file__).parent / "data" / "nws"
CHICAGO = ZoneInfo("America/Chicago")


@pytest.fixture
def nws(temp_db, monkeypatch):
    calls = []

    def get(url):
        calls.append(url)
        name = "points" if "/points/" in url else "hourly" if url.endswith("/hourly") else "grid"
        return json.loads((NWS / f"{name}.json").read_text())
    monkeypatch.setattr(weather, "_get", get)
    return calls


def first_hour() -> datetime:
    start = json.loads((NWS / "hourly.json").read_text())["properties"]["periods"][0]["startTime"]
    return datetime.fromisoformat(start) + timedelta(minutes=20)


def test_the_hour_for_a_zip_in_f_and_mph(nws):
    hour = weather.at("60614", first_hour())
    assert set(hour) == {"time", "temp_f", "feels_like_f", "rain_pct", "wind_mph", "sky"}
    assert isinstance(hour["temp_f"], int) and isinstance(hour["wind_mph"], int)
    assert weather.line(hour).startswith(f"{hour['temp_f']}°F")


def test_one_fetch_per_zip_per_hour(nws):
    when = first_hour()
    weather.at("60614", when, now=when)
    weather.at("60614", when + timedelta(minutes=30), now=when + timedelta(minutes=30))
    assert len(nws) == 3                                   # points, hourly, grid: once
    weather.at("60614", when, now=when + timedelta(minutes=61))
    assert len(nws) == 6


def test_a_failed_call_means_no_weather_never_a_guess(temp_db, monkeypatch):
    def down(url):
        raise ConnectionError("api.weather.gov unreachable")
    monkeypatch.setattr(weather, "_get", down)
    assert weather.at("60614", datetime.now(CHICAGO)) is None and weather.meaning(None) == []
    assert weather.at("00000", datetime.now(CHICAGO)) is None and weather.at(None, datetime.now(CHICAGO)) is None


def test_what_the_weather_means_is_decided_in_code():
    hot = {"temp_f": 90, "feels_like_f": 97, "rain_pct": 60, "wind_mph": 22}
    assert [m["kind"] for m in weather.meaning(hot)] == ["very_hot", "rain", "wind"]
    assert [m["kind"] for m in weather.meaning({"temp_f": 84, "feels_like_f": 88})] == ["heat"]
    assert [m["kind"] for m in weather.meaning({"temp_f": 30, "feels_like_f": 22})] == ["cold"]
    assert weather.meaning({"temp_f": 60, "feels_like_f": 60, "rain_pct": 10, "wind_mph": 5}) == []


def test_a_zip_gives_its_time_zone(nws):
    assert places.known("60614") and not places.known("00000")
    assert places.timezone_for("60614") == "America/Chicago"
