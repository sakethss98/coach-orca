"""Onboarding v3, part D (and v4's proof, T1-T4): a transcript per persona, from the heads-up to the plan, on realistic
data, for reading before onboarding again. v4 adds: T1 the Dec 5-6 chat rebuilt from the prompt's quoted lines
(data/onboarding_v4_t1.json, gitignored; a paraphrase when it's missing), T2 each persona from a sentence mid-chat
(through the real agent's create_goal), T3 a second goal for someone set up, T4 every answer typed loosely; and code
checks over each one (no setup message with two question marks, nothing sent twice, never "Want that date, or a
shorter goal?", every setup ends with a goal proposed or active), the questions asked before the plan, and the
model cost of each. Each runs on its own scratch database (never oura_coach.db), with made-up wearable data
(runs, or none), no calendar and no weather; the coach's review is worded by the real model (job review, about
$0.02 a call, about 12 calls). Nothing is sent anywhere else.

    python scripts/onboarding_transcripts.py                 # all, printed; also written to data/onboarding_transcripts.md
    python scripts/onboarding_transcripts.py --only hybrid_me
    python scripts/onboarding_transcripts.py --code-words    # the review in code's words (no model calls)
    python scripts/onboarding_transcripts.py --only t1,t2_race,t3_second,t4_loose   # v4's proof
"""
import argparse
import json
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402

from core import db, onboarding, users  # noqa: E402
from core.config import ROOT  # noqa: E402

MILE = 1.609344


def _runs(n: int, km: float, today, every: int = 2) -> list[dict]:
    return [{"minutes": round(km * 6.5), "distance_km": km, "day": today - timedelta(days=1 + every * i)}
            for i in range(n)]


# Their data, as a wearable gives it: (history the plan reads, runs the review counts, has a device).
NONE = ({}, [], True)
ZERO_RUNS_ME = ({"run": {"weekly": [0, 0, 0], "longest_30d": 1.67}, "cross": {"weekly": [76, 101, 64],
                 "longest_30d": 116}, "strength": {"weekly": [0, 60, 0], "longest_30d": 60}}, [], True)


def experienced(today):
    """About 24 mi a week lately: 12 runs of 5 mi and 4 long runs of 9 mi in 4 weeks."""
    runs = _runs(12, 5 * MILE, today, 2) + [{"minutes": 95, "distance_km": 9 * MILE, "day": today - timedelta(days=d)}
                                             for d in (2, 9, 16, 23)]
    return ({"run": {"weekly": [38, 40, 41], "longest_30d": 9 * MILE}}, runs, True)


def some_runs(today):
    return ({"run": {"weekly": [12, 14, 13], "longest_30d": 6.4}}, _runs(8, 3.0 * MILE, today, 3), True)


