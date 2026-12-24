# Manhua Bot

A Telegram manga/manhwa/manhua bot. It searches **385 sites at once**,
downloads chapters as PDF/CBZ or a Telegraph reading page,
follows series for new chapters, and can auto-post to your own channels in your own design.

Built with wzgram (Pyrogram-compatible) and a vendored copy of richgram for Telegram's new
rich messages, tables, expandable quotes and premium-emoji buttons.

## Features

- **Search** every site at once with live results (and how long it took), recent-search
  history, a 🎲 Surprise me button, /continue to resume the last manga, or one site at a time; English and Spanish sites, 18+ behind a setting — or inline: type
  `@yourbot <title>` in any chat and tap a result to open it here. Every manga page has a Share button. Paste a manga or chapter link to open it
  directly. Pictures can also be given as an image link or base64, not only as an upload.
- **Download** one chapter, a page, a number range or everything — merged how you like
  (10 chapters per file, 50, …), as PDF or CBZ, original quality or any step from 95% down to 25%. Files are cached
  and sent again instantly. A queue with premium priority keeps long downloads fair, and a
  job survives a restart.
- **Anime mode:** the owner can switch the whole bot between the manga downloader and
  the anime downloader with `/mode manga` / `/mode anime` — the Telegram command menu
  follows the mode (manga commands hide in anime mode and vice versa, refreshed live on
  switch and at startup); `/anime <title>` searches anime
  episodes and downloads them with a multi-engine layer (a built-in parallel native HLS
  engine, ffmpeg, stream-downloader, N_m3u8DL-RE, streamlink, aria2, wget2, wget, curl,
  axel, http — then **yt-dlp as the last stage** (watch/embed pages go straight to yt-dlp,
  since only it can read a page to find the stream). Everything is auto-detected;
  `/animeengines` shows what's installed, in try-order). The sent file is always MP4 or MKV with a generated thumbnail, and
  the quality picker only offers qualities the episode actually has, and shows
  ⏱ duration + 💾 size when the probe knows them. Searches AllAnime,
  AnimePahe and GogoAnime,
  plus 9anime and AnimeNoSub, and 18+ video sources (HAnime.tv, Hentai City, WatchHentai,
  HStream.moe, My Hentai Movie, Hentai Ocean, HentaiGasm, HentaiMama, HentaiBros) when 18+
  is enabled in settings. Paste an episode link from any known anime site and it opens the episode list directly; any other page or direct media link goes straight to the download engines. Every episode has a quality picker (480p / 720p / 1080p / 🏆 Original = the source's own
  best stream, never re-encoded) plus a ▶️ Watch / direct-link mode that hands you copyable stream
  URLs for VLC/MX Player, and "Download all" runs with bounded parallel workers. HiAnime runs
  on the native ani-cli v5 provider (mirror fleet, ZokoAnime XOR embed extraction), and locked
  MegaCloud/GogoPlay embed players are resolved by dedicated AES extractors. Verified
  per-site scrapers cover
  **130 real anime/hentai sites (132 sources with AllAnime + AnimePahe)**, DNS-audited so
  only answering domains are registered — each configured
  with its own search URL, episode parser and stream extraction (direct mp4/m3u8 or embed
  player), including 9anime, AnimeNoSub, AnimeHeaven, AniKoto, AnimeTake, AniWave, JustAnime,
  Anikage, Animex, AniDream, AnimeSaturn, Anoboy, AnimePahe mirrors, HiAnime, HAnime.tv,
  HentaiCity, HentaiGasm, HentaiBros, HentaiHaven, HentaiPros, Hentai.sh, HentaiWorld,
  MyHentaiMovie, HentaiOcean, HentaiYes, HentaiStream, HentaiMama, Hentai4Free, Hentaverse
  and more. `/animesources` lists them; `/animecheck` tests which answer right now. **Auto anime upload**: tap Auto upload on any
  anime and new episodes are downloaded and posted automatically; `/animesubs` manages
  subscriptions, and `/animenews @channel` also copies new episodes to a channel.
  Anime search results have a quick 18+ toggle, recent-anime history, and a source list.
  You can save a default download quality so episodes start with one tap, and the owner
  can run `/animecheck` to see which anime sources are answering. Temp episode files are
  cleaned up after sending and old leftovers are removed at startup; `/health` shows anime
  source/auto-upload counts and the current mode. Anime search has per-source timeouts and
  bounded concurrency, so slow sites return partial results instead of hanging.
  `/animesources` lists every anime source.
- **Follow** a manga for yourself or for a channel: new chapters are checked every
  15 minutes (configurable) and posted automatically. Up to five backup sites are tried
  when the main one fails or a page is missing. Per-manga options override your settings.
- **Channels:** add channels/groups with Telegram's own chooser (the bot becomes admin in
  the same step). Files posted by hand in a followed channel count as posted — no duplicates
  (and the manual upload is logged). A dump channel gets copies of everything; anything you
  post there can become one of your three promo posts, and old promos are cleaned up by a
  count you choose. Files dropped there are forwarded to the channel named after the manga.
  `/replace`, `/cbroadcast` and `/refresh` included.
