"""The coach agent: understand the message, act with tools, reply within the reply rules.

    ingest -> greet (whole-message greeting, code only) -------------> respond -> END
           -> confirm_previous (a bare "yes" to an old question, code) -> respond -> END
           -> classify -> decline (off_topic: a fixed line, code) -------> respond -> END
                       -> agent <-> tools (ToolNode) -----------------> respond -> END

classify picks 1-2 categories (core/classifier.py); each category is a skill file (skills/<name>.md) that
gives the agent only its tools and its guidance for this turn. "other" = every tool and every skill's
guidance (and the message is kept for review in unclassified_messages).

One LangGraph thread per chat session (`session-{user_id}-{start}`, core/chat_sessions.py), so the
agent sees this conversation and nothing older; saved memory and today's data come in through the
system message every turn. The LLM decides what to do; numbers, rules and plan messages are code.
Who and when (user_id, now, session_id, use_fixtures) come from the run config, never from the state.
"""
import dataclasses
import json
import logging
import re
import time
from datetime import date, datetime, time as clock_time, timedelta

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from connectors.health import Health
from core import bedtime, changes, changesets, chat_sessions, citations, classifier, context, db, freshness, memory, models
from core import reply_rules, score, suggestions, today_so_far, tone, units
from core import skills as skill_files
from core.config import CONSULT_TTL_MIN
from core.day import day_of
from core.labels import clock
from core.llm import load_prompt
from core.mcp_tools import MCP_TOOLS
from core.tools import CONFIRM_TOOL, CORE_TOOLS, turn
from modules.registry import AVAILABLE, enabled_modules, load
import today

GREETING = re.compile(r"^\s*(hi+|hey+|hello+|hiya|yo|good\s+(morning|afternoon|evening))[\s!.]*$", re.I)
GREETING_TAIL = "Tell me what you ate, ask for a workout, or ask how your day is going."
EXPIRED_CHECKIN = "Still want a workout today?"
NO_REPLY = "Could you say that another way?"
CONFIRM_PREVIOUS = "Just to check: do you mean my question from {when}: “{question}”"
QUOTE_MAX_WORDS = 25
HISTORY_HUMAN_TURNS = 5      # the agent sees the conversation from the 5th-last message they sent (~10 messages)
# Tools that change something. When one of them ran next to a tool whose text is sent as is,
# the agent's own line (e.g. "Logged 2 eggs.", or the answer to the rest of "done, what do I eat now?")
# is sent too, after the code-built text.
WRITE_TOOLS = {"log_food", "edit_food", "remove_food", "remember", "forget", "add_manual_workout", "mark_done",
               "save_body_weight", "correct_log"}
# Knowledge searches over MCP: offered only to the skills that list them (never to "other"). When one ran, the
# agent's own line (in its own words, with a source link) is sent too, after any code-built text.
KNOWLEDGE_TOOLS = {tool.name for tool in MCP_TOOLS}
# Tools whose code-built text carries amounts (grams, mg): the agent's own line next to it states none.
AMOUNT_TOOLS = {"fueling_plan", "save_body_weight"}
# Their body weight, answering the coach's question for it ("I'm 62 kg", "about 140 lb"): save_body_weight must run
# (it redoes the fueling plan in grams), so the model never does that math itself.
WEIGHT_ANSWER = re.compile(r"^\W*(i'?m|i am|i weigh|about|around|~)?\s*\d{2,3}(\.\d)?\s*(kg|kgs|kilos?|lbs?|pounds)\b",
                           re.I)
ASKED_WEIGHT = re.compile(r"\byour weight\b", re.I)
# Their yes to the coach's offer to plan around an injury ("Want me to plan around your knee…?"): save_limit must run,
# so a yes is never answered with words alone ("I'll swap your runs…" with nothing saved).
OFFERED_LIMIT = re.compile(r"\b(want me to|should I|shall I|I can)\b[^?]*\bplan around\b", re.I)
YES = re.compile(r"^\W*(yes|yeah|yep|sure|ok|okay|please|do it|go ahead|sounds good)\b", re.I)
LIMIT_OWNER = "pain_injury"
# Categories whose amounts must come from this turn's tool results (a sentence stating another amount is dropped).
AMOUNTS_FROM_TOOLS = {"fueling_hydration"}
# A rewrite that talks about rewriting ("Please paste the reply you want rewritten") is not a reply.
META_REWRITE = re.compile(r"\b(rewrit\w*|paste the|the reply you|underscore\w*)\b", re.I)
RECENT_FOR_CLASSIFIER = 6    # the classifier sees the last 6 messages (about 3 exchanges) before this one
# A check-in answer or a yes/no workout question waiting belongs to this category, whatever the classifier says.
PENDING_OWNER = "training"
LOG_CATEGORY = "logging"
GOAL_OWNER = "goal_program"             # a goal question waiting for their answer: its tools live there
WEIGHT_OWNER = "fueling_hydration"     # their weight, answering the coach's question: save_body_weight lives there
log = logging.getLogger(__name__)


def make_model(override: str | None = None):
    """The agent's chat model (job `agent`; tests replace this function)."""
    return models.chat("agent", override)


def _log(kind: str, messages: list, output, t, response=None, started: float | None = None,
         override: str | None = None) -> None:
    """One runs row for an agent call (job `agent`, with its model, tokens and latency)."""
    db.log_run(kind, models.model_name("agent", override), _trace(messages), output, t.user.id, job="agent",
               **models.usage_row(response),
               latency_ms=round((time.perf_counter() - started) * 1000) if started else None)


class AgentState(MessagesState):
    greeting: bool          # this turn's message is only a greeting
    confirm_previous: bool  # a bare "yes" over 12 h after the question it may answer: ask which one first
    expired_checkin: bool   # a check-in question from an earlier session was left unanswered today
    bedtime_answer: str | None   # "HH:MM": their answer to the bedtime question, saved by code
    code_reply: bool        # this turn's reply was built by code (greeting, confirmation): no reply rules
    categories: list[str]   # this turn's skills (core/classifier.py), or ["other"]
    decide_change: str | None  # "yes" / "no": a bare answer to the coach's "I'll <change>. OK?" (code applies it)
    fresh: dict | None      # a data question: the wearable refetched if stale, for the reply's lines (core/freshness)
    tone: dict | None       # they were rude to the coach: {"rude_today", "short_mode", "coach_mistake"} (core/tone.py)
    buttons: list | None    # buttons code adds under this turn's reply


def all_tools() -> list:
    """Every tool of every module (the ToolNode can run any; the model is only shown the enabled ones)."""
    return CORE_TOOLS + [CONFIRM_TOOL] + MCP_TOOLS + [t for name in AVAILABLE for t in load(name).tools()]


def _text(content) -> str:
    if isinstance(content, list):   # some models return content blocks
        return "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content).strip()
    return str(content or "").strip()


