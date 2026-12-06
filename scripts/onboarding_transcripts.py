"""Onboarding v3, part D: a transcript per persona, from the heads-up to the plan, on realistic data, for reading
before onboarding again. Each runs on its own scratch database (never oura_coach.db), with made-up wearable data
(runs, or none), no calendar and no weather; the coach's review is worded by the real model (job review, about
$0.02 a call, about 12 calls). Nothing is sent anywhere else.

    python scripts/onboarding_transcripts.py                 # all, printed; also written to data/onboarding_transcripts.md
    python scripts/onboarding_transcripts.py --only hybrid_me
    python scripts/onboarding_transcripts.py --code-words    # the review in code's words (no model calls)
"""
import argparse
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


SHARED = ["Gym", "Outdoors", "Done", "75035", "Mon–Fri 9–5", "6–7am", "10:30pm", "Morning", "Nothing", "Oura", "Done",
          "I agree"]


def scenarios(today) -> dict:
    race_soon = (today + timedelta(weeks=11)).strftime("%b %-d")
    race_far = (today + timedelta(weeks=18)).strftime("%b %-d")
    return {
        "race_new_too_soon": ("Race on a date: no runs recorded, a date 11 weeks out, aiming for sub-3", NONE,
                              ["half marathon under 3:00", race_soon, "3–4", "45 min", "Sunday", *SHARED,
                               "<pick>"]),
        "race_experienced": ("Race on a date: experienced (about 25 mi a week, 9 mi long run), 18 weeks out",
                             experienced, ["Race on a date", race_far, "4–5", "No", "60 min", "Saturday", *SHARED]),
        "fit": ("Run to stay fit: some runs recorded", some_runs,
                ["Run to stay fit", "3–4", "45 min", "<keep>", "Get faster", *SHARED]),
        "hybrid_me": ("You as you really are: Hybrid, your exact answers, zero runs recorded, then you tell the coach "
                      "your running", ZERO_RUNS_ME,
                      ["Hybrid style: Run + Lift", "7", "5–6", "2–3", "45 min", "Not running yet", "Stay consistent",
                       "Gym", "Outdoors", "Done", "75035", "Mon–Fri 9–5", "7:00am", "10:30pm", "Morning",
                       "No fire injuries", "Oura", "Apple Watch", "Done", "I agree",
                       "I run 10 mi a week and my long run is 5 mi"]),
        "strength_lose_fat": ("Get stronger: Lose fat, no device profile, the calorie inputs typed in one line", NONE,
                              ["Get stronger", "2–3", "Lose fat", "150 lb, 5'6, 34, female", "No runs", *SHARED]),
        "strength_lose_fat_skip": ("Get stronger: Lose fat, the calorie inputs skipped", NONE,
                                   ["Get stronger", "3–4", "Lose fat", "Skip", "Yes, easy runs", *SHARED]),
        "new": ("New to exercise: no data", ({}, [], False),
                ["New to exercise", "2–3", "30 min", *SHARED]),
        "mix_surf": ("A goal in their own words: learn to surf (a curated mix), then steering it in chat", NONE,
                     ["learn to surf", "3–4", "45 min", *SHARED, "Looks right", "<tomorrow>",
                      "more flexibility, less running", "why so much mobility?"]),
        "mix_climbing": ("A goal in their own words: rock climbing (no curated mix: a drafted one), then steering it",
                         NONE, ["rock climbing", "climb harder routes without my forearms giving out", "3–4",
                                "45 min", *SHARED, "Looks right", "<tomorrow>", "more flexibility, less running"]),
        "mix_general": ("A goal in their own words: general fitness (a curated mix), then steering it", some_runs,
                        ["general fitness", "3–4", "45 min", *SHARED, "Looks right", "<tomorrow>",
                         "more flexibility, less running"]),
        "pause": ("Chat context across a pause: a question, the same topic 2 hours later, then a reply to the first "
                  "answer 3 hours after that", some_runs,
                  ["Run to stay fit", "3–4", "45 min", "<keep>", "Stay consistent", *SHARED, "Looks right", "<tomorrow>",
                   "<+0>what should I eat before tomorrow's long run?", "<+120>and what about Saturday?",
                   "<+180><quote>is that still right if I run in the evening?"]),
        "fit_not_new": ("Run to stay fit, no runs recorded, then \"I'm not new, I do 15 mi a week\"", NONE,
                        ["Run to stay fit", "3–4", "45 min", "10 mi", "Stay consistent", *SHARED,
                         "I'm not new, I do 15 mi a week"]),
    }


def _buttons(reply) -> str:
    if not getattr(reply, "buttons", None):
        return ""
    if any((b.row or "").startswith("w") for b in reply.buttons):
        return "\n  [calendar] [‹ ›] (typed dates work too)"
    shown = [b.label for b in reply.buttons]
    return "\n  " + " ".join(f"[{x}]" for x in shown)


def run(key: str, title: str, data, presses: list, code_words: bool) -> str:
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
        onboarding_review.worded = lambda user, f, code: code
        onboarding._draft_weights = lambda user, words: {"strength_full": 2, "strength_upper": 2, "core": 1,
                                                         "mobility": 2, "conditioning": 1}
    coach = Coach(InMemorySaver(), use_fixtures=False)
    lines = [f"### {title}", ""]
    reply = coach.handle_command(person, "start", now, args="INVITE")
    lines += [f"Coach: {reply.text}{_buttons(reply)}", ""]
    minute = 0
    answers = []                              # the coach's replies after onboarding (a <quote> quotes the first)
    for press in presses:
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
        if press == "<tomorrow>":             # [Start tomorrow] when offered
            found = next((b for b in reply.buttons if "tomorrow" in b.label.lower()), None)
            if found is None:
                continue
            press = found.label
        if press == "<pick>":                 # the coach's pick of the race options
            pick = next((b for b in reply.buttons if reply.text.find(f"My pick: {b.label}") >= 0), None)
            if pick is None:
                continue
            press = pick.label if not pick.label.startswith("Race on") else pick.data
        minute += 1
        when = now + timedelta(minutes=minute)
        reply = coach.handle_text(person, press, when, "text", quoted) if quoted else \
            coach.handle_text(person, press, when)
        if isinstance(reply, str):            # an agent reply after onboarding
            from core.replies import Reply
            reply = Reply(reply)
            answers.append((reply.text, when))
        shown = f"Them (replying to \"{quoted.text[:60]}…\"): {press}" if quoted else f"Them: {press}"
        lines += [f"[{when:%-I:%M%p}] {shown}" if timed else shown, f"Coach: {reply.text}{_buttons(reply)}", ""]
    db.set_db_path(ROOT / "oura_coach.db")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only")
    ap.add_argument("--code-words", action="store_true")
    args = ap.parse_args()
    today = datetime.now().date()
    out = []
    for key, (title, data, presses) in scenarios(today).items():
        if args.only and key not in args.only.split(","):
            continue
        out.append(run(key, title, data, presses, args.code_words))
        print(out[-1] + "\n", flush=True)
    target = ROOT / "data" / "onboarding_transcripts.md"
    target.parent.mkdir(exist_ok=True)
    target.write_text("\n\n".join(out) + "\n")
    print(f"(written to {target.relative_to(ROOT)})")


if __name__ == "__main__":
    main()
