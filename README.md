# Manhua Bot

A Telegram manga/manhwa/manhua bot built from scratch on top of three existing bots'
scrapers. It searches **55 sites at once** (70 scrapers), downloads chapters as PDF/CBZ,
follows series for new chapters, and can auto-post to your own channels in your own design.

Built with [wzgram](https://github.com/rjriajul/wzgram) (Pyrogram-compatible) and a vendored
copy of [richgram](https://github.com/Badmunda05/richgram) for Telegram's new rich messages,
tables, expandable quotes and premium-emoji buttons.

## Features

- **Search** every site at once with live results, or one site at a time; English and Spanish
  sites, 18+ sites behind a setting. Paste a manga or chapter link to open it directly.
  Pictures can also be given as an image link or base64, not only as an upload.
- **Download** one chapter, a page, a number range or everything — merged how you like
  (10 chapters per file, 50, …), as PDF or CBZ, original quality or any step from 95% down to 25%. Files are cached
  and sent again instantly. A queue with premium priority keeps long downloads fair, and a
  job survives a restart.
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
  your own first/last pages, watermark, preview picture, before/after posts, promos,
  update-channel messages with buttons — everything editable in `/settings`.
- **Admin:** `/stats`, `/dbstats`, site health (`/sites`), bans, premium (time-limited or
  forever), broadcasts (copy/forward, pinned or not), `/usettings`, `/emoji` to restyle the
  bot from an emoji pack or switch premium emojis off, daily database backup to your log
  chat, `/export` + `/import` for your data (and whole-bot restore for the owner).
- **Premium emojis** on buttons and in text. Note: Telegram only allows bots to use them
  when the **bot owner has Telegram Premium** (they work in private chats and groups,
  not in channel posts). `/emoji off` switches to plain emojis; if Telegram refuses them,
  the bot automatically resends with plain ones.

Limitations inherited from the copied scrapers: some sites have moved or gone offline since
the source bots were written, so their scrapers may fail (the bot reports which sites are
down and leans on backup sites). Four of the upstream KunalG932 scrapers
(`lunatoons`, `manhwaclan`, `vortexscans`, `allmanga`) send requests through a third-party
proxy that is hard-coded in that upstream code; they are included unchanged, as requested —
remove or edit those files if you don't want that traffic routed there.

## Setup

### Railway (or any PAAS)

1. Create a PostgreSQL service and set `DATABASE_URL` from it.
2. Deploy this repo; the `Procfile` starts `python bot.py`.
3. Set `API_ID`, `API_HASH`, `BOT_TOKEN`, `OWNER_ID` (see `.env.example`).

### Docker

```bash
cp .env.example .env   # fill in the required values
docker build -t manhua-bot .
docker run --env-file .env -v manhua-data:/data manhua-bot
```

### Local

```bash
python3.11 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # fill in the required values
python bot.py
```

Without `DATABASE_URL` everything is stored in a SQLite file under `DATA_DIR` (default
`data/bot.db`). A MongoDB address is refused on purpose — this bot uses PostgreSQL/SQLite.
A session file (`manhua.session`) is created in `DATA_DIR` on first run.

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
| `sources/`, `Webs/`, `plugins/`, `models/`, `tools/` | the 70 scrapers, **copied unchanged** from the three source bots |
| `richgram/` | vendored richgram 0.2.0 (see note in `requirements.txt`) |
| `assets/` | premium emoji IDs and the start picture |
| `licenses/` | MIT texts of everything reused |
| `tests/` | offline tests with a fake client |

## Credits

Scrapers and ideas come from, all MIT-licensed (texts in `licenses/`):

- [KunalG932/auto-manga-chapter-update-bot](https://github.com/KunalG932/auto-manga-chapter-update-bot) — `sources/`
- [Dra-Sama/Manhwa-Bot](https://github.com/Dra-Sama/Manhwa-Bot) — `Webs/`
- [Dra-Sama/MangaBot](https://github.com/Dra-Sama/MangaBot) — `plugins/`, `models/`, `tools/`
- [Badmunda05/richgram](https://github.com/Badmunda05/richgram) — rich messages for Pyrogram-family clients

Telegram client: [wzgram](https://github.com/rjriajul/wzgram) (LGPL-3.0).
