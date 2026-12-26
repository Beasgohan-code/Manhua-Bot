"""Downloading pages and turning them into PDF and CBZ files.

Pages are written to disk one by one and the PDF is written as a stream, so even a merge of
many long chapters needs little memory. JPEG pages go into the file untouched.
"""

from __future__ import annotations

import asyncio
import io
import logging
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit
from xml.sax.saxutils import escape as xml_escape

from curl_cffi.requests import AsyncSession
from PIL import Image, ImageDraw, ImageFilter, ImageOps

try:  # some sites serve AVIF/HEIC pages, which Pillow cannot read on its own
    import pillow_avif  # noqa: F401
except Exception:
    pass
try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    pillow_heif.register_avif_opener()
except Exception:
    pass

import config
from . import memguard

log = logging.getLogger("files")
Image.MAX_IMAGE_PIXELS = 300_000_000

PAGE_WIDTH = 600.0  # every PDF page is this wide, so scrolling does not jump
MAX_SIDE = 14_000   # PDF readers stop at 14400 units
SPLIT_OVER = 10_000  # longer strips look blurred in phone readers, so they are cut
SPLIT_TO = 6_000
WIDTHS = {85: 1600, 70: 1200, 50: 900}


def limit_for(quality: int) -> int | None:
    """How wide pages may be at this quality. 0 keeps the site's own size."""
    if not quality:
        return None
    if quality in WIDTHS:
        return WIDTHS[quality]
    return max(600, min(2000, round(400 + quality * 14)))


class PagesMissing(Exception):
    pass


@dataclass
class Page:
    path: Path
    width: int
    height: int
    gray: bool = False


@dataclass
class Part:
    """One chapter inside a file."""

    name: str
    pages: list[Page] = field(default_factory=list)


# ------------------------------------------------------------------ downloading
_session: AsyncSession | None = None


def session() -> AsyncSession:
    global _session
    if _session is None:
        proxies = {"http": config.PROXY, "https": config.PROXY} if config.PROXY else None
        _session = AsyncSession(impersonate="chrome", timeout=40, max_clients=64, proxies=proxies)
    return _session


async def close() -> None:
    global _session
    if _session is not None:
        current, _session = _session, None
        await current.close()


def is_picture(data: bytes) -> bool:
    return (
        data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n" or data[:4] == b"GIF8"
        or (data[:4] == b"RIFF" and data[8:12] == b"WEBP") or data[4:12] in (b"ftypavif", b"ftypavis", b"ftypheic")
        or data[:2] == b"BM"
    )


async def picture(url: str, referer: str = "", tries: int = 4) -> bytes:
    """One image. Sites that check where a request comes from get a few different answers."""
    if url.startswith("file://"):
        try:
            data = Path(url[len("file://"):]).read_bytes()
        except OSError as exc:
            raise PagesMissing(f"missing local page for {url!r}") from exc
        if is_picture(data):
            return data
        raise PagesMissing(f"not a picture for {url!r}")
    parts = urlsplit(url)
    referers = [referer, "", f"{parts.scheme}://{parts.netloc}/"]
    last = "no answer"
    for attempt in range(tries):
        headers = {"Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"}
        origin = referers[attempt % 3] if last.startswith("HTTP 4") else referer
        if origin:
            headers["Referer"] = origin
        try:
            answer = await session().get(url, headers=headers)
        except Exception as exc:  # curl_cffi has many error types; all of them mean: try again
            last = type(exc).__name__
            await asyncio.sleep(0.5 * 2 ** attempt)
            continue
        if answer.status_code == 200 and is_picture(answer.content):
            return answer.content
        last = f"HTTP {answer.status_code}" if answer.status_code != 200 else "not a picture"
        if answer.status_code in (429, 503):
            await asyncio.sleep(2 * (attempt + 1))
        else:
            await asyncio.sleep(0.3)
    if last == "not a picture":  # a challenge page instead of a picture: one browser-like try
        try:
            import cloudscraper

            def grab() -> bytes:
                client = cloudscraper.create_scraper()
                try:
                    reply = client.get(url, headers={"Referer": referer} if referer else {}, timeout=30)
                    return reply.content if reply.status_code == 200 else b""
                finally:
                    client.close()

            found = await asyncio.to_thread(grab)
            if found and is_picture(found):
                return found
        except Exception:
            pass
    raise PagesMissing(f"{last} for a page")


