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


async def search(query: str, adult: bool = False) -> list[dict[str, Any]]:
    """Search every anime source in parallel with a per-source timeout.

    Slow or dead sites never hold the whole search: whatever answers in time is
    returned, fastest sources included.
    """
    gate = asyncio.Semaphore(SEARCH_LANES)

    async def guarded(coro):
        async with gate:
            return await _timed(coro)

    jobs = [
        guarded(_search_allanime(query)),
        guarded(asyncio.to_thread(_blocking_pahe_search, query)),
        guarded(asyncio.to_thread(_blocking_gogo_search, query)),
        guarded(_search_wp(query)),
    ]
    if adult:
        jobs.append(guarded(_search_adult(query)))
    parts = await asyncio.gather(*jobs, return_exceptions=True)
    out, seen = [], set()
    for part in parts:
        if isinstance(part, Exception):
            continue
        for item in part:
            key = (item["title"].lower(), item.get("source", ""))
            if key in seen:
                continue
            seen.add(key)
            out.append(item)
    return out[:60]


async def series(sid: str) -> dict[str, Any] | None:
    if sid.startswith("pahe:"):
        return await _pahe_series(sid[5:])
    if sid.startswith("gogo:"):
        return await asyncio.to_thread(_gogo_series, sid[5:])
    if sid.startswith("hanime:"):
        return await _hanime_series(sid[7:])
    for sf, name, base in WP_ANIME:
        if sid.startswith(sf + ":"):
            return await _wp_series(sf, base, sid[len(sf) + 1:])
    for sf, name, base, paths in ADULT_TUBES:
        if sid.startswith(sf + ":"):
            return await _tube_series(sf, base, sid[len(sf) + 1:])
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


async def _pahe_series(sid: str) -> dict[str, Any] | None:
    def fetch():
        episodes = []
        title = sid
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
                num = str(ep.get("episode"))
                sess = ep.get("session")
                episodes.append({"num": num, "title": f"Episode {num}", "url": f"https://animepahe.ru/play/{sid}/{sess}",
                                 "session": sess})
            if page >= (data.get("last_page") or 1):
                break
        return {"id": f"pahe:{sid}", "title": title, "cover": "", "episodes": episodes}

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
    return {"id": f"gogo:{slug}", "title": title, "cover": "", "episodes": episodes}


def _decode_source(url: str) -> str:
    if isinstance(url, str) and url.startswith("--"):
        try:
            return bytes.fromhex(url[2:]).decode("utf-8", "ignore")
        except ValueError:
            return url
    return url or ""


async def episode_sources(sid: str, ep: str) -> list[str]:
    if sid.startswith("hanime:"):
        info = await series(sid)
        match = next((e for e in (info or {}).get("episodes", []) if str(e.get("num")) == str(ep)), None)
        return [match["url"]] if match and match.get("url") else []
    if any(sid.startswith(sf + ":") for sf, _, _, _ in ADULT_TUBES):
        info = await series(sid)
        match = next((e for e in (info or {}).get("episodes", []) if str(e.get("num")) == str(ep)), None)
        return [match["url"]] if match and match.get("url") else []
    if any(sid.startswith(sf + ":") for sf, _, _ in WP_ANIME):
        info = await series(sid)
        match = next((e for e in (info or {}).get("episodes", []) if str(e.get("num")) == str(ep)), None)
        return [match["url"]] if match and match.get("url") else []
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


# ------------------------------------------------------------------ WordPress anime themes
# Shared scraper for the common WP anime theme (search at /?s=, cards .bs, episodes .eplister).
WP_ANIME = [
    ("9anime", "9anime", "https://9anime.org.lv"),
    ("nosub", "AnimeNoSub", "https://animenosub.to"),
    ("anikoto", "AniKoto", "https://anikoto.cz"),
    ("animeheaven", "AnimeHeaven", "https://animeheaven.me"),
    ("animez", "AnimeZ", "https://animez.to"),
    ("animesuge", "AnimeSuge", "https://animesuge.com"),
    ("animeowl", "AnimeOwl", "https://animeowl.to"),
    ("animekai", "AnimeKai", "https://animekai.to"),
    ("hianime", "HiAnime", "https://hianime.to"),
    ("miruro", "Miruro", "https://www.miruro.tv"),
    ("kaido", "Kaido", "https://kaido.to"),
    ("aniwave", "AniWave", "https://aniwave.nl"),
    ("aniwatch", "AniWatch", "https://aniwatch.to"),
    ("animefenix", "AnimeFenix", "https://animefenix2.tv"),
    ("animevsub", "AnimeVSub", "https://animevsub.tv"),
    ("animesama", "Anime-Sama", "https://anime-sama.fr"),
    ("voiranime", "VoirAnime", "https://voiranime.to"),
    ("tokyvideo", "TokyVideo", "https://www.tokyvideo.com"),
    ("nyaa", "Nyaa", "https://nyaa.si"),
    ("gogo3", "GogoAnime3", "https://gogoanime3.co"),
]


