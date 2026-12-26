"""Storage. PostgreSQL when DATABASE_URL is set, otherwise a SQLite file.

Table names start with ``mb_`` so the bot can share a database with an older one without
reading or changing its tables.
"""

from __future__ import annotations

import base64
import gzip
import json
import logging
import time
from collections.abc import Iterable
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

import config

log = logging.getLogger("db")
meta = sa.MetaData()
Big = sa.BigInteger().with_variant(sa.Integer(), "sqlite")

users = sa.Table(
    "mb_users", meta,
    sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=False),
    sa.Column("name", sa.Text, default=""),
    sa.Column("username", sa.Text, default=""),
    sa.Column("joined", sa.BigInteger, default=0),
    sa.Column("banned", sa.Boolean, default=False),
    sa.Column("ban_reason", sa.Text, default=""),
    sa.Column("admin", sa.Boolean, default=False),
    sa.Column("premium_until", sa.BigInteger, default=0),  # -1: no end
    sa.Column("token_until", sa.BigInteger, default=0),
    sa.Column("settings", sa.JSON, default=dict),
)
tracks = sa.Table(
    "mb_tracks", meta,
    sa.Column("id", Big, primary_key=True, autoincrement=True),
    sa.Column("user_id", sa.BigInteger, index=True),
    sa.Column("chat_id", sa.BigInteger, index=True),
    sa.Column("title", sa.Text),
    sa.Column("source", sa.Text),
    sa.Column("url", sa.Text),
    sa.Column("manga", sa.JSON),
    sa.Column("backups", sa.JSON, default=list),
    sa.Column("last_number", sa.Float, nullable=True),
    sa.Column("last_url", sa.Text, default=""),
    sa.Column("paused", sa.Boolean, default=False),
    sa.Column("opts", sa.JSON, default=dict),
    sa.Column("created", sa.BigInteger, default=0),
    sa.Column("checked", sa.BigInteger, default=0),
    sa.Column("next_check", sa.BigInteger, default=0, index=True),
    sa.Column("fails", sa.Integer, default=0),
    sa.Column("error", sa.Text, default=""),
    sa.UniqueConstraint("user_id", "chat_id", "source", "url", name="mb_tracks_once"),
)
sent = sa.Table(
    "mb_sent", meta,
    sa.Column("track_id", sa.BigInteger, primary_key=True, autoincrement=False),
    sa.Column("ident", sa.String(64), primary_key=True),
    sa.Column("at", sa.BigInteger, default=0),
)
files = sa.Table(
    "mb_files", meta,
    sa.Column("key", sa.String(64), primary_key=True),
    sa.Column("file_id", sa.Text),
    sa.Column("unique_id", sa.String(64), index=True),
    sa.Column("name", sa.Text),
    sa.Column("size", sa.BigInteger, default=0),
    sa.Column("pages", sa.Integer, default=0),
    sa.Column("chat_id", sa.BigInteger, default=0),  # where a copy can be read again
    sa.Column("message_id", sa.BigInteger, default=0),
    sa.Column("at", sa.BigInteger, default=0),
)
pics = sa.Table(
    "mb_pics", meta,
    sa.Column("key", sa.String(64), primary_key=True),
    sa.Column("data", sa.LargeBinary),
)
tasks = sa.Table(
    "mb_tasks", meta,
    sa.Column("id", Big, primary_key=True, autoincrement=True),
    sa.Column("user_id", sa.BigInteger, index=True),
    sa.Column("chat_id", sa.BigInteger),
    sa.Column("track_id", sa.BigInteger, default=0),
    sa.Column("ident", sa.Text, default=""),
    sa.Column("prio", sa.Integer, default=0),
    sa.Column("payload", sa.JSON),
    sa.Column("at", sa.BigInteger, default=0),
)
refs = sa.Table(
    "mb_refs", meta,
    sa.Column("id", sa.String(16), primary_key=True),
    sa.Column("data", sa.JSON),
    sa.Column("at", sa.BigInteger, default=0, index=True),
)
channels = sa.Table(
    "mb_channels", meta,
    sa.Column("user_id", sa.BigInteger, primary_key=True, autoincrement=False),
    sa.Column("chat_id", sa.BigInteger, primary_key=True, autoincrement=False),
    sa.Column("title", sa.Text, default=""),
    sa.Column("username", sa.Text, default=""),
    sa.Column("at", sa.BigInteger, default=0),
)
deletes = sa.Table(
    "mb_deletes", meta,
    sa.Column("chat_id", sa.BigInteger, primary_key=True, autoincrement=False),
    sa.Column("message_id", sa.BigInteger, primary_key=True, autoincrement=False),
    sa.Column("at", sa.BigInteger, index=True),
)
conf = sa.Table(
    "mb_conf", meta,
    sa.Column("key", sa.String(64), primary_key=True),
    sa.Column("value", sa.JSON),
)

