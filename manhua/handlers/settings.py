"""Settings: files, names, pictures, channel posts, the update channel, searching. Export and import."""

from __future__ import annotations

import base64
import datetime
import io
import json
import logging
from typing import Any
from urllib.parse import urlsplit

import config

from .. import db, engine, jobs, prefs, ui
from ..engine import SITES, Manga
from ..router import OWNER, Gone, ask, button, command
from ..text import (
    DEFAULT_CAPTION,
    DEFAULT_NAME,
    DEFAULT_UPDATE,
    FIELDS,
    cut,
    esc,
    file_name,
    fill,
)
from . import channels
from .search import FLAGS, MERGES
from .tracks import as_bytes, picture_from

log = logging.getLogger("settings")

PADS = {0: "7", 2: "07", 3: "007", 4: "0007"}
LENGTHS = {0: "Full", 40: "40", 60: "60", 80: "80"}
EVERY = {0: "Fast", 30: "30 min", 60: "1 h", 180: "3 h", 360: "6 h", 720: "12 h", 1440: "1 day"}
CHOICES: dict[str, dict] = {"format": prefs.FORMATS, "quality": prefs.QUALITY, "merge": MERGES, "pad": PADS,
                            "name_len": LENGTHS, "thumb": prefs.THUMBS, "every": EVERY}
TOGGLES = ("mark", "adult", "watch", "classic", "auto", "listen")
PROMO_LADDER = (99, 3, 2, 1, 0)  # 99 = delete all  (stored as True)
MESSAGES = {"before": "Post before the files", "after": "Post after the files", "sticker": "Sticker after the files",
            "news_sticker": "Sticker after the news"}
_acting: dict[int, int] = {}  # owner -> the user whose settings are open (/usettings)


def who(target) -> int:
    return _acting.get(target.from_user.id, target.from_user.id)


def on(value: Any) -> str:
    return "✅ On" if value else "Off"


async def _head(target, title: str) -> str:
    """The heading. When the owner edits someone else's settings, it says whose."""
    uid = who(target)
    text = ui.head(title)
    if uid != target.from_user.id:
        row = await db.user(uid)
        text += ui.note(f"👤 These are the settings of <b>{esc(row['name'] or uid)}</b> (<code>{uid}</code>). "
                        "Send /settings to get back to your own.")
    return text


def _pick_rows(key: str, now: Any, page: str, per: int = 5) -> list[list]:
    buttons = _pick(key, now, page)
    return [buttons[i:i + per] for i in range(0, len(buttons), per)]


def _pick(key: str, now: Any, page: str, names: dict | None = None, title: str = "") -> list:
    """A row of values, the chosen one in green."""
    return [ui.btn(f"{title}{name}", f"sv:{key}:{value}:{page}", color="green" if value == now else None)
            for value, name in (names or CHOICES[key]).items()]


def _switch(label: str, key: str, value: bool, page: str):
    return ui.btn(f"{label}: {'on' if value else 'off'}", f"st:{key}:{page}", "✅" if value else "", "green" if value else None)


BACK = ("Back", "s", "🔙")


# ------------------------------------------------------------------ the pages
@command("settings", "us", "options", "user_setting", "user_panel", about="Files, names, pictures, channels, alerts",
         section="Account")
async def settings_command(bot, message, _):
    _acting.pop(message.from_user.id, None)
    await menu(bot, message)


@button("s")
async def menu(bot, target, page="", *_):
    await PAGES.get(page, _main)(bot, target, who(target), await prefs.load(who(target)))


async def _main(bot, target, uid, choice):
    pictures = [name for key, name in prefs.PICTURES.items() if await db.pic(prefs.pic_key(uid, key))]
    names = {r["chat_id"]: r["title"] for r in await db.user_channels(uid)}
    merge = choice["merge"]
    text = await _head(target, "⚙️ Settings") + ui.kv([
        ("Files", f"{prefs.FORMATS[choice['format']]}, {prefs.quality_name(choice['quality']).lower()} quality, "
                  f"{merge} chapter{'s' * (merge != 1)} each"),
        ("Names", "your own" if choice["name"] or choice["caption"] else "standard"),
        ("Pictures", ", ".join(pictures) or "none"),
        ("Update channel", esc(names.get(choice["news"], "")) or "none"),
        ("Dump channel", esc(names.get(choice["dump"], "")) or "none"),
        ("New chapters", on(choice["watch"])),
        ("Sites", len(SITES)),
        ("Languages", ", ".join("English" if l == "en" else "Español" if l == "es" else l.upper()
                                 for l in choice["langs"]) or "none"),
    ])
    await ui.show(bot, target, text, ui.kb(
        [ui.btn("Files", "s:files", "📄", "blue"), ui.btn("Names", "s:names", "✍️", "blue")],
        [ui.btn("Pictures", "s:pics", "🖼"), ui.btn("Channel posts", "s:post", "📢")],
        [ui.btn("Update channel", "s:news", "📣"), ui.btn("Search and alerts", "s:look", "🔍")],
        [ui.btn("Anime", "s:anime", "🎬", "blue")],
        [ui.btn("Save a copy", "sx", "💾"), ui.btn("Reset all", "sr", "🔄", "red")],
        [config.SUPPORT and ui.btn("Support", url=config.SUPPORT, icon="💬"),
         ui.channel_url(config.UPDATE_CHANNEL) and ui.btn("Updates",
                                                          url=ui.channel_url(config.UPDATE_CHANNEL), icon="📣")],
        [ui.btn("Home", "home", "🏠")]))


