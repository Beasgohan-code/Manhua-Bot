"""Anime downloader mode: search, series, episodes and owner mode switch."""

from __future__ import annotations

import logging

from .. import anime, db, mode, ui
from ..router import OWNER, Gone, button, command
from ..text import cut, digest, esc

log = logging.getLogger("anime.handler")
EPS_PER_PAGE = 24


@command("mode", about="Owner: switch between manga and anime downloader", level=OWNER, section="Owner")
@button("mode", level=OWNER)
async def mode_command(bot, target, value=""):
    value = (value or "").strip().lower()
    if value:
        try:
            await mode.set_mode(value)
        except ValueError:
            return await ui.toast(target, "Use /mode manga or /mode anime", True) if hasattr(target, "data") \
                else await ui.send(bot, target.chat.id, ui.note("Use <code>/mode manga</code> or <code>/mode anime</code>."))
        if hasattr(target, "data"):
            await ui.toast(target, f"Mode: {value}", True)
    text = ui.head("🔀 Bot mode") + ui.kv([
        ("Current mode", mode.label()),
        ("Manga", "📖 Search & download manga from 300+ sites"),
        ("Anime", "🎬 Search & download anime episodes"),
    ]) + ui.note("Only the owner can change the mode. The chosen mode applies to everyone.")
    await ui.show(bot, target, text, ui.kb(
        [ui.btn("📖 Manga", "mode:manga", color="green" if mode.current() == "manga" else None),
         ui.btn("🎬 Anime", "mode:anime", color="green" if mode.current() == "anime" else None)],
        [ui.btn("Home", "home", "🏠")]))


async def run_search(bot, target, query: str) -> None:
    """Search anime and show result buttons."""
    uid = target.from_user.id
    query = (query or "").strip()
    if len(query) < 2:
        return await ui.send(bot, uid, ui.note("Send a longer anime title to search for."))
    from .. import prefs
    choice = await prefs.load(uid)
    adult = bool(choice.get("adult"))
    status = await ui.send(bot, uid, ui.head("🎬 Anime search") + ui.note(
        f"Looking for <b>{esc(cut(query, 80))}</b>…" + (" (including 18+ sources)" if adult else "")))
    try:
        found = await anime.search(query, adult=adult)
    except Exception as exc:
        log.debug("anime search failed: %r", exc)
        found = []
    if not found:
        text = ui.head("🎬 Anime search") + ui.note(
            f"No anime found for <b>{esc(cut(query, 80))}</b>. Try a shorter title or the romaji name.")
        if status:
            await ui.edit(bot, status, text, ui.kb([ui.btn("Try again", "anime", "🔄"), ui.btn("Home", "home", "🏠")]))
        return
    refs, buttons = {}, []
    for index, item in enumerate(found[:18], 1):
        key = "a" + digest(item["id"], 10)
        refs[key] = item
        label = f"{index}. {cut(item['title'], 36)}"
        if item.get("source"):
            label += f" · {cut(item['source'], 12)}"
        buttons.append(ui.btn(label, f"a:{key}:1"))
    await db.put_refs(refs)
    text = ui.head(f"🎬 {esc(cut(query, 80))}") + ui.note(
        f"Found <b>{len(found)}</b> anime" + (" (18+ sources included)" if adult else "") + ". Tap one to see episodes.")
    if status:
        await ui.edit(bot, status, text, ui.kb(*ui.rows(buttons, 2), [ui.btn("Search again", "anime", "🔍"), ui.btn("Home", "home", "🏠")]))


