"""The menu commands (Fix pass 1, Part 2.1): each one answers from code, empty states included, with no model call.

/today  their day so far: food, workout, readiness
/plan   today's workout: a planned one, or the goal program's session
/goals  their goal plan or direction, or how to start one
/memory what the coach knows about them
/settings their settings, with a button to change asking first
/delete everything about them, after a yes (the admin can't delete from chat)

A command the menu doesn't have (and /status or /crash for anyone but the admin) gets the menu: never silence.
"""
from datetime import date, datetime, timedelta

import today
from core import db, memory
from core.labels import clock, workout_phrase
from core.replies import Button, Reply

MENU = [("today", "your day so far"), ("plan", "today's workout"), ("goals", "your goal and plan"),
        ("memory", "what I know about you"), ("settings", "your settings"), ("help", "what I can do"),
        ("delete", "delete everything I have about you")]
COMMANDS = {name for name, _ in MENU} | {"start", "connect", "token"}
TOKEN_TEXT = ("Your shortcut token (keep it private: it lets your shortcut send your health data):\n{token}\n"
              "Paste it into the shortcut's Authorization field as: Bearer {token}")
SEND_TO = "Shortcut address: {url}"
NO_ADDRESS = "The shortcut address isn't ready yet. I'll send it soon."


def token_text(token: str) -> str:
    """The token, how to paste it, and the address the shortcuts send to (config/public.yaml)."""
    from core import public
    url = public.ingest_url()
    return TOKEN_TEXT.format(token=token) + "\n" + (SEND_TO.format(url=url) if url else NO_ADDRESS)
NEW_TOKEN = Button("New token", "/token new")
UNKNOWN = "I don't have /{command}. Here's what I do have:"
NON_TEXT = "I can read text and voice notes. Can you type it or send a voice note?"
DELETE_ASK = ("This deletes everything I have about you: your food log, workouts, plans, goals, saved facts, our "
              "chats and your wearable connection. It can't be undone. Delete everything?")
DELETE_DONE = ("Done: everything I had about you is deleted. Copies in the nightly backups are gone within 7 days "
               "on the server and 30 days off it. To use the coach again you'd need a new invite.")
DELETE_KEPT = "OK, nothing was deleted."
DELETE_EXPIRED = "That was a while ago, so nothing was deleted. Send /delete again if you still want to."
DELETE_ADMIN = "The admin account can't be deleted from chat."
DELETE_WINDOW = timedelta(minutes=10)
PLAN_BUTTON = Button("Plan a workout", "want to work out now")
GOAL_BUTTON = Button("Set a goal", "I want to set a goal")


def menu_lines() -> str:
    return "\n".join(f"/{name}: {what}" for name, what in MENU)


def unknown(command: str) -> Reply:
    return Reply(UNKNOWN.format(command=command) + "\n" + menu_lines())


# --- /today ------------------------------------------------------------------------------------------------------

def _plan_line(plan: dict) -> str:
    p = plan["plan_json"] or {}
    if p.get("workout_type") in (None, "rest"):
        return "Rest day."
    what = workout_phrase(p["workout_type"], p.get("duration_min"))
    slot = p.get("time_slot") or ""
    when = f" at {clock(slot.split('-')[0])}" if "-" in slot else ""
    return f"{what[0].upper()}{what[1:]}{when}, " + ("done." if plan["completed"] == 1 else "not done yet.")


def _activity_line(item: dict) -> str:
    when = f" {clock(item['start'])}" if item.get("start") else ""
    minutes = f", {item['minutes']} min" if item.get("minutes") else ""
    return f"{item['label']}{when}{minutes}"


def today_text(user, now: datetime, use_fixtures: bool) -> str:
    snap = today.snapshot(user, now, use_fixtures)
    lines = [f"Today so far ({now:%a %b} {now.day}, {clock(now)}):"]
    food, totals, left = snap["food_today"], snap["food_totals"]["today"], snap["remaining"]
    if food:
        line = (f"Food: {len(food)} {'entry' if len(food) == 1 else 'entries'}, about "
                f"{round(totals['calories']):,} kcal and {round(totals['protein_g'])} g protein")
        if left is not None:
            line += f" ({left['protein_g']} g protein and {left['calories']:,} kcal left)"
        lines.append(line + ".")
    else:
        lines.append("Food: nothing logged yet.")
    plans = [_plan_line(p) for p in snap["plans_today"]]
    lines += [f"Workout: {p}" for p in plans] or ["Workout: nothing planned yet."]
    done = [_activity_line(a) for a in snap["activity_today"]]
    if done:
        lines.append("Done today: " + "; ".join(done) + ".")
    readiness = snap["oura"]["today"].get("readiness_score")
    if readiness is not None:
        sleep = snap["oura"]["today"].get("sleep_hours")
        lines.append(f"Readiness {readiness}" + (f", slept {sleep:.1f} h." if sleep else "."))
    return "\n".join(lines)


# --- /plan, /goals -----------------------------------------------------------------------------------------------

