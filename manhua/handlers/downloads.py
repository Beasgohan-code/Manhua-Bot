"""Downloading chapters, links, the queue page and stopping jobs."""

from __future__ import annotations

import re
import time
from urllib.parse import urlsplit

import config

from .. import anime_sites, db, engine, jobs, mode, prefs, ui
from ..engine import Chapter, Manga, SourceError
from ..router import Gone, ask, button, command
from ..text import cut, duration, esc, num_range, parse_picks
from . import start
from .search import CHAPTERS, _is_direct_media, _manga_page, _select, chapter_list, load, siblings


# ------------------------------------------------------------------ downloading
async def queue_up(bot, target, manga: Manga, chapters: list[Chapter], merge: int = 1, chat_id: int = 0) -> None:
    """Put chapters (oldest first) into the queue and show a status message."""
    uid = target.from_user.id
    if await start.token_page(bot, target):
        return
    groups = [chapters[i:i + merge] for i in range(0, len(chapters), merge)]
    hint = ""
    if not await prefs.is_premium(uid):
        room = config.FREE_QUEUE - len(jobs.of_user(uid))
        if room <= 0:
            raise Gone(f"Your queue is full ({config.FREE_QUEUE} files). Please wait for some to finish.")
        if len(groups) > room:
            hint = f"Your queue has room for {room} more files, so I took the first {room} of {len(groups)}."
            groups = groups[:room]
    status = await ui.send(bot, uid, ui.head(f"📥 {esc(cut(manga.title, 80))}") + ui.note(
        esc(hint) or f"Added {len(groups)} file{'s' * (len(groups) != 1)} to the queue."))
    others = await siblings(uid, manga)
    batch = await jobs.add(uid, chat_id or uid, manga, groups, others[:4], note=(uid, status.id) if status else None)
    if hint:
        batch.hints.append(hint)
    if not batch.total and status:
        await ui.edit(bot, status, ui.note("ℹ️ That is already in your queue."),
                      ui.kb([ui.btn("Queue", "queue", "📋")]))


@button("d")
async def get_one(bot, query, mid, key):
    await _get_one(bot, query, mid, key)


@button("dl1")
async def get_one_file(bot, query, mid, key):
    """Download the chapter even in links mode (the links message's escape hatch)."""
    await _get_one(bot, query, mid, key, force_file=True)


async def _get_one(bot, query, mid, key, force_file: bool = False) -> None:
    manga, chapters = await engine.details(await load(mid))
    chapter = next((c for c in chapters if c.key == key), None)
    if chapter is None:
        raise Gone("The site no longer lists this chapter.")
    if not force_file and (await db.settings(query.from_user.id)).get("manga_links"):
        await ui.toast(query, "🔗 Sending page links…")
        await _send_page_links(bot, query.from_user.id, manga, chapter)
        return
    await ui.toast(query, f"{chapter.label} is on its way")
    await queue_up(bot, query, manga, [chapter])


async def _send_page_links(bot, uid: int, manga: Manga, chapter: Chapter) -> None:
    """Links mode: hand over the chapter's page URLs instead of downloading —
    tap to copy small chapters, or a .txt of links for big ones."""
    urls, referer = await engine.pages(manga, chapter)
    title = f"{manga.title} — {chapter.label}"
    buttons = ui.kb(
        [ui.btn("Download this chapter instead", f"dl1:{manga.id}:{chapter.key}", "📥", "green"),
         ui.btn("Links mode: OFF", f"ml:{manga.id}:1:0", "🔗")])
    ref_note = (ui.note(f"If the host blocks hotlinking, add this Referer header: <code>{esc(referer)}</code>")
                if referer else "")
    if len(urls) <= 25:
        body = "\n".join(f"{i}. <code>{esc(u)}</code>" for i, u in enumerate(urls, 1))
        await ui.send(bot, uid, ui.head(f"🔗 {esc(cut(title, 80))}")
                      + ui.note(f"<b>{len(urls)}</b> page links — tap one to copy it. "
                                "Open them with gallery-dl, aria2 or any downloader.")
                      + body + ref_note, buttons)
        return
    folder = config.DATA_DIR / "links"
    folder.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9_.-]+", "_", f"{manga.title} {chapter.label}")[:60] or "chapter"
    path = folder / f"{name}.txt"
    path.write_text("\n".join(urls), encoding="utf-8")
    try:
        await bot.send_document(uid, str(path), caption=(
            f"🔗 <b>{esc(cut(title, 80))}</b>\n{len(urls)} page links, one per line — "
            "open with gallery-dl, aria2 or any downloader."
            + (f"\nReferer: {referer}" if referer else "")), reply_markup=buttons)
    finally:
        path.unlink(missing_ok=True)


