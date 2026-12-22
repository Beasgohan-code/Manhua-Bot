"""RenaScans sites: a ``/api/v1`` JSON API with signed page URLs.

Search/details/chapters are JSON; page paths come from
``/chapters/<id>`` and resolve under ``/uploads/``. Page links are
signed for ~30 minutes, which is fine because the bot downloads
right after asking. Locked (coin) chapters are skipped.
``S:renascans/<site>``.
"""

from urllib.parse import quote, urljoin, urlparse

from bs4 import BeautifulSoup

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
            "cancelled": "Cancelled", "dropped": "Dropped"}.get(
        str(value or "").strip().lower(), "N/A")


class RenaScansWebs(Scraper):
    def __init__(self, base_url: str = "", sf: str = ""):
        super().__init__()
        self.url = base_url.rstrip("/") + "/"
        self.sf = sf or "renascans"
        self.api = f"{self.url}api/v1/"
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
            "Accept": "application/json",
            "Referer": self.url,
        }

    def _upload(self, path) -> str:
        value = str(path or "")
        if value.startswith("http"):
            return _clean(value)
        if value.startswith("/"):
            return _clean(urljoin(self.url, value))
        return _clean(urljoin(self.url, "uploads/" + value))

    def _cover(self, value) -> str:
        if not value:
            return ""
        raw = str(value)
        parsed = urlparse(raw)
        if parsed.netloc == "images.weserv.nl":
            from urllib.parse import parse_qs
            origin = (parse_qs(parsed.query).get("url") or [""])[0].removeprefix("ssl:")
            if origin:
                return _clean(origin if origin.startswith("http") else "https://" + origin)
        return self._upload(raw)

    @staticmethod
    def _card(item: dict, base: str):
        slug = item.get("slug") or ""
        if not slug or not item.get("title"):
            return None
        return {
            "title": " ".join(str(item["title"]).split()),
            "url": f"{base}manga/{slug}",
            "poster": None,
        }

    async def search(self, query: str = ""):
        payload = await self.get(
            f"{self.api}manga?limit=24&offset=0&q={quote(query)}",
            rjson=True, headers=self.headers)
        out = []
        for item in payload or []:
            if isinstance(item, dict):
                card = self._card(item, self.url)
                if card:
                    card["poster"] = self._cover(item.get("cover")) or None
                    out.append(card)
        return out

    async def get_chapters(self, data, page: int = 1):
        results = data
        parts = [p for p in urlparse(str(results.get("url") or "")).path.split("/") if p]
        slug = parts[-1] if parts else ""
        chapters = []
        if slug:
            detail = await self.get(f"{self.api}manga/{slug}", rjson=True, headers=self.headers)
            if isinstance(detail, dict):
                if detail.get("title"):
                    results["title"] = " ".join(str(detail["title"]).split())
                if not results.get("poster") and detail.get("cover"):
                    results["poster"] = self._cover(detail["cover"])
                summary = BeautifulSoup(str(detail.get("description") or ""), "html.parser").get_text(" ", strip=True)
                summary = " ".join(summary.split())
                alt = str(detail.get("alt_titles") or "").strip()
                if alt:
                    summary = (summary + f"\n\nAlternative names: {alt}").strip()
                author = str(detail.get("author") or "").strip()
                artist = str(detail.get("artist") or "").strip()
                if author or artist:
                    who = f"Author: {author}" if author else ""
                    if artist:
                        who = (who + ", Artist: " + artist) if who else "Artist: " + artist
                    summary = (who + " - " + summary) if summary else who
                genres = []
                if detail.get("type"):
                    genres.append(str(detail["type"])[:1].upper() + str(detail["type"])[1:])
                genres += [str(g) for g in detail.get("genres") or []]
                results["msg"] = DEAULT_MSG_FORMAT.format(
                    title=results.get("title", ""), status=_status(detail.get("status")),
                    genres=", ".join(genres) or "N/A",
                    summary=summary[:200] or "N/A", url=results["url"])
                for item in reversed(detail.get("chapters") or []):
                    if not isinstance(item, dict) or item.get("is_locked"):
                        continue
                    number = _num(item.get("chapter_number"))
                    chapters.append({
                        "title": f"Chapter {number}",
                        "url": f"{self.url}manga/{slug}/chapter-{number}",
                        "group": "",
                        "cid": str(item.get("id") or ""),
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
            return []
        payload = await self.get(f"{self.api}chapters/{cid}", rjson=True, headers=self.headers)
        paths = payload.get("content") if isinstance(payload, dict) else None
        return [self._upload(p) for p in paths or [] if p]
