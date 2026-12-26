"""Looks for new chapters, deletes timed posts, makes the daily backup and checks the sites."""

from __future__ import annotations

import asyncio
import datetime
import inspect
import io
import logging
import random
import time
from typing import Any

from wzgram.errors import RPCError

import config

from . import db, engine, jobs, memguard, ownerlog, prefs, ui
from .engine import Chapter, Manga, SourceError
from .text import cut, esc

log = logging.getLogger("watch")

DAY = 86400
AT_ONCE = 100  # chapters queued for one manga per check; the rest follows at the next one
_loops: list[asyncio.Task] = []
_busy: set = set()


# ------------------------------------------------------------------ where a track starts
def baseline(chapters: list[Chapter], start: float | None) -> tuple[float | None, list[str]]:
    """(floor, chapters to count as sent). ``start`` None: only new ones, 0: everything, n: from chapter n on."""
    numbers = [c.number for c in chapters if c.number is not None]
    if start is None:
        return (max(numbers) if numbers else None), [c.ident for c in chapters if c.number is None]
    if start <= 0:
        return None, []
    return round(start - 0.001, 3), [c.ident for c in chapters if c.number is None]


async def follow(uid: int, chat: int, manga: Manga, chapters: list[Chapter], start: float | None = None,
                 backups: list[Manga] | None = None, bot=None) -> tuple[dict, bool]:
    """Follow a manga for a chat. Returns the row and whether it is new."""
    floor, known = baseline(chapters, start)
    row, created = await db.add_track(
        user_id=uid, chat_id=chat, title=manga.title, source=manga.site, url=manga.url, manga=manga.dump(),
        backups=[m.dump() for m in backups or []], last_number=floor, opts={}, next_check=db.now(),
        paused=False, fails=0, error="", last_url="", checked=0)
    if created and known:
        await db.mark_sent(row["id"], known)
    if created and bot is not None:
        who = await db.user(uid)
        by = f"{esc(who.get('name') or '')} (<code>{uid}</code>)" if who.get("name") else f"<code>{uid}</code>"
        by += f" @{esc(who['username'])}" if who.get("username") else ""
        await ownerlog.event(bot, "🔔 New manga follow", [
            ("Manga", esc(manga.title)),
            ("Site", esc(engine.site_name(manga.site))),
            ("Source", esc(manga.url)),
            ("Chapters listed", str(len(chapters))),
            ("Posts to", "their DM" if chat == uid else f"<code>{chat}</code>"),
            ("Followed by", by)])
    return row, created


async def restart_at(row: dict, chapters: list[Chapter], start: float | None) -> None:
    """Move the starting point of a followed manga."""
    floor, known = baseline(chapters, start)
    await db.forget_sent(row["id"])
    if known:
        await db.mark_sent(row["id"], known)
    opts = {k: v for k, v in (row["opts"] or {}).items() if k not in ("retry", "latest")}
    await db.set_track(row["id"], last_number=floor, opts=opts, next_check=db.now())


# ------------------------------------------------------------------ finding new chapters
async def fresh(row: dict, chapters: list[Chapter]) -> list[Chapter]:
    """What this track has not posted yet, oldest first, each chapter once."""
    options = row["opts"] or {}
    done = await db.was_sent(row["id"]) | jobs.queued_idents(row["id"])
    retry, now, floor = options.get("retry") or {}, db.now(), row["last_number"]
    best: dict[str, Chapter] = {}
    for chapter in chapters:  # newest first; the first of several groups wins unless one is preferred
        if chapter.number is not None and floor is not None and chapter.number <= floor:
            continue
        if chapter.ident in done or (retry.get(chapter.ident) or [0, 0])[1] > now:
            continue
        chosen = best.get(chapter.ident)
        if chosen is None or (options.get("group") and chapter.group == options["group"]) \
                or (not options.get("group")
                    and engine.group_rank(chapter.group) < engine.group_rank(chosen.group)):
            best[chapter.ident] = chapter
    order = {c.url: i for i, c in enumerate(chapters)}
    return sorted(best.values(), key=lambda c: -order[c.url])


async def _good(row: dict, manga: Manga, chapters: list[Chapter]) -> int:
    new = (await fresh(row, chapters))[:AT_ONCE]
    pause = await prefs.check_every(row["user_id"])
    await db.set_track(row["id"], checked=db.now(), next_check=db.now() + pause + random.randint(0, 60),
                       fails=0, error="" if row["fails"] else row["error"])
    if new:
        backups = [Manga.load(m) for m in row["backups"] or []]
        await jobs.add(row["user_id"], row["chat_id"], manga, [[c] for c in new], backups, row["id"])
    return len(new)