def _this_turn(messages: list) -> list:
    """Messages since their latest message."""
    last_human = max(i for i, m in enumerate(messages) if isinstance(m, HumanMessage))
    return messages[last_human + 1:]


def recent(messages: list) -> list:
    """The part of the conversation the model sees; always starts at one of their messages,
    so a tool call is never separated from its result."""
    humans = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
    start = humans[-HISTORY_HUMAN_TURNS] if len(humans) >= HISTORY_HUMAN_TURNS else 0
    return messages[start:]


def _when(sent, now) -> str:
    """"today at 9:05am", "yesterday at 11:08am", "Saturday at 11:08am"."""
    day = ("today" if sent.date() == now.date() else "yesterday" if (now.date() - sent.date()).days == 1
           else f"{sent:%A}")
    return f"{day} at {clock(sent)}"


def _quote(text: str) -> str:
    words = text.split()
    return text if len(words) <= QUOTE_MAX_WORDS else " ".join(words[:QUOTE_MAX_WORDS]) + "…"


def system_prompt(t, guidance: list[tuple[str, str]] = ()) -> str:
    """The shared prompt, this turn's skill guidance [(name, body)], then time, facts and module summaries."""
    lines = [load_prompt("agent")]
    if guidance:
        lines += ["", f"What to do for this message ({', '.join(name for name, _ in guidance)}):"]
        for name, body in guidance:
            lines += [f"[{name}]", body]
    if t.voice:
        lines += ["", load_prompt("voice_note")]
    lines += ["", f"Now: {t.now:%A %Y-%m-%d %H:%M}. Today (by their sleep): {t.day:%A %Y-%m-%d}."]
    so_far = today_so_far.block(t.user, t.day, t.now, t.use_fixtures)
    if so_far:                  # their day, built by code: what every reply can be tied to (Fix pass 1, 3.0)
        lines += ["", so_far, ""]
    current = db.latest_user_message(t.user.id)
    saved = changesets.latest_for_prompt(t.user, t.now, current["id"] if current else None, t.session_id)
    if saved:       # so "no, it's X" can be fixed after a new chat session too (correct_log takes these ids)
        lines.append(saved)
    previous = chat_sessions.previous_question(t.user, t.session_id, t.now) if t.session_id else None
    if previous:
        lines.append(f"Your last message before this conversation (sent {previous['sent']:%a} "
                     f"{clock(previous['sent'])}): {previous['text'][:400]!r}. If their message answers it, act on "
                     "that answer.")
    if _onboarding_open(t.user):           # their plan comes from onboarding: "why?" is answered from what it showed
        from core import onboarding
        shown = onboarding.shown_plan(t.user)
        lines.append("Onboarding is open: their plan comes from onboarding's questions and review, not from goal "
                     "tools." + (f" What onboarding last showed them: {shown[:1500]!r}" if shown else ""))
    facts = memory.facts(t.user, t.day)
    lines.append("Saved facts, oldest first (id: fact):" if facts else "Saved facts: none.")
    lines += [f"- {f['id']}: {memory.describe(f)}" for f in facts]
    for module in enabled_modules(t.user):
        lines.append(f"{module.name.capitalize()}: {module.context(t.user, t.day)}")
    return "\n".join(lines)


def _trace(messages: list) -> list[dict]:
    return [{"role": m.type, "content": m.content, **({"tool_calls": m.tool_calls} if getattr(m, "tool_calls", None)
                                                      else {})} for m in messages]


# --- nodes ------------------------------------------------------------------

def ingest(state: AgentState, config) -> dict:
    t = turn(config)
    # A "still want HIIT?" question lasts 2 hours, across sessions; unanswered, it expires with no plan.
    db.expire_consults(t.user.id, t.now, timedelta(minutes=CONSULT_TTL_MIN))
    # Plan blocks the device already recorded are done before any tool reads them (reading never writes).
    today.sync_quietly(t.user, t.now, t.use_fixtures)
    # Days whose cutoff has passed get their final score now, before this message can change them.
    score.finalize_quietly(t.user, t.now, t.use_fixtures)
    if "goals" in t.user.enabled_modules:      # a goal plan keeps going: missed, moved, held, paused (pure rules)
        from modules.goals import service
        service.adjust_quietly(t.user, t.now, t.day, t.use_fixtures)
    pending = db.pending_plan(t.user.id)
    expired = False
    if pending and pending["chat_session_id"] != t.session_id:
        # The question was asked in an earlier session: drop it, and ask once more if it is still today.
        db.abandon_pending(t.user.id)
        expired = pending["date"] == t.day.isoformat()
    message = _text(state["messages"][-1].content)
    try:                                       # dizzy, faint, unwell on a fat-loss deficit: halved for 7 days (part E)
        from modules.nutrition import deficit
        deficit.note_unwell(t.user, message, t.day)
    except Exception as e:
        log.warning("deficit check skipped (%s)", type(e).__name__)
    first_message = sum(isinstance(m, HumanMessage) for m in state["messages"]) == 1
    previous = chat_sessions.previous_question(t.user, t.session_id, t.now) if t.session_id and first_message else None
    return {"greeting": bool(GREETING.match(message)), "expired_checkin": expired, "code_reply": False, "fresh": None,
            "tone": None, "buttons": None,
            "confirm_previous": chat_sessions.needs_confirming(previous, message, t.now),
            "decide_change": _change_answer(t, state["messages"], message),
            "bedtime_answer": _bedtime_answer(t, state["messages"], message)}


def _bedtime_answer(t, messages: list, message: str) -> str | None:
    """"HH:MM" when the coach just asked for their bedtime and their whole message is a time ("11pm", "around
    10:30"); read and saved by code, no model call."""
    if "training" not in t.user.enabled_modules or not bedtime.asked_in(_last_coach_text(messages)):
        return None
    from modules.training.window import read_bedtime
    found = read_bedtime(message, whole=True)
    return found.strftime("%H:%M") if found else None


def bedtime_answer(state: AgentState, config) -> dict:
    """Save the bedtime they just gave; a check-in waiting for it asks its question next (code only)."""
    from modules.training.tools import after_bedtime
    text = after_bedtime(turn(config), clock_time.fromisoformat(state["bedtime_answer"]))
    return {"messages": [AIMessage(text)], "code_reply": True}


def _last_coach_text(messages: list) -> str:
    """The coach's last reply before their latest message."""
    before = messages[:max(i for i, m in enumerate(messages) if isinstance(m, HumanMessage))]
    last = next((m for m in reversed(before) if isinstance(m, AIMessage) and not m.tool_calls), None)
    return _text(last.content) if last else ""


def _change_answer(t, messages: list, message: str) -> str | None:
    """Their bare yes or no, right after the coach asked "I'll <change>. OK?" about the change still waiting."""
    change = changes.waiting(t.user, t.now)
    if change is None or changes.asked(change) not in _last_coach_text(messages):
        return None
    return changes.bare_answer(message)