def _blocking_wp_search(sf: str, name: str, base: str, query: str) -> list[dict[str, Any]]:
    from bs4 import BeautifulSoup
    from urllib.parse import urljoin

    try:
        reply = requests.get(base.rstrip("/") + "/", params={"s": query},
                             headers={**HEADERS, "Referer": base + "/"}, timeout=15)
        if reply.status_code != 200:
            return []
        soup = BeautifulSoup(reply.text, "html.parser")
    except Exception as exc:
        log.debug("wp anime search %s failed: %r", name, exc)
        return []
    out, seen = [], set()
    for card in soup.select(".listupd .bs, .bs, .listo .bs"):
        link = card.select_one("a[href]")
        if not link:
            continue
        href = urljoin(base + "/", link["href"])
        if href in seen:
            continue
        seen.add(href)
        title_node = card.select_one(".tt, .title, h2, h3")
        title = " ".join((title_node.get_text() if title_node else link.get("title") or link.get_text()).split())
        if not title:
            continue
        img = card.select_one("img")
        cover = ""
        if img:
            cover = img.get("data-lazy-src") or img.get("data-src") or img.get("src") or ""
            if cover and not cover.startswith("http"):
                cover = urljoin(base + "/", cover)
        out.append({"id": f"{sf}:{href}", "title": title, "url": href, "cover": cover, "source": name})
        if len(out) >= 15:
            break
    return out


async def _wp_series(sf: str, base: str, url: str) -> dict[str, Any] | None:
    def fetch():
        from bs4 import BeautifulSoup
        from urllib.parse import urljoin

        try:
            reply = requests.get(url, headers={**HEADERS, "Referer": base + "/"}, timeout=15)
            soup = BeautifulSoup(reply.text, "html.parser") if reply.status_code == 200 else None
        except Exception:
            soup = None
        title = ""
        cover = ""
        if soup:
            node = soup.select_one("h1.entry-title, h1")
            title = " ".join(node.get_text().split()) if node else ""
            og = soup.select_one('meta[property="og:image"]')
            cover = og.get("content", "") if og else ""
        title = title or url.rstrip("/").split("/")[-1].replace("-", " ").title()
        episodes = []
        if soup:
            for link in soup.select(".eplister li a, .episode-list a, .episodios a"):
                href = link.get("href")
                if not href:
                    continue
                full = urljoin(base + "/", href)
                label = " ".join(link.get_text().split()) or f"Episode {len(episodes) + 1}"
                num_node = link.select_one(".num, .epl-num")
                num = " ".join(num_node.get_text().split()) if num_node else ""
                if not num:
                    m = re.search(r"(\d+(?:\.\d+)?)", label) or re.search(r"episode-(\d+)", full)
                    num = m.group(1) if m else str(len(episodes) + 1)
                episodes.append({"num": num, "title": f"Episode {num}", "url": full})
        episodes.sort(key=lambda e: float(e["num"]) if str(e["num"]).replace(".", "", 1).isdigit() else 0)
        if not episodes:
            episodes = [{"num": "1", "title": title, "url": url}]
        return {"id": f"{sf}:{url}", "title": title, "cover": cover, "episodes": episodes}

    return await asyncio.to_thread(fetch)


async def _search_wp(query: str) -> list[dict[str, Any]]:
    parts = await asyncio.gather(
        *(asyncio.to_thread(_blocking_wp_search, sf, name, base, query) for sf, name, base in WP_ANIME),
        return_exceptions=True,
    )
    out = []
    for part in parts:
        if isinstance(part, Exception):
            continue
        out.extend(part)
    return out


