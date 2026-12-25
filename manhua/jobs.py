"""The download queue: from a chapter on a site to a file in a chat.

Jobs are stored in the database, so a restart does not lose them. Premium users go first,
users take turns, and files arrive in the order they were asked for even when several are
prepared at the same time.
"""

from __future__ import annotations

import asyncio
import datetime
import logging
import re
import secrets
import shutil
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from wzgram.errors import (
    ChannelInvalid,
    ChannelPrivate,
    ChatAdminRequired,
    ChatWriteForbidden,
    FileReferenceEmpty,
    FileReferenceExpired,
    FileReferenceInvalid,
    FloodWait,
    InputUserDeactivated,
    MessageNotModified,
    PeerIdInvalid,
    RPCError,
    UserIsBlocked,
)
from wzgram.types import InlineKeyboardMarkup, Message

import config

from . import db, engine, files, memguard, prefs, ui
from .engine import Chapter, Manga, SourceError
from .text import (
    DEFAULT_CAPTION,
    cut,
    DEFAULT_NAME,
    DEFAULT_UPDATE,
    digest,
    duration,
    esc,
    file_name,
    fill,
    norm_title,
    num,
    num_range,
    size_text,
    strip_tags,
)

log = logging.getLogger("jobs")

MAX_FILE = 1990 * 1024 * 1024
GONE = (UserIsBlocked, InputUserDeactivated, PeerIdInvalid)
NO_ACCESS = (ChatWriteForbidden, ChatAdminRequired, ChannelPrivate, ChannelInvalid)
OLD_FILE = (FileReferenceExpired, FileReferenceInvalid, FileReferenceEmpty)
STEPS = {"wait": "In the queue", "find": "Reading the chapter", "load": "Downloading pages",
         "build": "Making the file", "send": "Uploading"}


class JobError(Exception):
    """Why a job failed, in words for the user."""


# ------------------------------------------------------------------ records
@dataclass
class Batch:
    """What the user asked for with one press: one status message, many files."""

    id: str
    uid: int
    title: str
    total: int
    note: tuple[int, int] | None = None  # chat and message of the status
    done: int = 0
    size: int = 0
    failed: list[tuple[str, str, dict]] = field(default_factory=list)
    hints: list[str] = field(default_factory=list)
    stopped: int = 0
    started: float = field(default_factory=time.monotonic)
    shown: str = ""

    @property
    def over(self) -> bool:
        return self.done + len(self.failed) + self.stopped >= self.total

    def dump(self) -> dict:
        return {"id": self.id, "title": self.title, "total": self.total, "note": self.note}


@dataclass
class Task:
    id: int
    uid: int
    chat: int
    prio: int
    manga: Manga
    chapters: list[Chapter]
    backups: list[Manga]
    track: int
    batch: str
    step: str = "wait"
    done: int = 0
    total: int = 0
    started: float = 0.0  # when the current step began (queue ETA)
    touched: float = 0.0  # last sign of progress (stall watchdog)
    stalled: bool = False  # owners already warned about this stall
    jump: bool = False  # ⬆ Front: the user pushed this job to the front of the queue
    finished: asyncio.Event = field(default_factory=asyncio.Event)
    job: asyncio.Task | None = None
    cancelled: bool = False

    @property
    def lane(self) -> tuple[int, bool]:
        """Automatic posts never hold up what the user asks for by hand."""
        return self.uid, bool(self.track)

    @property
    def flow(self) -> tuple[int, int, str]:
        return self.uid, self.chat, norm_title(self.manga.title)

    @property
    def ident(self) -> str:
        return ",".join(c.ident for c in self.chapters)

    @property
    def label(self) -> str:
        if len(self.chapters) == 1:
            return self.chapters[0].label
        return f"Ch {num_range([c.number for c in self.chapters])}"

    def payload(self, batch: Batch) -> dict:
        return {"manga": self.manga.dump(), "chapters": [c.dump() for c in self.chapters],
                "backups": [m.dump() for m in self.backups], "batch": batch.dump()}


@dataclass
class Run:
    """Chapters of one manga that arrived in a channel together."""

    uid: int
    chat: int
    manga: Manga
    track: int
    numbers: list[float | None] = field(default_factory=list)
    titles: list[str] = field(default_factory=list)
    link: str = ""
    by_hand: bool = False  # the poster added their own extras


bot: Any = None
waiting: list[Task] = []
running: dict[int, Task] = {}
batches: dict[str, Batch] = {}
runs: dict[tuple[int, int, str], Run] = {}
own_posts: dict[tuple[int, int], float] = {}
_served: dict[tuple[int, bool], float] = {}
_durations: list[float] = []  # seconds recent jobs took (queue ETA estimate)
_wake: asyncio.Condition | None = None
_loops: list[asyncio.Task] = []
_closing = False
_grace_until = 0.0
_active_marker: dict | None = None


# ------------------------------------------------------------------ queue
async def add(uid: int, chat: int, manga: Manga, groups: Sequence[Sequence[Chapter]],
              backups: Sequence[Manga] = (), track: int = 0, note: tuple[int, int] | None = None) -> Batch:
    """Queue one file per group of chapters. What is already queued for this chat is left out."""
    here = {(t.chat, t.manga.url, t.ident) for t in [*waiting, *running.values()]}
    batch = Batch(secrets.token_hex(5), uid, manga.title, 0, note)
    prio = 1 if await prefs.is_premium(uid) else 0
    fresh = []
    for group in groups:
        task = Task(0, uid, chat, prio, manga, list(group), list(backups)[:5], track, batch.id)
        if group and (chat, manga.url, task.ident) not in here:
            fresh.append(task)
    batch.total = len(fresh)
    if not fresh:
        return batch
    batches[batch.id] = batch
    for task in fresh:
        task.id = await db.add_task(user_id=uid, chat_id=chat, track_id=track, ident=task.ident[:200],
                                    prio=prio, payload=task.payload(batch))
        waiting.append(task)
    await wake()
    return batch


async def _wait_room() -> None:
    """While memory is tight, hold the picked job instead of starting it.

    The job stays in the running set (step "wait"), so nothing is lost and
    the queue stays honest; up to an hour of holding, then it starts anyway
    rather than wedging the worker forever on a stuck reading.
    """
    waited = 0
    while not memguard.pressure.is_set() and waited < 3600:
        await asyncio.sleep(2)
        waited += 2


async def wake() -> None:
    if _wake is not None:
        async with _wake:
            _wake.notify_all()


