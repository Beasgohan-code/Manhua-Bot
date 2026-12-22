"""Everything the bot reads from the environment (or from a .env file)."""

import os
from pathlib import Path
from typing import List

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


def _ids(*names: str) -> List[int]:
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

OWNERS = _ids("OWNER_ID", "OWNER")  # Manhwa-Bot called it OWNER
ADMINS = _ids("ADMINS")
OWNER_SHELL = _flag("OWNER_SHELL", default=True)

DATA_DIR = Path(_text("DATA_DIR", default=str(ROOT / "data"))).expanduser()
DATABASE_URL = _text("DATABASE_URL", "DB_URL", "MONGO_DB_URI")  # a Mongo address gets a clear refusal in db.py

LOG_CHAT = chat_ref(_text("LOG_GROUP", "LOG_CHANNEL")) if _text("LOG_GROUP", "LOG_CHANNEL") else None
# Manhwa-Bot's channels: a copy of every file goes to CONSTANT_DUMP_CHANNEL, and the bot
# announces itself in UPDATE_CHANNEL on start. Both are the operator's own choice.
CONSTANT_DUMP = chat_ref(_text("CONSTANT_DUMP_CHANNEL")) if _text("CONSTANT_DUMP_CHANNEL") else None
UPDATE_CHANNEL = chat_ref(_text("UPDATE_CHANNEL")) if _text("UPDATE_CHANNEL") else None
FSUB = [ref for ref in map(chat_ref, _text("FSUB_CHANNELS", "FORCE_SUB_CHANNEL").replace(",", " ").split()) if ref]
FSUB_TEXT = _text("FORCE_SUB_TEXT")  # Manhwa-Bot let the owner word the join page
PRIVATE = _flag("PRIVATE_MODE", "IS_PRIVATE")

# Link shortener: address with {} where the link goes, e.g. https://site.com/api?api=KEY&url={}
SHORTENER = _text("SHORTENER_API", "SHORTENER")
TOKEN_HOURS = _int("TOKEN_HOURS", "DURATION", default=20)

WORKERS = max(1, _int("WORKERS", default=3))
PAGE_WORKERS = max(1, _int("PAGE_WORKERS", default=8))
FREE_LANES = max(1, _int("FREE_JOBS", default=1))
PREMIUM_LANES = max(1, _int("PREMIUM_JOBS", default=3))
FREE_QUEUE = _int("FREE_QUEUE", default=50)
CHECK_MINUTES = max(5, _int("CHECK_MINUTES", default=15))

PREMIUM_EMOJI = _flag("PREMIUM_EMOJI", default=True)
PROXY = _text("PROXY_URL")
PORT = _int("PORT")
SUPPORT = _text("SUPPORT_URL")
START_PIC = _text("START_PIC", default=str(ROOT / "assets" / "start.jpg"))


def missing() -> List[str]:
    need = {"API_ID": API_ID, "API_HASH": API_HASH, "BOT_TOKEN": BOT_TOKEN, "OWNER_ID": OWNERS}
    return [name for name, value in need.items() if not value]
