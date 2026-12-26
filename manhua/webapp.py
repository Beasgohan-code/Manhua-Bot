"""Web dashboard + Telegram Mini App API, served by keep_alive on the same PORT.

One process, one port: the stdlib health server in ``keep_alive.py`` delegates
``/app`` and ``/api/*`` here. The bot's asyncio loop runs in the main thread, so
every API call that touches the database or a scraper is bridged onto that loop
with ``run_coroutine_threadsafe`` (see :func:`bind`, called from ``bot.py``).

Auth: Telegram Mini App ``initData`` is HMAC-verified with the bot token, so a
visitor's identity is their real Telegram UID. A signed session token is then
issued. Owners may also log in from a plain browser with UID + ``DASHBOARD_KEY``.
Roles come from the bot's own tables: owner > admin > user.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import sys
import threading
import time
from collections import deque
from types import SimpleNamespace as SN
from urllib.parse import parse_qs, parse_qsl, urlparse

import config

from . import anime, anime_sites, anime_watch, db, engine, jobs, memguard, mode, ownerlog, prefs, sysinfo, ui, watch
from .engine import Manga
from .text import cut, esc, parse_picks
from .webapp_page import PAGE

log = logging.getLogger("webapp")

_loop = None
_bot = None
_started = time.monotonic()


def bind(loop, bot) -> None:
    """Attach the running bot loop + client (called once from bot.py startup)."""
    global _loop, _bot
    _loop, _bot = loop, bot
    install_log_buffer()
    log.info("web dashboard bound to the bot loop")


def _run(coro, timeout: float = 180):
    """Run a coroutine on the bot loop from an HTTP thread and wait for it."""
    if _loop is None:
        raise RuntimeError("webapp is not bound to the bot loop yet")
    return asyncio.run_coroutine_threadsafe(coro, _loop).result(timeout)


def _spawn(coro):
    """Schedule a coroutine on the bot loop without waiting (downloads, checks)."""
    if _loop is None:
        raise RuntimeError("webapp is not bound to the bot loop yet")
    fut = asyncio.run_coroutine_threadsafe(coro, _loop)

    def _done(done) -> None:
        try:
            done.result()
        except Exception:
            log.exception("webapp background job failed")

    fut.add_done_callback(_done)
    return fut


def _owner_error(exc: BaseException, where: str) -> None:
    """Tell the owners about a webapp failure (full details), never raising."""
    if _bot is None or _loop is None:
        return
    try:
        _spawn(ownerlog.error(_bot, exc, where=where))
    except Exception:
        pass


# ------------------------------------------------------------------ live logs
class _LogBuffer(logging.Handler):
    """A small ring buffer of recent log lines for the dashboard's live tail."""

    def __init__(self, cap: int = 800) -> None:
        super().__init__(level=0)
        self.items: deque = deque(maxlen=cap)
        self.seq = 0
        # NOTE: not self.lock — logging.Handler already owns that name (an RLock
        # it holds while calling emit); shadowing it deadlocks the handler.
        self._lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage()
        except Exception:
            return
        with self._lock:
            self.seq += 1
            self.items.append({"seq": self.seq, "ts": round(time.time(), 2),
                               "level": record.levelname, "name": record.name,
                               "msg": msg[:600]})


_LOGBUF = _LogBuffer()


def install_log_buffer() -> None:
    root = logging.getLogger()
    if _LOGBUF not in root.handlers:
        root.addHandler(_LOGBUF)


def log_entries(since: int = 0, limit: int = 250) -> tuple[list[dict], int]:
    with _LOGBUF._lock:
        rows = [dict(r) for r in _LOGBUF.items if r["seq"] > since]
        nxt = _LOGBUF.seq
    return rows[-limit:], nxt


async def _logs_long(since: int, wait: float, limit: int = 250) -> tuple[list[dict], int]:
    """Hold the request until new log lines appear (the live tail) or the wait ends."""
    deadline = time.monotonic() + wait
    while True:
        entries, nxt = log_entries(since, limit)
        if entries or time.monotonic() >= deadline:
            return entries, nxt
        await asyncio.sleep(0.1)


# ------------------------------------------------------------------ auth
def _secret() -> bytes:
    base = config.DASHBOARD_KEY or config.BOT_TOKEN or "manhua-webapp"
    return hashlib.sha256(("webapp-v1:" + base).encode()).digest()


def issue_token(uid: int, hours: int = 12) -> str:
    payload = f"{uid}.{int(time.time()) + hours * 3600}"
    sig = hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def check_token(token: str) -> int | None:
    try:
        uid_s, exp_s, sig = (token or "").split(".")
        payload = f"{uid_s}.{exp_s}"
        expect = hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expect, sig) or int(exp_s) < time.time():
            return None
        return int(uid_s)
    except Exception:
        return None


def validate_init_data(init_data: str, max_age: int = 86400) -> dict | None:
    """Verify Telegram Mini App initData (HMAC with the bot token). Returns the
    Telegram user dict subset, or None when the signature/freshness fails."""
    token = config.BOT_TOKEN
    if not init_data or not token:
        return None
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    except Exception:
        return None
    received = pairs.pop("hash", None)
    if not received:
        return None
    check = "\n".join(f"{key}={pairs[key]}" for key in sorted(pairs))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    expect = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expect, received):
        return None
    try:
        if max_age and time.time() - int(pairs.get("auth_date", "0")) > max_age:
            return None
        user = json.loads(pairs.get("user") or "{}")
        uid = int(user["id"])
    except Exception:
        return None
    return {"id": uid, "first_name": str(user.get("first_name") or ""),
            "username": str(user.get("username") or "")}


async def _role(uid: int) -> str:
    if prefs.is_owner(uid):
        return "owner"
    return "admin" if await prefs.is_admin(uid) else "user"


_BOT_USERNAME: str | None = None


async def _bot_name() -> str:
    """The bot's own @username, fetched once (failures are retried next time)."""
    global _BOT_USERNAME
    if _BOT_USERNAME is None and _bot is not None:
        try:
            me = await _bot.get_me()
        except Exception:
            return ""
        _BOT_USERNAME = str(getattr(me, "username", "") or "")
    return _BOT_USERNAME or ""