_gate: asyncio.Semaphore | None = None


_calm: asyncio.Lock | None = None
_calm_loop: asyncio.AbstractEventLoop | None = None


def _calm_lock() -> asyncio.Lock:
    global _calm, _calm_loop
    loop = asyncio.get_running_loop()
    if _calm is None or _calm_loop is not loop:
        _calm, _calm_loop = asyncio.Lock(), loop
    return _calm


_big_lock: asyncio.Lock | None = None
_big_loop: asyncio.AbstractEventLoop | None = None


def _big_lock_for() -> asyncio.Lock:
    global _big_lock, _big_loop
    loop = asyncio.get_running_loop()
    if _big_lock is None or _big_loop is not loop:
        _big_lock, _big_loop = asyncio.Lock(), loop
    return _big_lock


def _download_gate() -> asyncio.Semaphore:
    """One shared gate for every job, so PAGE_WORKERS is the real total, not per job."""
    global _gate
    if _gate is None:
        _gate = asyncio.Semaphore(config.PAGE_WORKERS)
    return _gate


def _pixel_caps(limit_mb: int) -> tuple[int, int, int]:
    """(serialize-above, draft-above, refuse-above) megapixels by host RAM.

    Measured on a 512 MB box: one 12 MP page prepare peaks ~150 MB, two at
    once ~300 MB — with the bot baseline that alone reaches the ceiling.
    Small hosts therefore serialize earlier and refuse plain decodes sooner.
    """
    if limit_mb <= 512:
        return 6_000_000, 24_000_000, 28_000_000
    if limit_mb <= 1024:
        return 8_000_000, 32_000_000, 40_000_000
    return 12_000_000, 40_000_000, 48_000_000


_BIG_PIXELS, _DRAFT_PIXELS, _MAX_PLAIN_PIXELS = _pixel_caps(config.MEMORY_LIMIT)


def _draft_box(width: int, height: int, kind: str | None, limit0: int | None) -> tuple[int, int] | None:
    """The draft-decode box for a page, or None to decode at full size.

    Above _DRAFT_PIXELS a JPEG is decoded straight at (about) its target
    width instead of full size: an 800x60000 strip is a 144 MB decode at
    full size, which is exactly the cliff a 512 MB box falls off. Quality
    downloads already get this treatment via limit0 at any size.
    """
    if kind != "JPEG":
        return None
    if width * height > _DRAFT_PIXELS:
        return min(width, limit0 or 1600), min(height, 20000)
    if limit0 and width > limit0:
        return limit0, height
    return None


def _decode_too_big(width: int, height: int, kind: str | None) -> bool:
    """True when decoding full-size could never fit: refuse before loading."""
    return kind != "JPEG" and width * height > _MAX_PLAIN_PIXELS


