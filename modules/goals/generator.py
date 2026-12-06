"""A template + a profile + a start (+ a dated event) -> every day of the plan. Pure, and generic: it knows sessions,
disciplines, anchors and the template's placement rules, never a sport.

1. Only an approved template that passes the safety checks makes a plan (programs/library.require_approved).
2. Weeks: the variant's weeks from the entry week on, the entry week repeated first for any extra weeks (holding
   steady). Each week ends on its anchor day: the long session's weekday they chose; the last week ends on the
   event day.
3. Template sessions land at their offsets; strength sessions are placed by the rules (after an easy session the
   rules allow, else on a free day while rest days remain; the preferred days first).
4. Fewer days a week than the template: sessions go in the template's drop order, then strength.
5. Limits: a session using a movement they must avoid becomes its alternative, else it's dropped; no effort over
   the cap. A day over their time loses its added strength session.
6. validate_plan on the result: any error is returned and nothing may be written.
"""
from datetime import date, timedelta

from programs.library import require_approved
from programs.profile import Profile
from programs.schema import Template
from programs.validate import minutes_of, validate_plan
from modules.goals.feasibility import anchors

MIN_RUN_DAYS = 3          # ours: a hybrid week keeps at least 3 run days (the long run and two more)
TIME_SLACK = 0.05         # as programs/validate.py's time check (config/program_safety.yaml time_slack)


def _ref(name: str) -> tuple[str, str | None]:
    discipline, _, type_ = name.partition(".")
    return discipline, type_ or None


def _matches(x: dict, name: str | None) -> bool:
    discipline, type_ = _ref(name or "")
    return x["discipline"] == discipline and (type_ is None or x["type"] == type_)


def _session(t: Template, discipline: str, type_: str, amount, minutes=None, optional: bool = False) -> dict:
    return {"discipline": discipline, "type": type_, "amount": amount, "minutes": minutes,
            "intensity": t.session_type(discipline, type_).intensity, **({"optional": True} if optional else {})}


def _rule(week, kind: str, session: dict | None = None):
    """The week's variant rules of one kind (for this session, when given)."""
    return [r for r in week.rules if r.kind == kind and (session is None or _matches(session, r.session))]


class _Week:
    def __init__(self, n: int, tweek: int, phase: str, anchor: date, previous: date | None, rules: list,
                 event: date | None):
        self.n, self.tweek, self.phase, self.anchor, self.previous = n, tweek, phase, anchor, previous
        self.rules, self.event = rules, event
        self.days: dict[date, list[dict]] = {}
        self.time_short: list[dict] = []     # lifts dropped for time: what the day needed, what they have
        self.rest_days: list[int] = []       # weekdays they keep off

    def window(self) -> list[date]:
        return [self.anchor - timedelta(days=6 - i) for i in range(7)]

    def training_days(self) -> int:
        """Days with a session that counts (an optional one is no training day)."""
        return sum(1 for d in self.window() if any(not x.get("optional") for x in self.days.get(d, [])))


def _strength_ok(t: Template, week: _Week, day: date, x: dict, max_days: int, profile: Profile | None = None) -> bool:
    """May strength session x go on this day? The template's placement rules, read generically; on a day that
    already has a session, only when both fit their time that day."""
    on_day = week.days.get(day, [])
    if on_day and profile is not None:
        limit = profile.longest_session_min if day == week.anchor else profile.minutes_per_session
        need = sum(minutes_of(s, t, profile) or 0 for s in on_day) + (minutes_of(x, t, profile) or 0)
        if limit and need > limit * (1 + TIME_SLACK):
            week.time_short.append({"needed_min": round(need), "limit_min": limit})
            return False
    if day == week.anchor or any(s["discipline"] == x["discipline"] for s in on_day):
        return False
    for r in _rule(week, "rest_before_long"):
        if week.anchor - timedelta(days=r.days) <= day < week.anchor:
            return False
    for r in _rule(week, "light_after_long"):
        if week.previous and week.previous < day <= week.previous + timedelta(days=r.days) and \
                not any(_matches(x, n) for n in r.allow):
            return False
    if day.weekday() in week.rest_days:                 # a day they keep off
        return False
    for r in _rule(week, "keep_away_from_event", x):
        if week.event and week.event - timedelta(days=r.days) <= day < week.event:
            return False
    for r in _rule(week, "keep_away_from_long", x):
        if week.anchor - timedelta(days=r.before or 0) <= day < week.anchor:
            return False
        if week.previous and week.previous < day <= week.previous + timedelta(days=r.after or 0):
            return False
    for r in _rule(week, "keep_away_from_hard", x):
        nxt = [day + timedelta(days=k) for k in range(1, (r.before or 1) + 1)]
        if any(t.session_type(s["discipline"], s["type"]).hard for d in nxt for s in week.days.get(d, [])):
            return False
    for r in _rule(week, "pair_only_after", x):
        if any(not any(_matches(s, w) for w in r.with_) for s in on_day):
            return False
    for r in _rule(week, "not_paired_with_longest", x):
        others = [(s["amount"] or 0) for d in week.window() if d != week.anchor for s in week.days.get(d, [])
                  if s["discipline"] == r.discipline]
        longest = max(others, default=None)
        if longest and any(s["discipline"] == r.discipline and (s["amount"] or 0) == longest for s in on_day):
            return False
    if not on_day:                                     # a free day becomes a training day
        rest_needed = max(t.shared.min_rest_days, 1)
        if week.training_days() + 1 > min(max_days, 7 - rest_needed):
            return False
    return True


