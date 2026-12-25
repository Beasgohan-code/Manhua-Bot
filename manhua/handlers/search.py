"""Searching, the page of a manga, its chapters and downloading them."""

from __future__ import annotations

import random
import re
import time
from urllib.parse import urlsplit

from wzgram.enums import ParseMode
from wzgram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQueryResultArticle,
    InputTextMessageContent,
    LinkPreviewOptions,
)

import config

from .. import db, engine, jobs, mode, prefs, ui, watch
from ..engine import SITES, Chapter, Manga, SourceError
from ..router import PLAIN, Gone, ask, button, command
from ..text import cut, digest, esc, num
from . import start

PER_PAGE = 8
CHAPTERS = 28
MERGES = {1: "1", 2: "2", 5: "5", 10: "10", 20: "20", 50: "50"}
FLAGS = {"en": "🇬🇧 English", "es": "🇪🇸 Español", "pt": "🇧🇷 Português",
         "id": "🇮🇩 Indonesia", "18": "🔞 18+"}
_last: dict[int, str] = {}  # the search a user came from, for the way back
_results_page: dict[int, int] = {}  # its results page, so Back lands where you were
_live: dict[int, ui.Live] = {}


# ------------------------------------------------------------------ searching
@command("search", "s", "manga", about="Find a manga on every site at once", section="Reading", everywhere=True, mode="manga")
async def search_command(bot, message, query):
    if mode.current() == "anime" and not ui.is_group(message):
        from . import anime as anime_h
        return await anime_h.run_search(bot, message, query) if query else await anime_h.anime_button(bot, message)
    if ui.is_group(message):
        if not query:
            return await start.in_private(bot, message, "Send me a title in our private chat.", "start")
        key = digest(query.lower())
        await db.put_refs({f"g{key}": {"q": query[:200]}})
        return await start.in_private(
            bot, message, f"Results for <b>{esc(cut(query, 60))}</b> are in our private chat.", f"q_{key}")
    if not query:
        return await find(bot, message)
    await run(bot, message, query)


@button("find")
async def find(bot, target, *_):
    async def answer(bot, message):
        if not message.text:
            return False
        await on_text(bot, message, message.text.strip())

    if mode.current() == "anime":
        return await ask(bot, target, ui.head("🔍 Search") + ui.note(
            "Send the title of an anime, or paste an episode link. I check every source at once."), answer,
            extra=[[ui.btn("Sources", "animesources", "🌐"), ui.btn("My anime", "animesubs", "🔔")]])
    await ask(bot, target, ui.head("🔍 Search") + ui.note(
        "Send the title of a manga, or a link to it. I check every source at once."), answer,
        extra=[[ui.btn("Recent searches", "recent", "🕘"), ui.btn("Surprise me", "lucky", "🎲", "green")]])


async def _remember(uid: int, query: str) -> None:
    """Keep the user's last few searches for one-tap replay."""
    if config.RECENT_SEARCHES <= 0:
        return
    try:
        current = [q for q in (await db.settings(uid)).get("recent", []) if q.lower() != query.lower()]
        current.insert(0, query[:120])
        await db.set_setting(uid, "recent", current[:config.RECENT_SEARCHES])
    except Exception:
        pass


@button("recent")
async def recent_searches(bot, target, *_):
    uid = target.from_user.id
    queries = list((await db.settings(uid)).get("recent", []))[:config.RECENT_SEARCHES]
    if not queries:
        return await ui.show(bot, target, ui.head("🕘 Recent searches") + ui.note(
            "Nothing yet. Search for a title and it will show up here."),
            ui.kb([ui.btn("Search", "find", "🔍", "blue"), ui.btn("Home", "home", "🏠")]))
    buttons = [ui.btn(cut(q, 45), f"rq:{i}") for i, q in enumerate(queries)]
    await ui.show(bot, target, ui.head("🕘 Recent searches") + ui.note(
        "Tap one to search it again."), ui.kb(*ui.rows(buttons, 2),
        [ui.btn("Clear history", "rqc", "🗑", "red"), ui.btn("Home", "home", "🏠")]))


