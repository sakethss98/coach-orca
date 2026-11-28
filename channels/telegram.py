"""The Telegram adapter (channels/base.py): an update becomes an Inbound for channels.base.receive, and
TelegramChannel.send sends a message. Nothing else about the coach lives here.

The always-on process (server.py) builds the Application from `build_application` and runs it (polling locally,
a webhook on the host). Slow work (Oura, calendar, OpenAI, SQLite) runs in asyncio.to_thread inside receive().
"""
import asyncio
import logging
import traceback

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.ext import Application, ContextTypes, MessageHandler, filters

from channels.base import Audio, Button, Inbound, receive
from core import alerts, citations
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

    async def send(self, address: str, text: str, buttons: list[Button] | None = None) -> None:
        markup = InlineKeyboardMarkup([[InlineKeyboardButton(b.label, callback_data=b.data) for b in buttons]]) \
            if buttons else None
        await self.bot.send_message(chat_id=int(address), text=html(text), parse_mode=ParseMode.HTML,
                                    link_preview_options=LinkPreviewOptions(is_disabled=True), reply_markup=markup)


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
    return Inbound(channel="telegram", address=str(update.effective_chat.id), message_id=str(message.message_id),
                   sent_at=message.date, text=message.text, audio=_audio(message),
                   first_name=update.effective_user.first_name if update.effective_user else None)


def make_handlers(coach: Coach, status=None):
    async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await receive(coach, TelegramChannel(context.bot), inbound(update), status)

    async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Errors outside receive() (it handles its own): logged and sent to the admin."""
        error = context.error
        logger.error("handler failed:\n%s",
                     "".join(traceback.format_exception(type(error), error, error.__traceback__)))
        await asyncio.to_thread(alerts.exception, error, "the Telegram handler")

    return on_message, on_error


def build_application(coach: Coach, status=None, webhook: bool = False) -> Application:
    """The bot with its handler. Private chats only; receive() resolves the sender to a known user and ignores
    everyone else (an unknown chat can only join with "/start <invite code>", scripts/invite.py). With `webhook`,
    updates come from server.py's endpoint (no polling Updater)."""
    on_message, on_error = make_handlers(coach, status)
    private = filters.ChatType.PRIVATE
    builder = Application.builder().token(env("TELEGRAM_BOT_TOKEN"))
    if webhook:
        builder = builder.updater(None)
    application = builder.build()
    # Text (commands included), voice notes and audio files: receive() sorts them out, the same for every channel.
    application.add_handler(MessageHandler((filters.TEXT | filters.VOICE | filters.AUDIO) & private, on_message))
    application.add_error_handler(on_error)
    return application
