"""What a user can set, and who may do what."""

from __future__ import annotations

import asyncio
import secrets
import time
from typing import Any
from urllib.parse import quote

import config

from . import db

DEFAULTS: dict[str, Any] = {
    # files
    "format": "pdf",  # pdf, cbz, both
    "quality": 0,  # 0 = as on the site; otherwise a JPEG quality (95, 85, 70, ...)
    "merge": 1,  # chapters per file
    "name": "",
    "caption": "",
    "pad": 0,  # 3: chapter 7 becomes 007
    "name_len": 0,
    "password": "",
    "thumb": "cover",  # cover, first, last, own, none
    "page_link": "",  # link on the first and last page
    "mark": False,
    "mark_text": "",       # text watermark stamped on every page (drawn over the logo mark)
    "mark_pos": "bottom-right",  # MARK_POS below
    "mark_opacity": 50,    # percent, for the text watermark
    "autodel": 0,          # seconds after which sent episode files vanish from this chat (0 = keep)
    # searching and following
    "langs": ["en"],
    "adult": False,
    "anime_scope": "all",  # all sources | mine (the picked subset below)
    "anime_sites": [],     # your picked anime source keys for scope=mine
    "anime_last_site": "",  # last single site searched (quick re-pick)
    "watch": True,
    "every": 0,  # minutes between checks, 0 = as often as the bot checks
    "classic": False,  # simple messages for old Telegram apps
    # channels
    "dump": None,
    "auto": True,
    "listen": True,
    "sticker": None,
    "before": None,
    "after": None,
    "promos": [],
    "promo_clean": True,  # True = delete all old promos; False = keep them; 1..10 = delete that many
    # update channel
    "news": None,
    "news_text": "",
    "news_buttons": "",
    "news_sticker": None,
}
FORMATS = {"pdf": "PDF", "cbz": "CBZ", "both": "PDF + CBZ", "telegraph": "Telegraph"}
QUALITY = {0: "Original", 95: "95%", 90: "90%", 85: "High (85%)", 80: "80%", 70: "Medium (70%)", 60: "60%",
           50: "Small (50%)", 40: "40%", 25: "Tiny (25%)"}


def quality_name(value: Any) -> str:
    """A quality's name, also for values picked in older versions."""
    return QUALITY.get(value, "Original" if not value else f"{value}%")
THUMBS = {"cover": "Manga cover", "first": "First page", "last": "Last page", "own": "My picture", "none": "None"}
PICTURES = {"first": "First page", "last": "Last page", "thumb": "Preview", "mark": "Watermark"}
MARK_POS = ("bottom-right", "bottom-left", "top-right", "top-left", "center")


async def load(uid: int, extra: dict | None = None) -> dict[str, Any]:
    return {**DEFAULTS, **await db.settings(uid), **(extra or {})}


def pic_key(uid: int, name: str) -> str:
    return f"{uid}:{name}"


# ------------------------------------------------------------------ who is who
def is_owner(uid: int) -> bool:
    return uid in config.OWNERS


async def is_admin(uid: int) -> bool:
    return is_owner(uid) or uid in config.ADMINS or bool((await db.user(uid))["admin"])


async def is_premium(uid: int) -> bool:
    until = (await db.user(uid))["premium_until"]
    return until == -1 or until > db.now() or await is_admin(uid)


async def check_every(uid: int, wanted: int = 0) -> int:
    """Seconds between two checks for new chapters."""
    return max(config.CHECK_MINUTES, wanted or (await load(uid))["every"]) * 60


# ------------------------------------------------------------------ joining channels first
_member: dict[tuple[int, Any], float] = {}
_links: dict[Any, tuple[str, str]] = {}


async def not_joined(bot, uid: int) -> list[tuple[str, str]]:
    """(name, link) of the channels a user still has to join."""
    from wzgram.enums import ChatMemberStatus as Status
    from wzgram.errors import RPCError, UserNotParticipant

    out = []
    for label, chat in config.FSUB:
        if _member.get((uid, chat), 0) > time.monotonic():
            continue
        try:
            member = await bot.get_chat_member(chat, uid)
            if member.status in (Status.LEFT, Status.BANNED) or (
                    member.status == Status.RESTRICTED and member.is_member is False):
                raise UserNotParticipant
            if len(_member) > 20000:
                _member.clear()
            _member[(uid, chat)] = time.monotonic() + 600
        except UserNotParticipant:
            if chat not in _links:
                try:
                    if label and isinstance(chat, str):  # the label is the name, the ref is the link
                        _links[chat] = (label, f"https://t.me/{chat}")
                    else:
                        info = await bot.get_chat(chat)
                        link = f"https://t.me/{info.username}" if info.username else (
                            info.invite_link or (await bot.create_chat_invite_link(chat)).invite_link)
                        _links[chat] = (label or info.title or "Channel", link)
                except RPCError:
                    continue  # the bot is not an admin there: do not lock everybody out
            out.append(_links[chat])
        except RPCError:
            continue
    return out


# ------------------------------------------------------------------ link shortener
_pending: dict[int, tuple[str, float, str]] = {}
WAIT = 40  # a real visit to the shortener takes longer than this


async def needs_token(uid: int) -> bool:
    return bool(config.SHORTENER) and (await db.user(uid))["token_until"] < db.now() and not await is_premium(uid)


async def token_link(bot, uid: int) -> str:
    """The short link that unlocks downloads, the same one until it is used."""
    from .files import session

    if uid in _pending:
        return _pending[uid][2]
    token = secrets.token_urlsafe(9)
    target = f"https://t.me/{bot.me.username}?start=token_{token}"
    address = config.SHORTENER.replace("{}", quote(target, safe=""))
    link = ""
    try:
        answer = await asyncio.wait_for(session().get(address), 20)
        text = answer.text.strip()
        if text.startswith("http"):
            link = text.split()[0]
        else:
            data = answer.json()
            link = next((str(data[k]) for k in ("shortenedUrl", "shortened_url", "short_url", "shorturl", "url", "link")
                         if str(data.get(k, "")).startswith("http")), "")
    except Exception as exc:  # the shortener is down: nobody should be locked out for that
        db.log.warning("shortener failed: %r", exc)
    if not link:
        return ""
    _pending[uid] = (token, time.time(), link)
    return link


async def use_token(uid: int, token: str) -> str:
    """'ok', 'fast' (came back too quickly) or 'bad'."""
    known = _pending.get(uid)
    if not known or not secrets.compare_digest(known[0], token):
        return "bad"
    if time.time() - known[1] < WAIT:
        return "fast"
    del _pending[uid]
    await db.set_user(uid, token_until=db.now() + config.TOKEN_HOURS * 3600)
    return "ok"
