"""One way to talk to all 70 cloned scrapers.

The scrapers live in ``sources/``, ``Webs/`` and ``plugins/`` exactly as they were
written. Nothing in those folders is changed; this module only calls them and turns what
they return into the same two records, :class:`Manga` and :class:`Chapter`.

A site that is covered by two or three scrapers is shown once. Its scrapers are tried
one after the other, so when one version is broken the next one takes over.

Scrapers run on their own thread with their own event loop. They parse large pages in one
go, and a slow or stuck one must not stop the bot from answering.
"""

from __future__ import annotations

import asyncio
import difflib
import importlib
import inspect
import logging
import re
import threading
import time
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlparse, urlsplit, urlunparse

import config

from . import db, memguard
from .text import digest, norm_title, num, parse_number, read_info, title_from_url

log = logging.getLogger("engine")

SEARCH_TIMEOUT = 25
PAGE_TIMEOUT = 90
MAX_CHAPTERS = 6000


class SourceError(Exception):
    """A site gave no usable answer. The text is short and safe to show."""


# ------------------------------------------------------------------ records
def plain(value: Any, depth: int = 0) -> Any:
    """Keep what JSON can store. Scrapers leave soup tags in their dictionaries."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return str(value)[:4000]  # long summaries are not needed to find the chapters
    if depth > 5:
        return None
    if isinstance(value, (list, tuple)):
        return [plain(item, depth + 1) for item in value[:2000]]
    if type(value) is dict:
        out: dict[str, Any] = {}
        for key, item in value.items():
            if len(out) >= 1000:
                break
            out[str(key)] = plain(item, depth + 1)
        return out
    return None


@dataclass
class Manga:
    site: str
    engine: str
    title: str
    url: str
    poster: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)
    info: dict[str, str] = field(default_factory=dict)

    @property
    def id(self) -> str:
        return digest(f"{self.site}|{self.url}")

    def dump(self) -> dict:
        return {"site": self.site, "engine": self.engine, "title": self.title, "url": self.url,
                "poster": self.poster, "raw": self.raw, "info": self.info}

    @classmethod
    def load(cls, data: dict) -> Manga:
        if not isinstance(data, dict):
            data = {}
        poster = data.get("poster")
        return cls(site=str(data.get("site") or ""), engine=str(data.get("engine") or ""),
                   title=str(data.get("title") or ""), url=str(data.get("url") or ""),
                   poster=poster if isinstance(poster, str) and poster else None,
                   raw=data.get("raw") if isinstance(data.get("raw"), dict) else {},
                   info=data.get("info") if isinstance(data.get("info"), dict) else {})


@dataclass
class Chapter:
    title: str
    url: str
    number: float | None = None
    group: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.title = " ".join((self.title or "").split()) or "Chapter"
        if self.number is None:
            self.number = parse_number(self.title, self.url)

    @property
    def key(self) -> str:
        return digest(self.url, 8)

    @property
    def ident(self) -> str:
        """The same chapter on another site gives the same value, so it is never sent twice."""
        return f"n{num(self.number)}" if self.number is not None else f"u{self.key}"

    @property
    def label(self) -> str:
        return f"Ch {num(self.number)}" if self.number is not None else self.title[:22]

    def dump(self) -> dict:
        return {"title": self.title, "url": self.url, "number": self.number, "group": self.group, "raw": self.raw}

    @classmethod
    def load(cls, data: dict) -> Chapter:
        if not isinstance(data, dict):
            data = {}
        number = data.get("number")
        return cls(str(data.get("title") or ""), str(data.get("url") or ""),
                   number if isinstance(number, (int, float)) and not isinstance(number, bool) else None,
                   str(data.get("group") or ""),
                   data.get("raw") if isinstance(data.get("raw"), dict) else {})


# ------------------------------------------------------------------ the sites
@dataclass(frozen=True)
class Site:
    key: str
    name: str
    engines: tuple[str, ...]
    lang: str = "en"
    adult: bool = False


# S: = sources/scrapers   W: = Webs   P: = plugins
SITES: dict[str, Site] = {site.key: site for site in (
    Site("mangadex", "MangaDex", ("P:mangadex",)),
    Site("asura", "Asura Scans", ("W:asurascans", "S:asurascans", "P:asurascans")),
    Site("weebcentral", "Weeb Central", ("W:weebcentral", "S:weebcentral")),
    Site("comix", "Comix", ("S:comick",)),
    Site("flame", "Flame Comics", ("S:flamecomics", "P:flamecomics")),
    Site("mgeko", "Mgeko", ("S:mgeko", "W:mgeko", "P:mcreader")),
    Site("demonic", "Demonic Scans", ("S:demonicscans",)),
    Site("manhuaplus", "ManhuaPlus", ("S:manhuapluscom", "P:manhuaplus")),
    Site("manhuaplusorg", "ManhuaPlus.org", ("W:manhuaplus", "S:manhuaplus")),
    Site("mangabuddy", "MangaBuddy", ("S:mangabuddy", "P:mangabuddy")),
    Site("mangakatana", "MangaKatana", ("S:mangakatana",)),
    Site("mangakakalot", "MangaKakalot", ("S:goku/mangagoku",)),
    Site("manganato", "Manganato", ("S:goku/saiyanmanga",)),
    Site("manganelo", "Manganelo", ("S:goku/saiyanmanga",)),
    Site("mangapark", "MangaPark", ("S:mangapark", "P:mangapark")),
    Site("batoto", "Bato.to", ("S:batoto",)),
    Site("hivetoons", "Hive Toons", ("S:hivetoons",)),
    Site("vortex", "Vortex Scans", ("S:vortexscans",)),
    Site("temple", "Temple Toons", ("S:templetoons", "W:templetoons"), adult=True),
    Site("thunder", "Thunder Scans", ("S:thunderscans",)),
    Site("kingofshojo", "King of Shojo", ("S:kingofshojo",)),
    Site("lunatoons", "Lunatoons", ("S:lunatoons",), adult=True),
    Site("reaper", "Reaper Scans", ("P:reaperscans",)),
    Site("manhwaclan", "ManhwaClan", ("S:goku/manhwafan",)),
    Site("manhwatop", "ManhwaTop", ("S:manhwatop",)),
    Site("manhuatop", "ManhuaTop", ("S:manhuatop",)),
    Site("manhuaus", "ManhuaUS", ("S:manhuaus",)),
    Site("manhuafast", "ManhuaFast", ("S:manhuafast", "W:manhuafast")),
    Site("mangaball", "MangaBall", ("S:mangaball",)),
    Site("mangacloud", "MangaCloud", ("S:mangacloud",)),
    Site("mangadna", "MangaDNA", ("S:mangadna",), adult=True),
    Site("atsumaru", "Atsumaru", ("S:atsumaru",)),
    Site("likemanga", "LikeManga", ("S:likemanga", "P:likemanga")),
    Site("taadd", "Taadd", ("S:taadd",)),
    Site("mangasee", "MangaSee", ("P:mangasee",)),
    Site("mangahasu", "MangaHasu", ("P:mangahasu",)),
    Site("kissmanga", "KissManga", ("P:kissmanga",)),
    Site("mangadex_es", "MangaDex ES", ("P:mangadex/es",), "es"),
    Site("tmo", "TMO", ("P:tmo",), "es"),
    Site("manhuako", "ManhuaKo", ("P:manhuako",), "es"),
    Site("mangatigre", "MangaTigre", ("P:mangatigre",), "es"),
    Site("mangasin", "MangasIn", ("P:mangasin",), "es"),
    Site("manga18fx", "Manga18fx", ("W:manga18fx", "P:manga18fx"), adult=True),
    Site("manhwa18", "Manhwa18", ("W:manhwa18",), adult=True),
    Site("mangadistrict", "Manga District", ("P:mangadistrict",), adult=True),
    Site("omega", "Omega Scans", ("P:omgeascans",), adult=True),
    # Sites on the Madara WordPress theme: one shared scraper, address in _OPTIONS.
    Site("madaradex", "MadaraDex", ("S:madara/madaradex",)),
    Site("kensscan", "Kensscan", ("S:madara/kensscan",)),
    Site("zazamanga", "Zazamanga", ("S:madara/zazamanga",)),
    Site("aquamanga", "Aqua Manga", ("S:madara/aquamanga",)),
    Site("topmanhua", "TopManhua", ("S:madara/topmanhua",)),
    Site("cocomic", "Cocomic", ("S:madara/cocomic",)),
    Site("bunmanga", "Bun Manga", ("S:madara/bunmanga",)),
    Site("rubycomics", "Ruby Comics", ("S:madara/rubycomics",)),
    Site("yakshacomics", "Yaksha Comics", ("S:madara/yakshacomics",)),
    Site("setsuscans", "Setsu Scans", ("S:madara/setsuscans",)),
    Site("manhwatoon", "Manhwa Toon", ("S:madara/manhwatoon",)),
    Site("apollcomics", "Apoll Comics", ("S:madara/apollcomics",), lang="es"),
    Site("barmanga", "BarManga", ("S:madara/barmanga",), lang="es"),
    Site("dragontranslation", "Dragon Translation", ("S:madara/dragontranslation",), lang="es"),
    Site("toonily", "Toonily", ("S:madara/toonily",)),
    Site("mangasnosekai", "Mangas No Sekai", ("S:madara/mangasnosekai",), lang="es"),
    Site("taurusfansub", "Taurus Fansub", ("S:madara/taurusfansub",), lang="es"),
    Site("frierenonline", "Frieren Online", ("S:madara/frierenonline",)),
    Site("manhuanext", "ManhuaNext", ("S:madara/manhuanext",)),
    Site("mangagg", "MangaGG", ("S:madara/mangagg",)),
    Site("inmortalscan", "Inmortal Scan", ("S:madara/inmortalscan",), lang="es"),
    Site("hadesnofansub", "Hades no Fansub", ("S:madara/hadesnofansub",), lang="es"),
    Site("webtoonxyz", "WebtoonXYZ", ("S:madara/webtoonxyz",)),
    Site("mangadass", "Manga Dass", ("S:madara/mangadass",)),
    Site("rizzcomic", "Rizz Comic", ("S:mangathemesia/rizzcomic",)),
    Site("bloomscans", "Bloom Scans", ("S:mangathemesia/bloomscans",), lang="es"),
    Site("comicasura", "Comic Asura", ("S:mangathemesia/comicasura",)),
    Site("rokaricomics", "Rokari Comics", ("S:mangathemesia/rokaricomics",)),
    Site("mangatv", "Manga TV", ("S:mangathemesia/mangatv",), lang="es"),
    Site("evascans", "Eva Scans", ("S:mangathemesia/evascans",)),
    Site("madarascans", "Madara Scans", ("S:mangathemesia/madarascans",)),
    Site("athreascans", "Athrea Scans", ("S:mangathemesia/athreascans",)),
    Site("richtoscan", "RictoScan", ("S:madara/richtoscan",), lang="es"),
    Site("begatranslation", "Bega Translation", ("S:madara/begatranslation",), lang="es"),
    Site("dragontea", "DragonTea", ("S:madara/dragontea",)),
    Site("brainrotcomics", "BrainRot Comics", ("S:madara/brainrotcomics",)),
    Site("toonizy", "Toonizy", ("S:madara/toonizy",)),
    Site("inventariooculto", "Inventario Oculto", ("S:madara/inventariooculto",), lang="es"),
    Site("kissmangain", "Kissmanga.in", ("S:madara/kissmangain",)),
    Site("manhwabuddy", "ManhwaBuddy", ("S:yiimanga/manhwabuddy",)),
    Site("toongodcc", "ToonGod", ("S:yiimanga/toongodcc",)),
    Site("manhwaonline", "ManhwaOnline", ("S:yiimanga/manhwaonline",)),
    Site("manhwagalaxy", "ManhwaGalaxy", ("S:yiimanga/manhwagalaxy",)),
    Site("manhwaddict", "Manhwaddict", ("S:yiimanga/manhwaddict",)),
    # Adult sites (shown only when 18+ is on in settings).
    Site("manhwa68", "Manhwa68", ("S:madara/manhwa68",), adult=True),
    Site("manhwacomics", "Manhwa Comics", ("S:madara/manhwacomics",), adult=True),
    Site("manhwahubto", "ManhwaHub.to", ("S:madara/manhwahubto",), adult=True),
    Site("manhwa18today", "Manhwa18.today", ("S:madara/manhwa18today",), adult=True),
    Site("manga18x", "Manga 18x", ("S:madara/manga18x",), adult=True),
    Site("mangahot", "MangaHot", ("S:madara/mangahot",), adult=True),
    Site("mangamaniacs", "MangaManiacs", ("S:madara/mangamaniacs",), adult=True),
    Site("octopusmanga", "OctopusManga", ("S:madara/octopusmanga",), adult=True),
    Site("cucumbermanga", "Cucumber Manga", ("S:madara/cucumbermanga",), adult=True),
    Site("rosesquadscans", "Rose Squad Scans", ("S:madara/rosesquadscans",), adult=True),
    Site("seraphicdeviltry", "SeraphicDeviltry", ("S:madara/seraphicdeviltry",), adult=True),
    Site("wildtoon", "Wildtoon", ("S:mangathemesia/wildtoon",), adult=True),
    Site("hentaideck", "HentaiDeck", ("S:mangathemesia/hentaideck",), adult=True),
    Site("fourporncomic", "4PornComic", ("S:yiimanga/fourporncomic",), adult=True),
    Site("myreadingcomic", "MyReadingComic", ("S:yiimanga/myreadingcomic",), adult=True),
    Site("mundomanhwa", "Mundo Manhwa", ("S:madara/mundomanhwa",), "es", adult=True),
    Site("vermanhwas", "Ver Manhwas", ("S:madara/vermanhwas",), "es", adult=True),
    Site("toones", "Toon-es", ("S:madara/toones",), "es", adult=True),
    Site("tmomanhwa", "TmoManhwa", ("S:yiimanga/tmomanhwa",), "es", adult=True),
    Site("leermanhwas", "LeerManhwas", ("S:yiimanga/leermanhwas",), "es", adult=True),
    Site("lectorhentai", "Lector Hentai", ("S:mangathemesia/lectorhentai",), "es", adult=True),
    Site("fastestmanga", "Fastest Manga", ("S:madara/fastestmanga",)),
    Site("boratscans", "Borat Scans", ("S:madara/boratscans",)),
    Site("decadencescans", "Decadence Scans", ("S:madara/decadencescans",)),
    Site("gakamangas", "GakaMangas", ("S:madara/gakamangas",)),
    Site("gdscans", "GalaxyDegen Scans", ("S:madara/gdscans",)),
    Site("gourmetsupremacy", "Gourmet Scans", ("S:madara/gourmetsupremacy",)),
    Site("hunlightcomics", "Hunlight Comics", ("S:madara/hunlightcomics",)),
    Site("ksgroupscans", "KSGroup Scans", ("S:madara/ksgroupscans",)),
    Site("lhtranslation", "LH Translation", ("S:madara/lhtranslation",)),
    Site("linkmanga", "LinkManga", ("S:madara/linkmanga",)),
    Site("lovesjane", "Lovesjane Scans", ("S:madara/lovesjane",)),
    Site("mangaeclipse", "Manga Eclipse", ("S:madara/mangaeclipse",)),
    Site("mangaowl", "MangaOwl", ("S:madara/mangaowl",)),
    Site("mangareadorg", "MangaRead.org", ("S:madara/mangareadorg",)),
    Site("mangasushi", "Mangasushi", ("S:madara/mangasushi",)),
    Site("manhuahot", "ManhuaHot", ("S:madara/manhuahot",)),
    Site("manhwareads", "Manhwa Reads", ("S:madara/manhwareads",)),
    Site("sleepytranslations", "Sleepy Translations", ("S:madara/sleepytranslations",)),
    Site("tritinia", "Tritinia Scans", ("S:madara/tritinia",)),
    Site("kokomangas", "KokoMangas", ("S:madara/kokomangas",)),
    Site("allporncomicio", "AllPornComic.io", ("S:madara/allporncomicio",), adult=True),
    Site("apcomics", "AP Comics", ("S:madara/apcomics",), adult=True),
    Site("cartoonporn", "CartoonPorn", ("S:madara/cartoonporn",), adult=True),
    Site("ero18x", "Ero18x", ("S:madara/ero18x",), adult=True),
    Site("gedecomix", "GEDE Comix", ("S:madara/gedecomix",), adult=True),
    Site("mangaforfree", "MangaForFree", ("S:madara/mangaforfree",), adult=True),
    Site("manhwaden", "ManhwaDen", ("S:madara/manhwaden",), adult=True),
    Site("pornhwaz", "Pornhwaz", ("S:madara/pornhwaz",), adult=True),
    Site("webtoonscan", "WebtoonScan", ("S:madara/webtoonscan",), adult=True),
    Site("yaoiscan", "YaoiScan", ("S:madara/yaoiscan",), adult=True),
    Site("akazascans", "Akaza Scans", ("S:mangathemesia/akazascans",)),
    Site("arenascan", "Arena Scans", ("S:mangathemesia/arenascan",)),
    Site("asterscans", "Aster Scans", ("S:mangathemesia/asterscans",)),
    Site("lagoonscans", "Lagoon Scans", ("S:mangathemesia/lagoonscans",)),
    Site("mangatrend", "Manga Trend", ("S:mangathemesia/mangatrend",)),
    Site("rackus", "Rackus", ("S:mangathemesia/rackus",)),
    Site("ragescans", "Rage Scans", ("S:mangathemesia/ragescans",)),
    Site("ravenscans", "Raven Scans", ("S:mangathemesia/ravenscans",)),
    Site("scythescans", "Scythe Scans", ("S:mangathemesia/scythescans",)),
    Site("violetmanga", "Violet Scans", ("S:mangathemesia/violetmanga",)),
    Site("manhwa18tx", "Manhwa18TX", ("S:yiimanga/manhwa18tx",), adult=True),
    Site("houseofotakus", "House Of Otakus", ("S:madara/houseofotakus",), "es"),
    Site("kazokuden", "Kazoku Den", ("S:madara/kazokuden",), "es"),
    Site("marmota", "Marmota", ("S:madara/marmota",), "es"),
    Site("monopolymanhua", "Monopoly Scan", ("S:madara/monopolymanhua",), "es"),
    Site("ragnarokscanlation", "Ragnarok Scanlation", ("S:madara/ragnarokscanlation",), "es"),
    Site("topcomicporno", "TopComicPorno", ("S:madara/topcomicporno",), "es", adult=True),
    Site("seraphicdeviltryes", "SeraphicDeviltry ES", ("S:madara/seraphicdeviltryes",), "es", adult=True),
    Site("yurionline", "Yuri-Online", ("S:madara/yurionline",), "es", adult=True),
    Site("lectovela", "Miau Scan", ("S:mangathemesia/lectovela",), "es"),
    Site("bokugents", "BokugenTranslation", ("S:mangathemesia/bokugents",), "es"),
    Site("legionscans", "Cerberus Series", ("S:mangathemesia/legionscans",), "es"),
    Site("nekoproject", "NekoScans", ("S:mangathemesia/nekoproject",), "es"),
    Site("rakuentranslations", "Rakuen Translations", ("S:mangathemesia/rakuentranslations",), "es"),
    Site("uchuujinmangas", "Uchuujin Projects", ("S:mangathemesia/uchuujinmangas",), "es"),
    Site("undertranslations", "UnderTranslations", ("S:mangathemesia/undertranslations",), "es"),
    Site("asialotus", "Asia Lotus", ("S:mangathemesia/asialotus",), "es", adult=True),
    Site("bymichiby", "Bymichi Scan", ("S:mangathemesia/bymichiby",), "es", adult=True),
    Site("mangafox", "MangaFox.fun", ("S:mangahub/mangafox",)),
    Site("mangahere", "MangaHere", ("S:mangahub/mangahere",)),
    Site("mangahubio", "MangaHub", ("S:mangahub/mangahubio",)),
    Site("mangakakalotfun", "Mangakakalot.fun", ("S:mangahub/mangakakalotfun",)),
    Site("manganel", "MangaNel", ("S:mangahub/manganel",)),
    Site("mangaonlinefun", "MangaOnline.fun", ("S:mangahub/mangaonlinefun",)),
    Site("mangapanda", "MangaPanda.onl", ("S:mangahub/mangapanda",)),
    Site("mangareadersite", "MangaReader.site", ("S:mangahub/mangareadersite",)),
    Site("mangatoday", "MangaToday", ("S:mangahub/mangatoday",)),
    Site("1manga", "1Manga.co", ("S:mangahub/1manga",)),
    Site("onemangainfo", "OneManga.info", ("S:mangahub/onemangainfo",)),
    Site("clanmanhwa", "ClanManhwa", ("S:zinmangaart/clanmanhwa",)),
    Site("harimanga", "HariManga.co.uk", ("S:zinmangaart/harimanga",)),
    Site("harimangaus", "HariManga.us.com", ("S:zinmangaart/harimangaus",)),
    Site("kunmangacouk", "KunManga.co.uk", ("S:zinmangaart/kunmangacouk",)),
    Site("kunmangaonline", "Kun Manga Online", ("S:zinmangaart/kunmangaonline",)),
    Site("zinmangaart", "ZinManga.art", ("S:zinmangaart/zinmangaart",)),
    Site("zinmanganet", "Zinmanga.net", ("S:zinmangaart/zinmanganet",)),
    Site("manga18me", "Manga18.me", ("S:yiimadara/manga18me",), adult=True),
    Site("manhwa18cc", "Manhwa18.cc", ("S:yiimadara/manhwa18cc",), adult=True),
    Site("manhwausnet", "ManhwaUS.net", ("S:yiimadara/manhwausnet",), adult=True),
    Site("readmanga18", "ReadManga18", ("S:yiimadara/readmanga18",), adult=True),
    Site("seinagi", "Seinagi", ("S:foolslide/seinagi",)),
    Site("seinagies", "Seinagi ES", ("S:foolslide/seinagies",), "es"),
    Site("seinagiadulto", "Seinagi Adulto", ("S:foolslide/seinagiadulto",), "es", adult=True),
    Site("deathtollscans", "Death Toll Scans", ("S:foolslide/deathtollscans",)),
    Site("mangatellers", "Mangatellers", ("S:foolslide/mangatellers",)),
    Site("lolivault", "Lolivault", ("S:foolslide/lolivault",), "es", adult=True),
    Site("menudofansub", "Menudo-Fansub", ("S:foolslide/menudofansub",), "es"),
    Site("noranofansub", "Nora no Fansub", ("S:foolslide/noranofansub",), "es"),
    Site("pzykosis666hfansub", "Pzykosis666HFansub", ("S:foolslide/pzykosis666hfansub",), "es", adult=True),
    Site("divascans", "Diva Scans", ("S:vinetheme/divascans",)),
    Site("drakecomic", "Drake Scans", ("S:vinetheme/drakecomic",)),
    Site("elftoon", "Elf Toon", ("S:vinetheme/elftoon",)),
    Site("kaynscans", "Kayn Scans", ("S:vinetheme/kaynscans",)),
    Site("noveldex", "NovelDex", ("S:vinetheme/noveldex",), adult=True),
    Site("valirscans", "Valir Scans", ("S:vinetheme/valirscans",)),
    Site("readsnk", "Read Attack on Titan", ("S:mangacatalog/readsnk",)),
    Site("readberserk", "Read Berserk", ("S:mangacatalog/readberserk",)),
    Site("readbleachmanga", "Read Bleach", ("S:mangacatalog/readbleachmanga",)),
    Site("bluelockread", "Read Blue Lock", ("S:mangacatalog/bluelockread",)),
    Site("readchainsawman", "Read Chainsaw Man", ("S:mangacatalog/readchainsawman",), adult=True),
    Site("readfairytail", "Read Fairy Tail", ("S:mangacatalog/readfairytail",)),
    Site("readichithewitch", "Read Ichi the Witch", ("S:mangacatalog/readichithewitch",)),
    Site("readjujutsukaisen", "Read Jujutsu Kaisen", ("S:mangacatalog/readjujutsukaisen",)),
    Site("readkagurabachimanga", "Read Kagurabachi", ("S:mangacatalog/readkagurabachimanga",)),
    Site("readkingdom", "Read Kingdom", ("S:mangacatalog/readkingdom",)),
    Site("read7deadlysins", "Read Nanatsu no Taizai", ("S:mangacatalog/read7deadlysins",)),
    Site("readonepiece", "Read One Piece", ("S:mangacatalog/readonepiece",)),
    Site("readopm", "Read One-Punch Man", ("S:mangacatalog/readopm",)),
    Site("readsakadays", "Read Sakamoto Days", ("S:mangacatalog/readsakadays",)),
    Site("readsololeveling", "Read Solo Leveling", ("S:mangacatalog/readsololeveling",)),
    Site("tokyoghoulre", "Read Tokyo Ghoul", ("S:mangacatalog/tokyoghoulre",)),
    Site("thetowerofgod", "Tower of God", ("S:mangacatalog/thetowerofgod",)),
    Site("artlapsa", "Art Lapsa", ("S:keyoapp/artlapsa",)),
    Site("asmotoon", "Asmodeus Scans", ("S:keyoapp/asmotoon",)),
    Site("erisscans", "Eris Scans", ("S:keyoapp/erisscans",), adult=True),
    Site("kaizenscan", "Kaizen Scan", ("S:keyoapp/kaizenscan",), adult=True),
    Site("kewnscans", "Kewn Scans", ("S:keyoapp/kewnscans",)),
    Site("kitsunedawn", "Kitsune Dawn", ("S:keyoapp/kitsunedawn",)),
    Site("meitoon", "MeiToon", ("S:keyoapp/meitoon",)),
    Site("mistscans", "Mist Scans", ("S:keyoapp/mistscans",)),
    Site("nyanukafe", "Nyanu Kafe", ("S:keyoapp/nyanukafe",)),
    Site("ritharscans", "RitharScans", ("S:keyoapp/ritharscans",)),
    Site("sirenscans", "Siren Scans", ("S:keyoapp/sirenscans",)),
    Site("genztoons", "Genz Toons", ("S:keyoapp/genztoons",)),
    Site("timelesstoons", "TimelessToons", ("S:keyoapp/timelesstoons",)),
    Site("writerscans", "Writer Scans", ("S:keyoapp/writerscans",)),
    Site("kaijimanga", "Kaiji Manga Online", ("S:solomanga/kaijimanga",)),
    Site("maidsama", "Read Maid Sama Manga Online", ("S:solomanga/maidsama",)),
    Site("1punchman", "One Punch Man Online", ("S:solomanga/1punchman",)),
    Site("ruridragon", "RuriDragon Manga Online", ("S:solomanga/ruridragon",)),
    Site("exiledheavyknight", "Read The Exiled Heavy Knight Manga Online", ("S:solomanga/exiledheavyknight",)),
    Site("mangaclub", "Manga Club", ("S:mangaverse/mangaclub",)),
    Site("d34donescan", "Monochrome Scans", ("S:monochrome/d34donescan",)),
    Site("bakkin", "Bakkin", ("S:bakkin/bakkin",)),
    Site("18porncomic", "18 Porn Comic", ("S:manga18/18porncomic",), adult=True),
    Site("manga18club", "Manga18.Club", ("S:manga18/manga18club",), adult=True),
    Site("chochox", "ChoChoX", ("S:vercomics/chochox",), adult=True, lang="es"),
    Site("vercomicsporno", "VCP", ("S:vercomics/vercomicsporno",), adult=True, lang="es"),
    Site("vermangasporno", "VMP", ("S:vercomics/vermangasporno",), adult=True, lang="es"),
    Site("mahoushoujobu", "Magical Translators", ("S:guya/mahoushoujobu",)),
    Site("danke", "Danke fürs Lesen", ("S:guya/danke",)),
    Site("guya", "Guya", ("S:guya/guya",)),
    Site("hachirumi", "Hachirumi", ("S:guya/hachirumi",)),
    Site("manhuascans", "Goda", ("S:goda/manhuascans",)),
    Site("manganow", "MangaNow", ("S:mangareader/manganow",)),
    Site("arcrelight", "Arc-Relight", ("S:mangadventure/arcrelight",)),
    Site("assortedscans", "Assorted Scans", ("S:mangadventure/assortedscans",)),
    Site("chifatong", "Lector Asteria", ("S:moonlighttl/chifatong",), lang="es"),
    Site("moonlighttl", "Traducciones Moonlight", ("S:moonlighttl/moonlighttl",), lang="es"),
    Site("kencomics", "Ken Scans", ("S:renascans/kencomics",)),
    Site("renascans", "Renascans", ("S:renascans/renascans",)),
    Site("nyxscans", "Nyx Scans", ("S:iken/nyxscans",)),
    Site("orionscans", "Orion Scans", ("S:iken/orionscans",)),
    Site("sanascans", "Sana Scans", ("S:iken/sanascans",)),
    Site("ezmanga", "EZmanga", ("S:ezmanhwa/ezmanga",)),
    Site("qimanga", "QiScans", ("S:ezmanhwa/qimanga",)),
    Site("luacomic", "Lua Scans", ("S:heancms/luacomic",)),
    Site("hentaihand", "HentaiHand", ("S:hentaihand/hentaihand",), adult=True),
    Site("nhentaicom", "nHentai.com (unoriginal)", ("S:hentaihand/nhentaicom",), adult=True),
    Site("comizy", "Comizy", ("S:mangak/comizy",)),
    Site("mangakio", "MangaK", ("S:mangak/mangakio",)),
    Site("toontop", "ToonTop", ("S:mangak/toontop",), adult=True),
    Site("mangataro", "MangaTaro", ("S:mangataro/mangataro",)),
    Site("roliascan", "Rolia Scan", ("S:mangataro/roliascan",)),
    Site("manhuarmtl", "Manhuarm", ("S:manhuarm/manhuarmtl",)),
    Site("mtlmanga", "Manga MTL", ("S:manhuarm/mtlmanga",)),
    Site("readcomicsonline", "Read Comics Online", ("S:mmrcms/readcomicsonline",)),
    Site("anzmanga", "AnzManga", ("S:mmrcms/anzmanga",), lang="es"),
    Site("murimscans", "MurimScan", ("S:zeistmanga/murimscans",)),
    Site("darkroomfansub", "Dark Room Fansub", ("S:zeistmanga/darkroomfansub",), adult=True, lang="es"),
    Site("datgarscanlation", "Dat-Gar Scan", ("S:zeistmanga/datgarscanlation",), lang="es"),
    Site("hibonbl", "Hibon BL Scanlation", ("S:zeistmanga/hibonbl",), lang="es"),
    Site("jentranslation", "JenTranslation", ("S:zeistmanga/jentranslation",), adult=True, lang="es"),
    Site("kokkokutei", "Kokkokutei Scan KT", ("S:zeistmanga/kokkokutei",), lang="es"),
    Site("mangadrama", "Manga Drama", ("S:initmanga/mangadrama",), adult=True),
    Site("mgread", "Mgread.io", ("S:initmanga/mgread",)),
    Site("mangabats", "Mangabat", ("S:mangabox/mangabats",)),
    Site("asmhentai", "AsmHentai", ("S:galleryadults/asmhentai",), adult=True),
    Site("hentaiclap", "HentaiClap", ("S:galleryadults/hentaiclap",), adult=True),
    Site("hentaienvy", "HentaiEnvy", ("S:galleryadults/hentaienvy",), adult=True),
    Site("hentaiera", "HentaiEra", ("S:galleryadults/hentaiera",), adult=True),
    Site("hentaifox", "HentaiFox", ("S:galleryadults/hentaifox",), adult=True),
    Site("hentairox", "HentaiRox", ("S:galleryadults/hentairox",), adult=True),
    Site("hentaizap", "HentaiZap", ("S:galleryadults/hentaizap",), adult=True),
    Site("imhentai", "IMHentai", ("S:galleryadults/imhentai",), adult=True),
    Site("nhentaito", "NHentai.to", ("S:galleryadults/nhentaito",), adult=True),
    Site("nhentaixxx", "NHentai.xxx", ("S:galleryadults/nhentaixxx",), adult=True),
    Site("xoxocomic", "XOXO Comics", ("S:wpcomics/xoxocomic",)),
    Site("8muses", "8Muses", ("S:eromuse/8muses",), adult=True),
    Site("erofus", "Erofus", ("S:eromuse/erofus",), adult=True),
    Site("mangahome", "MangaHome", ("S:mangathemesia/mangahome",)),
    Site("mangafree", "Mangafree", ("S:madara/mangafree",)),
    Site("coffeemanga", "Coffee Manga", ("S:mangathemesia/coffeemanga",)),
    Site("mangaparktv", "MangaPark.tv", ("S:madara/mangaparktv",)),
    Site("toongod", "ToonGod.cc", ("S:yiimanga/toongod",)),
    Site("manhwaclub", "ManhwaClub.net", ("S:madara/manhwaclub",), adult=True),
    Site("hentai20", "Hentai20", ("S:yiimanga/hentai20",), adult=True),
    Site("hentaidesi", "Hentai Desi", ("S:mangathemesia/hentaidesi",), adult=True),
    Site("topmanhuafan", "TopManhua.fan", ("S:madara/topmanhuafan",)),
    Site("heavenmanga", "HeavenManga", ("S:madara/heavenmanga",), lang="es"),
    # Keiyoushi census round: uniform-theme sites (DNS-verified).
    Site("omegascans", "Omega Scans", ("S:heancms/omegascans",), adult=True),
    Site("allporncomic", "AllPornComic", ("S:madara/allporncomic",), adult=True),
    Site("hm2d", "HM2D", ("S:madara/hm2d",), adult=True),
    Site("hentai1io", "Hentai1.io", ("S:madara/hentai1io",), adult=True),
    Site("hentai4free", "Hentai4Free", ("S:madara/hentai4free",), adult=True),
    Site("hentaixcomic", "HentaiXComic", ("S:madara/hentaixcomic",), adult=True),
    Site("hentaixdickgirl", "HentaiXDickgirl", ("S:madara/hentaixdickgirl",), adult=True),
    Site("hentaixyuri", "HentaiXYuri", ("S:madara/hentaixyuri",), adult=True),
    Site("lgbtics", "Lgbtics", ("S:madara/lgbtics",), adult=True),
    Site("lilymanga", "Lily Manga", ("S:madara/lilymanga",)),
    Site("manga18free", "Manga18Free", ("S:madara/manga18free",), adult=True),
    Site("mangaforfreecom", "Mangaforfree.com", ("S:madara/mangaforfreecom",), adult=True),
    Site("mangafree2", "Mangafree", ("S:madara/mangafree2",), adult=True),
    Site("mangahot2", "MangaHot", ("S:madara/mangahot2",), adult=True),
    Site("manhuaus2", "ManhuaUS", ("S:madara/manhuaus2",)),
    Site("novelcrow", "NovelCrow", ("S:madara/novelcrow",), adult=True),
    Site("orchisasia", "Orchisasia", ("S:madara/orchisasia",), adult=True),
    Site("doujinshell", "DoujinsHell", ("S:madara/doujinshell",), lang="es", adult=True),
    Site("topcomicpornonet", "TopComicPorno.net", ("S:madara/topcomicpornonet",), lang="es", adult=True),
    Site("acervohentai", "Acervo Hentai", ("S:madara/acervohentai",), lang="pt", adult=True),
    Site("amuy", "Amuy", ("S:madara/amuy",), lang="pt"),
    Site("arthurscan", "Arthur Scan", ("S:madara/arthurscan",), lang="pt"),
    Site("blackparadise", "Black Paradise", ("S:madara/blackparadise",), lang="pt", adult=True),
    Site("cafecomyaoi", "Café com Yaoi", ("S:madara/cafecomyaoi",), lang="pt"),
    Site("covenscan", "Coven Scan", ("S:madara/covenscan",), lang="pt", adult=True),
    Site("euphoriascan", "Euphoria Scan", ("S:madara/euphoriascan",), lang="pt", adult=True),
    Site("flowermanganet", "FlowerManga.net", ("S:madara/flowermanganet",), lang="pt"),
    Site("hanamiheaven", "Hanami Heaven", ("S:madara/hanamiheaven",), lang="pt", adult=True),
    Site("hentaitecanet", "Hentai Teca.net", ("S:madara/hentaitecanet",), lang="pt", adult=True),
    Site("hentaiteca", "Hentai Teca", ("S:madara/hentaiteca",), lang="pt", adult=True),
    Site("hotcabaretscan", "Hot Cabaret Scan", ("S:madara/hotcabaretscan",), lang="pt"),
    Site("inkapk", "Inkapk", ("S:madara/inkapk",), lang="pt", adult=True),
    Site("borutoexplorer", "Boruto Explorer", ("S:madara/borutoexplorer",), lang="pt"),
    Site("kamisamaexplorer", "Kami Sama Explorer", ("S:madara/kamisamaexplorer",), lang="pt"),
    Site("mangalivreto", "Manga Livre.to", ("S:madara/mangalivreto",), lang="pt"),
    Site("minitwoscan", "MiniTwo Scan", ("S:madara/minitwoscan",), lang="pt"),
    Site("mrtenzus", "MR Tenzus", ("S:madara/mrtenzus",), lang="pt", adult=True),
    Site("nebulosascan", "Nebulosa Scan", ("S:madara/nebulosascan",), lang="pt"),
    Site("ninjascan", "Ninja Scan", ("S:madara/ninjascan",), lang="pt"),
    Site("nocturnesummer", "Nocturne Summer", ("S:madara/nocturnesummer",), lang="pt"),
    Site("portalyaoi", "Portal Yaoi", ("S:madara/portalyaoi",), lang="pt", adult=True),
    Site("pinkseaunicorn", "Pink Sea Unicorn", ("S:madara/pinkseaunicorn",), lang="pt", adult=True),
    Site("huntersscan", "Hunters Scan", ("S:madara/huntersscan",), lang="pt"),
    Site("fleurblanche", "Fleur Blanche", ("S:madara/fleurblanche",), lang="pt", adult=True),
    Site("tankouhentai", "Tankou Hentai", ("S:madara/tankouhentai",), lang="pt", adult=True),
    Site("tiamanhwa", "Tia Manhwa", ("S:madara/tiamanhwa",), lang="pt", adult=True),
    Site("littletyrant", "Little Tyrant", ("S:madara/littletyrant",), lang="pt"),
    Site("yaoifanclub", "Yaoi Fan Club", ("S:madara/yaoifanclub",), lang="pt"),
    Site("yurionair", "Yuri on Air", ("S:madara/yurionair",), lang="pt"),
    Site("klikmanga", "KlikManga", ("S:madara/klikmanga",), lang="id"),
    Site("otascans", "Ota Scans", ("S:madara/otascans",), lang="id"),
    Site("tsundokutraducoes", "Tsundoku Traduções", ("S:mangathemesia/tsundokutraducoes",), lang="pt"),
    Site("ngomik", "Ngomik", ("S:mangathemesia/ngomik",), lang="id"),
    Site("astralscans", "Astral Scans", ("S:mangathemesia/astralscans",), lang="id", adult=True),
    Site("dojingnet", "Dojing.net", ("S:mangathemesia/dojingnet",), lang="id", adult=True),
    Site("kanzenin", "Kanzenin", ("S:mangathemesia/kanzenin",), lang="id", adult=True),
    Site("kombatch", "Kombatch", ("S:mangathemesia/kombatch",), lang="id", adult=True),
    Site("komikdewasaart", "Komik Dewasa Art", ("S:mangathemesia/komikdewasaart",), lang="id", adult=True),
    Site("komikdewasak", "Komik Dewasak", ("S:mangathemesia/komikdewasak",), lang="id", adult=True),
    Site("komikindo", "Komikindo", ("S:mangathemesia/komikindo",), lang="id", adult=True),
    Site("komikmu", "Komikmu", ("S:mangathemesia/komikmu",), lang="id", adult=True),
    Site("komikstation", "Komik Station", ("S:mangathemesia/komikstation",), lang="id"),
    Site("komiktap", "Komiktap", ("S:mangathemesia/komiktap",), lang="id", adult=True),
    Site("kumapoi", "KumaPoi", ("S:mangathemesia/kumapoi",), lang="id", adult=True),
    Site("kuromanga", "Kuro Manga", ("S:mangathemesia/kuromanga",), lang="id"),
    Site("mangacan", "Manga Can", ("S:mangathemesia/mangacan",), lang="id"),
    Site("mangasusu", "Mangasusu", ("S:mangathemesia/mangasusu",), lang="id", adult=True),
    Site("mihentai", "Mihentai", ("S:mangathemesia/mihentai",), lang="id", adult=True),
    Site("noromax", "Noromax", ("S:mangathemesia/noromax",), lang="id"),
    Site("rosyscans", "Rosyscans", ("S:mangathemesia/rosyscans",), lang="id"),
    Site("sasangeyou", "Sasangeyou", ("S:mangathemesia/sasangeyou",), lang="id", adult=True),
    Site("manhwalandbaby", "ManhwaLand.baby", ("S:mangathemesia/manhwalandbaby",), lang="id", adult=True),
    Site("manhwaonline2", "ManhwaOnline", ("S:yiimanga/manhwaonline2",)),
    Site("yaoiscan2", "YaoiScan", ("S:yiimanga/yaoiscan2",)),

)}
LANGUAGES = {"es-la": "es"}
def site_name(key: str) -> str:
    """A site's display name, or the key itself when the site is gone (old saved data)."""
    site = SITES.get(key)
    return site.name if site else key


