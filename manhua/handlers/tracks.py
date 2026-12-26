"""Followed manga: the list, one manga, its backup sites, starting point and options."""

from __future__ import annotations

import base64
import binascii
import time
from typing import Any

from sqlalchemy.exc import IntegrityError

from .. import db, engine, files, jobs, prefs, ui, watch
from ..engine import SITES, Manga
from ..router import Gone, ask, button, command
from ..text import cut, digest, duration, esc, norm_title, num

PER_PAGE = 10
BANNERS = {"cover": "Manga cover", "own": "My picture", "channel": "From the channel", "none": "None"}
_checked: dict[int, float] = {}


async def own(target, tid) -> dict:
    """The followed manga, if it belongs to whoever pressed the button."""
    uid = target.from_user.id
    row = await db.track(int(tid)) if str(tid).isdigit() else None
    if row is None or (row["user_id"] != uid and not await prefs.is_admin(uid)):
        raise Gone("You do not follow this manga any more.")
    return row


def ago(stamp: int) -> str:
    """A time that Telegram keeps up to date on the user's screen."""
    if not stamp:
        return "not yet"
    gap = db.now() - stamp
    return f'<tg-time unix="{stamp}" format="r">{duration(abs(gap))}{" ago" if gap >= 0 else ""}</tg-time>'


async def place(row: dict) -> str:
    if row["chat_id"] == row["user_id"]:
        return "This chat"
    channel = await db.channel(row["chat_id"])
    return f"📢 {esc(cut((channel or {}).get('title') or str(row['chat_id']), 40))}"


def site(row: dict) -> str:
    return SITES[row["source"]].name if row["source"] in SITES else row["source"]


def latest(row: dict) -> float | None:
    known = [n for n in ((row["opts"] or {}).get("latest"), row["last_number"]) if n is not None]
    return max(known) if known else None


def sign(row: dict) -> str:
    return "⏸ " if row["paused"] else "⚠️ " if (row["fails"] or 0) > 1 else ""


# ------------------------------------------------------------------ the list
@command("list", "subs", "subscribes", about="Manga you follow, /list name to filter", section="Following", mode="manga")
async def list_command(bot, message, text):
    key = ""
    if text:
        key = "f" + digest(text.lower())
        await db.put_refs({key: {"text": text[:60]}})
    await list_page(bot, message, "1", key)


