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
    # video/source tags
    soup = _soup(html)
    for tag in soup.select("video[src], video source[src]"):
        u = tag.get("src")
        if u and u not in out:
            out.append(urljoin(page_url, u) if page_url and not u.startswith("http") else u)
    # iframes (embed players) — skip ads
    for tag in soup.select("iframe[src]"):
        u = tag.get("src")
        if not u or any(x in u.lower() for x in ("googletagmanager", "doubleclick", "ads", "discord", "facebook", "magsrv")):
            continue
        if u.startswith("//"):
            u = "https:" + u
        elif u.startswith("/") and page_url:
            u = urljoin(page_url, u)
        if u not in out:
            out.append(u)
    return out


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
    return {"id": f"{prefix}:{url}", "title": title, "cover": cover, "episodes": episodes}


def _wp_anime_sources(prefix: str, ep_url: str) -> list[str]:
    r = _get(ep_url)
    if not r or r.status_code != 200:
        return []
    found = _streams_from_html(r.text, ep_url)
    return found or [ep_url]


# ------------------------------------------------------------------ AnimeHeaven (cookie gate → direct mp4)
def _ah_search(query: str) -> list[dict[str, Any]]:
    r = _get("https://animeheaven.me/", base="https://animeheaven.me/", params={"s": query})
    if not r or r.status_code != 200:
        return []
    soup = _soup(r.text)
    out, seen = [], set()
    for a in soup.select("a[href*='anime.php']"):
        href = urljoin("https://animeheaven.me/", a["href"])
        if href in seen:
            continue
        seen.add(href)
        title = _clean(a.get("title") or a.get_text())
        if not title:
            img = a.select_one("img[alt]")
            title = _clean(img.get("alt")) if img else ""
        if not title:
            continue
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
    episodes = []
    # episode rows carry a hash in onclick='gatea("hash")' and a label
    for row in soup.select(".linetitle2, .watchb, a[onclick*='gatea']"):
        m = re.search(r"gatea\(\s*[\"']([a-f0-9]+)[\"']", row.get("onclick") or (row.find_parent() or {}).get("onclick", "") if hasattr(row, "find_parent") else "")
        if not m:
            continue
        hash_ = m.group(1)
        label = _clean(row.get_text()) or "Episode"
        num = re.search(r"(\d+(?:\.\d+)?)", label)
        episodes.append({"num": num.group(1) if num else str(len(episodes) + 1),
                         "title": label, "url": f"https://animeheaven.me/gate.php", "hash": hash_})
    # dedupe by hash
    seen, unique = set(), []
    for ep in episodes:
        if ep["hash"] in seen:
            continue
        seen.add(ep["hash"])
        unique.append(ep)
    episodes = unique
    if not episodes:
        episodes = [{"num": "1", "title": title, "url": url}]
    return {"id": f"aheaven:{url}", "title": title, "cover": "", "episodes": episodes}


def _ah_sources(ep_url: str, hash_: str = "") -> list[str]:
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
    found = _streams_from_html(r.text, "https://animeheaven.me/")
    return found or ["https://animeheaven.me/gate.php"]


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
    return {"id": f"hanime:{slug}", "title": title, "cover": cover, "episodes": episodes}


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
    return {"id": f"hcity:{url}", "title": title, "cover": "", "episodes": [
        {"num": "1", "title": title, "url": url}]}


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
]}


def all_sites(adult: bool = True) -> list[Site]:
    return [s for s in SITES.values() if adult or not s.adult]


async def search_all(query: str, adult: bool = False) -> list[dict[str, Any]]:
    """Search every verified site in parallel; each adapter runs in its own thread."""
    sites = all_sites(adult=adult)
    results = await asyncio.gather(
        *(asyncio.to_thread(s.search, query) for s in sites),
        return_exceptions=True,
    )
    out, seen = [], set()
    for part in results:
        if isinstance(part, Exception):
            continue
        for item in part:
            key = (item["title"].lower(), item["source"])
            if key in seen:
                continue
            seen.add(key)
            out.append(item)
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
