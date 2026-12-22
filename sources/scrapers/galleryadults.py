"""GalleryAdults sites: adult gallery readers (asmhentai, hentaifox, ...).

One ``Chapter`` per gallery. Search cards and detail info rows differ
per site (``variant`` option); pages come from the site's
``$.parseJSON`` manifest when present, else from thumbnail lists
(completed via the thumbs loader POST), or — on a few sites — by
visiting each reader page. ``S:galleryadults/<site>``.
"""

import json
import re
from urllib.parse import quote, quote_plus, urljoin, urlparse

from bs4 import BeautifulSoup

from sources.base.scraper import Scraper
from sources.base.utils import DEAULT_MSG_FORMAT

_EXT = {"p": "png", "b": "bmp", "g": "gif", "w": "webp"}
_SPACE_AFTER_COMMA = re.compile(r"(?<!,)\s+")


def _clean(url: str) -> str:
    parsed = urlparse(url)
    return parsed._replace(path=quote(parsed.path)).geturl()


def _text(node) -> str:
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def _own_text(node) -> str:
    if node is None:
        return ""
    from bs4 import NavigableString
    return "".join(c for c in node.contents if isinstance(c, NavigableString)).strip()


def _pic(img, base_url: str) -> str:
    if img is None:
        return ""
    for attr in ("data-cfsrc", "data-src", "data-lazy-src"):
        value = (img.get(attr) or "").strip()
        if value:
            return urljoin(base_url, value)
    srcset = (img.get("srcset") or "").strip()
    if srcset:
        return urljoin(base_url, srcset.split(" ", 1)[0].split(",")[0])
    value = (img.get("src") or "").strip()
    return urljoin(base_url, value) if value else ""


def _thumb_to_full(url: str) -> str:
    ext = url.rsplit(".", 1)[-1] if "." in url else ""
    return url.replace(f"t.{ext}", f".{ext}") if ext else url


def _select(root, selector: str) -> list:
    try:
        return root.select(selector)
    except Exception:
        return []


def _first(root, selector: str):
    rows = _select(root, selector)
    return rows[0] if rows else None


