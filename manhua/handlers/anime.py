"""Anime downloader mode: search, series, episodes and owner mode switch."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from urllib.parse import urlsplit

import config
from .. import anime, anime_watch, db, mode, prefs, ui
from ..router import OWNER, Gone, button, command
from ..text import cut, digest, esc

log = logging.getLogger("anime.handler")
EPS_PER_PAGE = 36
RESULTS_PER_PAGE = 10   # grouped anime titles per results page (like manga search)
GROUP_PER_PAGE = 12     # sources per page on a title's group page
QUALITIES = [("480", "📱 480p"), ("720", "💾 720p"), ("1080", "🔥 1080p"), ("best", "🏆 Original")]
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


def _duration_text(seconds: float) -> str:
    """Episode length like the players show it: 15:13, or 1:02:03 over an hour."""
    total = int(seconds or 0)
    h, r = divmod(total, 3600)
    m, sec = divmod(r, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def _link_error_text(message: str) -> str:
    """Engine errors in human words: yt-dlp says 'ERROR: Unsupported URL: …'
    for pages no extractor knows — say that plainly instead of quoting it."""
    low = (message or "").lower()
    if "cloudflare" in low or "anti-bot" in low or "impersonate" in low:
        return ("That site blocked the download with a Cloudflare anti-bot check — "
                "even the browser-impersonation retry could not get through. "
                "Try 🌐 Other sites for this episode, or 🔗 direct link in VLC/MX Player.")
    if ("unsupported url" in low or "no suitable extractor" in low
            or "there is no buffered stream" in low):
        return ("That link isn't a video page the engines can read — no downloader "
                "recognised it. Paste the episode page from an anime site, or a "
                "direct .mp4/.m3u8 link, and I'll take it from there.")
    return message


def _progress_html(title: str, ep: str, quality: str, p: dict) -> str:
    pct = float(p.get("pct") or 0)
    done = p.get("done") or 0
    total = p.get("total") or 0
    rows = [
        ("Episode", esc(str(ep))),
        ("Quality", esc(str(quality))),
        ("Engine", (esc(str(p.get("engine"))) if p.get("engine") else None)),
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



async def _republish_commands(bot) -> None:
    try:
        from . import admin as admin_h
        await admin_h.publish_commands(bot)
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
        # the command menu follows the mode: refresh it for everyone right away
        asyncio.create_task(_republish_commands(bot))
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


def _pretty_title(title: str) -> str:
    """Display title without site decorations like (Dub) / [1080p]."""
    text = re.sub(r"\s*\([^)]*\)|\s*\[[^\]]*\]", "", str(title or ""))
    return " ".join(text.split()).strip() or str(title or "Anime")


async def _store_anime_results(uid: int, query: str, rows: list, took: int = 0,
                               adult: bool = False, only: str = "") -> str:
    """Group rows into distinct anime and store refs (like manga search). Returns the search key."""
    groups = anime.group_results(query, rows)
    refs, grouped, titles = {}, [], []
    for group in groups:
        member_keys = []
        for item in group["rows"]:
            key = "a" + digest(item["id"], 10)
            refs[key] = item
            if key not in member_keys:
                member_keys.append(key)
        grouped.append(member_keys)
        titles.append(group["title"])
    qid = "aq" + digest(f"{query.lower()}|{uid}", 10)
    refs[qid] = {"q": query, "groups": grouped, "titles": titles,
                 "took": int(took or 0), "adult": bool(adult), "only": only}
    await db.put_refs(refs)
    return qid


async def _anime_results(qid: str, page="1"):
    """One page of grouped anime results: (text, markup, picture). Same shape as manga's."""
    data = await db.ref(qid)
    if not data:
        raise Gone("This anime search is too old. Send the title again.")
    groups = data["groups"]
    titles = data.get("titles") or []
    pages = -(-len(groups) // RESULTS_PER_PAGE) or 1
    try:
        place = max(1, min(int(page), pages))
    except (TypeError, ValueError):
        place = 1
    page_groups = groups[(place - 1) * RESULTS_PER_PAGE:place * RESULTS_PER_PAGE]
    loaded = await db.batch_refs([i for g in page_groups for i in g])
    lines, buttons, picture = [], [], None
    total = sum(len(g) for g in groups)
    for index, keys in enumerate(page_groups, (place - 1) * RESULTS_PER_PAGE + 1):
        rows = [loaded[k] for k in keys if k in loaded]
        if not rows:
            continue
        title = _pretty_title(titles[index - 1] if index - 1 < len(titles)
                              else str(rows[0].get("title", "Anime")))
        sources = list(dict.fromkeys(str(r.get("source") or "Anime") for r in rows))
        shown = ", ".join(sources[:3]) + (f" +{len(sources) - 3}" if len(sources) > 3 else "")
        lines.append((index, f"<b>{esc(cut(title, 80))}</b>", esc(shown)))
        callback = f"a:{keys[0]}:1" if len(keys) == 1 else f"ang:{qid}:{index - 1}:1"
        buttons.append(ui.btn(f"{index}. {cut(title, 45)}", callback))
        if picture is None:
            picture = next((r.get("cover") for r in rows
                            if str(r.get("cover", "")).startswith("http")), None)
    text = ui.head(f"🎬 {esc(cut(data['q'], 80))}") + ui.table(("#", "Title", "Sources"), lines)
    foot = f"{len(groups)} title{'s' if len(groups) != 1 else ''} · {total} result{'s' if total != 1 else ''}"
    if data.get("only"):
        foot += f" · only on {data['only']}"
    if data.get("adult"):
        foot += " · 18+ included"
    if data.get("took"):
        foot += f" · searched in {data['took']}s"
    text += ui.foot(foot)
    adult = bool(data.get("adult"))
    markup = ui.kb(*ui.rows(buttons, 1),
                   ui.pager(place, pages, lambda n: f"anr:{qid}:{n}"),
                   [ui.btn("Search again", "anime", "🔍"), ui.btn("Choose site", "as", "🌐"),
                    ui.btn("🎛 Sources", "asmf:1:all")],
                   [ui.btn("18+: on" if adult else "18+: off", "a18", "🔞", "red" if adult else None),
                    ui.btn("Recent", "arecent", "🕘"), ui.btn("Home", "home", "🏠")])
    return text, markup, picture


@button("anr")
async def anime_results_page(bot, query, qid, page="1"):
    text, markup, picture = await _anime_results(qid, page)
    await ui.show(bot, query, text, markup, picture)


@button("ang")
async def anime_group(bot, query, qid, index="0", page="1"):
    """One anime, every source that has it — pick a source to open it."""
    data = await db.ref(qid)
    if not data:
        raise Gone("This anime search is too old. Send the title again.")
    try:
        idx = int(index)
    except (TypeError, ValueError):
        idx = 0
    groups = data["groups"]
    if not 0 <= idx < len(groups):
        raise Gone("This anime group is too old. Search again.")
    loaded = await db.batch_refs(groups[idx])
    pairs = [(k, loaded[k]) for k in groups[idx] if k in loaded]
    from .. import anime_sites

    def _health_rank(pair):
        prefix = str(pair[1].get("id", "")).split(":", 1)[0]
        return anime_sites.health_rank(prefix) if prefix in anime_sites.SITES else 1

    pairs.sort(key=_health_rank)  # healthy first; priority order kept within a tier
    if not pairs:
        raise Gone("This anime group is too old. Search again.")
    pages = -(-len(pairs) // GROUP_PER_PAGE) or 1
    try:
        place = max(1, min(int(page), pages))
    except (TypeError, ValueError):
        place = 1
    part = pairs[(place - 1) * GROUP_PER_PAGE:place * GROUP_PER_PAGE]
    titles = data.get("titles") or []
    title = _pretty_title(titles[idx] if idx < len(titles) else str(pairs[0][1].get("title", "Anime")))
    def _dot(r):
        prefix = str(r.get("id", "")).split(":", 1)[0]
        return anime_sites.health_dot(prefix) + " " if prefix in anime_sites.SITES else ""

    buttons = [ui.btn(f"{_dot(r)}{cut(str(r.get('source') or 'Anime'), 20)} · {cut(_pretty_title(str(r.get('title', ''))), 36)}",
                      f"a:{k}:1") for k, r in part]
    picture = next((r.get("cover") for _k, r in pairs
                    if str(r.get("cover", "")).startswith("http")), None)
    text = ui.head(f"🎬 {esc(cut(title, 80))}") + ui.note(
        f"<b>{len(pairs)}</b> sources have this anime — same episodes everywhere, pick any. "
        "The first one is usually the most reliable.")
    await ui.show(bot, query, text, ui.kb(
        *ui.rows(buttons, 1),
        ui.pager(place, pages, lambda n: f"ang:{qid}:{idx}:{n}"),
        [ui.btn("⬅️ All results", f"anr:{qid}:{idx // RESULTS_PER_PAGE + 1}", "🔙"),
         ui.btn("Home", "home", "🏠")]), picture)


async def _remember_recent(uid: int, query: str) -> None:
    """Keep the last 8 anime searches for the prompt's shortcuts (newest first, deduped)."""
    try:
        recent = [q for q in (await db.settings(uid)).get("recent_anime", []) if q.lower() != query.lower()]
        await db.set_setting(uid, "recent_anime", [query[:120], *recent][:8])
    except Exception:
        pass


async def run_search(bot, target, query: str, site_key: str = "", scope: str = "") -> None:
    """Search anime with a live thinking draft/update, streaming results as sites answer.

    scope="" uses the saved scope ("all" sources or the user's picked "mine"
    subset); "all"/"mine" override it for this search only. A site_key always
    searches just that site and is remembered as the last site.
    """
    uid = target.from_user.id
    query = (query or "").strip()
    if len(query) < 2:
        return await ui.send(bot, uid, ui.note("Send a longer anime title to search for."),
                             ui.kb([ui.btn("Search anime", "anime", "🔍", "blue"),
                                    ui.btn("Sources", "animesources", "🌐")]))
    await ui.typing(bot, uid)
    from .. import prefs
    choice = await prefs.load(uid)
    adult = bool(choice.get("adult"))
    mine = [k for k in (choice.get("anime_sites") or []) if isinstance(k, str)]
    eff_scope = (scope or str(choice.get("anime_scope") or "all")).lower()
    keys = (mine or None) if eff_scope == "mine" else None
    if site_key:
        from .. import anime_sites
        site = anime_sites.SITES.get(site_key)
        site_name = site.name if site else site_key
        try:
            await db.set_setting(uid, "anime_last_site", site_key)
        except Exception:
            pass
        status = await ui.send(bot, uid, ui.head(f"🎬 {esc(site_name)}") + ui.note(
            f"Searching <b>{esc(cut(query, 80))}</b> on {esc(site_name)}…"))
        started_at = time.monotonic()
        try:
            found = await anime.search_site(site_key, query, adult=adult)
        except Exception as exc:
            log.debug("site search failed: %r", exc)
            found = []
        if not found:
            # related results: this title may live on other sites (different
            # naming/romanization) — search everywhere before giving up
            if status:
                await ui.edit(bot, status, ui.head(f"🎬 {esc(site_name)}") + ui.note(
                    f"No results for <b>{esc(cut(query, 80))}</b> on {esc(site_name)} — looking on other sites…"))
            try:
                related = await anime.search(query, adult=adult)
            except Exception as exc:
                log.debug("related anime search failed: %r", exc)
                related = []
            if related:
                qid = await _store_anime_results(uid, query, related,
                                                 took=int(time.monotonic() - started_at),
                                                 adult=adult, only="other sites")
                text, markup, _picture = await _anime_results(qid, 1)
                text = ui.note(f"No results on <b>{esc(site_name)}</b> — related results from other sources:") + text
                if status:
                    await ui.edit(bot, status, text, markup)
                return
            text = ui.head(f"🎬 {esc(site_name)}") + ui.note(
                f"No results for <b>{esc(cut(query, 80))}</b> on {esc(site_name)} or anywhere else. "
                "Try a shorter title or the romaji name.")
            if status:
                await ui.edit(bot, status, text, ui.kb([ui.btn("Search all sites", "anime", "🔍", "blue"),
                                                        ui.btn("Choose site", "as", "🌐"), ui.btn("Home", "home", "🏠")]))
            return
        await _remember_recent(uid, query)
        qid = await _store_anime_results(uid, query, found,
                                         took=int(time.monotonic() - started_at),
                                         adult=adult, only=site_name)
        text, markup, _picture = await _anime_results(qid, 1)
        if status:
            await ui.edit(bot, status, text, markup)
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
            top, seen_keys = [], set()
            for r in found_so_far:
                k = anime.title_key(str(r.get("title", "")))
                if k and k not in seen_keys:
                    seen_keys.add(k)
                    top.append(r)
                if len(top) >= 5:
                    break
            table = ui.table(None, [(esc(cut(str(r.get("title", "")), 55)), esc(r.get("source", ""))) for r in top])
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
        found_so_far.sort(key=lambda r: 0 if query.lower() in str(r.get("title", "")).lower() else 1)
        try:
            await live.update(_progress_text())
        except Exception:
            pass

    await live.start(ui.head(f"🎬 {esc(cut(query, 80))}") + "<tg-thinking>Starting search…</tg-thinking>")
    started[0] = __import__("time").monotonic()
    try:
        search_kw = {"keys": keys} if keys else {}
        found = await anime.search(query, adult=adult, progress=progress, on_found=on_found, **search_kw)
    except Exception as exc:
        log.debug("anime search failed: %r", exc)
        found = []
    if found:
        await _remember_recent(uid, query)
    if not found:
        text = ui.head("🎬 Anime search") + ui.note(
            f"No anime found for <b>{esc(cut(query, 80))}</b>. Try a shorter title or the romaji name, "
            "or toggle 18+ if it is an adult title.")
        buttons = [[ui.btn("Try again", "anime", "🔄")]]
        if keys:
            text += ui.note(f"Only your {len(keys)} picked sources were searched — "
                            f"<code>/anime all {esc(cut(query, 40))}</code> tries every site.")
            buttons.append([ui.btn("🎛 My sources", "asmf:1:all"), ui.btn("🌐 One site", "as")])
        else:
            buttons.append([ui.btn("🌐 Choose a site", "as"), ui.btn("🎛 My sources", "asmf:1:all")])
        buttons.append([ui.btn("Home", "home", "🏠")])
        await live.finish(text, ui.kb(*buttons))
        return
    took = int(time.monotonic() - started[0]) if started[0] else 0
    qid = await _store_anime_results(uid, query, found, took=took, adult=adult,
                                     only=f"your {len(keys)} sources" if keys else "")
    text, markup, picture = await _anime_results(qid, 1)
    await live.finish(text, markup, picture=picture)


@command("animesources", "vsources", about="List every anime and 18+ video source", section="Reading", mode="anime")
@button("animesources")
async def anime_sources(bot, message, _=""):
    from .. import prefs
    chat = getattr(message, "chat", None) or message.message.chat  # command message or button query
    choice = await prefs.load(message.from_user.id)
    adult = bool(choice.get("adult"))
    mine = {k for k in (choice.get("anime_sites") or []) if isinstance(k, str)}
    from .. import anime_sites
    rows = anime.sources(adult=adult)
    good, shaky, down = anime_sites.health_counts()
    lines = []
    for key, name, is_adult in rows:
        site = anime_sites.SITES.get(key)
        status = anime_sites.health_dot(site.key) if site is not None else "✅"
        star = "⭐ " if key in mine else ""
        lines.append((f"{star}{status} {esc(name)}", "🔞 18+" if is_adult else "Anime"))
    text = ui.head("🎬 Anime sources") + ui.note(
        f"I search <b>{len(rows)}</b> sources at once. "
        f"✅ {good} healthy" + (f" · 🟡 {shaky} shaky" if shaky else "") + f" · 🔴 {down} down."
        + (f" ⭐ <b>{len(mine)}</b> in your sources." if mine else "")
        + ("" if adult else " Turn on 18+ in settings to include adult sources.")) + ui.table(("Source", "Type"), lines[:80])
    if len(lines) > 80:
        text += ui.foot(f"and {len(lines) - 80} more")
    await ui.send(bot, chat.id, text, ui.kb(
        [ui.btn("Search anime", "anime", "🔍", "blue"), ui.btn("Search one site", "as", "🌐")],
        [ui.btn("🎛 My sources", "asmf:1:all"), ui.btn("Settings", "s:look", "⚙️")]))


@command("animecheck", about="Check which anime sources answer right now", level=OWNER, section="Owner", mode="anime")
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


@command("animeengines", about="Which anime download engines are installed", section="Reading", mode="anime")
async def anime_engines(bot, message, _):
    from .. import engines as engine_registry
    rows = engine_registry.status_rows()
    installed = sum(1 for _, status in rows if status.startswith("✅"))
    text = ui.head("⚙️ Anime download engines") + ui.note(
        f"<b>{installed} of {len(rows)}</b> engines installed. Every download tries the fast "
        "engines first (direct .m3u8 → built-in parallel HLS engine, then ffmpeg/aria2/wget2/"
        "curl/axel…) with <b>yt-dlp as the last stage</b>; watch/embed pages go straight to "
        "yt-dlp because only it can read the page. The sent file is always <b>MP4 or MKV</b>, "
        "with a video thumbnail.") \
        + ui.table(("Engine", "Status"), rows)
    await ui.send(bot, message.chat.id, text, ui.kb([ui.btn("Search anime", "anime", "🔍", "blue"),
                                                      ui.btn("Home", "home", "🏠")]))


@command("animesite", "site", about="Search one anime/hanime site: /animesite <site> <title>", section="Reading", mode="anime")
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
    """Site-wise anime search: pick a source, then search it.

    ⭐ = in your picked sources, 📌 = last site searched; picked sites sort
    first so the usual ones are one tap away."""
    from .. import anime_sites
    uid = target.from_user.id
    choice = await prefs.load(uid)
    mine = {k for k in (choice.get("anime_sites") or []) if isinstance(k, str)}
    last_key = str(choice.get("anime_last_site") or "")
    scope = str(choice.get("anime_scope") or "all")
    sites = list(anime_sites.SITES.values())
    tabs = [("all", "🌐 All"), ("sfw", "🎬 Anime"), ("adult", "🔞 18+")]
    if lang == "sfw":
        sites = [s for s in sites if not s.adult]
    elif lang == "adult":
        sites = [s for s in sites if s.adult]
    sites.sort(key=lambda s: (anime_sites.health_rank(s.key), s.key not in mine, s.name.lower()))
    per_page = 21
    pages = max(1, -(-len(sites) // per_page))
    try:
        place = max(1, min(int(page or 1), pages))
    except (TypeError, ValueError):
        place = 1
    part = sites[(place - 1) * per_page:place * per_page]
    buttons = []
    for site in part:
        dot = anime_sites.health_dot(site.key) + " "
        mark = "📌 " if site.key == last_key else "⭐ " if site.key in mine else ""
        buttons.append(ui.btn(dot + mark + cut(site.name, 24), f"ass:{site.key}"))
    good = shaky = down = 0
    for _site in sites:
        _state = anime_sites.health_state(_site.key)
        if _state == "good":
            good += 1
        elif _state == "shaky":
            shaky += 1
        else:
            down += 1
    text = ui.head("🌐 Search one anime site") + ui.note(
        f"<b>{len(sites)}</b> sites · ✅ {good} healthy"
        + (f" · 🟡 {shaky} shaky" if shaky else "")
        + f" · 🔴 {down} down."
        + (f" ⭐ {len(mine)} in your sources." if mine else "")
        + " Tap a site to search only that site, then pick what to download.")
    search_label = f"🔍 My sources ({len(mine)})" if scope == "mine" and mine else "🔍 Search anime"
    await ui.show(bot, target, text, ui.kb(
        [ui.btn(label, f"as:{place}:{code}", color="blue" if code == lang else None) for code, label in tabs],
        *ui.rows(buttons, 3), ui.pager(place, pages, lambda n: f"as:{n}:{lang}"),
        [ui.btn(search_label, "anime", "🔍", "green"), ui.btn("🎛 My sources", "asmf:1:all")],
        [ui.btn("Home", "home", "🏠")]))


def _anime_tab_sites(tab: str):
    """Sites for a picker tab (all / sfw / adult), healthiest first."""
    from .. import anime_sites
    sites = list(anime_sites.SITES.values())
    if tab == "sfw":
        sites = [s for s in sites if not s.adult]
    elif tab == "adult":
        sites = [s for s in sites if s.adult]
    sites.sort(key=lambda s: (anime_sites.health_rank(s.key), s.name.lower()))
    return sites


async def _my_sites(uid: int) -> list[str]:
    choice = await prefs.load(uid)
    return [k for k in (choice.get("anime_sites") or []) if isinstance(k, str)]


@button("asmf")
async def my_sources_page(bot, target, page="1", tab="all"):
    """Pick the subset of anime sources searched when the scope is 'mine'."""
    from .. import anime_sites
    uid = target.from_user.id
    tab = tab if tab in ("all", "sfw", "adult") else "all"
    mine = set(await _my_sites(uid))
    scope = str((await prefs.load(uid)).get("anime_scope") or "all")
    sites = _anime_tab_sites(tab)
    sites.sort(key=lambda s: (s.key not in mine, anime_sites.health_rank(s.key), s.name.lower()))
    per_page = 14
    pages = max(1, -(-len(sites) // per_page))
    try:
        place = max(1, min(int(page or 1), pages))
    except (TypeError, ValueError):
        place = 1
    part = sites[(place - 1) * per_page:place * per_page]
    buttons = []
    for site in part:
        mark = "⭐" if site.key in mine else "⬜"
        dot = anime_sites.health_dot(site.key)
        buttons.append(ui.btn(f"{mark} {dot} {cut(site.name, 22)}", f"asm:{site.key}:{place}:{tab}"))
    tabs = [("all", "🌐 All"), ("sfw", "🎬 Anime"), ("adult", "🔞 18+")]
    text = ui.head("🎛 My anime sources") + ui.note(
        f"⭐ picked = searched when the scope is <b>My sources</b>. "
        f"<b>{len(mine)}</b> picked · scope now: <b>{'⭐ mine' if scope == 'mine' else '🌐 all'}</b>. "
        "Tap sites to add/remove them.")
    await ui.show(bot, target, text, ui.kb(
        [ui.btn(label, f"asmf:{place}:{code}", color="blue" if code == tab else None) for code, label in tabs],
        *ui.rows(buttons, 2), ui.pager(place, pages, lambda n: f"asmf:{n}:{tab}"),
        [ui.btn("🌐 All in tab", f"asmb:all:{tab}"), ui.btn("⬜ None in tab", f"asmb:none:{tab}", "🗑")],
        [ui.btn("🔍 Search", "anime", "🔍", "blue"), ui.btn("🌐 One site", "as"), ui.btn("Home", "home", "🏠")]))


@button("asm")
async def my_sources_toggle(bot, query, site_key, page="1", tab="all"):
    from .. import anime_sites
    uid = query.from_user.id
    mine = await _my_sites(uid)
    site = anime_sites.SITES.get(site_key or "")
    if site is None:
        raise Gone("That anime site is not configured.")
    if site.key in mine:
        mine = [k for k in mine if k != site.key]
        await ui.toast(query, f"Removed {site.name}", True)
    else:
        mine.append(site.key)
        await ui.toast(query, f"⭐ Added {site.name}", True)
    await db.set_setting(uid, "anime_sites", mine)
    return await my_sources_page(bot, query, page, tab)


@button("asmb")
async def my_sources_bulk(bot, query, value, tab="all"):
    uid = query.from_user.id
    tab = tab if tab in ("all", "sfw", "adult") else "all"
    tab_keys = [s.key for s in _anime_tab_sites(tab)]
    mine = await _my_sites(uid)
    if str(value or "").lower() == "all":
        merged = list(dict.fromkeys([*mine, *tab_keys]))
        await db.set_setting(uid, "anime_sites", merged)
        await ui.toast(query, f"⭐ {len(merged)} sources picked", True)
    else:
        kept = [k for k in mine if k not in set(tab_keys)]
        await db.set_setting(uid, "anime_sites", kept)
        await ui.toast(query, "Cleared this tab", True)
    return await my_sources_page(bot, query, "1", tab)


async def _prompt_site_title(bot, target, site) -> None:
    """Ask for a title to search on one specific site."""
    from .. import anime_sites
    from ..router import ask
    status = {"good": "✅ healthy", "shaky": "🟡 shaky — failed once recently",
              "down": "🔴 not answering lately"}[anime_sites.health_state(site.key)]

    async def answer(bot, message):
        text = (message.text or "").strip()
        if not text:
            return False
        if text.startswith(("http://", "https://")):  # a pasted link opens its series directly
            return await open_anime_link(bot, message, text)
        await run_search(bot, message, text, site.key)

    await ask(bot, target, ui.head(f"🌐 {esc(site.name)}") + ui.kv([
        ("Site", esc(site.name)), ("Health", status), ("Type", "🔞 18+" if site.adult else "🎬 Anime"),
    ]) + ui.note("Send the anime title to search on this site:"), answer, "as")


@button("ass")
async def anime_site_search_prompt(bot, target, site_key):
    from .. import anime_sites
    site = anime_sites.SITES.get(site_key)
    if site is None:
        raise Gone("That anime site is not configured.")
    await _prompt_site_title(bot, target, site)


@button("alp")
async def anime_last_site_prompt(bot, target, *_):
    """Re-search the site used last time (one tap from the search prompt)."""
    from .. import anime_sites
    choice = await prefs.load(target.from_user.id)
    site = anime_sites.SITES.get(str(choice.get("anime_last_site") or ""))
    if site is None:
        raise Gone("No last site yet — pick one with 🌐 One site… first.")
    await _prompt_site_title(bot, target, site)


@command("anime", "an", about="Search anime and download episodes", section="Reading", mode="anime")
async def anime_command(bot, message, query):
    text = (query or "").strip()
    scope = ""
    parts = text.split(None, 1)
    if len(parts) == 2 and parts[0].lower() in ("all", "mine"):
        scope, text = parts[0].lower(), parts[1].strip()
    if len(text) < 2:
        return await ui.send(bot, message.chat.id, ui.head("🎬 Anime") + ui.note(
            "Send an anime title after the command, e.g. <code>/anime one piece</code>. "
            "Prefix with <code>all</code> or <code>mine</code> to choose the sources for this search."))
    await run_search(bot, message, text, scope=scope)


async def _media_list(bot, message, items, head: str, empty_note: str) -> None:
    """AniList media rows with watch buttons (shared by /trending and /new)."""
    if not items:
        return await ui.send(bot, message.chat.id, ui.head(head) + ui.note(empty_note))
    rows, buttons = [], []
    for index, item in enumerate(items[:10], 1):
        await db.put_refs({f"trend:{item['id']}": {"title": item["title"]}})
        meta = " · ".join(part for part in (
            f"⭐ {item['score'] / 10:.1f}" if item.get("score") else "",
            f"{item['episodes']} ep" if item.get("episodes") else "",
            item.get("format") or "") if part)
        rows.append((f"{index}. {cut(item['title'], 34)}", meta or None))
        buttons.append(ui.btn(f"▶ {cut(item['title'], 22)}", f"atd:{item['id']}"))
    await ui.send(bot, message.chat.id, ui.head(head) + ui.kv(rows)
                  + ui.note("Tap a title below to find its episodes."),
                  ui.kb(*ui.rows(buttons, 2), [ui.btn("Search anime", "anime", "🔍", "blue")]))


@command("trending", about="Trending anime right now (AniList)", section="Reading", mode="anime")
async def trending_command(bot, message, _arg):
    data = await anime.discover()
    await _media_list(bot, message, data.get("trending") or [], "🔥 Trending now",
                      "I couldn't load the trending list right now. "
                      "Try <code>/anime &lt;title&gt;</code> instead.")


@command("new", "newanime", about="New anime this season (AniList)", section="Reading", mode="anime")
async def new_season_command(bot, message, _arg):
    data = await anime.discover()
    await _media_list(bot, message, data.get("new") or [], "🆕 New this season",
                      "I couldn't load this season's new anime right now. "
                      "Try <code>/trending</code> instead.")


async def _manga_media_list(bot, message, items, head: str, empty_note: str) -> None:
    """AniList manga rows with read buttons (shared by /topmanga and /newmanga)."""
    if not items:
        return await ui.send(bot, message.chat.id, ui.head(head) + ui.note(empty_note))
    rows, buttons = [], []
    for index, item in enumerate(items[:10], 1):
        await db.put_refs({f"trendm:{item['id']}": {"title": item["title"]}})
        meta = " · ".join(part for part in (
            f"⭐ {item['score'] / 10:.1f}" if item.get("score") else "",
            f"{item['chapters']} ch" if item.get("chapters") else "",
            item.get("format") or "") if part)
        rows.append((f"{index}. {cut(item['title'], 34)}", meta or None))
        buttons.append(ui.btn(f"📖 {cut(item['title'], 22)}", f"mtd:{item['id']}"))
    await ui.send(bot, message.chat.id, ui.head(head) + ui.kv(rows)
                  + ui.note("Tap a title below to find its chapters."),
                  ui.kb(*ui.rows(buttons, 2), [ui.btn("Search manga", "find", "🔍", "blue")]))


@command("topmanga", "trendingmanga", about="Trending manga right now (AniList)", section="Reading", mode="manga")
async def top_manga_command(bot, message, _arg):
    data = await anime.discover_manga()
    await _manga_media_list(bot, message, data.get("trending") or [], "🔥 Trending manga",
                            "I couldn't load the trending manga list right now. "
                            "Try <code>/search &lt;title&gt;</code> instead.")


@command("newmanga", about="New manga on AniList, newest first", section="Reading", mode="manga")
async def new_manga_command(bot, message, _arg):
    data = await anime.discover_manga()
    await _manga_media_list(bot, message, data.get("new") or [], "🆕 New manga",
                            "I couldn't load the new manga list right now. "
                            "Try <code>/topmanga</code> instead.")


@button("mtd")
async def manga_trending_open(bot, query, anilist_id):
    """Read button from /topmanga or /newmanga: search this title everywhere."""
    from . import search as manga_search
    data = await db.ref(f"trendm:{anilist_id}")
    if not data:
        raise Gone("This list is too old. Send /topmanga again.")
    await manga_search.run(bot, query, data["title"])


@command("similar", about="More anime like a title (AniList recommendations)", section="Reading", mode="anime")
async def similar_command(bot, message, query):
    title = (query or "").strip()
    if len(title) < 2:
        return await ui.send(bot, message.chat.id, ui.head("✨ Similar anime") + ui.note(
            "Send a title after the command, e.g. <code>/similar frieren</code>."))
    mid = await anime.search_media_id(title, "ANIME")
    if not mid:
        return await ui.send(bot, message.chat.id, ui.head("✨ Similar anime") + ui.note(
            f"No AniList match for <b>{esc(title)}</b>. Try the English or romaji title — "
            "or <code>/anime &lt;title&gt;</code> to search the sources directly."))
    items = await anime.recommendations(mid, "ANIME")
    await _media_list(bot, message, items, "✨ More like this",
                      "AniList has no recommendations for that title yet.")


@command("similarmanga", about="More manga like a title (AniList recommendations)", section="Reading", mode="manga")
async def similar_manga_command(bot, message, query):
    title = (query or "").strip()
    if len(title) < 2:
        return await ui.send(bot, message.chat.id, ui.head("✨ Similar manga") + ui.note(
            "Send a title after the command, e.g. <code>/similarmanga solo leveling</code>."))
    mid = await anime.search_media_id(title, "MANGA")
    if not mid:
        return await ui.send(bot, message.chat.id, ui.head("✨ Similar manga") + ui.note(
            f"No AniList match for <b>{esc(title)}</b>. Try the English or romaji title — "
            "or <code>/search &lt;title&gt;</code> to search the sources directly."))
    items = await anime.recommendations(mid, "MANGA")
    await _manga_media_list(bot, message, items, "✨ More like this",
                            "AniList has no recommendations for that title yet.")


@command("airing", about="Anime airing today, with episode times", section="Reading", mode="anime")
async def airing_command(bot, message, _arg):
    data = await anime.discover()
    items = data.get("airing") or []
    if not items:
        return await ui.send(bot, message.chat.id, ui.head("📅 Airing today") + ui.note(
            "Nothing on the airing list right now — try <code>/trending</code> instead."))
    rows, buttons = [], []
    for item in items[:12]:
        await db.put_refs({f"trend:{item['id']}": {"title": item["title"]}})
        secs = int(item.get("in") or 0)
        when = f"in {anime._fmt_eta(secs)}" if secs >= 0 else f"aired {anime._fmt_eta(-secs)} ago"
        rows.append((cut(item["title"], 34), f"Ep {item.get('episode') or '?'} · {when}"))
        buttons.append(ui.btn(f"▶ {cut(item['title'], 22)}", f"atd:{item['id']}"))
    await ui.send(bot, message.chat.id,
                  ui.head("📅 Airing today") + ui.note(esc(data.get("season_label") or "Today's schedule."))
                  + ui.kv(rows) + ui.note("Tap a title below to find its episodes."),
                  ui.kb(*ui.rows(buttons, 2), [ui.btn("Search anime", "anime", "🔍", "blue")]))


@button("atd")
async def trending_open(bot, query, anilist_id):
    """Watch button from /trending or /airing: search this title everywhere."""
    data = await db.ref(f"trend:{anilist_id}")
    if not data:
        raise Gone("This list is too old. Send /trending again.")
    await run_search(bot, query, data["title"])


@button("anime")
async def anime_button(bot, target, *_):
    """Anime search prompt with source-scope options (all / my sources / last site)."""
    from .. import anime_sites
    from ..router import ask
    uid = target.from_user.id
    choice = await prefs.load(uid)
    mine = [k for k in (choice.get("anime_sites") or []) if isinstance(k, str)]
    scope = "mine" if str(choice.get("anime_scope") or "all") == "mine" else "all"
    last_site = anime_sites.SITES.get(str(choice.get("anime_last_site") or ""))
    if scope == "mine" and mine:
        scope_text = f"⭐ Your {len(mine)} source{'s' if len(mine) != 1 else ''}"
    elif scope == "mine":
        scope_text = "⭐ My sources (none picked — searching all)"
    else:
        scope_text = f"🌐 All sources ({len(anime.sources(adult=bool(choice.get('adult'))))})"
    rows_data = [("Scope", scope_text)]
    if last_site is not None:
        rows_data.append(("Last site", esc(last_site.name)))
    if choice.get("anime_quality"):
        rows_data.append(("Default quality",
                          esc(QUALITY_LABELS.get(str(choice["anime_quality"]), str(choice["anime_quality"])))))
    if int(choice.get("autodel") or 0):
        rows_data.append(("Auto-delete", f"after {int(choice['autodel'])}s"))
    scope_rows = [
        [ui.btn("🌐 All sources", "asc:all", color="blue" if scope == "all" else None),
         ui.btn(f"⭐ My sources ({len(mine)})", "asc:mine", color="blue" if scope == "mine" else None)],
    ]
    if last_site is not None:
        scope_rows.append([ui.btn(f"📌 {cut(last_site.name, 28)}", "alp")])
    scope_rows.append([ui.btn("🎛 Choose sources", "asmf:1:all"), ui.btn("🌐 One site…", "as")])
    try:
        recents = list((await db.settings(uid)).get("recent_anime", []))[:4]
    except Exception:
        recents = []
    for start in range(0, len(recents), 2):
        scope_rows.append([ui.btn(f"🕘 {cut(q, 24)}", f"arq:{i}")
                           for i, q in enumerate(recents[start:start + 2], start)])

    async def answer(bot, message):
        text = (message.text or "").strip()
        if not text:
            return False
        if text.startswith(("http://", "https://")):  # a pasted link, not a title
            return await open_anime_link(bot, message, text)
        await run_search(bot, message, text)

    await ask(bot, target, ui.head("🎬 Anime search") + ui.kv(rows_data)
              + ui.note("Send the anime title you want."), answer, extra=scope_rows)


@button("asc")
async def anime_scope_set(bot, query, scope):
    """Save the anime search scope: every source, or only the picked subset."""
    uid = query.from_user.id
    value = "mine" if str(scope or "").lower() == "mine" else "all"
    await db.set_setting(uid, "anime_scope", value)
    mine = await _my_sites(uid)
    if value == "mine" and not mine:
        await ui.toast(query, "Pick your sources ⭐", True)
        return await my_sources_page(bot, query, "1", "all")
    await ui.toast(query, f"Scope: your {len(mine)} sources ⭐" if value == "mine" else "Scope: all sources 🌐", True)
    return await anime_button(bot, query)


async def _episode_page(key: str) -> int:
    """Page of the episode list the user was last looking at, so Back
    buttons from pickers/results return to the same page (1 by default)."""
    try:
        ref = await db.ref(f"lp:{key}")
        return max(1, int((ref or {}).get("page") or 1))
    except Exception:
        return 1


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
    seen_nums: set[str] = set()
    unique = []
    for ep in episodes:  # providers repeat and mis-order numbers; the list should not
        marker = str(ep.get("num"))
        if marker not in seen_nums:
            seen_nums.add(marker)
            unique.append(ep)

    def _sort_key(ep):
        num = str(ep.get("num") or "")
        return (0, float(num), "") if num.replace(".", "", 1).isdigit() else (1, 0.0, num)

    episodes = sorted(unique, key=_sort_key)
    last_choice = ((await db.settings(query.from_user.id)).get("anime_last") or {})
    watched_ep = str(last_choice.get("ep") or "") if last_choice.get("key") == key else ""
    if not episodes:
        return await ui.show(bot, query, ui.head(f"🎬 {esc(info['title'])}") + ui.note("No episodes listed."),
                             ui.kb([ui.btn("Back", "anime", "🔙"), ui.btn("Home", "home", "🏠")]))
    pages = -(-len(episodes) // EPS_PER_PAGE)
    place = max(1, min(int(page), pages))
    part = episodes[(place - 1) * EPS_PER_PAGE:place * EPS_PER_PAGE]
    buttons = [ui.btn(f"E{cut(ep['title'].replace('Episode ', ''), 12)}", f"ae:{key}:{ep['num']}",
                      color="blue" if watched_ep and str(ep.get("num")) == watched_ep else None)
               for ep in part]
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
    first = min(episodes, key=_ep_order)
    facts = [("Episodes", f"{len(episodes)}"), ("Latest", f"E{latest['num']}"), ("Source", esc(source))]
    if watched_ep:
        facts.insert(2, ("Last watched", f"E{watched_ep}"))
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
    facts.append(("Download", "multi-engine · native HLS / aria2 / ffmpeg … yt-dlp last"))
    text = ui.head(f"🎬 {esc(cut(title, 90))}") + ui.kv(facts)
    if info.get("description"):
        text += ui.details("📝 Synopsis", f"<p>{esc(cut(str(info['description']), 1400))}</p>", opened=False)
    note = "Tap an episode to pick quality & download, or use the buttons below."
    if pages > 1:
        start = (place - 1) * EPS_PER_PAGE + 1
        note += f" Showing {start}–{len(episodes) if place == pages else place * EPS_PER_PAGE} of {len(episodes)}."
    if pages > 1 and len(part) > 1:
        note += f" This page: E{part[0]['num']}–E{part[-1]['num']}."
    text += ui.note(note)
    other_key = "a" + digest(f"other:{data['id']}", 10)
    await db.put_refs({other_key: {"id": data["id"], "title": title}, f"lp:{key}": {"page": place}})
    page_row = ([ui.btn("⏮ Page 1", f"a:{key}:1"), ui.btn(f"Page {pages} ⏭", f"a:{key}:{pages}")]
                if pages > 2 else [])
    following = any(r["sid"] == data["id"] for r in await anime_watch.user_tracks(query.from_user.id))
    cover_url = info.get("cover") or data.get("cover") or ""
    picture = cover_url if str(cover_url).startswith("http") else None
    await ui.show(bot, query, text, ui.kb(*ui.rows(buttons, 4),
        ui.pager(place, pages, lambda n: f"a:{key}:{n}"),
        page_row,
        [ui.btn(f"🎬 Latest · E{latest['num']}", f"ae:{key}:{latest['num']}", "▶️", "blue"),
         ui.btn(f"⬇️ Download all ({len(episodes)})", f"aq:{key}", "📥", "green")],
        [ui.btn("🔢 Episode range", f"ar:{key}"),
         ui.btn(f"⏮ First · E{first['num']}", f"ae:{key}:{first['num']}")],
        [ui.btn("🔔 Auto upload: on" if following else "🔔 Auto upload", f"af:{key}",
                "green" if following else None),
         ui.btn("🌐 Other sites", f"ao:{other_key}", "🔍")],
        [ui.btn("Search again", "anime", "🔍"), ui.btn("Home", "home", "🏠")]), picture)


def _quality_kb(key: str, ep: str, prefix: str = "ae", page: int = 1) -> object:
    buttons = [ui.btn(label, f"{prefix}:{key}:{ep}:{q}") for q, label in QUALITIES]
    return ui.kb(*ui.rows(buttons, 2), [ui.btn("Back", f"a:{key}:{page}", "🔙")])


def _quality_choices(heights) -> list[tuple[str, str]]:
    """Picker entries for the qualities this episode actually offers.

    Detected heights are shown as-is (deduped, sane range); when probing
    failed the standard list is used so the user can still choose.
    """
    def label(height: int) -> str:
        icon = "📱" if height <= 480 else "💾" if height <= 720 else "🔥"
        return f"{icon} {height}p"

    seen: set[int] = set()
    clean: list[int] = []
    for value in heights or []:
        try:
            height = int(value)
        except (TypeError, ValueError):
            continue
        if 144 <= height <= 4320 and height not in seen:
            seen.add(height)
            clean.append(height)
    if not clean:
        return list(QUALITIES)
    choices = [(str(h), label(h)) for h in sorted(clean)[:7]]
    choices.append(("best", "🏆 Original · best available"))
    return choices


@button("ae")
async def pick_quality(bot, query, key, ep, quality=""):
    data = await db.ref(key)
    if not data:
        raise Gone("This anime result is too old. Search again.")
    if not quality:
        saved = (await prefs.load(query.from_user.id)).get("anime_quality")
        if saved in QUALITY_LABELS:
            return await _download_one(bot, query, key, str(ep), saved)
        await ui.toast(query, "Checking available qualities…")
        try:
            heights = await asyncio.wait_for(anime.probe_qualities(data["id"], str(ep)), timeout=12)
        except Exception:
            heights = []
        try:  # same probe run filled the meta cache — no extra network, and
            # duration shows even when the heights list came back empty
            ep_duration, ep_size = anime.cached_meta(data["id"], str(ep))
        except Exception:
            ep_duration, ep_size = None, None
        choices = _quality_choices(heights)
        detected_qs = [q for q, _label in choices if q != "best"]
        detected = ", ".join(f"{q}p" for q in detected_qs[:6]) if heights else "couldn't probe this source — full list"
        facts = [
            ("Episode", esc(str(ep))),
            ("Source", esc(data.get("source") or "Anime")),
            ("Available", esc(detected)),
        ]
        if ep_duration:
            facts.append(("Duration", f"⏱ {_duration_text(ep_duration)}"))
        if ep_size:
            facts.append(("Size", f"💾 ~{_size_text(ep_size)}"))
        facts.append(("Format", "MP4/MKV with thumbnail"))
        text = ui.head(f"⬇️ Download — {esc(cut(data['title'], 70))}") + ui.kv(facts)             + ui.note("Choose a download quality:")
        next_row = []
        if str(ep).isdigit():
            next_row = [ui.btn(f"⏭ Episode {int(ep) + 1}", f"ae:{key}:{int(ep) + 1}")]
        return await ui.show(bot, query, text,
            ui.kb(*ui.rows([ui.btn(label, f"ae:{key}:{ep}:{q}") for q, label in choices], 2),
                  next_row,
                  [ui.btn("⚙️ Set default quality", f"adq:{key}:{ep}")],
                  [ui.btn("Watch / direct link (VLC/MX Player)", f"ald:{key}:{ep}", "▶️")],
                  [ui.btn("⬇️ Download all episodes", f"aq:{key}", "📥", "green")],
                  [ui.btn("Back", f"a:{key}:{await _episode_page(key)}", "🔙")]))
    await _download_one(bot, query, key, str(ep), quality)


async def download_direct_link(bot, message, url):
    """A pasted .m3u8/.mp4 link in anime mode: download it with the engines
    and send it back — no hunting for links on sites needed."""
    uid = message.from_user.id
    name = urlsplit(url).path.rsplit("/", 1)[-1] or "episode"
    status = await ui.send(bot, uid, ui.head("🔗 Your link") + ui.note(
        f"Downloading <b>{esc(cut(name, 60))}</b> with the download engines…"))
    await ui.typing(bot, uid, "upload_video")
    state: dict = {"p": None, "message": status, "finished": False}

    def progress(payload: dict) -> None:
        state["p"] = payload

    watcher = asyncio.create_task(_live_progress(bot, uid, "Direct link", "—", "best", state))
    try:
        path = await anime.download_direct(url, progress=progress)
        state["finished"] = True
        watcher.cancel()
        caption = f"🔗 <b>{esc(cut(name, 60))}</b>\nDownloaded from your link · 🏆 Original"
        sent = await anime.send_episode(bot, uid, path, caption)
        await _schedule_autodel(bot, uid, sent, uid)
        try:
            file_bytes = path.stat().st_size
        except Exception:
            file_bytes = 0
        anime.cleanup(path)
        if status:
            await ui.edit(bot, status, ui.head("✅ Download complete") + ui.kv([
                ("Size", f"💾 {_size_text(file_bytes)}" if file_bytes else None),
                ("Format", esc(path.suffix.upper().lstrip(".") or "—")),
                ("Engine", esc(str((state.get("p") or {}).get("engine") or "auto"))),
            ]), ui.kb([ui.btn("🔗 Another link", "anime", "🔗"), ui.btn("Home", "home", "🏠")]))
    except Exception as exc:
        state["finished"] = True
        watcher.cancel()
        log.info("anime direct link %s failed: %r", url, exc)
        if status:
            await ui.edit(bot, status, ui.head("⚠️ Download failed") + ui.note(
                              esc(_link_error_text(str(exc)[:250]))),
                          ui.kb([ui.btn("🔗 Another link", "anime", "🔗"), ui.btn("Home", "home", "🏠")]))


async def open_anime_link(bot, message, url: str) -> None:
    """A pasted link to an anime page in anime mode: open the series on a
    known site; for anything else hand the page itself to the download
    engines (yt-dlp reads the page to find the stream)."""
    from .. import anime_sites
    sid = anime_sites.sid_for_url(url)
    site = anime_sites.site_for_url(url)
    if sid:
        try:
            info = await asyncio.wait_for(anime.series(sid), timeout=30)
        except Exception:
            info = None
        if info and info.get("episodes"):
            key = "a" + digest(info["id"], 10)
            await db.put_refs({key: {"id": info["id"], "title": info.get("title") or "Anime",
                                     "source": site.name if site else "Anime"}})
            return await open_series(bot, message, key, "1")
    try:
        from .. import engine as manga_engine
        if await manga_engine.from_url(url) is not None:
            return await ui.send(bot, message.chat.id, ui.head("📚 That's a manga link") + ui.note(
                "That link belongs to a manga site, and the bot reads manga in <b>manga mode</b>. "
                "Switch with /mode manga and paste it again — I'll open the chapter list."))
    except Exception:
        pass
    return await download_direct_link(bot, message, url)


async def _schedule_autodel(bot, chat, sent, uid) -> None:
    """Privacy timer (AniwatchTvdl's /autodel): delete the episode file we
    just sent into this private chat once the user's timer runs out."""
    if sent is None or chat != uid:
        return
    try:
        secs = int((await prefs.load(uid)).get("autodel") or 0)
    except Exception:
        return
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


@command("autodel", about="Auto-delete sent files in this chat after N seconds: /autodel 300",
         section="Reading")
async def autodel_cmd(bot, message, secs=""):
    uid = message.from_user.id
    value = (secs or "").strip().lower()
    current = int((await prefs.load(uid)).get("autodel") or 0)
    if not value:
        state = f"currently {current} seconds" if current else "currently off"
        return await ui.send(bot, message.chat.id, ui.note(
            f"🗑 Auto-delete is {state}. Use <code>/autodel 300</code> (10 seconds to 24 hours) "
            "or <code>/autodel off</code>."))
    if value in ("off", "0", "no"):
        await db.set_setting(uid, "autodel", 0)
        return await ui.send(bot, message.chat.id, ui.note("🗑 Auto-delete off — sent episodes stay in this chat."))
    try:
        total = int(value)
    except ValueError:
        total = 0
    if not (10 <= total <= 86400):
        return await ui.send(bot, message.chat.id, ui.note(
            "⚠️ Send seconds between 10 and 86400, like <code>/autodel 300</code>, or <code>/autodel off</code>."))
    await db.set_setting(uid, "autodel", total)
    return await ui.send(bot, message.chat.id, ui.note(
        f"🗑 Done — episode files I send you here will vanish after {total} seconds."))


@button("ald")
async def anime_direct_link(bot, query, key, ep):
    """Stream-link mode: resolve the episode and hand over copyable direct
    URLs to watch in VLC / MX Player / mpv instead of downloading here."""
    data = await db.ref(key)
    if not data:
        raise Gone("This anime result is too old. Search again.")
    await ui.toast(query, "🔗 Resolving direct link…")
    try:
        urls = await asyncio.wait_for(anime.episode_sources(data["id"], str(ep)), timeout=45)
    except Exception:
        urls = []
    urls = [u for u in (urls or []) if u][:3]
    if not urls:
        raise Gone("No direct link found for this episode — try downloading instead.")
    links = "\n".join(f"<code>{esc(u)}</code>" for u in urls)
    if len(urls) > 1:
        links += ui.note("First link is the best playable source; the rest are fallbacks.")
    text = ui.head(f"🔗 Direct links — {esc(cut(data['title'], 70))}") + ui.kv([
        ("Episode", esc(str(ep))),
    ]) + ui.note("Tap a link to copy it, then open it in VLC, MX Player or mpv:") + links
    copy_row = [ui.btn("📋 Copy best link", copy_text=urls[0])] if len(urls[0]) <= 200 else []
    await ui.show(bot, query, text,
                  ui.kb(copy_row,
                        [ui.btn("⬇️ Download instead", f"ae:{key}:{ep}"),
                         ui.btn("Back", f"a:{key}:{await _episode_page(key)}", "🔙")],
                        [ui.btn("Home", "home", "🏠")]))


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


async def _remember_download(uid: int, data: dict, ep: str, quality: str, key: str) -> None:
    """Keep the user's last downloaded episodes for quick replay."""
    try:
        rows = [r for r in (await db.settings(uid)).get("anime_downloads", [])
                if not (r.get("id") == data["id"] and str(r.get("ep")) == str(ep))]
        rows.insert(0, {"id": data["id"], "title": data.get("title") or "Anime",
                        "source": data.get("source") or "Anime", "ep": str(ep),
                        "quality": quality, "key": key})
        await db.set_setting(uid, "anime_downloads", rows[:20])
    except Exception:
        pass


async def _download_one(bot, query, key, ep, quality) -> None:
    data = await db.ref(key)
    if not data:
        raise Gone("This anime result is too old. Search again.")
    uid = query.from_user.id
    title = data.get("title") or "Anime"
    back_page = await _episode_page(key)
    status = await ui.send(bot, uid, ui.head(f"🎬 {esc(cut(title, 80))}") + ui.note(
        f"Preparing episode <b>{esc(str(ep))}</b> ({esc(quality)})…"))
    await ui.typing(bot, uid, "upload_video")
    state: dict = {"p": None, "message": status, "finished": False}

    def progress(payload: dict) -> None:
        state["p"] = payload

    watcher = asyncio.create_task(_live_progress(bot, uid, title, str(ep), quality, state))
    try:
        path = await anime.download_episode(data["id"], str(ep), quality=quality,
                                             title=title, progress=progress)
        state["finished"] = True
        watcher.cancel()
        caption = f"🎬 <b>{esc(title)}</b>\nEpisode {esc(str(ep))} · {esc(QUALITY_LABELS.get(quality, quality))}"
        try:
            sent = await anime.send_episode(bot, uid, path, caption)
            await _schedule_autodel(bot, uid, sent, uid)
        except Exception as send_exc:
            # downloaded fine, but the upload died — keep the file and offer a
            # one-tap resend instead of forcing a whole new download
            log.info("anime episode %s %s upload failed: %r", data.get("id"), ep, send_exc)
            upload_key = "up" + digest(f"{data['id']}|{ep}|{path}", 10)
            try:
                await db.put_refs({upload_key: {"path": str(path), "caption": caption,
                                                "title": title, "ep": str(ep), "key": key}})
            except Exception:
                pass
            if status:
                await ui.edit(bot, status,
                              ui.head("📤 Downloaded — upload failed") + ui.note(
                                  "The episode downloaded fine, but sending it to Telegram failed. "
                                  "Tap <b>Resend</b> to retry the upload — no re-download needed."),
                              ui.kb([ui.btn("📤 Resend", f"aup:{upload_key}", "🔄", "blue")],
                                    [ui.btn("🎬 Episode list", f"a:{key}:{back_page}", "🔙"),
                                     ui.btn("Home", "home", "🏠")]))
            return
        try:
            file_bytes = path.stat().st_size
        except Exception:
            file_bytes = 0
        try:
            known_duration, _known_size = anime.cached_meta(data["id"], str(ep))
        except Exception:
            known_duration = None
        try:  # remembered for the home page's "Continue" row
            await db.set_setting(uid, "anime_last", {"key": key, "title": title, "ep": str(ep)})
        except Exception:
            pass
        await _remember_download(uid, data, str(ep), quality, key)
        anime.cleanup(path)
        if status:
            rows = []
            ep_text = str(ep).strip()
            if ep_text.isdigit():
                rows.append([ui.btn(f"▶️ Next episode {int(ep_text) + 1}",
                                    f"ae:{key}:{int(ep_text) + 1}", "⏭")])
            rows.append([ui.btn("Back", f"a:{key}:{back_page}", "🔙"), ui.btn("Home", "home", "🏠")])
            await ui.edit(bot, status, ui.head("✅ Download complete") + ui.kv([
                ("Title", esc(cut(title, 70))), ("Episode", esc(str(ep))),
                ("Quality", esc(QUALITY_LABELS.get(quality, quality))),
                ("Duration", f"⏱ {_duration_text(known_duration)}" if known_duration else None),
                ("Size", f"💾 {_size_text(file_bytes)}" if file_bytes else None),
                ("Format", esc(path.suffix.upper().lstrip(".") or "—")),
                ("Engine", esc(str((state.get("p") or {}).get("engine") or "auto"))),
            ]), ui.kb(*rows))
    except Exception as exc:
        state["finished"] = True
        watcher.cancel()
        log.info("anime episode %s %s failed: %r", data.get("id"), ep, exc)
        if status:
            message = str(exc)[:250]
            if "no playable" in message:
                message = ("No source could give me a downloadable stream for this episode. "
                           "The same anime usually works from another site — go back and try a different one.")
            message = _link_error_text(message)
            other_key = "a" + digest(f"other:{data['id']}", 10)
            try:
                await db.put_refs({other_key: {"id": data["id"], "title": title}})
                other_data = f"ao:{other_key}"
            except Exception:
                other_data = "anime"
            await ui.edit(bot, status, ui.head("⚠️ Download failed") + ui.note(esc(message)),
                          ui.kb([ui.btn("🎬 Episode list", f"a:{key}:{back_page}", "🔙"),
                                 ui.btn("🌐 Other sites", other_data, "🔍")],
                                [ui.btn("🔁 Retry", f"ae:{key}:{ep}", "🔄", "blue"),
                                 ui.btn("🔗 Try direct link", f"ald:{key}:{ep}", "🔗")],
                                [ui.btn("Home", "home", "🏠")]))


@button("ao")
async def anime_other_sites(bot, query, okey):
    """Same anime, other sites: search this title across every source."""
    ref = await db.ref(okey)
    if not ref or not ref.get("title"):
        raise Gone("Search again to find this anime on other sites.")
    await run_search(bot, query, ref["title"])


@button("aup")
async def anime_resend_upload(bot, query, upload_key):
    """Re-send a downloaded episode whose first upload to Telegram failed."""
    from pathlib import Path
    ref = await db.ref(upload_key)
    path = Path(ref.get("path") or "") if ref else None
    if not ref or path is None or not path.exists():
        raise Gone("That downloaded file has expired — download the episode again.")
    try:
        sent = await anime.send_episode(bot, query.from_user.id, path, ref.get("caption") or "🎬")
        await _schedule_autodel(bot, query.from_user.id, sent, query.from_user.id)
    except Exception as exc:
        log.info("anime resend failed: %r", exc)
        raise Gone("Upload failed again — tap Resend once more in a minute.") from None
    anime.cleanup(path)
    await ui.toast(query, "Episode sent ✅", True)
    if ref.get("key"):
        return await open_series(bot, query, ref["key"], str(await _episode_page(ref["key"])))


@button("aq")
async def pick_batch_quality(bot, query, key):
    data = await db.ref(key)
    if not data:
        raise Gone("This anime result is too old. Search again.")
    info = await anime.series(data["id"])
    total = len((info or {}).get("episodes") or [])
    if not total:
        raise Gone("No episodes found for this anime.")
    note = "Pick a quality for every episode:"
    if total > 120:
        note += (f" This series has <b>{total}</b> episodes — all of them takes a long time. "
                 "🔢 Episode range (on the episode list) often finishes much faster.")
    await ui.show(bot, query, ui.head(f"📥 Download all — {esc(cut(data['title'], 70))}") + ui.kv([
        ("Episodes", total), ("At once", BATCH_WORKERS),
    ]) + ui.note(note), _quality_kb(key, "all", prefix="aa", page=await _episode_page(key)))


@button("ar")
async def download_range(bot, query, key):
    """Ask for an episode range like 1-12, 15 and download those."""
    from ..router import ask
    from ..text import parse_picks
    data = await db.ref(key)
    if not data:
        raise Gone("This anime result is too old. Search again.")
    info0 = await anime.series(data["id"])
    eps0 = [e for e in ((info0 or {}).get("episodes") or []) if isinstance(e, dict)]

    def _num0(e):
        try:
            return float(str(e.get("num")))
        except (TypeError, ValueError):
            return None

    nums0 = [n for n in (_num0(e) for e in eps0) if n is not None]
    range_text = f"Available: <b>{len(eps0)}</b> episodes"
    if nums0:
        range_text += f" (E{min(nums0):g}–E{max(nums0):g})"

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
        picked = sorted({float(str(e["num"])) for e in chosen})
        await ui.send(bot, message.chat.id,
                      ui.head("🔢 Episode range") + ui.kv([
                          ("Episodes", len(chosen)),
                          ("Range", f"E{picked[0]:g}–E{picked[-1]:g}"),
                      ]) + ui.note("Pick a quality for these episodes:"),
                      _quality_kb(key, "all", prefix="arg", page=await _episode_page(key)))
        return True

    await ask(bot, query, ui.head("🔢 Episode range") + ui.note(
        f"{range_text}. Send episode numbers or ranges, e.g. <code>1-12, 15</code>, "
        "then pick a quality:"), answer, f"a:{key}:{await _episode_page(key)}")


@button("arg")
async def download_range_go(bot, query, key, _ep, quality="720"):
    """Quality picked for an episode range (the range itself is in the rng ref)."""
    data = await db.ref(key)
    ref = await db.ref(f"rng{key}")
    episodes = [str(e) for e in ((ref or {}).get("episodes") or []) if str(e).strip()]
    if not data or not episodes:
        raise Gone("Pick an episode range again — that one has expired.")
    await _download_many(bot, query, key, data, episodes, quality)


async def _download_many(bot, target, key, data, episode_nums: list[str], quality: str) -> None:
    """Download several episodes with live Rich progress (bar, speed, ETA)."""
    uid = target.from_user.id
    title = data.get("title") or "Anime"
    quality_label = QUALITY_LABELS.get(quality, quality)
    status = await ui.send(bot, uid, ui.head(f"📥 {esc(cut(title, 70))}") + ui.note(
        f"Queued <b>{len(episode_nums)}</b> episodes ({esc(quality_label)}) with {BATCH_WORKERS} workers…"))
    sem = asyncio.Semaphore(BATCH_WORKERS)
    done = 0
    failed = 0
    failed_eps: list[str] = []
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
                caption = f"🎬 <b>{esc(title)}</b>\nEpisode {esc(ep)} · {esc(quality_label)}"
                sent = await anime.send_episode(bot, uid, path, caption)
                await _schedule_autodel(bot, uid, sent, uid)
                anime.cleanup(path)
                done += 1
            except Exception as exc:
                log.info("anime batch %s %s failed: %r", data.get("id"), ep, exc)
                failed += 1
                failed_eps.append(ep)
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
                    ("Quality", esc(quality_label)),
                    ("Downloading", ", ".join(f"E{e}" for e in list(current)[:3]) or None),
                    ("Current", f"{ui.bar(float(p.get('pct') or 0), 10)} {float(p.get('pct') or 0):.0f}%"),
                    ("Speed", _speed_text(p.get("speed") or 0)),
                    ("ETA", _eta_text(p.get("eta") or 0)),
                    ("Engine", (esc(str(p.get("engine"))) if p.get("engine") else None)),
                ]))
            except Exception:
                pass

    watcher = asyncio.create_task(board())
    try:
        await asyncio.gather(*(one(ep) for ep in episode_nums))
    finally:
        watcher.cancel()
    if status:
        text = ui.head("✅ Download finished") + ui.kv([
            ("Title", esc(cut(title, 70))), ("Sent", done),
            ("Failed", failed or None), ("Quality", esc(quality_label)),
        ])
        if failed_eps:
            shown = ", ".join(f"E{e}" for e in failed_eps[:15])
            text += ui.note(f"Failed episodes: <b>{esc(shown)}</b>"
                            + ("…" if len(failed_eps) > 15 else "")
                            + " — tap Back and retry them one by one, or try 🔗 direct link.")
        buttons = []
        if failed_eps:
            await db.put_refs({f"failed:{key}": {"id": data["id"], "title": title,
                                                 "episodes": list(failed_eps), "quality": quality}})
            buttons.append(ui.btn(f"🔁 Retry failed ({len(failed_eps)})", f"arf:{key}", "🔄", "blue"))
        buttons.append(ui.btn("Back", f"a:{key}:{await _episode_page(key)}", "🔙"))
        buttons.append(ui.btn("Home", "home", "🏠"))
        await ui.edit(bot, status, text, ui.kb(buttons))


@button("aa")
async def download_all(bot, query, key, _ep, quality="720"):
    data = await db.ref(key)
    if not data:
        raise Gone("This anime result is too old. Search again.")
    info = await anime.series(data["id"])
    episodes = (info or {}).get("episodes") or []
    if not episodes:
        raise Gone("No episodes found for this anime.")
    nums = list(dict.fromkeys(str(e.get("num")) for e in episodes
                               if isinstance(e, dict) and str(e.get("num") or "").strip()))
    await _download_many(bot, query, key, data, nums, quality)


@button("arf")
async def retry_failed_episodes(bot, query, key):
    """Re-run only the episodes that failed in the last batch/range download."""
    ref = await db.ref(f"failed:{key}")
    episodes = [str(e) for e in ((ref or {}).get("episodes") or []) if str(e).strip()]
    if not ref or not episodes:
        raise Gone("Nothing to retry — the failed list has expired. Pick the episodes again.")
    data = await db.ref(key) or {"id": ref.get("id"), "title": ref.get("title") or "Anime"}
    await _download_many(bot, query, key, data, episodes, str(ref.get("quality") or "720"))


@command("animesubs", "animesubscriptions", about="Anime with auto upload on", section="Following", mode="anime")
@button("animesubs")
async def anime_subs(bot, target, *_):
    uid = target.from_user.id
    rows = await anime_watch.user_tracks(uid)
    if not rows:
        return await ui.show(bot, target, ui.head("🔔 Auto anime upload") + ui.note(
            "Nothing yet. Open an anime and tap <b>Auto upload</b> — I will send every new episode here."),
            ui.kb([ui.btn("Search anime", "anime", "🔍", "blue"), ui.btn("Home", "home", "🏠")]))
    def _progress(r):
        last = r.get("last")
        if isinstance(last, bool) or not isinstance(last, (int, float)) or float(last) < 0:
            return "starting…"
        return f"E{float(last):g}"

    lines = []
    for r in rows[:25]:
        meta = (esc(QUALITY_LABELS.get(str(r.get("quality") or "720"), str(r.get("quality") or "720")))
                + f" · up to {_progress(r)}")
        if r.get("error"):
            meta += " · ⚠️ " + esc(cut(_link_error_text(str(r["error"])), 60))
        lines.append((esc(cut(str(r.get("title") or "Anime"), 45)), meta))
    buttons = [ui.btn(f"Stop {cut(str(r.get('title') or 'Anime'), 28)}", f"auf:{r.get('id')}", "⏹", "red")
               for r in rows[:25] if r.get("id")]
    await ui.show(bot, target, ui.head("🔔 Auto anime upload") + ui.note(
        f"<b>{len(rows)}</b> anime followed. New episodes download and upload automatically.")
        + ui.table(None, lines),
        ui.kb(*ui.rows(buttons, 2),
              [ui.btn("🔄 Check now", "afc", "🔄"), ui.btn("Search anime", "anime", "🔍", "blue")],
              [ui.btn("Home", "home", "🏠")]))

@button("af")
async def auto_upload_quality(bot, query, key):
    data = await db.ref(key)
    if not data:
        raise Gone("This anime result is too old. Search again.")
    uid = query.from_user.id
    track = next((r for r in await anime_watch.user_tracks(uid) if r.get("sid") == data["id"]), None)
    if track:
        quality = str(track.get("quality") or "720")
        last = track.get("last")
        progress = ("starting…" if isinstance(last, bool) or not isinstance(last, (int, float))
                    or float(last) < 0 else f"E{float(last):g}")
        facts = [("Anime", esc(cut(data["title"], 70))),
                 ("Quality", esc(QUALITY_LABELS.get(quality, quality))),
                 ("Uploaded up to", progress)]
        if track.get("error"):
            facts.append(("Last problem", esc(cut(_link_error_text(str(track["error"])), 120))))
        buttons = [ui.btn(label, f"afq:{key}:{q}") for q, label in QUALITIES]
        stop_row = [ui.btn("⏹ Stop auto upload", f"auf:{track.get('id')}", "⏹", "red")] if track.get("id") else []
        return await ui.show(bot, query, ui.head("🔔 Auto upload is on") + ui.kv(facts) + ui.note(
            "Tap a quality to change it (your progress is kept), check for new episodes now, or stop."),
            ui.kb(*ui.rows(buttons, 2),
                  [ui.btn("🔄 Check now", "afc", "🔄")],
                  stop_row,
                  [ui.btn("Back", f"a:{key}:{await _episode_page(key)}", "🔙")]))
    buttons = [ui.btn(label, f"afq:{key}:{q}") for q, label in QUALITIES]
    await ui.show(bot, query, ui.head(f"🔔 Auto upload — {esc(cut(data['title'], 70))}") + ui.note(
        "Pick the quality. I will check for new episodes and send them here automatically."),
        ui.kb(*ui.rows(buttons, 2), [ui.btn("Back", f"a:{key}:{await _episode_page(key)}", "🔙")]))


@button("afq")
async def auto_upload_follow(bot, query, key, quality="720"):
    data = await db.ref(key)
    if not data:
        raise Gone("This anime result is too old. Search again.")
    uid = query.from_user.id
    already = any(r.get("sid") == data["id"] for r in await anime_watch.user_tracks(uid))
    row = await anime_watch.follow(uid, uid, data["id"], data["title"], quality, keep_last=already, bot=bot)
    label = QUALITY_LABELS.get(quality, quality)
    await ui.toast(query, f"Auto upload on ({label})", True)
    await ui.send(bot, uid, ui.head("🔔 Auto upload on") + ui.kv([
        ("Anime", esc(cut(row["title"], 80))),
        ("Quality", esc(label)),
        ("Source", esc(data.get("source") or "Anime")),
    ]) + ui.note("New episodes will download and upload here automatically."),
        ui.kb([ui.btn("My anime", "animesubs", "🔔"), ui.btn("Home", "home", "🏠")]))


@button("afc")
async def auto_upload_check_now(bot, query):
    """Check followed anime for new episodes right now instead of waiting for the sweep."""
    await ui.toast(query, "Checking for new episodes…")
    status = await ui.send(bot, query.from_user.id,
                           ui.note("🔔 Checking followed anime for new episodes…"))
    sent = await anime_watch.check()
    if status:
        await ui.edit(bot, status, ui.note(
            f"🔔 Check done — <b>{sent}</b> new episode(s) uploaded." if sent
            else "🔔 Check done — no new episodes yet."))
    return await anime_subs(bot, query)


@button("auf")
async def auto_upload_stop(bot, query, track_id):
    ok = await anime_watch.unfollow(query.from_user.id, track_id)
    await ui.toast(query, "Auto upload stopped" if ok else "Already stopped", True)
    await anime_subs(bot, query)


@command("animenews", about="Admin: channel for auto anime uploads", level=OWNER, section="Owner", mode="anime")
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


@command("animedl", "animedownloads", about="Your recent anime downloads", section="Reading", button=True)
async def anime_downloads(bot, target, *_):
    uid = target.from_user.id
    rows = list((await db.settings(uid)).get("anime_downloads", []))[:12]
    if not rows:
        return await ui.show(bot, target, ui.head("🕘 Recent anime downloads") + ui.note(
            "Nothing yet. Download an episode and it will show up here for one-tap replay."),
            ui.kb([ui.btn("Search anime", "anime", "🔍", "blue"), ui.btn("Home", "home", "🏠")]))
    lines = [(esc(cut(r["title"], 40)), f"Ep {esc(r['ep'])} · {esc(r['quality'])} · {esc(r.get('source', ''))}")
             for r in rows]
    buttons = [ui.btn(f"⬇️ {cut(r['title'], 22)} E{r['ep']}", f"adl:{i}") for i, r in enumerate(rows[:8])]
    text = ui.head("🕘 Recent anime downloads") + ui.note(
        f"<b>{len(rows)}</b> recent episodes. Tap one to download it again.") + ui.table(("Title", "Details"), lines)
    await ui.show(bot, target, text, ui.kb(*ui.rows(buttons, 2),
        [ui.btn("Search anime", "anime", "🔍", "blue"), ui.btn("Clear", "adlc", "🗑", "red"),
         ui.btn("Home", "home", "🏠")]))


@button("adl")
async def anime_download_replay(bot, query, index):
    uid = query.from_user.id
    rows = list((await db.settings(uid)).get("anime_downloads", []))
    try:
        row = rows[int(index)]
    except (IndexError, ValueError):
        raise Gone("That download is no longer in your history.") from None
    ref = {"id": row["id"], "title": row["title"], "source": row.get("source") or "Anime"}
    key = "a" + digest(row["id"], 10)
    await db.put_refs({key: ref})
    await _download_one(bot, query, key, row["ep"], row.get("quality") or "720")


@button("adlc")
async def anime_downloads_clear(bot, query, *_):
    await db.set_setting(query.from_user.id, "anime_downloads", [])
    await ui.toast(query, "History cleared", True)
    await anime_downloads(bot, query)
