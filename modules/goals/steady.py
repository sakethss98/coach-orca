"""Plans with no race (2026-12-04 personas): run to stay fit, run + lift, get stronger, new to exercise. A template
is built here from their answers and goes through the same generator and checks as a race program (the long-run and
weekly growth limits, rest days, lift placement, their time), so nothing about safety is written twice. It rolls
forward week by week with no end date (`service.roll_forward`). Pure.

Weeks: from where they are now (their recent weeks, never below what they chose) up to their weekly target at most
1.2x a week (build-up weeks), then steady weeks at the target with a lighter week every 4th (75%). No race-effort
sessions. Focus: faster = one quicker run a week; longer = the long run grows up to their cap (within the growth
limit); stronger (or run + lift) = 2 lifts a week. Get stronger: lifts on their lift days, easy runs only if they want
them.
"""
from programs import library
from programs.schema import SessionRef, Template, Variant, Week

NAME = "steady"
WEEKS_AHEAD = 8
LIGHTER_EVERY = 4
LIGHTER = 0.75
GROWTH = 0.2                   # ours: under the 25% safety limit, as the build-up weeks
LONG_SHARE = 0.35              # the long run's share of the week
LONG_GROWTH = 0.1              # "run longer": the long run grows by 10% a week, to their cap
MILE = 1.609344
# Where runs sit from the long day (0): spread out, never the day after the long run (light by the rules).
RUN_OFFSETS = {1: [0], 2: [0, -4], 3: [0, -5, -3], 4: [0, -5, -3, -1], 5: [0, -5, -4, -3, -1],
               6: [0, -5, -4, -3, -2, -1], 7: [0, -5, -4, -3, -2, -1]}
NEAR_LONG = {-2, -1, -6}        # 2 days before the long day, or the day after (week offsets)
LIFT_OFFSETS = {1: [-3], 2: [-5, -2], 3: [-5, -3, -1], 4: [-5, -4, -2, -1], 5: [-5, -4, -3, -2, -1]}
TITLES = {"fit": "Staying fit", "both": "Runs and lifts", "strength": "Getting stronger",
          "new": "Getting started"}
FOCUS_WORDS = {"consistent": "keep you consistent", "faster": "work on getting faster", "longer": "build your long run",
               "stronger": "build strength alongside your runs"}
NEW_TARGET_KM = {2: 6.0, 3: 9.0, 4: 12.0, 5: 14.0, 6: 16.0, 7: 16.0}      # ours: where a new runner settles


MIN_RUN_KM = 1.6               # a run shorter than about a mile isn't worth its own day: fewer runs that week


