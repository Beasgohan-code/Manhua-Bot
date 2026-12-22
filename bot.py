"""Manhua Bot entry point: wiring Telegram, the database, the queue and the handlers."""

from __future__ import annotations

import asyncio
import logging
import sys

from wzgram import idle
from wzgram.enums import ChatType

import config
from manhua import app, db, engine, files, jobs, memguard, ownerlog, router, ui, watch
from manhua import restart as restarter
from manhua.handlers import admin, channels, posts, search, settings, start, tracks, downloads  # noqa: F401  (importing registers the handlers)  # noqa: F401

log = logging.getLogger("bot")


def _serve_port() -> None:
    """Hosts like Railway or Render want something listening on $PORT: see keep_alive.py."""
    try:
        import keep_alive

        keep_alive.keep_alive()
    except Exception:
        log.exception("keep-alive failed to start")


def wire(bot) -> None:
    """Every update goes through the router, or to the channel reader."""

    @bot.on_message()
    async def _message(client, message):
        if message.chat.type == ChatType.CHANNEL or message.from_user is None:
            await posts.on_post(client, message)
            return
        await router.on_message(client, message)

    @bot.on_callback_query()
    async def _button(client, query):
        await router.on_button(client, query)

    @bot.on_chat_member_updated()
    async def _member(client, update):
        await channels.on_member(client, update)

    @bot.on_message_generation_stopped()
    async def _stopped(client, stopped):
        await search.on_stop(client, stopped)

    @bot.on_inline_query()
    async def _inline(client, iq):
        await search.inline(client, iq)


async def amain(bot) -> None:
    """bot.run(coro) only runs the coroutine and does no client operations,
    so the client has to be started here (wzgram's documented pattern).
    The database opens at the same time as the Telegram connection."""
    opening = asyncio.ensure_future(db.open())
    try:
        async with bot:
            await opening
            await _run(bot)
    finally:
        if not opening.done():
            opening.cancel()


async def _run(bot) -> None:
    ui.emoji.load()
    wire(bot)

    restored = 0

    async def check_emoji() -> None:
        try:
            lost = await ui.emoji.verify(bot)
            if lost:
                log.warning("%s premium emoji IDs no longer exist; they are not used", len(lost))
        except Exception:
            log.exception("emoji check failed; continuing with the stored list")

    async def publish() -> None:
        try:
            await admin.publish_commands(bot)
        except Exception:
            log.exception("could not publish the command menu")

    # Independent Telegram calls: together instead of one after another.
    await asyncio.gather(check_emoji(), publish())

    restored = await jobs.start(bot)
    watch.start()
    log.info("ready: @%s, %s sites, %s engines%s", bot.me.username, len(engine.SITES),
             engine.engine_count(), f", {restored} queued jobs brought back" if restored else "")
    await ownerlog.startup(bot, restored)

    pending = restarter.take()
    if pending:
        try:
            await bot.edit_message_text(pending["chat"], pending["message_id"],
                                        "✅ Bot restarted and is back online.")
        except Exception:
            await ui.send(bot, pending["chat"], ui.head("✅ Restarted") + ui.note(
                "The bot restarted successfully and is back online."))

    if config.UPDATE_CHANNEL:
        try:
            await ui.send(bot, config.UPDATE_CHANNEL,
                          ui.head(f"✨ {bot.me.first_name} is alive") + ui.note(
                              "Manga, manhwa and manhua — search, download and follow new chapters here."),
                          ui.kb([ui.btn("Open the bot", url=f"https://t.me/{bot.me.username}", icon="🤖", color="blue")]))
        except Exception:
            log.exception("could not announce in the update channel")

    guardian = asyncio.create_task(ownerlog.watchdog(bot))
    guard = asyncio.create_task(memguard.watch(bot))
    await idle()
    guardian.cancel()
    guard.cancel()
    log.info("shutting down…")
    await ownerlog.offline(bot, "shutdown")
    try:
        await watch.stop()
        await jobs.stop()
        await files.close()
    finally:
        engine.stop()
        await db.close()


def main() -> None:
    app.setup_logging()
    missing = config.missing()
    if missing:
        log.error("missing settings: %s (see .env.example)", ", ".join(missing))
        sys.exit(1)
    bot = app.make()
    app.bot = bot
    if config.PORT:  # open the port first, so hosts see the service while the bot connects
        _serve_port()
    bot.run(amain(bot))


if __name__ == "__main__":
    main()