@button("rq")
async def replay_search(bot, query, index):
    uid = query.from_user.id
    queries = list((await db.settings(uid)).get("recent", []))
    try:
        wanted = queries[int(index)]
    except (IndexError, ValueError):
        raise Gone("That search is no longer in your history.") from None
    await run(bot, query, wanted)


@button("rqc")
async def clear_recent(bot, query, *_):
    await db.set_setting(query.from_user.id, "recent", [])
    await ui.toast(query, "History cleared", True)
    await recent_searches(bot, query)


@button("lucky")
@command("random", "lucky", about="Find a random title", section="Reading", mode="manga")
async def surprise_me(bot, query, *_):
    words = ["solo", "love", "magic", "hero", "dragon", "reborn", "villain", "academy"]
    if hasattr(query, "answer"):
        await ui.toast(query, "🎲 Finding something…")
    await run(bot, query, random.choice(words))


async def _remember_view(uid: int, mid: str) -> None:
    try:
        viewed = [m for m in (await db.settings(uid)).get("viewed", []) if m != mid]
        viewed.insert(0, mid)
        await db.set_setting(uid, "viewed", viewed[:10])
    except Exception:
        pass


@command("continue", "resume", about="Open the manga you viewed last", section="Reading", mode="manga")
@button("continue")
async def continue_reading(bot, target, *_):
    uid = target.from_user.id
    viewed = list((await db.settings(uid)).get("viewed", []))
    mid = None
    for candidate in viewed:
        if await db.ref(candidate):
            mid = candidate
            break
    if not mid:
        return await ui.show(bot, target, ui.head("▶️ Continue") + ui.note(
            "Nothing to continue yet. Open a manga and it will appear here."),
            ui.kb([ui.btn("Search", "find", "🔍", "blue"), ui.btn("Home", "home", "🏠")]))
    await open_manga(bot, target, mid)


def _is_direct_media(url: str) -> bool:
    """A pasted link straight to a media file/playlist (anime mode downloads it)."""
    return urlsplit(url).path.lower().endswith((".m3u8", ".mp4", ".mkv", ".webm", ".mov"))


async def on_text(bot, message, text: str) -> None:
    link = re.search(r"https?://\S+", text)
    if mode.current() == "anime" and not link:
        from . import anime as anime_h
        return await anime_h.run_search(bot, message, text[:120])
    if link:
        url = link.group(0)
        if mode.current() == "anime":
            from . import anime as anime_h
            if _is_direct_media(url):
                return await anime_h.download_direct_link(bot, message, url)
            return await anime_h.open_anime_link(bot, message, url)
        from .downloads import open_link  # lives with the download handlers; avoids a cycle
        return await open_link(bot, message, url)
    if len(text) < 2:
        return await ui.send(bot, message.chat.id, ui.note("That is too short to search for."))
    await run(bot, message, text[:120])


PLAIN["text"] = on_text


def _progress(query: str, answered: int, total: int, found: list[Manga], elapsed: int = 0) -> str:
    text = ui.head(f"🔍 {esc(cut(query, 80))}")
    text += f"<tg-thinking>{answered} of {total} sites have answered · {elapsed}s</tg-thinking>"
    groups = engine.group_results(query, found)[:6]
    if groups:
        text += ui.table(None, [(esc(cut(g[0].title, 60)), _sites(g)) for g in groups])
    return text


def _sites(group: list[Manga]) -> str:
    names = list(dict.fromkeys(engine.site_name(m.site) for m in group))
    return esc(names[0]) + (f" +{len(names) - 1}" if len(names) > 1 else "")


