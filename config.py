"""Everything the bot reads from the environment (or from a .env file)."""

import os
import random
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent


def _load_dotenv() -> None:
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key.strip().removeprefix("export ").strip(), value)


_load_dotenv()


def _text(*names: str, default: str = "") -> str:
    for name in names:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return default


def _int(*names: str, default: int = 0) -> int:
    try:
        return int(_text(*names))
    except ValueError:
        return default


def _flag(*names: str, default: bool = False) -> bool:
    value = _text(*names).lower()
    return default if not value else value in ("1", "true", "yes", "on")


def _ids(*names: str) -> list[int]:
    out = []
    for part in _text(*names).replace(",", " ").split():
        try:
            out.append(int(part))
        except ValueError:
            pass
    return out


def chat_ref(value: str):
    """``-100123`` -> int, ``@name`` or ``https://t.me/name`` -> ``name``."""
    value = str(value).strip().rstrip("/")
    if value.lstrip("-").isdigit():
        return int(value)
    return value.split("/")[-1].lstrip("@") or None


API_ID = _int("API_ID")
API_HASH = _text("API_HASH")
BOT_TOKEN = _text("BOT_TOKEN")

OWNERS = _ids("OWNER_ID", "OWNER")
ADMINS = _ids("ADMINS")
OWNER_SHELL = _flag("OWNER_SHELL", default=True)

DATA_DIR = Path(_text("DATA_DIR", default=str(ROOT / "data"))).expanduser()
DATABASE_URL = _text("DATABASE_URL", "DB_URL", "MONGO_DB_URI")  # a Mongo address gets a clear refusal in db.py

LOG_CHAT = chat_ref(_text("LOG_GROUP", "LOG_CHANNEL")) if _text("LOG_GROUP", "LOG_CHANNEL") else None
# Operator channels: a copy of every file goes to CONSTANT_DUMP_CHANNEL, and the bot
# announces itself in UPDATE_CHANNEL on start. Both are the operator's own choice.
CONSTANT_DUMP = chat_ref(_text("CONSTANT_DUMP_CHANNEL")) if _text("CONSTANT_DUMP_CHANNEL") else None
# Updates channel: @ChisaUpdates by default. Set UPDATE_CHANNEL=off to silence the start post.
_upd = _text("UPDATE_CHANNEL", default="@ChisaUpdates")
UPDATE_CHANNEL = None if _upd.lower() in ("off", "none", "-") else chat_ref(_upd)
# /update from a repository other than this checkout's own remote: fetch it and reset to it.
UPSTREAM_REPO = _text("UPSTREAM_REPO")
UPSTREAM_BRANCH = _text("UPSTREAM_BRANCH", default="main")
GITHUB_EMAIL = _text("GITHUB_EMAIL", default="bot@example.com")
GITHUB_USERNAME = _text("GITHUB_USERNAME", default="manhua-bot")
def _fsub_pair(part: str) -> tuple[str | None, Any]:
    """``Label:@name`` or ``Label:-100...`` -> (label, ref); a plain ref -> (None, ref)."""
    if "://" not in part and ":" in part:
        label, _, ref = part.rpartition(":")
        if label.strip() and ref and "/" not in ref and re.fullmatch(r"@?-?\w+", ref):
            return label.strip(), chat_ref(ref)
    return None, chat_ref(part)


FSUB = [pair for pair in (_fsub_pair(p) for p in _text("FSUB_CHANNELS", "FORCE_SUB_CHANNEL").replace(",", " ").split())
        if pair[1]]
FSUB_TEXT = _text("FORCE_SUB_TEXT")  # the owner can word the join page


def _proxy_url(part: str) -> str | None:
    """One proxy in any common spelling -> a URL, or None.

    Accepts full URLs, ``user:pass@host:port``, ``host:port:user:pass``
    and plain ``host:port``."""
    part = (part or "").strip()
    if not part:
        return None
    if "://" in part:
        return part
    if "@" in part:
        return "http://" + part
    fields = part.split(":")
    if len(fields) == 4:
        host, port, user, password = fields
        return f"http://{user}:{password}@{host}:{port}"
    if len(fields) == 2:
        return "http://" + part
    return None


# Outbound proxies for sites that block this host's IP: PROXIES env,
# space/comma separated, any spelling above. One is picked at random per
# session/download so a dead proxy never sticks forever.
PROXIES = [url for url in (_proxy_url(p) for p in _text("PROXIES", "PROXY_URL", "PROXY").replace(",", " ").split()) if url]