def _place_strength(t: Template, week: _Week, count: int, max_days: int, profile: Profile | None = None,
                    standalone_first: bool = False) -> list[str]:
    """Strength sessions for the week, in the template's type order; returns what couldn't be placed. A hybrid
    plan (standalone_first) puts each lift on a day of its own when the days allow, and stacks one on a run day only
    when both fit their time."""
    types = t.shared.strength_types
    missed = []
    for k in range(count):
        placed = False
        for name in types[k % len(types):] + types[:k % len(types)]:
            discipline, type_ = _ref(name)
            st = t.session_type(discipline, type_)
            size = min(st.default_min, profile.minutes_per_session) if profile and profile.minutes_per_session \
                and st.default_min else st.default_min           # a lift fits their session time
            x = _session(t, discipline, type_, size)
            prefer = [week.anchor + timedelta(days=o) for r in _rule(week, "prefer_days_before_long", x)
                      for o in r.offsets]
            paired = [d for d in week.window() if week.days.get(d) and d not in prefer]
            free = [d for d in week.window() if not week.days.get(d) and d not in prefer]
            free = sorted(free, key=lambda d: d.weekday() < 5)           # weekends are training days: those first
            if standalone_first:
                order = [d for d in prefer if not week.days.get(d)] + free + \
                    [d for d in prefer if week.days.get(d)] + paired
            else:
                order = prefer + paired + free
            for day in order:
                if week.anchor - timedelta(days=6) <= day <= week.anchor and \
                        _strength_ok(t, week, day, x, max_days, profile):
                    week.days.setdefault(day, []).append(x)
                    placed = True
                    break
            if placed:
                break
        if not placed:
            missed.append(f"week {week.n}: no day for strength session {k + 1}")
    return missed


def _off_days(t: Template, week: _Week) -> list[str]:
    """Sessions on a day they keep off move to a free day that week (not their days off, not next to the long day by
    the template's rules: the checks decide), else they go. The long day itself is theirs to choose, so it stays."""
    moved = []
    for day in sorted(week.days):
        if day.weekday() not in week.rest_days or day == week.anchor or not week.days.get(day):
            continue
        for x in list(week.days[day]):
            spot = next((d for d in sorted(week.window(), key=lambda d: (d.weekday() >= 5, d))
                         if not week.days.get(d) and d.weekday() not in week.rest_days and d != week.anchor
                         and not (week.anchor - timedelta(days=1) == d and _rule(week, "rest_before_long"))
                         and not (week.previous and week.previous + timedelta(days=1) == d
                                  and not t.session_type(x["discipline"], x["type"]).recovery)), None)
            week.days[day].remove(x)
            if spot:
                week.days[spot] = [x]
                moved.append(f"{day:%a %b %-d}: {x['discipline']}.{x['type']} moved to {spot:%a} (a day off)")
            else:
                moved.append(f"{day:%a %b %-d}: {x['discipline']}.{x['type']} dropped (a day off)")
    return moved