# ------------------------------------------------------------------ adult (18+) sources
# Only searched when the user has 18+ enabled in settings.
# Verified working tubes first, then a broad set of known tubes using the same parser.
ADULT_TUBES = [
    ("hcity", "Hentai City", "https://hentaicity.com", ["/search/{q}/", "/?q={q}", "/?s={q}"]),
    ("whentai", "WatchHentai", "https://watchhentai.net", ["/?s={q}", "/search/{q}/"]),
    ("hstream", "HStream.moe", "https://hstream.moe", ["/search?query={q}"]),
    ("mhmovie", "My Hentai Movie", "https://myhentaimovie.com", ["/search?keyword={q}"]),
    ("hocean", "Hentai Ocean", "https://hentaiocean.com", ["/explore?q={q}"]),
    ("hgasm", "HentaiGasm", "https://hentaigasm.com", ["/?s={q}"]),
    ("hmama", "HentaiMama", "https://hentaimama.io", ["/?s={q}"]),
    ("hbros", "HentaiBros", "https://hentaibros.net", ["/?s={q}"]),
    ("hhaven", "HentaiHaven", "https://hentaihaven.com", ["/?s={q}"]),
    ("h4free", "Hentai4Free", "https://hentai4free.net", ["/?q={q}", "/?s={q}"]),
    ("hfox", "HentaiFox", "https://hentaifox.com", ["/?s={q}"]),
    ("hrose", "HentaiRose", "https://hentairose.com", ["/?s={q}"]),
    ("hpros", "HentaiPros", "https://www.hentaipros.com", ["/?s={q}"]),
    ("hzilla", "HentaiZilla", "https://hentaizilla.com", ["/?s={q}"]),
    ("hstream2", "HentaiStream", "https://tube.hentaistream.com", ["/?s={q}"]),
    ("hworld", "HentaiWorld", "https://hentaiworld.tv", ["/search?query={q}", "/search?q={q}"]),
    ("hyes", "HentaiYes", "https://hentaiyes.com", ["/?s={q}"]),
    ("hsh", "Hentai.sh", "https://hentai.sh", ["/?s={q}"]),
    ("hcity2", "HentaiCity.tv", "https://www.hentaicity.com", ["/?s={q}"]),
    ("hmama2", "HentaiMama.tv", "https://hentaimama.tv", ["/?s={q}"]),
    ("hgasm2", "HentaiGasm.tv", "https://hentaigasm.tv", ["/?s={q}"]),
    ("hier", "HentaiEra", "https://hentaiera.com", ["/?s={q}", "/search/{q}/"]),
    ("hpulse", "HentaiPulse", "https://hentaipulse.com", ["/?s={q}"]),
    ("hverse", "Hentaverse", "https://hentaverse.com", ["/?s={q}"]),
    ("oppai", "Oppai.stream", "https://oppai.stream", ["/?s={q}"]),
    ("htv", "Hentai.tv", "https://hentai.tv", ["/?s={q}"]),
    ("hok", "HentaiOk", "https://hentaiok.com", ["/?s={q}"]),
    ("hplay", "HentaiPlay", "https://hentaiplay.com", ["/?s={q}"]),
    ("hmoon", "HentaiMoon", "https://hentaimoon.net", ["/?s={q}"]),
    ("htime", "HentaiTime", "https://hentaitime.com", ["/?s={q}"]),
    ("h4you", "Hentai4You", "https://hentai4you.com", ["/?s={q}"]),
    ("h720", "Hentai720", "https://hentai720.com", ["/?s={q}"]),
    ("hshare", "HentaiShare", "https://hentaishare.com", ["/?s={q}"]),
    ("hplus", "HentaiPlus", "https://hentaiplus.com", ["/?s={q}"]),
    ("hx", "HentaiX", "https://hentaix.com", ["/?s={q}"]),
    ("h3d", "Hentai3D", "https://hentai3d.com", ["/?s={q}"]),
    ("hsub", "HentaiSub", "https://hentaisub.com", ["/?s={q}"]),
    ("hod", "HentaiOD", "https://hentaiod.com", ["/?s={q}"]),
    ("hon", "HentaiOn", "https://hentaion.com", ["/?s={q}"]),
    ("hid", "HentaiID", "https://www.hentaiid.tv", ["/?s={q}"]),
    ("hfreak", "HentaiFreak", "https://hentaifreak.org", ["/?s={q}"]),
    ("hvn", "HentaiVN", "https://hentaivn.tv", ["/?s={q}"]),
    ("hhavenxxx", "HentaiHaven.xxx", "https://hentaihaven.xxx", ["/?s={q}"]),
    ("hohentai", "Ohentai", "https://ohentai.org", ["/?s={q}"]),
    ("hplay2", "HentaiPlay2", "https://hentaiplay.net", ["/?s={q}"]),
    ("hstream3", "HStream.tv", "https://hstream.tv", ["/?s={q}"]),
    ("hanime2", "HAnime.tv", "https://hanime.tv", ["/?s={q}"]),
    ("hhaven2", "HentaiHaven.to", "https://hentaihaven.to", ["/?s={q}"]),
    ("hfox2", "HentaiFox2", "https://hentaifox.com", ["/search/?q={q}"]),
    ("hmama3", "HentaiMama3", "https://hentaimama.net", ["/?s={q}"]),
    ("hpros2", "HentaiPros2", "https://hentaipros.com", ["/?s={q}"]),
    ("hpulse2", "HentaiPulse2", "https://hentaipulse.net", ["/?s={q}"]),
    ("hworld2", "HentaiWorld2", "https://hentaiworld.com", ["/?s={q}"]),
    ("hcity3", "HentaiCity3", "https://hentaicity.com", ["/?s={q}"]),
    ("hocean2", "HentaiOcean2", "https://hentaiocean.com", ["/?s={q}"]),
    ("hgasm3", "HentaiGasm3", "https://hentaigasm.com", ["/?s={q}"]),
    ("hbros2", "HentaiBros2", "https://hentaibros.com", ["/?s={q}"]),
    ("hrose2", "HentaiRose2", "https://hentairose.net", ["/?s={q}"]),
    ("hstream4", "HentaiStream2", "https://hentaistream.com", ["/?s={q}"]),
    ("hworld3", "HentaiWorld3", "https://hentaiworld.tv", ["/search?q={q}"]),
    ("hhaven3", "HentaiHaven.org", "https://hentaihaven.org", ["/?s={q}"]),
    ("hhaven4", "HentaiHaven.net", "https://hentaihaven.net", ["/?s={q}"]),
    ("hgasm4", "HentaiGasm.org", "https://hentaigasm.org", ["/?s={q}"]),
    ("hmama4", "HentaiMama.org", "https://hentaimama.org", ["/?s={q}"]),
    ("hbros3", "HentaiBros.org", "https://hentaibros.org", ["/?s={q}"]),
    ("hworld4", "HentaiWorld.org", "https://hentaiworld.org", ["/?s={q}"]),
    ("hzilla2", "HentaiZilla.org", "https://hentaizilla.org", ["/?s={q}"]),
    ("hpulse3", "HentaiPulse.org", "https://hentaipulse.org", ["/?s={q}"]),
    ("h4free2", "Hentai4Free.org", "https://hentai4free.org", ["/?s={q}"]),
    ("hyes2", "HentaiYes.net", "https://hentaiyes.net", ["/?s={q}"]),
    ("hcity4", "HentaiCity.org", "https://hentaicity.org", ["/?s={q}"]),
    ("hocean3", "HentaiOcean.org", "https://hentaiocean.org", ["/?s={q}"]),
    ("whentai2", "WatchHentai.com", "https://watchhentai.com", ["/?s={q}"]),
    ("mhmovie2", "MyHentaiMovie.net", "https://myhentaimovie.net", ["/?s={q}"]),
    ("hstream5", "HStream.org", "https://hstream.org", ["/?s={q}"]),
    ("hfox3", "HentaiFox.org", "https://hentaifox.org", ["/?s={q}"]),
]
TUBE_CARD_SELS = [".video-block", ".thumb-block", ".item", ".ml-item", "article", ".post", ".card",
                  ".group.w-full", ".video-wrapper", ".video-thumb", ".grid > a", ".video-card"]


