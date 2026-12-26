"""Start page, help, plan and the link that unlocks downloads."""

from __future__ import annotations

import time

from wzgram.errors import RPCError

import config
from richgram import rich_reply

from .. import db, engine, jobs, mode, prefs, ui
from ..router import MENU, allowed, button, command
from ..text import cut, duration, esc

PARTY = 5046509860389126442  # message effect: confetti
STARTED = int(time.time())  # the start page shows how long the bot has been up

# Help sections always appear in this order, whatever order the handlers loaded in.
SECTION_ORDER = ("Reading", "Following", "Channels", "Account", "Admin", "Owner")
SECTION_ICONS = {"Reading": "🔍", "Following": "🔔", "Channels": "📢",
                 "Account": "👤", "Admin": "🔧", "Owner": "👑"}


def ordered_sections(sections: dict) -> list:
    """Help sections in their fixed order; unknown ones last, alphabetically."""
    rank = {name: index for index, name in enumerate(SECTION_ORDER)}
    return sorted(sections.items(), key=lambda item: (rank.get(item[0], len(rank)), item[0]))


def home_keyboard(mode: str | None = None):
    """The start page buttons: search first, then your library, links paired at the end."""
    updates = ui.channel_url(config.UPDATE_CHANNEL)
    mode = mode or "manga"
    if mode == "anime":
        return ui.kb(
            [ui.btn("Anime search", "anime", "🎬", "blue")],
            [ui.btn("My anime", "animesubs", "🔔"), ui.btn("Downloads", "animedl", "📥")],
            [ui.btn("Sources", "animesources", "🌐"), ui.btn("Search one site", "as", "🗂")],
            [ui.btn("Anime settings", "s:anime", "⚙️", "blue"), ui.btn("Settings", "s", "⚙️")],
            [ui.btn("My plan", "plan", "💎"), ui.btn("Help", "help", "❓")],
            [config.SUPPORT and ui.btn("Support", url=config.SUPPORT, icon="💬"),
             updates and ui.btn("Updates", url=updates, icon="📣")],
        )
    return ui.kb(
        [ui.btn("Search", "find", "🔍", "blue")],
        [ui.btn("My manga", "l:1", "🔔"), ui.btn("Queue", "queue", "📋")],
        [ui.btn("Channels", "ch", "📢"), ui.btn("Settings", "s", "⚙️")],
        [ui.btn("My plan", "plan", "💎"), ui.btn("Help", "help", "❓")],
        [config.SUPPORT and ui.btn("Support", url=config.SUPPORT, icon="💬"),
         updates and ui.btn("Updates", url=updates, icon="📣")],
    )


def person(user) -> str:
    """A name that opens the user's profile. Rich messages do not support links by user ID."""
    name = esc(user.first_name or "there")
    return f'<a href="https://t.me/{user.username}">{name}</a>' if user.username else f"<b>{name}</b>"


@command("start", about="Start page", section="Reading", everywhere=True, free=True)
async def start(bot, message, argument):
    uid = message.from_user.id
    if ui.is_group(message):
        return await in_private(bot, message, "Hi! I work in private chats.", "start")
    for row in await db.user_tracks(uid):  # they are back after blocking the bot
        if row["paused"] and row["error"] == "the bot is blocked":
            await db.set_track(row["id"], paused=False, error="", next_check=db.now())
    kind, _, value = argument.partition("_")
    if kind == "token" and value:
        return await token_used(bot, message, value)
    if kind == "q" and value:
        from . import search
        wanted = await db.ref(f"g{value}")
        if wanted:
            return await search.run(bot, message, wanted["q"])
    if kind == "webapp":
        return await webapp_cmd(bot, message, "")
    if kind == "m" and value:
        from . import search
        if await db.ref(value):
            return await search.open_manga(bot, message, value)
    await home(bot, message)


async def in_private(bot, message, text: str, start: str) -> None:
    """In groups the bot only answers with a way to its private chat, visible to that person alone if possible."""
    html = ui.note(text)
    markup = ui.kb([ui.btn("Open private chat", url=f"https://t.me/{bot.me.username}?start={start}",
                           icon="💬", color="blue")])
    if await rich_reply(message, html, reply_markup=markup, ephemeral=True, client=bot) is None:
        await ui.send(bot, message.chat.id, html, markup, reply_to=message.id)