def _drop_to_days(t: Template, week: _Week, max_days: int, kept: list | None = None) -> list[str]:
    """Days go until the week has at most `max_days` training days; `kept` collects (day, sessions) dropped, so a
    hybrid week can give a spare day back to its run (`_refill`)."""
    dropped = []
    order = t.shared.drop_order + [f"{_ref(n)[0]}" for n in t.shared.strength_types]
    for name in order:
        # weekdays go before weekend days (weekends are training days), the latest first, as before
        for day in sorted(week.days, key=lambda d: (d.weekday() < 5, d), reverse=True):
            if week.training_days() <= max_days:
                return dropped
            if len(week.days[day]) == 1 and _matches(week.days[day][0], name):
                dropped.append(f"week {week.n} {day:%a %b %-d}: {week.days[day][0]['discipline']}."
                               f"{week.days[day][0]['type']} (fewer days a week)")
                if kept is not None:
                    kept.append((day, week.days[day]))
                week.days[day] = []
    # Still too many days (the drop order ran out): the shortest days that aren't the long one or the event go.
    while week.training_days() > max_days:
        days = [d for d in week.window() if week.days.get(d) and d != week.anchor
                and not any(t.session_type(x["discipline"], x["type"]).event for x in week.days[d])]
        if not days:
            break
        day = min(days, key=lambda d: (sum(x.get("amount") or 0 for x in week.days[d] if x["discipline"] ==
                                           week.days[d][0]["discipline"]), d.weekday() >= 5))
        dropped.append(f"week {week.n} {day:%a %b %-d}: " + ", ".join(f"{x['discipline']}.{x['type']}"
                                                                     for x in week.days[day]) + " (fewer days a week)")
        if kept is not None:
            kept.append((day, week.days[day]))
        week.days[day] = []
    return dropped


def _cap_days(t: Template, week: _Week, discipline: str, most: int) -> list[str]:
    """At most `most` days a week with this discipline (a direction rule): the drop order first, then the shortest;
    never the long session or the event."""
    def days_with():
        return [d for d in week.window() if any(x["discipline"] == discipline for x in week.days.get(d, []))]
    dropped = []
    order = [n for n in t.shared.drop_order if _ref(n)[0] == discipline]
    while len(days_with()) > most:
        candidates = [(d, x) for d in days_with() for x in week.days[d] if x["discipline"] == discipline
                      and not (t.session_type(discipline, x["type"]).long or t.session_type(discipline, x["type"]).event)]
        if not candidates:
            break
        ranked = sorted(candidates, key=lambda c: (next((i for i, n in enumerate(order) if _matches(c[1], n)),
                                                         len(order)), c[1]["amount"] or 0))
        day, x = ranked[0]
        week.days[day] = [y for y in week.days[day] if y is not x]      # a lift after it stays, on its own
        dropped.append(f"week {week.n} {day:%a %b %-d}: {discipline}.{x['type']} (at most {most} {discipline} days)")
    return dropped


def apply_limits(t: Template, profile: Profile, week) -> list[str]:
    """Sessions a limit rules out become their alternative, else they go; no effort over the cap. `week.days` =
    {date: [session]} (changed in place); returns the changes in words."""
    changes = []
    for day, sessions in week.days.items():
        active = [lim for lim in profile.limits if lim.active(day)]
        if not active:
            continue
        avoid = {m for lim in active for m in lim.avoid}
        caps = [lim.intensity_cap for lim in active if lim.intensity_cap]
        kept = []
        for x in sessions:
            st = t.session_type(x["discipline"], x["type"])
            if set(st.movements) & avoid:
                alt = t.disciplines[x["discipline"]].alternatives.get(x["type"])
                alt_d, alt_t = _ref(alt) if alt else (None, None)
                alt_st = t.session_type(alt_d, alt_t) if alt else None
                if alt_st and not set(alt_st.movements) & avoid:
                    same = t.disciplines[alt_d].measure == t.disciplines[x["discipline"]].measure
                    amount = x["amount"] if same else (alt_st.default_min or minutes_of(x, t, profile))
                    kept.append(_session(t, alt_d, alt_t, amount, x["minutes"] if same else None))
                    changes.append(f"{day:%a %b %-d}: {x['discipline']}.{x['type']} -> {alt} (their "
                                   f"{active[0].body_area})")
                else:
                    changes.append(f"{day:%a %b %-d}: {x['discipline']}.{x['type']} dropped (their "
                                   f"{active[0].body_area})")
                continue
            kept.append(x)
        for x in kept:
            if caps:
                x["intensity"] = min(x["intensity"], min(caps))
        week.days[day] = kept
    return changes