def _blocking_hanime_search(query: str) -> list[dict[str, Any]]:
    import json

    payload = {"search_text": query, "tags": [], "tags_mode": "AND", "brands": [], "blacklist": [],
               "order_by": "created_at_unix", "ordering": "desc", "page": 0}
    try:
        reply = requests.post("https://search.htv-services.com", json=payload,
                              headers={**HEADERS, "Referer": "https://hanime.tv/",
                                       "Origin": "https://hanime.tv"}, timeout=20)
        data = reply.json() if reply.status_code == 200 else {}
    except Exception as exc:
        log.debug("hanime search failed: %r", exc)
        return []
    hits = data.get("hits")
    if isinstance(hits, str):
        try:
            hits = json.loads(hits)
        except ValueError:
            hits = []
    out = []
    for hit in (hits or [])[:20]:
        slug = hit.get("slug")
        if not slug:
            continue
        out.append({"id": f"hanime:{slug}", "title": " ".join(str(hit.get("name") or slug).split()),
                    "url": f"https://hanime.tv/videos/hentai/{slug}",
                    "cover": hit.get("cover_url") or hit.get("poster_url") or "", "source": "HAnime.tv"})
    return out


async def _hanime_series(slug: str) -> dict[str, Any] | None:
    def fetch():
        title, cover, episodes = slug.replace("-", " ").title(), "", []
        try:
            reply = requests.get(f"https://hanime.tv/rapi/v7/video?id={slug}",
                                 headers={**HEADERS, "Referer": "https://hanime.tv/"}, timeout=20)
            data = reply.json() if reply.status_code == 200 else {}
        except Exception as exc:
            log.debug("hanime series failed: %r", exc)
            data = {}
        hv = data.get("hentai_video") or {}
        if hv:
            title = hv.get("name") or title
            cover = hv.get("cover_url") or ""
            for item in data.get("hentai_franchise_hentai_videos") or []:
                fslug = item.get("slug")
                if fslug:
                    episodes.append({"num": str(len(episodes) + 1), "title": item.get("name") or fslug,
                                     "url": f"https://hanime.tv/videos/hentai/{fslug}"})
        if not episodes:
            episodes = [{"num": "1", "title": title, "url": f"https://hanime.tv/videos/hentai/{slug}"}]
        return {"id": f"hanime:{slug}", "title": title, "cover": cover, "episodes": episodes}

    return await asyncio.to_thread(fetch)


