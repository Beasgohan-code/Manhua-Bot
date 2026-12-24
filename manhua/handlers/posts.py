"""Posts in channels: files put there by hand, the dump channel, and tools for channel owners."""

from __future__ import annotations

import asyncio
import logging
import re

from wzgram.enums import ParseMode
from wzgram.errors import RPCError
from wzgram.types import InputMediaDocument, InputMediaPhoto

import config

from .. import db, jobs, prefs, ui
from ..engine import Chapter, Manga
from ..router import ask, command
from ..text import cut, esc, norm_title, num, parse_number, read_post
from . import channels

log = logging.getLogger("posts")
COMIC = re.compile(r"\.(?:pdf|cbz|cbr|zip|epub)$", re.IGNORECASE)


# ------------------------------------------------------------------ files posted by hand
async def on_post(bot, message) -> None:
    """A new post in a channel the bot is in."""
    chat = message.chat.id
    await asyncio.sleep(1.5)  # the bot's own posts are noted right after they are sent
    if (chat, message.id) in jobs.own_posts:
        return
    try:
        owners = await db.chat_owners(chat)
        if not owners:
            return
        for uid in owners:
            choice = await prefs.load(uid)
            if choice["dump"] == chat:
                await _collect_promo(uid, choice, message)  # anything posted in the dump channel can be a promo
        document = message.document
        if document is None or not COMIC.search(document.file_name or ""):
            return
        title, low, high = read_post(document.file_name, message.caption or "")
        if low is None:
            return
        chapters = _chapters(low, high)
        for uid in owners:
            choice = await prefs.load(uid)
            if choice["dump"] == chat:
                if choice["auto"] and title:
                    await jobs.auto_post(uid, Manga("", "", title, ""), chapters, [message], choice)
            elif choice["listen"]:
                await _by_hand(bot, uid, chat, title, chapters, message)
    except Exception:
        log.exception("could not read a post in %s", chat)


async def _collect_promo(uid: int, choice: dict, message) -> None:
    """Remember a dump-channel post as one of the user's promos (up to three)."""
    promos = list(choice["promos"] or [])
    source = [message.chat.id, message.id]
    if source in promos or len(promos) >= 3:
        return
    await db.set_setting(uid, "promos", [*promos, source])
    log.info("promo collected from dump channel %s for %s", message.chat.id, uid)


def _chapters(low: float, high: float) -> list[Chapter]:
    numbers = [low] if low == high else [n for n in {low, high, *map(float, range(int(low) + 1, int(high)))}]
    return [Chapter(f"Chapter {num(n)}", "", n) for n in sorted(numbers)[:1000]]


async def _by_hand(bot, uid: int, chat: int, title: str, chapters: list[Chapter], message) -> None:
    """Take a chapter off the list of the manga that is followed there, and tell the update channel."""
    rows = [r for r in await db.chat_tracks(chat) if r["user_id"] == uid]
    wanted = norm_title(title)
    row = next((r for r in rows if norm_title(r["title"]) == wanted), None)
    if row is None and wanted:
        row = next((r for r in rows if wanted in norm_title(r["title"]) or norm_title(r["title"]) in wanted), None)
    if row is None and len(rows) == 1:
        row = rows[0]  # a channel for one manga: files there are often only called "Chapter 12"
    if row is None:
        return
    known = await db.was_sent(row["id"])
    fresh = [c for c in chapters if c.ident not in known]
    if not fresh:
        return
    await jobs.mark_tracks(chat, row["title"], fresh)
    jobs.posted_by_hand(uid, chat, Manga.load(row["manga"]), row["id"], fresh, getattr(message, "link", "") or "")
    if config.LOG_CHAT and config.LOG_CHAT != chat:
        try:
            await ui.send(bot, config.LOG_CHAT, ui.head("⊕ Manual upload") + ui.kv([
                ("Channel", esc(cut((await db.channel(chat) or {}).get("title") or str(chat), 60))),
                ("Manga", esc(cut(row["title"], 80))),
                ("Chapters", ", ".join(c.label for c in fresh[:20])),
                ("For user", f"<code>{uid}</code>")]))
        except RPCError as exc:
            log.info("manual upload log: %s", exc)


# ------------------------------------------------------------------ tools
_POST = re.compile(r"t(?:elegram)?\.me/(?:c/(\d+)|([A-Za-z]\w{3,}))/(?:\d+/)?(\d+)")


async def _usage(bot, message, text: str) -> None:
    await ui.send(bot, message.chat.id, ui.note(text), ui.kb([ui.btn("Home", "home", "🏠")]))