_engine: AsyncEngine | None = None
_users: dict[int, dict] = {}
_conf: dict[str, Any] = {}


def now() -> int:
    return int(time.time())


# ------------------------------------------------------------------ connection
def _address(url: str) -> tuple:
    """Turn a hosting provider's address into what the drivers accept."""
    if not url:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        return f"sqlite+aiosqlite:///{config.DATA_DIR / 'bot.db'}", {}
    if url.startswith("mongodb"):
        raise SystemExit(
            "DATABASE_URL points to MongoDB. This bot needs PostgreSQL, "
            "or leave it empty to use a SQLite file."
        )
    parts = urlsplit(url)
    if parts.scheme.startswith("sqlite"):
        return "sqlite+aiosqlite" + url[len(parts.scheme):], {}
    options: dict[str, Any] = {}
    query = []
    for key, value in parse_qsl(parts.query):
        if key == "sslmode":
            if value in ("require", "verify-ca", "verify-full", "prefer"):
                options["ssl"] = "require" if value != "prefer" else "prefer"
        elif key != "channel_binding":
            query.append((key, value))
    if parts.port == 6543 or "pooler" in (parts.hostname or ""):
        options["statement_cache_size"] = 0  # transaction poolers cannot keep prepared statements
    return urlunsplit(("postgresql+asyncpg", parts.netloc, parts.path, urlencode(query), "")), options


async def open(url: str | None = None) -> None:
    global _engine
    address, options = _address(config.DATABASE_URL if url is None else url)
    settings: dict[str, Any] = {"connect_args": options}
    if address.startswith("postgresql"):
        settings.update(pool_size=10, max_overflow=10, pool_pre_ping=True, pool_recycle=1800)
    _engine = create_async_engine(address, **settings)
    _users.clear()
    _conf.clear()
    async with _engine.begin() as con:
        if address.startswith("sqlite"):
            await con.exec_driver_sql("PRAGMA journal_mode=WAL")
        await con.run_sync(meta.create_all)
        for row in (await con.execute(sa.select(conf))).mappings():
            _conf[row["key"]] = row["value"]
    log.info("database ready (%s)", address.split("+")[0])


async def close() -> None:
    global _engine
    if _engine is not None:
        await _engine.dispose()
        _engine = None


async def _run(statement) -> Any:
    async with _engine.begin() as con:
        return await con.execute(statement)


async def _all(statement) -> list[dict]:
    async with _engine.connect() as con:
        return [dict(row) for row in (await con.execute(statement)).mappings()]


async def _one(statement) -> dict | None:
    rows = await _all(statement.limit(1))
    return rows[0] if rows else None


async def _count(table, *where) -> int:
    async with _engine.connect() as con:
        return int((await con.execute(sa.select(sa.func.count()).select_from(table).where(*where))).scalar() or 0)


def _insert(table):
    return (postgresql if _engine.dialect.name == "postgresql" else sqlite).insert(table)


async def _upsert(table, values: dict, update: Iterable[str] | None = None) -> None:
    keys = [c.name for c in table.primary_key.columns]
    statement = _insert(table).values(**values)
    fields = {k: values[k] for k in (update if update is not None else values) if k not in keys}
    if fields:
        statement = statement.on_conflict_do_update(index_elements=keys, set_=fields)
    else:
        statement = statement.on_conflict_do_nothing(index_elements=keys)
    await _run(statement)