def scenarios(today) -> dict:
    race_soon = (today + timedelta(weeks=11)).strftime("%b %-d")
    race_far = (today + timedelta(weeks=18)).strftime("%b %-d")
    U = "<until_plan>"                        # each question answered from ANSWERS (and the scenario's own answers)
    return {
        "race_new_too_soon": ("Race on a date: no runs recorded, a date 11 weeks out, aiming for sub-3", NONE,
                              ["half marathon under 3:00", race_soon, U, "<pick>"]),
        "race_experienced": ("Race on a date: experienced (about 25 mi a week, 9 mi long run), 18 weeks out",
                             experienced, ["Race on a date", race_far, U],
                             {"answers": {"days_per_week": "4–5", "minutes_per_session": "60 min",
                                          "long_session_day": "Saturday"}}),
        "fit": ("Run to stay fit: some runs recorded", some_runs, ["Run to stay fit", U],
                {"answers": {"weekly_miles": "<keep>", "focus": "Get faster"}}),
        "hybrid_me": ("You as you really are: Hybrid, your exact answers, zero runs recorded, then you tell the coach "
                      "your running", ZERO_RUNS_ME,
                      ["Hybrid style: Run + Lift", "7", U, "I run 10 mi a week and my long run is 5 mi"],
                      {"answers": {"run_days": "5–6", "running_now": "Not yet", "limits": "No fire injuries"}}),
        "strength_lose_fat": ("Get stronger: Lose fat, no device profile, the calorie inputs typed in one line", NONE,
                              ["Get stronger", U]),
        "strength_lose_fat_skip": ("Get stronger: Lose fat, the calorie inputs skipped", NONE, ["Get stronger", U],
                                   {"answers": {"lift_days": "3–4", "body_inputs": "Skip",
                                                "easy_runs": "Yes, easy runs"}}),
        "new": ("New to exercise: no data", ({}, [], False), ["New to exercise", U],
                {"answers": {"days_per_week": "2–3", "minutes_per_session": "30 min"}}),
        "mix_surf": ("A goal in their own words: learn to surf (a curated mix), then steering it in chat", NONE,
                     ["learn to surf", U, "Looks right", "<tomorrow>", "more flexibility, less running",
                      "why so much mobility?"]),
        "mix_climbing": ("A goal in their own words: rock climbing (no curated mix: a drafted one), then steering it",
                         NONE, ["rock climbing", "climb harder routes without my forearms giving out", U,
                                "Looks right", "<tomorrow>", "more flexibility, less running"]),
        "mix_general": ("A goal in their own words: general fitness (a curated mix), then steering it", some_runs,
                        ["general fitness", U, "Looks right", "<tomorrow>", "more flexibility, less running"]),
        "pause": ("Chat context across a pause: a question, the same topic 2 hours later, then a reply to the first "
                  "answer 3 hours after that", some_runs,
                  ["Run to stay fit", U, "Looks right", "<tomorrow>",
                   "<+0>what should I eat before tomorrow's long run?", "<+120>and what about Saturday?",
                   "<+180><quote>is that still right if I run in the evening?"],
                  {"answers": {"weekly_miles": "<keep>"}}),
        "fit_not_new": ("Run to stay fit, no runs recorded, then \"I'm not new, I do 15 mi a week\"", NONE,
                        ["Run to stay fit", U, "I'm not new, I do 15 mi a week"],
                        {"answers": {"running_now": "10 mi"}}),
        "hybrid_first_day": ("A brand-new Hybrid person, no runs recorded: the plan, the three after it, [Start "
                             "today], and the first day plan with the bedtime question under it", NONE,
                             ["Hybrid style: Run + Lift", U, "Looks right", "<today>", "10:30"],
                             {"answers": {"running_now": "10–20 mi", "longest_recent": "10+ mi",
                                          "recent_race": "No"}}),
        # --- onboarding v4 -----------------------------------------------------------------------------------
        "t1": ("T1: the Dec 5-6 chat, rebuilt from the prompt's quoted lines; state None, no /onboard, zero runs "
               "recorded", ZERO_RUNS_ME, t1_lines(), {"mode": "chat"}),
        "t2_race": ("T2: an experienced racer, from a sentence mid-chat", experienced,
                    [f"I want to race a half marathon on {race_far} and finish under 1:50", "<until_plan>",
                     "Looks right"], {"mode": "onboarded"}),
        "t2_fit": ("T2: run to stay fit, from a sentence mid-chat", some_runs,
                   ["I just want to keep running to stay fit", "<until_plan>", "Looks right"], {"mode": "onboarded"}),
        "t2_hybrid": ("T2: Hybrid, from a sentence mid-chat", some_runs,
                      ["I'd like to run and lift, hybrid style", "<until_plan>", "Looks right"], {"mode": "onboarded"}),
        "t2_lose_fat": ("T2: get stronger and lose fat, from a sentence mid-chat", NONE,
                        ["help me get stronger and lose some fat", "<until_plan>", "Looks right"],
                        {"mode": "onboarded"}),
        "t2_new": ("T2: new to exercise, from a sentence mid-chat", ({}, [], False),
                   ["I'm a total beginner and want to start exercising", "<until_plan>", "Looks right"],
                   {"mode": "onboarded"}),
        "t2_own_words": ("T2: a goal in their own words, from a sentence mid-chat", NONE,
                         ["I want to get fit for a hiking trip in the Alps", "<until_plan>", "Looks right"],
                         {"mode": "onboarded"}),
        "t3_second": ("T3: a second goal for someone already set up (a plan running): only goal questions",
                      some_runs, [f"I want to run a half marathon on {race_far}", "Replace it", "<until_plan>",
                                  "Looks right"], {"mode": "onboarded", "plan": True}),
        "t4_loose": ("T4: every answer typed loosely (glued units, \"sub 3\", a day-first date)", NONE,
                     ["wanna do a half marathon 1st march, sub 3", "<until_plan>", "Looks right"],
                     {"mode": "chat", "answers": LOOSE}),
    }


