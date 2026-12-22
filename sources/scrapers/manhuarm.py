"""ManhuaRM sites: WordPress listings, sealed reader manifest.

Search/details/chapters are plain HTML (``.mrm-`` theme). Chapter
pages carry one-time reader parameters plus a small JS challenge:
solving it (pure arithmetic) yields the keys to decrypt the sealed
manifest (AES-GCM) and each shuffled page image
(``POST {"m":"img","tk":...}``). Pages are decrypted to temp files
and handed over as ``file://``. ``S:manhuarm/<site>``.
"""

import base64
import hashlib
import json
import os
import re
import tempfile
from asyncio import to_thread
from urllib.parse import quote, quote_plus, urljoin, urlparse

from bs4 import BeautifulSoup

from sources.base.scraper import Scraper
from sources.base.utils import DEAULT_MSG_FORMAT

_U32 = 0xFFFFFFFF
_PARAMS = re.compile(r"const\s+_v9\s*=\s*(\{.*?\});")
_CHALLENGE = re.compile(r"function\s+[\w$]+\(ds,cs,cvs,rkh,rkl\)\{([^}]*)\}")
_CSS_RULE = re.compile(r"#mrm-c1\s*\{([^}]*)\}")
_Z_INDEX = re.compile(r"z-index:\s*(\d+)")
_CSS_KEY = re.compile(r"--mrm-k1:\s*[\"']([0-9a-fA-F]{8})[\"']")
_TOKEN = re.compile(r"Math\.imul|[A-Za-z_$][\w$]*|\d+|>>>|<<|[-+^|&()\[\],]")
_ASSIGN = re.compile(r"(r\[\d\]|r|[A-Za-z_$][\w$]*)\s*=(.*)", re.S)
_IDENT = re.compile(r"[A-Za-z_$][\w$]*")
_ALT_SPLIT = re.compile(r" [/|] ")


def _clean(url: str) -> str:
    parsed = urlparse(url)
    return parsed._replace(path=quote(parsed.path)).geturl()


def _text(node) -> str:
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def _pic(img, base_url: str) -> str:
    if img is None:
        return ""
    for attr in ("data-src", "data-lazy-src", "src"):
        value = (img.get(attr) or "").strip()
        if value:
            if value.startswith("data:"):
                continue
            return value if value.startswith("http") else urljoin(base_url, value)
    return ""


def _status(value) -> str:
    return {"ongoing": "Ongoing", "completed": "Completed", "canceled": "Cancelled",
            "on hold": "Hiatus"}.get(str(value or "").strip().lower(), "N/A")


def _xorshift(seed: int):
    state = (seed & _U32) or 1

    def nxt():
        nonlocal state
        state ^= (state << 13) & _U32
        state ^= state >> 17
        state ^= (state << 5) & _U32
        return state

    return nxt


def _canvas_salt(seed: int) -> int:
    nxt = _xorshift(seed)
    cells = [0] * 16
    for _ in range(24):
        shift = nxt() % 4
        x = nxt() % (16 - shift) + shift
        width = nxt() % 3 + 1
        cell = ((nxt() % 4) << 4) | ((nxt() % 4) << 2) | (nxt() % 4)
        for pixel in range(x, min(x + width, 16)):
            cells[pixel] = cell
    result = 0x811C9DC5
    for cell in cells:
        result = (result * 1664525 + cell + 1013904223) & _U32
    return result


def _unshuffle(data: bytes, seed: int) -> bytes:
    nxt = _xorshift(seed)
    order = list(range(16))
    for i in range(15, 0, -1):
        j = nxt() % (i + 1)
        order[i], order[j] = order[j], order[i]
    source = [0] * 16
    for index, target in enumerate(order):
        source[target] = index
    chunk = len(data) // 16
    out = bytearray()
    for idx in source:
        out += data[idx * chunk:(idx + 1) * chunk]
    out += data[16 * chunk:]
    return bytes(out)


def _top_level(text: str) -> list:
    parts, depth, start = [], 0, 0
    for i, char in enumerate(text):
        if char in "([":
            depth += 1
        elif char in ")]":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(text[start:i].strip())
            start = i + 1
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return parts