async def _bad(row: dict, problem: str) -> int:
    """Try the backup sites; if they do not help either, wait longer before the next try."""
    fails = (row["fails"] or 0) + 1
    if fails > 1:
        for data in row["backups"] or []:
            try:
                manga, chapters = await engine.details(Manga.load(data), ttl=300)
            except SourceError:
                continue
            count = await _good({**row, "fails": 0}, manga, chapters)
            await db.set_track(row["id"], fails=fails, error=f"{problem}, using {engine.site_name(manga.site)}"[:200])
            return count
    pause = await prefs.check_every(row["user_id"])
    await db.set_track(row["id"], checked=db.now(), fails=fails, error=problem[:200],
                       next_check=db.now() + min(DAY, pause * 2 ** min(fails - 1, 10)))
    if fails == 8 and jobs.bot is not None:
        site = engine.SITES[row["source"]].name if row["source"] in engine.SITES else row["source"]
        try:
            await ui.send(jobs.bot, row["user_id"], ui.head(f"⚠️ {esc(cut(row['title'], 80))}") + ui.note(
                f"{esc(site)} has not worked for more than two days ({esc(cut(problem, 160))}). "
                "Choose a backup site and new chapters keep coming."),
                ui.kb([ui.btn("Choose backup sites", f"tb:{row['id']}", "🌐", "blue")]))
        except RPCError:
            pass
    return 0


async def check(rows: list[dict], progress=None) -> dict[int, Any]:
    """Look at the sites of these tracks. {track id: number of new chapters, or the problem as text}"""
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        if row["id"] not in _busy:
            groups.setdefault((row["source"], row["url"]), []).append(row)
    out: dict[int, Any] = {}
    total = sum(len(group) for group in groups.values())
    done = 0
    gate = asyncio.Semaphore(1 if memguard.tight() else config.clamp_watch(config.MEMORY_LIMIT))

    async def one(same: list[dict]) -> None:
        nonlocal done
        async with gate:
            _busy.update(row["id"] for row in same)
            try:
                manga, chapters = await engine.details(Manga.load(same[0]["manga"]), ttl=120)
                for row in same:
                    out[row["id"]] = await _good(row, manga, chapters)
            except SourceError as exc:
                for row in same:
                    out[row["id"]] = await _bad(row, str(exc)) or str(exc)
            except Exception:
                log.exception("check of %s failed", same[0]["title"])
                for row in same:
                    await db.set_track(row["id"], next_check=db.now() + 1800)
            finally:
                _busy.difference_update(row["id"] for row in same)
                if progress:
                    done += len(same)
                    try:
                        res = progress(done, total)
                        if inspect.isawaitable(res):
                            await res
                    except Exception:
                        pass  # progress reporting must never break a check

    await asyncio.gather(*(one(same) for same in groups.values()))
    return out


async def _watching(rows: list[dict]) -> list[dict]:
    """Leave out users who switched monitoring off or are banned."""
    out = []
    for row in rows:
        user = await db.user(row["user_id"])
        if user["banned"] or user["settings"].get("watch") is False:
            await db.set_track(row["id"], next_check=db.now() + 3600)
        else:
            out.append(row)
    return out


async def _chapters() -> None:
    while True:
        try:
            rows = await _watching(await db.due_tracks())
            if rows:
                found = await check(rows)
                count = sum(v for v in found.values() if isinstance(v, int))
                if count:
                    log.info("%s new chapters in %s manga", count, len(found))
        except Exception:
            log.exception("the update check failed")
        await asyncio.sleep(20)


# ------------------------------------------------------------------ housekeeping
async def _timed() -> None:
    while True:
        try:
            for row in await db.due_deletes():
                try:
                    await jobs.bot.delete_messages(row["chat_id"], row["message_id"])
                except RPCError as exc:
                    log.info("timed deletion in %s: %s", row["chat_id"], exc)
                await db.done_delete(row["chat_id"], row["message_id"])
        except Exception:
            log.exception("timed deletion failed")
        await asyncio.sleep(20)


async def backup(chat) -> int:
    """Send the database as a file. Returns its size."""
    blob = await db.dump()
    file = io.BytesIO(blob)
    file.name = f"manhua-backup-{datetime.datetime.now():%Y-%m-%d-%H%M}.json.gz"
    await jobs.bot.send_document(chat, file, caption="Backup of the bot. Send it back with /import to restore it.")
    return len(blob)


def _sweep() -> None:
    folder = config.DATA_DIR / "covers"
    if folder.exists():
        for path in folder.iterdir():
            if time.time() - path.stat().st_mtime > 7 * DAY:
                path.unlink(missing_ok=True)


async def _daily() -> None:
    await asyncio.sleep(90)
    while True:
        try:
            if db.now() - (db.get("checked") or 0) > DAY:
                results = await engine.check_all()
                log.info("%s of %s sites work", sum(r[1] for r in results), len(results))
            if config.LOG_CHAT and db.now() - (db.get("backup_at") or 0) > DAY:
                await backup(config.LOG_CHAT)
                await db.put("backup_at", db.now())
            await db.tidy()
            await asyncio.to_thread(_sweep)
        except Exception:
            log.exception("the daily work failed")
        await asyncio.sleep(1800)


def start() -> None:
    _loops[:] = [asyncio.create_task(loop()) for loop in (_chapters, _timed, _daily)]


async def stop() -> None:
    for task in _loops:
        task.cancel()
    await asyncio.gather(*_loops, return_exceptions=True)
    _loops.clear()