def _pick() -> Task | None:
    """The next job: premium first, then whoever waited longest, one lane per user."""
    busy: dict[tuple[int, bool], int] = {}
    for task in running.values():
        busy[task.lane] = busy.get(task.lane, 0) + 1
    first: dict[tuple[int, bool], Task] = {}
    for task in waiting:
        current = first.get(task.lane)
        if current is None or (task.jump and not current.jump):
            first[task.lane] = task  # a ⬆ Front job leads its lane
    free = [t for lane, t in first.items()
            if busy.get(lane, 0) < (config.PREMIUM_LANES if t.prio else config.FREE_LANES)]
    if not free:
        return None
    task = min(free, key=lambda t: (-int(t.jump), -t.prio, _served.get(t.lane, 0.0), t.id))
    waiting.remove(task)
    running[task.id] = task
    _served[task.lane] = time.monotonic()
    return task


def ahead(task: Task) -> int:
    return sum(1 for t in waiting if (t.prio, -t.id) > (task.prio, -task.id)) + len(running)


def of_user(uid: int) -> list[Task]:
    return sorted([t for t in [*running.values(), *waiting] if t.uid == uid],
                  key=lambda t: (t.id not in running,
                                 0 if (t.jump and t.id not in running) else 1, t.id))


async def boost(*tasks: Task) -> int:
    """Push waiting jobs to the front of the queue (the ⬆ Front button)."""
    count = 0
    for task in tasks:
        if task in waiting and not task.jump:
            task.jump = True
            count += 1
    if count:
        await wake()
    return count


def eta_seconds(task: Task) -> int:
    """Rough wait for a queued job, from how long recent jobs took (0 = unknown)."""
    if task.id in running or not _durations:
        return 0
    average = sum(_durations) / len(_durations)
    return int(ahead(task) * average / max(1, config.WORKERS))


def queued_idents(track: int) -> set:
    return {ident for t in [*waiting, *running.values()] if t.track == track for ident in t.ident.split(",")}


async def cancel(*tasks: Task) -> int:
    """Take jobs out of the queue. A running one stops at once."""
    count = 0
    for task in tasks:
        if task.cancelled:
            continue
        task.cancelled = True
        count += 1
        await db.del_task(task.id)
        if task in waiting:
            waiting.remove(task)
            _count_stop(task)
        elif task.job:
            task.job.cancel()
    await wake()
    return count


def _count_stop(task: Task) -> None:
    batch = batches.get(task.batch)
    if batch:
        batch.stopped += 1


def _stop_path() -> Path:
    return config.DATA_DIR / "active_stop.json"


def record_crash_now() -> None:
    """Called just before a watchdog restart so the next boot knows a job was active."""
    marker = _active_marker
    if marker:
        marker["crashed"] = True
        marker["stop"] = True
        try:
            import json
            path = _stop_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"id": marker.get("id"), "title": marker.get("title", "")}),
                            encoding="utf-8")
        except OSError:
            pass


async def _worker() -> None:
    global _active_marker
    while time.monotonic() < _grace_until:
        await asyncio.sleep(min(1.0, max(0.05, _grace_until - time.monotonic())))
    while True:
        async with _wake:
            task = _pick()
            while task is None:
                await _wake.wait()
                task = _pick()
        await _wait_room()
        _active_marker = {"id": task.id, "uid": task.uid, "title": task.manga.title}
        try:
            await db.put("active_job", _active_marker)
        except Exception:
            log.debug("could not store active job marker", exc_info=True)
        began = time.monotonic()
        task.job = asyncio.create_task(_process(task))
        problem: str | None = None
        try:
            await asyncio.wait({task.job}, timeout=3600)
            if not task.job.done():
                task.job.cancel()
                await asyncio.wait({task.job}, timeout=30)
                problem = "took too long"
            elif task.job.cancelled():
                problem = None if task.cancelled else "was interrupted"
            elif task.job.exception():
                problem = await _why(task, task.job.exception())
        except asyncio.CancelledError:
            task.job.cancel()
            raise
        finally:
            running.pop(task.id, None)
            task.finished.set()
            shutil.rmtree(_folder(task), ignore_errors=True)
            if not _closing:
                _active_marker = None
                try:
                    await db.put("active_job", None)
                except Exception:
                    pass
        _durations.append(time.monotonic() - began)
        del _durations[:-30]
        if _closing:
            return  # keep the row: the job runs again after the restart
        await db.del_task(task.id)
        batch = batches.get(task.batch)
        if task.cancelled:
            _count_stop(task)
        elif problem:
            if batch:
                batch.failed.append((task.label, problem, task.payload(batch)))
            if task.track:
                await _track_failed(task, problem)
        elif batch:
            batch.done += 1
        try:
            if not any(t.flow == task.flow for t in [*waiting, *running.values()]):
                await _finish_run(task.flow)
        except Exception:
            log.exception("could not finish the run in %s", task.chat)
        await wake()


async def _why(task: Task, exc: BaseException) -> str:
    """Turn an error into a reason, and act on chats the bot cannot write to any more."""
    if isinstance(exc, (JobError, SourceError)):
        return str(exc)
    if isinstance(exc, GONE) and task.chat == task.uid:
        gone = [t for t in waiting if t.uid == task.uid and t.chat == task.uid]
        await cancel(*gone)
        for row in await db.user_tracks(task.uid):
            if row["chat_id"] == task.uid:
                await db.set_track(row["id"], paused=True, error="the bot is blocked")
        return "the bot is blocked"
    if isinstance(exc, (*NO_ACCESS, *GONE)):
        await cancel(*[t for t in waiting if t.chat == task.chat])
        for row in await db.chat_tracks(task.chat):
            if row["user_id"] == task.uid and not row["paused"]:
                await db.set_track(row["id"], paused=True, error="the bot may not post there")
        await _tell(task.uid, ui.head("⚠️ I can't post in your channel") + ui.note(
            f"New chapters of <b>{esc(task.manga.title)}</b> are paused. Make me an admin there with the right to "
            "post, then switch it on again in /subs."))
        return "I may not post in that channel"
    if isinstance(exc, FloodWait):
        return "Telegram asked for a pause"
    if isinstance(exc, OSError) and getattr(exc, "errno", 0) == 28:
        return "the server's disk is full"
    try:
        from . import ownerlog

        await ownerlog.error(bot, exc, where=f"job #{task.id}: {task.manga.title} {task.label} "
                                              f"(chat {task.chat}, user {task.uid})")
    except Exception:
        log.debug("owner error report for job %s failed", task.id, exc_info=True)
    log.error("job %s (%s, %s) failed", task.id, task.manga.title, task.label, exc_info=exc)
    return "Telegram refused the file" if isinstance(exc, RPCError) else f"unexpected error ({type(exc).__name__})"