def _fit_time(t: Template, profile: Profile, week: _Week) -> list[str]:
    """A day over their time loses its added strength session (the template's own sessions stay)."""
    dropped = []
    for day, sessions in week.days.items():
        limit = profile.longest_session_min if day == week.anchor else profile.minutes_per_session
        if not limit or len(sessions) < 2:
            continue
        total = sum(minutes_of(x, t, profile) or 0 for x in sessions)
        if total > limit:
            lifts = [x for x in sessions if any(_matches(x, n) for n in t.shared.strength_types)]
            if lifts:
                sessions.remove(lifts[-1])
                week.time_short.append({"needed_min": round(total), "limit_min": limit})
                dropped.append(f"{day:%a %b %-d}: {lifts[-1]['discipline']}.{lifts[-1]['type']} dropped "
                               f"(over their {limit} min)")
    return dropped


BUILD_UP = "build_up"


def _scaled(t: Template, week, fraction: float):
    """A build-up week: the template week with every distance session at `fraction` of its size (to 0.1 km, at
    least 1 km), easy recovery sessions as they are."""
    sessions = []
    for s in week.sessions:
        measure = t.disciplines[s.discipline].measure
        st = t.session_type(s.discipline, s.type)
        if s.amount and measure == "km" and not st.recovery:
            s = s.model_copy(update={"amount": max(1.0, int(s.amount * fraction * 10) / 10)})
        sessions.append(s)
    return week.model_copy(update={"phase": BUILD_UP, "lighter": False, "sessions": sessions})


RECOVERY = "recovery"


def _easy(t: Template, week, fraction: float):
    """A recovery week after a race: the week's distance sessions all as easy runs (no long, pace or test runs) at
    `fraction` of their size (to 0.1 km, at least 1 km); easy recovery sessions as they are."""
    sessions = []
    for s in week.sessions:
        d = t.disciplines[s.discipline]
        st = t.session_type(s.discipline, s.type)
        if s.amount and d.measure == "km" and not st.recovery:
            easy = next((k for k, x in d.session_types.items() if not (x.hard or x.long or x.event or x.pace == "race")
                         and x.intensity <= 3), s.type)
            s = s.model_copy(update={"type": easy, "amount": max(1.0, int(s.amount * fraction * 10) / 10)})
        sessions.append(s)
    return week.model_copy(update={"phase": RECOVERY, "lighter": False, "sessions": sessions})


def _steady_lifts(t: Template, weeks: list) -> list[str]:
    """Lifts a week never jump past the weekly growth limit over the 3 weeks before (a lift fits some weeks and not
    others when it has to share a day with a run): the extra one goes, a stacked one first."""
    from programs.validate import safety
    growth, back = safety()["weekly_growth_max"], safety()["growth_lookback_weeks"]
    counts, dropped = [], []
    for week in weeks:
        lifts = [(d, x) for d in sorted(week.days) for x in week.days[d]
                 if any(_matches(x, n) for n in t.shared.strength_types)]
        top = max(counts[-back:], default=0)
        most = int(top * (1 + growth)) if top else len(lifts)
        extra = len(lifts) - most
        for d, x in sorted(lifts, key=lambda dx: (len(week.days[dx[0]]) == 1, dx[0]))[:max(extra, 0)]:
            week.days[d].remove(x)
            dropped.append(f"{d:%a %b %-d}: {x['discipline']}.{x['type']} dropped (lifts kept steady week to week)")
        counts.append(min(len(lifts), most))
    return dropped


def _taper_lifts(t: Template, weeks: list, race_day: date | None) -> list[str]:
    """Lifts in the 6 days before the race stay within the taper limit of the peak week's lifts (one lift a week
    all along would otherwise be 100% of it): the extra ones go."""
    from programs.validate import safety
    if race_day is None:
        return []
    def lift_minutes(xs):
        return sum(x.get("amount") or 0 for x in xs if any(_matches(x, n) for n in t.shared.strength_types))
    peak = max((lift_minutes([x for xs in w.days.values() for x in xs]) for w in weeks), default=0)
    near = [(d, x) for w in weeks for d, xs in w.days.items() for x in xs if race_day - timedelta(days=6) <= d < race_day
            and any(_matches(x, n) for n in t.shared.strength_types)]
    dropped = []
    while near and lift_minutes([x for _, x in near]) > peak * safety()["taper_max_of_peak"] + 1e-9:
        d, x = near.pop()
        next(w for w in weeks if d in w.days).days[d].remove(x)
        dropped.append(f"{d:%a %b %-d}: {x['discipline']}.{x['type']} dropped (race-week taper)")
    return dropped