_OPTIONS = {
    "P:mangadex/es": {"language": ("es-la", "es")},
    # Every site running the Madara theme uses the same scraper (sources/scrapers/madara.py).
    "S:madara/madaradex": {"base_url": "https://madaradex.org", "sf": "madaradex"},
    "S:madara/kensscan": {"base_url": "https://kensscan.com", "sf": "kensscan"},
    "S:madara/zazamanga": {"base_url": "https://www.zazamanga.com", "sf": "zazamanga"},
    "S:madara/aquamanga": {"base_url": "https://aquamanga.io", "sf": "aquamanga"},
    "S:madara/topmanhua": {"base_url": "https://mangatop.org", "sf": "topmanhua"},
    "S:goku/mangagoku": {"base_url": "https://www.mangagoku.com", "sf": "goku"},
    "S:goku/saiyanmanga": {"base_url": "https://www.saiyanmanga.com", "sf": "saiyan"},
    "S:goku/manhwafan": {"base_url": "https://www.manhwafan.com", "sf": "clan"},
    "S:madara/cocomic": {"base_url": "https://cocomic.co", "sf": "cocomic"},
    "S:madara/bunmanga": {"base_url": "https://bunmanga.com", "sf": "bunmanga"},
    "S:madara/rubycomics": {"base_url": "https://rubycomics.net", "sf": "rubycomics"},
    "S:madara/yakshacomics": {"base_url": "https://yakshacomics.com", "sf": "yakshacomics"},
    "S:madara/setsuscans": {"base_url": "https://setsuscans.com", "sf": "setsuscans"},
    "S:madara/manhwatoon": {"base_url": "https://www.manhwatoon.com", "sf": "manhwatoon"},
    "S:madara/apollcomics": {"base_url": "https://apollcomics.es", "sf": "apollcomics"},
    "S:madara/barmanga": {"base_url": "https://archiviumbar.com", "sf": "barmanga"},
    "S:madara/dragontranslation": {"base_url": "https://dragontranslation.org", "sf": "dragontranslation"},
    "S:madara/toonily": {"base_url": "https://toonily.com", "sf": "toonily"},
    "S:madara/mangasnosekai": {"base_url": "https://mangasnosekai.com", "sf": "mangasnosekai"},
    "S:madara/taurusfansub": {"base_url": "https://lectortaurus.com", "sf": "taurusfansub"},
    "S:madara/frierenonline": {"base_url": "https://www.frieren.online", "sf": "frierenonline"},
    "S:madara/manhuanext": {"base_url": "https://manhuanext.com", "sf": "manhuanext"},
    "S:madara/mangagg": {"base_url": "https://mangagg.com", "sf": "mangagg"},
    "S:madara/inmortalscan": {"base_url": "https://scan-inmortal.com", "sf": "inmortalscan"},
    "S:madara/hadesnofansub": {"base_url": "https://lectorhades.latamtoon.com", "sf": "hadesnofansub"},
    "S:madara/webtoonxyz": {"base_url": "https://www.webtoon.xyz", "sf": "webtoonxyz"},
    "S:madara/mangadass": {"base_url": "https://mangadass.com", "sf": "mangadass"},
    # Sites on the MangaThemesia WordPress theme (sources/scrapers/mangathemesia.py).
    "S:mangathemesia/rizzcomic": {"base_url": "https://rizzfables.com", "sf": "rizzcomic"},
    "S:mangathemesia/bloomscans": {"base_url": "https://bloomscans.com", "sf": "bloomscans"},
    "S:mangathemesia/comicasura": {"base_url": "https://comicasura.net", "sf": "comicasura"},
    "S:mangathemesia/rokaricomics": {"base_url": "https://rokaricomics.com", "sf": "rokaricomics"},
    "S:mangathemesia/mangatv": {"base_url": "https://mangatv.net", "sf": "mangatv"},
    "S:mangathemesia/evascans": {"base_url": "https://evascans.net", "sf": "evascans"},
    "S:mangathemesia/madarascans": {"base_url": "https://madarascans.net", "sf": "madarascans"},
    "S:mangathemesia/athreascans": {"base_url": "https://athreascans.com", "sf": "athreascans"},
    "S:madara/richtoscan": {"base_url": "https://r1.richtoon.top", "sf": "richtoscan"},
    "S:madara/begatranslation": {"base_url": "https://begatranslation.com", "sf": "begatranslation"},
    "S:madara/dragontea": {"base_url": "https://dragontea.ink", "sf": "dragontea"},
    "S:madara/brainrotcomics": {"base_url": "https://brainrotcomics.com", "sf": "brainrotcomics"},
    "S:madara/toonizy": {"base_url": "https://toonizy.com", "sf": "toonizy"},
    "S:madara/inventariooculto": {"base_url": "https://inventariooculto.com", "sf": "inventariooculto"},
    "S:madara/kissmangain": {"base_url": "https://kissmanga.in", "sf": "kissmangain"},
    # Sites on the YiiManga WordPress theme (sources/scrapers/yiimanga.py).
    "S:yiimanga/manhwabuddy": {"base_url": "https://manhwabuddy.com", "sf": "manhwabuddy"},
    "S:yiimanga/toongodcc": {"base_url": "https://www.toongod.org", "sf": "toongodcc"},
    "S:yiimanga/manhwaonline": {"base_url": "https://manhwa-online.com", "sf": "manhwaonline"},
    "S:yiimanga/manhwagalaxy": {"base_url": "https://manhwagalaxy.com", "sf": "manhwagalaxy"},
    "S:yiimanga/manhwaddict": {"base_url": "https://manhwaddict.com", "sf": "manhwaddict"},
    # Adult sites.
    "S:madara/manhwa68": {"base_url": "https://manhwa68.com", "sf": "manhwa68"},
    "S:madara/manhwacomics": {"base_url": "https://manhwacomics.com", "sf": "manhwacomics"},
    "S:madara/manhwahubto": {"base_url": "https://manhwahub.to", "sf": "manhwahubto"},
    "S:madara/manhwa18today": {"base_url": "https://www.manhwa18.today", "sf": "manhwa18today"},
    "S:madara/manga18x": {"base_url": "https://manga18x.net", "sf": "manga18x"},
    "S:madara/mangahot": {"base_url": "https://mangafast.to", "sf": "mangahot"},
    "S:madara/mangamaniacs": {"base_url": "https://mangamaniacs.org", "sf": "mangamaniacs"},
    "S:madara/octopusmanga": {"base_url": "https://octopusmanga.com", "sf": "octopusmanga"},
    "S:madara/cucumbermanga": {"base_url": "https://cucumbermanga.com", "sf": "cucumbermanga"},
    "S:madara/rosesquadscans": {"base_url": "https://rosesquadscans.aishiteru.org", "sf": "rosesquadscans"},
    "S:madara/seraphicdeviltry": {"base_url": "https://seraphic-deviltry.com", "sf": "seraphicdeviltry"},
    "S:madara/mundomanhwa": {"base_url": "https://mundomanhwa.com", "sf": "mundomanhwa"},
    "S:madara/vermanhwas": {"base_url": "https://vermanhwa.com", "sf": "vermanhwas"},
    "S:madara/toones": {"base_url": "https://toon-es.com", "sf": "toones"},
    "S:mangathemesia/wildtoon": {"base_url": "https://wildtoon.com", "sf": "wildtoon", "directory": "webtoon"},
    "S:mangathemesia/hentaideck": {"base_url": "https://hentaideck.com", "sf": "hentaideck"},
    "S:mangathemesia/lectorhentai": {"base_url": "https://lectorhentai.com", "sf": "lectorhentai"},
    "S:yiimanga/fourporncomic": {"base_url": "https://4porncomic.com", "sf": "fourporncomic"},
    "S:yiimanga/myreadingcomic": {"base_url": "https://myreadingcomic.com", "sf": "myreadingcomic", "search_param": "q"},
    "S:yiimanga/tmomanhwa": {"base_url": "https://tmomanhwa.com", "sf": "tmomanhwa"},
    "S:yiimanga/leermanhwas": {"base_url": "https://leermanhwas.com", "sf": "leermanhwas"},
    "S:madara/fastestmanga": {"base_url": "https://fastestmanga.com", "sf": "fastestmanga"},
    "S:madara/boratscans": {"base_url": "https://boratscans.com", "sf": "boratscans"},
    "S:madara/decadencescans": {"base_url": "https://reader.decadencescans.com", "sf": "decadencescans"},
    "S:madara/gakamangas": {"base_url": "https://gakamangas.com", "sf": "gakamangas"},
    "S:madara/gdscans": {"base_url": "https://gdscans.com", "sf": "gdscans"},
    "S:madara/gourmetsupremacy": {"base_url": "https://gourmetsupremacy.com", "sf": "gourmetsupremacy"},
    "S:madara/hunlightcomics": {"base_url": "https://hunlightcomics.com", "sf": "hunlightcomics"},
    "S:madara/ksgroupscans": {"base_url": "https://ksgroupscans.com", "sf": "ksgroupscans"},
    "S:madara/lhtranslation": {"base_url": "https://lhtranslation.net", "sf": "lhtranslation"},
    "S:madara/linkmanga": {"base_url": "https://linkmanga.com", "sf": "linkmanga"},
    "S:madara/lovesjane": {"base_url": "https://lovesjane.site", "sf": "lovesjane"},
    "S:madara/mangaeclipse": {"base_url": "https://mangaeclipse.com", "sf": "mangaeclipse"},
    "S:madara/mangaowl": {"base_url": "https://mangaowl.io", "sf": "mangaowl"},
    "S:madara/mangareadorg": {"base_url": "https://mangaread.org", "sf": "mangareadorg"},
    "S:madara/mangasushi": {"base_url": "https://mangasushi.org", "sf": "mangasushi"},
    "S:madara/manhuahot": {"base_url": "https://manhuahot.com", "sf": "manhuahot"},
    "S:madara/manhwareads": {"base_url": "https://manhwareads.com", "sf": "manhwareads"},
    "S:madara/sleepytranslations": {"base_url": "https://sleepytranslations.com", "sf": "sleepytranslations"},
    "S:madara/tritinia": {"base_url": "https://tritinia.org", "sf": "tritinia"},
    "S:madara/kokomangas": {"base_url": "https://kokomangas.com", "sf": "kokomangas"},
    "S:madara/allporncomicio": {"base_url": "https://allporncomic.io", "sf": "allporncomicio"},
    "S:madara/apcomics": {"base_url": "https://apcomics.org", "sf": "apcomics"},
    "S:madara/cartoonporn": {"base_url": "https://cartoonporn.to", "sf": "cartoonporn"},
    "S:madara/ero18x": {"base_url": "https://ero18x.com", "sf": "ero18x"},
    "S:madara/gedecomix": {"base_url": "https://gedecomix.com", "sf": "gedecomix"},
    "S:madara/mangaforfree": {"base_url": "https://mangaforfree.net", "sf": "mangaforfree"},
    "S:madara/manhwaden": {"base_url": "https://manhwaden.com", "sf": "manhwaden"},
    "S:madara/pornhwaz": {"base_url": "https://pornhwaz.com", "sf": "pornhwaz"},
    "S:madara/webtoonscan": {"base_url": "https://webtoonscan.org", "sf": "webtoonscan"},
    "S:madara/yaoiscan": {"base_url": "https://yaoiscan.com", "sf": "yaoiscan"},
    "S:mangathemesia/akazascans": {"base_url": "https://akazascans.org", "sf": "akazascans"},
    "S:mangathemesia/arenascan": {"base_url": "https://arenascan.com", "sf": "arenascan"},
    "S:mangathemesia/asterscans": {"base_url": "https://asterscans.com", "sf": "asterscans"},
    "S:mangathemesia/lagoonscans": {"base_url": "https://lagoonscans.net", "sf": "lagoonscans"},
    "S:mangathemesia/mangatrend": {"base_url": "https://mangatrend.org", "sf": "mangatrend"},
    "S:mangathemesia/rackus": {"base_url": "https://rackusreads.com", "sf": "rackus"},
    "S:mangathemesia/ragescans": {"base_url": "https://ragescans.com", "sf": "ragescans"},
    "S:mangathemesia/ravenscans": {"base_url": "https://ravenscans.org", "sf": "ravenscans"},
    "S:mangathemesia/scythescans": {"base_url": "https://scythescans.com", "sf": "scythescans"},
    "S:mangathemesia/violetmanga": {"base_url": "https://violetmanga.com", "sf": "violetmanga"},
    "S:yiimanga/manhwa18tx": {"base_url": "https://manhwa18tx.com", "sf": "manhwa18tx"},
    "S:madara/houseofotakus": {"base_url": "https://houseofotakusv2.xyz", "sf": "houseofotakus"},
    "S:madara/kazokuden": {"base_url": "https://kazokuden.com", "sf": "kazokuden"},
    "S:madara/marmota": {"base_url": "https://marmota.me", "sf": "marmota"},
    "S:madara/monopolymanhua": {"base_url": "https://monopolymanhua.com", "sf": "monopolymanhua"},
    "S:madara/ragnarokscanlation": {"base_url": "https://ragnarokscanlation.org", "sf": "ragnarokscanlation"},
    "S:madara/topcomicporno": {"base_url": "https://topcomicporno.com", "sf": "topcomicporno"},
    "S:madara/seraphicdeviltryes": {"base_url": "https://spanish.seraphic-deviltry.com", "sf": "seraphicdeviltryes"},
    "S:madara/yurionline": {"base_url": "https://yuri-online.com", "sf": "yurionline"},
    "S:mangathemesia/lectovela": {"base_url": "https://leer.lectovela.com", "sf": "lectovela"},
    "S:mangathemesia/bokugents": {"base_url": "https://bokugents.com", "sf": "bokugents"},
    "S:mangathemesia/legionscans": {"base_url": "https://legionscans.com", "sf": "legionscans"},
    "S:mangathemesia/nekoproject": {"base_url": "https://nekoproject.org", "sf": "nekoproject"},
    "S:mangathemesia/rakuentranslations": {"base_url": "https://rakuentranslations.com", "sf": "rakuentranslations"},
    "S:mangathemesia/uchuujinmangas": {"base_url": "https://uchuujinmangas.com", "sf": "uchuujinmangas"},
    "S:mangathemesia/undertranslations": {"base_url": "https://undertranslations.com", "sf": "undertranslations"},
    "S:mangathemesia/asialotus": {"base_url": "https://asialotuss.com", "sf": "asialotus"},
    "S:mangathemesia/bymichiby": {"base_url": "https://bymichiby.com", "sf": "bymichiby"},
    "S:mangahub/mangafox": {"base_url": "https://mangafox.fun", "sf": "mangafox", "source": "mf01"},
    "S:mangahub/mangahere": {"base_url": "https://www.mangahere.cc", "sf": "mangahere", "source": "mh01"},
    "S:mangahub/mangahubio": {"base_url": "https://mangahub.ru", "sf": "mangahubio", "source": "m01"},
    "S:mangahub/mangakakalotfun": {"base_url": "https://mangakakalot.fun", "sf": "mangakakalotfun", "source": "mn01"},
    "S:mangahub/manganel": {"base_url": "https://manganel.me", "sf": "manganel", "source": "mn05"},
    "S:mangahub/mangaonlinefun": {"base_url": "https://mangaonline.fun", "sf": "mangaonlinefun", "source": "m02"},
    "S:mangahub/mangapanda": {"base_url": "https://mangapanda.onl", "sf": "mangapanda", "source": "mr02"},
    "S:mangahub/mangareadersite": {"base_url": "https://mangareader.site", "sf": "mangareadersite", "source": "mr01"},
    "S:mangahub/mangatoday": {"base_url": "https://mangatoday.fun", "sf": "mangatoday", "source": "m03"},
    "S:mangahub/1manga": {"base_url": "https://1manga.co", "sf": "1manga", "source": "mn03"},
    "S:mangahub/onemangainfo": {"base_url": "https://onemanga.info", "sf": "onemangainfo", "source": "mn02"},
    "S:zinmangaart/clanmanhwa": {"base_url": "https://clanmanhwa.com", "sf": "clanmanhwa"},
    "S:zinmangaart/harimanga": {"base_url": "https://harimanga.co.uk", "sf": "harimanga", "search_path": "home"},
    "S:zinmangaart/harimangaus": {"base_url": "https://harimanga.us.com", "sf": "harimangaus", "search_path": "home"},
    "S:zinmangaart/kunmangacouk": {"base_url": "https://kunmanga.co.uk", "sf": "kunmangacouk", "search_path": "home"},
    "S:zinmangaart/kunmangaonline": {"base_url": "https://kunmanga.online", "sf": "kunmangaonline"},
    "S:zinmangaart/zinmangaart": {"base_url": "https://zinmanga.art", "sf": "zinmangaart"},
    "S:zinmangaart/zinmanganet": {"base_url": "https://zinmanga.net", "sf": "zinmanganet"},
    "S:yiimadara/manga18me": {"base_url": "https://manga18.me", "sf": "manga18me"},
    "S:yiimadara/manhwa18cc": {"base_url": "https://manhwa18.cc", "sf": "manhwa18cc"},
    "S:yiimadara/manhwausnet": {"base_url": "https://manhwaus.net", "sf": "manhwausnet", "search_param": "s"},
    "S:yiimadara/readmanga18": {"base_url": "https://readmanga18.com", "sf": "readmanga18", "search_param": "s"},
    "S:foolslide/seinagi": {"base_url": "https://reader.seinagi.org.es", "sf": "seinagi"},
    "S:foolslide/seinagies": {"base_url": "https://online.seinagi.org.es", "sf": "seinagies"},
    "S:foolslide/seinagiadulto": {"base_url": "https://adulto.seinagi.org.es", "sf": "seinagiadulto"},
    "S:foolslide/deathtollscans": {"base_url": "https://reader.deathtollscans.net", "sf": "deathtollscans"},
    "S:foolslide/mangatellers": {"base_url": "https://reader.mangatellers.gr", "sf": "mangatellers"},
    "S:foolslide/lolivault": {"base_url": "https://lector.lolivault.net", "sf": "lolivault"},
    "S:foolslide/menudofansub": {"base_url": "https://www.menudo-fansub.com", "sf": "menudofansub"},
    "S:foolslide/noranofansub": {"base_url": "https://www.noranofansub.com", "sf": "noranofansub"},
    "S:foolslide/pzykosis666hfansub": {"base_url": "https://lector.pzykosis666hfansub.com", "sf": "pzykosis666hfansub"},
    "S:vinetheme/divascans": {"base_url": "https://divascans.org", "sf": "divascans"},
    "S:vinetheme/drakecomic": {"base_url": "https://drakecomic.net", "sf": "drakecomic"},
    "S:vinetheme/elftoon": {"base_url": "https://elftoon.net", "sf": "elftoon"},
    "S:vinetheme/kaynscans": {"base_url": "https://kaynscans.com", "sf": "kaynscans"},
    "S:vinetheme/noveldex": {"base_url": "https://noveldex.io", "sf": "noveldex"},
    "S:vinetheme/valirscans": {"base_url": "https://valirscans.org", "sf": "valirscans"},
    "S:mangacatalog/readsnk": {"base_url": "https://ww12.readsnk.com", "sf": "readsnk", "series": "Read Attack on Titan Shingeki no Kyojin Manga"},
    "S:mangacatalog/readberserk": {"base_url": "https://readberserk.com", "sf": "readberserk", "series": "Read Berserk Manga"},
    "S:mangacatalog/readbleachmanga": {"base_url": "https://ww7.readbleachmanga.com", "sf": "readbleachmanga", "series": "Read Bleach Manga Online"},
    "S:mangacatalog/bluelockread": {"base_url": "https://ww3.bluelockread.com", "sf": "bluelockread", "series": "Read Blue Lock Manga Online"},
    "S:mangacatalog/readchainsawman": {"base_url": "https://ww6.readchainsawman.com", "sf": "readchainsawman", "series": "Read Chainsaw Man Manga Online"},
    "S:mangacatalog/readfairytail": {"base_url": "https://ww9.readfairytail.com", "sf": "readfairytail", "series": "Read Fairy Tail & Edens Zero Manga Online"},
    "S:mangacatalog/readichithewitch": {"base_url": "https://ww2.readichithewitch.com", "sf": "readichithewitch", "series": "Read Ichi the Witch Manga Online"},
    "S:mangacatalog/readjujutsukaisen": {"base_url": "https://ww6.readjujutsukaisen.com", "sf": "readjujutsukaisen", "series": "Read Jujutsu Kaisen Manga Online"},
    "S:mangacatalog/readkagurabachimanga": {"base_url": "https://ww2.readkagurabachimanga.com", "sf": "readkagurabachimanga", "series": "Read Kagurabachi Manga Online"},
    "S:mangacatalog/readkingdom": {"base_url": "https://ww6.readkingdom.com", "sf": "readkingdom", "series": "Read Kingdom Manga Online"},
    "S:mangacatalog/read7deadlysins": {"base_url": "https://ww8.read7deadlysins.com", "sf": "read7deadlysins", "series": "Read Nanatsu no Taizai 7 Deadly Sins Manga Online"},
    "S:mangacatalog/readonepiece": {"base_url": "https://ww13.readonepiece.com", "sf": "readonepiece", "series": "Read One Piece Manga Online"},
    "S:mangacatalog/readopm": {"base_url": "https://ww7.readopm.com", "sf": "readopm", "series": "Read One-Punch Man Manga Online"},
    "S:mangacatalog/readsakadays": {"base_url": "https://ww2.readsakadays.com", "sf": "readsakadays", "series": "Read Sakamoto Days Manga Online"},
    "S:mangacatalog/readsololeveling": {"base_url": "https://ww4.readsololeveling.org", "sf": "readsololeveling", "series": "Read Solo Leveling Manga Manhwa Online"},
    "S:mangacatalog/tokyoghoulre": {"base_url": "https://ww12.tokyoghoulre.com", "sf": "tokyoghoulre", "series": "Read Tokyo Ghoul Re & Tokyo Ghoul Manga Online"},
    "S:mangacatalog/thetowerofgod": {"base_url": "https://w85.thetowerofgod.com", "sf": "thetowerofgod", "series": "Tower Of God Manga Online"},
    "S:keyoapp/artlapsa": {"base_url": "https://artlapsa.com", "sf": "artlapsa", "variant": "livewire"},
    "S:keyoapp/asmotoon": {"base_url": "https://asmotoon.com", "sf": "asmotoon", "variant": "v2"},
    "S:keyoapp/erisscans": {"base_url": "https://erisscans.com", "sf": "erisscans", "variant": "v1"},
    "S:keyoapp/kaizenscan": {"base_url": "https://kaizenscan.com", "sf": "kaizenscan", "variant": "v2"},
    "S:keyoapp/kewnscans": {"base_url": "https://kewnscans.org", "sf": "kewnscans", "variant": "v1"},
    "S:keyoapp/kitsunedawn": {"base_url": "https://kitsunedawn.com", "sf": "kitsunedawn", "variant": "livewire"},
    "S:keyoapp/meitoon": {"base_url": "https://meitoon.org", "sf": "meitoon", "variant": "v1"},
    "S:keyoapp/mistscans": {"base_url": "https://mistscans.to", "sf": "mistscans", "variant": "v2"},
    "S:keyoapp/nyanukafe": {"base_url": "https://nyanukafe.com", "sf": "nyanukafe", "variant": "v1"},
    "S:keyoapp/ritharscans": {"base_url": "https://ritharscans.com", "sf": "ritharscans", "variant": "livewire"},
    "S:keyoapp/sirenscans": {"base_url": "https://sirenscans.net", "sf": "sirenscans", "variant": "v2"},
    "S:keyoapp/genztoons": {"base_url": "https://genztoons.net", "sf": "genztoons", "variant": "v2"},
    "S:keyoapp/timelesstoons": {"base_url": "https://timelesstoons.net", "sf": "timelesstoons", "variant": "v2"},
    "S:keyoapp/writerscans": {"base_url": "https://writerscans.com", "sf": "writerscans", "variant": "v1"},
    "S:solomanga/kaijimanga": {"base_url": "https://w9.kaijimanga.com", "sf": "kaijimanga", "series": "Kaiji Manga Online"},
    "S:solomanga/maidsama": {"base_url": "https://w14.maid-sama.com", "sf": "maidsama", "series": "Read Maid Sama Manga Online"},
    "S:solomanga/1punchman": {"base_url": "https://w21.1punchman.com", "sf": "1punchman", "series": "One Punch Man Online"},
    "S:solomanga/ruridragon": {"base_url": "https://w2.ruridragon.com", "sf": "ruridragon", "series": "RuriDragon Manga Online"},
    "S:solomanga/exiledheavyknight": {"base_url": "https://w4.theexiledheavyknight.com", "sf": "exiledheavyknight", "series": "Read The Exiled Heavy Knight Manga Online"},
    "S:mangaverse/mangaclub": {"base_url": "https://www.mangaclub.net", "sf": "mangaclub"},
    "S:monochrome/d34donescan": {"base_url": "https://manga.d34d.one", "sf": "d34donescan"},
    "S:bakkin/bakkin": {"base_url": "https://bakkin.moe/reader/", "sf": "bakkin"},
    "S:manga18/18porncomic": {"base_url": "https://18porncomic.com", "sf": "18porncomic"},
    "S:manga18/manga18club": {"base_url": "https://manga18.club", "sf": "manga18club"},
    "S:vercomics/chochox": {"base_url": "https://chochox.com", "sf": "chochox"},
    "S:vercomics/vercomicsporno": {"base_url": "https://vercomicsporno.com", "sf": "vercomicsporno"},
    "S:vercomics/vermangasporno": {"base_url": "https://vermangasporno.com", "sf": "vermangasporno"},
    "S:guya/mahoushoujobu": {"base_url": "https://mahoushoujobu.com", "sf": "mahoushoujobu"},
    "S:guya/danke": {"base_url": "https://danke.moe", "sf": "danke"},
    "S:guya/guya": {"base_url": "https://guya.cubari.moe", "sf": "guya"},
    "S:guya/hachirumi": {"base_url": "https://hachirumi.com", "sf": "hachirumi"},
    "S:goda/manhuascans": {"base_url": "https://manhuascans.org", "sf": "manhuascans"},
    "S:mangareader/manganow": {"base_url": "https://manganow.to", "sf": "manganow"},
    "S:mangadventure/arcrelight": {"base_url": "https://arc-relight.com", "sf": "arcrelight"},
    "S:mangadventure/assortedscans": {"base_url": "https://assortedscans.com", "sf": "assortedscans"},
    "S:moonlighttl/chifatong": {"base_url": "https://visor.chifa-tong.online", "sf": "chifatong", "lang": "es"},
    "S:moonlighttl/moonlighttl": {"base_url": "https://traduccionesmoonlight.com", "sf": "moonlighttl", "lang": "es"},
    "S:renascans/kencomics": {"base_url": "https://kencomics.com", "sf": "kencomics"},
    "S:renascans/renascans": {"base_url": "https://renascans.net", "sf": "renascans"},
    "S:iken/nyxscans": {"base_url": "https://nyxscans.com", "sf": "nyxscans"},
    "S:iken/orionscans": {"base_url": "https://orion-scans.com", "sf": "orionscans"},
    "S:iken/sanascans": {"base_url": "https://sanascans.com", "sf": "sanascans"},
    "S:ezmanhwa/ezmanga": {"base_url": "https://ezmanga.org", "sf": "ezmanga", "api_url": "https://vapi.ezmanga.org/api/v1"},
    "S:ezmanhwa/qimanga": {"base_url": "https://qimanga.com", "sf": "qimanga"},
    "S:heancms/luacomic": {"base_url": "https://luacomic.org", "sf": "luacomic"},
    "S:hentaihand/hentaihand": {"base_url": "https://hentaihand.com", "sf": "hentaihand", "lang_ids": "2,27"},
    "S:hentaihand/nhentaicom": {"base_url": "https://nhentai.com", "sf": "nhentaicom", "lang_ids": "2"},
    "S:mangak/comizy": {"base_url": "https://comizy.io", "sf": "comizy"},
    "S:mangak/mangakio": {"base_url": "https://mangak.io", "sf": "mangakio"},
    "S:mangak/toontop": {"base_url": "https://toontop.io", "sf": "toontop"},
    "S:mangataro/mangataro": {"base_url": "https://mangataro.org", "sf": "mangataro"},
    "S:mangataro/roliascan": {"base_url": "https://roliascan.com", "sf": "roliascan"},
    "S:manhuarm/manhuarmtl": {"base_url": "https://manhuarmtl.com", "sf": "manhuarmtl"},
    "S:manhuarm/mtlmanga": {"base_url": "https://mtlmanga.org", "sf": "mtlmanga"},
    "S:mmrcms/readcomicsonline": {"base_url": "https://readcomicsonline.ru", "sf": "readcomicsonline"},
    "S:mmrcms/anzmanga": {"base_url": "https://www.anzmanga25.com", "sf": "anzmanga", "lang": "es"},
    "S:zeistmanga/murimscans": {"base_url": "https://www.murimscans.site", "sf": "murimscans", "lang": "en"},
    "S:zeistmanga/darkroomfansub": {"base_url": "https://lector-darkroomfansub.blogspot.com", "sf": "darkroomfansub", "lang": "es"},
    "S:zeistmanga/datgarscanlation": {"base_url": "https://datgarscanlation.blogspot.com", "sf": "datgarscanlation", "lang": "es"},
    "S:zeistmanga/hibonbl": {"base_url": "https://hibon-bl.blogspot.com", "sf": "hibonbl", "lang": "es"},
    "S:zeistmanga/jentranslation": {"base_url": "https://jentranslation11.blogspot.com", "sf": "jentranslation", "lang": "es"},
    "S:zeistmanga/kokkokutei": {"base_url": "https://kokkokuteisukyankt.blogspot.com", "sf": "kokkokutei", "lang": "es"},
    "S:initmanga/mangadrama": {"base_url": "https://mangadrama.com", "sf": "mangadrama", "directory": "manga"},
    "S:initmanga/mgread": {"base_url": "https://mgread.io", "sf": "mgread", "directory": "manga"},
    "S:mangabox/mangabats": {"base_url": "https://www.mangabats.com", "sf": "mangabats", "legacy": True},
    "S:galleryadults/asmhentai": {"base_url": "https://asmhentai.com", "sf": "asmhentai", "variant": "asmhentai"},
    "S:galleryadults/hentaiclap": {"base_url": "https://hentaiclap.com", "sf": "hentaiclap", "variant": "hentaiclap"},
    "S:galleryadults/hentaienvy": {"base_url": "https://hentaienvy.com", "sf": "hentaienvy", "variant": "hentaienvy"},
    "S:galleryadults/hentaiera": {"base_url": "https://hentaiera.com", "sf": "hentaiera", "variant": "hentaiera"},
    "S:galleryadults/hentaifox": {"base_url": "https://hentaifox.com", "sf": "hentaifox", "variant": "hentaifox"},
    "S:galleryadults/hentairox": {"base_url": "https://hentairox.com", "sf": "hentairox", "variant": "hentairox"},
    "S:galleryadults/hentaizap": {"base_url": "https://hentaizap.com", "sf": "hentaizap", "variant": "hentaizap"},
    "S:galleryadults/imhentai": {"base_url": "https://imhentai.xxx", "sf": "imhentai", "variant": "imhentai"},
    "S:galleryadults/nhentaito": {"base_url": "https://nhentai.to", "sf": "nhentaito", "variant": "nhentaito"},
    "S:galleryadults/nhentaixxx": {"base_url": "https://nhentai.xxx", "sf": "nhentaixxx", "variant": "nhentaixxx"},
    "S:wpcomics/xoxocomic": {"base_url": "https://xoxocomic.com", "sf": "xoxocomic", "search_path": "search-comic", "pages_suffix": "/all"},
    "S:eromuse/8muses": {"base_url": "https://comics.8muses.com", "sf": "8muses"},
    "S:eromuse/erofus": {"base_url": "https://www.erofus.com", "sf": "erofus", "variant": "erofus"},
    "S:mangathemesia/mangahome": {"base_url": "https://www.mangahome.com", "sf": "mangahome"},
    "S:madara/mangafree": {"base_url": "https://eggplants.net", "sf": "mangafree"},
    "S:mangathemesia/coffeemanga": {"base_url": "https://coffeemanga.net", "sf": "coffeemanga"},
    "S:madara/mangaparktv": {"base_url": "https://mangapark.tv", "sf": "mangaparktv"},
    "S:yiimanga/toongod": {"base_url": "https://toongod.cc", "sf": "toongod"},
    "S:madara/manhwaclub": {"base_url": "https://manhwaclub.net", "sf": "manhwaclub"},
    "S:yiimanga/hentai20": {"base_url": "https://hentai20.lol", "sf": "hentai20"},
    "S:mangathemesia/hentaidesi": {"base_url": "https://hentaidesi.com", "sf": "hentaidesi"},
    "S:madara/topmanhuafan": {"base_url": "https://www.topmanhua.fan", "sf": "topmanhuafan"},
    "S:madara/heavenmanga": {"base_url": "https://heavenmanga.com", "sf": "heavenmanga"},
    # Keiyoshi census round (see SITES).
    "S:heancms/omegascans": {"base_url": "https://omegascans.org", "sf": "omegascans"},
    "S:madara/allporncomic": {"base_url": "https://allporncomic.com", "sf": "allporncomic"},
    "S:madara/hm2d": {"base_url": "https://doujindistrict.com", "sf": "hm2d"},
    "S:madara/hentai1io": {"base_url": "https://hentai1.io", "sf": "hentai1io"},
    "S:madara/hentai4free": {"base_url": "https://hentai4free.net", "sf": "hentai4free"},
    "S:madara/hentaixcomic": {"base_url": "https://hentaixcomic.com", "sf": "hentaixcomic"},
    "S:madara/hentaixdickgirl": {"base_url": "https://hentaixdickgirl.com", "sf": "hentaixdickgirl"},
    "S:madara/hentaixyuri": {"base_url": "https://hentaixyuri.com", "sf": "hentaixyuri"},
    "S:madara/lgbtics": {"base_url": "https://lgbtics.com", "sf": "lgbtics"},
    "S:madara/lilymanga": {"base_url": "https://lilymanga.net", "sf": "lilymanga"},
    "S:madara/manga18free": {"base_url": "https://manga18free.com", "sf": "manga18free"},
    "S:madara/mangaforfreecom": {"base_url": "https://mangaforfree.com", "sf": "mangaforfreecom"},
    "S:madara/mangafree2": {"base_url": "https://mangafree.info", "sf": "mangafree2"},
    "S:madara/mangahot2": {"base_url": "https://mangahot.org", "sf": "mangahot2"},
    "S:madara/manhuaus2": {"base_url": "https://manhuaus.club", "sf": "manhuaus2"},
    "S:madara/novelcrow": {"base_url": "https://novelcrow.com", "sf": "novelcrow"},
    "S:madara/orchisasia": {"base_url": "https://www.orchisasia.org", "sf": "orchisasia"},
    "S:madara/doujinshell": {"base_url": "https://doujinshell.net", "sf": "doujinshell"},
    "S:madara/topcomicpornonet": {"base_url": "https://topcomicporno.net", "sf": "topcomicpornonet"},
    "S:madara/acervohentai": {"base_url": "https://acervohentai.com", "sf": "acervohentai"},
    "S:madara/amuy": {"base_url": "https://apenasmaisumyaoi.com", "sf": "amuy"},
    "S:madara/arthurscan": {"base_url": "https://arthurscan.xyz", "sf": "arthurscan"},
    "S:madara/blackparadise": {"base_url": "https://blackparadiseyaoi.com", "sf": "blackparadise"},
    "S:madara/cafecomyaoi": {"base_url": "https://cafecomyaoi.com.br", "sf": "cafecomyaoi"},
    "S:madara/covenscan": {"base_url": "https://covendasbruxonas.com", "sf": "covenscan"},
    "S:madara/euphoriascan": {"base_url": "https://euphoriascan.com", "sf": "euphoriascan"},
    "S:madara/flowermanganet": {"base_url": "https://flowermangas.net", "sf": "flowermanganet"},
    "S:madara/hanamiheaven": {"base_url": "https://hanamiheaven.org", "sf": "hanamiheaven"},
    "S:madara/hentaitecanet": {"base_url": "https://hentaiteca.net", "sf": "hentaitecanet"},
    "S:madara/hentaiteca": {"base_url": "https://hentaiteca.online", "sf": "hentaiteca"},
    "S:madara/hotcabaretscan": {"base_url": "https://hotcabaretscan.com", "sf": "hotcabaretscan"},
    "S:madara/inkapk": {"base_url": "https://inkapk.net", "sf": "inkapk"},
    "S:madara/borutoexplorer": {"base_url": "https://leitor.borutoexplorer.com.br", "sf": "borutoexplorer"},
    "S:madara/kamisamaexplorer": {"base_url": "https://leitor.kamisama.com.br", "sf": "kamisamaexplorer"},
    "S:madara/mangalivreto": {"base_url": "https://mangalivre.to", "sf": "mangalivreto"},
    "S:madara/minitwoscan": {"base_url": "https://minitwoscan.com", "sf": "minitwoscan"},
    "S:madara/mrtenzus": {"base_url": "https://mrtenzus.com", "sf": "mrtenzus"},
    "S:madara/nebulosascan": {"base_url": "https://nebulosascan.com", "sf": "nebulosascan"},
    "S:madara/ninjascan": {"base_url": "https://ninjacomics.xyz", "sf": "ninjascan"},
    "S:madara/nocturnesummer": {"base_url": "https://nocfsb.com", "sf": "nocturnesummer"},
    "S:madara/portalyaoi": {"base_url": "https://portalyaoi.com", "sf": "portalyaoi"},
    "S:madara/pinkseaunicorn": {"base_url": "https://psunicorn.com", "sf": "pinkseaunicorn"},
    "S:madara/huntersscan": {"base_url": "https://readhunters.xyz", "sf": "huntersscan"},
    "S:madara/fleurblanche": {"base_url": "https://squadxfbs.com", "sf": "fleurblanche"},
    "S:madara/tankouhentai": {"base_url": "https://tankouhentai.com", "sf": "tankouhentai"},
    "S:madara/tiamanhwa": {"base_url": "https://tiamanhwa.com", "sf": "tiamanhwa"},
    "S:madara/littletyrant": {"base_url": "https://tiraninha.world", "sf": "littletyrant"},
    "S:madara/yaoifanclub": {"base_url": "https://yaoifanclub.com", "sf": "yaoifanclub"},
    "S:madara/yurionair": {"base_url": "https://yurionair.top", "sf": "yurionair"},
    "S:madara/klikmanga": {"base_url": "https://klikmanga.org", "sf": "klikmanga"},
    "S:madara/otascans": {"base_url": "https://yurilab.top", "sf": "otascans"},
    "S:mangathemesia/tsundokutraducoes": {"base_url": "https://tsundoku.com.br", "sf": "tsundokutraducoes"},
    "S:mangathemesia/ngomik": {"base_url": "https://02.ngomik.cc", "sf": "ngomik"},
    "S:mangathemesia/astralscans": {"base_url": "https://astralscans.site", "sf": "astralscans"},
    "S:mangathemesia/dojingnet": {"base_url": "https://dojing.net", "sf": "dojingnet"},
    "S:mangathemesia/kanzenin": {"base_url": "https://kanzenin.info", "sf": "kanzenin"},
    "S:mangathemesia/kombatch": {"base_url": "https://kombatch.cc", "sf": "kombatch"},
    "S:mangathemesia/komikdewasaart": {"base_url": "https://komikdewasa.art", "sf": "komikdewasaart"},
    "S:mangathemesia/komikdewasak": {"base_url": "https://komikdewasa.mom", "sf": "komikdewasak"},
    "S:mangathemesia/komikindo": {"base_url": "https://komikindo.click", "sf": "komikindo"},
    "S:mangathemesia/komikmu": {"base_url": "https://komikmu.top", "sf": "komikmu"},
    "S:mangathemesia/komikstation": {"base_url": "https://komikstation.org", "sf": "komikstation"},
    "S:mangathemesia/komiktap": {"base_url": "https://komiktap.info", "sf": "komiktap"},
    "S:mangathemesia/kumapoi": {"base_url": "https://kumapoi.info", "sf": "kumapoi"},
    "S:mangathemesia/kuromanga": {"base_url": "https://kuromanga.id", "sf": "kuromanga"},
    "S:mangathemesia/mangacan": {"base_url": "https://mangacanblog.com", "sf": "mangacan"},
    "S:mangathemesia/mangasusu": {"base_url": "https://mangasusuku.com", "sf": "mangasusu"},
    "S:mangathemesia/mihentai": {"base_url": "https://mihentai.net", "sf": "mihentai"},
    "S:mangathemesia/noromax": {"base_url": "https://noromax02.my.id", "sf": "noromax"},
    "S:mangathemesia/rosyscans": {"base_url": "https://rosyscans.com", "sf": "rosyscans"},
    "S:mangathemesia/sasangeyou": {"base_url": "https://sasangeyou.net", "sf": "sasangeyou"},
    "S:mangathemesia/manhwalandbaby": {"base_url": "https://www.manhwaland.baby", "sf": "manhwalandbaby"},
    "S:yiimanga/manhwaonline2": {"base_url": "https://manhwaonline.org", "sf": "manhwaonline2"},
    "S:yiimanga/yaoiscan2": {"base_url": "https://yaoiscan.me", "sf": "yaoiscan2"},
}
_FOLDERS = {"S": "sources.scrapers", "W": "Webs", "P": "plugins"}