@button("home")
async def home(bot, target, *_):
    user = target.from_user
    uid = user.id
    tracks = await db.user_tracks(uid)
    current = mode.current()
    if current == "anime":
        from .. import anime, anime_watch
        auto = len(await anime_watch.user_tracks(uid))
        features = [
            ("🎬 <b>Anime search</b>", f"send any anime title — I check <b>{len(anime.sources(adult=False))}+ sources</b>"),
            ("📥 <b>Download</b>", "episodes in 480p / 720p / 1080p / best"),
            ("🔔 <b>Auto upload</b>", "new episodes download and arrive automatically"),
            ("📢 <b>Channels</b>", "link yours and I post there"),
        ]
        stats = [("Mode", mode.label()), ("Plan", "👑 Premium" if await prefs.is_premium(uid) else "Free"),
                 ("Auto upload", auto), ("Uptime", duration(db.now() - STARTED))]
        prompt = "Send an anime title to begin, paste an episode link, or tap Anime search."
    else:
        features = [
            ("🔍 <b>Search</b>", f"send any title — I check <b>{len(engine.SITES)} sites</b> at once"),
            ("📥 <b>Download</b>", "chapters as PDF or CBZ, one chapter or all of them"),
            ("🔔 <b>Follow</b>", "new chapters land in your DMs automatically"),
            ("📢 <b>Channels</b>", "link yours and I post new chapters there"),
        ]
        stats = [("Mode", mode.label()), ("Plan", "👑 Premium" if await prefs.is_premium(uid) else "Free"),
                 ("Following", len(tracks)), ("Waiting now", len(jobs.of_user(uid))),
                 ("Uptime", duration(db.now() - STARTED))]
        prompt = "Just send a title to begin."
    text = (
        ui.head(f"✨ {esc(bot.me.first_name)}", 2)
        + f"<p>Hi {person(user)}! 👋</p>"
        + ui.table(None, features)
        + ui.note(prompt)
        + ui.kv(stats)
    )
    rows = [list(row) for row in home_keyboard(current).inline_keyboard]
    if current == "anime":
        for _row in rows:
            for _b in _row:
                if getattr(_b, "callback_data", None) == "animesubs":
                    try:
                        _b.text = f"My anime ({auto})" if auto else "My anime"
                    except Exception:
                        pass
    if tracks and current == "manga":
        try:  # the series checked most recently, one tap back in
            manga = engine.Manga.load(max(tracks, key=lambda r: r.get("checked") or 0)["manga"])
            await db.put_refs({manga.id: manga.dump()})
            rows.insert(1, [ui.btn(f"Continue: {cut(manga.title, 32)}", f"m:{manga.id}", "▶️", "green")])
        except Exception:
            pass  # a broken saved series must never break the start page
    if current == "anime":
        try:  # the anime episode downloaded most recently, one tap back in
            last = (await db.settings(uid)).get("anime_last") or {}
            if last.get("key") and await db.ref(last["key"]):
                rows.insert(1, [ui.btn(
                    f"Continue: {cut(last.get('title') or 'Anime', 30)} · E{last.get('ep', '')}",
                    f"a:{last['key']}:1", "▶️", "green")])
        except Exception:
            pass
    picture = config.START_PIC if ui.usable_picture(config.START_PIC) else None
    await ui.show(bot, target, text, ui.kb(*rows), picture)



@button("joined", free=True)
async def joined(bot, query, *_):
    missing = await prefs.not_joined(bot, query.from_user.id)
    if missing:
        return await ui.toast(query, "You have not joined all channels yet.", True)
    await ui.toast(query, "Thank you!")
    await home(bot, query)


# ------------------------------------------------------------------ help
@command("help", "commands", about="Everything the bot can do", section="Reading")
@button("help")
async def help_page(bot, target, *_):
    uid = target.from_user.id
    sections = {}
    current_mode = mode.current()
    for name, entry in MENU:
        if entry.mode and entry.mode != current_mode:
            continue  # the other mode's commands stay hidden
        if await allowed(uid, entry.level):
            sections.setdefault(entry.section, []).append((f"/{name}", esc(entry.about)))
    if mode.current() == "anime":
        intro = ("Send an anime title to search, or paste an episode link from any anime site. "
                 "Everything else is on buttons.")
    else:
        intro = ("Send a title to search, or paste the link of a manga or chapter. "
                 "Everything else is on buttons.")
    text = ui.head("❓ Help") + ui.note(intro)
    for index, (title, rows) in enumerate(ordered_sections(sections)):
        icon = SECTION_ICONS.get(title, "")
        label = f"{icon} <b>{esc(title)}</b>" if icon else f"<b>{esc(title)}</b>"
        text += ui.details(label, ui.table(None, sorted(rows)), index == 0)
    if mode.current() == "anime":
        from .. import anime as anime_mod
        text += ui.details("🎬 Anime mode", ui.table(None, [
            ("🔗 Paste a link", "episode links open the series right away"),
            ("/autodel <secs>", "sent episode files vanish from this chat after N seconds"),
            ("/anime <title>", "Search anime and download episodes"),
            ("/animesubs", "Anime with auto upload on"),
            ("/animesources", "Every anime and 18+ source"),
            ("/animesite <site> <title>", "Search one anime site only"),
        ]), True)
    if await prefs.is_admin(uid):
        text += ui.foot("Admin commands are only shown to admins.")
    picture = config.HELP_PIC if ui.usable_picture(config.HELP_PIC) else None
    await ui.show(bot, target, text, ui.kb([ui.btn("Search", "find", "🔍", "blue"), ui.btn("Home", "home", "🏠")]), picture)


