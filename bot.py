"""Manhua Bot entry point: wiring Telegram, the database, the queue and the handlers."""

from __future__ import annotations

import asyncio
import logging
import sys
import time

from cbgram import idle
from cbgram.enums import ChatType
from cbgram.errors import FloodWait, RPCError

import config
from manhua import anime_sites, anime_watch, app, db, engine, files, jobs, memguard, ownerlog, router, ui, watch
from manhua import restart as restarter
from manhua.handlers import admin, anime, channels, posts, search, settings, start, system, tracks, downloads  # noqa: F401  (importing registers the handlers)  # noqa: F401

log = logging.getLogger("bot")


def _announce_problem(exc: Exception) -> str:
    """One-line explanation when the start post cannot be delivered."""
    text = f"{getattr(exc, 'error_message', '')} {exc}"
    if "CHAT_WRITE_FORBIDDEN" in text or "403" in text:
        return ("the bot cannot post there (make the bot an admin in that channel "
                "with permission to post, or set UPDATE_CHANNEL=off)")
    return str(exc)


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
    so the client has to be started here (cbgram's documented pattern).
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
    try:
        from manhua import webapp

        webapp.bind(asyncio.get_running_loop(), bot)
    except Exception:
        log.debug("web dashboard bind failed", exc_info=True)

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
    try:
        await anime.load_health()
    except Exception:
        log.debug("anime health load failed", exc_info=True)
    await anime_watch.start(bot)
    try:
        import keep_alive

        keep_alive.set_selftest({
            "sites_loaded": len(engine.SITES),
            "engines_loaded": engine.engine_count(),
            "db_ready": True,
            "restored_jobs": restored,
            "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        })
        keep_alive.set_ready(True)
    except Exception:
        log.debug("keep-alive ready hook failed", exc_info=True)
    log.info("ready: @%s, %s sites, %s engines, %s anime sites%s", bot.me.username, len(engine.SITES),
             engine.engine_count(), len(anime_sites.SITES),
             f", {restored} queued jobs brought back" if restored else "")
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
            sent = await ui.send(bot, config.UPDATE_CHANNEL,
                                 ui.head(f"✨ {bot.me.first_name} is alive") + ui.note(
                                     "Manga, manhwa and anime — search, download and follow new chapters here."),
                                 ui.kb([ui.btn("Open the bot", url=f"https://t.me/{bot.me.username}", icon="🤖", color="blue")]))
            if sent is None:
                log.warning("could not announce in the update channel %s: send returned nothing",
                            config.UPDATE_CHANNEL)
        except RPCError as exc:
            log.warning("could not announce in the update channel %s: %s",
                        config.UPDATE_CHANNEL, _announce_problem(exc))
        except Exception:
            log.warning("could not announce in the update channel", exc_info=True)

    guardian = asyncio.create_task(ownerlog.watchdog(bot))
    guard = asyncio.create_task(memguard.watch(bot))
    async def _beat() -> None:
        try:
            import keep_alive
            while True:
                keep_alive.beat({"database": True})
                await asyncio.sleep(15)
        except Exception:
            log.debug("keep-alive beat failed", exc_info=True)
    beating = asyncio.create_task(_beat())
    await idle()
    beating.cancel()
    guardian.cancel()
    guard.cancel()
    log.info("shutting down…")
    try:
        import keep_alive

        keep_alive.set_ready(False)
    except Exception:
        pass
    await ownerlog.offline(bot, "shutdown")
    try:
        await anime_watch.stop()
        await watch.stop()
        await jobs.stop()
        await files.close()
    finally:
        engine.stop()
        await db.close()


def _flood_sleep(exc: BaseException) -> float:
    """How long to wait out a Telegram flood limit, plus a margin."""
    seconds = float(getattr(exc, "value", 0) or 0)
    return max(30.0, seconds + 10.0)


def _flood_path():
    return config.DATA_DIR / "flood_until.json"


def _saved_flood() -> float:
    """Seconds left of a Telegram flood limit saved by a previous process, if any."""
    import json

    try:
        data = json.loads(_flood_path().read_text(encoding="utf-8"))
        return max(0.0, float(data.get("until", 0)) - time.time())
    except (OSError, ValueError, TypeError):
        return 0.0


def _save_flood(seconds: float) -> None:
    import json

    try:
        path = _flood_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"until": time.time() + seconds}), encoding="utf-8")
    except OSError:
        pass


def _clear_flood() -> None:
    try:
        _flood_path().unlink()
    except OSError:
        pass


def _run_guarded(start_once, sleep=time.sleep) -> None:
    """Run the bot. If Telegram flood-limits the sign-in (it does when a host keeps
    restarting the service), wait as long as it asks and try again with a fresh
    client instead of dying — a crash-restart loop only raises the limit further.
    The wait is saved on disk so a host restart does not hammer Telegram again."""
    while True:
        left = _saved_flood()
        if left > 0:
            log.warning("Telegram flood limit still active; waiting %.0f seconds before signing in", left)
            sleep(left)
        _clear_flood()
        try:
            start_once()
            return
        except FloodWait as exc:
            wait = _flood_sleep(exc)
            _save_flood(wait)
            log.warning("Telegram flood limit reached while signing in; waiting %.0f seconds, "
                        "then starting again", wait)
            sleep(wait)
            _clear_flood()


def _start_once() -> None:
    bot = app.make()
    app.bot = bot
    bot.run(amain(bot))


def main() -> None:
    app.setup_logging()
    missing = config.missing()
    if missing:
        log.error("missing settings: %s (see .env.example)", ", ".join(missing))
        sys.exit(1)
    if config.PORT:  # open the port first, so hosts see the service while the bot connects
        _serve_port()
    _run_guarded(_start_once)


if __name__ == "__main__":
    main()
