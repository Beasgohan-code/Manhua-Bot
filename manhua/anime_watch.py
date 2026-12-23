"""Auto anime uploader: follows anime series and uploads new episodes automatically."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time

import config
from . import anime, db, ui
from .text import esc

log = logging.getLogger("anime_watch")
_loop: asyncio.Task | None = None
_busy: set[str] = set()


def _key() -> str:
    return "anime_tracks"


async def tracks() -> list[dict]:
    return list(db.get(_key()) or [])


async def save(rows: list[dict]) -> None:
    await db.put(_key(), rows or None)


def _num(value) -> float | None:
    try:
        return float(str(value).replace("Episode", "").strip())
    except (TypeError, ValueError):
        return None


async def follow(uid: int, chat: int, sid: str, title: str, quality: str = "720") -> dict:
    """Follow an anime for a chat; starts from the latest episode available now."""
    info = await anime.series(sid)
    episodes = (info or {}).get("episodes") or []
    nums = [n for n in (_num(e.get("num")) for e in episodes) if n is not None]
    row = {
        "id": secrets.token_hex(4), "uid": int(uid), "chat": int(chat), "sid": sid,
        "title": (info or {}).get("title") or title, "quality": quality or "720",
        "last": max(nums) if nums else 0.0, "created": db.now(), "checked": 0, "error": "",
    }
    rows = [r for r in await tracks() if not (r["uid"] == row["uid"] and r["chat"] == row["chat"] and r["sid"] == sid)]
    rows.append(row)
    await save(rows)
    return row


async def unfollow(uid: int, track_id: str) -> bool:
    rows = await tracks()
    kept = [r for r in rows if not (r["id"] == track_id and r["uid"] == uid)]
    if len(kept) == len(rows):
        return False
    await save(kept)
    return True


async def user_tracks(uid: int) -> list[dict]:
    return [r for r in await tracks() if r["uid"] == uid]


async def news_target():
    value = db.get("anime_news")
    return config.chat_ref(value) if value else None


async def set_news(value: str | None) -> None:
    await db.put("anime_news", value or None)


async def _send(bot, chat: int, path, title: str, ep: str, quality: str) -> bool:
    caption = f"🎬 <b>{esc(title)}</b>\nEpisode {esc(str(ep))} · {esc(quality)}"
    try:
        sender = getattr(bot, "send_video", None)
        if sender is not None:
            await sender(chat, str(path), caption=caption, supports_streaming=True)
        else:
            await bot.send_document(chat, str(path), caption=caption)
        return True
    except Exception as exc:
        log.info("auto anime upload to %s failed: %r", chat, exc)
        return False


async def check(rows: list[dict] | None = None) -> int:
    """Look for new episodes on followed anime and upload them. Returns episodes sent."""
    rows = list(rows if rows is not None else await tracks())
    if not rows or bot_ref is None:
        return 0
    sent = 0
    by_sid: dict[str, list[dict]] = {}
    for row in rows:
        by_sid.setdefault(row["sid"], []).append(row)
    for sid, group in by_sid.items():
        if sid in _busy:
            continue
        _busy.add(sid)
        try:
            info = await anime.series(sid)
            if not info:
                continue
            episodes = info.get("episodes") or []
            for row in group:
                last = float(row.get("last") or 0)
                fresh = [e for e in episodes if (_num(e.get("num")) or 0) > last]
                fresh.sort(key=lambda e: _num(e.get("num")) or 0)
                for ep in fresh:
                    num = str(ep.get("num"))
                    try:
                        path = await anime.download_episode(sid, num, quality=row.get("quality") or "720",
                                                            title=info.get("title") or row.get("title") or "")
                    except Exception as exc:
                        log.info("auto anime %s ep %s failed: %r", sid, num, exc)
                        row["error"] = str(exc)[:200]
                        break
                    ok = await _send(bot_ref, row["chat"], path, info.get("title") or row.get("title") or sid,
                                     num, row.get("quality") or "720")
                    news = await news_target()
                    if ok and news and news != row["chat"]:
                        await _send(bot_ref, news, path, info.get("title") or row.get("title") or sid,
                                    num, row.get("quality") or "720")
                    anime.cleanup(path)
                    if ok:
                        row["last"] = _num(num) or last
                        row["error"] = ""
                        sent += 1
                row["checked"] = db.now()
            # share the updated last episode across users following the same anime? no, per-user last stays.
            await save(rows)
        except Exception as exc:
            log.info("auto anime check %s failed: %r", sid, exc)
        finally:
            _busy.discard(sid)
    return sent


bot_ref = None


async def start(client) -> None:
    """Start the background auto-upload checker."""
    global bot_ref, _loop
    bot_ref = client
    try:
        anime.cleanup_old()
    except Exception:
        pass
    if _loop is None or _loop.done():
        _loop = asyncio.create_task(_run())


async def stop() -> None:
    global _loop
    if _loop is not None:
        _loop.cancel()
        _loop = None


async def _run() -> None:
    await asyncio.sleep(30)
    while True:
        try:
            if await tracks():
                await check()
        except Exception:
            log.exception("auto anime check failed")
        await asyncio.sleep(max(60, config.CHECK_MINUTES * 60))