def _megapixels(data: bytes) -> int:
    """Pixel count from the header alone (no decode) - used to gate monster pages."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            return image.width * image.height
    except Exception:
        return 0


async def chapter(urls: Sequence[str], referer: str, folder: Path, quality: int = 0, mark: Path | None = None,
                  mark_text: str = "", mark_pos: str = "bottom-right", mark_opacity: int = 128,
                  tick: Callable[[int, int], None] | None = None) -> tuple[list[Page], int]:
    """All pages of a chapter, in order, and how many could not be loaded."""
    folder.mkdir(parents=True, exist_ok=True)
    gate = _download_gate()
    done = 0

    async def _prepare_one(index: int, url: str, tries: int) -> list[Page]:
        async def work() -> list[Page]:
            data = await picture(url, referer, tries)
            path = folder / f"{index:04d}"
            args = (data, path, quality, mark, mark_text, mark_pos, mark_opacity)
            if _megapixels(data) > _BIG_PIXELS:
                # One monster decode at a time (AnimeDL-style): a 50-100MB working set
                # times two workers is what used to blow the 512MB ceiling.
                async with _big_lock_for():
                    return await asyncio.to_thread(prepare, *args)
            if config.MEMORY_LIMIT <= 512 or memguard.tight():
                # One decode at a time on small hosts (fetches still run in parallel):
                # two concurrent 12MP prepares peak ~300MB and OOM a 512MB box.
                async with _calm_lock():
                    return await asyncio.to_thread(prepare, *args)
            return await asyncio.to_thread(prepare, *args)

        return await work()

    async def one(index: int, url: str, tries: int = 4) -> list[Page] | None:
        nonlocal done
        await memguard.room()  # under memory pressure, wait instead of piling up pages
        async with gate:
            try:
                pages = await _prepare_one(index, url, tries)
            except (PagesMissing, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
                log.debug("page %s: %s", index + 1, exc)
                return None
        done += 1
        if tick:
            tick(done, len(urls))
        if done % 8 == 0:  # a full gc per page stalls the loop on small hosts
            await asyncio.to_thread(memguard.trim)
        return pages

    found = list(await asyncio.gather(*(one(i, url) for i, url in enumerate(urls))))
    for index, pages in enumerate(found):  # a second, calmer round for what was refused
        if pages is None:
            await asyncio.sleep(0.5)
            found[index] = await one(index, urls[index], 3)
    await asyncio.to_thread(memguard.trim)
    missing = sum(pages is None for pages in found)
    return [page for pages in found if pages for page in pages], missing


# ------------------------------------------------------------------ pages
def _flat(image: Image.Image) -> Image.Image:
    """No transparency, no palette, and grey pages stay grey."""
    if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
        rgba = image if image.mode == "RGBA" else image.convert("RGBA")
        ground = Image.new("RGB", image.size, "white")
        ground.paste(rgba, mask=rgba.getchannel("A"))
        return ground
    if image.mode in ("L", "RGB"):
        return image
    return image.convert("L" if image.mode in ("1", "I", "I;16", "F") else "RGB")


def _save(image: Image.Image, path: Path, quality: int, sharp: bool = False) -> Page:
    path = path.with_suffix(".jpg")
    image.save(path, "JPEG", quality=quality, optimize=True, subsampling=0 if sharp and quality > 85 else 2)
    return Page(path, image.width, image.height, image.mode == "L")


def _calm_row(image: Image.Image, top: int, bottom: int) -> int:
    """The row between two heights with the least drawn on it, so no face or bubble is cut."""
    strip = image.crop((0, top, image.width, bottom)).convert("L").resize((24, bottom - top), Image.Resampling.BOX)
    data = strip.tobytes()
    best, place = 256, bottom - top - 1
    for row in range(bottom - top - 1, -1, -1):
        line = data[row * 24:row * 24 + 24]
        spread = max(line) - min(line)
        if spread < best:
            best, place = spread, row
            if spread <= 2:
                break
    return top + place


def prepare(data: bytes, path: Path, quality: int = 0, mark: Path | None = None,
            mark_text: str = "", mark_pos: str = "bottom-right", mark_opacity: int = 128) -> list[Page]:
    """Check one downloaded page and store it as JPEG. Very long strips become several pages."""
    with Image.open(io.BytesIO(data)) as image:
        kind, turned = image.format, image.getexif().get(0x0112, 1) not in (0, 1)
        if _decode_too_big(image.width, image.height, kind):
            raise ValueError("page is too large to decode safely")
        box = _draft_box(image.width, image.height, kind, limit_for(quality))
        if box:  # decode at a reduced size instead of holding the full page in RAM
            image.draft("RGB", box)
        image.load()  # also finds files that were cut off on the way
        if min(image.size) < 40:
            return []  # tracking pixels and spacers
        long = image.height > SPLIT_OVER and image.height > image.width * 4
        if kind == "JPEG" and image.mode in ("RGB", "L") and not (turned or long or mark or mark_text or quality):
            out = path.with_suffix(".jpg")
            out.write_bytes(data)
            return [Page(out, image.width, image.height, image.mode == "L")]
        if turned:
            image = ImageOps.exif_transpose(image)
        limit = limit_for(quality)
        if limit and image.width > limit:  # shrink before flattening: one big copy in RAM, not two
            image = image.resize((limit, max(1, round(image.height * limit / image.width))), Image.Resampling.LANCZOS)
        image = _flat(image)
        if mark:
            image = _marked(image, mark)
        if mark_text:
            image = _text_marked(image, mark_text, mark_pos, mark_opacity)
        level = min(quality, 95) if quality else (95 if kind in ("PNG", "GIF", "BMP") else 92)
        if not long:
            page = _save(image, path, level, kind == "PNG")
            if kind == "JPEG" and not (turned or mark or mark_text) and page.path.stat().st_size > len(data):
                with Image.open(io.BytesIO(data)) as first:
                    if first.mode in ("RGB", "L"):  # compressing made it bigger
                        page.path.write_bytes(data)
                        return [Page(page.path, first.width, first.height, first.mode == "L")]
            return [page]
        pages, top = [], 0
        while top < image.height:
            bottom = min(image.height, top + SPLIT_TO)
            if image.height - bottom < 1200:
                bottom = image.height
            elif bottom < image.height:
                bottom = _calm_row(image, bottom - 1500, bottom) + 1
            pages.append(_save(image.crop((0, top, image.width, bottom)),
                               path.with_name(f"{path.name}_{len(pages):02d}"), level))
            top = bottom
        return pages


_marks: dict[tuple[str, int], Image.Image] = {}


def _marked(image: Image.Image, mark: Path) -> Image.Image:
    """The watermark in the lower right corner, a fifth of the page wide."""
    width = max(40, image.width // 5)
    key = (str(mark), width)
    stamp = _marks.get(key)
    if stamp is None:
        with Image.open(mark) as source:
            source = source.convert("RGBA")
            height = max(1, round(source.height * width / source.width))
            stamp = source.resize((width, height), Image.Resampling.LANCZOS)
        if len(_marks) > 8:
            _marks.clear()
        _marks[key] = stamp
    if image.mode != "RGB":
        image = image.convert("RGB")
    gap = image.width // 50
    image.paste(stamp, (image.width - stamp.width - gap, image.height - stamp.height - gap), stamp)
    return image


def _text_marked(image: Image.Image, text: str, pos: str = "bottom-right", opacity: int = 128) -> Image.Image:
    """The text watermark: white letters (auto-sized to the page, soft shadow)
    in the chosen corner — the text counterpart of the logo mark above."""
    from PIL import ImageDraw, ImageFont

    if image.mode != "RGB":
        image = image.convert("RGB")
    size = max(14, min(120, image.width // 28))
    try:
        font = ImageFont.load_default(size=size)
    except TypeError:  # very old Pillow without a sized default font
        font = ImageFont.load_default()
    probe = ImageDraw.Draw(image)
    bbox = probe.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    pad = max(8, image.width // 60)
    spots = {
        "top-left": (pad, pad),
        "top-right": (image.width - tw - pad, pad),
        "bottom-left": (pad, image.height - th - pad),
        "bottom-right": (image.width - tw - pad, image.height - th - pad),
        "center": ((image.width - tw) // 2, (image.height - th) // 2),
    }
    x, y = spots.get(pos, spots["bottom-right"])
    x, y = x - bbox[0], y - bbox[1]
    alpha = max(0, min(255, int(opacity)))
    # Composite only the text's neighbourhood: a full-size RGBA overlay of a
    # 30,000px strip would cost ~100 MB on its own. (Drawing RGBA ink straight
    # onto an RGB image ignores alpha on some Pillow versions, hence the patch.)
    twd, thd = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x0 = max(0, min(x, x + 2) - 8)
    y0 = max(0, min(y, y + 2) - 8)
    x1 = min(image.width, max(x + twd, x + 2 + twd) + 8)
    y1 = min(image.height, max(y + thd, y + 2 + thd) + 8)
    patch = image.crop((x0, y0, x1, y1)).convert("RGBA")
    overlay = Image.new("RGBA", patch.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    draw.text((x + 2 - x0, y + 2 - y0), text, font=font, fill=(0, 0, 0, alpha // 2))
    draw.text((x - x0, y - y0), text, font=font, fill=(255, 255, 255, alpha))
    image.paste(Image.alpha_composite(patch, overlay).convert("RGB"), (x0, y0))
    return image


def banner(data: bytes, path: Path) -> Page:
    """A user's own first or last page."""
    with Image.open(io.BytesIO(data)) as image:
        image.draft("RGB", (1600, 16000))  # a huge user banner must not spike RAM either
        return _save(_flat(image), path, 92, True)