def decide_change(state: AgentState, config) -> dict:
    """Apply or cancel the waiting change: code only, no model call."""
    result = changes.decide(turn(config), state["decide_change"])
    out = {"messages": [AIMessage(result["text"])], "code_reply": True}
    if result["applied"] and result["decided"] == suggestions.KIND and result["text"].startswith("Done"):
        out["buttons"] = suggestions.UNDO                   # the weekly suggestion's change, one tap from undone
    if result["applied"] and result["decided"] == "replace_goal":     # the new goal's first question, its buttons
        from core import onboarding
        question = onboarding.question_now(turn(config).user)
        if question and question.buttons:
            out["buttons"] = [{"label": b.label, "data": b.data, "row": b.row} for b in question.buttons]
    return out


def greet(state: AgentState, config) -> dict:
    """One line with today's readiness. Code only: no LLM, and never an error message."""
    t = turn(config)
    readiness = None
    try:
        health = Health(t.use_fixtures)
        health.oura.raw(t.user, t.now.date(), now=t.now)      # fills the cache day_of reads
        readiness = health.readiness(t.user, day_of(t.user, t.now))["score"]
    except Exception:
        pass
    first = f"Hi! Readiness {readiness} today." if readiness is not None else "Hi! No readiness yet today."
    return {"messages": [AIMessage(f"{first} {GREETING_TAIL}")], "code_reply": True}


def confirm_previous(state: AgentState, config) -> dict:
    """A bare "yes" more than 12 hours after the question it may answer: ask which one (code, no tools),
    so a stale "yes" never starts something else. Their next message is answered with the question in view."""
    t = turn(config)
    previous = chat_sessions.previous_question(t.user, t.session_id, t.now)
    text = CONFIRM_PREVIOUS.format(when=_when(previous["sent"], t.now), question=_quote(previous["question"]))
    return {"messages": [AIMessage(text)], "code_reply": True}


def _quoted(config) -> "context.Quoted | None":
    """The coach's message they replied to (Telegram's reply / swipe), from the run config."""
    q = (config.get("configurable") or {}).get("quoted")
    if not q or not q.get("text"):
        return None
    return context.Quoted(q["text"], datetime.fromisoformat(q["sent_at"]) if q.get("sent_at") else None,
                          q.get("platform_id"))


def _conversation_before(messages: list, earlier: list | None = None) -> list[tuple[str, str]]:
    """(role, text) of their messages and the coach's replies before their latest message: this session's, after
    the earlier sessions' within the window (core/context.py), the last few."""
    last_human = max(i for i, m in enumerate(messages) if isinstance(m, HumanMessage))
    messages = list(earlier or []) + messages
    last_human += len(earlier or [])
    said = [("them" if isinstance(m, HumanMessage) else "coach", _text(m.content)) for m in messages[:last_human]
            if isinstance(m, HumanMessage) or (isinstance(m, AIMessage) and not m.tool_calls and _text(m.content))]
    return said[-RECENT_FOR_CLASSIFIER:]


def _waiting_for_training(t) -> list[str]:
    """What the training module is waiting for, in plain words (empty when nothing is)."""
    notes = []
    pending = db.pending_plan(t.user.id)
    if pending and pending["date"] == t.day.isoformat():
        notes.append("A check-in answer (energy 1-5 and soreness 0-5) is awaited.")
    consult = db.pending_confirm(t.user.id)
    if consult:
        question = consult["requested_json"]["question"].splitlines()[-1]
        notes.append(f"A yes/no answer is awaited to the coach's question: {question!r}")
    elif db.expired_consult(t.user.id, t.day):
        notes.append("A yes/no workout question from earlier today expired unanswered.")
    return notes


def _program_active(t) -> bool:
    """A goal program is running: "what's today's session?" means its session."""
    if "goals" not in t.user.enabled_modules:
        return False
    goal = db.current_goal(t.user.id)
    return bool(goal and goal["status"] == "active")


# Goal setup tools: while onboarding is open (its questions, or its plan waiting for their yes), every goal is set up
# there and only there (onboarding v3, 2026-12-05: live, the agent started the old goal questions beside it).
GOAL_SETUP_TOOLS = {"create_goal", "edit_goal", "choose_plan_option", "set_direction_goal", "confirm_direction_rules"}


def _onboarding_open(user) -> bool:
    from core import onboarding
    return onboarding.active(user)


def _waiting_for_goal(t) -> list[str]:
    """Notes for the classifier: a goal question waiting for their answer (none while onboarding is open: every goal
    is set up there, with its own questions in code: onboarding v4)."""
    if "goals" not in t.user.enabled_modules or _onboarding_open(t.user):
        return []
    notes = []
    goal = db.current_goal(t.user.id)
    if goal and goal.get("options_json"):
        notes.append("A choice is awaited: move the goal date, or keep it and skip the lighter weeks.")
    direction = db.current_direction(t.user.id)
    if direction and not direction["confirmed"]:
        notes.append("A yes or a change is awaited to the proposed direction rules.")
    return notes


