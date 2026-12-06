"""Goals in their own words as a mix of building blocks (onboarding v3 follow-ups, 2026-12-05). Pure.

A mix = weights over the blocks in config/goal_mixes.yaml (run, upper / lower / full-body strength, conditioning,
mobility and flexibility, core and balance) + a short why + its source. A curated mix is matched by words in their
goal; with none, a drafted one (the model's weights from the block list only, clamped here). Code turns the weights
into a week's sessions (`week`), placed so the template's rules hold, and the steady builder repeats it with runs
growing as any steady plan (modules/goals/steady.py). Their words later ("more flexibility", "fewer runs") move a
weight one step inside its clamp (`read_steer`, `steer`).
"""
import re
from functools import lru_cache

import yaml

from core.config import ROOT

STEP = 1


@lru_cache(maxsize=1)
def config() -> dict:
    return yaml.safe_load((ROOT / "config" / "goal_mixes.yaml").read_text())


def blocks() -> dict:
    return config()["blocks"]


def match(text: str | None) -> str | None:
    """The curated mix their goal names, or None."""
    for name, m in config()["mixes"].items():
        if text and re.search(m["match"], text, re.I):
            return name
    return None


def clamp(weights: dict) -> dict:
    """Each known block's weight inside its clamp (whole steps); unknown blocks dropped; at least one block on."""
    out = {}
    for name, b in blocks().items():
        low, high = b["clamp"]
        out[name] = max(low, min(high, int(round(float(weights.get(name) or 0)))))
    if not any(out.values()):
        out.update(strength_full=1, mobility=1)
    return out


def curated(name: str) -> dict:
    """{"name", "title", "weights", "why", "source", "drafted": False} for a curated mix."""
    m = config()["mixes"][name]
    return {"name": name, "title": m["title"], "weights": clamp(m["weights"]), "why": m["why"],
            "source": m["source"], "drafted": False}


def drafted(weights: dict, words: str) -> dict:
    """A drafted mix: the model's weights clamped, their words kept, no source."""
    return {"name": "drafted", "title": words, "weights": clamp(weights), "why": None, "source": None,
            "drafted": True, "words": words}


def counts(weights: dict, days: int, max_hard: int = 2) -> dict[str, int]:
    """Sessions a week per block: their days shared by weight (largest remainder; ties to the heavier block, then
    the config's order), hard blocks (conditioning; the run block's long run) within `max_hard`."""
    order = list(blocks())
    on = {k: v for k, v in weights.items() if v > 0}
    total = sum(on.values())
    if not on or days <= 0:
        return {}
    days = max(1, min(days, 6))
    raw = {k: days * v / total for k, v in on.items()}
    out = {k: int(x) for k, x in raw.items()}
    for k in sorted(raw, key=lambda k: (-(raw[k] - int(raw[k])), -on[k], order.index(k))):
        if sum(out.values()) >= days:
            break
        out[k] += 1
    hard = 1 if out.get("run", 0) >= 2 else 0              # a long run only when there are 2 runs or more
    if out.get("conditioning", 0) + hard > max_hard:
        extra = out["conditioning"] + hard - max_hard
        out["conditioning"] -= extra
        easy = "mobility" if "mobility" in on else max((k for k in on if k != "conditioning"), key=lambda k: on[k])
        out[easy] = out.get(easy, 0) + extra
    return {k: v for k, v in out.items() if v > 0}


# Where sessions sit from the anchor day (0): spread out, the day after the anchor (-6) kept free.
OFFSETS = {1: [0], 2: [0, -4], 3: [0, -5, -3], 4: [0, -5, -3, -1], 5: [0, -5, -4, -3, -1],
           6: [0, -5, -4, -3, -2, -1]}
LEGS = ("strength.lower", "strength.full")
ORDER = ("run_long", "strength_lower", "strength_full", "conditioning", "strength_upper", "run", "core", "mobility")


def place(n_of: dict[str, int]) -> list[tuple[str, int]]:
    """(session "discipline.type", offset) for a week: the long run on the anchor day when there is a run; leg
    strength never in the 2 days before the anchor or the day before a hard session; hard sessions never on
    neighbouring days. A session with no day that keeps those rules becomes mobility (an easy day)."""
    n = sum(n_of.values())
    if not n:
        return []
    slots = OFFSETS[min(n, 6)]
    todo = []
    for name in ORDER:
        if name == "run_long":
            if n_of.get("run", 0) >= 2:                     # one run a week is an easy one, not a long run
                todo.append(("run.long", True))
            continue
        k = n_of.get(name, 0) - (1 if name == "run" and n_of.get("run", 0) >= 2 else 0)
        todo += [(blocks()[name]["session"], name == "conditioning")] * max(k, 0)
    placed: dict[int, tuple[str, bool]] = {}

    def ok(session: str, hard: bool, o: int) -> bool:
        before = placed.get(o + 1)
        after = placed.get(o - 1)
        if session in LEGS and (o in (-1, -2) or (before and before[1])):
            return False
        if hard and ((before and before[1]) or (after and after[1]) or (after and after[0] in LEGS)):
            return False
        return True
    for session, hard in todo:
        hard = hard or session == "run.long"
        free = [o for o in slots if o not in placed]
        if session == "run.long" and 0 in free:
            placed[0] = (session, True)
            continue
        found = next((o for o in free if ok(session, hard, o)), None)
        if found is None:
            found = free[0]
            session, hard = "mobility.mobility", False
        placed[found] = (session, hard)
    return [(s, o) for o, (s, _) in sorted(placed.items())]


