"""Admin and owner tools: stats, bans, premium, broadcasting, emoji, shell, restart."""

from __future__ import annotations

import asyncio
import io
import logging
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path

from cbgram.errors import RPCError
from cbgram.types import (
    BotCommand,
    BotCommandScopeAllPrivateChats,
    BotCommandScopeChat,
    BotCommandScopeDefault,
)

import config

from .. import db, engine, jobs, mode, ownerlog, prefs, ui, watch
from .. import restart as restarter
from ..engine import SITES
from ..router import ADMIN, MENU, OWNER, Gone, ask, button, command
from ..text import cut, duration, esc, parse_duration, size_text
from . import start as start_page

log = logging.getLogger("admin")
_STARTED = time.monotonic()
CLEARS = {"files": "Saved files", "tasks": "Queued jobs", "refs": "Old buttons"}


def _person(row: dict) -> str:
    name = esc(cut(row["name"] or "User", 40))
    return f'<a href="https://t.me/{esc(row["username"])}">{name}</a>' if row["username"] else name


async def _who(bot, message, text: str) -> int | None:
    """A user ID or @name from the argument, or the replied-to user."""
    reply = getattr(message, "reply_to_message", None)
    author = getattr(reply, "from_user", None) if reply else None
    token = (text or "").split()[0] if text else ""
    return await db.find_user(token) if token else (author.id if author else None)


async def _named(uid: int) -> str:
    row = await db.user(uid)
    return f"{_person(row)} (<code>{uid}</code>)" if row["joined"] else f"<code>{uid}</code>"


# ------------------------------------------------------------------ stats
@command("health", about="Full health report: database, sites, queue, memory", level=ADMIN, section="Admin")
async def health_command(bot, message, _):
    await ui.send(bot, message.chat.id, await ownerlog.report(bot, "💚 Bot health"))


@command("stats", "admin", "panel", about="Bot and server numbers", level=ADMIN, section="Admin")
@button("stats", level=ADMIN)
async def stats_page(bot, target, *_):
    counts = await db.stats()
    try:
        import psutil

        process = psutil.Process()
        cpu = f"{process.cpu_percent(interval=0.1):.0f}%"
        memory = f"{size_text(process.memory_info().rss)} of {config.MEMORY_LIMIT} MB limit"
        disk = shutil.disk_usage(config.DATA_DIR if config.DATA_DIR.exists() else Path("."))
        space = f"{size_text(disk.free)} free of {size_text(disk.total)} ({100 * disk.used // max(1, disk.total)}% used)"
        cores = psutil.cpu_count() or "?"
        net = psutil.net_io_counters()
        traffic = f"{size_text(net.bytes_sent)} sent, {size_text(net.bytes_recv)} received" if net else None
    except Exception:
        cpu, memory, space, cores, traffic = "?", "?", "?", "?", None
    up = int(time.monotonic() - _STARTED)
    text = ui.head("🔧 Admin") + ui.kv([
        ("Users", counts["users"]), ("Premium", counts["premium"]), ("Banned", counts["banned"] or None),
        ("Following", f"{counts['tracks']} manga ({counts['paused']} paused)"),
        ("Downloading now", len(jobs.running)), ("In the queue", len(jobs.waiting)),
        ("Settings with channels", counts["channels"]), ("Saved files", counts["files"]),
        ("Uptime", duration(up)), ("Memory", memory), ("CPU", cpu), ("Cores", cores), ("Disk", space),
        ("Network", traffic),
        ("Python", platform.python_version()), ("Sites", len(SITES)),
    ])
    await ui.show(bot, target, text, ui.kb(
        [ui.btn("Database", "dbstats", "🗄"), ui.btn("Sites", "sites", "📡")],
        [ui.btn("Premium users", "premiums", "👑"), ui.btn("Banned", "banned", "🚫")],
        [ui.btn("Backup now", "backup", "💾"), ui.btn("Restart", "restart", "🔄", "red")],
        [ui.btn("Home", "home", "🏠")]))