async def _tell(uid: int, html: str, markup=None) -> None:
    try:
        await ui.send(bot, uid, html, markup)
    except RPCError as exc:
        log.info("could not write to %s: %s", uid, exc)


# ------------------------------------------------------------------ one job
def _folder(task: Task) -> Path:
    return config.DATA_DIR / "tmp" / str(task.id)


def _site_name(manga: Manga) -> str:
    site = engine.SITES.get(manga.site)
    return site.name if site else manga.site


@dataclass
class Ready:
    """A file to send: either on disk or already on Telegram."""

    kind: str
    key: str
    name: str
    size: int
    pages: int
    path: Path | None = None
    row: dict | None = None
    link: str | None = None  # telegraph pages have a link instead of a file


async def _process(task: Task) -> None:
    task.started = task.touched = time.monotonic()
    row = await db.track(task.track) if task.track else None
    if task.track and row is None:
        return  # deleted while it was waiting
    options = (row or {}).get("opts") or {}
    choice = await prefs.load(task.uid, {k: options[k] for k in ("format", "thumb") if k in options})
    channel = await db.channel(task.chat) if task.chat != task.uid else None
    values: dict[str, Any] = {
        "manga": task.manga.title,
        "num": num_range([c.number for c in task.chapters], choice["pad"])
        if any(c.number is not None for c in task.chapters) else strip_tags(task.chapters[0].title),
        "chapter_title": task.chapters[0].title if len(task.chapters) == 1
        else f"{task.chapters[0].title} - {task.chapters[-1].title}",
        "source": _site_name(task.manga),
        "group": task.chapters[0].group,
        "date": datetime.date.today().isoformat(),
        "channel": (channel or {}).get("title", ""),
        "channel_url": _channel_url(channel),
        "link": task.chapters[0].url if task.chapters[0].url.startswith("http") else task.manga.url,
        "quality": prefs.quality_name(choice["quality"]),
    }
    kinds = ["pdf", "cbz"] if choice["format"] == "both" else [choice["format"]]
    pictures = {name: await db.pic(prefs.pic_key(task.uid, name)) for name in prefs.PICTURES}
    if options.get("thumb") == "own":
        pictures["thumb"] = await db.pic(f"t{task.track}:thumb") or pictures["thumb"]
    ready = [await _known(task, kind, choice, pictures, values) for kind in kinds]
    if not all(item.row for item in ready):
        ready = await _build(task, ready, choice, pictures, values)
    task.step = "send"
    task.started = task.touched = time.monotonic()
    await _my_turn(task)
    if not task.track and task.chat == task.uid:
        await _to_user(task, ready, choice, values)
    else:
        await _to_channel(task, ready, choice, values, options)


async def _known(task: Task, kind: str, choice: dict, pictures: dict, values: dict) -> Ready:
    """The file's fingerprint: everything that changes its content. The same one is never built twice."""
    name = file_name(choice["name"] or DEFAULT_NAME, {**values, "format": kind.upper()}, choice["name_len"])
    look = [kind, choice["quality"], name, choice["password"] if kind == "pdf" else "", choice["page_link"],
            choice["thumb"]]
    look += [digest(pictures[k].hex()) if pictures[k] and (k in ("first", "last") or
             (k == "mark" and choice["mark"]) or (k == "thumb" and choice["thumb"] == "own")) else ""
             for k in prefs.PICTURES]
    key = digest("|".join([*(c.url for c in task.chapters), *map(str, look)]), 40)
    if kind == "telegraph":  # a reading page is uploaded fresh each time, never cached as a file
        return Ready(kind, key, name, 0, 0)
    row = await db.cached(key)
    return Ready(kind, key, f"{name}.{kind}", (row or {}).get("size", 0), (row or {}).get("pages", 0), row=row)


async def _build(task: Task, ready: list[Ready], choice: dict, pictures: dict, values: dict) -> list[Ready]:
    folder = _folder(task)
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True, exist_ok=True)
    mark = None
    if choice["mark"] and pictures["mark"]:
        mark = folder / "mark.png"
        mark.write_bytes(pictures["mark"])
    parts, lost = [], 0
    for index, chapter in enumerate(task.chapters):
        pages, missing = await _pages(task, chapter, folder / f"{index:03d}", choice["quality"], mark,
                                      choice["mark_text"], choice["mark_pos"],
                                      max(0, min(255, round(int(choice["mark_opacity"]) * 255 / 100))))
        parts.append(files.Part(f"Chapter {num(chapter.number)}" if chapter.number is not None else chapter.title, pages))
        await asyncio.to_thread(memguard.trim)
        lost += missing
        task.touched = time.monotonic()
    if lost:
        batch = batches.get(task.batch)
        if batch:
            batch.hints.append(f"{task.label}: {lost} page{'s' * (lost > 1)} missing on the site")
    task.step = "build"
    task.started = task.touched = time.monotonic()
    first = await asyncio.to_thread(files.banner, pictures["first"], folder / "banner_first") if pictures["first"] else None
    last = await asyncio.to_thread(files.banner, pictures["last"], folder / "banner_last") if pictures["last"] else None
    count = sum(len(part.pages) for part in parts)
    values["pages"] = count
    out = []
    for item in ready:
        if item.kind == "telegraph":
            pages = [page.path for part in parts for page in part.pages]
            title = f"{task.manga.title} {values['num']}".strip()
            try:
                link = await asyncio.to_thread(files.make_telegraph, pages, title)
            except Exception as exc:
                raise JobError(f"Telegraph: {exc}") from exc
            size = sum(Path(p).stat().st_size for p in pages)
            out.append(Ready(item.kind, item.key, item.name, size, count, link=link))
            continue
        path = folder / f"file.{item.kind}"
        if item.kind == "pdf":
            await asyncio.to_thread(files.make_pdf, parts, path, Path(item.name).stem, first, last,
                                    choice["page_link"], choice["password"])
        else:
            await asyncio.to_thread(files.make_cbz, parts, path, task.manga.title,
                                    num_range([c.number for c in task.chapters]), engine.site_url(task.manga),
                                    first, last)
        size = path.stat().st_size
        if size > MAX_FILE:
            raise JobError(f"the file is {size_text(size)}, Telegram allows 2 GB. Merge fewer chapters")
        out.append(Ready(item.kind, item.key, item.name, size, count, path))
    await _preview(task, parts, choice, pictures, folder / "thumb.jpg")
    return out


