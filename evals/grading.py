"""Hand grading of two model configurations side by side (Fix pass 1, scripts/grade_kit.py).

Each item is one message played on the real coach (fixtures, an empty calendar, a fresh database, a fixed clock):
- a real message ({"id", "message", "at", "source", "history"}): the earlier turns of that conversation, as they
  were said, are put in the chat session and the agent's thread first, so the message is read in the same context;
- an eval case ({"id", "case"}): its earlier turns are played on the coach first, like evals/runner.py.

The message goes through channels.base.receive (so a command takes the real path: today an unknown one gets no
reply), a voice transcript through Coach.handle_text with source "voice". The configurations come from
config/models.yaml `grading_configs` (A = as configured; another entry overrides the model and effort of its jobs).

PRIVACY. The items hold their own messages: the set, the sheet and its key live in data/evals/ (gitignored).
"""
import asyncio
import copy
import json
import random
import re
import tempfile
import time as clock
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import time, timedelta
from pathlib import Path
from unittest.mock import patch

import icalendar
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

import today
from channels.base import Inbound, receive
from connectors import oura
from core import chat_sessions, db, models
from core.coach import Coach
from evals import setups
from evals.runner import _last_run_id, _runs_after, _usage

DEFAULT_AT = "09:00"
NO_REPLY = "(no reply)"


def configs() -> dict:
    return models.config().get("grading_configs") or {"A": {}}


def use_config(name: str) -> None:
    """This process's models become configuration `name` (jobs it doesn't name stay as configured)."""
    models.JOB_OVERRIDES.clear()
    for job in list(models.PARAM_OVERRIDES):
        models.PARAM_OVERRIDES.pop(job)
    for job, spec in (configs()[name] or {}).items():
        if spec.get("model"):
            models.JOB_OVERRIDES[job] = spec["model"]
        if spec.get("reasoning_effort"):
            models.PARAM_OVERRIDES[job] = {"reasoning_effort": spec["reasoning_effort"]}


@dataclass
class Recorder:
    """A channel that keeps what would have been sent."""
    name: str = "telegram"
    sent: list = field(default_factory=list)

    async def send(self, address, text, buttons=None):
        self.sent.append((text, [b.label for b in buttons or []]))


def _hm(text: str) -> time:
    hour, minute = text.split(":")
    return time(int(hour), int(minute))


def seed_history(coach: Coach, user, history: list[list[str]], at) -> None:
    """The conversation before the message, as it was said: logged in one chat session (a minute apart, ending a
    minute before `at`) and added to that session's thread."""
    if not history:
        return
    start = at - timedelta(minutes=len(history) + 1)
    session, _ = chat_sessions.touch(user, coach.clock(user, start))
    messages = []
    for n, (who, text) in enumerate(history):
        when = coach.clock(user, start + timedelta(minutes=n))
        chat_sessions.log(user, session, when, "user" if who == "you" else "assistant", text)
        messages.append(HumanMessage(text) if who == "you" else AIMessage(text))
    chat_sessions.touch(user, coach.clock(user, at - timedelta(minutes=1)))
    config = {"configurable": {"thread_id": session["thread_id"], "user_id": user.id,
                               "now": coach.clock(user, start).isoformat(), "session_id": session["id"],
                               "use_fixtures": True}}
    coach.agent.update_state(config, {"messages": messages}, as_node="respond")


def _say(coach: Coach, user, text: str, at, source: str = "text") -> str:
    if source == "voice":
        from core.replies import text_of
        return text_of(coach.handle_text(user, text, at, source="voice"))
    channel = Recorder()
    address = user.telegram_chat_id or "grading"
    if not user.telegram_chat_id:
        with db.connect() as conn:
            conn.execute("UPDATE users SET telegram_chat_id = ? WHERE id = ?", (address, user.id))
    inbound = Inbound(channel="telegram", address=address, message_id=f"grade-{clock.time_ns()}", sent_at=at,
                      text=text)
    reply = asyncio.run(receive(coach, channel, inbound))
    if reply is None:
        return NO_REPLY
    buttons = [b for _, labels in channel.sent for b in labels]
    return reply + ("".join(f" [{b}]" for b in buttons) if buttons else "")


