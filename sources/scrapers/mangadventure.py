"""MangaAdventure sites: a ``/api/v2`` JSON API.

Search/details/chapters/pages are all JSON (``/series``, ``/chapters``);
the public reader lives at ``/reader/<slug>``. ``S:mangadventure/<site>``.
"""

from urllib.parse import quote, urlparse

from sources.base.scraper import Scraper
from sources.base.utils import DEAULT_MSG_FORMAT


def _clean(url: str) -> str:
    parsed = urlparse(url)
    return parsed._replace(path=quote(parsed.path)).geturl()


def _status(value) -> str:
    return {"ongoing": "Ongoing", "completed": "Completed", "hiatus": "Hiatus",
            "cancelled": "Cancelled"}.get(str(value or "").strip().lower(), "N/A")


class MangaAdventureWebs(Scraper):
    def __init__(self, base_url: str = "", sf: str = ""):
        super().__init__()
        self.url = base_url.rstrip("/") + "/"
        self.sf = sf or "mangadventure"
        self.api = f"{self.url}api/v2/"
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
            "Accept": "application/json",
            "Referer": self.url,
        }

    @staticmethod
    def _card(item: dict, base: str):
        slug = item.get("slug") or ""
        if not slug or not item.get("title"):
            return None
        return {
            "title": " ".join(str(item["title"]).split()),
            "url": f"{base}reader/{slug}",
            "poster": _clean(str(item["cover"])) if item.get("cover") else None,
        }

    async def search(self, query: str = ""):
        payload = await self.get(
            f"{self.api}series?page=1&title={quote(query)}", rjson=True, headers=self.headers)
        rows = payload.get("results") if isinstance(payload, dict) else None
        out = []
        for item in rows or []:
            if isinstance(item, dict):
                card = self._card(item, self.url)
                if card:
                    out.append(card)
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
                alts = detail.get("aliases") or []
                if alts:
                    summary += "\n\nAlternative titles: " + ", ".join(str(a) for a in alts)
                author = ", ".join(str(a) for a in detail.get("authors") or [])
                artist = ", ".join(str(a) for a in detail.get("artists") or [])
                if author or artist:
                    who = f"Author: {author}" if author else ""
                    if artist:
                        who = (who + ", Artist: " + artist) if who else "Artist: " + artist
                    summary = (who + " - " + summary) if summary else who
                genres = ", ".join(str(g) for g in detail.get("categories") or [])
                results["msg"] = DEAULT_MSG_FORMAT.format(
                    title=results.get("title", ""), status=_status(detail.get("status")),
                    genres=genres or "N/A",
                    summary=" ".join(summary.split())[:200] or "N/A", url=results["url"])
            payload = await self.get(
                f"{self.api}series/{slug}/chapters?date_format=timestamp",
                rjson=True, headers=self.headers)
            rows = payload.get("results") if isinstance(payload, dict) else None
            for item in rows or []:
                if not isinstance(item, dict) or item.get("id") is None:
                    continue
                name = str(item.get("full_title") or item.get("title") or "").strip()
                if item.get("final"):
                    name += " [END]"
                chapters.append({
                    "title": name,
                    "url": f"{self.api}chapters/{item['id']}/read",
                    "group": ", ".join(str(g) for g in item.get("groups") or []),
                    "cid": str(item["id"]),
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
            "cid": card.get("cid", ""),
            "manga_title": data.get("title", ""),
            "poster": data.get("poster"),
        } for card in data["chapters"] if card.get("url")]
        return rows[(page - 1) * 60:page * 60] if page != 1 else rows

    async def get_pictures(self, url, data=None):
        cid = str((data or {}).get("cid") or "")
        if not cid:
            parts = [p for p in urlparse(url).path.split("/") if p]
            cid = parts[-2] if len(parts) >= 2 and parts[-1] == "read" else ""
        if not cid:
            return []
        payload = await self.get(
            f"{self.api}chapters/{cid}/pages?track=true", rjson=True, headers=self.headers)
        rows = payload.get("results") if isinstance(payload, dict) else None
        pages = []
        for item in rows or []:
            if isinstance(item, dict) and item.get("image"):
                pages.append((item.get("number") or 0, str(item["image"])))
        pages.sort(key=lambda pair: pair[0])
        return [_clean(u) for _, u in pages]