async def _files(bot, target, uid, choice):
    text = await _head(target, "📄 Files") + ui.kv([
        ("Format", prefs.FORMATS[choice["format"]]),
        ("Quality", prefs.quality_name(choice["quality"]) + (" (as on the site)" if not choice["quality"] else "")),
        ("Chapters per file", choice["merge"]),
        ("Preview", prefs.THUMBS[choice["thumb"]]),
        ("PDF password", f"<code>{esc(choice['password'])}</code>" if choice["password"] else "none"),
    ]) + ui.note("Original quality keeps the site's pictures untouched. Lower ones make smaller files.")
    await ui.show(bot, target, text, ui.kb(
        _pick("format", choice["format"], "files"),
        *_pick_rows("quality", choice["quality"], "files"),
        _pick("merge", choice["merge"], "files"),
        *ui.rows(_pick("thumb", choice["thumb"], "files", title="🖼 "), 3),
        [ui.btn("PDF password", "sa:password:files", "🔑"),
         choice["password"] and ui.btn("No password", "sd:password:files", "🔓")],
        [ui.btn(*BACK)]))


SAMPLE = {"manga": "Solo Leveling", "num": "7", "chapter_title": "Chapter 7 - The Real Hunt", "source": "Asura Scans",
          "pages": 58, "size": "14.2 MB", "format": "PDF", "group": "Asura", "channel": "My channel",
          "channel_url": "https://t.me/telegram", "link": "https://t.me/telegram", "quality": "Original"}


def sample(choice: dict) -> dict:
    values = {**SAMPLE, "date": datetime.date.today().isoformat(), "num": "7".zfill(choice["pad"])}
    values["file"] = file_name(choice["name"] or DEFAULT_NAME, values, choice["name_len"]) + ".pdf"
    return values


async def _names(bot, target, uid, choice):
    values = sample(choice)
    text = await _head(target, "✍️ Names") + ui.kv([
        ("File name", f"<code>{esc(values['file'])}</code>"),
        ("Pattern", f"<code>{esc(choice['name'] or DEFAULT_NAME)}</code>"),
        ("Caption", "your own" if choice["caption"] else "standard"),
    ])
    text += ui.head("Caption", 4) + _shown(fill(choice["caption"] or DEFAULT_CAPTION, values))
    await ui.show(bot, target, text, ui.kb(
        [ui.btn("File name", "sa:name:names", "✍️", "blue"), ui.btn("Caption", "sa:caption:names", "📝", "blue")],
        _pick("pad", choice["pad"], "names", title="Ch "),
        _pick("name_len", choice["name_len"], "names", title="📏 "),
        [choice["name"] and ui.btn("Standard name", "sd:name:names", "🔄"),
         choice["caption"] and ui.btn("Standard caption", "sd:caption:names", "🔄")],
        [ui.btn(*BACK)]))


def _promo_word(value) -> str:
    """How many old promo posts go away with each new chapter."""
    from ..jobs import _promo_limit

    limit = _promo_limit(value)
    return "all" if limit > 1 and value is True else str(limit)


def _shown(html: str) -> str:
    """A template's result inside a page. Rich messages ignore line breaks, so they are written out."""
    return "<p>" + html.replace("</blockquote>\n", "</blockquote>").replace("\n", "<br/>") + "</p>"


