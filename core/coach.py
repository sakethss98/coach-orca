"""Message in, reply out, for any channel. No Telegram code here, so it is all testable offline.

Every message is logged to the user's chat session (core/chat_sessions.py); text goes to the agent
(core/agent.py) on that session's thread. Messages the coach sends first (scheduled jobs: `handle_event`) go
into the same session and thread, so their answer is read with the coach's message in view.
Commands: /start, /help, /connect, and /status (the admin only).
"""
from datetime import datetime

from langchain_core.messages import AIMessage, HumanMessage

from connectors.oura import latest_day, load_fixtures
from core import chat_sessions
from core.agent import build_agent
from core.tools import CORE_HELP
from modules.registry import enabled_modules

START = ("I'm your coach: I plan workouts from your Oura data and calendar, log what you eat, "
         "and remember what you tell me to.\n"
         'Try: "want to work out now", "had poha and chai at 8", "remember I\'m traveling Thu-Sat".')
VOICE = "I can't understand voice notes yet. Please type it."
CONNECT = ("Connecting a wearable here is coming soon. Until then, tell me how you slept and how you feel, and "
           "log your workouts in chat.")
RECURSION_LIMIT = 25
ADMIN_ONLY = {"status", "crash"}      # /crash: a forced error, to test the admin alert end to end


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

    def _exchange(self, user, msg_time: datetime, logged_text: str, reply_for) -> str:
        """Log their message, work out the reply, log the reply."""
        now = self.clock(user, msg_time)
        session, _ = chat_sessions.touch(user, now)
        chat_sessions.log(user, session, now, "user", logged_text)
        reply = reply_for(session, now)
        chat_sessions.log(user, session, now, "assistant", reply)
        return reply

    def handle_text(self, user, text: str, msg_time: datetime) -> str:
        def ask_agent(session, now):
            config = {"configurable": {"thread_id": session["thread_id"], "user_id": user.id,
                                       "now": now.isoformat(), "session_id": session["id"],
                                       "use_fixtures": self.use_fixtures},
                      "recursion_limit": RECURSION_LIMIT}
            result = self.agent.invoke({"messages": [HumanMessage(text)]}, config)
            self.last_state = result
            return result["messages"][-1].content
        return self._exchange(user, msg_time, text, ask_agent)

    def handle_voice(self, user, msg_time: datetime) -> str:
        return self._exchange(user, msg_time, "[voice note]", lambda session, now: VOICE)

    def handle_command(self, user, command: str, msg_time: datetime, status=None) -> str | None:
        """The reply to a command, or None for one this user may not use (/status is the admin's only)."""
        if command in ADMIN_ONLY and not is_admin(user):
            return None
        if command == "crash":
            raise RuntimeError("forced by /crash (the alert test)")
        if command == "status":
            reply = status() if status else "Status is only available in the running server."
        elif command == "connect":
            reply = CONNECT
        else:
            reply = START if command == "start" else help_text(user)
        return self._exchange(user, msg_time, f"/{command}", lambda session, now: reply)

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
    return "Just message me in plain words:\n" + "\n".join(f"- {line}" for line in lines)
