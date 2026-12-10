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
from modules.goals import mix as mixes
from programs import library
from programs.schema import Discipline, SessionRef, SessionType, Template, Variant, Week

NAME = "steady"
WEEKS_AHEAD = 8
LIGHTER_EVERY = 4
LIGHTER = 0.75
GROWTH = 0.2                   # ours: under the 25% safety limit, as the build-up weeks
LONG_SHARE = 0.35              # the long run's share of the week
LONG_SHARE_MAX = 0.6           # ours: a long run they told us about is at most this share of the week, so the week keeps
#                                its other runs ("5-10 mi" a week with a 6 mi long run left no runs at all, 2026-12-09)
LONG_GROWTH = 0.1              # "run longer": the long run grows by 10% a week, to their cap
MILE = 1.609344
# Where runs sit from the long day (0): spread out, never the day after the long run (light by the rules).
RUN_OFFSETS = {1: [0], 2: [0, -4], 3: [0, -5, -3], 4: [0, -5, -3, -1], 5: [0, -5, -4, -3, -1],
               6: [0, -5, -4, -3, -2, -1], 7: [0, -5, -4, -3, -2, -1]}
NEAR_LONG = {-2, -1, -6}        # 2 days before the long day, or the day after (week offsets)
LIFT_OFFSETS = {1: [-3], 2: [-5, -2], 3: [-5, -3, -1], 4: [-5, -4, -2, -1], 5: [-5, -4, -3, -2, -1]}
TITLES = {"fit": "Staying fit", "both": "Runs and lifts", "strength": "Getting stronger",
          "new": "Getting started", "mix": "Your mix"}
FOCUS_WORDS = {"consistent": "keep you consistent", "faster": "work on getting faster", "longer": "build your long run",
               "stronger": "build strength alongside your runs"}
NEW_TARGET_KM = {2: 6.0, 3: 9.0, 4: 12.0, 5: 14.0, 6: 16.0, 7: 16.0}      # ours: where a new runner settles


MIN_RUN_KM = 1.6               # a run shorter than about a mile isn't worth its own day: fewer runs that week


