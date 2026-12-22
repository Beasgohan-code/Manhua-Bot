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

from .. import db, engine, jobs, prefs, ui, watch
from ..engine import SITES, Chapter, Manga, SourceError
from ..router import PLAIN, Gone, ask, button, command
from ..text import cut, digest, duration, esc, norm_title, num, num_range, parse_picks
from . import start

PER_PAGE = 8
CHAPTERS = 28
MERGES = {1: "1", 2: "2", 5: "5", 10: "10", 20: "20", 50: "50"}
FLAGS = {"en": "🇬🇧 English", "es": "🇪🇸 Español", "18": "🔞 18+"}
_last: dict[int, str] = {}  # the search a user came from, for the way back
_live: dict[int, ui.Live] = {}


# ------------------------------------------------------------------ searching
@command("random", "surprise", about="A random manga from a random site", section="Reading")
async def random_manga(bot, message, _):
    uid = message.from_user.id
    choice = await prefs.load(uid)
    sites = engine.pick_sites(choice["langs"], choice["adult"])
    random.shuffle(sites)
    for site in sites[:4]:
        try:
            found = await engine.search(site, engine.PROBES[engine.SITES[site].lang][0])
        except SourceError:
            continue
        if found:
            manga = random.choice(found)
            await db.put_refs({manga.id: manga.dump()})
            return await open_manga(bot, message, manga.id)
    await ui.send(bot, uid, ui.head("🎲 Random") + ui.note(
        "Every site I tried came up empty. Try /random again in a moment."))


@command("search", "s", "manga", about="Find a manga on every site at once", section="Reading", everywhere=True)
async def search_command(bot, message, query):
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

    await ask(bot, target, ui.head("🔍 Search") + ui.note("Send the title of a manga, or a link to it."), answer)


async def on_text(bot, message, text: str) -> None:
    link = re.search(r"https?://\S+", text)
    if link:
        return await open_link(bot, message, link.group(0))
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
    names = list(dict.fromkeys(SITES[m.site].name for m in group))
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
    answers = []
    for group in groups:
        manga = group[0]
        names = list(dict.fromkeys(SITES[m.site].name for m in group))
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
    for index, ids in enumerate(groups[(page - 1) * PER_PAGE:page * PER_PAGE], (page - 1) * PER_PAGE + 1):
        mangas = [Manga.load(m) for m in [await db.ref(i) for i in ids] if m]
        if not mangas:
            continue
        names = list(dict.fromkeys(SITES[m.site].name for m in mangas))
        shown = ", ".join(names[:3]) + (f" +{len(names) - 3}" if len(names) > 3 else "")
        lines.append((index, f"<b>{esc(cut(mangas[0].title, 80))}</b>", esc(shown)))
        buttons.append(ui.btn(f"{index}. {cut(mangas[0].title, 45)}", f"m:{mangas[0].id}:{qid}"))
    text = ui.head(f"🔍 {esc(cut(data['q'], 80))}") + ui.table(("#", "Title", "Sites"), lines)
    took = f" · searched in {data['took']}s" if data.get("took") else ""
    text += ui.foot(f"{len(groups)} title{'s' * (len(groups) != 1)} on {data['asked']} sites{took}")
    return text, ui.kb(*ui.rows(buttons, 1), ui.pager(page, pages, lambda n: f"r:{qid}:{n}"),
                       [ui.btn("Random result", f"rr:{qid}", "🎲"), ui.btn("Search one site", f"w:{qid}", "🌐"),
                        ui.btn("Home", "home", "🏠")])


@button("rr")
async def random_result(bot, query, qid):
    """One result at random from a finished search."""
    data = await db.ref(qid)
    groups = (data or {}).get("groups") or []
    if not groups:
        raise Gone("This search is too old. Please send the title again.")
    await open_manga(bot, query, random.choice(groups)[0], qid)


@button("sr")
async def retry_search(bot, query, qid):
    data = await db.ref(qid)
    if not data:
        raise Gone("This search is too old. Please send the title again.")
    await run(bot, query, data["q"], data.get("sites"))