async def _pages(task: Task, chapter: Chapter, folder: Path, quality: int, mark,
                 mark_text: str = "", mark_pos: str = "bottom-right", mark_opacity: int = 128) -> tuple[list[files.Page], int]:
    """The chapter's pages, from another site when the first one fails."""
    problem = "no pages"
    for number, manga in enumerate([task.manga, *task.backups]):
        task.touched = time.monotonic()
        task.step, task.done, task.total = "find", 0, 0
        try:
            wanted = chapter
            if number:  # another site: find the chapter with the same number there
                if chapter.number is None:
                    break
                _, chapters = await engine.details(manga)
                wanted = next((c for c in chapters if c.number == chapter.number), None)
                if wanted is None:
                    continue
            urls, referer = await engine.pages(manga, wanted)
            task.step, task.total = "load", len(urls)

            def tick(done: int, total: int) -> None:
                task.done, task.total = done, total

            pages, missing = await files.chapter(urls, referer, folder / str(number), quality, mark,
                                                   mark_text, mark_pos, mark_opacity, tick)
            if pages and missing <= len(urls) // 20:
                return pages, missing
            text = f"{missing} of {len(urls)} pages did not load"
        except SourceError as exc:
            text = str(exc)
        if not number:
            problem = text
        shutil.rmtree(folder / str(number), ignore_errors=True)
    raise JobError(f"{chapter.label}: {problem}" if len(task.chapters) > 1 else problem)


async def cover(manga: Manga) -> bytes | None:
    """The manga's cover, kept on disk."""
    path = config.DATA_DIR / "covers" / f"{manga.id}.jpg"
    if path.exists():
        return path.read_bytes()
    if not manga.poster:
        return None
    try:
        data = await asyncio.wait_for(files.picture(manga.poster, engine.site_url(manga), 3), 25)
        data = await asyncio.to_thread(files.store, data, 900)
    except (files.PagesMissing, asyncio.TimeoutError, OSError, ValueError, SyntaxError) as exc:
        log.debug("no cover for %s: %s", manga.title, exc)
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return data


async def card(manga: Manga) -> Path | None:
    """The wide picture shown with a manga."""
    path = config.DATA_DIR / "covers" / f"{manga.id}_card.jpg"
    if not path.exists():
        data = await cover(manga)
        if data is None:
            return None
        try:
            await asyncio.to_thread(files.card, data, path)
        except (OSError, ValueError, SyntaxError) as exc:
            log.debug("no card for %s: %s", manga.title, exc)
            return None
    return path


async def _preview(task: Task, parts: list[files.Part], choice: dict, pictures: dict, out: Path) -> None:
    kind = choice["thumb"]
    source: Any = None
    pages = [page for part in parts for page in part.pages]
    if kind == "own":
        source = pictures["thumb"]
    elif kind == "last":
        source = pages[-1].path
    elif kind == "cover":
        source = await cover(task.manga)
    if kind != "none":
        source = source or pages[0].path
        await asyncio.to_thread(files.thumb, source, out)


async def _my_turn(task: Task) -> None:
    """Wait for jobs that were asked for earlier in the same chat, so files arrive in order."""
    while True:
        before = [t for t in running.values() if t.chat == task.chat and t.id < task.id]
        if not before:
            return
        await before[0].finished.wait()


# ------------------------------------------------------------------ sending
async def calm(call, *args, **kwargs):
    """Wait as long as Telegram asks for, up to three times."""
    for attempt in range(3):
        try:
            return await call(*args, **kwargs)
        except FloodWait as exc:
            if attempt == 2 or exc.value > 900:
                raise
            await asyncio.sleep(exc.value + 1)


async def _send(task: Task, item: Ready, chat: int, caption: str, markup=None) -> Message:
    """Send a file, from Telegram's own copy when there is one."""
    if item.row:
        try:
            return await calm(bot.send_document, chat, item.row["file_id"], caption=caption, reply_markup=markup)
        except (*OLD_FILE, ValueError):
            pass
        copy = None
        if item.row["chat_id"]:
            try:
                copy = await bot.get_messages(item.row["chat_id"], item.row["message_id"])
            except RPCError:
                pass
        document = getattr(copy, "document", None)
        if document and document.file_unique_id == item.row["unique_id"]:
            sent = await calm(bot.send_document, chat, document.file_id, caption=caption, reply_markup=markup)
            await _remember(item, sent)
            return sent
        await db.forget_file(key=item.key)
        raise _Rebuild
    thumb = item.path.parent / "thumb.jpg"

    async def progress(done: int, total: int) -> None:
        task.done, task.total = done, total
        task.touched = time.monotonic()
        task.stalled = False

    sent = await calm(bot.send_document, chat, str(item.path), caption=caption, reply_markup=markup,
                       thumb=str(thumb) if thumb.exists() else None, file_name=item.name,
                       force_document=True, progress=progress)
    await _remember(item, sent)
    return sent


class _Rebuild(Exception):
    """Telegram's copy is gone, the file has to be made again."""


async def _remember(item: Ready, sent: Message) -> None:
    if sent and sent.document:
        await db.cache_file(item.key, sent.document.file_id, sent.document.file_unique_id, item.name,
                            sent.document.file_size or item.size, item.pages, sent.chat.id, sent.id)


def make_caption(choice: dict, values: dict, item: Ready) -> str:
    facts = {**values, "pages": item.pages, "size": size_text(item.size), "format": item.kind.upper(),
             "file": item.name}
    text = fill(choice["caption"] or DEFAULT_CAPTION, facts)
    return text if len(strip_tags(text)) <= 1000 else fill(DEFAULT_CAPTION, facts)


def _autodel_later(chat: int, sent, secs: int) -> None:
    """Privacy timer: delete a file we sent into the user's own chat once
    their /autodel timer runs out (channel copies are never touched)."""
    mid = getattr(sent, "id", None)
    if not secs or not mid:
        return

    async def _later() -> None:
        try:
            await asyncio.sleep(secs)
            await bot.delete_messages(chat, [mid])
        except Exception:
            pass

    asyncio.create_task(_later())