async def _me(uid: int) -> dict:
    row = await db.user(uid)
    return {"uid": uid, "role": await _role(uid), "name": row.get("name") or "",
            "premium": await prefs.is_premium(uid), "banned": bool(row.get("banned")),
            "mode": mode.current(), "bot_username": await _bot_name()}


async def _auth_from_init(user: dict) -> dict | None:
    uid = user["id"]
    if await db.seen(uid, user.get("first_name") or str(uid), user.get("username") or "") and _bot is not None:
        name = " ".join(p for p in (user.get("first_name") or "", user.get("last_name") or "") if p)
        await ownerlog.event(_bot, "👤 New user (webapp)", [
            ("Name", esc(name) if name else None), ("ID", f"<code>{uid}</code>"),
            ("Username", f"@{esc(user['username'])}" if user.get("username") else None),
            ("Via", "Telegram Webapp")])
    me = await _me(uid)
    if me["banned"]:
        return None
    return {**me, "token": issue_token(uid)}


# ------------------------------------------------------------------ helpers
def _json(status: int, payload):
    return status, "application/json; charset=utf-8", json.dumps(
        payload, ensure_ascii=False, default=str).encode("utf-8")


def _body_json(body: bytes) -> dict:
    try:
        data = json.loads(body.decode("utf-8")) if body else {}
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _strip_tags(text) -> str:
    return re.sub(r"<[^>]+>", "", str(text or "")).strip()


async def _admin_only(uid: int) -> tuple[int, dict] | None:
    role = await _role(uid)
    if role not in ("admin", "owner"):
        return 403, {"error": "admins only"}
    return None


def _web_groups_key(uid: int) -> str:
    return f"wq{uid}"


async def _siblings(uid: int, manga: Manga) -> list[Manga]:
    """Backup copies of this manga from the web search this user last ran."""
    data = await db.ref(_web_groups_key(uid)) or {}
    for ids in data.get("groups", []):
        if manga.id in ids:
            loaded = await db.batch_refs([i for i in ids if i != manga.id])
            out, seen_sites = [], set()
            for mid in ids:
                if mid == manga.id or mid not in loaded:
                    continue
                other = Manga.load(loaded[mid])
                if other.site != manga.site and other.site not in seen_sites:
                    seen_sites.add(other.site)
                    out.append(other)
            return out[:4]
    return []


# ------------------------------------------------------------------ manga API
def _group_items(query: str, found: list[Manga]):
    """Group raw hits into the webapp's result cards (best match first, max 30)."""
    groups = [g for g in engine.group_results(query, found)[:30] if g]
    items = [{"ref": g[0].id, "title": g[0].title, "poster": g[0].poster or "",
              "site": engine.site_name(g[0].site),
              "sites": [engine.site_name(m.site) for m in g]} for g in groups]
    return items, groups


_SEARCH_CACHE: dict[tuple, tuple[float, list[dict]]] = {}
_DETAILS_CACHE: dict[tuple, tuple[float, object, list]] = {}
_SERIES_CACHE: dict[str, tuple[float, dict]] = {}


def _cache_get(key: tuple):
    entry = _SEARCH_CACHE.get(key)
    if entry is None:
        return None
    if time.monotonic() > entry[0]:
        _SEARCH_CACHE.pop(key, None)
        return None
    return entry[1]


def _cache_put(key: tuple, items: list[dict]) -> None:
    ttl = 120 if items else 30  # an empty sweep may just mean slow sites; retry sooner
    _SEARCH_CACHE[key] = (time.monotonic() + ttl, items)
    while len(_SEARCH_CACHE) > 16:
        _SEARCH_CACHE.pop(next(iter(_SEARCH_CACHE)))


async def _search(uid: int, query: str):
    choice = await prefs.load(uid)
    ckey = ("m", query.lower(), tuple(choice["langs"]), bool(choice["adult"]))
    cached = _cache_get(ckey)
    if cached is not None:
        return 200, {"items": cached}
    keys = engine.pick_sites(choice["langs"], choice["adult"])
    found: list[Manga] = []
    results = engine.search_all(query, keys, 14)
    try:
        async for _, mangas in results:
            found += mangas
    finally:
        await results.aclose()
    items, groups = _group_items(query, found)
    await db.put_refs({**{m.id: m.dump() for g in groups for m in g},
                       _web_groups_key(uid): {"groups": [[m.id for m in g] for g in groups]}})
    _cache_put(ckey, items)
    return 200, {"items": items}


_LIVE: dict[str, dict] = {}
_LIVE_GATES: dict[int, asyncio.Semaphore] = {}


def _live_gate() -> asyncio.Semaphore:
    """At most two live searches run at once (per event loop), so stacked
    searches cannot multiply scraper fleets past the RAM limit."""
    loop = asyncio.get_running_loop()
    gate = _LIVE_GATES.get(id(loop))
    if gate is None:
        gate = _LIVE_GATES[id(loop)] = asyncio.Semaphore(2)
    return gate


def _live_new() -> str:
    job_id = hashlib.sha1(f"{time.time_ns()}:{len(_LIVE)}".encode()).hexdigest()[:12]
    _LIVE[job_id] = {"items": [], "done": False, "error": None, "total": 0, "sites_done": 0,
                     "started": time.monotonic()}
    done_old = [k for k, v in _LIVE.items() if v["done"]]
    while len(_LIVE) > 64 and done_old:
        _LIVE.pop(done_old.pop(0), None)
    return job_id


def _live_snapshot(job_id: str):
    job = _LIVE.get(job_id)
    if job is None:
        return None
    return {"items": job["items"], "done": job["done"], "error": job["error"],
            "sites_done": job["sites_done"], "total": job["total"]}


async def _live_manga(uid: int, job_id: str, query: str) -> None:
    async with _live_gate():
        await _live_manga_inner(uid, job_id, query)