# ------------------------------------------------------------------ users
async def user(uid: int) -> dict:
    """The user's row, with settings. Unknown users get an unsaved default row."""
    row = _users.get(uid)
    if row is None:
        row = await _one(sa.select(users).where(users.c.id == uid))
        if row is None:
            return {
                "id": uid, "name": "", "username": "", "joined": 0, "banned": False, "ban_reason": "",
                "admin": False, "premium_until": 0, "token_until": 0, "settings": {},
            }
        row["settings"] = dict(row["settings"] or {})
        if len(_users) > 5000:
            _users.clear()
        _users[uid] = row
    return row


async def seen(uid: int, name: str, username: str) -> bool:
    """Remember a user. True when they are new."""
    row = await user(uid)
    if not row["joined"]:
        fresh = {**row, "name": name, "username": username, "joined": now()}
        await _upsert(users, fresh, ("name", "username", "joined"))
        _users.pop(uid, None)
        return True
    if (row["name"], row["username"]) != (name, username):
        await set_user(uid, name=name, username=username)
    return False


async def set_user(uid: int, **fields) -> None:
    row = {**await user(uid), **fields}
    if not row["joined"]:
        row["joined"] = now()
        fields["joined"] = row["joined"]
    await _upsert(users, row, tuple(fields))
    _users[uid] = row


async def settings(uid: int) -> dict:
    return (await user(uid))["settings"]


async def set_setting(uid: int, key: str, value: Any) -> dict:
    current = dict(await settings(uid))
    if value is None:
        current.pop(key, None)
    else:
        current[key] = value
    await set_user(uid, settings=current)
    return current


async def user_ids() -> list[int]:
    return [row["id"] for row in await _all(sa.select(users.c.id).where(users.c.banned.is_(False)))]


async def list_users(*where) -> list[dict]:
    return await _all(sa.select(users).where(*where).order_by(users.c.joined))


async def find_user(text: str) -> int | None:
    text = str(text).strip().lstrip("@")
    if text.lstrip("-").isdigit():
        return int(text)
    row = await _one(sa.select(users.c.id).where(sa.func.lower(users.c.username) == text.lower()))
    return row["id"] if row else None


async def drop_user(uid: int) -> int:
    rows = await _all(sa.select(tracks.c.id).where(tracks.c.user_id == uid))
    for row in rows:
        await del_track(row["id"])
    for table in (tasks, channels):
        await _run(sa.delete(table).where(table.c.user_id == uid))
    await _run(sa.delete(users).where(users.c.id == uid))
    _users.pop(uid, None)
    return len(rows)


# ------------------------------------------------------------------ global settings
def get(key: str, default: Any = None) -> Any:
    value = _conf.get(key)
    return default if value is None else value


async def put(key: str, value: Any) -> None:
    if value is None:
        _conf.pop(key, None)
        await _run(sa.delete(conf).where(conf.c.key == key))
    else:
        _conf[key] = value
        await _upsert(conf, {"key": key, "value": value})


# ------------------------------------------------------------------ button payloads
_refs: dict[str, Any] = {}


async def put_refs(items: dict[str, Any]) -> None:
    """Remember what short button codes stand for, so buttons survive a restart."""
    fresh = {k: v for k, v in items.items() if _refs.get(k) != v}
    if len(_refs) > 20000:  # evict the oldest half; hot button refs stay cached
        for stale in list(_refs)[:10000]:
            _refs.pop(stale, None)
    _refs.update(items)
    if not fresh:
        return
    stamp = now()
    statement = _insert(refs)
    statement = statement.on_conflict_do_update(
        index_elements=["id"], set_={"data": statement.excluded.data, "at": statement.excluded.at}
    )
    rows = [{"id": k, "data": v, "at": stamp} for k, v in fresh.items()]
    async with _engine.begin() as con:
        for start in range(0, len(rows), 200):
            await con.execute(statement, rows[start:start + 200])


async def ref(key: str) -> Any:
    if key in _refs:
        return _refs[key]
    row = await _one(sa.select(refs.c.data).where(refs.c.id == key))
    if row:
        _refs[key] = row["data"]
        return row["data"]
    return None