def _runs(weekly_km: float, runs: int, long_km: float | None = None,
          longest: float | None = None) -> list[tuple[int, float, str]]:
    """(offset, km, type) for one week's runs: the long run on the long day, the rest shared out exactly (a small
    week has fewer runs rather than runs padded past its distance). `longest`: their longest run before this week;
    no run goes past 1.2x of it, so a week bigger than their runs can hold is smaller for now."""
    runs = max(1, min(runs, 7, int(weekly_km // MIN_RUN_KM) or 1))
    offsets = RUN_OFFSETS[runs]
    long_km = min(long_km or weekly_km * LONG_SHARE, weekly_km) if runs > 1 else weekly_km
    rest = max(weekly_km - long_km, 0)
    others = offsets[1:]
    each = rest / len(others) if others else 0
    if longest:
        top = max(longest, MIN_RUN_KM) * (1 + GROWTH)
        long_km, each = min(long_km, top), min(each, top)
    each = int(each * 10) / 10
    return [(0, int(long_km * 10) / 10, "long")] + [(o, each, "easy") for o in others]


def weeks_for(a: dict, history: dict) -> list[Week]:
    """The weeks from their answers and their recent runs (history: {"run": {"weekly", "longest_30d"}})."""
    persona = a.get("persona", "fit")
    if persona == "mix":
        return _mix_weeks(a, history)
    lifts = lifts_a_week(a)
    if persona == "strength":
        runs = 2 if a.get("easy_runs") in (True, "yes") else 0
        target = 6.0 if runs else 0.0
    elif persona == "new":
        runs = max(2, min(int(a.get("days_per_week") or 3), 4))
        target = NEW_TARGET_KM[runs]
    else:
        runs = max(1, min(int(a.get("run_days") or 3), 6))
        said = a.get("weekly_km")
        # They run 0 now ("Not yet"): where a new runner settles for their run days; nothing said: 24 km (15 mi).
        target = NEW_TARGET_KM[runs] if said is not None and float(said) == 0 else float(said or 0) or 24.0
    told_week, told_long = float(a.get("told_weekly_km") or 0), float(a.get("told_long_km") or 0)
    if runs and told_week:                 # what they told us: week 1 is never below it (onboarding v3 follow-ups)
        target = max(target, told_week)
    mine = (history.get("run") or {})
    recent = max(mine.get("weekly", [])[-3:], default=0)
    if runs and not recent:
        recent = 4.8          # no runs recorded lately: about a mile at a time, 3 a week (profile.NEW_RUNNER)
    level = max(recent, 0)
    start = target if level >= target or not level else level * (1 + GROWTH)
    cap = float(a.get("long_cap_km") or 0)
    out: list[Week] = []
    longest = max(mine.get("longest_30d") or 0, told_long)       # no run grows past 1.2x the longest before it

    def add(phase, week_km, long_now, light=False):
        before = max((_long_of(w) for w in out[-4:]), default=0) or longest
        if out:                                # nor a week past 1.2x the highest of the 3 before it
            week_km = min(week_km, max(_run_km(w) for w in out[-3:]) * (1 + GROWTH))
        out.append(_week(phase, week_km, runs, lifts, a, long_now, lighter=light, longest=before or None))
    weekly = min(start, target) if target else 0
    runs = hybrid_runs(a, runs, lifts) or runs     # Hybrid: the runs left once the lift days are set aside; a
    #                                               spare day gets one more easy run in the generator (`_refill`)
    while target and weekly < target - 1e-6 and len(out) < 12:          # build-up weeks to their target
        add("build_up", weekly, None)
        weekly = min(target, weekly * (1 + GROWTH))
    long_km = None
    for n in range(WEEKS_AHEAD):
        light = (n + 1) % LIGHTER_EVERY == 0
        if a.get("focus") == "longer" and cap and target:
            base_long = target * LONG_SHARE
            # never past 1.2x the longest of the 4 weeks before (the build-up weeks' long runs count): the long-run
            # growth limit holds from the first steady week on (onboarding v3: 28% over after build-up weeks)
            before = max((_long_of(w) for w in out[-4:]), default=0) or base_long
            long_km = min(cap, base_long * (1 + LONG_GROWTH) ** (n + 1), before * (1 + GROWTH)) \
                if not light else None
        week_km = target * (LIGHTER if light else 1)
        long_now = long_km if not light else None
        if long_now:
            week_km += long_now - week_km * LONG_SHARE            # "run longer": the long run grows the week
        if told_long and not light and told_long > (long_km or week_km * LONG_SHARE):
            # their told long run, inside the week's distance (not on top of it), and never so much of it that the
            # week's other runs go
            long_now = min(told_long, week_km * LONG_SHARE_MAX)
        add("base", week_km, long_now, light)
    return out


MIX_KM_PER_RUN = (4.0, 8.0)     # ours: a mix's run is about 2.5 mi, up to about 5 mi when they already run that much


def _mix_weeks(a: dict, history: dict) -> list[Week]:
    """A goal in their own words (modules/goals/mix.py): the mix's sessions a week from their days, placed by the
    rules; runs grow from their level to the mix's share (1.2x a week, as every steady plan), then steady weeks with
    a lighter one every 4th; the other blocks keep their minutes."""
    m = a.get("mix") or mixes.curated("general_fitness")
    days = int(a.get("days_per_week") or 3)
    n_of = mixes.counts(m["weights"], days)
    slots = mixes.place(n_of)
    runs = n_of.get("run", 0)
    recent = max((history.get("run") or {}).get("weekly", [])[-3:], default=0)
    low, high = MIX_KM_PER_RUN
    target = max(low * runs, min(recent, high * runs)) if runs else 0.0
    weekly = min(target, max(recent, 4.8) * (1 + GROWTH)) if runs else 0.0
    theirs = int(a.get("minutes_per_session") or 0)
    minutes = mixes.config()["minutes"]

    def week(phase, km, lighter=False):
        sessions = []
        amounts = _runs(km, runs) if runs and km else []
        longs = [x for x in amounts if x[2] == "long"] or amounts[:1]
        easies = [x for x in amounts if x not in longs]
        for name, at in slots:
            discipline, type_ = name.split(".")
            if discipline == "run":
                src = longs.pop(0) if type_ == "long" and longs else easies.pop(0) if easies else \
                    longs.pop(0) if longs else None
                if src:
                    sessions.append(SessionRef(discipline="run", type="long" if type_ == "long" else "easy",
                                               amount=src[1], at=at))
                continue
            kind = "strength" if discipline == "strength" else type_ if discipline == "mobility" else discipline
            base = minutes.get(kind, 30)
            sessions.append(SessionRef(discipline=discipline, type=type_, at=at,
                                       amount=float(min(base, theirs) if theirs else base)))
        return Week(phase=phase, lighter=lighter, sessions=sessions)
    out = []
    while runs and weekly < target - 1e-6 and len(out) < 12:
        out.append(week("build_up", weekly))
        weekly = min(target, weekly * (1 + GROWTH))
    for n in range(WEEKS_AHEAD):
        light = (n + 1) % LIGHTER_EVERY == 0
        out.append(week("base", target * (LIGHTER if light else 1), lighter=light))
    return out


def mix_disciplines(base: Template) -> dict:
    """The half-marathon template's disciplines + the blocks a mix uses: full-body strength, conditioning intervals,
    mobility and flexibility, core and balance (config/goal_mixes.yaml). Easy blocks are recovery (no load)."""
    d = {k: v.model_copy(deep=True) for k, v in base.disciplines.items()}
    d["strength"].session_types["full"] = SessionType(label="full-body strength", plan_as="strength", intensity=3,
                                                      default_min=40, movements=["deep_knee_bend", "spinal_load"])
    d["conditioning"] = Discipline(measure="min", kinds=[], session_types={
        "intervals": SessionType(label="conditioning intervals", plan_as="HIIT", intensity=4, hard=True,
                                 default_min=25, movements=["jumping"])},
        alternatives={"intervals": "mobility.core"})
    d["mobility"] = Discipline(measure="min", kinds=[], session_types={
        "mobility": SessionType(label="mobility and flexibility", plan_as="mobility", intensity=1, recovery=True,
                                default_min=30),
        "core": SessionType(label="core and balance", plan_as="mobility", intensity=2, recovery=True,
                            default_min=25)})
    return d


def _run_km(week: Week) -> float:
    return sum(x.amount or 0 for x in week.sessions if x.discipline == "run")


def _long_of(week: Week) -> float:
    return max((x.amount or 0 for x in week.sessions if x.discipline == "run" and x.type == "long"), default=0)


def _week(phase: str, weekly_km: float, runs: int, lifts: int, a: dict, long_km: float | None,
          lighter: bool = False, longest: float | None = None) -> Week:
    """One week: `weekly_km` in all, the long run `long_km` (else its usual share)."""
    sessions = []
    if runs and weekly_km:
        week_runs = _runs(weekly_km, runs, long_km, longest)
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
    lifts = lifts_a_week(a)
    shared = base.shared.model_copy(update={
        "strength_per_week": ({} if persona == "strength" else
                              {p: lifts for p in ("build_up", "base")} if lifts else {"build_up": 0, "base": 0}),
        "max_hard_per_week": base.shared.max_hard_per_week})
    variant = Variant(source="Steady weeks (ours, 2026-12-04): their own mileage, a lighter week every 4th",
                      unit="km", weeks=weeks_for(a, history or {}))
    placement = [r for r in base.placement if not r.variants]        # level-only rules (novice) don't apply here
    update = {"name": NAME, "title": TITLES.get(persona, "Your plan"), "event": None, "variants": {NAME: variant},
              "shared": shared, "matches": [], "placement": placement}
    if persona == "mix":                     # a goal in their own words: the mix's blocks, placed in its weeks
        update["disciplines"] = mix_disciplines(base)
        update["shared"] = shared.model_copy(update={"strength_per_week": {}})
        update["title"] = (a.get("mix") or {}).get("title") or TITLES["mix"]
    return base.model_copy(deep=True, update=update)


def hybrid_runs(a: dict, runs: int, lifts: int) -> int | None:
    """The runs a Hybrid week is sized for once its lift days are set aside (at most 6 training days, at least 3
    runs, as the generator's MIN_RUN_DAYS): the week's distance is shared over those, so setting days aside for lifts
    never shrinks it. None for every other plan."""
    if a.get("persona") != "both" or not lifts:
        return None
    return max(min(runs, 3), min(6, runs + lifts) - lifts)


def lifts_a_week(a: dict) -> int:
    """Lifts a week: their lift days (Get stronger; Hybrid, which used to be a fixed 2), 2 for the "feel stronger"
    focus, else none."""
    if a.get("persona") in ("strength", "both") and a.get("lift_days"):
        return int(a["lift_days"])
    return 2 if a.get("persona") == "both" or a.get("focus") == "stronger" else 0


def lifts_wanted(a: dict) -> dict[str, int]:
    """The generator's lifts per phase for these answers (Hybrid, or the "feel stronger" focus)."""
    if a.get("persona") == "strength":
        return {}
    lifts = lifts_a_week(a)
    return {"build_up": lifts, "base": lifts} if lifts else {}


# --- a race date that comes too soon (onboarding v3, part C, 2026-12-05) --------------------------------------------
# The full program doesn't fit before their date. Two plans keep the date anyway, built only as far as the limits
# allow: "finish strong" (runs from their level, the long run growing within the growth limits toward a cap, a
# lighter race week, finishing as the goal) and "extra conditioning" (the same runs, plus easy cross-training that
# is no run load). Both are a dated template with the race as its event, so the generator and validator check
# them like any program (the weekly and long-run growth, the race week's taper, rest days, lift placement).
FINISH_LONG_CAP_KM = 16.0      # ours: a long run of about 10 mi is enough to finish a half; past it, time does the rest
RACE_WEEK_SHARE = 0.6          # ours: the race week's runs before race day, as a share of the week before (taper)
CONDITIONING_MIN = 30          # ours: an easy bike, elliptical or mobility session, off their feet
CONDITIONING_A_WEEK = 2
SECOND_MIN = 20                # ours: a second short session beside an easy run, when their day and readiness allow


MID_MAX_KM = 5.0               # ours: finish strong keeps midweek runs short (about 3 mi at most)
def _finish_config() -> dict:
    import yaml
    from core.config import ROOT
    return yaml.safe_load((ROOT / "config" / "finish_strong.yaml").read_text())


_FINISH = _finish_config()
RUN_WALK = {"run": _FINISH["run_walk"]["run_min"], "walk": _FINISH["run_walk"]["walk_min"]}  # ours: config


def race_weeks(a: dict, history: dict, weeks_left: int, race_km: float, conditioning: bool = False) -> list[Week]:
    """`weeks_left` weeks ending in the race week. The long run grows first (1.2x a week, under the 25% limits)
    toward FINISH_LONG_CAP_KM; midweek runs stay easy and short, added one at a time as the week's growth allows,
    and grow (1.2x, up to MID_MAX_KM) only once the long run has reached its cap (onboarding v3 follow-ups,
    2026-12-05: race-ready first). The last week holds the race and two short easy runs."""
    runs = max(2, min(int(a.get("days_per_week") or a.get("run_days") or 3), 5))
    mine = history.get("run") or {}
    weekly = max(max(mine.get("weekly", [])[-3:], default=0), 4.8)
    longest = max(mine.get("longest_30d") or 0, 1.6)
    mid = min(MID_MAX_KM, max(MIN_RUN_KM, (weekly - longest) / max(runs - 1, 1)))
    long_km = longest
    out: list[Week] = []
    for _ in range(max(weeks_left - 1, 0)):
        top = weekly * (1 + GROWTH)                        # this week's room (1.2x the week before)
        capped = long_km >= FINISH_LONG_CAP_KM - 1e-6
        long_km = min(FINISH_LONG_CAP_KM, long_km * (1 + GROWTH), top)
        if capped:                                         # race-ready long run: now the midweek runs grow
            mid = min(MID_MAX_KM, mid * (1 + GROWTH))
        n = max(0, min(runs - 1, int((top - long_km) // mid + 1e-9)))
        offsets = RUN_OFFSETS[n + 1][1:]
        long_km = int(long_km * 10) / 10
        week = Week(phase="build_up", sessions=[SessionRef(discipline="run", type="long", amount=long_km, at=0)] +
                    [SessionRef(discipline="run", type="easy", amount=int(mid * 10) / 10, at=o) for o in offsets])
        weekly = sum(s.amount or 0 for s in week.sessions)
        if conditioning:          # off their feet, optional: on free days, and a short second one beside an easy run
            used = {s.at for s in week.sessions}
            free = [o for o in (-6, -4, -2, -1, -3, -5) if o not in used][:CONDITIONING_A_WEEK]
            week.sessions += [SessionRef(discipline="cross", type="cross", amount=float(CONDITIONING_MIN), at=o,
                                         optional=True) for o in free]
            easy = next((s.at for s in week.sessions if s.discipline == "run" and s.type == "easy"), None)
            if easy is not None:
                week.sessions.append(SessionRef(discipline="cross", type="cross", amount=float(SECOND_MIN), at=easy,
                                                optional=True))
        out.append(week)
    before = sum(s.amount or 0 for s in out[-1].sessions if s.discipline == "run") if out else weekly
    easy = round(max(before * RACE_WEEK_SHARE / 2, 1.0), 1)
    race = Week(phase="taper", sessions=[SessionRef(discipline="run", type="short", amount=easy, at=-5),
                                         SessionRef(discipline="run", type="short", amount=easy, at=-3),
                                         SessionRef(discipline="run", type="race", amount=race_km, at=0)])
    return out + [race]


def run_walk_for(weekly_mi: float, no_runs: bool) -> dict | None:
    """Run-walk intervals for a newer runner keeping a close date (no runs recorded, or under about 10 mi a week),
    else None."""
    return dict(RUN_WALK) if no_runs or weekly_mi < NEWER_MI else None


NEWER_MI = _FINISH["newer_mi_a_week"]      # ours: config/finish_strong.yaml


def race_template(a: dict, history: dict, weeks_left: int, conditioning: bool = False) -> Template:
    """The half-marathon template's disciplines, types and rules, with one variant of `weeks_left` weeks to their
    date (`race_weeks`) and its event: a dated template the generator and validator treat like any program."""
    base = library.load("half_marathon")
    name = "finish_conditioning" if conditioning else "finish"
    variant = Variant(source="Their date kept: runs from their level within the growth limits (ours, 2026-12-05)",
                      unit="km", weeks=race_weeks(a, history, weeks_left, base.event.amount, conditioning))
    placement = [r for r in base.placement if not r.variants]
    return base.model_copy(deep=True, update={"name": name, "variants": {name: variant}, "matches": [],
                                              "placement": placement,
                                              "shared": base.shared.model_copy(update={
                                                  "strength_per_week": {"build_up": 0, "taper": 0}})})


def longest_before(days: list[dict], race_day) -> float:
    """The longest run in the plan before race day (km)."""
    return max((x.get("amount") or 0 for d in days if d["date"] < race_day for x in d["sessions"]
                if x["discipline"] == "run" and x["type"] == "long"), default=0)


RACE_OPTIONS = ("finish", "finish_conditioning")


def race_template_of(name: str, weeks: list[dict]) -> Template:
    """A kept-date template from its stored weeks: the plan stays the one they said yes to."""
    base = library.load("half_marathon")
    variant = Variant(source="Their date kept: runs from their level within the growth limits (ours, 2026-12-05)",
                      unit="km", weeks=[Week(**w) for w in weeks])
    placement = [r for r in base.placement if not r.variants]
    return base.model_copy(deep=True, update={"name": name, "variants": {name: variant}, "matches": [],
                                              "placement": placement,
                                              "shared": base.shared.model_copy(update={
                                                  "strength_per_week": {"build_up": 0, "taper": 0}})})