def proxy_url() -> str | None:
    return random.choice(PROXIES) if PROXIES else None
PRIVATE = _flag("PRIVATE_MODE", "IS_PRIVATE")
# Wording for two special pages; the operator can replace either through the environment.
BYPASS_TXT = _text("BYPASS_TXT", default=(
    "<blockquote><b>🔑 That unlock link doesn't count</b></blockquote>\n"
    "<blockquote>It was already opened, opened too quickly, or opened by someone else. "
    "Please request a fresh link and open it yourself — skipping tools and shared links "
    "don't work.</blockquote>"))
ADMIN_MODE_TXT = _text("ADMIN_MODE_TXT", default=(
    "<blockquote><b>🔒 Admin mode</b></blockquote>\n"
    "<blockquote>This bot is private right now — only premium users and admins can use it. "
    "Please try again later.</blockquote>"))
# Health logs to the owners: a report on start, a note when going offline, then every HEALTH_HOURS.
HEALTH_LOGS = _flag("HEALTH_LOGS", default=True)
# Owner DM event feed: new user / channel / group / follow / errors with full details.
OWNER_EVENTS = _flag("OWNER_EVENTS", default=True)
HEALTH_HOURS = max(1, _int("HEALTH_HOURS", default=6))

# Link shortener: address with {} where the link goes, e.g. https://site.com/api?api=KEY&url={}
SHORTENER = _text("SHORTENER_API", "SHORTENER")
TOKEN_HOURS = _int("TOKEN_HOURS", "DURATION", default=20)

def parse_limit_mb(text: str) -> int | None:
    """A cgroup memory limit in bytes ("max" or a huge sentinel when there is none) -> MB."""
    text = (text or "").strip()
    if not text.isdigit():
        return None
    mb = int(text) // (1024 * 1024)
    return mb if 0 < mb <= 1_000_000 else None


def cgroup_limit_mb() -> int | None:
    """The RAM this process is allowed (Render/Docker), if the host says so."""
    for path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            found = parse_limit_mb(Path(path).read_text(encoding="utf-8"))
        except OSError:
            found = None
        if found:
            return found
    return None


def clamp_workers(limit_mb: int, workers: int, pages: int) -> tuple[int, int]:
    """Fewer download workers on small boxes, so page pictures cannot pile up in RAM."""
    if limit_mb <= 256:
        return max(1, min(workers, 1)), max(1, min(pages, 2))
    if limit_mb <= 512:
        return max(1, min(workers, 2)), max(1, min(pages, 2))
    if limit_mb <= 1024:
        return max(1, min(workers, 3)), max(1, min(pages, 6))
    return workers, pages


def clamp_search(limit_mb: int, lanes: int) -> int:
    """How many sites one search may ask at the same time on this host."""
    if limit_mb <= 256:
        return max(1, min(lanes, 8))
    if limit_mb <= 512:
        return max(1, min(lanes, 16))
    if limit_mb <= 1024:
        return max(1, min(lanes, 32))
    return lanes


def clamp_watch(limit_mb: int, lanes: int = 6) -> int:
    """How many followed-title checks may run at once on this host."""
    if limit_mb <= 256:
        return max(1, min(lanes, 2))
    if limit_mb <= 512:
        return max(1, min(lanes, 3))
    if limit_mb <= 1024:
        return max(1, min(lanes, 6))
    return lanes


def clamp_check(limit_mb: int, checks: int = 12) -> int:
    """How many site health checks may run at once on this host."""
    if limit_mb <= 256:
        return max(1, min(checks, 3))
    if limit_mb <= 512:
        return max(1, min(checks, 4))
    if limit_mb <= 1024:
        return max(1, min(checks, 8))
    return checks


def heavy_fragments(limit_mb: int) -> int:
    """yt-dlp concurrent fragment downloads that fit this host's RAM."""
    if limit_mb <= 256:
        return 1
    if limit_mb <= 512:
        return 2
    return 4


def aria2_conns(limit_mb: int) -> int:
    """aria2 connections per download that fit this host's RAM."""
    if limit_mb <= 256:
        return 2
    if limit_mb <= 512:
        return 4
    if limit_mb <= 1024:
        return 8
    return 8


def transmissions(limit_mb: int) -> int:
    """Telegram uploads/downloads in flight at once that fit this host's RAM."""
    if limit_mb <= 256:
        return 1
    if limit_mb <= 512:
        return 2
    if limit_mb <= 1024:
        return 3
    return 4