# --- onboarding v4: answers by question, for <until_plan> --------------------------------------------------------

ANSWERS = {"persona": "Race on a date", "goal_more": "get fit for a hiking trip", "days_per_week": "3–4",
           "recent_race": "No", "recent_race_date": "Last weekend", "run_days": "3–4", "lift_days": "2–3",
           "minutes_per_session": "45 min", "long_session_day": "Sunday", "focus": "Stay consistent", "long_cap": "8 mi",
           "running_now": "5–10 mi", "longest_recent": "3–5 mi", "running_check": "Yes", "strength_goal": "Lose fat",
           "body_inputs": "150 lb, 5'6, 34, female", "easy_runs": "No runs", "places": ["Gym", "Outdoors"],
           "zip": "75035", "time_zone": "Central", "wake_time": "6–7am", "limits": "Nothing", "devices": ["Oura"],
           "told_race_when": "In the last 3 months"}
LOOSE = {"days_per_week": "4 days a wk", "run_days": "like 3 days", "lift_days": "2 days",
         "minutes_per_session": "an hour", "long_session_day": "sundays", "running_now": "13miles a week",
         "longest_recent": "5mi", "recent_race": "No", "zip": "my zip is 75035", "work": "9 to 5 weekdays",
         "wake_time": "up around 6", "limits": "no injuries", "places": ["gym and outside"],
         "devices": ["i wear an oura"]}
T1_FALLBACK = ["I'd like to do a half marathon on the 1st of March, under two and a half hours",
               "I've already done a half, it took 3:45", "a half, 13 miles", "around 5 weeks back", "make it under 3 hours",
               "<until_plan>", "why so many weeks?", "<pick>", "Looks right"]


def t1_lines() -> list[str]:
    """Her quoted lines (data/onboarding_v4_t1.json), else a paraphrase of them."""
    found = ROOT / "data" / "onboarding_v4_t1.json"
    return json.loads(found.read_text())["lines"] if found.exists() else list(T1_FALLBACK)


def _step_now(person):
    stage = {onboarding.ASKING: "plan", onboarding.AFTER: "after"}.get(onboarding.state(person))
    if stage is None:
        return None
    step = onboarding.next_step(db.profile_answers(person.id), stage)
    return step["key"] if step else None


def _buttons(reply) -> str:
    if not getattr(reply, "buttons", None):
        return ""
    if any((b.row or "").startswith("w") for b in reply.buttons):
        return "\n  [calendar] [‹ ›] (typed dates work too)"
    shown = [b.label for b in reply.buttons]
    return "\n  " + " ".join(f"[{x}]" for x in shown)


