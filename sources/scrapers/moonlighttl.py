"""MoonlightTL sites: a JSON API (``/api/comics``, ``/api/showProject``).

Search filters the full catalogue client-side; details+chapters come
from one endpoint. Chapter pages may be behind a POST form (an age
gate) which is answered with the form's own fields. ``S:moonlighttl/<site>``.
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


def _names(rows, key: str) -> list:
    out = []
    for row in rows or []:
        if isinstance(row, dict):
            inner = row.get(key) or {}
            if isinstance(inner, dict) and inner.get("name"):
                out.append(str(inner["name"]))
    return out


class MoonlightTLWebs(Scraper):
    def __init__(self, base_url: str = "", sf: str = "", lang: str = "es"):
        super().__init__()
        self.url = base_url.rstrip("/") + "/"
        self.sf = sf or "moonlighttl"
        self.lang = (lang or "es").lower()
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
            "Accept": "application/json",
            "Referer": self.url,
        }

    def _abs(self, url) -> str:
        return _clean(urljoin(self.url, str(url))) if url else ""

    async def _comics(self) -> list:
        payload = await self.get(f"{self.url}api/comics", rjson=True, headers=self.headers)
        rows = payload.get("response") if isinstance(payload, dict) else None
        return [r for r in rows or []
                if isinstance(r, dict) and r.get("type") != "novela" and r.get("slug")]

    async def search(self, query: str = ""):
        results = []
        needle = query.strip().lower()
        for item in await self._comics():
            if needle:
                names = [str(item.get("name") or "").lower(),
                         str(item.get("alternativeName") or "").lower()]
                if not any(needle in n for n in names):
                    continue
            results.append({
                "title": " ".join(str(item.get("name") or "").split()),
                "url": f"{self.url}ver/{item['slug']}",
                "poster": self._abs(item.get("urlImg")) or None,
            })
        return results

    async def get_chapters(self, data, page: int = 1):
        results = data
        slug = urlparse(str(results.get("url") or "")).path.rstrip("/").rsplit("/", 1)[-1]
        chapters = []
        if slug:
            payload = await self.get(f"{self.url}api/showProject/{slug}",
                                     rjson=True, headers=self.headers)
            detail = payload.get("response") if isinstance(payload, dict) else None
            if isinstance(detail, dict):
                if detail.get("name"):
                    results["title"] = " ".join(str(detail["name"]).split())
                if not results.get("poster") and detail.get("urlImg"):
                    results["poster"] = self._abs(detail["urlImg"])
                summary = " ".join(str(detail.get("sinopsis") or "").split())
                alt = str(detail.get("alternativeName") or "").strip()
                if alt:
                    summary = (summary + f"\n\nAlternative names: {alt}").strip()
                author = ", ".join(_names(detail.get("autors"), "autor"))
                artist = ", ".join(_names(detail.get("artists"), "artist"))
                if author or artist:
                    who = f"Author: {author}" if author else ""
                    if artist:
                        who = (who + ", Artist: " + artist) if who else "Artist: " + artist
                    summary = (who + " - " + summary) if summary else who
                genres = ", ".join(_names(detail.get("genders"), "gender"))
                results["msg"] = DEAULT_MSG_FORMAT.format(
                    title=results.get("title", ""), status="N/A",
                    genres=genres or "N/A",
                    summary=" ".join(summary.split())[:200] or "N/A", url=results["url"])
                word = "Capítulo" if self.lang == "es" else "Chapter"
                for item in detail.get("lastChapters") or []:
                    if not isinstance(item, dict) or not item.get("slug"):
                        continue
                    name = f"{word} {_num(item.get('num'))}"
                    if item.get("name"):
                        name += f" - {item['name']}"
                    chapters.append({
                        "title": name.strip(),
                        "url": f"{self.url}ver/{detail.get('slug') or slug}/{item['slug']}",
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
        content = await self.get(url, headers={**self.headers, "Accept": "text/html,*/*"})
        if not content:
            return []
        bs = BeautifulSoup(content, "html.parser")
        form = bs.select_one("form[method='post'], form[method='POST']")
        if form is not None:
            action = urljoin(url, form.get("action") or url)
            fields = {}
            for field in form.select("input[name]"):
                fields[field.get("name")] = field.get("value") or ""
            retry = await self.post(action, data=fields,
                                    headers={**self.headers, "Referer": url})
            if retry:
                bs = BeautifulSoup(retry, "html.parser")
        out, seen = [], set()
        for img in bs.select("main.contenedor.read img, main > img"):
            src = ""
            for attr in ("data-lazy-src", "data-src", "data-cfsrc", "src"):
                value = (img.get(attr) or "").strip()
                if value and not value.startswith("data:"):
                    src = value
                    break
            if not src:
                continue
            full = _clean(urljoin(url, src))
            if full not in seen:
                seen.add(full)
                out.append(full)
        return out