async def _pics(bot, target, uid, choice):
    have = {key: bool(await db.pic(prefs.pic_key(uid, key))) for key in prefs.PICTURES}
    about = {"first": "added before the first page", "last": "added after the last page",
             "thumb": "shown on the file if the preview is “My picture”", "mark": "put on every page, best as a clear PNG"}
    text = await _head(target, "🖼 Pictures") + ui.table(("Picture", "What it does", ""), [
        (f"<b>{name}</b>", about[key], "✅" if have[key] else "–") for key, name in prefs.PICTURES.items()])
    if choice["page_link"]:
        text += ui.kv([("Link on first and last page", esc(choice["page_link"]))])
    await ui.show(bot, target, text, ui.kb(
        *ui.rows([ui.btn(("Change " if have[key] else "Set ") + name.lower(), f"sp:{key}", "🖼",
                         None if have[key] else "blue") for key, name in prefs.PICTURES.items()], 2),
        [_switch("Watermark", "mark", choice["mark"], "pics"), ui.btn("Page link", "sa:page_link:pics", "🔗")],
        [any(have.values()) and ui.btn("Show them", "sw", "👁"),
         any(have.values()) and ui.btn("Remove one", "sq", "🗑"),
         choice["page_link"] and ui.btn("No link", "sd:page_link:pics", "🔄")],
        [ui.btn(*BACK)]))


async def _post(bot, target, uid, choice):
    names = {r["chat_id"]: r["title"] for r in await db.user_channels(uid)}
    text = await _head(target, "📢 Channel posts") + ui.kv([
        ("Dump channel", esc(names.get(choice["dump"], "")) or "none"),
        ("Automatic copies", on(choice["auto"])),
        ("Files posted by hand", "counted" if choice["listen"] else "ignored"),
        ("Before the files", "✅ set" if choice["before"] else "nothing"),
        ("After the files", "✅ set" if choice["after"] else "nothing"),
        ("Sticker", "✅ set" if choice["sticker"] else "none"),
        ("Promo posts", f"{len(choice['promos'])} of 3"),
    ]) + ui.details("ℹ️ What this means", ui.table(None, [
        ("<b>Dump channel</b>", "gets a copy of every file. Files you put there yourself are copied on, too"),
        ("<b>Automatic copies</b>", "a finished download also goes to your channel with the same name as the manga"),
        ("<b>By hand</b>", "when you post a chapter yourself, I do not post it again and tell the update channel"),
        ("<b>Promo posts</b>", "up to three messages under the newest files. The old ones are deleted"),
    ]))
    await ui.show(bot, target, text, ui.kb(
        [ui.btn("Dump channel", "sc:dump", "📦", "blue"),
         choice["dump"] and ui.btn("No dump channel", "sd:dump:post", "🔄")],
        [_switch("Automatic copies", "auto", choice["auto"], "post")],
        [_switch("Count files posted by hand", "listen", choice["listen"], "post")],
        [ui.btn("Before", "sm:before", "⬆️"), ui.btn("After", "sm:after", "⬇️"), ui.btn("Sticker", "sm:sticker", "🖼")],
        [ui.btn("Promo posts", "sm:promos", "📌")],
        [ui.btn("−", "prc:-1:post", "🗑"), ui.btn(f"Delete old promos: {_promo_word(choice['promo_clean'])}", "noop"),
         ui.btn("+", "prc:1:post", "🗑")],
        [ui.btn(*BACK)]))


async def _news(bot, target, uid, choice):
    names = {r["chat_id"]: r["title"] for r in await db.user_channels(uid)}
    values = {**sample(choice), "chapter_link": SAMPLE["link"]}
    text = await _head(target, "📣 Update channel") + ui.kv([
        ("Channel", esc(names.get(choice["news"], "")) or "none"),
        ("Sticker", "✅ set" if choice["news_sticker"] else "none"),
        ("Buttons", "none" if choice["news_buttons"] == "off" else
         f"<code>{esc(choice['news_buttons'] or 'Read now - {link}')}</code>"),
    ])
    text += ui.head("Message", 4) + _shown(fill(choice["news_text"] or DEFAULT_UPDATE, values))
    text += ui.note("After new chapters are in one of your channels, I tell this channel, with the manga's cover.")
    await ui.show(bot, target, text, ui.kb(
        [ui.btn("Choose channel", "sc:news", "📣", "blue"), choice["news"] and ui.btn("Switch off", "sd:news:news", "🔄")],
        [ui.btn("Message", "sa:news_text:news", "📝"), ui.btn("Buttons", "sa:news_buttons:news", "🔘"),
         ui.btn("Sticker", "sm:news_sticker", "🖼")],
        [choice["news_text"] and ui.btn("Standard message", "sd:news_text:news", "🔄"),
         choice["news_buttons"] and ui.btn("Standard button", "sd:news_buttons:news", "🔄")],
        [ui.btn(*BACK)]))


