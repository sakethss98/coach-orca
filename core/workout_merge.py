"""One workout, whichever sources recorded it (decided 2026-12-02). Workouts come from every source (Apple Watch,
Oura's auto-detect, Whoop later, chat). Two of them overlapping by more than half the shorter one are the same
workout; one is kept, preferring a known type, then one with heart rate and distance, then the longer recording.
Used for activity (what counts today), the goal engine's signals and the post-workout message (sent once).
"""
from datetime import datetime


def _dt(value):
    return datetime.fromisoformat(value) if isinstance(value, str) and value else value


def same(a: dict, b: dict) -> bool:
    """Overlap of more than half the shorter workout."""
    a0, a1, b0, b1 = _dt(a["start"]), _dt(a["end"]), _dt(b["start"]), _dt(b["end"])
    if None in (a0, a1, b0, b1):
        return False
    overlap = (min(a1, b1) - max(a0, b0)).total_seconds()
    shorter = min((a1 - a0).total_seconds(), (b1 - b0).total_seconds())
    if shorter <= 0:                                      # a point in time (duration not recorded): inside the other
        return (a0 == a1 and b0 <= a0 <= b1) or (b0 == b1 and a0 <= b0 <= a1)
    return overlap > shorter / 2


def _known(w: dict) -> bool:
    return (w.get("workout_type") or w.get("kind") or "other") not in ("other", None)


def _score(w: dict) -> tuple:
    longer = (_dt(w["end"]) - _dt(w["start"])).total_seconds()
    return (_known(w), w.get("avg_hr") is not None and (w.get("distance_km") or w.get("km")) is not None, longer)


def preferred(a: dict, b: dict) -> dict:
    return a if _score(a) >= _score(b) else b


def merge(workouts: list[dict]) -> list[dict]:
    """The list with each workout kept once (each kept one records `also_from`: the other sources)."""
    timed = [w for w in workouts if _dt(w.get("start")) and _dt(w.get("end"))]
    untimed = [dict(w) for w in workouts if w not in timed]          # no times: can't be matched, kept as they are
    kept: list[dict] = []
    for w in sorted(timed, key=lambda x: _dt(x["start"])):
        twin = next((k for k in kept if same(k, w)), None)
        if twin is None:
            kept.append(dict(w))
            continue
        best = preferred(twin, w)
        other = w if best is twin else twin
        merged = {**best, "also_from": sorted({*twin.get("also_from", []), other.get("source", "?")})}
        kept[kept.index(twin)] = merged
    return kept + untimed
