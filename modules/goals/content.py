"""What each program session holds, decided once when the plan is saved and stored with it (2026-12-03): the same
question always gets the same answer, and a swap edits it. Pure.

- A run: its type, minutes at their pace, the effort in words.
- Strength: the split (push / pull / legs / upper / lower / full body) and 5-6 exercises with sets × reps from the
  exercise library (config/exercises.yaml) for their equipment.
- Anything else (cross-training): minutes and an easy effort.
"""
from datetime import date

from core import exercises
from programs.schema import Template
from programs.validate import minutes_of

EFFORT = {"easy": "easy: you can talk in full sentences", "short": "easy: you can talk in full sentences",
          "long": "easy and steady: slow enough to chat", "pace": "your goal race pace",
          "race_test": "hard: a race effort", "cross": "easy"}
SPLIT_WORDS = {"push": "push", "pull": "pull", "legs": "legs", "upper": "upper body", "lower": "lower body",
               "full_body": "full body"}


ROUTINES = {"mobility": "mobility", "core": "core", "intervals": "conditioning"}


def split_for(kind: str, lifts_per_week: int, index: int) -> str:
    """The template's lift (lower / upper) as a split: one lift a week = full body; two = lower and upper; three or
    more = legs, push, pull in turn (index: the lift's place in its week)."""
    if lifts_per_week <= 1:
        return "full_body"
    if lifts_per_week >= 3:
        return ("legs", "push", "pull")[index % 3]
    return "lower" if kind == "lower" else "upper"


def session_content(t: Template, x: dict, day: date, profile, equipment: str | None,
                    lifts_per_week: int = 2, index: int = 0, goal: str | None = None,
                    run_walk: dict | None = None) -> dict:
    """The stored content of one session: {"kind": run | strength | other, "type", "minutes", "effort",
    "split", "exercises"}."""
    st = t.session_type(x["discipline"], x["type"])
    minutes = minutes_of(x, t, profile)
    if x["discipline"] == "strength":
        split = "full_body" if x["type"] == "full" else split_for(x["type"], lifts_per_week, index)
        return {"kind": "strength", "type": f"{SPLIT_WORDS[split]} strength", "split": split,
                "minutes": round(x.get("amount") or st.default_min or 40),
                "exercises": exercises.strength(split, day, equipment, goal=goal)}
    if t.disciplines[x["discipline"]].measure == "km":
        effort = EFFORT.get(x["type"], "easy")
        if run_walk and not st.event:            # the plan's run-walk intervals, on every run (finish strong)
            effort += f", {run_walk_words(run_walk)}"
        return {"kind": "run", "type": st.label, "minutes": round(minutes) if minutes else None, "effort": effort}
    routine = ROUTINES.get(x["type"]) if x["discipline"] in ("mobility", "conditioning") else None
    if routine:                       # a mix's mobility, core or conditioning session: its movements from the library
        return {"kind": "routine", "type": st.label, "minutes": round(x.get("amount") or minutes or 30),
                "exercises": exercises.routine(routine, day, equipment)}
    return {"kind": "other", "type": st.label, "minutes": round(x.get("amount") or minutes or 30),
            "effort": EFFORT.get(x["type"], "easy")}


def run_walk_words(rw: dict) -> str:
    """"run 4 min, walk 1 min, repeated": the intervals a run-walk plan uses."""
    return f"run {rw['run']} min, walk {rw['walk']} min, repeated"


def fill(t: Template, days: list[dict], profile, equipment: str | None, goal: str | None = None,
         run_walk: dict | None = None) -> list[dict]:
    """Every planned session without content gets it (content already stored stays as it is)."""
    weeks: dict[int, list] = {}
    for d in days:
        for x in d["sessions"]:
            if x["discipline"] == "strength":
                weeks.setdefault(d["week"], []).append(x)
    for d in days:
        for x in d["sessions"]:
            if x.get("content"):
                continue
            lifts = weeks.get(d["week"], [])
            index = next((i for i, y in enumerate(lifts) if y is x), 0)
            x["content"] = session_content(t, x, d["date"], profile, equipment, len(lifts), index, goal, run_walk)
    return days


def text(c: dict) -> str:
    """The session as they read it: a run in one line; strength as its split and a monospace table."""
    if c["kind"] in ("strength", "routine"):
        rows = [(e["name"], e["dose"]) for e in c["exercises"]]
        return f"{c['type'].capitalize()}, about {c['minutes']} min:\n" + exercises.table(rows, ("Exercise", "Sets"))
    minutes = f", {c['minutes']} min" if c.get("minutes") else ""
    return f"{c['type'].capitalize()}{minutes}: {c['effort']}."


STOP = {"a", "an", "the", "some", "my", "db", "with", "for", "of"}


def _words(text: str) -> set[str]:
    """Words for matching exercise names: lower case, singular ("squats" ~ "squat"), without filler."""
    return {w.rstrip("s") for w in text.lower().replace("-", " ").split() if w not in STOP}


def swap(c: dict, old: str, new: str, equipment: str | None) -> tuple[dict, str] | str:
    """Swap one exercise for another ("squats for lunges"): the library's version of the new one that fits their
    equipment (else their own words), with the old one's sets × reps. (new content, what changed) or why not."""
    if c.get("kind") != "strength":
        return "that session has no exercises to swap"
    hit = next((i for i, e in enumerate(c["exercises"]) if _words(old) & _words(e["name"])), None)
    if hit is None:
        return f"there's no {old.strip()} in that session"
    can = exercises.has(equipment)
    found = [x for groups in exercises.library()["strength"].values() for group in groups for x in group
             if x["needs"] in can and _words(new) & _words(x["name"])]
    have = {e["name"] for e in c["exercises"]}
    name = min(found, key=lambda x: (x["name"] in have, len(_words(x["name"]) - _words(new))))["name"] if found \
        else new.strip().capitalize()                     # a version not already in the session, closest words first
    was = c["exercises"][hit]
    updated = {**c, "exercises": [*c["exercises"][:hit], {"name": name, "dose": was["dose"]},
                                  *c["exercises"][hit + 1:]]}
    return updated, f"{was['name']} → {name} ({was['dose']})"