async def run(bot, target, query: str, sites: list[str] | None = None) -> None:
    """Search and show what is found while the slower sites are still answering."""
    uid = target.from_user.id
    choice = await prefs.load(uid)
    keys = sites or engine.pick_sites(choice["langs"], choice["adult"])
    if uid in _live:
        _live[uid].stopped = True
    live = _live[uid] = ui.Live(bot, uid)
    found: list[Manga] = []
    answered = 0
    t0 = time.monotonic()
    try:
        await live.start(_progress(query, 0, len(keys), [], 0))
        results = engine.search_all(query, keys, 30 if sites else 14)
        try:
            async for _, mangas in results:
                answered += 1
                found += mangas
                if live.stopped:
                    break
                await live.update(_progress(query, answered, len(keys), found, int(time.monotonic() - t0)))
        finally:
            await results.aclose()
        groups = engine.group_results(query, found)[:60]
        qid = "q" + digest(f"{query.lower()}|{','.join(sites or [])}|{uid}")
        await db.put_refs({
            **{m.id: m.dump() for g in groups for m in g},
            qid: {"q": query, "sites": sites, "groups": [[m.id for m in g] for g in groups], "asked": answered,
                  "took": max(1, round(time.monotonic() - t0)), "down": answered == 0},
        })
        _last[uid] = qid
        _results_page[uid] = 1
        await _remember(uid, query)
        text, markup = await _results(qid, 1, uid)
        await live.finish(text, markup)
    finally:
        live.close()
        if _live.get(uid) is live:
            del _live[uid]


async def on_stop(bot, stopped) -> None:
    """The stop button of a streamed draft: show what was found so far."""
    live = ui.Live.open.get(stopped.draft_id)
    if live:
        live.stopped = True


# ------------------------------------------------------------------ inline search
async def inline(bot, iq) -> None:
    """@botname solo leveling in any chat: results that open the manga in the bot."""
    uid = iq.from_user.id
    query = (iq.query or "").strip()
    if len(query) < 2 or (await db.user(uid))["banned"]:
        return await iq.answer([], cache_time=5, is_personal=True,
                               switch_pm_text="Type a manga name to search",
                               switch_pm_parameter="find")
    choice = await prefs.load(uid)
    keys = engine.pick_sites(choice["langs"], choice["adult"], skip_down=False)
    found: list[Manga] = []
    started = time.monotonic()
    results = engine.search_all(query, keys, 8)
    try:
        async for _, mangas in results:  # keep what answered within a few seconds
            found += mangas
            if time.monotonic() - started > 6 or len(found) >= 60:
                break
    except Exception:
        pass
    finally:
        await results.aclose()
    groups = engine.group_results(query, found)[:48]
    if groups:
        await db.put_refs({m.id: m.dump() for group in groups for m in group})
    else:
        return await iq.answer([], cache_time=5, is_personal=True,
                               switch_pm_text=f'No matches for "{query[:60]}" — search in the bot',
                               switch_pm_parameter="find")
    answers = []
    for group in groups:
        manga = group[0]
        names = list(dict.fromkeys(engine.site_name(m.site) for m in group))
        answers.append(InlineQueryResultArticle(
            id=manga.id,
            title=manga.title,
            description=", ".join(names[:4]) + (f" +{len(names) - 4} more" if len(names) > 4 else ""),
            thumb_url=manga.poster if manga.poster and manga.poster.startswith("http") else None,
            input_message_content=InputTextMessageContent(
                message_text=f"📖 <b>{esc(cut(manga.title, 200))}</b>\n<blockquote>{esc(', '.join(names[:6]))}</blockquote>",
                parse_mode=ParseMode.HTML, link_preview_options=LinkPreviewOptions(is_disabled=True)),
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(
                "Open in the bot", url=f"https://t.me/{bot.me.username}?start=m_{manga.id}")]]),
        ))
    await iq.answer(answers, cache_time=60, is_personal=True)



