"""The /sys system dashboard: disk, RAM, CPU, bot process, network, performance."""

from __future__ import annotations

import asyncio
import time

from .. import db, engine, jobs, sysinfo, ui
from ..router import ADMIN, button, command


async def _ping(bot) -> int | None:
    """Round-trip time to Telegram in ms, when the client supports it."""
    getter = getattr(bot, "get_me", None)
    if getter is None:
        return None
    started = time.monotonic()
    try:
        await asyncio.wait_for(getter(), timeout=5)
        return int((time.monotonic() - started) * 1000)
    except Exception:
        return None


async def _page(bot, target) -> tuple[str, object]:
    info = await asyncio.to_thread(sysinfo.collect)
    ping_ms = await _ping(bot)
    try:
        counts = await db.stats()
        users = counts.get("users", 0)
    except Exception:
        users = 0
    sections = sysinfo.render(info, ping_ms=ping_ms, sites=len(engine.SITES), engines=engine.engine_count(),
                              running=len(jobs.running), queued=len(jobs.waiting), users=users)
    text = ui.head("🖥️ System Statistics Dashboard", 2)
    for title, rows in sections:
        text += ui.details(title, ui.kv(rows), opened=True)
    return text, ui.kb([ui.btn("Refresh", "sys", "🔄", "blue"), ui.btn("Admin", "stats", "🔧"),
                        ui.btn("Home", "home", "🏠")])


@command("sys", "system", "sysinfo", about="Full system dashboard: disk, RAM, CPU, network", level=ADMIN, section="Admin")
@button("sys", level=ADMIN)
async def sys_page(bot, target, *_):
    text, markup = await _page(bot, target)
    await ui.show(bot, target, text, markup)