@button("r")
async def results(bot, query, qid, page="1"):
    _last[query.from_user.id] = qid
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
    buttons = [ui.btn(("🔴 " if engine.health.is_down(k) else "") + SITES[k].name, f"ws:{qid}:{k}")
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
    await ui.toast(query, f"Searching {SITES[site].name}…")
    found = await engine.search(site, data["q"], 30)
    if not found:
        return await ui.send(bot, query.from_user.id, ui.note(
            f"{esc(SITES[site].name)} has nothing for <b>{esc(cut(data['q'], 80))}</b>."))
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
            others = [Manga.load(m) for m in [await db.ref(i) for i in ids if i != manga.id] if m]
            best: dict[str, Manga] = {}
            for other in others:
                if other.site != manga.site:
                    best.setdefault(other.site, other)
            return list(best.values())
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
    if hasattr(target, "data"):
        await ui.toast(target, "Opening…")
    others = await siblings(uid, manga)
    try:
        manga, chapters = await engine.details(manga)
    except SourceError as exc:
        return await ui.show(bot, target, ui.head(f"⚠️ {esc(cut(manga.title, 100))}") + ui.note(
            f"{esc(SITES[manga.site].name)}: {esc(str(exc))}." + (" Another site may work." if others else "")),
            ui.kb(*ui.rows([ui.btn(SITES[m.site].name, f"m:{m.id}") for m in others[:12]], 3),
                  [ui.btn("Try again", f"m:{mid}", "🔄"), _back(uid)]))
    await _manga_page(bot, target, manga, chapters, others)


async def _manga_page(bot, target, manga: Manga, chapters: list[Chapter], others: list[Manga]) -> None:
    uid, mid = target.from_user.id, manga.id
    await db.put_refs({mid: manga.dump()})  # so the Share link below keeps working
    unique = _select(chapters, 0)
    facts = [("Site", esc(SITES[manga.site].name)), ("Chapters", len(unique)),
             ("Latest", esc(cut(chapters[0].title, 60)))]
    for title, *names in FACTS:
        value = next((manga.info[n] for n in names if manga.info.get(n)), None)
        if value:
            facts.append((title, esc(cut(value, 120))))
    text = ui.head(esc(cut(manga.title, 150))) + ui.kv(facts)
    if manga.info.get("summary"):
        text += ui.details("📝 Summary", f"<p>{esc(cut(manga.info['summary'], 1200))}</p>")
    row = await db.find_track(uid, uid, manga.site, manga.url)
    markup = ui.kb(
        [ui.btn(f"Chapters ({len(unique)})", f"c:{mid}:1", "📖", "blue"),
         ui.btn(f"Get {chapters[0].label}", f"d:{mid}:{chapters[0].key}", "📥", "green")],
        [ui.btn("Following", f"t:{row['id']}", "🔔", "green") if row else ui.btn("Follow", f"f:{mid}", "🔔"),
         ui.btn("Post to a channel", f"p:{mid}", "📢")],
        [others and ui.btn(f"Other sites ({len(others)})", f"o:{mid}", "🌐"),
         ui.btn("Open site", url=engine.site_url(manga), icon="🔗")],
        [_back(uid), ui.btn("Share", copy_text=f"https://t.me/{bot.me.username}?start=m_{mid}", icon="🔗")],
    )
    await ui.show(bot, target, text, markup, await jobs.card(manga), manga.poster)


def _back(uid: int):
    return ui.btn("Results", f"r:{_last[uid]}:1", "🔙") if uid in _last else ui.btn("Home", "home", "🏠")


@button("o")
async def other_sites(bot, query, mid):
    manga = await load(mid)
    others = await siblings(query.from_user.id, manga)
    if not others:
        raise Gone("I only found it on this site.")
    await ui.show(bot, query, ui.head(f"🌐 {esc(cut(manga.title, 100))}") + ui.note(
        f"You are on <b>{esc(SITES[manga.site].name)}</b>. These sites have it too. "
        "When a download fails, I try them on my own."),
        ui.kb(*ui.rows([ui.btn(SITES[m.site].name, f"m:{m.id}") for m in others[:30]], 3),
              [ui.btn("Back", f"m:{mid}", "🔙")]))


@button("f")
async def follow(bot, query, mid):
    uid = query.from_user.id
    manga = await load(mid)
    manga, chapters = await engine.details(manga)
    others = await siblings(uid, manga)
    await watch.follow(uid, uid, manga, chapters, None, others[:4])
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
    pages = -(-len(shown) // CHAPTERS)
    place = max(1, min(int(page), pages))
    part = shown[(place - 1) * CHAPTERS:place * CHAPTERS]
    merge = (await prefs.load(uid))["merge"]
    wide = 4 if all(len(c.label) <= 8 for c in part) else 2
    text = ui.head(f"📖 {esc(cut(manga.title, 100))}") + ui.kv([
        ("Chapters", f"{len(shown)}, from {num(shown[-1].number)} to {num(shown[0].number)}"
         if shown[0].number is not None and shown[-1].number is not None else len(shown)),
        ("Group", esc(names[number - 1]) if number else None),
        ("Per file", f"{merge} chapter{'s' * (merge != 1)}"),
    ]) + ui.note("Tap a chapter to get it, or take several at once with the buttons below.")
    many = len(part) > 1
    await ui.show(bot, target, text, ui.kb(
        *ui.rows([ui.btn(c.label, f"d:{mid}:{c.key}") for c in part], wide),
        ui.pager(place, pages, lambda n: f"c:{mid}:{n}:{number}"),
        [many and ui.btn(f"These {len(part)}", f"dp:{mid}:{place}:{number}", "📥", "green"),
         len(shown) > len(part) and ui.btn(f"All {len(shown)}", f"da:{mid}:{number}", "📚", "green")],
        [many and ui.btn("Choose numbers", f"dn:{mid}:{number}", "🔢"),
         many and ui.btn(f"Per file: {merge}", f"cm:{mid}:{place}:{number}", "🗂")],
        [len(names) > 1 and ui.btn("Group: " + (cut(names[number - 1], 20) if number else "all"), f"g:{mid}:1", "👥"),
         ui.btn("Back", f"m:{mid}", "🔙")],
    ))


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
    await ui.show(bot, query, ui.head("👥 Translation groups") + ui.note(
        "Choose one to see only its chapters. With all groups, each chapter is listed once."),
        ui.kb([ui.btn("All groups", f"c:{mid}:1:0", "📚", "blue")], *ui.rows(buttons, 2),
              ui.pager(place, pages, lambda n: f"g:{mid}:{n}"), [ui.btn("Back", f"c:{mid}:1", "🔙")]))


# ------------------------------------------------------------------ downloading
async def queue_up(bot, target, manga: Manga, chapters: list[Chapter], merge: int = 1) -> None:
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
    status = await ui.send(bot, uid, ui.head(f"📥 {esc(manga.title)}") + ui.note(
        esc(hint) or f"Added {len(groups)} file{'s' * (len(groups) != 1)} to the queue."))
    others = await siblings(uid, manga)
    batch = await jobs.add(uid, uid, manga, groups, others[:4], note=(uid, status.id) if status else None)
    if hint:
        batch.hints.append(hint)
    if not batch.total and status:
        await ui.edit(bot, status, ui.note("ℹ️ That is already in your queue."),
                      ui.kb([ui.btn("Queue", "queue", "📋")]))


@button("d")
async def get_one(bot, query, mid, key):
    manga, chapters = await engine.details(await load(mid))
    chapter = next((c for c in chapters if c.key == key), None)
    if chapter is None:
        raise Gone("The site no longer lists this chapter.")
    await ui.toast(query, f"{chapter.label} is on its way")
    await queue_up(bot, query, manga, [chapter])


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
@command("test_dl", "dl", about="Download a chapter by its link", section="Reading")
async def by_link(bot, message, link):
    if not link.startswith("http"):
        return await ui.send(bot, message.chat.id, ui.note("Send the link with it: <code>/dl https://…</code>"))
    await open_link(bot, message, link.split()[0])


async def open_link(bot, message, url: str) -> None:
    manga = await engine.from_url(url)
    if manga is None:
        return await ui.send(bot, message.chat.id, ui.head("🔗 Unknown site") + ui.note(
            f"I cannot read <b>{esc(urlsplit(url).hostname or url)}</b>. "
            "Send me the title instead and I look on the sites I know."))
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
        return await ui.show(bot, target, ui.head("📋 Queue") + ui.note("Nothing is waiting."),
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
        lines.append((esc(cut(task.manga.title, 40)), esc(task.label), step))
    text = ui.head("📋 Queue") + ui.table(("Manga", "Chapter", "Now"), lines)
    notes = [f"and {len(tasks) - 12} more" if len(tasks) > 12 else "", f"{auto} automatic posts" if auto else ""]
    if any(notes):
        text += ui.foot(", ".join(n for n in notes if n))
    await ui.show(bot, target, text, ui.kb(
        *ui.rows([ui.btn(f"Stop {t.label}", f"qx:{t.id}", "❌") for t in tasks[:8]], 2),
        [ui.btn("Refresh", "queue", "🔄"), ui.btn("Stop all", "qa", "⏹", "red")], [ui.btn("Home", "home", "🏠")]))


@button("qx")
async def stop_one(bot, query, tid):
    task = next((t for t in jobs.of_user(query.from_user.id) if t.id == int(tid)), None)
    await ui.toast(query, "Stopped" if task and await jobs.cancel(task) else "That one is finished already.")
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


def same(a: str, b: str) -> bool:
    return norm_title(a) == norm_title(b)