class _Challenge:
    """Interpreter for the reader's straight-line challenge function."""

    def __init__(self, salts: dict):
        self.vars = {k: v & _U32 for k, v in salts.items()}
        self.state = [0, 0, 0]
        self.tokens = []
        self.pos = 0

    def run(self, body: str) -> int:
        for statement in body.split(";"):
            text = statement.strip()
            if text.startswith("var "):
                text = text[4:]
            if text.startswith("return "):
                return self._expr(text[7:])
            for part in _top_level(text):
                self._assign(part)
        raise ValueError("challenge has no return")

    def _assign(self, part: str):
        if _IDENT.fullmatch(part):
            return
        match = _ASSIGN.fullmatch(part)
        if not match:
            raise ValueError("unsupported challenge statement")
        target, value = match.group(1), match.group(2).strip()
        if target == "r":
            items = _top_level(value.removeprefix("[").removesuffix("]"))
            for i, item in enumerate(items[:3]):
                self.state[i] = self._expr(item)
        elif target.startswith("r["):
            self.state[int(target[2])] = self._expr(value)
        else:
            self.vars[target] = self._expr(value)

    def _expr(self, text: str) -> int:
        self.tokens = _TOKEN.findall(text)
        if "".join(self.tokens) != re.sub(r"\s+", "", text):
            raise ValueError("unsupported challenge expression")
        self.pos = 0
        value = self._or()
        if self.pos != len(self.tokens):
            raise ValueError("unsupported challenge expression")
        return value

    def _peek(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _take(self, expected=None):
        token = self.tokens[self.pos]
        self.pos += 1
        if expected is not None and token != expected:
            raise ValueError("unsupported challenge expression")
        return token

    def _or(self):
        value = self._xor()
        while self._peek() == "|":
            self._take()
            value = (value | self._xor()) & _U32
        return value

    def _xor(self):
        value = self._and()
        while self._peek() == "^":
            self._take()
            value = (value ^ self._and()) & _U32
        return value

    def _and(self):
        value = self._shift()
        while self._peek() == "&":
            self._take()
            value = (value & self._shift()) & _U32
        return value

    def _shift(self):
        value = self._additive()
        while self._peek() in ("<<", ">>>"):
            operator = self._take()
            amount = self._additive() & 31
            value = ((value << amount) & _U32) if operator == "<<" else (value >> amount)
        return value

    def _additive(self):
        value = self._unary()
        while self._peek() in ("+", "-"):
            operator = self._take()
            other = self._unary()
            value = ((value + other) if operator == "+" else (value - other)) & _U32
        return value

    def _unary(self):
        if self._peek() == "-":
            self._take()
            return (-self._unary()) & _U32
        return self._primary()

    def _primary(self):
        token = self._take()
        if token == "(":
            value = self._or()
            self._take(")")
            return value
        if token == "Math.imul":
            self._take("(")
            left = self._or()
            self._take(",")
            right = self._or()
            self._take(")")
            return (left * right) & _U32
        if token == "r":
            self._take("[")
            index = self._or()
            self._take("]")
            return self.state[index]
        if token[0].isdigit():
            return int(token) & _U32
        if token in self.vars:
            return self.vars[token]
        raise ValueError("unsupported challenge variable")


class _Keys:
    def __init__(self, params: dict, answer: int, split_key: str, base_url: str):
        self.params = params
        self.answer = answer
        self.split_key = split_key
        self.endpoint = params.get("u") or ""
        if self.endpoint and not self.endpoint.startswith("http"):
            self.endpoint = urljoin(base_url, self.endpoint)

    @classmethod
    def from_document(cls, bs, base_url: str):
        script = next((s.get_text() for s in bs.select("script") if "const _v9" in s.get_text()), None)
        if not script:
            return None
        match = _PARAMS.search(script)
        challenge = _CHALLENGE.search(script)
        rule_match = None
        for style in bs.select("style"):
            for found in _CSS_RULE.finditer(style.get_text()):
                rule_match = found
        key_el = bs.select_one("#mrm-d2")
        salt_el = bs.select_one("#mrm-d1")
        if not match or not challenge or rule_match is None or key_el is None or salt_el is None:
            return None
        try:
            params = json.loads(match.group(1))
        except ValueError:
            return None
        rule = rule_match.group(1)
        css_key = _CSS_KEY.search(rule)
        z_index = _Z_INDEX.search(rule)
        if not css_key or not z_index:
            return None
        split_key = (css_key.group(1) + (key_el.get("data-w") or "")).lower()
        dom_salt = ((int(salt_el.get("data-u") or "0", 16) & 0xFFFF) << 16) | (int(key_el.get("data-v") or "0", 16) & 0xFFFF)
        salts = {
            "ds": dom_salt,
            "cs": int(z_index.group(1)),
            "cvs": _canvas_salt(int(params.get("cs") or 0)),
            "rkh": int(split_key[0:8], 16),
            "rkl": int(split_key[8:16], 16),
        }
        answer = _Challenge(salts).run(challenge.group(1))
        return cls(params, answer, split_key, base_url)

    def _proof(self, text: str) -> str:
        return hashlib.sha256(text.encode()).hexdigest()

    def headers(self, base: dict, proof_text: str) -> dict:
        params = self.params
        return {
            **base,
            "X-Requested-With": "XMLHttpRequest",
            "X-Mrm-Sig": str(params.get("g") or ""),
            "X-Mrm-Nonce": str(params.get("n") or ""),
            "X-Mrm-Seed": str(params.get("s") or ""),
            "X-Mrm-Ts": str(params.get("t") or ""),
            "X-Mrm-Proof": self._proof(proof_text),
            "Referer": base.get("Referer", ""),
        }

    def init_headers(self, base: dict) -> dict:
        params = self.params
        return self.headers(base, f"{self.answer}|{params.get('n')}|{params.get('s')}|{self.split_key}|v9-chk")

    def image_headers(self, base: dict, page: dict) -> dict:
        params = self.params
        return self.headers(base, f"{self.answer}|{page.get('ik')}|{page.get('is')}|{params.get('n')}|v9-img")

    def decrypt_init(self, sealed: dict):
        params = self.params
        key = hashlib.sha256(
            f"v9|{params.get('s')}|{self.answer}|{self.split_key}|{params.get('n')}|{params.get('t')}".encode()
        ).digest()
        blob = base64.b64decode(sealed.get("v") or "") + base64.b64decode(sealed.get("w") or "")
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        plain = AESGCM(key).decrypt(base64.b64decode(sealed.get("u") or ""), blob, None)
        return json.loads(plain.decode("utf-8"))

    def decrypt_image(self, body: bytes, page: dict) -> bytes:
        params = self.params
        key = hashlib.sha256(
            f"v9-ib|{self.answer}|{page.get('ik')}|{page.get('is')}|{self.split_key}|{params.get('n')}".encode()
        ).digest()
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        plain = AESGCM(key).decrypt(body[0:12], body[28:] + body[12:28], None)
        return _unshuffle(plain, self.answer ^ int(page.get("is") or 0))


def _ext_of(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:4] == b"\x89PNG":
        return "png"
    if data[:4] == b"RIFF":
        return "webp"
    if data[:3] == b"GIF":
        return "gif"
    return "jpg"


class ManhuarmWebs(Scraper):
    def __init__(self, base_url: str = "", sf: str = ""):
        super().__init__()
        self.url = base_url.rstrip("/") + "/"
        self.sf = sf or "manhuarm"
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Referer": self.url,
        }

    def _abs(self, url: str) -> str:
        return _clean(urljoin(self.url, url)) if url else ""

    def _cards(self, content: str):
        bs = BeautifulSoup(content, "html.parser")
        results, seen = [], set()
        for item in bs.select(".mrm-results__grid .mrm-r-item"):
            link = item.select_one("a.mrm-r-item__link")
            if link is None or not link.get("href"):
                continue
            url = urljoin(self.url, link["href"].strip())
            if url in seen:
                continue
            seen.add(url)
            title = _text(item.select_one(".mrm-r-item__title")) or (link.get("title") or "").strip()
            poster = _pic(item.select_one(".mrm-r-item__art img"), self.url)
            results.append({
                "title": " ".join(title.split()),
                "url": url,
                "poster": self._abs(poster) if poster else None,
            })
        return results

    async def search(self, query: str = ""):
        content = await self.get(
            f"{self.url}?s={quote_plus(query)}&post_type=wp-manga", headers=self.headers)
        return self._cards(content) if content else []

    async def get_chapters(self, data, page: int = 1):
        results = data
        content = await self.get(results["url"], headers=self.headers)
        chapters = []
        if content:
            bs = BeautifulSoup(content, "html.parser")
            heading = bs.select_one("h1.mrm-hero__title, h1")
            if heading and _text(heading):
                results["title"] = _text(heading)
            if not results.get("poster"):
                poster = _pic(bs.select_one(".mrm-hero__cover img"), self.url)
                if poster:
                    results["poster"] = self._abs(poster)

            def summary_item(label: str) -> str:
                for item in bs.select(".post-content_item"):
                    head = item.select_one(".summary-heading")
                    if head is not None and _text(head) == label:
                        return _text(item.select_one(".summary-content"))
                return ""

            author = ", ".join(_text(a) for a in bs.select(".author-content a"))
            artist = ", ".join(_text(a) for a in bs.select(".artist-content a"))
            genres = []
            for selector in (".mrm-genres__list a", ".tags-content a"):
                genres += [_text(a) for a in bs.select(selector)]
            type_name = summary_item("Type")
            if type_name:
                genres.append(type_name)
            genres = [g for g in dict.fromkeys(g.lower() for g in genres if g)]
            summary = _text(bs.select_one(".summary__content"))
            alt_el = bs.select_one("#mrm-hero-alt-text")
            if alt_el is not None:
                alts = [a.strip() for a in _ALT_SPLIT.split(_text(alt_el)) if a.strip()]
                if alts:
                    summary = (summary + "\n\nAlternative titles: " + ", ".join(alts)).strip()
            if author or artist:
                who = f"Author: {author}" if author else ""
                if artist:
                    who = (who + ", Artist: " + artist) if who else "Artist: " + artist
                summary = (who + " - " + summary) if summary else who
            results["msg"] = DEAULT_MSG_FORMAT.format(
                title=results.get("title", ""), status=_status(summary_item("Status")),
                genres=", ".join(genres) or "N/A",
                summary=" ".join(summary.split())[:200] or "N/A", url=results["url"])
            seen = set()
            for item in bs.select("li.wp-manga-chapter"):
                link = item.select_one("a[href]")
                if link is None or not link.get("href"):
                    continue
                url = urljoin(self.url, link["href"].strip())
                if url in seen:
                    continue
                seen.add(url)
                name = _text(link)
                title, group = name, ""
                if title.endswith(")") and " (" in title:
                    title, _, group = title[:-1].rpartition(" (")
                    title, group = title.strip(), group.strip()
                chapters.append({"title": title, "url": url, "group": group})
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

    async def _post_raw(self, url: str, payload: dict, headers: dict):
        def send():
            return self.session.post(url, json=payload, headers=headers, timeout=60)

        return await to_thread(send)

    async def get_pictures(self, url, data=None):
        content = await self.get(url, headers=self.headers)
        if not content:
            return []
        bs = BeautifulSoup(content, "html.parser")
        try:
            keys = _Keys.from_document(bs, self.url)
        except Exception:
            return []
        if keys is None or not keys.endpoint:
            return []
        base_headers = {**self.headers, "Referer": url, "Accept": "application/json"}
        resp = await self._post_raw(
            keys.endpoint,
            {"m": "init", "p": keys.params.get("p")},
            keys.init_headers(base_headers))
        if resp is None or resp.status_code != 200:
            return []
        try:
            sealed = resp.json()
            manifest = keys.decrypt_init(sealed)
        except Exception:
            return []
        pages = [p for p in manifest.get("m") or [] if isinstance(p, dict)]
        pages.sort(key=lambda p: p.get("i") or 0)
        folder = os.path.join(tempfile.gettempdir(), "manhua-mrm")
        os.makedirs(folder, exist_ok=True)
        out = []
        for page in pages:
            try:
                resp = await self._post_raw(
                    keys.endpoint,
                    {"m": "img", "tk": page.get("tk")},
                    keys.image_headers(base_headers, page))
                if resp is None or resp.status_code != 200:
                    continue
                image = keys.decrypt_image(resp.content, page)
            except Exception:
                continue
            if not image:
                continue
            path = os.path.join(folder, f"{hashlib.sha256(image).hexdigest()[:24]}.{_ext_of(image)}")
            if not os.path.exists(path):
                with open(path, "wb") as handle:
                    handle.write(image)
            out.append("file://" + path)
        return out
