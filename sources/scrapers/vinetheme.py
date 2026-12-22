"""VineTheme sites: Next.js (React Server Components) readers.

Search is a JSON API (``/api/series``); details/chapters/pages come as
RSC flight payloads that embed the site's DTOs as JSON chunks. Some
pages are delivered sliced into fragments: the layout is AES-GCM
encrypted under an HMAC of the page id, keyed from
``/api/fragments/<chapter-id>/key`` — those pages are stitched back
together here and handed over as local files. ``S:vinetheme/<site>``.
"""

import base64
import hashlib
import hmac
import io
import json
import re
import tempfile
from asyncio import to_thread
from pathlib import Path
from urllib.parse import quote, urljoin, urlparse

from bs4 import BeautifulSoup

from sources.base.scraper import Scraper
from sources.base.utils import DEAULT_MSG_FORMAT

_CHUNK = re.compile(r"^[0-9a-f]+:(.*)$")
_PUSH = re.compile(r"""self\.__next_f\.push\(\[\d+,"((?:[^"\\]|\\.)*)"\]\)""")
_EMOJI = re.compile(r"[^\w\- ]", re.UNICODE)


def _clean(url: str) -> str:
    parsed = urlparse(url)
    return parsed._replace(path=quote(parsed.path)).geturl()


def _text_html(value) -> str:
    if not value:
        return ""
    return " ".join(BeautifulSoup(str(value), "html.parser").get_text(" ", strip=True).split())


def _b64(data: str) -> bytes:
    return base64.b64decode(data + "=" * (-len(data) % 4))


def _flight_values(text: str):
    """Parsed JSON values from an RSC flight payload (or its HTML shell)."""
    texts = [text]
    for match in _PUSH.finditer(text):
        try:
            texts.append(json.loads('"' + match.group(1) + '"'))
        except ValueError:
            continue
    for blob in texts:
        if not isinstance(blob, str):
            continue
        for line in blob.splitlines():
            line = line.strip()
            match = _CHUNK.match(line)
            candidate = match.group(1) if match else line
            if not candidate.lstrip()[:1] in "{[":
                continue
            try:
                yield json.loads(candidate)
            except ValueError:
                continue


def _find(obj, predicate, depth: int = 0):
    if obj is None or depth > 10:
        return None
    if isinstance(obj, dict):
        if predicate(obj):
            return obj
        values = obj.values()
    elif isinstance(obj, list):
        values = obj
    else:
        return None
    for value in values:
        hit = _find(value, predicate, depth + 1)
        if hit is not None:
            return hit
    return None


def _number(value) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value or "")
    return str(int(number)) if number == int(number) else str(number)


def _label(value) -> str:
    return " ".join(word.capitalize() for word in str(value or "").replace("_", " ").split())


def _status(value) -> str:
    return str(value or "").strip().capitalize() or "N/A"