@button("dp")
async def get_page(bot, query, mid, page, group):
    manga, chapters = await engine.details(await load(mid))
    part = _select(chapters, int(group))[(int(page) - 1) * CHAPTERS:int(page) * CHAPTERS]
    merge = (await prefs.load(query.from_user.id))["merge"]
    await ui.toast(query, f"{len(part)} chapters added")
    await queue_up(bot, query, manga, part[::-1], merge)


@button("da")
async def get_all(bot, query, mid, group, merge=""):
    """Everything. Asks how to split it, because hundreds of files are rarely what someone wants."""
    manga, chapters = await engine.details(await load(mid))
    shown = _select(chapters, int(group))[::-1]
    if not merge:
        sizes = [n for n in (1, 5, 10, 20, 50) if n == 1 or n < len(shown)]
        now = (await prefs.load(query.from_user.id))["merge"]
        return await ui.show(bot, query, ui.head(f"📚 All {len(shown)} chapters") + ui.note(
            "How many chapters should be in one file?"), ui.kb(
            *ui.rows([ui.btn(f"{n} ({-(-len(shown) // n)} files)", f"da:{mid}:{group}:{n}",
                             color="green" if n == now else None) for n in sizes], 2),
            [ui.btn("Back", f"c:{mid}:1:{group}", "🔙")]))
    await queue_up(bot, query, manga, shown, max(1, int(merge)))
    await chapter_list(bot, query, mid, "1", group)


@button("dn")
async def get_numbers(bot, query, mid, group):
    manga, chapters = await engine.details(await load(mid))
    shown = _select(chapters, int(group))[::-1]

    async def answer(bot, message):
        picks = parse_picks(message.text or "")
        chosen = [c for c in shown if c.number is not None and any(a <= c.number <= b for a, b in picks)]
        if not chosen:
            await ui.send(bot, message.chat.id, ui.note(
                "⚠️ I have no chapter with these numbers. Send them like <code>1-10, 15</code>."))
            return False
        await queue_up(bot, message, manga, chosen, (await prefs.load(message.from_user.id))["merge"])

    known = num_range([c.number for c in shown])
    await ask(bot, query, ui.head("🔢 Which chapters?") + ui.note(
        f"I have {known}. Send single numbers and ranges:") + ui.table(None, [
            ("<code>5</code>", "Chapter 5"), ("<code>1-10, 15</code>", "1 to 10 and 15"),
            ("<code>120-</code>", "From 120 to the newest")]), answer, f"c:{mid}:1:{group}")


# ------------------------------------------------------------------ links
@command("test_dl", "dl", about="Download a chapter by its link", section="Reading", mode="manga")
async def by_link(bot, message, link):
    if not link.startswith("http"):
        return await ui.send(bot, message.chat.id, ui.note("Send the link with it: <code>/dl https://…</code>"))
    await open_link(bot, message, link.split()[0])


async def open_link(bot, message, url: str) -> None:
    manga = await engine.from_url(url)
    if manga is None:
        site = anime_sites.site_for_url(url)
        if site is not None:
            return await ui.send(bot, message.chat.id, ui.head("🎬 That's an anime site") + ui.note(
                f"<b>{esc(site.name)}</b> is an anime/video site, and the bot reads those in "
                "<b>anime mode</b>. Switch with /mode anime and paste the link again — I'll open "
"the episode list for you. (In manga mode I can only read manga sites.)"), ui.kb([ui.btn("Search", "find", "🔍", "blue"), ui.btn("Home", "home", "🏠")]))
        if _is_direct_media(url):
            return await ui.send(bot, message.chat.id, ui.head("🎬 That's a video link") + ui.note(
                "That link points straight to a video file, and the bot downloads videos in "
                "<b>anime mode</b>. Switch with /mode anime and paste it again — I'll download it "
"with the multi-engine downloader."), ui.kb([ui.btn("Search", "find", "🔍", "blue"), ui.btn("Home", "home", "🏠")]))
        return await ui.send(bot, message.chat.id, ui.head("🔗 Unknown site") + ui.note(
            f"I cannot read <b>{esc(urlsplit(url).hostname or url)}</b>. "
"Send me the title instead and I look on the sites I know."), ui.kb([ui.btn("Search", "find", "🔍", "blue"), ui.btn("Home", "home", "🏠")]))
    chapter = engine.chapter_link(manga, url)
    if chapter:
        try:
            await engine.pages(manga, chapter)
            return await queue_up(bot, message, manga, [chapter])
        except SourceError:
            pass
    manga, chapters = await engine.details(manga)
    await db.put_refs({manga.id: manga.dump()})
    await _manga_page(bot, message, manga, chapters, [])