def classify(state: AgentState, config) -> dict:
    """Pick this turn's categories. A failure never blocks the message: it goes to "other"."""
    t = turn(config)
    message = _text(state["messages"][-1].content)
    training_notes = _waiting_for_training(t)
    goal_notes = _waiting_for_goal(t)
    notes = list(training_notes) + goal_notes
    previous = chat_sessions.previous_question(t.user, t.session_id, t.now) if t.session_id else None
    if previous:
        notes.append(f"The coach's last message before this conversation: {previous['question']!r}")
    change = changes.waiting(t.user, t.now)
    if change:
        notes.append(f"A yes/no answer is awaited to the coach's question: {changes.asked(change)!r}")
    quoted = _quoted(config)
    if quoted:                                     # a reply to one of the coach's messages: which one
        notes.append(f"They are replying to the coach's message: {quoted.text[:300]!r}")
    earlier = context.earlier(t.user.id, t.session_id, t.now, recent(state["messages"]))
    try:
        route = classifier.classify(message, _conversation_before(state["messages"], earlier), notes, t.user.id,
                                    skill_files.load())
    except Exception as e:
        log.warning("Classifying the message failed: %s", type(e).__name__)
        route = {"categories": [], "reason": f"classifier failed ({type(e).__name__})"}
    categories = route["categories"]
    if categories and training_notes and PENDING_OWNER not in categories and categories != ["off_topic"]:
        categories = categories + [PENDING_OWNER]
    if categories and goal_notes and GOAL_OWNER not in categories and categories != ["off_topic"]:
        categories = categories + [GOAL_OWNER]
    # With a program running, a training message also gets the program's skill: "what's today's session?" and "what's
    # my plan today?" read alike to the classifier (examples and prompt lines only moved the misses around, 2026-11-15).
    if "training" in categories and GOAL_OWNER not in categories and _program_active(t):
        categories = categories + [GOAL_OWNER]
    if _accepts_limit_offer(state["messages"]) and LIMIT_OWNER not in categories:
        categories = [LIMIT_OWNER] + [c for c in categories if c != "off_topic"]     # save_limit lives there
    if _answers_weight_question(state["messages"]) and WEIGHT_OWNER not in categories:
        categories = [WEIGHT_OWNER] + [c for c in categories if c != "off_topic"]   # the weight goes to code's math
    # Food they report and a question in one message needs the question's tools too (Fix pass 1): when the classifier
    # kept logging alone, the turn gets every tool and every skill's guidance, like "other".
    tone_ = None
    rude = tone.is_rude(message) or "rude" in categories
    counted = tone.note(t.user, t.day, rude, t.now)
    if rude:
        categories = ["rude"] + [c for c in categories if c not in ("rude", "off_topic")]
        history = [{"role": m["role"], "text": m["text"]} for m in chat_sessions.history(
            {"id": t.session_id}) ] if t.session_id else []
        tone_ = {**counted, "coach_mistake": tone.coach_mistake(history)}
        if counted["alert"]:
            from core import alerts
            alerts.alert("abuse", f"user {t.user.id} was rude to the coach {counted['rude_today']} times today")
    if categories == [LOG_CATEGORY] and "?" in message:
        categories, route["reason"] = [], "logging alone, but the message also asks a question"
    if not categories:
        db.add_unclassified(t.user.id, t.now, message, route["reason"])
        categories = [skill_files.OTHER]
    fresh = None
    if categories != ["off_topic"] and freshness.wanted(message, categories):
        try:                                   # never blocks the message: the agent then reads what is cached
            fresh = freshness.before_answer(t.user, t.day, t.now, t.use_fixtures)
        except Exception as e:
            log.warning("Refreshing the wearable failed: %s", type(e).__name__)
    return {"categories": categories, "fresh": fresh, "tone": tone_}


def decline(state: AgentState, config) -> dict:
    """A category with a fixed reply (off_topic): sent by code, no agent call, no tools."""
    [skill] = skill_files.chosen(skill_files.load(), state["categories"])
    return {"messages": [AIMessage(skill.decline)], "code_reply": True}


def turn_setup(t, categories: list[str]) -> tuple[list, list[tuple[str, str]], str | None]:
    """(tools, guidance, model override) for this turn's categories. Only the user's enabled modules' tools
    are ever offered; "other" gets all of them (but no knowledge search) and every skill's guidance."""
    skills = skill_files.load()
    enabled = CORE_TOOLS + MCP_TOOLS + [tool for m in enabled_modules(t.user) for tool in m.tools()]
    if not score.shown():                       # the beta: the daily score is never shown (config/score.yaml)
        enabled = [tool for tool in enabled if tool.name != "get_score"]
    # While a change waits for their yes, its answer tool is offered whatever the route (core/changes.py).
    confirm = [CONFIRM_TOOL] if changes.waiting(t.user, t.now) else []
    if _onboarding_open(t.user):
        enabled = [tool for tool in enabled if tool.name not in GOAL_SETUP_TOOLS]
    picked = skill_files.chosen(skills, categories)
    if not picked:
        return ([tool for tool in enabled if tool.name not in KNOWLEDGE_TOOLS] + confirm,
                [(s.name, s.body) for s in skills.values() if not s.decline], None)
    names = {name for s in picked for name in s.tools}
    return ([tool for tool in enabled if tool.name in names] + confirm, [(s.name, s.body) for s in picked],
            next((s.model for s in picked if s.model), None))


def _forced_tool(state: AgentState, tools: list) -> str | None:
    """A tool code makes the model call first this turn: save_body_weight when the coach asked for their weight in
    this conversation and their message gives one."""
    if _this_turn(state["messages"]):
        return None                                          # only the first call of the turn
    names = {tool.name for tool in tools}
    if _answers_weight_question(state["messages"]) and "save_body_weight" in names:
        return "save_body_weight"
    if _accepts_limit_offer(state["messages"]) and "save_limit" in names:
        return "save_limit"
    return None


def _accepts_limit_offer(messages: list) -> bool:
    """Their message says yes to the coach's last message offering to plan around an injury."""
    last_ai = next((m for m in reversed(messages[:-1]) if isinstance(m, AIMessage) and not m.tool_calls), None)
    return bool(last_ai and OFFERED_LIMIT.search(_text(last_ai.content)) and YES.match(_text(messages[-1].content)))


def _answers_weight_question(messages: list) -> bool:
    """Their message gives a weight ("I'm 62 kg") after the coach asked for it in this conversation."""
    asked = any(isinstance(m, AIMessage) and ASKED_WEIGHT.search(_text(m.content)) for m in messages[:-1])
    return asked and bool(WEIGHT_ANSWER.match(_text(messages[-1].content)))


def agent(state: AgentState, config) -> dict:
    t = turn(config)
    tools, guidance, override = turn_setup(t, state.get("categories") or [skill_files.OTHER])
    prompt = system_prompt(t, guidance)
    if state.get("tone"):                 # they were rude: the facts the rude skill's rules use
        tone_ = state["tone"]
        prompt += (f"\nTone: rude_today {tone_['rude_today']}, coach_mistake {str(tone_['coach_mistake']).lower()}, "
                   f"short_mode {str(tone_['short_mode']).lower()}.")
    prompt += "".join(f"\n{line}" for line in context.quoted_lines(t.user.id, _quoted(config), t.now))
    thread = recent(state["messages"])
    # The conversation from the messages table: earlier sessions within 24 h (capped), then this session's thread
    # with its tool results (core/context.py, onboarding v3 follow-ups).
    messages = [SystemMessage(prompt)] + context.earlier(t.user.id, t.session_id, t.now, thread) + thread
    started = time.perf_counter()
    model = make_model(override)
    forced = _forced_tool(state, tools)
    if tools:
        model = model.bind_tools(tools, tool_choice=forced) if forced else model.bind_tools(tools)
    response = model.invoke(messages)
    _log("agent", messages, _trace([response]), t, response, started, override)
    return {"messages": [response]}