# Per-site layout knobs ported from the Keiyoushi stubs. Missing keys
# fall back to the theme defaults in __init__.
_VARIANTS = {
    "asmhentai": {
        "card": ".preview_item", "url": ".image a", "thumb": ".image img",
        "lang": ("sel", "a:has(.flag)"), "detail": ".book_page",
        "info": ".tags:contains({tag}:) .tag_list a", "info_name": ("own", ".tag"),
        "pages_info": ".book_page .pages h3", "thumb_sel": ".preview_thumb",
        "id_prefix": "g", "page_uri": "gallery",
        "gallery_id_input": "load_id", "total_input": "t_pages",
        "form_style": "asm",
    },
    "hentaiclap": {
        "title": "h2", "lang": ("sel", ".g_flg a"), "cover": ".gt_cover img",
        "info": "ul:has(> .ri_txt:contains({tag})) a",
        "pages_info": ".pages", "pages_strip": "Pages ",
        "page_uri": "read", "load_dir_input": "image_dir",
        "load_id_input": "gallery_id", "server_input": "server_id",
        "search_key": "key", "pages_mode": "gth",
    },
    "hentaienvy": {
        "card": ".hnv-gallery-card", "title": ".hnv-gallery-card__title",
        "url": "a.hnv-gallery-card__cover", "thumb": "a.hnv-gallery-card__cover img",
        "thumb_in_url": True, "lang": ("sel", ".hnv-gallery-card__flag"),
        "detail": ".hnv-gallery-details",
        "info": "div.hnv-gallery-entity-group:has(:contains({tag}:)) a.hnv-gallery-tag",
        "info_name": ("text_or_own", ".hnv-gallery-tag__name"),
        "cover": ".hnv-gallery-cover img", "search_key": "key",
        "pages_mode": "bypage", "data_ids": True,
    },
    "hentaiera": {
        "title": ".gallery_title", "lang": ("sel", "a:has(.g_flag)"),
        "detail": ".gallery_first",
        "info": "li:has(.tags_text:contains({tag})) .tag .item_name",
        "cover": ".left_cover img", "thumb_sel": ".gthumb",
        "page_uri": "view", "search_key": "key",
    },
    "hentaifox": {
        "lang": ("attr", "data-languages"),
        "info": "ul.{taglower} a", "pages_request": "includes/thumbs_loader.php",
    },
    "hentairox": {
        "card": "article.hr-gallery-card", "title": ".hr-gallery-card__title",
        "url": ".hr-gallery-card__cover", "thumb": ".hr-gallery-card__media img",
        "lang": ("sel", ".hr-gallery-card__flag"), "detail": ".hr-gallery-overview",
        "info": ".hr-gallery-entity-group:has(.hr-gallery-entity-label:contains({tag})) .hr-gallery-tag",
        "info_name": ("text", ".hr-gallery-tag__name"),
        "cover": ".hr-gallery-cover img", "search_key": "key",
        "pages_mode": "readerjson", "page_uri": "g",
    },
    "hentaizap": {
        "card": ".hz-gallery-card", "title": ".hz-gallery-card__title a",
        "url": ".hz-gallery-card__cover", "thumb": ".hz-gallery-card__media.thumb img",
        "lang": ("sel", ".hz-gallery-card__flag"), "detail": ".hz-gallery-details",
        "info": "div.hz-gallery-entity-group:has(:contains({tag}:)) a.hz-gallery-tag",
        "info_name": ("text_or_own", ".hz-gallery-tag__name"),
        "cover": ".hz-gallery-cover img", "search_key": "key",
        "pages_mode": "bypage", "data_ids": True,
    },
    "imhentai": {
        "lang": ("sel", "a:has(.thumb_flag)"), "detail": ".gallery_first",
        "info": "li:has(.tags_text:contains({tag}:)) a.tag",
        "cover": ".left_cover img", "thumb_sel": ".gthumb",
        "page_uri": "view", "search_key": "key",
    },
    "nhentaito": {
        "card": ".gallery a", "url_self": True, "detail": "#bigcontainer",
        "cover": "#cover img", "info": "#info-block .field-name:contains({tag}) .tags a",
        "info_name": ("own", ".name"), "id_prefix": "g", "server_prefix": "i",
        "thumb_sel": "#thumbnail-container .thumb-container", "search_mode": "nhentai",
    },
    "nhentaixxx": {
        "card": ".galleries_box .gallery_item, .fav_item",
        "url": ".gallery_item a, .fav_item a",
        "thumb": ".gallery_item img, .fav_item img",
        "info": ".tags:contains({tag}) a.tag_btn",
        "info_name": ("own", ".tag_name"), "id_prefix": "g", "server_prefix": "i",
        "search_key": "key", "pages_mode": "parsejson_fl",
    },
}


