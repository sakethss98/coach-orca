"""Telegram glue: receive messages from known users' chats, hand them to core.coach.Coach, send the reply.

The always-on process (server.py) builds the Application from `build_application` and runs it (polling locally,
a webhook on the host). Slow work (Oura, calendar, OpenAI, SQLite) runs in asyncio.to_thread so the bot stays
responsive.
"""
import asyncio
import logging
import traceback

from telegram import LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from core import alerts, citations, db, users
from core.coach import Coach
from core.config import env, redact

COMMANDS = ["start", "help", "connect", "status", "crash"]   # everything else is plain language; status, crash: admin
TELEGRAM_MAX_CHARS = 4000

logger = logging.getLogger("oura-coach")


class RedactingFormatter(logging.Formatter):
    """Formats as usual, then removes every secret (the bot token is in Telegram API URLs)."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def setup_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(RedactingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    # httpx logs every request URL at INFO, and Telegram URLs contain the bot token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("telegram").setLevel(logging.WARNING)


def html(text: str) -> str:
    """HTML mode: the text is escaped and only code-built source lines become links."""
    body = citations.to_html(text)
    while len(body) > TELEGRAM_MAX_CHARS:          # escaping can make it longer: cut the plain text, never a tag
        text = text[:len(text) - (len(body) - TELEGRAM_MAX_CHARS) - 1]
        body = citations.to_html(text)
    return body


async def reply(update: Update, text: str) -> None:
    await update.effective_message.reply_text(html(text), parse_mode=ParseMode.HTML,
                                              link_preview_options=LinkPreviewOptions(is_disabled=True))


async def send(bot, chat_id: str, text: str) -> None:
    """A message the coach sends first (or an admin alert), formatted like every reply."""
    await bot.send_message(chat_id=int(chat_id), text=html(text), parse_mode=ParseMode.HTML,
                           link_preview_options=LinkPreviewOptions(is_disabled=True))


def sender(update: Update):
    """The user this chat belongs to, or None (unknown chats are ignored)."""
    return users.for_telegram_chat(update.effective_chat.id)


def join(update: Update):
    """An unknown chat that sends "/start <invite code>" with an unused code becomes a new user; else None.
    Nobody else gets any reply, so a stranger who finds the bot can't run up model costs."""
    parts = (update.effective_message.text or "").split()
    if len(parts) != 2 or parts[0].split("@")[0].lower() != "/start":
        return None
    first_name = update.effective_user.first_name if update.effective_user else None
    user_id = db.use_invite(parts[1], str(update.effective_chat.id), first_name)
    return users.get(user_id) if user_id is not None else None


def make_handlers(coach: Coach, status=None):
    async def on_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = await asyncio.to_thread(sender, update)
        if user is None:
            user = await asyncio.to_thread(join, update)
            if user is None:
                return
            logger.info("new user %d joined with an invite", user.id)
        message = update.effective_message
        command = message.text.split()[0].lstrip("/").split("@")[0].lower()
        logger.info("command /%s (user %d)", command, user.id)
        text = await asyncio.to_thread(coach.handle_command, user, command, message.date, status)
        if text is not None:            # None: a command this user may not use (no reply at all)
            await reply(update, text)

    async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = await asyncio.to_thread(sender, update)
        if user is None:
            return
        message = update.effective_message
        logger.info("message received (%d chars, user %d)", len(message.text), user.id)
        await reply(update, await asyncio.to_thread(coach.handle_text, user, message.text, message.date))

    async def on_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = await asyncio.to_thread(sender, update)
        if user is None:
            return
        logger.info("voice note received (user %d)", user.id)
        await reply(update, await asyncio.to_thread(coach.handle_voice, user, update.effective_message.date))

    async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        error = context.error
        logger.error("handler failed:\n%s",
                     "".join(traceback.format_exception(type(error), error, error.__traceback__)))
        await asyncio.to_thread(alerts.exception, error, "a Telegram message handler")
        if isinstance(update, Update) and update.effective_message:
            await reply(update, f"Sorry, that failed ({type(error).__name__}). Details are in the bot log.")

    return on_command, on_text, on_voice, on_error


def build_application(coach: Coach, status=None, webhook: bool = False) -> Application:
    """The bot with its handlers. Private chats only: each handler resolves the sender to a known user
    (users.for_telegram_chat) and ignores everyone else; an unknown chat can only join with "/start <invite code>"
    (scripts/invite.py). With `webhook`, updates come from server.py's endpoint (no polling Updater)."""
    on_command, on_text, on_voice, on_error = make_handlers(coach, status)
    private = filters.ChatType.PRIVATE
    builder = Application.builder().token(env("TELEGRAM_BOT_TOKEN"))
    if webhook:
        builder = builder.updater(None)
    application = builder.build()
    application.add_handler(CommandHandler(COMMANDS, on_command, filters=private))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & private, on_text))
    application.add_handler(MessageHandler((filters.VOICE | filters.AUDIO) & private, on_voice))
    application.add_error_handler(on_error)
    return application
