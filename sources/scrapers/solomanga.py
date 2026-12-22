"""SoloManga sites: single-series WordPress blogs (one franchise per domain).

The homepage is the series page: cover/description in the OpenGraph
tags, chapters in a sidebar widget. Chapter pages lazy-load their
images; only real content hosts are kept. Sites differ only in
address (and the series title used for search matching):
``S:solomanga/<site>``.
"""

from urllib.parse import quote, urljoin, urlparse

from bs4 import BeautifulSoup

from sources.base.scraper import Scraper
from sources.base.utils import DEAULT_MSG_FORMAT

_BLOGGER_HOSTS = ("blogger.googleusercontent.com", "bp.blogspot.com")


def _clean(url: str) -> str:
    parsed = urlparse(url)
    return parsed._replace(path=quote(parsed.path)).geturl()


def _text(node) -> str:
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


class SoloMangaWebs(Scraper):
    def __init__(self, base_url: str = "", sf: str = "", series: str = ""):
        super().__init__()
        self.url = base_url.rstrip("/") + "/"
        self.sf = sf or "solomanga"
        self.series = series or sf
        host = urlparse(self.url).netloc
        self.hosts = list(_BLOGGER_HOSTS) + [host.split(".", 1)[-1] if "." in host else host]
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Referer": self.url,
        }

    async def search(self, query: str = ""):
        if not query.strip() or query.strip().lower() in self.series.lower():
            return [{"title": self.series, "url": self.url, "poster": None}]
        return []

    async def get_chapters(self, data, page: int = 1):
        results = data
        content = await self.get(self.url, headers=self.headers)
        chapters = []
        if content:
            bs = BeautifulSoup(content, "html.parser")
            meta = bs.select_one('meta[property="og:image"]')
            if meta is not None and meta.get("content"):
                results["poster"] = _clean(urljoin(self.url, meta["content"]))
            desc = bs.select_one('meta[property="og:description"]')
            summary = desc.get("content") if desc is not None else ""
            results["msg"] = DEAULT_MSG_FORMAT.format(
                title=results.get("title", ""), status="N/A", genres="N/A",
                summary=" ".join((summary or "").split())[:200] or "N/A", url=results["url"])
            seen = set()
            for link in bs.select("#ceo_latest_comics_widget-3 a"):
                href = (link.get("href") or "").strip()
                name = _text(link)
                if not href or not name:
                    continue
                url = urljoin(self.url, href)
                if url in seen:
                    continue
                seen.add(url)
                title, group = name, ""
                if title.endswith(")") and " (" in title:
                    title, _, group = title[:-1].rpartition(" (")
                    title, group = title.strip(), group.strip()
                chapters.append({"title": title, "url": url, "group": group})
        results["chapters"] = chapters
        return results

    def iter_chapters(self, data, page: int = 1):
        if not data or "chapters" not in data:
            return []
        rows = [{
            "title": card.get("title", ""),
            "url": card.get("url", ""),
            "group": card.get("group", ""),
            "manga_title": data.get("title", ""),
            "poster": data.get("poster"),
        } for card in data["chapters"] if card.get("url")]
        return rows[(page - 1) * 60:page * 60] if page != 1 else rows

    async def get_pictures(self, url, data=None):
        content = await self.get(url, headers=self.headers)
        if not content:
            return []
        bs = BeautifulSoup(content, "html.parser")
        out, seen = [], set()
        for img in bs.select(".entry-content img, .post-single-content img"):
            src = ""
            for attr in ("data-src", "data-lazy-src"):
                value = (img.get(attr) or "").strip()
                if value and not value.startswith("data:"):
                    src = value
                    break
            if not src:
                srcset = (img.get("srcset") or "").strip()
                if srcset:
                    src = srcset.split(",", 1)[0].strip().split(" ", 1)[0]
            if not src:
                raw = (img.get("src") or "").strip()
                src = urljoin(url, raw) if raw and not raw.startswith("data:") else ""
            if not src or not src.startswith("http") or "cropped-" in src:
                continue
            if not any(host in src for host in self.hosts):
                continue
            full = _clean(src)
            if full not in seen:
                seen.add(full)
                out.append(full)
        return out
