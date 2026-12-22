"""MangaVerse sites: a WordPress theme with an AJAX "load more" feed.

Series live under ``/<lang>/manga/<slug>.html``; the chapter list is
paginated through ``admin-ajax.php`` (action ``mangaverse_load_more``)
with a nonce taken from the page's inline config. Chapter pages are
plain ``<figure><img data-src>`` markup. ``S:mangaverse/<site>``.
"""

import json
import re
from urllib.parse import quote, quote_plus, urljoin, urlparse

from bs4 import BeautifulSoup

from sources.base.scraper import Scraper
from sources.base.utils import DEAULT_MSG_FORMAT

_SIZE = re.compile(r"-\d+x\d+(?=\.\w+$)")
_COVER = re.compile(r"url\('([^']+)'\)")


def _clean(url: str) -> str:
    parsed = urlparse(url)
    return parsed._replace(path=quote(parsed.path)).geturl()


def _text(node) -> str:
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def _original(url: str) -> str:
    return _SIZE.sub("", url)


class MangaVerseWebs(Scraper):
    def __init__(self, base_url: str = "", sf: str = "", lang: str = "en"):
        super().__init__()
        self.url = base_url.rstrip("/") + "/"
        self.sf = sf or "mangaverse"
        self.lang = (lang or "en").lower()
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Referer": self.url,
        }

    @property
    def home(self) -> str:
        return f"{self.url}{self.lang}/"

    def _abs(self, url: str) -> str:
        return _clean(urljoin(self.url, url)) if url else ""

    async def search(self, query: str = ""):
        content = await self.get(
            f"{self.home}?s={quote_plus(query)}&lang={self.lang}", headers=self.headers)
        if not content:
            return []
        bs = BeautifulSoup(content, "html.parser")
        results, seen = [], set()
        for link in bs.select(".search-series-results .series-card a.series-card-link"):
            href = (link.get("href") or "").strip()
            if not href:
                continue
            url = urljoin(self.url, href)
            if url in seen:
                continue
            seen.add(url)
            title_el = link.select_one(".series-card-title")
            poster = ""
            thumb = link.select_one(".series-card-thumb")
            if thumb is not None:
                match = _COVER.search(thumb.get("style") or "")
                if match:
                    poster = _original(match.group(1))
            results.append({
                "title": _text(title_el) or _text(link),
                "url": url,
                "poster": self._abs(poster) if poster else None,
            })
        return results

    @staticmethod
    def _nonce(bs) -> str:
        script = bs.select_one("script#mangaverse-load-more-js-extra")
        if script is None:
            return ""
        text = script.get_text()
        if "=" not in text:
            return ""
        blob = text.split("=", 1)[1].rsplit(";", 1)[0].strip()
        try:
            data = json.loads(blob)
        except ValueError:
            return ""
        return str(data.get("nonce") or "") if isinstance(data, dict) else ""

    async def _load_more(self, nonce: str, params: dict):
        payload = await self.post(
            f"{self.url}wp-admin/admin-ajax.php",
            data={"action": "mangaverse_load_more", "nonce": nonce, "lang": self.lang, **params},
            rjson=True,
            headers={**self.headers, "Accept": "application/json", "X-Requested-With": "XMLHttpRequest"})
        block = payload.get("data") if isinstance(payload, dict) else None
        return block if isinstance(block, dict) else None

    @staticmethod
    def _chapter_rows(bs, base: str) -> list:
        chapters = []
        for link in bs.select("article.chapter-item a.chapter-link"):
            href = (link.get("href") or "").strip()
            name_el = link.select_one(".chapter-title")
            name = _text(name_el) or _text(link)
            if not href or not name:
                continue
            title, group = name, ""
            if title.endswith(")") and " (" in title:
                title, _, group = title[:-1].rpartition(" (")
                title, group = title.strip(), group.strip()
            chapters.append({"title": title, "url": urljoin(base, href), "group": group})
        return chapters

    async def get_chapters(self, data, page: int = 1):
        results = data
        content = await self.get(results["url"], headers=self.headers)
        chapters = []
        if content:
            bs = BeautifulSoup(content, "html.parser")
            heading = bs.select_one("h1.series-title, h1")
            if heading and _text(heading):
                results["title"] = _text(heading)
            if not results.get("poster"):
                img = bs.select_one(".series-header-thumbnail img")
                if img is not None and img.get("src"):
                    results["poster"] = self._abs(_original(img["src"]))
            summary = _text(bs.select_one(".series-description"))[:200]
            results["msg"] = DEAULT_MSG_FORMAT.format(
                title=results.get("title", ""), status="N/A", genres="N/A",
                summary=summary or "N/A", url=results["url"])
            chapters = self._chapter_rows(bs, self.url)
            button = bs.select_one("#load-more-series")
            nonce = self._nonce(bs)
            if button is not None and nonce:
                seen = {c["url"] for c in chapters}
                page_no = 2
                while page_no <= 25:
                    block = await self._load_more(nonce, {
                        "type": "series", "page": str(page_no),
                        "category_id": button.get("data-category") or "", "order": "desc"})
                    if not block or not block.get("html"):
                        break
                    frag = BeautifulSoup(block["html"], "html.parser")
                    rows = [c for c in self._chapter_rows(frag, self.url) if c["url"] not in seen]
                    if not rows:
                        break
                    seen.update(c["url"] for c in rows)
                    chapters.extend(rows)
                    if not block.get("has_more"):
                        break
                    page_no += 1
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
        for img in bs.select(".entry-content figure > img"):
            src = (img.get("data-src") or img.get("src") or "").strip()
            if not src or src.startswith("data:"):
                continue
            full = self._abs(src)
            if full not in seen:
                seen.add(full)
                out.append(full)
        return out