# ------------------------------------------------------------------ PDF
def _pdf_text(text: str) -> bytes:
    return b"<FEFF" + text.encode("utf-16-be", "replace").hex().upper().encode() + b">"


def _pdf_link(url: str) -> bytes:
    safe = url.encode("ascii", "ignore").replace(b"\\", b"%5C").replace(b"(", b"%28").replace(b")", b"%29")
    return b"<</Type/Annot/Subtype/Link/Rect[0 0 14400 14400]/Border[0 0 0]/A<</S/URI/URI(" + safe + b")>>>>"


def make_pdf(parts: Sequence[Part], out: Path, title: str = "", first: Page | None = None,
             last: Page | None = None, link: str = "", password: str = "") -> Path:
    """Write the pages to a PDF. Several chapters get bookmarks."""
    offsets: list[int] = []

    with open(out, "wb") as file:
        file.write(b"%PDF-1.5\n%\xe2\xe3\xcf\xd3\n")

        def reserve() -> int:
            offsets.append(0)
            return len(offsets)

        def put(number: int, body: bytes, stream: bytes | None = None) -> None:
            offsets[number - 1] = file.tell()
            file.write(b"%d 0 obj\n" % number)
            if stream is None:
                file.write(body)
            else:
                file.write(body[:-2] + b"/Length %d>>\nstream\n" % len(stream))
                file.write(stream)
                file.write(b"\nendstream")
            file.write(b"\nendobj\n")

        root, tree, about = reserve(), reserve(), reserve()
        kids: list[int] = []

        def add(page: Page, url: str = "") -> int:
            wide = PAGE_WIDTH
            high = wide * page.height / page.width
            if high > MAX_SIDE:
                wide, high = wide * MAX_SIDE / high, float(MAX_SIDE)
            number, image, content = reserve(), reserve(), reserve()
            put(image, b"<</Type/XObject/Subtype/Image/Width %d/Height %d/ColorSpace/%s/BitsPerComponent 8"
                       b"/Filter/DCTDecode>>" % (page.width, page.height,
                                                 b"DeviceGray" if page.gray else b"DeviceRGB"),
                page.path.read_bytes())
            put(content, b"<<>>", b"q %.2f 0 0 %.2f 0 0 cm /I Do Q" % (wide, high))
            annots = b"/Annots[" + _pdf_link(url) + b"]" if url else b""
            put(number, b"<</Type/Page/Parent %d 0 R/MediaBox[0 0 %.2f %.2f]/Resources<</XObject<</I %d 0 R>>>>"
                        b"/Contents %d 0 R%s>>" % (tree, wide, high, image, content, annots))
            kids.append(number)
            return number

        marks: list[tuple[str, int]] = []
        if first:
            add(first, link)
        for part in parts:
            numbers = [add(page) for page in part.pages]
            if numbers:
                marks.append((part.name, numbers[0]))
        if last:
            add(last, link)

        outline = b""
        if len(marks) > 1:
            top, items = reserve(), [reserve() for _ in marks]
            for index, (name, target) in enumerate(marks):
                near = b""
                if index:
                    near += b"/Prev %d 0 R" % items[index - 1]
                if index + 1 < len(items):
                    near += b"/Next %d 0 R" % items[index + 1]
                put(items[index], b"<</Title%s/Parent %d 0 R%s/Dest[%d 0 R/Fit]>>"
                    % (_pdf_text(name), top, near, target))
            put(top, b"<</Type/Outlines/First %d 0 R/Last %d 0 R/Count %d>>" % (items[0], items[-1], len(items)))
            outline = b"/Outlines %d 0 R/PageMode/UseOutlines" % top
        put(tree, b"<</Type/Pages/Count %d/Kids[%s]>>" % (len(kids), b" ".join(b"%d 0 R" % k for k in kids)))
        put(root, b"<</Type/Catalog/Pages %d 0 R/PageLayout/OneColumn%s>>" % (tree, outline))
        put(about, b"<</Title%s/Producer(Manhua Bot)>>" % _pdf_text(title))
        start = file.tell()
        file.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(offsets) + 1))
        file.write(b"".join(b"%010d 00000 n \n" % offset for offset in offsets))
        file.write(b"trailer\n<</Size %d/Root %d 0 R/Info %d 0 R>>\nstartxref\n%d\n%%%%EOF\n"
                   % (len(offsets) + 1, root, about, start))
    if password:
        import pikepdf

        locked = out.with_name(out.name + ".tmp")
        with pikepdf.open(out) as pdf:
            pdf.save(locked, encryption=pikepdf.Encryption(user=password, owner=password, R=6))
        locked.replace(out)
    return out