async def _deliver(task: Task, ready: list[Ready], choice: dict, values: dict, chat: int, markup=None) -> list[Message]:
    """Send all files of a job to a chat."""
    sent = []
    for index, item in enumerate(ready):
        caption = make_caption(choice, values, item)
        if item.kind == "telegraph":
            text = caption + f'\n\n📖 <a href="{item.link}">Read on Telegraph</a>'
            message = await calm(bot.send_message, chat, text, reply_markup=markup)
        else:
            try:
                message = await _send(task, item, chat, caption, markup)
            except _Rebuild:
                pictures = {name: await db.pic(prefs.pic_key(task.uid, name)) for name in prefs.PICTURES}
                blank = Ready(item.kind, item.key, item.name, 0, 0)
                ready[index] = item = (await _build(task, [blank], choice, pictures, values))[0]
                task.step = "send"
                message = await _send(task, item, chat, make_caption(choice, values, item), markup)
        if message is None:
            raise JobError("Telegram did not accept the file")
        own_posts[(chat, message.id)] = time.monotonic()
        if chat == task.uid:
            _autodel_later(chat, message, int(choice.get("autodel") or 0))
        if "{link}" in choice["caption"] and chat != task.uid:
            values["link"] = message.link
            try:
                await bot.edit_message_caption(chat, message.id, make_caption(choice, values, item), reply_markup=markup)
            except RPCError as exc:
                log.debug("caption with link: %s", exc)
        batch = batches.get(task.batch)
        if batch:
            batch.size += item.size
        sent.append(message)
        if config.CONSTANT_DUMP and config.CONSTANT_DUMP != chat:
            try:
                copy = await calm(bot.copy_message, config.CONSTANT_DUMP, chat, message.id)
                if copy:
                    own_posts[(config.CONSTANT_DUMP, copy.id)] = time.monotonic()
            except RPCError as exc:
                log.info("constant dump: %s", exc)
    return sent


async def _to_user(task: Task, ready: list[Ready], choice: dict, values: dict) -> None:
    await db.put_refs({task.manga.id: task.manga.dump()})
    markup = ui.kb([ui.btn("All chapters", f"c:{task.manga.id}:1", "📚"),
                    ui.btn("Open series", f"m:{task.manga.id}", "📖")])
    sent = await _deliver(task, ready, choice, values, task.uid, markup)
    await _to_dump(task, sent, choice)
    if choice["auto"]:
        try:
            await auto_post(task.uid, task.manga, task.chapters, sent, choice)
        except RPCError as exc:
            log.info("auto post for %s: %s", task.uid, exc)


async def _to_channel(task: Task, ready: list[Ready], choice: dict, values: dict, options: dict) -> None:
    private = task.chat == task.uid
    markup = None
    if private:
        await db.put_refs({task.manga.id: task.manga.dump()})
        markup = ui.kb([ui.btn("All chapters", f"c:{task.manga.id}:1", "📖"),
                        ui.btn("Following", f"t:{task.track}", "🔔")])
    elif task.flow not in runs:
        await start_run(task.uid, task.chat, task.manga, task.track, choice)
    sent = await _deliver(task, ready, choice, values, task.chat, markup)
    if task.track:
        await db.mark_sent(task.track, [c.ident for c in task.chapters])
        known = [c.number for c in task.chapters if c.number is not None]
        fresh = await db.track(task.track)
        if fresh:
            opts = dict(fresh["opts"] or {})
            if known:
                opts["latest"] = max([*known, opts.get("latest") or 0])
            for chapter in task.chapters:
                (opts.get("retry") or {}).pop(chapter.ident, None)
            await db.set_track(task.track, opts=opts, error="")
    if not private:
        note_post(task.uid, task.chat, task.manga, task.track, task.chapters, sent[0])
        await _to_dump(task, sent, choice)


async def _to_dump(task: Task, sent: list[Message], choice: dict) -> None:
    if not choice["dump"] or choice["dump"] == task.chat:
        return
    for message in sent:
        try:
            copy = await calm(bot.copy_message, choice["dump"], message.chat.id, message.id)
            if copy:
                own_posts[(choice["dump"], copy.id)] = time.monotonic()
        except RPCError as exc:
            log.info("no copy for the dump channel of %s: %s", task.uid, exc)
            return


async def _track_failed(task: Task, problem: str) -> None:
    """Plan the next try of a chapter that could not be posted, with growing pauses."""
    row = await db.track(task.track)
    if row is None:
        return
    opts = dict(row["opts"] or {})
    retry = dict(opts.get("retry") or {})
    for chapter in task.chapters:
        count = (retry.get(chapter.ident) or [0])[0] + 1
        if count >= 10:
            retry.pop(chapter.ident, None)
            await db.mark_sent(row["id"], [chapter.ident])
            await _tell(task.uid, ui.head("⚠️ Skipped a chapter") + ui.note(
                f"<b>{esc(task.manga.title)}</b> {esc(chapter.label)} could not be loaded in ten tries: "
                f"{esc(problem)}."), ui.kb([ui.btn("Open", f"t:{row['id']}", "📖")]))
        else:
            retry[chapter.ident] = [count, db.now() + min(86400, 1800 * 2 ** (count - 1))]
    opts["retry"] = retry
    await db.set_track(row["id"], opts=opts, error=problem[:200])


# ------------------------------------------------------------------ channels
def _channel_url(channel: dict | None) -> str:
    if not channel:
        return ""
    if channel.get("username"):
        return f"https://t.me/{channel['username']}"
    return f"https://t.me/c/{str(channel['chat_id']).removeprefix('-100')}/1"


async def _copy(chat: int, source: list | None) -> int | None:
    """Post a copy of a message the user saved as a setting."""
    if not source:
        return None
    try:
        sent = await calm(bot.copy_message, chat, source[0], source[1])
        if sent:
            own_posts[(chat, sent.id)] = time.monotonic()
            return sent.id
    except RPCError as exc:
        log.info("could not copy %s to %s: %s", source, chat, exc)
    return None


async def start_run(uid: int, chat: int, manga: Manga, track: int, choice: dict) -> Run:
    run = runs[(uid, chat, norm_title(manga.title))] = Run(uid, chat, manga, track)
    await _copy(chat, choice["before"])
    return run


def note_post(uid: int, chat: int, manga: Manga, track: int, chapters: Sequence[Chapter], message: Message) -> None:
    run = runs.setdefault((uid, chat, norm_title(manga.title)), Run(uid, chat, manga, track))
    run.numbers += [c.number for c in chapters]
    run.titles += [c.title for c in chapters]
    run.link = run.link or message.link or ""


async def _finish_run(flow: tuple[int, int, str]) -> None:
    """After the last file: sticker, after-post, promos, and the note in the update channel."""
    run = runs.pop(flow, None)
    if run is None or not run.numbers:
        return
    row = await db.track(run.track) if run.track else None
    options = (row or {}).get("opts") or {}
    choice = await prefs.load(run.uid)
    if not run.by_hand:
        await _extras(run, choice)
    await announce(run, choice, options)


