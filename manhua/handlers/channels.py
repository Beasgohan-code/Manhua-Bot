"""The user's channels: adding them, posting manga there, and what happens when rights change."""

from __future__ import annotations

import logging
from collections.abc import Callable

from wzgram.enums import ButtonStyle, ChatMemberStatus, ChatType
from wzgram.errors import RPCError
from wzgram.types import (
    ChatAdministratorRights,
    KeyboardButton,
    KeyboardButtonRequestChat,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)

import config

from .. import db, engine, jobs, ownerlog, prefs, ui, watch
from ..router import BUTTONS, WAITING, Gone, ask, button, command, expect
from ..text import cut, esc
from . import tracks
from .search import load, siblings

log = logging.getLogger("channels")
ADMIN = (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
CANCEL = "Cancel"


def _who(user) -> str | None:
    """A person as one details line: name, <code>id</code> and @username."""
    if user is None:
        return None
    name = esc(" ".join(part for part in (getattr(user, "first_name", None),
                                          getattr(user, "last_name", None)) if part))
    line = f"{name} (<code>{user.id}</code>)" if name else f"<code>{user.id}</code>"
    return line + (f" @{esc(user.username)}" if getattr(user, "username", None) else "")


def _chat_rows(chat, kind: str) -> list:
    return [("Title", esc(chat.title or str(chat.id))),
            ("ID", f"<code>{chat.id}</code>"),
            ("Username", f"@{esc(chat.username)}" if getattr(chat, "username", None) else None),
            ("Type", kind)]


class Refused(Exception):
    """Why a channel cannot be used, in words for the user."""


# ------------------------------------------------------------------ linking a channel
async def link(bot, uid: int, ref) -> dict:
    """Check the bot's and the user's rights in a channel and remember it."""
    try:
        chat = await bot.get_chat(ref)
        me = await bot.get_chat_member(chat.id, "me")
    except (RPCError, ValueError, KeyError) as exc:
        log.info("cannot open %s: %s", ref, exc)
        raise Refused("I cannot see this channel. Add me there as an admin first.") from None
    name = esc(cut(chat.title or str(chat.id), 40))
    if chat.type == ChatType.CHANNEL:
        if me.status not in ADMIN or (me.privileges and not me.privileges.can_post_messages):
            raise Refused(f"I may not post in <b>{name}</b>. Make me an admin with the right to post messages.")
    elif chat.type in (ChatType.SUPERGROUP, ChatType.GROUP, ChatType.FORUM):
        if me.status not in (*ADMIN, ChatMemberStatus.MEMBER):
            raise Refused(f"I am not a member of <b>{name}</b>.")
    else:
        raise Refused("That is not a channel or group.")
    try:
        member = await bot.get_chat_member(chat.id, uid)
    except RPCError:
        member = None
    if member is None or member.status not in ADMIN:
        raise Refused(f"Only admins of <b>{name}</b> can add it here, and you are not one.")
    existed = any(r["chat_id"] == chat.id for r in await db.user_channels(uid))
    await db.add_channel(uid, chat.id, chat.title or "", chat.username or "")
    if not existed:  # first time this chat is linked: full details to the owners
        kind = "channel" if chat.type == ChatType.CHANNEL else "group"
        rights = "admin" if me.status in ADMIN else "member"
        privileges = getattr(me, "privileges", None)
        if privileges is not None:
            rights += " · can post" if privileges.can_post_messages else " · cannot post"
        who = await db.user(uid)
        by = f"{esc(who.get('name') or '')} (<code>{uid}</code>)" if who.get("name") else f"<code>{uid}</code>"
        by += f" @{esc(who['username'])}" if who.get("username") else ""
        await ownerlog.event(bot, f"{'📢' if kind == 'channel' else '👥'} New {kind} linked",
                             [*_chat_rows(chat, kind), ("Bot rights", rights), ("Linked by", by)])
    return {"chat_id": chat.id, "title": chat.title or "", "username": chat.username or ""}


async def ask_channel(bot, uid: int, back: str) -> None:
    """Ask for a channel. Telegram's own chooser also makes the bot an admin there."""
    rights = ChatAdministratorRights(can_post_messages=True, can_edit_messages=True, can_delete_messages=True,
                                     can_invite_users=True)
    group_rights = ChatAdministratorRights(can_delete_messages=True, can_invite_users=True)
    keyboard = ReplyKeyboardMarkup([
        [KeyboardButton("📢 Choose a channel", style=ButtonStyle.PRIMARY, request_chat=KeyboardButtonRequestChat(
            button_id=1, chat_is_channel=True, user_administrator_rights=rights, bot_administrator_rights=rights,
            request_title=True, request_username=True))],
        [KeyboardButton("👥 Choose a group", request_chat=KeyboardButtonRequestChat(
            button_id=2, chat_is_channel=False, user_administrator_rights=group_rights,
            bot_administrator_rights=group_rights, request_title=True, request_username=True))],
        [KeyboardButton(CANCEL, style=ButtonStyle.DANGER)],
    ], resize_keyboard=True, one_time_keyboard=True, placeholder="Channel, @name or ID")

    async def answer(bot, message):
        refs = []
        origin = getattr(message.forward_origin, "chat", None) if message.forward_origin else None
        if message.chat_shared:
            refs = [message.chat_shared.chat.id]
        elif origin is not None:
            refs = [origin.id]
        elif message.text and message.text != CANCEL:
            refs = [ref for ref in map(config.chat_ref, message.text.split()) if ref][:30]
        if not refs and message.text != CANCEL:
            await ui.send(bot, uid, ui.note("⚠️ Choose a channel with the button, or send its @name or ID."))
            return False
        done, problems = [], []
        for ref in refs:
            try:
                done.append(await link(bot, uid, ref))
            except Refused as exc:
                problems.append(str(exc))
        lines = [f"✅ <b>{esc(row['title'])}</b>" for row in done] + [f"⚠️ {text}" for text in problems[:10]]
        await bot.send_message(uid, "\n".join(lines) or "Cancelled.", reply_markup=ReplyKeyboardRemove())
        if refs and not done:
            return await ask_channel(bot, uid, back)
        WAITING.pop(uid, None)
        name, *args = back.split(":")
        await BUTTONS[name].call(bot, message, *args)

    expect(uid, answer, back)
    await bot.send_message(
        uid, "📢 <b>Add a channel</b>\n<blockquote>Press the blue button and choose it. Telegram makes me an admin "
             "there in the same step.\n\nYou can also forward a post from it, or send names and IDs, several at "
             "once: <code>@name -1001234567890</code></blockquote>", reply_markup=keyboard)


@button("ca")
async def add(bot, query, *back):
    await ui.toast(query)
    await ask_channel(bot, query.from_user.id, ":".join(back) or "ch")


async def choose(bot, target, text: str, make: Callable[[int], str], here: str, back: str, extra=(),
                 now: int | None = None) -> None:
    """A list of the user's channels to pick one from."""
    rows = await db.user_channels(target.from_user.id)
    buttons = [ui.btn(cut(r["title"] or str(r["chat_id"]), 30), make(r["chat_id"]), "📢",
                      "green" if r["chat_id"] == now else None) for r in rows[:60]]
    if len(rows) > 60:
        text += ui.foot(f"and {len(rows) - 60} more channels not shown — remove unused ones above")
    await ui.show(bot, target, text, ui.kb(*ui.rows(buttons, 2), [ui.btn("Add a channel", f"ca:{here}", "➕", "blue")],
                                           *extra, [ui.btn("Back", back, "🔙")]))


# ------------------------------------------------------------------ pages
@command("channels", "mychannels", about="Your channels", section="Channels")
@button("ch")
async def page(bot, target, *_):
    uid = target.from_user.id
    rows = await db.user_channels(uid)
    choice = await prefs.load(uid)
    if not rows:
        return await ui.show(bot, target, ui.head("📢 Channels") + ui.note(
            "Add a channel and I post new chapters there on my own, with your file names, captions and pictures."),
            ui.kb([ui.btn("Add a channel", "ca:ch", "➕", "blue")], [ui.btn("Home", "home", "🏠")]))
    followed = await db.user_tracks(uid)
    count = {row["chat_id"]: 0 for row in rows}
    for item in followed:
        if item["chat_id"] in count:
            count[item["chat_id"]] += 1
    role = {choice["dump"]: "copies of all files", choice["news"]: "news about uploads"}
    lines = [(f"<b>{esc(cut(r['title'], 40))}</b>", role.get(r["chat_id"]) or f"{count[r['chat_id']]} manga")
             for r in rows[:40]]
    overflow = ui.foot(f"and {len(rows) - 40} more channels not shown — tap one to manage it") if len(rows) > 40 else ""
    await ui.show(bot, target, ui.head("📢 Channels") + ui.table(("Channel", "Used for"), lines) + overflow + ui.note(
        "A channel named after a manga gets its chapters on its own when you download them."
        if choice["auto"] else "Automatic copies are switched off in the settings."), ui.kb(
        *ui.rows([ui.btn(cut(r["title"], 28), f"cx:{r['chat_id']}") for r in rows[:40]], 2),
        [ui.btn("Add a channel", "ca:ch", "➕", "blue"), ui.btn("Post settings", "s:post", "⚙️")],
        [ui.btn("Home", "home", "🏠")]))


async def mine(target, chat) -> dict:
    row = next((r for r in await db.user_channels(target.from_user.id) if str(r["chat_id"]) == str(chat)), None)
    if row is None:
        raise Gone("This channel is no longer in your list.")
    return row


@button("cx")
async def channel_page(bot, query, chat):
    row = await mine(query, chat)
    choice = await prefs.load(query.from_user.id)
    followed = [t for t in await db.chat_tracks(row["chat_id"]) if t["user_id"] == query.from_user.id]
    where = jobs.post_link(row, 1) if not row["username"] else f"https://t.me/{row['username']}"
    members = bio = invite = None
    try:
        full = await bot.get_chat(row["chat_id"])
        members = getattr(full, "members_count", None)
        bio = getattr(full, "bio", None)
        invite = getattr(full, "invite_link", None)
    except RPCError:
        pass
    await ui.show(bot, query, ui.head(f"📢 {esc(row['title']) or row['chat_id']}") + ui.kv([
        ("ID", f"<code>{row['chat_id']}</code>"),
        ("Name", f"@{esc(row['username'])}" if row["username"] else "private"),
        ("Subscribers", f"{members:,}" if isinstance(members, int) else None),
        ("Bio", esc(cut(bio, 120)) if bio else None),
        ("Manga", len(followed)),
        ("Used as", "Update channel" if choice["news"] == row["chat_id"] else
         "Dump channel" if choice["dump"] == row["chat_id"] else None),
    ]), ui.kb(
        [followed and ui.btn("Manga here", f"l:1::{chat}", "🔔", "blue"), ui.btn("Open", url=where, icon="🔗")],
        [invite and ui.btn("Copy invite link", copy_text=invite, icon="🔗")],
        [ui.btn("Remove", f"cr:{chat}", "🗑", "red"), ui.btn("Back", "ch", "🔙")]))


@button("cr")
async def remove(bot, query, chat, sure=""):
    row = await mine(query, chat)
    uid = query.from_user.id
    followed = [t for t in await db.chat_tracks(row["chat_id"]) if t["user_id"] == uid]
    if not sure:
        return await ui.show(bot, query, ui.head(f"🗑 Remove {esc(row['title'])}?") + ui.note(
            f"I stop posting there, and {len(followed)} followed manga of this channel are deleted. "
            "The channel itself and its posts stay."),
            ui.kb([ui.btn("Remove", f"cr:{chat}:1", "🗑", "red"), ui.btn("Keep it", f"cx:{chat}", "🔙")]))
    for item in followed:
        await tracks.forget(item)
    await unlink(uid, row["chat_id"])
    await ui.toast(query, "Removed")
    await page(bot, query)


async def unlink(uid: int, chat: int) -> None:
    await db.del_channel(uid, chat)
    current = await prefs.load(uid)
    for key in ("dump", "news"):
        if current[key] == chat:
            await db.set_setting(uid, key, None)


# ------------------------------------------------------------------ posting a manga to a channel
@button("p")
async def pick_channel(bot, target, mid):
    manga = await load(mid)
    await choose(bot, target, ui.head(f"📢 {esc(cut(manga.title, 100))}") + ui.note(
        "In which channel should new chapters be posted?"), lambda chat: f"pc:{mid}:{chat}", f"p:{mid}", f"m:{mid}")


@button("pc")
async def pick_start(bot, query, mid, chat):
    row, manga = await mine(query, chat), await load(mid)
    known = await db.find_track(query.from_user.id, row["chat_id"], manga.site, manga.url)
    if known:
        return await tracks.track_page(bot, query, known["id"], "This manga is posted there already.")
    _, chapters = await engine.details(manga)
    if not chapters:
        return await ui.show(bot, query, ui.head(f"📢 {esc(cut(manga.title, 80))}") + ui.note(
            f"{esc(row['title'])} cannot take this manga yet: {esc(engine.site_name(manga.site))} "
            "lists no chapters for it right now. Try again later, or pick another site on the manga page."),
            ui.kb([ui.btn("Open site", url=engine.site_url(manga), icon="🔗"),
                   ui.btn("Back", f"m:{mid}", "🔙")]))
    count = len({c.ident for c in chapters})
    await ui.show(bot, query, ui.head(f"📢 {esc(cut(manga.title, 80))}") + ui.kv([
        ("Channel", esc(row["title"])), ("Chapters so far", count), ("Newest", esc(cut(chapters[0].title, 60)))])
        + ui.note("Where should I start?"), ui.kb(
        [ui.btn("Only new chapters", f"ps:{mid}:{chat}:new", "🆕", "green")],
        [ui.btn(f"All {count}, from the first", f"ps:{mid}:{chat}:all", "📚"),
         ui.btn("From a number", f"ps:{mid}:{chat}:ask", "🔢")],
        [ui.btn("Back", f"p:{mid}", "🔙")]))


@button("ps")
async def begin(bot, query, mid, chat, start):
    row, manga = await mine(query, chat), await load(mid)
    uid = query.from_user.id
    others = (await siblings(uid, manga))[:4]

    async def go(target, value: float | None) -> None:
        full, chapters = await engine.details(manga)
        track, _ = await watch.follow(uid, row["chat_id"], full, chapters, value, others, bot=bot)
        found = (await watch.check([track])).get(track["id"], 0)
        note = "✅ Done. New chapters are posted on their own." if value is None else f"✅ Done. {tracks.result(found)}"
        if others:
            note += f" If the site fails, I use {esc(', '.join(engine.SITES[m.site].name for m in others))}."
        await tracks.track_page(bot, target, track["id"], note)

    if start != "ask":
        await ui.toast(query, "One moment…")
        return await go(query, None if start == "new" else 0)

    async def answer(bot, message):
        try:
            value = float((message.text or "").strip().replace(",", "."))
        except ValueError:
            await ui.send(bot, uid, ui.note("⚠️ Please send a number, for example <code>45</code>."))
            return False
        await go(message, max(value, 0.001))

    await ask(bot, query, ui.head("🔢 First chapter") + ui.note(
        "Send the number of the first chapter to post. Everything after it follows."), answer, f"pc:{mid}:{chat}")


# ------------------------------------------------------------------ rights that change
async def on_member(bot, update) -> None:
    """Someone was made an admin somewhere, or lost it. Channels follow that at once."""
    new, old = update.new_chat_member, update.old_chat_member
    user = (new or old).user if (new or old) else None
    chat = update.chat
    if user is None or chat.type == ChatType.PRIVATE:
        return
    is_admin = new is not None and new.status in ADMIN
    was_admin = old is not None and old.status in ADMIN
    inside = (ChatMemberStatus.MEMBER, *ADMIN, ChatMemberStatus.RESTRICTED)
    joined = new is not None and new.status in inside and (old is None or old.status not in inside)
    left = old is not None and old.status in inside and (new is None or new.status not in inside)
    try:
        if user.id == bot.me.id:
            if joined or left:
                kind = "channel" if chat.type == ChatType.CHANNEL else "group"
                status = new if joined else old
                await ownerlog.event(
                    bot, f"{'🚪 Bot removed from' if left else '📢 Bot added to'} {kind}",
                    [*_chat_rows(chat, kind),
                     ("Bot status", str(getattr(status, "status", status)).split(".")[-1].lower()),
                     (("Removed by" if left else "Added by"), _who(update.from_user))])
            if is_admin and not was_admin and chat.type == ChatType.CHANNEL and update.from_user:
                await _welcome(bot, update.from_user.id, chat)
            elif not is_admin and chat.type == ChatType.CHANNEL and was_admin:
                await ownerlog.event(bot, "⚠️ Bot lost admin rights",
                                     [*_chat_rows(chat, "channel"),
                                      ("Removed by", _who(update.from_user))])
                await _thrown_out(bot, chat)
        elif was_admin and not is_admin:
            await _lost_rights(bot, user.id, chat)
    except RPCError as exc:
        log.info("rights in %s: %s", chat.id, exc)


async def _welcome(bot, uid: int, chat) -> None:
    if uid in WAITING or not (await db.user(uid))["joined"]:
        return  # the chooser reports the channel itself, and strangers cannot be written to
    try:
        await link(bot, uid, chat.id)
    except Refused:
        return
    await ui.send(bot, uid, ui.head(f"📢 {esc(chat.title)} is ready") + ui.note(
        "I can post there now. Open a manga and press <b>Post to a channel</b>."),
        ui.kb([ui.btn("Channels", "ch", "📢"), ui.btn("Search", "find", "🔍", "blue")]))


async def _thrown_out(bot, chat) -> None:
    told: list[int] = []
    for row in await db.chat_tracks(chat.id):
        await db.set_track(row["id"], paused=True, error="the bot may not post there")
        if row["user_id"] not in told:
            told.append(row["user_id"])
    await jobs.cancel(*[t for t in jobs.waiting if t.chat == chat.id])
    for uid in told:
        await ui.send(bot, uid, ui.head(f"⚠️ {esc(chat.title)}") + ui.note(
            "I am no longer an admin there, so its manga are paused. Make me an admin again and press "
            "<b>Continue</b> on them."), ui.kb([ui.btn("Manga there", f"l:1::{chat.id}", "🔔")]))


async def _lost_rights(bot, uid: int, chat) -> None:
    """A user who is no admin any more must not post there through the bot."""
    if not any(r["chat_id"] == chat.id for r in await db.user_channels(uid)):
        return
    for row in await db.chat_tracks(chat.id):
        if row["user_id"] == uid:
            await tracks.forget(row)
    await unlink(uid, chat.id)
    await ui.send(bot, uid, ui.note(
        f"📢 You are no longer an admin of <b>{esc(chat.title)}</b>, so I removed it from your channels."))
