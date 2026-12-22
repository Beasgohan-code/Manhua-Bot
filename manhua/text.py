"""Chapter numbers, titles, file names and the user's templates."""

from __future__ import annotations

import hashlib
import html
import re
from typing import Any
from urllib.parse import urlsplit

_WORD = (
    r"(?:chapters?|chap|ch|episodes?|epis[oó]dio|episodio|ep|cap[ií]tulos?|cap|"
    r"chapitre|chương|kapitel|глава|issue)"
)
_AFTER_WORD = re.compile(r"(?<![a-z])" + _WORD + r"[\s.:#_\-]*?(\d+(?:[.\-_]\d{1,3})?)(?!\d)", re.IGNORECASE)
_HASH = re.compile(r"#\s*(\d+(?:\.\d+)?)")
_SKIP = re.compile(r"\b(?:vol(?:ume)?|season|s|part|v)[\s.\-_]*\d+(?:\.\d+)?", re.IGNORECASE)
_ANY = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)(?!\w)")


def digest(text: str, size: int = 10) -> str:
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:size]


def esc(value: Any) -> str:
    return html.escape(str(value if value is not None else ""), quote=False)


def cut(text: str, size: int) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= size else text[: max(1, size - 1)].rstrip(" -,.:") + "…"


# ------------------------------------------------------------------ chapter numbers
def _number(text: str) -> float | None:
    try:
        return round(float(text.replace("-", ".").replace("_", ".")), 3)
    except ValueError:
        return None


def parse_number(title: str, url: str = "") -> float | None:
    """Chapter number from a title such as ``Vol. 3 Ch. 12.5 - Name``, else from the link."""
    title = title or ""
    found = _AFTER_WORD.search(title) or _HASH.search(title)
    if found:
        return _number(found.group(1))
    found = _ANY.search(_SKIP.sub(" ", title))
    if found:
        return _number(found.group(1))
    parts = [part for part in (url or "").split("?")[0].rstrip("/").split("/") if part][-2:]
    for part in reversed(parts):
        found = _AFTER_WORD.search(part)
        if found:
            return _number(found.group(1))
    return None


def num(value: float | None, pad: int = 0) -> str:
    """``12.0`` -> ``12``; with ``pad=3`` -> ``012``."""
    if value is None:
        return "?"
    whole, _, rest = f"{value:.3f}".rstrip("0").rstrip(".").partition(".")
    return whole.zfill(pad) + (f".{rest}" if rest else "")


def num_range(numbers: list[float | None], pad: int = 0) -> str:
    known = sorted({n for n in numbers if n is not None})
    if not known:
        return "?"
    return num(known[0], pad) if len(known) == 1 else f"{num(known[0], pad)} ~ {num(known[-1], pad)}"


def parse_picks(text: str) -> list[tuple]:
    """``1-5, 8, 10-`` -> [(1, 5), (8, 8), (10, inf)]"""
    out = []
    for part in re.split(r"[,;\s]+", re.sub(r"\s*(?:-|–|to|\.\.)\s*", "-", text.strip().lower())):
        found = re.fullmatch(r"(\d+(?:\.\d+)?)(-)?(\d+(?:\.\d+)?)?", part)
        if not found:
            continue
        low = float(found.group(1))
        high = float(found.group(3)) if found.group(3) else (float("inf") if found.group(2) else low)
        out.append((min(low, high), max(low, high)))
    return out


# ------------------------------------------------------------------ titles
_NOISE = re.compile(r"\b(?:manhwa|manhua|manga|webtoon|comic|raw|official|remake|colou?red)\b", re.IGNORECASE)


def norm_title(title: str) -> str:
    """The same series on different sites gives the same text."""
    text = re.sub(r"[’'`´]", "", (title or "").lower())
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", text).strip() or text
    base = re.sub(r"[\W_]+", " ", text).strip()
    return re.sub(r"\s+", " ", _NOISE.sub(" ", base)).strip() or base


def title_from_url(url: str) -> str:
    parts = [p for p in urlsplit(url).path.split("/") if p]
    best = max(parts, key=lambda p: (p.count("-") + p.count("_"), len(p)), default="")
    best = re.sub(r"\.\w{2,5}$", "", best)
    best = re.sub(r"[-_]+[0-9a-f]{8}$", "", best)
    words = [w for w in re.split(r"[-_+]+", best) if w]
    return " ".join(w if w.isdigit() else w.capitalize() for w in words) or url


# ------------------------------------------------------------------ files other people post
_ENDING = re.compile(r"\.(?:pdf|cbz|cbr|zip|epub)$", re.IGNORECASE)
_AD = re.compile(r"@\w+|(?:https?://|t\.me/)\S+", re.IGNORECASE)
_SPAN = re.compile(
    r"(?<![a-z])" + _WORD + r"[\s.:#\-]*?(\d+(?:\.\d+)?)(?:\s*(?:-|–|~|to)\s*(\d+(?:\.\d+)?))?(?![\d.]*\d)", re.IGNORECASE)
_BOXED = re.compile(r"[\[(]\s*(\d+(?:\.\d+)?)(?:\s*[-–~]\s*(\d+(?:\.\d+)?))?\s*[\])]")
_LAST = re.compile(r"[\s\-–]+(\d+(?:\.\d+)?)(?:\s*[-–~]\s*(\d+(?:\.\d+)?))?\s*$")


def read_post(name: str, caption: str = "") -> tuple:
    """(title, first chapter, last chapter) from the name of a file, else from its caption."""
    title, low, high = _read_name(_ENDING.sub("", (name or "").strip()))
    if low is None or not title:
        lines = [strip_tags(line) for line in (caption or "").splitlines() if line.strip()]
        first = _read_name(lines[0])[0] if lines else ""
        if low is None:
            title, (_, low, high) = first or title, _read_name(" ".join(lines))
        title = title or first
    return title, low, high


