"""One tiny call per configured model (config/models.yaml), to prove each works on this API key.

Prints job, model, tokens, cost and latency (never a key) and the price table. Each call is saved to the
`runs` table (kind "check") of the given database, so `scripts/show_runs.py --last 1` shows job + model.

Usage: python scripts/check_models.py [--demo]
"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from langchain_core.messages import HumanMessage, ToolMessage  # noqa: E402
from langchain_core.tools import tool  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from core import db, models  # noqa: E402
from core.config import DEMO_DB_PATH  # noqa: E402

PROMPT = "Reply with the single word OK."


@tool
def clock(city: str) -> str:
    """The local time in a city."""
    return "10:00"


class Word(BaseModel):
    word: str


def _line(job: str, model: str, what: str, response, latency: int) -> str:
    usage = models.usage_row(response)
    cost = models.cost(model, **{k: usage[k] for k in ("input_tokens", "output_tokens", "cached_input_tokens",
                                                       "cache_write_tokens")})
    served = (getattr(response, "response_metadata", None) or {}).get("model_name", "?")
    effort = models.params(job).get("reasoning_effort", "default")
    return (f"{job:<15} {model:<16} {what:<10} ok  served={served} effort={effort}  "
            f"tokens={usage['input_tokens']}+{usage['output_tokens']}  "
            + (f"cost=${cost:.6f}" if cost is not None else "cost=n/a") + f"  {latency} ms")


def check_chat(job: str) -> bool:
    """A plain reply on every job; the agent also runs a tool loop (call, result, text) and parse/structured a
    structured output, since those are what the app asks of them (Responses API, store=false)."""
    model = models.model_name(job)
    ok = True
    checks = [("text", lambda: models.chat(job).invoke([HumanMessage(PROMPT)]))]
    if job == "agent":
        def loop():
            llm = models.chat(job).bind_tools([clock])
            messages = [HumanMessage("What time is it in Paris? Use the tool.")]
            first = llm.invoke(messages)
            if not first.tool_calls:
                raise RuntimeError("no tool call")
            messages += [first] + [ToolMessage("10:00", tool_call_id=c["id"]) for c in first.tool_calls]
            final = llm.invoke(messages)
            if "10" not in final.text:
                raise RuntimeError("the tool result was not used")
            return final
        checks.append(("tool loop", loop))
    if job in ("parse", "structured", "classifier", "judge"):
        checks.append(("structured", lambda: models.chat(job).with_structured_output(Word, include_raw=True)
                       .invoke([HumanMessage("Return the word OK.")])["raw"]))
    for what, call in checks:
        started = time.perf_counter()
        try:
            response = call()
        except Exception as e:
            print(f"{job:<15} {model:<16} {what:<10} FAILED ({type(e).__name__})")
            ok = False
            continue
        latency = round((time.perf_counter() - started) * 1000)
        db.log_run("check", model, [{"role": "human", "content": what}], {"content": str(response.content)[:200]},
                   job=job, latency_ms=latency, **models.usage_row(response))
        print(_line(job, model, what, response, latency))
    return ok


def check_embeddings() -> bool:
    model = models.model_name("embeddings")
    started = time.perf_counter()
    try:
        vector = models.embeddings().embed_query("carbohydrate before a long run")
    except Exception as e:
        print(f"{'embeddings':<15} {model:<24} FAILED ({type(e).__name__})")
        return False
    print(f"{'embeddings':<15} {model:<24} ok  {len(vector)} dimensions  "
          f"{round((time.perf_counter() - started) * 1000)} ms")
    return True


SAMPLE_NOTE = Path(__file__).resolve().parent.parent / "tests" / "data" / "voice" / "clear_food.m4a"   # synthetic


def check_transcribe() -> bool:
    from core import users, voice
    model = models.model_name("transcribe")
    started = time.perf_counter()
    try:
        text = voice.transcribe(users.default(), SAMPLE_NOTE.read_bytes(), SAMPLE_NOTE.name, 2)
    except voice.Unavailable as e:
        print(f"{'transcribe':<15} {model:<24} FAILED ({e})")
        return False
    print(f"{'transcribe':<15} {model:<24} ok  {text!r}  {round((time.perf_counter() - started) * 1000)} ms")
    return True


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true", help="log the check runs to demo.db")
    args = parser.parse_args()
    if args.demo:
        db.set_db_path(DEMO_DB_PATH)
    db.init_db()
    jobs = [j for j in models.config()["jobs"] if j not in ("embeddings", "transcribe")]
    results = [check_chat(job) for job in jobs] + [check_embeddings(), check_transcribe()]
    print("\nPrices (USD per 1M tokens, input / cached / cache write / output; or per minute of audio), "
          "config/models.yaml:")
    for model, price in models.config()["prices"].items():
        if "per_minute" in price:
            print(f"  {model:<24} {price['per_minute']} per minute")
        else:
            print(f"  {model:<24} {price['input']:>6} / {price.get('cached', '-')} / {price.get('cache_write', '-')}"
                  f" / {price['output']}")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
