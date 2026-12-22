"""Guya/Cubari sites: the catalogue is a JSON API on the site itself.

``/api/get_all_series/`` lists everything, ``/api/series/<slug>/``
gives details + the chapter map (per scanlator groups), and page
files live under ``/media/manga/<slug>/chapters/<folder>/<group>/``.
``S:guya/<site>``.
"""

import re
from urllib.parse import quote, urljoin, urlparse

from bs4 import BeautifulSoup

from sources.base.scraper import Scraper
from sources.base.utils import DEAULT_MSG_FORMAT

_NUMBER = re.compile(r"^(\d+(?:-\d+)?)")


def _clean(url: str) -> str:
    parsed = urlparse(url)
    return parsed._replace(path=quote(parsed.path)).geturl()


def _num(value) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value or "")
    return str(int(number)) if number == int(number) else str(number)


def _description(value) -> str:
    if not value:
        return ""
    text = BeautifulSoup(str(value), "html.parser").get_text(" ", strip=True)
    return " ".join(text.split())[:200]


class GuyaWebs(Scraper):
    def __init__(self, base_url: str = "", sf: str = ""):
        super().__init__()
        self.url = base_url.rstrip("/") + "/"
        self.sf = sf or "guya"
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
            "Accept": "application/json",
            "Referer": self.url,
        }

    def _cover(self, value) -> str:
        if not value:
            return ""
        value = str(value)
        if value.startswith("http"):
            return _clean(value)
        return _clean(urljoin(self.url, value))

    async def search(self, query: str = ""):
        payload = await self.get(f"{self.url}api/get_all_series/", rjson=True, headers=self.headers)
        results = []
        if not isinstance(payload, dict):
            return results
        for title, item in payload.items():
            if not isinstance(item, dict):
                continue
            if query and query.lower() not in str(title).lower():
                continue
            slug = item.get("slug") or ""
            if not slug:
                continue
            results.append({
                "title": " ".join(str(title).split()),
                "url": f"{self.url}reader/series/{slug}/",
                "poster": self._cover(item.get("cover")) or None,
            })
        return results

    async def get_chapters(self, data, page: int = 1):
        results = data
        parts = [p for p in urlparse(str(results.get("url") or "")).path.split("/") if p]
        slug = parts[-1] if parts else ""
        chapters = []
        if slug:
            detail = await self.get(f"{self.url}api/series/{slug}/", rjson=True, headers=self.headers)
            if isinstance(detail, dict):
                if detail.get("title"):
                    results["title"] = " ".join(str(detail["title"]).split())
                if not results.get("poster") and detail.get("cover"):
                    results["poster"] = self._cover(detail["cover"])
                summary = _description(detail.get("description"))
                author = str(detail.get("author") or "").strip()
                artist = str(detail.get("artist") or "").strip()
                if author or artist:
                    who = f"Author: {author}" if author else ""
                    if artist:
                        who = (who + ", Artist: " + artist) if who else "Artist: " + artist
                    summary = (who + " - " + summary) if summary else who
                results["msg"] = DEAULT_MSG_FORMAT.format(
                    title=results.get("title", ""), status="N/A", genres="N/A",
                    summary=summary[:200] or "N/A", url=results["url"])
                groups = detail.get("groups") or {}
                rows = detail.get("chapters") or {}
                if isinstance(rows, dict):
                    items = list(rows.items())
                else:
                    items = []
                for number, chapter in reversed(items):
                    if not isinstance(chapter, dict):
                        continue
                    cgroups = chapter.get("groups") or {}
                    if not cgroups:
                        continue
                    sort = chapter.get("preferred_sort") or detail.get("preferred_sort")
                    if sort:
                        gid = next((g for g in sort if g in cgroups), next(iter(cgroups)))
                        picked = [(gid, cgroups[gid])]
                    else:
                        picked = list(cgroups.items())
                    for gid, _files in picked:
                        name = f"{number}"
                        if chapter.get("title"):
                            name = f"{number} - {chapter['title']}"
                        chapters.append({
                            "title": name.strip(),
                            "url": f"{self.url}read/manga/{slug}/{_num(number).replace('.', '-')}/1/",
                            "group": str(groups.get(gid) or gid),
                            "_slug": slug,
                            "_num": str(number),
                            "_gid": str(gid),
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
            "_slug": card.get("_slug", ""),
            "_num": card.get("_num", ""),
            "_gid": card.get("_gid", ""),
            "manga_title": data.get("title", ""),
            "poster": data.get("poster"),
        } for card in data["chapters"] if card.get("url")]
        return rows[(page - 1) * 60:page * 60] if page != 1 else rows

    async def get_pictures(self, url, data=None):
        slug = str((data or {}).get("_slug") or "")
        number = str((data or {}).get("_num") or "")
        gid = str((data or {}).get("_gid") or "")
        if not slug or not number:
            parts = [p for p in urlparse(url).path.split("/") if p]
            # /read/manga/<slug>/<num-dashed>/1/
            if len(parts) >= 4:
                slug = parts[-3]
                dashed = parts[-2]
                match = _NUMBER.match(dashed)
                number = match.group(1).replace("-", ".", 1) if match else dashed
        detail = await self.get(f"{self.url}api/series/{slug}/", rjson=True, headers=self.headers) if slug else None
        if not isinstance(detail, dict):
            return []
        chapter = (detail.get("chapters") or {}).get(number)
        if not isinstance(chapter, dict):
            # keys may be formatted differently (12 vs 12.0)
            for key, value in (detail.get("chapters") or {}).items():
                if _num(key) == _num(number):
                    chapter = value
                    number = str(key)
                    break
        if not isinstance(chapter, dict):
            return []
        groups = chapter.get("groups") or {}
        if gid not in groups:
            gid = next(iter(groups), "")
        files = groups.get(gid) or []
        folder = str(chapter.get("folder") or "")
        real_slug = str(detail.get("slug") or slug)
        return [
            _clean(f"{self.url}media/manga/{real_slug}/chapters/{folder}/{gid}/{name}")
            for name in files if name
        ]