def _within_rules(draft: str, tools_called: set[str], t, offered: set[str] | None = None,
                  sources: list[dict] | None = None, facts: reply_rules.TurnFacts | None = None) -> str:
    """The draft if it follows the reply rules; else one rewrite by the model; else trimmed by code.
    `offered` = the tools the agent had this turn (an offer to add or log needs one of them); `sources` = what
    a knowledge search returned (the reply cites one url and copies no passage)."""
    problems = reply_rules.violations(draft, tools_called, offered, sources, facts)
    if not problems:
        return draft
    request = (f"Rewrite this reply so it follows the rules. Problems: {'; '.join(problems)}. "
               f"Keep the facts, do not claim anything new. Reply with the text only.\n\n{draft}")
    messages = [SystemMessage(load_prompt("agent")), HumanMessage(request)]
    started = time.perf_counter()
    response = make_model().invoke(messages)
    rewrite = _text(response.content)
    if META_REWRITE.search(rewrite):
        rewrite = ""                     # it talked about the rewrite instead of doing it: trimmed by code instead
    still = reply_rules.violations(rewrite, tools_called, offered, sources, facts) if rewrite else ["empty"]
    if rewrite and not still:
        final, outcome = rewrite, "rewrite kept"
    else:
        final = (reply_rules.enforce(rewrite or draft, tools_called, offered, sources, facts)
                 or reply_rules.enforce(draft, tools_called, offered, sources, facts))
        outcome = "trimmed by code"
    # Every rewrite is logged (Fix pass 1, 3.1): what was wrong, what came back, what was sent.
    _log("agent_rewrite", messages, {"content": rewrite, "problems": problems, "still_broken": [] if not still
                                     else still, "outcome": outcome, "sent": final}, t, response, started)
    return final


# Code-built facts that don't answer a "should I…?" on their own (food_facts' numbers): the agent's line stays.
FACT_TOOLS = {"food_facts"}
# "Should I have a Celsius now?": the answer opens the reply (yes, no or wait), before food_facts' numbers. When code
# decided the call (modules/nutrition/caffeine.call), the line must open with it: one rewrite, else code's sentence.
SHOULD_HAVE = re.compile(r"\b(should|can|could|shall|may) i (have|drink|eat|take|grab|get)\b|"
                         r"\b(ok|okay|fine|alright|a good idea) to (have|drink|eat|take)\b|\bis it (ok|okay|fine)\b",
                         re.I)
OPENS = {"yes": re.compile(r"^\W*(yes|yep|yeah|sure|go (for it|ahead))\b", re.I),
         "wait": re.compile(r"^\W*(wait|hold off|not yet)\b", re.I),
         "no": re.compile(r"^\W*(no|nope|not (now|today|tonight|this late)|skip( it)?|i['’]?d skip)\b", re.I)}
CALL_LINES = {"yes": "Yes: {reason}.", "wait": "Wait: {reason}.", "no": "Not now: {reason}."}


def _opens_with(text: str, verdict: dict) -> bool:
    return bool(OPENS[verdict["call"]].match(text)) and not any(
        OPENS[other].match(text) for other in OPENS if other != verdict["call"] and other != "yes")


# Drinks a reply might name; one they didn't name means the model answered about something else (G-8: "a coffee now"
# when they asked about a Celsius).
DRINKS = re.compile(r"\b(coffee|espresso|latte|cappuccino|americano|tea|matcha|energy drink|soda|cola|coke|red bull|"
                    r"monster|celsius|pre-?workout|kombucha)s?\b", re.I)


def _other_drink(text: str, their_text: str) -> bool:
    asked = {m.lower() for m in DRINKS.findall(their_text)}
    return any(m.lower() not in asked for m in DRINKS.findall(text))


def _with_call(own: str, verdict: dict, t, their_text: str = "") -> str:
    """The agent's line, opening with code's call ("Wait: …") about the drink they asked about; one rewrite, then
    code's own sentence."""
    if own and _opens_with(own, verdict) and not _other_drink(own, their_text):
        return own
    word = {"yes": "Yes", "wait": "Wait", "no": "Not now"}[verdict["call"]]
    request = (f"Rewrite this reply so it starts with \"{word}\" and gives this reason in your own words: "
               f"{verdict['reason']}. At most two short sentences, no numbers that aren't in the reason. Reply with the "
               f"text only.\n\n{own}")
    messages = [SystemMessage(load_prompt("agent")), HumanMessage(request)]
    started = time.perf_counter()
    response = make_model().invoke(messages)
    rewrite = _text(response.content)
    _log("agent_rewrite", messages, {"content": rewrite}, t, response, started)
    if rewrite and _opens_with(rewrite, verdict) and not reply_rules.violations(rewrite, set(), None) \
            and not _other_drink(rewrite, their_text):
        return rewrite
    return CALL_LINES[verdict["call"]].format(reason=verdict["reason"])
LOG_TOOLS = {"log_food", "add_manual_workout", "mark_done", "save_body_weight"}
# Write tools whose code-built text is itself the confirmation ("Marked done: HIIT 12:12–1:03pm (from Oura).").
# save_body_weight's text is the redone plan, so the agent still confirms the weight in a few words.
# Writes whose code-built text already says what they did (or asks "I'll <change>. OK?"): no own line after it.
CONFIRMED_BY_TEXT = {"mark_done", "forget", "remove_food", "confirm_change", "correct_log"}
# From a voice note, log_food and add_manual_workout read back what they saved (or ask about a held value) in code.
VOICE_CONFIRMED = {"log_food", "add_manual_workout"}
# After anything saved from a voice note (code): everything saved was read back, so a misheard word can be caught.
READ_BACK = "Tell me if I got anything wrong."
SAVED = {"log_food": "saved", "edit_food": "updated", "add_manual_workout": "added", "remember": "saved"}


SHOWN_EVERY_TIME = {"log_food"}     # two entries of the same food are two read-backs, never one


def _shown(turn_messages: list) -> list[str]:
    """Code-built texts in order; a repeated identical call is sent once, but every food entry is read back."""
    seen, shown = set(), []
    for m in turn_messages:
        if isinstance(m, ToolMessage) and isinstance(m.artifact, dict) and m.artifact.get("verbatim"):
            text = m.artifact["verbatim"]
            if text not in seen or m.name in SHOWN_EVERY_TIME:
                shown.append(text)
            seen.add(text)
    return shown


def _saved_something(turn_messages: list) -> bool:
    """Something was saved this turn and nothing was held back with a question (that question invites the fix)."""
    saved = False
    for m in turn_messages:
        if isinstance(m, ToolMessage) and m.name in SAVED:
            try:
                result = json.loads(m.content)
            except (TypeError, ValueError):
                continue
            if not isinstance(result, dict) or result.get("held_not_saved"):
                return False
            saved = saved or result.get(SAVED[m.name]) is True
    return saved


def planned_days(user, day: date, ahead: int = 7) -> frozenset:
    """Days from `day` with something saved to call "your plan": a planned workout, or a goal-program session.
    Read after the turn's tools, so a plan made this turn counts."""
    days = {date.fromisoformat(p["date"]) if isinstance(p["date"], str) else p["date"]
            for p in db.plans_between(user.id, day, day + timedelta(days=ahead))}
    if "goals" in user.enabled_modules:
        from modules.goals import service
        found = service.active(user)
        if found:
            days |= {d["date"] for d in found[2] if day <= d["date"] <= day + timedelta(days=ahead)
                     and any(s.get("status") not in ("removed", "skipped") for s in d.get("sessions", []))}
    if (db.daily_checkin(user.id, day) or {}).get("plan_json"):          # the day plan the coach sent today
        days.add(day)
    return frozenset(days)


