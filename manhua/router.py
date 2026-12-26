"""Where every message and button press arrives, and who may use what."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from wzgram.errors import MessageNotModified, RPCError, UserIsBlocked
from wzgram.types import CallbackQuery, Message

import config

from . import db, ownerlog, prefs, ui
from .engine import SourceError
from .text import esc

log = logging.getLogger("router")
USER, ADMIN, OWNER = 0, 1, 2


@dataclass
class Entry:
    call: Callable[..., Awaitable[Any]]
    level: int = USER
    about: str = ""
    section: str = ""
    everywhere: bool = False  # also in groups
    free: bool = False  # works before joining the channels
    mode: str = ""  # "" = shown in both modes, else "manga"/"anime" (hidden in the other mode's menus)


COMMANDS: dict[str, Entry] = {}
BUTTONS: dict[str, Entry] = {}
MENU: list[tuple[str, Entry]] = []
PLAIN: dict[str, Callable[..., Awaitable[Any]]] = {}  # "text": what a message without a command does
WAITING: dict[int, tuple[Callable, float, str]] = {}


def command(*names: str, about: str = "", level: int = USER, section: str = "", everywhere: bool = False,
            free: bool = False, mode: str = "", button: bool = False):
    """``@command("search", "s")``: the function gets (bot, message, argument text)."""

    def add(call):
        entry = Entry(call, level, about, section, everywhere, free, mode)
        for name in names:
            COMMANDS[name] = entry
        if button:  # also reachable as a callback button (the anime home "Downloads" row)
            BUTTONS[names[0]] = Entry(call, level, free=free)
        if about:
            MENU.append((names[0], entry))
        return call

    return add


def button(name: str, level: int = USER, free: bool = False):
    """``@button("m")`` handles ``m:a:b``: the function gets (bot, query, "a", "b")."""

    def add(call):
        BUTTONS[name] = Entry(call, level, free=free)
        return call

    return add


# ------------------------------------------------------------------ questions
def expect(uid: int, handler: Callable, back: str = "home", minutes: float = 10) -> None:
    """The user's next message goes to ``handler(bot, message)``. If that returns False, it asks again."""
    WAITING[uid] = (handler, time.monotonic() + minutes * 60, back)


async def ask(bot, target, html: str, handler: Callable, back: str = "home", extra=(), uid: int = 0) -> None:
    """Show a question and wait for the answer."""
    uid = uid or target.from_user.id
    expect(uid, handler, back)
    await ui.show(bot, target, html, ui.kb(*extra, [ui.btn("Cancel", f"drop:{back}", "❌")]))


# ------------------------------------------------------------------ gates
async def allowed(uid: int, level: int) -> bool:
    if level == OWNER:
        return prefs.is_owner(uid)
    return level == USER or await prefs.is_admin(uid)


async def gate(bot, target, entry: Entry) -> bool:
    """Whether this user may go on. If not, they are told why."""
    uid = target.from_user.id
    is_button = hasattr(target, "data")
    if not await allowed(uid, entry.level):
        if is_button:
            await ui.toast(target, "This is for the bot's admins.", True)
        return False
    if entry.level or await prefs.is_admin(uid):
        return True
    if config.PRIVATE and not await prefs.is_premium(uid):
        if is_button:
            await ui.toast(target, "This bot is private.", True)
        else:
            await ui.send(bot, uid, config.ADMIN_MODE_TXT)
        return False
    if config.FSUB and not entry.free:
        missing = await prefs.not_joined(bot, uid)
        if missing:
            await join_page(bot, target, missing)
            return False
    return True


async def join_page(bot, target, missing: list[tuple[str, str]]) -> None:
    text = ui.head("🔒 One step first") + ui.note(
        config.FSUB_TEXT or "Join " + ("this channel" if len(missing) == 1 else f"these {len(missing)} channels")
        + " to use the bot, then press the green button.")
    await ui.show(bot, target, text, ui.kb(
        *ui.rows([ui.btn(name[:30], url=link, icon="📢") for name, link in missing], 2),
        [ui.btn("I have joined", "joined", "✅", "green")]))


# ------------------------------------------------------------------ messages
_COMMAND = re.compile(r"^/([A-Za-z0-9_]+)(?:@(\w+))?(?:\s+(.*))?$", re.DOTALL)


def split_command(text: str, username: str) -> tuple[str | None, str]:
    found = _COMMAND.match(text or "")
    if not found or (found.group(2) and found.group(2).lower() != (username or "").lower()):
        return None, ""
    return found.group(1).lower(), (found.group(3) or "").strip()


