"""MangaCatalog sites: one series per domain (``readberserk.com`` &c.).

The homepage itself is the series page (title, cover, description and
the chapter grid in one document); chapter pages carry ``img.js-page``
images, the first in ``src`` and the rest lazy-loaded in ``data-src``.
Every such site is a single series, so search is a name match against
the series it hosts: ``S:mangacatalog/<site>``.
"""

from urllib.parse import quote, urljoin, urlparse

from bs4 import BeautifulSoup

from sources.base.scraper import Scraper
from sources.base.utils import DEAULT_MSG_FORMAT


def _clean(url: str) -> str:
    parsed = urlparse(url)
    return parsed._replace(path=quote(parsed.path)).geturl()


def _text(node) -> str:
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def _pic(img) -> str:
    if img is None:
        return ""
    for attr in ("data-backup", "data-lazy-src", "data-src", "data-cfsrc", "data-original", "src"):
        value = (img.get(attr) or "").strip()
        if value:
            return value
    return ""


class MangaCatalogWebs(Scraper):
    def __init__(self, base_url: str = "", sf: str = "", series: str = ""):
        super().__init__()
        self.url = base_url.rstrip("/") + "/"
        self.sf = sf or "mangacatalog"
        self.series = series or sf
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Referer": self.url,
        }

    def _abs(self, url: str) -> str:
        return _clean(urljoin(self.url, url)) if url else ""

    async def search(self, query: str = ""):
        needle = query.strip().lower()
        slug_query = query.strip().lower().replace(" ", "-")
        host = urlparse(self.url).netloc.lower()
        if (not needle or needle in self.series.lower() or slug_query in host):
            return [{"title": self.series, "url": self.url, "poster": None}]
        return []

    async def get_chapters(self, data, page: int = 1):
        results = data
        content = await self.get(results["url"], headers=self.headers)
        chapters = []
        if content:
            bs = BeautifulSoup(content, "html.parser")
            heading = bs.select_one("div.container > h1, h1")
            if heading and _text(heading):
                results["title"] = _text(heading)
            if not results.get("poster"):
                poster = _pic(bs.select_one("div.flex > img, img"))
                if poster:
                    results["poster"] = self._abs(poster)
            summary = "N/A"
            info = bs.select_one("div.bg-bg-secondary > div.px-6 > div.flex-col")
            if info and "Description" in info.get_text():
                text = _text(info)
                after = text.split("Description", 1)[-1].strip()
                if after:
                    summary = after[:200]
            results["msg"] = DEAULT_MSG_FORMAT.format(
                title=results.get("title", ""), status="N/A", genres="N/A",
                summary=summary, url=results["url"])
            seen = set()
            rows = bs.select("div.w-full > div.bg-bg-secondary > div.grid")
            for row in rows:
                link = row.select_one(".col-span-4 > a")
                if link is None or not link.get("href"):
                    continue
                url = urljoin(self.url, link["href"].strip())
                if url in seen:
                    continue
                seen.add(url)
                subtitle = ""
                for node in row.select(".text-xs"):
                    if node.name != "a" and not node.find_parent("a"):
                        subtitle = _text(node)
                        break
                name = " - ".join(p for p in (_text(link), subtitle) if p)
                group = ""
                if name.endswith(")") and " (" in name:
                    name, _, group = name[:-1].rpartition(" (")
                    name, group = name.strip(), group.strip()
                chapters.append({"title": name, "url": url, "group": group})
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
        for img in bs.select("img.js-page, img.pages__img"):
            if img.find_parent("noscript"):
                continue
            src = (img.get("data-src") or img.get("src") or "").strip()
            if not src or src.startswith("data:"):
                continue
            full = self._abs(src)
            if full not in seen:
                seen.add(full)
                out.append(full)
        return out
