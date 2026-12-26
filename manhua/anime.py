"""Anime downloader mode: search AllAnime and download episodes with yt-dlp."""

from __future__ import annotations

import asyncio
import calendar
import datetime
import hashlib
import logging
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests

import config

log = logging.getLogger("anime")

API = "https://api.allanime.day/api"
BASE = "https://allmanga.to"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
    "Referer": BASE + "/",
    "Accept": "application/json, text/plain, */*",
}
SEARCH_QUERY = """
query($search: SearchInput, $limit: Int, $page: Int) {
  shows(search: $search, limit: $limit, page: $page) {
    edges { _id name thumbnail availableEpisodes }
  }
}"""
SHOW_QUERY = """
query($showId: String!) {
  show(_id: $showId) {
    _id name thumbnail availableEpisodesDetail
  }
}"""
EPISODE_QUERY = """
query($showId: String!, $episodeString: String!) {
  episode(showId: $showId, episodeString: $episodeString) {
    episodeString
    sourceUrls { sourceName sourceUrl }
  }
}"""


def _http_get(url: str, timeout: float = 15, **kw):
    """requests.get with one retry on transient failures (connection errors
    and 429/5xx, honouring Retry-After) and split connect/read timeouts.
    The direct-fetch scrapers below (AllAnime/Pahe/Gogo) all go through
    this instead of trusting a single attempt."""
    limit = tuple(timeout) if isinstance(timeout, (tuple, list)) else (min(5, timeout), timeout)
    for attempt in (0, 1):
        try:
            resp = requests.get(url, timeout=limit, **kw)
        except Exception as exc:
            if attempt == 0:
                time.sleep(0.25)
                continue
            log.debug("GET %s failed: %r", url, exc)
            return None
        if getattr(resp, "status_code", None) in (429, 500, 502, 503, 504) and attempt == 0:
            time.sleep(anime_sites._retry_delay(resp))
            continue
        return resp
    return None


def _blocking_gql(query: str, variables: dict[str, Any]) -> dict | None:
    import json

    try:
        reply = _http_get(API, params={"variables": json.dumps(variables), "query": query},
                          headers=HEADERS, timeout=20)
        if reply is None or reply.status_code != 200:
            return None
        data = reply.json()
        return data if isinstance(data, dict) else None
    except Exception as exc:
        log.debug("allanime gql failed: %r", exc)
        return None


async def _gql(query: str, variables: dict[str, Any]) -> dict | None:
    return await asyncio.to_thread(_blocking_gql, query, variables)


async def _search_allanime(query: str) -> list[dict[str, Any]]:
    data = await _gql(SEARCH_QUERY, {
        "search": {"allowAdult": False, "allowUnknown": False, "query": query},
        "limit": 20, "page": 1,
    })
    payload = ((data or {}).get("data") or {}).get("shows") or {}
    edges = payload.get("edges") if isinstance(payload, dict) else None
    out = []
    for show in (edges if isinstance(edges, list) else []):
        if not isinstance(show, dict) or not show.get("_id"):
            continue
        sid = str(show["_id"])
        out.append({
            "id": sid,
            "title": " ".join(str(show.get("name") or sid).split()),
            "url": f"{BASE}/anime/{sid}",
            "cover": str(show.get("thumbnail") or ""),
            "source": "AllAnime",
        })
    return out


def _blocking_pahe_search(query: str) -> list[dict[str, Any]]:
    try:
        reply = _http_get("https://animepahe.ru/api", params={"m": "search", "q": query},
                          headers={**HEADERS, "Cookie": "__ddg2_=1", "Referer": "https://animepahe.ru/"},
                          timeout=15)
        data = reply.json() if reply is not None and reply.status_code == 200 else {}
    except Exception as exc:
        log.debug("animepahe search failed: %r", exc)
        return []
    items = data.get("data") if isinstance(data, dict) else None
    out = []
    for item in (items if isinstance(items, list) else [])[:15]:
        if not isinstance(item, dict):
            continue
        sess = item.get("session")
        if not sess:
            continue
        out.append({"id": f"pahe:{sess}", "title": " ".join(str(item.get("title") or sess).split()),
                    "url": f"https://animepahe.ru/anime/{sess}", "cover": str(item.get("poster") or ""),
                    "source": "AnimePahe"})
    return out


def _blocking_gogo_search(query: str) -> list[dict[str, Any]]:
    from bs4 import BeautifulSoup
    from urllib.parse import quote_plus, urljoin

    base = "https://anitaku.io"
    try:
        reply = _http_get(f"{base}/search.html", params={"keyword": query}, headers=HEADERS, timeout=15)
        if reply is None or reply.status_code != 200:
            return []
        soup = BeautifulSoup(reply.text, "html.parser")
    except Exception as exc:
        log.debug("gogo search failed: %r", exc)
        return []
    out = []
    for card in soup.select(".items li, .last_episodes li")[:15]:
        link = card.select_one("a")
        if not link or not link.get("href"):
            continue
        href = urljoin(base + "/", link["href"])
        slug = href.rstrip("/").split("/")[-1]
        title_node = card.select_one(".name, p.name")
        title = " ".join((title_node.get_text() if title_node else link.get("title") or link.get_text()).split())
        if not title:
            continue
        out.append({"id": f"gogo:{slug}", "title": title, "url": href, "cover": "", "source": "GogoAnime"})
    return out


SEARCH_TIMEOUT = 18.0   # seconds a single search may take before returning partial results
SEARCH_LANES = 16       # concurrent source requests (keeps the 512 MB host safe)


async def _timed(coro, seconds: float | None = None):
    """Run one source lookup with a timeout; failures and timeouts become []."""
    try:
        return await asyncio.wait_for(coro, timeout=SEARCH_TIMEOUT if seconds is None else seconds)
    except Exception:
        return []


# ------------------------------------------------------------------ real per-site scrapers
# Every verified site (search + episodes + stream extraction) lives in anime_sites.py.
from . import anime_sites  # noqa: E402


async def _extra_search(query: str, keys=None) -> list[dict[str, Any]]:
    """AllAnime + AnimePahe (best effort; blocked/empty just return nothing).

    With `keys` given, only the built-in sources listed there are queried."""
    jobs = []
    if keys is None or "allanime" in keys:
        jobs.append(_timed(_search_allanime(query), 5.0))
    if keys is None or "animepahe" in keys:
        jobs.append(_timed(asyncio.to_thread(_blocking_pahe_search, query), 5.0))
    out: list[dict[str, Any]] = []
    if jobs:
        for part in await asyncio.gather(*jobs, return_exceptions=True):
            if isinstance(part, list):
                out.extend(part)
    return out


async def search_site(key: str, query: str, adult: bool = False) -> list[dict[str, Any]]:
    """Search one chosen anime/hanime site (or a built-in source like allanime/animepahe)."""
    if key == "allanime":
        return await _search_allanime(query)
    if key == "animepahe":
        return await asyncio.to_thread(_blocking_pahe_search, query)
    rows = await anime_sites.search_site(key, query)
    try:
        await save_health()
    except Exception:
        pass
    return rows


