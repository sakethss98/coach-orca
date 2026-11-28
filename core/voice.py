"""Voice notes (M5 Part B, FR-15): the one shared step after a channel adapter fetched the audio.

`transcribe` turns the audio into text with the `transcribe` job (config/models.yaml). The audio is only ever held in
memory: it is never written to disk, and nothing keeps it after the call. The transcript is kept as their chat message
(messages.source = voice), like a typed one, and goes through the normal coach path (core/coach.py). One `runs` row
per note (kind transcribe, its length in seconds, priced per minute; never the text).

The model gives no confidence score, so nothing here depends on one: what is unclear is asked about by the coach,
values past config/voice.yaml `plausible` are held by code (modules/nutrition/tools.py, modules/training/tools.py),
and everything saved is read back.
"""
import re
import time
from functools import lru_cache

import yaml

from core import db, models
from core.config import ROOT, redact

VOICE_PATH = ROOT / "config" / "voice.yaml"
KEYWORD_BAD = re.compile(r"[<>\r\n]")      # the API refuses keywords with these
KEYWORD_MAX_CHARS = 40


class Unavailable(Exception):
    """The transcription provider failed (down, slow, refused): nothing is saved and they're told so."""


@lru_cache(maxsize=1)
def settings() -> dict:
    return yaml.safe_load(VOICE_PATH.read_text())


def too_long(seconds: float | None) -> bool:
    return seconds is not None and seconds > settings()["max_seconds"]


def heard(text: str | None) -> bool:
    """False for an empty transcript (silence, noise): nothing to act on."""
    return bool(text and re.search(r"\w", text))


def keywords(user) -> list[str]:
    """Words to expect: a few coaching words, then the foods they log most (so "idli" isn't heard as "deli")."""
    from datetime import datetime
    from modules.nutrition.meals import often_logged
    found = list(settings()["keywords"])
    try:
        found += often_logged(user, datetime.now(user.tz))[:settings()["food_keywords"]]
    except Exception:
        pass
    clean = []
    for word in found:
        word = KEYWORD_BAD.sub(" ", word).strip()[:KEYWORD_MAX_CHARS]
        if word and word.lower() not in {w.lower() for w in clean}:
            clean.append(word)
    return clean


def transcribe(user, audio: bytes, filename: str, seconds: float | None) -> str:
    """The note as spoken (any language mix; no language is forced). Raises Unavailable when the provider fails."""
    model = models.model_name("transcribe")
    started = time.perf_counter()
    try:
        result = models.audio_client().audio.transcriptions.create(model=model, file=(filename, audio),
                                                                   keywords=keywords(user))
        text = (result.text or "").strip()
    except Exception as e:
        db.log_run("transcribe", model, {"seconds": seconds, "file": filename},
                   {"error": type(e).__name__, "detail": redact(str(e))[:200]}, user.id, job="transcribe",
                   latency_ms=round((time.perf_counter() - started) * 1000), audio_seconds=seconds)
        raise Unavailable(type(e).__name__) from e
    db.log_run("transcribe", model, {"seconds": seconds, "file": filename}, {"chars": len(text)}, user.id,
               job="transcribe", latency_ms=round((time.perf_counter() - started) * 1000), audio_seconds=seconds)
    return text