async def _look(bot, target, uid, choice):
    keys = engine.pick_sites(choice["langs"], choice["adult"], False)
    down = sum(engine.health.is_down(k) for k in keys)
    pace = max(choice["every"], config.CHECK_MINUTES)
    text = await _head(target, "🔍 Search and alerts") + ui.kv([
        ("Languages", ", ".join(FLAGS[c] for c in choice["langs"])),
        ("18+ sites", "shown" if choice["adult"] else "hidden"),
        ("Sites searched", f"{len(keys) - down} of {len(keys)}" + (f", {down} do not answer" if down else "")),
        ("New chapters", f"checked every {pace} minutes" if choice["watch"] else "off"),
        ("Simple messages", on(choice["classic"])),
    ]) + ui.note("Simple messages are for old Telegram apps that cannot show tables.")
    await ui.show(bot, target, text, ui.kb(
        [ui.btn(FLAGS[code], f"sl:{code}", color="green" if code in choice["langs"] else None) for code in ("en", "es")],
        [_switch("18+ sites", "adult", choice["adult"], "look"), _switch("New chapters", "watch", choice["watch"], "look")],
        *ui.rows([b for value, b in zip(EVERY, _pick("every", choice["every"], "look", title="🔁 "))
                  if not value or value > config.CHECK_MINUTES], 4),
        [_switch("Simple messages", "classic", choice["classic"], "look"), ui.btn("Site status", "sites", "📡")],
        [ui.btn(*BACK)]))


ANIME_QUALITY = {"480": "📱 480p", "720": "💾 720p", "1080": "🔥 1080p", "best": "✨ Best available"}


@button("saq")
async def set_anime_quality(bot, query, value, page):
    uid = who(query)
    if value in ANIME_QUALITY:
        await db.set_setting(uid, "anime_quality", value)
        await ui.toast(query, f"Anime quality: {ANIME_QUALITY[value]}", True)
    elif value == "clear":
        await db.set_setting(uid, "anime_quality", None)
        await ui.toast(query, "Anime quality: ask every time", True)
    await _anime(bot, query, uid, await prefs.load(uid))


async def _anime(bot, target, uid, choice):
    current = choice.get("anime_quality")
    adult = bool(choice.get("adult"))
    text = await _head(target, "🎬 Anime settings") + ui.kv([
        ("Default quality", ANIME_QUALITY.get(current, "Ask every time")),
        ("18+ sources", on(adult)),
        ("Auto upload", "new episodes arrive automatically"),
    ]) + ui.note(
        "Default quality skips the picker and downloads straight away. "
        "18+ sources are included in anime search when on.")
    quality_buttons = [
        ui.btn(("✅ " if q == current else "") + label, f"saq:{q}:anime")
        for q, label in ANIME_QUALITY.items()
    ]
    await ui.show(bot, target, text, ui.kb(
        *ui.rows(quality_buttons, 2),
        [ui.btn("Ask every time", "saq:clear:anime", "🔄")] if current else [],
        [_switch("🔞 18+ sources", "adult", adult, "anime")],
        [ui.btn(*BACK)]))


PAGES = {"files": _files, "names": _names, "pics": _pics, "post": _post, "news": _news, "look": _look, "anime": _anime}


# ------------------------------------------------------------------ changing values
async def _changed(uid: int, key: str) -> None:
    """Some settings change what is already planned."""
    if key in ("watch", "every"):
        for row in await db.user_tracks(uid):
            await db.set_track(row["id"], next_check=db.now())


@button("sv")
async def set_value(bot, query, key, value, page):
    value = next((v for v in CHOICES.get(key, {}) if str(v) == value), None)
    if value is None:
        return
    uid = who(query)
    if key == "thumb" and value == "own" and not await db.pic(prefs.pic_key(uid, "thumb")):
        await db.set_setting(uid, key, value)
        return await ask_picture(bot, query, "thumb")
    await db.set_setting(uid, key, value)
    await _changed(uid, key)
    await menu(bot, query, page)


@button("st")
async def toggle(bot, query, key, page):
    if key not in TOGGLES:
        return
    uid = who(query)
    choice = await prefs.load(uid)
    if key == "mark" and not choice["mark"] and not await db.pic(prefs.pic_key(uid, "mark")):
        await db.set_setting(uid, key, True)
        return await ask_picture(bot, query, "mark")
    await db.set_setting(uid, key, not choice[key])
    await _changed(uid, key)
    await menu(bot, query, page)