async def search(query: str, adult: bool = False, progress=None, on_found=None,
                 keys=None) -> list[dict[str, Any]]:
    """Search every configured anime/hanime source; partial results come back in time.

    `keys` restricts the search to those sources (the user's picked subset,
    including the built-in "allanime"/"animepahe" when listed); None or empty
    means every source.
    """
    keys = list(keys) if keys else None
    sites_kw = {"keys": keys} if keys is not None else {}
    extra = _extra_search(query, keys) if keys is not None else _extra_search(query)
    results = await asyncio.gather(
        anime_sites.search_all(query, adult=adult, progress=progress, deadline=10.0,
                               on_found=on_found, **sites_kw),
        _timed(extra, 6.0),
        return_exceptions=True,
    )
    parts = list(results)
    out, seen = [], set()
    for part in parts:
        if not isinstance(part, list):
            continue
        for item in part:
            if not isinstance(item, dict) or not item.get("title") or not item.get("id"):
                continue
            key = (" ".join(str(item["title"]).lower().split()), item.get("source", ""))
            if key in seen:
                continue
            seen.add(key)
            out.append(item)
    # rank: exact title, then title starting with the query, then contains
    q = " ".join((query or "").lower().split())
    def rank(item: dict[str, Any]) -> tuple:
        title = " ".join(str(item.get("title", "")).lower().split())
        if title == q:
            score = 0
        elif title.startswith(q):
            score = 1
        elif q and q in title:
            score = 2
        else:
            score = 3
        return (score, len(title))
    out.sort(key=rank)
    try:
        await save_health()
    except Exception:
        pass
    return out[:150]


# ------------------------------------------------------------------ discovery (AniList)
# Trending / this-season / airing-today rails for the webapp home and the
# /trending + /airing bot commands. AniList is free and keyless; results are
# cached for 15 minutes so the API is never hammered, and any failure just
# yields empty rails (the UI hides them).
ANILIST_URL = "https://graphql.anilist.co"
_DISCOVER_TTL = 900
_discover_cache: dict[str, Any] = {"at": 0.0, "data": None}

_MEDIA_FIELDS = ("id title { english romaji native } coverImage { large medium } "
                 "bannerImage description averageScore episodes chapters format status season seasonYear "
                 "genres popularity startDate { year month day }")
_TRENDING_Q = ("query ($page: Int, $perPage: Int) { Page(page: $page, perPage: $perPage) "
               "{ media(type: ANIME, sort: TRENDING_DESC) { " + _MEDIA_FIELDS + " } } }")
_SEASON_Q = ("query ($season: MediaSeason, $year: Int, $page: Int, $perPage: Int) "
             "{ Page(page: $page, perPage: $perPage) "
             "{ media(type: ANIME, season: $season, seasonYear: $year, sort: POPULARITY_DESC) "
             "{ " + _MEDIA_FIELDS + " } } }")
_AIRING_Q = ("query ($from: Int, $to: Int, $page: Int, $perPage: Int) "
             "{ Page(page: $page, perPage: $perPage) "
             "{ airingSchedules(airingAt_greater: $from, airingAt_lesser: $to, sort: TIME_ASC) "
             "{ episode airingAt timeUntilAiring media { " + _MEDIA_FIELDS + " } } } }")
_NEW_Q = ("query ($season: MediaSeason, $year: Int, $page: Int, $perPage: Int) "
          "{ Page(page: $page, perPage: $perPage) "
          "{ media(type: ANIME, season: $season, seasonYear: $year, sort: START_DATE_DESC) "
          "{ " + _MEDIA_FIELDS + " } } }")
_MANGA_TRENDING_Q = ("query ($page: Int, $perPage: Int) { Page(page: $page, perPage: $perPage) "
                     "{ media(type: MANGA, sort: TRENDING_DESC) { " + _MEDIA_FIELDS + " } } }")
_MANGA_POPULAR_Q = ("query ($page: Int, $perPage: Int) { Page(page: $page, perPage: $perPage) "
                    "{ media(type: MANGA, sort: POPULARITY_DESC) { " + _MEDIA_FIELDS + " } } }")
_MANGA_NEW_Q = ("query ($page: Int, $perPage: Int) { Page(page: $page, perPage: $perPage) "
                "{ media(type: MANGA, sort: START_DATE_DESC) { " + _MEDIA_FIELDS + " } } }")
_manga_discover_cache: dict[str, Any] = {"at": 0.0, "data": None}


def _anilist_season(day: datetime.date | None = None) -> tuple[str, int]:
    """(AniList season, year) for a date: (\"WINTER\", 2026) and friends."""
    today = day or datetime.date.today()
    season = "WINTER" if today.month <= 3 else "SPRING" if today.month <= 6 \
        else "SUMMER" if today.month <= 9 else "FALL"
    return season, today.year


def _anilist_fetch(query: str, variables: dict) -> dict | None:
    """One AniList GraphQL call (blocking — call via to_thread). None on any failure."""
    try:
        reply = requests.post(ANILIST_URL, json={"query": query, "variables": variables}, timeout=15,
                              headers={"Accept": "application/json", "User-Agent": "ManhuaBot/1.0"})
        if reply.status_code != 200:
            return None
        return (reply.json() or {}).get("data") or None
    except Exception:
        log.debug("anilist fetch failed", exc_info=True)
        return None


def _media_item(media: dict) -> dict:
    title = media.get("title") or {}
    cover = media.get("coverImage") or {}
    start = media.get("startDate") or {}
    description = " ".join(re.sub(r"<[^>]+>", " ", media.get("description") or "").split())[:700]
    return {
        "id": media.get("id"),
        "title": title.get("english") or title.get("romaji") or title.get("native") or "",
        "romaji": title.get("romaji") or "",
        "cover": cover.get("large") or cover.get("medium") or "",
        "banner": media.get("bannerImage") or "",
        "score": media.get("averageScore") or 0,
        "episodes": media.get("episodes") or 0,
        "chapters": media.get("chapters") or 0,
        "format": media.get("format") or "",
        "status": media.get("status") or "",
        "season": media.get("season") or "",
        "year": start.get("year") or media.get("seasonYear") or 0,
        "genres": (media.get("genres") or [])[:3],
        "popularity": media.get("popularity") or 0,
        "description": description,
    }


def _discover_blocking() -> dict:
    season, year = _anilist_season()
    today = datetime.date.today()
    day_start = calendar.timegm((today.year, today.month, today.day, 0, 0, 0, 0, 0, 0))
    trending = _anilist_fetch(_TRENDING_Q, {"page": 1, "perPage": 14}) or {}
    seasonal = _anilist_fetch(_SEASON_Q, {"season": season, "year": year, "page": 1, "perPage": 14}) or {}
    fresh = _anilist_fetch(_NEW_Q, {"season": season, "year": year, "page": 1, "perPage": 14}) or {}
    airing = _anilist_fetch(_AIRING_Q, {"from": day_start, "to": day_start + 86400,
                                        "page": 1, "perPage": 14}) or {}

    def media_list(payload: dict) -> list[dict]:
        rows = []
        for raw in (payload.get("Page") or {}).get("media") or []:
            item = _media_item(raw)
            if item["title"]:
                rows.append(item)
        return rows

    airing_rows = []
    for schedule in (airing.get("Page") or {}).get("airingSchedules") or []:
        item = _media_item(schedule.get("media") or {})
        if not item["title"]:
            continue
        airing_rows.append({**item, "episode": schedule.get("episode") or 0,
                            "in": schedule.get("timeUntilAiring") or 0,
                            "at": schedule.get("airingAt") or 0})
    return {"trending": media_list(trending), "season": media_list(seasonal),
            "new": media_list(fresh), "airing": airing_rows,
            "season_label": f"{season.capitalize()} {year}"}