def engine_count() -> int:
    """Every engine entry, counting site and language variants separately."""
    return len({name for site in SITES.values() for name in site.engines})


# ------------------------------------------------------------------ adapters
class Engine:
    """Wraps one cloned scraper."""

    def __init__(self, name: str, scraper: Any):
        self.name = name
        self.scraper = scraper

    @property
    def base(self) -> str:
        url = getattr(self.scraper, "url", None) or getattr(self.scraper, "base_url", "")
        if isinstance(url, str):
            return url
        return url.geturl() if hasattr(url, "geturl") else ""

    def retarget(self, manga: Manga) -> Manga:
        """This series on this engine's current domain, when the site has moved."""
        url = retarget_url(manga.url, self.base)
        if url == manga.url:
            return manga
        return Manga(manga.site, self.name, manga.title, url, manga.poster, manga.raw, manga.info)

    async def search(self, query: str) -> list[dict]:
        raise NotImplementedError

    async def chapters(self, manga: Manga) -> tuple[dict[str, Any], list[Chapter]]:
        raise NotImplementedError

    async def pages(self, manga: Manga, chapter: Chapter) -> list[str]:
        raise NotImplementedError


async def _scraper_call(fn, *args):
    """Call a dict-style scraper method without blocking any event loop.

    Async scrapers run as-is; sync ones (blocking HTTP inside) are pushed
    to the executor, and a coroutine returned either way still gets awaited.
    """
    if inspect.iscoroutinefunction(fn):
        result = await fn(*args)
    else:
        result = await asyncio.to_thread(fn, *args)
        if inspect.isawaitable(result):
            result = await result
    return result


