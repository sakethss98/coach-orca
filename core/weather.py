"""Weather for a US ZIP, from the National Weather Service API (config/weather.yaml has its terms and our rules).

  point(lat, lon)        -> {"time_zone", "hourly_url", "grid_url"} (the ZIP's forecast grid and time zone)
  at(zip, when)          -> {"temp_f", "feels_like_f", "rain_pct", "wind_mph", "sky"} for the hour holding `when`
  meaning(hour)          -> what it means for a workout, in code: ["heat", "rain"…] with plain facts

Cached per ZIP per hour (table weather_cache). Any failure (network, an unknown ZIP, a field missing): None, and the
caller leaves the weather out. Never a guess. Shown to people in °F and mph (beta is US only).
"""
import re
from datetime import datetime, timedelta
from functools import lru_cache

import httpx
import yaml

from core import db
from core.config import ROOT

BASE = "https://api.weather.gov"


@lru_cache(maxsize=1)
def settings() -> dict:
    return yaml.safe_load((ROOT / "config" / "weather.yaml").read_text())


def _get(url: str) -> dict:
    s = settings()
    response = httpx.get(url, headers={"User-Agent": s["user_agent"], "Accept": "application/geo+json"},
                         timeout=s["timeout_s"], follow_redirects=True)
    response.raise_for_status()
    return response.json()


def point(lat: float, lon: float) -> dict:
    p = _get(f"{BASE}/points/{lat:.4f},{lon:.4f}")["properties"]
    return {"time_zone": p.get("timeZone"), "hourly_url": p.get("forecastHourly"), "grid_url": p.get("forecastGridData")}


def _mph(text: str | None) -> int | None:
    found = [int(x) for x in re.findall(r"\d+", text or "")]
    return max(found) if found else None


def _feels(grid: dict, when: datetime) -> float | None:
    """The apparent temperature (°F) for `when` from the grid's time series ("2026-12-02T15:00:00+00:00/PT1H", °C)."""
    series = (grid.get("properties") or {}).get("apparentTemperature") or {}
    for v in series.get("values", []):
        start_text, span = v["validTime"].split("/")
        start = datetime.fromisoformat(start_text)
        hours = int(re.search(r"(\d+)H", span).group(1)) if "H" in span else 1
        days = int(re.search(r"P(\d+)D", span).group(1)) if "D" in span else 0
        if start <= when < start + timedelta(days=days, hours=hours) and v["value"] is not None:
            return round(v["value"] * 9 / 5 + 32)
    return None


def _hour(hourly: dict, grid: dict | None, when: datetime) -> dict | None:
    for period in (hourly.get("properties") or {}).get("periods", []):
        start, end = datetime.fromisoformat(period["startTime"]), datetime.fromisoformat(period["endTime"])
        if start <= when < end:
            temp = period.get("temperature")
            if period.get("temperatureUnit") == "C" and temp is not None:
                temp = round(temp * 9 / 5 + 32)
            return {"time": start.isoformat(), "temp_f": temp,
                    "feels_like_f": _feels(grid or {}, when),
                    "rain_pct": (period.get("probabilityOfPrecipitation") or {}).get("value"),
                    "wind_mph": _mph(period.get("windSpeed")), "sky": period.get("shortForecast")}
    return None


def _forecast(zip_code: str, now: datetime) -> dict | None:
    """The ZIP's hourly forecast and grid data, from the cache when fetched in the last hour."""
    cached = db.weather_cache(zip_code)
    if cached and now - cached["fetched_at"] < timedelta(minutes=settings()["cache_minutes"]):
        return cached["data"]
    from core import places
    spot = places.center(zip_code)
    if spot is None:
        return None
    p = point(*spot)
    data = {"time_zone": p["time_zone"], "hourly": _get(p["hourly_url"])}
    try:
        data["grid"] = _get(p["grid_url"])
    except Exception:
        data["grid"] = None                     # feels-like is left out, the rest still comes
    db.save_weather_cache(zip_code, data, now)
    return data


def at(zip_code: str | None, when: datetime, now: datetime | None = None) -> dict | None:
    """The forecast hour holding `when`, or None (no ZIP, a failure, or beyond the forecast)."""
    if not zip_code:
        return None
    try:
        data = _forecast(zip_code, now or when)
        return _hour(data["hourly"], data.get("grid"), when) if data else None
    except Exception:
        return None


def meaning(hour: dict | None) -> list[dict]:
    """What the weather means for a workout outside: [{"kind", "fact"}], decided in code (empty: nothing to say)."""
    if not hour:
        return []
    r = settings()["rules"]
    feels = hour["feels_like_f"] if hour.get("feels_like_f") is not None else hour.get("temp_f")
    out = []
    if feels is not None and feels >= r["very_hot_feels_like_f"]:
        out.append({"kind": "very_hot", "fact": f"feels like {feels}°F: an indoor option, or a cooler hour"})
    elif feels is not None and feels >= r["hot_feels_like_f"]:
        out.append({"kind": "heat", "fact": f"feels like {feels}°F: drink a bit more before and during"})
    elif feels is not None and feels <= r["cold_feels_like_f"]:
        out.append({"kind": "cold", "fact": f"feels like {feels}°F: layers and a longer warm-up"})
    if (hour.get("rain_pct") or 0) >= r["rain_pct"]:
        out.append({"kind": "rain", "fact": f"{hour['rain_pct']}% chance of rain: an indoor option"})
    if (hour.get("wind_mph") or 0) >= r["windy_mph"]:
        out.append({"kind": "wind", "fact": f"wind {hour['wind_mph']} mph: start into the wind"})
    return out


def line(hour: dict | None) -> str | None:
    """"48°F (feels 43°F), 10% rain, wind 10 mph, Mostly Cloudy" for the today-so-far block, or None."""
    if not hour or hour.get("temp_f") is None:
        return None
    feels = f" (feels {hour['feels_like_f']}°F)" if hour.get("feels_like_f") is not None else ""
    rain = f", {hour['rain_pct']}% rain" if hour.get("rain_pct") is not None else ""
    wind = f", wind {hour['wind_mph']} mph" if hour.get("wind_mph") is not None else ""
    return f"{hour['temp_f']}°F{feels}{rain}{wind}" + (f", {hour['sky']}" if hour.get("sky") else "")

