"""The exercise library (config/exercises.yaml) and the tables code builds from it: the primer before week 1 and a
strength session's exercises. Pure: picks by their equipment, rotated by the date so it isn't the same every time;
the model never names an exercise of its own.

Tables are monospace, at most WIDTH characters a line, between ``` lines (channels/telegram.py sends them as <pre>).
"""
import re
from datetime import date
from functools import lru_cache

import yaml

from core.config import ROOT

WIDTH = 30


@lru_cache(maxsize=1)
def library() -> dict:
    return yaml.safe_load((ROOT / "config" / "exercises.yaml").read_text())


def has(equipment: str | None) -> set[str]:
    """What a person with this answer can use: a gym has everything, home a band and dumbbells, else bodyweight."""
    return set(library()["equipment"].get(equipment or "none", ["none"]))


def _rotate(items: list, day: date) -> list:
    k = day.toordinal() % len(items) if items else 0
    return items[k:] + items[:k]


def primer(day: date, equipment: str | None = None) -> dict:
    """{"intent", "items": [{name, dose, minutes}], "minutes"}: 4-6 movements, one group after another (easy cardio,
    mobility, activation, an easy finish), the first that fits their equipment in each, about 20-30 minutes."""
    lib, can = library()["primer"], has(equipment)
    items = []
    for group in lib["groups"]:
        fits = [x for x in _rotate(group["items"], day) if x["needs"] in can]
        items += fits[:group["pick"]]
    low, high = lib["total_min"]
    while len(items) > 4 and sum(x["minutes"] for x in items) > high:
        items.pop(-2)                                   # trim activation before the easy finish
    return {"intent": lib["intent"], "items": items[:6], "minutes": sum(x["minutes"] for x in items[:6])}


def strength(split: str, day: date, equipment: str | None = None, count: int = 6, goal: str | None = None) -> list[dict]:
    """5-6 exercises for a strength session of this split (push, pull, legs, upper, lower, full_body): one from each
    group in order, the first that fits their equipment (each group lists its options best first: a barbell lift
    before its dumbbell and bodyweight versions). [{name, dose}]. `goal` (Get stronger's: muscle, heavier, lean,
    lose_fat) sets the sets × reps of the lifts counted in reps (holds and per-side work keep theirs)."""
    can = has(equipment)
    out = []
    for group in library()["strength"][split]:
        fits = [x for x in group if x["needs"] in can]
        if fits:
            out.append({"name": fits[0]["name"], "dose": fits[0]["dose"]})
    out = out[:count]
    doses = (library().get("goal_doses") or {}).get(goal) if goal else None
    if doses:
        for i, x in enumerate(out):
            if re.fullmatch(r"\d+ × \d+", x["dose"]):                  # plain sets × reps only
                x["dose"] = doses["main"] if i == 0 else doses["other"]
    return out


def routine(name: str, day: date, equipment: str | None = None, count: int = 6) -> list[dict]:
    """5-6 movements for a mix's mobility, core or conditioning session (config/exercises.yaml `routines`): one per
    group, the first that fits their equipment. [{name, dose}]."""
    can = has(equipment)
    out = []
    for group in library().get("routines", {}).get(name, []):
        fits = [x for x in group if x["needs"] in can]
        if fits:
            out.append({"name": fits[0]["name"], "dose": fits[0]["dose"]})
    return out[:count]


def table(rows: list[tuple[str, str]], head: tuple[str, str] | None = None) -> str:
    """A monospace table, each line at most WIDTH characters: the name left, the dose right."""
    rows = ([head] if head else []) + rows
    dose_w = min(max(len(d) for _, d in rows), WIDTH // 2)
    name_w = min(max(len(n) for n, _ in rows), WIDTH - dose_w - 1)
    lines = []
    for name, dose in rows:
        name = name if len(name) <= name_w else name[:name_w - 1] + "…"
        lines.append(f"{name:<{name_w}} {dose}"[:WIDTH])
    return "```\n" + "\n".join(lines) + "\n```"


def primer_text(day: date, equipment: str | None = None) -> str:
    p = primer(day, equipment)
    return p["intent"] + "\n" + table([(x["name"], x["dose"]) for x in p["items"]], ("Movement", "Dose")) + \
        f"\nAbout {p['minutes']} min in all."