def _replacement(reply):
    """The replied message's media as a replacement: (media, label), or (None, "").

    A document is the usual case; a photo is accepted too, like Fiona's /replace.
    """
    doc = getattr(reply, "document", None)
    if doc is not None:
        return InputMediaDocument(doc.file_id), doc.file_name or "file"
    photo = getattr(reply, "photo", None)
    if photo:
        return InputMediaPhoto(photo[-1].file_id), "photo"
    return None, ""


@command("replace", about="Swap the file in a channel post: reply to the new file with the post's link",
         section="Channels")
async def replace(bot, message, text):
    reply, link = message.reply_to_message, _POST.search(text or "")
    media, label = _replacement(reply)
    if link is None or media is None:
        return await _usage(bot, message, "Send me the new file, then reply to it with "
                                          "<code>/replace https://t.me/channel/123</code>.")
    ref = int(f"-100{link.group(1)}") if link.group(1) else link.group(2)
    try:
        channel = await channels.link(bot, message.from_user.id, ref)
    except channels.Refused as exc:
        return await _usage(bot, message, f"⚠️ {exc}")
    chat, post_id = channel["chat_id"], int(link.group(3))
    post = await bot.get_messages(chat, post_id)
    if not post or post.empty or post.document is None:
        return await _usage(bot, message, "⚠️ That post has no file.")
    caption = (reply.caption or post.caption)
    media.caption = caption.html if caption else ""
    media.parse_mode = ParseMode.HTML
    try:
        await bot.edit_message_media(chat, post_id, media, reply_markup=post.reply_markup)
    except RPCError as exc:
        log.info("replace in %s: %s", chat, exc)
        return await _usage(bot, message, "⚠️ I could not change that post. I need the right to edit messages there.")
    jobs.own_posts[(chat, post_id)] = asyncio.get_running_loop().time()
    await ui.send(bot, message.chat.id, ui.head("✅ File replaced") + ui.kv([
        ("Old", esc(cut(post.document.file_name or "file", 60))),
        ("New", esc(cut(label, 60)))]),
        ui.kb([ui.btn("Open the post", url=jobs.post_link(channel, post_id), icon="🔗")]))


@command("refresh", about="Reply to a file to have it made again next time", section="Reading")
async def refresh(bot, message, _):
    reply = message.reply_to_message
    if reply is None or reply.document is None:
        return await _usage(bot, message, "Reply to a file I sent with <code>/refresh</code>. "
                                          "The next download fetches its pages from the site again.")
    count = await db.forget_file(unique_id=reply.document.file_unique_id)
    await _usage(bot, message, "🔄 Done. Download the chapter again to get a fresh file." if count
                 else "This file is not in my memory, so it is made new anyway.")


@command("cbroadcast", about="Reply to a message to post it in all your channels, /cbroadcast 60 deletes it "
                             "after 60 minutes", section="Channels")
async def broadcast(bot, message, text):
    uid, reply = message.from_user.id, message.reply_to_message
    rows = await db.user_channels(uid)
    if not rows:
        return await channels.page(bot, message)
    minutes = parse_minutes(text)
    if reply is None:
        async def answer(bot, post):
            await _post(bot, uid, post, rows, minutes)

        return await ask(bot, message, ui.head("📣 Post to all channels") + ui.note(
            f"Send the message for your {len(rows)} channels." + (f" It is deleted after {minutes} minutes."
                                                                 if minutes else "")), answer)
    await _post(bot, uid, reply, rows, minutes)


def parse_minutes(text: str) -> int:
    value = parse_number(text) if text else None
    return max(0, min(60 * 24 * 60, int(value))) if value else 0


async def _post(bot, uid: int, message, rows: list[dict], minutes: int) -> None:
    status = await ui.send(bot, uid, ui.note(f"📣 Posting to {len(rows)} channels…"))
    done, problems = 0, []
    for row in rows:
        sent = await _copy_to(bot, row["chat_id"], uid, message.id)
        if sent is None:
            problems.append(row["title"])
            continue
        done += 1
        jobs.own_posts[(row["chat_id"], sent)] = asyncio.get_running_loop().time()
        if minutes:
            await db.delete_later(row["chat_id"], [sent], db.now() + minutes * 60)
    text = ui.head("📣 Posted") + ui.kv([
        ("Channels", f"{done} of {len(rows)}"), ("Deleted after", f"{minutes} minutes" if minutes else None),
        ("Not possible in", esc(cut(", ".join(problems), 300)) or None)])
    await ui.edit(bot, status, text, ui.kb([ui.btn("Channels", "ch", "📢")]))


async def _copy_to(bot, chat: int, source: int, message: int) -> int | None:
    try:
        sent = await jobs.calm(bot.copy_message, chat, source, message)
        return sent.id if sent else None
    except RPCError as exc:
        log.info("post to %s: %s", chat, exc)
        return None