@button("backup", level=ADMIN)
async def backup_now(bot, query, *_):
    await ui.toast(query, "Making the backup…")
    try:
        size = await watch.backup(config.LOG_CHAT or query.from_user.id)
    except RPCError as exc:
        raise Gone(f"I could not send the backup: {esc(str(exc)[:120])}") from None
    await ui.toast(query, f"Backup sent ({size_text(size)})", True)


@button("restart", level=OWNER)
async def restart(bot, target, sure=""):
    if not sure:
        return await ui.show(bot, target, ui.head("🔄 Restart the bot?") + ui.note(
            "Downloads in progress stop. Queued ones are picked up again after the restart."),
            ui.kb([ui.btn("Restart", "restart:1", "🔄", "red"), ui.btn("Cancel", "stats", "🔙")]))
    if hasattr(target, "data"):
        await ui.toast(target, "Restarting…")
    await ui.send(bot, target.from_user.id, ui.note("🔄 Restarting…"))
    asyncio.get_running_loop().call_later(0.5, lambda: asyncio.create_task(_restart(bot)))


async def _restart(bot, reason: str = "restart") -> None:
    await ownerlog.offline(bot, reason)
    try:
        await watch.stop()
        await jobs.stop()
    except Exception:
        log.exception("stopping before restart")
    os.execv(sys.executable, [sys.executable, *sys.argv])


@command("restart", about="Restart the bot process (same code, fresh start)", level=OWNER, section="Owner")
async def restart_command(bot, message, _):
    try:
        sent = await ui.send(bot, message.chat.id, ui.head("🔄 Restarting…") + ui.note(
            "The bot process is restarting now; this message turns into a confirmation when it is back."))
    except Exception:
        sent = None
    if sent is not None:
        restarter.save(sent.chat.id, sent.id)
    await ownerlog.offline(bot, "restart")
    await asyncio.sleep(0.5)  # let the messages above reach Telegram first
    os.chdir(config.ROOT)
    os.execv(sys.executable, [sys.executable, "-B", str(config.ROOT / "bot.py")])


@command("update", "pull", about="Update the bot from GitHub, then restart", level=OWNER, section="Owner")
async def update(bot, message, _):
    status = await ui.send(bot, message.chat.id, ui.note("⬇️ Updating…"))
    out = await asyncio.to_thread(_git_pull)
    if out == _NO_GIT:  # no git usable here (e.g. a slim Docker image): update from a zipball instead
        out = await asyncio.to_thread(_zip_update)
    if out:
        await ui.edit(bot, status, ui.head("❌ Update failed") + ui.note(f"<code>{esc(cut(out, 800))}</code>"))
        return
    await ui.edit(bot, status, ui.note("✅ Updated. Restarting…"))
    await asyncio.sleep(1)
    await _restart(bot, "update")


_NO_GIT = "\0no-git"  # sentinel: git cannot be used here, fall back to the zipball


def _git_pull() -> str:
    def run(*args: str):
        return subprocess.run(["git", *args], cwd=config.ROOT, capture_output=True, text=True, timeout=180)

    try:
        if config.UPSTREAM_REPO:  # update from a repository other than this checkout's own remote
            run("config", "user.email", config.GITHUB_EMAIL)
            run("config", "user.name", config.GITHUB_USERNAME)
            fetched = run("fetch", "--depth=1", config.UPSTREAM_REPO, config.UPSTREAM_BRANCH)
            if fetched.returncode != 0:
                if "not a git repository" in fetched.stderr:
                    return _NO_GIT
                return (fetched.stderr or fetched.stdout)[-1500:]
            done = run("reset", "--hard", "FETCH_HEAD")
        else:
            if not (config.ROOT / ".git").exists():
                return _NO_GIT
            done = run("pull", "--ff-only")
        return "" if done.returncode == 0 else (done.stderr or done.stdout)[-1500:]
    except FileNotFoundError:
        return _NO_GIT  # no git binary in this image at all
    except Exception as exc:
        return str(exc)