async def _live_manga_inner(uid: int, job_id: str, query: str) -> None:
    """Streaming manga search: results appear per site batch instead of all at once."""
    job = _LIVE[job_id]
    try:
        choice = await prefs.load(uid)
        ckey = ("m", query.lower(), tuple(choice["langs"]), bool(choice["adult"]))
        keys = engine.pick_sites(choice["langs"], choice["adult"])
        cached = _cache_get(ckey)
        if cached is not None:
            job["items"] = cached
            job["total"] = job["sites_done"] = len(keys)
            job["done"] = True
            return
        job["total"] = len(keys)
        found: list[Manga] = []
        stored: set[str] = set()
        groups: list = []
        results = engine.search_all(query, keys, 14)
        try:
            async for _site, mangas in results:
                job["sites_done"] += 1
                if not mangas:
                    continue
                found += mangas
                items, groups = _group_items(query, found)
                job["items"] = items
                new = [m for g in groups for m in g if m.id not in stored]
                if new:
                    stored.update(m.id for m in new)
                    await db.put_refs({m.id: m.dump() for m in new})
        finally:
            await results.aclose()
        await db.put_refs({_web_groups_key(uid): {"groups": [[m.id for m in g] for g in groups]}})
        _cache_put(ckey, job["items"])
    except Exception as exc:
        log.exception("live manga search failed")
        job["error"] = cut(str(exc), 160) or "search failed"
    job["done"] = True


async def _live_anime(uid: int, job_id: str, query: str) -> None:
    async with _live_gate():
        await _live_anime_inner(uid, job_id, query)


async def _live_anime_inner(uid: int, job_id: str, query: str) -> None:
    """Streaming anime search via search_all's on_found/progress callbacks."""
    job = _LIVE[job_id]
    try:
        choice = await prefs.load(uid)
        adult = bool(choice.get("adult"))
        ckey = ("a", query.lower(), adult)
        cached = _cache_get(ckey)
        if cached is not None:
            job["items"] = cached
            job["total"] = job["sites_done"] = len(anime_sites.SITES)
            job["done"] = True
            return
        seen: set[str] = set()

        def on_found(fresh, _total):
            for row in fresh or []:
                sid = str(row.get("id") or row.get("sid") or "")
                if not sid or sid in seen or len(job["items"]) >= 60:
                    continue
                seen.add(sid)
                job["items"].append({"sid": sid, "title": str(row.get("title") or "Anime"),
                                     "cover": str(row.get("cover") or row.get("poster") or ""),
                                     "source": str(row.get("source") or "")})

        def progress(done_count, total):
            job["sites_done"] = done_count
            job["total"] = total

        search_all = getattr(anime, "search_all", None) or anime_sites.search_all
        await search_all(query, adult=adult, progress=progress, deadline=25.0, on_found=on_found)
        _cache_put(ckey, job["items"])
    except Exception as exc:
        log.exception("live anime search failed")
        job["error"] = cut(str(exc), 160) or "search failed"
    job["done"] = True


async def _manga_detail(uid: int, ref: str):
    data = await db.ref(ref)
    if not data:
        return 404, {"error": "not found — search again"}
    source = Manga.load(data)
    cache_key = (source.site, source.url)
    hit = _DETAILS_CACHE.get(cache_key)
    if hit and time.monotonic() - hit[0] < 60:
        manga, chapters = hit[1], hit[2]
    else:
        manga, chapters = await engine.details(source)
        _DETAILS_CACHE[cache_key] = (time.monotonic(), manga, chapters)
        while len(_DETAILS_CACHE) > 16:
            _DETAILS_CACHE.pop(next(iter(_DETAILS_CACHE)))
    await db.put_refs({manga.id: manga.dump()})
    tracked = await db.find_track(uid, uid, manga.site, manga.url)
    info = {k: cut(str(manga.info[k]), 200)
            for k in ("status", "type", "author", "artist", "rating", "year", "genres")
            if manga.info.get(k)}
    chapter_rows = []
    for c in chapters[:600]:
        row = {"key": c.key, "label": c.label, "number": c.number}
        when = str(c.raw.get("date") or c.raw.get("date_upload") or c.raw.get("uploaded") or "")[:20]
        if when:
            row["date"] = when
        chapter_rows.append(row)
    return 200, {
        "ref": manga.id, "title": manga.title, "poster": manga.poster or "",
        "site": engine.site_name(manga.site), "url": engine.site_url(manga),
        "info": info, "summary": cut(str(manga.info.get("summary") or ""), 900),
        "total_chapters": len(chapters),
        "latest_key": chapters[0].key if chapters else None,
        "latest_label": chapters[0].label if chapters else None,
        "chapters": chapter_rows,
        "followed": bool(tracked), "track_id": tracked["id"] if tracked else None,
    }


async def _download(uid: int, ref: str, keys, range_text: str = "", latest: bool = False, chat_id=None):
    from .router import Gone
    from .handlers.downloads import queue_up

    data = await db.ref(ref)
    if not data:
        return 404, {"error": "not found — search again"}
    manga, chapters = await engine.details(Manga.load(data))
    if latest:
        selected = chapters[:1]  # details are newest-first, like the bot's quick button
    elif range_text:
        picks = parse_picks(range_text)
        selected = [c for c in chapters
                    if c.number is not None and any(a <= c.number <= b for a, b in picks)]
        if len(selected) > 300:
            return 400, {"error": f"That is {len(selected)} chapters — narrow the range (max 300 at once)."}
    else:
        wanted = set(keys or [])
        selected = [c for c in chapters if c.key in wanted]
    if not selected:
        return 400, {"error": "no chapters selected"}
    selected.sort(key=lambda c: (c.number is None, c.number or 0))  # oldest first, like the bot
    if await prefs.needs_token(uid):
        return 403, {"error": "unlock", "url": await prefs.token_link(_bot, uid),
                     "message": "Downloads are locked — open the unlock link once, then retry."}
    target = uid
    if chat_id:
        try:
            target = int(chat_id)
        except (TypeError, ValueError):
            return 400, {"error": "bad chat_id"}
        if target != uid and target not in {r["chat_id"] for r in await db.user_channels(uid)}:
            return 403, {"error": "Choose your DM or one of your linked channels."}
    merge = (await prefs.load(uid))["merge"]
    try:
        await queue_up(_bot, SN(from_user=SN(id=uid)), manga, selected, merge, chat_id=target)
    except Gone as exc:
        return 403, {"error": "queue", "message": _strip_tags(str(exc))}
    return 200, {"ok": True, "chapters": len(selected)}


async def _follow(uid: int, ref: str, chat_id, start):
    data = await db.ref(ref)
    if not data:
        return 404, {"error": "not found — search again"}
    manga, chapters = await engine.details(Manga.load(data))
    chat = int(chat_id or uid)
    known = await db.find_track(uid, chat, manga.site, manga.url)
    if known:
        return 200, {"id": known["id"], "exists": True, "queued": 0}
    row, _created = await watch.follow(uid, chat, manga, chapters, start, await _siblings(uid, manga), bot=_bot)
    queued = 0
    if start is not None:  # "from the first / a number" also downloads what is due now, like the bot
        found = await watch.check([row])
        value = found.get(row["id"], 0)
        queued = value if isinstance(value, int) else 0
    return 200, {"id": row["id"], "queued": queued}


