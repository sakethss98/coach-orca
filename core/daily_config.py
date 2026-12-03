"""config/daily.yaml, read once (the coach's day: timing, questions, limits)."""
from functools import lru_cache

import yaml

from core.config import ROOT


@lru_cache(maxsize=1)
def settings() -> dict:
    return yaml.safe_load((ROOT / "config" / "daily.yaml").read_text())


@lru_cache(maxsize=1)
def bands() -> dict:
    return yaml.safe_load((ROOT / "config" / "readiness_bands.yaml").read_text())
