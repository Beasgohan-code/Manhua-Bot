"""Anime downloader mode: search, series, episodes and owner mode switch."""

from __future__ import annotations

import asyncio
import logging

import config
from .. import anime, anime_watch, anilist, db, mode, prefs, ui
from ..router import OWNER, Gone, button, command
from ..text import cut, digest, esc

log = logging.getLogger("anime.handler")
EPS_PER_PAGE = 36
QUALITIES = [("480", "📱 480p"), ("720", "💾 720p"), ("1080", "🔥 1080p"), ("best", "✨ Best")]
QUALITY_LABELS = dict(QUALITIES)
BATCH_WORKERS = 2  # episodes downloaded at once for "all episodes"


def _speed_text(bps: float) -> str:
    if not bps or bps <= 0:
        return "—"
    return f"{bps / 1048576:.1f} MB/s" if bps >= 1048576 else f"{bps / 1024:.0f} KB/s"


def _eta_text(seconds: float) -> str:
    if not seconds or seconds <= 0:
        return "—"
    seconds = int(seconds)
    return f"{seconds // 60}m {seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"


def _size_text(size: float) -> str:
    size = float(size or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return "—"


def _progress_html(title: str, ep: str, quality: str, p: dict) -> str:
    pct = float(p.get("pct") or 0)
    done = p.get("done") or 0
    total = p.get("total") or 0
    rows = [
        ("Episode", esc(str(ep))),
        ("Quality", esc(str(quality))),
        ("Engine", esc(str(p.get("engine") or "yt-dlp"))),
        ("Progress", f"{ui.bar(pct, 12)} {pct:.0f}%"),
        ("Downloaded", f"{_size_text(done)} / {_size_text(total)}" if total else _size_text(done)),
        ("Speed", _speed_text(p.get("speed") or 0)),
        ("ETA", _eta_text(p.get("eta") or 0)),
    ]
    return ui.head(f"📥 {esc(cut(title, 70))}") + ui.kv(rows)


async def _live_progress(bot, chat: int, title: str, ep: str, quality: str, state: dict):
    """Edit the status message every ~2s while the download runs (runs until cancelled)."""
    while True:
        await asyncio.sleep(2)
        if state.get("finished"):
            return
        p = state.get("p")
        if not p:
            continue
        if state.get("message") is not None:
            try:
                await ui.edit(bot, state["message"], _progress_html(title, ep, quality, p))
            except Exception:
                pass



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


async def run_search(bot, target, query: str, site_key: str = "") -> None:
    """Search anime with a live thinking draft/update, streaming results as sites answer."""
    uid = target.from_user.id
    query = (query or "").strip()
    if len(query) < 2:
        return await ui.send(bot, uid, ui.note("Send a longer anime title to search for."))
    from .. import prefs
    choice = await prefs.load(uid)
    adult = bool(choice.get("adult"))
    if site_key:
        from .. import anime_sites
        site = anime_sites.SITES.get(site_key)
        site_name = site.name if site else site_key
        status = await ui.send(bot, uid, ui.head(f"🎬 {esc(site_name)}") + ui.note(
            f"Searching <b>{esc(cut(query, 80))}</b> on {esc(site_name)}…"))
        try:
            found = await anime.search_site(site_key, query, adult=adult)
        except Exception as exc:
            log.debug("site search failed: %r", exc)
            found = []
        if not found:
            text = ui.head(f"🎬 {esc(site_name)}") + ui.note(
                f"No results for <b>{esc(cut(query, 80))}</b> on {esc(site_name)}. Try another site or search all sites.")
            if status:
                await ui.edit(bot, status, text, ui.kb([ui.btn("Search all sites", "anime", "🔍", "blue"),
                                                        ui.btn("Choose site", "as", "🌐"), ui.btn("Home", "home", "🏠")]))
            return
        refs, buttons = {}, []
        for index, item in enumerate(found[:18], 1):
            key = "a" + digest(item["id"], 10)
            refs[key] = item
            buttons.append(ui.btn(f"{index}. {cut(item['title'], 40)}", f"a:{key}:1"))
        await db.put_refs(refs)
        text = ui.head(f"🎬 {esc(site_name)} · {esc(cut(query, 80))}") + ui.note(
            f"Found <b>{len(found)}</b> anime on {esc(site_name)}. Tap one to see episodes.")
        if status:
            await ui.edit(bot, status, text, ui.kb(*ui.rows(buttons, 2),
                [ui.btn("Search this site again", f"ass:{site_key}", "🔍"),
                 ui.btn("Search all sites", "anime", "🌍", "blue")],
                [ui.btn("Choose site", "as", "🌐"), ui.btn("Home", "home", "🏠")]))
        return
    live = ui.Live(bot, uid)
    answered = [0]
    total_sites = [0]
    found_so_far: list[dict] = []
    started = [0.0]

    def _progress_text() -> str:
        import time as _t
        elapsed = int(_t.monotonic() - started[0]) if started[0] else 0
        head = ui.head(f"🎬 {esc(cut(query, 80))}")
        thinking = f"<tg-thinking>Searching {answered[0]} of {total_sites[0] or '…'} sites · {elapsed}s</tg-thinking>"
        if found_so_far:
            top = found_so_far[:5]
            table = ui.table(None, [(esc(cut(r["title"], 55)), esc(r.get("source", ""))) for r in top])
            return head + thinking + table
        return head + thinking

    async def progress(done: int, total: int) -> None:
        answered[0] = done
        total_sites[0] = total
        try:
            await live.update(_progress_text())
        except Exception:
            pass

    async def on_found(items: list[dict], count: int) -> None:
        found_so_far.extend(items)
        found_so_far.sort(key=lambda r: 0 if query.lower() in r["title"].lower() else 1)
        try:
            await live.update(_progress_text())
        except Exception:
            pass

    await live.start(ui.head(f"🎬 {esc(cut(query, 80))}") + "<tg-thinking>Starting search…</tg-thinking>")
    started[0] = __import__("time").monotonic()
    try:
        found = await anime.search(query, adult=adult, progress=progress, on_found=on_found)
    except Exception as exc:
        log.debug("anime search failed: %r", exc)
        found = []
    if found:
        try:
            recent = [q for q in (await db.settings(uid)).get("recent_anime", []) if q.lower() != query.lower()]
            await db.set_setting(uid, "recent_anime", [query[:120], *recent][:8])
        except Exception:
            pass
    if not found:
        text = ui.head("🎬 Anime search") + ui.note(
            f"No anime found for <b>{esc(cut(query, 80))}</b>. Try a shorter title or the romaji name, "
            "or toggle 18+ if it is an adult title.")
        await live.finish(text, ui.kb([ui.btn("Try again", "anime", "🔄"), ui.btn("Home", "home", "🏠")]))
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
    cover = next((item.get("cover") for item in found if str(item.get("cover", "")).startswith("http")), None)
    await live.finish(text, ui.kb(*ui.rows(buttons, 2),
        [ui.btn("Search again", "anime", "🔍"),
         ui.btn("18+: on" if adult else "18+: off", "a18", "🔞",
                "red" if adult else None)],
        [ui.btn("Search one site", "as", "🌐"),
         ui.btn("Recent anime", "arecent", "🕘"), ui.btn("Home", "home", "🏠")]), picture=cover)


@command("animesources", "vsources", about="List every anime and 18+ video source", section="Reading")
async def anime_sources(bot, message, _):
    from .. import prefs
    adult = bool((await prefs.load(message.from_user.id)).get("adult"))
    from .. import anime_sites
    rows = anime.sources(adult=adult)
    healthy, down = anime_sites.health_summary()
    lines = []
    for key, name, is_adult in rows:
        site = anime_sites.SITES.get(key)
        status = "🔴" if site is not None and anime_sites.is_down(site.key) else "✅"
        lines.append((f"{status} {esc(name)}", "🔞 18+" if is_adult else "Anime"))
    text = ui.head("🎬 Anime sources") + ui.note(
        f"I search <b>{len(rows)}</b> sources at once. "
        f"✅ {healthy} healthy · 🔴 {down} cooling down." +
        ("" if adult else " Turn on 18+ in settings to include adult sources.")) + ui.table(("Source", "Type"), lines[:80])
    if len(lines) > 80:
        text += ui.foot(f"and {len(lines) - 80} more")
    await ui.send(bot, message.chat.id, text, ui.kb([ui.btn("Search anime", "anime", "🔍", "blue"),
                                                      ui.btn("Search one site", "as", "🌐"),
                                                      ui.btn("Settings", "s:look", "⚙️")]))


@command("animecheck", about="Check which anime sources answer right now", level=OWNER, section="Owner")
async def anime_check(bot, message, _):
    import time as _t
    from .. import anime_sites
    rows = anime.sources(adult=True)
    status = await ui.send(bot, message.chat.id, ui.note("🔎 Checking anime sources…"))
    started = _t.monotonic()
    ok, bad = [], []
    sites = list(anime_sites.SITES.values())

    async def one(site):
        try:
            res = await asyncio.to_thread(site.search, "test")
            (ok if res else bad).append((site.name, site.adult))
        except Exception:
            bad.append((site.name, site.adult))

    await asyncio.gather(*(one(site) for site in sites))
    text = ui.head("🎬 Anime source check") + ui.kv([
        ("Working", f"✅ {len(ok)} of {len(rows)}"),
        ("Not answering", f"🔴 {len(bad)}"),
        ("Took", f"{_t.monotonic() - started:.0f}s"),
    ])
    if ok:
        text += ui.note("✅ " + ", ".join(esc(n) for n, _ in ok[:40]))
    if bad:
        text += ui.details(f"🔴 Not answering ({len(bad)})",
                           ", ".join(esc(n) for n, _ in bad[:60]))
    if status:
        await ui.edit(bot, status, text, ui.kb([ui.btn("Sources", "animesources", "🌐"), ui.btn("Home", "home", "🏠")]))


@command("animeengines", about="Which anime download engines are installed", section="Reading")
async def anime_engines(bot, message, _):
    from .. import engines as engine_registry
    rows = engine_registry.status_rows()
    installed = sum(1 for _, status in rows if status.startswith("✅"))
    text = ui.head("⚙️ Anime download engines") + ui.note(
        f"<b>{installed} of {len(rows)}</b> engines installed. Every download tries the engines in "
        "order (HLS → ffmpeg/N_m3u8DL-RE, direct files → aria2/wget2/curl/axel) until one works.") \
        + ui.table(("Engine", "Status"), rows)
    await ui.send(bot, message.chat.id, text, ui.kb([ui.btn("Search anime", "anime", "🔍", "blue"),
                                                      ui.btn("Home", "home", "🏠")]))


@command("animesite", "site", about="Search one anime/hanime site: /animesite <site> <title>", section="Reading")
async def anime_site_command(bot, message, args):
    from .. import anime_sites
    parts = (args or "").strip().split(None, 1)
    if len(parts) < 2:
        return await ui.send(bot, message.chat.id, ui.head("🌐 Search one site") + ui.note(
            "Use <code>/animesite &lt;site&gt; &lt;title&gt;</code>, e.g. <code>/animesite 9anime one piece</code>. "
            "Tap a button to pick a site instead."),
            ui.kb([ui.btn("Choose a site", "as", "🌐", "blue")]))
    wanted, query = parts[0].lower(), parts[1]
    site = anime_sites.SITES.get(wanted) or next(
        (s for s in anime_sites.SITES.values() if wanted in s.name.lower() or wanted == s.key), None)
    if site is None:
        return await ui.send(bot, message.chat.id, ui.note(
            f"No anime site matches <b>{esc(parts[0])}</b>. Tap Choose a site."),
            ui.kb([ui.btn("Choose a site", "as", "🌐", "blue")]))
    await run_search(bot, message, query, site.key)


@button("as")
async def anime_site_picker(bot, target, page="1", lang="all"):
    """Site-wise anime search: pick a source, then search it."""
    from .. import anime_sites
    from ..text import parse_picks  # noqa: F401
    sites = list(anime_sites.SITES.values())
    tabs = [("all", "🌐 All"), ("sfw", "🎬 Anime"), ("adult", "🔞 18+")]
    if lang == "sfw":
        sites = [s for s in sites if not s.adult]
    elif lang == "adult":
        sites = [s for s in sites if s.adult]
    sites.sort(key=lambda s: (anime_sites.is_down(s.key), s.name.lower()))
    per_page = 21
    pages = max(1, -(-len(sites) // per_page))
    place = max(1, min(int(page or 1), pages))
    part = sites[(place - 1) * per_page:place * per_page]
    buttons = []
    for site in part:
        dot = "🔴 " if anime_sites.is_down(site.key) else "✅ "
        buttons.append(ui.btn(dot + cut(site.name, 24), f"ass:{site.key}"))
    healthy, down = anime_sites.health_summary()
    text = ui.head("🌐 Search one anime site") + ui.note(
        f"<b>{len(sites)}</b> sites · ✅ {healthy} healthy · 🔴 {down} cooling down. "
        "Tap a site to search only that site, then pick what to download.")
    await ui.show(bot, target, text, ui.kb(
        [ui.btn(label, f"as:{place}:{code}", color="blue" if code == lang else None) for code, label in tabs],
        *ui.rows(buttons, 3), ui.pager(place, pages, lambda n: f"as:{n}:{lang}"),
        [ui.btn("Search all sites", "anime", "🔍", "green"), ui.btn("Home", "home", "🏠")]))


@button("ass")
async def anime_site_search_prompt(bot, target, site_key):
    from .. import anime_sites
    from ..router import ask
    site = anime_sites.SITES.get(site_key)
    if site is None:
        raise Gone("That anime site is not configured.")
    status = "🔴 not answering lately" if anime_sites.is_down(site.key) else "✅ healthy"

    async def answer(bot, message):
        if not message.text:
            return False
        await run_search(bot, message, message.text.strip(), site_key)

    await ask(bot, target, ui.head(f"🌐 {esc(site.name)}") + ui.kv([
        ("Site", esc(site.name)), ("Health", status), ("Type", "🔞 18+" if site.adult else "🎬 Anime"),
    ]) + ui.note("Send the anime title to search on this site:"), answer, "as")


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


# ------------------------------------------------------------------ AniList charts
def _chart_meta(row: dict) -> str:
    bits = []
    if row.get("score") is not None:
        bits.append(f"⭐ {row['score']:.1f}")
    if row.get("year"):
        bits.append(str(row["year"]))
    if row.get("episodes"):
        bits.append(f"{row['episodes']} eps")
    elif row.get("format"):
        bits.append(row["format"])
    return " · ".join(bits) if bits else "—"


async def _show_chart(bot, target, kind: str = "top", page="1") -> None:
    kind = kind if kind in anilist.SORTS else "top"
    try:
        page_no = max(1, int(page))
    except (TypeError, ValueError):
        page_no = 1
    rows, has_next = await anilist.chart(kind, page_no, 20)
    title = anilist.LABELS[kind]
    if not rows:
        text = ui.head(title) + ui.note(
            "Couldn't load the chart right now — AniList is unreachable from here. Try again in a bit, "
            "or just send a title to search.")
        return await ui.show(bot, target, text, ui.kb(
            [ui.btn("🔍 Search anime", "anime", "🎬", "blue")], [ui.btn("Home", "home", "🏠")]))
    refs, buttons, lines = {}, [], []
    base = (page_no - 1) * 20
    for offset, row in enumerate(rows):
        rank = base + offset + 1
        lines.append((f"<b>{rank}.</b> {esc(cut(row['title'], 48))}", esc(_chart_meta(row))))
        key = "t" + digest(f"{row.get('id') or row['title']}", 10)
        refs[key] = {"q": row["title"]}
        buttons.append(ui.btn(f"{rank}. {cut(row['title'], 38)}", f"ats:{key}"))
    await db.put_refs(refs)
    text = ui.head(title) + ui.note(
        "Live from AniList. Tap a title and I'll find it on the download sources.") \
        + ui.table(("Title", "Score · year · episodes"), lines)
    picture = next((r["cover"] for r in rows if str(r.get("cover", "")).startswith("http")), None)
    kinds = [ui.btn(("🏆 Top" if k == "top" else "🔥 Trending" if k == "trending" else "📈 Popular"),
                    f"atop:{k}:1", color="blue" if k == kind else None) for k in ("top", "trending", "popular")]
    nav = []
    if page_no > 1:
        nav.append(ui.btn("◀️ Prev", f"atop:{kind}:{page_no - 1}"))
    if has_next:
        nav.append(ui.btn("Next ▶️", f"atop:{kind}:{page_no + 1}"))
    await ui.show(bot, target, text, ui.kb(
        *ui.rows(buttons, 1), kinds, nav or None,
        [ui.btn("🔍 Search anime", "anime", "🎬"), ui.btn("🎲 Random", "aran"), ui.btn("Home", "home", "🏠")]),
        picture)


@command("animetop", "topanime", "animetrending",
         about="AniList top / trending anime chart — tap a title to watch it here", section="Reading")
async def anime_top(bot, message, arg=""):
    kind = (arg or "top").strip().lower()
    await _show_chart(bot, message, kind if kind in anilist.SORTS else "top", 1)


@button("atop")
async def anime_top_page(bot, query, kind="top", page="1"):
    await _show_chart(bot, query, kind, page)


@button("ats")
async def anime_title_search(bot, query, key):
    data = await db.ref(key)
    if not data or not data.get("q"):
        raise Gone("This chart entry is too old. Open /animetop again.")
    await run_search(bot, query, data["q"])


async def _random_anime(bot, target) -> None:
    row = await anilist.random_popular()
    if not row:
        return await ui.show(bot, target, ui.head("🎲 Random anime") + ui.note(
            "Couldn't pick one right now — AniList is unreachable from here. Try again in a bit."),
            ui.kb([ui.btn("🔍 Search anime", "anime", "🎬", "blue")], [ui.btn("Home", "home", "🏠")]))
    await run_search(bot, target, row["title"])


@command("randomanime", about="A random popular anime — finds it on the download sources", section="Reading")
async def random_anime(bot, message, _):
    await _random_anime(bot, message)


@button("aran")
async def random_anime_button(bot, query, *_):
    await _random_anime(bot, query)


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
        # this source hides episodes behind JS — switch to another source that has them
        other = await anime.find_series(info.get("title") or data.get("title") or "", data["id"].split(":", 1)[0])
        if other:
            new_row = other["row"]
            new_key = "a" + digest(new_row["id"], 10)
            await db.put_refs({new_key: new_row})
            await ui.toast(query, f"Switched to {new_row.get('source', 'another source')}")
            data = new_row
            key = new_key
            info = other["info"]
            episodes = info.get("episodes") or []
    if not episodes:
        return await ui.show(bot, query, ui.head(f"🎬 {esc(info['title'])}") + ui.note("No episodes listed."),
                             ui.kb([ui.btn("Back", "anime", "🔙"), ui.btn("Home", "home", "🏠")]))
    pages = -(-len(episodes) // EPS_PER_PAGE)
    place = max(1, min(int(page), pages))
    part = episodes[(place - 1) * EPS_PER_PAGE:place * EPS_PER_PAGE]
    buttons = [ui.btn(f"E{cut(ep['title'].replace('Episode ', ''), 12)}", f"ae:{key}:{ep['num']}") for ep in part]
    source = data.get("source") or "Anime"
    title = info.get("title") or data.get("title") or "Anime"
    if title == data["id"].split(":", 1)[-1] and data.get("title"):
        title = data["title"]  # a bare session id is never the series name
    def _ep_order(ep):
        try:
            return float(ep.get("num"))
        except (TypeError, ValueError):
            return -1.0
    latest = max(episodes, key=_ep_order)
    facts = [("Episodes", f"{len(episodes)}"), ("Latest", f"E{latest['num']}"), ("Source", esc(source))]
    if info.get("rating"):
        facts.append(("Rating", f"⭐ {info['rating']}"))
    if info.get("year"):
        facts.append(("Year", esc(str(info["year"]))))
    if info.get("status"):
        facts.append(("Status", esc(str(info["status"]))))
    if info.get("views"):
        facts.append(("Views", esc(str(info["views"]))))
    if info.get("censored") is not None:
        facts.append(("Censored", "🔒 Yes" if info["censored"] else "🔓 Uncensored"))
    if info.get("genres"):
        facts.append(("Genres", esc(", ".join(str(g) for g in info["genres"][:6]))))
    facts.append(("Download", "multi-engine · yt-dlp / aria2 / ffmpeg"))
    text = ui.head(f"🎬 {esc(cut(title, 90))}") + ui.kv(facts)
    if info.get("description"):
        text += ui.details("📝 Synopsis", f"<p>{esc(cut(str(info['description']), 1400))}</p>", opened=False)
    text += ui.note("Tap an episode to pick quality & download, or use the buttons below.")
    following = any(r["sid"] == data["id"] for r in await anime_watch.user_tracks(query.from_user.id))
    picture = info.get("cover") if info.get("cover", "").startswith("http") else None
    await ui.show(bot, query, text, ui.kb(*ui.rows(buttons, 4),
        ui.pager(place, pages, lambda n: f"a:{key}:{n}"),
        [ui.btn(f"🎬 Latest · E{latest['num']}", f"ae:{key}:{latest['num']}", "▶️", "blue"),
         ui.btn(f"⬇️ Download all ({len(episodes)})", f"aq:{key}", "📥", "green")],
        [ui.btn("🔢 Episode range", f"ar:{key}")],
        [ui.btn("🔔 Auto upload: on" if following else "🔔 Auto upload", f"af:{key}",
                "green" if following else None),
         ui.btn("🌐 Other sites", "anime", "🔍")],
        [ui.btn("Search again", "anime", "🔍"), ui.btn("Home", "home", "🏠")]), picture)


def _quality_kb(key: str, ep: str, prefix: str = "ae") -> object:
    buttons = [ui.btn(label, f"{prefix}:{key}:{ep}:{q}") for q, label in QUALITIES]
    return ui.kb(*ui.rows(buttons, 2), [ui.btn("Back", f"a:{key}:1", "🔙")])


@button("ae")
async def pick_quality(bot, query, key, ep, quality=""):
    data = await db.ref(key)
    if not data:
        raise Gone("This anime result is too old. Search again.")
    if not quality:
        saved = (await prefs.load(query.from_user.id)).get("anime_quality")
        if saved in QUALITY_LABELS:
            return await _download_one(bot, query, key, str(ep), saved)
        heights = await anime.probe_qualities(data["id"], str(ep))
        detected = ", ".join(f"{h}p" for h in heights[:6]) if heights else "detected automatically"
        choices = [(str(h), f"🔥 {h}p") for h in heights if h in (360, 480, 720, 1080, 1440, 2160)]
        choices.append(("best", "✨ Best available"))
        seen_q, unique = set(), []
        for q, label in choices:
            if q not in seen_q:
                seen_q.add(q)
                unique.append((q, label))
        text = ui.head(f"⬇️ Download — {esc(cut(data['title'], 70))}") + ui.kv([
            ("Episode", esc(str(ep))),
            ("Source", esc(data.get("source") or "Anime")),
            ("Available", esc(detected)),
            ("Engines", "yt-dlp · aria2 · ffmpeg · wget2"),
        ]) + ui.note("Choose a download quality:")
        return await ui.show(bot, query, text,
            ui.kb(*ui.rows([ui.btn(label, f"ae:{key}:{ep}:{q}") for q, label in unique], 2),
                  [ui.btn("⚙️ Set default quality", f"adq:{key}:{ep}")],
                  [ui.btn("⬇️ Download all episodes", f"aq:{key}", "📥", "green")],
                  [ui.btn("Back", f"a:{key}:1", "🔙")]))
    await _download_one(bot, query, key, str(ep), quality)


@button("adq")
async def default_quality_picker(bot, query, key, ep):
    data = await db.ref(key)
    if not data:
        raise Gone("This anime result is too old. Search again.")
    current = (await prefs.load(query.from_user.id)).get("anime_quality")
    await ui.show(bot, query, ui.head("⚙️ Default anime quality") + ui.note(
        "Pick a quality to save as your default. Episodes download straight away with it."),
        ui.kb(*ui.rows([ui.btn(("✅ " if q == current else "") + label, f"adqs:{key}:{ep}:{q}")
                        for q, label in QUALITIES], 2),
              [ui.btn("Clear default", f"adqs:{key}:{ep}:clear", "🗑", "red")],
              [ui.btn("Back", f"ae:{key}:{ep}", "🔙")]))


@button("adqs")
async def default_quality_save(bot, query, key, ep, quality):
    uid = query.from_user.id
    if quality == "clear":
        await db.set_setting(uid, "anime_quality", None)
        await ui.toast(query, "Default quality cleared", True)
    elif quality in QUALITY_LABELS:
        await db.set_setting(uid, "anime_quality", quality)
        await ui.toast(query, f"Default quality: {quality}p", True)
    await _download_one(bot, query, key, str(ep), quality if quality in QUALITY_LABELS else "720")


async def _download_one(bot, query, key, ep, quality) -> None:
    data = await db.ref(key)
    if not data:
        raise Gone("This anime result is too old. Search again.")
    uid = query.from_user.id
    title = data.get("title") or "Anime"
    status = await ui.send(bot, uid, ui.head(f"🎬 {esc(cut(title, 80))}") + ui.note(
        f"Preparing episode <b>{esc(str(ep))}</b> ({esc(quality)})…"))
    state: dict = {"p": None, "message": status, "finished": False}

    def progress(payload: dict) -> None:
        state["p"] = payload

    watcher = asyncio.create_task(_live_progress(bot, uid, title, str(ep), quality, state))
    try:
        path = await anime.download_episode(data["id"], str(ep), quality=quality,
                                             title=title, progress=progress)
        state["finished"] = True
        watcher.cancel()
        caption = f"🎬 <b>{esc(title)}</b>\nEpisode {esc(str(ep))} · {esc(quality)}"
        sender = getattr(bot, "send_video", None)
        if sender is not None:
            await sender(uid, str(path), caption=caption, supports_streaming=True)
        else:
            await bot.send_document(uid, str(path), caption=caption)
        anime.cleanup(path)
        if status:
            await ui.edit(bot, status, ui.head("✅ Download complete") + ui.kv([
                ("Title", esc(cut(title, 70))), ("Episode", esc(str(ep))), ("Quality", esc(quality)),
                ("Engine", esc(str((state.get("p") or {}).get("engine") or "yt-dlp"))),
            ]), ui.kb([ui.btn("Back", f"a:{key}:1", "🔙"), ui.btn("Home", "home", "🏠")]))
    except Exception as exc:
        state["finished"] = True
        watcher.cancel()
        log.info("anime episode %s %s failed: %r", data.get("id"), ep, exc)
        if status:
            await ui.edit(bot, status, ui.head("⚠️ Download failed") + ui.note(esc(str(exc)[:250])),
                          ui.kb([ui.btn("Back", f"a:{key}:1", "🔙"), ui.btn("Home", "home", "🏠")]))


@button("aq")
async def pick_batch_quality(bot, query, key):
    data = await db.ref(key)
    if not data:
        raise Gone("This anime result is too old. Search again.")
    info = await anime.series(data["id"])
    total = len((info or {}).get("episodes") or [])
    if not total:
        raise Gone("No episodes found for this anime.")
    await ui.show(bot, query, ui.head(f"📥 Download all — {esc(cut(data['title'], 70))}") + ui.kv([
        ("Episodes", total), ("At once", BATCH_WORKERS),
    ]) + ui.note("Pick a quality for every episode:"), _quality_kb(key, "all", prefix="aa"))


@button("ar")
async def download_range(bot, query, key):
    """Ask for an episode range like 1-12, 15 and download those."""
    from ..router import ask
    from ..text import parse_picks
    data = await db.ref(key)
    if not data:
        raise Gone("This anime result is too old. Search again.")

    async def answer(bot, message):
        picks = parse_picks(message.text or "")
        if not picks:
            await ui.send(bot, message.chat.id, ui.note(
                "Send episode numbers like <code>1-12, 15</code>."))
            return False
        info = await anime.series(data["id"])
        episodes = (info or {}).get("episodes") or []
        chosen = []
        for ep in episodes:
            try:
                n = float(str(ep.get("num")).replace("Episode", "").strip())
            except (TypeError, ValueError):
                continue
            if any(a <= n <= b for a, b in picks):
                chosen.append(ep)
        if not chosen:
            await ui.send(bot, message.chat.id, ui.note("No episodes in that range."))
            return False
        await db.put_refs({f"rng{key}": {"id": data["id"], "title": data["title"],
                                          "episodes": [str(e["num"]) for e in chosen]}})
        quality = (await prefs.load(message.from_user.id)).get("anime_quality") or "720"
        await _download_many(bot, message, key, data, [str(e["num"]) for e in chosen], quality)

    await ask(bot, query, ui.head("🔢 Episode range") + ui.note(
        "Send episode numbers or ranges, e.g. <code>1-12, 15</code>:"), answer, f"a:{key}:1")


async def _download_many(bot, target, key, data, episode_nums: list[str], quality: str) -> None:
    """Download several episodes with live Rich progress (bar, speed, ETA)."""
    uid = target.from_user.id
    title = data.get("title") or "Anime"
    status = await ui.send(bot, uid, ui.head(f"📥 {esc(cut(title, 70))}") + ui.note(
        f"Queued <b>{len(episode_nums)}</b> episodes ({esc(quality)}) with {BATCH_WORKERS} workers…"))
    sem = asyncio.Semaphore(BATCH_WORKERS)
    done = 0
    failed = 0
    current: dict = {}

    async def one(ep: str) -> None:
        nonlocal done, failed
        async with sem:
            current[ep] = {"p": None}

            def progress(payload: dict) -> None:
                current[ep]["p"] = payload

            try:
                path = await anime.download_episode(data["id"], ep, quality=quality, title=title,
                                                     progress=progress)
                caption = f"🎬 <b>{esc(title)}</b>\nEpisode {esc(ep)} · {esc(quality)}"
                sender = getattr(bot, "send_video", None)
                if sender is not None:
                    await sender(uid, str(path), caption=caption, supports_streaming=True)
                else:
                    await bot.send_document(uid, str(path), caption=caption)
                anime.cleanup(path)
                done += 1
            except Exception as exc:
                log.info("anime batch %s %s failed: %r", data.get("id"), ep, exc)
                failed += 1
            current.pop(ep, None)

    async def board() -> None:
        while True:
            await asyncio.sleep(2)
            p = next((v["p"] for v in current.values() if v.get("p")), None)
            if not p:
                continue
            try:
                await ui.edit(bot, status, ui.head(f"📥 {esc(cut(title, 70))}") + ui.kv([
                    ("Progress", f"{done + failed} / {len(episode_nums)} episodes"),
                    ("Sent", str(done)), ("Failed", str(failed) if failed else None),
                    ("Quality", esc(quality)),
                    ("Current", f"{ui.bar(float(p.get('pct') or 0), 10)} {float(p.get('pct') or 0):.0f}%"),
                    ("Speed", _speed_text(p.get("speed") or 0)),
                    ("ETA", _eta_text(p.get("eta") or 0)),
                    ("Engine", esc(str(p.get("engine") or "yt-dlp"))),
                ]))
            except Exception:
                pass

    watcher = asyncio.create_task(board())
    try:
        await asyncio.gather(*(one(ep) for ep in episode_nums))
    finally:
        watcher.cancel()
    if status:
        await ui.edit(bot, status, ui.head("✅ Download finished") + ui.kv([
            ("Title", esc(cut(title, 70))), ("Sent", done),
            ("Failed", failed or None), ("Quality", esc(quality)),
        ]), ui.kb([ui.btn("Back", f"a:{key}:1", "🔙"), ui.btn("Home", "home", "🏠")]))


@button("aa")
async def download_all(bot, query, key, _ep, quality="720"):
    data = await db.ref(key)
    if not data:
        raise Gone("This anime result is too old. Search again.")
    info = await anime.series(data["id"])
    episodes = (info or {}).get("episodes") or []
    if not episodes:
        raise Gone("No episodes found for this anime.")
    await _download_many(bot, query, key, data, [str(e["num"]) for e in episodes], quality)


@command("animesubs", "animesubscriptions", about="Anime with auto upload on", section="Following")
async def anime_subs(bot, target, *_):
    uid = target.from_user.id
    rows = await anime_watch.user_tracks(uid)
    if not rows:
        return await ui.show(bot, target, ui.head("🔔 Auto anime upload") + ui.note(
            "Nothing yet. Open an anime and tap <b>Auto upload</b> — I will send every new episode here."),
            ui.kb([ui.btn("Search anime", "anime", "🔍", "blue"), ui.btn("Home", "home", "🏠")]))
    lines = [(esc(cut(r["title"], 45)), f"{esc(r.get('quality') or '720')}p · up to E{r.get('last', 0):g}")
             for r in rows[:25]]
    buttons = [ui.btn(f"Stop {cut(r['title'], 28)}", f"auf:{r['id']}", "⏹", "red") for r in rows[:12]]
    await ui.show(bot, target, ui.head("🔔 Auto anime upload") + ui.note(
        f"<b>{len(rows)}</b> anime followed. New episodes download and upload automatically."),
        ui.kb(*ui.rows(buttons, 2), [ui.btn("Search anime", "anime", "🔍", "blue"), ui.btn("Home", "home", "🏠")]))


@button("af")
async def auto_upload_quality(bot, query, key):
    data = await db.ref(key)
    if not data:
        raise Gone("This anime result is too old. Search again.")
    buttons = [ui.btn(label, f"afq:{key}:{q}") for q, label in QUALITIES]
    await ui.show(bot, query, ui.head(f"🔔 Auto upload — {esc(cut(data['title'], 70))}") + ui.note(
        "Pick the quality. I will check for new episodes and send them here automatically."),
        ui.kb(*ui.rows(buttons, 2), [ui.btn("Back", f"a:{key}:1", "🔙")]))


@button("afq")
async def auto_upload_follow(bot, query, key, quality="720"):
    data = await db.ref(key)
    if not data:
        raise Gone("This anime result is too old. Search again.")
    uid = query.from_user.id
    row = await anime_watch.follow(uid, uid, data["id"], data["title"], quality)
    await ui.toast(query, f"Auto upload on ({quality}p)", True)
    await ui.send(bot, uid, ui.head("🔔 Auto upload on") + ui.kv([
        ("Anime", esc(cut(row["title"], 80))),
        ("Quality", f"{esc(quality)}p"),
        ("Source", esc(data.get("source") or "Anime")),
    ]) + ui.note("New episodes will download and upload here automatically."),
        ui.kb([ui.btn("My anime", "animesubs", "🔔"), ui.btn("Home", "home", "🏠")]))


@button("auf")
async def auto_upload_stop(bot, query, track_id):
    ok = await anime_watch.unfollow(query.from_user.id, track_id)
    await ui.toast(query, "Auto upload stopped" if ok else "Already stopped", True)
    await anime_subs(bot, query)


@command("animenews", about="Admin: channel for auto anime uploads", level=OWNER, section="Owner")
async def anime_news(bot, message, arg):
    arg = (arg or "").strip()
    if not arg:
        target = await anime_watch.news_target()
        return await ui.send(bot, message.chat.id, ui.head("📢 Anime news channel") + ui.kv([
            ("Channel", f"<code>{target}</code>" if target else "not set")]) + ui.note(
            "Use <code>/animenews @channel</code> or <code>/animenews off</code>."))
    if arg.lower() in ("off", "none", "-"):
        await anime_watch.set_news(None)
        return await ui.send(bot, message.chat.id, ui.note("📢 Anime news channel cleared."))
    ref = config.chat_ref(arg)
    await anime_watch.set_news(str(ref) if ref else None)
    await ui.send(bot, message.chat.id, ui.note(f"📢 New anime episodes will also be posted to <code>{ref}</code>."))


@button("a18")
async def toggle_adult(bot, query, *_):
    uid = query.from_user.id
    choice = await prefs.load(uid)
    value = not bool(choice.get("adult"))
    await db.set_setting(uid, "adult", value)
    await ui.toast(query, "18+ sources ON" if value else "18+ sources OFF", True)
    await ui.send(bot, uid, ui.head("🎬 Anime search") + ui.note(
        "18+ sources are now ON. Send an anime title." if value else
        "18+ sources are now OFF. Send an anime title."))


@button("arecent")
async def recent_anime(bot, target, *_):
    uid = target.from_user.id
    queries = list((await db.settings(uid)).get("recent_anime", []))[:8]
    if not queries:
        return await ui.show(bot, target, ui.head("🕘 Recent anime") + ui.note(
            "Nothing yet. Search for an anime and it will show up here."),
            ui.kb([ui.btn("Anime search", "anime", "🔍", "blue"), ui.btn("Home", "home", "🏠")]))
    buttons = [ui.btn(cut(q, 45), f"arq:{i}") for i, q in enumerate(queries)]
    await ui.show(bot, target, ui.head("🕘 Recent anime") + ui.note("Tap one to search it again."),
        ui.kb(*ui.rows(buttons, 2), [ui.btn("Clear", "arqc", "🗑", "red"), ui.btn("Home", "home", "🏠")]))


@button("arq")
async def replay_anime(bot, query, index):
    uid = query.from_user.id
    queries = list((await db.settings(uid)).get("recent_anime", []))
    try:
        wanted = queries[int(index)]
    except (IndexError, ValueError):
        raise Gone("That search is no longer in your history.") from None
    await run_search(bot, query, wanted)


@button("arqc")
async def clear_recent_anime(bot, query, *_):
    await db.set_setting(query.from_user.id, "recent_anime", [])
    await ui.toast(query, "History cleared", True)
    await recent_anime(bot, query)