async def batch_refs(ids: list[str]) -> dict[str, Any]:
    """Many refs in one query (a results page used to ask one by one)."""
    missing = [i for i in ids if i not in _refs]
    if missing:
        if len(_refs) > 20000:
            _refs.clear()
        for row in await _all(sa.select(refs).where(refs.c.id.in_(missing))):
            _refs[row["id"]] = row["data"]
    return {i: _refs[i] for i in ids if i in _refs}


# ------------------------------------------------------------------ tracked manga
async def add_track(**values) -> tuple:
    """(row, created). The same manga for the same chat is only added once."""
    same = sa.and_(*(tracks.c[k] == values[k] for k in ("user_id", "chat_id", "source", "url")))
    row = await _one(sa.select(tracks).where(same))
    if row:
        return row, False
    values.setdefault("created", now())
    await _run(_insert(tracks).values(**values).on_conflict_do_nothing())
    return await _one(sa.select(tracks).where(same)), True


async def track(tid: int) -> dict | None:
    return await _one(sa.select(tracks).where(tracks.c.id == tid))


async def find_track(uid: int, chat: int, source: str, url: str) -> dict | None:
    return await _one(sa.select(tracks).where(
        tracks.c.user_id == uid, tracks.c.chat_id == chat, tracks.c.source == source, tracks.c.url == url))


async def user_tracks(uid: int) -> list[dict]:
    return await _all(sa.select(tracks).where(tracks.c.user_id == uid).order_by(sa.func.lower(tracks.c.title)))


async def chat_tracks(chat: int) -> list[dict]:
    return await _all(sa.select(tracks).where(tracks.c.chat_id == chat))


async def due_tracks(limit: int = 60) -> list[dict]:
    return await _all(
        sa.select(tracks).where(tracks.c.paused.is_(False), tracks.c.next_check <= now())
        .order_by(tracks.c.next_check).limit(limit))


async def same_manga(source: str, url: str) -> list[dict]:
    return await _all(sa.select(tracks).where(
        tracks.c.source == source, tracks.c.url == url, tracks.c.paused.is_(False)))


async def set_track(tid: int, **fields) -> None:
    await _run(sa.update(tracks).where(tracks.c.id == tid).values(**fields))


async def del_track(tid: int) -> None:
    await _run(sa.delete(sent).where(sent.c.track_id == tid))
    await _run(sa.delete(tasks).where(tasks.c.track_id == tid))
    await _run(sa.delete(tracks).where(tracks.c.id == tid))


async def was_sent(tid: int) -> set:
    return {row["ident"] for row in await _all(sa.select(sent.c.ident).where(sent.c.track_id == tid))}


async def forget_sent(tid: int) -> None:
    await _run(sa.delete(sent).where(sent.c.track_id == tid))


async def mark_sent(tid: int, idents: Iterable[str]) -> None:
    for ident in idents:
        await _upsert(sent, {"track_id": tid, "ident": ident[:64], "at": now()}, ())


# ------------------------------------------------------------------ files already on Telegram
async def cached(key: str) -> dict | None:
    return await _one(sa.select(files).where(files.c.key == key))


async def cache_file(key: str, file_id: str, unique_id: str, name: str, size: int, pages: int,
                     chat: int = 0, message: int = 0) -> None:
    await _upsert(files, {
        "key": key, "file_id": file_id, "unique_id": unique_id, "name": name,
        "size": size, "pages": pages, "chat_id": chat, "message_id": message, "at": now()})


async def forget_file(unique_id: str = "", key: str = "") -> int:
    where = files.c.key == key if key else files.c.unique_id == unique_id
    return (await _run(sa.delete(files).where(where))).rowcount


# ------------------------------------------------------------------ pictures users set
async def put_pic(key: str, data: bytes | None) -> None:
    if data is None:
        await _run(sa.delete(pics).where(pics.c.key == key))
    else:
        await _upsert(pics, {"key": key, "data": data})


async def pic(key: str) -> bytes | None:
    row = await _one(sa.select(pics.c.data).where(pics.c.key == key))
    return bytes(row["data"]) if row else None


# ------------------------------------------------------------------ queue
async def add_task(**values) -> int:
    values.setdefault("at", now())
    return (await _run(sa.insert(tasks).values(**values))).inserted_primary_key[0]


async def all_tasks() -> list[dict]:
    return await _all(sa.select(tasks).order_by(tasks.c.id))


