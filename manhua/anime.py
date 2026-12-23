"""Anime downloader mode: search AllAnime and download episodes with yt-dlp."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import subprocess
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


def _blocking_gql(query: str, variables: dict[str, Any]) -> dict | None:
    import json

    try:
        reply = requests.get(API, params={"variables": json.dumps(variables), "query": query},
                             headers=HEADERS, timeout=20)
        if reply.status_code != 200:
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
            "cover": show.get("thumbnail") or "",
            "source": "AllAnime",
        })
    return out


def _blocking_pahe_search(query: str) -> list[dict[str, Any]]:
    try:
        reply = requests.get("https://animepahe.ru/api", params={"m": "search", "q": query},
                             headers={**HEADERS, "Cookie": "__ddg2_=1", "Referer": "https://animepahe.ru/"},
                             timeout=15)
        data = reply.json() if reply.status_code == 200 else {}
    except Exception as exc:
        log.debug("animepahe search failed: %r", exc)
        return []
    out = []
    for item in (data.get("data") or [])[:15]:
        sess = item.get("session")
        if not sess:
            continue
        out.append({"id": f"pahe:{sess}", "title": " ".join(str(item.get("title") or sess).split()),
                    "url": f"https://animepahe.ru/anime/{sess}", "cover": item.get("poster") or "",
                    "source": "AnimePahe"})
    return out


def _blocking_gogo_search(query: str) -> list[dict[str, Any]]:
    from bs4 import BeautifulSoup
    from urllib.parse import quote_plus, urljoin

    base = "https://anitaku.io"
    try:
        reply = requests.get(f"{base}/search.html", params={"keyword": query}, headers=HEADERS, timeout=15)
        if reply.status_code != 200:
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


async def _extra_search(query: str) -> list[dict[str, Any]]:
    """AllAnime + AnimePahe (best effort; blocked/empty just return nothing)."""
    out: list[dict[str, Any]] = []
    for part in await asyncio.gather(_timed(_search_allanime(query)),
                                     _timed(asyncio.to_thread(_blocking_pahe_search, query)),
                                     return_exceptions=True):
        if isinstance(part, list):
            out.extend(part)
    return out


async def search(query: str, adult: bool = False, progress=None) -> list[dict[str, Any]]:
    """Search every configured anime/hanime source; partial results come back in time."""
    parts = await asyncio.gather(
        anime_sites.search_all(query, adult=adult, progress=progress, deadline=12.0),
        _timed(_extra_search(query), 12.0),
        return_exceptions=True,
    )
    out, seen = [], set()
    for part in parts:
        if not isinstance(part, list):
            continue
        for item in part:
            key = (item["title"].lower(), item.get("source", ""))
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
    return out[:60]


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

    episodes = [{"num": str(n), "title": f"Episode {n}", "url": f"{BASE}/watch/{sid}/{n}"}
                for n in sorted(nums, key=order)]
    return {"id": sid, "title": " ".join(str(show.get("name") or sid).split()),
            "cover": show.get("thumbnail") or "", "episodes": episodes}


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
    opts = {
        "format": _quality_format(quality),
        "outtmpl": str(folder / "%(title).80s.%(ext)s"),
        "quiet": True, "no_warnings": True, "noprogress": True, "noplaylist": True,
        "retries": 5, "fragment_retries": 10, "concurrent_fragment_downloads": 4,
        "http_headers": headers or {}, "geo_bypass": True, "nocheckcertificate": True,
        "hls_prefer_native": True,
    }
    if shutil.which("ffmpeg"):
        opts["merge_output_format"] = "mp4"
    else:
        # no ffmpeg: cannot merge separate video/audio streams
        opts["format"] = "b"
    if shutil.which("aria2c"):
        # faster, resumable segmented download for direct/HLS streams
        opts["external_downloader"] = {"default": "aria2c", "m3u8": "native"}
        opts["external_downloader_args"] = {"default": ["-x", "8", "-s", "8", "-k", "1M", "--console-log-level=warn"]}
    return opts


def _aria2_download(url: str, folder: Path, headers: dict[str, str], filename: str = "") -> Path | None:
    """Direct aria2c download for a plain media URL."""
    exe = shutil.which("aria2c")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / (filename or "video.mp4")
    cmd = [exe, "-x", "8", "-s", "8", "-k", "1M", "--console-log-level=warn",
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


def _blocking_download(url: str, folder: Path, quality: str, headers: dict[str, str]) -> Path:
    import yt_dlp

    folder.mkdir(parents=True, exist_ok=True)
    last: Exception | None = None
    try:
        with yt_dlp.YoutubeDL(_ytdlp_opts(url, folder, quality, headers)) as ydl:
            info = ydl.extract_info(url, download=True)
            if info and info.get("entries"):
                info = info["entries"][0]
            path = Path(ydl.prepare_filename(info or {}))
        if path.exists() and path.stat().st_size > 1024:
            return path
    except Exception as exc:
        last = exc
        log.debug("yt-dlp failed for %s: %r", url, exc)
    # fallback: direct aria2c download for plain mp4 links
    if ".mp4" in url.lower() or ".m3u8" not in url.lower():
        direct = _direct_download(url, folder, headers, quality)
        if direct:
            return direct
    candidates = [p for p in folder.glob("*") if p.is_file()
                  and p.suffix.lower() not in (".part", ".ytdl", ".jpg", ".png", ".webp", ".m3u8")]
    if candidates:
        return max(candidates, key=lambda p: p.stat().st_mtime)
    raise RuntimeError(str(last) if last else "download produced no file")


async def _download_from(sid: str, ep: str, folder: Path, quality: str) -> Path:
    sources = await episode_sources(sid, ep)
    last: Exception | None = None
    for url in sources:
        try:
            return await asyncio.to_thread(_blocking_download, url, folder, quality, HEADERS)
        except Exception as exc:
            last = exc
            log.debug("anime download %s failed: %r", url, exc)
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
            if row["id"] not in seen_ids:
                seen_ids.add(row["id"])
                rows.append(row)
    wanted = re.sub(r"\([^)]*\)", " ", title).strip().lower()
    ranked = sorted(rows, key=lambda r: (
        0 if r["title"].strip().lower() == title.strip().lower() else
        1 if wanted and wanted in r["title"].lower() else
        2 if title.split()[0].lower() in r["title"].lower() else 3))
    for row in ranked[:12]:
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
        if not playable:
            continue  # this site has no real stream either
        log.info("anime fallback: %s ep %s -> %s", title, ep, row["id"])
        return row["id"]
    return None


async def download_episode(sid: str, ep: str, quality: str = "720", title: str = "") -> Path:
    """Download one episode. If the chosen site has no playable stream, try other sites."""
    if not has_ytdlp():
        raise RuntimeError("yt-dlp is not installed on the server yet")
    folder = config.DATA_DIR / "anime" / re.sub(r"[^A-Za-z0-9_.-]", "_", f"{sid}_{ep}")
    last: Exception | None = None
    try:
        return await _download_from(sid, ep, folder, quality)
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
            return await _download_from(other, ep, folder, quality)
        except Exception as exc:
            last = exc
    raise RuntimeError(str(last) if last else "no playable source found")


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
