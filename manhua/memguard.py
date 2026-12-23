"""Memory watchdog: keeps the bot inside the host's RAM limit (Render free = 512 MB).

Soft pressure (75% of the limit): free what Python is holding, hand memory back
to the OS, and pause starting new page downloads until things calm down.
Hard pressure (92%, three readings in a row): tell the owners and restart the
process — the host brings it straight back, queued jobs are restored from the
database, and a fresh process has its whole budget again. That beats dying
mid-download when the cgroup limit hits out of nowhere.

Switch off with MEMORY_WATCHDOG=false; the limit is MEMORY_LIMIT_MB (0 = auto).
"""

from __future__ import annotations

import asyncio
import gc
import logging
import os
import time

import config

from . import ui

log = logging.getLogger("memguard")
SOFT = 0.75
HARD = 0.92
HARD_READS = 3  # readings 20s apart: a minute of sustained pressure means restart
INTERVAL = 20
pressure = asyncio.Event()  # cleared while memory is tight; page downloads wait in room()
pressure.set()


def rss_mb() -> float:
    """How much RAM this process uses right now, in MB (0 when unknown)."""
    try:  # Linux (Render/Docker): current resident set
        with open("/proc/self/status", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except (OSError, ValueError):
        pass
    try:
        import psutil

        return psutil.Process().memory_info().rss / 1_000_000
    except Exception:
        return 0.0


def assess(rss: float, limit: float) -> str:
    """ok / soft / hard for a memory reading against the limit."""
    if limit <= 0 or rss <= 0:
        return "ok"
    share = rss / limit
    if share >= HARD:
        return "hard"
    if share >= SOFT:
        return "soft"
    return "ok"


def trim() -> None:
    """Drop Python's cached objects and give free pages back to the OS."""
    try:
        gc.collect()
        import ctypes

        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


def _trim() -> None:
    trim()


async def room() -> None:
    """Wait until memory is not tight. Called before downloading a page."""
    if pressure.is_set():
        return
    for _ in range(90):  # up to ~90s, then carry on rather than stall forever
        if pressure.is_set() or assess(rss_mb(), config.MEMORY_LIMIT) == "ok":
            return
        await asyncio.sleep(1)


async def _tell(bot, text: str) -> None:
    for uid in config.OWNERS:
        try:
            await ui.send(bot, uid, text)
        except Exception:
            log.debug("memory note to owner %s failed", uid, exc_info=True)


def _restart() -> None:
    """Exit now; the host restarts the bot and queued jobs come back from the database."""
    log.warning("memory watchdog: restarting before the limit")
    try:  # leave a marker so the crash-loop guard knows which job was running
        from . import jobs
        jobs.record_crash_now()
    except Exception:
        pass
    os._exit(70)


async def tick(bot, state: dict) -> str:
    """One watchdog reading. Returns what it did: ok / soft / hard."""
    rss = rss_mb()
    stage = assess(rss, config.MEMORY_LIMIT)
    if stage == "ok":
        state["hard"] = 0
        pressure.set()
        return stage
    _trim()
    pressure.clear()
    if stage == "soft":
        state["hard"] = 0
        now = time.monotonic()
        told = state.get("told")
        if told is None or now - told > 3600:  # at most one note an hour
            state["told"] = now
            log.warning("memory soft pressure: %.0f of %s MB", rss, config.MEMORY_LIMIT)
            await _tell(bot, ui.head("🧠 Memory is tight") + ui.note(
                f"Using {rss:.0f} of {config.MEMORY_LIMIT} MB. I freed memory and paused new "
                "page downloads; they continue as it calms down."))
        return stage
    state["hard"] = state.get("hard", 0) + 1
    log.warning("memory hard pressure (%s/%s): %.0f of %s MB",
                state["hard"], HARD_READS, rss, config.MEMORY_LIMIT)
    if state["hard"] >= HARD_READS:
        await _tell(bot, ui.head("🧠 Memory limit — restarting") + ui.note(
            f"Using {rss:.0f} of {config.MEMORY_LIMIT} MB for over a minute. Restarting now so "
            "the host does not kill the bot mid-download; queued jobs resume after the restart."))
        _restart()
    return stage


async def watch(bot) -> None:
    """Check memory every INTERVAL seconds for as long as the bot runs."""
    if not config.MEMORY_WATCHDOG:
        log.info("memory watchdog is off (MEMORY_WATCHDOG=false)")
        return
    log.info("memory watchdog on: limit %s MB, soft %.0f%%, hard %.0f%%",
             config.MEMORY_LIMIT, SOFT * 100, HARD * 100)
    state: dict = {}
    while True:
        try:
            await tick(bot, state)
        except Exception:
            log.exception("memory watchdog tick failed")
        await asyncio.sleep(INTERVAL)
