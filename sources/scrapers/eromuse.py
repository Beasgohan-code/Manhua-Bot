"""EroMuse-family sites (comics.8muses.com, erofus.com): album-tile trees.

Listings are tiles linking to author/publisher album pages; search
results mix albums and series, classified by album-list membership
and path depth under the section root. A series' chapters are linked
album tiles (plus the page itself when it holds pictures); pages are
thumbnail tiles rewritten to full size. ``S:eromuse/<site>``.
"""

import re
from urllib.parse import quote_plus, urljoin, urlparse

from bs4 import BeautifulSoup

from sources.base.scraper import Scraper
from sources.base.utils import DEAULT_MSG_FORMAT

# Album substrings (lowercase) whose pages list many authors.
_VARIOUS = {
    "eromuse": ("album/various-authors", "album/fakku-comics", "album/hentai-and-manga-english"),
    "erofus": ("/comics/various-authors", "/comics/hentai-and-manga-english"),
}

_CONFIGS = {
    "eromuse": {
        "album_sel": "a.c-tile:has(img):not(:has(.members-only))",
        "top_level": "porn/album",
        "linked_sel": "a.c-tile:has(img)[href*='/porn/album/']",
        "thumb_sel": "a.c-tile:has(img)[href*='/porn/picture/'] img",
        "thumb_seg": "/th/", "full_seg": "/fl/",
        "crumb": "div.top-menu-breadcrumb li:nth-child(2)",
        "crumb_various": "div.top-menu-breadcrumb li:nth-child(3)",
    },
    "erofus": {
        "album_sel": "a.a-click",
        "top_level": "comics",
        "linked_sel": "a.a-click:has(img)[href^='/comics/']",
        "thumb_sel": "a.a-click:has(img)[href*='/pic/'] img",
        "thumb_seg": "/thumb/", "full_seg": "/medium/",
        "crumb": "div.navigation-breadcrumb li:nth-child(3)",
        "crumb_various": "div.navigation-breadcrumb li:nth-child(5)",
    },
}


def _clean(url: str) -> str:
    from urllib.parse import quote
    parsed = urlparse(url)
    return parsed._replace(path=quote(parsed.path)).geturl()


def _text(node) -> str:
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def _select(root, selector: str) -> list:
    try:
        return root.select(selector)
    except Exception:
        return []


