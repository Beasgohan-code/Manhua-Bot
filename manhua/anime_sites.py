"""Real per-site scrapers for the anime + hanime downloader.

Each site has its own adapter that knows how to:
  1. search(query)          -> [{id, title, url, cover, source}]
  2. series(sid)            -> {id, title, cover, episodes:[{num,title,url}]}
  3. episode_sources(...)   -> playable URLs (direct mp4/m3u8 or embed page for yt-dlp)

Only sites verified to answer (search + series + stream extraction) are listed.
"""

from __future__ import annotations

import asyncio
import base64
import html as _htmlmod
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import quote_plus, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

import config
from . import anime_extractors

log = logging.getLogger("anime.sites")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36")
BASE_HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


# One pooled session per worker thread: searches fan out to ~140 site threads, and
# reusing connections (keep-alive) makes the whole search noticeably faster.
_local = threading.local()


def _session() -> requests.Session:
    session = getattr(_local, "session", None)
    if session is None:
        session = requests.Session()
        proxy = config.proxy_url()
        if proxy:
            session.proxies = {"http": proxy, "https": proxy}
        _local.session = session
    return session


MAX_PAGE_BYTES = 12_000_000  # pages bigger than this are not worth parsing (512 MB host)
_RETRY_STATUSES = (429, 500, 502, 503, 504)


def _note_fetch(ok: bool) -> None:
    """Per-thread fetch outcome counters, used to tell 'site is down' apart
    from 'site answered but simply has no match for this query'."""
    if ok:
        _local.fetch_ok = getattr(_local, "fetch_ok", 0) + 1
    else:
        _local.fetch_fail = getattr(_local, "fetch_fail", 0) + 1


def _fetch_snapshot() -> tuple[int, int]:
    return (getattr(_local, "fetch_ok", 0), getattr(_local, "fetch_fail", 0))


def _fetch_delta(before: tuple[int, int]) -> tuple[int, int]:
    ok, fail = _fetch_snapshot()
    return (ok - before[0], fail - before[1])


def _fetchable_url(url: Any) -> bool:
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def _looks_blocked(text: Any) -> bool:
    """True when a 200 page is really a bot-wall (Cloudflare/DDOS-Guard
    challenge) rather than content: no adapter can parse results out of it,
    and for mirror fleets the next mirror should be tried instead."""
    if not isinstance(text, str) or not text:
        return False
    head = text[:8192].lower()
    if "/cdn-cgi/challenge-platform/" in head:
        return True
    if "checking your browser" in head and "cloudflare" in head:
        return True
    if "attention required" in head and "| cloudflare" in head:
        return True
    if "just a moment" in head and ("challenges.cloudflare.com" in head
                                    or "cf-turnstile" in head
                                    or "checking your browser" in head):
        return True
    if "enable javascript and cookies to continue" in head:
        return True
    return "verify you are human" in head and ("cloudflare" in head or "turnstile" in head)


def _retry_delay(resp: Any) -> float:
    headers = getattr(resp, "headers", None) or {}
    try:
        raw = headers.get("Retry-After") or headers.get("retry-after")
    except Exception:
        raw = None
    if raw:
        try:
            return max(0.0, min(float(str(raw).strip()), 3.0))
        except ValueError:
            pass
    return 0.25


def _resp_too_big(resp: Any) -> bool:
    headers = getattr(resp, "headers", None) or {}
    try:
        length = headers.get("Content-Length") or headers.get("content-length")
    except Exception:
        length = None
    if length:
        try:
            if int(length) > MAX_PAGE_BYTES:
                return True
        except (TypeError, ValueError):
            pass
    content = getattr(resp, "content", None)
    return isinstance(content, (bytes, bytearray)) and len(content) > MAX_PAGE_BYTES


def _request(method: str, url: str, base: str = "", timeout: Any = 15, **kw) -> requests.Response | None:
    """One hardened fetch used by every site adapter: http(s) URLs only,
    separate connect/read timeouts, one retry on transient failures
    (connection errors and 429/5xx, honouring Retry-After), a page-size cap,
    bot-wall detection, and per-thread outcome counters for health."""
    if not _fetchable_url(url):
        _note_fetch(False)
        return None
    headers = {**BASE_HEADERS, **kw.pop("headers", {})}
    if base:
        headers["Referer"] = base
    if isinstance(timeout, (tuple, list)):
        limit: Any = tuple(timeout)
    else:
        limit = (min(5, timeout), timeout)
    for attempt in (0, 1):
        try:
            resp = getattr(_session(), method)(url, headers=headers, timeout=limit, **kw)
        except Exception as exc:
            log.debug("%s %s failed: %r", method.upper(), url, exc)
            if attempt == 0:
                time.sleep(0.25)
                continue
            _note_fetch(False)
            return None
        if getattr(resp, "status_code", None) in _RETRY_STATUSES and attempt == 0:
            time.sleep(_retry_delay(resp))
            continue
        if getattr(resp, "status_code", None) != 200:
            _note_fetch(False)
            return resp
        if _resp_too_big(resp):
            log.debug("GET %s page too large, skipped", url)
            _note_fetch(False)
            return None
        if _looks_blocked(getattr(resp, "text", "")):
            log.debug("GET %s returned a bot-wall page, skipped", url)
            _note_fetch(False)
            return None
        _note_fetch(True)
        return resp
    return None


def _get(url: str, base: str = "", timeout: int = 15, **kw) -> requests.Response | None:
    return _request("get", url, base, timeout, **kw)


def _post(url: str, base: str = "", timeout: int = 15, **kw) -> requests.Response | None:
    return _request("post", url, base, timeout, **kw)


def _soup(html: Any) -> BeautifulSoup:
    if html is None:
        html = ""
    elif isinstance(html, (bytes, bytearray)):
        html = bytes(html).decode("utf-8", "ignore")
    elif not isinstance(html, str):
        html = str(html)
    if len(html) > MAX_PAGE_BYTES:  # keep the parser (and RAM) bounded
        html = html[:MAX_PAGE_BYTES]
    return BeautifulSoup(html, "html.parser")


def _clean(text: Any) -> str:
    """Whitespace-collapsed text from anything a scraper hands us: scraped
    JSON fields are not always strings, and .split() must never crash."""
    if text is None:
        return ""
    if not isinstance(text, str):
        text = str(text)
    return " ".join(text.split())


# ------------------------------------------------------------------ stream extraction
# Episode pages hide the real media URL in many shapes: plain quoted links,
# flowplayer data-item JSON, data-* attributes, p.a.c.k.e.r-packed scripts and
# base64 (atob) blobs. Harvest them all; direct media first, embeds last.
_AD_HOSTS = ("adsterra", "propellerads", "popcash", "exoclick", "trafficjunky",
             "juicyads", "hilltopads", "onclickads", "zeropark", "richads",
             "googletagmanager", "doubleclick", "magsrv", "syndication",
             "adtng", "a-ads", "adnxs", "taboola", "outbrain", "mgid", "revcontent",
             "bidvertiser", "clickadu", "adcash", "plugrush", "trafficstars")
_JUNK_TOKENS = ("trailer", "preview", "_snapshot", "poster", "sample", "sprite")
_MEDIA_EXTS = (".m3u8", ".mp4", ".webm")
_RX_M3U8 = re.compile(r"(?:https?:)?//[^\s\"'<>]+?\.m3u8(?:\?[^\s\"'<>]*)?(?=[\"'\s<>)]|$)")
_RX_MP4 = re.compile(r"(?:https?:)?//[^\s\"'<>]+?\.mp4(?:\?[^\s\"'<>]*)?(?=[\"'\s<>)]|$)")
_RX_WEBM = re.compile(r"(?:https?:)?//[^\s\"'<>]+?\.webm(?:\?[^\s\"'<>]*)?(?=[\"'\s<>)]|$)")
_RX_REL_MEDIA = re.compile(r"[\"'](\/(?!\/)[^\"'\s<>]+?\.(?:m3u8|mp4|webm)(?:\?[^\"'\s<>]*)?)[\"']")
_PACKED_RX = re.compile(r"\}\(\s*'(?P<p>(?:\\.|[^'\\])*)'\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*'(?P<s>(?:\\.|[^'\\])*)'\.split\('\|'\)")
_B64_RX = re.compile(r"[A-Za-z0-9+/=_-]{40,}")
_TOKEN_RX = re.compile(r"[0-9A-Za-z_$]+")
_MEDIA_ATTRS = ("data-video", "data-source", "data-file", "data-mp4", "data-hls",
                "data-stream", "data-url", "data-m3u8", "data-play", "data-link")
_EMBED_HINTS = ("/embed", "/e/", "player", "stream", "/play", "iframe", "/v/")


def _clean_found_url(u: Any) -> str:
    u = _htmlmod.unescape(u if isinstance(u, str) else str(u or ""))
    u = (u.replace("\\/", "/").replace("\\u002F", "/")
          .replace("\\u0026", "&").replace("\\u003D", "="))
    return u.strip().rstrip(",;)")


_AD_SEGMENTS = {"ad", "ads", "promo", "commercial", "advertisement", "sponsor",
                "preroll", "midroll", "banner"}


def _safe_urlsplit(u: Any):
    """urlsplit that never raises: scraped URLs regularly contain broken
    bracket literals, which make urlsplit raise ValueError."""
    try:
        return urlsplit(u if isinstance(u, str) else str(u or ""))
    except ValueError:
        return urlsplit("")


def _url_is_junk(u: Any) -> bool:
    u = u if isinstance(u, str) else str(u or "")
    low = u.lower()
    if any(x in low for x in _JUNK_TOKENS):
        return True
    parts = _safe_urlsplit(u) if "://" in u else None
    host = parts.netloc.lower() if parts else ""
    if any(x in host for x in _AD_HOSTS):
        return True
    if host.split(".")[0] in ("ad", "ads"):
        return True
    # whole path/filename tokens like /ads/, promo-clip.mp4, ad123 — exact
    # tokens only, so "download"/"adventure" episodes are never caught
    path = parts.path.lower() if parts else low
    return bool(set(re.split(r"[/._\-]+", path)) & _AD_SEGMENTS)


def _pack_token(i: int, radix: int) -> str:
    """A packed-JS dictionary index in base `radix` (p.a.c.k.e.r alphabet)."""
    digits = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
    if i <= 0:
        return "0"
    out = ""
    while i:
        out = digits[i % radix] + out
        i //= radix
    return out


def _packed_texts(text: str) -> list[str]:
    """Unpack Dean-Edwards-packed scripts (still used by many embed players)."""
    out: list[str] = []
    for m in _PACKED_RX.finditer(text):
        if len(out) >= 6:
            break
        payload = re.sub(r"\\(.)", r"\1", m.group("p"))
        symbols = re.sub(r"\\(.)", r"\1", m.group("s")).split("|")
        radix, count = int(m.group(2)), int(m.group(3))
        if not (2 <= radix <= 62) or count <= 0 or len(payload) > 2_000_000:
            continue
        table: dict[str, str] = {}
        for i in range(count):
            sym = symbols[i] if i < len(symbols) else ""
            tok = _pack_token(i, radix)
            table[tok] = sym or tok
        out.append(_TOKEN_RX.sub(lambda mo: table.get(mo.group(0), mo.group(0)), payload))
    return out


def _b64_texts(text: str) -> list[str]:
    """Decode base64 blobs (atob(...) players) that hide media URLs."""
    out: list[str] = []
    tried = 0
    for m in _B64_RX.finditer(text):
        if tried >= 40 or len(out) >= 6:
            break
        tok = m.group(0)
        if tok.isdigit():
            continue
        s = tok.replace("-", "+").replace("_", "/")
        s += "=" * (-len(s) % 4)
        tried += 1
        try:
            dec = base64.b64decode(s).decode("utf-8", "ignore")
        except Exception:
            continue
        if "://" in dec and any(ext in dec.lower() for ext in _MEDIA_EXTS):
            out.append(dec)
    return out