# ------------------------------------------------------------------ queue
@command("queue", about="What is being downloaded", section="Reading")
@button("queue")
async def queue_page(bot, target, *_):
    uid = target.from_user.id
    tasks = [t for t in jobs.of_user(uid) if not t.track or t.id in jobs.running]
    auto = sum(1 for t in jobs.waiting if t.uid == uid and t.track)
    if not tasks and not auto:
        note = "Nothing is waiting."
        if mode.current() == "anime":
            note += " Anime episodes are not queued here — they download straight away."
        return await ui.show(bot, target, ui.head("📋 Queue") + ui.note(note),
                             ui.kb([ui.btn("Search", "find", "🔍", "blue"), ui.btn("Home", "home", "🏠")]))
    lines = []
    for task in tasks[:12]:
        step = jobs.STEPS[task.step]
        if task.id in jobs.running:
            step = "▶ " + step
        if task.id in jobs.running and task.total:
            step += " " + ui.bar(task.done, task.total, 8)
            if task.done and task.started and task.done < task.total:
                left = (time.monotonic() - task.started) / task.done * (task.total - task.done)
                step += f" · ~{duration(left)} left"
        elif task.id not in jobs.running and jobs.eta_seconds(task):
            step += f" · ~{duration(jobs.eta_seconds(task))} wait"
        lines.append((esc(cut(task.manga.title, 40)), esc(task.label), step))
    text = ui.head("📋 Queue") + ui.table(("Manga", "Chapter", "Now"), lines)
    notes = [f"and {len(tasks) - 12} more" if len(tasks) > 12 else "", f"{auto} automatic posts" if auto else ""]
    if any(notes):
        text += ui.foot(", ".join(n for n in notes if n))
    fronting = [t for t in tasks if t.id not in jobs.running and not t.jump][:4]
    await ui.show(bot, target, text, ui.kb(
        *ui.rows([ui.btn(f"⬆ {t.label}", f"qb:{t.id}") for t in fronting], 2),
        *ui.rows([ui.btn(f"Stop {t.label}", f"qx:{t.id}", "❌") for t in tasks[:8]], 2),
        [ui.btn("Refresh", "queue", "🔄"), ui.btn("Stop all", "qa", "⏹", "red")], [ui.btn("Home", "home", "🏠")]))


@button("qx")
async def stop_one(bot, query, tid):
    task = next((t for t in jobs.of_user(query.from_user.id) if t.id == int(tid)), None)
    await ui.toast(query, "Stopped" if task and await jobs.cancel(task) else "That one is finished already.")
    await queue_page(bot, query)


@button("qb")
async def front_one(bot, query, tid):
    task = next((t for t in jobs.of_user(query.from_user.id) if t.id == int(tid)), None)
    await ui.toast(query, "Moved to the front ⬆" if task and await jobs.boost(task)
                   else "That one is finished already.")
    await queue_page(bot, query)


@button("qa")
async def stop_all(bot, query, *_):
    count = await jobs.cancel(*[t for t in jobs.of_user(query.from_user.id) if not t.track])
    await ui.toast(query, f"{count} stopped")
    await queue_page(bot, query)


@command("clean_tasks", "clean_queue", "cancel", "deltask", about="Stop all your downloads", section="Reading")
async def clean(bot, message, link):
    uid = message.from_user.id
    if link.startswith("http"):  # /cancel <link> ends a subscription
        found = [r for r in await db.user_tracks(uid)
                 if link.rstrip("/") in (r["url"].rstrip("/"), engine.site_url(Manga.load(r["manga"])).rstrip("/"))]
        for row in found:
            await db.del_track(row["id"])
        return await ui.send(bot, uid, ui.note(
            f"Unfollowed <b>{esc(found[0]['title'])}</b>." if found else "You do not follow this link."))
    count = await jobs.cancel(*[t for t in jobs.of_user(uid) if not t.track])
    await ui.send(bot, uid, ui.note(f"⏹ {count} download{'s' * (count != 1)} stopped." if count
                                    else "Nothing was waiting."))


@button("stop")
async def stop_batch(bot, query, bid):
    tasks = [t for t in jobs.of_user(query.from_user.id) if t.batch == bid]
    await ui.toast(query, "Stopping…" if await jobs.cancel(*tasks) else "Already finished.")


@button("again")
async def again(bot, query, bid):
    data = await db.ref(f"b{bid}")
    if not data or data["uid"] != query.from_user.id:
        raise Gone("These chapters are no longer known. Please choose them again.")
    await db.put_refs({f"b{bid}": {**data, "uid": 0}})  # one press, one retry
    await ui.toast(query, "Trying again")
    jobs_ = data["jobs"]
    manga = Manga.load(jobs_[0]["manga"])
    status = await ui.send(bot, query.from_user.id, ui.head(f"🔄 {esc(manga.title)}") + ui.note("Trying again…"))
    await jobs.add(query.from_user.id, query.from_user.id, manga,
                   [[Chapter.load(c) for c in job["chapters"]] for job in jobs_],
                   [Manga.load(m) for m in jobs_[0]["backups"]], note=(query.from_user.id, status.id))