@button("prc")
async def promo_step(bot, query, step, page):
    """Step through how many old promo posts are deleted (all / 3 / 2 / 1 / none)."""
    from ..jobs import _promo_limit

    uid = who(query)
    now = _promo_limit((await prefs.load(uid))["promo_clean"])
    ladder = list(PROMO_LADDER)
    if now not in ladder:
        now = min(ladder, key=lambda n: abs(n - now))
    move = min(len(ladder) - 1, max(0, ladder.index(now) + (1 if step == "-1" else -1)))
    value = ladder[move]
    await db.set_setting(uid, "promo_clean", True if value == 99 else value)
    await menu(bot, query, page)


@button("sl")
async def language(bot, query, code):
    uid = who(query)
    langs = [c for c in ("en", "es") if (c in (await prefs.load(uid))["langs"]) != (c == code)]
    if not langs:
        return await ui.toast(query, "At least one language has to stay.", True)
    await db.set_setting(uid, "langs", langs)
    await menu(bot, query, "look")


@button("sd")
async def standard(bot, query, key, page):
    """Back to the standard value."""
    if key in prefs.DEFAULTS:
        await db.set_setting(who(query), key, None)
    await menu(bot, query, page)


# ------------------------------------------------------------------ texts
def _slots(*names: str) -> str:
    return ui.details("🧩 What you can use", ui.table(None, [
        (f"<code>{{{name}}}</code>", FIELDS[name]) for name in (names or FIELDS)]), True)


ASK = {
    "name": ("✍️ File name", "Send the pattern for file names, for example <code>[{num}] {manga} @MyChannel</code>.",
             ("manga", "num", "chapter_title", "source", "group", "quality", "date")),
    "caption": ("📝 Caption", "Send the caption for files. Bold text, quotes, links and premium emojis stay as you "
                              "send them.", ()),
    "news_text": ("📝 Message for the update channel", "Send it with the formatting you like.",
                  ("manga", "num", "link", "channel", "channel_url", "source", "date")),
    "news_buttons": ("🔘 Buttons", "One button is <code>Text - link</code>. Put <code>|</code> between two buttons in "
                     "one row and start a new line for a new row. Example:<br/><code>Read now - {link} | "
                     "Channel - {channel_url}</code><br/>Send <code>off</code> for no buttons.",
                     ("link", "channel_url", "manga", "num")),
    "password": ("🔑 PDF password", "Send the password that opens your PDF files.", None),
    "page_link": ("🔗 Page link", "Send a link. It opens when someone taps the picture on the first or last page.", None),
}
FIELDS.setdefault("channel_url", "link to the channel")
FIELDS.setdefault("quality", "the quality you chose")


@button("sa")
async def ask_text(bot, query, key, page):
    if key not in ASK:
        return
    title, text, slots = ASK[key]
    uid = who(query)

    async def answer(bot, message):
        value = (message.text or "").strip()
        if key in ("caption", "news_text") and message.text:
            value = message.text.html.strip()  # keeps the formatting and premium emojis
            if "&lt;" in value and "<" not in value:
                value = message.text.strip()  # typed as HTML by hand
        problem = _wrong(key, value)
        if problem:
            await ui.send(bot, message.chat.id, ui.note(f"⚠️ {problem}"))
            return False
        await db.set_setting(uid, key, value)
        await menu(bot, message, page)

    await ask(bot, query, await _head(query, title) + ui.note(text) + ("" if slots is None else _slots(*slots)),
              answer, f"s:{page}")


def _wrong(key: str, value: str) -> str:
    if not value:
        return "Please send it as text."
    limit = {"caption": 900, "news_text": 2500, "news_buttons": 800, "name": 150, "password": 60,
             "mark_text": 60}.get(key, 300)
    if len(value) > limit:
        return f"That is too long. {limit} characters are the most."
    if key == "name" and "{num}" not in value and "chapter" not in value:
        return "The name needs <code>{num}</code>, or all files get the same name."
    if key == "page_link" and not value.startswith(("http://", "https://", "tg://")):
        return "A link starts with https://"
    if key == "mark_pos" and value.lower() not in prefs.MARK_POS:
        return "Send one of: " + ", ".join(f"<code>{p}</code>" for p in prefs.MARK_POS) + "."
    if key == "mark_opacity" and not (value.isdigit() and 5 <= int(value) <= 100):
        return "Send a number from 5 to 100."
    if key == "news_buttons" and value.lower() != "off" and not jobs.news_buttons(value, SAMPLE):
        return "I found no button in that. Write it like <code>Read now - {link}</code>."
    return ""


