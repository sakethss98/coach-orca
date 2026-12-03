"""US places from a ZIP code (beta is US only): its time zone, and (core/weather.py) its weather.

A ZIP's center comes from the Census Bureau's ZIP Code Tabulation Areas gazetteer (public domain), saved as
config/zip_centers.csv; its time zone from the National Weather Service's points API for that spot. Only the ZIP
is stored about them. Unknown ZIP or a failed lookup: None (their time zone stays as it was).
"""
import csv
from functools import lru_cache

from core.config import ROOT

ZIP_FILE = ROOT / "config" / "zip_centers.csv"


@lru_cache(maxsize=1)
def _centers() -> dict[str, tuple[float, float]]:
    if not ZIP_FILE.exists():
        return {}
    with ZIP_FILE.open() as f:
        return {row["zip"]: (float(row["lat"]), float(row["lon"])) for row in csv.DictReader(f)}


def center(zip_code: str) -> tuple[float, float] | None:
    return _centers().get(zip_code)


def known(zip_code: str) -> bool:
    """A real US ZIP (in the gazetteer); every 5-digit ZIP when the file isn't there."""
    return zip_code in _centers() if _centers() else True


def timezone_for(zip_code: str) -> str | None:
    """"America/Chicago" for a ZIP, from the weather service's points API; None when unknown or unreachable."""
    spot = center(zip_code)
    if spot is None:
        return None
    try:
        from core import weather
        return weather.point(*spot).get("time_zone")
    except Exception:
        return None