def _zipball_url(repo: str, branch: str) -> str:
    """The codeload address of a GitHub repository branch (the address itself when not GitHub)."""
    cleaned = repo.strip().rstrip("/").removesuffix(".git")
    if "github.com/" in cleaned:
        return f"https://codeload.github.com/{cleaned.split('github.com/', 1)[1]}/zip/refs/heads/{branch}"
    return cleaned


def _extract_zipball(data: bytes, dest) -> int:
    """Write a repository zipball over dest, skipping data/, .git and .env; returns the file count."""
    import io
    import zipfile

    changed = 0
    root = Path(dest).resolve()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in archive.infolist():
            parts = Path(info.filename).parts
            if len(parts) < 2 or info.is_dir():
                continue
            rel = Path(*parts[1:])  # drop the "<repo>-<branch>/" top folder
            if rel.parts[0] in ("data", ".git") or rel.name == ".env":
                continue
            target = (root / rel).resolve()
            if root not in target.parents:
                continue  # a crafted "../" entry stays out
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(info))
            changed += 1
    return changed


def _zip_update() -> str:
    """Update without git: download the branch zipball and write it over this checkout."""
    import requests

    repo = config.UPSTREAM_REPO or "https://github.com/Beasgohan-code/Manhua-Bot"
    url = _zipball_url(repo, config.UPSTREAM_BRANCH)
    try:
        reply = requests.get(url, timeout=180, headers={"User-Agent": "ManhuaBot"})
        reply.raise_for_status()
        changed = _extract_zipball(reply.content, config.ROOT)
    except Exception as exc:
        return f"{url}\n{exc}"
    return "" if changed else "the downloaded archive contained no files"


# ------------------------------------------------------------------ database
@command("dbstats", about="Database numbers and what can be cleared", level=ADMIN, section="Admin")
@button("dbstats", level=ADMIN)
async def db_page(bot, target, *_):
    counts = await db.stats()
    text = ui.head("🗄 Database") + ui.kv([
        ("Users", counts["users"]), ("Followed manga", counts["tracks"]), ("Different manga", counts["manga"]),
        ("Saved files", counts["files"]), ("Queued jobs", counts["tasks"]), ("Old buttons", counts["refs"]),
        ("Channels", counts["channels"]),
        ("Total rows", sum(counts.values())),
    ]) + ui.note("Clearing is safe: saved files are made again, jobs wait no longer, old buttons stop working. "
                "Users and followed manga are never cleared here.")
    await ui.show(bot, target, text, ui.kb(
        *ui.rows([ui.btn(f"Clear {name.lower()}", f"dbc:{key}", "🗑", "red") for key, name in CLEARS.items()], 3),
        [ui.btn("Back", "stats", "🔙")]))


@button("dbc", level=OWNER)
async def db_clear(bot, query, what):
    if what not in CLEARS:
        return
    await ui.show(bot, query, ui.head(f"🗑 Clear {CLEARS[what].lower()}?") + ui.note(
        "This cannot be undone."), ui.kb(
        [ui.btn("Yes, clear", f"dby:{what}", "🗑", "red"), ui.btn("Cancel", "dbstats", "🔙")]))


@button("dby", level=OWNER)
async def db_cleared(bot, query, what):
    if what not in CLEARS:
        return
    if what == "tasks":  # the workers hold copies; stop them first
        await jobs.cancel(*[t for t in jobs.of_user(query.from_user.id)])
        await jobs.cancel(*jobs.waiting)
    count = await db.clear(what)
    await ui.toast(query, f"Cleared {count}")
    await db_page(bot, query)