def _smooth_growth(t: Template, weeks: list, profile: Profile) -> list[str]:
    """A week whose load in a discipline would grow past the limit over the highest of the 3 weeks before (their own
    weeks first) has its midweek sessions of it trimmed, the longest first, until it fits: lower load only, so
    nothing else gets less safe. (Dropped or capped days can make one week bigger than the last.)"""
    from programs.validate import safety
    growth, back = safety()["weekly_growth_max"], safety()["growth_lookback_weeks"]
    trimmed = []
    for name, d in t.disciplines.items():
        if d.measure == "min":
            trimmed += _smooth_minutes(t, name, weeks, profile, growth, back)
            continue
        if d.measure != "km":
            continue
        loads = list((profile.history.get(name) or {}).get("weekly", []))
        for week in weeks:
            def load():
                return sum(x.get("amount") or 0 for xs in week.days.values() for x in xs if x["discipline"] == name
                           and not t.session_type(x["discipline"], x["type"]).recovery
                           and not t.session_type(x["discipline"], x["type"]).event)
            base = max(loads[-back:], default=0)
            limit = base * (1 + growth) - 0.05
            if base > 0 and load() > limit:
                mid = sorted((x for day, xs in week.days.items() if day != week.anchor for x in xs
                              if x["discipline"] == name and x.get("amount")
                              and not t.session_type(x["discipline"], x["type"]).event),
                             key=lambda x: -x["amount"])
                for x in mid:
                    over = load() - limit
                    if over <= 0:
                        break
                    cut = min(over, x["amount"] - 1.0)
                    if cut > 0:
                        x.setdefault("capped_from", x["amount"])
                        x["amount"] = int((x["amount"] - cut) * 10) / 10
                trimmed.append(f"week {week.n}: {name} trimmed to grow at most {growth * 100:.0f}%")
            loads.append(load())
    return trimmed


def _rest_needed(t: Template) -> int:
    return max(t.shared.min_rest_days, 1)


def _refill(t: Template, weeks: list, max_days: int, profile: Profile) -> list[str]:
    """A hybrid week's spare days go back to runs (onboarding v3 follow-ups, 2026-12-05): days were set aside for
    lifts, and a lift that didn't stay (time, the lift-count limit) left its day empty, or the runs were sized for
    fewer days. Every day they gave us is a training day: each empty day gets back the run it held (the easiest
    first), else one more easy run like the week's shortest, while the week keeps its rest days and the template's
    rules about the long day, and only while the week's run load stays within the growth limit over the 3 weeks
    before (a run that would break it leaves the day off: `week.kept_off`)."""
    from programs.validate import safety
    growth, back_n = safety()["weekly_growth_max"], safety()["growth_lookback_weeks"]
    loads = list((profile.history.get("run") or {}).get("weekly", []))
    added = []

    def load(week):
        return sum(x.get("amount") or 0 for xs in week.days.values() for x in xs if x["discipline"] == "run"
                   and not (st := t.session_type(x["discipline"], x["type"])).recovery and not st.event)
    for week in weeks:
        room = min(max_days, 7 - _rest_needed(t)) - week.training_days()
        base = max(loads[-back_n:], default=0)
        limit = base * (1 + growth) - 0.05 if base > 0 else None

        def fits(xs):
            more = sum(x.get("amount") or 0 for x in xs if x["discipline"] == "run")
            return limit is None or load(week) + more <= limit
        if room <= 0 or "run" not in t.disciplines:
            loads.append(load(week))
            continue
        back = sorted(((d, xs) for d, xs in getattr(week, "set_aside", []) if xs and not week.days.get(d)
                       and d.weekday() not in week.rest_days and any(x["discipline"] == "run" for x in xs)),
                      key=lambda dx: (max(x["intensity"] for x in dx[1]), sum(x.get("amount") or 0 for x in dx[1])))
        for day, xs in back:
            if room <= 0:
                break
            if not fits(xs):
                week.kept_off = True
                continue
            week.days[day] = [dict(x) for x in xs]
            room -= 1
            added.append(f"week {week.n} {day:%a %b %-d}: " + ", ".join(f"{x['discipline']}.{x['type']}" for x in xs)
                         + " back on a spare day")
        easy = sorted((x for d in week.window() if d != week.anchor for x in week.days.get(d, [])
                       if t.disciplines[x["discipline"]].measure == "km" and x.get("amount")
                       and not (st := t.session_type(x["discipline"], x["type"])).long and not st.event
                       and not st.hard and not st.recovery and not x.get("optional")), key=lambda x: x["amount"])
        if not easy:
            loads.append(load(week))
            continue
        for day in sorted(week.window(), key=lambda d: (d.weekday() >= 5, d)):
            if room <= 0:
                break
            if week.days.get(day) or day == week.anchor or day.weekday() in week.rest_days or \
                    not _run_day_ok(week, day):
                continue
            if not fits([easy[0]]):
                week.kept_off = True
                break
            week.days[day] = [{k: v for k, v in easy[0].items() if k != "capped_from"}]
            room -= 1
            added.append(f"week {week.n} {day:%a %b %-d}: {easy[0]['discipline']}.{easy[0]['type']} on a spare day")
        if getattr(week, "kept_off", False) and room > 0 and "cross" in t.disciplines:
            # a day the growth limit keeps free of a run: an optional easy walk or mobility session (no run load,
            # no training day), not an empty day (follow-ups, 2026-12-05)
            for day in sorted(week.window(), key=lambda d: (d.weekday() >= 5, d)):
                if room <= 0:
                    break
                if week.days.get(day) or day == week.anchor or day.weekday() in week.rest_days:
                    continue
                week.days[day] = [_session(t, "cross", "cross", float(SPARE_EASY_MIN), optional=True)]
                week.spare_easy = getattr(week, "spare_easy", 0) + 1
                room -= 1
                added.append(f"week {week.n} {day:%a %b %-d}: an optional easy session on a spare day")
        loads.append(load(week))
    return added