class WebsEngine(Engine):
    """The dictionary-style scrapers: dictionaries in, dictionaries out."""

    def __init__(self, name: str, scraper: Any):
        super().__init__(name, scraper)
        params = list(inspect.signature(scraper.get_pictures).parameters)
        self.data_first = bool(params) and params[0] == "data"

    async def search(self, query: str) -> list[dict]:
        found = await _scraper_call(self.scraper.search, query)
        out = []
        for item in found or []:
            if not isinstance(item, dict):
                continue
            title = " ".join(str(item.get("title") or "").split())
            url = str(item.get("url") or "").strip()
            if not title or not url:
                continue
            raw = plain(item)
            out.append({"title": str(raw.get("title") or title), "url": str(raw.get("url") or url),
                        "poster": _picture(raw.get("poster"), self.base), "raw": raw})
        return out

    async def _rows(self, data: dict) -> list[dict]:
        rows = await _scraper_call(self.scraper.iter_chapters, data, 1)
        if hasattr(rows, "__aiter__"):
            rows = [row async for row in rows]
        return [row for row in rows or [] if isinstance(row, dict) and row.get("url")]

    async def chapters(self, manga: Manga) -> tuple[dict[str, Any], list[Chapter]]:
        start = {**manga.raw, "title": manga.title, "url": manga.url}
        start.setdefault("poster", manga.poster)
        data = await _scraper_call(self.scraper.get_chapters, dict(start))
        if not data:
            raise SourceError("no answer from the site")
        rows = await self._rows(data)
        chapters = []
        for row in rows[:MAX_CHAPTERS]:
            raw = {k: v for k, v in plain(row).items() if k not in ("title", "url", "manga_title", "poster")}
            title = str(row.get("title") or "")
            group = str(row.get("group") or row.get("group_name") or row.get("scanlator") or "")
            if not group and title.endswith(")") and self.name == "S:comick":
                title, _, group = title[:-1].rpartition(" (")
            url = str(row.get("url") or "").strip()
            if not url:
                continue
            chapters.append(Chapter(title, url, group=group, raw=raw))
        extra = {"title": data.get("title"), "poster": data.get("poster"), "info": read_info(data.get("msg") or "")}
        return extra, chapters

    async def pages(self, manga: Manga, chapter: Chapter) -> list[str]:
        data = {**chapter.raw, "title": chapter.title, "url": chapter.url,
                "manga_title": manga.title, "poster": manga.poster}
        call = self.scraper.get_pictures
        result = (await _scraper_call(call, data, chapter.url) if self.data_first
                  else await _scraper_call(call, chapter.url, data))
        return _clean_pages(result, chapter.url)


