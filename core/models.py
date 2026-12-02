"""Which model does which job: config/models.yaml maps each job (classifier, citation_check, parse, agent,
structured, judge, embeddings, transcribe, template_draft) to a provider and model. The only place chat, embedding
and audio models are made.

Every chat model runs on the Responses API (terra and sol call tools only there) with store=false: nothing is kept
on OpenAI's side for later, so every request carries the conversation it needs (reasoning items come back
encrypted and are passed back as they are).

Precedence for a job's model: an explicit override (a skill file's `model`, agent only) > JOB_OVERRIDES (this
process only: scripts/grade_kit.py, eval_classifier.py --model) > OPENAI_MODEL in .env (ENV_OVERRIDABLE jobs) >
models.yaml.
"""
import os
from functools import lru_cache

import yaml
from langchain_openai import ChatOpenAI, OpenAIEmbeddings

from core.config import ROOT

MODELS_PATH = ROOT / "config" / "models.yaml"
ENV_OVERRIDABLE = {"classifier", "citation_check", "parse", "agent", "structured"}
# A call that hangs fails instead of blocking a message or a test run (models.yaml params can change these).
DEFAULT_PARAMS = {"timeout": 90, "max_retries": 2}
# Per-job params for this process only, over models.yaml's (scripts/run_evals.py --effort agent=low). The app
# never sets any; models made before a change keep their params.
PARAM_OVERRIDES: dict[str, dict] = {}
# Per-job model for this process only (scripts/grade_kit.py config B: the agent on another model). Empty in the app.
JOB_OVERRIDES: dict[str, str] = {}


# A model call that failed because the provider can't serve it (no credit, quota, rate limit, outage, timeout,
# a rejected key), not because of our request: the person gets a fixed line and the admin an alert (core/coach.py).
UNAVAILABLE = ("RateLimitError", "APIConnectionError", "APITimeoutError", "InternalServerError",
               "AuthenticationError", "PermissionDeniedError", "ServiceUnavailableError")


def unavailable(error: BaseException | None) -> str | None:
    """A short label ("RateLimitError insufficient_quota") when this error, or one it came from, is the model
    provider failing; None for anything else (our own bugs keep their normal handling)."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        name = type(error).__name__
        status = getattr(error, "status_code", None)
        if name in UNAVAILABLE or (type(error).__module__.startswith("openai") and isinstance(status, int)
                                   and status >= 500):
            code = getattr(error, "code", None)
            return f"{name} {code}" if isinstance(code, str) and code else name
        error = error.__cause__ or error.__context__
    return None


@lru_cache(maxsize=1)
def config() -> dict:
    return yaml.safe_load(MODELS_PATH.read_text())


def job_config(job: str) -> dict:
    jobs = config()["jobs"]
    if job not in jobs:
        raise KeyError(f"No job {job!r} in config/models.yaml")
    return jobs[job]


def model_name(job: str, override: str | None = None) -> str:
    if override:
        return override
    if job in JOB_OVERRIDES:
        return JOB_OVERRIDES[job]
    if job in ENV_OVERRIDABLE and os.getenv("OPENAI_MODEL"):
        return os.environ["OPENAI_MODEL"]
    return job_config(job)["model"]


def params(job: str) -> dict:
    """The params a job's model is made with: the defaults, models.yaml's, then this process's overrides."""
    return {**DEFAULT_PARAMS, **(job_config(job).get("params") or {}), **PARAM_OVERRIDES.get(job, {})}


def chat(job: str, override: str | None = None) -> ChatOpenAI:
    """The chat model for `job`, on the Responses API with store=false. No temperature or top_p is ever set
    (the reasoning models reject them); `reasoning_effort` from the params becomes `reasoning={"effort": …}`."""
    c = job_config(job)
    if c["provider"] != "openai":
        raise ValueError(f"Provider {c['provider']!r} is not supported yet (job {job})")
    p = dict(params(job))
    effort = p.pop("reasoning_effort", None)
    if effort:
        p["reasoning"] = {"effort": effort}
    return ChatOpenAI(model=model_name(job, override), use_responses_api=True, store=False, **p)


def embeddings() -> OpenAIEmbeddings:
    return OpenAIEmbeddings(model=model_name("embeddings"))


def usage(message) -> tuple[int | None, int | None]:
    """(input tokens, output tokens) of a model response, or (None, None) when it has no usage."""
    meta = getattr(message, "usage_metadata", None) or {}
    return meta.get("input_tokens"), meta.get("output_tokens")


def usage_row(message) -> dict:
    """The token columns of a runs row: input (cached and cache writes included), output (reasoning included),
    and the cached / cache-write parts of the input."""
    meta = getattr(message, "usage_metadata", None) or {}
    details = meta.get("input_token_details") or {}
    return {"input_tokens": meta.get("input_tokens"), "output_tokens": meta.get("output_tokens"),
            "cached_input_tokens": details.get("cache_read"), "cache_write_tokens": details.get("cache_creation")}


def audio_client():
    """The OpenAI client for audio jobs (transcribe), with the same timeout and retries as every model call."""
    from openai import OpenAI
    c = job_config("transcribe")
    if c["provider"] != "openai":
        raise ValueError(f"Provider {c['provider']!r} is not supported yet (job transcribe)")
    p = params("transcribe")
    return OpenAI(timeout=p["timeout"], max_retries=p["max_retries"])


def cost(model: str, input_tokens: int | None, output_tokens: int | None,
         audio_seconds: float | None = None, cached_input_tokens: int | None = None,
         cache_write_tokens: int | None = None) -> float | None:
    """USD for one call, from the prices in models.yaml (None for a model without a price or no usage).
    `input_tokens` includes the cached and cache-write tokens, each priced at its own rate (the full input price
    when the model has none). A model priced per minute of audio (transcribe) is priced by `audio_seconds`."""
    price = config().get("prices", {}).get(model)
    if price is not None and "per_minute" in price:
        return None if audio_seconds is None else audio_seconds / 60 * price["per_minute"]
    if price is None or input_tokens is None:
        return None
    cached, written = cached_input_tokens or 0, cache_write_tokens or 0
    fresh = max(input_tokens - cached - written, 0)
    return (fresh * price["input"] + cached * price.get("cached", price["input"])
            + written * price.get("cache_write", price["input"]) + (output_tokens or 0) * price["output"]) / 1_000_000


def run_cost(row) -> float | None:
    """cost() of a runs row (older rows have no cache columns)."""
    keys = row.keys()
    return cost(row["model"], row["input_tokens"], row["output_tokens"],
                row["audio_seconds"] if "audio_seconds" in keys else None,
                row["cached_input_tokens"] if "cached_input_tokens" in keys else None,
                row["cache_write_tokens"] if "cache_write_tokens" in keys else None)
