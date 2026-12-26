"""Real per-site scrapers for the anime + hanime downloader.

Each site has its own adapter that knows how to:
  1. search(query)          -> [{id, title, url, cover, source}]
  2. series(sid)            -> {id, title, cover, episodes:[{num,title,url}]}
  3. episode_sources(...)   -> playable URLs (direct mp4/m3u8 or embed page for yt-dlp)

Only sites verified to answer (search + series + stream extraction) are listed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import quote_plus, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

log = logging.getLogger("anime.sites")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36")
BASE_HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def _get(url: str, base: str = "", timeout: int = 15, **kw) -> requests.Response | None:
    headers = {**BASE_HEADERS, **kw.pop("headers", {})}
    if base:
        headers["Referer"] = base
    try:
        return requests.get(url, headers=headers, timeout=timeout, **kw)
    except Exception as exc:
        log.debug("GET %s failed: %r", url, exc)
        return None


def _post(url: str, base: str = "", timeout: int = 15, **kw) -> requests.Response | None:
    headers = {**BASE_HEADERS, **kw.pop("headers", {})}
    if base:
        headers["Referer"] = base
    try:
        return requests.post(url, headers=headers, timeout=timeout, **kw)
    except Exception as exc:
        log.debug("POST %s failed: %r", url, exc)
        return None


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html or "", "html.parser")


def _clean(text: str) -> str:
    return " ".join((text or "").split())


def _streams_from_html(html: str, page_url: str = "") -> list[str]:
    """Find playable URLs in an episode page: mp4, m3u8, or video iframes."""
    out: list[str] = []
    for pattern in (r'https?://[^"\'<>]+?\.m3u8(?:\?[^"\'<>]*)?(?=["\'<>\s]|$)',
                    r'https?://[^"\'<>]+?\.mp4(?:\?[^"\'<>]*)?(?=["\'<>\s]|$)'):
        for found in re.findall(pattern, html):
            found = found.replace("\\/", "/").replace("\\u0026", "&").strip().rstrip(",;")
            if found in out:
                continue
            low = found.lower()
            if any(x in low for x in ("trailer", "preview", "_snapshot", "poster", "sample")):
                continue
            out.append(found)
    # data-item JSON (flowplayer sources)
    for blob in re.findall(r'data-item="([^"]+)"', html):
        try:
            import html as _html
            data = json.loads(_html.unescape(blob))
            for src in data.get("sources") or []:
                u = src.get("src")
                if u and u not in out:
                    out.append(u)
        except Exception:
            pass
    # JSON-LD VideoObject: embedUrl / contentUrl (common on WordPress tubes)
    for blob in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', html, re.S | re.I):
        for m in re.findall(r'"(?:embedUrl|contentUrl)"\s*:\s*"([^"]+)"', blob):
            u = m.replace("\\/", "/").replace("\\u0026", "&")
            if u.startswith("http") and u not in out:
                out.append(u)
    # video/source tags
    soup = _soup(html)
    for tag in soup.select("video[src], video source[src]"):
        u = tag.get("src")
        if u and u not in out:
            out.append(urljoin(page_url, u) if page_url and not u.startswith("http") else u)
    # iframes (embed players) — skip ads and social share widgets
    skip = ("googletagmanager", "doubleclick", "ads", "discord", "facebook", "magsrv",
            "twitter.com", "x.com/", "reddit.com", "t.me/", "telegram", "pinterest",
            "adtng", "exoclick", "trafficjunky", "juicyads", "popads", "propeller",
            "share", "signin", "login", "google.com", "bsky.app", "whatsapp", "linkedin",
            "vk.com", "mastodon", "greentrafsa", "widget", "ok.ru", "tumblr", "getpocket",
            "evernote", "line.me", "flipboard", "instapaper", "scoop.it", "diigo")
    for tag in soup.select("iframe[src]"):
        u = tag.get("src")
        if not u or any(x in u.lower() for x in skip):
            continue
        if u.startswith("//"):
            u = "https:" + u
        elif u.startswith("/") and page_url:
            u = urljoin(page_url, u)
        if u not in out:
            out.append(u)
    return out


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
            if item.get("aggregateRating"):
                try:
                    meta["rating"] = round(float(item["aggregateRating"].get("ratingValue")), 1)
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


@dataclass
class Site:
    key: str
    name: str
    adult: bool = False
    search: Callable[[str], list[dict[str, Any]]] = field(repr=False, default=None)
    series: Callable[[str], dict[str, Any] | None] = field(repr=False, default=None)
    sources: Callable[[str, str], list[str]] = field(repr=False, default=None)
    prefix: str = ""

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
    for a in soup.select("a[onclick*='gatea']"):
        m = re.search(r"gatea\(\s*[\"']([a-f0-9]+)[\"']", a.get("onclick") or "")
        if not m:
            continue
        hash_ = m.group(1)
        if hash_ in seen:
            continue
        seen.add(hash_)
        num_node = a.select_one(".watch2")
        label = _clean(a.get_text())
        num = _clean(num_node.get_text()) if num_node else ""
        if not num:
            m2 = re.search(r"(\d+(?:\.\d+)?)", label)
            num = m2.group(1) if m2 else str(len(episodes) + 1)
        episodes.append({"num": num, "title": f"Episode {num}",
                         "url": "https://animeheaven.me/gate.php", "hash": hash_})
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


def _ah_sources(ep_url: str, hash_: str = "") -> list[str]:
    """Resolve AnimeHeaven's gate page to real mp4 links.

    The gate page contains several decoy/fallback URLs; only URLs carrying the
    episode hash are real, and the ``&bot``/``&error`` variants are tiny or broken.
    We HEAD the candidates and return the largest real file first.
    """
    if not hash_:
        return [ep_url]
    session = requests.Session()
    session.headers.update(BASE_HEADERS)
    session.cookies.set("key", hash_, domain="animeheaven.me")
    try:
        r = session.get("https://animeheaven.me/gate.php", timeout=15,
                        headers={"Referer": "https://animeheaven.me/"})
    except Exception:
        return []
    if r.status_code != 200:
        return []
    found = []
    for url in re.findall(r"https://[a-z0-9]+\.animeheaven\.me/video\.mp4[^\"'\s<>]*", r.text):
        url = url.replace("&amp;", "&")
        if hash_ not in url:
            continue  # decoy/fallback without the episode hash
        low = url.lower()
        if "&bot" in low or "&error" in low:
            continue
        if url not in found:
            found.append(url)
    if not found:
        return []
    ranked = []
    for url in found[:5]:
        size = 0
        try:
            head = session.head(url, timeout=8, allow_redirects=True,
                                headers={"Referer": "https://animeheaven.me/gate.php"})
            size = int(head.headers.get("Content-Length") or 0)
        except Exception:
            pass
        ranked.append((size, url))
    ranked.sort(reverse=True)
    return [url for _size, url in ranked]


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
    for a in soup.select("a[onclick*='gatea']"):
        m = re.search(r"gatea\(\s*[\"']([a-f0-9]+)[\"']", a.get("onclick") or "")
        if not m:
            continue
        hash_ = m.group(1)
        if hash_ in seen:
            continue
        seen.add(hash_)
        num_node = a.select_one(".watch2")
        label = _clean(a.get_text())
        num = _clean(num_node.get_text()) if num_node else ""
        if not num:
            m2 = re.search(r"(\d+(?:\.\d+)?)", label)
            num = m2.group(1) if m2 else str(len(episodes) + 1)
        episodes.append({"num": num, "title": f"Episode {num}",
                         "url": "https://animeheaven.me/gate.php", "hash": hash_})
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


# ------------------------------------------------------------------ HAnime.tv (API)
def _hanime_search(query: str) -> list[dict[str, Any]]:
    payload = {"search_text": query, "tags": [], "tags_mode": "AND", "brands": [], "blacklist": [],
               "order_by": "created_at_unix", "ordering": "desc", "page": 0}
    r = _post("https://search.htv-services.com", base="https://hanime.tv/", json=payload,
              headers={"Origin": "https://hanime.tv", "Content-Type": "application/json"})
    if not r or r.status_code != 200:
        return []
    try:
        data = r.json()
    except ValueError:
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
        out.append({"id": f"hanime:{slug}", "title": _clean(hit.get("name") or slug),
                    "url": f"https://hanime.tv/videos/hentai/{slug}",
                    "cover": hit.get("cover_url") or hit.get("poster_url") or "", "source": "HAnime.tv"})
    return out


def _hanime_series(slug: str) -> dict[str, Any] | None:
    r = _get(f"https://hanime.tv/rapi/v7/video?id={slug}", base="https://hanime.tv/")
    data = {}
    if r and r.status_code == 200:
        try:
            data = r.json()
        except ValueError:
            data = {}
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
def _generic_search(base: str, name: str, prefix: str, search_path: str,
                    link_regex: str, query: str) -> list[dict[str, Any]]:
    """Search a site with its own search URL; parse result cards generically."""
    base = base.rstrip("/")
    if "{q}" in search_path:
        url = base + search_path.format(q=quote_plus(query))
    else:
        url = base + search_path
        params = {"q": query} if "=" not in search_path else None
    try:
        r = _get(url, base=base + "/", params=params if "{q}" not in search_path and "=" not in search_path else None)
    except Exception:
        r = None
    if not r or r.status_code != 200:
        return []
    soup = _soup(r.text)
    out, seen = [], set()
    rx = re.compile(link_regex, re.I)
    generic = {"play", "watch", "watch now", "watch online", "details", "more info", "more",
               "anime", "anime list", "anime lists", "anime series", "series", "sections",
               "new hentai", "this season", "upcoming season", "anime movies", "random pick",
               "surprise me", "home", "login", "register", "trending", "popular", "latest",
               "sub", "dub", "tv", "movie", "ova", "ona", "special", "episodes", "browse",
               "top airing", "trending anime", "new releases", "new release", "english subbed",
               "uncensored", "categories", "search", "most popular", "latest episodes",
               "videos", "watchlist", "doujinshi", "new", "newest", "all", "list",
               "recently added", "recently updated", "top rated", "favorites", "history"}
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
    # Only links belonging to THIS series count: compare against the page slug
    # so sidebar/related episodes from other anime are never listed.
    page_parts = [part for part in urlsplit(url).path.split("/") if part]
    slug = ""
    for part in reversed(page_parts):
        if not re.fullmatch(r"(?:ep|episode)[-_]?\d+", part, re.I) and not re.fullmatch(r"\d+", part):
            slug = part.lower()
            break
    slug_stem = re.split(r"-(?:\d+[a-z0-9]{3,6}|\d{3,})$", slug)[0] if slug else ""
    episodes, seen = [], set()
    share_domains = ("facebook.com", "twitter.com", "x.com/", "reddit.com", "t.me/", "pinterest.",
                     "google.com", "signin", "login", "whatsapp", "linkedin", "vk.com",
                     "bsky.app", "mastodon", "ok.ru", "connect.ok.ru")
    for a in soup.select("a[href]"):
        href = a.get("href") or ""
        if any(x in href.lower() for x in share_domains):
            continue
        if not re.search(r"(episode[-_/]?\d+|/ep-?\d+|\?ep=\d+|/watch/|/episode/|/ep/\d+|/ep/\d+|/e/\d+)", href, re.I):
            continue
        full = urljoin(base + "/", href)
        if full in seen or full.rstrip("/") == url.rstrip("/"):
            continue
        low = full.lower()
        if slug and slug not in low and (not slug_stem or slug_stem not in low):
            continue  # belongs to another anime (sidebar/recommendation)
        seen.add(full)
        label = _clean(a.get("title") or a.get_text())
        m = re.search(r"(?:episode|ep)[-_/ ]?(\d+)", full, re.I) or re.search(r"(\d+(?:\.\d+)?)", label)
        num = m.group(1) if m else str(len(episodes) + 1)
        episodes.append({"num": num, "title": f"Episode {num}" if num else (label[:80] or "Episode"), "url": full})
    episodes.sort(key=lambda e: float(e["num"]) if str(e["num"]).replace(".", "", 1).isdigit() else 0)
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
    return found or [ep_url]


def _generic_site(key: str, name: str, base: str, search_path: str = "/?s=",
                  link_regex: str = r"/anime/|/watch/|/series/", adult: bool = False) -> Site:
    return Site(
        key=key, name=name, adult=adult, prefix=key,
        search=lambda q, b=base, n=name, k=key, sp=search_path, lr=link_regex: _generic_search(b, n, k, sp, lr, q),
        series=lambda url, b=base, k=key: _generic_series(b, k, url),
        sources=lambda ep, h="": _generic_sources(ep),
    )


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
def _mk(key, name, adult, search, series, sources=None, prefix=""):
    def _src(ep_url: str, hash_: str = "") -> list[str]:
        if key == "aheaven":
            return _ah_sources(ep_url, hash_)
        if key == "hocean":
            return _hocean_sources(ep_url)
        if key == "hstream2":
            return _hstream_sources(ep_url)
        if key == "hyes":
            return _hyes_sources(ep_url)
        r = _get(ep_url)
        if not r or r.status_code != 200:
            return [ep_url]
        return _streams_from_html(r.text, ep_url) or [ep_url]

    return Site(key=key, name=name, adult=adult, search=search, series=series, sources=_src,
                prefix=prefix or key)


def _wp_site(key: str, name: str, base: str, adult: bool = False) -> Site:
    return Site(
        key=key, name=name, adult=adult, prefix=key,
        search=lambda q, b=base, n=name, k=key: _wp_anime_search(b, n, k, q),
        series=lambda url, b=base, k=key: _wp_anime_series(b, k, url),
        sources=lambda ep, h="", k=key: _wp_anime_sources(k, ep),
    )


SITES: dict[str, Site] = {s.key: s for s in [
    # SFW anime
    _wp_site("9anime", "9anime", "https://9anime.org.lv"),
    _wp_site("nosub", "AnimeNoSub", "https://animenosub.to"),
    _mk("aheaven", "AnimeHeaven", False, _ah_search, _ah_series),
    _mk("hanime", "HAnime.tv", True, _hanime_search, _hanime_series),
    # Hanime / 18+ video tubes (verified)
    _mk("hcity", "HentaiCity", True, _hcity_search, _hcity_series),
    _mk("hgasm", "HentaiGasm", True, _hgasm_search, _hgasm_series),
    _mk("hbros", "HentaiBros", True, _hbros_search, _hbros_series),
    _mk("hhaven", "HentaiHaven", True, _hhaven_search, _hhaven_series),
    _mk("hpros", "HentaiPros", True, _hpros_search, _hpros_series),
    _mk("hsh", "Hentai.sh", True, _hsh_search, _hsh_series),
    _mk("hworld", "HentaiWorld", True, _hworld_search, _hworld_series),
    _mk("mhmovie", "MyHentaiMovie", True, _mhmovie_search, _mhmovie_series),
    _mk("hocean", "HentaiOcean", True, _hocean_search, _hocean_series),
    _mk("hyes", "HentaiYes", True, _hyes_search, _hyes_series),
    _mk("hstream2", "HentaiStream", True, _hstream_search, _hstream_series),
    _mk("hmama", "HentaiMama", True, _hmama_search, _hmama_series),
    _mk("h4free", "Hentai4Free", True, _hentai4free_search, _hentai4free_series),
    _mk("hverse", "Hentaverse", True, _hentaverse_search, _hentaverse_series),
    _mk("hmamatv", "HentaiMama.tv", True, _hmamatv_search, _hmamatv_series),
    _mk("hgasm2", "HentaiGasm.tv", True, _hgasm2_search, _hgasm2_series),
    _mk("oppai", "Oppai.stream", True, _oppai_search, _oppai_series),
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
    _generic_site("animekisa", "AnimeKisa", "https://animekisa.tv", "/?s={q}", r"/anime/"),
    _generic_site("animeout", "AnimeOut", "https://animeout.xyz", "/?s={q}", r"/anime/"),
    _generic_site("animekage", "AnimeKage", "https://animekage.com", "/?s={q}", r"/anime/"),
    _generic_site("animefan", "AnimeFan", "https://animefan.tv", "/?s={q}", r"/anime/"),
    _generic_site("animecix", "AnimeCix", "https://animecix.net", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("animesonline", "AnimesOnline", "https://animesonline.cc", "/?s={q}", r"/anime/"),
    _generic_site("animefire", "AnimeFire", "https://animefire.tv", "/?s={q}", r"/anime/"),
    _generic_site("animesdrive", "AnimesDrive", "https://animesdrive.com", "/?s={q}", r"/anime/"),
    _generic_site("animesup", "AnimesUp", "https://animesup.net", "/?s={q}", r"/anime/"),
    _generic_site("animeplay", "AnimePlay", "https://animeplay.cc", "/?s={q}", r"/anime/"),
    _generic_site("animeszone", "AnimesZone", "https://animeszone.net", "/?s={q}", r"/anime/"),
    _generic_site("animeonline", "AnimeOnline", "https://animeonline.cc", "/?s={q}", r"/anime/"),
    _generic_site("animehd", "AnimeHD", "https://animehd.cc", "/?s={q}", r"/anime/"),
    _generic_site("animeunity", "AnimeUnity", "https://animeunity.so", "/?s={q}", r"/anime/"),
    _generic_site("animeco", "AnimeCo", "https://animeco.io", "/?s={q}", r"/anime/"),
    _generic_site("animeflvio", "AnimeFLV.io", "https://animeflv.io", "/?q={q}", r"/anime/"),
    _generic_site("animeflv", "AnimeFLV", "https://www3.animeflv.net", "/browse?q={q}", r"/anime/"),
    _generic_site("animeyt", "AnimeYT", "https://animeyt.com", "/?s={q}", r"/anime/"),
    _generic_site("animeblix", "AnimeBlix", "https://animeblix.com", "/?s={q}", r"/anime/"),
    _generic_site("animeultima", "AnimeUltima", "https://animeultima.su", "/?s={q}", r"/anime/"),
    _generic_site("animeland", "AnimeLand", "https://animeland.us", "/?s={q}", r"/anime/"),
    _generic_site("dubbedanime", "DubbedAnime", "https://dubbedanime.biz", "/?s={q}", r"/anime/"),
    _generic_site("masteranime", "MasterAnime", "https://masteranime.vip", "/?s={q}", r"/anime/"),
    _generic_site("animeonline_ninja", "VER Anime", "https://animeonline.ninja", "/?s={q}", r"/anime/"),
    _generic_site("aniworld", "AniWorld", "https://aniworld.to", "/search?q={q}", r"/anime/|/stream/"),
    _generic_site("9animetv", "9AnimeTV", "https://9animetv.to", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("aniwatchtv", "AniWatchTV", "https://aniwatchtv.to", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("anitaku_to", "AniTaku.to", "https://anitaku.to", "/?s={q}", r"/anime/|/category/"),
    _generic_site("animego", "AnimeGo", "https://animego.org", "/search?q={q}", r"/anime/"),
    _generic_site("voiranime", "VoirAnime", "https://voiranime.to", "/?s={q}", r"/anime/"),
    _generic_site("voiranime_com", "VoirAnime.com", "https://voiranime.com", "/?s={q}", r"/anime/"),
    _generic_site("animesama", "Anime-Sama", "https://anime-sama.fr", "/catalogue/?search={q}", r"/catalogue/"),
    _generic_site("gogoanime3", "GogoAnime3", "https://gogoanime3.co", "/?s={q}", r"/anime/|/category/"),
    _generic_site("gogomeuk", "Gogoanime.me.uk", "https://gogoanime.me.uk", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("hianime", "HiAnime", "https://hianime.to", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("aniwave", "AniWave", "https://aniwave.to", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("aniwavenl", "AniWave.nl", "https://aniwave.nl", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("kaido", "Kaido", "https://kaido.to", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("miruro", "Miruro", "https://miruro.to", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("mirurotv", "Miruro.tv", "https://www.miruro.tv", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("animesuge", "AnimeSuge", "https://animesuge.to", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("animesugecz", "AnimeSuge.cz", "https://animesuge.cz", "/filter?keyword={q}", r"/anime/|/watch/"),
    _generic_site("anikototv", "Anikoto.tv", "https://anikototv.bz", "/filter?keyword={q}", r"/anime/|/watch/"),
    _generic_site("animekai", "AnimeKai", "https://animekai.to", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("animeowl", "AnimeOwl", "https://animeowl.to", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("animixplay", "AniMixPlay", "https://animixplay.to", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("animez", "AnimeZ", "https://animez.to", "/?s={q}", r"/anime/|/watch/"),
    _generic_site("animefenix_tv", "AnimeFenix.tv", "https://animefenix.tv", "/?s={q}", r"/anime/"),
    _generic_site("animesaturn_tv", "AnimeSaturn.tv", "https://animesaturn.tv", "/?s={q}", r"/anime/"),
    _generic_site("watchanime", "WatchAnime", "https://watchanime.dev", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("gotaku", "Gotaku", "https://gotaku.to", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("enma", "Enma", "https://enma.lol", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("anipm", "Ani.pm", "https://ani.pm", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("anidap", "AniDap", "https://anidap.lol", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("jjba", "JJBA", "https://jjba.lol", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("aniclover", "AniClover", "https://aniclover.cc", "/?q={q}", r"/anime/|/watch/"),
    _generic_site("animesama_fr", "AnimeSama.fr", "https://anime-sama.fr", "/catalogue/?search={q}", r"/catalogue/"),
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
    _generic_site("hmoon", "HentaiMoon", "https://hentaimoon.net", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("htime", "HentaiTime", "https://hentaitime.com", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("h4you", "Hentai4You", "https://hentai4you.com", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("h720", "Hentai720", "https://hentai720.com", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hshare", "HentaiShare", "https://hentaishare.com", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hplus", "HentaiPlus", "https://hentaiplus.com", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hx", "HentaiX", "https://hentaix.com", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("h3d", "Hentai3D", "https://hentai3d.com", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hsub", "HentaiSub", "https://hentaisub.com", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hod", "HentaiOD", "https://hentaiod.com", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hon", "HentaiOn", "https://hentaion.com", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hid", "HentaiID", "https://www.hentaiid.tv", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hfreak", "HentaiFreak", "https://hentaifreak.org", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hvn", "HentaiVN", "https://hentaivn.tv", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("ohentai", "Ohentai", "https://ohentai.org", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hhaven_to", "HentaiHaven.to", "https://hentaihaven.to", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hmama_net", "HentaiMama.net", "https://hentaimama.net", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hpulse_net", "HentaiPulse.net", "https://hentaipulse.net", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hworld_com", "HentaiWorld.com", "https://hentaiworld.com", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hrose_net", "HentaiRose.net", "https://hentairose.net", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hstream_tv", "HStream.tv", "https://hstream.tv", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    _generic_site("hzilla", "HentaiZilla", "https://hentaizilla.com", "/?s={q}", r"/video|/watch|/hentai/", adult=True),
    # Newly verified sources
    _generic_site("reanimese", "ReAnime.se", "https://reanime.se", "/?s={q}", r"/anime/"),
    _generic_site("anitakuio", "AniTaku.io", "https://anitaku.io", "/browse?keyword={q}", r"/category/|/anime/"),
    # Verified hentai sources from the requested list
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
    _generic_site("anikototvcom", "Anikoto.tv", "https://anikototv.com", "/filter?keyword={q}", r"/watch/|/anime/"),
    _generic_site("hcloud", "HentaiCloud", "https://www.hentaicloud.com", "/?s={q}", r"/video/|/watch/", adult=True),
]}


def all_sites(adult: bool = True) -> list[Site]:
    return [s for s in SITES.values() if adult or not s.adult]


SEARCH_LANES = 12  # concurrent site searches (keeps the 512 MB Render host safe)
HEALTH_COOLDOWN = 1800  # seconds a site that failed is skipped before trying again
_fails: dict[str, int] = {}
_down_at: dict[str, float] = {}


def mark_good(key: str) -> None:
    _fails.pop(key, None)
    _down_at.pop(key, None)


def mark_bad(key: str) -> None:
    _fails[key] = _fails.get(key, 0) + 1
    _down_at[key] = time.time()


def is_down(key: str) -> bool:
    return _fails.get(key, 0) >= 2 and time.time() - _down_at.get(key, 0) < HEALTH_COOLDOWN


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


async def search_site(key: str, query: str) -> list[dict[str, Any]]:
    """Search a single configured site by key."""
    site = SITES.get(key)
    if site is None:
        return []
    try:
        rows = await asyncio.wait_for(asyncio.to_thread(site.search, query), timeout=15.0)
    except Exception:
        mark_bad(key)
        return []
    if rows:
        mark_good(key)
    else:
        mark_bad(key)
    out, seen = [], set()
    for item in rows or []:
        k = (item["title"].lower(), item.get("source", ""))
        if k in seen:
            continue
        seen.add(k)
        out.append(item)
    return out[:40]


PRIORITY = ["9anime", "nosub", "aheaven", "aniwavecx", "justanime", "anikage", "animex",
            "anidream", "animetake", "aniv", "anikototv", "animesugecz", "hianimero", "hanime"]


async def search_all(query: str, adult: bool = False, progress=None,
                     deadline: float = 12.0, on_found=None, force: bool = False) -> list[dict[str, Any]]:
    """Search every configured site in parallel and return partial results in time.

    Sites that failed twice recently are skipped for a while (health cooldown),
    unless ``force`` is set. Each site has its own timeout and the whole search
    has a deadline, so slow or dead sites never block results that are available.
    """
    sites = all_sites(adult=adult)
    active = sites if force else ([s for s in sites if not is_down(s.key)] or sites)
    active.sort(key=lambda s: PRIORITY.index(s.key) if s.key in PRIORITY else len(PRIORITY))
    gate = asyncio.Semaphore(SEARCH_LANES)
    out, seen = [], set()
    done = 0

    async def one(site: Site):
        nonlocal done
        async with gate:
            try:
                rows = await asyncio.wait_for(asyncio.to_thread(site.search, query), timeout=8.0)
            except Exception:
                mark_bad(site.key)
                rows = []
            else:
                if rows:
                    mark_good(site.key)
                else:
                    mark_bad(site.key)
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
                    key = (item["title"].lower(), item["source"])
                    if key in seen:
                        continue
                    seen.add(key)
                    out.append(item)
                    fresh.append(item)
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


async def series_for(sid: str) -> dict[str, Any] | None:
    site = find_site(sid)
    if site is None:
        return None
    raw = sid.split(":", 1)[1]
    return await asyncio.to_thread(site.series, raw)


async def streams_for(sid: str, ep: str, hash_: str = "") -> list[str]:
    site = find_site(sid)
    if site is None:
        return []
    info = await series_for(sid)
    match = next((e for e in (info or {}).get("episodes", []) if str(e.get("num")) == str(ep)), None)
    if not match:
        return []
    ep_url = match.get("url") or ""
    h = match.get("hash") or hash_
    return await asyncio.to_thread(site.sources, ep_url, h)