class ClientEngine(Engine):
    """The client-style scrapers: httpx clients that pass MangaCard and MangaChapter objects."""

    async def search(self, query: str) -> list[dict]:
        found = await self.scraper.search(query)
        out = []
        for card in found or []:
            name, url = getattr(card, "name", None), getattr(card, "url", None)
            if not name or not url:
                continue
            out.append({"title": " ".join(str(name).split()), "url": str(url).strip(),
                        "poster": _picture(getattr(card, "picture_url", None), self.base), "raw": {}})
        return out

    async def chapters(self, manga: Manga) -> tuple[dict[str, Any], list[Chapter]]:
        out: list[Chapter] = []
        async for item in self.scraper.iter_chapters(manga.url, manga.title):
            name, url = getattr(item, "name", None), getattr(item, "url", None)
            if name is None or url is None or not str(url).strip():
                continue
            out.append(Chapter(str(name), str(url).strip()))
            if len(out) >= MAX_CHAPTERS:
                break
        return {}, out

    async def pages(self, manga: Manga, chapter: Chapter) -> list[str]:
        from plugins.client import MangaCard, MangaChapter

        card = MangaCard(self.scraper, manga.title, manga.url, manga.poster or "")
        item = MangaChapter(self.scraper, chapter.title, chapter.url, card, [])
        result = await self.scraper.set_pictures(item)
        pictures = result if isinstance(result, (list, tuple)) else getattr(result, "pictures", None)
        return _clean_pages(pictures, chapter.url)