# ------------------------------------------------------------------ CBZ
def make_cbz(parts: Sequence[Part], out: Path, series: str = "", number: str = "", web: str = "",
             first: Page | None = None, last: Page | None = None) -> Path:
    """A comic archive with the details comic readers look for."""
    many = len(parts) > 1
    count = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as file:
        if first:
            file.write(first.path, "000.jpg")
        for index, part in enumerate(parts, 1):
            folder = "".join(c if c not in '\\/:*?"<>|' else " " for c in f"{index:03d} {part.name}/") if many else ""
            folder = folder.rstrip() + "/" if folder else ""
            for place, page in enumerate(part.pages, 1):
                file.write(page.path, f"{folder}{place:03d}.jpg")
                count += 1
        if last:
            file.write(last.path, "999.jpg" if not many else "999/999.jpg")
        about = {"Series": series, "Number": number, "Title": parts[0].name if parts else "",
                 "PageCount": count, "Web": web}
        body = "".join(f"<{k}>{xml_escape(str(v))}</{k}>" for k, v in about.items() if v)
        file.writestr("ComicInfo.xml", f'<?xml version="1.0" encoding="utf-8"?>\n<ComicInfo>{body}</ComicInfo>',
                      zipfile.ZIP_DEFLATED)
    return out


# ------------------------------------------------------------------ small pictures
def thumb(source, out: Path) -> Path | None:
    """A file preview: at most 320 pixels, and only the top of long strips."""
    try:
        with Image.open(io.BytesIO(source) if isinstance(source, bytes) else source) as image:
            image.draft("RGB", (640, 640))
            image = _flat(image).convert("RGB")
            if image.height > image.width * 1.6:
                image = image.crop((0, 0, image.width, int(image.width * 1.45)))
            image.thumbnail((320, 320), Image.Resampling.LANCZOS)
            image.save(out, "JPEG", quality=85, optimize=True)
            return out
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        log.info("no preview: %s", exc)
        return None


