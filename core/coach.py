"""Message in, reply out, for any channel. No Telegram code here, so it is all testable offline.

Every message is logged to the user's chat session (core/chat_sessions.py); text goes to the agent
(core/agent.py) on that session's thread, and so does a voice note's transcript (marked source=voice). Messages the coach sends first (scheduled jobs: `handle_event`) go
into the same session and thread, so their answer is read with the coach's message in view.
Commands: core/commands.py (the menu), /connect, and /status and /crash (the admin only).
"""
from datetime import datetime

from langchain_core.messages import AIMessage, HumanMessage

from connectors.oura import latest_day, load_fixtures
from core import alerts, chat_sessions, commands, daily, db, models, onboarding, tone, users, voice
from core.agent import build_agent
from core.replies import Button, Reply
from core.tools import CORE_HELP
from modules.registry import enabled_modules

START = ("I'm your coach: I plan workouts from your sleep, recovery and calendar, log what you eat, "
         "and remember what you tell me to.\n"
         'Try: "want to work out now", "had poha and chai at 8", "remember I\'m traveling Thu-Sat". '
         "Voice notes work too.")
# Voice notes (core/voice.py): fixed lines when there is nothing to act on; nothing is saved for any of them.
NOT_HEARD = "I couldn't make that out. Can you send it again or type it?"
VOICE_DOWN = "I couldn't turn that voice note into text just now, so nothing was saved. Can you type it, or try again?"
TOO_LONG = "That voice note is over {limit}. Can you send a shorter one, or type it?"
CONNECT = ("Connecting a wearable here is coming soon. Until then, tell me how you slept and how you feel, and "
           "log your workouts in chat.")
# The model provider failing (no credit, quota, outage: models.unavailable): a fixed line, never the error, and
# an alert to the admin (at most one an hour). When something was already saved from the message, it says so,
# so they don't send it again and log it twice.
MODEL_DOWN = "I'm having trouble right now. Try again in a few minutes."
MODEL_DOWN_SAVED = "I'm having trouble right now, but what you sent was saved. Ask me anything else in a few minutes."
RECURSION_LIMIT = 25
ADMIN_ONLY = {"status", "crash", "onboard"}   # /crash: a forced error, to test the admin alert end to end; /onboard:
                                               # onboarding again for one person ("/onboard" = the admin, "/onboard 7")