def _turn_facts(turn_messages: list, messages: list) -> reply_rules.TurnFacts:
    """What this turn's tools settled: a log saved (and they asked nothing, and no write was refused), and the
    fueling plan's carb_load."""
    results = {}
    for m in turn_messages:
        if isinstance(m, ToolMessage):
            try:
                results.setdefault(m.name, []).append(json.loads(m.content))
            except (TypeError, ValueError):
                results.setdefault(m.name, []).append({})
    their_message = next(m for m in reversed(messages) if isinstance(m, HumanMessage))
    # Something genuinely missing (a write refused, a workout Oura doesn't have: its time) may still be asked.
    refused = any(r.get("saved") is False or r.get("updated") is False or r.get("not_found")
                  or (name == "mark_done" and not r.get("done"))
                  for name in LOG_TOOLS for r in results.get(name, []) if isinstance(r, dict))
    logged = bool(set(results) & LOG_TOOLS) and not refused and "?" not in _text(their_message.content)
    carb_load = next((r["carb_load"] for name in ("fueling_plan", "save_body_weight") for r in results.get(name, [])
                      if isinstance(r, dict) and r.get("carb_load") is not None), None)
    return reply_rules.TurnFacts(after_log=logged, carb_load=carb_load)


WEIGHT_SAVED = "Weight saved: {weight}."
# Pain, injury and illness answers (skill pain_injury) always end with this line, by code: it never depends on the
# model remembering it. A disclaimer the model wrote itself is dropped, so the wording is always this one.
MEDICAL_SKILL = "pain_injury"
MEDICAL = "General guidance, not medical advice."
# Illness, pain or injury in their message gets the line too, whatever the route (safety).
mentions_illness = reply_rules.mentions_illness
OWN_DISCLAIMER = re.compile(r"\s*[^.!?\n]*\bmedical advice\b[^.!?\n]*[.!?]?", re.I)
# A question whose answer needs lifts, muscle or body composition (none is measured): code says so in one line.
MEASURE_ASK = re.compile(r"\b(muscles?|muscular|bulk(ing)?|(get|getting|become|becoming) (stronger|bigger)|"
                         r"strength gains?|body ?fat|body composition|leaner|lean mass|toned|physique|six[- ]pack|"
                         r"hybrid)\b", re.I)
NOT_MEASURED = "Lifts and body composition aren't measured yet, so this goes by your sessions and food log."
OWN_NOT_MEASURED = re.compile(r"\s*[^.!?\n]*\b(can['’]?t|cannot|can not|don['’]?t|do not|aren['’]?t|isn['’]?t|not|no)\b"
                              r"[^.!?\n]*\b(measur\w*|see|track\w*|log(ged)?)\b[^.!?\n]*\b(lifts?|muscles?|body "
                              r"(fat|composition|changes)|weights? lifted)\b[^.!?\n]*[.!?]?", re.I)
WEIGHT_SAID = re.compile(r"\bsaved\b", re.I)


def _saved_weight(turn_messages: list) -> float | None:
    """The body weight save_body_weight saved this turn, in kg, or None."""
    for m in turn_messages:
        if isinstance(m, ToolMessage) and m.name == "save_body_weight":
            try:
                result = json.loads(m.content)
            except (TypeError, ValueError):
                continue
            if isinstance(result, dict) and result.get("saved"):
                return result["weight_kg"]
    return None


def _refused(message: ToolMessage) -> bool:
    """A write tool that refused and changed nothing ({"added": false}, {"saved": false}, {"updated": false})."""
    try:
        result = json.loads(message.content)
    except (TypeError, ValueError):
        return False
    return isinstance(result, dict) and any(result.get(k) is False for k in ("added", "saved", "updated", "removed"))


def _tool_texts(turn_messages: list) -> str:
    """Everything tools returned this turn (results and code-built text), for checking the reply's amounts."""
    texts = []
    for m in turn_messages:
        if isinstance(m, ToolMessage):
            texts.append(str(m.content))
            if isinstance(m.artifact, dict) and m.artifact.get("verbatim"):
                texts.append(m.artifact["verbatim"])
    return "\n".join(texts)


def _sources(turn_messages: list) -> list[dict]:
    """What knowledge searches returned this turn: [{title, url, section, passage}]."""
    return [source for m in turn_messages if isinstance(m, ToolMessage) and m.name in KNOWLEDGE_TOOLS
            and isinstance(m.artifact, dict) for source in m.artifact.get("sources", [])]