SPARE_EASY_MIN = 25          # ours: an optional 20-30 min walk or mobility session on a day a run can't go


def _run_day_ok(week: _Week, day: date) -> bool:
    """May an easy run go on this free day? The template's rules about the long day: a rest day before it, and a
    light day after the last one."""
    for r in _rule(week, "rest_before_long"):
        if week.anchor - timedelta(days=r.days) <= day < week.anchor:
            return False
    for r in _rule(week, "light_after_long"):
        if week.previous and week.previous < day <= week.previous + timedelta(days=r.days) and \
                not any(_matches({"discipline": "run", "type": "easy"}, n) for n in r.allow):
            return False
    return True


def _spare(t: Template, weeks: list, max_days: int) -> list[dict]:
    """Weeks with fewer training days than they gave us: {"week", "free", "why"} (short: the week's distance holds
    fewer runs; growth: a run there broke a check)."""
    out = []
    for week in weeks:
        free = min(max_days, 7 - _rest_needed(t)) - week.training_days()
        if free > 0:
            out.append({"week": week.n, "free": free, "why": "growth" if getattr(week, "kept_off", False) else
                        "short", "optional": getattr(week, "spare_easy", 0)})
    return out


def built_plain(plan: dict, weeks: list) -> list:
    """The weeks of a plan's days (for `_spare` on a plan built again): day counts per plan week."""
    class _W:
        def __init__(self, n, days):
            self.n, self.days = n, days

        def training_days(self):
            return sum(1 for xs in self.days.values() if xs)
    by = {}
    for d in plan["days"]:
        by.setdefault(d["week"], {})[d["date"]] = d["sessions"]
    return [_W(n, by.get(n, {})) for n in sorted(by)]


MIN_SESSION_MIN = 30          # ours: a lift trimmed for growth stays at least 30 min; fewer, longer lifts first


