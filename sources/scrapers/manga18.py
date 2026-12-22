"""Manga18 sites: the ``story_item`` listing theme with base64 pages.

Search is ``/list-manga/1?search=<q>``; details carry labelled info
rows in ``div.detail_listInfo``; chapter pages hide the image list
base64-encoded inside a ``slides_p_path`` script. ``S:manga18/<site>``.
"""

import base64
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
    for attr in ("data-backup", "data-lazy-src", "data-src", "data-cfsrc", "data-original", "src"):
        value = (img.get(attr) or "").strip()
        if value:
            return value
    return ""


def _b64(data: str) -> bytes:
    return base64.b64decode(data.strip() + "=" * (-len(data.strip()) % 4))


class Manga18Webs(Scraper):
    def __init__(self, base_url: str = "", sf: str = ""):
        super().__init__()
        self.url = base_url.rstrip("/") + "/"
        self.sf = sf or "manga18"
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
        for item in bs.select("div.story_item"):
            link = item.select_one("div.mg_info > div.mg_name a") or item.select_one("a[href]")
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
                "poster": self._abs(poster) if poster else None,
            })
        return results

    async def search(self, query: str = ""):
        content = await self.get(
            f"{self.url}list-manga/1?search={quote_plus(query)}", headers=self.headers)
        return self._cards(content) if content else []

    def _label_value(self, info, *labels: str) -> str:
        """Labelled row value: ``div.info_label`` text, value in the sibling."""
        if info is None:
            return ""
        wanted = {label.lower() for label in labels}
        for label_el in info.select("div.info_label"):
            if _text(label_el).lower() in wanted:
                value = label_el.find_next_sibling("div")
                if value is not None and value.get("class") and "info_value" in value.get("class"):
                    return _text(value)
                nxt = label_el.find_next_sibling()
                return _text(nxt) if nxt is not None else ""
        return ""

    async def get_chapters(self, data, page: int = 1):
        results = data
        content = await self.get(results["url"], headers=self.headers)
        chapters = []
        if content:
            bs = BeautifulSoup(content, "html.parser")
            heading = bs.select_one("div.detail_name > h1, h1")
            if heading and _text(heading):
                results["title"] = _text(heading)
            if not results.get("poster"):
                poster = _pic(bs.select_one("div.detail_avatar > img"))
                if poster:
                    results["poster"] = self._abs(poster)
            info = bs.select_one("div.detail_listInfo")
            status_raw = self._label_value(info, "Status")
            status = {"on going": "Ongoing", "ongoing": "Ongoing",
                      "completed": "Completed"}.get(status_raw.lower(), status_raw or "N/A")
            genres = []
            if info is not None:
                for link in info.select("div.info_value > a[href*='/manga-list/']"):
                    text = _text(link)
                    if text:
                        genres.append(text)
            summary = " ".join(_text(p) for p in bs.select("div.detail_reviewContent"))[:200]
            author = self._label_value(info, "Author", "Autor")
            artist = self._label_value(info, "Artist")
            if author or artist:
                who = f"Author: {author}" if author else ""
                if artist:
                    who = (who + ", Artist: " + artist) if who else "Artist: " + artist
                summary = (who + " - " + summary) if summary else who
            results["msg"] = DEAULT_MSG_FORMAT.format(
                title=results.get("title", ""), status=status,
                genres=", ".join(genres) or "N/A",
                summary=" ".join(summary.split())[:200] or "N/A", url=results["url"])
            seen = set()
            for item in bs.select("div.chapter_box .item"):
                link = item.select_one("a[href]")
                if link is None or not link.get("href"):
                    continue
                url = urljoin(self.url, link["href"].strip())
                if url in seen:
                    continue
                seen.add(url)
                name = _text(link)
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
        script = next((s for s in bs.select("script") if "slides_p_path" in s.get_text()), None)
        if script is None:
            return []
        text = script.get_text()
        if "[" not in text:
            return []
        blob = text.split("[", 1)[1].split(",]")[0].replace('"', "")
        out = []
        for encoded in blob.split(","):
            encoded = encoded.strip()
            if not encoded:
                continue
            try:
                decoded = _b64(encoded).decode("utf-8", "replace").strip()
            except Exception:
                continue
            if not decoded:
                continue
            out.append(self._abs(decoded))
        return out