- **Your design:** file names and captions are templates (`{manga}`, `{num}`, `{link}`, …),
  your own first/last pages, logo or text watermark (position + opacity), preview picture, before/after posts, promos,
  update-channel messages with buttons — everything editable in `/settings`.
- **Admin:** `/stats`, `/sys` (full system dashboard: disk, RAM, CPU, bot process, network,
  system info, ping), `/dbstats`, site health (`/sites`), bans, premium (time-limited or
  forever), broadcasts (copy/forward, pinned or not), `/usettings`, `/emoji` to restyle the
  bot from an emoji pack or switch premium emojis off, daily database backup to your log
  chat, health reports to the owner on start and going offline (`/health`), `/export` +
  `/import` for your data (and whole-bot restore for the owner).
- **Premium emojis** on buttons and in text. Note: Telegram only allows bots to use them
  when the **bot owner has Telegram Premium** (they work in private chats and groups,
  not in channel posts). `/emoji off` switches to plain emojis; if Telegram refuses them,
  the bot automatically resends with plain ones.

Limitations of the copied scrapers: some sites have moved or gone offline, so those
scrapers may fail (the bot reports which sites are
down and leans on backup sites). Four of the copied scrapers
(`lunatoons`, `manhwaclan`, `vortexscans`, `allmanga`) send requests through a third-party
proxy that is hard-coded in them; they are included unchanged — remove or edit those files
if you don't want that traffic routed there.

## Setup

### Railway (or any PAAS)

1. Create a PostgreSQL service and set `DATABASE_URL` from it.
2. Deploy this repo; the `Procfile` starts `python bot.py`.
3. Set `API_ID`, `API_HASH`, `BOT_TOKEN`, `OWNER_ID` (see `.env.example`).

### Docker

```bash
cp .env.example .env   # fill in the required values
docker build -t manhua-bot .
docker run --env-file .env -p 8080:8080 -v manhua-data:/data manhua-bot
```

On Render: create a **Web Service** with the Docker runtime, and set `API_ID`, `API_HASH`,
`BOT_TOKEN` and `OWNER_ID` in its environment. Add a PostgreSQL service and set
`DATABASE_URL` from it — the free web service filesystem does not survive redeploys, so
the SQLite file in `/data` would be lost. Optional env: `PROXIES` (space/comma-separated proxy list for sites that block your host's IP) and `FSUB_CHANNELS` (channels users must join before using the bot, `@name` or `Label:@name`). Render sets `PORT` itself; the bot's
keep-alive page (`keep_alive.py`) answers there, which also keeps the service's port
check happy. The `.dockerignore` keeps `.env`, sessions and local data out of the image.

### Local

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # fill in the required values
python bot.py
```

Without `DATABASE_URL` everything is stored in a SQLite file under `DATA_DIR` (default
`data/bot.db`). A MongoDB address is refused on purpose — this bot uses PostgreSQL/SQLite.
A session file (`manhua.session`) is created in `DATA_DIR` on first run.

With `PORT` set, `keep_alive.py` answers there (`/`, `/live`, `/health`, `/ready`,
`/selftest`) with heartbeat/readiness JSON and pings the bot every five minutes — via `RENDER_EXTERNAL_URL` on Render, or `KEEP_ALIVE_URL` if you set one —
so sleeping hosts stay awake.
**Memory safety (small hosts):** on instances with little RAM (Render free is 512 MB) the bot
detects its cgroup limit, keeps download workers and page fetches low, and runs a memory
watchdog — under pressure it frees memory and pauses page downloads; before the limit it
restarts cleanly (queued jobs resume from the database). Override with `MEMORY_LIMIT_MB`,
disable with `MEMORY_WATCHDOG=false`.

Force-sub channels can carry a label — `News:@mychannel` shows as "News" on the join page.
`/update` pulls this checkout's remote; set `UPSTREAM_REPO`/`UPSTREAM_BRANCH` to update
from another repository instead.

### Tests

```bash
pip install pytest Pillow
pytest tests/ -q
```

The tests run fully offline with a fake Telegram client.

## Layout

| Path | What |
| --- | --- |
| `bot.py` | entry point and update wiring |
| `config.py` | every setting from the environment / `.env` |
| `manhua/` | this bot's own code (db, engine, jobs, watch, ui, handlers) |
| `sources/`, `Webs/`, `plugins/`, `models/`, `tools/` | the site scrapers |
| `keep_alive.py` | tiny web server that keeps the bot awake on sleeping hosts |
| `richgram/` | vendored richgram (see the note in `requirements.txt`) |
| `assets/` | premium emoji IDs |
| `tests/` | offline tests with a fake client |