# ------------------------------------------------------------------ pictures
@button("sp")
async def ask_picture(bot, query, name):
    if name not in prefs.PICTURES:
        return
    uid = who(query)

    async def answer(bot, message):
        data = await picture_from(bot, message, alpha=name == "mark", side=800 if name in ("mark", "thumb") else 1600)
        if data is None:
            return False
        await db.put_pic(prefs.pic_key(uid, name), data)
        if name == "mark":
            await db.set_setting(uid, "mark", True)
        if name == "thumb":
            await db.set_setting(uid, "thumb", "own")
        await menu(bot, message, "pics")

    hint = ("Send it as a <b>file</b> to keep the clear background, or paste an image link." if name == "mark"
            else "Send it as a photo or file, or paste an image link (https://…) or base64 data.")
    await ask(bot, query, await _head(query, f"🖼 {prefs.PICTURES[name]}") + ui.note(hint), answer, "s:pics")


@button("sw")
async def show_pictures(bot, query, *_):
    for key, name in prefs.PICTURES.items():
        data = await db.pic(prefs.pic_key(who(query), key))
        if data:
            file = io.BytesIO(data)
            file.name = f"{key}.png" if data[:4] == b"\x89PNG" else f"{key}.jpg"
            await bot.send_photo(query.from_user.id, file, caption=f"<b>{name}</b>")


@button("sq")
async def drop_picture(bot, query, name=""):
    uid = who(query)
    if name in prefs.PICTURES:
        await db.put_pic(prefs.pic_key(uid, name), None)
        if name == "mark":
            await db.set_setting(uid, "mark", None)
        if name == "thumb":
            await db.set_setting(uid, "thumb", None)
        return await menu(bot, query, "pics")
    have = [k for k in prefs.PICTURES if await db.pic(prefs.pic_key(uid, k))]
    await ui.show(bot, query, await _head(query, "🗑 Remove a picture") + ui.note("Which one?"), ui.kb(
        *ui.rows([ui.btn(prefs.PICTURES[k], f"sq:{k}", "🗑", "red") for k in have], 2), [ui.btn("Back", "s:pics", "🔙")]))


# ------------------------------------------------------------------ channels and saved messages
@button("sc")
async def pick_channel(bot, query, key, chat=""):
    uid = who(query)
    if key not in ("dump", "news"):
        return
    if chat:
        row = await channels.mine(query, chat) if uid == query.from_user.id else None
        if row is None:
            raise Gone("Only the user can choose a channel.")
        other = "news" if key == "dump" else "dump"
        if (await prefs.load(uid))[other] == row["chat_id"]:
            raise Gone("That channel is already used for the other purpose.")
        await db.set_setting(uid, key, row["chat_id"])
        return await menu(bot, query, "post" if key == "dump" else "news")
    text = "📦 Dump channel" if key == "dump" else "📣 Update channel"
    about = "It gets a copy of every file I make for you." if key == "dump" else \
        "It hears about new chapters in your other channels."
    page = "post" if key == "dump" else "news"
    await channels.choose(bot, query, await _head(query, text) + ui.note(about), lambda c: f"sc:{key}:{c}",
                          f"sc:{key}", f"s:{page}", now=(await prefs.load(uid))[key])


@button("sm")
async def saved_message(bot, query, key, action=""):
    """A message the user saved: before, after, sticker or one of the promos."""
    uid = who(query)
    page = "news" if key == "news_sticker" else "post"
    if key != "promos" and key not in MESSAGES:
        return
    choice = await prefs.load(uid)
    now = choice[key]
    title = MESSAGES.get(key, "Promo posts")
    if action == "clear":
        await db.set_setting(uid, key, None)
        return await menu(bot, query, page)
    if action == "show":
        for source in now if key == "promos" else [now]:
            if source:
                await jobs.calm(bot.copy_message, query.from_user.id, source[0], source[1])
        return
    if action == "set":
        async def answer(bot, message):
            if "sticker" in key and not message.sticker:
                await ui.send(bot, message.chat.id, ui.note("⚠️ Please send a sticker."))
                return False
            source = [message.chat.id, message.id]
            await db.set_setting(uid, key, [*choice["promos"], source][-3:] if key == "promos" else source)
            await saved_message(bot, message, key)

        what = "a sticker" if "sticker" in key else "the message, with pictures or buttons if you like"
        return await ask(bot, query, await _head(query, f"📌 {title}") + ui.note(
            f"Send me {what}. Keep it in this chat, because I copy it from here."), answer, f"sm:{key}")
    count = len(now) if key == "promos" else int(bool(now))
    about = {"before": "goes to your channel before the first new file", "after": "goes there after the last new file",
             "sticker": "goes there after the last new file", "news_sticker": "goes to the update channel after the news",
             "promos": "go under the newest files. Up to three"}[key]
    text = await _head(query, f"📌 {title}") + ui.kv([
        ("Now", f"{count} of 3" if key == "promos" else "✅ set" if now else "nothing")]) + ui.note(
        f"{'They' if key == 'promos' else 'It'} {about}.")
    await ui.show(bot, query, text, ui.kb(
        [(key != "promos" or count < 3) and ui.btn("Add" if key == "promos" else "Change" if now else "Set",
                                                   f"sm:{key}:set", "➕", "blue"),
         now and ui.btn("Show", f"sm:{key}:show", "👁"), now and ui.btn("Remove", f"sm:{key}:clear", "🗑", "red")],
        [ui.btn("Back", f"s:{page}", "🔙")]))