class GalleryAdultsWebs(Scraper):
    def __init__(self, base_url: str = "", sf: str = "", variant: str = ""):
        super().__init__()
        self.url = base_url.rstrip("/") + "/"
        self.sf = sf or "galleryadults"
        cfg = dict(_VARIANTS.get(variant or "", {}))
        self.cfg = cfg
        self.card_sel = cfg.get("card", "div.thumb")
        self.title_sel = cfg.get("title", ".caption")
        self.url_sel = cfg.get("url", ".inner_thumb a")
        self.thumb_sel_card = cfg.get("thumb", ".inner_thumb img")
        self.detail_sel = cfg.get("detail", ".gallery_top")
        self.cover_sel = cfg.get("cover", ".cover img")
        self.info_sel = cfg.get("info", "")
        self.thumb_sel = cfg.get("thumb_sel", ".gallery_thumb")
        self.id_prefix = cfg.get("id_prefix", "gallery")
        self.page_uri = cfg.get("page_uri", "g")
        self.server_prefix = cfg.get("server_prefix", "m")
        self.search_key = cfg.get("search_key", "q")
        self.pages_request = cfg.get("pages_request", "inc/thumbs_loader.php")
        self.pages_mode = cfg.get("pages_mode", "parsejson")
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Referer": self.url,
        }

    def _abs(self, url: str) -> str:
        return _clean(urljoin(self.url, url)) if url else ""

    @staticmethod
    def _build_query(query: str) -> str:
        def fix(text: str) -> str:
            return _SPACE_AFTER_COMMA.sub("+", text.strip()).replace(" ", "")

        return ",".join(fix(part) for part in query.split(","))

    def _card_lang(self, card) -> str:
        spec = self.cfg.get("lang")
        if not spec:
            return ""
        kind, value = spec
        if kind == "attr":
            return card.get(value) or ""
        el = _first(card, value)
        return (el.get("href") or "") if el is not None else ""

    async def search(self, query: str = ""):
        if query.strip().isdigit():
            gid = query.strip()
            url = f"{self.url}{self.id_prefix}/{gid}/"
            return [{"title": "", "url": url, "poster": None}]
        if self.cfg.get("search_mode") == "nhentai":
            url = f"{self.url}search?q={quote_plus(query.strip() or '*')}&lang=english&page=1"
        else:
            url = (f"{self.url}search/?{self.search_key}={quote(self._build_query(query), safe='+')}"
                   f"&page=1")
        content = await self.get(url, headers=self.headers)
        if not content:
            return []
        bs = BeautifulSoup(content, "html.parser")
        out, seen = [], set()
        for card in _select(bs, self.card_sel):
            title = _text(_first(card, self.title_sel))
            if self.cfg.get("url_self"):
                href = card.get("href") or ""
            else:
                link = _first(card, self.url_sel)
                href = (link.get("href") or "").strip() if link is not None else ""
            if not title or not href:
                continue
            lang = self._card_lang(card)
            if lang and "english" not in lang.lower() and "speechless" not in lang.lower() \
                    and lang.strip().lower() not in ("en", "english"):
                # data-languages holds numeric ids on some sites: keep those
                if not lang.strip().isdigit() and not re.search(r"\d{4,}", lang):
                    continue
            url = urljoin(self.url, href)
            if url in seen:
                continue
            seen.add(url)
            img = _first(card, self.thumb_sel_card)
            poster = _pic(img, self.url) if img is not None else ""
            out.append({
                "title": " ".join(title.split()),
                "url": url,
                "poster": self._abs(poster) if poster else None,
            })
        return out

    def _info_list(self, scope, tag: str) -> list:
        if not self.info_sel:
            return []
        selector = self.info_sel.format(tag=tag, taglower=tag.lower())
        out = []
        for el in _select(scope, selector):
            name = self._info_name(el)
            split = _text(el.select_one(".split_tag")).removeprefix("| ").strip()
            for piece in (name, split):
                if piece:
                    out.append(piece)
        return sorted(out)

    def _info_name(self, el) -> str:
        spec = self.cfg.get("info_name", ("own", None))
        kind, sel = spec
        if kind == "own":
            target = el.select_one(sel) if sel else el
            return _own_text(target) if target is not None else ""
        if kind == "text":
            target = el.select_one(sel) if sel else None
            return _text(target) if target is not None else ""
        if kind == "text_or_own":
            target = el.select_one(sel) if sel else None
            text = _text(target) if target is not None else ""
            return text or _own_text(el)
        return _own_text(el)

    async def get_chapters(self, data, page: int = 1):
        results = data
        content = await self.get(results["url"], headers=self.headers)
        chapters = []
        if content:
            bs = BeautifulSoup(content, "html.parser")
            info = bs.select_one(self.detail_sel) or bs
            heading = info.select_one("h1") or bs.select_one("h1")
            if heading and _text(heading):
                results["title"] = _text(heading)
            if not results.get("poster"):
                img = _first(info, self.cover_sel)
                poster = _pic(img, self.url) if img is not None else ""
                if poster:
                    results["poster"] = self._abs(poster)
            genres = self._info_list(info, "Tags")
            author = ", ".join(self._info_list(info, "Artists") or self._info_list(info, "Groups"))
            bits = []
            for tag in ("Parodies", "Characters", "Groups", "Languages", "Categories", "Category"):
                value = ", ".join(self._info_list(info, tag))
                if value:
                    bits.append(f"**{tag}**: {value}")
            pages_text = ""
            pages_sel = self.cfg.get("pages_info")
            if pages_sel:
                el = _first(info, pages_sel)
                pages_text = _own_text(el) if el is not None else _text(el)
                strip = self.cfg.get("pages_strip")
                if strip and pages_text.startswith(strip):
                    pages_text = pages_text[len(strip):].strip()
            elif self.cfg.get("pages_mode") == "parsejson":
                pages_text = self._input(bs, "load_pages")
            if pages_text:
                bits.append(f"**Pages**: {pages_text}")
            alt_el = _first(info, "h1 + h2, .subtitle")
            if alt_el is not None and _own_text(alt_el):
                bits.append(f"**Alternative title**: {_own_text(alt_el)}")
            summary = "\n\n".join(bits)
            if author:
                summary = (f"Author: {author} - " + summary) if summary else f"Author: {author}"
            results["msg"] = DEAULT_MSG_FORMAT.format(
                title=results.get("title", ""), status="Completed",
                genres=", ".join(genres) or "N/A",
                summary=" ".join(summary.split())[:200] or "N/A", url=results["url"])
            group = ", ".join(self._info_list(info, "Groups"))
            chapters.append({"title": "Chapter", "url": results["url"], "group": group})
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

    @staticmethod
    def _input(bs, input_id: str) -> str:
        el = bs.select_one(f'input[id="{input_id}"]')
        return (el.get("value") or "") if el is not None else ""

    def _gallery_id(self, bs, url: str) -> str:
        if self.cfg.get("data_ids"):
            el = bs.select_one("[data-gallery-id]")
            if el is not None and el.get("data-gallery-id"):
                return el["data-gallery-id"]
        input_id = self.cfg.get("gallery_id_input", "gallery_id")
        value = self._input(bs, input_id)
        if value:
            return value
        parts = [p for p in urlparse(url).path.split("/") if p]
        return parts[-1] if parts else ""

    def _total_pages(self, bs, url: str) -> str:
        if self.cfg.get("data_ids"):
            el = bs.select_one("[data-total-pages]")
            if el is not None and el.get("data-total-pages"):
                return el["data-total-pages"]
        if self.cfg.get("pages_mode") == "readerjson":
            el = bs.select_one("#js-thumbs-grid")
            return (el.get("data-total-pages") or "") if el is not None else ""
        total_input = self.cfg.get("total_input", "load_pages")
        value = self._input(bs, total_input)
        if value:
            return value
        if self.pages_mode == "parsejson" and self.cfg.get("id_prefix") == "g":
            return self._info_list(bs, "Pages")[0] if self._info_list(bs, "Pages") else ""
        return ""

    def _server(self, bs, url: str) -> str:
        server_input = self.cfg.get("server_input", "load_server")
        number = self._input(bs, server_input)
        host = urlparse(self.url).netloc
        if number:
            return f"{self.server_prefix}{number}.{host}"
        cover = _first(bs, self.cover_sel) or _first(bs, "img")
        if cover is not None:
            src = _pic(cover, self.url)
            if src:
                return urlparse(src).netloc.rstrip("/")
        return host

    def _images_uri(self, bs, url: str) -> str:
        load_dir = self._input(bs, self.cfg.get("load_dir_input", "load_dir"))
        load_id = self._input(bs, self.cfg.get("load_id_input", "load_id"))
        return f"https://{self._server(bs, url)}/{load_dir}/{load_id}"

    @staticmethod
    def _ext_of(value: str) -> str:
        code = str(value).split(",", 1)[0].strip().strip('"')
        return _EXT.get(code, "jpg")

    async def get_pictures(self, url, data=None):
        content = await self.get(url, headers=self.headers)
        if not content:
            return []
        bs = BeautifulSoup(content, "html.parser")
        mode = self.pages_mode
        if mode == "gth":
            return await self._gth_pictures(bs, url)
        if mode == "readerjson":
            return await self._readerjson_pictures(bs, url)
        if mode == "bypage":
            return await self._bypage_pictures(bs, url)
        json_text = self._parse_json_text(bs)
        if json_text:
            try:
                return self._manifest_pictures(bs, url, json_text)
            except Exception:
                pass
        return await self._thumbnail_pictures(bs, url)

    def _parse_json_text(self, bs):
        script = None
        for el in bs.select("script"):
            if "parseJSON" in el.get_text():
                script = el.get_text()
                break
        if script is None:
            return None
        if self.pages_mode == "parsejson_fl":
            if "$.parseJSON('{\"fl\":" not in script:
                return None
            return script.split("$.parseJSON('{\"fl\":", 1)[1].split(",\"th\":", 1)[0].strip()
        if "$.parseJSON('" not in script:
            return None
        return script.split("$.parseJSON('", 1)[1].split("');", 1)[0].strip()

    def _manifest_pictures(self, bs, url: str, json_text: str) -> list:
        parsed = json.loads(json_text)
        entries = []
        if isinstance(parsed, list):
            entries = [(index + 1, value) for index, value in enumerate(parsed)]
        elif isinstance(parsed, dict):
            entries = [(int(key), value) for key, value in parsed.items()]
        entries.sort(key=lambda pair: pair[0])
        images_uri = self._images_uri(bs, url)
        return [f"{images_uri}/{index}.{self._ext_of(str(value))}" for index, value in entries]

    async def _gth_pictures(self, bs, url: str) -> list:
        gallery_id = self._gallery_id(bs, url)
        page_url = f"{self.url}{self.page_uri}/{gallery_id}/1/"
        content = await self.get(page_url, headers=self.headers)
        if not content:
            return []
        doc = BeautifulSoup(content, "html.parser")
        script = next((s.get_text() for s in doc.select("script") if "var g_th" in s.get_text()), "")
        if "var g_th = " not in script:
            return []
        blob = script.split("var g_th = ", 1)[1].split(";", 1)[0]
        try:
            images = json.loads(blob)
        except ValueError:
            return []
        images_uri = self._images_uri(doc, page_url)
        rows = sorted(images.items(), key=lambda pair: int(pair[0]))
        return [f"{images_uri}/{number}.{self._ext_of(str(info))}" for number, info in rows]

    async def _readerjson_pictures(self, bs, url: str) -> list:
        gallery_id = self._gallery_id(bs, url)
        page_url = f"{self.url}{self.page_uri}/{gallery_id}/1/"
        content = await self.get(page_url, headers=self.headers)
        if not content:
            return []
        doc = BeautifulSoup(content, "html.parser")
        script = doc.select_one("script#readerPagesJson")
        img = doc.select_one("img#readerImg")
        if script is None or img is None:
            return []
        try:
            pages = json.loads(script.get_text())
        except ValueError:
            return []
        src = _pic(img, self.url)
        if not src:
            return []
        images_uri = src.rsplit("/", 1)[0]
        out = []
        for item in pages:
            if isinstance(item, dict) and item.get("page") and item.get("ext"):
                out.append(f"{images_uri}/{item['page']}.{item['ext']}")
        return out

    async def _bypage_pictures(self, bs, url: str) -> list:
        gallery_id = self._gallery_id(bs, url)
        total = self._total_pages(bs, url)
        try:
            count = int(total)
        except (TypeError, ValueError):
            return []
        out = []
        for number in range(1, count + 1):
            page_url = f"{self.url}{self.page_uri}/{gallery_id}/{number}/"
            content = await self.get(page_url, headers=self.headers)
            if not content:
                continue
            doc = BeautifulSoup(content, "html.parser")
            img = doc.select_one("img#gimg, img#fimg, img#readerImg")
            src = _pic(img, self.url) if img is not None else ""
            if src:
                out.append(self._abs(src))
        return out

    async def _thumbnail_pictures(self, bs, url: str) -> list:
        thumbs = []
        for anchor in _select(bs, f"{self.thumb_sel} a"):
            img = anchor.select_one("img")
            src = _pic(img, self.url) if img is not None else ""
            if src:
                thumbs.append(src)
        total = self._total_pages(bs, url)
        try:
            total_count = int(total)
        except (TypeError, ValueError):
            total_count = 0
        if total_count > len(thumbs):
            form = self._page_form(bs, total, len(thumbs))
            more_html = await self.post(
                f"{self.url}{self.pages_request}", data=form, rjson=False,
                headers={**self.headers, "X-Requested-With": "XMLHttpRequest"})
            if more_html:
                doc = BeautifulSoup(more_html, "html.parser")
                extra = []
                for anchor in doc.select("a"):
                    img = anchor.select_one("img")
                    src = _pic(img, self.url) if img is not None else ""
                    if src:
                        extra.append(src)
                if extra:
                    thumbs.extend(extra)
        return [_thumb_to_full(self._abs(u)) for u in thumbs]

    def _page_form(self, bs, total: str, loaded: int) -> dict:
        token_el = bs.select_one('[name="csrf-token"]')
        token = (token_el.get("content") or "") if token_el is not None else ""
        if self.cfg.get("form_style") == "asm":
            form = {
                "id": self._input(bs, "load_id"),
                "dir": self._input(bs, "load_dir"),
                "visible_pages": str(loaded),
                "t_pages": total,
                "type": "2",
            }
        else:
            form = {
                "u_id": self._gallery_id(bs, ""),
                "g_id": self._input(bs, self.cfg.get("load_id_input", "load_id")),
                "img_dir": self._input(bs, self.cfg.get("load_dir_input", "load_dir")),
                "visible_pages": str(loaded),
                "total_pages": total,
                "type": "2",
            }
            server_number = self._input(bs, self.cfg.get("server_input", "load_server"))
            if server_number:
                form["server"] = server_number
        if token:
            form["_token"] = token
        return form
