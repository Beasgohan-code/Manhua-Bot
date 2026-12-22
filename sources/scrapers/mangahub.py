"""MangaHub-family sites (mangahub.io and its clones): one GraphQL API.

Everything (search, details, chapters, pages) is JSON at ``POST /graphql``
with an ``x-mhub-access`` key header; when the key is rejected the site
issues a fresh one as a cookie on any chapter page. Chapter pages may
come back AES-GCM encrypted (``enc:v1:...``) with keys served from
``/api/chapter-crypto``. Sites differ only in address and source id,
passed in options: ``S:mangahub/<site>``.
"""

import base64
import json
import re
import secrets
from asyncio import to_thread
from urllib.parse import urlparse

from sources.base.scraper import Scraper
from sources.base.utils import DEAULT_MSG_FORMAT

CDN = "https://imgx.mghcdn.com"
THUMB = "https://thumb.mghcdn.com"
_API_ERROR = re.compile(r"rate\s*limit|api\s*key|encryption", re.I)


def _b64url(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _number(value) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value or "")
    return str(int(number)) if number == int(number) else str(number)


class MangaHubWebs(Scraper):
    def __init__(self, base_url: str = "", sf: str = "", source: str = "m01"):
        super().__init__()
        self.url = base_url.rstrip("/") + "/"
        self.sf = sf or "mangahub"
        self.source = source or "m01"
        self.key = secrets.token_hex(16)
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.5",
            "DNT": "1",
        }

    async def _call(self, method: str, url: str, **kwargs):
        try:
            return await to_thread(getattr(self.session, method), url, **kwargs)
        except Exception:
            return None

    def _api_headers(self) -> dict:
        return {**self.headers, "Accept": "application/json", "x-mhub-access": self.key}

    def _cookies(self) -> dict:
        return {"mhub_access": self.key}

    async def _post_graphql(self, query: str):
        resp = await self._call("post", f"{self.url}graphql", json={"query": query},
                                headers=self._api_headers(), cookies=self._cookies(), timeout=30)
        if resp is None or resp.status_code != 200:
            return None
        try:
            return resp.json()
        except ValueError:
            return None

    async def _refresh_key(self, refresh_url: str | None) -> bool:
        """The site sets a working key as a cookie on chapter pages."""
        url = refresh_url or f"{self.url}chapter/martial-peak/chapter-{secrets.randbelow(2000) + 1000}"
        parts = [p for p in urlparse(url).path.split("/") if p]
        referer = f"{self.url}manga/{parts[1]}" if len(parts) > 1 else self.url
        for suffix in ("?reloadKey=1", ""):
            resp = await self._call("get", url + suffix,
                                    headers={**self.headers, "Referer": referer},
                                    cookies=self._cookies(), allow_redirects=False, timeout=30)
            if resp is None:
                continue
            match = re.search(r"mhub_access=([^;]+)", resp.headers.get("Set-Cookie", ""))
            if match and match.group(1) != self.key:
                self.key = match.group(1)
                return True
        return False

    async def _graphql(self, query: str, refresh_url: str | None = None) -> dict:
        for attempt in range(3):
            data = await self._post_graphql(query)
            if isinstance(data, dict) and "errors" not in data:
                result = data.get("data")
                return result if isinstance(result, dict) else {}
            if isinstance(data, dict) and not _API_ERROR.search(str(data.get("errors"))):
                return {}
            if attempt == 0 and await self._refresh_key(refresh_url):
                continue
            self.key = secrets.token_hex(16)
        return {}

    async def search(self, query: str = ""):
        escaped = json.dumps(query)[1:-1]
        gql = ('{ search(x: %s, q: "%s", genre: "all", mod: POPULAR, hideNSFW: false, '
               'hideYaoi: false, offset: 0) { rows { title slug image } } }' % (self.source, escaped))
        data = await self._graphql(gql)
        results = []
        for row in (data.get("search") or {}).get("rows") or []:
            if not isinstance(row, dict) or not row.get("slug"):
                continue
            image = str(row.get("image") or "")
            poster = image if image.startswith("http") else (f"{THUMB}/{image.lstrip('/')}" if image else None)
            results.append({
                "title": " ".join(str(row.get("title") or "").split()),
                "url": f"{self.url}manga/{row['slug']}",
                "poster": poster,
            })
        return results

    async def get_chapters(self, data, page: int = 1):
        results = data
        slug = str(results.get("url") or "").rstrip("/").rsplit("/", 1)[-1]
        gql = ('{ manga(x: %s, slug: "%s") { title slug status image author artist genres '
               'description alternativeTitle chapters { number title date } } }' % (self.source, slug))
        manga = (await self._graphql(gql, refresh_url=f"{self.url}manga/{slug}")).get("manga") or {}
        if manga.get("title"):
            results["title"] = " ".join(str(manga["title"]).split())
        if not results.get("poster") and manga.get("image"):
            image = str(manga["image"])
            results["poster"] = image if image.startswith("http") else f"{THUMB}/{image.lstrip('/')}"
        status = str(manga.get("status") or "").strip().capitalize() or "N/A"
        genres = str(manga.get("genres") or "").strip() or "N/A"
        summary = " ".join(str(manga.get("description") or "").split())[:200] or "N/A"
        results["msg"] = DEAULT_MSG_FORMAT.format(
            title=results.get("title", ""), status=status, genres=genres,
            summary=summary, url=results.get("url", ""))
        chapters = []
        for item in manga.get("chapters") or []:
            if not isinstance(item, dict):
                continue
            number = _number(item.get("number"))
            title = " ".join(str(item.get("title") or "").split())
            if number and number in title:
                name = title
            elif title:
                name = f"Chapter {number} - {title}"
            else:
                name = f"Chapter {number}"
            chapters.append({
                "title": name.strip(),
                "url": f"{self.url}chapter/{slug}/chapter-{number}",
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
        parts = [p for p in urlparse(url).path.split("/") if p]
        if len(parts) < 2:
            return []
        slug = parts[-2]
        try:
            number = float(parts[-1].removeprefix("chapter-"))
        except ValueError:
            return []
        gql = ('{ chapter(x: %s, slug: "%s", number: %s) { pages mangaID number } }'
               % (self.source, slug, _number(number)))
        chapter = (await self._graphql(gql, refresh_url=url)).get("chapter") or {}
        pages = str(chapter.get("pages") or "")
        if not pages:
            return []
        if pages.startswith("enc:v1"):
            pages = await self._decrypt(pages)
            if not pages:
                return []
        try:
            parsed = json.loads(pages)
        except ValueError:
            return []
        if isinstance(parsed, dict) and "i" in parsed:
            prefix = str(parsed.get("p") or "")
            paths = [prefix + str(p) for p in parsed.get("i") or []]
        elif isinstance(parsed, list):
            paths = [str(p) for p in parsed]
        elif isinstance(parsed, dict):
            paths = [str(v) for v in parsed.values()]
        else:
            return []
        return [p if p.startswith("http") else f"{CDN}/{p.lstrip('/')}" for p in paths if p]

    async def _decrypt(self, pages: str) -> str:
        """``enc:v1:<keyId>:<iv>:<tag>:<ciphertext>`` (base64url parts), AES-GCM."""
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        except ImportError:
            return ""
        resp = await self._call("get", f"{self.url}api/chapter-crypto",
                                headers=self._api_headers(), cookies=self._cookies(), timeout=30)
        if resp is None or resp.status_code != 200:
            return ""
        try:
            params = resp.json()
        except ValueError:
            return ""
        parts = pages.split(":")
        if len(parts) < 6:
            return ""
        key_id, iv, tag, ciphertext = parts[2], parts[3], parts[4], parts[5]
        keys = params.get("keys") or {}
        key_data = keys.get(key_id)
        if not key_data and params.get("key") and params.get("keyId") in (None, key_id):
            key_data = params["key"]
        if not key_data:
            return ""
        try:
            aes = AESGCM(_b64url(key_data))
            return aes.decrypt(_b64url(iv), _b64url(ciphertext) + _b64url(tag), None).decode("utf-8", "replace")
        except Exception:
            return ""