# ------------------------------------------------------------------ sites
@command("sites", "site_status", about="Which sites answer right now", section="Reading", mode="manga")
@button("sites")
async def sites_page(bot, target, *_):
    down = db.get("down") or {}
    lines = []
    for site in SITES.values():
        if engine.health.is_down(site.key):
            lines.append((f"<b>{esc(site.name)}</b>", "🔴", esc(cut(engine.health.error.get(site.key) or down.get(site.key, ""), 60))))
    works = len(SITES) - len(lines)
    text = ui.head("📡 Sites") + ui.note(
        f"<b>{works} of {len(SITES)}</b> sites answered lately." +
        ("" if lines else " Every site I know is working."))
    if lines:
        text += ui.table(("Site", "", "Last problem"), lines[:30])
        if len(lines) > 30:
            text += ui.foot(f"and {len(lines) - 30} more")
    checked = db.get("checked") or 0
    text += ui.foot("Last full check: " + (f'<tg-time unix="{checked}" format="r">an hour ago</tg-time>' if checked else "never (only counts failures)"))
    buttons = []
    if await prefs.is_admin(target.from_user.id):
        buttons.append([ui.btn("Check all sites now", "sitecheck", "🔄", "blue")])
    await ui.show(bot, target, text, ui.kb(*buttons, [ui.btn("Back", "s:look", "🔙")]))


@command("source", "checksite", about="Check one source's health: /source <name or key>", section="Reading", mode="manga")
async def source_check(bot, message, name):
    wanted = (name or "").strip().lower()
    if not wanted:
        return await ui.send(bot, message.chat.id, ui.note(
            "Send a source name or key: <code>/source asura</code>."))
    site = next((s for s in SITES.values()
                 if s.key.lower() == wanted or s.name.lower() == wanted), None) \
        or next((s for s in SITES.values() if wanted in s.name.lower() or wanted in s.key.lower()), None)
    if site is None:
        return await ui.send(bot, message.chat.id, ui.note(f"No source matches <b>{esc(name)}</b>."))
    status = await ui.send(bot, message.chat.id, ui.note(f"🔎 Checking <b>{esc(site.name)}</b>…"))
    key, ok, detail, seconds = await engine.check_site(site.key)
    text = ui.head(f"📡 {esc(site.name)}") + ui.kv([
        ("Status", "✅ Working" if ok else "🔴 Not answering"),
        ("Detail", esc(detail)),
        ("Took", f"{seconds:.1f}s"),
        ("Sites", f"{len(SITES)} total"),
    ])
    if status is None:
        await ui.send(bot, message.chat.id, text)
    else:
        await ui.edit(bot, status, text)


@button("sitecheck", level=ADMIN)
async def sites_check(bot, query, *_):
    live = ui.Live(bot, query.from_user.id)
    works = 0

    async def progress(result):
        nonlocal works
        if result[1]:
            works += 1
        await live.update(ui.head("📡 Checking sites") +
                          f"<tg-thinking>{works} working so far</tg-thinking>", now=True)

    await live.start(ui.head("📡 Checking sites") + "<tg-thinking>Starting</tg-thinking>")
    try:
        results = await engine.check_all(progress)
        bad = [r for r in results if not r[1]]
        text = ui.head("📡 Checked") + ui.note(f"<b>{len(results) - len(bad)} of {len(results)}</b> sites work.")
        if bad:
            text += ui.table(("Site", "Problem"), [(esc(SITES[k].name), esc(cut(note, 80))) for k, _, note, _ in bad[:30]])
            text += ui.note("Many sites block server IPs (Cloudflare): “no answer from this server” "
                            "usually means blocked here, not dead. Working sites are always tried first.")
        await live.finish(text, ui.kb([ui.btn("Sites", "sites", "📡"), ui.btn("Admin", "stats", "🔧")]))
    finally:
        live.close()


# ------------------------------------------------------------------ bans and users
@command("ban", about="Ban a user: /ban ID [reason], or reply to them", level=ADMIN, section="Admin")
async def ban(bot, message, text):
    uid = await _who(bot, message, text)
    if uid is None:
        return await ui.send(bot, message.chat.id, ui.note("⚠️ Send <code>/ban 123456789 reason</code> or reply to the user."))
    if uid == message.from_user.id or prefs.is_owner(uid):
        return await ui.send(bot, message.chat.id, ui.note("⚠️ Owners cannot be banned."))
    parts = text.split(None, 1)
    reason = parts[1] if len(parts) > 1 and await db.find_user(parts[0]) == uid else ("" if parts and await db.find_user(parts[0]) == uid else text)
    await db.set_user(uid, banned=True, ban_reason=reason[:200])
    await jobs.cancel(*jobs.of_user(uid))
    await ui.send(bot, message.chat.id, ui.note(f"🚫 Banned {await _named(uid)}." +
                                                (f" Reason: {esc(reason)}" if reason else "")))