def _promo_limit(value: Any) -> int:
    """How many old promo posts to delete: True = all, False = none, a number = that many."""
    if value is True:
        return 99
    if value is False or value is None:
        return 0
    try:
        return max(0, min(10, int(value)))
    except (TypeError, ValueError):
        return 0


async def _extras(run: Run, choice: dict) -> None:
    await _copy(run.chat, choice["sticker"])
    await _copy(run.chat, choice["after"])
    if not choice["promos"]:
        return
    key = f"promo:{run.uid}:{run.chat}"
    old = list(db.get(key) or [])
    fresh = [i for i in [await _copy(run.chat, source) for source in choice["promos"]] if i]
    remaining = old
    limit = _promo_limit(choice.get("promo_clean"))
    if old and fresh and limit:
        victims = old[-limit:]
        deletable, skipped = await _deletable(run.chat, victims)
        if deletable:
            try:
                await bot.delete_messages(run.chat, deletable)
            except RPCError as exc:
                log.info("old promos in %s: %s", run.chat, exc)
                deletable = []
        remaining = [i for i in old if i not in victims] + skipped
    if fresh:
        await db.put(key, remaining + fresh)


async def _deletable(chat: int, ids: list[int]) -> tuple[list[int], list[int]]:
    """Promo copies that may be deleted. File posts are kept."""
    try:
        posts = await bot.get_messages(chat, ids)
    except RPCError:
        return list(ids), []
    if posts is None:
        return [], []
    posts = posts if isinstance(posts, list) else [posts]
    deletable, skipped = [], []
    wanted = set(ids)
    for post in posts:
        if post is None or getattr(post, "empty", False) or post.id not in wanted:
            continue
        if getattr(post, "document", None) or getattr(post, "video", None) or getattr(post, "audio", None):
            skipped.append(post.id)
        else:
            deletable.append(post.id)
    return deletable, skipped


def news_buttons(text: str, values: dict) -> InlineKeyboardMarkup | None:
    """``Text - https://… | Text - https://…``, one line per row."""
    if text.strip().lower() == "off":
        return None
    lines = []
    for line in (text or "Read now - {link}").splitlines():
        row = []
        for part in line.split("|"):
            found = re.match(r"\s*(.+?)\s*-\s*(\S+)\s*$", part) or re.match(r"\s*<([^>]+)>\s*(\S+)\s*$", part)
            if found:
                url = fill(found.group(2), values, escape=False)
                if re.match(r"(https?|tg)://", url):
                    row.append(ui.btn(fill(found.group(1), values, escape=False)[:64], url=url))
            elif re.fullmatch(r"(?:https?|tg)://\S+", part.strip()):
                row.append(ui.btn("Open", url=fill(part.strip(), values, escape=False)))
        lines.append(row)
    return ui.kb(*lines)


async def announce(run: Run, choice: dict, options: dict) -> None:
    """Tell the update channel what is new."""
    target = choice["news"]
    if not target or target == run.chat:
        return
    channel = await db.channel(run.chat)
    values = {
        "manga": run.manga.title,
        "num": num_range(run.numbers, choice["pad"]) if any(n is not None for n in run.numbers)
        else strip_tags(run.titles[-1]),
        "chapter_title": run.titles[-1], "source": _site_name(run.manga), "link": run.link,
        "channel": (channel or {}).get("title", ""), "channel_url": _channel_url(channel),
        "date": datetime.date.today().isoformat(), "channel_title": (channel or {}).get("title", ""),
        "read_link": run.link,
    }
    text = fill(choice["news_text"] or DEFAULT_UPDATE, values)
    markup = news_buttons(choice["news_buttons"], values)
    kind = options.get("banner", "cover")
    picture: Any = None
    if kind == "own" and run.track:
        data = await db.pic(f"t{run.track}:banner")
        if data:
            picture = config.DATA_DIR / "covers" / f"t{run.track}_banner.jpg"
            picture.parent.mkdir(parents=True, exist_ok=True)
            picture.write_bytes(data)
    elif kind == "cover":
        picture = await card(run.manga)
    try:
        sent = None
        if picture and len(strip_tags(text)) <= 1000:
            try:
                sent = await calm(bot.send_photo, target, str(picture), caption=text, reply_markup=markup)
            except (*NO_ACCESS, *GONE):
                raise
            except RPCError as exc:
                log.info("news without picture: %s", exc)
        if sent is None:
            sent = await calm(bot.send_message, target, text, reply_markup=markup)
        if sent:
            own_posts[(target, sent.id)] = time.monotonic()
        await _copy(target, choice["news_sticker"])
    except (*NO_ACCESS, *GONE):
        await db.set_setting(run.uid, "news", None)
        await _tell(run.uid, ui.head("⚠️ Update channel switched off") + ui.note(
            "I may not post there any more. Make me an admin again and set it once more in /settings."))


async def match_channel(uid: int, title: str) -> dict | None:
    """The user's channel that is named after a manga. ``Name | Other name`` counts for both."""
    wanted = norm_title(title)
    choice = await prefs.load(uid)
    if not wanted:
        return None
    for row in await db.user_channels(uid):
        if row["chat_id"] in (choice["dump"], choice["news"]):
            continue
        if any(norm_title(name) == wanted for name in re.split(r"\|\||\||/", row["title"])):
            return row
    return None


async def auto_post(uid: int, manga: Manga, chapters: Sequence[Chapter], sent: Sequence[Message],
                    choice: dict) -> int | None:
    """Copy finished files to the channel named after the manga, unless they are there already."""
    channel = await match_channel(uid, manga.title)
    if not channel or not sent or sent[0].chat.id == channel["chat_id"]:
        return None
    chat = channel["chat_id"]
    known = await db.was_sent(chat)
    for row in await db.chat_tracks(chat):
        if norm_title(row["title"]) == norm_title(manga.title):
            known |= await db.was_sent(row["id"])
    idents = [c.ident for c in chapters]
    if all(ident in known for ident in idents):
        return None
    if (uid, chat, norm_title(manga.title)) not in runs:
        await start_run(uid, chat, manga, 0, choice)
    first = None
    for message in sent:
        copy = await calm(bot.copy_message, chat, message.chat.id, message.id)
        if copy:
            own_posts[(chat, copy.id)] = time.monotonic()
            first = first or copy
    if first is None:
        return None
    await db.mark_sent(chat, idents)
    await mark_tracks(chat, manga.title, chapters)
    run = runs[(uid, chat, norm_title(manga.title))]
    run.numbers += [c.number for c in chapters]
    run.titles += [c.title for c in chapters]
    run.link = run.link or post_link(channel, first.id)  # the copy itself only knows its number
    _later((uid, chat, norm_title(manga.title)))
    return chat