async def _own_track(uid: int, tid) -> dict | None:
    row = await db.track(int(tid)) if str(tid).isdigit() else None
    if row is None or (row["user_id"] != uid and not await prefs.is_admin(uid)):
        return None
    return row


async def _follows(uid: int):
    out = []
    for row in await db.user_tracks(uid):
        latest = row.get("last_number")
        out.append({"id": row["id"], "title": row["title"], "site": engine.site_name(row["source"]),
                    "chat_id": row["chat_id"], "latest": latest, "paused": bool(row["paused"]),
                    "fails": row["fails"] or 0, "error": cut(str(row["error"] or ""), 120)})
    return 200, {"items": out}


async def _follow_action(uid: int, tid, action: str):
    row = await _own_track(uid, tid)
    if row is None:
        return 404, {"error": "not found"}
    if action == "pause":
        await db.set_track(row["id"], paused=True, error="", fails=0, next_check=db.now())
        await jobs.cancel(*[t for t in jobs.of_user(row["user_id"]) if t.track == row["id"]])
        return 200, {"ok": True, "paused": True}
    if action == "resume":
        await db.set_track(row["id"], paused=False, error="", fails=0, next_check=db.now())
        return 200, {"ok": True, "paused": False}
    if action == "check":
        found = await watch.check([row])
        value = found.get(row["id"], "a check is already running")
        return 200, {"ok": True, "result": value if isinstance(value, int) else _strip_tags(value)}
    if action == "delete":
        from .handlers.tracks import forget

        await forget(row)
        return 200, {"ok": True}
    return 404, {"error": "not found"}


# ------------------------------------------------------------------ channels API
async def _channels(uid: int):
    choice = await prefs.load(uid)
    out = []
    for row in await db.user_channels(uid):
        count = sum(1 for t in await db.chat_tracks(row["chat_id"]) if t["user_id"] == uid)
        role = ("dump" if choice.get("dump") == row["chat_id"]
                else "news" if choice.get("news") == row["chat_id"] else "")
        out.append({"chat_id": row["chat_id"], "title": row["title"] or str(row["chat_id"]),
                    "username": row["username"] or "", "role": role, "manga": count})
    return 200, {"items": out}


async def _link_channel(uid: int, ref):
    from .handlers import channels as channels_h

    try:
        row = await channels_h.link(_bot, uid, ref)
    except channels_h.Refused as exc:
        return 400, {"error": _strip_tags(str(exc))}
    return 200, {"ok": True, "title": row["title"]}


async def _unlink_channel(uid: int, chat_id):
    from .handlers import channels as channels_h
    from .handlers.tracks import forget

    chat_id = int(chat_id)
    for row in [t for t in await db.chat_tracks(chat_id) if t["user_id"] == uid]:
        await forget(row)
    await channels_h.unlink(uid, chat_id)
    return 200, {"ok": True}


# ------------------------------------------------------------------ queue + settings
def _queue(uid: int) -> dict:
    now = time.monotonic()
    tasks = []
    for pos, t in enumerate(jobs.of_user(uid), 1):
        running = t.id in jobs.running
        tasks.append({"id": t.id, "label": t.label, "manga": t.manga.title,
                      "step": jobs.STEPS.get(t.step, t.step), "running": running,
                      "done": t.done, "total": t.total, "track": t.track,
                      "idle": int(now - t.touched) if t.touched else 0, "stuck": bool(t.stalled),
                      "elapsed": int(now - t.started) if running and t.started else 0, "pos": pos,
                      "ahead": 0 if running else jobs.ahead(t), "eta": jobs.eta_seconds(t),
                      "jump": bool(t.jump)})
    return {"tasks": tasks, "auto": sum(1 for t in jobs.waiting if t.uid == uid and t.track)}


