"""Memory watchdog: keeps the bot inside the host's RAM limit (Render free = 512 MB).

Soft pressure (68% of the limit): free what Python is holding, hand memory back
to the OS, and pause starting new page downloads until things calm down.
Readings count this process *plus* its child processes (ffmpeg, aria2c,
yt-dlp subprocesses and friends): the host limit applies to the whole
container, and a 250 MB ffmpeg next to a calm 120 MB bot is how a 512 MB
box actually dies. Downloads only resume once usage falls under RESUME
(52%), so the pause does not flap on and off around the soft line. A hard
restart is allowed at most once per RESTART_COOLDOWN: if the same heavy
job is what spikes memory, restarting just re-runs it into the same wall,
so the bot then stays paused (but online) instead of bouncing.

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
import pathlib
import time

import config

from . import ui

log = logging.getLogger("memguard")
SOFT = 0.68
HARD = 0.92
RESUME = 0.52  # downloads stay paused until usage drops under this (hysteresis)
RESTART_COOLDOWN = 1800  # at most one watchdog restart per 30 minutes (persisted in the DB)
HARD_READS = 3  # readings 20s apart: a minute of sustained pressure means restart
INTERVAL = 10
pressure = asyncio.Event()  # cleared while memory is tight; page downloads wait in room()
pressure.set()
_share = 0.0  # share of the limit at the last watchdog reading (0..1); 0 = unknown
_peak_share = 0.0  # worst share seen since boot: 'did we nearly die?' without watching live
_last_rss = 0.0
_last_child = 0.0
_last_used = 0.0
_soft_hits = _hard_hits = _sheds = _restarts = 0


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


def cgroup_used_mb() -> float:
    """RAM the whole container is charged right now (cgroup v2/v1), 0 if unknown.

    Informational only: on cgroup v2 this includes reclaimable page cache,
    so it must not drive the pause/restart decisions by itself.
    """
    for path in ("/sys/fs/cgroup/memory.current", "/sys/fs/cgroup/memory/memory.usage_in_bytes"):
        try:
            raw = int(pathlib.Path(path).read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            continue
        if 0 < raw < (1 << 62):  # skip the v1 "unlimited" sentinel
            return raw / 1024 / 1024
    return 0.0


def child_rss_mb() -> float:
    """RAM used by this process's descendants (ffmpeg/aria2c/media tools), in MB."""
    me = os.getpid()
    try:  # Linux: one /proc sweep, then walk the parent chain down from us
        kids: dict[int, list[int]] = {}
        rss: dict[int, float] = {}
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            pid = int(name)
            try:
                fields: dict[str, str] = {}
                with open(f"/proc/{pid}/status", encoding="utf-8") as fh:
                    for line in fh:
                        if line.startswith(("VmRSS:", "PPid:")):
                            key, _, value = line.partition(":")
                            fields[key] = value.strip()
                rss[pid] = int(fields.get("VmRSS", "0 0").split()[0]) / 1024
                kids.setdefault(int(fields.get("PPid", "0").split()[0]), []).append(pid)
            except (OSError, ValueError, IndexError):
                continue
        total, frontier = 0.0, list(kids.get(me, []))
        seen: set[int] = set()
        while frontier:
            pid = frontier.pop()
            if pid in seen:
                continue
            seen.add(pid)
            total += rss.get(pid, 0.0)
            frontier.extend(kids.get(pid, []))
        return total
    except Exception:
        pass
    try:
        import psutil

        return sum(c.memory_info().rss for c in psutil.Process(me).children(recursive=True)) / 1_000_000
    except Exception:
        return 0.0


def used_mb() -> float:
    """This process plus its children: what the host limit actually charges us."""
    return rss_mb() + child_rss_mb()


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


def share() -> float:
    """Share of the memory limit used at the last watchdog reading (0..1)."""
    return _share


def tight() -> bool:
    """True when the last reading was at/over the soft threshold (no fresh reading)."""
    return _share >= SOFT


def stats() -> dict:
    """Watchdog counters for the dashboard: readings, sheds, restarts, current pause."""
    return {"rss_mb": round(_last_rss, 1), "child_mb": round(_last_child, 1),
            "used_mb": round(_last_used, 1), "cgroup_mb": round(cgroup_used_mb(), 1),
            "share": round(_share, 3), "peak_share": round(_peak_share, 3),
            "soft": _soft_hits, "hard": _hard_hits, "sheds": _sheds,
            "restarts": _restarts, "paused": not pressure.is_set()}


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


def scratch_cleanup(max_age_h: float = 1.0) -> int:
    """Delete orphaned per-task work folders under DATA_DIR/tmp (AnimeDL-style scratch guard).

    Folders of waiting/running tasks are never touched; anything else older
    than max_age_h is a leftover from a crash or a finished job. Returns how
    many folders were removed.
    """
    import shutil

    root = config.DATA_DIR / "tmp"
    if not root.is_dir():
        return 0
    active: set[str] = set()
    try:
        from . import jobs

        active = {str(t.id) for t in jobs.waiting} | {str(tid) for tid in jobs.running}
    except Exception:
        pass
    removed = 0
    cutoff = time.time() - max_age_h * 3600
    try:
        children = list(root.iterdir())
    except OSError:
        return 0
    for child in children:
        if child.name in active or not child.is_dir():
            continue
        try:
            if child.stat().st_mtime < cutoff:
                shutil.rmtree(child, ignore_errors=True)
                removed += 1
        except OSError:
            continue
    if removed:
        log.info("memory guard: cleared %s stale scratch folder(s)", removed)
    return removed