def post_link(channel: dict, message: int) -> str:
    if channel.get("username"):
        return f"https://t.me/{channel['username']}/{message}"
    return f"https://t.me/c/{str(channel['chat_id']).removeprefix('-100')}/{message}"


async def mark_tracks(chat: int, title: str, chapters: Sequence[Chapter]) -> list[dict]:
    """A chapter reached a channel some other way: the tracked manga there must not post it again."""
    found = [row for row in await db.chat_tracks(chat) if norm_title(row["title"]) == norm_title(title)]
    for row in found:
        await db.mark_sent(row["id"], [c.ident for c in chapters])
        opts = dict(row["opts"] or {})
        known = [c.number for c in chapters if c.number is not None]
        if known:
            opts["latest"] = max([*known, opts.get("latest") or 0])
            await db.set_track(row["id"], opts=opts)
    return found


_timers: dict[tuple[int, int, str], asyncio.Task] = {}


def _later(flow: tuple[int, int, str], seconds: float = 20) -> None:
    """Finish a run once no further file arrived for a while."""
    old = _timers.pop(flow, None)
    if old:
        old.cancel()

    async def wait() -> None:
        await asyncio.sleep(seconds)
        while any(t.uid == flow[0] and norm_title(t.manga.title) == flow[2] for t in [*waiting, *running.values()]):
            await asyncio.sleep(seconds)
        _timers.pop(flow, None)
        try:
            await _finish_run(flow)
        except Exception:
            log.exception("could not finish the run in %s", flow[1])

    _timers[flow] = asyncio.create_task(wait())


def posted_by_hand(uid: int, chat: int, manga: Manga, track: int, chapters: Sequence[Chapter], link: str) -> None:
    """Someone else posted chapters in a channel; the update channel hears about it once."""
    flow = (uid, chat, norm_title(manga.title))
    run = runs.setdefault(flow, Run(uid, chat, manga, track))
    run.numbers += [c.number for c in chapters]
    run.titles += [c.title for c in chapters]
    run.link = run.link or link
    run.by_hand = True
    _later(flow)


# ------------------------------------------------------------------ status messages
def render(batch: Batch) -> str:
    tasks = [t for t in running.values() if t.batch == batch.id]
    left = sum(1 for t in waiting if t.batch == batch.id)
    finished = batch.done + len(batch.failed) + batch.stopped
    if batch.over:
        icon, word = ("✅", "Done") if not batch.failed else ("⚠️", "Finished with problems")
        if batch.stopped and not batch.done:
            icon, word = "🚫", "Stopped"
        lines = [("Files", f"{batch.done} of {batch.total}")]
        if batch.size:
            lines.append(("Size", size_text(batch.size)))
        lines.append(("Time", duration(time.monotonic() - batch.started)))
        if batch.stopped:
            lines.append(("Cancelled", batch.stopped))
        out = ui.head(f"{icon} {word}: {esc(cut(batch.title, 80))}") + ui.kv(lines)
    else:
        lines = [("Files", ui.bar(finished, batch.total, 10) + f" · {finished} of {batch.total}")]
        for task in tasks:
            step = STEPS[task.step]
            if task.total and task.step == "load":
                step += f"<br/>{ui.bar(task.done, task.total, 10)} · {task.done} of {task.total}"
            elif task.total and task.step == "send":
                step += f"<br/>{ui.bar(task.done, task.total, 10)} · {size_text(task.total)}"
            lines.append((esc(cut(task.label, 40)), step))
        if not tasks and left:
            first = next(t for t in waiting if t.batch == batch.id)
            lines.append(("Waiting", f"{ahead(first)} job{'s' * (ahead(first) != 1)} ahead"))
        out = ui.head(f"📥 {esc(cut(batch.title, 80))}") + ui.kv(lines)
    if batch.failed:
        body = "<br/>".join(f"<b>{esc(label)}</b>: {esc(why)}" for label, why, _ in batch.failed[:15])
        if len(batch.failed) > 15:
            body += f"<br/>and {len(batch.failed) - 15} more"
        out += ui.details(f"❌ {len(batch.failed)} failed", body, True)
    if batch.hints:
        out += ui.details(f"ℹ️ {len(batch.hints)} with missing pages",
                          "<br/>".join(esc(h) for h in batch.hints[:15]))
    return out


def status_buttons(batch: Batch) -> InlineKeyboardMarkup | None:
    if batch.over:
        return ui.kb([batch.failed and ui.btn("Try failed ones again", f"again:{batch.id}", "🔄", "blue"),
                      ui.btn("Queue", "queue", "📋")])
    return ui.kb([ui.btn("Stop", f"stop:{batch.id}", "⏹", "red"), ui.btn("Queue", "queue", "📋")])


STALL_SECONDS = 600  # no progress for 10 minutes is worth warning the owners about


async def flag_stalled(client=None) -> list[Task]:
    """Flag running tasks that stopped making progress; warn the owners once each.

    Purely observational: nothing is cancelled, a slow site may still finish.
    """
    from . import ownerlog

    now = time.monotonic()
    flagged: list[Task] = []
    for task in list(running.values()):
        if not task.touched:
            continue
        if now - task.touched <= STALL_SECONDS:
            task.stalled = False
            continue
        if task.stalled:
            continue
        task.stalled = True
        flagged.append(task)
        log.warning("job %s (%s) has made no progress for %ds (step %s)",
                    task.id, task.label, int(now - task.touched), task.step)
    if client is not None and flagged:
        lines = "".join(
            f"<b>{esc(t.label)}</b> — step {esc(t.step)}, "
            f"no progress for {int((now - t.touched) // 60)} min\n" for t in flagged)
        try:
            await ownerlog.notify(client, ui.head("⚠️ Downloads look stuck") + ui.note(
                lines + "Nothing was cancelled — slow sites do finish. "
                "Check the queue if it stays like this."))
        except Exception:
            log.exception("stall warning to owners failed")
    return flagged


async def _stall_loop(client) -> None:
    while True:
        await asyncio.sleep(60)
        try:
            await flag_stalled(client)
        except Exception:
            log.exception("stall check failed")


async def _board() -> None:
    """Keeps status messages up to date, at a pace Telegram allows."""
    while True:
        await asyncio.sleep(3)
        for batch in list(batches.values()):
            over = batch.over
            try:
                if batch.note:
                    html = render(batch)
                    if html != batch.shown:
                        batch.shown = html
                        if over and batch.failed:
                            await db.put_refs({f"b{batch.id}": {"uid": batch.uid, "title": batch.title, "jobs": [
                                {k: v for k, v in job.items() if k != "batch"} for _, _, job in batch.failed]}})
                        await _show(batch, html)
            except Exception as exc:
                log.debug("status of %s: %r", batch.id, exc)
            if over:
                batches.pop(batch.id, None)
        now = time.monotonic()
        for key in [k for k, at in own_posts.items() if now - at > 600]:
            del own_posts[key]