def _read_name(text: str) -> tuple:
    text = re.sub(r"\s+", " ", _AD.sub(" ", text).replace("_", " ")).strip()
    found = _SPAN.search(text) or _BOXED.search(text) or _LAST.search(text)
    if not found:
        return _bare(text), None, None
    low = float(found.group(1))
    high = float(found.group(2)) if found.group(2) else low
    return _bare(text[:found.start()] + " " + text[found.end():]), min(low, high), max(low, high)


def _bare(text: str) -> str:
    text = re.sub(r"\[[^\]]*\]|\([^)]*\)|\{[^}]*\}", " ", text)
    return re.sub(r"\s+", " ", text).strip(" -–|·:.,~[](){}")


# ------------------------------------------------------------------ what scrapers write as info
_FIELD = re.compile(
    r"(?:<b>|\*\*)\s*([A-Za-z ]{3,20}?)\s*:?\s*(?:</b>|\*\*)\s*:?\s*(?:<code>|`)?\s*(.*?)\s*(?:</code>|`|$)", re.MULTILINE)
_QUOTE = re.compile(r"<blockquote[^>]*>(.*?)</blockquote>", re.DOTALL)


def read_info(message: str) -> dict[str, str]:
    """Status, genres, summary... out of the text block a scraper prepares."""
    out: dict[str, str] = {}
    for key, value in _FIELD.findall(message or ""):
        value = strip_tags(value)
        if value and value.lower() not in ("n/a", "none", "unknown", "?", "none..."):
            out[key.strip().lower()] = value
    out.pop("url", None)
    quotes = [strip_tags(q) for q in _QUOTE.findall(message or "")]
    summary = max(quotes, key=len, default="")
    if len(summary) > 40:
        out["summary"] = summary
    return out


def strip_tags(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


# ------------------------------------------------------------------ templates
DEFAULT_NAME = "{manga} - Ch {num}"
DEFAULT_CAPTION = "<b>{manga}</b>\n<blockquote>Chapter {num} · {pages} pages · {size}</blockquote>"
DEFAULT_UPDATE = "<b>{manga}</b>\n<blockquote>Chapter {num} is out!</blockquote>\n<a href=\"{link}\">Read it now</a>"

# Names used by the three bots this one grew out of keep working in templates.
ALIASES = {
    "manga_title": "manga", "manga_name": "manga", "title": "manga", "name": "manga",
    "chapter": "num", "chapter_num": "num", "chapter_number": "num", "chap_no": "num", "chap_num": "num",
    "episode": "num", "episode_number": "num", "episode_num": "num", "number": "num",
    "chap_title": "chapter_title", "chapter_name": "chapter_title", "ch_num": "num", "ep_num": "num",
    "chapter_link": "link", "url": "link", "post": "link", "read_link": "link", "read_url": "link",
    "channel_link": "channel_url", "file_name": "file", "quality": "quality",
}
FIELDS = {
    "manga": "title of the manga", "num": "chapter number, or a range", "chapter_title": "the site's chapter title",
    "source": "site", "pages": "number of pages", "size": "file size", "format": "PDF or CBZ",
    "group": "scanlation group", "date": "today's date", "channel": "channel name", "link": "link to the post",
}
_SLOT = re.compile(r"\{([a-z_]+)\}", re.IGNORECASE)


def fill(template: str, values: dict[str, Any], escape: bool = True) -> str:
    """Fill a user's template. Unknown names stay as they are instead of failing."""

    def one(match: re.Match) -> str:
        key = match.group(1).lower()
        key = key if key in values else ALIASES.get(key, key)
        if key not in values:
            return match.group(0)
        value = "" if values[key] is None else str(values[key])
        return html.escape(value, quote=True) if escape else value

    return _SLOT.sub(one, template)


def file_name(template: str, values: dict[str, Any], limit: int = 0) -> str:
    """A name every system accepts. ``limit`` shortens the title, not the chapter number."""
    if limit:
        rest = fill(template, {**values, "manga": ""}, escape=False)
        values = {**values, "manga": cut(str(values.get("manga", "")), max(8, limit - len(rest))).rstrip("…")}
    name = fill(template, values, escape=False)
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    while len(name.encode()) > 180:
        name = name[:-1]
    return name.strip(" .") or "chapter"


def size_text(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit in ("B", "KB") else f"{size:.1f} {unit}"
        size /= 1024
    return ""


def duration(seconds: float) -> str:
    seconds = int(max(0, seconds))
    parts = []
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if seconds >= size:
            parts.append(f"{seconds // size}{unit}")
            seconds %= size
    if seconds or not parts:  # keep the seconds: "1m 5s", not a bare "1m"
        parts.append(f"{seconds}s")
    return " ".join(parts[:3])


def parse_duration(text: str) -> int | None:
    """``30`` or ``30d`` -> days, ``12h``, ``45m``; ``0`` or ``forever`` -> -1. In seconds."""
    text = text.strip().lower()
    if text in ("0", "forever", "life", "lifetime", "permanent"):
        return -1
    found = re.fullmatch(r"(\d+)\s*([a-z]*)", text)
    if not found:
        return None
    unit = found.group(2)[:1] if found.group(2)[:2] != "mo" else "o"
    size = {"": 86400, "d": 86400, "h": 3600, "m": 60, "w": 604800, "o": 2592000, "y": 31536000}.get(unit)
    return int(found.group(1)) * size if size else None