def play(item: dict, config: str) -> dict:
    """One item on one configuration: the reply, tokens, cost and latency (the coach's calls only)."""
    use_config(config)
    case = item.get("case") or {"turns": [{"text": item["message"], "at": item.get("at", DEFAULT_AT)}],
                                "setup": item.get("setup", [])}
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        stack.callback(db.set_db_path, db.db_path())
        db.set_db_path(Path(tmp) / "grade.db")
        db.init_db()
        raw = copy.deepcopy(oura.load_fixtures())
        stack.enter_context(patch.object(oura, "load_fixtures", lambda: raw))
        stack.enter_context(patch.object(today, "fixture_calendar", lambda: (icalendar.Calendar(), "empty (grading)")))
        *before, last = case["turns"]
        user = setups.apply(case.get("setup", []), raw, _hm(last.get("at", DEFAULT_AT)))
        coach = Coach(InMemorySaver(), use_fixtures=True)
        for turn in before:
            coach.handle_text(user, turn["text"], setups.at(*map(int, turn.get("at", DEFAULT_AT).split(":"))))
        at = setups.at(*map(int, last.get("at", DEFAULT_AT).split(":")))
        seed_history(coach, user, item.get("history", []), at)
        start_id = _last_run_id()
        started = clock.perf_counter()
        try:
            reply, error = _say(coach, user, last["text"], at, item.get("source", "text")), None
        except Exception as e:
            reply, error = "", f"{type(e).__name__}: {e}"[:300]
        latency = clock.perf_counter() - started
        usage = _usage(_runs_after(start_id))
    return {"id": item["id"], "config": config, "reply": reply, "error": error, "latency_s": round(latency, 2),
            **{k: usage[k] for k in ("input_tokens", "output_tokens", "cached_input_tokens", "cost", "models")}}


def _cell(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\n", "<br>")


def sheet(items: list[dict], results: list[dict], seed: int) -> tuple[str, dict]:
    """The grading sheet (markdown) and its key: per item the two replies as X and Y in a random order."""
    rng = random.Random(seed)
    by = {(r["id"], r["config"]): r for r in results}
    names = sorted({r["config"] for r in results})
    key, lines = {}, [f"# Grading sheet (seed {seed})", "",
                      "Grade each reply 1–5 in the Grade column (5 = what a great coach would send) and add a note "
                      "if you like. The key to X / Y is in a separate file; don't open it until you're done.", ""]
    for item in items:
        order = names[:]
        rng.shuffle(order)
        key[item["id"]] = dict(zip("XY", order))
        message = item["message"] if "message" in item else item["case"]["turns"][-1]["text"]
        at = item.get("at") or item.get("case", {}).get("turns", [{}])[-1].get("at", DEFAULT_AT)
        lines += [f"## {item['id']} — {at}" + (" (voice)" if item.get("source") == "voice" else ""), ""]
        before = item.get("history") or [["you", t["text"]] for t in item.get("case", {}).get("turns", [])[:-1]]
        for who, text in before[-4:]:
            lines.append(f"> {who}: {_cell(text)}")
        lines += [f"> **you: {_cell(message)}**", "", "| | Reply | Grade | Note | Tokens in/out | Cost |",
                  "|---|---|---|---|---|---|"]
        for label, config in zip("XY", order):
            r = by.get((item["id"], config))
            reply = r["reply"] if r and not r["error"] else f"(failed: {r['error'] if r else 'not run'})"
            usage = f"{r['input_tokens']}/{r['output_tokens']}" if r else ""
            cost = f"${r['cost']:.4f}" if r else ""
            lines.append(f"| {label} | {_cell(reply)} |  |  | {usage} | {cost} |")
        lines.append("")
    lines += ["## Per configuration (averages per message; which is which is in the key)", "",
              "| Config | Tokens in | Cached in | Tokens out | Cost | Latency |", "|---|---|---|---|---|---|"]
    for config in names:
        rs = [r for r in results if r["config"] == config]
        n = len(rs) or 1
        lines.append(f"| {config} | {sum(r['input_tokens'] for r in rs) / n:.0f} | "
                     f"{sum(r['cached_input_tokens'] for r in rs) / n:.0f} | {sum(r['output_tokens'] for r in rs) / n:.0f}"
                     f" | ${sum(r['cost'] for r in rs) / n:.4f} | {sum(r['latency_s'] for r in rs) / n:.1f} s |")
    return "\n".join(lines) + "\n", key


def scores(sheet_text: str, key: dict) -> dict:
    """{config: [grades]} from a filled-in sheet."""
    out, item = {}, None
    for line in sheet_text.splitlines():
        heading = re.match(r"^## (\S+) — ", line)
        if heading:
            item = heading.group(1)
            continue
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line)]     # an escaped \| is in a reply
        if item in key and len(cells) > 4 and cells[1] in ("X", "Y") and cells[3].isdigit():
            out.setdefault(key[item][cells[1]], []).append(int(cells[3]))
    return out


def save(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def save_json(path: Path, data) -> None:
    save(path, json.dumps(data, indent=2))
