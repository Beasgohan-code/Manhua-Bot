"""ZinMangaArt sites (zinmanga, kunmanga, clanmanhwa, ...).

Madara's markup for search/details/pages, but the chapter list comes
from a JSON API: ``/api/comics/<slug>/chapters?per_page=100&order=desc``.
Sites differ only in address (a few search from ``/home`` instead of
``/``), passed in options: ``S:zinmangaart/<site>``.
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


class ZinMangaArtWebs(Scraper):
    def __init__(self, base_url: str = "", sf: str = "", search_path: str = ""):
        super().__init__()
        self.url = base_url.rstrip("/") + "/"
        self.sf = sf or "zinmangaart"
        self.search_path = search_path.strip("/")
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Referer": self.url,
        }

    async def search(self, query: str = ""):
        prefix = f"{self.search_path}/" if self.search_path else ""
        content = await self.get(
            f"{self.url}{prefix}?s={quote_plus(query)}&post_type=wp-manga", headers=self.headers)
        results = self._cards(content) if content else []
        if not results:
            content = await self.get(f"{self.url}?s={quote_plus(query)}", headers=self.headers)
            results = self._cards(content) if content else []
        return results

    def _cards(self, content: str):
        bs = BeautifulSoup(content, "html.parser")
        results, seen = [], set()
        for item in bs.select("div.page-item-detail, div.c-tabs-item__content, .tab-item"):
            link = item.select_one(".post-title a, .widget-title a, a")
            if link is None or not link.get("href"):
                continue
            url = urljoin(self.url, link["href"].strip())
            if url in seen:
                continue
            seen.add(url)
            poster = _pic(item.select_one("img"))
            results.append({
                "title": _text(link) or link.get("title") or "",
                "url": url,
                "poster": _clean(urljoin(self.url, poster)) if poster else None,
            })
        return results

    async def _api_chapters(self, slug: str):
        chapters, page = [], 1
        while page <= 50:
            payload = await self.get(
                f"{self.url}api/comics/{slug}/chapters?per_page=100&order=desc&page={page}",
                rjson=True, headers=self.headers)
            block = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(block, dict):
                break
            for item in block.get("chapters") or []:
                if not isinstance(item, dict):
                    continue
                cslug = str(item.get("chapter_slug") or "").strip()
                if not cslug:
                    continue
                chapters.append({
                    "title": str(item.get("chapter_name") or "").strip() or cslug,
                    "url": f"{self.url}manga/{slug}/{cslug}",
                    "group": "",
                })
            if page >= (block.get("last_page") or 1):
                break
            page += 1
        return chapters

    def _html_chapters(self, bs) -> list:
        anchors = (bs.select("li.wp-manga-chapter a") or bs.select(".chapter-item a")
                   or bs.select("#chapterlist a, .listing-chapters_wrap a"))
        chapters = []
        for anchor in anchors:
            href = (anchor.get("href") or "").strip()
            if not href:
                continue
            title = _text(anchor)
            group = ""
            if title.endswith(")") and " (" in title:
                title, _, group = title[:-1].rpartition(" (")
                title, group = title.strip(), group.strip()
            chapters.append({"title": title, "url": urljoin(self.url, href), "group": group})
        return chapters

    async def get_chapters(self, data, page: int = 1):
        results = data
        slug = urlparse(str(results.get("url") or "")).path.rstrip("/").rsplit("/", 1)[-1]
        chapters = await self._api_chapters(slug) if slug else []
        content = await self.get(results["url"], headers=self.headers)
        if content:
            bs = BeautifulSoup(content, "html.parser")
            heading = bs.select_one(".post-title h1, .entry-title")
            if heading and _text(heading):
                results["title"] = _text(heading)
            if not results.get("poster"):
                poster = _pic(bs.select_one(".summary_image img"))
                if poster:
                    results["poster"] = _clean(urljoin(self.url, poster))
            genres = " ".join(_text(a) for a in bs.select(".genres-content a")) or "N/A"
            status = "N/A"
            for row in bs.select(".post-content_item"):
                head = row.select_one("h5")
                if head and _text(head).lower().startswith("status"):
                    value = row.select_one(".manga-status, .summary-content")
                    if value:
                        status = _text(value)
            summary_el = bs.select_one(".summary__content, .description-summary")
            summary = (_text(summary_el)[:200] if summary_el else "N/A")
            results["msg"] = DEAULT_MSG_FORMAT.format(
                title=results.get("title", ""), status=status, genres=genres,
                summary=summary, url=results["url"])
            if not chapters:
                chapters = self._html_chapters(bs)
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
        imgs = (bs.select(".reading-content .page-break img") or bs.select(".reading-content img")
                or bs.select("img.wp-manga-chapter-img"))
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