class EroMuseWebs(Scraper):
    def __init__(self, base_url: str = "", sf: str = "", variant: str = "eromuse"):
        super().__init__()
        self.url = base_url.rstrip("/") + "/"
        self.sf = sf or "eromuse"
        self.variant = variant if variant in _CONFIGS else "eromuse"
        self.cfg = _CONFIGS[self.variant]
        self.various = _VARIOUS[self.variant]
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Referer": self.url,
        }

    def _abs(self, url: str) -> str:
        return _clean(urljoin(self.url, url)) if url else ""

    @staticmethod
    def _img_attr(img, base_url: str) -> str:
        if img is None:
            return ""
        value = (img.get("data-src") or img.get("src") or "").strip()
        return urljoin(base_url, value) if value else ""

    def _album_type(self, url: str) -> int:
        low = url.lower()
        return 0 if any(s in low for s in self.various) else 1

    def _depth(self, url: str) -> int:
        path = urlparse(url).path
        top = self.cfg["top_level"]
        if top in path:
            rest = path.split(top, 1)[1].strip("/")
            return len([s for s in rest.split("/") if s]) if rest else 0
        return len([s for s in path.split("/") if s])

    def _card(self, tile, base_url: str):
        href = (tile.get("href") or "").strip()
        if not href:
            return None
        img = tile.select_one("img")
        poster = self._img_attr(img, base_url) if img is not None else ""
        return {
            "title": _text(tile),
            "url": urljoin(base_url, href),
            "poster": self._abs(poster) if poster else None,
        }

    def _next_page(self, bs, current_url: str):
        link = _select(bs, ".pagination span.current + span a")
        if not link:
            return None
        text = _text(link[0])
        if not text.isdigit():
            return None
        number = int(text)
        if re.search(r"page=\d+", current_url):
            return re.sub(r"page=\d+", f"page={number}", current_url)
        parsed = urlparse(current_url)
        parts = [p for p in parsed.path.split("/") if p]
        if parts and parts[-1].isdigit():
            parts = parts[:-1]
        path = "/" + "/".join(parts + [str(number)]) + "/"
        return parsed._replace(path=path, query="").geturl()

    async def _fetch(self, url: str):
        content = await self.get(url, headers=self.headers)
        return BeautifulSoup(content, "html.parser") if content else None

    async def _author_cards(self, url: str) -> list:
        doc = await self._fetch(url)
        if doc is None:
            return []
        out = []
        for tile in _select(doc, self.cfg["album_sel"]):
            card = self._card(tile, url)
            if card:
                out.append(card)
        return out

    async def _various_cards(self, url: str) -> list:
        doc = await self._fetch(url)
        if doc is None:
            return []
        tiles = _select(doc, self.cfg["album_sel"])
        if not tiles:
            return []
        first = tiles[0]
        href = (first.get("href") or "").strip()
        if not href:
            return []
        return await self._author_cards(urljoin(url, href))

    async def search(self, query: str = ""):
        if self.variant == "erofus":
            url = f"{self.url}?search={quote_plus(query)}&sort=viewed&page=1"
        else:
            url = f"{self.url}search?q={quote_plus(query)}&page=1"
        doc = await self._fetch(url)
        if doc is None:
            return []
        results, seen = [], set()
        expansions = 0
        for tile in _select(doc, self.cfg["album_sel"]):
            href = (tile.get("href") or "").strip()
            if not href:
                continue
            full = urljoin(url, href)
            depth = self._depth(full)
            kind = self._album_type(full)
            expand = None
            if kind == 0:  # VARIOUS_AUTHORS
                if depth == 1:
                    expand = "various"
                elif depth == 2:
                    expand = "author"
            else:  # AUTHOR
                if depth == 1:
                    expand = "author"
            if expand is None:
                card = self._card(tile, url)
                if card and card["url"] not in seen:
                    seen.add(card["url"])
                    results.append(card)
            elif expansions < 3 and len(results) < 12:
                expansions += 1
                cards = await (self._various_cards(full) if expand == "various"
                               else self._author_cards(full))
                for card in cards:
                    if card["url"] not in seen:
                        seen.add(card["url"])
                        results.append(card)
        return results

    async def get_chapters(self, data, page: int = 1):
        results = data
        doc = await self._fetch(results["url"])
        chapters = []
        if doc is not None:
            if not results.get("poster"):
                for tile in _select(doc, self.cfg["album_sel"]):
                    img = tile.select_one("img")
                    poster = self._img_attr(img, results["url"]) if img is not None else ""
                    if poster:
                        results["poster"] = self._abs(poster)
                        break
            kind = self._album_type(str(results.get("url") or ""))
            crumb_sel = self.cfg["crumb_various"] if kind == 0 else self.cfg["crumb"]
            crumb = _select(doc, crumb_sel)
            author = _text(crumb[0]) if crumb else ""
            genres = []
            if self.variant == "erofus":
                genres = [_text(a) for a in _select(doc, "div.album-tag-container a")]
            summary = f"Author: {author}" if author else ""
            results["msg"] = DEAULT_MSG_FORMAT.format(
                title=results.get("title", ""), status="Completed",
                genres=", ".join(genres) or "N/A",
                summary=" ".join(summary.split())[:200] or "N/A", url=results["url"])
            linked_all = []
            self_present = False
            page1_count = 0
            current = doc
            current_url = results["url"]
            for _ in range(8):
                tiles = _select(current, self.cfg["linked_sel"])
                for tile in tiles:
                    href = (tile.get("href") or "").strip()
                    name = _text(tile)
                    if href and name:
                        linked_all.append({"title": name, "url": urljoin(current_url, href), "group": ""})
                if not self_present and _select(current, self.cfg["thumb_sel"]):
                    self_present = True
                if _ == 0:
                    page1_count = len(linked_all)
                nxt = self._next_page(current, current_url)
                if not nxt:
                    break
                current = await self._fetch(nxt)
                if current is None:
                    break
                current_url = nxt
            chapters = list(reversed(linked_all))
            if self_present:
                chapters.append({
                    "title": "Chapter", "url": results["url"], "group": ""})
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
        first = await self._fetch(url)
        if first is None:
            return []
        out, seen_docs = [], {url}
        queue = [(first, url)]
        fetched = 0
        while queue and fetched < 30:
            doc, doc_url = queue.pop(0)
            fetched += 1
            nested = []
            for tile in _select(doc, self.cfg["linked_sel"]):
                href = (tile.get("href") or "").strip()
                if not href:
                    continue
                full = urljoin(doc_url, href)
                if full not in seen_docs:
                    seen_docs.add(full)
                    nested.append(full)
            for img in _select(doc, self.cfg["thumb_sel"]):
                src = self._img_attr(img, doc_url)
                if not src:
                    continue
                full = self._abs(src.replace(self.cfg["thumb_seg"], self.cfg["full_seg"]))
                if full not in out:
                    out.append(full)
            nxt = self._next_page(doc, doc_url)
            tail = []
            if nxt and nxt not in seen_docs:
                seen_docs.add(nxt)
                tail.append(nxt)
            for link in nested + tail:
                sub = await self._fetch(link)
                if sub is not None:
                    queue.append((sub, link))
            if len(out) > 2000:
                break
        return out