def _shed() -> None:
    """Soft-pressure shedding: drop cached images and stale scratch, then trim."""
    global _sheds
    _sheds += 1
    try:
        from . import files

        files._marks.clear()
    except Exception:
        pass
    try:
        scratch_cleanup()
    except Exception:
        pass


async def room() -> None:
    """Wait until memory is not tight. Called before downloading a page."""
    if pressure.is_set():
        return
    waited = 0
    announced = False
    while waited < 600:  # up to 10 min, then carry on rather than stall forever
        if pressure.is_set() or assess(used_mb(), config.MEMORY_LIMIT) == "ok":
            return
        await asyncio.sleep(2)
        waited += 2
        if waited == 120 and not announced:
            announced = True
            log.warning("memory still tight after 2 min — new page downloads paused")


def wait_room_sync(timeout: float = 600) -> None:
    """Blocking room() for worker threads about to spawn a heavy child process.

    Anime downloads run in threads (asyncio.to_thread) and cannot await the
    async room(); this polls a fresh used_mb() reading (self + children)
    instead, so a new ffmpeg/aria2/yt-dlp never starts while memory is tight.
    """
    waited = 0.0
    while waited < timeout and assess(used_mb(), config.MEMORY_LIMIT) != "ok":
        time.sleep(2)
        waited += 2


async def _tell(bot, text: str) -> None:
    for uid in config.OWNERS:
        try:
            await ui.send(bot, uid, text)
        except Exception:
            log.debug("memory note to owner %s failed", uid, exc_info=True)


def _restart() -> None:
    """Exit now; the host restarts the bot and queued jobs come back from the database."""
    global _restarts
    _restarts += 1
    log.warning("memory watchdog: restarting before the limit")
    try:  # leave a marker so the crash-loop guard knows which job was running
        from . import jobs
        jobs.record_crash_now()
    except Exception:
        pass
    os._exit(70)


async def tick(bot, state: dict) -> str:
    """One watchdog reading. Returns what it did: ok / soft / hard."""
    global _share, _peak_share, _soft_hits, _hard_hits, _last_rss, _last_child, _last_used
    rss = rss_mb()
    child = child_rss_mb()
    used = rss + child
    _last_rss, _last_child, _last_used = rss, child, used
    _share = used / config.MEMORY_LIMIT if used > 0 and config.MEMORY_LIMIT > 0 else 0.0
    _peak_share = max(_peak_share, _share)
    stage = assess(used, config.MEMORY_LIMIT)
    if stage == "ok":
        state["hard"] = 0
        # Hysteresis: once paused, stay paused until usage is well clear, so
        # page downloads do not flap on/off around the soft line.
        if _share <= RESUME or pressure.is_set():
            pressure.set()
        return stage
    _trim()
    _shed()
    pressure.clear()
    if stage == "soft":
        _soft_hits += 1
        state["hard"] = 0
        now = time.monotonic()
        told = state.get("told")
        if told is None or now - told > 3600:  # at most one note an hour
            state["told"] = now
            log.warning("memory soft pressure: %.0f of %s MB (bot %.0f + children %.0f)", used, config.MEMORY_LIMIT, rss, child)
            await _tell(bot, ui.head("🧠 Memory is tight") + ui.note(
                f"Using {used:.0f} of {config.MEMORY_LIMIT} MB (bot {rss:.0f} + download tools {child:.0f}). "
                "I freed memory and paused new downloads; they continue as it calms down."))
        return stage
    _hard_hits += 1
    state["hard"] = state.get("hard", 0) + 1
    log.warning("memory hard pressure (%s/%s): %.0f of %s MB (bot %.0f + children %.0f)",
                state["hard"], HARD_READS, used, config.MEMORY_LIMIT, rss, child)
    if state["hard"] >= HARD_READS:
        if await _restart_due(state):
            await _tell(bot, ui.head("🧠 Memory limit — restarting") + ui.note(
                f"Using {used:.0f} of {config.MEMORY_LIMIT} MB for over a minute. Restarting now so "
                "the host does not kill the bot mid-download; queued jobs resume after the restart."))
            _restart()
        else:  # restarting again already proved useless: stay paused, stay online
            state["hard"] = 0
            now = time.monotonic()
            told = state.get("held")
            if told is None or now - told > RESTART_COOLDOWN:
                state["held"] = now
                log.warning("memory hard pressure persists; restart held (cooldown) — staying paused")
                await _tell(bot, ui.head("🧠 Memory is tight — holding, not restarting") + ui.note(
                    f"Using {used:.0f} of {config.MEMORY_LIMIT} MB. I am NOT restarting this time: "
                    "restarting in a loop helps nobody, so new downloads stay paused until memory "
                    "calms down. The bot stays online — search and the webapp still work."))
    return stage


async def _restart_due(state: dict) -> bool:
    """True when a watchdog restart is allowed (at most one per cooldown).

    The last restart time is kept in the database, so the cooldown survives
    the restart itself. Without a database to ask, fall back to restarting.
    """
    try:
        from . import db

        last = state.get("restart_at")
        if last is None:
            last = float(await db.get("memguard_restart_at") or 0)
        now = float(db.now())
    except Exception:
        return True
    state["restart_at"] = float(last or 0)
    if now - (last or 0) < RESTART_COOLDOWN:
        return False
    state["restart_at"] = now
    try:
        await db.put("memguard_restart_at", now)
    except Exception:
        pass
    return True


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
        await asyncio.sleep(INTERVAL if pressure.is_set() else 5)  # poll faster while paused
