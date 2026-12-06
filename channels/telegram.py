"""The Telegram adapter (channels/base.py): an update becomes an Inbound for channels.base.receive, and
TelegramChannel.send sends a message. Nothing else about the coach lives here.

The always-on process (server.py) builds the Application from `build_application` and runs it (polling locally,
a webhook on the host). Slow work (Oura, calendar, OpenAI, SQLite) runs in asyncio.to_thread inside receive().
"""
import asyncio
import logging
import traceback
from datetime import datetime, timezone

from telegram.error import BadRequest
from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.ext import Application, CallbackQueryHandler, ContextTypes, MessageHandler, filters

from core.context import Quoted
from channels.base import Audio, Button, Inbound, receive
from core import alerts, citations, commands
from core.coach import Coach
from core.config import env, redact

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


class TelegramChannel:
    """Channel.send for Telegram: HTML mode (escaped, only code-built source lines are links), no link previews."""
    name = "telegram"

    def __init__(self, bot):
        self.bot = bot

    async def send(self, address: str, text: str, buttons: list[Button] | None = None) -> str | None:
        """Send one message; returns Telegram's id of it (kept on its messages row, so a reply quoting it is
        known)."""
        markup = InlineKeyboardMarkup(keyboard(buttons)) if buttons else None
        sent = await self.bot.send_message(chat_id=int(address), text=html(text), parse_mode=ParseMode.HTML,
                                           link_preview_options=LinkPreviewOptions(is_disabled=True),
                                           reply_markup=markup)
        return str(sent.message_id) if getattr(sent, "message_id", None) is not None else None

    async def edit(self, inbound, text: str, buttons: list[Button] | None = None) -> None:
        """The pressed message, changed in place (a tick, another calendar month). Unchanged = nothing to do."""
        markup = InlineKeyboardMarkup(keyboard(buttons)) if buttons else None
        try:
            await inbound.pressed_on.edit_message_text(text=html(text), parse_mode=ParseMode.HTML,
                                                       link_preview_options=LinkPreviewOptions(is_disabled=True),
                                                       reply_markup=markup)
        except BadRequest as error:
            if "not modified" not in str(error).lower():
                raise

    async def clear(self, inbound) -> None:
        """Take the buttons off the pressed message so it can't be pressed twice."""
        try:
            await inbound.pressed_on.edit_message_reply_markup(reply_markup=None)
        except Exception as error:                     # an old message may no longer be editable: not fatal
            logger.info("couldn't remove the buttons (%s)", type(error).__name__)


def keyboard(buttons: list[Button]) -> list[list[InlineKeyboardButton]]:
    """Buttons with a row name: one row per name, in order. Otherwise one row for up to two buttons, else rows of
    two."""
    keys = [InlineKeyboardButton(b.label, callback_data=b.data[:64]) for b in buttons]
    if any(b.row for b in buttons):
        rows: dict = {}
        for b, key in zip(buttons, keys):
            rows.setdefault(b.row, []).append(key)
        return list(rows.values())
    return [keys] if len(keys) <= 2 else [keys[i:i + 2] for i in range(0, len(keys), 2)]


# The menu Telegram shows next to the text box (set at start). /connect, /status and /crash still work, unlisted.
MENU = [("start", "set up or see your details")] + commands.MENU


AUDIO_TYPES = {"audio/mpeg": "mp3", "audio/mp3": "mp3", "audio/mp4": "m4a", "audio/x-m4a": "m4a", "audio/m4a": "m4a",
               "audio/ogg": "ogg", "audio/wav": "wav", "audio/x-wav": "wav", "audio/webm": "webm", "audio/flac": "flac"}


def _audio(message) -> Audio | None:
    """A voice note (always OGG/Opus on Telegram) or an audio file, fetched only when asked."""
    media = message.voice or message.audio
    if media is None:
        return None
    if message.voice:
        filename = "voice.ogg"
    else:
        name = (message.audio.file_name or "").rsplit("/", 1)[-1]
        filename = name if "." in name else f"audio.{AUDIO_TYPES.get(message.audio.mime_type or '', 'ogg')}"

    async def fetch() -> bytes:
        return bytes(await (await media.get_file()).download_as_bytearray())
    return Audio(seconds=media.duration, filename=filename, fetch=fetch)


def inbound(update: Update) -> Inbound:
    message = update.effective_message
    quoted = getattr(message, "reply_to_message", None)        # a reply / swipe to one of the coach's messages
    return Inbound(channel="telegram", address=str(update.effective_chat.id), message_id=str(message.message_id),
                   sent_at=message.date, text=message.text, audio=_audio(message),
                   first_name=update.effective_user.first_name if update.effective_user else None,
                   reply_to=Quoted(text=quoted.text or quoted.caption or "", sent_at=quoted.date,
                                   platform_id=str(quoted.message_id)) if quoted is not None else None)


def pressed(update: Update) -> Inbound:
    """A button press reads like their typed words: the button's data is the text."""
    query = update.callback_query
    return Inbound(channel="telegram", address=str(update.effective_chat.id), message_id=f"cb:{query.id}",
                   sent_at=datetime.now(timezone.utc), text=query.data,          # the press time, not the message's
                   first_name=update.effective_user.first_name if update.effective_user else None,
                   pressed_on=query)


def make_handlers(coach: Coach, status=None):
    async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await receive(coach, TelegramChannel(context.bot), inbound(update), status)

    async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Answer Telegram (the spinner stops), then handle the press like their typed words. receive() either
        changes that message in place (a tick, a calendar month) or takes its buttons off and replies below."""
        await update.callback_query.answer()
        await receive(coach, TelegramChannel(context.bot), pressed(update), status)

    async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Errors outside receive() (it handles its own): logged and sent to the admin."""
        error = context.error
        logger.error("handler failed:\n%s",
                     "".join(traceback.format_exception(type(error), error, error.__traceback__)))
        await asyncio.to_thread(alerts.exception, error, "the Telegram handler")

    return on_message, on_button, on_error


def build_application(coach: Coach, status=None, webhook: bool = False) -> Application:
    """The bot with its handler. Private chats only; receive() resolves the sender to a known user and ignores
    everyone else (an unknown chat can only join with "/start <invite code>", scripts/invite.py). With `webhook`,
    updates come from server.py's endpoint (no polling Updater)."""
    on_message, on_button, on_error = make_handlers(coach, status)
    private = filters.ChatType.PRIVATE

    async def post_init(app: Application) -> None:
        await app.bot.set_my_commands([BotCommand(name, what) for name, what in MENU])

    builder = Application.builder().token(env("TELEGRAM_BOT_TOKEN")).post_init(post_init)
    if webhook:
        builder = builder.updater(None)
    application = builder.build()
    # Every private message (text and commands, voice notes, audio, and photos, stickers or files, which get a short
    # "text and voice notes" answer) and every button press go to receive(), the same for every channel.
    application.add_handler(MessageHandler(private & ~filters.StatusUpdate.ALL, on_message))
    application.add_handler(CallbackQueryHandler(on_button))
    application.add_error_handler(on_error)
    return application