@command("animesources", "vsources", about="List every anime and 18+ video source", section="Reading")
async def anime_sources(bot, message, _):
    from .. import prefs
    adult = bool((await prefs.load(message.from_user.id)).get("adult"))
    rows = anime.sources(adult=adult)
    lines = [(esc(name), "🔞 18+" if is_adult else "✅") for _, name, is_adult in rows]
    text = ui.head("🎬 Anime sources") + ui.note(
        f"I search <b>{len(rows)}</b> sources at once." +
        ("" if adult else " Turn on 18+ in settings to include adult sources.")) + ui.table(("Source", "Type"), lines)
    await ui.send(bot, message.chat.id, text, ui.kb([ui.btn("Search anime", "anime", "🔍", "blue"),
                                                      ui.btn("Settings", "s:look", "⚙️")]))


@command("anime", "an", about="Search anime and download episodes", section="Reading")
async def anime_command(bot, message, query):
    if not (query or "").strip():
        return await ui.send(bot, message.chat.id, ui.head("🎬 Anime") + ui.note(
            "Send an anime title after the command, e.g. <code>/anime one piece</code>."))
    await run_search(bot, message, query)


@button("anime")
async def anime_button(bot, target, *_):
    from ..router import ask

    async def answer(bot, message):
        if not message.text:
            return False
        await run_search(bot, message, message.text.strip())

    await ask(bot, target, ui.head("🎬 Anime search") + ui.note("Send the anime title you want."), answer)


@button("a")
async def open_series(bot, query, key, page="1"):
    data = await db.ref(key)
    if not data:
        raise Gone("This anime result is too old. Search again.")
    info = await anime.series(data["id"])
    if not info:
        raise Gone("This anime could not be loaded right now.")
    episodes = info.get("episodes") or []
    if not episodes:
        return await ui.show(bot, query, ui.head(f"🎬 {esc(info['title'])}") + ui.note("No episodes listed."),
                             ui.kb([ui.btn("Back", "anime", "🔙"), ui.btn("Home", "home", "🏠")]))
    pages = -(-len(episodes) // EPS_PER_PAGE)
    place = max(1, min(int(page), pages))
    part = episodes[(place - 1) * EPS_PER_PAGE:place * EPS_PER_PAGE]
    buttons = [ui.btn(f"E{cut(ep['title'].replace('Episode ', ''), 12)}", f"ae:{key}:{ep['num']}") for ep in part]
    source = data.get("source") or "Anime"
    text = ui.head(f"🎬 {esc(cut(info['title'], 90))}") + ui.kv([
        ("Episodes", len(episodes)),
        ("Source", esc(source)),
        ("Download", "video via yt-dlp"),
    ]) + ui.note("Tap an episode to download and send it here.")
    await ui.show(bot, query, text, ui.kb(*ui.rows(buttons, 4),
        ui.pager(place, pages, lambda n: f"a:{key}:{n}"),
        [ui.btn("Search again", "anime", "🔍"), ui.btn("Home", "home", "🏠")]))


@button("ae")
async def download_episode(bot, query, key, ep):
    data = await db.ref(key)
    if not data:
        raise Gone("This anime result is too old. Search again.")
    uid = query.from_user.id
    status = await ui.send(bot, uid, ui.head(f"🎬 {esc(cut(data['title'], 80))}") + ui.note(
        f"Downloading episode <b>{esc(str(ep))}</b>… this can take a minute."))
    try:
        path = await anime.download_episode(data["id"], str(ep))
        caption = f"🎬 <b>{esc(data['title'])}</b>\nEpisode {esc(str(ep))}"
        sender = getattr(bot, "send_video", None)
        if sender is not None:
            await sender(uid, str(path), caption=caption, supports_streaming=True)
        else:
            await bot.send_document(uid, str(path), caption=caption)
        if status:
            await ui.edit(bot, status, ui.note("✅ Episode sent above."))
    except Exception as exc:
        log.info("anime episode %s %s failed: %r", data.get("id"), ep, exc)
        if status:
            await ui.edit(bot, status, ui.head("⚠️ Download failed") + ui.note(esc(str(exc)[:250])),
                          ui.kb([ui.btn("Back", f"a:{key}:1", "🔙"), ui.btn("Home", "home", "🏠")]))