def run(key: str, title: str, data, presses: list, code_words: bool, opts: dict | None = None) -> str:
    from core.coach import Coach
    from modules.goals import signals
    from core import onboarding_review, places, sources, weather
    tmp = Path(tempfile.mkdtemp()) / "transcript.db"
    db.set_db_path(tmp)
    db.init_db()
    person = users.get(db.add_user(f"55{abs(hash(key)) % 10000}", "Tester"))
    now = datetime.now(person.tz).replace(hour=7, minute=30, second=0, microsecond=0)
    today = now.date()
    history, runs, device = data(today) if callable(data) else data
    signals.history = lambda *a, **k: {d: dict(v) for d, v in history.items()}
    signals.runs = lambda *a, **k: list(runs)
    signals.workouts = lambda *a, **k: list(runs)
    places.timezone_for = lambda z: "America/Chicago"
    sources.connected = (lambda user, use_fixtures=False: ["oura"]) if device else \
        (lambda user, use_fixtures=False: [])
    onboarding._device_body = lambda user: {}

    def down(url):
        raise ConnectionError("no weather in transcripts")
    weather._get = down
    if code_words:
        from core import onboarding_words
        onboarding_words.read = lambda user, text: None
        onboarding_review.worded = lambda user, f, code: code
        onboarding._draft_weights = lambda user, words: {"strength_full": 2, "strength_upper": 2, "core": 1,
                                                         "mobility": 2, "conditioning": 1}
    coach = Coach(InMemorySaver(), use_fixtures=False)
    opts = opts or {}
    lines = [f"### {title}", ""]
    if opts.get("mode") == "onboarded":       # set up before: every setup answer, a plan running (T3) or not
        from evals.setups import SETUP, onboarding_goal
        if opts.get("plan"):
            onboarding_goal(person, {"persona": "fit", "run_days": "3-4", "minutes_per_session": 45,
                                     "weekly_miles": 10, "focus": "consistent"}, now - timedelta(days=7), True, False)
        else:
            for k, v in SETUP.items():
                onboarding.save(person, k, v, now)
            db.set_profile(person.id, "zip", "75035", "user", now)
        db.set_onboarding(person.id, onboarding.DONE, now)
        reply = None
        lines += ["(set up before: every setup answer given" + (", a plan running)" if opts.get("plan") else ")"), ""]
    elif opts.get("mode") == "chat":          # never set up, no /start or /onboard: their first message starts it
        reply = None
        lines += ["(no onboarding row, no answers, no /onboard)", ""]
    else:
        reply = coach.handle_command(person, "start", now, args="INVITE")
        lines += [f"Coach: {reply.text}{_buttons(reply)}", ""]
    by_key = {**ANSWERS, **(opts.get("answers") or {})}
    shown, asked_before_plan, plan_seen, guard, last_buttons = [], [], [False], [0], [reply]
    numbered, asked_after = [], []

    def note_question():                      # the open question after a reply: before the plan, or after it
        if onboarding.state(person) == onboarding.REVIEW:
            plan_seen[0] = True
        k = _step_now(person)
        if not k:
            return
        if onboarding.state(person) == onboarding.AFTER:
            if k not in asked_after:
                asked_after.append(k)
            return
        if not plan_seen[0] and k not in asked_before_plan:
            asked_before_plan.append(k)
            if onboarding.counter(onboarding.step_of(k), db.profile_answers(person.id)):
                numbered.append(k)
    if reply is not None:
        note_question()
    minute = 0
    answers = []                              # the coach's replies after onboarding (a <quote> quotes the first)
    queue = list(presses)
    while queue:
        press = queue.pop(0)
        if press == "<until_plan>":           # answer each open question from the map, until the plan shows
            key = _step_now(person)
            guard[0] += 1
            if key is None or guard[0] > 60:
                continue
            value = by_key.get(key) or (reply.buttons[0].label if reply and reply.buttons else "ok")
            presses_now = (value + ["Done"] if key in ("places", "devices") and not
                           (len(value) == 1 and " " in value[0]) else value) if isinstance(value, list) else [value]
            queue = presses_now + ["<until_plan>"] + queue
            continue
        quoted, timed = None, press.startswith("<+")
        if press.startswith("<+"):            # "<+120>text": this many minutes after the message before
            gap, press = press[2:].split(">", 1)
            minute += int(gap) - 1
        if press.startswith("<quote>"):       # a reply (Telegram swipe) to the coach's first answer after onboarding
            from core.context import Quoted
            press = press[len("<quote>"):]
            quoted = Quoted(answers[0][0], answers[0][1]) if answers else None
        if press == "<keep>":                 # the miles question's own suggestion, from their runs
            press = reply.buttons[0].label if reply.buttons else "10 mi"
        if press in ("<tomorrow>", "<today>"):      # [Start tomorrow] or [Start today] when offered
            found = next((b for b in reply.buttons if press.strip("<>") in b.label.lower()), None)
            if found is None:
                continue
            press = found.label
        if press == "<pick>":                 # the coach's pick of the race options (the last message with them)
            options = last_buttons[0]
            pick = next((b for b in options.buttons if options.text.find(f"My pick: {b.label}") >= 0), None) \
                if options else None
            if pick is None:
                continue
            press = pick.label if not pick.label.startswith("Race on") else pick.data
        if press == "Looks right" and (onboarding.state(person) != onboarding.REVIEW or
                                       (db.current_goal(person.id) or {}).get("status") != "proposed"):
            continue                          # nothing to accept (the options are still open)
        if press == "Looks right":            # the button as shown ([Looks right, I agree]), then the after stage
            queue = ["<after>"] + queue
            if reply is not None:
                press = next((b.label for b in reply.buttons if b.label.startswith("Looks right")), press)
        if press == "<after>":                # answer the after-stage questions from the map
            key = _step_now(person)
            if key is None or onboarding.state(person) != onboarding.AFTER:
                continue
            value = by_key.get(key) or (reply.buttons[0].label if reply and reply.buttons else "ok")
            presses_now = (value + ["Done"] if key == "devices" and not (len(value) == 1 and " " in value[0])
                           else value) if isinstance(value, list) else [value]
            queue = presses_now + ["<after>"] + queue
            continue
        minute += 1
        when = now + timedelta(minutes=minute)
        reply = coach.handle_text(person, press, when, "text", quoted) if quoted else \
            coach.handle_text(person, press, when)
        if isinstance(reply, str):            # an agent reply after onboarding
            from core.replies import Reply
            reply = Reply(reply)
            answers.append((reply.text, when))
        if not reply.edit:
            shown.append(reply.text)
        if reply.buttons:
            last_buttons[0] = reply
        note_question()
        said = f"Them (replying to \"{quoted.text[:60]}…\"): {press}" if quoted else f"Them: {press}"
        lines += [f"[{when:%-I:%M%p}] {said}" if timed else said, f"Coach: {reply.text}{_buttons(reply)}", ""]
    lines += _checks(person, shown, asked_before_plan, numbered, asked_after)
    db.set_db_path(ROOT / "oura_coach.db")
    return "\n".join(lines)


