"""YiiMadara sites: Yii2 sites that copy the Madara theme's markup.

Search lives at ``/search?q=...`` (a few installs use ``s``), details
and chapters follow Madara's structure, pages sit in ``.read-content``.
Sites differ only in address (and the search parameter on some),
passed in options: ``S:yiimadara/<site>``.
"""

from urllib.parse import quote, quote_plus, urljoin, urlparse

from bs4 import BeautifulSoup

from sources.base.scraper import Scraper
from sources.base.utils import DEAULT_MSG_FORMAT


def _clean(url: str) -> str:
    parsed = urlparse(url)
    return parsed._replace(path=quote(parsed.path)).geturl()


def _pic(img) -> str:
    if img is None:
        return ""
    for attr in ("data-backup", "data-lazy-src", "data-src", "data-cfsrc", "data-original", "src"):
        value = (img.get(attr) or "").strip()
        if value:
            return value
    srcset = (img.get("srcset") or "").strip()
    if srcset:
        return srcset.split(",", 1)[0].strip().split(" ", 1)[0]
    return ""


def _text(node) -> str:
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


class YiiMadaraWebs(Scraper):
    def __init__(self, base_url: str = "", sf: str = "", search_param: str = "q"):
        super().__init__()
        self.url = base_url.rstrip("/") + "/"
        self.sf = sf or "yiimadara"
        self.search_param = search_param or "q"
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Referer": self.url,
        }

    async def search(self, query: str = ""):
        # Search 500s on ASCII apostrophes on these installs (kept from the theme).
        safe = query.replace("'", "\u2019")
        content = await self.get(
            f"{self.url}search?{self.search_param}={quote_plus(safe)}&page=1", headers=self.headers)
        results = self._cards(content) if content else []
        if not results and self.search_param != "s":
            content = await self.get(
                f"{self.url}search?s={quote_plus(safe)}&page=1", headers=self.headers)
            results = self._cards(content) if content else []
        return results

    def _cards(self, content: str):
        bs = BeautifulSoup(content, "html.parser")
        results, seen = [], set()
        for item in bs.select("div.page-item, div.page-item-detail, div.home-item, div.manga-item"):
            link = item.select_one("h3 a, .post-title a, a")
            if link is None or not link.get("href"):
                continue
            url = urljoin(self.url, link["href"].strip())
            if url in seen:
                continue
            seen.add(url)
            poster = _pic(item.select_one("img"))
            results.append({
                "title": _text(link),
                "url": url,
                "poster": _clean(urljoin(self.url, poster)) if poster else None,
            })
        return results

    def _info(self, bs, label: str):
        """The value element of a labelled info row (Author/Genre/Status/...)."""
        for row in bs.select(".post-content_item"):
            head = row.select_one(".summary-heading, b")
            if head and _text(head).lower().startswith(label.lower()):
                return row.select_one(".summary-content") or row
        for row in bs.select(".minfo"):
            own = "".join(c for c in row.contents if isinstance(c, str)).strip()
            if own.lower().startswith(label.lower()):
                return row.select_one("i") or row
        return None

    def _info_links(self, bs, label: str) -> str:
        node = self._info(bs, label)
        if node is None:
            return ""
        links = [_text(a) for a in node.select("a")]
        return " ".join(t for t in links if t) or _text(node)

    async def get_chapters(self, data, page: int = 1):
        results = data
        content = await self.get(results["url"], headers=self.headers)
        chapters = []
        if content:
            bs = BeautifulSoup(content, "html.parser")
            heading = bs.select_one(".post-title h1, .entry-title")
            if heading:
                own = "".join(c for c in heading.contents if isinstance(c, str)).strip()
                results["title"] = " ".join((own or _text(heading)).split())
            if not results.get("poster"):
                poster = _pic(bs.select_one(".summary_image img"))
                if poster:
                    results["poster"] = _clean(urljoin(self.url, poster))
            for item in bs.select("ul.row-content-chapter li"):
                link = item.select_one("a")
                if link is None or not link.get("href"):
                    continue
                chapters.append({
                    "title": _text(link),
                    "url": urljoin(self.url, link["href"].strip()),
                    "group": "",
                })
            genres = self._info_links(bs, "Genre") or "N/A"
            status = self._info_links(bs, "Status") or "N/A"
            block = bs.select_one(".dsct, .ss-manga, .post-content_item .entry-content")
            if block:
                parts = [_text(p) for p in block.select("p")] or [_text(block)]
                summary = " ".join(p for p in parts if p)[:200] or "N/A"
            else:
                summary = "N/A"
            results["msg"] = DEAULT_MSG_FORMAT.format(
                title=results.get("title", ""), status=status, genres=genres,
                summary=summary, url=results["url"])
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
        response = await self.get(url, headers=self.headers)
        if not response:
            return []
        bs = BeautifulSoup(response, "html.parser")
        imgs = bs.select(".read-content img") or bs.select(".reading-content img")
        out, seen = [], set()
        for img in imgs:
            src = _pic(img)
            if not src or src.startswith("data:") or "blank" in src.lower():
                continue
            full = _clean(urljoin(self.url, src))
            if full not in seen:
                seen.add(full)
                out.append(full)
        return out
