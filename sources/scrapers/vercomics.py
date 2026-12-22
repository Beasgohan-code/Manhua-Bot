"""VerComics sites (Spanish adult WP readers): one page per series.

Listing cards are ``.entry`` blocks linked from ``a.popimg``; the
series page itself is the only "chapter" — its gallery images are the
pages. Search goes to ``/<suffix>/page/1?s=<q>``. ``S:vercomics/<site>``.
"""

from urllib.parse import quote, quote_plus, urljoin, urlparse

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
    for attr in ("data-src", "data-lazy-src"):
        value = (img.get(attr) or "").strip()
        if value:
            return value
    srcset = (img.get("srcset") or "").strip()
    if srcset:
        return srcset.split(",", 1)[0].strip().split(" ", 1)[0]
    for attr in ("data-cfsrc", "src"):
        value = (img.get(attr) or "").strip()
        if value:
            return value
    return ""


class VerComicsWebs(Scraper):
    def __init__(self, base_url: str = "", sf: str = "", suffix: str = ""):
        super().__init__()
        self.url = base_url.rstrip("/") + "/"
        self.sf = sf or "vercomics"
        self.suffix = suffix.strip("/")
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Referer": self.url,
        }

    def _abs(self, url: str) -> str:
        return _clean(urljoin(self.url, url)) if url else ""

    def _cards(self, content: str):
        bs = BeautifulSoup(content, "html.parser")
        results, seen = [], set()
        for item in bs.select(".entry"):
            link = item.select_one("a.popimg") or item.select_one("a[href]")
            if link is None or not link.get("href"):
                continue
            url = urljoin(self.url, link["href"].strip())
            if url in seen:
                continue
            seen.add(url)
            img = link.select_one("img:not(noscript img)") or link.select_one("img")
            title = ""
            if img is not None:
                title = (img.get("alt") or "").strip()
            if not title:
                title = _text(link)
            poster = _pic(img) if img is not None else ""
            results.append({
                "title": title,
                "url": url,
                "poster": self._abs(poster) if poster else None,
            })
        return results

    async def search(self, query: str = ""):
        path = f"{self.suffix}/" if self.suffix else ""
        content = await self.get(
            f"{self.url}{path}page/1?s={quote_plus(query)}", headers=self.headers)
        return self._cards(content) if content else []

    async def get_chapters(self, data, page: int = 1):
        results = data
        content = await self.get(results["url"], headers=self.headers)
        chapters = []
        if content:
            bs = BeautifulSoup(content, "html.parser")
            if not results.get("poster"):
                poster = _pic(bs.select_one("img"))
                if poster:
                    results["poster"] = self._abs(poster)
            genres = []
            for box in bs.select("div.tax_box"):
                head = box.select_one("div.title")
                if head and "etiquetas" in _text(head).lower():
                    for link in box.select("a[rel='tag']"):
                        text = _text(link).lstrip("#").strip()
                        if text:
                            genres.append(text[:1].upper() + text[1:])
                    break
            results["msg"] = DEAULT_MSG_FORMAT.format(
                title=results.get("title", ""), status="Completed",
                genres=", ".join(genres) or "N/A", summary="N/A", url=results["url"])
            chapters = [{
                "title": results.get("title") or "Chapter",
                "url": results["url"],
                "group": "",
            }]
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

    _SELECTOR = ("div.wp-content p > img, div.wp-content div#lector > img, "
                 "div.wp-content > figure img, div.wp-content > img, "
                 "div.wp-content > p img, div.post-imgs > img")

    async def get_pictures(self, url, data=None):
        content = await self.get(url, headers=self.headers)
        if not content:
            return []
        bs = BeautifulSoup(content, "html.parser")
        out, seen = [], set()
        for img in bs.select(self._SELECTOR):
            if img.find_parent("noscript"):
                continue
            src = _pic(img)
            if not src or src.startswith("data:"):
                continue
            full = self._abs(src)
            if full not in seen:
                seen.add(full)
                out.append(full)
        return out
