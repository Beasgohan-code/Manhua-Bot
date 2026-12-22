"""Bakkin reader sites: the whole catalogue is one ``main.php`` JSON.

``{base}main.php`` returns every series with its volumes, chapters and
page paths. Series/chapter links on the site are fragment based
(``#m=<series>&v=<volume>&c=<chapter>``); the bot keeps real URLs in
that shape so links open sensibly. ``S:bakkin/<site>``.
"""

from urllib.parse import parse_qs, quote, urljoin, urlparse

from sources.base.scraper import Scraper
from sources.base.utils import DEAULT_MSG_FORMAT


def _clean(url: str) -> str:
    parsed = urlparse(url)
    return parsed._replace(path=quote(parsed.path)).geturl()


def _status(value) -> str:
    return {"ongoing": "Ongoing", "completed": "Completed"}.get(
        str(value or "").strip().lower(), "N/A")


class BakkinWebs(Scraper):
    def __init__(self, base_url: str = "", sf: str = ""):
        super().__init__()
        self.url = base_url.rstrip("/") + "/"
        self.sf = sf or "bakkin"
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
            "Accept": "application/json",
            "Referer": self.url,
        }
        self._cache: list | None = None

    async def _all(self) -> list:
        if self._cache is None:
            payload = await self.get(f"{self.url}main.php", rjson=True, headers=self.headers)
            rows = []
            if isinstance(payload, dict):
                rows = [v for v in payload.values() if isinstance(v, dict)]
            elif isinstance(payload, list):
                rows = [v for v in payload if isinstance(v, dict)]
            self._cache = rows
        return self._cache

    @staticmethod
    def _title(series: dict) -> str:
        return str(series.get("name") or series.get("dir") or "").strip()

    async def search(self, query: str = ""):
        results = []
        for series in await self._all():
            title = self._title(series)
            if query and query.lower() not in title.lower():
                continue
            cover = series.get("thumb") or "static/nocover.png"
            results.append({
                "title": title,
                "url": f"{self.url}#m={series.get('dir')}",
                "poster": _clean(urljoin(self.url, str(cover))),
            })
        return results

    @staticmethod
    def _fragment_dir(url: str) -> str:
        params = parse_qs(urlparse(url).fragment)
        return (params.get("m") or [""])[0]

    async def get_chapters(self, data, page: int = 1):
        results = data
        directory = self._fragment_dir(str(results.get("url") or ""))
        chapters = []
        for series in await self._all():
            if str(series.get("dir")) != directory:
                continue
            results["msg"] = DEAULT_MSG_FORMAT.format(
                title=results.get("title", ""), status=_status(series.get("status")),
                genres="N/A", summary="N/A", url=results["url"])
            flat = []
            for volume in series.get("volumes") or []:
                if not isinstance(volume, dict):
                    continue
                vol_name = str(volume.get("name") or volume.get("dir") or "")
                for chapter in volume.get("chapters") or []:
                    if not isinstance(chapter, dict):
                        continue
                    ch_name = str(chapter.get("name") or chapter.get("dir") or "")
                    flat.append({
                        "title": f"{vol_name} - {ch_name}".strip(" -"),
                        "url": f"{self.url}#m={directory}&v={volume.get('dir')}&c={chapter.get('dir')}",
                        "group": "",
                    })
            chapters = flat[::-1]
            break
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
        params = parse_qs(urlparse(url).fragment)
        wanted = "/".join((params.get(k) or [""])[0] for k in ("m", "v", "c"))
        for series in await self._all():
            for volume in series.get("volumes") or []:
                if not isinstance(volume, dict):
                    continue
                for chapter in volume.get("chapters") or []:
                    if not isinstance(chapter, dict):
                        continue
                    have = "/".join(str(x) for x in (series.get("dir"), volume.get("dir"), chapter.get("dir")))
                    if have == wanted:
                        out = []
                        for path in chapter.get("pages") or []:
                            if path:
                                out.append(_clean(urljoin(self.url, str(path))))
                        return out
        return []
