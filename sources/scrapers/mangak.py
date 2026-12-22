"""MangaK sites: a JSON API on the ``api.`` subdomain + Next.js pages.

Search/chapters are JSON at ``{api}/titles/...``; details and chapter
pages are Next.js documents whose ``__NEXT_DATA__`` carries
``initialManga`` / ``initialChapter``. ``S:mangak/<site>``.
"""

import json
import time
from urllib.parse import quote, urlparse

from bs4 import BeautifulSoup

from sources.base.scraper import Scraper
from sources.base.utils import DEAULT_MSG_FORMAT


def _clean(url: str) -> str:
    parsed = urlparse(url)
    return parsed._replace(path=quote(parsed.path)).geturl()


def _status(value) -> str:
    return {"ongoing": "Ongoing", "completed": "Completed", "hiatus": "Hiatus",
            "cancelled": "Cancelled"}.get(str(value or "").strip().lower(), "N/A")


def _names(rows) -> list:
    return [str(r["name"]) for r in rows or [] if isinstance(r, dict) and r.get("name")]


def _next_data(html: str, wanted: str):
    """Find the ``pageProps`` object holding ``wanted`` in Next.js data."""
    if not html:
        return None
    bs = BeautifulSoup(html, "html.parser")
    candidates = []
    script = bs.select_one('script#__NEXT_DATA__')
    if script is not None:
        candidates.append(script.get_text())
    candidates += [s.get_text() for s in bs.select("script")
                   if "pageProps" in s.get_text() or wanted in s.get_text()]

    def hunt(obj):
        if isinstance(obj, dict):
            if "pageProps" in obj and isinstance(obj["pageProps"], dict) and wanted in obj["pageProps"]:
                return obj["pageProps"][wanted]
            for value in obj.values():
                found = hunt(value)
                if found is not None:
                    return found
        elif isinstance(obj, list):
            for value in obj:
                found = hunt(value)
                if found is not None:
                    return found
        return None

    for text in candidates:
        text = text.strip()
        if not text:
            continue
        try:
            found = hunt(json.loads(text))
        except ValueError:
            continue
        if found is not None:
            return found
    return None


class MangaKWebs(Scraper):
    def __init__(self, base_url: str = "", sf: str = ""):
        super().__init__()
        self.url = base_url.rstrip("/") + "/"
        self.sf = sf or "mangak"
        parsed = urlparse(self.url)
        host = parsed.netloc.removeprefix("www.")
        self.api = parsed._replace(netloc="api." + host).geturl().rstrip("/") + "/"
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
            "Accept": "application/json",
            "Referer": self.url,
        }

    @staticmethod
    def _slug_of(url: str) -> str:
        parts = [p for p in urlparse(url).path.split("/") if p]
        if not parts:
            return ""
        if parts[0] == "titles" and len(parts) > 1:
            return parts[1].split("-", 1)[1] if "-" in parts[1] else ""
        return parts[0]

    async def search(self, query: str = ""):
        payload = await self.get(
            f"{self.api}titles/search?page=1&limit=24&q={quote(query.strip()[:50])}",
            rjson=True, headers=self.headers)
        block = payload.get("data") if isinstance(payload, dict) else None
        items = block.get("items") if isinstance(block, dict) else None
        out = []
        for item in items or []:
            if not isinstance(item, dict) or not item.get("slug"):
                continue
            out.append({
                "title": " ".join(str(item.get("name") or "").split()),
                "url": f"{self.url}{item['slug']}#{item.get('id') or ''}",
                "poster": _clean(str(item["cover"])) if item.get("cover") else None,
            })
        return out

    async def _initial_manga(self, slug: str):
        html = await self.get(f"{self.url}{slug}", headers=self.headers)
        return _next_data(html or "", "initialManga")

    async def get_chapters(self, data, page: int = 1):
        results = data
        slug = self._slug_of(str(results.get("url") or ""))
        series_id = urlparse(str(results.get("url") or "")).fragment
        chapters = []
        if slug:
            detail = await self._initial_manga(slug)
            if isinstance(detail, dict):
                if detail.get("name"):
                    results["title"] = " ".join(str(detail["name"]).split())
                if not series_id and detail.get("id"):
                    series_id = str(detail["id"])
                if not results.get("poster") and detail.get("cover"):
                    results["poster"] = _clean(str(detail["cover"]))
                summary = " ".join(str(detail.get("summary") or "").split())
                alt = [a for a in _names(detail.get("altNames")) if a != detail.get("name")]
                if alt:
                    summary = (summary + "\n\nAlternative titles: " + ", ".join(alt)).strip()
                author = ", ".join(_names(detail.get("authors")))
                artist = ", ".join(_names(detail.get("artists")))
                if author or artist:
                    who = f"Author: {author}" if author else ""
                    if artist:
                        who = (who + ", Artist: " + artist) if who else "Artist: " + artist
                    summary = (who + " - " + summary) if summary else who
                genres = []
                type_name = (detail.get("type") or {}).get("name") if isinstance(detail.get("type"), dict) else None
                if type_name and str(type_name).lower() != "other":
                    genres.append(str(type_name)[:1].upper() + str(type_name)[1:])
                for key in ("demographics", "formats", "genres"):
                    genres += _names(detail.get(key))
                seen, uniq = set(), []
                for genre in genres:
                    if genre.lower() not in seen:
                        seen.add(genre.lower())
                        uniq.append(genre)
                results["msg"] = DEAULT_MSG_FORMAT.format(
                    title=results.get("title", ""), status=_status(detail.get("status")),
                    genres=", ".join(uniq) or "N/A",
                    summary=" ".join(summary.split())[:200] or "N/A", url=results["url"])
            if series_id:
                stamp = int(time.time() * 1000)
                payload = await self.get(
                    f"{self.api}titles/{series_id}/chapters?cv={stamp}",
                    rjson=True, headers=self.headers)
                block = payload.get("data") if isinstance(payload, dict) else None
                rows = block.get("chapters") if isinstance(block, dict) else None
                for item in rows or []:
                    if not isinstance(item, dict) or not item.get("slug"):
                        continue
                    chapters.append({
                        "title": str(item.get("name") or "Chapter").strip(),
                        "url": f"{self.url}{slug}/{item['slug']}",
                        "group": "",
                    })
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
        html = await self.get(url, headers=self.headers)
        chapter = _next_data(html or "", "initialChapter")
        if not isinstance(chapter, dict):
            return []
        images = [str(p) for p in chapter.get("images") or [] if p]
        if not images:
            pages = chapter.get("pages") or []
            images = [str(p["url"]) for p in pages if isinstance(p, dict) and p.get("url")]
        return [_clean(u) for u in images]