def _queue_sig(payload: dict):
    return (*[(t["id"], t["step"], t["done"], t["total"], t["running"], t["stuck"],
               t.get("jump", False), t.get("ahead", 0), t.get("eta", 0) // 30)
              for t in payload["tasks"]], payload["auto"])


async def _queue_long(uid: int, wait: float) -> dict:
    """Hold the request until the user's queue changes or the wait ends."""
    payload = _queue(uid)
    sig = _queue_sig(payload)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        await asyncio.sleep(0.25)
        fresh = _queue(uid)
        if _queue_sig(fresh) != sig:
            return fresh
    return payload


async def _stop(uid: int, task_id):
    if task_id:
        task = next((t for t in jobs.of_user(uid) if t.id == int(task_id)), None)
        stopped = await jobs.cancel(task) if task else 0
    else:
        stopped = await jobs.cancel(*[t for t in jobs.of_user(uid) if not t.track])
    return 200, {"ok": True, "stopped": stopped}


async def _boost(uid: int, task_id) -> tuple[int, dict]:
    task = next((t for t in jobs.of_user(uid) if t.id == int(task_id or 0)), None)
    boosted = await jobs.boost(task) if task else 0
    return 200, {"ok": True, "boosted": boosted}


_SETTING_KEYS = ("format", "quality", "merge", "adult", "langs", "every", "thumb", "watch", "mark", "dump", "news")
_LANG_CODES = ("en", "es", "pt", "id", "18")
_EVERY = (0, 30, 60, 180, 360, 720, 1440)


async def _settings_get(uid: int) -> dict:
    choice = await prefs.load(uid)
    return {key: choice.get(key) for key in _SETTING_KEYS}


async def _settings_set(uid: int, values):
    channels = {r["chat_id"] for r in await db.user_channels(uid)}
    clean = {}
    for key, value in (values or {}).items():
        if key == "format" and value in prefs.FORMATS:
            clean[key] = value
        elif key == "quality" and isinstance(value, int) and not isinstance(value, bool) and value in prefs.QUALITY:
            clean[key] = value
        elif key == "merge" and value in (1, 2, 5, 10, 20, 50):
            clean[key] = value
        elif key == "every" and value in _EVERY:
            clean[key] = value
        elif key == "thumb" and value in prefs.THUMBS:
            clean[key] = value
        elif key in ("adult", "watch", "mark") and isinstance(value, bool):
            clean[key] = value
        elif key == "langs" and isinstance(value, list) and all(v in _LANG_CODES for v in value):
            clean[key] = list(dict.fromkeys(value))
        elif key in ("dump", "news"):
            if value is None:
                clean[key] = None
            elif value in channels:
                clean[key] = value
            else:
                return 400, {"error": f"{key} is not one of your channels"}
        else:
            return 400, {"error": f"bad setting {key}: {value!r}"}
    for key, value in clean.items():
        await db.set_setting(uid, key, value)
    return 200, await _settings_get(uid)


# ------------------------------------------------------------------ anime API
async def _anime_home() -> dict:
    """AniList discovery rails for the home screen (trending/season/airing)."""
    return {"ok": True, **await anime.discover()}


async def _anime_search(uid: int, query: str):
    choice = await prefs.load(uid)
    ckey = ("a", query.lower(), bool(choice.get("adult")))
    cached = _cache_get(ckey)
    if cached is not None:
        return 200, {"items": cached}
    found = await anime.search(query, adult=bool(choice.get("adult")))
    items = []
    for row in found or []:
        if not isinstance(row, dict):
            continue
        sid = row.get("id") or row.get("sid") or ""
        if not sid:
            continue
        items.append({"sid": str(sid), "title": str(row.get("title") or "Anime"),
                      "cover": str(row.get("cover") or row.get("poster") or ""),
                      "source": str(row.get("source") or "")})
    _cache_put(ckey, items[:30])
    return 200, {"items": items[:30]}


async def _anime_series(sid: str):
    hit = _SERIES_CACHE.get(sid)
    if hit and time.monotonic() - hit[0] < 60:
        info = hit[1]
    else:
        info = await anime.series(sid)
        if info:
            _SERIES_CACHE[sid] = (time.monotonic(), info)
            while len(_SERIES_CACHE) > 16:
                _SERIES_CACHE.pop(next(iter(_SERIES_CACHE)))
    if not info:
        return 404, {"error": "series not found"}
    episodes = [e for e in (info.get("episodes") or []) if isinstance(e, dict)]

    def ep_row(e):
        row = {"num": str(e.get("num") or ""),
               "label": str(e.get("title") or (f"Episode {e.get('num')}" if e.get("num") else "Episode"))}
        if e.get("season") not in (None, ""):
            row["season"] = str(e["season"])[:20]
        if e.get("quality"):
            row["quality"] = str(e["quality"])[:16]
        if e.get("sub"):
            row["sub"] = True
        if e.get("dub"):
            row["dub"] = True
        return row

    src = info.get("info") if isinstance(info.get("info"), dict) else info
    meta = {k: cut(str(src[k]), 120) for k in ("status", "type", "year", "genres", "rating", "studio") if src.get(k)}
    subs = ""
    if any(e.get("sub") for e in episodes) and any(e.get("dub") for e in episodes):
        subs = "SUB + DUB"
    elif any(e.get("sub") for e in episodes):
        subs = "SUB"
    elif any(e.get("dub") for e in episodes):
        subs = "DUB"
    return 200, {
        "sid": sid, "title": str(info.get("title") or "Anime"), "cover": str(info.get("cover") or ""),
        "total": len(episodes), "meta": meta, "subs": subs,
        "episodes": [ep_row(e) for e in episodes[:800]],
    }


async def _send_episode(uid: int, sid: str, ep: str, quality: str, title: str) -> None:
    path = await anime.download_episode(sid, ep, quality, title)
    try:
        await _bot.send_document(uid, str(path),
                                 caption=f"🎬 {esc(cut(title or sid, 80))} · Episode {esc(str(ep))}")
    finally:
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass


async def _anime_download(uid: int, sid: str, ep: str, quality: str, title: str) -> None:
    """Runs on the bot loop: download the episode, send it to the user's DM."""
    try:
        await _send_episode(uid, sid, ep, quality, title)
    except Exception as exc:
        log.warning("web anime download failed for %s ep %s: %r", sid, ep, exc)
        try:
            await ui.send(_bot, uid, ui.note(
                f"⚠️ Anime download failed for <b>{esc(cut(title or sid, 60))}</b> episode {esc(str(ep))}. "
                "Try again from the web app or the bot."))
        except Exception:
            pass


async def _anime_download_range(uid: int, sid: str, range_text: str, quality: str, title: str):
    info = await anime.series(sid)
    if not info:
        return 404, {"error": "series not found"}
    picks = parse_picks(range_text or "")
    episodes = []
    for entry in info.get("episodes") or []:
        if not isinstance(entry, dict):
            continue
        try:
            number = float(entry.get("num"))
        except (TypeError, ValueError):
            continue
        if any(a <= number <= b for a, b in picks):
            episodes.append(entry)
    episodes.sort(key=lambda e: float(e["num"]))
    if not episodes:
        return 400, {"error": "no episodes in that range"}
    if len(episodes) > 24:
        return 400, {"error": f"That is {len(episodes)} episodes — max 24 at once, split the range."}
    title = title or str(info.get("title") or sid)

    async def job() -> None:
        sent = failed = 0
        for entry in episodes:
            ep = str(entry.get("num"))
            try:
                await _send_episode(uid, sid, ep, quality, title)
                sent += 1
            except Exception as exc:
                failed += 1
                log.warning("web anime range download failed for %s ep %s: %r", sid, ep, exc)
        try:
            await ui.send(_bot, uid, ui.note(
                f"🎬 <b>{esc(cut(title, 60))}</b>: sent {sent} episode{'s' * (sent != 1)}"
                + (f", {failed} failed" if failed else "") + "."))
        except Exception:
            pass

    _spawn(job())
    return 200, {"ok": True, "episodes": len(episodes)}


async def _anime_subs(uid: int):
    return 200, {"items": [{"id": r.get("id"), "sid": r.get("sid"), "title": r.get("title"),
                            "quality": r.get("quality"), "last": r.get("last"),
                            "error": cut(str(r.get("error") or ""), 120)}
                           for r in await anime_watch.user_tracks(uid)]}


# ------------------------------------------------------------------ admin API
async def _health(uid: int):
    denied = await _admin_only(uid)
    if denied:
        return denied
    stats = await db.stats()
    info = await asyncio.to_thread(sysinfo.collect)
    keepalive = {}
    try:
        import keep_alive

        keepalive = keep_alive.health_snapshot()
    except Exception:
        pass
    log_counts: dict[str, int] = {}
    with _LOGBUF._lock:
        for item in _LOGBUF.items:
            log_counts[item["level"]] = log_counts.get(item["level"], 0) + 1
    return 200, {
        "role": await _role(uid), "mode": mode.current(), "log_counts": log_counts,
        "uptime_seconds": int(time.monotonic() - _started),
        "system": info, "db": stats,
        "jobs": {"running": len(jobs.running), "waiting": len(jobs.waiting), "batches": len(jobs.batches)},
        "counts": {"manga_sites": len(engine.SITES), "anime_sites": len(anime_sites.SITES),
                   "engines": engine.engine_count()},
        "keepalive": keepalive, "log_buffer": len(_LOGBUF.items), "memguard": memguard.stats(),
    }


def _sites() -> dict:
    manga = []
    for key, site in engine.SITES.items():
        fails = engine.health.fails.get(key, 0)
        state = "down" if engine.health.is_down(key) else "shaky" if fails else "good"
        manga.append({"key": key, "name": site.name, "lang": site.lang, "adult": bool(site.adult),
                      "state": state, "fails": fails, "error": cut(str(engine.health.error.get(key, "")), 120),
                      "ms": round(engine.health.latency[key] * 1000) if key in engine.health.latency else None})
    anime_list = [{"key": key, "name": site.name, "adult": bool(site.adult),
                   "state": anime_sites.health_state(key),
                   "fails": getattr(anime_sites, "_fails", {}).get(key, 0), "ms": anime_sites.latency_ms(key)}
                  for key, site in anime_sites.SITES.items()]
    return {"manga": manga, "anime": anime_list, "anime_counts": list(anime_sites.health_counts())}


def _restart_now() -> None:
    os.chdir(config.ROOT)
    os.execv(sys.executable, [sys.executable, "-B", str(config.ROOT / "bot.py")])


def _trim_now() -> dict:
    """Free memory on demand (admin button): trim Python, shed caches and
    stale scratch folders, then report before/after including child tools."""
    before = memguard.used_mb()
    memguard.trim()
    memguard._shed()
    removed = memguard.scratch_cleanup()
    after = memguard.used_mb()
    return {"before_mb": round(before, 1), "after_mb": round(after, 1),
            "child_mb": round(memguard.child_rss_mb(), 1), "scratch_removed": removed,
            "stats": memguard.stats()}


async def _trim_action() -> dict:
    return await asyncio.to_thread(_trim_now)


async def _check_all(uid: int):
    rows = [r for r in await db.user_tracks(uid) if not r["paused"]]
    if rows:
        asyncio.ensure_future(watch.check(rows))
    return {"ok": True, "tracks": len(rows)}


# ------------------------------------------------------------------ routing
def _auth(data: dict):
    init_data = str(data.get("initData") or "").strip()
    if init_data:
        user = validate_init_data(init_data)
        if not user:
            return _json(401, {"error": "bad initData — open the app from Telegram"})
        me = _run(_auth_from_init(user), timeout=30)
        if not me:
            return _json(403, {"error": "banned"})
        return _json(200, me)
    try:
        uid = int(data.get("uid"))
    except Exception:
        uid = 0
    key = str(data.get("key") or "")
    if config.DASHBOARD_KEY and uid in config.OWNERS and hmac.compare_digest(key, config.DASHBOARD_KEY):
        me = _run(_auth_from_init({"id": uid, "first_name": "", "username": ""}), timeout=30)
        return _json(200, me or {"token": issue_token(uid), "uid": uid, "role": "owner"})
    return _json(401, {"error": "unauthorized"})


def _api(method: str, path: str, query: dict, headers: dict, body: bytes):
    data = _body_json(body) if method == "POST" else {}
    if path == "/api/auth" and method == "POST":
        return _auth(data)
    token = (headers.get("authorization") or "").removeprefix("Bearer ").strip() \
        or headers.get("x-webapp-token") or ""
    uid = check_token(token)
    if not uid:
        return _json(401, {"error": "unauthorized"})
    parts = [p for p in path.split("/") if p]  # ["api", ...]
    head = parts[1] if len(parts) > 1 else ""

    if path == "/api/me" and method == "GET":
        return _json(200, _run(_me(uid), timeout=30))
    if path == "/api/health" and method == "GET":
        return _json(*_run(_health(uid), timeout=60))
    if path == "/api/logs" and method == "GET":
        denied = _run(_admin_only(uid), timeout=30)
        if denied:
            return _json(*denied)
        try:
            since = int(query.get("since") or 0)
        except ValueError:
            since = 0
        try:
            wait = min(25.0, max(0.0, float(query.get("wait") or 0)))
        except ValueError:
            wait = 0.0
        try:
            limit = min(800, max(1, int(query.get("limit") or 250)))
        except ValueError:
            limit = 250
        if wait > 0:
            entries, nxt = _run(_logs_long(since, wait, limit), timeout=wait + 10)
        else:
            entries, nxt = log_entries(since, limit)
        return _json(200, {"entries": entries, "next": nxt})
    if path == "/api/sites" and method == "GET":
        denied = _run(_admin_only(uid), timeout=30)
        if denied:
            return _json(*denied)
        return _json(200, _sites())
    if path == "/api/admin/site-reset" and method == "POST":
        denied = _run(_admin_only(uid), timeout=30)
        if denied:
            return _json(*denied)
        kind, key = str(data.get("kind") or ""), str(data.get("key") or "")
        if kind == "manga" and key in engine.SITES:
            engine.health.good(key)
        elif kind == "anime" and key in anime_sites.SITES:
            getattr(anime_sites, "_fails", {}).pop(key, None)
            getattr(anime_sites, "_down_at", {}).pop(key, None)
        else:
            return _json(400, {"error": "unknown site"})
        return _json(200, {"ok": True})
    if path == "/api/admin/site-reset-all" and method == "POST":
        denied = _run(_admin_only(uid), timeout=30)
        if denied:
            return _json(*denied)
        manga_reset = 0
        for key in list(engine.health.fails):
            engine.health.good(key)
            manga_reset += 1
        fails = getattr(anime_sites, "_fails", {})
        anime_reset = len(fails)
        fails.clear()
        getattr(anime_sites, "_down_at", {}).clear()
        return _json(200, {"ok": True, "manga": manga_reset, "anime": anime_reset})
    if path == "/api/admin/restart" and method == "POST":
        if _run(_role(uid), timeout=30) != "owner":
            return _json(403, {"error": "owner only"})
        threading.Timer(0.3, _restart_now).start()
        return _json(200, {"ok": True})
    if path == "/api/admin/check-all" and method == "POST":
        denied = _run(_admin_only(uid), timeout=30)
        if denied:
            return _json(*denied)
        return _json(200, _run(_check_all(uid), timeout=60))
    if path == "/api/admin/trim" and method == "POST":
        denied = _run(_admin_only(uid), timeout=30)
        if denied:
            return _json(*denied)
        return _json(200, _run(_trim_action(), timeout=60))

    if path == "/api/search" and method == "GET":
        q = (query.get("q") or "").strip()
        if len(q) < 2:
            return _json(400, {"error": "type at least 2 characters"})
        return _json(*_run(_search(uid, q[:120])))
    if path == "/api/search/live" and method == "POST":
        q = str(data.get("q") or "").strip()
        if len(q) < 2:
            return _json(400, {"error": "type at least 2 characters"})
        job_id = _live_new()
        _spawn(_live_manga(uid, job_id, q[:120]))
        return _json(200, {"id": job_id})
    if head == "search" and len(parts) == 4 and parts[2] == "live" and method == "GET":
        snap = _live_snapshot(parts[3])
        if snap is None:
            return _json(404, {"error": "search expired — search again"})
        return _json(200, snap)
    if path == "/api/anilist/score" and method == "GET":
        q = (query.get("q") or "").strip()
        stype = str(query.get("type") or "MANGA").upper()
        if len(q) < 2 or stype not in ("ANIME", "MANGA"):
            return _json(400, {"error": "bad q/type"})
        return _json(200, _run(anime.search_score(q[:120], stype), timeout=30))
    if path == "/api/anilist/recommendations" and method == "GET":
        try:
            mid = int(query.get("id") or 0)
        except (TypeError, ValueError):
            mid = 0
        mtype = str(query.get("type") or "ANIME").upper()
        if not mid or mtype not in ("ANIME", "MANGA"):
            return _json(400, {"error": "bad id/type"})
        return _json(200, {"items": _run(anime.recommendations(mid, mtype), timeout=30)})
    if path == "/api/manga/home" and method == "GET":
        return _json(200, _run(_manga_home(), timeout=60))
    if path == "/api/manga/follow-top" and method == "POST":
        return _json(*_run(_manga_follow_top(uid, data), timeout=120))
    if head == "manga" and len(parts) == 3 and method == "GET":
        return _json(*_run(_manga_detail(uid, parts[2])))
    if path == "/api/download" and method == "POST":
        return _json(*_run(_download(uid, str(data.get("ref") or ""), data.get("keys"),
                                     str(data.get("range") or ""), bool(data.get("latest")),
                                     data.get("chat_id"))))
    if path == "/api/follow" and method == "POST":
        start = data.get("start")
        try:
            start = None if start is None else max(float(start), 0.0)
        except (TypeError, ValueError):
            return _json(400, {"error": "bad start"})
        return _json(*_run(_follow(uid, str(data.get("ref") or ""), data.get("chat_id"), start)))
    if path == "/api/follows" and method == "GET":
        return _json(*_run(_follows(uid)))
    if head == "follow" and len(parts) == 4 and method == "POST":
        return _json(*_run(_follow_action(uid, parts[2], parts[3])))
    if head == "follow" and len(parts) == 3 and method == "DELETE":
        return _json(*_run(_follow_action(uid, parts[2], "delete")))

    if path == "/api/channels" and method == "GET":
        return _json(*_run(_channels(uid)))
    if path == "/api/channels/link" and method == "POST":
        return _json(*_run(_link_channel(uid, data.get("ref"))))
    if path == "/api/channels/unlink" and method == "POST":
        return _json(*_run(_unlink_channel(uid, data.get("chat_id") or 0)))

    if path == "/api/queue" and method == "GET":
        try:
            wait = min(20.0, max(0.0, float(query.get("wait") or 0)))
        except ValueError:
            wait = 0.0
        if wait > 0:
            return _json(200, _run(_queue_long(uid, wait), timeout=wait + 10))
        return _json(200, _queue(uid))
    if path == "/api/queue/stop" and method == "POST":
        return _json(*_run(_stop(uid, data.get("task_id"))))
    if path == "/api/queue/boost" and method == "POST":
        return _json(*_run(_boost(uid, data.get("task_id"))))

    if path == "/api/settings" and method == "GET":
        return _json(200, _run(_settings_get(uid)))
    if path == "/api/settings" and method == "POST":
        return _json(*_run(_settings_set(uid, data.get("values") or {})))

    if path == "/api/anime/home" and method == "GET":
        return _json(200, _run(_anime_home(), timeout=60))
    if path == "/api/anime/search" and method == "GET":
        q = (query.get("q") or "").strip()
        if len(q) < 2:
            return _json(400, {"error": "type at least 2 characters"})
        return _json(*_run(_anime_search(uid, q[:120])))
    if path == "/api/anime/search/live" and method == "POST":
        q = str(data.get("q") or "").strip()
        if len(q) < 2:
            return _json(400, {"error": "type at least 2 characters"})
        job_id = _live_new()
        _spawn(_live_anime(uid, job_id, q[:120]))
        return _json(200, {"id": job_id})
    if head == "anime" and len(parts) == 5 and parts[2] == "search" and parts[3] == "live" and method == "GET":
        snap = _live_snapshot(parts[4])
        if snap is None:
            return _json(404, {"error": "search expired — search again"})
        return _json(200, snap)
    if path == "/api/anime/series" and method == "GET":
        return _json(*_run(_anime_series(query.get("sid") or "")))
    if path == "/api/anime/download-range" and method == "POST":
        sid = str(data.get("sid") or "")
        quality = str(data.get("quality") or "720")
        if quality not in ("480", "720", "1080", "best"):
            quality = "720"
        if not sid:
            return _json(400, {"error": "sid is required"})
        return _json(*_run(_anime_download_range(
            uid, sid, str(data.get("range") or ""), quality, str(data.get("title") or ""))))
    if path == "/api/anime/download" and method == "POST":
        sid, ep = str(data.get("sid") or ""), str(data.get("ep") or "")
        quality = str(data.get("quality") or "720")
        if quality not in ("480", "720", "1080", "best"):
            quality = "720"
        if not sid or not ep:
            return _json(400, {"error": "sid and ep are required"})
        _spawn(_anime_download(uid, sid, ep, quality, str(data.get("title") or "")))
        return _json(200, {"ok": True, "message": "The episode will arrive in your DM."})
    if path == "/api/anime/subs" and method == "GET":
        return _json(*_run(_anime_subs(uid)))
    if path == "/api/anime/sub" and method == "POST":
        return _json(*_run(_anime_sub(uid, data)))
    if path == "/api/anime/follow-top" and method == "POST":
        return _json(*_run(_anime_follow_top(uid, data), timeout=120))
    if head == "anime" and len(parts) == 4 and parts[2] == "sub" and method == "DELETE":
        return _json(200, {"ok": _run(_anime_unsub(uid, parts[3]), timeout=30)})

    return _json(404, {"error": "not found"})


async def _manga_home() -> dict:
    return await anime.discover_manga()


async def _manga_follow_top(uid: int, data: dict):
    """Auto-track the first search hit for an AniList manga title (one-tap follow)."""
    title = str(data.get("title") or "").strip()
    if len(title) < 2:
        return 400, {"error": "title is required"}
    status, payload = await _search(uid, title)
    if status != 200:
        return status, payload
    items = payload.get("items") or []
    if not items:
        return 404, {"error": f"no manga found for {title}"}
    hit = items[0]
    status, out = await _follow(uid, str(hit.get("ref") or ""), uid, None)
    if status != 200:
        return status, out
    return 200, {"ok": True, "id": out.get("id"), "title": hit.get("title") or title}


async def _anime_follow_top(uid: int, data: dict):
    """Auto-upload the first search hit for an AniList title (one-tap follow)."""
    title = str(data.get("title") or "").strip()
    if len(title) < 2:
        return 400, {"error": "title is required"}
    quality = str(data.get("quality") or "720")
    if quality not in ("480", "720", "1080", "best"):
        quality = "720"
    choice = await prefs.load(uid)
    found = await anime.search(title, adult=bool(choice.get("adult")))
    hit = next((r for r in (found or []) if isinstance(r, dict) and (r.get("id") or r.get("sid"))), None)
    if not hit:
        return 404, {"error": f"no anime found for {title}"}
    row = await anime_watch.follow(uid, uid, str(hit.get("id") or hit.get("sid")),
                                   str(hit.get("title") or title), quality, bot=_bot)
    return 200, {"ok": True, "id": row.get("id"), "title": row.get("title") or title}


async def _anime_sub(uid: int, data: dict):
    sid = str(data.get("sid") or "")
    if not sid:
        return 400, {"error": "sid is required"}
    quality = str(data.get("quality") or "720")
    if quality not in ("480", "720", "1080", "best"):
        quality = "720"
    row = await anime_watch.follow(uid, uid, sid, str(data.get("title") or ""), quality, bot=_bot)
    return 200, {"ok": True, "id": row.get("id")}


async def _anime_unsub(uid: int, track_id: str) -> bool:
    return await anime_watch.unfollow(uid, track_id)


_MANIFEST = (
    '{"name":"Manhua Bot","short_name":"Manhua",'
    '"description":"Search, download and follow manga and anime",'
    '"start_url":"/app","scope":"/app","display":"standalone",'
    '"theme_color":"#0b0b1e","background_color":"#0b0b1e",'
    '"icons":[{"src":"/app-icon.png","sizes":"512x512","type":"image/png","purpose":"any"}]}'
)
_ICON_PNG: bytes | None = None


def _app_icon() -> bytes:
    """The home-screen icon, drawn once with Pillow: violet-pink gradient, white M."""
    global _ICON_PNG
    if _ICON_PNG is None:
        import io

        from PIL import Image, ImageDraw, ImageFont

        img = Image.new("RGB", (512, 512))
        top, bottom = (124, 58, 237), (219, 39, 119)
        for y in range(512):
            f = y / 511
            img.paste(tuple(round(top[i] + (bottom[i] - top[i]) * f) for i in range(3)), (0, y, 512, y + 1))
        mask = Image.new("L", (512, 512), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, 511, 511], radius=96, fill=255)
        out = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
        out.paste(img, (0, 0), mask)
        try:
            font = ImageFont.load_default(size=300)
        except TypeError:
            font = ImageFont.load_default()
        ImageDraw.Draw(out).text((256, 272), "M", font=font, fill="white", anchor="mm")
        buf = io.BytesIO()
        out.save(buf, "PNG")
        _ICON_PNG = buf.getvalue()
    return _ICON_PNG