def store(data: bytes, side: int = 1600, alpha: bool = False) -> bytes:
    """A user's picture, made small enough to keep in the database."""
    with Image.open(io.BytesIO(data)) as image:
        image.draft("RGB", (side * 2, side * 8))  # draft-decode big uploads before loading
        image = ImageOps.exif_transpose(image)
        keep = alpha and (image.mode in ("RGBA", "LA", "P") or "transparency" in image.info)
        image = image.convert("RGBA") if keep else _flat(image).convert("RGB")
        image.thumbnail((side, side * 4), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        image.save(out, "PNG" if keep else "JPEG", **({"optimize": True} if keep else {"quality": 88}))
        return out.getvalue()


def card(data: bytes, out: Path) -> Path:
    """A wide picture for a manga: its cover in front of a blurred copy of itself."""
    wide, high = 1280, 720
    with Image.open(io.BytesIO(data)) as image:
        cover = _flat(image).convert("RGB")
        if cover.height > cover.width * 1.8:
            cover = cover.crop((0, 0, cover.width, int(cover.width * 1.5)))
        back = ImageOps.fit(cover, (wide // 8, high // 8), Image.Resampling.BILINEAR)
        back = back.filter(ImageFilter.GaussianBlur(4)).resize((wide, high), Image.Resampling.BICUBIC)
        back = Image.blend(back, Image.new("RGB", back.size, (12, 12, 20)), 0.45)
        front = ImageOps.contain(cover, (wide - 120, high - 72), Image.Resampling.LANCZOS)
        shape = Image.new("L", (front.width * 2, front.height * 2), 0)
        ImageDraw.Draw(shape).rounded_rectangle((0, 0, shape.width - 1, shape.height - 1), 36, fill=255)
        shape = shape.resize(front.size, Image.Resampling.LANCZOS)
        left, top = (wide - front.width) // 2, (high - front.height) // 2
        shade = Image.new("L", (wide // 4, high // 4), 0)
        ImageDraw.Draw(shade).rectangle((left // 4 - 2, top // 4 + 1, (left + front.width) // 4 + 2,
                                         (top + front.height) // 4 + 4), fill=170)
        shade = shade.filter(ImageFilter.GaussianBlur(5)).resize((wide, high), Image.Resampling.BICUBIC)
        back.paste(Image.new("RGB", back.size, (0, 0, 0)), mask=shade)
        back.paste(front, (left, top), shape)
        back.save(out, "JPEG", quality=88, optimize=True)
    return out


# ------------------------------------------------------------------ telegraph reading pages
_TELEGRAPH = "https://api.telegra.ph"


def _telegraph_token() -> str:
    """An anonymous Telegraph account, created once and kept in DATA_DIR."""
    import json

    import requests

    store = config.DATA_DIR / "telegraph.json"
    try:
        token = json.loads(store.read_text(encoding="utf-8")).get("access_token")
        if token:
            return token
    except (OSError, ValueError, AttributeError):
        pass
    reply = requests.get(f"{_TELEGRAPH}/createAccount", timeout=30, params={
        "short_name": "ManhuaBot", "author_name": "Manhua Bot"})
    reply.raise_for_status()
    token = ((reply.json().get("result") or {}).get("access_token"))
    if not token:
        raise ValueError("Telegraph refused to create an account")
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(json.dumps({"access_token": token}), encoding="utf-8")
    return token


def make_telegraph(pages: Sequence[Path], title: str) -> str:
    """Upload every page and return a Telegraph page showing them all.

    Runs in a worker thread (plain requests). Raises ValueError with a
    readable message when Telegraph refuses, so the job can report it.
    """
    import requests

    token = _telegraph_token()
    nodes = []
    for path in pages:
        with open(path, "rb") as handle:
            reply = requests.post(f"{_TELEGRAPH}/upload", timeout=120,
                                  files={"file": (Path(path).name, handle)})
        src = None
        try:
            data = reply.json()
            src = (data[0] or {}).get("src") if isinstance(data, list) and data else None
        except ValueError:
            pass
        if not src:
            raise ValueError(f"Telegraph rejected a page ({Path(path).name}); "
                             "try a lower quality or the PDF format")
        nodes.append({"tag": "img", "attrs": {"src": src}})
    reply = requests.post(f"{_TELEGRAPH}/createPage", timeout=60, json={
        "access_token": token, "title": title[:120] or "Manga chapter",
        "content": nodes, "return_content": False})
    url = None
    try:
        url = (reply.json().get("result") or {}).get("url")
    except ValueError:
        pass
    if not url:
        raise ValueError("Telegraph refused to create the page")
    return url
