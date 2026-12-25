"""How the bot looks: premium emojis, coloured buttons and rich messages.

Rich messages are built with richgram and sent through wzgram. Every message also has a
simple version, which is used when Telegram or the user's app cannot show the rich one.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import time
from collections.abc import Callable, Iterable, Sequence
from contextvars import ContextVar
from html import escape as html_escape
from pathlib import Path
from typing import Any, Union

from wzgram.enums import ButtonStyle, ChatType, ParseMode
from wzgram.errors import MessageNotModified, RPCError
from wzgram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    WebAppInfo,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    InputRichMessage,
    InputRichMessageMedia,
    LinkPreviewOptions,
    Message,
)

import config
from richgram import (
    RichDraft,
    add_html_hook,
    rich_button,
    rich_caption,
    rich_details,
    rich_edit,
    rich_footer,
    rich_heading,
    rich_note,
    rich_send,
    rich_table,
)

from . import db
from .text import esc

log = logging.getLogger("ui")

__all__ = [
    "bar", "btn", "channel_url", "copy_field", "details", "edit", "emoji", "esc", "foot", "head", "kb", "kv", "note",
    "pager", "rows", "send", "show", "table", "toast",
]

problem: ContextVar[Exception | None] = ContextVar("problem", default=None)


# ------------------------------------------------------------------ premium emojis
class Emoji:
    """Which plain emoji is shown as which premium one."""

    def __init__(self) -> None:
        path = config.ROOT / "assets" / "emoji.json"
        self.stock: dict[str, str] = json.loads(path.read_text(encoding="utf-8"))
        self.ids: dict[str, str] = {}
        self.names: dict[str, str] = {}
        self.pattern: re.Pattern | None = None
        self.on = config.PREMIUM_EMOJI
        self.refusals = 0
        self.use(self.stock)

    def use(self, ids: dict[str, str]) -> None:
        self.ids = {key.replace("\ufe0f", ""): str(value) for key, value in ids.items()}
        self.names = {}
        for key, value in self.ids.items():
            self.names.setdefault(value, key)
        keys = sorted(self.ids, key=len, reverse=True)
        # Optional variation selectors between codepoints too: real text writes
        # sequences like ❤️‍🔥 with the selector inside, not only at the end.
        alternatives = "|".join("\\ufe0f?".join(re.escape(char) for char in key) + "\\ufe0f?"
                                 for key in keys)
        self.pattern = re.compile(f"(?:{alternatives})") if keys else None

    def load(self) -> None:
        """Stock emojis plus the ones the owner set with /emoji."""
        self.use({**self.stock, **(db.get("emoji") or {})})
        self.on = config.PREMIUM_EMOJI and db.get("premium_emoji", True)

    async def verify(self, bot) -> list[str]:
        """Ask Telegram which IDs exist and stop using the others. Returns the unknown ones."""
        ids = list(self.names)
        batches = [ids[i:i + 200] for i in range(0, len(ids), 200)]
        known = set()
        for stickers in await asyncio.gather(*(bot.get_custom_emoji_stickers(b) for b in batches)):
            for sticker in stickers:
                known.add(str(getattr(sticker, "custom_emoji_id", "") or ""))
        lost = [key for key, value in self.ids.items() if value not in known]
        if known and lost:
            self.use({key: value for key, value in self.ids.items() if value in known})
        return lost if known else []

    def id(self, char: str) -> str | None:
        return self.ids.get(char.replace("\ufe0f", "")) if self.on else None

    def refused(self, exc: Exception) -> None:
        self.refusals += 1
        log.warning("Telegram refused premium emojis (%s), sent the message without them", exc)
        if self.refusals >= 3 and self.on:
            self.on = False
            log.warning("premium emojis are off until the next start")


emoji = Emoji()
_KEEP = re.compile(r"(<(code|pre|tg-emoji|emoji|title)\b.*?</\2>|<[^>]+>)", re.DOTALL | re.IGNORECASE)
_TAG = re.compile(r"<(?:tg-)?emoji\b[^>]*>(.*?)</(?:tg-)?emoji>", re.DOTALL | re.IGNORECASE)


@add_html_hook
def premium(html: str) -> str:
    """Swap plain emojis for premium ones, outside of tags and code."""
    if not emoji.on or emoji.pattern is None:
        return html
    left = 90  # Telegram shows at most 100 in a message

    def swap(match: re.Match) -> str:
        nonlocal left
        if left <= 0:
            return match.group(0)
        found = emoji.ids.get(match.group(0).replace(chr(0xfe0f), ""))
        if found is None:
            return match.group(0)
        left -= 1
        return f'<tg-emoji emoji-id="{found}">{match.group(0)}</tg-emoji>'

    out, last = [], 0
    for found in _KEEP.finditer(html):
        out += (emoji.pattern.sub(swap, html[last:found.start()]), found.group(0))
        last = found.end()
    out.append(emoji.pattern.sub(swap, html[last:]))
    return "".join(out)


def without_premium(kwargs: dict[str, Any]) -> dict[str, Any] | None:
    """The same message with plain emojis, or None when it has no premium ones."""
    out = dict(kwargs)
    changed = False
    for key in ("text", "caption"):
        value = out.get(key)
        if isinstance(value, str) and _TAG.search(value):
            out[key], changed = _TAG.sub(r"\1", value), True
    rich = out.get("rich_text") or out.get("rich_message")
    if isinstance(rich, InputRichMessage) and rich.html and _TAG.search(rich.html):
        rich = copy.copy(rich)
        rich.html = _TAG.sub(r"\1", rich.html)
        out["rich_text" if "rich_text" in out else "rich_message"], changed = rich, True
    markup = out.get("reply_markup")
    if isinstance(markup, InlineKeyboardMarkup):
        grid = []
        for row in markup.inline_keyboard:
            line = []
            for button in row:
                if button.icon_custom_emoji_id:
                    button, plain_id = copy.copy(button), str(button.icon_custom_emoji_id)
                    button.text = f"{emoji.names.get(plain_id, '')} {button.text}".strip()
                    button.icon_custom_emoji_id = None
                    changed = True
                line.append(button)
            grid.append(line)
        out["reply_markup"] = InlineKeyboardMarkup(grid)
    return out if changed else None


# ------------------------------------------------------------------ buttons
STYLES = {
    "blue": ButtonStyle.PRIMARY, "green": ButtonStyle.SUCCESS, "red": ButtonStyle.DANGER, None: ButtonStyle.DEFAULT,
}


def _leading_emoji(text: str) -> tuple[str, str] | None:
    """(emoji, rest) when a button label starts with a premium-mappable emoji.

    Button labels never went through the message-text premium swap, so an
    emoji baked into the label (``btn("🔥 Download")``) stayed plain while
    the ``icon=`` form rendered premium. Promoting the leading emoji to the
    button icon makes both spellings render the same premium glyph."""
    if not emoji.on or emoji.pattern is None:
        return None
    m = emoji.pattern.match(text)
    if not m:
        return None
    char = m.group(0)
    if emoji.id(char) is None:
        return None
    rest = text[m.end():].lstrip()
    return (char, rest) if rest else None


def btn(text: str, data: str | None = None, icon: str = "", color: str | None = None,
        url: str | None = None, copy_text: str | None = None, web_app: str | None = None) -> InlineKeyboardButton:
    """A button. ``icon`` is an emoji, shown as a premium icon where that is possible;
    a leading emoji in ``text`` is promoted to the icon the same way."""
    custom = emoji.id(icon) if icon else None
    if icon and not custom:
        text = f"{icon} {text}".strip()
    if not custom and not icon and text:
        lead = _leading_emoji(text)
        if lead:
            lead_char, text = lead
            custom = emoji.id(lead_char)
    if data and len(data.encode()) > 64:
        raise ValueError(f"button data is too long: {data}")
    return InlineKeyboardButton(
        text, callback_data=data, url=url, copy_text=copy_text,
        web_app=WebAppInfo(url=web_app) if web_app else None,
        icon_custom_emoji_id=custom, style=STYLES[color],
    )


def kb(*lines: Iterable) -> InlineKeyboardMarkup | None:
    """Rows of buttons. Empty places and empty rows are left out."""
    grid = [[b for b in line if b] for line in lines if line]
    grid = [line for line in grid if line]
    return InlineKeyboardMarkup(grid) if grid else None


def rows(buttons: Sequence, per_row: int) -> list[list]:
    return [list(buttons[i:i + per_row]) for i in range(0, len(buttons), per_row)]


def channel_url(ref: Any) -> str | None:
    """Public t.me link for a channel username/ref, or None when there is nothing to link to."""
    if not isinstance(ref, str) or not ref.strip():
        return None
    ref = ref.strip()
    if ref.startswith("http"):
        return ref.rstrip("/")
    return f"https://t.me/{ref.lstrip('@').rstrip('/')}"


def pager(page: int, pages: int, make: Callable[[int], str]) -> list:
    """``« 3 / 12 »``. The middle button jumps through long lists."""
    if pages < 2:
        return []
    return [
        btn("‹", make((page - 2) % pages + 1)),
        btn(f"{page} / {pages}", make(min(pages, page + 10) if pages > 12 and page < pages else 1)),
        btn("›", make(page % pages + 1)),
    ]


# ------------------------------------------------------------------ building blocks
def head(text: str, level: int = 3) -> str:
    return rich_heading(text, level)


def table(headers: Sequence | None, lines: Iterable[Sequence]) -> str:
    """richgram writes ``border="1"``, which Telegram does not know. Its own words are these."""
    return rich_table(headers, lines).replace('<table border="1">', "<table bordered striped>", 1)


def kv(pairs: Iterable) -> str:
    return table(None, [(f"<b>{name}</b>", value) for name, value in pairs if value is not None])


def note(text: str, folded: bool = False) -> str:
    return rich_note(text, folded)


def details(title: str, body: str, opened: bool = False) -> str:
    return rich_details(title, body, opened)


def foot(text: str) -> str:
    return rich_footer(text)


def copy_field(text: str) -> str:
    """A small button inside the text that copies ``text``."""
    return f'<tg-button type="copy_text" style="link" text="{html_escape(text, quote=True)}">{esc(text)}</tg-button>'


def inline(text: str, data: str, color: str = "link") -> str:
    """A button inside the text, for lists."""
    return rich_button(text, callback_data=data, style=color)


def bar(done: float, total: float, size: int = 12) -> str:
    share = 0 if not total else max(0.0, min(1.0, done / total))
    full = round(share * size)
    return "▰" * full + "▱" * (size - full) + f" {share * 100:.0f}%"


# ------------------------------------------------------------------ sending
Target = Union[Message, CallbackQuery]
_PIC = '<img src="tg://photo?id=pic"/>'


def usable_picture(picture: Union[str, Path, None]) -> bool:
    """A picture that can be shown: a web address, or a file that exists."""
    if not picture:
        return False
    text = str(picture)
    return text.startswith(("http://", "https://")) or Path(text).exists()


_PIC_IDS: dict[str, str] = {}  # picture -> Telegram file_id, so it is uploaded only once


def _pic_key(picture) -> str:
    try:
        return f"{picture}:{Path(picture).stat().st_mtime_ns}"
    except (OSError, ValueError):
        return str(picture)


def _photo_id(message) -> str | None:
    """The file_id of the photo a sent message carries, if we can see it."""
    try:
        photo = getattr(message, "photo", None)
        return str(photo[-1].file_id) if photo else None
    except Exception:
        return None


def _media(picture: Union[str, Path, None]) -> list | None:
    if not picture:
        return None
    return [InputRichMessageMedia(id="pic", media=InputMediaPhoto(_PIC_IDS.get(_pic_key(picture)) or str(picture)))]


_CLASSIC: dict[int, tuple[bool, float]] = {}


async def _classic(chat) -> bool:
    """Classic (non-rich) messages are a per-user setting; channels and names have no settings.

    Asked on every send, so answers are cached for a few seconds.
    """
    if not isinstance(chat, int) or chat <= 0:
        return False
    moment = time.monotonic()
    hit = _CLASSIC.get(chat)
    if hit and moment - hit[1] < 15:
        return hit[0]
    value = bool((await db.settings(chat)).get("classic"))
    if len(_CLASSIC) > 5000:
        _CLASSIC.clear()
    _CLASSIC[chat] = (value, moment)
    return value


def _preview(url: str | None) -> LinkPreviewOptions:
    if not url:
        return LinkPreviewOptions(is_disabled=True)
    return LinkPreviewOptions(url=url, show_above_text=True, prefer_large_media=True)


async def send(bot, chat: int, html: str, markup=None, picture=None, link: str | None = None,
               effect: int | None = None, reply_to: int | None = None) -> Message | None:
    """Send a rich message. Raises what Telegram answered when even the simple version fails."""
    if await _classic(chat):
        return await bot.send_message(chat, rich_caption(html), parse_mode=ParseMode.HTML,
                                      reply_markup=markup, link_preview_options=_preview(link))
    problem.set(None)
    sent = None
    if picture:
        sent = await _rich_only(bot, chat, _PIC + html, markup, picture, effect)
    if sent is None:
        sent = await rich_send(bot, chat, html, reply_markup=markup, effect_id=effect, reply_to_message_id=reply_to)
    if sent is None and problem.get() is not None:
        raise problem.get()
    return sent


async def _rich_only(bot, chat: int, html: str, markup, picture, effect) -> Message | None:
    """The version with a picture; when that fails the caller sends the one without."""
    from richgram.rich_ui import _input_rich

    try:
        sent = await bot.send_rich_message(chat_id=chat, rich_text=_input_rich(html, media=_media(picture)),
                                           reply_markup=markup, effect_id=effect)
    except (RPCError, OSError, ValueError) as exc:
        log.info("could not send the picture: %s", exc)
        return None
    if picture:  # remember the uploaded copy: the next showing costs no upload
        pid = _photo_id(sent)
        if pid:
            while len(_PIC_IDS) >= 1000:  # bounded: evict oldest, never grow forever
                _PIC_IDS.pop(next(iter(_PIC_IDS)))
            _PIC_IDS[_pic_key(picture)] = pid
    return sent


async def edit(bot, message: Message, html: str, markup=None, picture=None,
               link: str | None = None) -> Message | None:
    """Change a message the bot sent. Nothing happens when it already looks like this."""
    chat = message.chat.id
    problem.set(None)
    if await _classic(chat):
        try:
            return await bot.edit_message_text(
                chat, message.id, rich_caption(html), parse_mode=ParseMode.HTML,
                reply_markup=markup, link_preview_options=_preview(link))
        except MessageNotModified:
            return message
    done = None
    if picture:
        done = await _edit_picture(bot, message, _PIC + html, markup, picture)
    if done is None:
        done = await rich_edit(bot, html, chat_id=chat, message_id=message.id, reply_markup=markup)
    if done is None and problem.get() is not None and not isinstance(problem.get(), MessageNotModified):
        raise problem.get()
    return done or message


async def _edit_picture(bot, message: Message, html: str, markup, picture) -> Message | None:
    from richgram.rich_ui import _input_rich

    try:
        return await bot.edit_message_text(
            message.chat.id, message.id, rich_text=_input_rich(html, media=_media(picture)), reply_markup=markup)
    except MessageNotModified:
        return message
    except (RPCError, OSError, ValueError) as exc:
        log.info("could not show the picture: %s", exc)
        return None


async def show(bot, target: Target, html: str, markup=None, picture=None,
               link: str | None = None) -> Message | None:
    """Answer a command with a new message, or a button by changing its message."""
    if isinstance(target, CallbackQuery) or hasattr(target, "data"):
        if target.message is not None:
            try:
                return await edit(bot, target.message, html, markup, picture, link)
            except RPCError as exc:  # too old, deleted, or a file that has no text to change
                log.debug("edit failed, sending instead: %s", exc)
            return await send(bot, target.message.chat.id, html, markup, picture, link)
        return await send(bot, target.from_user.id, html, markup, picture, link)
    return await send(bot, target.chat.id, html, markup, picture, link)


class Live:
    """A message that changes while the bot works on it.

    In private chats it is a streamed draft with a stop button (new in the Bot API); where
    drafts do not work it is a normal message that gets edited.
    """

    open: dict[int, Live] = {}

    def __init__(self, bot, chat: int, message: Message | None = None):
        self.bot, self.chat, self.message = bot, chat, message
        self.stopped = False
        self.draft: RichDraft | None = None
        self.last = 0.0

    async def start(self, html: str) -> None:
        if self.chat > 0 and self.message is None and not await _classic(self.chat):
            self.draft = RichDraft(self.bot, self.chat, can_stop=True)
            Live.open[self.draft.draft_id] = self
        await self.update(html, now=True)

    async def update(self, html: str, now: bool = False) -> None:
        if not now and time.monotonic() - self.last < 1.3:
            return
        self.last = time.monotonic()
        if self.draft is not None:
            if await self.draft.update(html):
                return
            Live.open.pop(self.draft.draft_id, None)
            self.draft = None
        html = re.sub(r"<(/?)tg-thinking>", r"<\1i>", html)  # only drafts may think
        if self.message is None:
            self.message = await send(self.bot, self.chat, html)
        else:
            await edit(self.bot, self.message, html)

    async def finish(self, html: str, markup=None, picture=None, link: str | None = None) -> Message | None:
        self.close()
        if self.message is not None:
            return await edit(self.bot, self.message, html, markup, picture, link)
        return await send(self.bot, self.chat, html, markup, picture, link)

    def close(self) -> None:
        if self.draft is not None:
            Live.open.pop(self.draft.draft_id, None)
            self.draft.discard()
            self.draft = None


async def typing(bot, chat: int, action: str = "typing") -> None:
    """Best-effort chat action (typing/uploading…) so long operations feel alive.
    Silent no-op on clients without send_chat_action or when Telegram refuses."""
    fn = getattr(bot, "send_chat_action", None)
    if fn is None:
        return
    try:
        await fn(chat, action)
    except Exception:
        pass


async def toast(query: CallbackQuery, text: str = "", alert: bool = False) -> None:
    """Answer a button press. Old presses cannot be answered any more, which is fine."""
    try:
        await query.answer(text[:200] or None, show_alert=alert)
        query.answered = True
    except (RPCError, AttributeError):
        pass


def is_group(message: Message) -> bool:
    return message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)
