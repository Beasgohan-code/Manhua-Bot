"""The Telegram client."""

from __future__ import annotations

import functools
import inspect
import logging

from wzgram import Client
from wzgram.enums import ParseMode
from wzgram.errors import MessageNotModified, RPCError

import config

from . import ui

log = logging.getLogger("bot")


def _patched(name: str):
    """A client method that also understands richgram's argument names and survives refused emojis.

    richgram calls the rich text ``rich_message``, wzgram calls it ``rich_text``. When Telegram
    refuses a message that has premium emojis, it is sent once more with plain ones.
    """
    original = getattr(Client, name)
    fields = list(inspect.signature(original).parameters)[1:]

    @functools.wraps(original)
    async def call(self, *args, **kwargs):
        kwargs.update(zip(fields, args))
        if "rich_message" in kwargs and "rich_message" not in fields:
            kwargs["rich_text"] = kwargs.pop("rich_message")
        try:
            return await original(self, **kwargs)
        except MessageNotModified as exc:
            ui.problem.set(exc)
            raise
        except RPCError as exc:
            plain = ui.without_premium(kwargs) if exc.CODE == 400 else None
            if plain is None:
                ui.problem.set(exc)
                raise
            try:
                result = await original(self, **plain)
            except RPCError as again:
                ui.problem.set(again)
                raise
            ui.emoji.refused(exc)
            return result

    return call


class Bot(Client):
    """wzgram's client, joined to richgram."""

    send_message = _patched("send_message")
    send_rich_message = _patched("send_rich_message")
    send_rich_message_draft = _patched("send_rich_message_draft")
    send_photo = _patched("send_photo")
    send_document = _patched("send_document")
    edit_message_text = _patched("edit_message_text")
    edit_message_caption = _patched("edit_message_caption")
    edit_message_reply_markup = _patched("edit_message_reply_markup")
    copy_message = _patched("copy_message")


class _Louder(logging.Filter):
    """richgram only whispers when a rich message fails. Those lines matter, so raise them."""

    def filter(self, record: logging.LogRecord) -> bool:
        text = record.getMessage()
        if "failed" not in text or "NOT_MODIFIED" in text:
            return False
        record.levelno, record.levelname = logging.WARNING, "WARNING"
        return True


def setup_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
                        datefmt="%H:%M:%S")
    for name in ("pyrogram", "wzgram", "httpx", "httpcore", "urllib3", "asyncio"):
        logging.getLogger(name).setLevel(logging.WARNING)
    # Sites occasionally serve odd encodings; bs4 replacing a character is not an error.
    logging.getLogger("bs4.dammit").setLevel(logging.ERROR)
    # wzgram drafts still pass the old rich_message arg; harmless noise, not our bug.
    logging.getLogger("pyrogram.methods.messages.send_rich_message_draft").setLevel(logging.ERROR)
    rich = logging.getLogger("richgram")
    rich.setLevel(logging.DEBUG)
    rich.addFilter(_Louder())
    # The cloned scrapers log every failed request with a page of traceback through loguru.
    from loguru import logger

    logger.remove()
    logger.add(lambda line: logging.getLogger("scraper").debug(line.rstrip()),
               level="WARNING", format="{name}: {message}", backtrace=False, diagnose=False)
    try:
        from . import webapp

        webapp.install_log_buffer()  # the dashboard's live log tail reads from here
    except Exception:
        pass


def make() -> Bot:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    return Bot(
        "manhua",
        api_id=config.API_ID,
        api_hash=config.API_HASH,
        bot_token=config.BOT_TOKEN,
        workdir=str(config.DATA_DIR),
        workers=32,
        parse_mode=ParseMode.HTML,
        sleep_threshold=10,  # surface flood waits fast: a silent 60s sleep inside a send feels like a hung bot
        max_concurrent_transmissions=config.transmissions(config.MEMORY_LIMIT),
        skip_updates=False,
    )


bot: Bot | None = None