def handle(method: str, raw_path: str, headers: dict, body: bytes):
    """Transport-free entry point (keep_alive adapts HTTP to this)."""
    try:
        parsed = urlparse(raw_path)
        path = parsed.path
        if len(path) > 1:
            path = path.rstrip("/")
        if path == "/app":
            if method not in ("GET", "HEAD"):
                return _json(405, {"error": "method not allowed"})
            return 200, "text/html; charset=utf-8", PAGE.encode("utf-8")
        if path == "/app.webmanifest" and method == "GET":
            return 200, "application/manifest+json", _MANIFEST.encode()
        if path == "/app-icon.png" and method == "GET":
            return 200, "image/png", _app_icon()
        if path.startswith("/api/"):
            query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
            lowered = {str(k).lower(): v for k, v in (headers or {}).items()}
            return _api(method, path, query, lowered, body or b"")
        return _json(404, {"error": "not found"})
    except TimeoutError:
        return _json(504, {"error": "the bot is busy right now — try again in a moment"})
    except RuntimeError as exc:
        if "not bound" in str(exc):
            return _json(503, {"error": "the bot is still starting — try again in a few seconds"})
        log.exception("webapp request failed")
        _owner_error(exc, f"webapp {method} {raw_path}")
        return _json(500, {"error": "internal error"})
    except Exception as exc:
        log.exception("webapp request failed")
        _owner_error(exc, f"webapp {method} {raw_path}")
        return _json(500, {"error": "internal error"})