def _checks(person, shown: list[str], asked: list[str], numbered: list[str] | None = None,
            after: list[str] | None = None) -> list[str]:
    """Code's checks over the transcript, and what it cost (the runs table of this scratch database)."""
    from core import models
    setup = shown
    goal = db.current_goal(person.id)
    problems = []
    for text in setup:
        body = text.split("```")[0]
        if body.count("?") > 1 and "My pick" not in body:
            problems.append(f"two question marks: {body[:80]!r}")
        if "Want that date, or a shorter goal?" in text:
            problems.append("sent \"Want that date, or a shorter goal?\"")
    repeated = {t for t in setup if setup.count(t) > 1}
    problems += [f"sent twice: {t[:80]!r}" for t in repeated]
    if not goal or goal["status"] not in ("proposed", "active", "not_feasible"):
        problems.append(f"no goal proposed or active (status {goal and goal['status']})")
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM runs WHERE model IS NOT NULL").fetchall()
    cost = sum(models.run_cost(r) or 0 for r in rows)
    by_job: dict = {}
    for r in rows:
        by_job[r["job"] or r["kind"]] = by_job.get(r["job"] or r["kind"], 0) + (models.run_cost(r) or 0)
    return ["**Checks:** " + ("all passed" if not problems else "; ".join(problems)),
            f"**Questions before the plan:** {len(numbered or [])} numbered, {len(asked)} raw "
            f"({', '.join(asked) or 'none by the map'}); after the plan: {len(after or [])} "
            f"({', '.join(after or []) or 'none'}); goal {goal['status'] if goal else 'none'}",
            f"**Model cost:** ${cost:.4f} in {len(rows)} calls (" + ", ".join(f"{k} ${v:.4f}" for k, v in
                                                                          sorted(by_job.items())) + ")", ""]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only")
    ap.add_argument("--code-words", action="store_true")
    args = ap.parse_args()
    today = datetime.now().date()
    out = []
    for key, (title, data, presses, *opts) in scenarios(today).items():
        if args.only and key not in args.only.split(","):
            continue
        out.append(run(key, title, data, presses, args.code_words, opts[0] if opts else None))
        print(out[-1] + "\n", flush=True)
    target = ROOT / "data" / "onboarding_transcripts.md"
    target.parent.mkdir(exist_ok=True)
    target.write_text("\n\n".join(out) + "\n")
    print(f"(written to {target.relative_to(ROOT)})")


if __name__ == "__main__":
    main()
