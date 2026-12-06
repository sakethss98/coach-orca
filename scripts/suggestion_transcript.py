"""The weekly suggestion as the person sees it (Commit C): a seeded person on a scratch database (never oura_coach.db),
3 weeks on a half-marathon plan with their Thursday easy run moved to Friday twice; Sunday evening the coach asks,
they tap Yes, then Undo (the undo goes through the real classifier and agent). Fixtures data, no calendar.

    python scripts/suggestion_transcript.py
"""
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402

from core import db, onboarding, suggestions, users  # noqa: E402
from core.config import ROOT  # noqa: E402
from core.replies import buttons_of, text_of  # noqa: E402


def main() -> None:
    from core.coach import Coach
    import copy
    from evals.setups import at, history, novice_runs, set_up
    from connectors import oura
    import today
    import icalendar
    tmp = Path(tempfile.mkdtemp()) / "suggestion.db"
    db.set_db_path(tmp)
    db.init_db()
    today.fixture_calendar = lambda: (icalendar.Calendar(), "empty (transcript)")
    person = users.default()
    now = at(9)
    start = now.date() - timedelta(days=22)
    raw = copy.deepcopy(oura.load_fixtures())
    history(raw, start, novice_runs())                      # a newer runner's few weeks before the plan
    oura.load_fixtures = lambda: raw
    goal = set_up(person, start)
    db.set_onboarding(person.id, onboarding.DONE, now)
    days = db.program_days(goal["id"])
    by = {d["date"]: d for d in days}
    for d in days:                                          # Thursday's easy run landed on Friday, twice
        if d["date"].weekday() == 3 and now.date() - timedelta(days=14) <= d["date"] < now.date():
            for x in d["sessions"]:
                if x["discipline"] == "run" and x["type"] == "easy":
                    x["status"] = "rescheduled"
                    by[d["date"] + timedelta(days=1)]["sessions"].append(
                        {**x, "status": "done", "moved_from": d["date"].isoformat()})
    db.save_program_days(goal["id"], days)
    s = suggestions.settings()
    s["send"]["weekday"], s["send"]["after"] = now.weekday(), "08:00"   # the fixtures' day plays Sunday evening
    coach = Coach(InMemorySaver(), use_fixtures=True)
    lines = ["### The weekly suggestion: the same run moved twice, Yes, then Undo", ""]

    def deliver(reply):
        lines.append(f"Coach (Sunday evening): {reply.text}\n  " + " ".join(f"[{b.label}]" for b in reply.buttons))
        coach.handle_event(person, reply.text, now)
    if not suggestions.send(person, now, deliver, use_fixtures=True):
        lines.append("(nothing fired)")
    for minute, text in ((5, "yes"), (7, "undo that plan change")):
        reply = coach.handle_text(person, text, now + timedelta(minutes=minute))
        shown = " ".join(f"[{b.label}]" for b in buttons_of(reply))
        lines += ["", f"Them: {'Yes' if text == 'yes' else 'Undo'}", f"Coach: {text_of(reply)}" +
                  (f"\n  {shown}" if shown else "")]
    lines.append(f"\n(stored change after undo: {db.get_goal(goal['id']) and __import__('modules.goals.service', fromlist=['answers']).answers(db.get_goal(goal['id'])).get('weekday_moves')})")
    db.set_db_path(ROOT / "oura_coach.db")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