# ------------------------------------------------------------------ the scraper thread
class _Thread:
    """An event loop of its own for the scrapers, replaced if it ever gets stuck."""

    def __init__(self) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self.beat = 0.0
        self.engines: dict[str, Engine] = {}
        self.lock = threading.Lock()

    def _serve(self, loop: asyncio.AbstractEventLoop, ready: threading.Event) -> None:
        asyncio.set_event_loop(loop)
        # Most scrapers block a thread per request; the default pool is far too small.
        loop.set_default_executor(ThreadPoolExecutor(config.SCRAPE_THREADS, thread_name_prefix="scrape"))

        def beat() -> None:
            if self.loop is loop:
                self.beat = time.monotonic()
                loop.call_later(1, beat)

        loop.call_soon(beat)
        loop.call_soon(ready.set)
        loop.run_forever()

    def ensure(self) -> asyncio.AbstractEventLoop:
        with self.lock:
            stuck = self.loop is not None and time.monotonic() - self.beat > 120
            if self.loop is None or stuck:
                if stuck:
                    log.error("the scraper thread is stuck, starting a new one")
                    self.engines = {}
                    from tools import LanguageSingleton
                    LanguageSingleton._instances.clear()
                loop, ready = asyncio.new_event_loop(), threading.Event()
                self.loop, self.beat = loop, time.monotonic()
                threading.Thread(target=self._serve, args=(loop, ready), daemon=True, name="scrapers").start()
                ready.wait(10)
            return self.loop

    async def run(self, coroutine, timeout: float) -> Any:
        future = asyncio.run_coroutine_threadsafe(asyncio.wait_for(coroutine, timeout), self.ensure())
        # The extra wait covers a scraper that blocks its loop and so cannot time out itself.
        return await asyncio.wait_for(asyncio.wrap_future(future), timeout + 20)

    def stop(self) -> None:
        loop, self.loop = self.loop, None
        if loop:
            loop.call_soon_threadsafe(loop.stop)