def _smooth_minutes(t: Template, name: str, weeks: list, profile: Profile, growth: float, back: int) -> list[str]:
    """The same for a discipline measured in minutes (strength): its sessions that week are shortened evenly until
    the week fits, none under MIN_SESSION_MIN; when even that is too much, one goes (the last that week) and the rest
    are spread again (onboarding v3, 2026-12-05: one 60-min lift in the weeks before made 2 lifts of 40 min "33%
    over", while someone who had never lifted passed). Lower load only."""
    from programs.validate import one_session
    loads = list((profile.history.get(name) or {}).get("weekly", []))
    smallest = one_session(t, name)
    trimmed = []
    for week in weeks:
        def sessions():
            return [(d, x) for d in sorted(week.days) for x in week.days[d] if x["discipline"] == name
                    and x.get("amount") and not t.session_type(x["discipline"], x["type"]).recovery
                    and not t.session_type(x["discipline"], x["type"]).event]
        load = sum(x["amount"] for _, x in sessions())
        base = max(loads[-back:], default=0)
        limit = base * (1 + growth)
        if base > 0 and base >= smallest - 1e-6 and load > limit + 1e-6:
            while len(sessions()) > 1 and len(sessions()) * MIN_SESSION_MIN > limit + 1e-6:
                d, x = sessions()[-1]
                week.days[d].remove(x)
                trimmed.append(f"{d:%a %b %-d}: {name}.{x['type']} dropped (lifts grow at most "
                               f"{growth * 100:.0f}% a week)")
            total = sum(x.get("capped_from") or x["amount"] for _, x in sessions())
            for _, x in sessions():
                cut = max(MIN_SESSION_MIN, int((x.get("capped_from") or x["amount"]) * limit / total))
                if cut < x["amount"]:
                    x.setdefault("capped_from", x["amount"])
                    x["amount"] = float(cut)
            trimmed.append(f"week {week.n}: {name} sessions shortened to grow at most {growth * 100:.0f}%")
            load = sum(x["amount"] for _, x in sessions())
        loads.append(load)
    return trimmed


def _cap_to_time(t: Template, profile: Profile, week: _Week) -> list[str]:
    """A midweek session measured in distance that takes longer than their time is shortened to fit it (at their
    pace, to 0.1 km; marked `capped_from`): lower load only, so every safety check still holds. The long day is never
    capped (its own time, when they gave one, is checked as it is). Decided 2026-12-03."""
    capped = []
    for day, sessions in week.days.items():
        limit = profile.longest_session_min if day == week.anchor else profile.minutes_per_session
        if day == week.anchor or not limit:
            continue
        for x in sessions:
            st = t.session_type(x["discipline"], x["type"])
            minutes = minutes_of(x, t, profile)
            measure = t.disciplines[x["discipline"]].measure
            if st.event or not x.get("amount") or measure not in ("km", "min") or not minutes \
                    or minutes <= limit * (1 + TIME_SLACK):
                continue
            fits = int(limit / (minutes / x["amount"]) * 10) / 10 if measure == "km" else limit
            capped.append(f"{day:%a %b %-d}: {x['discipline']}.{x['type']} {x['amount']:.1f} -> {fits:.1f} "
                          f"{measure} (their {limit} min)")
            x["capped_from"], x["amount"] = x["amount"], fits
    return capped