class VineThemeWebs(Scraper):
    def __init__(self, base_url: str = "", sf: str = ""):
        super().__init__()
        self.url = base_url.rstrip("/") + "/"
        self.sf = sf or "vinetheme"
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Referer": self.url,
        }

    def _abs(self, url) -> str:
        return _clean(urljoin(self.url, str(url))) if url else ""

    async def _call(self, method: str, url: str, **kwargs):
        try:
            return await to_thread(getattr(self.session, method), url, **kwargs)
        except Exception:
            return None

    def _slug_of(self, url: str) -> str:
        parts = [p for p in urlparse(url).path.split("/") if p]
        return parts[2] if len(parts) > 2 and parts[0] == "series" else (parts[-1] if parts else "")

    async def search(self, query: str = ""):
        payload = await self.get(
            f"{self.url}api/series?limit=24&contentMode=comics&q={quote(query)}",
            rjson=True, headers=self.headers)
        results = []
        rows = payload.get("data") if isinstance(payload, dict) else None
        for item in rows or []:
            if not isinstance(item, dict) or not item.get("title"):
                continue
            slug = item.get("urlSlug") or item.get("slug") or ""
            if not slug:
                continue
            poster = self._abs(item.get("coverImage"))
            results.append({
                "title": " ".join(str(item["title"]).split()),
                "url": f"{self.url}series/comic/{slug}",
                "poster": poster or None,
            })
        return results

    async def _rsc(self, url: str) -> str:
        sep = "&" if "?" in url else "?"
        resp = await self._call("get", f"{url}{sep}_rsc",
                                headers={**self.headers, "rsc": "1"}, timeout=30)
        if resp is None or resp.status_code != 200:
            return ""
        return resp.text or ""

    @staticmethod
    def _is_detail(obj: dict) -> bool:
        series = obj.get("series")
        return (isinstance(series, dict) and "chapters" in obj
                and "NOVEL" not in str(series.get("type") or "").upper())

    async def _detail(self, slug: str, page: int = 1):
        extra = "&page=" + str(page) if page > 1 else ""
        text = await self._rsc(f"{self.url}series/comic/{slug}?sort=desc{extra}")
        if not text:
            return None
        for value in _flight_values(text):
            hit = _find(value, self._is_detail)
            if hit is not None:
                return hit
        return None

    async def get_chapters(self, data, page: int = 1):
        results = data
        slug = self._slug_of(str(results.get("url") or ""))
        detail = await self._detail(slug) if slug else None
        chapters = []
        if detail:
            series = detail.get("series") or {}
            if series.get("title"):
                results["title"] = " ".join(str(series["title"]).split())
            if not results.get("poster") and series.get("coverImage"):
                results["poster"] = self._abs(series["coverImage"])
            genres = []
            for value in (series.get("type"), series.get("origin")):
                if value:
                    genres.append(_label(value))
            if series.get("isMature"):
                genres.append("Mature")
            for genre in series.get("genres") or []:
                if isinstance(genre, dict):
                    name = genre.get("name") or (genre.get("genre") or {}).get("slug") or ""
                    genres.append(_EMOJI.sub("", str(name)).strip())
            for tag in series.get("tags") or []:
                if isinstance(tag, dict):
                    name = tag.get("name") or (tag.get("genre") or {}).get("slug") or ""
                    genres.append(_EMOJI.sub("", str(name)).strip())
            genres = [g for g in dict.fromkeys(genres) if g]
            summary = _text_html(series.get("description"))[:200]
            results["msg"] = DEAULT_MSG_FORMAT.format(
                title=results.get("title", ""), status=_status(series.get("status")),
                genres=", ".join(genres) or "N/A", summary=summary or "N/A",
                url=results.get("url", ""))
            team = ((series.get("team") or {}).get("name") if isinstance(series.get("team"), dict) else None) or ""
            found = list(detail.get("chapters") or [])
            total = detail.get("totalPages") or 1
            for extra_page in range(2, min(int(total), 50) + 1):
                more = await self._detail(slug, extra_page)
                if not more:
                    break
                found.extend(more.get("chapters") or [])
            for item in found:
                if not isinstance(item, dict) or item.get("isLocked"):
                    continue
                number = _number(item.get("number"))
                title = " ".join(str(item.get("title") or "").split())
                name = title if title and title != number else f"Chapter {number}"
                chapters.append({
                    "title": name.strip(),
                    "url": f"{self.url}series/comic/{slug}/chapter/{number}",
                    "group": team,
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

    async def _master_key(self, chapter_id: str):
        if not chapter_id:
            return None
        payload = await self.get(f"{self.url}api/fragments/{chapter_id}/key",
                                 rjson=True, headers=self.headers)
        key = payload.get("key") if isinstance(payload, dict) else None
        if not key:
            return None
        try:
            return _b64(str(key))
        except Exception:
            return None

    async def _download(self, url: str) -> bytes:
        resp = await self._call("get", url, headers=self.headers, timeout=30)
        if resp is None or resp.status_code != 200:
            return b""
        return resp.content or b""

    def _stitch(self, layout: dict, tiles: dict) -> Path | None:
        """Reassemble one fragmented page into a JPEG on disk."""
        try:
            from PIL import Image
        except ImportError:
            return None
        try:
            width, height = int(layout["w"]), int(layout["h"])
            canvas = Image.new("RGB", (width, height), "white")
            for rect in layout.get("fragments") or []:
                blob = tiles.get(rect.get("idx"))
                if not blob:
                    continue
                tile = Image.open(io.BytesIO(blob))
                tile.load()
                tile = tile.convert("RGB").resize(
                    (int(rect["w"]) + 1, int(rect["h"]) + 1))
                canvas.paste(tile, (int(rect["x"]), int(rect["y"])))
            folder = Path(tempfile.gettempdir()) / "manhua-frags"
            folder.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha1(
                json.dumps(layout, sort_keys=True).encode()).hexdigest()[:20]
            path = folder / f"{digest}.jpg"
            if not path.exists():
                canvas.save(path, "JPEG", quality=90)
            return path
        except Exception:
            return None

    async def get_pictures(self, url, data=None):
        parts = [p for p in urlparse(url).path.split("/") if p]
        slug = parts[2] if len(parts) > 2 and parts[0] == "series" else ""
        number = parts[4] if len(parts) > 4 and parts[3] == "chapter" else ""
        if not slug or not number:
            return []
        text = await self._rsc(f"{self.url}series/comic/{slug}/chapter/{number}")
        if not text:
            return []
        detail = None
        for value in _flight_values(text):
            detail = _find(value, lambda o: isinstance(o.get("chapter"), dict)
                           and "pages" in o["chapter"])
            if detail is not None:
                break
        if detail is None:
            return []
        pages = (detail.get("chapter") or {}).get("pages") or []
        chapter_id = str((data or {}).get("cid") or "")
        master = None
        if any(isinstance(p, dict) and p.get("fragmentMap") for p in pages):
            master = await self._master_key(chapter_id)
        out = []
        for page in pages:
            if not isinstance(page, dict):
                continue
            if page.get("fragmentMap"):
                out.extend(await self._fragment_page(page, master))
                continue
            if page.get("imageUrl"):
                out.append(self._abs(page["imageUrl"]))
        return [u for u in out if u]

    async def _fragment_page(self, page: dict, master) -> list:
        """One sliced page: a stitched local file when possible, else its tiles."""
        by_index = {}
        for tile in page.get("fragments") or []:
            if isinstance(tile, dict) and tile.get("imageUrl"):
                by_index[tile.get("fragmentIndex")] = self._abs(tile["imageUrl"])
        ordered = [by_index[k] for k in sorted(k for k in by_index if k is not None)]
        if master is None or not page.get("id"):
            return ordered
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            page_key = hmac.new(master, str(page["id"]).encode(), hashlib.sha256).digest()
            raw = AESGCM(page_key).decrypt(
                _b64(str(page.get("fragmentMapIv") or "")),
                _b64(str(page["fragmentMap"])), None)
            layout = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            return ordered
        if not isinstance(layout, dict) or not layout.get("fragments"):
            return ordered
        blobs = {}
        for idx, tile_url in by_index.items():
            data = await self._download(tile_url)
            if data:
                blobs[idx] = data
        path = await to_thread(self._stitch, layout, blobs)
        if path is not None:
            return [path.as_uri()]
        rects = sorted((r for r in layout["fragments"] if isinstance(r, dict)),
                       key=lambda r: (r.get("y") or 0, r.get("x") or 0))
        fallback = [by_index[r.get("idx")] for r in rects if r.get("idx") in by_index]
        return fallback or ordered