def _blocking_tube_search(sf: str, name: str, base: str, paths: list[str], query: str) -> list[dict[str, Any]]:
    from bs4 import BeautifulSoup
    from urllib.parse import quote_plus, urljoin

    for path in paths:
        url = base.rstrip("/") + path.format(q=quote_plus(query))
        try:
            reply = requests.get(url, headers={**HEADERS, "Referer": base + "/"}, timeout=15)
            if reply.status_code != 200:
                continue
            soup = BeautifulSoup(reply.text, "html.parser")
        except Exception:
            continue
        out, seen = [], set()
        for sel in TUBE_CARD_SELS:
            for card in soup.select(sel):
                link = card.select_one("a[href]") or (card if card.name == "a" else None)
                if not link or not link.get("href"):
                    continue
                href = urljoin(base + "/", link["href"])
                if href in seen or href.rstrip("/") == base.rstrip("/"):
                    continue
                title_node = card.select_one(".title, .name, h2, h3, .entry-title, .video-title")
                title = " ".join((title_node.get_text() if title_node else link.get("title") or link.get_text()).split())
                if not title:
                    img0 = card.select_one("img")
                    title = " ".join((img0.get("alt") if img0 else "") or "").split()
                if not title:
                    title = " ".join(card.get_text(" ", strip=True).split())[:120]
                if not title:
                    continue
                seen.add(href)
                img = card.select_one("img")
                cover = ""
                if img:
                    cover = img.get("data-src") or img.get("data-lazy-src") or img.get("src") or ""
                out.append({"id": f"{sf}:{href}", "title": title, "url": href, "cover": cover, "source": name})
                if len(out) >= 15:
                    break
            if out:
                break
        if out:
            return out
    return []