def generate(t: Template, variant: str, profile: Profile, start: date, event: date | None = None,
             entry_week: int = 1, extra_weeks: int = 0, strength_per_week: dict[str, int] | None = None,
             skip_weeks: tuple[int, ...] = (), max_days: dict[str, int] | None = None,
             build_up: list[float] | tuple = (), recovery: list[float] | tuple = (), refill: bool = True) -> dict:
    """{"days": [{"date", "week" (the plan's week), "tweek" (the template's week), "phase", "anchor", "sessions"}],
    "changes": [what code changed and why], "strength_short": [{week, phase, wanted, placed, time}] for weeks
    with fewer strength sessions than asked (time = {needed_min, limit_min} when a lift didn't fit their time),
    "errors": validate_plan's (non-empty = don't write it)}."""
    require_approved(t)
    template_weeks = t.variants[variant].weeks
    tweeks = [entry_week] * extra_weeks + [n for n in range(entry_week, len(template_weeks) + 1) if n not in skip_weeks]
    weeks = [template_weeks[n - 1] for n in tweeks]
    if build_up:            # easy build-up weeks first: week 1 at a fraction of its size (feasibility.build_up)
        first = template_weeks[0]
        weeks = [_scaled(t, first, f) for f in build_up] + weeks
        tweeks = [0] * len(build_up) + tweeks
    if recovery:            # after a recent race: easy weeks first, the first program week at a fraction, all easy
        entry = template_weeks[tweeks[len(build_up)] - 1] if len(tweeks) > len(build_up) else template_weeks[0]
        weeks = [_easy(t, entry, f) for f in recovery] + weeks
        tweeks = [0] * len(recovery) + tweeks
    rules = t.rules(variant)
    days_of = anchors(start, event, profile.anchor_weekday, len(weeks))
    discipline_days = max_days
    max_days = min(profile.days_per_week, t.shared.max_sessions_per_week)
    per_phase = {**t.shared.strength_per_week, **(strength_per_week or {})}
    hybrid = bool(strength_per_week)              # lifts they asked for (direction rules), not just the template's
    built, changes, short = [], [], []
    # No date: the race is still the event session in the last week, and the rules that keep away from it (no
    # lower-body lift within 7 days) apply to that day, as the validator applies them (2026-12-03 fix).
    race_day = event or next((days_of[-1] + timedelta(days=s.at) for s in weeks[-1].sessions
                              if t.session_type(s.discipline, s.type).event), None) if weeks else event
    for i, (w, anchor) in enumerate(zip(weeks, days_of)):
        week = _Week(i + 1, tweeks[i], w.phase, anchor, days_of[i - 1] if i else None, rules, race_day)
        week.rest_days = list(profile.rest_days or [])
        optional = [s for s in w.sessions if s.optional]      # set aside: they're no training day and no load
        for s in w.sessions:
            if not s.optional:
                week.days.setdefault(anchor + timedelta(days=s.at), []).append(
                    _session(t, s.discipline, s.type, s.amount, s.minutes))
        week.optional = [(anchor + timedelta(days=s.at), _session(t, s.discipline, s.type, s.amount, s.minutes, True))
                         for s in optional]
        changes += _off_days(t, week)
        wanted = 0 if w.phase == RECOVERY else per_phase.get("base" if w.phase == BUILD_UP else w.phase, 0)
        # Hybrid (lifts asked for): days set aside for them, keeping at least MIN_RUN_DAYS for the template.
        reserve = min(wanted, max(0, max_days - MIN_RUN_DAYS)) if hybrid else 0
        week.set_aside = []
        changes += _drop_to_days(t, week, max_days - reserve, week.set_aside if reserve else None)
        changes += _cap_to_time(t, profile, week)
        for discipline, most in (discipline_days or {}).items():
            changes += _cap_days(t, week, discipline, most)
        changes += _place_strength(t, week, wanted, max_days, profile, standalone_first=hybrid)
        changes += apply_limits(t, profile, week)
        changes += _fit_time(t, profile, week)
        week.wanted = wanted
        built.append(week)
    for week in built:                     # never a week without the rest days the rules ask for
        rest_needed = max(t.shared.min_rest_days, 1)
        if week.training_days() > 7 - rest_needed:
            changes += _drop_to_days(t, week, 7 - rest_needed)
    changes += _smooth_growth(t, built, profile)
    for week in built:     # optional sessions back on their days: a second short one beside a session, or on a free
        for day, x in getattr(week, "optional", []):          # day as long as another day stays empty
            free = [d for d in week.window() if not week.days.get(d)]
            if week.days.get(day) or (day in free and len(free) > 1):
                week.days.setdefault(day, []).append(x)
    changes += _steady_lifts(t, built)
    changes += _taper_lifts(t, built, race_day)
    refilled = _refill(t, built, max_days, profile) if hybrid and refill else []
    if refilled:
        changes += refilled + _smooth_growth(t, built, profile)
    for week in built:
        placed = sum(1 for xs in week.days.values() for x in xs
                     if any(_matches(x, n) for n in t.shared.strength_types))
        if placed < week.wanted:
            short.append({"week": week.n, "phase": week.phase, "wanted": week.wanted, "placed": placed,
                          "time": week.time_short[0] if week.time_short else None})
    days = []
    first = min(start, built[0].anchor - timedelta(days=6))
    week_of = {}
    for week in built:
        for d in week.window():
            week_of[d] = week
    for k in range((built[-1].anchor - first).days + 1):
        day = first + timedelta(days=k)
        week = week_of.get(day) or next(w for w in built if w.anchor >= day)
        days.append({"date": day, "week": week.n, "tweek": week.tweek, "phase": week.phase,
                     "anchor": day == week.anchor, "sessions": list(week.days.get(day, [])) if day in week_of else []})
    errors = validate_plan(days, profile, t, variant)
    if errors and refilled:            # a spare day's run broke a check: those days stay off, said in one line
        plain = generate(t, variant, profile, start, event, entry_week, extra_weeks, strength_per_week, skip_weeks,
                         discipline_days, build_up, recovery, refill=False)
        plain["spare_off"] = [{**x, "why": "growth"} for x in _spare(t, built_plain(plain, built), max_days)]
        return plain
    return {"days": days, "changes": changes, "strength_short": short, "errors": errors,
            "spare_off": _spare(t, built, max_days) if hybrid else []}