@command("unban", about="Unban a user", level=ADMIN, section="Admin")
async def unban(bot, message, text):
    uid = await _who(bot, message, text)
    if uid is None:
        return await ui.send(bot, message.chat.id, ui.note("⚠️ Send <code>/unban 123456789</code>."))
    await db.set_user(uid, banned=False, ban_reason="")
    await ui.send(bot, message.chat.id, ui.note(f"✅ Unbanned {await _named(uid)}."))


@command("banned", about="Banned users", level=ADMIN, section="Admin")
@button("banned", level=ADMIN)
async def banned_page(bot, target, *_):
    rows = await db.list_users(db.users.c.banned.is_(True))
    if not rows:
        return await ui.show(bot, target, ui.head("🚫 Banned") + ui.note("Nobody is banned."),
                             ui.kb([ui.btn("Admin", "stats", "🔧")]))
    lines = [(_person(r), f"<code>{r['id']}</code>", esc(cut(r["ban_reason"], 40))) for r in rows[:40]]
    await ui.show(bot, target, ui.head(f"🚫 Banned ({len(rows)})") + ui.table(("User", "ID", "Reason"), lines),
                  ui.kb([ui.btn("Admin", "stats", "🔧")]))


@command("deluser", "delete_user", about="Remove a user and everything of theirs", level=OWNER, section="Owner")
async def del_user(bot, message, text):
    uid = await _who(bot, message, text)
    if uid is None:
        return await ui.send(bot, message.chat.id, ui.note("⚠️ Send <code>/deluser 123456789</code>."))
    if prefs.is_owner(uid):
        return await ui.send(bot, message.chat.id, ui.note("⚠️ Owners cannot be deleted."))
    tracks = len(await db.user_tracks(uid))
    await ui.show(bot, message, ui.head("🗑 Delete this user?") + ui.kv([
        ("User", await _named(uid)), ("Followed manga", tracks)]) + ui.note(
        "Their settings, pictures, channels and followed manga are deleted. This cannot be undone."),
        ui.kb([ui.btn("Delete", f"du:{uid}", "🗑", "red"), ui.btn("Cancel", "noop", "🔙")]))


@button("du", level=OWNER)
async def del_user_now(bot, query, uid):
    uid = int(uid)
    await jobs.cancel(*jobs.of_user(uid))
    for name in prefs.PICTURES:
        await db.put_pic(prefs.pic_key(uid, name), None)
    count = await db.drop_user(uid)
    await ui.toast(query, f"User deleted, {count} followed manga removed")
    await stats_page(bot, query)


@command("add_admin", "del_admin", "remove_admin", about="Make a user an admin, or take it back: /add_admin ID",
         level=OWNER, section="Owner")
async def admin_rights(bot, message, text):
    uid = await _who(bot, message, text)
    if uid is None:
        return await ui.send(bot, message.chat.id, ui.note("⚠️ Send the ID or @name with it."))
    make = "add" in message.text.split()[0].lower()
    if not make and prefs.is_owner(uid):
        return await ui.send(bot, message.chat.id, ui.note("⚠️ Owners are always admins."))
    await db.set_user(uid, admin=make)
    await ui.send(bot, message.chat.id, ui.note(f"{'👑 Admin given to' if make else 'Admin taken from'} {await _named(uid)}."))


# ------------------------------------------------------------------ premium
def _until(text: str, uid: int) -> int:
    seconds = parse_duration(text) if text.strip() else None
    if seconds is None:
        return db.now() + 30 * 86400
    return -1 if seconds < 0 else db.now() + seconds