async def _tube_series(sf: str, base: str, url: str) -> dict[str, Any] | None:
    def fetch():
        from bs4 import BeautifulSoup
        from urllib.parse import urljoin

        try:
            reply = requests.get(url, headers={**HEADERS, "Referer": base + "/"}, timeout=15)
            soup = BeautifulSoup(reply.text, "html.parser") if reply.status_code == 200 else None
        except Exception:
            soup = None
        title = ""
        if soup:
            node = soup.select_one("h1, .entry-title, .video-title")
            title = " ".join(node.get_text().split()) if node else ""
        title = title or url.rstrip("/").split("/")[-1].replace("-", " ").title()
        episodes = [{"num": "1", "title": title, "url": url}]
        if soup:
            eps = []
            for link in soup.select(".eplister li a, .episodios a, .episode-list a, .ep-item a"):
                href = link.get("href")
                if not href:
                    continue
                full = urljoin(base + "/", href)
                label = " ".join(link.get_text().split()) or f"Episode {len(eps) + 1}"
                m = re.search(r"(\d+(?:\.\d+)?)", label) or re.search(r"-(\d+)/?$", full)
                eps.append({"num": m.group(1) if m else str(len(eps) + 1), "title": label[:80], "url": full})
            if eps:
                eps.reverse()
                episodes = eps
        return {"id": f"{sf}:{url}", "title": title, "cover": "", "episodes": episodes}

    return await asyncio.to_thread(fetch)


async def _search_adult(query: str) -> list[dict[str, Any]]:
    gate = asyncio.Semaphore(12)

    async def one(coro):
        async with gate:
            return await _timed(coro)

    jobs = [one(asyncio.to_thread(_blocking_hanime_search, query))]
    for sf, name, base, paths in ADULT_TUBES:
        jobs.append(one(asyncio.to_thread(_blocking_tube_search, sf, name, base, paths, query)))
    parts = await asyncio.gather(*jobs, return_exceptions=True)
    out = []
    for part in parts:
        if isinstance(part, Exception):
            continue
        out.extend(part)
    return out


def has_ytdlp() -> bool:
    try:
        import yt_dlp  # noqa: F401
        return True
    except Exception:
        return False


def _blocking_download(url: str, folder: Path, quality: str, headers: dict[str, str]) -> Path:
    import yt_dlp

    folder.mkdir(parents=True, exist_ok=True)
    try:
        height = int(re.sub(r"\D", "", str(quality)) or 720)
    except ValueError:
        height = 720
    opts = {
        "format": f"bv*[height<={height}]+ba/b[height<={height}]/b",
        "outtmpl": str(folder / "%(title).80s.%(ext)s"),
        "quiet": True, "no_warnings": True, "noprogress": True, "noplaylist": True,
        "retries": 5, "fragment_retries": 10, "concurrent_fragment_downloads": 4,
        "http_headers": headers or {}, "merge_output_format": "mp4",
        "geo_bypass": True, "nocheckcertificate": True,
    }
    if not shutil.which("ffmpeg"):
        opts["format"] = "b"
        opts.pop("merge_output_format", None)
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        if info and info.get("entries"):
            info = info["entries"][0]
        path = Path(ydl.prepare_filename(info or {}))
    if not path.exists():
        candidates = [p for p in folder.glob("*") if p.is_file() and p.suffix.lower() not in (".part", ".ytdl", ".jpg", ".png", ".webp")]
        if not candidates:
            raise RuntimeError("download produced no file")
        path = max(candidates, key=lambda p: p.stat().st_mtime)
    return path


async def download_episode(sid: str, ep: str, quality: str = "720") -> Path:
    if not has_ytdlp():
        raise RuntimeError("yt-dlp is not installed on the server yet")
    sources = await episode_sources(sid, ep)
    folder = config.DATA_DIR / "anime" / re.sub(r"[^A-Za-z0-9_.-]", "_", f"{sid}_{ep}")
    last: Exception | None = None
    for url in sources:
        try:
            return await asyncio.to_thread(_blocking_download, url, folder, quality, HEADERS)
        except Exception as exc:
            last = exc
            log.debug("anime download %s failed: %r", url, exc)
    raise RuntimeError(str(last) if last else "no playable source found")


def sources(adult: bool = False) -> list[tuple[str, str, bool]]:
    """(key, name, is_adult) for every anime source the bot can search."""
    rows = [("allanime", "AllAnime", False), ("animepahe", "AnimePahe", False), ("gogoanime", "GogoAnime", False)]
    rows += [(sf, name, False) for sf, name, _ in WP_ANIME]
    rows.append(("hanime", "HAnime.tv", True))
    rows += [(sf, name, True) for sf, name, _, _ in ADULT_TUBES]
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
