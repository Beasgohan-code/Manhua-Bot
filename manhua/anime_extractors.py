"""Embed-player stream extractors for anime episode pages.

Ported from the public anime-downloader ecosystem researched Dec 2026 —
ani-cli v5 (HiAnime/ZokoAnime flow), AnimeDL's megacloud extractor
(weeb-cli port) and animdl's gogoplay encrypt-ajax extractor:

- MegaCloud family (megacloud.tv/.blog, megaplay.buzz, vidwish.live):
  the embed page carries a per-view token; ``getSources?id=..&_k=..`` then
  returns either a plain source list or an AES-ECB encrypted blob. The key
  rotates and is published by the community (chained key repos, cached 1h);
  "e-1" embeds also carry a client key on the page itself, which decrypts
  via an LCG + shuffle with no external key at all.
- GogoPlay (gogoanime mirrors): the page carries (container|videocontent)
  numeric keys; the encrypted data-value decrypts into encrypt-ajax params
  whose response decrypts into the source list (480p/720p/1080p...).

Everything here is sync and best-effort (callers run us in worker threads):
any failure returns empty so the caller can fall back to yt-dlp / the
embed page itself.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import time
from typing import Any
from urllib.parse import urlsplit

import requests

log = logging.getLogger("anime.extractors")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) rv:130.0 Gecko/20100101 Firefox/130.0")
_HEADERS = {"User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8"}

# Community megacloud key repos rotate (the original ryanwtf88 repo was
# deleted in 2026 and silently broke decryption everywhere) — chain mirrors,
# any one answering with a plausible key is enough.
KEY_URLS = [
    "https://raw.githubusercontent.com/itzzzme/megacloud-keys/refs/heads/main/key.txt",
    "https://raw.githubusercontent.com/itzrihan/megacloud-keys/refs/heads/main/key.txt",
    "https://cdn.jsdelivr.net/gh/itzzzme/megacloud-keys@main/key.txt",
    "https://raw.githubusercontent.com/ryanwtf88/megacloud-keys/refs/heads/master/key.txt",
]
_KEY_TTL = 3600
_cached_key: str | None = None
_key_at = 0.0


_RETRY_STATUSES = (429, 500, 502, 503, 504)
_MAX_BYTES = 8_000_000


def _retry_delay(resp) -> float:
    headers = getattr(resp, "headers", None) or {}
    try:
        raw = headers.get("Retry-After") or headers.get("retry-after")
    except Exception:
        raw = None
    if raw:
        try:
            return max(0.0, min(float(str(raw).strip()), 3.0))
        except ValueError:
            pass
    return 0.25


def _get(url: str, headers: dict | None = None, timeout: int = 15):
    """Extractor fetch with one retry on transient errors/5xx (honouring
    Retry-After), split connect/read timeouts and a body-size cap."""
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return None
    limit = tuple(timeout) if isinstance(timeout, (tuple, list)) else (min(5, timeout), timeout)
    for attempt in (0, 1):
        try:
            resp = requests.get(url, headers=headers or _HEADERS, timeout=limit)
        except Exception as exc:
            log.debug("extractor GET %s failed: %r", url, exc)
            if attempt == 0:
                time.sleep(0.25)
                continue
            return None
        status = getattr(resp, "status_code", None)
        if status in _RETRY_STATUSES and attempt == 0:
            time.sleep(_retry_delay(resp))
            continue
        if status != 200:
            return None
        headers_resp = getattr(resp, "headers", None) or {}
        try:
            declared = int(headers_resp.get("Content-Length")
                           or headers_resp.get("content-length") or 0)
        except (TypeError, ValueError, AttributeError):
            declared = 0
        content = getattr(resp, "content", None)
        if declared > _MAX_BYTES or (isinstance(content, (bytes, bytearray))
                                     and len(content) > _MAX_BYTES):
            log.debug("extractor GET %s page too large, skipped", url)
            return None
        return resp
    return None


# --------------------------------------------------------------------- AES
def _aes_ecb_decrypt(data: bytes, key: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    decryptor = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    return _pkcs7_unpad(decryptor.update(data) + decryptor.finalize())


def _pkcs7_unpad(data: bytes) -> bytes:
    if not data:
        return data
    pad = data[-1]
    if 1 <= pad <= 16 and data.endswith(bytes([pad]) * pad):
        return data[:-pad]
    return data.rstrip(b"\x00")


def _aes_cbc_decrypt(data: bytes, key: bytes, iv: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    return _pkcs7_unpad(decryptor.update(data) + decryptor.finalize())


def _aes_cbc_encrypt(data: bytes, key: bytes, iv: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    pad = 16 - (len(data) % 16)
    data = data + bytes([pad]) * pad
    encryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return encryptor.update(data) + encryptor.finalize()


# ------------------------------------------------------------- megacloud key
def _plausible_key(text: Any) -> str:
    """Accept only tokens that could be an AES key: 16/24/32 raw chars, or
    32/48/64 hex chars, single token, no markup. Anything else (a 404 page,
    an error string) is rejected instead of being cached for an hour and
    silently breaking every encrypted source until the TTL expires."""
    if not isinstance(text, str) or not text.strip():
        return ""
    key = text.strip().splitlines()[0].strip()
    if not key or any(ch.isspace() for ch in key) or "<" in key or "/" in key:
        return ""
    if len(key) in (16, 24, 32):
        return key
    if len(key) in (48, 64) and all(ch in "0123456789abcdefABCDEF" for ch in key):
        return key
    return ""


def _decryption_key() -> str | None:
    """Rotating megacloud key, tried across the whole KEY_URLS chain (1h cache)."""
    global _cached_key, _key_at
    now = time.time()
    if _cached_key and now - _key_at < _KEY_TTL:
        return _cached_key
    for url in KEY_URLS:
        resp = _get(url, timeout=12)
        if resp is None:
            continue
        key = _plausible_key(getattr(resp, "text", ""))
        if key:
            _cached_key, _key_at = key, now
            return key
    return _cached_key


def _decrypt_sources(encrypted: str, key: str):
    """AES-ECB decrypt a megacloud sources blob (key as utf-8, then as hex)."""
    try:
        raw = base64.b64decode(encrypted)
    except Exception:
        return None
    candidates = []
    kb = key.encode("utf-8", "ignore")
    if len(kb) in (16, 24, 32):
        candidates.append(kb)
    try:
        hb = bytes.fromhex(key)
        if len(hb) in (16, 24, 32):
            candidates.append(hb)
    except ValueError:
        pass
    for key_bytes in candidates:
        try:
            plain = _aes_ecb_decrypt(raw, key_bytes)
            parsed = json.loads(plain.decode("utf-8"))
            if isinstance(parsed, list):
                return parsed
        except Exception:
            continue
    return None


# --------------------------------------------------------------- token hunt
def _extract_token(html: str) -> str:
    if not html:
        return ""
    m = re.search(r'<meta[^>]*name=["\']_gg_fb["\'][^>]*content=["\']([^"\']+)["\']', html)
    if m:
        return m.group(1)
    m = re.search(r'<meta[^>]*content=["\']([^"\']+)["\'][^>]*name=["\']_gg_fb["\']', html)
    if m:
        return m.group(1)
    m = re.search(r'data-dpi=["\']([^"\']+)["\']', html)
    if m:
        return m.group(1)
    m = re.search(r'<script[^>]*nonce=["\']([^"\']{10,})["\']', html)
    if m:
        return m.group(1)
    m = re.search(r'window\.\w+\s*=\s*["\']([a-zA-Z0-9_-]{10,})["\']', html)
    if m:
        return m.group(1)
    m = re.search(r'data-k\s*=\s*["\']([a-zA-Z0-9_-]{10,})["\']', html)
    return m.group(1) if m else ""


# ------------------------------------------------------------- megacloud core
def megacloud_stream(embed_url: str, referer: str = "") -> str:
    """Resolve a MegaCloud-family embed page to its master m3u8 ("" on failure)."""
    try:
        return _megacloud_stream(embed_url, referer)
    except Exception as exc:
        log.debug("megacloud %s failed: %r", embed_url, exc)
        return ""


def _megacloud_stream(embed_url: str, referer: str) -> str:
    m = re.search(r"/([^/?]+)\?", embed_url)
    source_id = m.group(1) if m else ""
    m_base = re.match(r"^(https?://[^/]+(?:/[^/]+){0,3})", embed_url)
    base_url = m_base.group(1) if m_base else ""
    if source_id and base_url:
        page = _get(embed_url + ("&" if "?" in embed_url else "?") + "autoPlay=0",
                    headers={**_HEADERS, "Referer": referer or embed_url.rsplit("/", 2)[0] + "/"})
        token = _extract_token(page.text if page else "")
        if token:
            data = _get_json(f"{base_url}/getSources?id={source_id}&_k={token}",
                             headers={**_HEADERS, "X-Requested-With": "XMLHttpRequest",
                                      "Referer": f"{base_url}/{source_id}"})
            url = _file_from_sources(data)
            if url:
                return url
    keyless = _keyless_sources(embed_url)
    url = _file_from_sources(keyless)
    return url


def _get_json(url: str, headers: dict | None = None):
    resp = _get(url, headers=headers)
    if resp is None:
        return None
    try:
        return resp.json()
    except ValueError:
        return None


def _usable_file(u: Any) -> str:
    """A playable-looking absolute URL, or "" — rejects javascript:/data:/
    relative junk that would only fail later, less clearly."""
    if not isinstance(u, str):
        return ""
    u = u.strip().strip("\"'")
    if u.startswith("//"):
        u = "https:" + u
    return u if u.lower().startswith(("http://", "https://")) else ""


def _file_from_sources(data) -> str:
    """First usable stream URL in a getSources payload. Every entry is tried
    (the first source is often empty or an ad slot), media-extension URLs
    win, and anything that is not an absolute http(s) URL is rejected."""
    if not isinstance(data, dict):
        return ""
    candidates: list[str] = []
    if isinstance(data.get("file"), str) and data["file"]:
        candidates.append(data["file"])
    sources = data.get("sources")
    if isinstance(sources, list):
        for item in sources:
            if isinstance(item, dict):
                for field in ("file", "url", "src"):
                    if item.get(field):
                        candidates.append(str(item[field]))
                        break
            elif isinstance(item, str):
                candidates.append(item)
    elif isinstance(sources, dict):
        for field in ("file", "url", "src"):
            if sources.get(field):
                candidates.append(str(sources[field]))
                break
    elif isinstance(sources, str) and sources:
        key = _decryption_key()
        decrypted = _decrypt_sources(sources, key) if key else None
        for item in decrypted or []:
            if isinstance(item, dict) and item.get("file"):
                candidates.append(str(item["file"]))
        if not candidates:
            candidates.append(sources)  # maybe a plain URL after all
    first_usable = ""
    for cand in candidates:
        u = _usable_file(cand)
        if not u:
            continue
        if not first_usable:
            first_usable = u
        if u.lower().split("?", 1)[0].endswith((".m3u8", ".mp4", ".webm")):
            return u
    return first_usable


# ------------------------------------------- keyless e-1 path (no key repo)
def _hash_str(key: str) -> int:
    kv = 0
    for ch in key:
        kv = (kv * 31 + ord(ch)) & 0xFFFFFFFF
    return kv


def _lcg(n: int) -> int:
    return (n * 1103515245 + 12345) & 0x7FFFFFFF


def _keyless_sources(embed_url: str):
    """MegaCloud 'e-1' embeds decrypt with the client key on the page itself:
    LCG shift + key-sorted unshuffle. Works even when every key repo is dead."""
    sid_m = re.search(r"e-1/([a-zA-Z0-9]+)", embed_url)
    if not sid_m:
        return None
    sid = sid_m.group(1)
    for host in ("https://megacloud.tv", "https://megacloud.blog"):
        try:
            url = re.sub(r"^https?://megacloud\.(?:tv|blog)", host, embed_url)
            page = _get(url)
            html = page.text if page else ""
            m = re.search(r'([a-zA-Z0-9]{48})|x: "([a-zA-Z0-9]{16})", y: "([a-zA-Z0-9]{16})", z: "([a-zA-Z0-9]{16})"}', html)
            if not m:
                continue
            client_key = m.group(1) or "".join(x for x in m.groups()[1:] if x)
            data = _get_json(f"{host}/embed-2/v3/e-1/getSources?id={sid}&_k={client_key}",
                             headers={**_HEADERS, "Referer": url})
            if not isinstance(data, dict):
                continue
            if isinstance(data.get("sources"), str):
                decoded = _lcg_unshuffle(data["sources"], client_key)
                if decoded is None:
                    continue
                if isinstance(decoded, dict):
                    if decoded.get("sources"):
                        data["sources"] = decoded["sources"]
                else:
                    data["sources"] = decoded
            return data if data.get("sources") else None
        except Exception as exc:
            log.debug("keyless megacloud %s failed: %r", host, exc)
            continue
    return None


def _lcg_unshuffle(text: str, client_key: str):
    chars = list(text)
    cur = _hash_str(client_key)
    out = []
    for ch in chars:
        cur = _lcg(cur)
        out.append(chr((ord(ch) - 32 - (cur % 95)) % 95 + 32))
    if not client_key:
        return _json_or_none("".join(out))
    arr_count = len(out) // len(client_key)
    arrays = [[""] * len(client_key) for _ in range(arr_count)]
    order = sorted(range(len(client_key)), key=lambda i: client_key[i])
    p2 = 0
    for idx in order:
        for a in range(arr_count):
            if p2 < len(out):
                arrays[a][idx] = out[p2]
                p2 += 1
    flat = "".join(x for row in arrays for x in row)
    return _json_or_none("".join(out)) or _json_or_none(flat)


def _json_or_none(text: str):
    try:
        return json.loads(text)
    except Exception:
        return None


# ------------------------------------------------- megaplay/vidwish fallback
def megaplay_stream(ep_id: str, mode: str = "sub") -> str:
    """Direct route via megaplay.buzz / vidwish.live stream pages (no token,
    no AES): page data-id -> getSources JSON -> plain m3u8."""
    mode = "sub" if mode != "dub" else "dub"
    for domain, tld in (("megaplay", "buzz"), ("vidwish", "live")):
        try:
            origin = f"https://{domain}.{tld}/"
            page = _get(f"{origin}stream/s-2/{ep_id}/{mode}",
                        headers={**_HEADERS, "Referer": origin})
            if page is None:
                continue
            m = re.search(r'data-id=["\'](\d+)["\']', page.text)
            if not m:
                continue
            data = _get_json(f"{origin}stream/getSources?id={m.group(1)}",
                             headers={**_HEADERS, "X-Requested-With": "XMLHttpRequest",
                                      "Referer": origin})
            url = _file_from_sources(data)
            if url:
                return url
        except Exception as exc:
            log.debug("megaplay %s failed: %r", domain, exc)
            continue
    return ""


# ------------------------------------------------------------- gogoplay AES
def gogoplay_streams(embed_url: str) -> list[str]:
    """animdl's gogoplay encrypt-ajax extractor: page keys -> decrypt the
    data-value into ajax params -> decrypt the ajax response source list.
    Returns stream URLs best quality first."""
    try:
        return _gogoplay_streams(embed_url)
    except Exception as exc:
        log.debug("gogoplay %s failed: %r", embed_url, exc)
        return []


def _gogoplay_streams(embed_url: str) -> list[str]:
    resp = _get(embed_url)
    if resp is None:
        return []
    content = resp.content or b""
    host = f"https://{urlsplit(embed_url).netloc}/"
    keys = re.findall(rb"(?:container|videocontent)-(\d+)", content)
    if len(keys) < 3:
        return []
    enc_key, iv, dec_key = keys[0], keys[1], keys[2]
    m_data = re.search(rb'data-value="(.+?)"', content)
    if not m_data:
        return []
    m_id = re.search(r"id=([^&]+)", embed_url)
    content_id = m_id.group(1) if m_id else ""

    def decrypt(data: bytes, key: bytes) -> bytes:
        return _aes_cbc_decrypt(base64.b64decode(data), key, iv).strip(bytes(range(0x11)))

    def encrypt(data: str) -> str:
        return base64.b64encode(_aes_cbc_encrypt(data.encode(), enc_key, iv)).decode()

    component = decrypt(m_data.group(1), enc_key).decode("utf-8", "ignore") \
        + f"&id={encrypt(content_id)}&alias={content_id}"
    component = component.split("&", 1)[1] if "&" in component else component
    ajax = _get(host + "encrypt-ajax.php?" + component,
                headers={**_HEADERS, "X-Requested-With": "XMLHttpRequest"})
    if ajax is None:
        return []
    try:
        payload = json.loads(decrypt(str(ajax.json().get("data", "")).encode(), dec_key)
                             .decode("utf-8", "ignore"))
    except Exception:
        return []
    if not isinstance(payload, dict):
        return []
    found: list[tuple[int, str]] = []
    for bucket in ("source", "source_bk"):
        for item in payload.get(bucket, []) or []:
            if not isinstance(item, dict):
                continue
            url = str(item.get("file") or "")
            if not url:
                continue
            m_q = re.search(r"(\d+)\s*P", str(item.get("label", "")), re.I)
            found.append((int(m_q.group(1)) if m_q else 0, url))
    found.sort(key=lambda p: -p[0])
    out: list[str] = []
    for _q, u in found:
        if u not in out:
            out.append(u)
    return out


# ------------------------------------------------------------------ dispatch
def _is_megacloud(url: str) -> bool:
    low = url.lower()
    host = urlsplit(url).netloc.lower()
    return ("megacloud" in host or "megaplay" in host or "vidwish" in host
            or "getSources" in url or "embed-2" in low)


def _is_gogoplay(url: str) -> bool:
    host = urlsplit(url).netloc.lower()
    return "gogoplay" in host or "gogocdn" in host


def resolve_embed(embed_url: str, referer: str = "") -> list[str]:
    """Run the right extractor for a known embed host. Unknown hosts cost
    nothing (no network call) and return []."""
    if not isinstance(embed_url, str) or not embed_url.strip().startswith(("http://", "https://")):
        return []
    embed_url = embed_url.strip()
    if _is_gogoplay(embed_url):
        return gogoplay_streams(embed_url)
    if _is_megacloud(embed_url):
        url = megacloud_stream(embed_url, referer)
        return [url] if url else []
    return []


def deepen(found: list[str], referer: str = "") -> list[str]:
    """Replace dead-end embed URLs with the streams they resolve to.

    Only pays the network cost when the harvested list has no direct media
    URL yet; resolved streams go first, original embeds stay as fallback."""
    found = [u.strip() for u in (found or []) if isinstance(u, str) and u.strip()]
    if not found:
        return []
    direct = [u for u in found
              if u.lower().split("?")[0].endswith((".m3u8", ".mp4", ".webm"))]
    if direct:
        return found
    resolved: list[str] = []
    tried = 0
    for url in found:
        if tried >= 3 or not url.startswith("http"):
            continue
        if not (_is_megacloud(url) or _is_gogoplay(url)):
            continue
        tried += 1
        for stream in resolve_embed(url, referer):
            usable = _usable_file(stream)
            if usable and usable not in resolved:
                resolved.append(usable)
    if not resolved:
        return found
    return resolved + [u for u in found if u not in resolved]