@command("add_premium", about="Give premium: /add_premium ID [30d|12h|forever]", level=ADMIN, section="Admin")
async def add_premium(bot, message, text):
    parts = text.split()
    uid = await _who(bot, message, parts[0] if parts else "")
    if uid is None:
        return await ui.send(bot, message.chat.id, ui.note("⚠️ Send <code>/add_premium 123456789 30d</code>."))
    until = _until(parts[1] if len(parts) > 1 else "", uid)
    await db.set_user(uid, premium_until=until)
    await ui.send(bot, message.chat.id, ui.note(f"👑 Premium given to {await _named(uid)}" +
                                                (" forever." if until == -1 else f" for {duration(until - db.now())}.")))
    await start_page.thank(uid, until)


@command("del_premium", "remove_premium", about="Take premium away", level=ADMIN, section="Admin")
async def del_premium(bot, message, text):
    uid = await _who(bot, message, text)
    if uid is None:
        return await ui.send(bot, message.chat.id, ui.note("⚠️ Send the ID or @name."))
    await db.set_user(uid, premium_until=0)
    await ui.send(bot, message.chat.id, ui.note(f"Premium taken from {await _named(uid)}."))


@command("premium_users", "premiums", "premium", about="Users with premium", level=ADMIN, section="Admin")
@button("premiums", level=ADMIN)
async def premium_page(bot, target, page="1"):
    rows = [r for r in await db.list_users() if r["premium_until"] == -1 or r["premium_until"] > db.now()]
    if not rows:
        return await ui.show(bot, target, ui.head("👑 Premium") + ui.note("Nobody has premium right now."),
                             ui.kb([ui.btn("Admin", "stats", "🔧")]))
    per = 15
    pages = -(-len(rows) // per)
    number = max(1, min(int(page), pages))
    lines = [(_person(r), "<code>forever</code>" if r["premium_until"] == -1 else duration(r["premium_until"] - db.now()))
             for r in rows[(number - 1) * per:number * per]]
    await ui.show(bot, target, ui.head(f"👑 Premium ({len(rows)})") + ui.table(("User", "Left"), lines),
                  ui.kb(ui.pager(number, pages, lambda n: f"premiums:{n}"), [ui.btn("Admin", "stats", "🔧")]))


@command("del_expired", "del_expired_premium", about="Remove premium that has run out", level=ADMIN, section="Admin")
async def del_expired(bot, message, _):
    gone = 0
    for row in await db.list_users():
        if 0 < row["premium_until"] <= db.now():
            await db.set_user(row["id"], premium_until=0)
            gone += 1
    await ui.send(bot, message.chat.id, ui.note(f"🧹 {gone} expired premium{'s' * (gone != 1)} cleared."))


# ------------------------------------------------------------------ broadcasting
async def _announce(bot, target, source, pin: bool, forward: bool, chat: int) -> None:
    """Copy (or forward) one message to every user. Returns through the status message."""
    ids = await db.user_ids()
    status = await ui.send(bot, chat, ui.note(f"📣 {'Forwarding' if forward else 'Posting'} to {len(ids)} users…"))
    done, blocked, failed = 0, 0, 0
    for uid in ids:
        try:
            sent = await jobs.calm(bot.forward_messages, uid, source.chat.id, source.id) if forward else \
                await jobs.calm(bot.copy_message, uid, source.chat.id, source.id)
            if sent and pin:
                await jobs.calm(bot.pin_chat_message, uid, sent.id)
            done += 1
        except RPCError as exc:
            text = f"{type(exc).__name__}: {exc}"
            if "USER_IS_BLOCKED" in str(exc) or "BOT_WAS_BLOCKED" in str(exc) or "PEER_ID_INVALID" in str(exc):
                blocked += 1
            else:
                failed += 1
                log.info("broadcast to %s: %s", uid, text)
    await ui.edit(bot, status, ui.head("📣 Done") + ui.kv([
        ("Sent", done), ("Blocked the bot", blocked or None), ("Failed", failed or None)]))
    await asyncio.sleep(20)
    try:
        await status.delete()
    except RPCError:
        pass


def _broadcast_command(forward: bool, pin: bool):
    async def handler(bot, message, _):
        reply = message.reply_to_message
        if reply is None:
            async def answer(bot, sent):
                await _announce(bot, message, sent, pin, forward, message.chat.id)

            return await ask(bot, message, ui.head("📣 Broadcasting") + ui.note(
                "Reply next time with /broadcast, or send the message now. It goes to every user."),
                answer)
        await _announce(bot, message, reply, pin, forward, message.chat.id)

    return handler


broadcast = command("broadcast", "b", about="Send a replied message to every user", level=ADMIN, section="Admin")(
    _broadcast_command(False, False))
pbroadcast = command("pbroadcast", "pb", about="Broadcast a replied message and pin it", level=ADMIN, section="Admin")(
    _broadcast_command(False, True))
forward = command("forward", "fd", about="Forward a replied message to every user", level=ADMIN, section="Admin")(
    _broadcast_command(True, False))
pforward = command("pforward", "pfd", about="Forward a replied message and pin it", level=ADMIN, section="Admin")(
    _broadcast_command(True, True))


# ------------------------------------------------------------------ commands menu
@command("setcommands", "cmds", about="Refresh the command menu shown by Telegram", level=OWNER, section="Owner")
async def set_commands(bot, message, _):
    await publish_commands(bot)
    await ui.send(bot, message.chat.id, ui.note("✅ Command menu updated."))


# Well-known aliases are worth a place in Telegram's menu next to their main command.
# Values are (about, mode): a non-empty mode hides the alias in the other mode.
EXTRA_COMMANDS = {"subs": ("Manga you follow", "manga"), "clean_tasks": ("Stop all your downloads", ""),
                  "test_dl": ("Download a chapter by its link", "manga"),
                  "dl": ("Download a chapter by its link", "manga")}


async def publish_commands(bot) -> None:
    """The commands Telegram shows, splitting admin and owner ones by who may press them.

    Commands tagged for the other bot mode (manga/anime) are hidden, so the
    menu only ever shows what the current mode can do."""
    current = mode.current()
    everyone, admins = [], []
    for name, entry in MENU:
        if entry.mode and entry.mode != current:
            continue
        item = BotCommand(name, cut(entry.about, 100))
        (admins if entry.level else everyone).append(item)
    shown = {item.command for item in everyone + admins}
    for name, (about, emode) in EXTRA_COMMANDS.items():
        if name not in shown and not (emode and emode != current):
            everyone.append(BotCommand(name, about))
    sending = [bot.set_bot_commands(everyone, scope=BotCommandScopeDefault()),
               bot.set_bot_commands(everyone, scope=BotCommandScopeAllPrivateChats())]
    if admins:
        people = set(config.OWNERS) | set(config.ADMINS)
        people.update(row["id"] for row in await db.list_users(db.users.c.admin.is_(True)))

        async def one(uid: int) -> None:
            try:
                await bot.set_bot_commands(everyone + admins, scope=BotCommandScopeChat(uid))
            except RPCError:
                pass

        sending += [one(uid) for uid in people]
    await asyncio.gather(*sending)


# ------------------------------------------------------------------ premium emojis
@command("emoji", about="Restyle the bot's emojis, or switch premium ones off", level=OWNER, section="Owner")
async def emoji_command(bot, message, text):
    choice = text.strip().lower()
    if choice in ("off", "no", "disable", "plain"):
        await db.put("premium_emoji", False)
        await db.put("emoji", {})
        ui.emoji.load()
        return await ui.send(bot, message.chat.id, ui.note("Premium emojis are off. Plain ones are used."))
    if choice in ("on", "yes", "enable", "premium"):
        await db.put("premium_emoji", True)
        ui.emoji.load()
        return await ui.send(bot, message.chat.id, ui.note("Premium emojis are on."))
    if choice in ("check", "verify"):
        lost = await ui.emoji.verify(bot)
        return await ui.send(bot, message.chat.id, ui.note(
            f"✅ Checked. {len(lost)} emoji IDs do not exist any more and are not used." if lost
            else "✅ All emoji IDs work."))
    if choice:
        return await _emoji_pack(bot, message, choice)
    shown = ui.table(None, [(esc(k), f"<code>{v}</code>") for k, v in list(ui.emoji.ids.items())[:60]])
    await ui.send(bot, message.chat.id, ui.head("🎨 Premium emojis") + ui.note(
        f"{len(ui.emoji.ids)} emojis are premium right now.\n"
        "Send /emoji <code>off</code> or <code>on</code>, /emoji <code>check</code>, or the link of an emoji pack "
        "(<code>t.me/addemoji/…</code>) to use its emojis everywhere.") + ui.details("Which is which", shown))


async def _emoji_pack(bot, message, value: str) -> None:
    """Use an emoji pack's stickers as the bot's premium emojis, matched by their emoji."""
    name = value.removeprefix("https://t.me/").removeprefix("https://t.me/addemoji/").removeprefix("t.me/addemoji/").strip("/")
    try:
        pack = await bot.get_sticker_set(name)
    except RPCError:
        return await ui.send(bot, message.chat.id, ui.note(f"⚠️ I cannot open the pack <code>{esc(name)}</code>."))
    ids = {}
    for sticker in pack.stickers or []:
        cid = getattr(sticker, "custom_emoji_id", None)
        for symbol in getattr(sticker, "emoji", []) or []:
            if isinstance(symbol, str) and symbol and cid:
                ids[symbol.replace("\ufe0f", "")] = str(cid)
    if not ids:
        return await ui.send(bot, message.chat.id, ui.note("⚠️ That pack has no premium emojis I can use."))
    await db.put("emoji", ids)
    await db.put("premium_emoji", True)
    ui.emoji.load()
    await ui.send(bot, message.chat.id, ui.note(
        f"✅ {len(ids)} emojis now come from <b>{esc(pack.title)}</b>."))


# ------------------------------------------------------------------ owner shell
@command("eval", about="Run Python code as the owner", level=OWNER, section="Owner")
async def eval_command(bot, message, code):
    if not code:
        return await ui.send(bot, message.chat.id, ui.note("Send code with it: <code>/eval 1+1</code>"))
    status = await ui.send(bot, message.chat.id, ui.note("…"))
    out = await asyncio.to_thread(_evaluate, code, {"bot": bot, "message": message, "db": db, "ui": ui, "config": config})
    await ui.edit(bot, status, ui.head("🧪 Result") + f"<pre>{esc(cut(out, 3000))}</pre>")


async def _await_value(coro):
    return await coro


def _evaluate(code: str, env: dict) -> str:
    buffer = io.StringIO()

    class _Out:
        def write(self, text):
            buffer.write(text)

        def flush(self):
            pass

    old = sys.stdout
    try:
        sys.stdout = _Out()
        try:
            value = eval(code, {"__builtins__": __builtins__}, dict(env))
            if asyncio.iscoroutine(value):
                value = asyncio.run(_await_value(value))
        except SyntaxError:
            exec(code, {"__builtins__": __builtins__}, dict(env))
            value = ""
        sys.stdout.flush()
        text = buffer.getvalue().strip()
        return (text + ("\n" if text and value is not None else "") +
                ("" if value is None else repr(value)[:3000])) or "(nothing)"
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"
    finally:
        sys.stdout = old


@command("sh", "shell", "cmd", about="Run a shell command as the owner", level=OWNER, section="Owner")
async def shell_command(bot, message, code):
    if not config.OWNER_SHELL:
        return await ui.send(bot, message.chat.id, ui.note("⚠️ OWNER_SHELL is off in the environment."))
    if not code:
        return await ui.send(bot, message.chat.id, ui.note("Send a command with it."))
    status = await ui.send(bot, message.chat.id, ui.note("…"))
    out = await asyncio.to_thread(_shell, code)
    await ui.edit(bot, status, ui.head("💻 Output") + f"<pre>{esc(cut(out, 3000))}</pre>")


def _shell(code: str) -> str:
    try:
        done = subprocess.run(code, shell=True, cwd=config.ROOT, capture_output=True, text=True, timeout=60)
        return (done.stdout + done.stderr).strip()[:3500] or f"(exit {done.returncode}, no output)"
    except Exception as exc:
        return str(exc)
