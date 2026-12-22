"""Monochrome CMS sites: a JSON API on the ``api.`` subdomain.

Search/details/chapters are JSON under ``{api}/manga``; pages are
numbered media files (``{api}/media/<uuid>/<n>.jpg?version=<v>``)
whose coordinates arrive with the chapter list. ``S:monochrome/<site>``.
"""

from urllib.parse import quote, urljoin, urlparse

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
    text = f"{number:.2f}".rstrip("0").rstrip(".")
    return text or "0"


def _status(value) -> str:
    return {"ongoing": "Ongoing", "hiatus": "Hiatus", "completed": "Completed",
            "cancelled": "Cancelled"}.get(str(value or "").strip().lower(), "N/A")


class MonochromeWebs(Scraper):
    def __init__(self, base_url: str = "", sf: str = ""):
        super().__init__()
        self.url = base_url.rstrip("/") + "/"
        self.sf = sf or "monochrome"
        parsed = urlparse(self.url)
        self.api = parsed._replace(netloc="api." + parsed.netloc).geturl().rstrip("/") + "/"
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
            "Accept": "application/json",
            "Referer": self.url,
        }

    async def search(self, query: str = ""):
        payload = await self.get(
            f"{self.api}manga?limit=10&offset=0&title={quote(query)}",
            rjson=True, headers=self.headers)
        results = []
        rows = payload.get("results") if isinstance(payload, dict) else None
        for item in rows or []:
            if not isinstance(item, dict) or not item.get("id") or not item.get("title"):
                continue
            cover = _clean(urljoin(self.api, f"media/{item['id']}/cover.jpg?version={item.get('version')}"))
            results.append({
                "title": " ".join(str(item["title"]).split()),
                "url": f"{self.url}manga/{item['id']}",
                "poster": cover,
            })
        return results

    async def get_chapters(self, data, page: int = 1):
        results = data
        manga_id = urlparse(str(results.get("url") or "")).path.rstrip("/").rsplit("/", 1)[-1]
        chapters = []
        if manga_id:
            detail = await self.get(f"{self.api}manga/{manga_id}", rjson=True, headers=self.headers)
            if isinstance(detail, dict):
                if detail.get("title"):
                    results["title"] = " ".join(str(detail["title"]).split())
                summary = " ".join(str(detail.get("description") or "").split())[:200]
                results["msg"] = DEAULT_MSG_FORMAT.format(
                    title=results.get("title", ""), status=_status(detail.get("status")),
                    genres="N/A", summary=summary or "N/A", url=results["url"])
            payload = await self.get(f"{self.api}manga/{manga_id}/chapters",
                                     rjson=True, headers=self.headers)
            for item in payload or []:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                number = _num(item.get("number"))
                name = f"Chapter {number}"
                if item.get("name"):
                    name += f" - {item['name']}"
                if item.get("volume") is not None:
                    name = f"Vol {item['volume']} {name}"
                chapters.append({
                    "title": name.strip(),
                    "url": f"{self.url}chapters/{item['id']}",
                    "group": str(item.get("scanGroup") or ""),
                    "parts": f"{item['id']}|{item.get('version')}|{item.get('length') or 0}",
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
            "parts": card.get("parts", ""),
            "manga_title": data.get("title", ""),
            "poster": data.get("poster"),
        } for card in data["chapters"] if card.get("url")]
        return rows[(page - 1) * 60:page * 60] if page != 1 else rows

    async def get_pictures(self, url, data=None):
        parts = str((data or {}).get("parts") or "")
        bits = parts.split("|")
        if len(bits) != 3:
            return []
        uuid, version, length = bits
        try:
            count = int(float(length))
        except ValueError:
            return []
        if count <= 0 or count > 1000:
            return []
        return [f"{self.api}media/{uuid}/{i}.jpg?version={version}" for i in range(1, count + 1)]