def _streams_from_html(html: str, page_url: str = "") -> list[str]:
    """Find playable URLs in an episode page: direct mp4/m3u8/webm first,
    then embed-player pages. Looks through packed JS and base64 blobs too —
    plenty of players hide the real stream URL in one of those."""
    if isinstance(html, (bytes, bytearray)):
        html = bytes(html).decode("utf-8", "ignore")
    if not isinstance(html, str) or not html:
        return []
    if len(html) > MAX_PAGE_BYTES:
        html = html[:MAX_PAGE_BYTES]
    direct: list[str] = []
    embeds: list[str] = []
    seen: set[str] = set()

    def add(lst: list[str], u: Any) -> None:
        try:
            u = _clean_found_url(u)
            if not u or u in seen:
                return
            if u.startswith("//"):
                u = "https:" + u
            elif page_url and not u.startswith(("http://", "https://")):
                u = urljoin(page_url, u)
            if _url_is_junk(u):
                return
        except Exception:
            return  # one broken harvested URL must not lose the rest
        seen.add(u)
        lst.append(u)

    def harvest(text: str) -> None:
        for rx in (_RX_M3U8, _RX_MP4, _RX_WEBM):
            for found in rx.findall(text):
                add(direct, found)
        for found in _RX_REL_MEDIA.findall(text):
            add(direct, found)

    harvest(html)
    for text in _packed_texts(html):
        harvest(text)
    for text in _b64_texts(html):
        harvest(text)

    # flowplayer-style data-item JSON sources (double- or single-quoted)
    blobs = re.findall(r'data-item="([^"]+)"', html) + re.findall(r"data-item='([^']+)'", html)
    for blob in blobs:
        try:
            data = json.loads(_htmlmod.unescape(blob))
        except Exception:
            continue
        for src in (data.get("sources") or []) if isinstance(data, dict) else []:
            if isinstance(src, dict) and src.get("src"):
                add(direct, str(src["src"]))

    soup = _soup(html)
    for tag in soup.find_all(True):
        for attr in _MEDIA_ATTRS:
            v = tag.get(attr)
            if not isinstance(v, str) or not v:
                continue
            low = v.lower()
            path = low.split("?", 1)[0]
            if any(path.endswith(ext) for ext in _MEDIA_EXTS):
                add(direct, v)
            elif low.startswith(("http://", "https://", "//")) and any(x in low for x in _EMBED_HINTS):
                add(embeds, v)
        if tag.name in ("video", "source", "embed"):
            for attr in ("src", "data-src"):
                v = tag.get(attr)
                if isinstance(v, str) and v:
                    add(direct, v)
        elif tag.name == "object":
            v = tag.get("data")
            if isinstance(v, str) and v.lower().split("?", 1)[0].endswith(_MEDIA_EXTS):
                add(direct, v)

    # JSON-LD VideoObject: embedUrl / contentUrl (common on WordPress tubes).
    # contentUrl is often the poster image on some themes, so images are skipped.
    for blob in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', html, re.S | re.I):
        for m in re.findall(r'"(embedUrl|contentUrl)"\s*:\s*"([^"]+)"', blob):
            u = _clean_found_url(m[1])
            if not u.startswith("http") or _url_is_junk(u):
                continue
            path = u.lower().split("?", 1)[0]
            if path.endswith((".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".svg", ".bmp")):
                continue
            if m[0] == "contentUrl" and not path.endswith(_MEDIA_EXTS) and not any(
                    x in u.lower() for x in ("/embed", "player", "/e/", "/v/")):
                continue
            add(embeds, u)

    # iframes (embed players) — skip ad/analytics widgets and social share buttons
    _SHARE_HOSTS = ("facebook.com", "twitter.com", "x.com", "reddit.com", "t.me", "telegram",
                    "pinterest.", "google.com", "bsky.app", "mastodon", "whatsapp", "linkedin",
                    "vk.com", "ok.ru", "tumblr", "getpocket", "evernote", "line.me", "flipboard",
                    "instapaper", "scoop.it", "diigo", "greentrafsa")
    for tag in soup.select("iframe[src], iframe[data-src]"):
        u = tag.get("src") or tag.get("data-src") or ""
        low = u.lower()
        if not u or any(x in low for x in ("googletagmanager", "doubleclick", "discord", "facebook", "magsrv")):
            continue
        if any(x in low for x in _SHARE_HOSTS):
            continue
        host = urlsplit(u).netloc.lower()
        if any(x in host for x in _AD_HOSTS) or "ads" in host.split(".")[0]:
            continue
        add(embeds, u)
    return direct[:12] + embeds[:6]


def _page_meta(soup: BeautifulSoup) -> dict[str, Any]:
    """Common metadata for an anime/series page: description, genres, rating, year, status."""
    meta: dict[str, Any] = {}
    desc = ""
    for sel in ('meta[property="og:description"]', 'meta[name="description"]'):
        node = soup.select_one(sel)
        if node and node.get("content"):
            desc = _clean(node.get("content"))
            break
    if not desc:
        node = soup.select_one(".description, .synopsis, .summary__content, .desc, .entry-content, .synopsis-content")
        if node:
            desc = _clean(node.get_text())[:600]
    if desc:
        meta["description"] = desc[:600]
    genres = []
    for node in soup.select(".genres a, .genres-content a, .mgen a, a[href*='/genre/'], .gnr a"):
        g = _clean(node.get_text())
        if g and g.lower() not in {x.lower() for x in genres} and len(g) < 30:
            genres.append(g)
        if len(genres) >= 10:
            break
    if genres:
        meta["genres"] = genres
    # JSON-LD gives rating/year/description reliably on many sites
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.string or "{}")
        except ValueError:
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict):
                continue
            agg = item.get("aggregateRating")
            if isinstance(agg, dict):
                try:
                    meta["rating"] = round(float(agg.get("ratingValue")), 1)
                except (TypeError, ValueError):
                    pass
            if item.get("datePublished") and not meta.get("year"):
                meta["year"] = str(item["datePublished"])[:4]
            if item.get("description") and not meta.get("description"):
                meta["description"] = _clean(item["description"])[:600]
    if not meta.get("rating"):
        node = soup.select_one(".rating, .score, .rating-value, [itemprop='ratingValue']")
        if node:
            m = re.search(r"(\d+(?:\.\d+)?)", node.get_text() or node.get("content") or "")
            if m:
                meta["rating"] = float(m.group(1))
    if not meta.get("year"):
        m = re.search(r"(?:19|20)\d{2}", soup.get_text(" ", strip=True)[:4000])
        if m:
            meta["year"] = m.group(0)
    status_node = soup.select_one(".status, .anime-status")
    if status_node:
        meta["status"] = _clean(status_node.get_text())[:30]
    text = soup.get_text(" ", strip=True)
    views = re.search(r"([\d,.]+)\s*(?:views|Views)", text)
    if views:
        meta["views"] = views.group(1).rstrip(".,")
    low = text.lower()
    if "uncensored" in low:
        meta["censored"] = False
    elif "censored" in low:
        meta["censored"] = True
    return meta


def _bare_host(host: str) -> str:
    host = (host or "").lower()
    return host[4:] if host.startswith("www.") else host


@dataclass
class Site:
    key: str
    name: str
    adult: bool = False
    search: Callable[[str], list[dict[str, Any]]] = field(repr=False, default=None)
    series: Callable[[str], dict[str, Any] | None] = field(repr=False, default=None)
    sources: Callable[[str, str], list[str]] = field(repr=False, default=None)
    prefix: str = ""
    domains: tuple[str, ...] = ()

    def sid(self, raw: str) -> str:
        return f"{self.prefix or self.key}:{raw}"


# ------------------------------------------------------------------ WordPress "animestream" anime theme
def _wp_anime_search(base: str, name: str, prefix: str, query: str) -> list[dict[str, Any]]:
    r = _get(base.rstrip("/") + "/", base=base + "/", params={"s": query})
    if not r or r.status_code != 200:
        return []
    soup = _soup(r.text)
    out, seen = [], set()
    for card in soup.select(".listupd .bs, .bs, .listo .bs"):
        link = card.select_one("a[href]")
        if not link:
            continue
        href = urljoin(base + "/", link["href"])
        if href in seen:
            continue
        seen.add(href)
        node = card.select_one(".tt, .title, h2, h3")
        title = _clean(node.get_text()) if node else _clean(link.get("title") or link.get_text())
        if not title:
            continue
        img = card.select_one("img")
        cover = ""
        if img:
            cover = img.get("data-lazy-src") or img.get("data-src") or img.get("src") or ""
            if cover and not cover.startswith("http"):
                cover = urljoin(base + "/", cover)
        out.append({"id": f"{prefix}:{href}", "title": title, "url": href, "cover": cover, "source": name})
        if len(out) >= 15:
            break
    return out


def _wp_anime_series(base: str, prefix: str, url: str) -> dict[str, Any] | None:
    r = _get(url, base=base + "/")
    if not r or r.status_code != 200:
        return None
    soup = _soup(r.text)
    node = soup.select_one("h1.entry-title, h1")
    title = _clean(node.get_text()) if node else url.rstrip("/").split("/")[-1].replace("-", " ").title()
    og = soup.select_one('meta[property="og:image"]')
    cover = og.get("content", "") if og else ""
    episodes = []
    for link in soup.select(".eplister li a, .episode-list a, .episodios a"):
        href = link.get("href")
        if not href:
            continue
        full = urljoin(base + "/", href)
        num_node = link.select_one(".num, .epl-num")
        num = _clean(num_node.get_text()) if num_node else ""
        if not num:
            m = re.search(r"(\d+(?:\.\d+)?)", _clean(link.get_text())) or re.search(r"episode-(\d+)", full)
            num = m.group(1) if m else str(len(episodes) + 1)
        episodes.append({"num": num, "title": f"Episode {num}", "url": full})
    if not episodes:
        # theme variant without .eplister markup: generic episode-link scan
        episodes = _scan_episode_links(soup, base, url)
    episodes.sort(key=lambda e: float(e["num"]) if str(e["num"]).replace(".", "", 1).isdigit() else 0)
    if not episodes:
        episodes = [{"num": "1", "title": title, "url": url}]
    info = {"id": f"{prefix}:{url}", "title": title, "cover": cover, "episodes": episodes}
    info.update(_page_meta(soup))
    return info


def _wp_anime_sources(prefix: str, ep_url: str) -> list[str]:
    r = _get(ep_url)
    if not r or r.status_code != 200:
        return []
    found = _streams_from_html(r.text, ep_url)
    return found or [ep_url]


# ------------------------------------------------------------------ AnimeHeaven (cookie gate → direct mp4)
def _ah_search(query: str) -> list[dict[str, Any]]:
    r = _get("https://animeheaven.me/search.php", base="https://animeheaven.me/", params={"s": query})
    if not r or r.status_code != 200:
        return []
    soup = _soup(r.text)
    out, seen = [], set()
    for a in soup.select("a[href*='anime.php']"):
        href = urljoin("https://animeheaven.me/", a["href"])
        if href in seen:
            continue
        img = a.select_one("img[alt]")
        title = _clean(img.get("alt")) if img and img.get("alt") else ""
        if not title:
            title = _clean(a.get("title") or a.get_text())
        if not title or title.isdigit():
            continue
        seen.add(href)
        out.append({"id": f"aheaven:{href}", "title": title, "url": href, "cover": "", "source": "AnimeHeaven"})
        if len(out) >= 15:
            break
    return out


def _ah_series(url: str) -> dict[str, Any] | None:
    r = _get(url, base="https://animeheaven.me/")
    if not r or r.status_code != 200:
        return None
    soup = _soup(r.text)
    node = soup.select_one("h1, .infoname")
    title = _clean(node.get_text()) if node else url.split("=")[-1]
    episodes, seen = [], set()

    def _add(hash_: str, num: str) -> None:
        if not hash_ or hash_ in seen:
            return
        seen.add(hash_)
        # url carries the series page: gate.php asks for it as Referer
        episodes.append({"num": num, "title": f"Episode {num}", "url": url, "hash": hash_})

    def _num_of(a, fallback: int) -> str:
        node = a.select_one(".watch2")
        num = _clean(node.get_text()) if node else ""
        if not num:
            m2 = re.search(r"(\d+(?:\.\d+)?)", _clean(a.get_text()))
            num = m2.group(1) if m2 else str(fallback)
        return num

    # Episode links call JS gatea('KEY') — layouts vary: onclick or
    # javascript: href, quoted or bare token, hex or mixed-case keys.
    for a in soup.select("a[onclick*='gatea'], a[href*='gatea']"):
        blob = f"{a.get('onclick') or ''} {a.get('href') or ''}"
        m = re.search(r"gatea\(\s*['\"]?([A-Za-z0-9_\-]{4,})['\"]?", blob)
        if m:
            _add(m.group(1), _num_of(a, len(episodes) + 1))
    if not episodes:  # fallback: plain gate.php links carrying the key
        for a in soup.select("a[href*='gate.php']"):
            m = re.search(r"[?&](?:key|k|hash)=([A-Za-z0-9_\-]+)", a.get("href") or "")
            if m:
                _add(m.group(1), _num_of(a, len(episodes) + 1))
    episodes.sort(key=lambda e: float(e["num"]) if str(e["num"]).replace(".", "", 1).isdigit() else 0)
    if not episodes:
        # Newer AnimeHeaven layouts hide episode hashes behind JS; return no episodes so the
        # caller can pick another source that actually exposes them.
        m = re.search(r"maxep\s*=\s*(\d+)", r.text)
        if m and int(m.group(1)) > 1:
            return {"id": f"aheaven:{url}", "title": title, "cover": "", "episodes": [], ** _page_meta(soup)}
        episodes = [{"num": "1", "title": title, "url": url}]
    info = {"id": f"aheaven:{url}", "title": title, "cover": "", "episodes": episodes}
    info.update(_page_meta(soup))
    return info


def _ah_fetch_gate(hash_: str, referer: str) -> str:
    """GET gate.php with the episode key; returns the HTML, following one
    meta-refresh / JS redirect (gate pages sometimes bounce through a
    second page before showing the player)."""
    session = requests.Session()
    session.headers.update(BASE_HEADERS)
    session.cookies.set("key", hash_, domain="animeheaven.me", path="/")
    headers = {"Referer": referer, "Cookie": f"key={hash_}"}
    try:
        r = session.get("https://animeheaven.me/gate.php", timeout=15, headers=headers)
    except Exception:
        return ""
    html = r.text or ""
    if "<video" not in html and ".mp4" not in html and ".m3u8" not in html:
        m = (re.search(r'http-equiv="refresh"[^>]*content="[^"]*url=([^"\s]+)', html, re.I)
             or re.search(r'location(?:\.href)?\s*=\s*["\']([^"\']+)', html))
        if m:
            try:
                r2 = session.get(urljoin("https://animeheaven.me/gate.php", m.group(1)), timeout=15, headers=headers)
                if r2.text:
                    html = r2.text
            except Exception:
                pass
    return html


def _ah_ranked_gate_urls(html: str, hash_: str) -> list[str]:
    """AnimeHeaven gate URLs that carry the episode hash, largest first.

    The gate page carries decoy/fallback URLs; only ones with the episode
    hash are real and the ``&bot``/``&error`` variants are broken. Returns
    [] when the page has no such URLs (caller falls back to generic streams).
    """
    found = []
    for url in re.findall(r"https://[a-z0-9]+\.animeheaven\.me/video\.mp4[^\"'\s<>]*", html or ""):
        url = url.replace("&amp;", "&")
        if hash_ not in url:
            continue  # decoy/fallback without the episode hash
        low = url.lower()
        if "&bot" in low or "&error" in low:
            continue
        if url not in found:
            found.append(url)
    ranked = []
    for url in found[:5]:
        size = 0
        try:
            head = requests.head(url, timeout=8, allow_redirects=True,
                                 headers={"Referer": "https://animeheaven.me/gate.php"})
            size = int(head.headers.get("Content-Length") or 0)
        except Exception:
            pass
        ranked.append((size, url))
    ranked.sort(reverse=True)
    return [url for _size, url in ranked]


def _ah_sources(ep_url: str, hash_: str = "") -> list[str]:
    """Resolve AnimeHeaven's gate page to real mp4 links.

    The gate page contains several decoy/fallback URLs; only URLs carrying the
    episode hash are real, and the ``&bot``/``&error`` variants are tiny or broken.
    We HEAD the candidates and return the largest real file first.
    """
    if not hash_:
        return [ep_url]
    referer = ep_url if (ep_url or "").startswith("http") else "https://animeheaven.me/"
    html = _ah_fetch_gate(hash_, referer)
    if not html:
        return []
    # Their ranked pass first: only gate URLs carrying the episode hash are
    # real; decoys and &bot/&error variants are tiny or broken. Prefer the
    # largest of those; fall back to any stream the page exposes.
    ranked = _ah_ranked_gate_urls(html, hash_)
    if ranked:
        return ranked
    found = _streams_from_html(html, "https://animeheaven.me/gate.php")
    return found or ["https://animeheaven.me/gate.php"]


# ------------------------------------------------------------------ HAnime.tv (API)
def _hanime_query_variants(query: str) -> list[str]:
    """Progressively looser search texts. The index may title a work
    differently from what the user typed ('My Mother: The Animation' vs
    'My Mother The Animation' vs just 'My Mother'), so retry looser."""
    base = " ".join((query or "").split())
    out: list[str] = []

    def add(v: str) -> None:
        v = " ".join(re.sub(r"[^\w\s]", " ", v or "").split()).strip()
        if v and v.lower() not in {x.lower() for x in out}:
            out.append(v)

    add(base)
    words = base.split()
    while words and words[-1].strip(".,:!?").lower() in ("the", "animation", "movie", "ova", "special", "series"):
        words = words[:-1]
    add(" ".join(words))
    for n in (3, 2):
        if len(words) >= n:
            add(" ".join(words[:n]))
    return out[:4]