_thread = _Thread()


def _load(name: str) -> Engine:
    """Create a scraper the first time it is needed. Always called on the scraper thread."""
    engine = _thread.engines.get(name)
    if engine is None:
        kind, _, rest = name.partition(":")
        module = importlib.import_module(f"{_FOLDERS[kind]}.{rest.split('/')[0]}")
        end = "Client" if kind == "P" else "Webs"
        cls = next(c for k, c in vars(module).items()
                   if k.endswith(end) and inspect.isclass(c) and c.__module__ == module.__name__)
        scraper = cls(**_OPTIONS.get(name, {}))
        if kind == "P":
            scraper.follow_redirects = True
        engine = _thread.engines[name] = (ClientEngine if kind == "P" else WebsEngine)(name, scraper)
    return engine


def explain(exc: BaseException) -> str:
    """Why a scraper failed, in words a user understands."""
    if isinstance(exc, SourceError):
        return str(exc)
    text, kind = f"{type(exc).__name__} {exc}".lower(), type(exc).__name__
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)) or "timeout" in text or "timed out" in text:
        return "the site took too long"
    if "resolve" in text or "name or service" in text or "getaddrinfo" in text or "nodename" in text:
        return "the site's address no longer exists"
    if "cloudflare" in text or "challenge" in text:
        return "blocked by Cloudflare"
    if "ssl" in text or "certificate" in text:
        return "secure connection failed"
    if "429" in text or "too many requests" in text or "rate limit" in text:
        return "rate-limited by the site, try again shortly"
    if "403" in text or "forbidden" in text:
        return "the site refused us (blocked)"
    if "404" in text or "not found" in text:
        return "that page no longer exists on the site"
    if any(code in text for code in (" 500", "'500", " 502", "'502", " 503", "'503", " 504", "'504")):
        return "the site is having trouble right now"
    if "connect" in text or "proxy" in text:
        return "could not connect to the site"
    if kind in ("AttributeError", "TypeError", "KeyError", "IndexError", "ValueError", "JSONDecodeError"):
        return "the site's page changed"
    return kind


# ------------------------------------------------------------------ what works right now
class Health:
    """Remembers which sites answer, so a search does not wait for dead ones.

    Down is temporary: repeated failures (or a failed /sites sweep) sideline
    a site for a while, then it gets tried again. Sites recover, and a site
    skipped forever can never prove it.
    """

    COOLDOWN = 1800     # seconds a site stays sidelined after repeated failures
    SWEEP_TTL = 7200    # seconds a failed /sites sweep sidelines a site

    def __init__(self) -> None:
        self.fails: dict[str, int] = {}
        self.error: dict[str, str] = {}
        self.at: dict[str, float] = {}
        self.latency: dict[str, float] = {}  # EWMA seconds for an answer

    def note_latency(self, site: str, seconds: float) -> None:
        """Remember how fast a site answered, so searches ask the quick ones first."""
        seconds = min(max(seconds, 0.0), 30.0)
        prev = self.latency.get(site)
        self.latency[site] = seconds if prev is None else 0.65 * prev + 0.35 * seconds

    def good(self, site: str) -> None:
        self.fails.pop(site, None)
        self.error.pop(site, None)
        self.at.pop(site, None)

    def bad(self, site: str, error: str) -> None:
        self.fails[site] = self.fails.get(site, 0) + 1
        self.error[site] = error
        self.at[site] = time.monotonic()

    def is_down(self, site: str) -> bool:
        if self.fails.get(site, 0) >= 3 and time.monotonic() - self.at.get(site, 0) < self.COOLDOWN:
            return True
        if site in (db.get("down") or {}):
            return db.now() - (db.get("checked") or 0) < self.SWEEP_TTL
        return False


health = Health()


# ------------------------------------------------------------------ searching
async def _search(site: Site, query: str, wait: float) -> list[Manga]:
    async def job() -> list[Manga]:
        # Every scraper for the site runs at once and the first one with
        # results wins. Trying them one after another meant a dead first
        # scraper cost a full timeout before the next was even asked.
        async def one(name: str):
            return name, await asyncio.wait_for(_load(name).search(query), wait)

        tasks = [asyncio.create_task(one(name)) for name in site.engines]
        problem: Exception | None = None
        try:
            for done in asyncio.as_completed(tasks):
                try:
                    name, rows = await done
                except Exception as exc:  # a broken scraper must not hide the next one
                    problem = problem or exc
                    log.debug("search %s: %r", site.key, exc)
                    continue
                if rows:
                    seen, out = set(), []
                    for row in rows:
                        if not isinstance(row, dict):
                            continue
                        row_url = str(row.get("url") or "").strip()
                        row_title = " ".join(str(row.get("title") or "").split())
                        if not row_url or not row_title or row_url in seen:
                            continue
                        seen.add(row_url)
                        out.append(Manga(site.key, name, row_title, row_url,
                                         _picture(row.get("poster")), row.get("raw") or {}))
                    return out
        finally:
            for task in tasks:
                task.cancel()
        if problem:
            raise SourceError(explain(problem))
        return []

    return await _thread.run(job(), wait + 15)


def _picture(url: Any, base: str = "") -> str | None:
    """Absolute http(s) address for a poster/page link, or None.

    Many scrapers hand back site-relative paths (``/uploads/c.jpg``); resolve
    those against the page they came from instead of throwing them away.
    """
    if not isinstance(url, str) or not url.strip():
        return None
    url = url.strip()
    if any(ch.isspace() for ch in url) or any(ch in url for ch in '<>"\''):
        return None
    if url.startswith("file://"):
        return url  # pages a scraper reassembled on disk (vinetheme fragments)
    if url.startswith("//"):
        return "https:" + url
    if url.startswith(("http://", "https://")):
        return url
    if base:
        joined = urljoin(base, url)
        return joined if joined.startswith(("http://", "https://")) else None
    return None