class Coach:
    def __init__(self, checkpointer=None, use_fixtures: bool = False):
        self.agent = build_agent(checkpointer)
        self.use_fixtures = use_fixtures
        self.last_state = None      # the agent's state after the latest message (evals read its tool results)
        self._fixture_day = latest_day(load_fixtures()) if use_fixtures else None

    def clock(self, user, msg_time: datetime) -> datetime:
        """Local message time. Fixtures mode keeps the clock time but moves it to the fixtures' today."""
        local = msg_time.astimezone(user.tz).replace(second=0, microsecond=0)
        if self._fixture_day:
            return datetime.combine(self._fixture_day, local.time(), user.tz)
        return local

    def _exchange(self, user, msg_time: datetime, logged_text: str, reply_for, source: str | None = None) -> str:
        """Log their message, work out the reply, log the reply."""
        now = self.clock(user, msg_time)
        session, _ = chat_sessions.touch(user, now)
        chat_sessions.log(user, session, now, "user", logged_text, source)
        reply = reply_for(session, now)
        chat_sessions.log(user, session, now, "assistant", reply)
        return reply

    def handle_text(self, user, text: str, msg_time: datetime, source: str = "text", quoted=None) -> str | Reply:
        """Their message (typed, or a voice note's transcript with source "voice") through the agent. While
        onboarding is open, code reads it as the answer first (a Reply with buttons); a message that isn't an
        answer goes to the agent, and the open question follows its reply."""
        def ask_agent(session, now):
            config = {"configurable": {"thread_id": session["thread_id"], "user_id": user.id,
                                       "now": now.isoformat(), "session_id": session["id"],
                                       "use_fixtures": self.use_fixtures, "source": source,
                                       "quoted": {"text": quoted.text, "platform_id": quoted.platform_id,
                                                  "sent_at": quoted.sent_at.isoformat() if quoted.sent_at else None}
                                       if quoted is not None else None},
                      "recursion_limit": RECURSION_LIMIT}
            try:
                result = self.agent.invoke({"messages": [HumanMessage(text)]}, config)
            except Exception as error:
                reason = models.unavailable(error)
                if reason is None:
                    raise
                alerts.alert("model_down", f"{reason} (user {user.id})")
                message = db.latest_user_message(user.id)
                return MODEL_DOWN_SAVED if message and db.saved_from(user.id, message["id"]) else MODEL_DOWN
            self.last_state = result
            if result.get("buttons"):
                agent_buttons["buttons"] = tuple(Button(b["label"], b["data"], b.get("row")) for b in result["buttons"])
            content = result["messages"][-1].content
            if _logged_food(result["messages"]):          # their first food log: the diet question, once (code)
                from core import later
                from core.day import day_of
                asked = later.food_moment(user, day_of(user, now), now)
                if asked:
                    content = f"{content}\n\n{asked.text}"
                    agent_buttons["buttons"] = tuple(agent_buttons.get("buttons") or ()) + asked.buttons
            return content
        code_reply = {}
        agent_buttons = {}

        def by_code(session, now):          # the daily question's answer, an activity-check button: code only
            code_reply["reply"] = daily.activity_answer(user, text, now, self.use_fixtures) or \
                daily.answer(user, text, now, self.use_fixtures)
            return code_reply["reply"].text if code_reply["reply"] else None
        voice_src = "voice" if source == "voice" else None
        if text.strip() == commands.GOAL_BUTTON.data and "goals" in user.enabled_modules and \
                not onboarding.active(user):
            door = {}

            def front_door(session, now):            # [Set a goal]: onboarding's goal questions, in code
                from core.day import day_of
                from core.tools import Turn
                door["reply"] = onboarding.goal_front_door(
                    Turn(user, now, day_of(user, now), session["id"], self.use_fixtures), "")
                return door["reply"].text
            self._exchange(user, msg_time, text, front_door, voice_src)
            return door["reply"]
        if onboarding.needs_start(user):
            first = {}

            def opening(session, now):
                """Never set up, or restarted: a goal in their words starts onboarding from it; anything else (a
                log, a question, hello) is answered first, then the heads-up and the first question. Never dropped."""
                if onboarding.reads_as_goal(text):
                    first["reply"] = onboarding.start_goal(user, text, now, self.use_fixtures)
                    return first["reply"].text
                db.set_onboarding(user.id, onboarding.ASKING, now)    # open: no goal is set up beside onboarding
                agent_reply = ask_agent(session, now)
                opened = onboarding.start(user, now, use_fixtures=self.use_fixtures)
                first["reply"] = Reply(f"{agent_reply}\n\n{opened.text}", opened.buttons)
                return first["reply"].text
            self._exchange(user, msg_time, text, opening, voice_src)
            return first["reply"]
        if not onboarding.active(user):
            now_ = self.clock(user, msg_time)
            if tone.stop_asked(text) or tone.RESUME.match(text):     # "stop" / "pause": honored at once, in code
                from core.day import day_of

                def pause_or_go(session, now):
                    if tone.stop_asked(text):
                        paused = tone.pause(user, day_of(user, now))
                        rude = tone.is_rude(text)
                        tone.note(user, day_of(user, now), rude, now)
                        code_reply["reply"] = Reply(f"{tone.BOUNDARY} {paused.text}" if rude else paused.text)
                    else:
                        code_reply["reply"] = tone.keep_going(user)
                    return code_reply["reply"].text
                self._exchange(user, msg_time, text, pause_or_go)
                return code_reply["reply"]
            if daily.is_code_answer(user, text, now_, self.use_fixtures):
                self._exchange(user, msg_time, text, by_code, "voice" if source == "voice" else None)
                return code_reply["reply"]
            from core import later                 # a setup answer asked later (bedtime, work hours, diet): code
            if later.is_answer(user, text, now_):
                def later_answer(session, now):
                    code_reply["reply"] = later.answer(user, text, now, self.use_fixtures)
                    return code_reply["reply"].text
                self._exchange(user, msg_time, text, later_answer, "voice" if source == "voice" else None)
                return code_reply["reply"]
            from core import reminders             # [Ready] [Move it] [Skip today], "move my run to 6pm" (code)
            if reminders.is_answer(user, text, now_):
                def remind(session, now):
                    code_reply["reply"] = reminders.answer(user, text, now, self.use_fixtures)
                    return code_reply["reply"].text
                self._exchange(user, msg_time, text, remind, "voice" if source == "voice" else None)
                return code_reply["reply"]
            from core import body_signals          # what their body says: one question, then the 3 days (code)

            def body(session, now):
                code_reply["reply"] = body_signals.answer(user, text, now, self.use_fixtures) or \
                    body_signals.handle(user, text, now, self.use_fixtures)
                config = {"configurable": {"thread_id": session["thread_id"], "user_id": user.id,
                                           "now": now.isoformat(), "session_id": session["id"],
                                           "use_fixtures": self.use_fixtures}}
                self.agent.update_state(config, {"messages": [HumanMessage(text),        # in the thread, so a later
                                                              AIMessage(code_reply["reply"].text)]},  # "yes" is read
                                        as_node="respond")                                         # with it in view
                return code_reply["reply"].text
            if (body_signals.pending(user, now_) and body_signals.answer(user, text, now_, self.use_fixtures,
                                                                         dry_run=True)) or \
                    (body_signals.detect(text) and not body_signals.busy(user, text, now_)):
                self._exchange(user, msg_time, text, body, "voice" if source == "voice" else None)
                return code_reply["reply"]
        if onboarding.active(user):
            built = {}

            def answer(session, now):
                built["reply"] = onboarding.handle(user, text, now, self.use_fixtures)
                if built["reply"] is not None:
                    return built["reply"].text
                agent_reply = ask_agent(session, now)
                question = onboarding.question_now(user, after_reply=True)
                built["reply"] = Reply(f"{agent_reply}\n\n{question.text}" if question else agent_reply,
                                       question.buttons if question else ())
                return built["reply"].text
            self._exchange(user, msg_time, text, answer, "voice" if source == "voice" else None)
            return built["reply"]

        text_reply = self._exchange(user, msg_time, text, ask_agent, "voice" if source == "voice" else None)
        return Reply(text_reply, agent_buttons["buttons"]) if agent_buttons.get("buttons") else text_reply

    def handle_voice(self, user, audio: bytes | None, filename: str, seconds: float | None,
                     msg_time: datetime) -> str:
        """A voice note: transcribed (core/voice.py), then handled like their typed words, marked as voice.
        Too long, not transcribed, or nothing heard: a fixed line, nothing saved, no agent call."""
        def fixed(note: str, text: str) -> str:
            return self._exchange(user, msg_time, f"[voice note: {note}]", lambda session, now: text, "voice")
        if voice.too_long(seconds) or audio is None:
            limit = voice.settings()["max_seconds"]
            return fixed("too long", TOO_LONG.format(limit=f"{limit // 60} minutes" if limit % 60 == 0
                                                     else f"{limit} seconds"))
        try:
            text = voice.transcribe(user, audio, filename, seconds)
        except voice.Unavailable as error:
            reason = models.unavailable(error)
            if reason:
                alerts.alert("model_down", f"{reason} in transcription (user {user.id})")
            return fixed("not transcribed", VOICE_DOWN)
        if not voice.heard(text):
            return fixed("nothing heard", NOT_HEARD)
        return self.handle_text(user, text, msg_time, source="voice")

    def handle_command(self, user, command: str, msg_time: datetime, status=None, args: str = "") -> Reply:
        """The reply to a command (core/commands.py), answered by code. A command the menu doesn't have, and
        /status or /crash from anyone but the admin, gets the menu."""
        if command not in commands.COMMANDS and not (command in ADMIN_ONLY and is_admin(user)):
            reply = commands.unknown(command)
            return self._command_exchange(user, msg_time, command, args, lambda now: reply)
        if command == "crash":
            raise RuntimeError("forced by /crash (the alert test)")
        if command == "delete":
            now = self.clock(user, msg_time)
            reply, deleted = commands.delete_reply(user, args, now, is_admin(user),
                                                   getattr(self.agent, "checkpointer", None))
            if deleted:
                return reply                      # nothing is logged: there is no one to log it for any more
            return self._command_exchange(user, msg_time, command, args, lambda now: reply)
        builders = {
            "status": lambda now: Reply(status() if status else "Status is only available in the running server."),
            "connect": lambda now: Reply(CONNECT),
            "start": lambda now: self._start(user, now, args),
            "onboard": lambda now: self._onboard_again(user, now, args),
            "token": lambda now: commands.token_reply(user, args, now),
            "help": lambda now: Reply(help_text(user)),
            "today": lambda now: Reply(commands.today_text(user, now, self.use_fixtures)),
            "plan": lambda now: commands.plan_reply(user, now, self.use_fixtures),
            "goals": lambda now: commands.goals_reply(user, now, self.use_fixtures),
            "memory": lambda now: Reply(commands.memory_text(user, now)),
            "settings": lambda now: commands.settings_reply(user, self.use_fixtures),
        }
        return self._command_exchange(user, msg_time, command, args, builders[command])

    def _start(self, user, now: datetime, args: str) -> Reply:
        """/start: a person who just joined with an invite code starts onboarding (one question at a time); everyone
        else gets the welcome. Existing people aren't asked again (not yet)."""
        if args.strip() and onboarding.state(user) is None and not db.profile_answers(user.id):
            return onboarding.start(user, now, START)
        if onboarding.active(user):
            return onboarding.question_now(user) or Reply(START)
        return Reply(START)

    def _onboard_again(self, admin, now: datetime, args: str) -> Reply:
        """Admin only: clear one person's onboarding answers and ask again. Themselves: the first question now.
        Someone else: onboarding starts at their next message (a goal in it is read; anything else is answered
        first, then the first question)."""
        target = admin if args.strip() in ("", "me") else None
        if target is None:
            try:
                target = users.get(int(args.strip()))
            except (ValueError, LookupError):
                return Reply(f"No user {args.strip()!r}.")
        onboarding.reset(target, now)
        if target.id == admin.id:
            return onboarding.start(target, now)
        return Reply(f"Onboarding restarts for user {target.id} at their next message.")

    def _command_exchange(self, user, msg_time: datetime, command: str, args: str, build) -> Reply:
        """Log the command and its reply in their chat session, like any message (buttons aren't logged)."""
        built = {}

        def reply_for(session, now):
            built["reply"] = build(now)
            return built["reply"].text
        self._exchange(user, msg_time, f"/{command}" + (f" {args}" if args else ""), reply_for)
        return built["reply"]

    def handle_event(self, user, text: str, at: datetime) -> None:
        """A message the coach sends first (built by code): logged in their chat session and added to that
        session's thread as the coach's message, so their reply is read with it in view. Sending it is the
        channel's job (the caller)."""
        now = self.clock(user, at)
        session = chat_sessions.current(user, now) or chat_sessions.start_by_coach(user, now)
        chat_sessions.log(user, session, now, "assistant", text)
        config = {"configurable": {"thread_id": session["thread_id"], "user_id": user.id, "now": now.isoformat(),
                                   "session_id": session["id"], "use_fixtures": self.use_fixtures}}
        self.agent.update_state(config, {"messages": [AIMessage(text)]}, as_node="respond")


def is_admin(user) -> bool:
    from core.users import DEFAULT_USER_ID
    return user.id == DEFAULT_USER_ID


def help_text(user) -> str:
    """What I can do, from the user's enabled modules, in plain words."""
    lines = [line for module in enabled_modules(user) for line in module.help_lines()] + CORE_HELP
    return ("Just message me in plain words:\n" + "\n".join(f"- {line}" for line in lines)
            + "\n\nOr use the menu:\n" + commands.menu_lines())


def _logged_food(messages: list) -> bool:
    """log_food saved something in this turn (the messages after their latest one)."""
    import json
    from langchain_core.messages import HumanMessage as Human, ToolMessage

    def saved(m) -> bool:
        try:
            return bool(json.loads(m.content).get("saved"))
        except (ValueError, TypeError, AttributeError):
            return False
    last = max((i for i, m in enumerate(messages) if isinstance(m, Human)), default=-1)
    return any(isinstance(m, ToolMessage) and m.name == "log_food" and saved(m) for m in messages[last + 1:])
