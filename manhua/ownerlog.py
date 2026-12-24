"""Health logs for the owners: a report when the bot starts, a note when it
goes offline, and the same report every HEALTH_HOURS while it runs.

Everything goes only to the owner IDs (OWNER_ID), never to channels or users,
and can be switched off with HEALTH_LOGS=false. The very same page is what
the /health command shows.
"""

from __future__ import annotations

import asyncio
import logging
import platform
import time

import config

from . import db, engine, jobs, memguard, ui
from .text import duration

log = logging.getLogger("ownerlog")
STARTED = time.monotonic()


def _memory() -> str:
    rss = memguard.rss_mb()
    limit = config.MEMORY_LIMIT or 512
    if rss <= 0:
        return "—"
    return f"{rss:.0f} MB of {limit} MB ({rss * 100 // limit}%)"


async def report(bot, title: str) -> str:
    """The full health page as rich HTML: bot, database, sites, queue, memory."""
    me = getattr(bot, "me", None)
    rows = [
        ("🤖 Bot", f"@{me.username}" if me else "—"),
        ("⏱ Online for", duration(time.monotonic() - STARTED)),
        ("🐍 Python", platform.python_version()),
        ("💾 Memory", _memory()),
    ]
    try:
        counts = await db.stats()
        rows += [
            ("🗄 Database", f"✅ {sum(counts.values())} rows"),
            ("👥 Users", f"{counts.get('users', 0)} · {counts.get('premium', 0)} premium"),
            ("📌 Follows", str(counts.get("tracks", 0))),
            ("📥 Queued jobs", str(counts.get("tasks", 0))),
        ]
    except Exception as exc:
        rows.append(("🗄 Database", f"❌ {exc}"))
    rows.append(("🌐 Sites", f"{len(engine.SITES)} sites · {engine.engine_count()} engines"))
    try:
        down = [s for s in engine.SITES if engine.health.is_down(s)]
        rows.append(("🩺 Sources", f"✅ {len(engine.SITES) - len(down)} healthy · 🔴 {len(down)} down"))
    except Exception:
        pass
    fails = getattr(engine.health, "fails", {}) or {}
    if fails:
        rows.append(("⚠️ Site failures", f"{len(fails)}: {', '.join(sorted(fails)[:6])}"))
    else:
        rows.append(("⚠️ Site failures", "none recorded"))
    try:
        from . import anime, anime_watch, mode
        rows.append(("🎬 Anime", f"{len(anime.sources(adult=True))} sources · {len(await anime_watch.tracks())} auto"))
        rows.append(("🔀 Mode", mode.label()))
    except Exception:
        pass
    rows.append(("🔄 Running now", f"{len(jobs.running)} job(s)"))
    if config.PORT:
        rows.append(("🔋 Keep-alive port", str(config.PORT)))
    return ui.head(title) + ui.kv(rows)


async def _send_all(bot, text: str) -> None:
    if not config.HEALTH_LOGS:
        return
    for uid in config.OWNERS:
        try:
            await ui.send(bot, uid, text)
        except Exception:
            log.exception("health log to owner %s failed", uid)


async def notify(bot, text: str) -> None:
    """One-off alert to every owner (stalls and other warnings)."""
    await _send_all(bot, text)


async def startup(bot, restored: int = 0) -> None:
    """The 'alive and healthy' report owners get on every start."""
    text = await report(bot, "💚 Bot health — started")
    if restored:
        text += ui.note(f"📥 Brought back {restored} queued job(s) from before the restart.")
    await _send_all(bot, text)


async def offline(bot, reason: str = "shutdown") -> None:
    """The 'going offline' note, sent just before the process stops or replaces itself."""
    text = ui.head("👋 Bot going offline") + ui.kv([
        ("Reason", reason),
        ("Online for", duration(time.monotonic() - STARTED)),
        ("Running jobs", f"{len(jobs.running)} (they resume after the restart)"),
    ])
    await _send_all(bot, text)


async def watchdog(bot) -> None:
    """Re-send the health page every HEALTH_HOURS hours for as long as the bot runs."""
    while True:
        await asyncio.sleep(max(1, config.HEALTH_HOURS) * 3600)
        try:
            await _send_all(bot, await report(bot, "💚 Bot health — periodic"))
        except Exception:
            log.exception("periodic health report failed")
