"""AniList charts for anime-mode discovery: all-time top, trending and most popular.

Public GraphQL API (https://graphql.anilist.co). Everything degrades gracefully:
any network/parse failure simply returns no rows, and successful charts are
cached in memory for ten minutes so paging around never hammers the API.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import Any

import requests

log = logging.getLogger("anilist")

API = "https://graphql.anilist.co"
HEADERS = {"User-Agent": "ManhuaBot/1.0 (anime charts)", "Accept": "application/json",
           "Content-Type": "application/json"}

QUERY = """
query ($page: Int, $perPage: Int, $sort: [MediaSort]) {
  Page(page: $page, perPage: $perPage) {
    pageInfo { hasNextPage }
    media(type: ANIME, sort: $sort) {
      id
      title { english romaji native }
      averageScore
      seasonYear
      episodes
      format
      coverImage { large }
      genres
    }
  }
}
"""

SORTS = {"top": "SCORE_DESC", "trending": "TRENDING_DESC", "popular": "POPULARITY_DESC"}
LABELS = {"top": "🏆 Top anime of all time", "trending": "🔥 Trending now",
          "popular": "📈 Most popular"}

CACHE_SECONDS = 600
_cache: dict[tuple, tuple[float, list[dict[str, Any]], bool]] = {}


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())


def _parse(payload: Any) -> tuple[list[dict[str, Any]], bool]:
    page = (((payload or {}).get("data") or {}).get("Page") or {})
    has_next = bool((page.get("pageInfo") or {}).get("hasNextPage"))
    out: list[dict[str, Any]] = []
    for media in page.get("media") or []:
        if not isinstance(media, dict):
            continue
        titles = media.get("title") or {}
        title = _clean(titles.get("english") or titles.get("romaji") or titles.get("native"))
        if not title:
            continue
        score = media.get("averageScore")
        out.append({
            "id": media.get("id"),
            "title": title,
            "score": (score / 10) if isinstance(score, (int, float)) and score else None,
            "year": media.get("seasonYear") if isinstance(media.get("seasonYear"), int) else None,
            "episodes": media.get("episodes") if isinstance(media.get("episodes"), int) else None,
            "format": _clean(str(media.get("format") or "").replace("_", " ")),
            "cover": str((media.get("coverImage") or {}).get("large") or ""),
            "genres": [g for g in (media.get("genres") or []) if isinstance(g, str)][:4],
        })
    return out, has_next


def _blocking(kind: str, page: int, per_page: int) -> tuple[list[dict[str, Any]], bool]:
    try:
        reply = requests.post(API, json={"query": QUERY, "variables": {
            "page": page, "perPage": per_page, "sort": [SORTS.get(kind, SORTS["top"])],
        }}, headers=HEADERS, timeout=12)
        if reply.status_code != 200:
            log.debug("anilist %s http %s", kind, reply.status_code)
            return [], False
        return _parse(reply.json())
    except Exception as exc:
        log.debug("anilist %s failed: %r", kind, exc)
        return [], False


async def chart(kind: str = "top", page: int = 1, per_page: int = 20) -> tuple[list[dict[str, Any]], bool]:
    """One page of a chart: ([{id,title,score,year,episodes,format,cover,genres}], has_next)."""
    kind = kind if kind in SORTS else "top"
    page = max(1, int(page or 1))
    key = (kind, page, per_page)
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1], hit[2]
    rows, has_next = await asyncio.to_thread(_blocking, kind, page, per_page)
    if rows:
        _cache[key] = (time.monotonic(), rows, has_next)
    return rows, has_next


async def random_popular() -> dict[str, Any] | None:
    """A random title from the most-popular chart (for /randomanime)."""
    rows, _ = await chart("popular", 1, 50)
    return random.choice(rows) if rows else None