def respond(state: AgentState, config) -> dict:
    """The reply rules, in code. Text built by tools (plans, the check-in question) is sent as is."""
    t = turn(config)
    turn_messages = _this_turn(state["messages"])
    final = turn_messages[-1]
    tools_called = {m.name for m in turn_messages if isinstance(m, ToolMessage)}
    verbatim = [m.artifact["verbatim"] for m in turn_messages
                if isinstance(m, ToolMessage) and isinstance(m.artifact, dict) and m.artifact.get("verbatim")]
    shown = _shown(turn_messages)               # the code-built texts in order (a repeated call once)
    draft = _text(final.content)
    sources = _sources(turn_messages)
    tool_texts = _tool_texts(turn_messages)
    fueling = bool(set(state.get("categories") or []) & AMOUNTS_FROM_TOOLS)
    orders = [s for m in turn_messages if isinstance(m, ToolMessage) for s in reply_rules.instructions(m.content)]

    def guarded(text: str, beside_plan: bool = False) -> str:
        """The echo, amount and own-line guards; run on the draft and again on a rewrite (written anew)."""
        text = reply_rules.without_echo(text, orders)      # never an instruction read back as the reply
        text = reply_rules.without_credit(text)            # credit only in the code's Source / Amounts lines
        text = reply_rules.without_log_label(text, tools_called)   # no "Logged:" when nothing was logged
        if fueling:
            text = reply_rules.amounts_from(text, tool_texts)
        if beside_plan:     # the code text has the amounts: its own short line, no recap, no offer
            text = reply_rules.own_line(citations.mark_urls(text, sources))   # no numbers: the plan has them
        return text

    if not state.get("code_reply"):              # code's own text (a decided yes, a greeting) is sent as built
        draft = guarded(draft)
    asked_text = _text(next(m for m in reversed(state["messages"]) if isinstance(m, HumanMessage)).content)
    facts = dataclasses.replace(_turn_facts(turn_messages, state["messages"]), today=t.day,
                                plan_days=planned_days(t.user, t.day),
                                long_ok=_long_ok(asked_text, state.get("categories") or []),
                                device_names=_device_names(t, state["messages"]),
                                goals_on="goals" in t.user.enabled_modules)
    offered = None if state.get("code_reply") else {
        tool.name for tool in turn_setup(t, state.get("categories") or [skill_files.OTHER])[0]}

    parts = []
    answer_first = False                        # "should I have it now?": the answer before food_facts' numbers
    if state.get("code_reply"):
        parts.append(draft)                     # built by code (greeting, confirmation), sent as is
    elif verbatim:
        parts += shown                          # code-built text first, exactly as built (a repeat call once)
        built_by = {m.name for m in turn_messages if isinstance(m, ToolMessage) and isinstance(m.artifact, dict)
                    and m.artifact.get("verbatim")}
        # A tool that wrote nothing this time (mark_done with nothing to mark, a refused add) is not a write.
        no_write = {m.name for m in turn_messages if isinstance(m, ToolMessage)
                    and ((isinstance(m.artifact, dict) and m.artifact.get("wrote") is False) or _refused(m))}
        writes = (tools_called & WRITE_TOOLS) - no_write
        their_message = next(m for m in reversed(state["messages"]) if isinstance(m, HumanMessage))
        should = bool(built_by & FACT_TOOLS) and bool(SHOULD_HAVE.search(_text(their_message.content)))
        asked = "?" in _text(their_message.content) or should   # they also asked something: keep the answer
        # The agent's line answers what code text didn't: a write code didn't confirm, or their question when no
        # code text answers it ("done, what do I eat now?" = mark_done's confirmation + suggest_meal's ideas: both
        # by code). A bare "done" gets mark_done's confirmation alone.
        confirmed = CONFIRMED_BY_TEXT | (VOICE_CONFIRMED if t.voice else set())
        covered = writes <= built_by & confirmed
        answered = bool(built_by - WRITE_TOOLS - FACT_TOOLS)
        repeats = any(draft and draft in v for v in verbatim)
        explains = bool(tools_called & KNOWLEDGE_TOOLS)     # its own words on the science, with the link
        beside_plan = bool(built_by & AMOUNT_TOOLS)
        if beside_plan:     # its own line talks only about what the plan covers
            plan_text = "\n".join(m.artifact["verbatim"] for m in turn_messages if isinstance(m, ToolMessage)
                                  and m.name in AMOUNT_TOOLS and isinstance(m.artifact, dict) and m.artifact.get("verbatim"))
            facts = dataclasses.replace(facts, plan_topics=reply_rules.topics(plan_text))
        draft = guarded(draft, beside_plan)
        if built_by & FACT_TOOLS:      # next to food numbers: its answer in words, no food amounts, within the budget
            draft = reply_rules.without_amounts(draft)
        if draft and not repeats and (explains or (asked and not answered) or (writes and not covered)):
            own = guarded(_within_rules(draft, tools_called, t, offered, sources, facts), beside_plan)
            if built_by & FACT_TOOLS:
                own = reply_rules.fit_words(own, sum(len(v.split()) for v in shown), 2)
            parts.append(own)
        verdict = next((m.artifact["call"] for m in turn_messages if isinstance(m, ToolMessage) and m.name in FACT_TOOLS
                        and isinstance(m.artifact, dict) and m.artifact.get("call")), None)
        if should and verdict:          # code decided: the line opens with its call (written, else code's sentence)
            current = parts[-1] if len(parts) > len(shown) else ""
            parts = parts[:len(shown)] + [_with_call(current, verdict, t, _text(their_message.content))]
        answer_first = should and len(parts) > len(shown)
    elif draft:
        # What they see is at most 3 lines: each one-line note code adds below takes one from the model.
        facts = dataclasses.replace(facts, code_lines=_added_lines(state, t, turn_messages, draft),
                                    short=bool((state.get("tone") or {}).get("short_mode")))
        parts.append(guarded(_within_rules(draft, tools_called, t, offered, sources, facts)))
    if t.voice and not state.get("code_reply") and _saved_something(turn_messages):
        # Code's "Tell me if I got anything wrong." is the one confirm line: the model's own goes.
        parts = parts[:len(shown)] + [_without_confirm(p) for p in parts[len(shown):]]
        parts.append(READ_BACK)
    their_text = _text(next(m for m in reversed(state["messages"]) if isinstance(m, HumanMessage)).content)
    medical = (MEDICAL_SKILL in (state.get("categories") or []) or reply_rules.mentions_illness(their_text)) \
        and not state.get("code_reply")
    built = len(shown)                                    # the code-built parts come first
    if MEASURE_ASK.search(their_text) and not state.get("code_reply") \
            and not any(OWN_NOT_MEASURED.search(v) for v in verbatim):     # code text that says it already
        parts = parts[:built] + [OWN_NOT_MEASURED.sub("", p).strip() for p in parts[built:]] + [NOT_MEASURED]
    if medical:                          # every pain, injury or illness answer, a saved limit included
        parts = parts[:built] + [OWN_DISCLAIMER.sub("", p).strip() for p in parts[built:]] + [MEDICAL]
    weight = _saved_weight(turn_messages)
    if weight is not None and not state.get("code_reply") and not WEIGHT_SAID.search("\n".join(parts[built:])):
        parts.insert(built, WEIGHT_SAVED.format(weight=units.weight(weight)))   # always confirmed, in lb
    if answer_first:
        built_parts = len(shown)
        parts = [parts[built_parts]] + parts[:built_parts] + parts[built_parts + 1:]
    reply = "\n\n".join(p for p in parts if p) or NO_REPLY
    code_sources = list({s["url"]: s for m in turn_messages if isinstance(m, ToolMessage) and isinstance(m.artifact, dict)
                         for s in m.artifact.get("code_sources", [])}.values())
    if sources:     # a [n] stays only on a claim its passages state (else the sentence is the coach's own)
        reply = citations.check_markers(citations.mark_urls(reply, sources), sources, t.user.id)[0]
    reply = citations.finish(reply, sources, code_sources)   # clean [n] markers + the source lines, by code
    # Where food numbers came from stays stored (artifact and food_log.nutrition_json) and is shown only when they
    # ask (food_source, Fix pass 1): no "Numbers: USDA…" line under every food reply.
    fresh_lines = [] if state.get("code_reply") else freshness.lines(
        state.get("fresh"), their_text, reply, freshness.health_numbers(_health_results(turn_messages)), t.now,
        t.user.tz)
    if fresh_lines:    # "as of", what changed, the sync hint or the evening-nap note, by code
        reply = reply.rstrip() + "".join(f"\n{line}" for line in fresh_lines)
    if state.get("expired_checkin"):
        reply += f"\n{EXPIRED_CHECKIN}"
    # Rude out of nowhere gets no buttons (2026-12-03): a calm boundary line and the next step; pause only when asked.
    tool_buttons = next((m.artifact["buttons"] for m in reversed(turn_messages) if isinstance(m, ToolMessage)
                         and isinstance(m.artifact, dict) and m.artifact.get("buttons")), None)   # [Undo] after an edit
    buttons = question_buttons(t, reply) or ([{"label": b[0], "data": b[1], "row": b[2] if len(b) > 2 else None}
                                              for b in tool_buttons] if tool_buttons else None)
    if state.get("code_reply") and state.get("buttons") and not buttons:    # code's own buttons (a decided yes)
        buttons = state["buttons"]
    return {"messages": [AIMessage(content=reply, id=final.id)], "buttons": buttons}