def clamp_scrape_threads(limit_mb: int, threads: int) -> int:
    """Blocking scraper requests run in threads; keep the pool small on free hosts."""
    if limit_mb <= 256:
        return max(4, min(threads, 12))
    if limit_mb <= 512:
        return max(8, min(threads, 20))
    if limit_mb <= 1024:
        return max(8, min(threads, 40))
    return threads


# Memory safety: MEMORY_LIMIT_MB=0 detects the host limit (cgroup), else 512 (Render free).
MEMORY_WATCHDOG = _flag("MEMORY_WATCHDOG", default=True)
MEMORY_LIMIT_MB = _int("MEMORY_LIMIT_MB", default=0)
MEMORY_LIMIT = MEMORY_LIMIT_MB or cgroup_limit_mb() or 512

WORKERS = max(1, _int("WORKERS", default=3))
PAGE_WORKERS = max(1, _int("PAGE_WORKERS", default=8))
WORKERS, PAGE_WORKERS = clamp_workers(MEMORY_LIMIT, WORKERS, PAGE_WORKERS)
SEARCH_WORKERS = max(1, _int("SEARCH_WORKERS", default=32))
SEARCH_WORKERS = clamp_search(MEMORY_LIMIT, SEARCH_WORKERS)
SCRAPE_THREADS = max(4, _int("SCRAPE_THREADS", default=64))
SCRAPE_THREADS = clamp_scrape_threads(MEMORY_LIMIT, SCRAPE_THREADS)
FREE_LANES = max(1, _int("FREE_JOBS", default=1))
PREMIUM_LANES = max(1, _int("PREMIUM_JOBS", default=3))
FREE_QUEUE = _int("FREE_QUEUE", default=50)
CHECK_MINUTES = max(5, _int("CHECK_MINUTES", default=15))
BOT_MODE = _text("BOT_MODE", default="manga").strip().lower()
if BOT_MODE not in ("manga", "anime"):
    BOT_MODE = "manga"
RECENT_SEARCHES = max(0, _int("RECENT_SEARCHES", default=8))
STARTUP_GRACE_SECONDS = max(0, _int("STARTUP_GRACE_SECONDS", default=5))
JOB_CRASH_LIMIT = max(1, _int("JOB_CRASH_LIMIT", default=3))
JOB_CRASH_WINDOW_SECONDS = max(60, _int("JOB_CRASH_WINDOW_SECONDS", default=900))
BOOT_LOOP_LIMIT = max(2, _int("BOOT_LOOP_LIMIT", default=3))
BOOT_LOOP_WINDOW_SECONDS = max(60, _int("BOOT_LOOP_WINDOW_SECONDS", default=900))  # one crash cycle is ~90s+: the window must span several

PREMIUM_EMOJI = _flag("PREMIUM_EMOJI", default=True)
PROXY = _text("PROXY_URL")
PORT = _int("PORT")
# Support chat: @ChisaSupport by default. Set SUPPORT_URL=off to hide the buttons.
SUPPORT = _text("SUPPORT_URL", default="https://t.me/ChisaSupport")
if SUPPORT.lower() in ("off", "none", "-"):
    SUPPORT = ""

# Web app + dashboard (manhua/webapp.py, served by keep_alive on the same PORT).
# Point the bot's menu button (BotFather) or the /webapp command at this URL.
WEBAPP_URL = (_text("WEBAPP_URL") or (os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/")
              or "https://manhua-bot.onrender.com")
if not WEBAPP_URL.endswith("/app"):
    WEBAPP_URL += "/app"
# Optional owner-only browser login for the dashboard (UID + this key on the
# login form). The normal path is Telegram Mini App initData, which needs no key.
DASHBOARD_KEY = _text("DASHBOARD_KEY")
# Page pictures: web addresses or local files (set START_PIC/PLAN_PIC/HELP_PIC to change).
# Web ones are loaded by Telegram itself, so no download is needed.
START_PIC = _text("START_PIC", default="https://iili.io/dvYuEtKj.jpg")
PLAN_PIC = _text("PLAN_PIC", default="https://iili.io/omoKzxQ2.jpg")
HELP_PIC = _text("HELP_PIC", default="https://iili.io/XJruKwox.jpg")


def missing() -> list[str]:
    need = {"API_ID": API_ID, "API_HASH": API_HASH, "BOT_TOKEN": BOT_TOKEN, "OWNER_ID": OWNERS}
    return [name for name, value in need.items() if not value]