def _runs(weekly_km: float, runs: int, long_km: float | None = None) -> list[tuple[int, float, str]]:
    """(offset, km, type) for one week's runs: the long run on the long day, the rest shared out exactly (a small
    week has fewer runs rather than runs padded past its distance)."""
    runs = max(1, min(runs, 7, int(weekly_km // MIN_RUN_KM) or 1))
    offsets = RUN_OFFSETS[runs]
    long_km = long_km or (weekly_km * LONG_SHARE if runs > 1 else weekly_km)
    rest = max(weekly_km - long_km, 0)
    others = offsets[1:]
    each = int(rest / len(others) * 10) / 10 if others else 0
    return [(0, int(long_km * 10) / 10, "long")] + [(o, each, "easy") for o in others]


def weeks_for(a: dict, history: dict) -> list[Week]:
    """The weeks from their answers and their recent runs (history: {"run": {"weekly", "longest_30d"}})."""
    persona = a.get("persona", "fit")
    lifts = int(a.get("lift_days") or (2 if persona == "both" or a.get("focus") == "stronger" else 0))
    if persona == "strength":
        runs = 2 if a.get("easy_runs") in (True, "yes") else 0
        target = 6.0 if runs else 0.0
    elif persona == "new":
        runs = max(2, min(int(a.get("days_per_week") or 3), 4))
        target = NEW_TARGET_KM[runs]
    else:
        runs = max(1, min(int(a.get("run_days") or 3), 6))
        target = float(a.get("weekly_km") or 0) or 24.0
    mine = (history.get("run") or {})
    recent = max(mine.get("weekly", [])[-3:], default=0)
    if persona == "new" and not recent:
        recent = 4.8                                    # about a mile at a time, 3 a week (profile.NEW_RUNNER)
    level = max(recent, 0)
    start = target if level >= target or not level else level * (1 + GROWTH)
    cap = float(a.get("long_cap_km") or 0)
    out: list[Week] = []
    weekly, k = min(start, target) if target else 0, 0
    while target and weekly < target - 1e-6 and len(out) < 12:          # build-up weeks to their target
        out.append(_week("build_up", weekly, runs, lifts, a, None))
        weekly = min(target, weekly * (1 + GROWTH))
    long_km = None
    for n in range(WEEKS_AHEAD):
        light = (n + 1) % LIGHTER_EVERY == 0
        if a.get("focus") == "longer" and cap and target:
            base_long = target * LONG_SHARE
            long_km = min(cap, base_long * (1 + LONG_GROWTH) ** (n + 1)) if not light else None
        out.append(_week("base", target * (LIGHTER if light else 1), runs, lifts, a,
                         long_km if not light else None, lighter=light))
        k += 1
    return out


def _week(phase: str, weekly_km: float, runs: int, lifts: int, a: dict, long_km: float | None,
          lighter: bool = False) -> Week:
    sessions = []
    if runs and weekly_km:
        week_runs = _runs(weekly_km + ((long_km - weekly_km * LONG_SHARE) if long_km else 0), runs, long_km)
        if a.get("persona") == "strength":           # strength-led: easy runs only, no long run
            week_runs = [(o, round(weekly_km / len(week_runs), 1), "easy") for o, _, _ in week_runs]
        if a.get("focus") == "faster" and len(week_runs) > 2 and not lighter:      # one quicker run a week
            offset, km, _ = week_runs[1]
            week_runs[1] = (offset, km, "pace")
        sessions += [SessionRef(discipline="run", type=kind, amount=km, at=offset) for offset, km, kind in week_runs]
    if a.get("persona") == "strength" and lifts:
        offsets = LIFT_OFFSETS[min(lifts, 5)] if runs else [0] + LIFT_OFFSETS[min(lifts, 5)][:lifts - 1]
        turn = 0
        for o in offsets[:lifts]:
            if o in NEAR_LONG:                         # no leg lift right before or after the long day (the rules)
                kind = "upper"
            else:
                kind = ("lower", "upper")[turn % 2]
                turn += 1
            sessions.append(SessionRef(discipline="strength", type=kind, amount=float(a.get("lift_minutes") or 45),
                                       at=o))
    return Week(phase=phase, lighter=lighter, sessions=sessions)


def template(a: dict, history: dict | None = None) -> Template:
    """The template for their answers: the half-marathon template's disciplines, session types and placement rules
    (the same safety), one variant "steady" with these weeks, no event."""
    base = library.load("half_marathon")
    persona = a.get("persona", "fit")
    lifts = int(a.get("lift_days") or (2 if persona == "both" or a.get("focus") == "stronger" else 0))
    shared = base.shared.model_copy(update={
        "strength_per_week": ({} if persona == "strength" else
                              {p: lifts for p in ("build_up", "base")} if lifts else {"build_up": 0, "base": 0}),
        "max_hard_per_week": base.shared.max_hard_per_week})
    variant = Variant(source="Steady weeks (ours, 2026-12-04): their own mileage, a lighter week every 4th",
                      unit="km", weeks=weeks_for(a, history or {}))
    placement = [r for r in base.placement if not r.variants]        # level-only rules (novice) don't apply here
    return base.model_copy(deep=True, update={"name": NAME, "title": TITLES.get(persona, "Your plan"), "event": None,
                                              "variants": {NAME: variant}, "shared": shared, "matches": [],
                                              "placement": placement})


def lifts_wanted(a: dict) -> dict[str, int]:
    """The generator's lifts per phase for these answers (run + lift, or the "feel stronger" focus): 2 a week."""
    if a.get("persona") == "strength":
        return {}
    lifts = 2 if a.get("persona") == "both" or a.get("focus") == "stronger" else 0
    return {"build_up": lifts, "base": lifts} if lifts else {}