# ------------------------------------------------------------------ reset
@button("sr")
async def reset(bot, query, sure=""):
    uid = who(query)
    if not sure:
        return await ui.show(bot, query, await _head(query, "🔄 Reset all settings?") + ui.note(
            "Names, pictures, templates and channel choices go back to standard. Followed manga stay."),
            ui.kb([ui.btn("Reset", "sr:yes", "🔄", "red"), ui.btn("Keep them", "s", "🔙")]))
    await db.set_user(uid, settings={})
    for name in prefs.PICTURES:
        await db.put_pic(prefs.pic_key(uid, name), None)
    await ui.toast(query, "Everything is back to standard")
    await menu(bot, query)


# ------------------------------------------------------------------ export and import
SAVED = ("title", "source", "url", "manga", "backups", "last_number", "paused", "opts", "chat_id")


@command("export", about="Your settings and followed manga as a file", section="Account")
@button("sx")
async def export(bot, target, *_):
    uid = who(target)
    data: dict[str, Any] = {"manhua_user": 1, "user": uid, "settings": await db.settings(uid), "tracks": [],
                            "pictures": {}}
    for row in await db.user_tracks(uid):
        item = {key: row[key] for key in SAVED}
        item["sent"] = sorted(await db.was_sent(row["id"]))
        data["tracks"].append(item)
    for name in prefs.PICTURES:
        blob = await db.pic(prefs.pic_key(uid, name))
        if blob:
            data["pictures"][name] = base64.b64encode(blob).decode()
    file = io.BytesIO(json.dumps(data, ensure_ascii=False, indent=1).encode())
    file.name = f"manhua-{uid}-{datetime.date.today()}.json"
    await bot.send_document(target.from_user.id, file, caption=(
        f"💾 <b>Your data</b>\n<blockquote>{len(data['tracks'])} manga, {len(data['pictures'])} pictures and your "
        "settings. Reply to this file with /import to bring them back.</blockquote>"))


@command("import", about="Reply to a saved copy to bring it back", section="Account")
async def import_command(bot, message, _):
    reply = message.reply_to_message if message.reply_to_message and message.reply_to_message.document else message
    if reply.document is None:
        async def answer(bot, sent):
            if sent.document is None:
                await ui.send(bot, sent.chat.id, ui.note("⚠️ Please send the file."))
                return False
            await _import(bot, sent, sent)

        return await ask(bot, message, ui.head("📥 Import") + ui.note("Send me the file you saved."), answer)
    await _import(bot, message, reply)


async def _import(bot, message, source) -> None:
    uid = message.from_user.id
    limit = 200 << 20 if prefs.is_owner(uid) else 30 << 20
    if (source.document.file_size or 0) > limit:
        return await ui.send(bot, uid, ui.note("⚠️ This file is too big."))
    blob = as_bytes(await bot.download_media(source, in_memory=True))
    if blob[:2] == b"\x1f\x8b":  # the whole bot
        if not prefs.is_owner(uid):
            return await ui.send(bot, uid, ui.note("⚠️ Only the owner can restore a backup of the whole bot."))
        try:
            done = await db.restore(blob)
        except (ValueError, KeyError, OSError, EOFError) as exc:
            return await ui.send(bot, uid, ui.note(f"⚠️ {esc(exc)}"))
        ui.emoji.load()
        return await ui.send(bot, uid, ui.head("✅ Backup restored") + ui.kv(list(done.items())))
    try:
        data = json.loads(blob)
        if not isinstance(data, dict) or data.get("manhua_user") != 1:
            raise ValueError
    except ValueError:
        return await ui.send(bot, uid, ui.note("⚠️ That is not a file I made."))
    count, skipped = await restore_user(uid, data)
    await ui.send(bot, uid, ui.head("✅ Your data is back") + ui.kv([
        ("Followed manga", count), ("Left out", skipped or None)]) + (ui.note(
            "Manga for channels are left out when the channel is not in your list. Add it first and import again.")
            if skipped else ""), ui.kb([ui.btn("My manga", "l:1", "🔔"), ui.btn("Settings", "s", "⚙️")]))