# ------------------------------------------------------------------ plan
@command("my_plan", "plan", "myplan", about="Your plan and limits", section="Account")
@button("plan")
async def plan(bot, target, *_):
    uid = target.from_user.id
    row = await db.user(uid)
    premium = await prefs.is_premium(uid)
    if row["premium_until"] == -1 or (premium and row["premium_until"] < db.now()):
        until = "No end date"
    elif premium:
        until = f'<tg-time unix="{row["premium_until"]}" format="D">{duration(row["premium_until"] - db.now())}</tg-time>'
    else:
        until = None
    rows = [
        ("Plan", "👑 Premium" if premium else "Free"),
        ("Until", until),
        ("Chapters at once", config.PREMIUM_LANES if premium else config.FREE_LANES),
        ("Files in the queue", "No limit" if premium else config.FREE_QUEUE),
        ("Priority", "First in line" if premium else "Normal"),
    ]
    if mode.current() == "anime":
        from .. import anime_watch
        rows.append(("Auto upload", len(await anime_watch.user_tracks(uid))))
    rows += [("Following", len(await db.user_tracks(uid))),
             ("Waiting now", len(jobs.of_user(uid)))]
    text = ui.head("💎 My plan") + ui.kv(rows)
    if config.SHORTENER and not premium:
        left = row["token_until"] - db.now()
        text += ui.note(f"Downloads are unlocked for {duration(left)}." if left > 0
                        else "Downloads need a quick unlock first. Premium users skip it.")
    picture = config.PLAN_PIC if ui.usable_picture(config.PLAN_PIC) else None
    await ui.show(bot, target, text, ui.kb(
        [not premium and config.SUPPORT and ui.btn("Get premium", url=config.SUPPORT, icon="👑", color="green")],
        [ui.btn("Home", "home", "🏠")]), picture)


@command("webapp", "app", "dashboard", about="Open the web app: search, downloads, follows, dashboard",
         section="Reading", everywhere=True, free=True)
async def webapp_cmd(bot, message, _):
    """Open the Mini App (same page also works as a normal website)."""
    if ui.is_group(message):
        return await in_private(bot, message, "Open the web app in our private chat.", "webapp")
    await ui.send(bot, message.chat.id, ui.head("🌐 Web app") + ui.note(
        "Search with covers, download chapters to this chat, follow manga and anime, manage "
        "channels — and, for admins, bot health, site health and live logs. Everything in one page."),
        ui.kb([ui.btn("Open web app", web_app=config.WEBAPP_URL, icon="🌐", color="blue")]))


@command("ping", about="How fast the bot answers", section="Reading")
async def ping(bot, message, _):
    started_at = time.monotonic()
    sent = await ui.send(bot, message.chat.id, ui.head("🏓 Pinging…"))
    ms = int((time.monotonic() - started_at) * 1000)  # real send round-trip, not a guessed 0 ms
    rows = [("Answer time", f"{ms} ms"), ("Online for", duration(db.now() - STARTED))]
    html = ui.head("🏓 Pong!") + ui.kv(rows)
    if sent is None:
        await ui.send(bot, message.chat.id, html)
    else:
        await ui.edit(bot, sent, html)


# ------------------------------------------------------------------ unlocking downloads
async def token_page(bot, target) -> bool:
    """Ask for the daily unlock when a shortener is set. True when the user has to do it first."""
    uid = target.from_user.id
    if not await prefs.needs_token(uid):
        return False
    link = await prefs.token_link(bot, uid)
    if not link:
        return False
    await ui.send(bot, uid, ui.head("🔑 Unlock downloads") + ui.note(
        f"Open the link below once and downloads work for {config.TOKEN_HOURS} hours. "
        "The link brings you back here. Premium users never see this."),
        ui.kb([ui.btn("Unlock", url=link, icon="🔓", color="green")], [ui.btn("My plan", "plan", "💎")]))
    return True


async def token_used(bot, message, token: str) -> None:
    uid = message.from_user.id
    result = await prefs.use_token(uid, token)
    if result == "ok":
        await ui.send(bot, uid, ui.head("🔓 Unlocked") + ui.note(
            f"Downloads work for the next {config.TOKEN_HOURS} hours."),
            ui.kb([ui.btn("Search", "find", "🔍", "blue")]))
    elif result == "fast":
        await ui.send(bot, uid, config.BYPASS_TXT,
                      ui.kb([ui.btn("Try again", url=await prefs.token_link(bot, uid), icon="🔓", color="blue")]))
    else:
        await ui.send(bot, uid, ui.note("⚠️ This link is not valid any more. Start a download to get a new one."))


async def thank(bot, uid: int, until: int) -> None:
    """Tell a user that they got premium."""
    text = ui.head("👑 You have premium now") + ui.note(
        "Your downloads go first, several chapters are prepared at once and there is no queue limit."
        + ("" if until == -1 else f" It lasts {duration(until - db.now())}."))
    for effect in (PARTY, None):
        try:
            await ui.send(bot, uid, text, effect=effect)
            return
        except RPCError:
            continue


@command("id", about="Show your ID and the chat's ID", section="Account", everywhere=True, free=True)
async def show_id(bot, message, _):
    await ui.send(bot, message.chat.id, ui.kv([
        ("You", f"<code>{message.from_user.id}</code>"),
        ("This chat", f"<code>{message.chat.id}</code>" if message.chat.id != message.from_user.id else None),
    ]), reply_to=message.id)