async def discover() -> dict:
    """AniList home rails (trending / this season / airing today), cached 15 min."""
    cache = _discover_cache
    if cache["data"] is not None and time.monotonic() - cache["at"] < _DISCOVER_TTL:
        return cache["data"]
    data = await asyncio.to_thread(_discover_blocking)
    if data["trending"] or data["season"] or data["new"] or data["airing"]:  # don't cache a total failure
        cache["at"] = time.monotonic()
        cache["data"] = data
    return data


def _manga_discover_blocking() -> dict:
    trending = _anilist_fetch(_MANGA_TRENDING_Q, {"page": 1, "perPage": 14}) or {}
    popular = _anilist_fetch(_MANGA_POPULAR_Q, {"page": 1, "perPage": 14}) or {}
    fresh = _anilist_fetch(_MANGA_NEW_Q, {"page": 1, "perPage": 14}) or {}

    def media_list(payload: dict) -> list[dict]:
        rows = []
        for raw in (payload.get("Page") or {}).get("media") or []:
            item = _media_item(raw)
            if item["title"]:
                rows.append(item)
        return rows

    return {"trending": media_list(trending), "popular": media_list(popular),
            "new": media_list(fresh)}


async def discover_manga() -> dict:
    """AniList manga rails (trending / popular / new), cached 15 min."""
    cache = _manga_discover_cache
    if cache["data"] is not None and time.monotonic() - cache["at"] < _DISCOVER_TTL:
        return cache["data"]
    data = await asyncio.to_thread(_manga_discover_blocking)
    if data["trending"] or data["popular"] or data["new"]:  # don't cache a total failure
        cache["at"] = time.monotonic()
        cache["data"] = data
    return data


_RECO_TTL = 900
_reco_cache: dict[tuple[int, str], tuple[float, list[dict]]] = {}
_RECO_Q = ("query ($id: Int) { Media(id: $id) { id recommendations(sort: RATING_DESC, perPage: 14) "
           "{ edges { node { mediaRecommendation { " + _MEDIA_FIELDS + " } } } } } }")


def _recommendations_blocking(media_id: int) -> list[dict]:
    data = _anilist_fetch(_RECO_Q, {"id": media_id}) or {}
    edges = (((data.get("Media") or {}).get("recommendations") or {}).get("edges")) or []
    out, seen = [], {media_id}
    for edge in edges:
        item = _media_item(((edge or {}).get("node") or {}).get("mediaRecommendation") or {})
        if item["title"] and item["id"] not in seen:
            seen.add(item["id"])
            out.append(item)
    return out[:12]


async def recommendations(media_id: int, media_type: str = "ANIME") -> list[dict]:
    """'More like this' for a media id, cached 15 min (AniList ids are type-unique)."""
    key = (media_id, str(media_type or "ANIME").upper())
    hit = _reco_cache.get(key)
    if hit and time.monotonic() - hit[0] < _RECO_TTL:
        return hit[1]
    items = await asyncio.to_thread(_recommendations_blocking, media_id)
    if items:  # don't cache a total failure
        while len(_reco_cache) >= 64:
            _reco_cache.pop(next(iter(_reco_cache)))
        _reco_cache[key] = (time.monotonic(), items)
    return items


_SEARCH_MEDIA_Q = ("query ($t: MediaType, $q: String) { Page(perPage: 1) "
                   "{ media(type: $t, search: $q, sort: SEARCH_MATCH) "
                   "{ id averageScore } } }")
_score_cache: dict[tuple[str, str], int] = {}


def _search_media_blocking(title: str, media_type: str):
    """(AniList id, averageScore) for the best match, (0, 0) for no match, None on failure."""
    data = _anilist_fetch(_SEARCH_MEDIA_Q, {"t": media_type, "q": title})
    if data is None:
        return None
    rows = ((data.get("Page") or {}).get("media") or [])
    if not rows:
        return 0, 0
    media = rows[0] or {}
    return int(media.get("id") or 0), int(media.get("averageScore") or 0)


async def search_media_id(title: str, media_type: str = "ANIME") -> int:
    """AniList id of the best title match (0 when nothing matches)."""
    found = await asyncio.to_thread(_search_media_blocking, title, media_type.upper())
    return found[0] if found else 0


async def search_score(title: str, media_type: str = "MANGA") -> dict:
    """AniList averageScore for a title (0 = unknown), cached by (type, title)."""
    mtype = str(media_type or "MANGA").upper()
    key = (mtype, " ".join(str(title or "").lower().split()))
    if key in _score_cache:
        return {"score": _score_cache[key]}
    found = await asyncio.to_thread(_search_media_blocking, title, mtype)
    if found is None:  # API failure: report unknown, don't poison the cache
        return {"score": 0}
    while len(_score_cache) >= 256:
        _score_cache.pop(next(iter(_score_cache)))
    _score_cache[key] = found[1]
    return {"score": found[1]}


def title_key(title: str) -> str:
    """Normalization key so the same anime found on many sites groups together."""
    text = " ".join(str(title or "").lower().split())
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", text)       # (Dub), [1080p], (2023) ...
    text = re.sub(r"\b(19|20)\d{2}\b", " ", text)            # bare years
    text = re.sub(r"[^a-z0-9]+", " ", text)
    skip = {"dub", "sub", "subbed", "dubbed", "raw", "remux", "uncensored", "censored", "hd", "fhd"}
    return " ".join(t for t in text.split() if t not in skip).strip()


def _match_score(query_key: str, key: str) -> float:
    if not query_key or not key:
        return 0.0
    if key == query_key:
        return 1.0
    if key.startswith(query_key):
        return 0.85
    if query_key in key:
        return 0.65
    q_words, k_words = set(query_key.split()), set(key.split())
    if not q_words:
        return 0.0
    return len(q_words & k_words) / len(q_words | k_words)


