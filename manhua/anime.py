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
    for part in await asyncio.gather(_timed(_search_allanime(query), 5.0),
                                     _timed(asyncio.to_thread(_blocking_pahe_search, query), 5.0),
                                     return_exceptions=True):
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


async def search(query: str, adult: bool = False, progress=None, on_found=None) -> list[dict[str, Any]]:
    """Search every configured anime/hanime source; partial results come back in time."""
    results = await asyncio.gather(
        anime_sites.search_all(query, adult=adult, progress=progress, deadline=10.0, on_found=on_found),
        _timed(_extra_search(query), 6.0),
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
            key = (str(item["title"]).lower(), item.get("source", ""))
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
    return out[:60]


async def _pahe_series(sid: str) -> dict[str, Any] | None:
    def fetch():
        episodes = []
        title = ""   # the release API has no series title; callers fall back to the search result title
        cover = ""
        for page in range(1, 6):
            try:
                reply = requests.get("https://animepahe.ru/api", params={"m": "release", "id": sid,
                                     "sort": "episode_asc", "page": page},
                                     headers={**HEADERS, "Cookie": "__ddg2_=1", "Referer": "https://animepahe.ru/"},
                                     timeout=15)
                data = reply.json() if reply.status_code == 200 else {}
            except Exception:
                break
            if not data.get("data"):
                break
            for ep in data["data"]:
                if not title:
                    # only unambiguous series-title fields; a plain "title" here would be the episode's
                    for field in ("anime_title", "animeTitle", "series_title"):
                        value = " ".join(str(ep.get(field) or "").split())
                        if value:
                            title = value
                            break
                if not cover:
                    cover = str(ep.get("poster") or ep.get("cover") or ep.get("image") or "")
                num = str(ep.get("episode"))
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
        reply = requests.get(f"{base}/category/{slug}", headers=HEADERS, timeout=15)
        if reply.status_code != 200:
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


def _fmt_speed(bps: float) -> str:
    if not bps or bps <= 0:
        return "—"
    return f"{bps / 1048576:.1f} MB/s" if bps >= 1048576 else f"{bps / 1024:.0f} KB/s"


def _fmt_eta(seconds: float) -> str:
    if not seconds or seconds <= 0:
        return "—"
    seconds = int(seconds)
    return f"{seconds // 60}m {seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"


def _report(progress, **payload) -> None:
    if not progress:
        return
    try:
        progress(payload)
    except Exception:
        pass


def _size_of(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _blocking_aria2(url: str, folder: Path, headers: dict[str, str], out_name: str,
                    progress=None, timeout: int = 1200) -> Path | None:
    """Download with aria2c and report live speed/percent by polling the file size."""
    exe = shutil.which("aria2c")
    if not exe:
        return None
    import threading
    import time as _time

    folder.mkdir(parents=True, exist_ok=True)
    out = folder / out_name
    cmd = [exe, "-x", "8", "-s", "8", "-k", "1M", "--console-log-level=warn",
           "--allow-overwrite=true", "--auto-file-renaming=false", "-o", out_name, "-d", str(folder)]
    for key, value in (headers or {}).items():
        cmd.append(f"--header={key}: {value}")
    cmd.append(url)
    total = [0]
    try:
        # Content-Length first so the bar has a total
        head = requests.head(url, headers=headers or {}, timeout=10, allow_redirects=True)
        total[0] = int(head.headers.get("Content-Length") or 0)
    except Exception:
        pass
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as exc:
        log.debug("aria2c spawn failed: %r", exc)
        return None
    stop = threading.Event()
    start = _time.monotonic()

    def watch() -> None:
        last_size, last_t = _size_of(out), _time.monotonic()
        while not stop.wait(1.0):
            size, now = _size_of(out), _time.monotonic()
            dt = max(0.001, now - last_t)
            speed = max(0.0, (size - last_size) / dt)
            last_size, last_t = size, now
            pct = (size / total[0] * 100) if total[0] else 0.0
            eta = ((total[0] - size) / speed) if total[0] and speed > 0 else 0
            _report(progress, engine="aria2", done=size, total=total[0], pct=pct, speed=speed, eta=eta)

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    try:
        code = proc.wait(timeout=timeout)
    except Exception:
        proc.kill()
        code = -1
    finally:
        stop.set()
    if code == 0 and out.exists() and out.stat().st_size > 1024:
        _report(progress, engine="aria2", done=out.stat().st_size, total=total[0] or out.stat().st_size,
                pct=100.0, speed=0, eta=0)
        return out
    return None


def _blocking_ffmpeg(url: str, folder: Path, headers: dict[str, str], out_name: str,
                     progress=None, timeout: int = 1800) -> Path | None:
    """Download an HLS/m3u8 stream with ffmpeg, reporting live progress."""
    exe = shutil.which("ffmpeg")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / out_name
    cmd = [exe, "-y", "-loglevel", "error", "-stats", "-i", url, "-c", "copy", "-bsf:a", "aac_adtstoasc", str(out)]
    if headers:
        cmd[cmd.index("-i"):cmd.index("-i")] = ["-headers", "".join(f"{k}: {v}\r\n" for k, v in headers.items())]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    except Exception:
        return None
    import threading
    stop = threading.Event()
    total = [0]

    def watch() -> None:
        last_size, last_t = _size_of(out), __import__("time").monotonic()
        while not stop.wait(1.0):
            size, now = _size_of(out), __import__("time").monotonic()
            dt = max(0.001, now - last_t)
            speed = max(0.0, (size - last_size) / dt)
            last_size, last_t = size, now
            _report(progress, engine="ffmpeg", done=size, total=total[0], pct=0.0, speed=speed, eta=0)

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    try:
        proc.wait(timeout=timeout)
    except Exception:
        proc.kill()
    finally:
        stop.set()
    if out.exists() and out.stat().st_size > 1024:
        _report(progress, engine="ffmpeg", done=out.stat().st_size, total=out.stat().st_size, pct=100.0, speed=0, eta=0)
        return out
    return None


def _blocking_http(url: str, folder: Path, headers: dict[str, str], out_name: str,
                   progress=None, timeout: int = 900) -> Path | None:
    """Plain streaming HTTP download with requests (last-resort engine)."""
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / out_name
    try:
        with requests.get(url, headers=headers or {}, stream=True, timeout=30) as reply:
            if reply.status_code != 200:
                return None
            total = int(reply.headers.get("Content-Length") or 0)
            done = 0
            import time as _time
            start = _time.monotonic()
            with open(out, "wb") as fh:
                for chunk in reply.iter_content(chunk_size=256 * 1024):
                    if not chunk:
                        continue
                    fh.write(chunk)
                    done += len(chunk)
                    elapsed = max(0.001, _time.monotonic() - start)
                    speed = done / elapsed
                    pct = (done / total * 100) if total else 0.0
                    eta = ((total - done) / speed) if total and speed > 0 else 0
                    _report(progress, engine="http", done=done, total=total, pct=pct, speed=speed, eta=eta)
        if out.exists() and out.stat().st_size > 1024:
            return out
    except Exception as exc:
        log.debug("http download failed: %r", exc)
    return None


def _blocking_download(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path:
    """Try every available engine until one produces a file.

    Order adapts to the URL: HLS/DASH goes to ffmpeg/N_m3u8DL-RE/streamlink early,
    plain media files go to aria2/wget2/curl/axel early; yt-dlp handles the rest.
    """
    from . import engines as engine_registry

    folder.mkdir(parents=True, exist_ok=True)
    low = url.lower()
    is_hls = ".m3u8" in low or ".mpd" in low
    is_file = any(ext in low for ext in (".mp4", ".webm", ".mkv", ".mov", ".avi", ".flv"))

    if is_hls:
        order = ["yt-dlp", "ffmpeg", "N_m3u8DL-RE", "streamlink", "aria2", "wget2", "wget", "curl", "axel", "http"]
    elif is_file:
        order = ["yt-dlp", "aria2", "wget2", "curl", "axel", "wget", "ffmpeg", "streamlink", "http"]
    else:
        order = ["yt-dlp", "streamlink", "ffmpeg", "aria2", "you-get", "lux", "gallery-dl",
                 "N_m3u8DL-RE", "wget2", "wget", "curl", "axel", "http"]

    last: Exception | None = None
    for key in order:
        if key == "yt-dlp":
            if not engine_registry.installed("yt-dlp"):
                continue
            try:
                path = engine_registry.run_ytdlp(url, folder, quality, headers, progress,
                                                  opts=_ytdlp_opts(url, folder, quality, headers))
                if path:
                    return path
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
        try:
            path = runner(url, folder, quality, headers, progress)
            if path and path.exists() and path.stat().st_size > 1024:
                return path
        except Exception as exc:
            last = exc
            log.debug("%s failed for %s: %r", key, url, exc)

    candidates = [p for p in folder.glob("*") if p.is_file()
                  and p.suffix.lower() not in (".part", ".ytdl", ".jpg", ".png", ".webp", ".m3u8", ".tmp")]
    if candidates:
        return max(candidates, key=lambda p: p.stat().st_size)
    raise RuntimeError(str(last) if last else "download produced no file")


def _blocking_probe(url: str, headers: dict[str, str]) -> list[int]:
    """Available video heights for a source URL (via yt-dlp metadata)."""
    try:
        import yt_dlp
    except Exception:
        return []
    try:
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True,
                               "http_headers": headers or {}, "nocheckcertificate": True,
                               "geo_bypass": True}) as ydl:
            info = ydl.extract_info(url, download=False)
        if info and info.get("entries"):
            info = info["entries"][0]
        heights = {int(f["height"]) for f in (info or {}).get("formats") or []
                   if f.get("height") and f.get("vcodec") != "none"}
        return sorted(heights, reverse=True)
    except Exception as exc:
        log.debug("probe failed for %s: %r", url, exc)
        return []


_quality_cache: dict[tuple[str, str], list[int]] = {}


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


async def probe_qualities(sid: str, ep: str) -> list[int]:
    """Detect which video heights this episode actually offers."""
    key = (sid, str(ep))
    if key in _quality_cache:
        return _quality_cache[key]
    try:
        sources = await episode_sources(sid, ep)
    except Exception:
        return []
    heights: list[int] = []
    for url in sources[:3]:
        heights = await asyncio.to_thread(_blocking_probe, url, HEADERS)
        if heights:
            break
    if heights:
        if len(_quality_cache) > 300:
            _quality_cache.clear()
        _quality_cache[key] = heights
    return heights


async def _download_from(sid: str, ep: str, folder: Path, quality: str, progress=None) -> Path:
    sources = await episode_sources(sid, ep)
    last: Exception | None = None
    for url in sources:
        try:
            return await asyncio.to_thread(_blocking_download, url, folder, quality, HEADERS, progress)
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
    ranked = sorted(rows, key=lambda r: (
        0 if str(r.get("title", "")).strip().lower() == title.strip().lower() else
        1 if wanted and wanted in str(r.get("title", "")).lower() else
        2 if title.split()[0].lower() in str(r.get("title", "")).lower() else 3))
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
    ranked = sorted(rows, key=lambda r: (
        0 if str(r.get("title", "")).strip().lower() == title.strip().lower() else
        1 if wanted and wanted in str(r.get("title", "")).lower() else
        2 if title.split()[0].lower() in str(r.get("title", "")).lower() else 3))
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


async def download_episode(sid: str, ep: str, quality: str = "720", title: str = "",
                           progress=None) -> Path:
    """Download one episode with every engine; fall back to other sites when needed."""
    if not has_ytdlp():
        raise RuntimeError("yt-dlp is not installed on the server yet")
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