# Buttons under a yes/no question the turn left waiting (Fix pass 1, 3.2). A press comes back as its data, read like
# typed words, so "yes" / "no" go down the same path as a typed answer.
YES_NO = (("Yes", "yes"), ("No", "no"))
CONSULT_ASK = re.compile(r"\bStill want\b[^?]*\?")
# A reply saying there's no plan yet (skills: never a plan in the model's own words, onboarding v4 1.9).
NO_PLAN = re.compile(r"\b(no|don'?t have an?|haven'?t (got|set up) an?)\s+(saved |training |workout )?(plan|program|goal)"
                     r"\b|\bnot set up yet\b|\bno plan yet\b", re.I)


def question_buttons(t, reply: str) -> list[dict] | None:
    """[Yes] [No] (or the change's own labels: [Add] [Not now]) when the reply asks about a change waiting for a yes;
    [Yes] [No] under the workout question ("…Still want HIIT?"); [Set a goal] under a reply that says there's no plan
    yet when none is set up (a tap starts onboarding's goal questions in code)."""
    pairs = None
    change = changes.waiting(t.user, t.now)
    if change and changes.asked(change) in reply:
        pairs = change["args"].get("buttons") or YES_NO
    elif CONSULT_ASK.search(reply) and db.pending_confirm(t.user.id):
        pairs = YES_NO
    elif "goals" in t.user.enabled_modules and NO_PLAN.search(reply) and not _onboarding_open(t.user) and \
            not _program_active(t):
        from core.commands import GOAL_BUTTON
        pairs = ((GOAL_BUTTON.label, GOAL_BUTTON.data),)
    return [{"label": label, "data": data} for label, data in pairs] if pairs else None


# Answers that may run to LONG_WORDS: a list or a why they asked for, a trend over days (a day-by-day breakdown, the
# days with no food), and pain, injury or illness (when to see someone is never trimmed away).
LONG_ROUTES = {"trends_patterns", "pain_injury"}


def _device_names(t, messages: list) -> frozenset:
    """The device and app names a reply may use: the sources they have connected, and any they named themselves."""
    from core import sources
    said = " ".join(_text(m.content) for m in messages if isinstance(m, HumanMessage))
    named = {n for n in sources.all_device_names() if re.search(rf"\b{re.escape(n)}\b", said, re.I)}
    return frozenset(sources.names(t.user, t.use_fixtures) | named)


def _long_ok(their_text: str, categories: list[str]) -> bool:
    return bool(reply_rules.LONG_ASK.search(their_text) or set(categories) & LONG_ROUTES
                or reply_rules.mentions_illness(their_text))


def _without_confirm(text: str) -> str:
    """The text without its "is that what you wanted?" sentences (code adds its own confirm line)."""
    sentences = re.split(r"(?<=[.!?])\s+", text)
    return " ".join(x for x in sentences if not reply_rules.CONFIRM_ASK.search(x)).strip()


def _health_results(turn_messages: list) -> list[tuple[str, dict]]:
    results = []
    for m in turn_messages:
        if isinstance(m, ToolMessage) and m.name in freshness.HEALTH_TOOLS:
            try:
                results.append((m.name, json.loads(m.content)))
            except (TypeError, ValueError):
                pass
    return results


def _added_lines(state: AgentState, t, turn_messages: list, draft: str) -> int:
    """How many one-line notes code will add under this reply (the voice read-back, not-measured, the medical
    line, a saved weight, the fresh-data lines, the expired check-in). Source lines and code-built answers (a plan,
    ideas, a recipe) are the answer itself and aren't counted."""
    their_text = _text(next(m for m in reversed(state["messages"]) if isinstance(m, HumanMessage)).content)
    n = int(bool(t.voice and _saved_something(turn_messages)))
    n += int(bool(MEASURE_ASK.search(their_text)))
    n += int(MEDICAL_SKILL in (state.get("categories") or []) or reply_rules.mentions_illness(their_text))
    n += int(_saved_weight(turn_messages) is not None and not WEIGHT_SAID.search(draft))
    n += len(freshness.lines(state.get("fresh"), their_text, draft,
                             freshness.health_numbers(_health_results(turn_messages)), t.now, t.user.tz))
    n += int(bool(state.get("expired_checkin")))
    return n


def after_ingest(state: AgentState) -> str:
    if state.get("decide_change"):
        return "change answer"
    if state.get("bedtime_answer"):
        return "bedtime answer"
    if state["greeting"]:
        return "greeting"
    return "stale yes" if state["confirm_previous"] else "anything else"


def after_classify(state: AgentState) -> str:
    picked = skill_files.chosen(skill_files.load(), state["categories"])
    return "fixed reply" if len(picked) == 1 and picked[0].decline else "agent"


def build_agent(checkpointer=None):
    skill_files.validate(skill_files.load(), {tool.name for tool in all_tools()})
    graph = StateGraph(AgentState)
    graph.add_node("ingest", ingest)
    graph.add_node("greet", greet)
    graph.add_node("confirm_previous", confirm_previous)
    graph.add_node("decide_change", decide_change)
    graph.add_node("bedtime_answer", bedtime_answer)
    graph.add_node("classify", classify)
    graph.add_node("decline", decline)
    graph.add_node("agent", agent)
    graph.add_node("tools", ToolNode(all_tools()))
    graph.add_node("respond", respond)
    graph.add_edge(START, "ingest")
    graph.add_conditional_edges("ingest", after_ingest, {"greeting": "greet", "stale yes": "confirm_previous",
                                                         "change answer": "decide_change",
                                                         "bedtime answer": "bedtime_answer",
                                                         "anything else": "classify"})
    graph.add_conditional_edges("classify", after_classify, {"fixed reply": "decline", "agent": "agent"})
    graph.add_edge("greet", "respond")
    graph.add_edge("confirm_previous", "respond")
    graph.add_edge("decide_change", "respond")
    graph.add_edge("bedtime_answer", "respond")
    graph.add_edge("decline", "respond")
    graph.add_conditional_edges("agent", tools_condition, {"tools": "tools", END: "respond"})
    graph.add_edge("tools", "agent")
    graph.add_edge("respond", END)
    return graph.compile(checkpointer=checkpointer)