@button("l")
async def list_page(bot, target, page="1", key="", chat=""):
    uid = target.from_user.id
    rows = await db.user_tracks(uid)
    title = "🔔 My manga"
    if key:
        wanted = norm_title((await db.ref(key) or {}).get("text", ""))
        rows = [r for r in rows if wanted in norm_title(r["title"])]
        title = f"🔔 My manga: {esc(wanted)}"
    if chat:
        rows = [r for r in rows if r["chat_id"] == int(chat)]
        channel = await db.channel(int(chat))
        title = f"📢 {esc((channel or {}).get('title') or chat)}"
    if not rows:
        text = ui.head(title) + ui.note(
            "Nothing here yet. Find a manga, open it and press <b>Follow</b> or <b>Post to a channel</b>. "
            "New chapters then come on their own.")
        return await ui.show(bot, target, text, ui.kb(
            [ui.btn("Search", "find", "🔍", "blue"), ui.btn("Home", "home", "🏠")]))
    pages = -(-len(rows) // PER_PAGE)
    number = max(1, min(int(page), pages))
    part = rows[(number - 1) * PER_PAGE:number * PER_PAGE]
    lines = []
    for row in part:
        value = latest(row)
        lines.append((f"{sign(row)}<b>{esc(cut(row['title'], 45))}</b>", f"Ch {num(value)}" if value is not None else "–",
                      esc(site(row)) if chat else await place(row)))
    text = ui.head(title) + ui.table(("Manga", "Latest", "Site" if chat else "Goes to"), lines)
    paused = sum(1 for r in rows if r["paused"])
    failing = sum(1 for r in rows if not r["paused"] and (r["fails"] or 0) > 1)
    text += ui.foot(f"{len(rows)} manga"
                    + (f" · ⏸ {paused} paused" if paused else "")
                    + (f" · ⚠️ {failing} not answering" if failing else ""))
    await ui.show(bot, target, text, ui.kb(
        *ui.rows([ui.btn(cut(row["title"], 28), f"t:{row['id']}") for row in part], 2),
        ui.pager(number, pages, lambda n: f"l:{n}:{key}:{chat}"),
        [ui.btn("Check all now", "tca", "🔄", "blue"), ui.btn("Channels", "ch", "📢")],
        [ui.btn("Delete all", "lda", "🗑", "red")],
        [ui.btn("Home", "home", "🏠")]))


# ------------------------------------------------------------------ one manga
@button("t")
async def track_page(bot, target, tid, note=""):
    row = await own(target, tid)
    row = {**row, "opts": row["opts"] or {}}
    options, value = row["opts"], latest(row)
    waiting = sum(1 for t in [*jobs.waiting, *jobs.running.values()] if t.track == row["id"])
    if row["paused"]:
        state = "⏸ Paused" + (f": {esc(row['error'])}" if row["error"] else "")
    elif row["error"]:
        state = f"⚠️ {esc(cut(row['error'], 120))}"
    else:
        state = "✅ Working"
    backups = [Manga.load(m) for m in row["backups"] or []]
    text = ui.head(f"🔔 {esc(cut(row['title'], 120))}") + ui.kv([
        ("Goes to", await place(row)),
        ("Site", esc(site(row))),
        ("Backup sites", esc(", ".join(SITES[m.site].name for m in backups if m.site in SITES)) or "none"),
        ("Latest", f"Chapter {num(value)}" if value is not None else "–"),
        ("In the queue", waiting or None),
        ("Checked", ago(row["checked"])),
        ("State", state),
        ("ID", f"<code>{row['id']}</code>"),
    ])
    if note:
        text += ui.note(note)
    manga = Manga.load(row["manga"])
    await db.put_refs({manga.id: manga.dump()})
    number = row["id"]
    changed = sum(k in options for k in ("format", "thumb", "banner", "group"))
    await ui.show(bot, target, text, ui.kb(
        [ui.btn("Check now", f"tc:{number}", "🔄", "blue"),
         ui.btn("Continue", f"tp:{number}", "▶️", "green") if row["paused"] else ui.btn("Pause", f"tp:{number}", "⏸")],
        [ui.btn("Backup sites", f"tb:{number}", "🌐"), ui.btn("Start from…", f"ts:{number}", "🔢")],
        [ui.btn("Options" + (f" ({changed})" if changed else ""), f"to:{number}", "⚙️"),
         ui.btn("All chapters", f"c:{manga.id}:1", "📖")],
        [ui.btn("Stop following", f"td:{number}", "🗑", "red"), ui.btn("My manga", "l:1", "🔙")]))


@button("tp")
async def pause(bot, query, tid):
    row = await own(query, tid)
    await db.set_track(row["id"], paused=not row["paused"], error="", fails=0, next_check=db.now())
    if not row["paused"]:
        await jobs.cancel(*[t for t in jobs.of_user(row["user_id"]) if t.track == row["id"]])
    await ui.toast(query, "Paused" if not row["paused"] else "New chapters are coming again")
    await track_page(bot, query, tid)


def result(found: Any) -> str:
    if isinstance(found, int):
        return f"📥 {found} new chapter{'s' * (found != 1)} on the way." if found else "No new chapters right now."
    text_found = str(found)
    return f"⚠️ {esc(cut(text_found[:1].upper() + text_found[1:], 140))}."


@button("tc")
async def check_one(bot, query, tid):
    row = await own(query, tid)
    await ui.toast(query, "Checking…")
    found = (await watch.check([row])).get(row["id"], "a check is already running")
    await track_page(bot, query, tid, result(found))


@button("tca")
async def check_all(bot, target, *_):
    """All followed manga at once, at most every five minutes."""
    uid = target.from_user.id
    rows = [r for r in await db.user_tracks(uid) if not r["paused"]]
    if not rows:
        raise Gone("You do not follow anything yet.")
    wait = 300 - (time.monotonic() - _checked.get(uid, -300))
    if wait > 0 and not await prefs.is_admin(uid):
        raise Gone(f"I just checked everything. Try again in {duration(wait)}.")
    _checked[uid] = time.monotonic()
    live = ui.Live(bot, uid)
    await live.start(ui.head("🔄 Looking for new chapters") + f"<tg-thinking>Checking {len(rows)} manga</tg-thinking>")
    last_edit = [0.0]

    async def progress(done_count: int, total: int) -> None:
        now = time.monotonic()
        if now - last_edit[0] < 2:
            return
        last_edit[0] = now
        await live.update(ui.head("🔄 Looking for new chapters")
                          + f"<tg-thinking>Checked {done_count} of {total} manga…</tg-thinking>")

    try:
        found = await watch.check(rows, progress)
        names = {r["id"]: r["title"] for r in rows}
        new = [(esc(cut(names[i], 45)), v) for i, v in found.items() if isinstance(v, int) and v]
        bad = [(esc(cut(names[i], 45)), esc(cut(str(v), 80))) for i, v in found.items() if not isinstance(v, int)]
        text = ui.head("🔄 Checked") + ui.note(f"{len(rows)} manga, {sum(v for _, v in new)} new chapters.")
        if new:
            text += ui.table(("Manga", "New"), new[:40])
        if bad:
            text += ui.details(f"⚠️ {len(bad)} did not answer", ui.table(None, bad[:40]))
        await live.finish(text, ui.kb([ui.btn("My manga", "l:1", "🔔"), ui.btn("Queue", "queue", "📋")]))
    finally:
        live.close()


# ------------------------------------------------------------------ commands with an ID
@command("check", about="Look for new chapters now, /check ID for one manga", section="Following", mode="manga")
async def check_command(bot, message, text):
    if not text:
        return await check_all(bot, message)
    row = await own(message, text)
    await ui.send(bot, message.chat.id, ui.note(f"🔍 Checking <b>{esc(cut(row['title'], 40))}</b>…"))
    found = (await watch.check([row])).get(row["id"], "a check is already running")
    await track_page(bot, message, row["id"], result(found))


@command("info", about="Open a followed manga by its ID", section="Following", mode="manga")
async def info_command(bot, message, text):
    await (track_page(bot, message, text) if text else list_page(bot, message))


@command("del", "unfollow", "unsubs", about="Stop following a manga, with its ID", section="Following", mode="manga")
async def delete_command(bot, message, text):
    await (delete(bot, message, text) if text else list_page(bot, message))


@command("stop", about="Stop downloads, /stop ID for one followed manga", section="Following", mode="manga")
async def stop_command(bot, message, text):
    uid = message.from_user.id
    tasks = jobs.of_user(uid)
    if text:
        row = await own(message, text)
        tasks = [t for t in tasks if t.track == row["id"]]
    count = await jobs.cancel(*tasks)
    await ui.send(bot, uid, ui.note(f"⏹ {count} download{'s' * (count != 1)} stopped." if count
                                    else "Nothing is being downloaded."))


# ------------------------------------------------------------------ starting point
@button("ts")
async def start_page(bot, query, tid, choice=""):
    row = await own(query, tid)
    if choice in ("new", "all"):
        await ui.toast(query, "One moment…")
        _, chapters = await engine.details(Manga.load(row["manga"]))
        await watch.restart_at(row, chapters, None if choice == "new" else 0)
        found = (await watch.check([await own(query, tid)])).get(row["id"], 0)
        return await track_page(bot, query, tid, result(found))
    if choice == "ask":
        async def answer(bot, message):
            try:
                start = float((message.text or "").strip().replace(",", "."))
            except ValueError:
                await ui.send(bot, message.chat.id, ui.note("⚠️ Please send a number, for example <code>45</code>."))
                return False
            _, chapters = await engine.details(Manga.load(row["manga"]))
            await watch.restart_at(row, chapters, max(start, 0.001))
            found = (await watch.check([await own(message, tid)])).get(row["id"], 0)
            await track_page(bot, message, tid, result(found))

        return await ask(bot, query, ui.head("🔢 First chapter") + ui.note(
            "Send the number of the first chapter you want. Everything after it comes too."), answer, f"ts:{tid}")
    await ui.show(bot, query, ui.head(f"🔢 {esc(cut(row['title'], 100))}") + ui.note(
        "Where should I start? Chapters that were sent before are sent again if they come after that point."),
        ui.kb([ui.btn("Only new chapters", f"ts:{tid}:new", "🆕", "green")],
              [ui.btn("From chapter 1", f"ts:{tid}:all", "📚"), ui.btn("From a number", f"ts:{tid}:ask", "🔢")],
              [ui.btn("Back", f"t:{tid}", "🔙")]))


# ------------------------------------------------------------------ backup sites
async def _look_for(row: dict) -> list[str]:
    """The same manga on other sites. Exact titles first."""
    lang = SITES[row["source"]].lang if row["source"] in SITES else "en"
    keys = [k for k in engine.pick_sites([lang], True) if k != row["source"]]
    best: dict[str, Manga] = {}
    async for key, mangas in engine.search_all(row["title"], keys, 14):
        ranked = sorted(mangas, key=lambda m: -engine.score(row["title"], m.title))
        if ranked and engine.score(row["title"], ranked[0].title) >= 0.8:
            best[key] = ranked[0]
    known = {m["site"] for m in row["backups"] or []}
    for data in row["backups"] or []:
        best[data["site"]] = Manga.load(data)
    order = sorted(best.values(), key=lambda m: (m.site not in known, -engine.score(row["title"], m.title)))[:15]
    await db.put_refs({**{m.id: m.dump() for m in order}, f"k{row['id']}": {"found": [m.id for m in order]}})
    return [m.id for m in order]


@button("tb")
async def backup_page(bot, query, tid, again=""):
    row = await own(query, tid)
    stored = await db.ref(f"k{tid}")
    if stored is None or again:
        await ui.toast(query, "Looking on the other sites…")
        await ui.show(bot, query, ui.head("🌐 Backup sites") + ui.note(
            f"Looking for <b>{esc(cut(row['title'], 80))}</b> on the other sites. This takes about 15 seconds."))
        found = await _look_for(row)
    else:
        found = stored["found"]
    active = [Manga.load(m).id for m in row["backups"] or []]
    mangas = [Manga.load(m) for m in [await db.ref(i) for i in dict.fromkeys([*active, *found])] if m]
    buttons = []
    for manga in mangas:
        exact = norm_title(manga.title) == norm_title(row["title"])
        label = engine.site_name(manga.site) + ("" if exact else f": {cut(manga.title, 24)}")
        buttons.append(ui.btn(label, f"tbt:{tid}:{manga.id}", "✅" if manga.id in active else "➕",
                              "green" if manga.id in active else None))
    text = ui.head("🌐 Backup sites") + ui.note(
        f"<b>{esc(cut(row['title'], 80))}</b> comes from {esc(site(row))}. When that site does not answer or a page "
        "is missing, I use the sites you choose here, in this order.")
    if not buttons:
        text += ui.note("No other site has this manga right now.")
    await ui.show(bot, query, text, ui.kb(
        *ui.rows(buttons, 2),
        [active and ui.btn("Change the main site", f"tbm:{tid}", "🔁"), ui.btn("Look again", f"tb:{tid}:1", "🔍")],
        [ui.btn("Back", f"t:{tid}", "🔙")]))


@button("tbt")
async def backup_toggle(bot, query, tid, mid):
    row = await own(query, tid)
    data = await db.ref(mid)
    if not data:
        raise Gone("Please press “Look again” first.")
    backups = [m for m in row["backups"] or [] if Manga.load(m).id != mid]
    if len(backups) == len(row["backups"] or []):
        if len(backups) >= 5:
            raise Gone("Five backup sites are the most.")
        backups.append(data)
    await db.set_track(row["id"], backups=backups)
    await backup_page(bot, query, tid)


@button("tbm")
async def backup_main(bot, query, tid, mid=""):
    row = await own(query, tid)
    backups = [Manga.load(m) for m in row["backups"] or []]
    chosen = next((m for m in backups if m.id == mid), None)
    if chosen is None:
        return await ui.show(bot, query, ui.head("🔁 Main site") + ui.note(
            f"Now: <b>{esc(site(row))}</b>. Which site should I check first?"),
            ui.kb(*ui.rows([ui.btn(SITES[m.site].name, f"tbm:{tid}:{m.id}", color="blue") for m in backups], 2),
                  [ui.btn("Back", f"tb:{tid}", "🔙")]))
    rest = [row["manga"], *[m.dump() for m in backups if m.id != mid]]
    try:
        await db.set_track(row["id"], source=chosen.site, url=chosen.url, manga=chosen.dump(), backups=rest[:5],
                           fails=0, error="", next_check=db.now())
    except IntegrityError:
        raise Gone("You already follow this manga there with that site.") from None
    await ui.toast(query, f"{engine.site_name(chosen.site)} is the main site now")
    await track_page(bot, query, tid)


# ------------------------------------------------------------------ options of one manga
@button("to")
async def options_page(bot, query, tid):
    row = await own(query, tid)
    options = row["opts"] or {}
    general = await prefs.load(row["user_id"])
    channel = row["chat_id"] != row["user_id"]

    def line(key: str, names: dict[str, str], standard: str | None) -> list:
        now = options.get(key)
        buttons = [] if standard is None else [
            ui.btn(f"As in settings ({standard})", f"tv:{tid}:{key}:-", color="green" if now is None else None)]
        return buttons + [ui.btn(name, f"tv:{tid}:{key}:{value}", color="green" if now == value else None)
                          for value, name in names.items()]

    chosen = options.get("banner", "cover")
    text = ui.head(f"⚙️ {esc(cut(row['title'], 100))}") + ui.kv([
        ("Files", prefs.FORMATS[options.get("format") or general["format"]]),
        ("Preview picture", prefs.THUMBS[options.get("thumb") or general["thumb"]]),
        ("Picture in the update channel", BANNERS[chosen] if channel else None),
        ("Translation group", esc(options.get("group") or "any")),
    ]) + ui.note("These options are only for this manga. Green is what is chosen.")
    formats = line("format", prefs.FORMATS, prefs.FORMATS[general["format"]])
    thumbs = line("thumb", prefs.THUMBS, prefs.THUMBS[general["thumb"]])
    banners = [ui.btn(f"News: {name}", f"tv:{tid}:banner:{value}", color="green" if chosen == value else None)
               for value, name in BANNERS.items()] if channel and general["news"] else []
    await ui.show(bot, query, text, ui.kb(
        formats[:1], formats[1:], thumbs[:1], *ui.rows(thumbs[1:], 3), *ui.rows(banners, 2),
        [ui.btn("Translation group", f"tg:{tid}", "👥")], [ui.btn("Back", f"t:{tid}", "🔙")]))


@button("tv")
async def set_option(bot, query, tid, key, value):
    row = await own(query, tid)
    allowed = {"format": prefs.FORMATS, "thumb": prefs.THUMBS, "banner": BANNERS}.get(key)
    if allowed is None or (value != "-" and value not in allowed):
        return
    if value == "own":
        async def answer(bot, message):
            data = await picture_from(bot, message)
            if data is None:
                return False
            await db.put_pic(f"t{tid}:{key}", data)
            await _set(tid, key, "own")
            await ui.send(bot, message.chat.id, ui.note("✅ Picture saved."),
                          ui.kb([ui.btn("Options", f"to:{tid}", "⚙️"), ui.btn("Manga", f"t:{tid}", "🔔")]))

        return await ask(bot, query, ui.head("🖼 Your picture") + ui.note(
            "Send it as a photo or as a file. " + ("A wide one looks best." if key == "banner" else "")),
            answer, f"to:{tid}")
    if key == "banner" and value == "channel":
        await ui.toast(query, "Looking at the first posts of the channel…")
        data = await _channel_picture(bot, row["chat_id"])
        if data is None:
            raise Gone("I found no picture in the first posts of the channel.")
        await db.put_pic(f"t{tid}:banner", data)
        await _set(tid, "banner", "own")
        return await options_page(bot, query, tid)
    await _set(tid, key, None if value == "-" else value)
    await options_page(bot, query, tid)


async def _set(tid, key: str, value: Any) -> None:
    row = await db.track(int(tid))
    if row:
        options = {k: v for k, v in (row["opts"] or {}).items() if k != key}
        if value is not None:
            options[key] = value
        await db.set_track(row["id"], opts=options)


def as_bytes(data) -> bytes:
    """What download_media(in_memory=True) gave back, as plain bytes."""
    if data is None:
        return b""
    if isinstance(data, (bytes, bytearray)):
        return bytes(data)
    getbuffer = getattr(data, "getbuffer", None)
    return bytes(getbuffer()) if getbuffer else bytes(data.read())


async def picture_from(bot, message, alpha: bool = False, side: int = 1600) -> bytes | None:
    """The picture in a message, made small enough to store. Tells the user when there is none.

    Apart from a photo or image file, an image link and base64 data (``data:image/...`` or raw)
    are accepted too.
    """
    import asyncio

    document = message.document
    is_file = document and (document.mime_type or "").startswith("image/") and (document.file_size or 0) < 20 << 20
    if message.photo or is_file:
        try:
            data = await bot.download_media(message, in_memory=True)
            return await asyncio.to_thread(files.store, as_bytes(data), side, alpha)
        except (OSError, ValueError, SyntaxError, AttributeError):
            pass
    text = (message.text or "").strip()
    if text:
        raw = "".join((text.split(",", 1)[-1] if text.startswith("data:image") else text).split())
        if raw.startswith(("http://", "https://")):
            try:
                data = await files.picture(raw, "", 3)
                return await asyncio.to_thread(files.store, data, side, alpha)
            except (files.PagesMissing, OSError, ValueError, SyntaxError):
                pass
        elif len(raw) > 400:
            try:
                data = base64.b64decode(raw, validate=True)
                return await asyncio.to_thread(files.store, data, side, alpha)
            except (binascii.Error, OSError, ValueError, SyntaxError):
                pass
    await ui.send(bot, message.chat.id, ui.note(
        "⚠️ That is not a picture I can use. Send a photo, an image file, an image link, or base64 data."))
    return None


async def _channel_picture(bot, chat: int) -> bytes | None:
    """The first picture among the first posts, which usually is the channel's cover post."""
    from wzgram.errors import RPCError

    try:
        posts = await bot.get_messages(chat, list(range(1, 11)))
    except RPCError:
        return None
    for post in posts or []:
        if getattr(post, "photo", None):
            data = await bot.download_media(post, in_memory=True)
            if data:
                return files.store(as_bytes(data), 1600)
    return None


@button("tg")
async def group_page(bot, query, tid, page="1", pick=""):
    row = await own(query, tid)
    _, chapters = await engine.details(Manga.load(row["manga"]))
    names = sorted({c.group for c in chapters if c.group}, key=str.lower)
    if pick:
        number = int(pick)
        await _set(tid, "group", names[number - 1] if 0 < number <= len(names) else None)
        return await options_page(bot, query, tid)
    if not names:
        raise Gone("This site does not say who translated a chapter.")
    now = (row["opts"] or {}).get("group")
    pages = -(-len(names) // 20)
    number = max(1, min(int(page), pages))
    buttons = [ui.btn(cut(name, 30), f"tg:{tid}:1:{i}", color="green" if name == now else None)
               for i, name in enumerate(names, 1)][(number - 1) * 20:number * 20]
    await ui.show(bot, query, ui.head("👥 Translation group") + ui.note(
        "When several groups translate a chapter, I take the one you choose. Chapters it has not done come from others."),
        ui.kb([ui.btn("Any group", f"tg:{tid}:1:0", color=None if now else "green")], *ui.rows(buttons, 2),
              ui.pager(number, pages, lambda n: f"tg:{tid}:{n}"), [ui.btn("Back", f"to:{tid}", "🔙")]))


# ------------------------------------------------------------------ stop following
@button("td")
async def delete(bot, target, tid):
    row = await own(target, tid)
    await ui.show(bot, target, ui.head("🗑 Stop following?") + ui.note(
        f"<b>{esc(cut(row['title'], 100))}</b> goes to {await place(row)}. Files that were sent stay where they are."),
        ui.kb([ui.btn("Yes, stop", f"tdy:{tid}", "🗑", "red"), ui.btn("Keep it", f"t:{tid}", "🔙")]))


async def forget(row: dict) -> None:
    await jobs.cancel(*[t for t in [*jobs.waiting, *jobs.running.values()] if t.track == row["id"]])
    for name in ("thumb", "banner"):
        await db.put_pic(f"t{row['id']}:{name}", None)
    await db.del_track(row["id"])


@button("lda")
async def delete_all(bot, target, *_):
    """Stop following everything of this user at once."""
    rows = await db.user_tracks(target.from_user.id)
    if not rows:
        raise Gone("You do not follow anything yet.")
    await ui.show(bot, target, ui.head("🗑 Delete all followed manga?") + ui.note(
        f"That is {len(rows)} manga. Files that were already sent stay where they are."),
        ui.kb([ui.btn("Yes, delete all", "ldy", "🗑", "red"), ui.btn("Keep them", "l:1", "🔙")]))


@button("ldy")
async def delete_all_now(bot, query, *_):
    rows = await db.user_tracks(query.from_user.id)
    for row in rows:
        await forget(row)
    await ui.toast(query, f"{len(rows)} manga removed")
    await list_page(bot, query)


@button("tdy")
async def delete_now(bot, query, tid):
    await forget(await own(query, tid))
    await ui.toast(query, "You no longer follow it")
    await list_page(bot, query)