async def restore_user(uid: int, data: dict) -> tuple:
    """Bring back what a user exported. The file could have been changed, so nothing in it is trusted."""
    mine = {row["chat_id"] for row in await db.user_channels(uid)}
    current = dict(await db.settings(uid))
    for key, value in (data.get("settings") or {}).items():
        if _fits(uid, key, value, mine):
            current[key] = value
    await db.set_user(uid, settings=current)
    for name, text in (data.get("pictures") or {}).items():
        if name in prefs.PICTURES and isinstance(text, str) and len(text) < 8 << 20:
            try:
                from ..files import store
                await db.put_pic(prefs.pic_key(uid, name), store(base64.b64decode(text), alpha=name == "mark"))
            except (OSError, ValueError, SyntaxError):
                continue
    old, count, skipped = data.get("user"), 0, 0
    for item in (data.get("tracks") or [])[:2000]:
        try:
            chat = uid if item["chat_id"] == old else item["chat_id"]
            manga = await _known(item["manga"])
            if chat != uid and chat not in mine or manga is None:
                raise ValueError
            backups = [m for m in [await _known(b) for b in (item.get("backups") or [])[:5]] if m]
            floor = item.get("last_number")
            row, created = await db.add_track(
                user_id=uid, chat_id=chat, title=manga.title, source=manga.site, url=manga.url, manga=manga.dump(),
                backups=[m.dump() for m in backups], last_number=float(floor) if floor is not None else None,
                opts={k: v for k, v in (item.get("opts") or {}).items()
                      if (k, v) in {("format", f) for f in prefs.FORMATS} or k == "group" and isinstance(v, str)},
                paused=bool(item.get("paused")), next_check=db.now() + 60, fails=0, error="", last_url="", checked=0)
            if created:
                await db.mark_sent(row["id"], [str(i) for i in (item.get("sent") or [])[:6000]])
                count += 1
        except (KeyError, TypeError, ValueError, AttributeError):
            skipped += 1
    return count, skipped


def _fits(uid: int, key: str, value: Any, mine: set) -> bool:
    """Whether a value from a file is one the settings pages could have set."""
    if key in CHOICES:
        return value in CHOICES[key]
    if key in TOGGLES:
        return isinstance(value, bool)
    if key == "promo_clean":
        return value in (True, False) or (isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 10)
    if key in ASK:
        return isinstance(value, str) and not _wrong(key, value)
    if key == "langs":
        return isinstance(value, list) and bool(value) and all(v in ("en", "es") for v in value)
    if key in ("dump", "news"):
        return value in mine
    sources = value if key == "promos" else [value] if key in MESSAGES else None
    # Saved messages may only point into the user's own chat with the bot, never into someone else's.
    return isinstance(sources, list) and len(sources) <= 3 and all(
        isinstance(s, list) and len(s) == 2 and s[0] == uid and isinstance(s[1], int) for s in sources)


async def _known(data: dict) -> Manga | None:
    """A manga from a file, only if every address in it belongs to one of the sites."""
    manga = Manga.load(data)
    site = SITES.get(manga.site)
    if site is None or manga.engine not in site.engines or not isinstance(manga.title, str):
        return None
    hosts = await engine.hosts()

    def fine(value: Any) -> bool:
        if isinstance(value, dict):
            return all(map(fine, value.values()))
        if isinstance(value, list):
            return all(map(fine, value))
        if isinstance(value, str) and "://" in value:
            return (urlsplit(value).hostname or "").removeprefix("www.") in hosts
        return True

    raw = {k: v for k, v in manga.raw.items() if k not in ("poster", "cover", "image", "thumbnail", "img")}
    if not isinstance(manga.url, str) or not manga.url or not fine(raw):
        return None
    url = manga.url
    if not fine(url):  # the site moved domains since this was exported: same series, current address
        url = engine.retarget_url(url, await engine.engine_base(manga.engine))
        if not fine(url):
            return None
    return Manga(manga.site, manga.engine, cut(manga.title, 300), url, None, raw)


# ------------------------------------------------------------------ someone else's settings
@command("usettings", about="Open the settings of a user, by ID or @name", level=OWNER, section="Owner")
async def user_settings(bot, message, text):
    uid = await db.find_user(text) if text else None
    if uid is None or not (await db.user(uid))["joined"]:
        return await ui.send(bot, message.chat.id, ui.note(
            "I do not know this user." if text else "Send it like <code>/usettings 123456789</code>."))
    _acting[message.from_user.id] = uid
    await menu(bot, message)
