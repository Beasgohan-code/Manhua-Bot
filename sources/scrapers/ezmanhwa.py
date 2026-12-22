"""EZManhwa sites: a JSON API (``/api/v1``) with per-site api hosts.

Listings/search/details/chapters/pages are all JSON. Locked
(purchase) chapters are skipped; ``EZmanga`` uses a legacy chapter
URL shape which is normalised here. ``S:ezmanhwa/<site>`` or
``S:ezmanga/<site>`` (the latter with its own API host).
"""

from urllib.parse import quote, urlparse

from sources.base.scraper import Scraper
from sources.base.utils import DEAULT_MSG_FORMAT


def _clean(url: str) -> str:
    parsed = urlparse(url)
    return parsed._replace(path=quote(parsed.path)).geturl()


def _num(value) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value or "")
    return str(int(number)) if number == int(number) else str(number)


def _status(value) -> str:
    return {"ongoing": "Ongoing", "completed": "Completed", "hiatus": "Hiatus",
            "canceled": "Cancelled", "cancelled": "Cancelled"}.get(
        str(value or "").strip().lower(), "N/A")


class EZManhwaWebs(Scraper):
    def __init__(self, base_url: str = "", sf: str = "", api_url: str = ""):
        super().__init__()
        self.url = base_url.rstrip("/") + "/"
        self.sf = sf or "ezmanhwa"
        self.api = (api_url or f"{self.url}api/v1").rstrip("/") + "/"
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
            "Accept": "application/json, text/plain, */*",
            "Referer": self.url,
        }

    def _pages_url(self, chapter_url: str) -> str:
        text = chapter_url
        if "/chapters/" not in text:
            text = text.replace("/series/", "/chapters/", 1)
        return f"{self.api}{text.lstrip('/')}"

    async def search(self, query: str = ""):
        if query.strip():
            payload = await self.get(
                f"{self.api}series/search?q={quote(query)}&page=1&perPage=20",
                rjson=True, headers=self.headers)
        else:
            payload = await self.get(
                f"{self.api}series?page=1&perPage=20&sort=popular",
                rjson=True, headers=self.headers)
        rows = payload.get("data") if isinstance(payload, dict) else None
        out = []
        for item in rows or []:
            if not isinstance(item, dict) or not item.get("slug"):
                continue
            if str(item.get("type") or "").upper() == "NOVEL":
                continue
            out.append({
                "title": " ".join(str(item.get("title") or "").split()),
                "url": f"{self.url}series/{item['slug']}",
                "poster": _clean(str(item["cover"])) if item.get("cover") else None,
            })
        return out

    async def get_chapters(self, data, page: int = 1):
        results = data
        slug = urlparse(str(results.get("url") or "")).path.rstrip("/").rsplit("/", 1)[-1]
        chapters = []
        if slug:
            detail = await self.get(f"{self.api}series/{slug}", rjson=True, headers=self.headers)
            if isinstance(detail, dict):
                if detail.get("title"):
                    results["title"] = " ".join(str(detail["title"]).split())
                if not results.get("poster") and detail.get("cover"):
                    results["poster"] = _clean(str(detail["cover"]))
                summary = " ".join(str(detail.get("description") or "").split())
                alts = detail.get("alternativeTitles") or []
                if alts:
                    summary += "\n\nAlternative titles: " + ", ".join(str(a) for a in alts)
                author = str(detail.get("author") or "").strip()
                artist = str(detail.get("artist") or "").strip()
                if author or artist:
                    who = f"Author: {author}" if author else ""
                    if artist:
                        who = (who + ", Artist: " + artist) if who else "Artist: " + artist
                    summary = (who + " - " + summary) if summary else who
                genres = ", ".join(str(g) for g in detail.get("genres") or [])
                results["msg"] = DEAULT_MSG_FORMAT.format(
                    title=results.get("title", ""), status=_status(detail.get("status")),
                    genres=genres or "N/A",
                    summary=summary[:200] or "N/A", url=results["url"])
            collected = []
            page_no = 1
            while page_no <= 10:
                payload = await self.get(
                    f"{self.api}series/{slug}/chapters?page={page_no}&perPage=100&sort=desc",
                    rjson=True, headers=self.headers)
                rows = payload.get("data") if isinstance(payload, dict) else None
                if not rows:
                    break
                collected.extend(r for r in rows if isinstance(r, dict))
                total = payload.get("totalPages") or 1
                if page_no >= total:
                    break
                page_no += 1
            for item in collected:
                if item.get("requiresPurchase") or not item.get("slug"):
                    continue
                number = _num(item.get("number"))
                name = f"Chapter {number}"
                if item.get("title"):
                    name += f" - {item['title']}"
                chapters.append({
                    "title": name.strip(),
                    "url": f"{self.url}series/{slug}/chapters/{item['slug']}",
                    "group": "",
                    "apiurl": item.get("url") or f"series/{slug}/chapters/{item['slug']}",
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
            "apiurl": card.get("apiurl", ""),
            "manga_title": data.get("title", ""),
            "poster": data.get("poster"),
        } for card in data["chapters"] if card.get("url")]
        return rows[(page - 1) * 60:page * 60] if page != 1 else rows

    async def get_pictures(self, url, data=None):
        apiurl = str((data or {}).get("apiurl") or "")
        if not apiurl:
            parsed = urlparse(url)
            if "/series/" in parsed.path:
                apiurl = parsed.path.split("/series/", 1)[1]
                apiurl = "series/" + apiurl if "/chapters/" not in apiurl else "chapters/" + apiurl.split("/chapters/", 1)[1]
        if not apiurl:
            return []
        payload = await self.get(self._pages_url(apiurl), rjson=True, headers=self.headers)
        rows = payload.get("images") if isinstance(payload, dict) else None
        out = []
        for item in rows or []:
            if isinstance(item, dict) and item.get("url"):
                out.append(_clean(str(item["url"])))
            elif isinstance(item, str) and item:
                out.append(_clean(item))
        return out