async def on_message(bot, message: Message) -> None:
    user = message.from_user
    if user is None or user.is_bot or message.outgoing:
        return
    uid, group = user.id, ui.is_group(message)
    if (await db.user(uid))["banned"]:
        return
    text = message.text or message.caption or ""
    name, argument = split_command(text, bot.me.username)
    if not group and await db.seen(uid, _name(user), user.username or ""):
        asyncio.create_task(_newcomer(bot, user))
    try:
        if name:
            WAITING.pop(uid, None)
            entry = COMMANDS.get(name)
            if entry is None or (group and not entry.everywhere):
                if not group:
                    await ui.send(bot, uid, ui.note(f"I don't know /{esc(name)}. Everything I can do is in /help."))
                return
            if await gate(bot, message, entry):
                await entry.call(bot, message, argument)
            return
        if group:
            return
        waiting = WAITING.get(uid)
        if waiting and waiting[1] > time.monotonic():
            if await waiting[0](bot, message) is not False and WAITING.get(uid) is waiting:
                WAITING.pop(uid, None)
            return
        WAITING.pop(uid, None)
        if message.text and await gate(bot, message, Entry(PLAIN["text"])):
            await PLAIN["text"](bot, message, message.text.strip())
    except Exception as exc:
        await _trouble(bot, uid, exc, where=f"/{name}" if name else "message")


def _name(user) -> str:
    return " ".join(part for part in (user.first_name, user.last_name) if part)[:100]


async def _newcomer(bot, user) -> None:
    """A brand-new user: tell the log chat (if set) and DM the owners, full details."""
    rows = [("Name", esc(_name(user))), ("ID", f"<code>{user.id}</code>"),
            ("Username", f"@{esc(user.username)}" if user.username else None)]
    try:
        counts = await db.stats()
        rows.append(("👥 Users total", str(counts.get("users", 0))))
    except Exception:
        pass
    if config.LOG_CHAT:
        try:
            await ui.send(bot, config.LOG_CHAT, ui.head("👤 New user") + ui.kv(rows))
        except RPCError as exc:
            log.info("log chat: %s", exc)
    await ownerlog.event(bot, "👤 New user", rows)


# ------------------------------------------------------------------ buttons
async def on_button(bot, query: CallbackQuery) -> None:
    uid = query.from_user.id
    data = query.data if isinstance(query.data, str) else (query.data or b"").decode("utf-8", "replace")
    name, *args = data.split(":")
    entry = BUTTONS.get(name)
    try:
        if (await db.user(uid))["banned"]:
            return await ui.toast(query, "You cannot use this bot.", True)
        if entry is None:
            return await ui.toast(query, "This button is from an older version. Send /start.", True)
        if await gate(bot, query, entry):
            WAITING.pop(uid, None)
            await ui.toast(query)  # stop the spinner now; handlers can take seconds
            await entry.call(bot, query, *args)
    except Exception as exc:
        await _trouble(bot, uid, exc, query, where=f"button {name}")
    finally:
        if not getattr(query, "answered", False):
            await ui.toast(query)


async def _trouble(bot, uid: int, exc: Exception, query: CallbackQuery | None = None,
                   where: str = "") -> None:
    """Nobody is left without an answer when something breaks."""
    if isinstance(exc, (UserIsBlocked, MessageNotModified)):
        return
    if isinstance(exc, SourceError):
        text = str(exc)[:1].upper() + str(exc)[1:] + "."
    elif isinstance(exc, Gone):
        text = str(exc)
    else:
        log.error("a handler failed", exc_info=exc)
        await ownerlog.error(bot, exc, where=where or "handler")
        text = "Something went wrong. Please try again."
    if query is not None:
        return await ui.toast(query, text, True)
    try:
        await ui.send(bot, uid, ui.note(f"⚠️ {esc(text)}"))
    except RPCError as error:
        log.info("could not answer %s: %s", uid, error)


class Gone(Exception):
    """What a button points to no longer exists. The text is shown to the user."""


# ------------------------------------------------------------------ small buttons used everywhere
@button("noop", free=True)
async def noop(bot, query, *_):
    pass


@button("close", free=True)
async def close(bot, query, *_):
    try:
        await query.message.delete()
    except RPCError:
        pass


@button("drop", free=True)
async def drop(bot, query, *back):
    """Cancel a question and go back to where it was asked."""
    WAITING.pop(query.from_user.id, None)
    name, *args = back or ("home",)
    entry = BUTTONS.get(name)
    if entry and await gate(bot, query, entry):
        await entry.call(bot, query, *args)
