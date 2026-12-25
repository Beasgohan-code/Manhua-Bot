"""Auto anime uploader: follows anime series and uploads new episodes automatically."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time

import config
from . import anime, db, ownerlog, ui
from .text import esc

log = logging.getLogger("anime_watch")
_loop: asyncio.Task | None = None
_busy: set[str] = set()


def _key() -> str:
    return "anime_tracks"


async def tracks() -> list[dict]:
    """Stored follows, minus rows too malformed to ever act on."""
    rows = db.get(_key()) or []
    if not isinstance(rows, list):
        return []
    return [r for r in rows if isinstance(r, dict) and r.get("sid")
            and r.get("uid") is not None and r.get("chat") is not None]


async def save(rows: list[dict]) -> None:
    await db.put(_key(), rows or None)


def _num(value) -> float | None:
    try:
        return float(str(value).replace("Episode", "").strip())
    except (TypeError, ValueError):
        return None


def _last_of(row: dict) -> float:
    try:
        return float(row.get("last") or 0)
    except (TypeError, ValueError):
        return 0.0


async def follow(uid: int, chat: int, sid: str, title: str, quality: str = "720",
                 keep_last: bool = False, bot=None) -> dict:
    """Follow an anime for a chat; starts from the latest episode available now.

    With no numeric episodes to baseline from, last stays at -1: the first
    successful check then establishes the baseline instead of treating the
    whole back catalogue as 'new'. keep_last preserves progress when only
    the quality is being changed."""
    info = await anime.series(sid)
    episodes = (info or {}).get("episodes") or []
    nums = [n for n in (_num(e.get("num")) for e in episodes if isinstance(e, dict)) if n is not None]
    baseline = max(nums) if nums else -1.0
    if keep_last:
        existing = next((r for r in await tracks()
                         if r.get("uid") == int(uid) and r.get("chat") == int(chat)
                         and r.get("sid") == sid), None)
        if existing is not None and _last_of(existing) >= 0:
            baseline = _last_of(existing)
    row = {
        "id": secrets.token_hex(4), "uid": int(uid), "chat": int(chat), "sid": sid,
        "title": (info or {}).get("title") or title, "quality": quality or "720",
        "last": baseline, "created": db.now(), "checked": 0, "error": "",
    }
    existed = any(r.get("uid") == int(uid) and r.get("chat") == int(chat) and r.get("sid") == sid
                  for r in await tracks())
    rows = [r for r in await tracks() if not (r["uid"] == row["uid"] and r["chat"] == row["chat"] and r["sid"] == sid)]
    rows.append(row)
    await save(rows)
    if not existed and bot is not None:
        who = await db.user(uid)
        by = f"{esc(who.get('name') or '')} (<code>{uid}</code>)" if who.get("name") else f"<code>{uid}</code>"
        by += f" @{esc(who['username'])}" if who.get("username") else ""
        await ownerlog.event(bot, "🎬 New anime follow", [
            ("Anime", esc(row["title"])),
            ("ID", f"<code>{sid}</code>"),
            ("Quality", esc(quality or "720")),
            ("Posts to", "their DM" if chat == uid else f"<code>{chat}</code>"),
            ("Followed by", by)])
    return row


async def unfollow(uid: int, track_id: str) -> bool:
    rows = await tracks()
    kept = [r for r in rows if not (r["id"] == track_id and r["uid"] == uid)]
    if len(kept) == len(rows):
        return False
    await save(kept)
    return True


async def user_tracks(uid: int) -> list[dict]:
    return [r for r in await tracks() if r.get("uid") == uid]


async def news_target():
    value = db.get("anime_news")
    return config.chat_ref(value) if value else None


async def set_news(value: str | None) -> None:
    await db.put("anime_news", value or None)


_QUALITY_LABELS = {"480": "480p", "720": "720p", "1080": "1080p", "best": "🏆 Original"}


async def _send(bot, chat: int, path, title: str, ep: str, quality: str) -> bool:
    label = _QUALITY_LABELS.get(str(quality or "720").strip().lower(), quality)
    caption = f"🎬 <b>{esc(title)}</b>\nEpisode {esc(str(ep))} · {esc(label)}"
    try:
        await anime.send_episode(bot, chat, path, caption)
        return True
    except Exception as exc:
        log.info("auto anime upload to %s failed: %r", chat, exc)
        return False


async def _save_merged(rows: list[dict]) -> None:
    """Persist check() updates without clobbering follows/unfollows made
    while the (slow) check was running: only rows still tracked are written
    back, newer follows are preserved, stopped ones stay stopped."""
    try:
        current = await tracks()
    except Exception:
        await save(rows)
        return
    by_id = {r.get("id"): r for r in rows}
    await save([by_id.get(r.get("id"), r) for r in current])


MAX_NEW_PER_CHECK = 5  # oldest new episodes uploaded per series per sweep (catch-up stays in order)


async def check(rows: list[dict] | None = None) -> int:
    """Look for new episodes on followed anime and upload them. Returns episodes sent.

    Each new episode is downloaded once per quality and sent to everyone
    following that series (the news channel gets one copy per download,
    not one per follower). A row whose download/upload fails keeps its
    place and retries next sweep; rows are persisted even when a series
    check crashes midway."""
    rows = list(rows if rows is not None else await tracks())
    rows = [r for r in rows if isinstance(r, dict) and r.get("sid")]
    if not rows or bot_ref is None:
        return 0
    sent = 0
    news = await news_target()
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
            episodes = [e for e in (info.get("episodes") or []) if isinstance(e, dict)]
            numbered = sorted((n, str(e.get("num")))
                              for e in episodes if (n := _num(e.get("num"))) is not None)
            # baseline rows (last < 0): start from the newest episode, send nothing now
            for row in group:
                if _last_of(row) < 0:
                    row["last"] = numbered[-1][0] if numbered else 0.0
                    row["error"] = ""
            label_by_num: dict[float, str] = {}
            for n, label in numbered:
                label_by_num.setdefault(n, label)
            due_nums = sorted({n for n, _label in numbered
                               if any(n > _last_of(r) for r in group)})[:MAX_NEW_PER_CHECK]
            blocked: set[int] = set()  # rows that failed this sweep stop advancing
            for num in due_nums:
                due = [r for r in group if id(r) not in blocked and num > _last_of(r)]
                if not due:
                    continue
                num_text = label_by_num.get(num, "%g" % num)
                title = info.get("title") or due[0].get("title") or sid
                by_quality: dict[str, list[dict]] = {}
                for r in due:
                    by_quality.setdefault(str(r.get("quality") or "720"), []).append(r)
                for quality, qrows in by_quality.items():
                    try:
                        path = await anime.download_episode(sid, num_text, quality=quality, title=title)
                    except Exception as exc:
                        log.info("auto anime %s ep %s failed: %r", sid, num_text, exc)
                        for r in qrows:
                            r["error"] = str(exc)[:200]
                            blocked.add(id(r))
                        continue
                    try:
                        # one news copy per download (none if a follower's chat IS the news chat)
                        news_done = any(r.get("chat") == news for r in qrows)
                        for r in qrows:
                            ok = await _send(bot_ref, r["chat"], path, title, num_text, quality)
                            if ok:
                                r["last"] = num
                                r["error"] = ""
                                sent += 1
                                if news and not news_done and news != r.get("chat"):
                                    if await _send(bot_ref, news, path, title, num_text, quality):
                                        news_done = True
                            else:
                                r["error"] = "upload failed — will retry next check"
                                blocked.add(id(r))
                    finally:
                        anime.cleanup(path)
            for row in group:
                row["checked"] = db.now()
        except Exception as exc:
            log.info("auto anime check %s failed: %r", sid, exc)
        finally:
            _busy.discard(sid)
            try:
                await _save_merged(rows)
            except Exception:
                pass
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