def _hanime_hits(data) -> list[dict[str, Any]]:
    """Normalize the search API payload: a list, a JSON string, or a dict
    wrapping the list under hits/results/videos/items/data."""
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            return []
    if isinstance(data, dict):
        for key in ("hits", "results", "videos", "items", "data"):
            if key in data:
                return _hanime_hits(data[key])
        return []
    if isinstance(data, list):
        out = []
        for hit in data:
            if isinstance(hit, str):
                try:
                    hit = json.loads(hit)
                except ValueError:
                    continue
            if isinstance(hit, dict):
                out.append(hit)
        return out
    return []


def _hanime_rows(hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out, seen = [], set()
    for hit in hits[:20]:
        slug = hit.get("slug") or hit.get("video_slug") or hit.get("id")
        if not slug or str(slug) in seen:
            continue
        seen.add(str(slug))
        out.append({"id": f"hanime:{slug}",
                    "title": _clean(hit.get("name") or hit.get("title") or str(slug)),
                    "url": f"https://hanime.tv/videos/hentai/{slug}",
                    "cover": (hit.get("cover_url") or hit.get("poster_url")
                              or hit.get("cover") or hit.get("poster") or ""),
                    "source": "HAnime.tv"})
    return out


def _hanime_search_api(text: str) -> list[dict[str, Any]]:
    payload = {"search_text": text, "tags": [], "tags_mode": "AND", "brands": [], "blacklist": [],
               "order_by": "created_at_unix", "ordering": "desc", "page": 0}
    r = _post("https://search.htv-services.com", base="https://hanime.tv/", json=payload,
              headers={"Origin": "https://hanime.tv", "Content-Type": "application/json"})
    if not r or r.status_code != 200:
        return []
    try:
        data = r.json()
    except ValueError:
        return []
    return _hanime_rows(_hanime_hits(data))


def _hanime_search_html(query: str) -> list[dict[str, Any]]:
    """Fallback when the search API is down: scrape the site's search page."""
    for url in (f"https://hanime.tv/search?query={quote_plus(query)}",
                f"https://hanime.tv/search/{quote_plus(query)}"):
        r = _get(url, base="https://hanime.tv/")
        if not r or r.status_code != 200:
            continue
        soup = _soup(r.text)
        out, seen = [], set()
        for a in soup.select("a[href*='/videos/hentai/']"):
            href = urljoin("https://hanime.tv/", a.get("href") or "")
            m = re.search(r"/videos/hentai/([^/?#]+)", href)
            if not m or m.group(1) in seen:
                continue
            seen.add(m.group(1))
            title = _clean(a.get("title") or a.get_text()) or m.group(1).replace("-", " ").title()
            img = a.select_one("img")
            out.append({"id": f"hanime:{m.group(1)}", "title": title, "url": href,
                        "cover": (img.get("src") or "") if img else "", "source": "HAnime.tv"})
            if len(out) >= 20:
                break
        if out:
            return out
    return []


def _hanime_search(query: str) -> list[dict[str, Any]]:
    for variant in _hanime_query_variants(query):
        rows = _hanime_search_api(variant)
        if rows:
            return rows
    return _hanime_search_html(query)


def _hanime_series(slug: str) -> dict[str, Any] | None:
    data = {}
    for version in ("v7", "v8"):  # rollout fallback if the API version moves
        r = _get(f"https://hanime.tv/rapi/{version}/video?id={slug}", base="https://hanime.tv/")
        if r and r.status_code == 200:
            try:
                data = r.json()
            except ValueError:
                data = {}
        if data.get("hentai_video"):
            break
    hv = data.get("hentai_video") or {}
    title = hv.get("name") or slug.replace("-", " ").title()
    cover = hv.get("cover_url") or ""
    episodes = []
    for item in data.get("hentai_franchise_hentai_videos") or []:
        fslug = item.get("slug")
        if fslug:
            episodes.append({"num": str(len(episodes) + 1), "title": item.get("name") or fslug,
                             "url": f"https://hanime.tv/videos/hentai/{fslug}"})
    if not episodes:
        episodes = [{"num": "1", "title": title, "url": f"https://hanime.tv/videos/hentai/{slug}"}]
    info = {"id": f"hanime:{slug}", "title": title, "cover": cover, "episodes": episodes}
    if hv.get("description"):
        info["description"] = _clean(str(hv.get("description")))[:600]
    tags = hv.get("hentai_tags") or []
    if tags:
        info["genres"] = [str(t.get("text") or t) for t in tags if isinstance(t, dict)][:10]
    if hv.get("released_at"):
        info["year"] = str(hv["released_at"])[:4]
    if hv.get("likes"):
        info["rating"] = round(min(10.0, float(hv["likes"]) / 100), 1)
    return info


# ------------------------------------------------------------------ HentaiCity (customsearch → mp4/m3u8)
def _hcity_search(query: str) -> list[dict[str, Any]]:
    r = _get("https://www.hentaicity.com/customsearch.php", base="https://www.hentaicity.com/",
             params={"view": "search", "search_type": "video", "search": query, "main_cat": "0"})
    if not r or r.status_code != 200:
        return []
    soup = _soup(r.text)
    out, seen = [], set()
    for card in soup.select(".outer-item, .item"):
        a = card.select_one("a[href*='/video/']")
        if not a:
            continue
        raw = a["href"]
        if "/video/" in raw:
            href = "https://www.hentaicity.com/video/" + raw.split("/video/", 1)[1]
        else:
            href = urljoin("https://www.hentaicity.com/", raw)
        if href in seen:
            continue
        seen.add(href)
        title = ""
        node = card.select_one("a.video-title, .video-title")
        if node:
            title = _clean(node.get("title") or node.get_text())
        if not title:
            img = card.select_one("img[alt]")
            title = _clean(img.get("alt")) if img else ""
        if not title or len(title) < 3:
            continue
        out.append({"id": f"hcity:{href}", "title": title, "url": href, "cover": "", "source": "HentaiCity"})
        if len(out) >= 15:
            break
    return out


def _hcity_series(url: str) -> dict[str, Any] | None:
    r = _get(url, base="https://www.hentaicity.com/")
    if not r or r.status_code != 200:
        return None
    soup = _soup(r.text)
    node = soup.select_one("h1")
    title = _clean(node.get_text()) if node else url.rstrip("/").split("/")[-1]
    info = {"id": f"hcity:{url}", "title": title, "cover": "", "episodes": [
        {"num": "1", "title": title, "url": url}]}
    info.update(_page_meta(soup))
    return info


# ------------------------------------------------------------------ HentaiGasm (direct mp4)
def _hgasm_search(query: str) -> list[dict[str, Any]]:
    r = _get("https://hentaigasm.com/", base="https://hentaigasm.com/", params={"s": query})
    if not r or r.status_code != 200:
        return []
    soup = _soup(r.text)
    out, seen = [], set()
    for a in soup.select("a[href]"):
        href = a.get("href") or ""
        if "/hentai/" in href and href not in seen:
            continue
        if not re.search(r"hentaigasm\.com/[a-z0-9\-]+/?$", href):
            continue
        title = _clean(a.get("title") or a.get_text())
        if not title:
            continue
        if href in seen:
            continue
        seen.add(href)
        out.append({"id": f"hgasm:{href}", "title": title, "url": href, "cover": "", "source": "HentaiGasm"})
        if len(out) >= 15:
            break
    return out


def _hgasm_series(url: str) -> dict[str, Any] | None:
    r = _get(url, base="https://hentaigasm.com/")
    if not r or r.status_code != 200:
        return None
    soup = _soup(r.text)
    node = soup.select_one("h1, .entry-title")
    title = _clean(node.get_text()) if node else url.rstrip("/").split("/")[-1]
    return {"id": f"hgasm:{url}", "title": title, "cover": "", "episodes": [
        {"num": "1", "title": title, "url": url}]}


# ------------------------------------------------------------------ HentaiBros (data-item mp4)
def _hbros_search(query: str) -> list[dict[str, Any]]:
    r = _get("https://hentaibros.net/", base="https://hentaibros.net/", params={"s": query})
    if not r or r.status_code != 200:
        return []
    soup = _soup(r.text)
    out, seen = [], set()
    for card in soup.select("article, .item, .video-item, .post"):
        a = card.select_one("a[href]")
        if not a:
            continue
        href = a.get("href") or ""
        if "hentaibros.net/" not in href or any(x in href for x in ("/genre/", "/tag/", "/category/", "/page/", "/wp-", "?")):
            continue
        if href.rstrip("/") == "https://hentaibros.net" or href in seen:
            continue
        title = _clean(a.get("title") or a.get_text())
        if not title or len(title) < 3 or title.lower() in ("hentai list", "home"):
            img = card.select_one("img[alt]")
            title = _clean(img.get("alt")) if img else ""
        if not title or len(title) < 3:
            continue
        seen.add(href)
        out.append({"id": f"hbros:{href}", "title": title, "url": href, "cover": "", "source": "HentaiBros"})
        if len(out) >= 15:
            break
    return out


def _hbros_series(url: str) -> dict[str, Any] | None:
    r = _get(url, base="https://hentaibros.net/")
    if not r or r.status_code != 200:
        return None
    soup = _soup(r.text)
    node = soup.select_one("h1")
    title = _clean(node.get_text()) if node else url.rstrip("/").split("/")[-1]
    return {"id": f"hbros:{url}", "title": title, "cover": "", "episodes": [
        {"num": "1", "title": title, "url": url}]}


# ------------------------------------------------------------------ HentaiHaven (video + player iframe)
def _hhaven_search(query: str) -> list[dict[str, Any]]:
    r = _get("https://hentaihaven.com/", base="https://hentaihaven.com/", params={"s": query})
    if not r or r.status_code != 200:
        return []
    soup = _soup(r.text)
    out, seen = [], set()
    for a in soup.select("a[href*='/video/']"):
        href = urljoin("https://hentaihaven.com/", a["href"])
        if href in seen:
            continue
        seen.add(href)
        title = _clean(a.get("title") or a.get_text())
        if not title:
            continue
        out.append({"id": f"hhaven:{href}", "title": title, "url": href, "cover": "", "source": "HentaiHaven"})
        if len(out) >= 15:
            break
    return out


def _hhaven_series(url: str) -> dict[str, Any] | None:
    r = _get(url, base="https://hentaihaven.com/")
    if not r or r.status_code != 200:
        return None
    soup = _soup(r.text)
    node = soup.select_one("h1")
    title = _clean(node.get_text()) if node else url.rstrip("/").split("/")[-1]
    episodes = []
    for a in soup.select("a[href]"):
        href = urljoin("https://hentaihaven.com/", a["href"])
        if "/episode-" in href and href not in [e["url"] for e in episodes]:
            label = _clean(a.get_text()) or "Episode"
            num = re.search(r"(\d+(?:\.\d+)?)", label)
            episodes.append({"num": num.group(1) if num else str(len(episodes) + 1),
                             "title": label, "url": href})
    if not episodes:
        episodes = [{"num": "1", "title": title, "url": url}]
    return {"id": f"hhaven:{url}", "title": title, "cover": "", "episodes": episodes}


# ------------------------------------------------------------------ HentaiPros (direct mp4)
def _hpros_search(query: str) -> list[dict[str, Any]]:
    r = _get("https://www.hentaipros.com/", base="https://www.hentaipros.com/", params={"s": query})
    if not r or r.status_code != 200:
        return []
    soup = _soup(r.text)
    out, seen = [], set()
    for a in soup.select("a[href*='/scene/']"):
        href = urljoin("https://www.hentaipros.com/", a["href"])
        if href in seen:
            continue
        seen.add(href)
        title = _clean(a.get("title") or a.get_text())
        if not title:
            continue
        out.append({"id": f"hpros:{href}", "title": title, "url": href, "cover": "", "source": "HentaiPros"})
        if len(out) >= 15:
            break
    return out


def _hpros_series(url: str) -> dict[str, Any] | None:
    r = _get(url, base="https://www.hentaipros.com/")
    if not r or r.status_code != 200:
        return None
    soup = _soup(r.text)
    node = soup.select_one("h1")
    title = _clean(node.get_text()) if node else url.rstrip("/").split("/")[-1]
    return {"id": f"hpros:{url}", "title": title, "cover": "", "episodes": [
        {"num": "1", "title": title, "url": url}]}


# ------------------------------------------------------------------ Hentai.sh (direct m3u8)
def _hsh_search(query: str) -> list[dict[str, Any]]:
    r = _get("https://hentai.sh/", base="https://hentai.sh/", params={"s": query})
    if not r or r.status_code != 200:
        return []
    soup = _soup(r.text)
    out, seen = [], set()
    for a in soup.select("a[href*='/video/']"):
        href = urljoin("https://hentai.sh/", a["href"])
        if href in seen:
            continue
        seen.add(href)
        title = _clean(a.get("title") or a.get_text())
        title = re.sub(r"^Duration\s*\d+:\d+\s*", "", title).strip()
        if not title or len(title) < 3:
            img = a.select_one("img[alt]")
            title = _clean(img.get("alt")) if img else ""
        if not title or len(title) < 3:
            continue
        out.append({"id": f"hsh:{href}", "title": title, "url": href, "cover": "", "source": "Hentai.sh"})
        if len(out) >= 15:
            break
    return out


def _hsh_series(url: str) -> dict[str, Any] | None:
    r = _get(url, base="https://hentai.sh/")
    if not r or r.status_code != 200:
        return None
    soup = _soup(r.text)
    node = soup.select_one("h1")
    title = _clean(node.get_text()) if node else url.rstrip("/").split("/")[-1]
    return {"id": f"hsh:{url}", "title": title, "cover": "", "episodes": [
        {"num": "1", "title": title, "url": url}]}


# ------------------------------------------------------------------ HentaiWorld (direct m3u8/mp4)
def _hworld_search(query: str) -> list[dict[str, Any]]:
    r = _get("https://hentaiworld.tv/search", base="https://hentaiworld.tv/", params={"query": query})
    if not r or r.status_code != 200:
        return []
    soup = _soup(r.text)
    out, seen = [], set()
    for a in soup.select("a[href*='/videos/']"):
        href = urljoin("https://hentaiworld.tv/", a["href"])
        if href in seen:
            continue
        seen.add(href)
        title = _clean(a.get_text())
        title = re.sub(r"^\d+:\d+\s*", "", title).strip()
        title = re.sub(r",?\s*\d+:\d+.*$", "", title).strip().rstrip(", ")
        if not title or len(title) < 3:
            img = a.select_one("img[alt]")
            title = _clean(img.get("alt")) if img else ""
        if not title or len(title) < 3:
            continue
        out.append({"id": f"hworld:{href}", "title": title, "url": href, "cover": "", "source": "HentaiWorld"})
        if len(out) >= 15:
            break
    return out


def _hworld_series(url: str) -> dict[str, Any] | None:
    r = _get(url, base="https://hentaiworld.tv/")
    if not r or r.status_code != 200:
        return None
    soup = _soup(r.text)
    node = soup.select_one("h1")
    title = _clean(node.get_text()) if node else url.rstrip("/").split("/")[-1]
    return {"id": f"hworld:{url}", "title": title, "cover": "", "episodes": [
        {"num": "1", "title": title, "url": url}]}


# ------------------------------------------------------------------ MyHentaiMovie (direct video src)
def _mhmovie_search(query: str) -> list[dict[str, Any]]:
    r = _get("https://myhentaimovie.com/search", base="https://myhentaimovie.com/", params={"keyword": query})
    if not r or r.status_code != 200:
        return []
    soup = _soup(r.text)
    out, seen = [], set()
    for card in soup.select(".video-wrapper, .video-latest-list, .video-thumb"):
        link = card.select_one("a[href*='/watch/']")
        if not link:
            continue
        href = urljoin("https://myhentaimovie.com/", link["href"])
        if href in seen:
            continue
        seen.add(href)
        title = _clean(card.select_one(".title, h2, h3, h4").get_text()) if card.select_one(".title, h2, h3, h4") else _clean(card.get_text())[:80]
        if not title:
            continue
        out.append({"id": f"mhmovie:{href}", "title": title, "url": href, "cover": "", "source": "MyHentaiMovie"})
        if len(out) >= 15:
            break
    return out


def _mhmovie_series(url: str) -> dict[str, Any] | None:
    r = _get(url, base="https://myhentaimovie.com/")
    if not r or r.status_code != 200:
        return None
    soup = _soup(r.text)
    node = soup.select_one("h1, .title")
    title = _clean(node.get_text()) if node else url.rstrip("/").split("/")[-1]
    return {"id": f"mhmovie:{url}", "title": title, "cover": "", "episodes": [
        {"num": "1", "title": title, "url": url}]}


# ------------------------------------------------------------------ HentaiOcean (jsondata mirrors)
def _hocean_search(query: str) -> list[dict[str, Any]]:
    r = _get("https://hentaiocean.com/explore", base="https://hentaiocean.com/", params={"q": query})
    if not r or r.status_code != 200:
        return []
    soup = _soup(r.text)
    out, seen = [], set()
    for a in soup.select("a[href*='/watch/']"):
        href = urljoin("https://hentaiocean.com/", a["href"])
        if href in seen:
            continue
        seen.add(href)
        title = _clean(a.get_text())
        if not title:
            continue
        out.append({"id": f"hocean:{href}", "title": title, "url": href, "cover": "", "source": "HentaiOcean"})
        if len(out) >= 15:
            break
    return out


def _hocean_series(url: str) -> dict[str, Any] | None:
    r = _get(url, base="https://hentaiocean.com/")
    if not r or r.status_code != 200:
        return None
    soup = _soup(r.text)
    node = soup.select_one("h1, .title")
    title = _clean(node.get_text()) if node else url.rstrip("/").split("/")[-1]
    return {"id": f"hocean:{url}", "title": title, "cover": "", "episodes": [
        {"num": "1", "title": title, "url": url}]}


def _hocean_sources(url: str) -> list[str]:
    r = _get(url, base="https://hentaiocean.com/")
    if not r or r.status_code != 200:
        return [url]
    m = re.search(r"var jsondata\s*=\s*(\{.*?\});?\s*</script>", r.text, re.S)
    if m:
        try:
            data = json.loads(m.group(1))
            out = []
            for mirror in data.get("mirrors") or []:
                u = mirror.get("mirrorurl")
                if u and u not in out:
                    out.append(u)
            if out:
                return out
        except ValueError:
            pass
    return _streams_from_html(r.text, url) or [url]


# ------------------------------------------------------------------ HentaiYes (embed iframe)
def _hyes_search(query: str) -> list[dict[str, Any]]:
    r = _get("https://hentaiyes.com/", base="https://hentaiyes.com/", params={"s": query})
    if not r or r.status_code != 200:
        return []
    soup = _soup(r.text)
    out, seen = [], set()
    for a in soup.select("a[href*='/watch/']"):
        href = urljoin("https://hentaiyes.com/", a["href"])
        if urlsplit(href).hostname not in ("hentaiyes.com", "www.hentaiyes.com") or not urlsplit(href).path.startswith("/watch/"):
            continue
        if href in seen:
            continue
        seen.add(href)
        title = _clean(a.get("title") or a.get_text())
        if not title or title.lower() in ("watch video", "watch", "video") or len(title) < 3:
            img = a.select_one("img[alt]")
            title = _clean(img.get("alt")) if img else ""
        if not title or len(title) < 3:
            slug = href.rstrip("/").split("/")[-1]
            title = slug.replace("-", " ").title()
        out.append({"id": f"hyes:{href}", "title": title, "url": href, "cover": "", "source": "HentaiYes"})
        if len(out) >= 15:
            break
    return out


def _hyes_sources(url: str) -> list[str]:
    r = _get(url, base="https://hentaiyes.com/")
    if not r or r.status_code != 200:
        return [url]
    out = []
    for tag in _soup(r.text).select("iframe[src]"):
        src = tag.get("src") or ""
        if not src or "facebook" in src or "twitter" in src or "google" in src:
            continue
        if src.startswith("//"):
            src = "https:" + src
        if src not in out:
            out.append(src)
    return out or _streams_from_html(r.text, url) or [url]


def _hyes_series(url: str) -> dict[str, Any] | None:
    r = _get(url, base="https://hentaiyes.com/")
    if not r or r.status_code != 200:
        return None
    soup = _soup(r.text)
    node = soup.select_one("h1")
    title = _clean(node.get_text()) if node else url.rstrip("/").split("/")[-1]
    episodes = []
    for a in soup.select("a[href*='/watch/']"):
        href = urljoin("https://hentaiyes.com/", a["href"])
        if urlsplit(href).hostname not in ("hentaiyes.com", "www.hentaiyes.com") or not urlsplit(href).path.startswith("/watch/"):
            continue
        if href in [e["url"] for e in episodes]:
            continue
        label = _clean(a.get_text()) or "Episode"
        if label.lower() in ("watch video", "watch", "share on facebook", "tweet it!", "google +1"):
            label = "Episode"
        num = re.search(r"episode-?(\d+)", href, re.I)
        episodes.append({"num": num.group(1) if num else str(len(episodes) + 1),
                         "title": label, "url": href})
    if not episodes:
        episodes = [{"num": "1", "title": title, "url": url}]
    return {"id": f"hyes:{url}", "title": title, "cover": "", "episodes": episodes}


# ------------------------------------------------------------------ HentaiStream (frame iframe → mp4)
def _hstream_search(query: str) -> list[dict[str, Any]]:
    r = _get("https://tube.hentaistream.com/", base="https://tube.hentaistream.com/", params={"s": query})
    if not r or r.status_code != 200:
        return []
    soup = _soup(r.text)
    out, seen = [], set()
    for a in soup.select("a[href*='tube.hentaistream.com/']"):
        href = a["href"]
        if href.rstrip("/") == "https://tube.hentaistream.com" or href in seen:
            continue
        if any(x in href for x in ("/hentai-", "/category/", "/tag/", "/page/", "/cdn-cgi/", "/series", "/news", "/top-lists")):
            continue
        if not re.search(r"episode|final|-ova|-movie", href):
            continue
        title = _clean(a.get_text())
        if not title:
            continue
        seen.add(href)
        out.append({"id": f"hstream2:{href}", "title": title, "url": href, "cover": "", "source": "HentaiStream"})
        if len(out) >= 15:
            break
    return out


def _hstream_series(url: str) -> dict[str, Any] | None:
    r = _get(url, base="https://tube.hentaistream.com/")
    soup = _soup(r.text) if r and r.status_code == 200 else None
    title = ""
    if soup:
        node = soup.select_one("h1")
        title = _clean(node.get_text()) if node else ""
    title = title or url.rstrip("/").split("/")[-1].replace("-", " ").title()
    return {"id": f"hstream2:{url}", "title": title, "cover": "", "episodes": [
        {"num": "1", "title": title, "url": url}]}


def _hstream_sources(url: str) -> list[str]:
    r = _get(url, base="https://tube.hentaistream.com/")
    if not r or r.status_code != 200:
        return [url]
    soup = _soup(r.text)
    out = []
    for tag in soup.select("iframe[src*='/frames/']"):
        src = tag.get("src")
        if src and src not in out:
            out.append(src)
    return out or _streams_from_html(r.text, url) or [url]


# ------------------------------------------------------------------ HentaiMama (series + episodes)
def _hmama_search(query: str) -> list[dict[str, Any]]:
    r = _get("https://hentaimama.io/", base="https://hentaimama.io/", params={"s": query})
    if not r or r.status_code != 200:
        return []
    soup = _soup(r.text)
    out, seen = [], set()
    for a in soup.select("a[href*='/tvshows/']"):
        href = urljoin("https://hentaimama.io/", a["href"])
        if href in seen:
            continue
        title = _clean(a.get("title") or a.get_text())
        if not title or len(title) < 3:
            img = a.select_one("img[alt]")
            title = _clean(img.get("alt")) if img else ""
        if not title or len(title) < 3:
            title = href.rstrip("/").split("/")[-1].replace("-", " ").title()
        seen.add(href)
        out.append({"id": f"hmama:{href}", "title": title, "url": href, "cover": "", "source": "HentaiMama"})
        if len(out) >= 15:
            break
    return out


def _hmama_series(url: str) -> dict[str, Any] | None:
    r = _get(url, base="https://hentaimama.io/")
    if not r or r.status_code != 200:
        return None
    soup = _soup(r.text)
    node = soup.select_one("h1")
    title = _clean(node.get_text()) if node else url.rstrip("/").split("/")[-1]
    episodes = []
    for a in soup.select("a[href*='/episodes/']"):
        href = urljoin("https://hentaimama.io/", a["href"])
        if href in [e["url"] for e in episodes]:
            continue
        label = _clean(a.get_text()) or "Episode"
        num = re.search(r"episode-?(\d+)", href, re.I)
        episodes.append({"num": num.group(1) if num else str(len(episodes) + 1),
                         "title": label, "url": href})
    if not episodes:
        episodes = [{"num": "1", "title": title, "url": url}]
    return {"id": f"hmama:{url}", "title": title, "cover": "", "episodes": episodes}


# ------------------------------------------------------------------ generic real-site adapter
_SEARCH_FALLBACKS = ("/?s={q}", "/?q={q}", "/search?q={q}", "/search?keyword={q}",
                     "/filter?keyword={q}", "/search/{q}")


def _parse_search_page(soup: BeautifulSoup, base: str, name: str, prefix: str,
                       link_regex: str) -> list[dict[str, Any]]:
    """Parse generic result cards out of a search page's HTML."""
    out, seen = [], set()
    rx = re.compile(link_regex, re.I)
    generic = {"play", "watch", "watch now", "watch online", "details", "more info", "more",
               "anime", "anime list", "anime lists", "anime series", "series", "sections",
               "new hentai", "this season", "upcoming season", "anime movies", "random pick",
               "surprise me", "home", "login", "register", "trending", "popular", "latest",
               "sub", "dub", "tv", "movie", "ova", "ona", "special", "episodes", "browse",
               "top airing", "trending anime", "new releases", "new release", "english subbed",
               "uncensored", "categories", "search", "most popular", "latest episodes"}
    for a in soup.select("a[href]"):
        href = a.get("href") or ""
        if not rx.search(href):
            continue
        full = urljoin(base + "/", href)
        if full in seen or full.rstrip("/") == base:
            continue
        title = ""
        # 1) nearby heading inside the result card
        card = a
        for _ in range(3):
            if card.parent is None:
                break
            card = card.parent
            node = card.select_one(".title, .name, .anime-title, .entry-title, h2, h3, h4, .tt")
            if node:
                t = _clean(node.get("title") or node.get_text())
                if len(t) > 2:
                    title = t
                    break
        # 2) the anchor's own text/title
        if not title:
            t = _clean(a.get("title") or a.get_text())
            if len(t) > 2:
                title = t
        # 3) image alt
        if not title:
            img = a.select_one("img[alt]")
            if img:
                title = _clean(img.get("alt"))
        # 4) slug fallback
        if not title:
            slug = full.rstrip("/").split("/")[-1].split("?")[0]
            title = slug.replace("-", " ").replace("_", " ").strip()
            if title.isdigit() and len(full.rstrip("/").split("/")) > 1:
                title = full.rstrip("/").split("/")[-2].replace("-", " ").title()
        if not title or len(title) < 2:
            continue
        low = title.lower()
        if low in generic or re.fullmatch(r"[\d\s.:%]+", title) or re.fullmatch(r"[\d]+\s*(tv|ep|eps|episode|episodes|movies?)", low):
            # prefer the slug as a better title when the card text was generic chrome
            slug = full.rstrip("/").split("/")[-1].split("?")[0]
            candidate = slug.replace("-", " ").replace("_", " ").strip().title()
            if len(candidate) > 4 and not candidate.isdigit():
                title = candidate
            else:
                continue
        seen.add(full)
        img = card.select_one("img") or a.select_one("img")
        cover = ""
        if img:
            cover = img.get("data-src") or img.get("data-lazy-src") or img.get("src") or ""
            if cover and not cover.startswith("http"):
                cover = urljoin(base + "/", cover)
        out.append({"id": f"{prefix}:{full}", "title": title, "url": full, "cover": cover, "source": name})
        if len(out) >= 15:
            break
    return out


def _generic_search(base: str, name: str, prefix: str, search_path: str,
                    link_regex: str, query: str) -> list[dict[str, Any]]:
    """Search a site with its own search URL; when that yields nothing, fall
    back to the common search URLs on the same site (/?s=, /?q=, /search?...).
    Sites move their search endpoints often — this keeps them searchable."""
    base = base.rstrip("/")
    q = quote_plus(query)
    urls: list[tuple[str, dict | None]] = []

    def add(url: str, params: dict | None = None) -> None:
        if url and all(url != u for u, _ in urls):
            urls.append((url, params))

    if "{q}" in search_path:
        add(base + search_path.format(q=q))
    elif search_path.endswith("="):
        add(base + search_path + q)
    elif search_path:
        add(base + search_path, {"q": query})
    else:
        add(base + "/", {"q": query})
    for pat in _SEARCH_FALLBACKS:
        add(base + pat.format(q=q))
    for idx, (url, params) in enumerate(urls[:4]):
        try:
            r = _get(url, base=base + "/", timeout=10 if idx == 0 else 5, params=params)
        except Exception:
            r = None
        if not r or r.status_code != 200:
            continue
        out = _parse_search_page(_soup(r.text), base, name, prefix, link_regex)
        if out:
            return out
    return []


_EP_LABEL_RX = re.compile(r"^\s*(?:episode|ep|e|#)\s*[-_]?\s*(\d+(?:\.\d+)?)\s*$", re.I)
_EP_LABEL_HEAD_RX = re.compile(r"^\s*(?:episode|ep)\s*[-_]?\s*(\d+(?:\.\d+)?)\b", re.I)
_EP_HREF_RX = re.compile(
    r"(?:episode[-_/]?(\d+(?:\.\d+)?)|/ep[-_/]?(\d+(?:\.\d+)?)(?:[/_?#]|$)"
    r"|[?&]ep=(\d+(?:\.\d+)?)|/e/(\d+(?:\.\d+)?)(?:[/_?#]|$)|/watch/(\d+(?:\.\d+)?)(?:[/_?#]|$))", re.I)


def _ep_num_from_href(href: str) -> str:
    m = _EP_HREF_RX.search(href or "")
    if not m:
        return ""
    return next((g for g in m.groups() if g), "")


def _scan_episode_links(soup: BeautifulSoup, base: str, page_url: str) -> list[dict[str, Any]]:
    """Episode links on a series page: episode-ish hrefs (incl. decimals like
    episode-12.5) plus exact "EP n" labels. Only links belonging to THIS series
    count — the page slug guards against sidebar/related junk, except inside an
    episode-list container where numeric watch ids (/watch/99120) are normal."""
    page_parts = [part for part in urlsplit(page_url).path.split("/") if part]
    slug = ""
    for part in reversed(page_parts):
        if not re.fullmatch(r"(?:ep|episode)[-_]?[\d.]+", part, re.I) and not re.fullmatch(r"[\d.]+", part):
            slug = part.lower()
            break
    slug_stem = re.split(r"-(?:\d+[a-z0-9]{3,6}|\d{3,})$", slug)[0] if slug else ""
    episodes, seen = [], set()
    share_hosts = ("facebook.com", "twitter.com", "x.com", "reddit.com", "t.me/", "telegram",
                   "pinterest.", "bsky.app", "mastodon", "whatsapp", "linkedin.com", "vk.com",
                   "ok.ru", "tumblr", "getpocket", "evernote", "line.me", "flipboard",
                   "instapaper", "scoop.it", "diigo", "google.com/share", "addthis", "sharethis")
    for a in soup.select("a[href]"):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:")):
            continue
        if any(x in href.lower() for x in share_hosts):
            continue
        full = urljoin(base + "/", href)
        if full in seen or full.rstrip("/") == page_url.rstrip("/"):
            continue
        low = full.lower()
        label = _clean(a.get("title") or a.get_text())
        label_m = _EP_LABEL_RX.match(label)
        num = _ep_num_from_href(full)
        if not num:
            if label_m:
                num = label_m.group(1)
            else:
                m2 = _EP_LABEL_HEAD_RX.match(label)
                if m2 and any(x in low for x in ("/watch/", "/play/", "/episode", "/ep/")):
                    num = m2.group(1)
                else:
                    continue
        slug_ok = not slug or slug in low or (slug_stem and slug_stem in low)
        if not slug_ok:
            node, in_ep_list = a, False
            for _ in range(4):
                node = node.parent
                if node is None:
                    break
                marker = (" ".join(node.get("class") or []) + " " + (node.get("id") or "")).lower()
                if "episod" in marker:
                    in_ep_list = True
                    break
            if not in_ep_list:
                continue  # belongs to another anime (sidebar/recommendation)
        seen.add(full)
        title = label[:80] if label and not label_m and re.search(r"[A-Za-z]", label) else f"Episode {num}"
        episodes.append({"num": num, "title": title, "url": full})
    episodes.sort(key=lambda e: float(e["num"]) if str(e["num"]).replace(".", "", 1).isdigit() else 0)
    return episodes


def _generic_series(base: str, prefix: str, url: str) -> dict[str, Any] | None:
    base = base.rstrip("/")
    r = _get(url, base=base + "/")
    if not r or r.status_code != 200:
        return None
    soup = _soup(r.text)
    node = soup.select_one("h1, .anime-title, .title")
    title = _clean(node.get_text()) if node else url.rstrip("/").split("/")[-1].replace("-", " ").title()
    og = soup.select_one('meta[property="og:image"]')
    cover = og.get("content", "") if og else ""
    episodes = _scan_episode_links(soup, base, url)
    if not episodes:
        episodes = [{"num": "1", "title": title, "url": url}]
    info = {"id": f"{prefix}:{url}", "title": title, "cover": cover, "episodes": episodes}
    info.update(_page_meta(soup))
    return info


def _generic_sources(ep_url: str) -> list[str]:
    r = _get(ep_url)
    if not r or r.status_code != 200:
        return [ep_url]
    found = _streams_from_html(r.text, ep_url)
    if not found:
        return [ep_url]
    # embed-only results (megacloud/gogoplay players) get resolved to the real
    # stream through the dedicated extractors; direct media passes through
    return anime_extractors.deepen(found, ep_url)


def _generic_site(key: str, name: str, base: str, search_path: str = "/?s=",
                  link_regex: str = r"/anime/|/watch/|/series/", adult: bool = False) -> Site:
    return Site(
        key=key, name=name, adult=adult, prefix=key,
        domains=(_bare_host(urlsplit(base).hostname or ""),),
        search=lambda q, b=base, n=name, k=key, sp=search_path, lr=link_regex: _generic_search(b, n, k, sp, lr, q),
        series=lambda url, b=base, k=key: _generic_series(b, k, url),
        sources=lambda ep, h="": _generic_sources(ep),
    )


# ---------------------------------------------------------- HiAnime (native API)
# Ported from ani-cli v5's HiAnime scrape (via AnimeDL): the mirror fleet all
# runs the same app — search page -> /api/theme/episode/list/<id> ->
# /api/theme/episode/servers -> base64 server hash -> ZokoAnime embed ->
# window.__P XOR blob ("otaku-embed-v1") -> master m3u8. Cloudflare is
# bypassed with a curl_cffi Chrome TLS fingerprint when available.
_HIANIME_BASES = [b for b in (
    os.environ.get("HIANIME_BASE") or None,   # custom mirror wins
    "https://hianime.at", "https://hianime.bz", "https://hianime.nz",
    "https://hianime.pe", "https://hianime.do", "https://hianime.sx",
    "https://hianime.to", "https://aniwatchtv.to",
) if b]
_HIANIME_XOR_KEY = b"otaku-embed-v1"
_hianime_local = threading.local()
_hianime_ep_cache: dict[str, list[dict[str, Any]]] = {}


def _hianime_curl():
    session = getattr(_hianime_local, "curl", None)
    if session is None:
        try:
            from curl_cffi import requests as _curl_requests
            session = _curl_requests.Session()
        except Exception:
            session = False
        _hianime_local.curl = session
    return session or None


def _hianime_get(url: str, headers: dict | None = None) -> str:
    hdrs = {**BASE_HEADERS, **(headers or {})}
    if not _fetchable_url(url):
        _note_fetch(False)
        return ""
    curl = _hianime_curl()
    if curl is not None:
        for attempt in (1, 2):
            try:
                resp = curl.get(url, headers=hdrs, impersonate="chrome124", timeout=(6, 15))
            except Exception:
                if attempt == 2:
                    _note_fetch(False)
                    return ""
                continue
            status = getattr(resp, "status_code", None)
            if status == 200:
                text = getattr(resp, "text", "") or ""
                if _looks_blocked(text) or len(text) > MAX_PAGE_BYTES:
                    _note_fetch(False)  # gated/oversized mirror: fleet walker tries the next
                    return ""
                _note_fetch(True)
                return text
            if status in (403, 429) or _looks_blocked(getattr(resp, "text", "")):
                _note_fetch(False)  # gated mirror: retrying it only wastes the budget
                return ""
            if attempt == 2:
                _note_fetch(False)
                return ""
        return ""
    r = _get(url, headers=headers)
    return r.text if r and r.status_code == 200 else ""


def _hianime_fetch(path: str) -> str:
    """GET a mirror-relative path, walking the fleet until one answers."""
    for base in _HIANIME_BASES:
        text = _hianime_get(base + path)
        if text:
            return text
    return ""


def _hianime_episodes(slug: str) -> list[dict[str, Any]]:
    cached = _hianime_ep_cache.get(slug)
    if cached is not None:
        return cached
    numeric_id = slug.rsplit("-", 1)[-1]
    page = _hianime_fetch(f"/api/theme/episode/list/{numeric_id}").replace("\\", "")
    eps: list[dict[str, Any]] = []
    for chunk in page.split("ep-item")[1:]:
        m_num = re.search(r'data-number="([^"]*)"', chunk)
        m_id = re.search(r'data-id="([0-9]+)"', chunk)
        if m_num and m_id:
            num = m_num.group(1)
            eps.append({"num": num, "title": f"Episode {num}",
                        "url": f"{_HIANIME_BASES[0]}/watch/{slug}?ep={num}",
                        "hash": m_id.group(1)})
    try:
        eps.sort(key=lambda e: float(e["num"]))
    except (TypeError, ValueError):
        pass
    while len(_hianime_ep_cache) >= 256:  # bounded: evict oldest, never grow forever
        _hianime_ep_cache.pop(next(iter(_hianime_ep_cache)))
    _hianime_ep_cache[slug] = eps
    return eps


def _hianime_search(query: str) -> list[dict[str, Any]]:
    page = _hianime_fetch("/search?keyword=" + quote_plus(query))
    if not page or "Just a moment" in page:
        return []
    page = page.split('id="main-sidebar"')[0].replace("\n", " ")
    out: list[dict[str, Any]] = []
    for chunk in page.split('<div class="film-detail">')[1:]:
        m = re.search(r'<h3 class="film-name">\s*<a href="[^"]*/([^"/]+)"\s+title="([^"]+)"', chunk)
        if not m:
            continue
        slug = m.group(1).split("?")[0]
        m_img = re.search(r'<img[^>]+(?:data-src|src)="([^"]+)"', chunk)
        out.append({"id": f"hianime:{slug}", "title": _htmlmod.unescape(m.group(2)),
                    "url": f"{_HIANIME_BASES[0]}/watch/{slug}",
                    "cover": m_img.group(1) if m_img else "", "source": "HiAnime"})
        if len(out) >= 15:
            break
    return out


def _hianime_series(raw: str) -> dict[str, Any] | None:
    slug = (raw or "").strip()
    m = re.search(r"/watch/([^/?]+)", slug)
    if m:
        slug = m.group(1)
    eps = _hianime_episodes(slug)
    if not eps:
        return None
    title = " ".join(slug.rsplit("-", 1)[0].replace("-", " ").split()).title() or slug
    return {"id": f"hianime:{slug}", "title": title, "cover": "", "episodes": eps}


def _hianime_deobfuscate(blob: str) -> str:
    """ani-cli v5 deobfuscate_blob: base64 -> repeating-key XOR."""
    raw = base64.b64decode(blob)
    return bytes(b ^ _HIANIME_XOR_KEY[i % len(_HIANIME_XOR_KEY)]
                 for i, b in enumerate(raw)).decode("utf-8", "replace")


def _hianime_sources(ep_url: str, hash_: str = "") -> list[str]:
    m_slug = re.search(r"/watch/([^/?]+)", ep_url or "")
    m_ep = re.search(r"[?&]ep=([^&]+)", ep_url or "")
    if not m_slug:
        return []
    slug = m_slug.group(1)
    ep_num = m_ep.group(1) if m_ep else ""
    ep_data_id = str(hash_ or "")
    if not ep_data_id and ep_num:
        for ep in _hianime_episodes(slug):
            if str(ep.get("num")) == ep_num:
                ep_data_id = str(ep.get("hash") or "")
                break
    if not ep_data_id:
        return []
    servers = _hianime_fetch(
        f"/api/theme/episode/servers?episodeId={ep_data_id}").replace('\\"', '"')
    data_hash = ""
    for wanted_type in ("sub", "dub"):
        for line in servers.split("server-item"):
            if f'data-type="{wanted_type}"' in line and 'data-server-name="ZokoAnime"' in line:
                m = re.search(r'data-hash="([^"]+)"', line)
                if m:
                    data_hash = m.group(1)
                    break
        if data_hash:
            break
    if not data_hash:
        m = re.search(r'data-hash="([^"]+)"', servers)
        data_hash = m.group(1) if m else ""
    streams: list[str] = []
    embed = ""
    if data_hash:
        try:
            embed = base64.b64decode(data_hash).decode("utf-8", "ignore")
        except Exception:
            embed = ""
    if embed.startswith("http"):
        page = _hianime_get(embed)
        m_blob = re.search(r'window\.__P="([^"]*)"', page)
        if m_blob:
            try:
                payload = _hianime_deobfuscate(m_blob.group(1))
            except Exception:
                payload = ""
            m_master = re.search(r'"src":"([^"]*\.m3u8[^"]*)"', payload)
            if m_master:
                streams.append(m_master.group(1).replace("\\/", "/"))
        if not streams:
            streams.extend(anime_extractors.resolve_embed(embed, _HIANIME_BASES[0] + "/"))
    if not streams:
        fallback = anime_extractors.megaplay_stream(ep_data_id, "sub")
        if fallback:
            streams.append(fallback)
    if not streams and embed:
        streams.append(embed)
    return streams


# ------------------------------------------------------------------ extra hentai adapters
def _hentai4free_search(query: str) -> list[dict[str, Any]]:
    r = _get("https://hentai4free.net/", base="https://hentai4free.net/", params={"q": query})
    if not r or r.status_code != 200:
        return []
    soup = _soup(r.text)
    out, seen = [], set()
    for a in soup.select("a[href*='/hentai/']"):
        href = urljoin("https://hentai4free.net/", a["href"])
        if href in seen:
            continue
        title = _clean(a.get("title") or a.get_text())
        if not title or len(title) < 3:
            img = a.select_one("img[alt]")
            title = _clean(img.get("alt")) if img else ""
        if not title or len(title) < 3:
            continue
        seen.add(href)
        out.append({"id": f"h4free:{href}", "title": title, "url": href, "cover": "", "source": "Hentai4Free"})
        if len(out) >= 15:
            break
    return out


def _hentai4free_series(url: str) -> dict[str, Any] | None:
    r = _get(url, base="https://hentai4free.net/")
    soup = _soup(r.text) if r and r.status_code == 200 else None
    title = _clean(soup.select_one("h1").get_text()) if soup and soup.select_one("h1") else url.rstrip("/").split("/")[-1].replace("-", " ").title()
    return {"id": f"h4free:{url}", "title": title, "cover": "", "episodes": [{"num": "1", "title": title, "url": url}]}


def _hentaverse_search(query: str) -> list[dict[str, Any]]:
    r = _get("https://hentaverse.com/", base="https://hentaverse.com/", params={"s": query})
    if not r or r.status_code != 200:
        return []
    soup = _soup(r.text)
    out, seen = [], set()
    for a in soup.select("a[href*='/hentai/']"):
        href = urljoin("https://hentaverse.com/", a["href"])
        if href in seen or href.rstrip("/") == "https://hentaverse.com/hentai":
            continue
        title = _clean(a.get("title") or a.get_text())
        if not title or len(title) < 2:
            continue
        seen.add(href)
        out.append({"id": f"hverse:{href}", "title": title, "url": href, "cover": "", "source": "Hentaverse"})
        if len(out) >= 15:
            break
    return out


def _hentaverse_series(url: str) -> dict[str, Any] | None:
    r = _get(url, base="https://hentaverse.com/")
    soup = _soup(r.text) if r and r.status_code == 200 else None
    title = _clean(soup.select_one("h1").get_text()) if soup and soup.select_one("h1") else url.rstrip("/").split("/")[-1]
    episodes = []
    if soup:
        for a in soup.select("a[href*='/video/']"):
            href = urljoin("https://hentaverse.com/", a["href"])
            if href in [e["url"] for e in episodes]:
                continue
            m = re.search(r"episode-?(\d+)", href, re.I)
            episodes.append({"num": m.group(1) if m else str(len(episodes) + 1),
                             "title": _clean(a.get_text()) or f"Episode {len(episodes) + 1}", "url": href})
    if not episodes:
        episodes = [{"num": "1", "title": title, "url": url}]
    return {"id": f"hverse:{url}", "title": title, "cover": "", "episodes": episodes}


def _hmamatv_search(query: str) -> list[dict[str, Any]]:
    r = _get("https://hentaimama.tv/", base="https://hentaimama.tv/", params={"s": query})
    if not r or r.status_code != 200:
        return []
    soup = _soup(r.text)
    out, seen = [], set()
    for a in soup.select("a[href*='/watch/']"):
        href = urljoin("https://hentaimama.tv/", a["href"])
        if href in seen:
            continue
        title = _clean(a.get("title") or a.get_text())
        if not title or len(title) < 3:
            img = a.select_one("img[alt]")
            title = _clean(img.get("alt")) if img else ""
        if not title or len(title) < 3:
            continue
        seen.add(href)
        out.append({"id": f"hmamatv:{href}", "title": title, "url": href, "cover": "", "source": "HentaiMama.tv"})
        if len(out) >= 15:
            break
    return out


def _hmamatv_series(url: str) -> dict[str, Any] | None:
    r = _get(url, base="https://hentaimama.tv/")
    soup = _soup(r.text) if r and r.status_code == 200 else None
    title = _clean(soup.select_one("h1").get_text()) if soup and soup.select_one("h1") else url.rstrip("/").split("/")[-1]
    episodes = []
    if soup:
        for a in soup.select("a[href*='/episode-']"):
            href = urljoin("https://hentaimama.tv/", a["href"])
            if href in [e["url"] for e in episodes]:
                continue
            m = re.search(r"episode-?(\d+)", href, re.I)
            episodes.append({"num": m.group(1) if m else str(len(episodes) + 1),
                             "title": _clean(a.get_text()) or "Episode", "url": href})
    if not episodes:
        episodes = [{"num": "1", "title": title, "url": url}]
    return {"id": f"hmamatv:{url}", "title": title, "cover": "", "episodes": episodes}


def _hgasm2_search(query: str) -> list[dict[str, Any]]:
    r = _get("https://hentaigasm.tv/", base="https://hentaigasm.tv/", params={"s": query})
    if not r or r.status_code != 200:
        return []
    soup = _soup(r.text)
    out, seen = [], set()
    for a in soup.select("a[href*='/watch/']"):
        href = urljoin("https://hentaigasm.tv/", a["href"])
        if href in seen:
            continue
        title = _clean(a.get("title") or a.get_text())
        if not title or len(title) < 3:
            continue
        seen.add(href)
        out.append({"id": f"hgasm2:{href}", "title": title, "url": href, "cover": "", "source": "HentaiGasm.tv"})
        if len(out) >= 15:
            break
    return out


def _hgasm2_series(url: str) -> dict[str, Any] | None:
    r = _get(url, base="https://hentaigasm.tv/")
    soup = _soup(r.text) if r and r.status_code == 200 else None
    title = _clean(soup.select_one("h1").get_text()) if soup and soup.select_one("h1") else url.rstrip("/").split("/")[-1]
    return {"id": f"hgasm2:{url}", "title": title, "cover": "", "episodes": [{"num": "1", "title": title, "url": url}]}


def _oppai_search(query: str) -> list[dict[str, Any]]:
    r = _get("https://oppai.stream/search", base="https://oppai.stream/", params={"search": query})
    if not r or r.status_code != 200:
        return []
    soup = _soup(r.text)
    out, seen = [], set()
    for a in soup.select("a[href*='/watch/']"):
        href = urljoin("https://oppai.stream/", a["href"])
        if href in seen:
            continue
        title = _clean(a.get_text()) or "Hentai"
        if len(title) < 3:
            continue
        seen.add(href)
        out.append({"id": f"oppai:{href}", "title": title, "url": href, "cover": "", "source": "Oppai.stream"})
        if len(out) >= 15:
            break
    return out


def _oppai_series(url: str) -> dict[str, Any] | None:
    r = _get(url, base="https://oppai.stream/")
    soup = _soup(r.text) if r and r.status_code == 200 else None
    title = _clean(soup.select_one("h1").get_text()) if soup and soup.select_one("h1") else url.rstrip("/").split("/")[-1]
    return {"id": f"oppai:{url}", "title": title, "cover": "", "episodes": [{"num": "1", "title": title, "url": url}]}


# ------------------------------------------------------------------ registry
# ---------------------------------------------------------- AnimeSalt (HiAnime-family app)
# Pipeline ported from observed endpoints (AniwatchTvdl's scraper):
# /filter?keyword= -> watch page #wrapper[data-id] ->
# /ajax/episode/list/{id} -> /ajax/server/list?servers={ep} ->
# /ajax/server?get={link} -> embed -> megaplay resolve via deepen.
_SALT_BASE = "https://animesalt.to"
_SALT_WRAPPER_RE = re.compile(r'id="wrapper"[^>]*data-id="([^"]+)"')
_SALT_SLUG_RE = re.compile(r"/watch/([^/?#]+)")


def _salt_get(url: str, ajax: bool = False) -> str:
    return _hianime_get(url, headers={"x-requested-with": "XMLHttpRequest"} if ajax else None)


def _salt_series_url(value: str) -> str:
    match = _SALT_SLUG_RE.search(value or "")
    slug = match.group(1) if match else (value or "").split("?")[0].rstrip("/").split("/")[-1]
    return f"{_SALT_BASE}/watch/{slug}"


def _salt_search(query: str) -> list[dict[str, Any]]:
    html = _salt_get(f"{_SALT_BASE}/filter?keyword={quote_plus(query)}")
    if not html:
        return []
    out, seen = [], set()
    for a in _soup(html).select("a.dynamic-name"):
        href = a.get("href") or ""
        if "/watch/" not in href:
            continue
        series = _salt_series_url(urljoin(_SALT_BASE + "/", href))
        if series in seen:
            continue
        seen.add(series)
        out.append({"id": f"animesalt:{series}", "title": _clean(a.get("title") or a.get_text()),
                    "url": series, "cover": "", "source": "AnimeSalt"})
        if len(out) >= 24:
            break
    return out


def _salt_series(raw: str) -> dict[str, Any] | None:
    url = _salt_series_url(raw)
    html = _salt_get(url)
    if not html:
        return None
    match = _SALT_WRAPPER_RE.search(html)
    if not match:
        return None
    soup = _soup(html)
    node = soup.select_one("h1, .anime-title, .title")
    title = _clean(node.get_text()) if node else url.rstrip("/").split("/")[-1].replace("-", " ").title()
    og = soup.select_one('meta[property="og:image"]')
    cover = og.get("content", "") if og else ""
    try:
        data = json.loads(_salt_get(f"{_SALT_BASE}/ajax/episode/list/{quote_plus(match.group(1))}", ajax=True) or "{}")
    except Exception:
        return None
    episodes = []
    for a in _soup(data.get("html") or data.get("result") or "").select("a.ep-item"):
        if not a.get("data-id"):
            continue
        try:
            num = int(a.get("data-number") or 0)
        except ValueError:
            num = 0
        label = _clean(a.get("title") or "")
        episodes.append({"num": str(num), "title": label or f"Episode {num}", "url": f"ep:{a['data-id']}"})
    episodes.sort(key=lambda e: float(e["num"]) if e["num"].replace(".", "", 1).isdigit() else 0)
    return {"id": f"animesalt:{url}", "title": title, "cover": cover, "episodes": episodes}


def _salt_sources(ep_url: str, hash_: str = "") -> list[str]:
    if not (ep_url or "").startswith("ep:"):
        return [ep_url] if ep_url else []
    try:
        listing = json.loads(_salt_get(f"{_SALT_BASE}/ajax/server/list?servers={quote_plus(ep_url[3:])}", ajax=True) or "{}")
    except Exception:
        return []
    servers = _soup(listing.get("html") or listing.get("result") or "").select("div.server-item")
    link_id = ""
    for srv in servers:  # subbed servers first (dub only when that is all there is)
        if (srv.get("data-type") or "sub").lower() == "sub" and srv.get("data-id"):
            link_id = srv["data-id"]
            break
    if not link_id and servers:
        link_id = servers[0].get("data-id") or ""
    if not link_id:
        return []
    try:
        data = json.loads(_salt_get(f"{_SALT_BASE}/ajax/server?get={quote_plus(link_id)}", ajax=True) or "{}")
    except Exception:
        return []
    embed = data.get("link") or ""
    if not embed and isinstance(data.get("result"), dict):
        embed = data["result"].get("url") or ""
    if not embed:
        return []
    return anime_extractors.deepen([embed], _SALT_BASE + "/")


# ------------------------------------------------------------------ AnimeKaizoku (mini-encode download library)
KAIZOKU_BASE = "https://animekaizoku.xyz"


def _kaizoku_search(query: str) -> list[dict[str, Any]]:
    r = _get(KAIZOKU_BASE + "/", base=KAIZOKU_BASE + "/", params={"s": query})
    if not r or r.status_code != 200:
        return []
    soup = _soup(r.text)
    out, seen = [], set()
    for card in soup.select(".post-item, article.post"):
        link = card.select_one("h2 a[href], h3 a[href], .post-title a[href], a[href]")
        if not link:
            continue
        href = urljoin(KAIZOKU_BASE + "/", link["href"])
        if href in seen or href.rstrip("/") == KAIZOKU_BASE:
            continue
        if any(x in href for x in ("/category/", "/author/", "/genres/", "/tag/", "/page/", "?s=")):
            continue
        title = ""
        node = card.select_one("h2, h3, .post-title, .title")
        if node:
            title = _clean(node.get_text())
        if not title:
            title = _clean(link.get("title") or link.get_text())
        if not title or len(title) < 2:
            img = card.select_one("img[alt]")
            title = _clean(img.get("alt")) if img else ""
        if not title:
            continue
        img = card.select_one("img")
        cover = ""
        if img:
            cover = img.get("data-src") or img.get("src") or ""
            if cover.startswith("//"):
                cover = "https:" + cover
        seen.add(href)
        out.append({"id": f"kaizoku:{href}", "title": title, "url": href, "cover": cover,
                    "source": "AnimeKaizoku"})
        if len(out) >= 20:
            break
    return out


def _kaizoku_series(url: str) -> dict[str, Any] | None:
    r = _get(url, base=KAIZOKU_BASE + "/")
    if not r or r.status_code != 200:
        return None
    soup = _soup(r.text)
    node = soup.select_one("h1")
    title = _clean(node.get_text()) if node else url.rstrip("/").split("/")[-1].replace("-", " ").title()
    og = soup.select_one('meta[property="og:image"]')
    cover = og.get("content", "") if og else ""
    rows: list[dict[str, Any]] = []
    for table in soup.select("table[id^='glist'], table.ddl-table, table"):
        headers = table.select("th")
        # first th is the "Download" caption, the last one names the mirror (Kaizoku / FilePress)
        mirror = _clean(headers[-1].get_text()) if headers else "Mirror"
        if mirror.lower() in ("download", ""):
            mirror = "Mirror"
        for row in table.select("tr"):
            link = row.select_one("a.ddl-link[href], a[href*='/redirect/']")
            if not link:
                continue
            href = urljoin(KAIZOKU_BASE + "/", link["href"])
            label = _clean(link.get_text()) or _clean(link.get("title") or "")
            if not label:
                continue
            cells = row.select("td")
            size = _clean(cells[-1].get_text()) if cells else ""
            qm = re.search(r"(\d{3,4}p)", label, re.I)
            quality = qm.group(1).lower() if qm else ""
            rows.append({"url": href, "label": label, "quality": quality, "mirror": mirror, "size": size})
    if not rows:
        return {"id": f"kaizoku:{url}", "title": title, "cover": cover, "episodes": [], **_page_meta(soup)}
    ordered, seen_labels = [], set()
    for row in sorted(rows, key=lambda x: (0 if x["mirror"].lower() == "kaizoku" else 1)):
        key = (row["quality"], row["label"])
        if key in seen_labels:
            continue
        seen_labels.add(key)
        ordered.append(row)
    episodes = []
    for i, row in enumerate(ordered, 1):
        ep_title = row["label"] if not row["size"] else f"{row['label']} · {row['size']}"
        episodes.append({"num": str(i), "title": ep_title, "url": row["url"],
                         "quality": row["quality"], "mirror": row["mirror"], "label": row["label"]})
    info = {"id": f"kaizoku:{url}", "title": title, "cover": cover, "episodes": episodes}
    info.update(_page_meta(soup))
    qualities = sorted({e["quality"] for e in episodes if e.get("quality")},
                       key=lambda q: int(re.sub(r"\D", "", q) or 0))
    if qualities:
        info["qualities"] = qualities
    return info


def _kaizoku_sources(ep_url: str) -> list[str]:
    """Resolve AnimeKaizoku's /redirect/?id= link through the shortener chain."""
    if not ep_url.startswith("http"):
        ep_url = urljoin(KAIZOKU_BASE + "/", ep_url)
    out: list[str] = []
    try:
        session = _session()
        reply = session.get(ep_url, timeout=20, allow_redirects=True,
                            headers={"Referer": KAIZOKU_BASE + "/"})
        final = reply.url
        if final and final not in out:
            out.append(final)
        if reply.status_code == 200:
            for m in re.findall(r'(?:https?:)?//[^"\'\s<>]+', reply.text):
                low = m.lower()
                if any(x in low for x in ("drive.google", "mega.nz", "gofile", "pixeldrain", "dropbox",
                                          "mediafire", "1fichier", "filepress", "gdflix", "hubcloud",
                                          "workers.dev", "drive.usercontent", ".mp4", ".mkv", ".zip")):
                    full = "https:" + m if m.startswith("//") else m
                    if full not in out:
                        out.append(full)
    except Exception as exc:
        log.debug("kaizoku redirect failed: %r", exc)
    if ep_url not in out:
        out.append(ep_url)
    return out


def _mk(key, name, adult, search, series, sources=None, prefix="", domains=()):
    def _src(ep_url: str, hash_: str = "") -> list[str]:
        if key == "aheaven":
            return _ah_sources(ep_url, hash_)
        if key == "hocean":
            return _hocean_sources(ep_url)
        if key == "hstream2":
            return _hstream_sources(ep_url)
        if key == "hyes":
            return _hyes_sources(ep_url)
        if key == "kaizoku":
            return _kaizoku_sources(ep_url)
        r = _get(ep_url)
        if not r or r.status_code != 200:
            return [ep_url]
        return _streams_from_html(r.text, ep_url) or [ep_url]

    return Site(key=key, name=name, adult=adult, search=search, series=series, sources=_src,
                prefix=prefix or key, domains=tuple(domains))


def _wp_site(key: str, name: str, base: str, adult: bool = False) -> Site:
    return Site(
        key=key, name=name, adult=adult, prefix=key,
        domains=(_bare_host(urlsplit(base).hostname or ""),),
        search=lambda q, b=base, n=name, k=key: _wp_anime_search(b, n, k, q),
        series=lambda url, b=base, k=key: _wp_anime_series(b, k, url),
        sources=lambda ep, h="", k=key: _wp_anime_sources(k, ep),
    )


SITES: dict[str, Site] = {s.key: s for s in [
    # SFW anime
    _wp_site("9anime", "9anime", "https://9anime.org.lv"),
    _wp_site("nosub", "AnimeNoSub", "https://animenosub.to"),
    _mk("aheaven", "AnimeHeaven", False, _ah_search, _ah_series, domains=("animeheaven.me",)),
    _mk("hanime", "HAnime.tv", True, _hanime_search, _hanime_series, domains=("hanime.tv",)),
    # Hanime / 18+ video tubes (verified)
    _mk("hcity", "HentaiCity", True, _hcity_search, _hcity_series, domains=("hentaicity.com",)),
    _mk("hgasm", "HentaiGasm", True, _hgasm_search, _hgasm_series, domains=("hentaigasm.com",)),
    _mk("hbros", "HentaiBros", True, _hbros_search, _hbros_series, domains=("hentaibros.net",)),
    _mk("hhaven", "HentaiHaven", True, _hhaven_search, _hhaven_series, domains=("hentaihaven.com",)),
    _mk("hpros", "HentaiPros", True, _hpros_search, _hpros_series, domains=("hentaipros.com",)),
    _mk("hsh", "Hentai.sh", True, _hsh_search, _hsh_series, domains=("hentai.sh",)),
    _mk("hworld", "HentaiWorld", True, _hworld_search, _hworld_series, domains=("hentaiworld.tv",)),
    _mk("mhmovie", "MyHentaiMovie", True, _mhmovie_search, _mhmovie_series, domains=("myhentaimovie.com",)),
    _mk("hocean", "HentaiOcean", True, _hocean_search, _hocean_series, domains=("hentaiocean.com",)),
    _mk("hyes", "HentaiYes", True, _hyes_search, _hyes_series, domains=("hentaiyes.com",)),
    _mk("hstream2", "HentaiStream", True, _hstream_search, _hstream_series, domains=("hentaistream.com",)),
    _mk("hmama", "HentaiMama", True, _hmama_search, _hmama_series, domains=("hentaimama.io",)),
    _mk("h4free", "Hentai4Free", True, _hentai4free_search, _hentai4free_series, domains=("hentai4free.net",)),
    _mk("hverse", "Hentaverse", True, _hentaverse_search, _hentaverse_series, domains=("hentaverse.com",)),
    _mk("hmamatv", "HentaiMama.tv", True, _hmamatv_search, _hmamatv_series, domains=("hentaimama.tv",)),
    _mk("hgasm2", "HentaiGasm.tv", True, _hgasm2_search, _hgasm2_series, domains=("hentaigasm.tv",)),
    _mk("oppai", "Oppai.stream", True, _oppai_search, _oppai_series, domains=("oppai.stream",)),
    # More real anime sites (generic HTML scraper; per-site search URL and link pattern)
    _generic_site("aniwavecx", "AniWave.cx", "https://aniwave.cx", "/filter?keyword={q}", r"/watch/"),
    _generic_site("justanime", "JustAnime", "https://justanime.to", "/?s={q}", r"/anime/"),
    _generic_site("anikage", "Anikage", "https://anikage.cc", "/?s={q}", r"/anime/"),
    _generic_site("animex", "Animex", "https://animex.one", "/?s={q}", r"/anime/"),
    _generic_site("anidream", "AniDream", "https://anidream.to", "/?s={q}", r"/anime/"),
    _generic_site("animesaturn", "AnimeSaturn", "https://www.animesaturn.net", "/filter?key={q}", r"/anime/"),
    _generic_site("anoboy", "Anoboy", "https://anoboy.cfd", "/?s={q}", r"/anime/"),
    _generic_site("animepahech", "AnimePahe.ch", "https://animepahe.ch", "/?s={q}", r"/series/"),
    _generic_site("animepaheng", "AnimePahe.ng", "https://animepahe.ng", "/?s={q}", r"/anime/"),
    _generic_site("jkanimebz", "JKAnime", "https://jkanime.bz", "/buscar?q={q}", r"/anime/"),
    _generic_site("aniv", "ANIV.TV", "https://aniv.tv", "/search?q={q}", r"/watch/"),
    _generic_site("animenexus", "Anime Nexus", "https://anime.nexus", "/?q={q}", r"/anime/|/series/"),
    _generic_site("aniflix", "Aniflix", "https://aniflix.uno", "/?q={q}", r"/anime/"),
    _generic_site("kaa", "KickAssAnime", "https://kaa.al", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("anistream", "Anistream", "https://anistream.one", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("hianimero", "HiAnime.ro", "https://hianime.ro", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("animetake", "AnimeTake", "https://animetake.tv", "/?s={q}", r"/anime/"),
    _generic_site("reanime", "Re:ANIME", "https://reanime.cz", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("lunarx", "Lunar", "https://lunarx.cz", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("animeworld", "AnimeWorld", "https://www.animeworld.ac", "/search?keyword={q}", r"/play/|/anime/"),
    _generic_site("animeworldonl", "Anime World India", "https://animeworld.onl", "/?s={q}", r"/series/|/anime/"),
    _generic_site("animefenix", "AnimeFenix", "https://animefenix2.tv", "/?s={q}", r"/anime/"),
    _generic_site("animevsub", "AnimeVSub", "https://animevsub.tv", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("animeid", "AnimeID", "https://animeid.to", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("animehub", "AnimeHub", "https://animehub.to", "/?s={q}", r"/anime/"),
    _generic_site("animefreak", "AnimeFreak", "https://animefreak.tv", "/?s={q}", r"/anime/"),
    _generic_site("animedao", "AnimeDao", "https://animedao.to", "/?s={q}", r"/anime/"),
    _generic_site("anilinkz", "AniLinkz", "https://anilinkz.to", "/?s={q}", r"/anime/"),
    _generic_site("animeout", "AnimeOut", "https://animeout.xyz", "/?s={q}", r"/anime/"),
    _generic_site("animekage", "AnimeKage", "https://animekage.com", "/?s={q}", r"/anime/"),
    _generic_site("animefan", "AnimeFan", "https://animefan.tv", "/?s={q}", r"/anime/"),
    _generic_site("animecix", "AnimeCix", "https://animecix.net", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("animesonline", "AnimesOnline", "https://animesonline.cc", "/?s={q}", r"/anime/"),
    _generic_site("animefire", "AnimeFire", "https://animefire.tv", "/?s={q}", r"/anime/"),
    _generic_site("animesdrive", "AnimesDrive", "https://animesdrive.com", "/?s={q}", r"/anime/"),
    _generic_site("animesup", "AnimesUp", "https://animesup.net", "/?s={q}", r"/anime/"),
    _generic_site("animeszone", "AnimesZone", "https://animeszone.net", "/?s={q}", r"/anime/"),
    _generic_site("animeonline", "AnimeOnline", "https://animeonline.cc", "/?s={q}", r"/anime/"),
    _generic_site("animeunity", "AnimeUnity", "https://animeunity.so", "/?s={q}", r"/anime/"),
    _generic_site("animeflvio", "AnimeFLV.io", "https://animeflv.io", "/?q={q}", r"/anime/"),
    _generic_site("animeflv", "AnimeFLV", "https://www3.animeflv.net", "/browse?q={q}", r"/anime/"),
    _generic_site("animeyt", "AnimeYT", "https://animeyt.com", "/?s={q}", r"/anime/"),
    _generic_site("animeultima", "AnimeUltima", "https://animeultima.to", "/?s={q}", r"/anime/"),
    _generic_site("animeland", "AnimeLand", "https://animeland.us", "/?s={q}", r"/anime/"),
    _generic_site("masteranime", "MasterAnime", "https://masteranime.vip", "/?s={q}", r"/anime/"),
    _generic_site("aniworld", "AniWorld", "https://aniworld.to", "/search?q={q}", r"/anime/|/stream/"),
    _generic_site("9animetv", "9AnimeTV", "https://9animetv.to", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("anitaku_to", "AniTaku.to", "https://anitaku.to", "/?s={q}", r"/anime/|/category/"),
    _generic_site("animefox", "AnimeFox", "https://animefox.to", "/?s={q}", r"/anime/|/watch/|/category/"),
    _generic_site("animetv", "AnimeTV", "https://animetv.to", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("watchanime_to", "WatchAnime.to", "https://watchanime.to", "/?s={q}", r"/anime/|/watch/|/category/"),
    _generic_site("samehadaku", "Samehadaku", "https://samehadaku.to", "/?s={q}", r"/anime/|/episodes?/|/category/"),
    _generic_site("oploverz", "Oploverz", "https://oploverz.in", "/?s={q}", r"/anime/|/episodes?/|/category/"),
    _generic_site("animego", "AnimeGo", "https://animego.org", "/search?q={q}", r"/anime/"),
    _generic_site("voiranime", "VoirAnime", "https://voiranime.to", "/?s={q}", r"/anime/"),
    _generic_site("gogoanime3", "GogoAnime3", "https://gogoanime3.co", "/?s={q}", r"/anime/|/category/"),
    _generic_site("gogomeuk", "Gogoanime.me.uk", "https://gogoanime.me.uk", "/?s={q}", r"/anime/|/watch/"),
    Site(key="hianime", name="HiAnime", prefix="hianime",
         domains=("hianime.at", "hianime.bz", "hianime.nz", "hianime.pe", "hianime.do",
                  "hianime.sx", "hianime.to", "aniwatchtv.to"),
         search=_hianime_search, series=_hianime_series, sources=_hianime_sources),
    _generic_site("aniwave", "AniWave", "https://aniwave.to", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("aniwavenl", "AniWave.nl", "https://aniwave.nl", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("kaido", "Kaido", "https://kaido.to", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("miruro", "Miruro", "https://miruro.to", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("mirurotv", "Miruro.tv", "https://www.miruro.tv", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("animesuge", "AnimeSuge", "https://animesuge.to", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("animesugecz", "AnimeSuge.cz", "https://animesuge.cz", "/filter?keyword={q}", r"/anime/|/watch/"),
    _generic_site("anikototv", "Anikoto.tv", "https://anikototv.bz", "/filter?keyword={q}", r"/anime/|/watch/"),
    Site(key="animesalt", name="AnimeSalt", prefix="animesalt", adult=False,
         domains=("animesalt.to",), search=_salt_search, series=_salt_series,
         sources=lambda ep, h="": _salt_sources(ep, h)),
    _generic_site("animekai", "AnimeKai", "https://animekai.to", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("animeowl", "AnimeOwl", "https://animeowl.to", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("animixplay", "AniMixPlay", "https://animixplay.to", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("animez", "AnimeZ", "https://animez.to", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("animesaturn_tv", "AnimeSaturn.tv", "https://animesaturn.tv", "/?s={q}", r"/anime/"),
    _generic_site("watchanime", "WatchAnime", "https://watchanime.dev", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("gotaku", "Gotaku", "https://gotaku.to", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("enma", "Enma", "https://enma.lol", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("anipm", "Ani.pm", "https://ani.pm", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("anidap", "AniDap", "https://anidap.lol", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("jjba", "JJBA", "https://jjba.lol", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("aniclover", "AniClover", "https://aniclover.cc", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("animeflv_net", "AnimeFLV.net", "https://animeflv.net", "/browse?q={q}", r"/anime/"),
    _generic_site("jkanime", "JKAnime.net", "https://jkanime.net", "/buscar/{q}", r"/anime/"),
    _generic_site("animefenix2", "AnimeFenix2", "https://animefenix2.tv", "/?s={q}", r"/anime/"),
    _generic_site("animesonlinebr", "AnimesOnlineBR", "https://animesonlinebr.com.br", "/?s={q}", r"/anime/"),
    _generic_site("animeyume", "AnimeYume", "https://animeyume.com", "/?s={q}", r"/anime/"),
    _generic_site("animekage2", "AnimeKage2", "https://animekage.com", "/?s={q}", r"/anime/"),
    # Additional real hentai tubes
    _generic_site("htv", "Hentai.tv", "https://hentai.tv", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hentaiok", "HentaiOk", "https://hentaiok.com", "/?s={q}", r"/[a-z0-9-]+$", adult=True),
    _generic_site("hplay", "HentaiPlay", "https://hentaiplay.net", "/?s={q}", r"/hentai/", adult=True),
    _generic_site("h4you", "Hentai4You", "https://hentai4you.org", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hshare", "HentaiShare", "https://hentaishare.com", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hplus", "HentaiPlus", "https://hentaiplus.com", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hx", "HentaiX", "https://hentaix.com", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hsub", "HentaiSub", "https://hentaisub.com", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hon", "HentaiOn", "https://hentaion.com", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hfreak", "HentaiFreak", "https://hentaifreak.org", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hvn", "HentaiVN", "https://hentaivn.tv", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("ohentai", "Ohentai", "https://ohentai.org", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hhaven_to", "HentaiHaven.to", "https://hentaihaven.to", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hpulse_net", "HentaiPulse.net", "https://hentaipulse.net", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hworld_com", "HentaiWorld.com", "https://hentaiworld.com", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hrose_net", "HentaiRose.net", "https://hentairose.com", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hstream_tv", "HStream.tv", "https://hstream.tv", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("whentai", "WatchHentai", "https://watchhentai.net", "/?s={q}", r"/hentai/|/video/|/watch/|/anime/", adult=True),
    _generic_site("whentai2", "WatchHentai.com", "https://watchhentai.com", "/?s={q}", r"/hentai/|/video/|/watch/|/anime/", adult=True),
    _generic_site("hzilla", "HentaiZilla", "https://hentaizilla.com", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("aniwatch", "AniWatch", "https://aniwatch.to", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("9animehd", "9AnimeHD", "https://9animehd.to", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("gogoanimehd", "GogoAnimeHD", "https://gogoanimehd.to", "/search.html?keyword={q}", r"/category/|/watch/"),
    _generic_site("anitaku", "Anitaku", "https://anitaku.to", "/search.html?keyword={q}", r"/category/|/watch/"),
    # Verified additions: anime
    _generic_site("reanimese", "ReAnime.se", "https://reanime.se", "/?s={q}", r"/anime/"),
    _generic_site("anitakuio", "AniTaku.io", "https://anitaku.io", "/browse?keyword={q}", r"/category/|/anime/"),
    _generic_site("anikototvcom", "Anikoto.tv", "https://anikototv.com", "/filter?keyword={q}", r"/watch/|/anime/"),
    _mk("kaizoku", "AnimeKaizoku", False, _kaizoku_search, _kaizoku_series, domains=("animekaizoku.xyz",)),
    # Verified additions: hentai
    _generic_site("animeidh", "AnimeID Hentai", "https://animeidhentai.com", "/?s={q}", r"episode-\d+/?$", adult=True),
    _generic_site("hanimered", "Hanime.red", "https://hanime.red", "/browse?q={q}", r"episode-\d+/?$", adult=True),
    _generic_site("hcab", "HentaiCab", "https://hentaicab.com", "/catalogue?q={q}", r"/catalogue/[^/]+/?$", adult=True),
    _generic_site("hht", "Hentai.ht", "https://hentai.ht", "/catalog?q={q}", r"/title/\d+/", adult=True),
    _generic_site("zhentube", "ZhenTube", "https://zhentube.com", "/?s={q}", r"episode-\d+/?$", adult=True),
    _generic_site("hcheeks", "HentaiCheeks", "https://hentaicheeks.com", "/?s={q}", r"/watch/", adult=True),
    _generic_site("hfoxtv", "HentaiFox.tv", "https://hentaifox.tv", "/?s={q}", r"/video/", adult=True),
    _generic_site("hhavenco", "HentaiHaven.co", "https://hentaihaven.co", "/?s={q}", r"/watch/", adult=True),
    _generic_site("hking", "HentaiKing", "https://hentaiking.com", "/?s={q}", r"/hentai/", adult=True),
    _generic_site("henvids", "HenVids", "https://henvids.com", "/search?q={q}", r"/hentai/|/video/|/watch/", adult=True),
    _generic_site("hmvmania", "HMV Mania", "https://hmvmania.com", "/?s={q}", r"/video/", adult=True),
    _generic_site("hcloud", "HentaiCloud", "https://www.hentaicloud.com", "/?s={q}", r"/video/|/watch/", adult=True),
]}


def all_sites(adult: bool = True) -> list[Site]:
    return [s for s in SITES.values() if adult or not s.adult]


SEARCH_LANES = 6  # concurrent site searches (keeps the 512 MB Render host safe)
HEALTH_COOLDOWN = 1800  # seconds a site that failed is skipped before trying again
_fails: dict[str, int] = {}
_down_at: dict[str, float] = {}


def mark_good(key: str) -> None:
    _fails.pop(key, None)
    _down_at.pop(key, None)


def mark_bad(key: str) -> None:
    _fails[key] = _fails.get(key, 0) + 1
    _down_at[key] = time.time()


_latency: dict[str, float] = {}


def latency_ms(key: str):
    """How fast this site answered recently, in milliseconds (None if never tried)."""
    value = _latency.get(key)
    return round(value * 1000) if value is not None else None


def _note_latency(key: str, seconds: float) -> None:
    seconds = min(max(seconds, 0.0), 30.0)
    prev = _latency.get(key)
    _latency[key] = seconds if prev is None else 0.65 * prev + 0.35 * seconds


def is_down(key: str) -> bool:
    return _fails.get(key, 0) >= 2 and time.time() - _down_at.get(key, 0) < HEALTH_COOLDOWN


def health_state(key: str) -> str:
    """One site's current health: good | shaky (failed once recently) | down (cooling down)."""
    if is_down(key):
        return "down"
    return "shaky" if _fails.get(key, 0) >= 1 else "good"


_HEALTH_RANK = {"good": 0, "shaky": 1, "down": 2}
_HEALTH_DOT = {"good": "✅", "shaky": "🟡", "down": "🔴"}


def health_rank(key: str) -> int:
    """Sort rank for pickers: good sites first, then shaky, then down."""
    return _HEALTH_RANK[health_state(key)]


def health_dot(key: str) -> str:
    return _HEALTH_DOT[health_state(key)]


def health_counts() -> tuple[int, int, int]:
    """(good, shaky, down) site counts for health displays."""
    good = shaky = down = 0
    for key in SITES:
        state = health_state(key)
        if state == "down":
            down += 1
        elif state == "shaky":
            shaky += 1
        else:
            good += 1
    return good, shaky, down


def health_summary() -> tuple[int, int]:
    """(healthy, down) counts for the source health page."""
    total = len(SITES)
    down = sum(1 for k in SITES if is_down(k))
    return total - down, down


def export_health() -> dict[str, dict]:
    """Serializable health state for the database (survives restarts)."""
    return {k: {"fails": _fails[k], "at": _down_at.get(k, 0)} for k in _fails if k in SITES}


def import_health(data: dict | None) -> None:
    """Restore health state saved by a previous process."""
    if not isinstance(data, dict):
        return
    now = time.time()
    for key, info in data.items():
        if key not in SITES or not isinstance(info, dict):
            continue
        try:
            fails = int(info.get("fails") or 0)
            at = float(info.get("at") or 0)
        except (TypeError, ValueError):
            continue
        if fails > 0 and now - at < HEALTH_COOLDOWN:
            _fails[key] = fails
            _down_at[key] = at


def _search_and_mark(site: Site, query: str) -> list[dict[str, Any]]:
    """Run one adapter search in a worker thread and score its health.

    A site that crashes or never answers earns a strike. A site that
    answered (at least one successful fetch) but simply has no match for
    this query does not: exiling healthy sites after a couple of obscure
    searches was losing real results. Adapters that fetch nothing at all
    (e.g. in tests) keep the legacy empty-means-strike behaviour."""
    snap = _fetch_snapshot()
    t0 = time.monotonic()
    try:
        rows = site.search(query)
    except Exception as exc:
        _note_latency(site.key, time.monotonic() - t0)
        log.debug("search %s crashed: %r", site.key, exc)
        mark_bad(site.key)
        return []
    _note_latency(site.key, time.monotonic() - t0)
    if rows:
        mark_good(site.key)
    else:
        ok_delta, _fail_delta = _fetch_delta(snap)
        if ok_delta <= 0:
            mark_bad(site.key)
    return rows or []


async def search_site(key: str, query: str) -> list[dict[str, Any]]:
    """Search a single configured site by key."""
    site = SITES.get(key)
    if site is None:
        return []
    try:
        rows = await asyncio.wait_for(asyncio.to_thread(_search_and_mark, site, query), timeout=15.0)
    except Exception:
        return []
    out, seen = [], set()
    for item in rows or []:
        if not isinstance(item, dict):
            continue
        title = _clean(item.get("title"))
        if not title:
            continue
        source = str(item.get("source") or site.name)
        k = (title.lower(), source)
        if k in seen:
            continue
        seen.add(k)
        out.append({**item, "title": title, "source": source,
                    "cover": str(item.get("cover") or "")})
    return out[:40]


PRIORITY = ["9anime", "nosub", "aheaven", "aniwavecx", "justanime", "anikage", "animex",
            "anidream", "animetake", "aniv", "anikototv", "animesalt", "animesugecz", "hianimero", "hanime"]


async def search_all(query: str, adult: bool = False, progress=None,
                     deadline: float = 12.0, on_found=None, keys=None) -> list[dict[str, Any]]:
    """Search every configured site in parallel and return partial results in time.

    Sites that failed twice recently are skipped for a while (health cooldown).
    Each site has its own timeout and the whole search has a deadline, so slow or
    dead sites never block the results that are already available. When `keys`
    is given, only those sites are searched (the user's picked sources).
    """
    sites = all_sites(adult=adult)
    if keys:
        wanted = set(keys)
        sites = [s for s in sites if s.key in wanted]
        if not sites:
            return []
    active = [s for s in sites if not is_down(s.key)] or sites
    active.sort(key=lambda s: (_latency.get(s.key, 3.0),
                               PRIORITY.index(s.key) if s.key in PRIORITY else len(PRIORITY)))
    gate = asyncio.Semaphore(SEARCH_LANES)
    out, seen = [], set()
    done = 0

    async def one(site: Site):
        nonlocal done
        async with gate:
            try:
                rows = await asyncio.wait_for(asyncio.to_thread(_search_and_mark, site, query), timeout=8.0)
            except Exception:
                rows = []
            done += 1
            if progress:
                try:
                    res = progress(done, len(active))
                    if asyncio.iscoroutine(res):
                        await res
                except Exception:
                    pass
            return rows

    tasks = [asyncio.create_task(one(s)) for s in active]
    loop = asyncio.get_running_loop()
    end_at = loop.time() + deadline
    try:
        pending = set(tasks)
        while pending:
            left = end_at - loop.time()
            if left <= 0:
                break
            finished, pending = await asyncio.wait(pending, timeout=left,
                                                   return_when=asyncio.FIRST_COMPLETED)
            if not finished:
                break
            for task in finished:
                try:
                    rows = task.result()
                except Exception:
                    continue
                fresh = []
                for item in rows or []:
                    if not isinstance(item, dict):
                        continue
                    title = _clean(item.get("title"))
                    if not title:
                        continue
                    source = str(item.get("source") or "")
                    key = (title.lower(), source)
                    if key in seen:
                        continue
                    seen.add(key)
                    clean_item = {**item, "title": title, "source": source}
                    out.append(clean_item)
                    fresh.append(clean_item)
                if fresh and on_found:
                    try:
                        res = on_found(fresh, len(out))
                        if asyncio.iscoroutine(res):
                            await res
                    except Exception:
                        pass
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        # do not wait for slow sites: return what we already have right away
        try:
            from . import memguard
            memguard.trim()
        except Exception:
            pass
    return out[:60]


def find_site(sid: str) -> Site | None:
    prefix = sid.split(":", 1)[0]
    return SITES.get(prefix)


def site_for_url(url: str) -> Site | None:
    """The catalog site whose domain this link belongs to, if any."""
    host = _bare_host(urlsplit(url or "").hostname or "")
    if not host:
        return None
    for site in SITES.values():
        for domain in site.domains:
            domain = _bare_host(domain)
            if host == domain or host.endswith("." + domain):
                return site
    return None


def sid_for_url(url: str) -> str | None:
    """Series id for a pasted link to a known anime site (raw = the URL for
    most providers; slug-based ones get their slug). None when unknown."""
    site = site_for_url(url)
    if site is None:
        return None
    clean = (url or "").split("#", 1)[0]
    if site.key == "hanime":
        slug = clean.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
        return f"hanime:{slug}" if slug else None
    if site.key == "hianime":
        m = re.search(r"/watch/([^/?#]+)", clean)
        return f"hianime:{m.group(1)}" if m else None
    return site.sid(clean)


def _ep_sort_key(ep: dict[str, Any]) -> tuple[int, float, str]:
    num = str(ep.get("num") or "")
    return (0, float(num), "") if num.replace(".", "", 1).isdigit() else (1, 0.0, num)


def _normalise_info(info: Any) -> dict[str, Any] | None:
    """One shape for every adapter's series dict: string title, episodes
    deduped by number (or URL) and sorted numerically, junk entries out.
    Applied centrally so batch/range downloads never double-fetch repeats."""
    if not isinstance(info, dict):
        return None
    info = dict(info)
    info["title"] = _clean(info.get("title"))
    episodes = info.get("episodes")
    if isinstance(episodes, list):
        seen: set[str] = set()
        out: list[dict[str, Any]] = []
        for ep in episodes:
            if not isinstance(ep, dict):
                continue
            marker = str(ep.get("num") or "") or str(ep.get("url") or "")
            if marker in seen:
                continue
            seen.add(marker)
            out.append(ep)
        out.sort(key=_ep_sort_key)
        info["episodes"] = out
    return info


async def series_for(sid: str) -> dict[str, Any] | None:
    site = find_site(sid)
    if site is None or site.series is None:
        return None
    raw = sid.split(":", 1)[1] if ":" in sid else sid
    try:
        info = await asyncio.to_thread(site.series, raw)
    except Exception as exc:
        log.debug("series %s crashed: %r", sid, exc)
        return None
    return _normalise_info(info)


async def streams_for(sid: str, ep: str, hash_: str = "") -> list[str]:
    site = find_site(sid)
    if site is None or site.sources is None:
        return []
    info = await series_for(sid)
    episodes = [e for e in ((info or {}).get("episodes") or []) if isinstance(e, dict)]
    match = next((e for e in episodes if str(e.get("num")) == str(ep)), None)
    if not match:
        return []
    ep_url = match.get("url") or ""
    h = match.get("hash") or hash_
    try:
        found = await asyncio.to_thread(site.sources, ep_url, h)
    except Exception as exc:
        log.debug("sources %s ep %s crashed: %r", sid, ep, exc)
        return []
    out: list[str] = []
    for u in found or []:
        if isinstance(u, str) and u.strip() and u.strip() not in out:
            out.append(u.strip())
    return out
