"""Global bot mode: manga downloader or anime downloader (owner-switchable)."""

from __future__ import annotations

import config
from . import db

MODES = ("manga", "anime")
DEFAULT = getattr(config, "BOT_MODE", "manga") if getattr(config, "BOT_MODE", "manga") in MODES else "manga"
LABELS = {"manga": "📖 Manga downloader", "anime": "🎬 Anime downloader"}


def current() -> str:
    value = db.get("mode") or DEFAULT
    return value if value in MODES else DEFAULT


async def set_mode(value: str) -> str:
    value = (value or "").strip().lower()
    if value not in MODES:
        raise ValueError("mode must be manga or anime")
    await db.put("mode", value)
    return value


def label(value: str | None = None) -> str:
    return LABELS.get(value or current(), LABELS["manga"])