async def del_task(tid: int) -> None:
    await _run(sa.delete(tasks).where(tasks.c.id == tid))


# ------------------------------------------------------------------ channels
async def add_channel(uid: int, chat: int, title: str, username: str) -> None:
    await _upsert(channels, {
        "user_id": uid, "chat_id": chat, "title": title, "username": username or "", "at": now()})


async def user_channels(uid: int) -> list[dict]:
    return await _all(sa.select(channels).where(channels.c.user_id == uid).order_by(channels.c.title))


async def channel(chat: int) -> dict | None:
    return await _one(sa.select(channels).where(channels.c.chat_id == chat))


async def chat_owners(chat: int) -> list[int]:
    """Users who added this channel."""
    return [row["user_id"] for row in await _all(sa.select(channels.c.user_id).where(channels.c.chat_id == chat))]


async def del_channel(uid: int, chat: int) -> None:
    await _run(sa.delete(channels).where(channels.c.user_id == uid, channels.c.chat_id == chat))


# ------------------------------------------------------------------ timed deletion
async def delete_later(chat: int, ids: Iterable[int], at: int) -> None:
    for message_id in ids:
        await _upsert(deletes, {"chat_id": chat, "message_id": message_id, "at": at})


async def due_deletes() -> list[dict]:
    return await _all(sa.select(deletes).where(deletes.c.at <= now()).limit(500))


async def done_delete(chat: int, message_id: int) -> None:
    await _run(sa.delete(deletes).where(deletes.c.chat_id == chat, deletes.c.message_id == message_id))


# ------------------------------------------------------------------ housekeeping
TABLES = {t.name: t for t in (users, tracks, sent, files, pics, tasks, refs, channels, deletes, conf)}


async def stats() -> dict[str, int]:
    return {
        "users": await _count(users),
        "banned": await _count(users, users.c.banned.is_(True)),
        "premium": await _count(users, sa.or_(users.c.premium_until == -1, users.c.premium_until > now())),
        "tracks": await _count(tracks),
        "paused": await _count(tracks, tracks.c.paused.is_(True)),
        "manga": len(await _all(sa.select(tracks.c.source, tracks.c.url).distinct())),
        "channels": await _count(channels),
        "files": await _count(files),
        "tasks": await _count(tasks),
        "refs": await _count(refs),
    }


async def clear(what: str) -> int:
    """Empty one of the tables that can be rebuilt."""
    table = {"files": files, "tasks": tasks, "refs": refs}[what]
    if what == "refs":
        _refs.clear()
    return (await _run(sa.delete(table))).rowcount


async def tidy() -> None:
    """Forget button codes nobody has pressed for two months."""
    await _run(sa.delete(refs).where(refs.c.at < now() - 60 * 86400))


async def dump() -> bytes:
    """The whole database (without button codes) as compressed JSON."""
    data = {"version": 1, "at": now()}
    for name, table in TABLES.items():
        if table is not refs:
            data[name] = await _all(sa.select(table))
    for row in data["mb_pics"]:
        row["data"] = base64.b64encode(row["data"]).decode()
    return gzip.compress(json.dumps(data, ensure_ascii=False).encode())


async def restore(blob: bytes) -> dict[str, int]:
    """Merge a backup into the database. Rows from the backup win."""
    data = json.loads(gzip.decompress(blob))
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("this file is not a backup of this bot")
    done = {}
    for row in data.get("mb_pics") or []:
        row["data"] = base64.b64decode(row["data"])
    for name, table in TABLES.items():
        rows = data.get(name) or []
        known = {c.name for c in table.columns}
        for row in rows:
            await _upsert(table, {k: v for k, v in row.items() if k in known})
        if rows:
            done[name.removeprefix("mb_")] = len(rows)
    if _engine.dialect.name == "postgresql":
        for table in (tracks, tasks):  # continue numbering after the restored rows
            await _run(sa.text(
                f"SELECT setval(pg_get_serial_sequence('{table.name}', 'id'), "
                f"GREATEST((SELECT COALESCE(MAX(id), 1) FROM {table.name}), 1))"))
    _users.clear()
    _conf.clear()
    for row in await _all(sa.select(conf)):
        _conf[row["key"]] = row["value"]
    return done