async def _show(batch: Batch, html: str) -> None:
    from types import SimpleNamespace

    target = SimpleNamespace(id=batch.note[1], chat=SimpleNamespace(id=batch.note[0]))
    try:
        await ui.edit(bot, target, html, status_buttons(batch))
    except MessageNotModified:
        pass


# ------------------------------------------------------------------ start and stop
async def start(client) -> int:
    """Bring back what was queued before the restart and start the workers."""
    global bot, _wake, _closing, _grace_until
    bot, _wake, _closing = client, asyncio.Condition(), False
    _grace_until = time.monotonic() + config.STARTUP_GRACE_SECONDS
    shutil.rmtree(config.DATA_DIR / "tmp", ignore_errors=True)
    # Crash-loop guard: if a job was active when the previous process died, count it.
    now = db.now()
    # Boot-loop detection: many starts in a short window means something is killing
    # the process before the watchdog can react (usually a heavy restored job on 512 MB).
    boots = [t for t in (db.get("boot_history") or []) if now - t < config.BOOT_LOOP_WINDOW_SECONDS]
    boots.append(now)
    safe_mode = len(boots) >= config.BOOT_LOOP_LIMIT
    await db.put("boot_history", boots[-20:])
    marker = db.get("active_job")
    try:
        import json
        stopped = json.loads(_stop_path().read_text(encoding="utf-8"))
        if isinstance(stopped, dict) and stopped.get("id"):
            marker = stopped
            marker["stop"] = True
        _stop_path().unlink()
    except (OSError, ValueError, TypeError):
        pass
    crashes = dict(db.get("job_crashes") or {})
    blocked: dict[int, dict] = {}
    if isinstance(marker, dict) and marker.get("id"):
        key = str(marker["id"])
        seen = [t for t in (crashes.get(key) or []) if now - t < config.JOB_CRASH_WINDOW_SECONDS]
        seen.append(now)
        crashes[key] = seen
        if marker.get("stop") or len(seen) >= config.JOB_CRASH_LIMIT:
            blocked[int(marker["id"])] = marker
            crashes.pop(key, None)
    crashes = {k: v for k, v in crashes.items() if v and now - v[-1] < config.JOB_CRASH_WINDOW_SECONDS}
    await db.put("job_crashes", crashes or None)
    await db.put("active_job", None)
    restored = 0
    if safe_mode:
        log.warning("boot loop detected (%s starts in %ss): holding restored jobs this boot",
                    len(boots), config.BOOT_LOOP_WINDOW_SECONDS)
        for uid in config.OWNERS:
            try:
                await _tell(uid, ui.head("🛡 Safe mode") + ui.note(
                    f"The bot restarted {len(boots)} times in {config.BOOT_LOOP_WINDOW_SECONDS // 60} minutes. "
                    "I paused queued downloads for this boot so the service stays online. "
                    "Please start them again once it is stable."))
            except Exception:
                pass
        paused: dict[int, int] = {}
        for row in await db.all_tasks():
            await db.del_task(row["id"])
            uid = int(row["user_id"])
            paused[uid] = paused.get(uid, 0) + 1
        for uid, count in paused.items():  # one DM per user, however many were queued
            try:
                await _tell(uid, ui.head("⚠️ Download paused") + ui.note(
                    "The bot restarted several times in a row, so I paused "
                    + (f"{count} queued downloads" if count > 1 else "your queued download")
                    + " to keep it online. Please try again in a few minutes."))
            except Exception:
                pass
        await db.put("boot_history", [now])
        _loops[:] = [asyncio.create_task(_worker()) for _ in range(config.WORKERS)] + [asyncio.create_task(_board()), asyncio.create_task(_stall_loop(bot))]
        return 0
    blocked_notes: dict[int, list[str]] = {}
    for row in await db.all_tasks():
        if row["id"] in blocked:
            info = blocked[row["id"]]
            await db.del_task(row["id"])
            log.warning("paused job %s after repeated crashes: %s", row["id"], info.get("title"))
            blocked_notes.setdefault(int(row["user_id"]), []).append(
                str(info.get("title") or "Your download"))
            continue
        try:
            data = row["payload"]
            info = data["batch"]
            batch = batches.get(info["id"])
            if batch is None:
                note = tuple(info["note"]) if info.get("note") else None
                batch = batches[info["id"]] = Batch(info["id"], row["user_id"], info["title"], 0, note)
            batch.total += 1
            waiting.append(Task(
                row["id"], row["user_id"], row["chat_id"], row["prio"], Manga.load(data["manga"]),
                [Chapter.load(c) for c in data["chapters"]], [Manga.load(m) for m in data["backups"]],
                row["track_id"], info["id"]))
            restored += 1
        except (KeyError, TypeError) as exc:
            log.warning("dropped an unreadable job: %r", exc)
            await db.del_task(row["id"])
    for uid, titles in blocked_notes.items():  # one DM per user, not per job
        shown = ", ".join(esc(cut(t, 30)) for t in titles[:3])
        if len(titles) > 3:
            shown += f" and {len(titles) - 3} more"
        try:
            await _tell(uid, ui.head("⚠️ Download paused") + ui.note(
                f"<b>{shown}</b> was stopped after {config.JOB_CRASH_LIMIT} restarts. "
                "Please try again, or pick a lower quality / fewer chapters."))
        except Exception:
            pass
    if blocked_notes:
        lines = "; ".join(f"{uid}: {len(titles)} job(s)" for uid, titles in blocked_notes.items())
        for uid in config.OWNERS:
            try:
                await _tell(uid, ui.note(
                    f"⚠️ Crash-looped jobs paused after {config.JOB_CRASH_LIMIT} restarts each: "
                    + esc(cut(lines, 300))))
            except Exception:
                pass
    _loops[:] = [asyncio.create_task(_worker()) for _ in range(config.WORKERS)] + [asyncio.create_task(_board()), asyncio.create_task(_stall_loop(bot))]
    return restored


async def stop() -> None:
    global _closing
    _closing = True
    for task in [*_loops, *_timers.values(), *(t.job for t in running.values() if t.job)]:
        task.cancel()
    await asyncio.gather(*_loops, return_exceptions=True)
    _loops.clear()
    _timers.clear()