def read_steer(text: str) -> list[tuple[str, int]]:
    """Their words steering the mix: [(block, +1 | -1)], in their order. "more flexibility, fewer runs" ->
    [("mobility", 1), ("run", -1)]. Empty when the words don't say more or less of a block."""
    c = config()
    out = []
    for part in re.split(r"[,;.]|\band\b|\bbut\b", text, flags=re.I):
        sign = 1 if re.search(rf"\b({c['more']})\b", part, re.I) else -1 if re.search(rf"\b({c['less']})\b", part,
                                                                                        re.I) else 0
        if not sign:
            continue
        for name, b in blocks().items():
            if re.search(rf"\b({b['words']})\b", part, re.I):
                out.append((name, sign))
                break
    return out


def steer(weights: dict, moves: list[tuple[str, int]], days: int) -> tuple[dict, list[tuple[str, int]]]:
    """The weights after their moves: each block steps (one at a time, inside its clamp) until its sessions a week
    actually change, so "more flexibility" always means another mobility session when it can. (weights, the moves
    that changed the week)."""
    out, done = dict(weights), []
    for name, sign in sorted(moves, key=lambda m: m[1]):     # "less" first: the day it frees can go to a "more"
        low, high = blocks()[name]["clamp"]
        before = counts(out, days).get(name, 0)
        trial = dict(out)
        while low <= trial.get(name, 0) + sign <= high:
            trial[name] = trial.get(name, 0) + sign
            if (counts(trial, days).get(name, 0) - before) * sign > 0:
                out = trial
                done.append((name, sign))
                break
    return clamp(out), done


def not_moved(weights: dict, moves: list[tuple[str, int]], days: int) -> str:
    """Why their words changed nothing, block by block: "Your plan has no runs to cut, and mobility and flexibility is
    already as much as your 4 days hold, so nothing changed." """
    n_of = counts(weights, days)
    why = []
    for name, sign in sorted(moves, key=lambda m: m[1]):
        label = blocks()[name]["label"]
        if sign < 0 and not n_of.get(name):
            why.append(f"your plan has no {label}")
        elif sign < 0:
            why.append(f"{label} is already as little as the plan keeps")
        else:
            why.append(f"{label} is already as much as your {days} days hold")
    text = ", and ".join(why) or "that's already as far as your plan goes"
    return f"{text[0].upper()}{text[1:]}, so nothing changed."


def _unit(name: str, n: int) -> str:
    one, many = blocks()[name]["unit"]
    return f"{n} {one if n == 1 else many}"


def describe(weights: dict, days: int) -> str:
    """"2 upper-body lifts, 2 core and balance sessions, 1 run": the week in blocks, largest first."""
    n_of = counts(weights, days)
    return ", ".join(_unit(k, v) for k, v in sorted(n_of.items(), key=lambda kv: -kv[1]))


SESSION_BLOCK = {"run.long": "run", "run.easy": "run"}


def describe_sessions(sessions: list[dict]) -> str:
    """The same, read from a built week's sessions (what the plan holds, never computed apart from it)."""
    by_session = {b["session"]: name for name, b in blocks().items()}
    n_of: dict[str, int] = {}
    for x in sessions:
        ref = f"{x['discipline']}.{x['type']}"
        name = SESSION_BLOCK.get(ref) or by_session.get(ref)
        if name:
            n_of[name] = n_of.get(name, 0) + 1
    return ", ".join(_unit(k, v) for k, v in sorted(n_of.items(), key=lambda kv: -kv[1]))


def starting(words: str) -> str:
    """A drafted mix's line: their goal quoted as they said it, never pasted into our sentence."""
    w = (words or "").strip().rstrip(".").replace("\u201c", "").replace("\u201d", "")
    return f"It's a starting mix for your goal: \u201c{w}\u201d." if w else "It's a starting mix for your goal."


def supports(mix: dict) -> str | None:
    """A curated mix's source line: what the source supports, and that the mix (the weights) is ours."""
    if mix.get("drafted") or not mix.get("name") or mix["name"] not in config()["mixes"]:
        return None
    return config()["mixes"][mix["name"]]["supports"]


def why(mix: dict) -> str:
    """The stored why, said plainly: what the source supports and the mix's reason, or a drafted mix's starting
    point."""
    if mix.get("drafted"):
        return f"{starting(mix.get('words') or '')} No published plan fits it exactly, so I weighted the blocks " \
               f"from your goal; we'll adjust as you go."
    return f"{supports(mix)} {config()['mixes'][mix['name']]['why']}"