async def _results(qid: str, page: int, uid: int) -> tuple[str, object]:
    data = await db.ref(qid)
    if not data:
        raise Gone("This search is too old. Please send the title again.")
    groups = data["groups"]
    if not groups:
        if data.get("down"):
            text = ui.head("📡 No site answered") + ui.note(
                "Every site I asked timed out or is unreachable right now — that happens on some "
                "networks. Wait a moment and try again, or search one site directly.")
            return text, ui.kb([ui.btn("Try again", f"sr:{qid}", "🔄", "green"),
                                ui.btn("Search one site", f"w:{qid}", "🌐", "blue")],
                               [ui.btn("Languages and 18+", "s:look", "⚙️"), ui.btn("Home", "home", "🏠")])
        text = ui.head("🔍 Nothing found") + ui.note(
            f"No site knows <b>{esc(cut(data['q'], 80))}</b>. Try fewer words or the English title.")
        return text, ui.kb([ui.btn("Search one site", f"w:{qid}", "🌐", "blue")],
                           [ui.btn("Languages and 18+", "s:look", "⚙️"), ui.btn("Home", "home", "🏠")])
    pages = -(-len(groups) // PER_PAGE)
    page = max(1, min(page, pages))
    lines, buttons = [], []
    page_groups = groups[(page - 1) * PER_PAGE:page * PER_PAGE]
    loaded = await db.batch_refs([i for g in page_groups for i in g])  # one query, not one per result
    for index, ids in enumerate(page_groups, (page - 1) * PER_PAGE + 1):
        mangas = [Manga.load(loaded[i]) for i in ids if i in loaded]
        if not mangas:
            continue
        names = list(dict.fromkeys(engine.site_name(m.site) for m in mangas))
        shown = ", ".join(names[:3]) + (f" +{len(names) - 3}" if len(names) > 3 else "")
        lines.append((index, f"<b>{esc(cut(mangas[0].title, 80))}</b>", esc(shown)))
        buttons.append(ui.btn(f"{index}. {cut(mangas[0].title, 45)}", f"m:{mangas[0].id}:{qid}"))
    text = ui.head(f"🔍 {esc(cut(data['q'], 80))}") + ui.table(("#", "Title", "Sites"), lines)
    took = f" · searched in {data['took']}s" if data.get("took") else ""
    text += ui.foot(f"{len(groups)} title{'s' * (len(groups) != 1)} on {data['asked']} sites{took}")
    return text, ui.kb(*ui.rows(buttons, 1), ui.pager(page, pages, lambda n: f"r:{qid}:{n}"),
                       [ui.btn("Search one site", f"w:{qid}", "🌐"), ui.btn("Home", "home", "🏠")])


@button("sr")
async def retry_search(bot, query, qid):
    data = await db.ref(qid)
    if not data:
        raise Gone("This search is too old. Please send the title again.")
    await run(bot, query, data["q"], data.get("sites"))


@button("r")
async def results(bot, query, qid, page="1"):
    _last[query.from_user.id] = qid
    _results_page[query.from_user.id] = int(page)
    await ui.show(bot, query, *await _results(qid, int(page), query.from_user.id))


# ------------------------------------------------------------------ one site only
@button("w")
async def one_site(bot, query, qid, lang="", page="1"):
    """Language first, then the site."""
    uid = query.from_user.id
    data = await db.ref(qid)
    if not data:
        raise Gone("This search is too old. Please send the title again.")
    choice = await prefs.load(uid)
    lang = lang or (choice["langs"] or ["en"])[0]
    keys = [s.key for s in SITES.values() if (s.adult if lang == "18" else s.lang == lang and not s.adult)]
    keys.sort(key=lambda k: engine.health.is_down(k))
    pages = -(-len(keys) // 21)
    number = max(1, min(int(page), pages))
    buttons = [ui.btn(("🔴 " if engine.health.is_down(k) else "") + engine.site_name(k), f"ws:{qid}:{k}")
               for k in keys[(number - 1) * 21:number * 21]]
    tabs = [ui.btn(name, f"w:{qid}:{code}", color="blue" if code == lang else None) for code, name in FLAGS.items()]
    await ui.show(bot, query, ui.head("🌐 Search one site") + ui.note(
        f"Where should I look for <b>{esc(cut(data['q'], 80))}</b>? Sites with a red dot did not answer lately."),
        ui.kb(tabs, *ui.rows(buttons, 3), ui.pager(number, pages, lambda n: f"w:{qid}:{lang}:{n}"),
              [ui.btn("Back", f"r:{qid}:1", "🔙")]))


@button("ws")
async def search_site(bot, query, qid, site):
    data = await db.ref(qid)
    if not data or site not in SITES:
        raise Gone("This search is too old. Please send the title again.")
    await ui.toast(query, f"Searching {engine.site_name(site)}…")
    found = await engine.search(site, data["q"], 30)
    if not found:
        return await ui.show(bot, query, ui.head(f"🌐 {esc(engine.site_name(site))}") + ui.note(
            f"Nothing for <b>{esc(cut(data['q'], 80))}</b> on this site. "
            "Try another site, or go back to all the results."),
            ui.kb([ui.btn("Choose another site", f"w:{qid}", "🌐", "blue"),
                   ui.btn("All results", f"r:{qid}:1", "🔙")]))
    groups = engine.group_results(data["q"], found)[:60]
    new = "q" + digest(f"{data['q'].lower()}|{site}|{query.from_user.id}")
    await db.put_refs({**{m.id: m.dump() for g in groups for m in g},
                       new: {"q": data["q"], "sites": [site], "groups": [[m.id for m in g] for g in groups],
                             "asked": 1}})
    await results(bot, query, new)


# ------------------------------------------------------------------ a manga
async def load(mid: str) -> Manga:
    data = await db.ref(mid)
    if not data:
        raise Gone("This button is too old. Please search again.")
    return Manga.load(data)


async def siblings(uid: int, manga: Manga) -> list[Manga]:
    """The same manga on other sites, from the user's last search."""
    data = await db.ref(_last.get(uid, "")) or {}
    for ids in data.get("groups", []):
        if manga.id in ids:
            loaded = await db.batch_refs([i for i in ids if i != manga.id])
            others = [Manga.load(loaded[i]) for i in ids if i != manga.id and i in loaded]
            best: dict[str, Manga] = {}
            for other in others:
                if other.site != manga.site:
                    best.setdefault(other.site, other)
            return sorted(best.values(), key=lambda m: engine.health.is_down(m.site))
    return []


FACTS = (("Status", "status"), ("Type", "type"), ("Genres", "genres", "genre"), ("Author", "author", "authors"),
         ("Artist", "artist", "artists"), ("Rating", "rating", "ratings", "score"),
         ("Year", "year", "released", "release"))


@button("m")
async def open_manga(bot, target, mid, qid=""):
    uid = target.from_user.id
    if qid:
        _last[uid] = qid
    manga = await load(mid)
    await _remember_view(uid, mid)
    if hasattr(target, "data"):
        await ui.toast(target, "Opening…")
    others = await siblings(uid, manga)
    try:
        manga, chapters = await engine.details(manga)
    except SourceError as exc:
        return await ui.show(bot, target, ui.head(f"⚠️ {esc(cut(manga.title, 100))}") + ui.note(
            f"{esc(engine.site_name(manga.site))}: {esc(str(exc))}." + (" Another site may work." if others else "")),
            ui.kb(*ui.rows([ui.btn(engine.site_name(m.site), f"m:{m.id}") for m in others[:12]], 3),
                  [ui.btn("Try again", f"m:{mid}", "🔄"), _back(uid)]))
    await _manga_page(bot, target, manga, chapters, others)


async def _manga_page(bot, target, manga: Manga, chapters: list[Chapter], others: list[Manga]) -> None:
    uid, mid = target.from_user.id, manga.id
    await db.put_refs({mid: manga.dump()})  # so the Share link below keeps working
    if not chapters:
        return await ui.show(bot, target, ui.head(esc(cut(manga.title, 150))) + ui.note(
            f"{esc(engine.site_name(manga.site))} lists no chapters for this manga right now. "
            + ("Another site may have them — tap one below." if others else "Try again later, or search the title again.")),
            ui.kb(*ui.rows([ui.btn(engine.site_name(m.site), f"m:{m.id}") for m in others[:12]], 3),
                  [ui.btn("Open site", url=engine.site_url(manga), icon="🔗"), _back(uid)]))
    unique = _select(chapters, 0)
    facts = [("Site", esc(engine.site_name(manga.site))), ("Chapters", len(unique)),
             ("Latest", esc(cut(chapters[0].title, 60)))]
    for title, *names in FACTS:
        value = next((manga.info[n] for n in names if manga.info.get(n)), None)
        if value:
            facts.append((title, esc(cut(value, 120))))
    text = ui.head(esc(cut(manga.title, 150))) + ui.kv(facts)
    if manga.info.get("summary"):
        text += ui.details("📝 Summary", f"<p>{esc(cut(manga.info['summary'], 1200))}</p>")
    row = await db.find_track(uid, uid, manga.site, manga.url)
    saved_page = (await db.settings(uid)).get(f"cp:{mid}") or 1  # back to the chapter page you left
    markup = ui.kb(
        [ui.btn(f"Chapters ({len(unique)})", f"c:{mid}:{saved_page}", "📖", "blue"),
         ui.btn(f"Get {chapters[0].label}", f"d:{mid}:{chapters[0].key}", "📥", "green")],
        [ui.btn("Following", f"t:{row['id']}", "🔔", "green") if row else ui.btn("Follow", f"f:{mid}", "🔔"),
         ui.btn("Post to a channel", f"p:{mid}", "📢")],
        [others and ui.btn(f"Other sites ({len(others)})", f"o:{mid}", "🌐"),
         ui.btn("Open site", url=engine.site_url(manga), icon="🔗")],
        [_back(uid), ui.btn("Share", copy_text=f"https://t.me/{bot.me.username}?start=m_{mid}", icon="🔗")],
    )
    await ui.show(bot, target, text, markup, await jobs.card(manga), manga.poster)


def _back(uid: int):
    return (ui.btn("Results", f"r:{_last[uid]}:{_results_page.get(uid, 1)}", "🔙")
            if uid in _last else ui.btn("Home", "home", "🏠"))


@button("o")
async def other_sites(bot, query, mid):
    manga = await load(mid)
    others = await siblings(query.from_user.id, manga)
    if not others:
        raise Gone("I only found it on this site.")
    await ui.show(bot, query, ui.head(f"🌐 {esc(cut(manga.title, 100))}") + ui.note(
        f"You are on <b>{esc(engine.site_name(manga.site))}</b>. "
        f"{len(others)} other site{'s' * (len(others) != 1)} {'has' if len(others) == 1 else 'have'} it too. "
        "When a download fails, I try them on my own."),
        ui.kb(*ui.rows([ui.btn(engine.site_name(m.site), f"m:{m.id}") for m in others[:30]], 3),
              [ui.btn("Back", f"m:{mid}", "🔙")]))


@button("f")
async def follow(bot, query, mid):
    uid = query.from_user.id
    manga = await load(mid)
    manga, chapters = await engine.details(manga)
    others = await siblings(uid, manga)
    await watch.follow(uid, uid, manga, chapters, None, others[:4], bot=bot)
    await ui.toast(query, "New chapters will be sent to you here.", True)
    await _manga_page(bot, query, manga, chapters, others)


# ------------------------------------------------------------------ chapters
def _groups(chapters: list[Chapter]) -> list[str]:
    return sorted({c.group for c in chapters if c.group}, key=str.lower)


def _select(chapters: list[Chapter], group: int) -> list[Chapter]:
    """Each chapter once, newest first; only those of one scanlation group if one is chosen."""
    names = _groups(chapters)
    if 0 < group <= len(names):
        chapters = [c for c in chapters if c.group == names[group - 1]]
    seen: dict[str, Chapter] = {}
    for chapter in chapters:
        seen.setdefault(chapter.ident, chapter)
    return list(seen.values())


@button("c")
async def chapter_list(bot, target, mid, page="1", group="0"):
    uid = target.from_user.id
    manga, chapters = await engine.details(await load(mid))
    number, names = int(group), _groups(chapters)
    shown = _select(chapters, number)
    if not shown:
        raise Gone("This source lists no chapters for it right now.")
    pages = -(-len(shown) // CHAPTERS)
    place = max(1, min(int(page), pages))
    await db.set_setting(uid, f"cp:{mid}", place)
    part = shown[(place - 1) * CHAPTERS:place * CHAPTERS]
    merge = (await prefs.load(uid))["merge"]
    links_on = bool((await db.settings(uid)).get("manga_links"))
    wide = 4 if all(len(c.label) <= 8 for c in part) else 2
    text = ui.head(f"📖 {esc(cut(manga.title, 100))}") + ui.kv([
        ("Chapters", f"{len(shown)}, from {num(shown[-1].number)} to {num(shown[0].number)}"
         if shown[0].number is not None and shown[-1].number is not None else len(shown)),
        ("Group", esc(names[number - 1]) if number else None),
        ("Per file", f"{merge} chapter{'s' * (merge != 1)}"),
    ]) + ui.note("🔗 Links mode is ON — tapping a chapter sends its page links instead of downloading."
                 if links_on else
                 "Tap a chapter to get it, or take several at once with the buttons below.")
    many = len(part) > 1
    await ui.show(bot, target, text, ui.kb(
        *ui.rows([ui.btn(c.label, f"d:{mid}:{c.key}") for c in part], wide),
        ui.pager(place, pages, lambda n: f"c:{mid}:{n}:{number}"),
        [many and ui.btn(f"These {len(part)}", f"dp:{mid}:{place}:{number}", "📥", "green"),
         len(shown) > len(part) and ui.btn(f"All {len(shown)}", f"da:{mid}:{number}", "📚", "green")],
        [many and ui.btn("Choose numbers", f"dn:{mid}:{number}", "🔢"),
         many and ui.btn(f"Per file: {merge}", f"cm:{mid}:{place}:{number}", "🗂")],
        [ui.btn(f"Page links: {'ON' if links_on else 'off'}", f"ml:{mid}:{place}:{number}", "🔗",
                "green" if links_on else None)],
        [len(names) > 1 and ui.btn("Group: " + (cut(names[number - 1], 20) if number else "all"), f"g:{mid}:1", "👥"),
         ui.btn("Back", f"m:{mid}", "🔙")],
    ))


@button("ml")
async def toggle_links(bot, query, mid, page="1", group="0"):
    """Links mode: tapping a chapter sends its page URLs instead of downloading."""
    uid = query.from_user.id
    on = not bool((await db.settings(uid)).get("manga_links"))
    await db.set_setting(uid, "manga_links", on)
    await ui.toast(query, "🔗 Page links ON — tap a chapter to get its links" if on
                   else "Page links off — chapters download again", True)
    await chapter_list(bot, query, mid, page, group)


@button("cm")
async def change_merge(bot, query, mid, page, group):
    uid = query.from_user.id
    now = (await prefs.load(uid))["merge"]
    options = list(MERGES)
    now = options[(options.index(now) + 1) % len(options)] if now in options else 1
    await db.set_setting(uid, "merge", now)
    await ui.toast(query, f"{now} chapter{'s' * (now != 1)} per file")
    await chapter_list(bot, query, mid, page, group)


@button("g")
async def group_list(bot, query, mid, page="1"):
    _, chapters = await engine.details(await load(mid))
    names = _groups(chapters)
    count = {name: sum(c.group == name for c in chapters) for name in names}
    pages = max(1, -(-len(names) // 20))
    place = max(1, min(int(page), pages))
    buttons = [ui.btn(f"{cut(name, 28)} ({count[name]})", f"c:{mid}:1:{i}")
               for i, name in enumerate(names, 1)][(place - 1) * 20:place * 20]
    saved = (await db.settings(query.from_user.id)).get(f"cp:{mid}") or 1
    await ui.show(bot, query, ui.head("👥 Translation groups") + ui.note(
        "Choose one to see only its chapters. With all groups, each chapter is listed once."),
        ui.kb([ui.btn("All groups", f"c:{mid}:1:0", "📚", "blue")], *ui.rows(buttons, 2),
              ui.pager(place, pages, lambda n: f"g:{mid}:{n}"), [ui.btn("Back", f"c:{mid}:{saved}", "🔙")]))
