"""HentaiHand-family sites (hentaihand.com, nhentai.com): one JSON API.

Listings/search hit ``/api/comics``; a comic's details and its single
chapter come from ``/api/comics/<slug>`` and pages from
``/api/comics/<slug>/images``. Plain text search 500s on some sites,
so the query is first resolved to a tag/artist/character id when it
matches exactly. ``S:hentaihand/<site>`` (``lang_ids`` option).
"""

from urllib.parse import quote, urlparse

from sources.base.scraper import Scraper
from sources.base.utils import DEAULT_MSG_FORMAT

_LOOKUPS = ("tags", "artists", "characters")


def _clean(url: str) -> str:
    parsed = urlparse(url)
    return parsed._replace(path=quote(parsed.path)).geturl()


def _names(rows) -> str:
    out = []
    for row in rows or []:
        if isinstance(row, dict) and row.get("name"):
            out.append(str(row["name"]))
    return ", ".join(out)


def _status(value) -> str:
    return {"complete": "Completed", "completed": "Completed", "canceled": "Completed",
            "ongoing": "Ongoing", "onhold": "Hiatus"}.get(
        str(value or "").strip().lower(), "N/A")


class HentaiHandWebs(Scraper):
    def __init__(self, base_url: str = "", sf: str = "", lang_ids: str = ""):
        super().__init__()
        self.url = base_url.rstrip("/") + "/"
        self.sf = sf or "hentaihand"
        self.lang_ids = [i.strip() for i in str(lang_ids).split(",") if i.strip()]
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
            "Accept": "application/json, text/plain, */*",
            "Referer": self.url,
        }

    def _lang_params(self) -> str:
        return "".join(f"&languages[{-i - 1}]={v}" for i, v in enumerate(self.lang_ids))

    @staticmethod
    def _card(item: dict, base: str):
        slug = item.get("slug") or ""
        if not slug or not item.get("title"):
            return None
        return {
            "title": " ".join(str(item["title"]).split()),
            "url": f"{base}en/comic/{slug}",
            "poster": _clean(str(item["image_url"])) if item.get("image_url") else None,
        }

    async def _lookup(self, query: str):
        """Exact tag/artist/character match for the query, as (uri, id)."""
        for uri in _LOOKUPS:
            payload = await self.get(f"{self.url}api/{uri}?q={quote(query)}",
                                     rjson=True, headers=self.headers)
            rows = payload.get("data") if isinstance(payload, dict) else None
            for row in rows or []:
                if isinstance(row, dict) and str(row.get("name") or "").lower() == query.lower():
                    return uri, row.get("id")
        return None

    async def search(self, query: str = ""):
        params = "page=1&sort=uploaded_at&order=desc&duration=all"
        trimmed = query.strip()
        if trimmed:
            found = await self._lookup(trimmed)
            if found:
                params += f"&{found[0]}[0]={found[1]}"
            else:
                params += f"&q={quote(query)}"
        payload = await self.get(f"{self.url}api/comics?{params}{self._lang_params()}",
                                 rjson=True, headers=self.headers)
        rows = payload.get("data") if isinstance(payload, dict) else None
        out = []
        for item in rows or []:
            if isinstance(item, dict):
                card = self._card(item, self.url)
                if card:
                    out.append(card)
        return out

    async def get_chapters(self, data, page: int = 1):
        results = data
        parts = [p for p in urlparse(str(results.get("url") or "")).path.split("/") if p]
        slug = parts[-1] if parts else ""
        chapters = []
        if slug:
            detail = await self.get(f"{self.url}api/comics/{slug}", rjson=True, headers=self.headers)
            if isinstance(detail, dict):
                if detail.get("title"):
                    results["title"] = " ".join(str(detail["title"]).split())
                if not results.get("poster") and detail.get("image_url"):
                    results["poster"] = _clean(str(detail["image_url"]))
                artist = _names(detail.get("artists"))
                author = _names(detail.get("authors")) or artist
                genres = ", ".join(_names(detail.get("tags")).split(", ")
                                   + _names(detail.get("relationships")).split(", ")
                                   ) if (detail.get("tags") or detail.get("relationships")) else ""
                bits = []
                for label, value in (
                        ("Alternative Title", detail.get("alternative_title")),
                        ("Groups", _names(detail.get("groups"))),
                        ("Description", detail.get("description")),
                        ("Pages", str(detail["pages"]) if detail.get("pages") is not None else ""),
                        ("Category", (detail.get("category") or {}).get("name") if isinstance(detail.get("category"), dict) else ""),
                        ("Language", (detail.get("language") or {}).get("name") if isinstance(detail.get("language"), dict) else ""),
                        ("Parodies", _names(detail.get("parodies"))),
                        ("Characters", _names(detail.get("characters")))):
                    if value:
                        bits.append(f"{label}: {value}")
                summary = "\n\n".join(bits)
                if author or artist:
                    who = f"Author: {author}" if author else ""
                    if artist:
                        who = (who + ", Artist: " + artist) if who else "Artist: " + artist
                    summary = (who + " - " + summary) if summary else who
                results["msg"] = DEAULT_MSG_FORMAT.format(
                    title=results.get("title", ""), status=_status(detail.get("status")),
                    genres=genres.strip(", ") or "N/A",
                    summary=" ".join(summary.split())[:200] or "N/A", url=results["url"])
                chapters.append({
                    "title": results.get("title") or "Chapter",
                    "url": results["url"],
                    "group": "",
                    "slug": slug,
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
            "slug": card.get("slug", ""),
            "manga_title": data.get("title", ""),
            "poster": data.get("poster"),
        } for card in data["chapters"] if card.get("url")]
        return rows[(page - 1) * 60:page * 60] if page != 1 else rows

    async def get_pictures(self, url, data=None):
        slug = str((data or {}).get("slug") or "")
        if not slug:
            parts = [p for p in urlparse(url).path.split("/") if p]
            slug = parts[-1] if parts else ""
        if not slug:
            return []
        payload = await self.get(f"{self.url}api/comics/{slug}/images",
                                 rjson=True, headers=self.headers)
        rows = payload.get("images") if isinstance(payload, dict) else None
        keyed = []
        for item in rows or []:
            if isinstance(item, dict) and item.get("source_url"):
                keyed.append((item.get("page") or 0, str(item["source_url"])))
        keyed.sort(key=lambda pair: pair[0])
        return [_clean(u) for _, u in keyed]