def _program(user, now: datetime, use_fixtures: bool) -> tuple | None:
    """(goal, template, days) when the goals module is on and a plan is active."""
    if "goals" not in user.enabled_modules:
        return None
    from modules.goals import service
    return service.active(user)


def plan_reply(user, now: datetime, use_fixtures: bool) -> Reply:
    from core.day import day_of
    day = day_of(user, now)
    lines = [_plan_line(p) for p in db.plans_between(user.id, day, day)]
    found = _program(user, now, use_fixtures)
    if found:
        from modules.goals import messages, service
        goal, template, days = found
        profile, _ = service.profile_for(user, goal, template, days[0]["date"], now, use_fixtures)
        lines.append(messages.today_text(template, service.today_of(days, day), days[-1]["week"], profile))
    if not lines:
        return Reply("No plan for today yet.", (PLAN_BUTTON,))
    return Reply("\n".join(lines))


def goals_reply(user, now: datetime, use_fixtures: bool) -> Reply:
    lines = []
    found = _program(user, now, use_fixtures)
    if found:
        from modules.goals import messages
        goal, template, days = found
        from core.day import day_of
        event = date.fromisoformat(goal["event_date"]) if goal["event_date"] else None
        lines.append(messages.status_text(template, days, day_of(user, now), event, db.program_adjustments(goal["id"])))
    elif "goals" in user.enabled_modules:
        goal = db.current_goal(user.id)
        if goal and goal["status"] in ("setting_up", "proposed"):
            lines.append(f"You're setting up a goal: {goal['text']}. Answer my last question, or tell me to start "
                         "over.")
    direction = db.current_direction(user.id) if "goals" in user.enabled_modules else None
    if direction:
        lines.append(f"Long-term direction: {direction['text']}"
                     + ("" if direction["confirmed"] else " (its rules are waiting for your yes)") + ".")
    if not lines:
        return Reply("No goal yet. Want to set one?", (GOAL_BUTTON,))
    return Reply("\n".join(lines))


# --- /memory, /settings ------------------------------------------------------------------------------------------

def memory_text(user, now: datetime) -> str:
    """Saved facts, then their onboarding answers (each one changeable by telling the coach)."""
    from core import onboarding
    facts = [memory.describe(f) for f in memory.current(user, now.date())]
    answers = db.profile_answers(user.id)
    said = [onboarding.SAID[k](answers.get(k + onboarding.RANGE_SUFFIX) or v) for k, v in answers.items()
            if k in onboarding.SAID and v is not None and k not in ("consent", "goal_more")]
    parts = []
    if facts:
        parts.append("What I know about you:\n" + "\n".join(f"- {f}" for f in facts))
    if said:
        parts.append("Your answers:\n" + "\n".join(f"- {x[:1].upper() + x[1:]}" for x in said) +
                     '\nChange any of them by telling me, like "I work 8-4 now" or "only 4 days a week now".')
    if not parts:
        return ('Nothing saved yet. Tell me things like "I\'m vegetarian" or "remember I\'m traveling Thu to Sat" '
                "and I'll keep them in mind.")
    return "\n\n".join(parts)


def settings_reply(user, use_fixtures: bool) -> Reply:
    from core import sources
    lines = ["Your settings:",
             f"- Time zone: {user.tz.key}",
             "- Your data: " + (sources.summary(user, use_fixtures) if sources.connected(user, use_fixtures)
                                else "nothing connected (/connect), so you tell me how you slept and what you did"),
             f"- Calendar: {'linked' if db.calendar_url_enc(user.id) else 'not linked (your whole day counts as free)'}"]
    return Reply("\n".join(lines))


# --- /delete ------------------------------------------------------------------------------------------------------

def delete_reply(user, args: str, now: datetime, is_admin: bool, checkpointer=None) -> tuple[Reply, bool]:
    """(the reply, whether everything was deleted). "/delete" asks; "/delete yes" within 10 minutes of the
    question deletes; "/delete no" keeps everything."""
    if is_admin:
        return Reply(DELETE_ADMIN), False
    answer = args.strip().lower()
    if answer in ("", "ask"):
        return Reply(DELETE_ASK, (Button("Delete everything", "/delete yes"), Button("Cancel", "/delete no"))), False
    if answer != "yes":
        return Reply(DELETE_KEPT), False
    asked = db.last_message(user.id, "assistant")
    if not asked or asked["text"] != DELETE_ASK or now - datetime.fromisoformat(asked["ts"]) > DELETE_WINDOW:
        return Reply(DELETE_EXPIRED), False
    threads = db.delete_user_data(user.id)
    if checkpointer is not None:
        for thread in threads:
            checkpointer.delete_thread(thread)
    return Reply(DELETE_DONE), True


def token_reply(user, args: str, now: datetime) -> Reply:
    """/token: their Apple Watch shortcut token; "/token new" (the button) replaces it, and the old one stops working."""
    from core import apple
    token = apple.new_token(user, now) if args.strip().lower() == "new" else apple.token_for(user, now)
    return Reply(token_text(token), (NEW_TOKEN,))
