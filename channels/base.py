"""The channel layer (M5 Part B): what a chat-app adapter does, and everything after it, the same for every channel.

An adapter (channels/telegram.py; WhatsApp or iMessage would be one more file) does two things only:
- turns a platform update into an `Inbound` (where to reply, the platform's message id, the text, or a voice note
  whose audio it can fetch) and hands it to `receive`;
- implements `Channel.send(address, text, buttons)`.

`receive` does the rest: who the sender is (an unknown address can only join with "/start <invite code>"; anyone else
gets no reply), a repeat of a platform message is dropped (a retried webhook can't log twice), commands, voice notes
(core/voice.py: only fetched when not too long) and text go to core.coach.Coach, and the reply goes back through the
channel. A failure alerts the admin and gets a short reply with the exception type only.
"""
import asyncio
import logging
import traceback
from dataclasses import dataclass
from datetime import datetime
from typing import Awaitable, Callable, Protocol

from core import alerts, db, users, voice

COMMANDS = ("start", "help", "connect", "status", "crash")   # everything else is plain language; status, crash: admin
FAILED = "Sorry, that failed ({error}). Details are in the bot log."

log = logging.getLogger("oura-coach")


@dataclass(frozen=True)
class Button:
    label: str
    data: str           # what comes back when it is pressed (Part F feedback)


class Channel(Protocol):
    name: str

    async def send(self, address: str, text: str, buttons: list[Button] | None = None) -> None:
        """Send one message (the coach's reply, a message it starts, or an admin alert)."""


@dataclass(frozen=True)
class Audio:
    seconds: float | None                      # the note's length as the platform reports it
    filename: str                              # with the format's extension (Telegram voice: voice.ogg)
    fetch: Callable[[], Awaitable[bytes]]      # downloads it (only after the length check)


@dataclass(frozen=True)
class Inbound:
    channel: str            # "telegram"
    address: str            # where the reply goes (Telegram: the chat id)
    message_id: str         # the platform's id of this message
    sent_at: datetime
    text: str | None = None
    audio: Audio | None = None
    first_name: str | None = None


def command_of(text: str | None) -> str | None:
    """"help" for "/help" or "/help@coachbot"; None for plain text."""
    if not text or not text.startswith("/"):
        return None
    return text.split()[0].lstrip("/").split("@")[0].lower()


def sender(inbound: Inbound):
    """The user behind this address, or None."""
    if inbound.channel == "telegram":
        return users.for_telegram_chat(inbound.address)
    raise NotImplementedError(f"no users on channel {inbound.channel!r} yet")


def join(inbound: Inbound):
    """An unknown address that sends "/start <invite code>" with an unused code becomes a new user; else None.
    Nobody else gets any reply, so a stranger who finds the bot can't run up model costs."""
    parts = (inbound.text or "").split()
    if len(parts) != 2 or command_of(parts[0]) != "start" or inbound.channel != "telegram":
        return None
    user_id = db.use_invite(parts[1], inbound.address, inbound.first_name)
    return users.get(user_id) if user_id is not None else None


def address_of(user, channel: str) -> str | None:
    """Where this user is reached on a channel (for messages the coach starts)."""
    return user.telegram_chat_id if channel == "telegram" else None


async def _reply_for(coach, inbound: Inbound, user, status) -> str | None:
    command = command_of(inbound.text)
    if command is not None:
        if command not in COMMANDS:
            return None                       # an unknown command: ignored, as before
        log.info("command /%s (user %d)", command, user.id)
        return await asyncio.to_thread(coach.handle_command, user, command, inbound.sent_at, status)
    if inbound.audio is not None:
        log.info("voice note received (user %d, %s s)", user.id, inbound.audio.seconds)
        audio = None
        if not voice.too_long(inbound.audio.seconds):
            audio = await inbound.audio.fetch()
        try:
            return await asyncio.to_thread(coach.handle_voice, user, audio, inbound.audio.filename,
                                           inbound.audio.seconds, inbound.sent_at)
        finally:
            del audio                         # the audio is never kept (core/voice.py)
    if inbound.text:
        log.info("message received (%d chars, user %d)", len(inbound.text), user.id)
        return await asyncio.to_thread(coach.handle_text, user, inbound.text, inbound.sent_at)
    return None


async def receive(coach, channel: Channel, inbound: Inbound, status=None) -> str | None:
    """Handle one inbound message and send the reply. Returns the reply sent, or None when nothing was sent
    (an unknown sender, a repeat delivery, an unknown command, a command this user may not use)."""
    user = await asyncio.to_thread(sender, inbound)
    if user is None:
        user = await asyncio.to_thread(join, inbound)
        if user is None:
            return None
        log.info("new user %d joined with an invite", user.id)
    if not await asyncio.to_thread(db.first_delivery, user.id, inbound.channel, inbound.message_id):
        log.info("repeat delivery of a message ignored (user %d)", user.id)
        return None
    try:
        reply = await _reply_for(coach, inbound, user, status)
    except Exception as error:
        log.error("handling a message failed:\n%s",
                  "".join(traceback.format_exception(type(error), error, error.__traceback__)))
        await asyncio.to_thread(alerts.exception, error, f"a {inbound.channel} message")
        reply = FAILED.format(error=type(error).__name__)
    if reply is not None:
        await channel.send(inbound.address, reply)
    return reply