def _clean_pages(values: Any, base: str = "") -> list[str]:
    """Page URLs from a scraper, sanitised: absolute http(s)/file URLs only
    (site-relative ones resolved against the chapter URL), deduped in
    order and capped. A scraper returning a bare string, a generator of
    junk or None yields [] instead of feeding characters to the downloader."""
    if not isinstance(values, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        if isinstance(value, str):
            v = value.strip()
            # a bare word ("junk") is not a page path; only resolve values
            # that look like one (contain a path separator or a dot)
            if v and not v.startswith(("http://", "https://", "//", "file://")) \
                    and "/" not in v and "." not in v:
                continue
        url = _picture(value, base)
        if not url or url in seen:
            continue
        seen.add(url)
        out.append(url)
        if len(out) >= 5000:
            break
    return out


def retarget_url(url: str, base: str) -> str:
    """The same address on a site's current domain (sites move domains often)."""
    if not isinstance(url, str) or not isinstance(base, str) or not url or not base:
        return url
    try:
        here, there = urlparse(url), urlparse(base)
    except ValueError:
        return url
    if not here.netloc or not there.netloc or here.netloc == there.netloc:
        return url
    return urlunparse((there.scheme or here.scheme, there.netloc, here.path,
                       here.params, here.query, here.fragment))


async def search(site: str, query: str, wait: float = SEARCH_TIMEOUT) -> list[Manga]:
    t0 = time.monotonic()
    try:
        found = await _search(SITES[site], query, wait)
    except Exception as exc:
        health.note_latency(site, time.monotonic() - t0)
        health.bad(site, explain(exc))
        raise SourceError(explain(exc)) from None
    health.note_latency(site, time.monotonic() - t0)
    if found:
        health.good(site)
    return found


async def search_all(query: str, sites: list[str], wait: float = 14) -> AsyncIterator[tuple[str, list[Manga]]]:
    """Results as they come in, fastest site first.

    Only a small number of sites are asked at once: on Render's 512 MB free
    instance, launching all 300+ scrapers together spiked RAM past the limit
    and made search unusable. The rest queue up and still stream in live.
    """
    lanes = max(2, config.SEARCH_WORKERS // 4) if memguard.tight() else config.SEARCH_WORKERS
    gate = asyncio.Semaphore(max(1, lanes))

    async def one(key: str) -> tuple[str, list[Manga]]:
        async with gate:
            try:
                return key, await search(key, query, wait)
            except SourceError:
                return key, []

    jobs = [asyncio.create_task(one(key)) for key in sites]
    try:
        for job in asyncio.as_completed(jobs):
            yield await job
    finally:
        for job in jobs:
            job.cancel()
        memguard.trim()


def pick_sites(languages: list[str], adult: bool, skip_down: bool = True) -> list[str]:
    picked = [s.key for s in SITES.values()
              if s.lang in languages and (adult or not s.adult) and not (skip_down and health.is_down(s.key))]
    # Fastest-recently sites get the search lanes first, so results stream in sooner.
    picked.sort(key=lambda k: health.latency.get(k, 2.5))
    return picked


def score(query: str, title: str) -> float:
    """How well a title fits what was typed, 0 to 1."""
    a, b = norm_title(query), norm_title(title)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    words = a.split()
    have = sum(1 for word in words if word in b) / len(words)
    ratio = difflib.SequenceMatcher(None, a, b).ratio()
    return min(0.99, 0.55 * have + 0.35 * ratio + (0.1 if b.startswith(a) else 0.05 if a in b else 0))


def group_results(query: str, found: list[Manga]) -> list[list[Manga]]:
    """The same title on several sites becomes one entry. Best match first."""
    groups: dict[str, list[Manga]] = {}
    for manga in found:
        groups.setdefault(norm_title(manga.title), []).append(manga)
    order = {key: i for i, key in enumerate(SITES)}
    for items in groups.values():
        items.sort(key=lambda m: order.get(m.site, 99))
    ranked = sorted(groups.values(), key=lambda g: (-round(score(query, g[0].title), 2), -len({m.site for m in g})))
    good = [g for g in ranked if score(query, g[0].title) >= 0.5]
    return good or ranked[:10]


# ------------------------------------------------------------------ chapters and pages
_details: dict[str, tuple[float, Manga, list[Chapter]]] = {}
_DETAILS_MAX = 120  # cached series (each entry holds a full chapter list, raw data included)


async def details(manga: Manga, fresh: bool = False, ttl: float = 600) -> tuple[Manga, list[Chapter]]:
    """The manga with its info filled in, and its chapters, newest first."""
    cached = _details.get(manga.id)
    if cached and not fresh and time.monotonic() - cached[0] < ttl:
        return cached[1], cached[2]
    full, extra, chapters, problem = Manga.load(manga.dump()), {}, [], None
    engines = SITES[manga.site].engines if manga.site in SITES else (manga.engine,)
    for name in sorted(engines, key=lambda e: e != manga.engine):
        if name != manga.engine:  # another scraper for the same site only needs the link
            full = Manga(manga.site, name, manga.title, manga.url, manga.poster,
                         {"title": manga.title, "url": manga.url}, manga.info)
        try:
            extra, chapters = await _thread.run(_on_thread(name, "chapters", full), PAGE_TIMEOUT)
            chapters = tidy(chapters)
        except Exception as exc:
            log.debug("chapters %s %s: %r", name, manga.url, exc)
            problem = problem or explain(exc)
            continue
        if chapters:
            break
    if not chapters:
        raise SourceError(problem or "no chapters found on the site")
    full.poster = manga.poster or _picture(extra.get("poster"), manga.url)
    full.info = {**manga.info, **(extra.get("info") or {})}
    if len(_details) > _DETAILS_MAX:
        for key, _ in sorted(_details.items(), key=lambda kv: kv[1][0])[:_DETAILS_MAX // 2]:
            del _details[key]
    _details[manga.id] = (time.monotonic(), full, chapters)
    health.good(manga.site)
    return full, chapters


async def _on_thread(name: str, method: str, *args) -> Any:
    engine = _load(name)
    if method == "chapters" and args:
        args = (engine.retarget(args[0]),) + args[1:]
    elif method == "pages" and len(args) >= 2:
        manga, chapter = engine.retarget(args[0]), args[1]
        fixed = retarget_url(chapter.url, engine.base)
        if fixed != chapter.url:
            chapter = Chapter(chapter.title, fixed, group=chapter.group, raw=chapter.raw)
        args = (manga, chapter)
    return await getattr(engine, method)(*args)


async def _base_on_thread(name: str) -> str:
    return _load(name).base


async def engine_base(name: str) -> str:
    """Current web address of one engine's site ('' when it has none)."""
    try:
        return await _thread.run(_base_on_thread(name), 10)
    except Exception:
        return ""


async def pages(manga: Manga, chapter: Chapter) -> tuple[list[str], str]:
    """Image addresses in reading order, and the page to name as referer."""
    try:
        found = await _thread.run(_on_thread(manga.engine, "pages", manga, chapter), PAGE_TIMEOUT)
    except Exception as exc:
        log.debug("pages %s %s: %r", manga.engine, chapter.url, exc)
        raise SourceError(explain(exc)) from None
    seen, urls = set(), []
    for url in found:
        url = _picture(url, chapter.url or manga.url)
        if url and url not in seen:
            seen.add(url)
            urls.append(url)
    if not urls:
        raise SourceError("the site returned no pages for this chapter")
    origin = urlsplit(chapter.url if chapter.url.startswith("http") else manga.url)
    if origin.hostname and origin.hostname.startswith("api."):
        origin = origin._replace(netloc=origin.netloc[4:])
    return urls, f"{origin.scheme}://{origin.netloc}/"


# Scanlation groups worth taking a chapter from first when several groups released
# the same chapter number. Lower is better; anything else keeps the site's own order.
PREFERRED_GROUPS = ("official", "utoon", "templescan", "lunatoon", "magusmanga", "asura",
                    "violetscan", "luacomic")


def group_rank(group: str) -> int:
    name = (group or "").lower()
    for index, want in enumerate(PREFERRED_GROUPS):
        if want in name:
            return index
    return len(PREFERRED_GROUPS)


def tidy(chapters: list[Chapter]) -> list[Chapter]:
    """Newest first, each link once. Sites disagree about the order they list in."""
    seen, out = set(), []
    for chapter in chapters:
        if chapter.url and chapter.url not in seen:
            seen.add(chapter.url)
            out.append(chapter)
    numbers = [c.number for c in out if c.number is not None]
    if len(numbers) < max(1, int(len(out) * 0.8)):
        return out
    several_groups = len({c.group for c in out if c.group}) > 1
    if len(set(numbers)) < len(numbers) * 0.8 and not several_groups:
        # Seasons that start again at 1: only the site's own order is right.
        falling = sum(b < a for a, b in zip(numbers, numbers[1:]))
        rising = sum(b > a for a, b in zip(numbers, numbers[1:]))
        return out if falling >= rising else out[::-1]
    place = {id(c): i for i, c in enumerate(out)}
    return sorted(out, key=lambda c: (-(c.number if c.number is not None else -1),
                                      group_rank(c.group), place[id(c)]))


def site_url(manga: Manga) -> str:
    """The page to open in a browser. MangaDex records hold an API address."""
    if "api.mangadex.org/manga/" in manga.url:
        return "https://mangadex.org/title/" + manga.url.split("/manga/")[1].split("/")[0].split("?")[0]
    return manga.url


def chapter_link(manga: Manga, url: str) -> Chapter | None:
    """The chapter behind a pasted link, when the link clearly points at one chapter.

    ``from_url`` builds the manga record from the very link the user pasted, so a chapter
    link and a manga link look the same there. The address itself tells them apart: a
    chapter link carries ``chapter`` in its path, a number at the end, or (MangaDex) the
    ``/chapter/`` segment. Anything else is treated as the manga's own page.
    """
    path = urlsplit(url).path.lower().strip("/")
    parts = [part for part in path.split("/") if part]
    if manga.site == "mangadex" and parts[:1] == ["chapter"]:
        return Chapter("Chapter", url)
    if "chapter" in path or "capitulo" in path or "capítulo" in path:
        number = parse_number("", url)
        return Chapter(f"Chapter {num(number)}" if number is not None else "Chapter", url, number)
    # A bare number as the last segment, e.g. /solo-leveling/12 or /read/12/ - but a
    # numeric manga id (mangadex /title/<uuid>) is not a chapter.
    if parts and re.fullmatch(r"\d+(?:\.\d+)?", parts[-1]) and len(parts) >= 2 \
            and parts[-2] not in ("title", "manga", "series", "comic"):
        number = float(parts[-1])
        return Chapter(f"Chapter {num(number)}", url, number)
    return None


# ------------------------------------------------------------------ links people paste
def _hosts() -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    for site in SITES.values():
        for name in site.engines:
            try:
                host = (urlsplit(_load(name).base).hostname or "").removeprefix("www.")
            except Exception as exc:
                log.warning("%s does not load: %r", name, exc)
                continue
            out.setdefault(host, (site.key, name))
    return out


_host_map: dict[str, tuple[str, str]] = {}


async def hosts() -> dict[str, tuple[str, str]]:
    """Every site's address with its site and scraper."""
    if not _host_map:
        async def job():
            return _hosts()
        _host_map.update(await _thread.run(job(), 60))
        _host_map.setdefault("api.mangadex.org", ("mangadex", "P:mangadex"))
    return _host_map


async def from_url(url: str) -> Manga | None:
    """The manga behind a link from one of the sites, or None."""
    await hosts()
    host = (urlsplit(url).hostname or "").removeprefix("www.").removeprefix("api.")
    if host == "mangadex.org":
        parts = urlsplit(url).path.split("/")
        if len(parts) > 2 and parts[1] == "title":
            async def dex():
                return _load("P:mangadex").scraper.language_param
            query = await _thread.run(dex(), 10)
            title = title_from_url(url) if len(parts) > 3 else "MangaDex"
            return Manga("mangadex", "P:mangadex", title, f"https://api.mangadex.org/manga/{parts[2]}/feed?{query}")
        return None
    if host not in _host_map:
        return None
    site, engine = _host_map[host]
    return Manga(site, engine, title_from_url(url), url, raw={"title": title_from_url(url), "url": url})


# ------------------------------------------------------------------ health check
PROBES = {"en": ("solo", "the", "love", "chapter"), "es": ("amor", "el", "capítulo", "yo"),
          "pt": ("amor", "o", "capítulo", "eu"), "id": ("cinta", "yang", "bab", "aku")}


async def _answers(key: str) -> bool:
    """Does the site answer at all from here, even when its search finds nothing?

    Many sites block server/datacenter IPs (Cloudflare): the homepage then
    also fails, which is a different problem from a changed search page.
    """
    try:
        adapter = _load(SITES[key].engines[0])
        getter = getattr(adapter.scraper, "get", None) or getattr(adapter.scraper, "get_url", None)
        if getter is None or not adapter.base:
            return False
        return bool(await getter(adapter.base))
    except Exception:
        return False


async def check_site(key: str) -> tuple[str, bool, str, float]:
    """Search one site with a common word. (site, works, detail, seconds)"""
    start = time.monotonic()
    problem: str | None = None
    answered = False
    for word in PROBES.get(SITES[key].lang) or PROBES["en"]:  # unknown language: English probes, never a crash
        try:
            found = await search(key, word, 30)
        except SourceError as exc:
            problem = problem or str(exc)
            continue
        answered = True
        if found:
            return key, True, f"{len(found)} results", time.monotonic() - start
    if problem and not answered:  # every probe word failed the same way
        note = problem
    else:  # empty replies: blocked/dead, or only the search changed?
        note = ("answers, but search finds nothing" if await _answers(key)
                else "no answer from this server (blocked or dead)")
    return key, False, note, time.monotonic() - start


async def check_all(progress=None) -> list[tuple[str, bool, str, float]]:
    """Try every site and remember which ones are down."""
    gate = asyncio.Semaphore(1 if memguard.tight() else config.clamp_check(config.MEMORY_LIMIT))

    async def one(key: str):
        async with gate:
            try:
                result = await check_site(key)
            except Exception as exc:  # one broken site must not sink the whole check
                log.debug("site check crashed for %s: %r", key, exc)
                result = (key, False, f"check crashed: {exc}", 0.0)
        if progress:
            try:
                await progress(result)
            except Exception:
                pass
        return result

    results = await asyncio.gather(*(one(key) for key in SITES))
    works = [r for r in results if r[1]]
    if works:  # nothing at all works: that is our own connection, not the sites
        await db.put("down", {key: note for key, ok, note, _ in results if not ok})
        health.fails.clear()
    await db.put("checked", db.now())
    return results


def stop() -> None:
    _thread.stop()