def group_results(query: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group search rows into distinct anime, best match first (like manga search).

    Each group: {"title": display title, "rows": [member rows best-source first],
    "score": match score}. Members are ordered by site priority so the first
    member is the source to open by default.
    """
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows or []:
        if not isinstance(row, dict) or not row.get("title") or not row.get("id"):
            continue
        groups.setdefault(title_key(str(row["title"])) or str(row["title"]).lower(), []).append(row)
    priority = {key: i for i, key in enumerate(anime_sites.PRIORITY)}

    def member_order(row: dict[str, Any]) -> tuple[int, int]:
        prefix = str(row["id"]).split(":", 1)[0] if ":" in str(row["id"]) else ""
        if prefix in priority:
            rank = priority[prefix]
        elif prefix in ("pahe", "gogo"):
            rank = len(priority)
        elif not prefix:
            rank = len(priority) + 1      # AllAnime built-in
        else:
            rank = 999
        return (rank, len(str(row["title"])))

    query_key = title_key(query or "")
    ranked: list[dict[str, Any]] = []
    for key, members in groups.items():
        members.sort(key=member_order)
        deduped, seen_sources = [], set()
        for member in members:
            source = member.get("source") or str(member["id"]).split(":", 1)[0]
            if source in seen_sources:
                continue
            seen_sources.add(source)
            deduped.append(member)
        display = min(deduped, key=lambda r: (title_key(str(r["title"])) != query_key,
                                              member_order(r)))
        ranked.append({"title": str(display["title"]), "rows": deduped,
                       "score": _match_score(query_key, key), "key": key})
    ranked.sort(key=lambda g: (-g["score"], -len(g["rows"]), len(g["title"])))
    good = [g for g in ranked if g["score"] >= 0.5]
    return good or ranked[:10]


async def _pahe_series(sid: str) -> dict[str, Any] | None:
    def fetch():
        episodes = []
        seen_sessions: set = set()
        title = ""   # the release API has no series title; callers fall back to the search result title
        cover = ""
        for page in range(1, 6):
            try:
                reply = _http_get("https://animepahe.ru/api", params={"m": "release", "id": sid,
                                  "sort": "episode_asc", "page": page},
                                  headers={**HEADERS, "Cookie": "__ddg2_=1", "Referer": "https://animepahe.ru/"},
                                  timeout=15)
                data = reply.json() if reply is not None and reply.status_code == 200 else {}
            except Exception:
                break
            if not isinstance(data, dict) or not isinstance(data.get("data"), list) or not data["data"]:
                break
            for ep in data["data"]:
                if not isinstance(ep, dict) or not ep.get("session"):
                    continue
                if ep["session"] in seen_sessions:
                    continue  # API pages can repeat an episode; fetch it once
                seen_sessions.add(ep["session"])
                if not title:
                    # only unambiguous series-title fields; a plain "title" here would be the episode's
                    for field in ("anime_title", "animeTitle", "series_title"):
                        value = " ".join(str(ep.get(field) or "").split())
                        if value:
                            title = value
                            break
                if not cover:
                    cover = str(ep.get("poster") or ep.get("cover") or ep.get("image") or "")
                raw_num = ep.get("episode")
                num = str(raw_num) if raw_num is not None else str(len(episodes) + 1)
                sess = ep.get("session")
                episodes.append({"num": num, "title": f"Episode {num}", "url": f"https://animepahe.ru/play/{sid}/{sess}",
                                 "session": sess})
            if page >= (data.get("last_page") or 1):
                break
        return {"id": f"pahe:{sid}", "title": title, "cover": cover, "episodes": episodes}

    return await asyncio.to_thread(fetch)


def _gogo_series(slug: str) -> dict[str, Any] | None:
    from bs4 import BeautifulSoup
    from urllib.parse import urljoin

    base = "https://anitaku.io"
    try:
        reply = _http_get(f"{base}/category/{slug}", headers=HEADERS, timeout=15)
        if reply is None or reply.status_code != 200:
            return None
        soup = BeautifulSoup(reply.text, "html.parser")
    except Exception as exc:
        log.debug("gogo series failed: %r", exc)
        return None
    heading = soup.select_one("h1")
    title = " ".join(heading.get_text().split()) if heading else slug
    cover = ""
    cover_node = (soup.select_one(".anime_info_body_bg img, .cover img, .big-cover img")
                  or soup.select_one('meta[property="og:image"]'))
    if cover_node is not None:
        cover = cover_node.get("src") or cover_node.get("content") or ""
        if cover and not cover.startswith("http"):
            cover = urljoin(base + "/", cover)
    episodes = []
    for link in soup.select("#episode_page a, .episode_page a, ul.episodios li a, .eplister li a"):
        href = link.get("href")
        if not href:
            continue
        url = urljoin(base + "/", href)
        m = re.search(r"(\d+(?:\.\d+)?)", link.get_text() or url)
        num = m.group(1) if m else str(len(episodes) + 1)
        episodes.append({"num": num, "title": f"Episode {num}", "url": url})
    episodes.sort(key=lambda e: float(e["num"]) if e["num"].replace(".", "", 1).isdigit() else 0)
    return {"id": f"gogo:{slug}", "title": title, "cover": cover, "episodes": episodes}


async def series(sid: str) -> dict[str, Any] | None:
    if sid.startswith("pahe:"):
        return await _pahe_series(sid[5:])
    if sid.startswith("gogo:"):
        return await asyncio.to_thread(_gogo_series, sid[5:])
    found = await anime_sites.series_for(sid)
    if found:
        return found
    if ":" in sid:
        return None
    data = await _gql(SHOW_QUERY, {"showId": sid})
    show = (((data or {}).get("data") or {}).get("show") or {})
    if not show:
        return None
    detail = show.get("availableEpisodesDetail") or {}
    nums = detail.get("sub") or detail.get("dub") or detail.get("raw") or []

    def order(value: str):
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0

    episodes, seen_nums = [], set()
    for n in sorted(nums, key=order):
        if str(n) not in seen_nums:
            seen_nums.add(str(n))
            episodes.append({"num": str(n), "title": f"Episode {n}", "url": f"{BASE}/watch/{sid}/{n}"})
    return {"id": sid, "title": " ".join(str(show.get("name") or sid).split()),
            "cover": str(show.get("thumbnail") or ""), "episodes": episodes}


def _decode_source(url: str) -> str:
    if isinstance(url, str) and url.startswith("--"):
        try:
            return bytes.fromhex(url[2:]).decode("utf-8", "ignore")
        except ValueError:
            return url
    return url or ""


async def episode_sources(sid: str, ep: str) -> list[str]:
    found = await anime_sites.streams_for(sid, ep)
    if found:
        return found
    if sid.startswith("pahe:") or sid.startswith("gogo:"):
        info = await series(sid)
        match = next((e for e in (info or {}).get("episodes", []) if str(e.get("num")) == str(ep)), None)
        return [match["url"]] if match and match.get("url") else []
    if ":" in sid:
        # A site-scoped id ("9anime:https://...") that streams_for could not
        # resolve: never query AllAnime with it or invent a watch URL —
        # return nothing so the cross-source fallback can take over.
        return []
    data = await _gql(EPISODE_QUERY, {"showId": sid, "episodeString": str(ep)})
    episode = (((data or {}).get("data") or {}).get("episode") or {})
    urls = []
    for item in (episode.get("sourceUrls") or []):
        if not isinstance(item, dict):
            continue
        decoded = _decode_source(str(item.get("sourceUrl") or ""))
        if decoded.startswith("http") and decoded not in urls:
            urls.append(decoded)
    page = f"{BASE}/watch/{sid}/{ep}"
    if page not in urls:
        urls.append(page)
    return urls


async def download_direct(url: str, quality: str = "best", progress=None) -> Path:
    """Download a pasted direct media link (.m3u8/.mp4/.mkv/.webm) with the
    full engine ladder (native HLS, ffmpeg, aria2, …, yt-dlp last)."""
    tag = hashlib.sha1((url or "").encode()).hexdigest()[:10]
    folder = config.DATA_DIR / "anime" / f"link_{tag}"
    return await asyncio.to_thread(_blocking_download, url, folder, quality, {}, progress)


def has_ytdlp() -> bool:
    try:
        import yt_dlp  # noqa: F401
        return True
    except Exception:
        return False


def _quality_format(quality: str) -> str:
    """yt-dlp format selector for a quality: 480/720/1080 or 'best'."""
    q = str(quality or "720").strip().lower()
    if q in ("best", "max", "auto", ""):
        return "bv*+ba/b"
    digits = re.sub(r"\D", "", q)
    height = int(digits) if digits else 720
    return f"bv*[height<={height}]+ba/b[height<={height}]/b"


def _ytdlp_opts(url: str, folder: Path, quality: str, headers: dict[str, str]) -> dict:
    fragments = 1 if _tight() else config.heavy_fragments(config.MEMORY_LIMIT)
    opts = {
        "format": _quality_format(quality),
        "outtmpl": str(folder / "%(title).80s.%(ext)s"),
        "quiet": True, "no_warnings": True, "noprogress": True, "noplaylist": True,
        "retries": 5, "fragment_retries": 10, "concurrent_fragment_downloads": fragments,
        "http_headers": headers or {}, "geo_bypass": True, "nocheckcertificate": True,
        "hls_prefer_native": True,
    }
    proxy = config.proxy_url()
    if proxy:
        opts["proxy"] = proxy
    if shutil.which("ffmpeg"):
        opts["merge_output_format"] = "mp4"
    else:
        # no ffmpeg: cannot merge separate video/audio streams
        opts["format"] = "b"
    if shutil.which("aria2c"):
        # faster, resumable segmented download for direct/HLS streams
        opts["external_downloader"] = {"default": "aria2c", "m3u8": "native"}
        conns = 2 if _tight() else config.aria2_conns(config.MEMORY_LIMIT)
        opts["external_downloader_args"] = {"default": ["-x", str(conns), "-s", str(conns), "-k", "1M",
                                                        "--console-log-level=warn"]}
    return opts


def _aria2_download(url: str, folder: Path, headers: dict[str, str], filename: str = "") -> Path | None:
    """Direct aria2c download for a plain media URL."""
    exe = shutil.which("aria2c")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / (filename or "video.mp4")
    conns = 2 if _tight() else config.aria2_conns(config.MEMORY_LIMIT)
    cmd = [exe, "-x", str(conns), "-s", str(conns), "-k", "1M", "--console-log-level=warn",
           "--allow-overwrite=true", "--auto-file-renaming=false", "-o", out.name, "-d", str(folder)]
    for key, value in (headers or {}).items():
        cmd.append(f"--header={key}: {value}")
    cmd.append(url)
    try:
        import subprocess
        result = subprocess.run(cmd, capture_output=True, timeout=900)
        if result.returncode == 0 and out.exists() and out.stat().st_size > 1024:
            return out
    except Exception as exc:
        log.debug("aria2c failed: %r", exc)
    return None


def _direct_download(url: str, folder: Path, headers: dict[str, str], quality: str) -> Path | None:
    """Download a direct mp4/m3u8 with aria2c (fallback when yt-dlp struggles)."""
    folder.mkdir(parents=True, exist_ok=True)
    ext = ".m3u8" if ".m3u8" in url.lower() else ".mp4"
    path = _aria2_download(url, folder, headers, filename=f"video{ext}")
    if path and ext == ".m3u8":
        # aria2 cannot turn an m3u8 playlist into a video; let yt-dlp/ffmpeg handle HLS
        try:
            path.unlink()
        except OSError:
            pass
        return None
    return path


def _fmt_speed(bps: float) -> str:
    if not bps or bps <= 0:
        return "—"
    return f"{bps / 1048576:.1f} MB/s" if bps >= 1048576 else f"{bps / 1024:.0f} KB/s"


def _fmt_eta(seconds: float) -> str:
    if not seconds or seconds <= 0:
        return "—"
    seconds = int(seconds)
    return f"{seconds // 60}m {seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"


def _media_acceptable(registry, path: Path) -> bool:
    """ffprobe sanity gate: reject downloads with no video stream or a
    near-zero duration (truncated/fake files). Unknown probe → accept."""
    try:
        info = registry.probe_media(path)
    except Exception:
        return True
    if not info:
        return True
    if not info.get("video"):
        return False
    duration = info.get("duration")
    return duration is None or duration >= 2.0


def _tight() -> bool:
    """True while the memory watchdog reports pressure (last reading)."""
    try:
        from . import memguard

        return memguard.tight()
    except Exception:
        return False


_heavy_gate = threading.BoundedSemaphore(2)  # heavy download children running at once


def _blocking_download(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path:
    """Every anime download goes through here: never start a new heavy child
    (ffmpeg/aria2/yt-dlp) while memory is tight, and run at most two at once
    (just one while tight — taking both slots)."""
    from . import memguard

    memguard.wait_room_sync()
    extra = memguard.tight()
    _heavy_gate.acquire()
    if extra:
        _heavy_gate.acquire()
    try:
        return _blocking_download_inner(url, folder, quality, headers, progress)
    finally:
        _heavy_gate.release()
        if extra:
            _heavy_gate.release()


def _blocking_download_inner(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path:
    """Try every available engine until one produces a file.

    Order adapts to the URL: direct media (.m3u8/.mpd/files) goes to the fast
    engines first (built-in parallel HLS, aria2, ffmpeg, ...) with yt-dlp as
    the LAST stage — the universal fallback. Pages/embeds go straight to
    yt-dlp first, because only it can read the page to find the stream.
    """
    from . import engines as engine_registry

    folder.mkdir(parents=True, exist_ok=True)
    low = url.lower()
    is_hls = ".m3u8" in low or ".mpd" in low
    is_file = any(ext in low for ext in (".mp4", ".webm", ".mkv", ".mov", ".avi", ".flv"))

    if ".m3u8" in low:
        # direct HLS playlist: the built-in parallel engine needs no binaries
        # and picks the variant for the requested quality itself
        order = ["native-hls", "ffmpeg", "stream-downloader", "N_m3u8DL-RE",
                 "streamlink", "aria2", "wget2", "wget", "curl", "axel", "http", "yt-dlp"]
    elif is_hls:
        order = ["ffmpeg", "stream-downloader", "N_m3u8DL-RE", "streamlink",
                 "aria2", "wget2", "wget", "curl", "axel", "http", "yt-dlp"]
    elif is_file:
        order = ["aria2", "wget2", "curl", "axel", "wget", "ffmpeg", "streamlink", "http", "yt-dlp"]
    else:
        order = ["yt-dlp", "streamlink", "ffmpeg", "stream-downloader", "aria2", "you-get", "lux",
                 "gallery-dl", "N_m3u8DL-RE", "wget2", "wget", "curl", "axel", "http"]

    def _clear_leftovers() -> None:
        # A resumable engine's partial must never be appended to by a different
        # engine (different segment layouts corrupt the file). The first engine
        # tried keeps its partial from a previous attempt so retries resume.
        for stale in folder.iterdir():
            if stale.is_file() and (stale.name == "video.mp4" or stale.suffix.lower()
                                    in (".part", ".ytdl", ".aria2", ".st", ".tmp")):
                try:
                    stale.unlink(missing_ok=True)
                except OSError:
                    pass

    last: Exception | None = None
    attempted = 0
    for key in order:
        if key == "yt-dlp":
            if not engine_registry.installed("yt-dlp"):
                continue
            if attempted:
                _clear_leftovers()
            attempted += 1
            try:
                path = engine_registry.run_ytdlp(url, folder, quality, headers, progress,
                                                  opts=_ytdlp_opts(url, folder, quality, headers))
                if path and engine_registry._valid(path) and _media_acceptable(engine_registry, path):
                    done = engine_registry.ensure_mp4_or_mkv(path)
                    if done:
                        return done
            except Exception as exc:
                last = exc
                log.debug("yt-dlp failed for %s: %r", url, exc)
            continue
        if not engine_registry.installed(key):
            continue
        runner = next((getattr(engine_registry, r.__name__, r)
                       for k, _l, r, _m in engine_registry.ENGINES if k == key), None)
        if runner is None:
            continue
        if attempted:
            _clear_leftovers()
        attempted += 1
        try:
            path = runner(url, folder, quality, headers, progress)
            if path and engine_registry._valid(path) and _media_acceptable(engine_registry, path):
                done = engine_registry.ensure_mp4_or_mkv(path)
                if done:
                    return done
        except Exception as exc:
            last = exc
            log.debug("%s failed for %s: %r", key, url, exc)

    candidates = [p for p in folder.glob("*") if p.is_file()
                  and p.suffix.lower() not in (".part", ".ytdl", ".jpg", ".png", ".webp", ".m3u8", ".tmp", ".aria2")
                  and engine_registry._valid(p) and _media_acceptable(engine_registry, p)]
    if candidates:
        done = engine_registry.ensure_mp4_or_mkv(max(candidates, key=lambda p: p.stat().st_size))
        if done:
            return done
    raise RuntimeError(str(last) if last else "download produced no file")


def _blocking_probe_info(url: str, headers: dict[str, str]) -> tuple[list[int], float | None, int | None]:
    """(heights, duration_seconds, approx_bytes) for a source URL, via yt-dlp metadata.

    One metadata fetch feeds the quality picker: which heights exist, how
    long the episode is, and roughly how big it will be."""
    from . import engines as engine_registry

    try:
        import yt_dlp
    except Exception:
        return [], None, None
    opts = {"quiet": True, "no_warnings": True, "skip_download": True,
            "http_headers": headers or {}, "nocheckcertificate": True,
            "geo_bypass": True}
    try:
        for attempt in (0, 1):
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=False)
                break
            except Exception as exc:
                if attempt == 0 and engine_registry.needs_impersonation(exc) \
                        and engine_registry._impersonation_available():
                    opts = {**opts, "impersonate": engine_registry._impersonate_param()}
                    continue
                raise
        if info and info.get("entries"):
            info = info["entries"][0]
        info = info or {}
        formats = info.get("formats") or []
        heights = {int(f["height"]) for f in formats
                   if f.get("height") and f.get("vcodec") != "none"}
        duration = info.get("duration") or None
        size = None
        for f in formats:
            for key in ("filesize", "filesize_approx"):
                value = f.get(key)
                if value:
                    size = max(size or 0, int(value))
                    break
        return (sorted(heights, reverse=True),
                float(duration) if duration else None, size)
    except Exception as exc:
        log.debug("probe failed for %s: %r", url, exc)
        return [], None, None


def _blocking_probe(url: str, headers: dict[str, str]) -> list[int]:
    """Available video heights for a source URL (via yt-dlp metadata)."""
    return _blocking_probe_info(url, headers)[0]


_quality_cache: dict[tuple[str, str], list[int]] = {}
_meta_cache: dict[tuple[str, str], tuple[float | None, int | None]] = {}


async def load_health() -> None:
    """Restore anime source health saved by the previous run."""
    try:
        from . import db
        data = db.get("anime_health")
        if data:
            anime_sites.import_health(data)
    except Exception:
        pass


async def save_health() -> None:
    """Persist anime source health so cooldowns survive restarts."""
    try:
        from . import db
        await db.put("anime_health", anime_sites.export_health() or None)
    except Exception:
        pass


def _prune_cache(cache: dict, cap: int = 256) -> None:
    """Bound the probe caches by evicting oldest entries (insertion order)
    instead of clearing everything past 300 — a just-probed episode keeps
    its cached qualities instead of being re-probed after every clear."""
    while len(cache) > cap:
        cache.pop(next(iter(cache)))


async def _probe_episode(sid: str, ep: str) -> tuple[list[int], float | None, int | None]:
    key = (sid, str(ep))
    if key in _quality_cache or key in _meta_cache:
        return _quality_cache.get(key, []), *_meta_cache.get(key, (None, None))
    try:
        sources = await episode_sources(sid, ep)
    except Exception:
        return [], None, None
    heights, duration, size = [], None, None
    for url in sources[:3]:
        heights, duration, size = await asyncio.to_thread(_blocking_probe_info, url, HEADERS)
        if heights or duration:
            break
    if heights or duration:
        _prune_cache(_quality_cache)
        _prune_cache(_meta_cache)
        _quality_cache[key] = heights
        _meta_cache[key] = (duration, size)
    return heights, duration, size


async def probe_qualities(sid: str, ep: str) -> list[int]:
    """Detect which video heights this episode actually offers."""
    return (await _probe_episode(sid, ep))[0]


async def probe_meta(sid: str, ep: str) -> tuple[float | None, int | None]:
    """(duration_seconds, approx_size_bytes) for the episode card, when known."""
    _heights, duration, size = await _probe_episode(sid, ep)
    return duration, size


def cached_meta(sid: str, ep: str) -> tuple[float | None, int | None]:
    """(duration_seconds, approx_size_bytes) already known from an earlier
    probe — no network. Cards read this so they never trigger a second fetch."""
    return _meta_cache.get((sid, str(ep)), (None, None))


def _headers_for(url: str, referer: str = "") -> dict[str, str]:
    """Request headers for a source URL. Referer is the embedding page's origin
    when known (pirate CDNs whitelist the page that embeds the player, not the
    CDN itself), else the URL's own origin (the module HEADERS carry an
    AllAnime referer that foreign CDNs reject)."""
    headers = dict(HEADERS)
    try:
        parts = urlsplit(referer or url)
        if parts.scheme and parts.netloc:
            headers["Referer"] = f"{parts.scheme}://{parts.netloc}/"
    except Exception:
        pass
    return headers


def _sniff_streams(url: str) -> list[str]:
    """Fetch a watch/embed page and pull out direct mp4/m3u8/iframe URLs."""
    try:
        reply = anime_sites._get(url, headers=_headers_for(url), timeout=10)
        if reply is None or reply.status_code != 200:
            return []
        return anime_sites._streams_from_html(reply.text, url)
    except Exception as exc:
        log.debug("stream sniff %s failed: %r", url, exc)
        return []


def _is_media_url(url: str) -> bool:
    try:
        path = urlsplit(url).path.lower()
    except Exception:
        path = (url or "").lower()
    return path.endswith((".mp4", ".webm", ".mkv", ".mov", ".m3u8", ".mpd"))


def _is_hls_url(url: str) -> bool:
    try:
        path = urlsplit(url).path.lower()
    except Exception:
        path = (url or "").lower()
    return path.endswith((".m3u8", ".mpd"))


_HEIGHT_HINTS = (4320, 2160, 1440, 1080, 720, 480, 360, 240)


def _height_hint(url: str) -> int:
    """Resolution hint from a media URL path ('...-1080p.mp4', '/720/...'), else 0."""
    try:
        path = urlsplit(url).path.lower()
    except Exception:
        return 0
    for height in _HEIGHT_HINTS:
        if re.search(rf"(?:^|[^0-9]){height}p?(?:[^0-9]|$)", path):
            return height
    return 0


def _rank_sources(items: list[tuple[str, str]], quality: str) -> list[tuple[str, str]]:
    """Order (url, referer) candidates for the requested quality.

    Direct files that already match the height come first; hint-less HLS
    playlists rank next (yt-dlp/ffmpeg pick the variant inside), then the
    best below-target files, hint-less non-HLS media, and embed pages last.
    """
    q = str(quality or "720").strip().lower()
    best = q in ("best", "max", "auto", "")
    target = 0
    if not best:
        digits = re.sub(r"\D", "", q)
        target = int(digits) if digits else 720

    def tier(item: tuple[str, str]) -> tuple[int, int]:
        url = item[0]
        if not _is_media_url(url):
            return (5, 0)
        hint = _height_hint(url)
        if best:
            if hint:
                return (1, -hint)
            return (2, 0) if _is_hls_url(url) else (3, 0)
        if hint and hint >= target:
            return (0, hint)
        if not hint and _is_hls_url(url):
            return (1, 0)
        if hint:
            return (2, -hint)
        return (3, 0)

    return [item for _, item in sorted(enumerate(items), key=lambda p: (tier(p[1]), p[0]))]


async def _expand_sources(sources: list[str]) -> list[tuple[str, str]]:
    """Resolve source URLs into (url, referer_page) download candidates.

    Direct media URLs pass through. Watch/embed pages are sniffed for direct
    streams, and embed iframes found on a page are sniffed one more level —
    player pages usually carry the real m3u8/mp4. Every sniffed stream keeps
    its containing page as the Referer hint (CDNs whitelist the embedding
    page). Pages themselves stay as candidates for extractor engines.
    """
    out: list[tuple[str, str]] = []
    seen: set[str] = set()

    def push(u: str, hint: str) -> None:
        if isinstance(u, str) and u.startswith("http") and u not in seen:
            seen.add(u)
            out.append((u, hint))

    pages: list[str] = []
    for url in sources:
        if not isinstance(url, str) or not url.startswith("http"):
            continue
        push(url, "")
        if not _is_media_url(url) and len(pages) < 3:
            pages.append(url)
    if pages:
        level1 = await asyncio.gather(*(asyncio.to_thread(_sniff_streams, p) for p in pages),
                                      return_exceptions=True)
        embeds: list[tuple[str, str]] = []
        for page, found in zip(pages, level1):
            if not isinstance(found, list):
                continue
            for u in found:
                if _is_media_url(u):
                    push(u, page)
                elif len(embeds) < 4 and u not in seen:
                    embeds.append((u, page))
        if embeds:
            level2 = await asyncio.gather(*(asyncio.to_thread(_sniff_streams, u) for u, _ in embeds),
                                          return_exceptions=True)
            for (embed, _page), found in zip(embeds, level2):
                if isinstance(found, list):
                    for u in found:
                        push(u, embed)
                push(embed, _page)
    return out


EPISODE_MIN_SECONDS = 60.0  # shorter than this is an ad/preview, never an episode


async def _download_from(sid: str, ep: str, folder: Path, quality: str, progress=None) -> Path:
    from . import engines as engine_registry

    sources = _rank_sources(await _expand_sources(await episode_sources(sid, ep)), quality)[:10]
    last: Exception | None = None
    short_note = ""
    for url, referer in sources:
        try:
            path = await asyncio.to_thread(_blocking_download, url, folder, quality,
                                           _headers_for(url, referer), progress)
        except Exception as exc:
            last = exc
            log.debug("anime download %s failed: %r", url, exc)
            continue
        # Some sites (AnimeHeaven's gate page, generic players) put a short
        # ad clip where a stream harvester finds it first — a 14s "episode"
        # is never the episode. Discard known-too-short files and move on
        # to the next candidate/source instead of sending the ad.
        info = await asyncio.to_thread(engine_registry.probe_media, path)
        duration = (info or {}).get("duration") if info else None
        if duration is not None and duration < EPISODE_MIN_SECONDS:
            short_note = f"only a {duration:.0f}s clip (ad/preview) was found on this source"
            log.info("anime %s ep %s: %s is %.0fs — ad/preview, skipping", sid, ep, url, duration)
            cleanup(path)
            continue
        return path
    log.info("anime %s ep %s: all %d source URL(s) failed (last: %r)", sid, ep, len(sources), last)
    if short_note:
        raise RuntimeError(short_note + " — try another site or the direct link")
    raise RuntimeError(str(last) if last else "no playable source found")


def _looks_playable(url: str, page_url: str = "") -> bool:
    """True when a source URL is a real media file or an embed player (not just the page)."""
    if not url or not str(url).startswith("http"):
        return False
    low = url.lower()
    if page_url and url.rstrip("/") == page_url.rstrip("/"):
        return False
    if any(x in low for x in (".mp4", ".m3u8", ".webm", ".mkv")):
        return True
    if any(x in low for x in ("/embed", "/e/", "/player", "nhplayer", "newplayer", "stream", "iframe", "/play")):
        return True
    return False


def _search_queries(title: str) -> list[str]:
    """Progressively simpler search queries for a title."""
    base = " ".join((title or "").split())
    out = [base]
    plain = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", base)
    plain = " ".join(plain.split())
    if plain and plain.lower() != base.lower():
        out.append(plain)
    words = plain.split()
    if len(words) > 2:
        out.append(" ".join(words[:2]))
    if len(words) > 1:
        out.append(words[0])
    seen, unique = set(), []
    for q in out:
        if q and q.lower() not in seen:
            seen.add(q.lower())
            unique.append(q)
    return unique


async def find_series(title: str, exclude: str = "") -> dict[str, Any] | None:
    """Find the same anime on another source that lists episodes, for empty series pages."""
    if not title:
        return None
    rows: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for query in _search_queries(title)[:2]:
        try:
            found = await search(query)
        except Exception:
            found = []
        for row in found:
            if isinstance(row, dict) and row.get("id") and row["id"] not in seen_ids:
                seen_ids.add(row["id"])
                rows.append(row)
        if len(rows) >= 12:
            break
    wanted = re.sub(r"\([^)]*\)", " ", title).strip().lower()
    first_word = title.split()[0].lower() if title.split() else ""
    ranked = sorted(rows, key=lambda r: (
        0 if str(r.get("title", "")).strip().lower() == title.strip().lower() else
        1 if wanted and wanted in str(r.get("title", "")).lower() else
        2 if first_word and first_word in str(r.get("title", "")).lower() else 3))
    for row in ranked[:10]:
        if row["id"].split(":", 1)[0] == exclude:
            continue
        try:
            info = await series(row["id"])
        except Exception:
            continue
        if info and info.get("episodes"):
            return {"row": row, "info": info}
    return None


async def _fallback_episode(title: str, ep: str, exclude: str) -> str | None:
    """Find the same anime + episode on another site that has a real playable source."""
    if not title:
        return None
    rows: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for query in _search_queries(title)[:3]:
        try:
            found = await search(query)
        except Exception:
            found = []
        for row in found:
            if isinstance(row, dict) and row.get("id") and row["id"] not in seen_ids:
                seen_ids.add(row["id"])
                rows.append(row)
    wanted = re.sub(r"\([^)]*\)", " ", title).strip().lower()
    first_word = title.split()[0].lower() if title.split() else ""
    ranked = sorted(rows, key=lambda r: (
        0 if str(r.get("title", "")).strip().lower() == title.strip().lower() else
        1 if wanted and wanted in str(r.get("title", "")).lower() else
        2 if first_word and first_word in str(r.get("title", "")).lower() else 3))
    for idx, row in enumerate(ranked[:12]):
        if row["id"].split(":", 1)[0] == exclude:
            continue
        try:
            info = await series(row["id"])
        except Exception:
            continue
        episodes = (info or {}).get("episodes") or []
        match = next((e for e in episodes if str(e.get("num")) == str(ep)), None)
        if match is None and len(episodes) == 1:
            match = episodes[0]
        if not match:
            continue
        try:
            urls = await episode_sources(row["id"], str(match.get("num") or ep))
        except Exception:
            continue
        ep_url = str(match.get("url") or "")
        playable = [u for u in urls if _looks_playable(u, ep_url)]
        if not playable and ep_url and idx < 5:
            # the episode page may hide its stream in packed JS / an iframe:
            # sniff it once before writing this site off
            try:
                sniffed = await asyncio.to_thread(_sniff_streams, ep_url)
            except Exception:
                sniffed = []
            playable = [u for u in sniffed if _looks_playable(u, ep_url)]
        if not playable:
            continue  # this site has no real stream either
        log.info("anime fallback: %s ep %s -> %s", title, ep, row["id"])
        return row["id"]
    return None


async def download_episode(sid: str, ep: str, quality: str = "720", title: str = "",
                           progress=None) -> Path:
    """Download one episode with every engine; fall back to other sites when needed."""
    if not has_ytdlp():
        # Not fatal: direct-file/HLS sources still download via ffmpeg/aria2/etc.
        log.info("yt-dlp not installed; relying on the other download engines")
    folder = config.DATA_DIR / "anime" / re.sub(r"[^A-Za-z0-9_.-]", "_", f"{sid}_{ep}")
    last: Exception | None = None
    try:
        return await _download_from(sid, ep, folder, quality, progress)
    except Exception as exc:
        last = exc
    # cross-source fallback: same title + episode on another working site
    try:
        info = await series(sid)
        title = title or (info or {}).get("title") or ""
    except Exception:
        pass
    other = await _fallback_episode(title, ep, sid.split(":", 1)[0])
    if other:
        log.info("anime fallback: %s ep %s failed on %s, trying %s", title, ep, sid, other)
        try:
            return await _download_from(other, ep, folder, quality, progress)
        except Exception as exc:
            last = exc
    raise RuntimeError(str(last) if last else "no playable source found")


def _flood_wait(exc: Exception) -> float | None:
    """Seconds Telegram wants us to wait after a FLOOD_WAIT error, else None."""
    value = getattr(exc, "value", None)
    if isinstance(value, (int, float)) and value > 0 and "Flood" in type(exc).__name__:
        return float(value)
    m = re.search(r"FLOOD_WAIT_(\d+)", str(getattr(exc, "CODE", "") or ""))
    return float(m.group(1)) if m else None


async def send_episode(bot, chat, path, caption) -> Any:
    """Send a downloaded episode as a streaming video with a generated thumbnail.

    Transient upload failures (network resets, expired file references) get
    one retry after a short pause; FloodWait errors get Telegram's own wait
    (up to two) instead of wasting that retry; a TypeError means the client
    has no thumbnail support, so retry once without it. The last error
    propagates. Returns the sent message (for callers that may delete it
    later, see the autodel privacy timer).
    """
    from . import engines as engine_registry

    thumb = await asyncio.to_thread(engine_registry.extract_thumbnail, Path(path))
    sender = getattr(bot, "send_video", None)
    if sender is None:
        return await bot.send_document(chat, str(path), caption=caption)
    kwargs: dict[str, Any] = {"caption": caption, "supports_streaming": True}
    if thumb:
        kwargs["thumb"] = str(thumb)
    last_exc: Exception | None = None
    attempts = 0
    flood_waits = 0
    while True:
        attempts += 1
        try:
            return await sender(chat, str(path), **kwargs)
        except TypeError:
            kwargs.pop("thumb", None)  # older clients without thumbnail support
            return await sender(chat, str(path), **kwargs)
        except Exception as exc:
            last_exc = exc
            wait = _flood_wait(exc)
            if wait is not None and flood_waits < 2:
                flood_waits += 1
                await asyncio.sleep(min(wait + 2, 180))
                continue
            if attempts < 2:
                await asyncio.sleep(2)
                continue
            raise


def sources(adult: bool = False) -> list[tuple[str, str, bool]]:
    """(key, name, is_adult) for every anime/hanime source the bot can search."""
    rows = [("allanime", "AllAnime", False), ("animepahe", "AnimePahe", False)]
    rows += [(site.key, site.name, site.adult) for site in anime_sites.SITES.values()]
    return [row for row in rows if adult or not row[2]]


def cleanup(path: Path | str | None) -> None:
    """Delete a downloaded episode file and its empty folder after sending."""
    if not path:
        return
    try:
        target = Path(path)
        if target.exists():
            target.unlink()
        folder = target.parent
        root = config.DATA_DIR / "anime"
        try:
            if folder.exists() and folder != root and root in folder.parents:
                shutil.rmtree(folder, ignore_errors=True)
        except OSError:
            pass
    except OSError:
        pass


def cleanup_old(max_age_hours: float = 12.0) -> int:
    """Remove leftover episode files from earlier crashes/restarts."""
    import time as _time

    root = config.DATA_DIR / "anime"
    removed = 0
    try:
        if not root.exists():
            return 0
        cutoff = _time.time() - max_age_hours * 3600
        for folder in root.iterdir():
            try:
                if folder.is_dir() and folder.stat().st_mtime < cutoff:
                    shutil.rmtree(folder, ignore_errors=True)
                    removed += 1
            except OSError:
                continue
    except OSError:
        pass
    return removed
