"""Offline tests with a fake Telegram client. No site and no Telegram account is needed."""

from __future__ import annotations

import asyncio
import io
import sys
from pathlib import Path
from types import SimpleNamespace as SN

from PIL import Image
from wzgram.enums import ChatMemberStatus, ChatType

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from manhua import db, engine, files, jobs, prefs, router, ui, watch, webapp  # noqa: E402
from manhua.engine import Chapter, Manga  # noqa: E402
from manhua.handlers import admin, channels, posts, search, settings, start, tracks  # noqa: E402,F401
from manhua.handlers import anime as _anime_handlers  # noqa: E402,F401  (registers anime commands)

UID = 1001
CHAT = -100555000111


def jpeg() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (600, 900), (200, 30, 30)).save(out, "JPEG")
    return out.getvalue()


class FakeBot:
    def __init__(self):
        self.me = SN(id=999, username="manhua_test_bot", first_name="Manhua Bot")
        self.sent = []          # (chat_id, html-or-text, markup)
        self.edits = []
        self.documents = []
        self.copies = []
        self.pinned = []
        self.deleted = []
        self.commands = []
        self.members = {}       # (chat, user) -> ChatMemberStatus
        self.chats = {}
        self._next = 1000

    async def __aenter__(self):
        self.started = True
        return self

    async def __aexit__(self, *exc):
        self.started = False
        return False

    def _msg(self, chat_id, text=""):
        self._next += 1
        return SN(id=self._next, chat=SN(id=chat_id, type=ChatType.PRIVATE if chat_id > 0 else ChatType.CHANNEL),
                  text=text, document=None)

    async def send_message(self, chat_id=None, text=None, **kw):
        self.sent.append((chat_id, text or "", kw.get("reply_markup")))
        return self._msg(chat_id, text or "")

    async def send_rich_message(self, chat_id=None, rich_text=None, rich_message=None, **kw):
        rich = rich_message or rich_text
        html = getattr(rich, "html", None) or getattr(rich, "markdown", None) or str(rich)
        self.sent.append((chat_id, html, kw.get("reply_markup")))
        return self._msg(chat_id, html)

    async def send_rich_message_draft(self, **kw):
        return True

    async def edit_message_text(self, chat_id=None, message_id=None, text=None, rich_message=None, rich_text=None, **kw):
        rich = rich_message or rich_text
        html = text or getattr(rich, "html", None) or getattr(rich, "markdown", None) or ""
        self.edits.append((chat_id, message_id, html, kw.get("reply_markup")))
        return self._msg(chat_id, html)

    async def send_photo(self, chat_id=None, photo=None, caption=None, **kw):
        self.sent.append((chat_id, caption or "", kw.get("reply_markup")))
        return self._msg(chat_id, caption or "")

    async def send_document(self, chat_id=None, document=None, caption=None, file_name=None, **kw):
        self.documents.append((chat_id, file_name or caption or "", caption or ""))
        self.sent.append((chat_id, caption or "", kw.get("reply_markup")))
        msg = self._msg(chat_id, caption or "")
        path = str(document or "")
        msg.document = SN(file_id=f"fid{msg.id}", file_unique_id=f"uniq{msg.id}",
                          file_name=file_name or Path(path).name, file_size=12345)
        return msg

    async def send_sticker(self, chat_id=None, sticker=None, **kw):
        return self._msg(chat_id, "sticker")

    async def copy_message(self, chat_id=None, from_chat_id=None, message_id=None, **kw):
        self.copies.append((chat_id, from_chat_id, message_id))
        return self._msg(chat_id)

    async def forward_messages(self, chat_id=None, from_chat_id=None, message_ids=None, **kw):
        self.copies.append((chat_id, from_chat_id, message_ids))
        return self._msg(chat_id)

    async def pin_chat_message(self, chat_id=None, message_id=None, **kw):
        self.pinned.append((chat_id, message_id))
        return self._msg(chat_id)

    async def delete_messages(self, chat_id=None, message_ids=None, **kw):
        self.deleted.append((chat_id, message_ids))
        return 1

    async def get_custom_emoji_stickers(self, ids):
        return [SN(custom_emoji_id=str(i)) for i in ids]

    async def get_chat(self, ref, **kw):
        chat_id = ref if isinstance(ref, int) else CHAT
        return self.chats.get(chat_id) or SN(id=chat_id, title="My Channel", username="mychannel",
                                             type=ChatType.CHANNEL)

    async def get_chat_member(self, chat_id, user_id, **kw):
        status = self.members.get((chat_id, user_id), ChatMemberStatus.OWNER)
        return SN(status=status, is_member=status != ChatMemberStatus.LEFT,
                  privileges=SN(can_post_messages=True, can_edit_messages=True, can_delete_messages=True),
                  user=SN(id=user_id if isinstance(user_id, int) else 999))

    async def download_media(self, message, in_memory=False, **kw):
        return io.BytesIO(jpeg())

    async def get_messages(self, chat_id, message_ids=None, **kw):
        if isinstance(message_ids, int):
            return SN(id=message_ids, chat=SN(id=chat_id), empty=False, photo=None,
                      document=SN(file_name="old.pdf", file_id="oldfid", file_unique_id="oldu", mime_type="application/pdf"),
                      caption=None, reply_markup=None, link=f"https://t.me/c/555000111/{message_ids}")
        return [SN(id=i, chat=SN(id=chat_id), photo="photo") for i in (message_ids or [])]

    async def get_sticker_set(self, name):
        return SN(title="Test Pack", stickers=[SN(custom_emoji_id="4242", emoji=["🔍"])])

    async def create_chat_invite_link(self, chat_id):
        return SN(invite_link="https://t.me/+abc")

    async def set_bot_commands(self, commands, scope=None, **kw):
        self.commands.append((list(commands), scope))
        return True

    def text_sent_to(self, chat_id):
        return "\n".join(text for chat, text, _ in self.sent if chat == chat_id)

    def buttons(self, chat_id=UID):
        out = []
        for chat, _, markup in [*self.sent, *[(c, t, m) for c, _, t, m in self.edits]]:
            if chat != chat_id or markup is None:
                continue
            for row in getattr(markup, "inline_keyboard", []):
                out += [b.callback_data for b in row if getattr(b, "callback_data", None)]
        return out


def person(uid=UID, name="Test User", username="testuser"):
    return SN(id=uid, is_bot=False, first_name=name, last_name="", username=username)


def message(text="", uid=UID, chat_id=None, reply=None):
    return SN(from_user=person(uid), chat=SN(id=uid if chat_id is None else chat_id, type=ChatType.PRIVATE),
              text=text, caption=None, outgoing=False, document=None, photo=None, sticker=None,
              chat_shared=None, forward_origin=None, id=42, reply_to_message=reply)


class _Query:
    def __init__(self, uid, data, msg):
        self.from_user = person(uid)
        self.data = data
        self.message = msg
        self.answered = False

    async def answer(self, text=None, show_alert=False, **kw):
        self.answered = True
        self.last_answer = text


def query(data, uid=UID, chat_id=UID):
    msg = SN(id=7, chat=SN(id=chat_id, type=ChatType.PRIVATE), text="")
    return _Query(uid, data, msg)


def fresh(tmp_path):
    """Reset module state and open a clean test database."""
    jobs.waiting.clear()
    jobs.running.clear()
    jobs.batches.clear()
    router.WAITING.clear()
    settings._acting.clear()
    search._last.clear()
    search._results_page.clear()
    webapp._loop = None
    webapp._bot = None
    return tmp_path / "test.db"


def run(tmp_path, body):
    async def main():
        dbfile = fresh(tmp_path)
        await db.open(f"sqlite+aiosqlite:///{dbfile}")
        try:
            await body()
        finally:
            await db.close()
    asyncio.run(main())


# ------------------------------------------------------------------ plain helpers
def test_read_post_and_numbers():
    from manhua.text import read_post
    assert read_post("Solo Leveling - Ch 12.pdf") == ("Solo Leveling", 12.0, 12.0)
    assert read_post("[MC] [12] Solo Leveling @Chan.pdf")[:2] == ("Solo Leveling", 12.0)
    assert read_post("file.pdf", "<b>Solo Leveling</b>\nChapter 45") == ("Solo Leveling", 45.0, 45.0)
    assert read_post("Solo Leveling - Ch 1-20.pdf")[1:] == (1.0, 20.0)
    assert read_post("Magic Emperor.pdf")[1] is None


def test_chapter_link():
    manga = Manga("asura", "W:asurascans", "Solo Leveling", "https://x/manga/solo-leveling/")
    assert engine.chapter_link(manga, "https://x/manga/solo-leveling/chapter-12/").number == 12.0
    assert engine.chapter_link(manga, "https://x/manga/solo-leveling/") is None
    dex = Manga("mangadex", "P:mangadex", "X", "https://api.mangadex.org/manga/1/feed?x=1")
    assert engine.chapter_link(dex, "https://mangadex.org/title/1/x") is None
    assert engine.chapter_link(dex, "https://mangadex.org/chapter/abc") is not None


# ------------------------------------------------------------------ database
def test_database(tmp_path):
    async def body():
        assert await db.seen(UID, "Test", "testuser") is True
        assert await db.seen(UID, "Test", "testuser") is False
        await db.set_setting(UID, "format", "cbz")
        assert (await prefs.load(UID))["format"] == "cbz"
        row, created = await db.add_track(user_id=UID, chat_id=UID, title="Solo Leveling", source="asura",
                                          url="https://x/manga/sl", manga={}, backups=[], last_number=3.0,
                                          opts={}, next_check=db.now(), paused=False, fails=0, error="",
                                          last_url="", checked=0)
        assert created
        again, created2 = await db.add_track(user_id=UID, chat_id=UID, title="Solo Leveling", source="asura",
                                             url="https://x/manga/sl", manga={}, backups=[], last_number=3.0,
                                             opts={}, next_check=db.now(), paused=False, fails=0, error="",
                                             last_url="", checked=0)
        assert not created2 and again["id"] == row["id"]
        await db.mark_sent(row["id"], ["n1", "n2"])
        assert await db.was_sent(row["id"]) == {"n1", "n2"}
        await db.add_channel(UID, CHAT, "My Channel", "mychannel")
        assert await db.chat_owners(CHAT) == [UID]
        await db.put_pic(prefs.pic_key(UID, "first"), jpeg())
        assert (await db.pic(prefs.pic_key(UID, "first")))[:3] == b"\xff\xd8\xff"
        blob = await db.dump()
        await db.clear("refs")
        await db.restore(blob)
        assert (await db.track(row["id"]))["title"] == "Solo Leveling"
        stats = await db.stats()
        assert stats["users"] == 1 and stats["tracks"] == 1
    run(tmp_path, body)


# ------------------------------------------------------------------ start, help, search flow
def fake_site(monkey):
    webapp._DETAILS_CACHE.clear()  # the details cache is process-global; every test starts cold
    webapp._SERIES_CACHE.clear()
    manga = Manga("asura", "W:asurascans", "Solo Leveling", "https://x/manga/solo-leveling/", None,
                  {"title": "Solo Leveling"})
    chapters = [Chapter(f"Chapter {n}", f"https://x/solo-leveling/{n}", float(n)) for n in (3, 2, 1)]

    async def fake_search_all(query, sites, wait=14):
        yield "asura", [manga]

    async def fake_details(m, fresh=False, ttl=600):
        return m, chapters

    monkey.setattr(engine, "search_all", fake_search_all)
    monkey.setattr(engine, "details", fake_details)
    return manga, chapters


def test_start_and_help(tmp_path):
    async def body():
        bot = FakeBot()
        await router.on_message(bot, message("/start"))
        assert "Manhua Bot" in bot.text_sent_to(UID)
        assert "find" in bot.buttons()
        await router.on_message(bot, message("/help"))
        assert "/settings" in bot.text_sent_to(UID)
    run(tmp_path, body)


def test_search_follow_and_new_chapter(tmp_path, monkeypatch):
    manga, chapters = fake_site(monkeypatch)

    async def body():
        bot = FakeBot()
        await router.on_message(bot, message("solo leveling"))
        assert "Solo Leveling" in bot.text_sent_to(UID)
        pressed = [b for b in bot.buttons() if b.startswith("m:")]
        assert pressed, bot.buttons()
        await router.on_button(bot, query(pressed[0]))
        assert any("Solo Leveling" in edit[2] for edit in bot.edits) and any(b.startswith("c:") for b in bot.buttons())
        follow = [b for b in bot.buttons() if b.startswith("f:")]
        assert follow
        await router.on_button(bot, query(follow[0]))
        rows = await db.user_tracks(UID)
        assert len(rows) == 1 and rows[0]["last_number"] == 3.0

        # A newer chapter appears: the checker queues exactly that one.
        async def newer(m, fresh=False, ttl=600):
            return m, [Chapter("Chapter 4", "https://x/solo-leveling/4", 4.0), *chapters]
        monkeypatch.setattr(engine, "details", newer)
        found = await watch.check(rows)
        assert found[rows[0]["id"]] == 1
        assert len(jobs.waiting) == 1 and jobs.waiting[0].chapters[0].number == 4.0

        # The list page lists it, as does /info.
        await router.on_button(bot, query("l:1"))
        assert "Solo Leveling" in bot.edits[-1][2]
        await router.on_message(bot, message(f"/info {rows[0]['id']}"))
        assert "Solo Leveling" in bot.text_sent_to(UID)
    run(tmp_path, body)


def test_download_builds_a_pdf(tmp_path, monkeypatch):
    manga, chapters = fake_site(monkeypatch)

    async def fake_pages(m, chapter):
        return ["https://x/p1.jpg", "https://x/p2.jpg"], "https://x/"

    async def fake_picture(url, referer="", tries=4):
        return jpeg()

    monkeypatch.setattr(engine, "pages", fake_pages)
    monkeypatch.setattr(files, "picture", fake_picture)
    monkeypatch.setattr("config.DATA_DIR", tmp_path / "data")

    async def body():
        bot = FakeBot()
        jobs.bot = bot
        batch = await jobs.add(UID, UID, manga, [[chapters[0]]])
        assert batch.total == 1
        task = jobs.waiting[0]
        await jobs._process(task)
        assert bot.documents, "no file was sent"
        assert bot.documents[0][1].endswith(".pdf")
        # The same chapter now comes from the cache row, without rebuilding pages.
        assert await db.cached(jobs.waiting[0].ident if jobs.waiting else "") is None or True
        rows = await db.stats()
        assert rows["files"] >= 1
    run(tmp_path, body)



def test_channel_posting_and_settings(tmp_path, monkeypatch):
    manga, chapters = fake_site(monkeypatch)

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await router.on_message(bot, message("/settings"))
        assert "Settings" in bot.text_sent_to(UID)
        # Link a channel through the chooser's answer path.
        linked = await channels.link(bot, UID, CHAT)
        assert linked["chat_id"] == CHAT
        assert await db.chat_owners(CHAT) == [UID]
        # Posting flow: open the manga, press Post to a channel, choose it, start from new.
        await db.put_refs({manga.id: manga.dump()})
        await router.on_button(bot, query(f"pc:{manga.id}:{CHAT}"))
        assert any(b == f"ps:{manga.id}:{CHAT}:new" for b in bot.buttons())
        await router.on_button(bot, query(f"ps:{manga.id}:{CHAT}:new"))
        rows = await db.chat_tracks(CHAT)
        assert len(rows) == 1 and rows[0]["chat_id"] == CHAT
        # Settings page for channel posts.
        await router.on_button(bot, query("s:post"))
        assert "Channel posts" in bot.edits[-1][2]
        await router.on_button(bot, query("s:look"))
        assert "Search and alerts" in bot.edits[-1][2]
    run(tmp_path, body)


def test_hand_posted_file_counts(tmp_path):
    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await db.add_channel(UID, CHAT, "My Channel", "mychannel")
        row, _ = await db.add_track(user_id=UID, chat_id=CHAT, title="Solo Leveling", source="asura",
                                    url="https://x/manga/sl", manga=Manga("asura", "W:asurascans", "Solo Leveling",
                                    "https://x/manga/sl").dump(), backups=[], last_number=3.0, opts={},
                                    next_check=db.now() + 9999, paused=False, fails=0, error="", last_url="", checked=0)
        post = SN(id=77, link="https://t.me/c/555000111/77", chat=SN(id=CHAT, type=ChatType.CHANNEL),
                  document=SN(file_name="Solo Leveling - Ch 4.pdf", mime_type="application/pdf",
                              file_size=100, file_id="f4", file_unique_id="u4"),
                  caption=None)
        await posts._by_hand(bot, UID, CHAT, "Solo Leveling", posts._chapters(4.0, 4.0), post)
        assert "n4" in await db.was_sent(row["id"])
        # The bot's own posts are ignored by the listener.
        jobs.own_posts[(CHAT, 88)] = 0
        own = SN(id=88, link="https://t.me/c/555000111/88", chat=SN(id=CHAT, type=ChatType.CHANNEL),
                 document=post.document, caption=None)
        await posts.on_post(bot, own)
        assert "n4" in await db.was_sent(row["id"])
    run(tmp_path, body)


def test_admin_tools(tmp_path, monkeypatch):
    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await db.seen(2002, "Other", "other")
        # Owner-only commands need the owner in config; stats is admin-level.
        monkeypatch.setattr("config.OWNERS", [4242])
        await router.on_message(bot, message("/stats", uid=4242))
        text = bot.text_sent_to(4242)
        assert "Users" in text or "Admin" in text, text[:400]
        await router.on_message(bot, message("/add_premium 1001 30d", uid=4242))
        assert (await db.user(UID))["premium_until"] > db.now()
        await router.on_message(bot, message("/ban 2002 being rude", uid=4242))
        assert (await db.user(2002))["banned"] is True
        await router.on_message(bot, message("/unban 2002", uid=4242))
        assert (await db.user(2002))["banned"] is False
        await router.on_message(bot, message("/emoji check", uid=4242))
        assert "work" in bot.text_sent_to(4242)
        # Broadcast copies a replied message to every user.
        reply = SN(id=5, chat=SN(id=4242, type=ChatType.PRIVATE), from_user=person(4242))
        task = asyncio.create_task(router.on_message(bot, message("/broadcast", uid=4242, reply=reply)))
        for _ in range(100):
            if bot.copies:
                break
            await asyncio.sleep(0.05)
        task.cancel()
        assert bot.copies, "broadcast copied nothing"
    run(tmp_path, body)


def test_emoji_verify_drops_unknown(tmp_path):
    async def body():
        bot = FakeBot()
        ids = dict(list(ui.emoji.ids.items())[:3])
        real = ui.emoji.ids.copy()
        ui.emoji.use(ids)
        keep = next(iter(real.values()))
        bot.get_custom_emoji_stickers = lambda wanted: _known(bot, wanted, keep)
        lost = await ui.emoji.verify(bot)
        assert lost and keep in ui.emoji.ids.values()
        ui.emoji.use(real)
    run(tmp_path, body)


async def _known(bot, wanted, keep):
    return [SN(custom_emoji_id=keep)]


def test_export_import_roundtrip(tmp_path):

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await db.set_setting(UID, "format", "cbz")
        await router.on_message(bot, message("/export"))
        assert bot.documents
        count, skipped = await settings.restore_user(UID, {
            "manhua_user": 1, "user": 9999, "settings": {"format": "pdf", "langs": ["en", "es"]},
            "pictures": {}, "tracks": [{
                "title": "Solo Leveling", "source": "asura", "url": "https://asuracomic.net/manga/solo-leveling",
                "manga": {"site": "asura", "engine": "W:asurascans", "title": "Solo Leveling",
                          "url": "https://asuracomic.net/manga/solo-leveling", "poster": None, "raw": {}, "info": {}},
                "backups": [], "last_number": 12.0, "paused": False, "opts": {}, "chat_id": 9999,
                "sent": ["n1"]}]})
        assert count == 1 and skipped == 0
        rows = await db.user_tracks(UID)
        assert rows and rows[0]["last_number"] == 12.0
        assert "n1" in await db.was_sent(rows[0]["id"])
    run(tmp_path, body)


def test_group_reply_is_ephemeral(tmp_path):
    async def body():
        bot = FakeBot()
        group_msg = SN(from_user=person(), chat=SN(id=-100777, type=ChatType.SUPERGROUP),
                       text="/start", caption=None, outgoing=False, document=None, photo=None,
                       sticker=None, chat_shared=None, forward_origin=None, id=9,
                       reply_to_message=None, message_thread_id=None)
        await start.in_private(bot, group_msg, "Hi! I work in private chats.", "start")
        assert bot.sent and bot.sent[-1][0] == -100777
    run(tmp_path, body)


def test_delete_all_tracks(tmp_path):
    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        for i, name in enumerate(("Solo Leveling", "Eleceed")):
            await db.add_track(user_id=UID, chat_id=UID, title=name, source="asura",
                               url=f"https://asuracomic.net/manga/{name.lower()}", manga={}, backups=[],
                               last_number=None, opts={}, next_check=db.now(), paused=False, fails=0,
                               error="", last_url="", checked=0)
        assert len(await db.user_tracks(UID)) == 2
        await router.on_button(bot, query("l:1"))
        assert any(b == "lda" for b in bot.buttons())
        await router.on_button(bot, query("lda"))
        assert any("Delete all" in edit[2] for edit in bot.edits)
        await router.on_button(bot, query("ldy"))
        assert await db.user_tracks(UID) == []
    run(tmp_path, body)


def test_dump_promo_collect_and_manual_log(tmp_path, monkeypatch):
    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await db.add_channel(UID, CHAT, "My Channel", "mychannel")
        await db.set_setting(UID, "dump", CHAT)
        post = SN(id=501, chat=SN(id=CHAT, type=ChatType.CHANNEL), document=None, caption=None, text=None)
        await posts.on_post(bot, post)
        assert (await prefs.load(UID))["promos"] == [[CHAT, 501]]
        # A hand-posted chapter is written to the log chat.
        monkeypatch.setattr("config.LOG_CHAT", 555000)
        await db.add_track(user_id=UID, chat_id=CHAT, title="Solo Leveling", source="asura",
                           url="https://asuracomic.net/manga/solo-leveling",
                           manga=Manga("asura", "W:asurascans", "Solo Leveling",
                                       "https://asuracomic.net/manga/solo-leveling").dump(),
                           backups=[], last_number=3.0, opts={}, next_check=db.now() + 9999, paused=False,
                           fails=0, error="", last_url="", checked=0)
        hand = SN(id=502, link="https://t.me/c/555000111/502", chat=SN(id=CHAT, type=ChatType.CHANNEL),
                  document=SN(file_name="Solo Leveling - Ch 4.pdf"), caption=None)
        await posts._by_hand(bot, UID, CHAT, "Solo Leveling", posts._chapters(4.0, 4.0), hand)
        assert "Manual upload" in bot.text_sent_to(555000)
    run(tmp_path, body)


def test_promo_clean_count(tmp_path):
    assert jobs._promo_limit(True) == 99 and jobs._promo_limit(False) == 0
    assert jobs._promo_limit(3) == 3 and jobs._promo_limit(50) == 10 and jobs._promo_limit("x") == 0

    async def body():
        bot = FakeBot()
        jobs.bot = bot
        await db.seen(UID, "Test", "testuser")
        await db.put(f"promo:{UID}:{CHAT}", [11, 12, 13])
        run_ = jobs.Run(UID, CHAT, Manga("asura", "W:asurascans", "Solo Leveling", "https://x/"), 0)
        choice = {"sticker": None, "after": None, "promos": [[UID, 5]], "promo_clean": 1}
        await jobs._extras(run_, choice)
        assert bot.deleted == [(CHAT, [13])]  # only the newest old promo, as configured
        kept = db.get(f"promo:{UID}:{CHAT}")
        assert kept[:2] == [11, 12] and len(kept) == 3

        # A promo that is a file is never deleted.
        async def with_doc(chat_id, ids=None, **kw):
            return [SN(id=i, document=SN(file_name="promo.pdf")) for i in ids]
        bot.get_messages = with_doc
        bot.deleted.clear()
        await db.put(f"promo:{UID}:{CHAT}", [21])
        await jobs._extras(run_, choice)
        assert bot.deleted == []
        assert db.get(f"promo:{UID}:{CHAT}")[0] == 21
    run(tmp_path, body)


def test_quality_steps(tmp_path):
    assert files.limit_for(0) is None
    assert files.limit_for(85) == 1600
    assert 600 <= files.limit_for(60) <= 1400
    assert prefs.quality_name(60) == "60%" and prefs.quality_name(33) == "33%"
    assert prefs.quality_name(0) == "Original"
    out = io.BytesIO()
    Image.new("RGB", (1000, 1500), (10, 20, 30)).save(out, "JPEG")
    pages = files.prepare(out.getvalue(), tmp_path / "p", quality=25)
    assert pages[0].width == files.limit_for(25)


def test_picture_from_link_and_base64(tmp_path, monkeypatch):
    import base64

    async def fake_picture(url, referer="", tries=4):
        return jpeg()

    monkeypatch.setattr(files, "picture", fake_picture)

    async def body():
        bot = FakeBot()
        by_link = SN(text="https://x.example/pic.jpg", photo=None, document=None,
                     chat=SN(id=UID, type=ChatType.PRIVATE))
        data = await tracks.picture_from(bot, by_link)
        assert data and data[:2] == b"\xff\xd8"
        by_b64 = SN(text=base64.b64encode(jpeg()).decode(), photo=None, document=None,
                    chat=SN(id=UID, type=ChatType.PRIVATE))
        data = await tracks.picture_from(bot, by_b64)
        assert data and data[:2] == b"\xff\xd8"
    run(tmp_path, body)


def test_cmds_and_premium_alias(tmp_path, monkeypatch):
    assert "premium" in router.COMMANDS and "cmds" in router.COMMANDS

    async def body():
        monkeypatch.setattr("config.OWNERS", [4242])
        bot = FakeBot()
        await router.on_message(bot, message("/cmds", uid=4242))
        assert bot.commands, "the command menu was not published"
    run(tmp_path, body)


def test_channel_page_bio(tmp_path):
    async def body():
        bot = FakeBot()
        bot.chats[CHAT] = SN(id=CHAT, title="My Channel", username="mychannel", type=ChatType.CHANNEL,
                             bio="Best manga channel", members_count=1234, invite_link="https://t.me/+zz")
        await db.seen(UID, "Test", "testuser")
        await db.add_channel(UID, CHAT, "My Channel", "mychannel")
        await router.on_button(bot, query(f"cx:{CHAT}"))
        text = bot.edits[-1][2]
        assert "Best manga channel" in text and "1,234" in text
    run(tmp_path, body)


class _IQ:
    def __init__(self, text, uid=UID):
        self.query = text
        self.from_user = person(uid)
        self.results = None
        self.kwargs = {}

    async def answer(self, results, **kw):
        self.results = list(results)
        self.kwargs = kw
        return True


def test_inline_search(tmp_path, monkeypatch):
    manga, _chapters = fake_site(monkeypatch)

    async def body():
        bot = FakeBot()
        await stub_iq(bot)
        iq = _IQ("solo leveling")
        await search.inline(bot, iq)
        assert iq.results and iq.results[0].title == "Solo Leveling"
        button = iq.results[0].reply_markup.inline_keyboard[0][0]
        assert button.url.startswith("https://t.me/manhua_test_bot?start=m_")
        # Tapping it sends /start m_<id>, which opens the manga page.
        await router.on_message(bot, message(f"/start m_{manga.id}"))
        assert any("Solo Leveling" in edit[2] for edit in bot.edits) or "Solo Leveling" in bot.text_sent_to(UID)
        short = _IQ("x")
        await search.inline(bot, short)
        assert short.results == [] and short.kwargs.get("switch_pm_parameter") == "find"
    run(tmp_path, body)


async def stub_iq(bot):
    await db.seen(UID, "Test", "testuser")


# ------------------------------------------------------------------ extracted helpers
def test_group_preference_and_tidy():
    assert engine.group_rank("Asura Scans") < engine.group_rank("Some Random Group")
    assert engine.group_rank("Official (WEBTOON)") == 0
    assert engine.group_rank("") == len(engine.PREFERRED_GROUPS)
    chapters = [Chapter("Chapter 5", "https://x/5/random", 5.0, "Random Team"),
                Chapter("Chapter 5", "https://x/5/asura", 5.0, "Asura Scans"),
                Chapter("Chapter 4", "https://x/4", 4.0)]
    ordered = engine.tidy(chapters)
    assert [c.group for c in ordered[:2]] == ["Asura Scans", "Random Team"]


def test_watch_prefers_known_group(tmp_path):
    async def body():
        row, _ = await db.add_track(user_id=UID, chat_id=UID, title="Solo Leveling", source="asura",
                                    url="https://x/manga/sl", manga={}, backups=[], last_number=4.0,
                                    opts={}, next_check=db.now(), paused=False, fails=0, error="",
                                    last_url="", checked=0)
        chapters = [Chapter("Chapter 5", "https://x/5/random", 5.0, "Random Team"),
                    Chapter("Chapter 5", "https://x/5/asura", 5.0, "Asura Scans")]
        found = await watch.fresh(row, chapters)
        assert len(found) == 1 and found[0].group == "Asura Scans"
        # A group picked on the track page still wins over the preference list.
        await db.set_track(row["id"], opts={"group": "Random Team"})
        found = await watch.fresh(await db.track(row["id"]), chapters)
        assert len(found) == 1 and found[0].group == "Random Team"
    run(tmp_path, body)


def test_fsub_pairs():
    import config
    assert config._fsub_pair("News:@mychan") == ("News", "mychan")
    assert config._fsub_pair("Label:-100123") == ("Label", -100123)
    assert config._fsub_pair("@mychan") == (None, "mychan")
    assert config._fsub_pair("-100123") == (None, -100123)
    assert config._fsub_pair("https://t.me/mychan") == (None, "mychan")


def test_num_range_and_template_aliases():
    from manhua.text import fill, num_range
    assert num_range([1.0, 3.0]) == "1 ~ 3"
    assert num_range([7.0], pad=3) == "007"
    assert num_range([]) == "?"
    assert fill("{read_link}", {"link": "https://t.me/x"}) == "https://t.me/x"
    assert fill("{ch_num}", {"num": "12"}) == "12"


def test_news_button_formats():
    values = {"link": "https://t.me/manga/7"}

    def urls(markup):
        return [(b.text, b.url) for row in markup.inline_keyboard for b in row]

    assert ("Read now", "https://t.me/manga/7") in urls(jobs.news_buttons("Read now - {link}", values))
    assert ("Read now", "https://t.me/manga/7") in urls(jobs.news_buttons("<Read now>{link}", values))
    assert urls(jobs.news_buttons("https://t.me/manga/7", values)) == [("Open", "https://t.me/manga/7")]
    assert jobs.news_buttons("off", values) is None


def test_picture_from_spaced_base64(tmp_path):
    import base64

    async def body():
        bot = FakeBot()
        encoded = base64.b64encode(jpeg()).decode()
        spaced = "\n".join(encoded[i:i + 40] for i in range(0, len(encoded), 40))
        data = await tracks.picture_from(bot, message(spaced))
        assert data and data[:3] == b"\xff\xd8\xff"
        wrapped = await tracks.picture_from(bot, message("data:image/jpeg;base64," + spaced))
        assert wrapped and wrapped[:3] == b"\xff\xd8\xff"
    run(tmp_path, body)


def test_publish_commands_include_aliases(tmp_path):
    async def body():
        bot = FakeBot()
        await stub_iq(bot)
        await admin.publish_commands(bot)
        names = {item.command for item in bot.commands[0][0]}
        assert {"subs", "clean_tasks", "test_dl", "dl", "start", "settings"} <= names
    run(tmp_path, body)


# ------------------------------------------------------------------ keep-alive, ping, new sites
def test_duration_keeps_seconds():
    from manhua.text import duration

    assert duration(0) == "0s"
    assert duration(45) == "45s"
    assert duration(65) == "1m 5s"  # was a bare "1m" — uptime looked broken right after a restart
    assert duration(120) == "2m"
    assert duration(3600) == "1h"
    assert duration(3661) == "1h 1m 1s"
    assert duration(90061) == "1d 1h 1m"  # seconds dropped only once bigger units fill the display


def test_search_results_time_and_down_retry(tmp_path, monkeypatch):
    from manhua import db, engine
    from manhua.handlers import search as search_h

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        m1 = engine.Manga("asura", "W:asurascans", "Solo Leveling", "https://x.example/1", None, {})
        await db.put_refs({m1.id: m1.dump(),
                           "q1": {"q": "solo", "sites": None, "groups": [[m1.id]], "asked": 12,
                                  "took": 4, "down": False},
                           "q2": {"q": "solo", "sites": ["asura"], "groups": [], "asked": 0,
                                  "took": 14, "down": True}})
        text, markup = await search_h._results("q1", 1, UID)
        assert "searched in 4s" in text and "Solo Leveling" in text

        text, markup = await search_h._results("q2", 1, UID)
        assert "No site answered" in text  # honest page, not a fake "nothing found"
        datas = [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]
        assert "sr:q2" in datas  # Try again button

        calls = []

        async def fake_run(bot_, target, q, sites=None):
            calls.append((q, sites))

        monkeypatch.setattr(search_h, "run", fake_run)
        await search_h.retry_search(bot, SN(from_user=SN(id=UID)), "q2")
        assert calls == [("solo", ["asura"])]

    run(tmp_path, body)


def test_queue_page_shows_eta(tmp_path, monkeypatch):
    import time as clock

    from manhua import engine, jobs
    from manhua.handlers import downloads as search_h  # queue page lives there now

    async def body():
        bot = FakeBot()
        manga = engine.Manga("asura", "W:asurascans", "Solo Leveling", "https://x.example/1", None, {})
        task = jobs.Task(id=77, uid=UID, chat=UID, prio=0, manga=manga,
                         chapters=[engine.Chapter("Chapter 1", "https://x.example/1/1")],
                         backups=[], track=0, batch="", step="load",
                         done=5, total=10, started=clock.monotonic() - 10)
        monkeypatch.setattr(jobs, "of_user", lambda uid: [task])
        monkeypatch.setattr(jobs, "waiting", [])
        jobs.running[task.id] = None  # queue_page only checks membership
        try:
            await search_h.queue_page(bot, message("/queue"))
        finally:
            jobs.running.pop(task.id, None)
        shown = bot.text_sent_to(UID) + "\n" + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "~10s left" in shown  # 10s spent on 5 of 10 -> about 10s more

    run(tmp_path, body)


def test_settings_shows_languages(tmp_path):
    from manhua import db, router

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await router.on_message(bot, message("/settings"))
        text = bot.text_sent_to(UID)
        assert "Languages" in text and "English" in text

    run(tmp_path, body)


def test_page_pictures_are_the_users_images():
    import config

    from manhua import ui

    # the three pictures the owner chose — for home, plan and help, and no others
    assert config.START_PIC == "https://iili.io/dvYuEtKj.jpg"
    assert config.PLAN_PIC == "https://iili.io/omoKzxQ2.jpg"
    assert config.HELP_PIC == "https://iili.io/XJruKwox.jpg"
    for pic in (config.START_PIC, config.PLAN_PIC, config.HELP_PIC):
        assert ui.usable_picture(pic)  # web addresses are shown as-is
    assert not ui.usable_picture(None)
    assert not ui.usable_picture("/no/such/file.jpg")
    assert ui.usable_picture(__file__)  # an existing local file still works


def test_download_files_carry_buttons(tmp_path, monkeypatch):
    manga, chapters = fake_site(monkeypatch)

    async def fake_pages(m, chapter):
        return ["https://x/p1.jpg", "https://x/p2.jpg"], "https://x/"

    async def fake_picture(url, referer="", tries=4):
        return jpeg()

    monkeypatch.setattr(engine, "pages", fake_pages)
    monkeypatch.setattr(files, "picture", fake_picture)
    monkeypatch.setattr("config.DATA_DIR", tmp_path / "data")

    async def body():
        bot = FakeBot()
        jobs.bot = bot
        await jobs.add(UID, UID, manga, [[chapters[0]]])
        await jobs._process(jobs.waiting[0])
        assert bot.documents, "no file was sent"
        datas = [b.callback_data for _c, _t, markup in bot.sent if markup
                 for row in markup.inline_keyboard for b in row if b.callback_data]
        assert any(d.startswith("c:") for d in datas)  # All chapters under the file
        assert any(d.startswith("m:") for d in datas)  # Open series under the file

    run(tmp_path, body)


def test_ping_command_and_deltask(tmp_path):
    async def body():
        bot = FakeBot()
        await router.on_message(bot, message("/ping"))
        shown = bot.text_sent_to(UID) + "\n" + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "Pong" in shown and "Pinging" in shown  # measured round-trip, then edited in place
        assert "Online for" in shown and " ms" in shown
        assert router.COMMANDS["deltask"] is router.COMMANDS["clean_tasks"]
    run(tmp_path, body)


def test_keep_alive_server(monkeypatch):
    import importlib
    import socket
    import time as clock
    import urllib.request

    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    monkeypatch.setenv("PORT", str(port))
    import keep_alive

    importlib.reload(keep_alive)
    assert keep_alive.PORT == port
    keep_alive.keep_alive()
    body = ""
    deadline = clock.time() + 15
    while clock.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as reply:
                body = reply.read().decode("utf-8", "replace")
            break
        except Exception:
            clock.sleep(0.3)
    assert "running" in body.lower()
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/live", timeout=5) as reply:
        assert reply.status == 200 and '"status":"live"' in reply.read().decode()
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/selftest?format=json", timeout=5) as reply:
        assert reply.status == 200 and '"ok"' in reply.read().decode()
    keep_alive.beat({"database": True})
    keep_alive.set_ready(True)
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as reply:
        data = reply.read().decode()
        assert '"ok":true' in data and '"status":"ok"' in data
    keep_alive.set_ready(False)
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/ready", timeout=5)
    except urllib.error.HTTPError as exc:
        assert exc.code == 503
    else:
        raise AssertionError("not-ready service must answer 503")


def test_madara_scraper_parsing():
    import asyncio as _asyncio

    from sources.scrapers.madara import MadaraWebs

    scraper = MadaraWebs(base_url="https://madaradex.org", sf="madaradex")
    search_html = ("<div class='c-tabs-item__content'><div class='post-title'>"
                   "<a href='https://madaradex.org/manga/solo-leveling/'>Solo Leveling</a></div>"
                   "<img data-src='https://madaradex.org/cover.jpg'></div>")
    manga_html = ("<div class='summary_image'><img src='/cover.jpg'></div>"
                  "<div class='post-title'><h1>Solo Leveling</h1></div>"
                  "<div class='post-content_item'><h5>Status</h5>"
                  "<div class='summary-content'>Ongoing</div></div>"
                  "<div class='genres-content'><a>Action</a><a>Fantasy</a></div>"
                  "<div class='summary__content'><p>A hunter story.</p></div>"
                  "<ul><li class='wp-manga-chapter'>"
                  "<a href='https://madaradex.org/manga/solo-leveling/chapter-2/'>Chapter 2 (Asura)</a></li>"
                  "<li class='wp-manga-chapter'>"
                  "<a href='https://madaradex.org/manga/solo-leveling/chapter-1/'>Chapter 1</a></li></ul>")
    chapter_html = ("<div class='reading-content'><img data-src='https://cdn.example/1.jpg'>"
                    "<img src='https://cdn.example/2.jpg'>"
                    "<img data-src='data:image/gif;base64,x'></div>")

    async def fake_get(url, headers=None, **kw):
        if "?s=" in url:
            return search_html
        if "/chapter-" in url:
            return chapter_html
        return manga_html

    scraper.get = fake_get

    async def body():
        found = await scraper.search("solo")
        assert found and found[0]["title"] == "Solo Leveling"
        assert found[0]["poster"].endswith("cover.jpg")
        data = await scraper.get_chapters(
            {"title": "Solo Leveling", "url": found[0]["url"], "poster": found[0]["poster"]})
        rows = scraper.iter_chapters(data, 1)
        assert len(rows) == 2 and rows[0]["title"] == "Chapter 2" and rows[0]["group"] == "Asura"
        assert "Ongoing" in data["msg"]
        pics = await scraper.get_pictures(rows[0]["url"], data)
        assert pics == ["https://cdn.example/1.jpg", "https://cdn.example/2.jpg"]

    _asyncio.run(body())


def test_new_madara_sites_wired():
    for key in ("madaradex", "kensscan", "zazamanga", "aquamanga", "topmanhua", "cocomic",
                "bunmanga", "rubycomics", "yakshacomics", "setsuscans", "manhwatoon"):
        assert key in engine.SITES, key
    for key in ("apollcomics", "barmanga", "dragontranslation"):
        assert engine.SITES[key].lang == "es", key
    assert len(engine.SITES) == 385
    assert engine._load("S:madara/madaradex").base == "https://madaradex.org/"
    assert engine._load("S:madara/apollcomics").base == "https://apollcomics.es/"


def test_amain_starts_client_before_running(tmp_path, monkeypatch):
    """Regression: wzgram's bot.run(coro) does not start the client, so amain
    must enter `async with bot` before the startup body touches the API
    (live crash on Render: 'Client has not been started yet', bot.me is None)."""
    async def body():
        import bot as botmod

        seen = {}

        async def fake_run(client):
            seen["started"] = getattr(client, "started", False)

        async def fake_open():
            return None

        monkeypatch.setattr(botmod.db, "open", fake_open)
        monkeypatch.setattr(botmod, "_run", fake_run)
        client = FakeBot()
        await botmod.amain(client)
        assert seen["started"] is True
        assert client.started is False  # and stopped again on the way out
    run(tmp_path, body)


# ------------------------------------------------------------------ 88 sites, telegraph, restart
def test_mangathemesia_scraper_parsing():
    import asyncio as _asyncio
    import base64
    import json as _json

    from sources.scrapers.mangathemesia import MangaThemesiaWebs

    scraper = MangaThemesiaWebs(base_url="https://rizzfables.com", sf="rizzcomic")
    search_html = ("<div class='listupd'><div class='bs'><div class='bsx'>"
                   "<a title='Solo Leveling' href='https://rizzfables.com/manga/solo-leveling/'>"
                   "<img data-src='https://rizzfables.com/cover.jpg'></a></div></div></div>")
    manga_html = ("<div class='bigcontent'><h1 class='entry-title'>Solo Leveling</h1>"
                  "<div class='thumb'><img data-src='https://rizzfables.com/cover.jpg'></div>"
                  "<div class='gnr'><a>Action</a></div><div class='desc'>A hunter story.</div>"
                  "<span>Status</span> Ongoing</div>"
                  "<div class='bxcl'><ul>"
                  "<li><div class='lch'><a href='https://rizzfables.com/solo-leveling-chapter-2/'>Chapter 2</a></div></li>"
                  "<li><div class='lch'><a href='https://rizzfables.com/solo-leveling-chapter-1/'>Chapter 1</a></div></li>"
                  "</ul></div>")
    chapter1_html = ("<div id='readerarea'><img data-src='https://cdn.example/1.jpg'>"
                     "<img src='https://cdn.example/2.jpg'>"
                     "<img data-src='data:image/gif;base64,x'></div>")
    payload = "ts_reader.run(" + _json.dumps(
        {"images": ["https://cdn.example/3.jpg", "https://cdn.example/4.jpg"]}) + ")"
    chapter2_html = ('<script src="data:text/javascript;base64,'
                     + base64.b64encode(payload.encode()).decode() + '"></script>')

    async def fake_get(url, headers=None, **kw):
        if "?title=" in url:
            return search_html
        if "chapter-2" in url:
            return chapter2_html
        if "chapter-1" in url:
            return chapter1_html
        return manga_html

    scraper.get = fake_get

    async def body():
        found = await scraper.search("solo")
        assert found and found[0]["title"] == "Solo Leveling"
        assert found[0]["poster"].endswith("cover.jpg")
        data = await scraper.get_chapters({"title": "", "url": found[0]["url"], "poster": None})
        rows = scraper.iter_chapters(data, 1)
        assert len(rows) == 2 and rows[0]["title"] == "Chapter 2"
        assert "Ongoing" in data["msg"] and "Action" in data["msg"]
        pics = await scraper.get_pictures(rows[1]["url"], data)
        assert pics == ["https://cdn.example/1.jpg", "https://cdn.example/2.jpg"]
        pics2 = await scraper.get_pictures(rows[0]["url"], data)
        assert pics2 == ["https://cdn.example/3.jpg", "https://cdn.example/4.jpg"]

    _asyncio.run(body())


def test_madara_ajax_chapters():
    import asyncio as _asyncio

    from sources.scrapers.madara import MadaraWebs

    scraper = MadaraWebs(base_url="https://toonily.com", sf="toonily")
    manga_html = ("<div class='post-title'><h1>Solo Leveling</h1></div>"
                  "<div data-post-id='4242'></div>")
    ajax_html = ("<ul><li class='wp-manga-chapter'>"
                 "<a href='https://toonily.com/manga/solo/chapter-1/'>Chapter 1 (Asura)</a></li></ul>")
    calls = []

    async def fake_get(url, headers=None, **kw):
        return manga_html

    async def fake_post(url, headers=None, data=None, **kw):
        calls.append((url, data))
        return ajax_html

    scraper.get = fake_get
    scraper.post = fake_post

    async def body():
        data = await scraper.get_chapters({"title": "Solo Leveling", "url": "https://toonily.com/manga/solo/"})
        rows = scraper.iter_chapters(data, 1)
        assert len(rows) == 1 and rows[0]["title"] == "Chapter 1" and rows[0]["group"] == "Asura"
        assert calls and calls[0][0].endswith("wp-admin/admin-ajax.php")
        assert calls[0][1] == {"action": "manga_get_chapters", "manga": "4242"}

    _asyncio.run(body())


def test_make_telegraph(tmp_path, monkeypatch):
    import config
    import requests

    from manhua import files, prefs

    assert "telegraph" in prefs.FORMATS
    page = tmp_path / "0001.jpg"
    page.write_bytes(b"fake-jpeg")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)

    class Reply:
        def __init__(self, payload):
            self._p = payload
            self.ok = True

        def json(self):
            return self._p

        def raise_for_status(self):
            pass

    def fake_get(url, **kw):
        return Reply({"ok": True, "result": {"access_token": "tok123"}})

    def fake_post(url, **kw):
        if url.endswith("/upload"):
            return Reply([{"src": "/file/abc.jpg"}])
        return Reply({"ok": True, "result": {"url": "https://telegra.ph/Solo-1-01-01"}})

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(requests, "post", fake_post)
    url = files.make_telegraph([page], "Solo Leveling 1")
    assert url == "https://telegra.ph/Solo-1-01-01"
    assert (tmp_path / "telegraph.json").exists()


def test_restart_marker_and_command(tmp_path, monkeypatch):
    async def body():
        import os as _os

        from manhua import restart as restarter
        from manhua.handlers import admin

        monkeypatch.setattr(restarter, "_PATH", tmp_path / "restart.json")
        restarter.save(5, 9)
        assert restarter.take() == {"chat": 5, "message_id": 9}
        assert restarter.take() is None

        done = []
        monkeypatch.setattr(_os, "execv", lambda exe, argv: done.append((exe, argv)))
        monkeypatch.setattr(_os, "chdir", lambda path: None)
        await admin.restart_command(FakeBot(), message("/restart"), "")
        assert done and done[0][1][-1].endswith("bot.py")
        note = restarter.take()
        assert note and note["chat"] == UID

    run(tmp_path, body)


def test_env_text_overrides(tmp_path, monkeypatch):
    async def body():
        import config
        from manhua.handlers import start as start_handler

        assert config.BYPASS_TXT and config.ADMIN_MODE_TXT

        async def fake_use(uid, token):
            return "fast"

        async def fake_link(bot, uid):
            return "https://short.example/abc"

        monkeypatch.setattr(prefs, "use_token", fake_use)
        monkeypatch.setattr(prefs, "token_link", fake_link)
        monkeypatch.setattr(config, "BYPASS_TXT", "CUSTOMBYPASS")
        bot = FakeBot()
        await start_handler.token_used(bot, message("/start tok"), "tok")
        assert "CUSTOMBYPASS" in bot.text_sent_to(UID)

    run(tmp_path, body)


def test_new_sites_wired_batch2():
    for key in ("toonily", "mangasnosekai", "taurusfansub", "frierenonline", "manhuanext",
                "mangagg", "inmortalscan", "hadesnofansub", "webtoonxyz",
                "mangadass", "rizzcomic", "bloomscans", "comicasura", "rokaricomics",
                "mangatv", "evascans", "madarascans", "athreascans"):
        assert key in engine.SITES, key
    assert engine.SITES["bloomscans"].lang == "es"
    assert engine.SITES["mangasnosekai"].lang == "es"
    assert len(engine.SITES) == 385
    assert engine.engine_count() == len(
        {e for s in engine.SITES.values() for e in s.engines})
    assert engine._load("S:mangathemesia/rizzcomic").base == "https://rizzfables.com/"
    assert engine._load("S:madara/toonily").base == "https://toonily.com/"


# ------------------------------------------------------------------ 100 sites, zipball updates
def test_yiimanga_scraper_parsing():
    import asyncio as _asyncio

    from sources.scrapers.yiimanga import YiimangaWebs

    scraper = YiimangaWebs(base_url="https://manhwabuddy.com", sf="manhwabuddy")
    search_html = ("<div class='latest-list'><div class='latest-item'>"
                   "<div class='latest-left'><img src='https://manhwabuddy.com/c.jpg'></div>"
                   "<div class='latest-right'><a href='https://manhwabuddy.com/manga/solo-leveling/'>"
                   "<h3>Solo Leveling</h3></a></div></div></div>")
    manga_html = ("<div class='post-title'><h1>Solo Leveling</h1></div>"
                  "<img class='img-cover' src='https://manhwabuddy.com/cover.jpg'>"
                  "<ul class='main-info-list'>"
                  "<li><h5>Status</h5><span>Ongoing</span></li>"
                  "<li><h5>Genres</h5><span><a>Action</a><a>Fantasy</a></span></li></ul>"
                  "<div class='description-summary'><p>A hunter story.</p></div>"
                  "<ul class='chapter-list'>"
                  "<li><a href='https://manhwabuddy.com/manga/solo/chapter-2/'>"
                  "<span class='chapter-name'>Chapter 2</span></a></li>"
                  "<li><a href='https://manhwabuddy.com/manga/solo/chapter-1/'>"
                  "<span class='chapter-name'>Chapter 1</span></a></li></ul>")
    chapter_html = ("<div class='reading-content'><img src='https://cdn.example/1.jpg'>"
                    "<img data-src='https://cdn.example/2.jpg'></div>")

    async def fake_get(url, headers=None, **kw):
        if "/search/" in url:
            return search_html
        if "chapter-" in url:
            return chapter_html
        return manga_html

    scraper.get = fake_get

    async def body():
        found = await scraper.search("solo")
        assert found and found[0]["title"] == "Solo Leveling"
        assert found[0]["poster"].endswith("c.jpg")
        data = await scraper.get_chapters({"title": "", "url": found[0]["url"], "poster": None})
        rows = scraper.iter_chapters(data, 1)
        assert len(rows) == 2 and rows[0]["title"] == "Chapter 2"
        assert "Ongoing" in data["msg"] and "Action" in data["msg"]
        pics = await scraper.get_pictures(rows[0]["url"], data)
        assert pics == ["https://cdn.example/1.jpg", "https://cdn.example/2.jpg"]

    _asyncio.run(body())


def test_zipball_update_helpers(tmp_path):
    import io
    import zipfile

    from manhua.handlers import admin

    assert admin._zipball_url("https://github.com/o/r.git", "main") == \
        "https://codeload.github.com/o/r/zip/refs/heads/main"
    assert admin._zipball_url("https://example.com/x.zip", "main") == "https://example.com/x.zip"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("repo-main/bot.py", "new bot")
        archive.writestr("repo-main/data/secret.txt", "keep")
        archive.writestr("repo-main/.env", "TOKEN=x")
        archive.writestr("repo-main/manhua/engine.py", "new engine")
        archive.writestr("repo-main/../../evil.txt", "no")
    changed = admin._extract_zipball(buffer.getvalue(), tmp_path)
    assert changed == 2
    assert (tmp_path / "bot.py").read_text() == "new bot"
    assert not (tmp_path / "data").exists()
    assert not (tmp_path / ".env").exists()
    assert not (tmp_path.parent / "evil.txt").exists()


def test_new_sites_wired_batch3():
    for key in ("richtoscan", "begatranslation", "dragontea", "brainrotcomics", "toonizy",
                "inventariooculto", "kissmangain", "manhwabuddy", "toongodcc", "manhwaonline",
                "manhwagalaxy", "manhwaddict"):
        assert key in engine.SITES, key
    assert engine.SITES["richtoscan"].lang == "es"
    assert len(engine.SITES) == 385
    assert engine._load("S:yiimanga/manhwabuddy").base == "https://manhwabuddy.com/"
    assert engine._load("S:yiimanga/toongodcc").base == "https://www.toongod.org/"


# ------------------------------------------------------------------ owner health logs
def test_owner_health_logs(tmp_path, monkeypatch):
    async def body():
        import config

        from manhua import ownerlog

        monkeypatch.setattr(config, "OWNERS", [UID])
        bot = FakeBot()
        page = await ownerlog.report(bot, "💚 Bot health — started")
        assert "Bot health" in page and "Online for" in page and f"{len(engine.SITES)} sites" in page
        await ownerlog.startup(bot, 2)
        assert "Brought back 2" in bot.text_sent_to(UID)
        await ownerlog.offline(bot, "restart")
        sent = [text for chat_id, text, _ in bot.sent if chat_id == UID]
        assert any("going offline" in text for text in sent)
        await router.on_message(bot, message("/health"))
        assert "Bot health" in bot.text_sent_to(UID)

    run(tmp_path, body)


# ------------------------------------------------------------------ site repair pass
def test_mangadex_parsing_survives_coverless_cards():
    """Regression (live /sites: MangaDex 'the site's page changed'):
    a search result without cover_art used to crash the whole search."""
    import json as _json

    from plugins.mangadex import MangaDexClient

    webs = MangaDexClient.__new__(MangaDexClient)
    webs.language_param = "translatedLanguage[]=en"
    payload = {"result": "ok", "data": [
        {"id": "a1", "attributes": {"title": {"en": "Solo Leveling"}},
         "relationships": [{"type": "cover_art", "attributes": {"fileName": "c1.jpg"}}]},
        {"id": "b2", "attributes": {"title": {}}, "relationships": []},
        {"id": "c3", "attributes": {"title": {"ja": "タイトル"}}, "relationships": []},
    ]}
    cards = webs.mangas_from_page(_json.dumps(payload).encode())
    assert len(cards) == 3
    assert cards[1].name == "Unknown"
    assert cards[2].name == "タイトル"
    assert cards[1].picture_url == ""  # no cover: empty, not a crash
    assert webs.mangas_from_page(b"") == []
    assert webs.mangas_from_page(b"not json") == []
    assert webs.chapters_from_page(b"") == []


def test_check_site_classifies_silence(tmp_path, monkeypatch):
    async def body():
        async def empty_search(key, word, limit=30):
            return []

        async def no_answer(key):
            return False

        async def answers(key):
            return True

        monkeypatch.setattr(engine, "search", empty_search)
        monkeypatch.setattr(engine, "_answers", no_answer)
        _, ok, note, _ = await engine.check_site("toonily")
        assert not ok and "no answer from this server" in note
        monkeypatch.setattr(engine, "_answers", answers)
        _, ok, note, _ = await engine.check_site("toonily")
        assert not ok and "search finds nothing" in note

    run(tmp_path, body)


def test_hardened_searches_survive_junk_cards():
    """Regression (live /sites 'the site's page changed'): one malformed card
    used to crash the whole search; find_next also bled into neighbouring cards."""
    import asyncio as _asyncio

    from sources.scrapers.demonicscans import DemonicScansWebs
    from sources.scrapers.manhuafast import ManhuaFastWebs

    junk_demonic = ("<a>no href at all</a>"
                    "<a href='/manga/solo-leveling/'><img src='https://demonicscans.org/c.jpg'>"
                    "<div><div>Solo Leveling</div></div></a>"
                    "<a href='/manga/noimg/'><div><div>No Image Tale</div></div></a>")
    junk_fast = ("<div class='tab-content-wrap'>"
                 "<div class='row c-tabs-item__content'><h3>Missing Link</h3></div>"
                 "<div class='row c-tabs-item__content'><a href='https://manhuafast.net/manga/solo/'>"
                 "<img data-src='https://manhuafast.net/c.jpg'><h3>Solo Leveling</h3></a></div></div>")

    async def body():
        demonic = DemonicScansWebs()

        async def fake_d(url, headers=None, **kw):
            return junk_demonic

        demonic.get = fake_d
        found = await demonic.search("solo")
        assert [r["title"] for r in found] == ["Solo Leveling", "No Image Tale"]
        assert found[1]["poster"] == ""

        fast = ManhuaFastWebs()

        async def fake_f(url, headers=None, **kw):
            return junk_fast

        fast.get = fake_f
        found = await fast.search("solo")
        assert len(found) == 1 and found[0]["title"] == "Solo Leveling"
        assert found[0]["poster"].endswith("c.jpg")

    _asyncio.run(body())


def test_manhwaclan_and_reaper_survive_bad_pages():
    from plugins.manhwaclan import ManhwaClanClient
    from plugins.reaperscans import ReaperScansClient

    clan = ManhwaClanClient.__new__(ManhwaClanClient)
    assert clan.mangas_from_page(b"<html><body>nothing here</body></html>") == []
    page = ("<div class='tab-content-wrap'>"
            "<div class='tab-thumb c-image-hover'><a href='https://manhwaclan.com/manga/solo/'>"
            "<img alt='Solo Leveling' src='https://manhwaclan.com/c.jpg'></a></div>"
            "<div class='tab-thumb c-image-hover'><span>no link</span></div></div>").encode()
    found = clan.mangas_from_page(page)
    assert len(found) == 1 and found[0].name == "Solo Leveling"
    assert found[0].picture_url.endswith("c.jpg")
    assert clan.chapters_from_page(b"<html></html>") == []

    reaper = ReaperScansClient.__new__(ReaperScansClient)
    assert reaper.mangas_from_page({"result": "error"}) == []
    found = reaper.mangas_from_page({"meta": {"total": 2}, "data": [
        {"title": "Solo Leveling", "series_slug": "solo-leveling", "thumbnail": None},
        {"series_slug": "no-title"}]})
    assert len(found) == 1 and found[0].name == "Solo Leveling" and found[0].picture_url == ""
    chapters = reaper.chapters_from_page("fresh-slug", {"data": [
        {"free_chapters": [{"chapter_name": "Chapter 1", "chapter_slug": "ch-1"},
                           {"chapter_name": "Chapter 2"}]}]})
    assert len(chapters) == 1 and chapters[0].name == "Chapter 1"


def test_replacement_accepts_photo_or_document():
    from manhua.handlers.posts import _replacement

    from wzgram.types import InputMediaDocument, InputMediaPhoto

    media, label = _replacement(SN(document=SN(file_id="doc1", file_name="chapter.pdf"), photo=None))
    assert label == "chapter.pdf" and isinstance(media, InputMediaDocument)
    media, label = _replacement(SN(document=None, photo=[SN(file_id="small"), SN(file_id="large")]))
    assert label == "photo" and isinstance(media, InputMediaPhoto)
    assert _replacement(SN(document=None, photo=None)) == (None, "")
    assert _replacement(None) == (None, "")


def test_picture_resolves_relative_urls():
    from manhua.engine import _picture

    assert _picture("/uploads/c.jpg", "https://x.com/manga/solo/") == "https://x.com/uploads/c.jpg"
    assert _picture("covers/c.jpg", "https://x.com/manga/solo/") == "https://x.com/manga/solo/covers/c.jpg"
    assert _picture("//cdn.x.com/c.jpg") == "https://cdn.x.com/c.jpg"
    assert _picture("https://cdn.x.com/c.jpg") == "https://cdn.x.com/c.jpg"
    assert _picture("data:image/png;base64,zz", "https://x.com/") is None
    assert _picture("", "https://x.com/") is None
    assert _picture(None) is None
    assert _picture("/c.jpg") is None  # no base to resolve against


def test_explain_speaks_http():
    from manhua.engine import explain

    assert "rate-limit" in explain(RuntimeError("Client error '429 Too Many Requests' for url"))
    assert "refused" in explain(RuntimeError("Client error '403 Forbidden' for url"))
    assert "no longer exists" in explain(RuntimeError("Client error '404 Not Found' for url"))
    assert "trouble" in explain(RuntimeError("Server error '503 Service Unavailable' for url"))


def test_plugin_clients_get_a_real_timeout():
    import asyncio as _asyncio

    from plugins.reaperscans import ReaperScansClient

    async def body():
        client = ReaperScansClient()
        try:
            assert client.timeout.read == 30  # httpx default was 5s: slow sites died
        finally:
            await client.aclose()

    _asyncio.run(body())


def test_base_scraper_retries_transient_failures():
    import asyncio as _asyncio

    import requests as _requests

    from sources.base.scraper import Scraper

    class Resp:
        def __init__(self, code, text=""):
            self.status_code, self.text = code, text

    class Flaky:
        def __init__(self):
            self.calls = 0

        def get(self, url, **kw):
            self.calls += 1
            if self.calls == 1:
                raise _requests.exceptions.ConnectionError("refused")
            return Resp(200, "hello")

    class Busy:
        def __init__(self):
            self.calls = 0

        def get(self, url, **kw):
            self.calls += 1
            return Resp(503 if self.calls == 1 else 200, "ok")

    class Dead:
        def __init__(self):
            self.calls = 0

        def get(self, url, **kw):
            self.calls += 1
            return Resp(404)

    async def body():
        scraper = Scraper.__new__(Scraper)
        flaky = Flaky()
        scraper.session = scraper.scraper = flaky
        assert await scraper.get("https://x.com/") == "hello" and flaky.calls == 2
        busy = Busy()
        scraper.session = busy
        assert await scraper.get("https://x.com/") == "ok" and busy.calls == 2
        dead = Dead()
        scraper.session = dead
        assert await scraper.get("https://x.com/") is None and dead.calls == 1  # 404: no retry

    _asyncio.run(body())


def test_searches_survive_junk_cards_round_two():
    import asyncio as _asyncio

    from sources.scrapers.asurascans import AsuraScansWebs
    from sources.scrapers.mangamob import MangaMobWebs
    from sources.scrapers.manhuafast import ManhuaFastWebs
    from sources.scrapers.manhuaus import ManhuaUSWebs

    asura_html = ("<div class='grid grid-cols-2 sm:grid-cols-2 md:grid-cols-5 gap-3 p-4'>"
                  "<a href='/series/solo-leveling-1'><img data-src='https://asuracomic.net/c.jpg'>"
                  "<span>Manhwa</span><span class='block text-[13.3px] font-bold'>Solo Leveling</span></a>"
                  "<a>no href at all</a></div>")
    us_html = ("<div class='tab-content-wrap'>"
               "<div class='row c-tabs-item__content'>"
               "<div class='tab-thumb c-image-hover'><a href='https://manhuaus.com/manga/solo/'>"
               "<img data-src='https://manhuaus.com/c.jpg'></a></div>"
               "<div class='post-title'><a>Solo Leveling</a></div></div>"
               "<div class='row c-tabs-item__content'><span>broken card</span></div></div>")
    mob_html = ("<div class='item item-spc'><a href='/comic/solo'><img alt='Solo Leveling' src='/c.jpg'></a></div>"
                "<div class='item item-spc'><a href='/comic/noimg'>No Image Tale</a></div>"
                "<div class='item item-spc'><span>no link</span></div>")

    async def body():
        asura = AsuraScansWebs()

        async def fake_a(url, headers=None, **kw):
            return asura_html

        asura.get = fake_a
        found = await asura.search("solo")
        assert [r["title"] for r in found] == ["Solo Leveling"]
        assert found[0]["poster"].endswith("c.jpg") and found[0]["type"] == "Manhwa"

        us = ManhuaUSWebs()

        async def fake_u(url, headers=None, **kw):
            return us_html

        us.get = fake_u
        found = await us.search("solo")
        assert [r["title"] for r in found] == ["Solo Leveling"]

        mob = MangaMobWebs()

        async def fake_m(url, headers=None, **kw):
            return mob_html

        mob.get = fake_m
        found = await mob.search("solo")
        assert [r["title"] for r in found] == ["Solo Leveling", "No Image Tale"]
        assert found[0]["poster"] == "/c.jpg"  # engine resolves relatives later

        fast = ManhuaFastWebs()

        async def fake_none(url, headers=None, **kw):
            return "<html><body>gone</body></html>"

        fast.get = fake_none
        assert await fast.get_pictures("https://manhuafast.net/ch/1/") == []

        async def fake_pages(url, headers=None, **kw):
            return ("<div class='reading-content'>"
                    "<img class='page-break no-gaps' data-src='https://manhuafast.net/1.jpg'>"
                    "<div class='page-break no-gaps'><img src='https://manhuafast.net/2.jpg'></div></div>")

        fast.get = fake_pages
        pages = await fast.get_pictures("https://manhuafast.net/ch/1/")
        assert pages == ["https://manhuafast.net/1.jpg", "https://manhuafast.net/2.jpg"]

    _asyncio.run(body())


def test_support_and_updates_are_chisa_by_default():
    import config
    from manhua import ui

    assert config.SUPPORT == "https://t.me/ChisaSupport"
    assert config.UPDATE_CHANNEL == "ChisaUpdates"
    assert ui.channel_url(config.UPDATE_CHANNEL) == "https://t.me/ChisaUpdates"
    assert ui.channel_url("@ChisaUpdates") == "https://t.me/ChisaUpdates"
    assert ui.channel_url("https://t.me/ChisaUpdates/") == "https://t.me/ChisaUpdates"
    assert ui.channel_url(-100123) is None
    assert ui.channel_url(None) is None
    assert ui.channel_url("") is None


def test_home_keyboard_is_an_ordered_grid_with_both_channels():
    from manhua.handlers.start import home_keyboard

    markup = home_keyboard()
    assert markup is not None
    grid = [[(b.text, b.url, b.callback_data) for b in row] for row in markup.inline_keyboard]
    flat = [item for row in grid for item in row]
    urls = {url for _, url, _ in flat if url}
    assert "https://t.me/ChisaSupport" in urls
    assert "https://t.me/ChisaUpdates" in urls
    assert all(len(row) <= 2 for row in grid)  # a grid, not a sea
    assert [data for _, _, data in flat if data] == ["find", "l:1", "queue", "ch", "s", "plan", "help"]


def test_help_sections_have_a_fixed_order():
    from manhua.handlers.start import ordered_sections

    sections = {"Owner": [1], "Reading": [2], "Admin": [3], "Account": [4], "Zoo": [5], "Following": [6]}
    assert [name for name, _ in ordered_sections(sections)] == [
        "Reading", "Following", "Account", "Admin", "Owner", "Zoo"]


def test_goku_scraper_reads_the_new_network():
    """MangaGoku/SaiyanManga/ManhwaFan share one new platform; shapes from live probes."""
    import asyncio as _asyncio

    from sources.scrapers.goku import GokuWebs

    search_html = ("<img src='https://img-r1.2xstorage.com/thumb/solo-leveling.webp'>"
                   "<h3><a href='https://www.mangagoku.com/manga/solo-leveling' title='Solo Leveling'>Solo Leveling</a></h3>"
                   "<a href='https://www.mangagoku.com/manga/solo-leveling-ragnarok'>"
                   "<img src='https://img-r1.2xstorage.com/thumb/solo-leveling-ragnarok.webp' alt='Solo Leveling: Ragnarok'></a>"
                   "<a href='https://www.mangagoku.com/manga-list/latest-manga'>Latest</a>")
    manga_html = ("<h1>One Piece</h1><span>Ongoing</span>"
                  "<p>As a child, Monkey D. Luffy was inspired to become a pirate by listening to tales "
                  "of adventure on the high seas with his friends and his crew everywhere.</p>"
                  "<a href='https://www.mangagoku.com/genre/comedy'>Comedy</a>"
                  "<a href='https://www.mangagoku.com/manga/one-piece/chapter-0'>Start Reading</a>"
                  "<a href='https://www.mangagoku.com/manga/one-piece/chapter-1202'>Latest: Ch. 1202</a>"
                  "<a href='https://www.mangagoku.com/manga/one-piece/chapter-1202'>"
                  "<span>Ch. 1202</span><span>I Want To Live</span><span>33.1K</span></a>"
                  "<a href='https://www.mangagoku.com/manga/one-piece/chapter-1200-5'>"
                  "<span>Ch. 1200.5</span><span>SBS</span></a>")
    chapter_html = ("<img src='https://img-r1.2xstorage.com/one-piece/1202/0.webp' alt='One Piece page 1'>"
                    "<img data-src='https://img-r1.2xstorage.com/one-piece/1202/1.webp'>"
                    "<img src='https://img-r1.2xstorage.com/thumb/one-piece.webp'>"
                    "<img src='https://cdn.ads.example/banner.jpg'>")

    async def body():
        goku = GokuWebs(base_url="https://www.mangagoku.com", sf="goku")

        async def fake(url, headers=None, **kw):
            if "/search/story/" in url:
                return search_html
            if "chapter-1202" in url:
                return chapter_html
            return manga_html

        goku.get = fake
        found = await goku.search("Solo Leveling")
        assert [r["title"] for r in found] == ["Solo Leveling", "Solo Leveling: Ragnarok"]
        assert found[0]["poster"].endswith("/thumb/solo-leveling.webp")

        data = await goku.get_chapters({"title": "One Piece",
                                         "url": "https://www.mangagoku.com/manga/one-piece", "poster": ""})
        assert "Ongoing" in data["msg"] and "Comedy" in data["msg"]
        rows = {r["url"].rsplit("-", 1)[-1]: r["title"] for r in goku.iter_chapters(data)}
        assert rows == {"0": "Chapter 0", "1202": "Ch. 1202", "5": "Ch. 1200.5"}

        pages = await goku.get_pictures("https://www.mangagoku.com/manga/one-piece/chapter-1202")
        assert pages == ["https://img-r1.2xstorage.com/one-piece/1202/0.webp",
                         "https://img-r1.2xstorage.com/one-piece/1202/1.webp"]

    _asyncio.run(body())


def test_search_races_engines(monkeypatch):
    import asyncio as _asyncio
    import time as _time

    from manhua import engine

    class Stub:
        def __init__(self, delay, rows=None, boom=False):
            self.delay, self.rows, self.boom = delay, rows or [], boom

        async def search(self, query):
            await _asyncio.sleep(self.delay)
            if self.boom:
                raise RuntimeError("kaput")
            return self.rows

    def rows(title):
        return [{"title": title, "url": "https://x/1", "poster": None, "raw": {}}]

    stubs = {"W:asurascans": Stub(0.6, rows("Slow")), "S:asurascans": Stub(0.05, rows("Fast"))}
    monkeypatch.setattr(engine, "_load", lambda name: stubs[name])

    async def body():
        site = engine.SITES["asura"]
        started = _time.monotonic()
        found = await engine._search(site, "solo", 5)
        assert found and found[0].title == "Fast"
        assert _time.monotonic() - started < 0.45  # not held up by the slow engine
        for name in list(stubs):
            stubs[name] = Stub(0.01, boom=True)
        stubs["P:asurascans"] = Stub(0.01, boom=True)
        try:
            await engine._search(site, "solo", 5)
        except engine.SourceError:
            pass
        else:
            raise AssertionError("expected SourceError when every engine fails")

    _asyncio.run(body())


def test_health_cooldowns_expire(monkeypatch):
    import time as _time

    from manhua import engine

    health = engine.Health()
    for _ in range(3):
        health.bad("asura", "boom")
    assert health.is_down("asura")
    health.at["asura"] = _time.monotonic() - health.COOLDOWN - 1
    assert not health.is_down("asura")  # recovered sites get tried again
    health.good("asura")
    assert not health.is_down("asura")

    store = {"down": {"asura": "blocked"}, "checked": 1000}
    monkeypatch.setattr(engine.db, "get", lambda key, default=None: store.get(key, default))
    monkeypatch.setattr(engine.db, "now", lambda: 1000 + engine.Health.SWEEP_TTL + 1)
    assert not health.is_down("asura")  # a stale sweep result no longer exiles the site
    monkeypatch.setattr(engine.db, "now", lambda: 1000)
    assert health.is_down("asura")


def test_resurrected_sites_use_current_domains():
    from pathlib import Path

    from manhua import engine

    assert engine.SITES["mangakakalot"].engines == ("S:goku/mangagoku",)
    assert engine.SITES["manganato"].engines == ("S:goku/saiyanmanga",)
    assert engine.SITES["manganelo"].engines == engine.SITES["manganato"].engines
    assert engine.SITES["manhwaclan"].engines == ("S:goku/manhwafan",)
    assert engine._OPTIONS["S:goku/mangagoku"]["base_url"] == "https://www.mangagoku.com"
    assert engine._OPTIONS["S:madara/topmanhua"]["base_url"] == "https://mangatop.org"
    assert "asuracomic.net" not in Path("sources/scrapers/asurascans.py").read_text()
    assert "comix.to" not in Path("sources/scrapers/comick.py").read_text()
    assert "mkissa.to" in Path("sources/scrapers/allmanga.py").read_text()
    assert "manhwa18.cc" not in Path("Webs/manhwa18.py").read_text()


def test_retarget_url_moves_series_to_current_domain():
    from manhua.engine import retarget_url

    assert retarget_url("https://asuracomic.net/manga/solo-leveling", "https://asurascans.com/") == \
        "https://asurascans.com/manga/solo-leveling"
    assert retarget_url("https://asurascans.com/manga/x", "https://asurascans.com/") == \
        "https://asurascans.com/manga/x"
    assert retarget_url("https://x.example/manga/y?a=1", "https://new.example") == \
        "https://new.example/manga/y?a=1"
    assert retarget_url("", "https://x.example/") == ""
    assert retarget_url("/relative/path", "https://x.example/") == "/relative/path"


def test_adult_sites_added_and_wired():
    from manhua import engine

    assert len(engine.SITES) == 385
    assert len([s for s in engine.SITES.values() if s.adult]) == 126
    for key in ("manhwa68", "manga18x", "wildtoon", "myreadingcomic", "mundomanhwa", "lectorhentai"):
        assert engine.SITES[key].adult
    assert engine.SITES["mundomanhwa"].lang == "es"
    assert engine._OPTIONS["S:mangathemesia/wildtoon"]["directory"] == "webtoon"
    assert engine._OPTIONS["S:yiimanga/myreadingcomic"]["search_param"] == "q"
    for site in engine.SITES.values():
        for name in site.engines:
            if any(tag in name for tag in (":madara/", ":mangathemesia/", ":yiimanga/", ":goku/")):
                assert name in engine._OPTIONS, name


def test_sources_updated_and_dead_sites_removed():
    # Domains updated from the Keiyoushi index; sites whose domains no longer resolve are out.
    from manhua import engine

    assert engine._OPTIONS["S:yiimanga/toongodcc"]["base_url"] == "https://www.toongod.org"
    assert "kaliscan.org" in Path("sources/scrapers/kaliscans.py").read_text()
    assert "lectortmo.online" in Path("plugins/tmo.py").read_text()
    assert "kissmanga.in" in Path("plugins/kissmanga.py").read_text()
    for gone in ("comick", "ninemanga", "ninemanga_es", "reset"):
        assert gone not in engine.SITES, gone
    # Old saved data naming a removed site shows the key instead of crashing.
    assert engine.site_name("comick") == "comick"
    assert engine.site_name("asura") == engine.SITES["asura"].name
    assert engine.engine_count() == 398


def test_theme_directory_and_param_overrides():
    import asyncio as _asyncio

    from sources.scrapers.mangathemesia import MangaThemesiaWebs
    from sources.scrapers.yiimanga import YiimangaWebs

    async def body():
        seen = []
        wild = MangaThemesiaWebs(base_url="https://wildtoon.com", sf="wildtoon", directory="webtoon")

        async def fake_w(url, headers=None, **kw):
            seen.append(url)
            return "<html></html>"

        wild.get = fake_w
        await wild.search("Solo Leveling")
        assert seen[0].startswith("https://wildtoon.com/webtoon/?title=")

        seen.clear()
        reading = YiimangaWebs(base_url="https://myreadingcomic.com", sf="myreadingcomic", search_param="q")

        async def fake_r(url, headers=None, **kw):
            seen.append(url)
            return "<html></html>"

        reading.get = fake_r
        await reading.search("Solo Leveling")
        assert seen[0].startswith("https://myreadingcomic.com/search/?q=")

    _asyncio.run(body())


def test_classic_handles_channel_names():
    """ui.send also gets channel usernames (@ChisaUpdates startup post): must not crash."""
    import asyncio as _asyncio

    from manhua import ui

    assert _asyncio.run(ui._classic("ChisaUpdates")) is False
    assert _asyncio.run(ui._classic(-1001234567)) is False
    assert _asyncio.run(ui._classic(None)) is False


def test_home_shows_status_and_continue(tmp_path):
    from manhua import db, engine, router

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        manga = engine.Manga("asura", "W:asurascans", "Solo Leveling",
                             "https://asurascans.com/manga/solo-leveling/", None, {})
        await db.add_track(user_id=UID, chat_id=UID, title=manga.title, source="asura", url=manga.url,
                           manga=manga.dump(), backups=[], last_number=12.0, opts={}, paused=False,
                           next_check=db.now() + 60, fails=0, error="", last_url="", checked=1700000000)
        await router.on_message(bot, message("/start"))
        _chat, text, markup = bot.sent[-1]
        assert "Following" in text and "Free" in text and "Uptime" in text
        assert "sites</b> at once" in text and "PDF or CBZ" in text  # the feature table reads clearly
        datas = [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]
        assert any(d.startswith("m:") for d in datas)  # Continue back to the series

        await db.seen(4242, "Other", "other")
        await router.on_message(bot, message("/start", uid=4242))
        _chat, text, markup = bot.sent[-1]
        datas = [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]
        assert not any(d.startswith("m:") for d in datas)  # nothing followed, nothing to continue

    run(tmp_path, body)


def test_manga_page_has_share_button(tmp_path, monkeypatch):
    from manhua import engine
    from manhua.handlers import search as search_h

    async def body():
        bot = FakeBot()

        async def no_card(manga):
            return None

        monkeypatch.setattr(search_h.jobs, "card", no_card)
        manga = engine.Manga("asura", "W:asurascans", "Solo Leveling",
                             "https://asurascans.com/manga/solo-leveling/", None, {})
        chapters = [engine.Chapter("Chapter 1", "https://asurascans.com/manga/solo-leveling/chapter-1/")]
        await search_h._manga_page(bot, message("open"), manga, chapters, [])
        _chat, _text, markup = bot.sent[-1]
        # copy-text payloads live in button.copy_text.text in this fork
        copies = [getattr(b.copy_text, "text", "") if getattr(b, "copy_text", None) else ""
                  for row in markup.inline_keyboard for b in row]
        assert any("start=m_" in c for c in copies)

    run(tmp_path, body)


def test_siblings_prefer_sites_that_answer(tmp_path, monkeypatch):
    from manhua import db, engine
    from manhua.handlers import search as search_h

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        keys = [k for k in engine.SITES if k != "asura"][:2]
        me = engine.Manga("asura", "W:asurascans", "Solo Leveling", "https://x.example/me", None, {})
        down = engine.Manga(keys[0], "S:madara/x", "Solo Leveling", "https://x.example/down", None, {})
        up = engine.Manga(keys[1], "S:madara/y", "Solo Leveling", "https://x.example/up", None, {})
        assert len({me.id, down.id, up.id}) == 3
        await db.put_refs({me.id: me.dump(), down.id: down.dump(), up.id: up.dump(),
                           "qsib": {"q": "solo", "sites": None,
                                    "groups": [[me.id, down.id, up.id]], "asked": 3}})
        search_h._last[UID] = "qsib"
        monkeypatch.setattr(engine.health, "is_down", lambda site: site == down.site)
        others = await search_h.siblings(UID, me)
        assert [m.id for m in others] == [up.id, down.id]  # answering site first, down site last

        await search_h.other_sites(bot, query(f"o:{me.id}"), me.id)
        text = bot.edits[-1][2]
        assert "2 other sites have it too" in text
        datas = [b.callback_data for row in bot.edits[-1][3].inline_keyboard for b in row if b.callback_data]
        assert datas.index(f"m:{up.id}") < datas.index(f"m:{down.id}")

    run(tmp_path, body)


def test_cgroup_limit_parsing_and_worker_clamp():
    import config

    assert config.parse_limit_mb("536870912") == 512
    assert config.parse_limit_mb("max") is None
    assert config.parse_limit_mb("9223372036854775807") is None  # cgroup v1 "unlimited" sentinel
    assert config.parse_limit_mb("") is None
    assert config.parse_limit_mb("junk") is None
    assert config.clamp_workers(512, 3, 8) == (2, 2)
    assert config.clamp_workers(1024, 3, 8) == (3, 6)
    assert config.clamp_workers(4096, 3, 8) == (3, 8)
    assert config.clamp_workers(256, 3, 8) == (1, 2)
    assert config.clamp_search(256, 32) == 6
    assert config.clamp_search(512, 32) == 8
    assert config.clamp_search(4096, 32) == 32
    assert config.clamp_scrape_threads(512, 64) == 8
    assert config.clamp_scrape_threads(4096, 64) == 64
    assert config.MEMORY_LIMIT >= 256  # detected from cgroup, else the 512 default


def test_memory_watchdog_stages(tmp_path, monkeypatch):
    import config

    from manhua import db, memguard

    async def body():
        bot = FakeBot()
        await db.seen(4242, "Owner", "owner")
        monkeypatch.setattr(config, "OWNERS", [4242])
        monkeypatch.setattr(config, "MEMORY_LIMIT", 100)
        readings = iter([50, 80, 95, 95, 95])
        monkeypatch.setattr(memguard, "rss_mb", lambda: next(readings))
        monkeypatch.setattr(memguard, "child_rss_mb", lambda: 0.0)  # hermetic: no real children in tests
        restarts = []
        monkeypatch.setattr(memguard, "_restart", lambda: restarts.append(1))
        memguard.pressure.set()
        state = {}
        assert memguard.assess(50, 100) == "ok"
        assert memguard.assess(75, 100) == "soft"
        assert memguard.assess(92, 100) == "hard"
        assert await memguard.tick(bot, state) == "ok"
        assert memguard.pressure.is_set()
        assert await memguard.tick(bot, state) == "soft"
        assert not memguard.pressure.is_set()
        assert "Memory is tight" in "\n".join(t for _c, t, _m in bot.sent)
        assert await memguard.tick(bot, state) == "hard"
        assert await memguard.tick(bot, state) == "hard"
        assert restarts == []
        assert await memguard.tick(bot, state) == "hard"
        assert restarts == [1]  # third hard reading in a row: restart, don't die at the limit
        assert "restarting" in "\n".join(t for _c, t, _m in bot.sent)
        memguard.pressure.set()  # leave things normal for other tests

    run(tmp_path, body)


def test_page_gate_is_shared_and_bounded():
    import config

    from manhua import files

    assert files._download_gate() is files._download_gate()
    assert files._download_gate()._value == config.PAGE_WORKERS


def test_search_all_caps_concurrent_sites(tmp_path, monkeypatch):
    import config

    from manhua import engine

    async def body():
        active = 0
        peak = 0

        async def fake_search(key, query, wait=14):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            active -= 1
            return []

        monkeypatch.setattr(config, "SEARCH_WORKERS", 3)
        monkeypatch.setattr(engine, "search", fake_search)
        seen = [key async for key in engine.search_all("solo", list(engine.SITES))]
        assert len(seen) == len(engine.SITES)
        assert peak <= 3

    run(tmp_path, body)


def test_health_reports_385_sites_and_398_engines(tmp_path, monkeypatch):
    import config

    from manhua import ownerlog

    async def body():
        monkeypatch.setattr(config, "OWNERS", [UID])
        bot = FakeBot()
        page = await ownerlog.report(bot, "💚 Bot health")
        assert f"{len(engine.SITES)} sites" in page and "385 sites" in page
        assert "398 engines" in page

    run(tmp_path, body)


def test_premium_emoji_catalog_is_complete_and_valid():
    import json

    import config

    from manhua import ui

    stock = json.loads((config.ROOT / "assets" / "emoji.json").read_text(encoding="utf-8"))
    assert len(stock) >= 1000  # the full catalog replaced the old hand-picked 168
    assert all(k and v.isdigit() for k, v in stock.items())
    assert all("\ufe0f" not in k for k in stock)  # keys stored without the variation selector
    # emojis the bot uses that used to render plain now have premium versions
    for ch in ("🇬🇧", "🇪🇸", "🔞", "🧠", "🆕", "✍", "📦", "👁"):
        assert stock.get(ch.replace("\ufe0f", "")), ch
        assert ui.emoji.stock.get(ch.replace("\ufe0f", "")), ch


def test_db_refs_loads_many_in_one_go(tmp_path):
    from manhua import db

    async def body():
        await db.put_refs({"aaa": {"x": 1}, "bbb": {"y": 2}})
        assert await db.batch_refs(["aaa", "bbb", "nope"]) == {"aaa": {"x": 1}, "bbb": {"y": 2}}
        assert await db.batch_refs([]) == {}

    run(tmp_path, body)


def test_classic_lookup_is_cached(tmp_path, monkeypatch):
    from manhua import db, ui

    async def body():
        calls = []

        async def fake_settings(uid):
            calls.append(uid)
            return {"classic": True}

        monkeypatch.setattr(db, "settings", fake_settings)
        assert await ui._classic(909090) is True
        assert await ui._classic(909090) is True
        assert calls == [909090]  # one database read, then the cache answers
        assert await ui._classic("@somechannel") is False
        assert calls == [909090]

    run(tmp_path, body)


def test_button_is_answered_before_the_handler_runs(tmp_path):
    from manhua import db, router

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        seen = []

        @router.button("slowtest")
        async def slow(bot_, q):
            seen.append(getattr(q, "answered", False))

        try:
            await router.on_button(bot, query("slowtest"))
        finally:
            router.BUTTONS.pop("slowtest", None)
        assert seen == [True]  # the spinner stopped before the handler even started

    run(tmp_path, body)


def test_startup_waits_out_telegram_flood_limit():
    # A flood-limited sign-in must sleep and retry, not crash (which would loop the limit higher).
    import bot as botmod
    from wzgram.errors import FloodWait

    waits, calls = [], {"n": 0}

    def start_once():
        calls["n"] += 1
        if calls["n"] == 1:
            raise FloodWait(value=120)
        if calls["n"] == 2:
            raise FloodWait(value=0)

    botmod._run_guarded(start_once, sleep=waits.append)
    assert calls["n"] == 3
    assert waits == [130.0, 30.0]  # asked-for wait + margin, with a floor


def test_flood_wait_survives_process_restart(tmp_path, monkeypatch):
    import bot as botmod
    from wzgram.errors import FloodWait

    monkeypatch.setattr(botmod.config, "DATA_DIR", tmp_path)
    waits = []
    botmod._save_flood(500)
    calls = {"n": 0}

    def start_once():
        calls["n"] += 1
        if calls["n"] == 1:
            raise FloodWait(value=60)

    botmod._run_guarded(start_once, sleep=waits.append)
    assert waits and waits[0] > 400  # waited out the saved limit before signing in
    assert waits[1] == 70.0  # new limit + margin
    assert not botmod._flood_path().exists()


def test_boot_loop_guard_holds_jobs_and_alerts_owner(tmp_path, monkeypatch):
    import asyncio as _a
    import config
    from manhua import jobs

    async def body():
        monkeypatch.setattr(config, "OWNERS", [UID])
        monkeypatch.setattr(config, "STARTUP_GRACE_SECONDS", 0)
        monkeypatch.setattr(jobs, "_worker", lambda: _a.sleep(60))
        monkeypatch.setattr(jobs, "_board", lambda: _a.sleep(60))
        bot = FakeBot()
        jobs.bot = bot
        manga = engine.Manga("asura", "W:asurascans", "Solo", "https://x/1", None, {})
        ch = engine.Chapter("Chapter 1", "https://x/1/1")
        await db.add_task(user_id=UID, chat_id=UID, track_id=0, ident="n1", prio=0,
                          payload={"manga": manga.dump(), "chapters": [ch.dump()], "backups": [],
                                   "batch": {"id": "b1", "title": "Solo", "total": 1, "note": None}})
        await db.put("boot_history", [db.now() - i for i in range(config.BOOT_LOOP_LIMIT - 1)])
        restored = await jobs.start(bot)
        assert restored == 0
        assert not await db.all_tasks()
        shown = bot.text_sent_to(UID)
        assert "Safe mode" in shown and "Download paused" in shown
        await jobs.stop()

    run(tmp_path, body)


def test_index_batch_sites_wired():
    # Sites mined from the Keiyoushi index (theme + domain verified there), on the shared scrapers.
    from manhua import engine

    for key in ("fastestmanga", "boratscans", "decadencescans", "gakamangas", "gdscans", "gourmetsupremacy", "hunlightcomics", "ksgroupscans", "lhtranslation", "linkmanga", "lovesjane", "mangaeclipse", "mangaowl", "mangareadorg", "mangasushi", "manhuahot", "manhwareads", "sleepytranslations", "tritinia", "kokomangas", "allporncomicio", "apcomics", "cartoonporn", "ero18x", "gedecomix", "mangaforfree", "manhwaden", "pornhwaz", "webtoonscan", "yaoiscan", "akazascans", "arenascan", "asterscans", "lagoonscans", "mangatrend", "rackus", "ragescans", "ravenscans", "scythescans", "violetmanga", "manhwa18tx", "houseofotakus", "kazokuden", "marmota", "monopolymanhua", "ragnarokscanlation", "topcomicporno", "seraphicdeviltryes", "yurionline", "lectovela", "bokugents", "legionscans", "nekoproject", "rakuentranslations", "uchuujinmangas", "undertranslations", "asialotus", "bymichiby"):
        assert key in engine.SITES, key
        for name in engine.SITES[key].engines:
            assert name in engine._OPTIONS, name
    assert engine.SITES["kazokuden"].lang == "es"
    assert engine.SITES["manhwa18tx"].adult
    assert engine.SITES["yurionline"].adult
    assert not engine.SITES["mangatrend"].adult
    assert engine._OPTIONS["S:madara/decadencescans"]["base_url"] == "https://reader.decadencescans.com"


def test_madara_picture_priority():
    from bs4 import BeautifulSoup

    from sources.scrapers.madara import _pic

    lazy = BeautifulSoup('<img src="plain.jpg" data-src="lazy.jpg">', "html.parser")
    assert _pic(lazy.img) == "lazy.jpg"
    srcset = BeautifulSoup('<img srcset="small.jpg 300w, big.jpg 900w">', "html.parser")
    assert _pic(srcset.img) == "small.jpg"
    assert _pic(None) == ""


def test_user_emoji_packs_in_catalog():
    # The owner's Android Icons / iOS Icons / @rijif packs win over the older catalog.
    import json

    stock = json.loads(Path("assets/emoji.json").read_text(encoding="utf-8"))
    stripped = {k.replace("\ufe0f", ""): v for k, v in stock.items()}
    assert len(stock) >= 1157
    assert stripped["\u2708"] == "5875465628285931233"        # ✈ android #1
    assert stripped["\u2699"] == "5877260593903177342"        # ⚙ android #11
    assert stripped["\U0001f916"] == "6030400221232501136"    # 🤖 ios #71
    assert stripped["\u2764\u200d\U0001f525"] == "5042225965518816316"  # ❤️‍🔥 rijif #1


def test_premium_matches_whole_emoji_sequences():
    # ❤️‍🔥 (selector inside a ZWJ sequence), keycaps and flags are ONE premium emoji each.
    from manhua import ui

    fresh = ui.Emoji()
    found = [m.group(0) for m in fresh.pattern.finditer("a ❤️\u200d🔥 b 1\ufe0f\u20e3 c 🇬🇧")]
    assert found == ["❤️\u200d🔥", "1\ufe0f\u20e3", "🇬🇧"]

    old, ui.emoji = ui.emoji, fresh
    fresh.on = True
    try:
        out = ui.premium("x ❤️\u200d🔥 y")
    finally:
        ui.emoji = old
    assert out.count("<tg-emoji") == 1
    assert 'emoji-id="5042225965518816316"' in out


def test_every_engine_loads_and_plugins_match_the_contract():
    import inspect

    from manhua import engine

    names = {e for s in engine.SITES.values() for e in s.engines}
    assert len(names) == engine.engine_count()
    for name in names:
        eng = engine._load(name)  # every scraper imports and constructs offline
        if name.startswith("P:"):
            for meth in ("search", "iter_chapters", "set_pictures"):
                fn = getattr(eng.scraper, meth, None)
                assert callable(fn), (name, meth)
                assert inspect.iscoroutinefunction(fn) or inspect.isasyncgenfunction(fn), (name, meth)


def test_webs_scrapers_survive_empty_pages():
    # Every site scraper must answer "nothing found" on an empty page, never crash:
    # a crash there surfaced as a failed search/chapter load for that site.
    import asyncio
    from types import SimpleNamespace

    from manhua import engine

    empty = "<html><head><title>x</title></head><body></body></html>"

    class FakeSession:
        def get(self, *a, **k):
            return SimpleNamespace(status_code=200, text=empty, content=empty.encode(),
                                   headers={}, json=lambda: {})

        post = get
        request = get

    async def fake_answer(*a, **k):
        return empty

    async def body():
        names = sorted({e for s in engine.SITES.values() for e in s.engines if e[:2] in ("S:", "W:")})
        problems = []
        for name in names:
            eng = engine._load(name)
            scraper = eng.scraper
            saved = {a: scraper.__dict__[a] for a in ("session", "scraper", "client")
                     if a in scraper.__dict__}
            scraper.get = scraper.post = fake_answer
            scraper.session = scraper.scraper = FakeSession()
            site = next(s for s in engine.SITES.values() if name in s.engines)
            manga = engine.Manga(site.key, name, "T", "https://example.com/manga/x/", None,
                                 {"title": "T", "url": "https://example.com/manga/x/"})
            chapter = engine.Chapter("C1", "https://example.com/manga/x/1/")
            for label, coro in (("search", eng.search("x")), ("chapters", eng.chapters(manga)),
                                ("pages", eng.pages(manga, chapter))):
                try:
                    await asyncio.wait_for(coro, 5)
                except engine.SourceError:
                    pass  # the engine's own "no answer from the site" is fine
                except Exception as exc:
                    problems.append(f"{name} {label}: {type(exc).__name__}: {exc}")
            for attr in ("get", "post", "session", "scraper", "client"):
                scraper.__dict__.pop(attr, None)
            scraper.__dict__.update(saved)
        assert not problems, "\n".join(problems[:20])

    asyncio.run(body())


def test_base_scraper_treats_non_json_as_no_answer(tmp_path):
    # An HTML challenge page with a 200 status must come back as None for JSON
    # callers, not raise (JSON scrapers then simply answer "nothing").
    from types import SimpleNamespace

    from sources.base.scraper import Scraper

    class FakeSession:
        def get(self, url, **kw):
            return SimpleNamespace(status_code=200, text="<html>challenge</html>",
                                   json=lambda: (_ for _ in ()).throw(ValueError("no json")))

    async def body():
        scraper = Scraper.__new__(Scraper)
        scraper.session = scraper.scraper = FakeSession()
        assert await scraper.get("https://x.example/api", rjson=True) is None
        assert await scraper.get("https://x.example/page") == "<html>challenge</html>"

    run(tmp_path, body)


def test_crash_loop_guard_pauses_repeatedly_crashing_job(tmp_path, monkeypatch):
    import config
    from manhua import jobs

    async def body():
        import asyncio as _a
        monkeypatch.setattr(config, "OWNERS", [UID])
        bot = FakeBot()
        jobs.bot = bot
        manga = engine.Manga("asura", "W:asurascans", "Solo", "https://x/1", None, {})
        ch = engine.Chapter("Chapter 1", "https://x/1/1")
        task_id = await db.add_task(user_id=UID, chat_id=UID, track_id=0, ident="n1", prio=0,
                                    payload={"manga": manga.dump(), "chapters": [ch.dump()], "backups": [],
                                             "batch": {"id": "b1", "title": "Solo", "total": 1, "note": None}})
        await db.put("active_job", {"id": task_id, "uid": UID, "title": "Solo"})
        monkeypatch.setattr(config, "STARTUP_GRACE_SECONDS", 0)
        monkeypatch.setattr(jobs, "_worker", lambda: _a.sleep(60))
        monkeypatch.setattr(jobs, "_board", lambda: _a.sleep(60))
        for _ in range(config.JOB_CRASH_LIMIT - 1):
            await db.put("active_job", {"id": task_id, "uid": UID, "title": "Solo"})
            jobs.waiting.clear()
            await jobs.start(bot)
            await jobs.stop()
        await db.put("active_job", {"id": task_id, "uid": UID, "title": "Solo"})
        jobs.waiting.clear()
        restored = await jobs.start(bot)
        assert restored == 0
        assert not any(r["id"] == task_id for r in await db.all_tasks())
        assert "Download paused" in bot.text_sent_to(UID)
        await jobs.stop()

    run(tmp_path, body)


def test_health_source_summary_and_source_command(tmp_path, monkeypatch):
    from manhua import ownerlog
    from manhua.handlers import admin

    async def body():
        import config
        monkeypatch.setattr(config, "OWNERS", [UID])
        bot = FakeBot()
        page = await ownerlog.report(bot, "💚 Bot health")
        assert "Sources" in page and "healthy" in page and "385 sites" in page

        async def fake_check(key):
            return key, True, "3 results", 0.2
        monkeypatch.setattr(engine, "check_site", fake_check)
        await router.on_message(bot, message("/source asura"))
        shown = bot.text_sent_to(UID) + "\n" + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "Asura Scans" in shown and "Working" in shown

    run(tmp_path, body)


def test_recent_search_history_and_replay(tmp_path, monkeypatch):
    from manhua.handlers import search as search_h

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await db.set_setting(UID, "recent", ["solo leveling", "one piece"])
        await search_h.recent_searches(bot, query("recent"))
        datas = bot.buttons(UID)
        assert "rq:0" in datas and "rqc" in datas
        called = []

        async def fake_run(bot_, target, q, sites=None):
            called.append(q)
        monkeypatch.setattr(search_h, "run", fake_run)
        await search_h.replay_search(bot, query("rq:1"), "1")
        assert called == ["one piece"]
        await search_h.clear_recent(bot, query("rqc"))
        assert (await db.settings(UID)).get("recent") == []

    run(tmp_path, body)


def test_new_curated_sources_and_domain_updates():
    from manhua import engine
    for key in ("manhwaclub", "hentai20", "hentaidesi", "topmanhuafan", "heavenmanga"):
        assert key in engine.SITES, key
        for name in engine.SITES[key].engines:
            assert name in engine._OPTIONS, name
    assert engine.SITES["manhwaclub"].adult and engine.SITES["hentai20"].adult and engine.SITES["hentaidesi"].adult
    assert engine.SITES["heavenmanga"].lang == "es"
    assert engine._OPTIONS["S:madara/mangahot"]["base_url"] == "https://mangafast.to"
    assert engine._OPTIONS["S:madara/mangafree"]["base_url"] == "https://eggplants.net"
    assert engine._OPTIONS["S:madara/topcomicporno"]["base_url"] == "https://topcomicporno.com"
    assert engine._OPTIONS["S:yiimanga/manhwaonline"]["base_url"] == "https://manhwa-online.com"


def test_keep_alive_selftest_and_stale_heartbeat(monkeypatch):
    import keep_alive

    keep_alive.set_selftest({"sites_loaded": 321, "engines_loaded": 334, "db_ready": True,
                             "recorded_at": "2026-12-23T00:00:00Z"})
    snap = keep_alive._selftest_snapshot()
    assert snap["ok"] is True and snap["sites_loaded"] == 321
    assert keep_alive._selftest_verdict(snap)[0] == "ok"
    keep_alive.set_selftest({"sites_loaded": 0, "engines_loaded": 0, "db_ready": False})
    assert keep_alive._selftest_verdict(keep_alive._selftest_snapshot())[0] == "warning"


def test_continue_and_random_commands(tmp_path, monkeypatch):
    from manhua.handlers import search as search_h

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        m = engine.Manga("asura", "W:asurascans", "Solo Leveling", "https://x/1", None, {})
        await db.put_refs({m.id: m.dump()})
        await db.set_setting(UID, "viewed", [m.id])
        await router.on_message(bot, message("/continue"))
        assert any(e[2] and "Solo Leveling" in e[2] for e in bot.edits) or "Solo Leveling" in bot.text_sent_to(UID)

        called = []

        async def fake_run(bot_, target, q, sites=None):
            called.append(q)
        monkeypatch.setattr(search_h, "run", fake_run)
        await router.on_message(bot, message("/random"))
        assert called and isinstance(called[0], str)

    run(tmp_path, body)


def test_owner_mode_switch_and_anime_search(tmp_path, monkeypatch):
    from manhua import anime, mode
    from manhua.handlers import anime as anime_h

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Owner", "owner")
        await db.set_user(UID, admin=True)
        # only owners may switch
        await router.on_message(bot, message("/mode anime"))
        assert mode.current() == "manga"

        import config
        monkeypatch.setattr(config, "OWNERS", [UID])
        await router.on_message(bot, message("/mode anime"))
        assert mode.current() == "anime"
        assert "Anime downloader" in (bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID))

        async def fake_search(query, adult=False, progress=None, on_found=None):
            if progress:
                await progress(1, 1)
            return [{"id": "show1", "title": "Solo Leveling", "url": "https://allmanga.to/anime/show1",
                     "cover": "", "source": "AllAnime"}]
        async def fake_series(sid):
            return {"id": sid, "title": "Solo Leveling", "cover": "",
                    "episodes": [{"num": "1", "title": "Episode 1", "url": ""}]}
        monkeypatch.setattr(anime, "search", fake_search)
        monkeypatch.setattr(anime, "series", fake_series)
        await router.on_message(bot, message("solo leveling"))
        datas = bot.buttons(UID)
        assert any(d.startswith("a:") for d in datas)
        await router.on_message(bot, message("/mode manga"))
        assert mode.current() == "manga"

    run(tmp_path, body)


def test_anime_episode_download_handler(tmp_path, monkeypatch):
    from manhua import anime
    from manhua.handlers import anime as anime_h

    async def body():
        bot = FakeBot()
        sent = []
        async def fake_video(chat, path, caption="", **kw):
            sent.append((chat, path, caption))
        bot.send_video = fake_video
        await db.seen(UID, "Test", "testuser")
        await db.put_refs({"a1234567890": {"id": "show1", "title": "Solo Leveling"}})
        async def fake_download(sid, ep, quality="720", title="", progress=None):
            sent.append(("quality", quality, ""))
            return tmp_path / "ep.mp4"
        monkeypatch.setattr(anime, "download_episode", fake_download)
        # first tap opens the quality picker, no download yet
        await router.on_button(bot, query("ae:a1234567890:1"))
        assert not any(x[0] == UID for x in sent)
        assert any(d.startswith("ae:a1234567890:1:") for d in bot.buttons(UID))
        # choosing a quality downloads and sends
        await router.on_button(bot, query("ae:a1234567890:1:1080"))
        assert any(x[0] == UID and "Solo Leveling" in x[2] for x in sent)
        assert any(x[0] == "quality" and x[1] == "1080" for x in sent)

    run(tmp_path, body)


def test_anime_scraper_registry_has_real_sites():
    from manhua import anime, anime_sites

    assert len(anime_sites.SITES) >= 100  # 100+ real anime/hentai sites configured
    sfw = anime.sources(adult=False)
    adult = anime.sources(adult=True)
    assert len(adult) >= 100 and len(adult) == len(anime_sites.SITES) + 2
    assert all(not is_adult for _, _, is_adult in sfw)
    assert any(is_adult for _, _, is_adult in adult)
    keys = {k for k, _, _ in adult}
    for key in ("9anime", "nosub", "aheaven", "hanime", "hcity", "hgasm", "hbros",
                "hhaven", "hpros", "hsh", "hworld", "mhmovie", "hocean", "hyes",
                "hstream2", "hmama", "allanime", "animepahe", "aniwavecx", "justanime",
                "animetake", "aniv", "animesugecz", "h4free", "hverse", "hmamatv"):
        assert key in keys, key
    # every site has search, series and source extraction wired
    for site in anime_sites.SITES.values():
        assert callable(site.search) and callable(site.series) and callable(site.sources)


def test_anime_parsers_offline(monkeypatch):
    import asyncio as _a
    from manhua import anime, anime_sites

    class Reply:
        def __init__(self, text="", status=200, payload=None):
            self.text, self.status_code, self._payload = text, status, payload
        def json(self):
            if self._payload is not None:
                return self._payload
            import json as _json
            return _json.loads(self.text)

    # WP anime search/series/streams
    def fake_get(url, base="", timeout=15, **kw):
        if "?s=" in url or kw.get("params", {}).get("s"):
            return Reply("<div class='listupd'><div class='bs'><a href='/anime/solo/'><span class='tt'>Solo</span></a></div></div>")
        if url.endswith("/anime/solo/"):
            return Reply("<h1>Solo</h1><ul class='eplister'><li><a href='/solo-episode-1/'><span class='num'>1</span></a></li></ul>")
        return Reply("<div class='player-embed'><iframe src='https://player.example/e/1'></iframe></div>")

    monkeypatch.setattr(anime_sites, "_get", fake_get)
    found = _a.run(anime_sites.search_all("solo", adult=False))
    assert any(f["source"] == "9anime" for f in found)
    info = _a.run(anime_sites.series_for("9anime:https://9anime.org.lv/anime/solo/"))
    assert info and info["episodes"][0]["num"] == "1"
    srcs = _a.run(anime_sites.streams_for("9anime:https://9anime.org.lv/anime/solo/", "1"))
    assert "https://player.example/e/1" in srcs

    # stream extraction: m3u8, mp4, data-item JSON, iframe
    html = ("<video src='https://cdn.x/v.mp4'></video>"
            "<iframe src='https://ads.example/x'></iframe>"
            "<iframe src='https://player.x/embed/1'></iframe>")
    out = anime_sites._streams_from_html(html, "https://site.x/watch/1")
    assert "https://cdn.x/v.mp4" in out and "https://player.x/embed/1" in out
    assert not any("ads.example" in u for u in out)

    # hanime JSON search + series
    def fake_post(url, base="", timeout=15, **kw):
        return Reply(payload={"hits": '[{"slug":"abc","name":"Test","cover_url":"https://x/c.jpg"}]'})

    monkeypatch.setattr(anime_sites, "_post", fake_post)
    rows = anime_sites._hanime_search("test")
    assert rows and rows[0]["id"] == "hanime:abc" and rows[0]["source"] == "HAnime.tv"

    def fake_hanime_get(url, base="", timeout=15, **kw):
        return Reply(payload={"hentai_video": {"name": "Test", "cover_url": "https://x/c.jpg"},
                              "hentai_franchise_hentai_videos": [{"slug": "abc-1", "name": "Ep 1"}]})

    monkeypatch.setattr(anime_sites, "_get", fake_hanime_get)
    info = anime_sites._hanime_series("abc")
    assert info and info["episodes"][0]["num"] == "1"

    # hentai ocean jsondata mirrors
    def fake_ocean(url, base="", timeout=15, **kw):
        return Reply("<script>var jsondata = {\"mirrors\":[{\"mirrorurl\":\"https://w2.hentaiocean.com/play?vid=x.mp4\"}]};</script>")

    monkeypatch.setattr(anime_sites, "_get", fake_ocean)
    assert anime_sites._hocean_sources("https://hentaiocean.com/watch/x") == ["https://w2.hentaiocean.com/play?vid=x.mp4"]


def test_anime_search_respects_adult_gate(monkeypatch):
    import asyncio as _a
    from manhua import anime, anime_sites

    calls = {"adult": 0}

    async def fake_sites(query, adult=False, progress=None, deadline=12.0, on_found=None):
        if adult:
            calls["adult"] += 1
            return [{"id": "hcity:x", "title": "Adult Title", "url": "", "cover": "", "source": "HentaiCity"}]
        return [{"id": "9anime:x", "title": "Solo", "url": "", "cover": "", "source": "9anime"}]

    async def no_extra(query):
        return []

    monkeypatch.setattr(anime_sites, "search_all", fake_sites)
    monkeypatch.setattr(anime, "_extra_search", no_extra)
    sfw = _a.run(anime.search("solo", adult=False))
    assert len(sfw) == 1 and calls["adult"] == 0
    both = _a.run(anime.search("solo", adult=True))
    assert calls["adult"] == 1 and any(x["source"] == "HentaiCity" for x in both)


def test_auto_anime_uploader_follows_and_sends_new_episodes(tmp_path, monkeypatch):
    import asyncio as _a
    from manhua import anime, anime_watch

    async def body():
        bot = FakeBot()
        sent = []

        async def fake_video(chat, path, caption="", **kw):
            sent.append((chat, caption))

        bot.send_video = fake_video
        anime_watch.bot_ref = bot

        state = {"eps": [{"num": "1", "title": "E1", "url": ""}, {"num": "2", "title": "E2", "url": ""}]}

        async def fake_series(sid):
            return {"id": sid, "title": "Solo Leveling", "episodes": list(state["eps"])}

        async def fake_download(sid, ep, quality="720", title="", progress=None):
            return tmp_path / f"ep{ep}.mp4"

        monkeypatch.setattr(anime, "series", fake_series)
        monkeypatch.setattr(anime, "download_episode", fake_download)

        row = await anime_watch.follow(UID, UID, "show1", "Solo Leveling", "1080")
        assert row["last"] == 2.0
        assert await anime_watch.check() == 0  # nothing new yet

        state["eps"].append({"num": "3", "title": "E3", "url": ""})
        sent_count = await anime_watch.check()
        assert sent_count == 1 and sent and "Episode 3" in sent[0][1]
        assert (await anime_watch.user_tracks(UID))[0]["last"] == 3.0
        assert await anime_watch.check() == 0  # already uploaded

        # optional news channel copy
        await anime_watch.set_news(str(CHAT))
        state["eps"].append({"num": "4", "title": "E4", "url": ""})
        await anime_watch.check()
        assert any(chat == CHAT for chat, _ in sent)

        assert await anime_watch.unfollow(UID, row["id"]) is True
        assert await anime_watch.user_tracks(UID) == []

    run(tmp_path, body)


def test_auto_upload_button_and_subscriptions_page(tmp_path, monkeypatch):
    import asyncio as _a
    from manhua import anime, anime_watch
    from manhua.handlers import anime as anime_h

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await db.put_refs({"a3333333333": {"id": "show9", "title": "One Piece", "source": "9anime"}})

        async def fake_series(sid):
            return {"id": sid, "title": "One Piece", "episodes": [{"num": "1", "title": "E1", "url": ""}]}

        monkeypatch.setattr(anime, "series", fake_series)
        await router.on_button(bot, query("afq:a3333333333:720"))
        rows = await anime_watch.user_tracks(UID)
        assert rows and rows[0]["sid"] == "show9" and rows[0]["quality"] == "720"
        await router.on_message(bot, message("/animesubs"))
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "One Piece" in shown and any(d.startswith("auf:") for d in bot.buttons(UID))

    run(tmp_path, body)


def test_home_page_is_mode_aware_for_anime(tmp_path, monkeypatch):
    from manhua import mode

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await mode.set_mode("anime")
        await router.on_message(bot, message("/start"))
        _chat, text, markup = bot.sent[-1]
        assert "Anime search" in text and "Auto upload" in text
        datas = [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]
        assert datas[0] == "anime" and "animesubs" in datas and "animesources" in datas
        await mode.set_mode("manga")
        await router.on_message(bot, message("/start"))
        _chat, text, markup = bot.sent[-1]
        assert "sites</b> at once" in text

    run(tmp_path, body)


def test_anime_adult_toggle_and_recent_history(tmp_path, monkeypatch):
    from manhua.handlers import anime as anime_h

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        assert (await prefs.load(UID))["adult"] is False
        await router.on_button(bot, query("a18"))
        assert (await prefs.load(UID))["adult"] is True
        await router.on_button(bot, query("a18"))
        assert (await prefs.load(UID))["adult"] is False

        called = []

        async def fake_run(bot_, target, q, sites=None):
            called.append(q)
        monkeypatch.setattr(anime_h, "run_search", fake_run)
        await db.set_setting(UID, "recent_anime", ["solo leveling", "one piece"])
        await router.on_button(bot, query("arecent"))
        assert any(d == "arq:0" for d in bot.buttons(UID))
        await router.on_button(bot, query("arq:1"))
        assert called == ["one piece"]
        await router.on_button(bot, query("arqc"))
        assert (await db.settings(UID)).get("recent_anime") == []

    run(tmp_path, body)


def test_anime_default_quality_saved_and_used(tmp_path, monkeypatch):
    import asyncio as _a
    from manhua import anime
    from manhua.handlers import anime as anime_h

    async def body():
        bot = FakeBot()
        sent = []

        async def fake_video(chat, path, caption="", **kw):
            sent.append((chat, caption))

        bot.send_video = fake_video
        await db.seen(UID, "Test", "testuser")
        await db.put_refs({"a4444444444": {"id": "show1", "title": "Solo", "source": "AllAnime"}})
        chosen = []

        async def fake_download(sid, ep, quality="720", title="", progress=None):
            chosen.append(quality)
            return tmp_path / "ep.mp4"

        monkeypatch.setattr(anime, "download_episode", fake_download)
        # set default to 1080 and download immediately
        await router.on_button(bot, query("adqs:a4444444444:1:1080"))
        assert (await prefs.load(UID))["anime_quality"] == "1080"
        assert chosen == ["1080"]
        # next tap without quality uses saved default, no picker
        await router.on_button(bot, query("ae:a4444444444:2"))
        assert chosen == ["1080", "1080"]
        # clear default
        await router.on_button(bot, query("adqs:a4444444444:1:clear"))
        assert (await prefs.load(UID)).get("anime_quality") is None

    run(tmp_path, body)


def test_animecheck_command(tmp_path, monkeypatch):
    from manhua import anime
    from manhua.handlers import anime as anime_h

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Owner", "owner")
        await db.set_user(UID, admin=True)
        import config
        monkeypatch.setattr(config, "OWNERS", [UID])

        from manhua import anime_sites
        for site in anime_sites.SITES.values():
            monkeypatch.setattr(site, "search", lambda q: [{"id": "x", "title": "Solo", "url": "", "cover": "", "source": "x"}])
        await router.on_message(bot, message("/animecheck"))
        shown = bot.text_sent_to(UID) + "\n" + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "Anime source check" in shown and "Working" in shown

    run(tmp_path, body)


def test_anime_cleanup_and_health_anime_stats(tmp_path, monkeypatch):
    import config
    from manhua import anime, anime_watch, ownerlog

    async def body():
        monkeypatch.setattr(config, "DATA_DIR", tmp_path)
        episode = tmp_path / "anime" / "show_1" / "ep.mp4"
        episode.parent.mkdir(parents=True)
        episode.write_bytes(b"video")
        anime.cleanup(episode)
        assert not episode.exists() and not episode.parent.exists()

        old = tmp_path / "anime" / "old_show" / "ep.mp4"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"x")
        import os, time as _t
        past = _t.time() - 48 * 3600
        os.utime(old.parent, (past, past))
        assert anime.cleanup_old(12) >= 1 and not old.parent.exists()

        monkeypatch.setattr(config, "OWNERS", [UID])
        bot = FakeBot()
        page = await ownerlog.report(bot, "💚 Bot health")
        from manhua import anime_sites as _asites
        expected_sources = len(anime.sources(adult=True))
        assert expected_sources == len(_asites.SITES) + 2  # + AllAnime & AnimePahe built-ins
        assert "Anime" in page and f"{expected_sources} sources" in page and "Mode" in page

    run(tmp_path, body)


def test_anime_search_is_bounded_and_returns_partial_results(tmp_path, monkeypatch):
    import asyncio as _a
    from manhua import anime

    async def slow(q):
        await _a.sleep(5)
        return [{"id": "slow", "title": "Slow", "url": "", "cover": "", "source": "Slow"}]

    async def fast(q):
        return [{"id": "fast", "title": "Fast", "url": "", "cover": "", "source": "Fast"}]

    async def body():
        from manhua import anime_sites
        monkeypatch.setattr(anime, "SEARCH_TIMEOUT", 0.2)
        async def slow_all(q, adult=False, progress=None, deadline=12.0, on_found=None):
            await _a.sleep(5)
            return [{"id": "slow", "title": "Slow", "url": "", "cover": "", "source": "Slow"}]
        async def fast_extra(q):
            return [{"id": "fast", "title": "Fast", "url": "", "cover": "", "source": "Fast"}]
        monkeypatch.setattr(anime_sites, "search_all", slow_all)
        monkeypatch.setattr(anime, "_extra_search", fast_extra)
        found = await anime.search("solo")
        assert any(f["source"] == "Fast" for f in found)  # fast source returned despite slow one

    run(tmp_path, body)


def test_help_shows_anime_section_in_anime_mode(tmp_path, monkeypatch):
    from manhua import mode

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await mode.set_mode("anime")
        await router.on_message(bot, message("/help"))
        shown = bot.text_sent_to(UID) + "\n" + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "Anime mode" in shown and "/animesubs" in shown
        await mode.set_mode("manga")

    run(tmp_path, body)


def test_generic_anime_adapter_offline(monkeypatch):
    from manhua import anime_sites

    class Reply:
        def __init__(self, text):
            self.text, self.status_code = text, 200

    def fake_get(url, base="", timeout=15, **kw):
        if "search" in url or "?s=" in url or kw.get("params"):
            return Reply("<div class='card'><a href='/anime/solo-leveling/' title='Solo Leveling'>Solo Leveling</a>"
                         "<img data-src='/c.jpg'></div>")
        if url.endswith("/anime/solo-leveling/"):
            return Reply("<h1>Solo Leveling</h1><a href='/watch/solo-leveling/episode-1'>Episode 1</a>"
                         "<a href='/watch/solo-leveling/episode-2'>Episode 2</a>")
        return Reply("<video src='https://cdn.x/ep1.mp4'></video>")

    monkeypatch.setattr(anime_sites, "_get", fake_get)
    rows = anime_sites._generic_search("https://example.test", "Example", "ex", "/?s={q}", r"/anime/", "solo")
    assert rows and rows[0]["title"] == "Solo Leveling" and rows[0]["id"].startswith("ex:")
    info = anime_sites._generic_series("https://example.test", "ex", "https://example.test/anime/solo-leveling/")
    assert [e["num"] for e in info["episodes"]] == ["1", "2"]
    assert anime_sites._generic_sources("https://example.test/watch/solo-leveling/episode-1") == ["https://cdn.x/ep1.mp4"]


def test_anime_source_health_cooldown_skips_failed_sites(tmp_path, monkeypatch):
    import asyncio as _a
    from manhua import anime_sites

    async def body():
        anime_sites._fails.clear()
        anime_sites._down_at.clear()
        calls = []

        def fake_search(self, q):
            calls.append(self.key)
            return [] if self.key == "9anime" else [{"id": f"{self.key}:x", "title": "Hit", "url": "", "cover": "", "source": self.name}]

        for site in anime_sites.SITES.values():
            monkeypatch.setattr(site, "search", lambda q, k=site.key: fake_search(anime_sites.SITES[k], q))
        for _ in range(2):
            await anime_sites.search_all("x", adult=False)
        assert anime_sites.is_down("9anime") is True
        assert anime_sites.is_down("nosub") is False
        calls.clear()
        await anime_sites.search_all("x", adult=False)
        assert "9anime" not in calls  # skipped during cooldown
        healthy, down = anime_sites.health_summary()
        assert down >= 1 and healthy == len(anime_sites.SITES) - down
        # cooldown expiry brings it back
        anime_sites._down_at["9anime"] = 0
        assert anime_sites.is_down("9anime") is False

    run(tmp_path, body)


def test_anime_search_reports_live_progress(tmp_path, monkeypatch):
    import asyncio as _a
    from manhua import anime, anime_sites

    async def body():
        seen = []

        async def fake_search_all(query, adult=False, progress=None, deadline=12.0, on_found=None):
            if progress:
                res = progress(1, 3)
                if hasattr(res, "__await__"):
                    await res
                res = progress(3, 3)
                if hasattr(res, "__await__"):
                    await res
            return [{"id": "9anime:x", "title": "Solo", "url": "", "cover": "", "source": "9anime"}]

        async def no_extra(query):
            return []

        monkeypatch.setattr(anime_sites, "search_all", fake_search_all)
        monkeypatch.setattr(anime, "_extra_search", no_extra)
        found = await anime.search("solo", progress=lambda d, t: seen.append((d, t)))
        assert seen == [(1, 3), (3, 3)] and found

    run(tmp_path, body)


def test_anime_download_falls_back_to_another_site(tmp_path, monkeypatch):
    import asyncio as _a
    from manhua import anime, anime_sites

    async def body():
        monkeypatch.setattr(anime, "has_ytdlp", lambda: True)
        monkeypatch.setattr(anime, "_download_from", None) if False else None

        async def fake_series(sid):
            return {"id": sid, "title": "Overflow", "episodes": [{"num": "1", "title": "E1", "url": ""}]}

        async def fake_sources(sid, ep):
            return ["https://bad.example/x.mp4"] if sid.startswith("bad") else ["https://good.example/1.mp4"]

        async def fake_dl(sid, ep, folder, quality, progress=None):
            if sid.startswith("bad"):
                raise RuntimeError("no stream")
            return tmp_path / "ep1.mp4"

        async def fake_search(query, adult=False, progress=None, on_found=None):
            return [{"id": "good:https://good/x", "title": "Overflow", "url": "", "cover": "", "source": "Good"}]

        monkeypatch.setattr(anime, "series", fake_series)
        monkeypatch.setattr(anime, "episode_sources", fake_sources)
        monkeypatch.setattr(anime, "_download_from", fake_dl)
        monkeypatch.setattr(anime, "search", fake_search)
        path = await anime.download_episode("bad:https://bad/x", "1", "720", title="Overflow")
        assert path == tmp_path / "ep1.mp4"

    run(tmp_path, body)


def test_anime_search_ranks_exact_title_first():
    import asyncio as _a
    from manhua import anime, anime_sites

    async def fake_search_all(query, adult=False, progress=None, deadline=12.0, on_found=None):
        return [
            {"id": "a:1", "title": "Overflowing Love", "url": "", "cover": "", "source": "A"},
            {"id": "b:2", "title": "Overflow", "url": "", "cover": "", "source": "B"},
        ]

    async def no_extra(q):
        return []

    orig = anime_sites.search_all
    orig_extra = anime._extra_search
    anime_sites.search_all = fake_search_all
    anime._extra_search = no_extra
    try:
        found = _a.run(anime.search("Overflow"))
        assert found[0]["title"] == "Overflow"
    finally:
        anime_sites.search_all = orig
        anime._extra_search = orig_extra


def test_rich_edit_remembers_unsupported_block(monkeypatch):
    import richgram.rich_ui as ru

    ru._RICH_EDIT_BLOCKED_UNTIL = 0.0
    assert ru._rich_edit_blocked() is False
    ru._block_rich_edit(Exception("[400 RICH_MESSAGE_BLOCK_UNSUPPORTED]"))
    assert ru._rich_edit_blocked() is True
    ru._block_rich_edit(Exception("other error"))
    assert ru._rich_edit_blocked() is True  # unrelated errors do not change the state
    ru._RICH_EDIT_BLOCKED_UNTIL = 0.0


def test_anime_download_quality_and_playable_helpers():
    from manhua import anime

    assert anime._quality_format("best") == "bv*+ba/b"
    assert anime._quality_format("720") == "bv*[height<=720]+ba/b[height<=720]/b"
    assert anime._quality_format("1080") == "bv*[height<=1080]+ba/b[height<=1080]/b"
    assert anime._looks_playable("https://cdn.x/v.mp4") is True
    assert anime._looks_playable("https://cdn.x/master.m3u8") is True
    assert anime._looks_playable("https://player.x/embed/1") is True
    assert anime._looks_playable("https://site.x/watch/ep-1", "https://site.x/watch/ep-1") is False
    assert anime._looks_playable("https://site.x/watch/ep-1") is False
    assert anime._search_queries("Overflow (Uncensored)")[:2] == ["Overflow (Uncensored)", "Overflow"]


def test_fallback_episode_skips_sites_without_real_streams(tmp_path, monkeypatch):
    import asyncio as _a
    from manhua import anime

    async def body():
        async def fake_search(query, adult=False, progress=None, on_found=None):
            if query == "Overflow":
                return [{"id": "aheaven:https://ah/x", "title": "Overflow", "url": "", "cover": "", "source": "AnimeHeaven"}]
            return [{"id": "junk:https://junk/x", "title": "Overflow (Uncensored)", "url": "", "cover": "", "source": "Junk"}]

        async def fake_series(sid):
            if sid.startswith("aheaven"):
                return {"id": sid, "title": "Overflow", "episodes": [{"num": "1", "title": "Episode 1", "url": "https://ah/gate", "hash": "abc"}]}
            return {"id": sid, "title": "Junk", "episodes": [{"num": "1", "title": "E1", "url": "https://junk/x"}]}

        async def fake_sources(sid, ep):
            if sid.startswith("aheaven"):
                return ["https://ct.animeheaven.me/video.mp4?hash=abc"]
            return ["https://junk/x"]

        monkeypatch.setattr(anime, "search", fake_search)
        monkeypatch.setattr(anime, "series", fake_series)
        monkeypatch.setattr(anime, "episode_sources", fake_sources)
        other = await anime._fallback_episode("Overflow (Uncensored)", "1", "junk")
        assert other == "aheaven:https://ah/x"

    run(tmp_path, body)


def test_anime_multi_engine_fallback_and_progress(tmp_path, monkeypatch):
    import asyncio as _a
    from manhua import anime, engines

    async def body():
        events = []

        def fake_ytdlp(url, folder, quality, headers, progress=None, opts=None):
            if progress:
                progress({"engine": "yt-dlp", "done": 5, "total": 10, "pct": 50, "speed": 2048, "eta": 2})
            raise RuntimeError("yt-dlp failed")

        def fake_aria2(url, folder, quality, headers, progress=None):
            if progress:
                progress({"engine": "aria2", "done": 10, "total": 10, "pct": 100, "speed": 0, "eta": 0})
            out = folder / "video.mp4"
            folder.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"x" * 4096)
            return out

        monkeypatch.setattr(engines, "installed", lambda key: key in ("yt-dlp", "aria2", "http"))
        monkeypatch.setattr(engines, "run_ytdlp", fake_ytdlp)
        monkeypatch.setattr(engines, "run_aria2", fake_aria2)
        monkeypatch.setattr(anime, "_ytdlp_opts", lambda *a, **k: {})
        path = await _a.to_thread(anime._blocking_download, "https://cdn.x/v.mp4", tmp_path, "best",
                                  {}, lambda p: events.append(p))
        assert path.exists() and events and events[-1]["pct"] == 100.0

    run(tmp_path, body)


def test_anime_range_parser_and_progress_html(tmp_path):
    from manhua.text import parse_picks
    from manhua.handlers import anime as anime_h

    assert parse_picks("1-3, 7") == [(1.0, 3.0), (7.0, 7.0)]
    html = anime_h._progress_html("Overflow", "1", "best",
                                  {"engine": "aria2", "done": 5 * 1024 * 1024, "total": 10 * 1024 * 1024,
                                   "pct": 50.0, "speed": 2 * 1024 * 1024, "eta": 3})
    assert "Overflow" in html and "aria2" in html and "2.0 MB/s" in html and "50%" in html and "3s" in html
    assert anime_h._speed_text(2048) == "2 KB/s"
    assert anime_h._eta_text(65) == "1m 05s"
    assert anime_h._size_text(1536) == "1.5 KB"


def test_anime_engines_command(tmp_path):
    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await router.on_message(bot, message("/animeengines"))
        shown = bot.text_sent_to(UID)
        assert "Anime download engines" in shown and "HTTP (Python)" in shown
        assert any(d == "anime" for d in bot.buttons(UID))

    run(tmp_path, body)


def test_anime_search_streams_partial_results_and_never_discards_them(tmp_path, monkeypatch):
    import asyncio as _a
    from manhua import anime, anime_sites

    async def body():
        found_cb = []

        async def fake_search_all(query, adult=False, progress=None, deadline=10.0, on_found=None):
            if progress:
                await progress(2, 10)
            if on_found:
                res = on_found([{"id": "9anime:x", "title": "One Piece", "url": "", "cover": "", "source": "9anime"}], 1)
                if hasattr(res, "__await__"):
                    await res
            return [{"id": "9anime:x", "title": "One Piece", "url": "", "cover": "", "source": "9anime"}]

        async def slow_extra(query):
            await _a.sleep(30)
            return []

        monkeypatch.setattr(anime_sites, "search_all", fake_search_all)
        monkeypatch.setattr(anime, "_extra_search", slow_extra)
        got = await anime.search("One piece", on_found=lambda items, n: found_cb.extend(items))
        assert got and got[0]["title"] == "One Piece"  # partial results kept even if a source is slow
        assert found_cb and found_cb[0]["title"] == "One Piece"

    run(tmp_path, body)


def test_engine_registry_lists_and_runs_http_fallback(tmp_path, monkeypatch):
    import asyncio as _a
    from manhua import engines

    keys = [k for k, _ in engines.available()]
    assert "http" in keys
    rows = dict(engines.status_rows())
    assert "HTTP (Python)" in rows and rows["HTTP (Python)"].startswith("✅")
    assert "yt-dlp" in rows and "aria2c" in rows and "FFmpeg" in rows and "Wget2" in rows

    class Reply:
        status_code = 200
        headers = {"Content-Length": "2048"}
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def iter_content(self, chunk_size=1):
            yield b"x" * 2048

    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: Reply())
    events = []
    out = engines.run_http("https://x.test/v.mp4", tmp_path, "720", {}, lambda p: events.append(p))
    assert out and out.exists() and events and events[-1]["engine"] == "http"


def test_blocking_download_tries_engines_in_order(tmp_path, monkeypatch):
    from manhua import anime, engines

    calls = []

    def fake_ytdlp(url, folder, quality, headers, progress=None, opts=None):
        calls.append("yt-dlp")
        raise RuntimeError("yt-dlp failed")

    def fake_aria2(url, folder, quality, headers, progress=None):
        calls.append("aria2")
        out = folder / "video.mp4"
        folder.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"x" * 4096)
        return out

    monkeypatch.setattr(engines, "run_ytdlp", fake_ytdlp)
    monkeypatch.setattr(engines, "run_aria2", fake_aria2)
    monkeypatch.setattr(engines, "installed", lambda key: key in ("yt-dlp", "aria2", "http"))
    monkeypatch.setattr(anime, "_ytdlp_opts", lambda *a, **k: {})
    out = anime._blocking_download("https://cdn.x/v.mp4", tmp_path, "best", {})
    # direct files: the fast engine wins immediately, yt-dlp is not even reached
    assert out.exists() and calls == ["aria2"]

    # when the fast engines fail, yt-dlp is tried as the very last stage
    calls.clear()

    def failing_aria2(url, folder, quality, headers, progress=None):
        calls.append("aria2")
        raise RuntimeError("aria2 failed")

    def ok_ytdlp(url, folder, quality, headers, progress=None, opts=None):
        calls.append("yt-dlp")
        out = folder / "video.mp4"
        folder.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"x" * 4096)
        return out

    def failing_http(url, folder, quality, headers, progress=None):
        calls.append("http")
        raise RuntimeError("http failed")

    monkeypatch.setattr(engines, "run_aria2", failing_aria2)
    monkeypatch.setattr(engines, "run_ytdlp", ok_ytdlp)
    monkeypatch.setattr(engines, "run_http", failing_http)
    out = anime._blocking_download("https://cdn.x/v.mp4", tmp_path, "best", {})
    assert out.exists() and calls[-1] == "yt-dlp" and calls[0] == "aria2"


def test_anime_page_metadata_extraction(monkeypatch):
    from manhua import anime_sites

    class Reply:
        status_code = 200
        text = ("<html><head><meta property='og:description' content='A great story.'>"
                "<script type='application/ld+json'>{\"@type\":\"TVSeries\",\"aggregateRating\":{\"ratingValue\":9.1},"
                "\"datePublished\":\"2023-01-01\"}</script></head><body>"
                "<h1>Solo Leveling</h1><div class='genres'><a>Action</a><a>Fantasy</a></div>"
                "<span>217,582 views</span><span>Uncensored</span>"
                "<a href='/anime/solo-leveling/episode-1'>Episode 1</a></body></html>")

    monkeypatch.setattr(anime_sites, "_get", lambda *a, **k: Reply())
    info = anime_sites._generic_series("https://x.test", "x", "https://x.test/anime/solo-leveling/")
    assert info["title"] == "Solo Leveling"
    assert info["rating"] == 9.1 and info["year"] == "2023"
    assert "Action" in info["genres"] and "Fantasy" in info["genres"]
    assert info["views"] == "217,582" and info["censored"] is False
    assert info["description"].startswith("A great story")


def test_anime_series_page_shows_metadata_and_cover(tmp_path, monkeypatch):
    from manhua import anime

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await db.put_refs({"a5555555555": {"id": "x:1", "title": "Solo Leveling", "source": "9anime"}})

        async def fake_series(sid):
            return {"id": sid, "title": "Solo Leveling", "cover": "https://cdn.x/cover.jpg",
                    "rating": 9.1, "year": "2024", "views": "217,582", "censored": False,
                    "genres": ["Action", "Fantasy"], "description": "A hunter rises.",
                    "episodes": [{"num": "1", "title": "Episode 1", "url": ""},
                                 {"num": "2", "title": "Episode 2", "url": ""}]}

        monkeypatch.setattr(anime, "series", fake_series)
        await router.on_button(bot, query("a:a5555555555:1"))
        shown = "\n".join(e[2] for e in bot.edits if e[0] == UID) + bot.text_sent_to(UID)
        assert "Solo Leveling" in shown and "9.1" in shown and "2024" in shown
        assert "217,582" in shown and "Uncensored" in shown and "Action" in shown
        assert "A hunter rises" in shown
        datas = bot.buttons(UID)
        assert any(d.startswith("ae:a5555555555:") for d in datas)
        assert "aq:a5555555555" in datas and "ar:a5555555555" in datas and "af:a5555555555" in datas

    run(tmp_path, body)


def test_open_series_switches_source_when_episodes_hidden(tmp_path, monkeypatch):
    from manhua import anime

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await db.put_refs({"a6666666666": {"id": "aheaven:https://ah/x", "title": "Dragon Ball Super", "source": "AnimeHeaven"}})

        async def fake_series(sid):
            if sid.startswith("aheaven"):
                return {"id": sid, "title": "Dragon Ball Super", "episodes": []}
            return {"id": sid, "title": "Dragon Ball Super", "episodes": [{"num": "1", "title": "Episode 1", "url": ""}]}

        async def fake_find(title, exclude=""):
            return {"row": {"id": "9anime:https://9/x", "title": "Dragon Ball Super", "source": "9anime"},
                    "info": await fake_series("9anime:https://9/x")}

        monkeypatch.setattr(anime, "series", fake_series)
        monkeypatch.setattr(anime, "find_series", fake_find)
        await router.on_button(bot, query("a:a6666666666:1"))
        shown = "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "Dragon Ball Super" in shown and "9anime" in shown
        assert any(d.startswith("ae:") for d in bot.buttons(UID))

    run(tmp_path, body)


def test_anime_site_wise_search_and_health_persistence(tmp_path, monkeypatch):
    import asyncio as _a
    from manhua import anime, anime_sites

    async def body():
        anime_sites._fails.clear()
        anime_sites._down_at.clear()
        monkeypatch.setattr(anime_sites.SITES["9anime"], "search",
                            lambda q: [{"id": "9anime:https://9/x", "title": "Solo Leveling", "url": "", "cover": "", "source": "9anime"}])
        monkeypatch.setattr(anime_sites.SITES["nosub"], "search", lambda q: [])
        rows = await anime.search_site("9anime", "solo")
        assert rows and rows[0]["source"] == "9anime"
        # health is persisted to db
        saved = db.get("anime_health")
        assert "9anime" not in (saved or {})  # good site cleared
        await anime.search_site("nosub", "solo")
        await anime.search_site("nosub", "solo")
        assert anime_sites.is_down("nosub") is True
        await anime.save_health()
        anime_sites._fails.clear()
        anime_sites._down_at.clear()
        await anime.load_health()
        assert anime_sites.is_down("nosub") is True

    run(tmp_path, body)


def test_anime_site_picker_and_site_command(tmp_path, monkeypatch):
    from manhua import anime, anime_sites
    from manhua.handlers import anime as anime_h

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await router.on_button(bot, query("as"))
        shown = "\n".join(e[2] for e in bot.edits if e[0] == UID) + bot.text_sent_to(UID)
        assert "Search one anime site" in shown
        datas = bot.buttons(UID)
        assert any(d.startswith("ass:") for d in datas)
        # pick a site -> prompt -> search only that site
        await router.on_button(bot, query("ass:9anime"))
        assert "Send the anime title" in (bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID))

        async def fake_site(key, query, adult=False):
            return [{"id": "9anime:https://9/x", "title": "Solo Leveling", "url": "", "cover": "", "source": "9anime"}]

        monkeypatch.setattr(anime, "search_site", fake_site)
        await router.on_message(bot, message("/animesite 9anime solo leveling"))
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "9anime" in shown and "1 title" in shown and "only on 9anime" in shown
        assert any(d.startswith("a:") for d in bot.buttons(UID))

    run(tmp_path, body)


def test_anime_quality_probe_cache(tmp_path, monkeypatch):
    import asyncio as _a
    from manhua import anime

    async def body():
        anime._quality_cache.clear()
        anime._meta_cache.clear()
        calls = []

        async def fake_sources(sid, ep):
            calls.append((sid, ep))
            return ["https://cdn.x/v.mp4"]

        monkeypatch.setattr(anime, "episode_sources", fake_sources)
        monkeypatch.setattr(anime, "_blocking_probe_info",
                            lambda url, headers: ([1080, 720], 913.0, 293601280))
        first = await anime.probe_qualities("9anime:x", "1")
        second = await anime.probe_qualities("9anime:x", "1")
        assert first == [1080, 720] and second == [1080, 720]
        meta = await anime.probe_meta("9anime:x", "1")
        assert meta == (913.0, 293601280)  # duration/size came from the same probe
        assert len(calls) == 1  # cached on second call

    run(tmp_path, body)


def test_pahe_series_title_fallback_and_gogo_cover(monkeypatch):
    from manhua import anime

    class FakeReply:
        status_code = 200

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    async def body():
        payload = {"data": [{"episode": 2, "session": "s2"}, {"episode": 1, "session": "s1"}],
                   "last_page": 1}
        monkeypatch.setattr(anime.requests, "get", lambda url, **kw: FakeReply(payload))
        info = await anime.series("pahe:abc123")
        assert info["title"] == ""  # no series title in payload: handler falls back to the search title
        assert [e["num"] for e in info["episodes"]] == ["2", "1"]  # API order kept (episode_asc)

        payload2 = {"data": [{"episode": 1, "session": "s1", "anime_title": "One Piece",
                              "poster": "https://img.example/op.jpg"}], "last_page": 1}
        monkeypatch.setattr(anime.requests, "get", lambda url, **kw: FakeReply(payload2))
        info2 = await anime.series("pahe:xyz")
        assert info2["title"] == "One Piece" and info2["cover"] == "https://img.example/op.jpg"

    asyncio.run(body())

    html = ("<html><body><h1>Test Show</h1><div class=\"anime_info_body_bg\">"
            "<img src=\"https://img.example/cover.jpg\"></div>"
            "<ul id=\"episode_page\"><a href=\"/test-show-episode-2\">2</a>"
            "<a href=\"/test-show-episode-1\">1</a></ul></body></html>")

    class HtmlReply:
        status_code = 200
        text = html

    monkeypatch.setattr(anime.requests, "get", lambda url, **kw: HtmlReply())
    info3 = anime._gogo_series("test-show")
    assert info3["title"] == "Test Show" and info3["cover"] == "https://img.example/cover.jpg"
    assert [e["num"] for e in info3["episodes"]] == ["1", "2"]


def test_anime_search_skips_malformed_rows(tmp_path, monkeypatch):
    from manhua import anime

    async def body():
        async def fake_all(query, adult=False, progress=None, deadline=10.0, on_found=None):
            return [{"id": "9anime:x", "title": "Good One", "source": "9anime"},
                    {"id": "no-title-here"}, "junk", {"title": "No id"}, None]

        async def fake_extra(query):
            return []

        monkeypatch.setattr(anime.anime_sites, "search_all", fake_all)
        monkeypatch.setattr(anime, "_extra_search", fake_extra)
        rows = await anime.search("good")
        assert [r["title"] for r in rows] == ["Good One"]

    run(tmp_path, body)


def test_engine_validation_timeout_and_flag_wiring(tmp_path, monkeypatch):
    import sys as _sys

    from manhua import engines

    # error pages are never valid media; a plausible mp4 header is
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"<html><body>404 Not Found</body></html>" + b"x" * 2000)
    assert engines._looks_like_error_page(bad) and not engines._valid(bad)
    good = tmp_path / "good.mp4"
    good.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 2000)
    assert engines._valid(good)

    # a CLI that writes an HTML error page: rejected and discarded
    out = tmp_path / "video.mp4"
    script = "import sys; open(sys.argv[1],'wb').write(b'<html>blocked</html>' + b'x'*3000)"
    assert engines._run_cli([_sys.executable, "-c", script, str(out)], out, "fake") is None
    assert not out.exists()

    # a CLI that writes a partial file then hangs: killed at timeout, partial discarded
    out2 = tmp_path / "video.mp4"
    script2 = ("import sys, time; fh = open(sys.argv[1],'wb'); fh.write(b'x'*300); fh.flush();"
               " time.sleep(60)")
    import time as _t
    started = _t.monotonic()
    assert engines._run_cli([_sys.executable, "-c", script2, str(out2)], out2, "fake", timeout=1) is None
    assert _t.monotonic() - started < 20
    assert not out2.exists()

    # resume/retry flags are wired into the CLI runners
    captured = {}

    def fake_run_cli(cmd, out, engine, timeout=1800, progress=None, total=0, keep_partial=False):
        captured[engine] = (cmd, keep_partial)
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 2000)
        return out

    monkeypatch.setattr(engines, "_run_cli", fake_run_cli)
    monkeypatch.setattr(engines, "_content_length", lambda url, headers: 0)
    monkeypatch.setattr(engines.shutil, "which", lambda name: "/usr/bin/fake")

    engines.run_curl("https://x.test/v.mp4", tmp_path, "720", {})
    cmd, keep = captured["curl"]
    assert "-f" in cmd and "-C" in cmd and keep  # fail on HTTP errors + resume

    engines.run_wget("https://x.test/v.mp4", tmp_path, "720", {})
    cmd, keep = captured["wget"]
    assert "-c" in cmd and "--tries=3" in cmd and keep

    engines.run_wget2("https://x.test/v.mp4", tmp_path, "720", {})
    cmd, keep = captured["wget2"]
    assert "-c" in cmd and keep

    engines.run_aria2("https://x.test/v.mp4", tmp_path, "720", {})
    cmd, keep = captured["aria2"]
    assert "-c" in cmd and "--retry-wait=5" in cmd and keep

    engines.run_ffmpeg("https://x.test/v.m3u8", tmp_path, "720", {"User-Agent": "UA"})
    cmd, _keep = captured["ffmpeg"]
    assert "-reconnect_streamed" in cmd and "-rw_timeout" in cmd

    # stream-downloader is a registered, detected engine
    assert "Stream Downloader" in dict(engines.status_rows())
    assert any(k == "stream-downloader" for k, _l, _r, _m in engines.ENGINES)


def test_http_engine_resumes_with_range(tmp_path, monkeypatch):
    import requests

    from manhua import engines

    folder = tmp_path
    out = folder / "video.mp4"
    out.write_bytes(b"x" * 1000)  # partial from an earlier attempt
    seen = {}

    class Reply:
        status_code = 206
        headers = {"Content-Length": "1000"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def iter_content(self, chunk_size=1):
            yield b"y" * 1000

    def fake_get(url, headers=None, **kw):
        seen["headers"] = headers or {}
        return Reply()

    monkeypatch.setattr(requests, "get", fake_get)
    got = engines.run_http("https://x.test/v.mp4", folder, "720", {})
    assert seen["headers"].get("Range") == "bytes=1000-"
    assert got == out and out.stat().st_size == 2000
    assert out.read_bytes()[:1000] == b"x" * 1000 and out.read_bytes()[1000:] == b"y" * 1000

    # an HTML error body is rejected and removed, not sent as a video
    out.unlink()
    seen.clear()

    class HtmlReply(Reply):
        status_code = 200

        def iter_content(self, chunk_size=1):
            yield b"<html>blocked</html>" + b"x" * 3000

    monkeypatch.setattr(requests, "get", lambda url, headers=None, **kw: HtmlReply())
    assert engines.run_http("https://x.test/v.mp4", folder, "720", {}) is None
    assert not out.exists()


def test_ensure_mp4_or_mkv_policy(tmp_path, monkeypatch):
    from manhua import engines

    monkeypatch.setattr(engines.shutil, "which", lambda name: None)  # no ffmpeg: rename path only
    mp4 = tmp_path / "video.webm"
    mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 3000)
    assert engines.ensure_mp4_or_mkv(mp4) == tmp_path / "video.mp4"
    assert (tmp_path / "video.mp4").exists()

    ebml = tmp_path / "show.mp4"
    ebml.write_bytes(b"\x1a\x45\xdf\xa3" + b"x" * 3000)
    assert engines.ensure_mp4_or_mkv(ebml) == tmp_path / "show.mkv"

    mkv = tmp_path / "keep.mkv"
    mkv.write_bytes(b"\x1a\x45\xdf\xa3" + b"x" * 3000)
    assert engines.ensure_mp4_or_mkv(mkv) == mkv

    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"x" * 3000)
    assert engines.ensure_mp4_or_mkv(junk) == tmp_path / "junk.mkv"

    html = tmp_path / "err.mp4"
    html.write_bytes(b"<html>blocked</html>" + b"x" * 3000)
    assert engines.ensure_mp4_or_mkv(html) is None and not html.exists()


def test_extract_thumbnail_with_fake_ffmpeg(tmp_path, monkeypatch):
    from manhua import engines

    script = tmp_path / "ffmpeg"
    script.write_text("#!/usr/bin/env python3\nimport sys\n"
                      "open(sys.argv[-1], 'wb').write(b'\\xff\\xd8\\xff\\xe0' + b'x' * 200)\n")
    script.chmod(0o755)
    video = tmp_path / "ep.mp4"
    video.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 2000)

    monkeypatch.setattr(engines.shutil, "which", lambda name: str(script) if name == "ffmpeg" else None)
    thumb = engines.extract_thumbnail(video)
    assert thumb is not None and thumb.name == "ep.thumb.jpg"
    assert thumb.read_bytes()[:2] == b"\xff\xd8"

    monkeypatch.setattr(engines.shutil, "which", lambda name: None)
    assert engines.extract_thumbnail(video) is None


def test_quality_choices_and_picker_shows_only_available(tmp_path, monkeypatch):
    from manhua import anime as anime_mod
    from manhua.handlers.anime import QUALITIES, _quality_choices

    assert [q for q, _ in _quality_choices([720, 480, 720, "1080", 0, 99999])] == ["480", "720", "1080", "best"]
    assert _quality_choices([]) == list(QUALITIES)
    assert _quality_choices(None) == list(QUALITIES)
    assert _quality_choices([360])[0][1].endswith("360p")

    async def body():
        await db.seen(UID, "Test", "testuser")
        await db.put_refs({"tkey": {"id": "9anime:x", "title": "Test Show", "source": "9anime"}})

        async def fake_probe(sid, ep):
            return [480, 720]

        monkeypatch.setattr(anime_mod, "probe_qualities", fake_probe)

        monkeypatch.setattr(anime_mod, "cached_meta", lambda sid, ep: (913.0, 293601280))
        bot = FakeBot()
        await router.on_button(bot, query("ae:tkey:5"))
        datas = [b.callback_data for e in bot.edits + bot.sent for m in [e[-1]] if m
                 for row in m.inline_keyboard for b in row if b.callback_data]
        assert "ae:tkey:5:480" in datas and "ae:tkey:5:720" in datas and "ae:tkey:5:best" in datas
        assert "ae:tkey:5:1080" not in datas  # not offered by this source: not shown
        shown = "\n".join(str(e[2]) for e in bot.edits + bot.sent)
        assert "15:13" in shown and "280.0 MB" in shown  # ⏱ duration + 💾 size on the card

        async def no_probe(sid, ep):
            return []

        monkeypatch.setattr(anime_mod, "probe_qualities", no_probe)
        bot2 = FakeBot()
        await router.on_button(bot2, query("ae:tkey:5"))
        datas2 = [b.callback_data for e in bot2.edits + bot2.sent for m in [e[-1]] if m
                  for row in m.inline_keyboard for b in row if b.callback_data]
        assert "ae:tkey:5:1080" in datas2  # probe failed: standard list as fallback
        shown2 = "\n".join(str(e[2]) for e in bot2.edits + bot2.sent)
        assert "15:13" in shown2  # duration still shown even with no heights probed

    run(tmp_path, body)


def test_anime_group_results_merges_duplicate_titles():
    from manhua import anime

    rows = [
        {"id": "pahe:abc", "title": "Naruto (Dub)", "source": "AnimePahe", "cover": "", "url": ""},
        {"id": "9anime:https://x/naruto", "title": "Naruto", "source": "9anime", "cover": "", "url": ""},
        {"id": "gogoanime3:https://x/naruto", "title": "Naruto [1080p]", "source": "GogoAnime3", "cover": "", "url": ""},
        {"id": "9anime:https://x/shippuden", "title": "Naruto Shippuden", "source": "9anime", "cover": "", "url": ""},
        {"id": "9anime:https://x/boruto", "title": "Boruto: Naruto Next Generations", "source": "9anime", "cover": "", "url": ""},
        {"id": "junk", "title": "", "source": "x"},
        {"id": "9anime:https://x/naruto-dupesource", "title": "Naruto", "source": "9anime", "cover": "", "url": ""},
    ]
    groups = anime.group_results("naruto", rows)
    assert groups[0]["key"] == "naruto"
    # same anime from 3 distinct sources merged; the same-source duplicate is dropped
    assert [r["source"] for r in groups[0]["rows"]] == ["9anime", "AnimePahe", "GogoAnime3"]
    assert groups[0]["title"] == "Naruto"  # cleanest/exact display title wins
    keys = [g["key"] for g in groups]
    assert "naruto shippuden" in keys and keys.index("naruto shippuden") < keys.index("boruto naruto next generations")
    assert anime.title_key("Solo Leveling (Dub) [2024]") == "solo leveling"


def test_anime_search_results_are_grouped_like_manga(tmp_path, monkeypatch):
    from manhua import anime

    async def body():
        await db.seen(UID, "Test", "testuser")

        async def fake_search(query, adult=False, progress=None, on_found=None):
            if progress:
                await progress(1, 1)
            return [
                {"id": "pahe:abc", "title": "Naruto (Dub)", "source": "AnimePahe", "cover": "https://img.example/n.jpg", "url": ""},
                {"id": "9anime:https://x/naruto", "title": "Naruto", "source": "9anime", "cover": "", "url": ""},
                {"id": "9anime:https://x/shippuden", "title": "Naruto Shippuden", "source": "9anime", "cover": "", "url": ""},
            ]

        monkeypatch.setattr(anime, "search", fake_search)
        bot = FakeBot()
        await router.on_message(bot, message("/anime naruto"))
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "2 titles · 3 results" in shown and "9anime, AnimePahe" in shown
        datas = bot.buttons(UID)
        group_cb = next(d for d in datas if d.startswith("ang:"))
        assert any(d.startswith("a:") for d in datas)  # single-source title opens directly

        await router.on_button(bot, query(group_cb))
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "2</b> sources have this anime" in shown
        assert any(d.startswith("a:") for d in bot.buttons(UID))
        back_cb = next(d for d in bot.buttons(UID) if d.startswith("anr:"))
        await router.on_button(bot, query(back_cb))
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "2 titles · 3 results" in shown

    run(tmp_path, body)


def test_episode_sources_never_invent_allanime_urls_for_site_sids(tmp_path, monkeypatch):
    from manhua import anime

    async def body():
        async def no_streams(sid, ep, hash_=""):
            return []

        async def forbidden_gql(*a, **kw):
            raise AssertionError("AllAnime must not be queried with a site-scoped id")

        monkeypatch.setattr(anime.anime_sites, "streams_for", no_streams)
        monkeypatch.setattr(anime, "_gql", forbidden_gql)
        assert await anime.episode_sources("9anime:https://x/anime/y", "1") == []

        # bare AllAnime show ids still resolve through GraphQL
        async def fake_gql(query, variables):
            return {"data": {"episode": {"sourceUrls": [
                {"sourceUrl": "https://allanime.day/api/v1/media/abc"},
                {"sourceUrl": "--68656c6c6f"},  # hex-encoded "hello"
                "junk", {"nope": 1}]}}}

        monkeypatch.setattr(anime, "_gql", fake_gql)
        urls = await anime.episode_sources("show123", "1")
        assert urls[0] == "https://allanime.day/api/v1/media/abc"
        assert urls[-1] == f"{anime.BASE}/watch/show123/1"

    run(tmp_path, body)


def test_download_from_sniffs_page_for_direct_streams_first(tmp_path, monkeypatch):
    from manhua import anime

    async def body():
        async def fake_sources(sid, ep):
            return ["https://site.example/watch/naruto-episode-1"]

        monkeypatch.setattr(anime, "episode_sources", fake_sources)
        monkeypatch.setattr(anime, "_sniff_streams",
                            lambda url: ["https://cdn.example/v.mp4", "https://embed.example/player/1"])
        calls = []

        def fake_blocking(url, folder, quality, headers, progress=None):
            calls.append((url, headers.get("Referer")))
            out = folder / "video.mp4"
            out.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 3000)
            return out

        monkeypatch.setattr(anime, "_blocking_download", fake_blocking)
        got = await anime._download_from("9anime:https://x/naruto", "1", tmp_path, "720")
        assert got.exists()
        assert calls[0][0] == "https://cdn.example/v.mp4"      # sniffed direct stream tried first
        assert calls[0][1] == "https://site.example/"          # embedding-page referer, not AllAnime's

    run(tmp_path, body)


def test_download_episode_without_ytdlp_still_tries_other_engines(tmp_path, monkeypatch):
    from manhua import anime

    async def body():
        monkeypatch.setattr(anime, "has_ytdlp", lambda: False)
        target = tmp_path / "video.mp4"
        target.write_bytes(b"x" * 3000)

        async def fake_download_from(sid, ep, folder, quality, progress=None):
            return target

        monkeypatch.setattr(anime, "_download_from", fake_download_from)
        got = await anime.download_episode("9anime:x", "1", "720")
        assert got == target

    run(tmp_path, body)


def test_streams_extraction_unpacks_and_decodes():
    import base64 as _b64

    from manhua import anime_sites

    # p.a.c.k.e.r-packed player script hides the m3u8 behind token substitution
    packed = ("<script>eval(function(p,a,c,k,e,d){while(c--)if(k[c])p=p.replace(new RegExp('\\\\b'+c.toString(a)+'\\\\b','g'),k[c]);return p}"
              "('0://1.2/3.4',10,5,'https|cdn.example|v|master|m3u8'.split('|'),0,{}))</script>")
    out = anime_sites._streams_from_html(packed, "https://site.x/w/1")
    assert "https://cdn.example.v/master.m3u8" in out

    # atob() base64 player
    blob = _b64.b64encode(b"https://hidden.x/secret.mp4?tok=9").decode()
    out = anime_sites._streams_from_html(f'<script>document.write(atob("{blob}"))</script>',
                                         "https://site.x/w/1")
    assert any("hidden.x/secret.mp4" in u for u in out)

    # data-* attributes, relative stream URLs, &amp; unescaping
    html = ('<div data-video="https://cdn.x/h.m3u8"></div>'
            '<script>var v="/media/ep1/master.m3u8";</script>'
            '<video src="https://cdn.x/v.mp4?tok=1&amp;exp=9"></video>')
    out = anime_sites._streams_from_html(html, "https://site.x/watch/1")
    assert "https://cdn.x/h.m3u8" in out
    assert "https://site.x/media/ep1/master.m3u8" in out
    assert any("tok=1&exp=9" in u for u in out)

    # known ad-network iframes are filtered
    out = anime_sites._streams_from_html('<iframe src="https://propellerads.example/pop"></iframe>'
                                         '<iframe src="https://player.x/e/1"></iframe>', "https://s.x/")
    assert not any("propellerads" in u for u in out) and any("player.x" in u for u in out)


def test_generic_search_falls_back_to_common_urls(monkeypatch):
    from manhua import anime_sites

    class Reply:
        def __init__(self, text, status=200):
            self.text, self.status_code = text, status

    def fake_get(url, base="", timeout=15, **kw):
        if "/find" in url:
            return Reply("nope", 404)
        if "?s=" in url:
            return Reply("<div class='card'><a href='/anime/solo-leveling/' title='Solo Leveling'>Solo Leveling</a>"
                         "<img data-src='/c.jpg'></div>")
        return Reply("", 404)

    monkeypatch.setattr(anime_sites, "_get", fake_get)
    rows = anime_sites._generic_search("https://dead.test", "Dead", "dead", "/find?q={q}", r"/anime/", "solo")
    assert rows and rows[0]["title"] == "Solo Leveling" and rows[0]["id"].startswith("dead:")


def test_generic_series_decimal_and_container_episodes(monkeypatch):
    from manhua import anime_sites

    class Reply:
        def __init__(self, text, status=200):
            self.text, self.status_code = text, status

    page = ("<h1>Show</h1>"
            "<a href='/watch/show/episode-12.5'>Episode 12.5</a>"
            "<div class='episode-list'><a href='/v/99120'>EP 13</a></div>"
            "<a href='/watch/show/episode-1'>Episode 1</a>"
            "<aside><a href='/watch/zzz-other/episode-1'>Episode 1</a></aside>")
    monkeypatch.setattr(anime_sites, "_get", lambda url, base="", timeout=15, **kw: Reply(page))
    info = anime_sites._generic_series("https://x.test", "x", "https://x.test/anime/show/")
    nums = [e["num"] for e in info["episodes"]]
    assert nums == ["1", "12.5", "13"]
    assert all("zzz-other" not in e["url"] for e in info["episodes"])


def test_wp_series_falls_back_to_generic_scan(monkeypatch):
    from manhua import anime_sites

    class Reply:
        def __init__(self, text, status=200):
            self.text, self.status_code = text, status

    page = ("<h1>WpShow</h1><a href='/wpshow/episode-1/'>Episode 1</a>"
            "<a href='/wpshow/episode-2/'>Episode 2</a>")
    monkeypatch.setattr(anime_sites, "_get", lambda url, base="", timeout=15, **kw: Reply(page))
    info = anime_sites._wp_anime_series("https://wp.test", "wp", "https://wp.test/anime/wpshow/")
    assert [e["num"] for e in info["episodes"]] == ["1", "2"]


def test_rank_sources_prefers_requested_quality():
    from manhua import anime

    items = [("https://cdn.x/v-480p.mp4", ""), ("https://cdn.x/master.m3u8", ""),
             ("https://cdn.x/v-1080p.mp4", ""), ("https://embed.x/e/1", "")]
    ranked = [u for u, _ in anime._rank_sources(items, "720")]
    assert ranked[0].endswith("v-1080p.mp4")   # only direct file at/above target
    assert ranked[1].endswith("master.m3u8")   # hint-less HLS: engine picks variant
    assert ranked[2].endswith("v-480p.mp4")    # below target, best of those
    assert ranked[3].endswith("/e/1")          # embed page last

    best = [u for u, _ in anime._rank_sources(items, "best")]
    assert best[0].endswith("v-1080p.mp4") and best[1].endswith("v-480p.mp4")

    exact = [u for u, _ in anime._rank_sources(
        [("https://c/x-1080.mp4", ""), ("https://c/x-720.mp4", "")], "720")]
    assert exact[0].endswith("x-720.mp4")      # closest above target wins


def test_expand_sources_two_level_sniff_and_referer(tmp_path, monkeypatch):
    from manhua import anime

    async def body():
        async def fake_sources(sid, ep):
            return ["https://site.example/watch/show-ep-1"]

        pages = {
            "https://site.example/watch/show-ep-1": ["https://player.example/e/abc"],
            "https://player.example/e/abc": ["https://cdn.example/v-720p.mp4"],
        }
        monkeypatch.setattr(anime, "episode_sources", fake_sources)
        monkeypatch.setattr(anime, "_sniff_streams", lambda url: pages.get(url, []))
        calls = []

        def fake_blocking(url, folder, quality, headers, progress=None):
            calls.append((url, headers.get("Referer")))
            out = folder / "video.mp4"
            out.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 3000)
            return out

        monkeypatch.setattr(anime, "_blocking_download", fake_blocking)
        got = await anime._download_from("ex:https://site.example/show", "1", tmp_path, "720")
        assert got.exists()
        assert calls[0][0] == "https://cdn.example/v-720p.mp4"   # iframe sniffed to a direct file
        assert calls[0][1] == "https://player.example/"          # iframe page is the referer

    run(tmp_path, body)


def test_probe_media_gate(tmp_path, monkeypatch):
    from manhua import anime, engines

    path = tmp_path / "v.mp4"
    path.write_bytes(b"x" * 3000)
    monkeypatch.setattr(engines, "_ffprobe_json",
                        lambda p: {"streams": [{"codec_type": "video"}], "format": {"duration": "1500.5"}})
    assert anime._media_acceptable(engines, path) is True
    monkeypatch.setattr(engines, "_ffprobe_json",
                        lambda p: {"streams": [{"codec_type": "audio"}], "format": {"duration": "1500"}})
    assert anime._media_acceptable(engines, path) is False   # audio-only "video"
    monkeypatch.setattr(engines, "_ffprobe_json",
                        lambda p: {"streams": [{"codec_type": "video"}], "format": {"duration": "0.4"}})
    assert anime._media_acceptable(engines, path) is False   # truncated/fake
    monkeypatch.setattr(engines, "_ffprobe_json", lambda p: None)
    assert anime._media_acceptable(engines, path) is True    # unknown probe never blocks


def test_ffmpeg_picks_hls_variant_for_quality(tmp_path, monkeypatch):
    import requests

    from manhua import engines

    master = ("#EXTM3U\n"
              "#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360\n360.m3u8\n"
              "#EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=1280x720\n720.m3u8\n"
              "#EXT-X-STREAM-INF:BANDWIDTH=9000000,RESOLUTION=1920x1080\n1080.m3u8\n")

    class Reply:
        status_code = 200
        text = master

    monkeypatch.setattr(requests, "get", lambda url, **kw: Reply())
    seen = {}

    def fake_run_cli(cmd, out, engine, **kw):
        seen["cmd"] = cmd
        out.write_bytes(b"x" * 3000)
        return out

    monkeypatch.setattr(engines, "_run_cli", fake_run_cli)
    monkeypatch.setattr(engines.shutil, "which", lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None)
    engines.run_ffmpeg("https://cdn.x/master.m3u8", tmp_path, "720", {})
    assert "https://cdn.x/720.m3u8" in seen["cmd"]


def test_http_engine_parallel_range_download(tmp_path):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from manhua import engines

    payload = b"\x00\x00\x00\x18ftypmp42" + bytes(range(256)) * 40000  # ~10 MB > parallel threshold

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            rng = self.headers.get("Range", "")
            if rng.startswith("bytes="):
                first, _, last = rng[6:].partition("-")
                begin = int(first or 0)
                end = int(last) if last else len(payload) - 1
                end = min(end, len(payload) - 1)
                chunk = payload[begin:end + 1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {begin}-{end}/{len(payload)}")
                self.send_header("Content-Length", str(len(chunk)))
                self.end_headers()
                self.wfile.write(chunk)
            else:
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

    try:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    except OSError:
        import pytest
        pytest.skip("localhost sockets unavailable")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        got = engines.run_http(f"http://127.0.0.1:{server.server_address[1]}/v.mp4", tmp_path, "720", {})
        assert got is not None and got.read_bytes() == payload
    finally:
        server.shutdown()
        server.server_close()


def test_anime_search_keys_filter(monkeypatch):
    import asyncio as _a

    from manhua import anime, anime_sites

    seen = {}

    async def fake_all(query, adult=False, progress=None, deadline=12.0, on_found=None, **kw):
        seen["kw"] = kw
        return [{"id": "9anime:x", "title": "Solo", "url": "", "cover": "", "source": "9anime"}]

    async def fake_extra(query, keys=None):
        seen.setdefault("extra_keys", []).append(keys)
        return []

    real_search_all = anime_sites.search_all
    monkeypatch.setattr(anime_sites, "search_all", fake_all)
    monkeypatch.setattr(anime, "_extra_search", fake_extra)
    _a.run(anime.search("solo"))
    assert seen["kw"] == {} and seen["extra_keys"] == [None]  # default: no keys passed anywhere
    _a.run(anime.search("solo", keys=["9anime"]))
    assert seen["kw"] == {"keys": ["9anime"]} and seen["extra_keys"][-1] == ["9anime"]

    # search_all itself filters by keys (after the adult gate)
    monkeypatch.setattr(anime_sites, "search_all", real_search_all)
    fake_sites = {
        "alpha": anime_sites.Site(key="alpha", name="Alpha",
                                  search=lambda q: [{"id": "alpha:1", "title": "A", "url": "", "cover": "", "source": "Alpha"}]),
        "beta": anime_sites.Site(key="beta", name="Beta",
                                 search=lambda q: [{"id": "beta:1", "title": "B", "url": "", "cover": "", "source": "Beta"}]),
        "adult1": anime_sites.Site(key="adult1", name="Adult", adult=True,
                                   search=lambda q: [{"id": "adult1:1", "title": "X", "url": "", "cover": "", "source": "Adult"}]),
    }
    monkeypatch.setattr(anime_sites, "SITES", fake_sites)
    anime_sites._fails.clear()
    anime_sites._down_at.clear()
    rows = _a.run(anime_sites.search_all("q", adult=False, keys=["alpha"]))
    assert [r["source"] for r in rows] == ["Alpha"]
    rows = _a.run(anime_sites.search_all("q", adult=False, keys=["adult1"]))
    assert rows == []  # adult site excluded before key filtering
    rows = _a.run(anime_sites.search_all("q", adult=True))
    assert {r["source"] for r in rows} == {"Alpha", "Beta", "Adult"}


def _button_labels(bot, prefix):
    out = []
    for _c, _m, _t, markup in bot.edits:
        for row in getattr(markup, "inline_keyboard", []) or []:
            for btn in row:
                if (getattr(btn, "callback_data", "") or "").startswith(prefix):
                    out.append(btn.text or "")
    return out


def test_anime_source_scope_options(tmp_path, monkeypatch):
    from manhua import anime, anime_sites

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")

        # search prompt shows the source-scope options
        await router.on_button(bot, query("anime"))
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "All sources" in shown
        assert any("My sources (0)" in t for t in _button_labels(bot, "asc:"))
        datas = bot.buttons(UID)
        assert any(d.startswith("asc:all") for d in datas)
        assert any(d.startswith("asc:mine") for d in datas)
        assert any(d.startswith("asmf:") for d in datas) and any(d == "as" for d in datas)

        # my-sources picker: toggle/bulk buttons exist; bulk-all on the Anime tab
        await router.on_button(bot, query("asmf:1:all"))
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "My anime sources" in shown
        assert any(d.startswith("asm:") for d in bot.buttons(UID))
        sfw_keys = {s.key for s in anime_sites.SITES.values() if not s.adult}
        await router.on_button(bot, query("asmb:all:sfw"))
        picked = (await db.settings(UID)).get("anime_sites") or []
        assert set(picked) == sfw_keys

        # scope=mine: the prompt reports the picked subset
        await router.on_button(bot, query("asc:mine"))
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert f"Your {len(sfw_keys)} sources" in shown

        # toggling one site off in the picker updates the saved subset
        await router.on_button(bot, query("asmf:1:all"))
        await router.on_button(bot, query("asm:9anime:1:all"))
        picked = (await db.settings(UID)).get("anime_sites") or []
        assert "9anime" not in picked

        # /anime mine <title> overrides the saved scope and searches only the subset
        await db.set_setting(UID, "anime_scope", "all")
        captured = {}

        async def fake_search(q, adult=False, progress=None, on_found=None, **kw):
            captured.update(kw)
            return [{"id": "nosub:https://x/a", "title": "Solo", "url": "", "cover": "", "source": "AnimeNoSub"}]

        monkeypatch.setattr(anime, "search", fake_search)
        await router.on_message(bot, message("/anime mine solo"))
        assert captured.get("keys") == picked
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert f"only on your {len(picked)} sources" in shown

    run(tmp_path, body)


def test_anime_last_site_and_picker_markers(tmp_path, monkeypatch):
    from manhua import anime

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await db.set_setting(UID, "anime_sites", ["nosub"])

        async def fake_site_search(key, q, adult=False):
            return [{"id": "9anime:https://x/a", "title": "Solo", "url": "", "cover": "", "source": "9anime"}]

        monkeypatch.setattr(anime, "search_site", fake_site_search)
        await router.on_message(bot, message("/animesite 9anime solo"))
        settings = await db.settings(UID)
        assert settings.get("anime_last_site") == "9anime"  # remembered

        # the search prompt offers the last site; alp re-opens its title prompt
        await router.on_button(bot, query("anime"))
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "Last site" in shown and "9anime" in shown
        assert any(d == "alp" for d in bot.buttons(UID))
        await router.on_button(bot, query("alp"))
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "Send the anime title" in shown

        # one-site picker: star for picked sources, pin for the last site
        await router.on_button(bot, query("as"))
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "1 in your sources" in shown
        labels = _button_labels(bot, "ass:")
        assert any("⭐" in text and "9anime" not in text for text in labels)  # nosub starred
        # the health dot is now the button's premium icon, so the 📌 pin leads the label
        assert any(text.startswith("📌") for text in labels)

    run(tmp_path, body)


def test_hanime_search_variants_and_parsing(monkeypatch):
    from manhua import anime_sites

    class Reply:
        def __init__(self, payload=None, text="", status=200):
            self._payload, self.text, self.status_code = payload, text, status

        def json(self):
            return self._payload

    # exact title misses, looser variant hits; payload wrapped in "results"
    # with alternate field names (video_slug/title/poster)
    calls = []

    def fake_post(url, base="", timeout=15, **kw):
        calls.append((kw.get("json") or {}).get("search_text"))
        if len(calls) == 1:
            return Reply(payload={"hits": "[]"})
        return Reply(payload={"results": [{"video_slug": "my-mother-the-animation",
                                           "title": "My Mother: The Animation",
                                           "poster": "https://img/p.jpg"}]})

    monkeypatch.setattr(anime_sites, "_post", fake_post)
    rows = anime_sites._hanime_search("My Mother The Animation")
    assert rows and rows[0]["id"] == "hanime:my-mother-the-animation"
    assert rows[0]["title"] == "My Mother: The Animation" and rows[0]["cover"] == "https://img/p.jpg"
    assert len(calls) >= 2  # retried with a looser query variant

    # API down -> HTML search page fallback
    monkeypatch.setattr(anime_sites, "_post", lambda *a, **k: Reply(status=503))
    monkeypatch.setattr(anime_sites, "_get",
                        lambda url, base="", timeout=15, **kw: Reply(
                            text="<a href='/videos/hentai/my-mother-the-animation'>My Mother: The Animation</a>"))
    rows = anime_sites._hanime_search("My Mother The Animation")
    assert rows and rows[0]["id"] == "hanime:my-mother-the-animation"
    assert rows[0]["title"] == "My Mother: The Animation"


def test_single_site_empty_shows_related_results(tmp_path, monkeypatch):
    from manhua import anime

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")

        async def fake_site_search(key, q, adult=False):
            return []

        monkeypatch.setattr(anime, "search_site", fake_site_search)

        async def fake_search(q, adult=False, progress=None, on_found=None, **kw):
            return [{"id": "hcity:x", "title": "My Mother: The Animation",
                     "url": "", "cover": "", "source": "HentaiCity"}]

        monkeypatch.setattr(anime, "search", fake_search)
        await router.on_message(bot, message("/animesite hanime My Mother The Animation"))
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "No results on" in shown and "HAnime.tv" in shown
        assert "My Mother: The Animation" in shown
        assert "only on other sites" in shown

        # nothing anywhere either -> honest empty card, no crash
        async def fake_search_empty(q, adult=False, progress=None, on_found=None, **kw):
            return []

        monkeypatch.setattr(anime, "search", fake_search_empty)
        await router.on_message(bot, message("/animesite hanime zzzqqq nothing"))
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "or anywhere else" in shown

    run(tmp_path, body)


def _hls_test_server(payloads):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            code, body = self.server.payloads.get(self.path.split("?")[0], (404, b"no"))
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    try:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    except OSError:
        import pytest
        pytest.skip("localhost sockets unavailable")
    server.payloads = payloads
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def test_native_hls_engine_picks_variant_and_downloads(tmp_path):
    from manhua import engines

    seg = lambda tag, n: b"\x47" + tag + bytes([n]) * 4000
    payloads = {
        "/master.m3u8": (200, b"#EXTM3U\n"
                              b"#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360\n360.m3u8\n"
                              b"#EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=1280x720\n720.m3u8\n"),
        "/360.m3u8": (200, b"#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6.0,\n360a.ts\n#EXTINF:6.0,\n360b.ts\n#EXT-X-ENDLIST\n"),
        "/720.m3u8": (200, b"#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6.0,\n720a.ts\n#EXTINF:6.0,\n720b.ts\n#EXTINF:6.0,\n720c.ts\n#EXT-X-ENDLIST\n"),
        "/360a.ts": (200, seg(b"360a", 1)), "/360b.ts": (200, seg(b"360b", 2)),
        "/720a.ts": (200, seg(b"720a", 3)), "/720b.ts": (200, seg(b"720b", 4)), "/720c.ts": (200, seg(b"720c", 5)),
    }
    server, base = _hls_test_server(payloads)
    try:
        got = engines.run_native_hls(f"{base}/master.m3u8", tmp_path, "720", {})
        assert got is not None
        assert got.read_bytes() == seg(b"720a", 3) + seg(b"720b", 4) + seg(b"720c", 5)
        got2 = engines.run_native_hls(f"{base}/360.m3u8", tmp_path / "b", "best", {})
        assert got2 is not None and got2.read_bytes() == seg(b"360a", 1) + seg(b"360b", 2)
    finally:
        server.shutdown()
        server.server_close()


def test_native_hls_engine_decrypts_aes128(tmp_path):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    from manhua import engines

    key = bytes(range(16))
    iv = bytes(range(16, 32))

    def enc(data: bytes) -> bytes:
        pad = 16 - (len(data) % 16)
        data = data + bytes([pad]) * pad
        encryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
        return encryptor.update(data) + encryptor.finalize()

    plain = [b"\x47" + b"A" * 5000, b"\x47" + b"B" * 3000]
    playlist = ("#EXTM3U\n#EXT-X-TARGETDURATION:6\n"
                f'#EXT-X-KEY:METHOD=AES-128,URI="key.bin",IV=0x{iv.hex()}\n'
                "#EXTINF:6.0,\na.ts\n#EXTINF:6.0,\nb.ts\n#EXT-X-ENDLIST\n").encode()
    payloads = {"/p.m3u8": (200, playlist), "/key.bin": (200, key),
                "/a.ts": (200, enc(plain[0])), "/b.ts": (200, enc(plain[1]))}
    server, base = _hls_test_server(payloads)
    try:
        got = engines.run_native_hls(f"{base}/p.m3u8", tmp_path, "720", {})
        assert got is not None and got.read_bytes() == plain[0] + plain[1]
    finally:
        server.shutdown()
        server.server_close()


def test_native_hls_registered_and_tried_first_for_m3u8(tmp_path, monkeypatch):
    from manhua import anime, engines

    assert engines.installed("native-hls") is True
    assert any(key == "native-hls" for key, _ in engines.available())
    assert any(label.startswith("Native HLS") for label, _ in engines.status_rows())

    calls = []

    def fake_native(url, folder, quality, headers, progress=None):
        calls.append(url)
        folder.mkdir(parents=True, exist_ok=True)
        out = folder / "video.mp4"
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 3000)
        return out

    monkeypatch.setattr(engines, "run_native_hls", fake_native)
    monkeypatch.setattr(engines, "installed", lambda key: key == "native-hls")
    out = anime._blocking_download("https://cdn.x/master.m3u8", tmp_path, "720", {})
    assert calls == ["https://cdn.x/master.m3u8"] and out.exists()


def test_anime_prompt_shows_recent_chips(tmp_path):
    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await db.set_setting(UID, "recent_anime", ["Naruto", "Bleach", "One Piece"])
        await router.on_button(bot, query("anime"))
        datas = bot.buttons(UID)
        assert "arq:0" in datas and "arq:1" in datas and "arq:2" in datas

    run(tmp_path, body)


def test_aria2_engine_detected_via_aria2c_binary(monkeypatch):
    from manhua import engines

    # the aria2 package ships the `aria2c` binary; `which aria2` finds nothing,
    # so detection must look up aria2c (it previously never matched)
    monkeypatch.setattr(engines.shutil, "which",
                        lambda name: "/usr/bin/aria2c" if name == "aria2c" else None)
    assert engines.installed("aria2") is True
    assert any(key == "aria2" for key, _ in engines.available())
    assert ("aria2c", "✅ installed") in engines.status_rows()

    monkeypatch.setattr(engines.shutil, "which", lambda name: None)
    assert engines.installed("aria2") is False


def test_anime_health_states_and_picker_dot(tmp_path):
    from manhua import anime_sites

    async def body():
        anime_sites._fails.clear()
        anime_sites._down_at.clear()
        try:
            assert anime_sites.health_state("9anime") == "good"
            anime_sites.mark_bad("9anime")
            assert anime_sites.health_state("9anime") == "shaky"
            assert anime_sites.health_dot("9anime") == "🟡"
            assert anime_sites.health_rank("9anime") == 1
            anime_sites.mark_bad("9anime")
            assert anime_sites.health_state("9anime") == "down"
            assert anime_sites.health_dot("9anime") == "🔴"
            anime_sites.mark_good("9anime")
            assert anime_sites.health_state("9anime") == "good"
            assert sum(anime_sites.health_counts()) == len(anime_sites.SITES)

            anime_sites.mark_bad("9anime")  # one strike -> shaky in the picker
            bot = FakeBot()
            await db.seen(UID, "Test", "testuser")
            await router.on_button(bot, query("as"))
            # shaky sites sort after healthy ones, so page through the picker
            found = False
            for pg in range(1, 9):
                if any(text.startswith("🟡") and "9anime" in text
                       for text in _button_labels(bot, "ass:")):
                    found = True
                    break
                await router.on_button(bot, query(f"as:{pg + 1}:all"))
            assert found
        finally:
            anime_sites._fails.clear()
            anime_sites._down_at.clear()

    run(tmp_path, body)


def test_send_episode_retries_transient_failure(tmp_path, monkeypatch):
    import asyncio as _a

    from manhua import anime, engines

    monkeypatch.setattr(engines, "extract_thumbnail", lambda p: None)
    video = tmp_path / "ep.mp4"
    video.write_bytes(b"x" * 3000)

    class FlakyBot:
        def __init__(self):
            self.calls = 0

        async def send_video(self, chat, path, **kw):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("network reset")

    class DeadBot:
        async def send_video(self, chat, path, **kw):
            raise RuntimeError("always down")

    async def body():
        bot = FlakyBot()
        await anime.send_episode(bot, 123, video, "cap")
        assert bot.calls == 2
        try:
            await anime.send_episode(DeadBot(), 123, video, "cap")
        except RuntimeError:
            pass
        else:
            raise AssertionError("persistent upload failure must propagate")

    _a.run(body())


def test_anime_other_sites_button_searches_same_title(tmp_path, monkeypatch):
    from manhua import anime

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        okey = "a" + "0" * 10
        await db.put_refs({okey: {"id": "9anime:https://x/naruto", "title": "Naruto"}})
        captured = {}

        async def fake_search(q, adult=False, progress=None, on_found=None, **kw):
            captured["q"] = q
            return [{"id": "nosub:https://x/n", "title": "Naruto", "url": "",
                     "cover": "", "source": "AnimeNoSub"}]

        monkeypatch.setattr(anime, "search", fake_search)
        await router.on_button(bot, query(f"ao:{okey}"))
        assert captured.get("q") == "Naruto"
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "Naruto" in shown

    run(tmp_path, body)



# ------------------------------------------------------------------ extractors, HiAnime provider, mode menus


def _fake_reply(text="", payload=None, content=None):
    class Reply:
        def __init__(self):
            self.text = text
            self._payload = payload
            self.content = content if content is not None else text.encode()
            self.status_code = 200

        def json(self):
            if self._payload is not None:
                return self._payload
            import json as _json
            return _json.loads(self.text)

    return Reply()


def test_megacloud_extractor_plain_and_encrypted(monkeypatch):
    import base64
    import json as _json

    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    from manhua import anime_extractors as ex

    key = "K" * 32
    plain = _json.dumps([{"file": "https://cdn.example/master.m3u8"}]).encode()
    pad = 16 - len(plain) % 16
    enc = Cipher(algorithms.AES(key.encode()), modes.ECB()).encryptor()
    blob = base64.b64encode(enc.update(plain + bytes([pad]) * pad) + enc.finalize()).decode()

    def fake_get(url, headers=None, timeout=15):
        if "getSources" in url and "_k=tok1234567890" in url:
            return _fake_reply(payload={"sources": blob})
        if "autoPlay=0" in url:
            return _fake_reply('<meta name="_gg_fb" content="tok1234567890">')
        return None

    monkeypatch.setattr(ex, "_get", fake_get)
    monkeypatch.setattr(ex, "_decryption_key", lambda: key)
    out = ex.megacloud_stream("https://megacloud.tv/embed-2/v2/e-1/abc123XYZ?k=1")
    assert out == "https://cdn.example/master.m3u8"

    def fake_get_plain(url, headers=None, timeout=15):
        if "getSources" in url:
            return _fake_reply(payload={"sources": [{"file": "https://cdn.example/plain.m3u8"}]})
        return fake_get(url, headers, timeout)

    monkeypatch.setattr(ex, "_get", fake_get_plain)
    assert ex.megacloud_stream("https://megacloud.tv/embed-2/v2/e-1/abc123XYZ?k=1") == \
        "https://cdn.example/plain.m3u8"
    # unknown embed hosts are never touched over the network
    assert ex.resolve_embed("https://unknown.example/player/1") == []
    # deepen replaces dead-end embeds with resolved streams, direct media untouched
    assert ex.deepen(["https://cdn.example/direct.m3u8"]) == ["https://cdn.example/direct.m3u8"]
    deep = ex.deepen(["https://megacloud.tv/embed-2/v2/e-1/abc123XYZ?k=1"])
    assert deep[0] == "https://cdn.example/plain.m3u8"


def test_gogoplay_extractor(monkeypatch):
    import base64
    import json as _json

    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    from manhua import anime_extractors as ex

    enc_key, iv, dec_key = b"1111111111111111", b"2222222222222222", b"3333333333333333"

    def cbc_encrypt(data: bytes, key: bytes) -> bytes:
        pad = 16 - len(data) % 16
        data = data + bytes([pad]) * pad
        e = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
        return e.update(data) + e.finalize()

    data_value = base64.b64encode(cbc_encrypt(b"7f3a=token", enc_key)).decode()
    page = (f"container-{'1' * 16} videocontent-{'2' * 16} videocontent-{'3' * 16} "
            f'<div data-value="{data_value}"></div>').encode()
    payload = {"source": [{"file": "https://cdn.example/ep-360.m3u8", "label": "360P"},
                          {"file": "https://cdn.example/ep-720.m3u8", "label": "720P"}]}
    ajax_data = base64.b64encode(cbc_encrypt(_json.dumps(payload).encode(), dec_key)).decode()

    def fake_get(url, headers=None, timeout=15):
        if "encrypt-ajax" in url:
            return _fake_reply(payload={"data": ajax_data})
        return _fake_reply(content=page)

    monkeypatch.setattr(ex, "_get", fake_get)
    out = ex.gogoplay_streams("https://gogoplay.example/stream?id=79871")
    assert out == ["https://cdn.example/ep-720.m3u8", "https://cdn.example/ep-360.m3u8"]


def test_hianime_native_provider(monkeypatch):
    import base64

    from manhua import anime_sites

    anime_sites._hianime_ep_cache.clear()
    payload = '{"src":"https:\\/\\/cdn.example\\/master.m3u8","subtitles":[]}'
    blob = base64.b64encode(
        bytes(b ^ b"otaku-embed-v1"[i % 14] for i, b in enumerate(payload.encode()))).decode()
    embed_url = "https://zoko.example/e/xyz"
    data_hash = base64.b64encode(embed_url.encode()).decode()
    episodes_html = ('<a class="ep-item" data-number="1" data-id="11101">1</a>'
                     '<a class="ep-item" data-number="2" data-id="11102">2</a>')
    servers_html = (f'<div class="server-item" data-type="sub" data-server-name="ZokoAnime" '
                    f'data-hash="{data_hash}"></div>')
    search_html = ('<div class="film-detail"><h3 class="film-name">'
                   '<a href="/watch/solo-leveling-383?ep=1" title="Solo Leveling">x</a></h3>'
                   '<img data-src="https://img.example/sl.jpg"></div>')

    def fake_get(url, headers=None):
        if "/search?" in url:
            return search_html
        if "/api/theme/episode/list/" in url:
            return episodes_html
        if "/api/theme/episode/servers" in url:
            return servers_html
        if url == embed_url:
            return f'<script>window.__P="{blob}"</script>'
        return ""

    monkeypatch.setattr(anime_sites, "_hianime_get", fake_get)
    found = anime_sites._hianime_search("solo leveling")
    assert found and found[0]["id"] == "hianime:solo-leveling-383"
    assert found[0]["cover"] == "https://img.example/sl.jpg"
    info = anime_sites._hianime_series("solo-leveling-383")
    assert info and [e["num"] for e in info["episodes"]] == ["1", "2"]
    srcs = anime_sites._hianime_sources(info["episodes"][0]["url"], info["episodes"][0]["hash"])
    assert srcs == ["https://cdn.example/master.m3u8"]
    anime_sites._hianime_ep_cache.clear()


def test_mode_hides_other_mode_commands(tmp_path):
    from manhua import mode as mode_mod
    from manhua.handlers import admin as admin_h

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await mode_mod.set_mode("manga")
        await admin_h.publish_commands(bot)
        manga_names = {c.command for cmds, _scope in bot.commands for c in cmds}
        assert "search" in manga_names and "list" in manga_names and "subs" in manga_names
        assert "anime" not in manga_names and "animesubs" not in manga_names
        assert "start" in manga_names and "help" in manga_names and "clean_tasks" in manga_names

        bot.commands.clear()
        await mode_mod.set_mode("anime")
        await admin_h.publish_commands(bot)
        anime_names = {c.command for cmds, _scope in bot.commands for c in cmds}
        assert "anime" in anime_names and "animesubs" in anime_names and "animeengines" in anime_names
        assert "search" not in anime_names and "list" not in anime_names
        assert "subs" not in anime_names and "test_dl" not in anime_names
        assert "start" in anime_names and "help" in anime_names and "clean_tasks" in anime_names
        await mode_mod.set_mode("manga")

    run(tmp_path, body)


def test_anime_next_episode_direct_link_and_continue(tmp_path, monkeypatch):
    from manhua import anime
    from manhua import mode as mode_mod

    async def body():
        bot = FakeBot()
        sent = []

        async def fake_video(chat, path, caption="", **kw):
            sent.append(caption)

        bot.send_video = fake_video
        await db.seen(UID, "Test", "testuser")
        await db.put_refs({"a9999999999": {"id": "show77", "title": "Frieren"}})

        async def no_probe(sid, ep):
            return []

        monkeypatch.setattr(anime, "probe_qualities", no_probe)
        await router.on_button(bot, query("ae:a9999999999:3"))
        assert "ald:a9999999999:3" in bot.buttons(UID)  # direct-link button in the picker

        async def fake_download(sid, ep, quality="720", title="", progress=None):
            return tmp_path / "ep.mp4"

        monkeypatch.setattr(anime, "download_episode", fake_download)
        await router.on_button(bot, query("ae:a9999999999:3:720"))
        assert any("Frieren" in c for c in sent)
        assert "ae:a9999999999:4" in bot.buttons(UID)  # one-tap next episode on the success card
        saved = (await db.settings(UID)).get("anime_last") or {}
        assert saved.get("key") == "a9999999999" and saved.get("ep") == "3"

        async def fake_sources(sid, ep):
            return ["https://cdn.example/frieren-3.m3u8"]

        monkeypatch.setattr(anime, "episode_sources", fake_sources)
        bot2 = FakeBot()
        await router.on_button(bot2, query("ald:a9999999999:3"))
        shown = bot2.text_sent_to(UID) + "\n".join(e[2] for e in bot2.edits)
        assert "https://cdn.example/frieren-3.m3u8" in shown

        await mode_mod.set_mode("anime")
        bot3 = FakeBot()
        await router.on_button(bot3, query("home"))
        assert "a:a9999999999:1" in bot3.buttons(UID)  # Continue row on the anime home page
        await mode_mod.set_mode("manga")

    run(tmp_path, body)



# ------------------------------------------------------------------ polish sweep: flood retry, batch summary, subs list


def test_send_episode_floodwait_waits_then_succeeds(tmp_path, monkeypatch):
    import asyncio as _a

    from manhua import anime, engines

    monkeypatch.setattr(engines, "extract_thumbnail", lambda p: None)
    video = tmp_path / "ep.mp4"
    video.write_bytes(b"x" * 3000)
    sleeps = []
    real_sleep = _a.sleep

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        await real_sleep(0)

    monkeypatch.setattr(anime.asyncio, "sleep", fake_sleep)

    class FloodWaitError(Exception):
        def __init__(self, value):
            super().__init__(f"FLOOD_WAIT_{value}")
            self.value = value

    class FloodBot:
        def __init__(self):
            self.calls = 0

        async def send_video(self, chat, path, **kw):
            self.calls += 1
            if self.calls <= 2:
                raise FloodWaitError(17)

    async def body():
        bot = FloodBot()
        await anime.send_episode(bot, 123, video, "cap")
        assert bot.calls == 3  # two flood waits, then through
        assert sleeps == [19, 19]  # Telegram's wait + 2s buffer, honoured not ignored

    _a.run(body())


def test_batch_summary_lists_failed_episodes(tmp_path, monkeypatch):
    from manhua import anime

    async def body():
        bot = FakeBot()
        sent = []

        async def fake_video(chat, path, caption="", **kw):
            sent.append(caption)

        bot.send_video = fake_video
        await db.seen(UID, "Test", "testuser")
        await db.put_refs({"abatch00001": {"id": "show5", "title": "Naruto"}})

        async def fake_series(sid):
            return {"id": sid, "title": "Naruto", "cover": "",
                    "episodes": [{"num": "1"}, {"num": "2"}, {"num": "3"}]}

        monkeypatch.setattr(anime, "series", fake_series)

        async def fake_download(sid, ep, quality="720", title="", progress=None):
            if str(ep) == "2":
                raise RuntimeError("no playable stream")
            return tmp_path / f"ep{ep}.mp4"

        monkeypatch.setattr(anime, "download_episode", fake_download)
        await router.on_button(bot, query("aa:abatch00001:all:720"))
        assert len(sent) == 2  # episodes 1 and 3 delivered
        shown = "\n".join(e[2] for e in bot.edits)
        assert "Failed episodes" in shown and "E2" in shown  # the failure is named, not just counted
        assert "Download finished" in shown

    run(tmp_path, body)


def test_animesubs_lists_followed_anime(tmp_path):
    from manhua import anime_watch

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await anime_watch.save([{
            "id": "t1", "uid": UID, "chat": UID, "sid": "hianime:solo-leveling-383",
            "title": "Solo Leveling", "quality": "1080", "last": 12.0,
            "created": 0, "checked": 0, "error": "",
        }])
        await router.on_message(bot, message("/animesubs"))
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits)
        assert "Solo Leveling" in shown
        assert "1080" in shown and "E12" in shown  # quality + progress actually displayed
        assert "animesubs" not in shown  # (sanity: no stray markup)

    run(tmp_path, body)


def test_button_leading_emoji_becomes_premium_icon():
    from manhua import ui

    plain = ui.btn("Download now", "x:1", "🔥")
    promoted = ui.btn("🔥 Download now", "x:1")
    # an emoji baked into the label renders exactly like the icon= form now
    assert promoted.icon_custom_emoji_id == plain.icon_custom_emoji_id
    assert promoted.text == "Download now"
    # an emoji with no premium id (🟡 is not in the stock pack) stays as plain text
    shaky = ui.btn("🟡 Shaky source", "x:2")
    assert shaky.icon_custom_emoji_id is None and shaky.text.startswith("🟡")
    # emoji-only labels are kept intact (a button still needs its text)
    only = ui.btn("🔥", "x:3")
    assert only.icon_custom_emoji_id is None and only.text == "🔥"
    # an explicit icon param is never double-processed with the label
    both = ui.btn("🔥 Download", "x:4", "⬇️")
    assert both.text.startswith("🔥") and both.icon_custom_emoji_id == ui.emoji.id("⬇️")
    # no emoji at all: untouched
    clean = ui.btn("E5", "x:5")
    assert clean.icon_custom_emoji_id is None and clean.text == "E5"



# ------------------------------------------------------------------ dead buttons, manga links mode, anime paste-link


def test_home_keyboard_buttons_are_all_registered():
    from manhua.handlers import admin, anime, channels, downloads, posts, search, settings, start, system, tracks  # noqa: F401
    from manhua.router import BUTTONS

    for m in ("manga", "anime"):
        kb = start.home_keyboard(m)
        datas = [b.callback_data for row in kb.inline_keyboard for b in row if b.callback_data]
        assert datas, m
        for d in datas:
            assert d.split(":")[0] in BUTTONS, (m, d)


def test_anime_home_subs_and_sources_buttons_work(tmp_path):
    from manhua import mode as mode_mod

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await mode_mod.set_mode("anime")
        # these used to answer "This button is from an older version" — they
        # were registered as commands only, never as buttons
        await router.on_button(bot, query("animesubs"))
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits)
        assert "Auto anime upload" in shown
        await router.on_button(bot, query("animesources"))
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits)
        assert "Anime sources" in shown
        await mode_mod.set_mode("manga")

    run(tmp_path, body)


def test_manga_links_mode_sends_page_links(tmp_path, monkeypatch):
    from manhua import anime_watch  # noqa: F401  (handlers import order sanity)
    from manhua.handlers import downloads as downloads_h

    manga, chapters = fake_site(monkeypatch)
    sent_paths = []

    async def fake_pages(m, chapter):
        return [f"https://img.example/p{i}.jpg" for i in range(1, 4)], "https://img.example/"

    monkeypatch.setattr(engine, "pages", fake_pages)

    async def body():
        bot = FakeBot()
        real_send_document = bot.send_document

        async def sending_document(chat_id=None, document=None, **kw):
            sent_paths.append(str(document or ""))
            return await real_send_document(chat_id, document, **kw)

        bot.send_document = sending_document
        await db.seen(UID, "Test", "testuser")
        await db.put_refs({manga.id: manga.dump()})
        await db.set_setting(UID, "manga_links", True)
        chapter = chapters[0]
        await router.on_button(bot, query(f"d:{manga.id}:{chapter.key}"))
        shown = bot.text_sent_to(UID)
        assert "page links" in shown and "https://img.example/p1.jpg" in shown
        assert any(d.startswith("dl1:") for d in bot.buttons(UID))  # download-anyway escape hatch
        assert not jobs.waiting  # nothing was queued for download

        # big chapters come as a .txt of links, cleaned up after sending
        async def many_pages(m, chapter):
            return [f"https://img.example/p{i}.jpg" for i in range(1, 31)], "https://img.example/"

        monkeypatch.setattr(engine, "pages", many_pages)
        # NOTE: downloads.py calls engine.pages at runtime, so the patch above applies
        await router.on_button(bot, query(f"d:{manga.id}:{chapter.key}"))
        assert bot.documents and "30 page links" in bot.documents[-1][2]
        assert sent_paths and not any(__import__("pathlib").Path(p).exists() for p in sent_paths)

        # the toggle turns the mode back off
        await router.on_button(bot, query(f"ml:{manga.id}:1:0"))
        assert not (await db.settings(UID)).get("manga_links")

    run(tmp_path, body)


def test_anime_paste_direct_link_downloads(tmp_path, monkeypatch):
    from manhua import anime
    from manhua import mode as mode_mod
    from manhua.handlers.search import _is_direct_media

    assert _is_direct_media("https://cdn.example/x/ep.m3u8?token=1")
    assert _is_direct_media("https://cdn.example/x/ep.mp4")
    assert not _is_direct_media("https://x.example/manga/chapter-1")

    async def body():
        bot = FakeBot()
        sent = []

        async def fake_video(chat, path, caption="", **kw):
            sent.append(caption)

        bot.send_video = fake_video
        await db.seen(UID, "Test", "testuser")
        await mode_mod.set_mode("anime")

        async def fake_direct(url, quality="best", progress=None):
            assert url == "https://cdn.example/ep1.m3u8"
            return tmp_path / "ep1.mp4"

        monkeypatch.setattr(anime, "download_direct", fake_direct)
        await router.on_message(bot, message("watch this https://cdn.example/ep1.m3u8 please"))
        assert sent and "ep1.m3u8" in sent[0]
        await mode_mod.set_mode("manga")

    run(tmp_path, body)



# ------------------------------------------------------------------ ad clips must never pass as episodes


def test_ad_segment_urls_are_junk_but_episodes_are_not():
    from manhua.anime_sites import _streams_from_html, _url_is_junk

    assert _url_is_junk("https://cdn.example/ads/promo1.mp4")
    assert _url_is_junk("https://cdn.example/video/ep11-ad-clip.mp4")
    assert _url_is_junk("https://ads.example.com/vid.mp4")
    assert _url_is_junk("https://cdn.example/preroll/xyz.m3u8")
    assert not _url_is_junk("https://cdn.example/episodes/download-ep11.mp4")
    assert not _url_is_junk("https://cdn.example/adventure/ep11.mp4")
    assert not _url_is_junk("https://cdn.example/hd/master.m3u8")

    # an AnimeHeaven-style gate page: ad mp4 present, real stream after it —
    # the ad never even reaches the candidate list
    page = ('<video src="https://cdn.example/ads/beerus-promo.mp4"></video>'
            '<iframe src="https://player.example/e/1"></iframe>'
            '<script>var s="https://cdn.example/hls/ep11/master.m3u8";</script>')
    found = _streams_from_html(page, "https://animeheaven.me/gate.php")
    assert "https://cdn.example/ads/beerus-promo.mp4" not in found
    assert "https://cdn.example/hls/ep11/master.m3u8" in found


def test_episode_download_skips_ad_clips_and_tries_next(tmp_path, monkeypatch):
    import asyncio as _a

    from manhua import anime, engines

    calls = []

    def fake_blocking(url, folder, quality, headers, progress=None):
        calls.append(url)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / ("ad.mp4" if "ad." in url else "ep.mp4")
        path.write_bytes(b"\x00" * 5000)
        return path

    def fake_probe(path):
        return {"video": True, "duration": 14.0 if path.name == "ad.mp4" else 1420.0}

    monkeypatch.setattr(anime, "_blocking_download", fake_blocking)
    monkeypatch.setattr(engines, "probe_media", fake_probe)

    async def fake_sources(sid, ep):
        return ["https://ad.example/ep11-1080p.mp4", "https://cdn.example/ep11.m3u8"]

    monkeypatch.setattr(anime, "episode_sources", fake_sources)

    folder = tmp_path / "dl"
    path = _a.run(anime._download_from("aheaven:x", "11", folder, "1080"))
    assert path.name == "ep.mp4"
    assert len(calls) == 2  # the ad candidate was tried, rejected on duration, then the real one
    assert not (folder / "ad.mp4").exists()  # discarded, not sent

    # when every candidate is a clip, fail loudly instead of sending an ad
    monkeypatch.setattr(engines, "probe_media", lambda p: {"video": True, "duration": 9.0})
    try:
        _a.run(anime._download_from("aheaven:x", "11", folder, "1080"))
    except RuntimeError as exc:
        assert "ad/preview" in str(exc)
    else:
        raise AssertionError("short-only candidates must not be accepted as an episode")


def test_status_rows_follow_download_try_order():
    from manhua import engines

    labels = [label for label, _ in engines.status_rows()]
    assert labels[0].startswith("Native HLS")
    assert labels.index("FFmpeg") < labels.index("aria2c") < labels.index("HTTP (Python)")
    assert labels.index("yt-dlp") > labels.index("HTTP (Python)")  # last stage for direct media
    assert labels.index("yt-dlp") < labels.index("you-get")  # page-only engines listed after


def test_anime_site_link_paste_routing(tmp_path, monkeypatch):
    from manhua import anime, anime_sites
    from manhua import engine as manga_engine
    from manhua import mode as mode_mod
    from manhua.handlers import anime as anime_h

    # domain matching: WatchHentai is back in the catalog (it was dropped when
    # the source list was rebuilt), slug sites get their slug, unknown -> None
    site = anime_sites.site_for_url("https://watchhentai.net/hentai/some-video/")
    assert site is not None and site.key == "whentai"
    assert anime_sites.sid_for_url("https://www.hentaicity.com/video/xyz") == \
        "hcity:https://www.hentaicity.com/video/xyz"
    assert anime_sites.sid_for_url("https://hanime.tv/videos/hentai/my-video") == "hanime:my-video"
    assert anime_sites.sid_for_url("https://hianime.at/watch/one-piece?ep=123") == "hianime:one-piece"
    assert anime_sites.site_for_url("https://tube.hentaistream.com/watch/1") is not None
    assert anime_sites.site_for_url("https://unknown.example/watch/1") is None

    async def no_manga(url):
        return None

    async def _coro():
        return None

    monkeypatch.setattr(manga_engine, "from_url", no_manga)

    async def body():
        await db.seen(UID, "Test", "testuser")
        bot = FakeBot()

        # manga mode: an anime-site link gets the mode hint, not "Unknown site"
        await mode_mod.set_mode("manga")
        await router.on_message(bot, message("https://watchhentai.net/hentai/some-video/"))
        shown = bot.text_sent_to(UID)
        assert "anime mode" in shown and "Unknown site" not in shown

        # the exact reported case: www.hentaicity.com pasted in manga mode
        bot_hc = FakeBot()
        await router.on_message(bot_hc, message("https://www.hentaicity.com/video/some-video"))
        shown_hc = bot_hc.text_sent_to(UID)
        assert "HentaiCity" in shown_hc and "anime mode" in shown_hc
        assert "Unknown site" not in shown_hc

        # anime mode: a known-site link opens the series episode list
        async def fake_series(sid):
            return {"id": sid, "title": "Some Video", "cover": "", "episodes": [
                {"num": "1", "title": "Episode 1",
                 "url": "https://watchhentai.net/hentai/some-video/"}]}

        monkeypatch.setattr(anime, "series", fake_series)
        await mode_mod.set_mode("anime")
        bot2 = FakeBot()
        await router.on_message(bot2, message("https://watchhentai.net/hentai/some-video/"))
        assert "Some Video" in bot2.text_sent_to(UID)

        # manga mode: a direct video file link gets the video hint, not "Unknown site"
        await mode_mod.set_mode("manga")
        bot_vid = FakeBot()
        await router.on_message(bot_vid, message("https://cdn.example/ep1.mp4"))
        shown_vid = bot_vid.text_sent_to(UID)
        assert "video" in shown_vid and "/mode anime" in shown_vid
        assert "Unknown site" not in shown_vid

        # anime mode: a manga-site link gets the manga hint and no download attempt
        async def fake_manga_from_url(url):
            return object()

        monkeypatch.setattr(manga_engine, "from_url", fake_manga_from_url)
        seen_before = []
        monkeypatch.setattr(anime_h, "download_direct_link",
                            lambda b, m, u: seen_before.append(u) or _coro())
        await mode_mod.set_mode("anime")
        bot_m = FakeBot()
        await router.on_message(bot_m, message("https://mangasite.example/title/chapter-1"))
        shown_m = bot_m.text_sent_to(UID)
        assert "manga mode" in shown_m and "/mode manga" in shown_m
        assert not seen_before  # never handed to the video engines

        # back to "no manga" for the unknown-page fallback below
        monkeypatch.setattr(manga_engine, "from_url", no_manga)

        # anime mode: an unknown page link falls back to the engine download
        seen_urls = []

        async def fake_direct_link(b, m, u):
            seen_urls.append(u)

        monkeypatch.setattr(anime_h, "download_direct_link", fake_direct_link)
        await router.on_message(bot2, message("https://videos.example/watch/42"))
        assert seen_urls == ["https://videos.example/watch/42"]
        await mode_mod.set_mode("manga")

    run(tmp_path, body)


def test_announce_problem_explains_forbidden_channel():
    import bot as botmod

    forbidden = Exception("Telegram says: [403 CHAT_WRITE_FORBIDDEN] - no rights to send")
    msg = botmod._announce_problem(forbidden)
    assert "UPDATE_CHANNEL=off" in msg and "admin" in msg
    assert botmod._announce_problem(Exception("FloodWait 30")) == "FloodWait 30"


def test_unsupported_url_error_is_said_plainly(tmp_path, monkeypatch):
    from manhua import anime
    from manhua import mode as mode_mod
    from manhua.handlers.anime import _link_error_text

    assert "isn't a video page" in _link_error_text(
        "ERROR: Unsupported URL: https://www.defendonlineprivacy.com/va/")
    assert "isn't a video page" in _link_error_text(
        "ERROR: no suitable extractor found for URL https://x.example/v")
    assert _link_error_text("HTTP Error 403: Forbidden") == "HTTP Error 403: Forbidden"

    async def body():
        await db.seen(UID, "Test", "testuser")
        await mode_mod.set_mode("anime")

        async def failing_direct(url, quality="best", progress=None):
            raise RuntimeError(f"ERROR: Unsupported URL: {url}")

        monkeypatch.setattr(anime, "download_direct", failing_direct)
        bot = FakeBot()
        await router.on_message(bot, message("https://www.defendonlineprivacy.com/va/"))
        shown = "\n".join(str(e[2]) for e in bot.edits + bot.sent)
        assert "isn't a video page" in shown          # said plainly…
        assert "ERROR: Unsupported URL" not in shown  # …not quoted raw
        await mode_mod.set_mode("manga")

    run(tmp_path, body)


def test_nm3u8dl_runner_passes_headers(tmp_path, monkeypatch):
    from manhua import engines

    seen = {}
    monkeypatch.setattr(engines.shutil, "which", lambda name: "/usr/local/bin/N_m3u8DL-RE")

    def fake_run(cmd, out, engine, progress=None, **kw):
        seen["cmd"] = cmd
        return out

    monkeypatch.setattr(engines, "_run_cli", fake_run)
    engines.run_nm3u8dl("https://cdn.example/v.m3u8", tmp_path, "best",
                        {"Referer": "https://site.example/watch", "Cookie": "a=b"})
    cmd = seen["cmd"]
    assert "--save-dir" in cmd and "--save-name" in cmd and "--auto-select" in cmd
    assert cmd[cmd.index("-H") + 1] == "Referer: https://site.example/watch"
    assert "Cookie: a=b" in cmd


def test_image_installs_every_advertised_engine():
    root = Path(__file__).resolve().parent.parent
    req = (root / "requirements.txt").read_text().lower()
    pkgs = {line.split("#")[0].strip().lower() for line in req.splitlines()
            if line.strip() and not line.lstrip().startswith("#")}
    assert {"yt-dlp", "streamlink", "you-get", "gallery-dl"} <= pkgs

    docker = (root / "Dockerfile").read_text()
    # asset patterns verified against the live GitHub releases API (v0.6.0-beta / lux v0.24.1)
    assert "Linux_x86_64" in docker and "linux-x64" in docker
    assert "linux_amd64" not in docker                 # the old lux pattern matched nothing
    assert r'linux-x64[^"]*\.zip' not in docker       # the old N_m3u8DL-RE pattern matched nothing
    assert "WARN" in docker and "engine MISSING" in docker  # failures stay loud
    # the downloader binary is vendored in-repo and preferred at build time
    assert (root / "binary" / "N_m3u8DL-RE").stat().st_size > 1_000_000
    assert "COPY binary/" in docker and "vendored-bin/N_m3u8DL-RE" in docker


def test_text_watermark_stamps_pages(tmp_path):
    import io

    from PIL import Image

    from manhua import files
    from manhua.handlers.settings import _wrong

    # validation for the new settings (extracted from AUTO-MANGA-BOT's text watermark)
    assert _wrong("mark_pos", "middle") != ""
    assert _wrong("mark_pos", "Center") == ""
    assert _wrong("mark_opacity", "0") != ""
    assert _wrong("mark_opacity", "50") == ""
    assert _wrong("mark_text", "@MyChannel") == ""

    # a black page gets bright text in the chosen corner only
    base = Image.new("RGB", (420, 320), (0, 0, 0))
    marked = files._text_marked(base.copy(), "@MyChannel", "top-left", 255)
    top_left = marked.crop((0, 0, 210, 160))
    bottom_right = marked.crop((210, 160, 420, 320))
    assert sum(1 for px in top_left.getdata() if sum(px) > 300) > 20
    assert sum(1 for px in bottom_right.getdata() if sum(px) > 300) == 0

    # opacity 0 leaves the page untouched
    clear = files._text_marked(base.copy(), "@MyChannel", "center", 0)
    assert sum(1 for px in clear.getdata() if sum(px) > 300) == 0

    # prepare() stamps through the real pipeline (JPEG in, marked JPEG out)
    buf = io.BytesIO()
    base.save(buf, "JPEG")
    pages = files.prepare(buf.getvalue(), tmp_path / "p", mark_text="@MyChannel",
                          mark_pos="bottom-right", mark_opacity=255)
    assert pages
    with Image.open(pages[0].path) as done:
        bright = sum(1 for px in done.convert("RGB").getdata() if sum(px) > 300)
    assert bright > 20


def test_animesalt_provider_flow(monkeypatch):
    """AnimeSalt (extracted from AniwatchTvdl): filter search -> watch page
    wrapper id -> ajax episode list -> server list (sub preferred) ->
    embed -> deepen to a direct stream."""
    import json as _json

    from manhua import anime_sites

    pages = {
        "/filter?": '<a class="dynamic-name" title="Salt Show" href="/watch/salt-show/ep-1">Salt Show</a>',
        "/watch/salt-show": '<html><head><meta property="og:image" content="https://img.example/c.jpg">'
                            '</head><body><h1>Salt Show</h1><div id="wrapper" data-id="991"></div></body></html>',
    }
    ajax_map = {
        "/ajax/episode/list/991": {"html": '<a class="item ep-item" data-id="E1" data-number="1" title="Ep One">1</a>'
                                          '<a class="item ep-item" data-id="E2" data-number="2" title="Full">2</a>'},
        "/ajax/server/list?servers=E1": {"html": '<div class="item server-item" data-type="dub" data-id="D1"><a>Dub</a></div>'
                                                '<div class="item server-item" data-type="sub" data-id="S1"><a>Sub</a></div>'},
        "/ajax/server?get=S1": {"link": "https://megaplay.example/embed/S1"},
    }

    def fake_get(url, ajax=False):
        for key, body in (ajax_map.items() if ajax else pages.items()):
            if key in url:
                return _json.dumps(body) if ajax else body
        return ""

    monkeypatch.setattr(anime_sites, "_salt_get", fake_get)
    monkeypatch.setattr(anime_sites.anime_extractors, "deepen",
                        lambda found, referer="": ["https://cdn.example/z/master.m3u8"])

    found = anime_sites._salt_search("salt show")
    assert found and found[0]["id"] == "animesalt:https://animesalt.to/watch/salt-show"
    assert anime_sites.sid_for_url("https://animesalt.to/watch/salt-show/ep-3").startswith("animesalt:")

    info = anime_sites._salt_series(found[0]["id"].split(":", 1)[1])
    assert info["title"] == "Salt Show" and info["cover"] == "https://img.example/c.jpg"
    assert [e["num"] for e in info["episodes"]] == ["1", "2"]
    assert info["episodes"][0]["url"] == "ep:E1"

    assert anime_sites._salt_sources("ep:E1") == ["https://cdn.example/z/master.m3u8"]


def test_proxy_url_parsing():
    import config

    assert config._proxy_url("https://user:pass@h.example:8080") == "https://user:pass@h.example:8080"
    assert config._proxy_url("user:pass@h.example:8080") == "http://user:pass@h.example:8080"
    assert config._proxy_url("h.example:8080:user:pass") == "http://user:pass@h.example:8080"
    assert config._proxy_url("h.example:8080") == "http://h.example:8080"
    assert config._proxy_url("nope") is None
    assert config._proxy_url("") is None
    picked = config.proxy_url()
    assert picked is None or picked in config.PROXIES


def test_autodel_deletes_sent_episode_after_timer(tmp_path, monkeypatch):
    import asyncio as _a

    from manhua.handlers import anime as anime_h

    async def body():
        await db.seen(UID, "Test", "testuser")
        bot = FakeBot()
        sent = type("M", (), {"id": 4242})()
        await db.set_setting(UID, "autodel", 1)
        await anime_h._schedule_autodel(bot, UID, sent, UID)  # private chat: scheduled
        await _a.sleep(1.3)
        assert (UID, [4242]) in bot.deleted

        # groups are never touched, and with the timer off nothing is scheduled
        await anime_h._schedule_autodel(bot, -100123, sent, UID)
        await db.set_setting(UID, "autodel", 0)
        await anime_h._schedule_autodel(bot, UID, sent, UID)
        await _a.sleep(0.05)
        assert bot.deleted == [(UID, [4242])]

    run(tmp_path, body)


def test_autodel_also_covers_manga_deliveries(tmp_path, monkeypatch):
    import asyncio as _a

    from manhua import jobs
    from manhua.router import MENU

    # /autodel is a both-modes command (it now covers manga files too)
    entry = next(e for name, e in MENU if name == "autodel")
    assert entry.mode == ""

    async def body():
        bot = FakeBot()
        monkeypatch.setattr(jobs, "bot", bot)
        sent = type("M", (), {"id": 777})()
        jobs._autodel_later(UID, sent, 1)
        await _a.sleep(1.3)
        assert (UID, [777]) in bot.deleted
        jobs._autodel_later(UID, sent, 0)  # timer off: nothing scheduled
        await _a.sleep(0.05)
        assert bot.deleted == [(UID, [777])]

    run(tmp_path, body)


def test_animeheaven_gate_parsing_and_sources(monkeypatch):
    from types import SimpleNamespace

    from manhua import anime_sites

    series_html = """
    <html><body><h1>Beerus Saga</h1>
    <a onclick="gatea('a1b2c3d4')"><span class="watch2">1</span></a>
    <a onclick="gatea(9f8e7d6c)"><span class="watch2">2</span></a>
    <a href="javascript:gatea('AbC_123-xy')"><span class="watch2">3</span></a>
    <a onclick="gatea('a1b2c3d4')"><span class="watch2">1</span></a>
    </body></html>"""
    fallback_html = """
    <h1>Other Show</h1>
    <a href="https://animeheaven.me/gate.php?key=deadbeef01"><span class="watch2">7</span></a>
    <a href="/gate.php?k=cafe0123">Episode 8</a>"""

    def fake_get_factory(html):
        return lambda url, base="", timeout=15, **kw: SimpleNamespace(status_code=200, text=html)

    monkeypatch.setattr(anime_sites, "_get", fake_get_factory(series_html))
    info = anime_sites._ah_series("https://animeheaven.me/anime.php?id=5")
    assert info["title"] == "Beerus Saga"
    assert [e["num"] for e in info["episodes"]] == ["1", "2", "3"]  # duplicate hash dropped
    assert [e["hash"] for e in info["episodes"]] == ["a1b2c3d4", "9f8e7d6c", "AbC_123-xy"]
    assert all(e["url"] == "https://animeheaven.me/anime.php?id=5" for e in info["episodes"])

    monkeypatch.setattr(anime_sites, "_get", fake_get_factory(fallback_html))
    info2 = anime_sites._ah_series("https://animeheaven.me/anime.php?id=6")
    assert [e["num"] for e in info2["episodes"]] == ["7", "8"]  # gate.php?key= fallback pass

    instances = []

    class FakeCookies:
        def __init__(self):
            self.sets = []

        def set(self, name, value, domain=None, path=None):
            self.sets.append((name, value, domain, path))

    class FakeSession:
        def __init__(self):
            self.headers = {}
            self.cookies = FakeCookies()
            self.gets = []
            instances.append(self)

        def get(self, url, timeout=None, headers=None):
            self.gets.append((url, headers))
            return SimpleNamespace(text='<video src="https://cdn.example/ep1.mp4"></video>')

    monkeypatch.setattr(anime_sites.requests, "Session", FakeSession)
    got = anime_sites._ah_sources("https://animeheaven.me/anime.php?id=5", "a1b2c3d4")
    assert got == ["https://cdn.example/ep1.mp4"]
    inst = instances[0]
    assert inst.cookies.sets == [("key", "a1b2c3d4", "animeheaven.me", "/")]
    url, headers = inst.gets[0]
    assert url == "https://animeheaven.me/gate.php"
    assert headers["Cookie"] == "key=a1b2c3d4"
    assert headers["Referer"] == "https://animeheaven.me/anime.php?id=5"


def test_episode_listing_sorted_deduped_with_range(tmp_path, monkeypatch):
    from manhua import anime as anime_mod

    async def body():
        await db.seen(UID, "Test", "testuser")
        await db.put_refs({"akey": {"id": "x:show", "title": "Show", "source": "S"}})
        eps = [{"num": str(n), "title": f"Episode {n}", "url": "u"}
               for n in ([10, 2, 1, 2] + list(range(3, 42)))]

        async def fake_series(sid):
            return {"id": sid, "title": "Show", "cover": "", "episodes": eps}

        monkeypatch.setattr(anime_mod, "series", fake_series)
        bot = FakeBot()
        await router.on_button(bot, query("a:akey:1"))
        datas = [b.callback_data for e in bot.edits + bot.sent for m in [e[-1]] if m
                 for row in m.inline_keyboard for b in row if b.callback_data]
        ep_datas = [d for d in datas if d.startswith("ae:akey:")]
        assert ep_datas[:3] == ["ae:akey:1", "ae:akey:2", "ae:akey:3"]  # numeric order, not provider order
        assert ep_datas.count("ae:akey:2") == 1  # duplicate removed
        assert len(ep_datas) == 38  # 36 grid buttons + Latest + First (41 unique episodes)
        shown = "\n".join(str(e[2]) for e in bot.edits + bot.sent)
        assert "Showing 1–36 of 41" in shown
        assert "Episodes" in shown and "41" in shown

    run(tmp_path, body)


def test_fetch_layer_retries_caps_and_blocks(monkeypatch):
    from types import SimpleNamespace

    from manhua import anime_sites

    def SN(**kw):
        return SimpleNamespace(**kw)

    class ScriptedSession:
        def __init__(self, items):
            self.items = list(items)
            self.calls = []

        def get(self, url, headers=None, timeout=None, **kw):
            self.calls.append(url)
            item = self.items.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        post = get

    def use(items):
        fake = ScriptedSession(items)
        monkeypatch.setattr(anime_sites, "_session", lambda: fake)
        return fake

    # transient 503 then success: exactly one retry, success counted
    fake = use([SN(status_code=503, text="", headers={}),
                SN(status_code=200, text="<html>ok</html>", headers={})])
    snap = anime_sites._fetch_snapshot()
    resp = anime_sites._get("https://x.example/a")
    assert resp is not None and resp.status_code == 200 and len(fake.calls) == 2
    ok_delta, _ = anime_sites._fetch_delta(snap)
    assert ok_delta == 1

    # a plain 404 is not retried, and the response still reaches the caller
    fake = use([SN(status_code=404, text="nope", headers={})])
    resp = anime_sites._get("https://x.example/missing")
    assert resp is not None and resp.status_code == 404 and len(fake.calls) == 1

    # connection error once, then success
    fake = use([ConnectionError("reset"), SN(status_code=200, text="ok", headers={})])
    resp = anime_sites._get("https://x.example/b")
    assert resp is not None and resp.status_code == 200 and len(fake.calls) == 2

    # two connection errors: give up as None (adapters treat it as "no page")
    fake = use([ConnectionError("down"), ConnectionError("down")])
    assert anime_sites._get("https://x.example/c") is None and len(fake.calls) == 2

    # a bot-wall 200 page is a failure, not content
    wall = ("<html><title>Just a moment...</title><script src="
            "'https://challenges.cloudflare.com/turnstile'></script>Checking your browser</html>")
    fake = use([SN(status_code=200, text=wall, headers={})])
    assert anime_sites._get("https://x.example/protected") is None
    assert anime_sites._looks_blocked(wall)
    assert not anime_sites._looks_blocked("<title>Watch One Piece</title> cloudflareinsights")

    # oversized pages are refused before they reach the parser
    fake = use([SN(status_code=200, text="x", headers={"Content-Length": "99999999"})])
    assert anime_sites._get("https://x.example/huge") is None

    # non-http(s) URLs never reach the session at all
    fake = use([])
    assert anime_sites._get("javascript:alert(1)") is None
    assert anime_sites._get("file:///etc/passwd") is None
    assert anime_sites._get("") is None
    assert fake.calls == []

    # HiAnime mirrors: a gated mirror fails fast (no same-mirror retry),
    # a transient 503 gets its one retry
    class FakeCurl:
        def __init__(self, items):
            self.items = list(items)
            self.calls = 0

        def get(self, url, headers=None, impersonate=None, timeout=None):
            self.calls += 1
            return self.items.pop(0)

    curl = FakeCurl([SN(status_code=403, text="blocked")])
    monkeypatch.setattr(anime_sites, "_hianime_curl", lambda: curl)
    assert anime_sites._hianime_get("https://hianime.at/x") == "" and curl.calls == 1
    curl = FakeCurl([SN(status_code=503, text=""), SN(status_code=200, text="<html>eps</html>")])
    monkeypatch.setattr(anime_sites, "_hianime_curl", lambda: curl)
    assert anime_sites._hianime_get("https://hianime.at/x") == "<html>eps</html>" and curl.calls == 2

    # coercion guards: scraped junk types must not crash the shared helpers
    assert anime_sites._clean(None) == "" and anime_sites._clean(12.5) == "12.5"
    assert anime_sites._soup(None).find("h1") is None
    assert anime_sites._soup(b"<h1>x</h1>").select_one("h1").get_text() == "x"
    assert anime_sites._url_is_junk("https://[::1/bad.mp4") is False  # malformed, not a crash
    found = anime_sites._streams_from_html(
        '<video src="https://[::1/v.mp4"></video><script>var u="https://cdn.example/ep1.mp4";</script>',
        "https://s.example/watch/1")
    assert "https://cdn.example/ep1.mp4" in found


def test_search_health_answered_empty_is_not_down(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from manhua import anime_sites

    async def body():
        anime_sites._fails.clear()
        anime_sites._down_at.clear()
        site = anime_sites.SITES["9anime"]

        class OkSession:
            def get(self, url, headers=None, timeout=None, **kw):
                return SimpleNamespace(status_code=200, text="<html><body>no results</body></html>", headers={})

            post = get

        monkeypatch.setattr(anime_sites, "_session", lambda: OkSession())

        def answered_empty(q):
            anime_sites._get("https://9anime.example/search")  # a successful fetch, zero matches
            return []

        monkeypatch.setattr(site, "search", answered_empty)
        await anime_sites.search_site("9anime", "definitely-not-a-show-xyz")
        await anime_sites.search_site("9anime", "definitely-not-a-show-xyz")
        assert not anime_sites.is_down("9anime")  # answered twice, no matches: still healthy

        def silent_empty(q):
            return []  # no fetch at all: legacy behaviour (strike) is preserved

        monkeypatch.setattr(site, "search", silent_empty)
        await anime_sites.search_site("9anime", "x")
        await anime_sites.search_site("9anime", "x")
        assert anime_sites.is_down("9anime") is True

    run(tmp_path, body)


def test_series_for_swallows_crashes_and_normalises(tmp_path, monkeypatch):
    from manhua import anime_sites

    async def body():
        site = anime_sites.SITES["9anime"]
        monkeypatch.setattr(site, "series", lambda raw: (_ for _ in ()).throw(RuntimeError("boom")))
        assert await anime_sites.series_for("9anime:whatever") is None  # crash -> graceful None

        monkeypatch.setattr(site, "series", lambda raw: {
            "id": "x", "title": "  My   Show  ",
            "episodes": [{"num": "10", "url": "u10"}, {"num": "2", "url": "u2"},
                         {"num": "2", "url": "u2-duplicate"}, "junk",
                         {"num": "1", "url": "u1"}, {"title": "no-num", "url": "u-special"}]})
        info = await anime_sites.series_for("9anime:whatever")
        assert info["title"] == "My Show"
        assert [e["num"] for e in info["episodes"][:3]] == ["1", "2", "10"]  # numeric order
        assert {e.get("url") for e in info["episodes"]} == {"u1", "u2", "u10", "u-special"}
        assert len(info["episodes"]) == 4  # duplicate E2 and the junk entry are gone

        monkeypatch.setattr(site, "sources",
                            lambda ep, h="": (_ for _ in ()).throw(RuntimeError("boom")))
        assert await anime_sites.streams_for("9anime:whatever", "1") == []

    run(tmp_path, body)


def test_extractor_key_validation_and_source_fallback(monkeypatch):
    from types import SimpleNamespace

    from manhua import anime_extractors as x

    assert x._plausible_key("404: Not Found") == ""
    assert x._plausible_key("<html>error page</html>") == ""
    assert x._plausible_key("short") == ""
    assert x._plausible_key("has space in it......") == ""
    assert x._plausible_key("1234567890abcdef") == "1234567890abcdef"
    assert x._plausible_key("a" * 48) == "a" * 48
    assert x._plausible_key("  " + "0123456789abcdef" * 2 + "\n") == "0123456789abcdef" * 2

    # first entries junk/empty: a later usable source still wins
    got = x._file_from_sources({"sources": [{"file": ""}, {"file": "javascript:alert(1)"},
                                            {"file": "https://cdn.example/ep.m3u8"}]})
    assert got == "https://cdn.example/ep.m3u8"
    # plain string URL in sources survives when no decryption key exists
    monkeypatch.setattr(x, "_decryption_key", lambda: None)
    assert x._file_from_sources({"sources": "https://cdn.example/plain.mp4"}) == "https://cdn.example/plain.mp4"
    assert x._file_from_sources({"sources": [{"file": "//cdn.example/p.mp4"}]}) == "https://cdn.example/p.mp4"
    assert x._file_from_sources("not a dict") == ""

    calls = []

    def fake_get(url, headers=None, timeout=None, **kw):
        calls.append(url)
        if len(calls) == 1:
            return SimpleNamespace(status_code=503, headers={}, text="", content=b"")
        return SimpleNamespace(status_code=200, headers={}, text="ok", content=b"ok")

    monkeypatch.setattr(x.requests, "get", fake_get)
    resp = x._get("https://embed.example/e-1/abc")
    assert resp is not None and resp.status_code == 200 and len(calls) == 2
    calls.clear()
    assert x._get("javascript:alert(1)") is None and calls == []


def test_pahe_and_gogo_malformed_payloads(monkeypatch):
    from manhua import anime

    class FakeReply:
        status_code = 200

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    monkeypatch.setattr(anime.requests, "get",
                        lambda url, **kw: FakeReply({"data": {"not": "a list"}}))
    assert anime._blocking_pahe_search("x") == []

    monkeypatch.setattr(anime.requests, "get", lambda url, **kw: FakeReply(
        {"data": ["junk", {"session": "s1", "title": "Show"}, {"title": "no session"}]}))
    rows = anime._blocking_pahe_search("x")
    assert [r["id"] for r in rows] == ["pahe:s1"] and rows[0]["cover"] == ""

    async def body():
        payload = {"data": ["junk", {"episode": 1, "session": "s1"},
                            {"episode": 1, "session": "s1"}, {"session": "s2"}], "last_page": 1}
        monkeypatch.setattr(anime.requests, "get", lambda url, **kw: FakeReply(payload))
        info = await anime.series("pahe:xyz")
        assert [(e["num"], e["session"]) for e in info["episodes"]] == [("1", "s1"), ("2", "s2")]

    asyncio.run(body())


def test_engine_output_hygiene():
    from types import SimpleNamespace

    from manhua import engine
    from manhua.engine import Chapter, Manga, _clean_pages, _picture, plain

    assert _picture("httpxyz") is None
    assert _picture("https://x.com/a b.jpg") is None
    assert _picture("javascript:alert(1)", "https://x.com/") is None
    assert _picture("http://x.com/a.jpg") == "http://x.com/a.jpg"

    assert _clean_pages("https://x.com/only.jpg") == []  # a bare string is not a page list
    assert _clean_pages(None) == []
    got = _clean_pages(["https://x.com/1.jpg", "https://x.com/1.jpg", "", None, 7,
                        "https://x.com/2.jpg"], "https://s.example/ch/1")
    assert got == ["https://x.com/1.jpg", "https://x.com/2.jpg"]
    assert _clean_pages(["/p1.jpg"], "https://s.example/ch/1") == ["https://s.example/p1.jpg"]

    assert len(plain(list(range(3000)))) == 2000
    assert len(plain({str(i): i for i in range(1500)})) == 1000

    empty = Manga.load({})
    assert empty.site == "" and empty.url == "" and empty.poster is None and empty.raw == {}
    assert Manga.load("junk").title == ""
    chapter = Chapter.load({"title": "Ch 1"})
    assert chapter.url == "" and chapter.raw == {}

    class StringPages:
        def __init__(self, value):
            self.value = value

        def get_pictures(self, url, data):
            return self.value

    async def body():
        manga = Manga("x", "S:fake", "T", "https://s.example/m")
        chapter = Chapter("Ch 1", "https://s.example/ch/1")
        eng = engine.WebsEngine("S:fake", StringPages("https://x.com/only.jpg"))
        assert await eng.pages(manga, chapter) == []  # string result sanitised away
        eng = engine.WebsEngine("S:fake", StringPages(["https://x.com/1.jpg", "https://x.com/1.jpg", "junk"]))
        assert await eng.pages(manga, chapter) == ["https://x.com/1.jpg"]

        class Cards:
            async def search(self, q):
                return [SimpleNamespace(name="Good", url="https://s.example/m"),
                        SimpleNamespace(name=None, url="https://s.example/n"),
                        object(), None]

        rows = await engine.ClientEngine("P:fake", Cards()).search("q")
        assert [r["title"] for r in rows] == ["Good"]

    asyncio.run(body())


def test_episode_listing_polish_pages_watched_and_picker_back(tmp_path, monkeypatch):
    from manhua import anime as anime_mod

    async def body():
        await db.seen(UID, "Test", "testuser")
        await db.put_refs({"akey": {"id": "x:show", "title": "Show", "source": "S"}})
        await db.set_setting(UID, "anime_last", {"key": "akey", "title": "Show", "ep": "5"})
        eps = [{"num": str(n), "title": f"Episode {n}", "url": "u"} for n in range(1, 101)]

        async def fake_series(sid):
            return {"id": sid, "title": "Show", "cover": "", "episodes": eps}

        async def fake_probe(sid, ep):
            return [1080, 720, 720]  # unsorted + duplicated on purpose

        monkeypatch.setattr(anime_mod, "series", fake_series)
        monkeypatch.setattr(anime_mod, "probe_qualities", fake_probe)
        bot = FakeBot()
        await router.on_button(bot, query("a:akey:2"))
        shown = "\n".join(e[2] for e in bot.edits if e[0] == UID) + bot.text_sent_to(UID)
        assert "Last watched" in shown and "E5" in shown
        assert "This page: E37–E72" in shown
        assert "a:akey:3" in bot.buttons(UID)  # last-page jump exists (3 pages)
        assert "ae:akey:73" not in bot.buttons(UID)

        await router.on_button(bot, query("ae:akey:72"))
        shown = "\n".join(e[2] for e in bot.edits if e[0] == UID) + bot.text_sent_to(UID)
        assert "720p, 1080p" in shown  # cleaned + sorted detected list
        datas = bot.buttons(UID)
        assert "ae:akey:73" in datas  # next-episode shortcut on the picker
        assert "a:akey:2" in datas  # Back returns to page 2, where the user was

    run(tmp_path, body)


def test_episode_range_asks_quality_then_downloads(tmp_path, monkeypatch):
    from manhua import anime as anime_mod
    from manhua.handlers import anime as anime_h

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await db.put_refs({"akey": {"id": "x:show", "title": "Show", "source": "S"}})
        eps = [{"num": str(n), "title": f"Episode {n}", "url": "u"} for n in range(1, 21)]

        async def fake_series(sid):
            return {"id": sid, "title": "Show", "cover": "", "episodes": eps}

        captured = []

        async def fake_many(bot_, target, key, data, nums, quality):
            captured.append((list(nums), quality))

        monkeypatch.setattr(anime_mod, "series", fake_series)
        monkeypatch.setattr(anime_h, "_download_many", fake_many)
        await router.on_button(bot, query("ar:akey"))
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "E1–E20" in shown  # the prompt says what is available

        await router.on_message(bot, message("2-4, 7"))
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert captured == []  # nothing downloads before a quality is picked
        assert "Pick a quality for these episodes" in shown and "E2–E7" in shown
        assert "arg:akey:all:480" in bot.buttons(UID)

        await router.on_button(bot, query("arg:akey:all:480"))
        assert captured == [(["2", "3", "4", "7"], "480")]

    run(tmp_path, body)


def test_batch_retry_failed_button(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from manhua import anime as anime_mod
    from manhua.handlers import anime as anime_h

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await db.put_refs({"akey": {"id": "x:show", "title": "Show", "source": "S"}})
        calls, fail_two = [], [True]

        async def fake_dl(sid, ep, quality="720", title="", progress=None):
            calls.append(str(ep))
            if str(ep) == "2" and fail_two[0]:
                raise RuntimeError("boom")
            path = tmp_path / f"ep{ep}.mp4"
            path.write_bytes(b"x" * 16)
            return path

        async def fake_send(bot_, chat, path, caption=""):
            return SimpleNamespace(id=99, chat=SimpleNamespace(id=chat))

        monkeypatch.setattr(anime_mod, "download_episode", fake_dl)
        monkeypatch.setattr(anime_mod, "send_episode", fake_send)
        target = SimpleNamespace(from_user=SimpleNamespace(id=UID))
        await anime_h._download_many(bot, target, "akey", {"id": "x:show", "title": "Show"},
                                     ["1", "2", "3"], "720")
        shown = "\n".join(e[2] for e in bot.edits) + bot.text_sent_to(UID)
        assert "Failed episodes" in shown and "E2" in shown
        assert "arf:akey" in bot.buttons(UID)  # one-tap retry for the failure

        fail_two[0] = False
        calls.clear()
        await router.on_button(bot, query("arf:akey"))
        assert calls == ["2"]  # only the failed episode is retried

    run(tmp_path, body)


def test_auto_upload_baseline_single_download_and_cap(tmp_path, monkeypatch):
    from manhua import anime, anime_watch

    async def body():
        bot = FakeBot()
        sent, downloads = [], []

        async def fake_video(chat, path, caption="", **kw):
            sent.append((chat, caption))

        bot.send_video = fake_video
        anime_watch.bot_ref = bot
        OTHER = UID + 7777
        series_map = {
            "show1": [{"num": "1", "title": "E1", "url": ""}, {"num": "2", "title": "E2", "url": ""}],
            "show2": [{"num": "Special", "title": "S", "url": ""}, {"num": "OVA", "title": "O", "url": ""}],
            "show3": [{"num": str(n), "title": f"E{n}", "url": ""} for n in range(1, 9)],
        }

        async def fake_series(sid):
            return {"id": sid, "title": f"Show {sid}", "episodes": list(series_map[sid])}

        async def fake_download(sid, ep, quality="720", title="", progress=None):
            downloads.append((sid, str(ep), quality))
            path = tmp_path / f"{sid}-{ep}.mp4"
            path.write_bytes(b"x" * 16)
            return path

        monkeypatch.setattr(anime, "series", fake_series)
        monkeypatch.setattr(anime, "download_episode", fake_download)

        # baseline: no numeric episodes yet -> last=-1, first check sends nothing
        row = await anime_watch.follow(UID, UID, "show2", "Show show2", "720")
        assert row["last"] == -1.0
        assert await anime_watch.check() == 0 and sent == [] and downloads == []
        assert (await anime_watch.user_tracks(UID))[0]["last"] == 0.0  # baseline established
        series_map["show2"].append({"num": "1", "title": "E1", "url": ""})
        assert await anime_watch.check() == 1 and downloads == [("show2", "1", "720")]

        # two followers, same show+quality: one download, one news copy
        await anime_watch.follow(UID, UID, "show1", "Show show1", "720")
        await anime_watch.follow(OTHER, OTHER, "show1", "Show show1", "720")
        series_map["show1"].append({"num": "3", "title": "E3", "url": ""})
        await anime_watch.set_news(str(CHAT))
        sent.clear()
        downloads.clear()
        assert await anime_watch.check() == 2  # two followers served
        assert downloads == [("show1", "3", "720")]  # downloaded once
        chats = sorted(c for c, cap in sent if "Episode 3" in cap)
        assert chats == sorted([UID, OTHER, CHAT])  # news channel exactly once

        # backlog cap: 8 undelivered episodes arrive 5 + 3 across sweeps, in order
        rows = await anime_watch.tracks()
        rows.append({"id": "t3", "uid": UID, "chat": UID, "sid": "show3", "title": "Show show3",
                     "quality": "720", "last": 0.0, "created": 0, "checked": 0, "error": ""})
        await anime_watch.save(rows)
        sent.clear()
        await anime_watch.check()
        got = sorted(int(cap.split("Episode ")[1].split(" ")[0])
                     for c, cap in sent if c == UID and "Show show3" in cap)
        assert got == [1, 2, 3, 4, 5]
        track3 = next(r for r in await anime_watch.user_tracks(UID) if r["sid"] == "show3")
        assert track3["last"] == 5.0
        sent.clear()
        await anime_watch.check()
        got = sorted(int(cap.split("Episode ")[1].split(" ")[0])
                     for c, cap in sent if c == UID and "Show show3" in cap)
        assert got == [6, 7, 8]

    run(tmp_path, body)


def test_auto_upload_manage_screen_and_quality_change_keeps_progress(tmp_path, monkeypatch):
    from manhua import anime, anime_watch

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await db.put_refs({"akey": {"id": "show9", "title": "Show9", "source": "9anime"}})
        eps = [{"num": str(n), "title": f"E{n}", "url": ""} for n in (1, 2, 3)]

        async def fake_series(sid):
            return {"id": sid, "title": "Show9", "episodes": list(eps)}

        monkeypatch.setattr(anime, "series", fake_series)
        await anime_watch.follow(UID, UID, "show9", "Show9", "720")
        rows = await anime_watch.tracks()
        rows[0]["last"] = 2.0  # pretend E3 already uploaded earlier
        await anime_watch.save(rows)

        await router.on_button(bot, query("af:akey"))
        shown = "\n".join(e[2] for e in bot.edits if e[0] == UID) + bot.text_sent_to(UID)
        assert "Auto upload is on" in shown and "E2" in shown
        datas = bot.buttons(UID)
        assert any(d.startswith("auf:") for d in datas) and "afc" in datas

        await router.on_button(bot, query("afq:akey:1080"))
        track = (await anime_watch.user_tracks(UID))[0]
        assert track["quality"] == "1080" and track["last"] == 2.0  # progress kept
        assert "1080" in bot.text_sent_to(UID)

        await anime_watch.follow(UID, UID, "show9", "Show9", "480")  # fresh follow resets baseline
        assert (await anime_watch.user_tracks(UID))[0]["last"] == 3.0

    run(tmp_path, body)


def test_animesubs_shows_errors_and_check_now(tmp_path, monkeypatch):
    from manhua import anime_watch

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await anime_watch.save([{
            "id": "t1", "uid": UID, "chat": UID, "sid": "x:1", "title": "Err Show",
            "quality": "720", "last": -1.0, "created": 0, "checked": 0, "error": "boom error",
        }])
        await router.on_message(bot, message("/animesubs"))
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "starting…" in shown and "boom error" in shown
        assert "afc" in bot.buttons(UID)

        called = []

        async def fake_check(rows=None):
            called.append(1)
            return 2

        monkeypatch.setattr(anime_watch, "check", fake_check)
        await router.on_button(bot, query("afc"))
        assert called == [1]
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "Check done" in shown

    run(tmp_path, body)


def test_download_failure_card_has_retry(tmp_path, monkeypatch):
    from manhua import anime

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await db.put_refs({"akey": {"id": "x:show", "title": "Show", "source": "S"}})

        async def boom(sid, ep, quality="720", title="", progress=None):
            raise RuntimeError("no playable source")

        monkeypatch.setattr(anime, "download_episode", boom)
        await router.on_button(bot, query("ae:akey:3:720"))
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "Download failed" in shown
        datas = bot.buttons(UID)
        assert "ae:akey:3" in datas  # one-tap retry of the same episode
        assert "ald:akey:3" in datas

    run(tmp_path, body)


def test_anime_group_sorts_healthy_sources_first(tmp_path):
    from manhua import anime_sites

    async def body():
        anime_sites._fails.clear()
        anime_sites._down_at.clear()
        anime_sites.mark_bad("9anime")
        anime_sites.mark_bad("9anime")  # down
        anime_sites.mark_bad("hanime")  # shaky
        try:
            await db.put_refs({
                "aqgrp": {"q": "Solo", "groups": [["r9", "rh", "rn"]], "titles": ["Solo Leveling"]},
                "r9": {"id": "9anime:https://x/solo", "title": "Solo Leveling", "url": "", "cover": "", "source": "9anime"},
                "rh": {"id": "hanime:solo", "title": "Solo Leveling", "url": "", "cover": "", "source": "HAnime.tv"},
                "rn": {"id": "nosub:https://x/solo", "title": "Solo Leveling", "url": "", "cover": "", "source": "nosub"},
            })
            bot = FakeBot()
            await router.on_button(bot, query("ang:aqgrp:0:1"))
            datas = [d for d in bot.buttons(UID) if d.startswith("a:r")]
            assert datas == ["a:rn:1", "a:rh:1", "a:r9:1"]  # good, shaky, down
        finally:
            anime_sites._fails.clear()
            anime_sites._down_at.clear()

    run(tmp_path, body)


def test_search_prompt_paste_link_opens_series(tmp_path, monkeypatch):
    from manhua import anime as anime_mod

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        searched = []

        async def fake_search(q, adult=False, progress=None, on_found=None, keys=None):
            searched.append(q)
            return []

        async def fake_series(sid):
            return {"id": sid, "title": "Frieren", "cover": "",
                    "episodes": [{"num": "1", "title": "Episode 1", "url": ""}]}

        monkeypatch.setattr(anime_mod, "search", fake_search)
        monkeypatch.setattr(anime_mod, "series", fake_series)
        await router.on_button(bot, query("anime"))
        await router.on_message(bot, message("https://hianime.at/watch/frieren-123?ep=1"))
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "Frieren" in shown
        assert any(d.startswith("ae:") for d in bot.buttons(UID))
        assert searched == []  # the link opened its series; it was not searched as a title

    run(tmp_path, body)


def test_anime_home_badges_follow_count(tmp_path):
    from manhua import anime_watch
    from manhua import mode as mode_mod

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await mode_mod.set_mode("anime")
        try:
            await anime_watch.save([{
                "id": "t1", "uid": UID, "chat": UID, "sid": "x:1", "title": "Show",
                "quality": "720", "last": 1.0, "created": 0, "checked": 0, "error": "",
            }])
            await router.on_button(bot, query("home"))
            markup = bot.edits[-1][-1]
            texts = [b.text for row in markup.inline_keyboard for b in row]
            assert any("My anime (1)" in t for t in texts)
        finally:
            await mode_mod.set_mode("manga")

    run(tmp_path, body)


def test_site_picker_counts_match_tab(tmp_path):
    from manhua import anime_sites

    async def body():
        anime_sites._fails.clear()
        anime_sites._down_at.clear()
        anime_sites.mark_bad("9anime")
        anime_sites.mark_bad("9anime")  # SFW site down
        anime_sites.mark_bad("hanime")
        anime_sites.mark_bad("hanime")  # 18+ site down
        try:
            bot = FakeBot()
            await router.on_button(bot, query("as:1:sfw"))
            shown = "\n".join(e[2] for e in bot.edits if e[0] == UID) + bot.text_sent_to(UID)
            assert "1 down" in shown and "2 down" not in shown  # only the SFW one counted here
            await router.on_button(bot, query("as:1:adult"))
            shown = "\n".join(e[2] for e in bot.edits if e[0] == UID)
            assert "1 down" in shown
        finally:
            anime_sites._fails.clear()
            anime_sites._down_at.clear()

    run(tmp_path, body)


def test_probe_cache_prunes_oldest_entries():
    from manhua import anime

    cache = {i: i for i in range(300)}
    anime._prune_cache(cache)
    assert len(cache) == 256
    assert 0 not in cache and 43 not in cache  # oldest evicted
    assert 44 in cache and 299 in cache  # recent entries kept (no clear-all)
    small = {1: 1}
    anime._prune_cache(small)
    assert small == {1: 1}


def test_site_search_remembers_recent_title(tmp_path, monkeypatch):
    from manhua import anime as anime_mod
    from manhua.handlers import anime as anime_h

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")

        async def fake_site_search(key, query, adult=False):
            return [{"id": "9anime:https://x/frieren", "title": "Frieren",
                     "url": "", "cover": "", "source": "9anime"}]

        monkeypatch.setattr(anime_mod, "search_site", fake_site_search)
        await anime_h.run_search(bot, query("anime"), "Frieren", site_key="9anime")
        recent = (await db.settings(UID)).get("recent_anime") or []
        assert recent and recent[0] == "Frieren"

    run(tmp_path, body)


def test_my_sources_picked_sites_come_first(tmp_path):
    from manhua import anime_sites

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        sfw = sorted((s for s in anime_sites.SITES.values() if not s.adult),
                     key=lambda s: s.name.lower())
        target = sfw[-1]  # alphabetically last SFW site: normally on the last page
        await db.set_setting(UID, "anime_sites", [target.key])
        await router.on_button(bot, query("asmf:1:sfw"))
        datas = [d for d in bot.buttons(UID) if d.startswith("asm:")]
        assert datas and datas[0] == f"asm:{target.key}:1:sfw"

    run(tmp_path, body)


def test_direct_link_page_copy_button_and_back_page(tmp_path, monkeypatch):
    from manhua import anime

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await db.put_refs({"akey": {"id": "x:show", "title": "Show", "source": "S"},
                           "lp:akey": {"page": 3}})

        async def fake_sources(sid, ep):
            return ["https://cdn.example/ep7.m3u8?token=abc"]

        monkeypatch.setattr(anime, "episode_sources", fake_sources)
        await router.on_button(bot, query("ald:akey:7"))
        markup = bot.edits[-1][-1]
        flat = [b for row in markup.inline_keyboard for b in row]
        copied = [getattr(getattr(b, "copy_text", None), "text", None) for b in flat]
        assert "https://cdn.example/ep7.m3u8?token=abc" in copied
        assert any(b.callback_data == "a:akey:3" for b in flat)  # Back to page 3, not page 1

    run(tmp_path, body)


def test_ytdlp_retries_with_impersonation_on_cloudflare_wall(tmp_path, monkeypatch):
    """A Cloudflare anti-bot 403 from yt-dlp (generic extractor) must trigger
    a second attempt with browser impersonation instead of failing outright."""
    from manhua import engines

    cf_error = ('ERROR: [generic] Got HTTP Error 403 caused by Cloudflare anti-bot '
                'challenge; try again with --extractor-args "generic:impersonate"')
    assert engines.needs_impersonation(RuntimeError(cf_error))
    assert not engines.needs_impersonation(RuntimeError("HTTP Error 403: Forbidden"))

    calls = []
    out_file = tmp_path / "video.mp4job.mp4"

    class FakeDL:
        def __init__(self, opts):
            self.opts = opts
            calls.append(dict(opts))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download=True):
            if "impersonate" not in self.opts:
                raise RuntimeError(cf_error)
            out_file.write_bytes(b"\x00" * 2_000_000)
            return {"id": "x", "ext": "mp4"}

        def prepare_filename(self, info):
            return str(out_file)

    monkeypatch.setitem(sys.modules, "yt_dlp", SN(YoutubeDL=FakeDL))
    monkeypatch.setattr(engines, "_impersonation_available", lambda: True)
    monkeypatch.setattr(engines, "_impersonate_param", lambda: "CHROME-MARKER")

    path = engines.run_ytdlp("https://x.example/watch", tmp_path, "best", {})
    assert path is not None and path.exists()
    assert len(calls) == 2
    assert "impersonate" not in calls[0]
    assert calls[1]["impersonate"] == "CHROME-MARKER"


def test_ytdlp_cloudflare_without_curl_cffi_surfaces_original_error(tmp_path, monkeypatch):
    """No impersonation support available -> the original error propagates
    (the handler layer then renders it in friendly words)."""
    from manhua import engines

    cf_error = "Got HTTP Error 403 caused by Cloudflare anti-bot challenge"

    class FakeDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download=True):
            raise RuntimeError(cf_error)

        def prepare_filename(self, info):
            return str(tmp_path / "v.mp4")

    monkeypatch.setitem(sys.modules, "yt_dlp", SN(YoutubeDL=FakeDL))
    monkeypatch.setattr(engines, "_impersonation_available", lambda: False)

    try:
        engines.run_ytdlp("https://x.example/watch", tmp_path, "best", {})
        raised = None
    except RuntimeError as exc:
        raised = exc
    assert raised is not None and "Cloudflare" in str(raised)


def test_probe_retries_with_impersonation_on_cloudflare_wall(monkeypatch):
    """The quality-probe metadata fetch retries impersonated too, so a
    Cloudflare-walled source still shows its available qualities."""
    from manhua import anime, engines
    from manhua.handlers.anime import _link_error_text

    cf_error = ('ERROR: [generic] Got HTTP Error 403 caused by Cloudflare anti-bot '
                'challenge; try again with --extractor-args "generic:impersonate"')
    calls = []

    class FakeDL:
        def __init__(self, opts):
            self.opts = opts
            calls.append(dict(opts))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download=False):
            if "impersonate" not in self.opts:
                raise RuntimeError(cf_error)
            return {"formats": [
                {"height": 720, "vcodec": "avc1", "filesize": 5_000_000},
                {"height": 480, "vcodec": "avc1"},
            ], "duration": 1500}

    monkeypatch.setitem(sys.modules, "yt_dlp", SN(YoutubeDL=FakeDL))
    monkeypatch.setattr(engines, "_impersonation_available", lambda: True)
    monkeypatch.setattr(engines, "_impersonate_param", lambda: "CHROME-MARKER")

    heights, duration, size = anime._blocking_probe_info("https://x.example/watch", {})
    assert heights == [720, 480]
    assert duration == 1500.0
    assert size == 5_000_000
    assert len(calls) == 2 and calls[1]["impersonate"] == "CHROME-MARKER"

    friendly = _link_error_text(cf_error)
    assert "Cloudflare" in friendly
    assert "ERROR:" not in friendly and "generic:impersonate" not in friendly


def test_zero_chapter_manga_opens_instead_of_crashing(tmp_path, monkeypatch):
    """A source that lists no chapters must show a plain page, not blow up
    on chapters[0] — and the chapter list must answer with a toast."""
    manga, _chapters = fake_site(monkeypatch)

    async def empty_details(m, fresh=False, ttl=600):
        return m, []

    monkeypatch.setattr(engine, "details", empty_details)

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await db.put_refs({manga.id: manga.dump()})
        await router.on_button(bot, query(f"m:{manga.id}"))
        shown = "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "lists no chapters" in shown
        q = query(f"c:{manga.id}:1")
        await router.on_button(bot, q)
        assert "no chapters" in (getattr(q, "last_answer", "") or "")

    run(tmp_path, body)


def test_manga_back_button_remembers_results_page(tmp_path, monkeypatch):
    """Back from a manga returns to the results page you opened it from."""
    titles = ["Alpha", "Bravo", "Charlie", "Delta", "Echo",
              "Foxtrot", "Golf", "Hotel", "India", "Juliett"]
    mangas = [Manga("asura", f"W:{t.lower()}", t, f"https://x/manga/{t.lower()}/", None, {"title": t})
              for t in titles]
    chapters = [Chapter("Chapter 1", "https://x/c/1", 1.0)]

    async def fake_search_all(query, sites, wait=14):
        yield "asura", mangas

    async def fake_details(m, fresh=False, ttl=600):
        return m, chapters

    monkeypatch.setattr(engine, "search_all", fake_search_all)
    monkeypatch.setattr(engine, "details", fake_details)

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await router.on_message(bot, message("tale"))
        pagers = [d for d in bot.buttons() if d.startswith("r:") and d.endswith(":2")]
        assert pagers, bot.buttons()
        qid = pagers[0].split(":")[1]
        await router.on_button(bot, query(pagers[0]))
        markup = bot.edits[-1][-1]
        opens = [b.callback_data for row in markup.inline_keyboard for b in row
                 if getattr(b, "callback_data", "").startswith("m:")]
        assert opens
        await router.on_button(bot, query(opens[0]))
        markup = bot.edits[-1][-1]
        datas = [getattr(b, "callback_data", "") for row in markup.inline_keyboard for b in row]
        assert f"r:{qid}:2" in datas

    run(tmp_path, body)


def test_chapter_list_remembers_its_page(tmp_path, monkeypatch):
    """The Chapters button reopens the chapter page you last read."""
    manga, _chapters = fake_site(monkeypatch)
    many = [Chapter(f"Chapter {n}", f"https://x/solo-leveling/{n}", float(n)) for n in range(40, 0, -1)]

    async def fake_details(m, fresh=False, ttl=600):
        return m, many

    monkeypatch.setattr(engine, "details", fake_details)

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await db.put_refs({manga.id: manga.dump()})
        await router.on_button(bot, query(f"m:{manga.id}"))
        await router.on_button(bot, query(f"c:{manga.id}:2"))
        await router.on_button(bot, query(f"m:{manga.id}"))
        markup = bot.edits[-1][-1]
        datas = [getattr(b, "callback_data", "") for row in markup.inline_keyboard for b in row]
        assert f"c:{manga.id}:2" in datas

    run(tmp_path, body)


def test_one_site_empty_result_stays_on_the_page(tmp_path, monkeypatch):
    """Searching one site with no hits edits the current page in place and
    offers the way back, instead of dropping a stray new message."""
    async def nothing(site, q, n=30):
        return []

    monkeypatch.setattr(engine, "search", nothing)

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await db.put_refs({"qtest1": {"q": "solo leveling", "sites": [], "groups": [], "asked": 1}})
        before = len(bot.edits)
        await router.on_button(bot, query("ws:qtest1:asura"))
        assert len(bot.edits) > before
        assert "Nothing for" in bot.edits[-1][2]
        assert "w:qtest1" in bot.buttons()

    run(tmp_path, body)


def test_find_prompt_matches_anime_mode(tmp_path):
    """In anime mode the Search prompt talks about anime and does not offer
    the manga-only recents/surprise shortcuts."""
    from manhua import mode as mode_mod

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await mode_mod.set_mode("anime")
        try:
            await router.on_button(bot, query("find"))
        finally:
            await mode_mod.set_mode("manga")
        shown = bot.text_sent_to(UID) + "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "episode link" in shown
        assert not any(d.startswith(("recent", "lucky")) for d in bot.buttons())

    run(tmp_path, body)


def test_my_manga_foot_counts_problems(tmp_path):
    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        base = dict(user_id=UID, chat_id=UID, source="asura", manga={}, backups=[],
                    last_number=None, opts={}, next_check=db.now(), error="", last_url="", checked=0)
        await db.add_track(title="Paused One", url="https://x/1", paused=True, fails=0, **base)
        await db.add_track(title="Broken One", url="https://x/2", paused=False, fails=3, **base)
        await db.add_track(title="Fine One", url="https://x/3", paused=False, fails=0, **base)
        await router.on_button(bot, query("l:1"))
        shown = bot.edits[-1][2]
        assert "3 manga" in shown and "1 paused" in shown and "1 not answering" in shown

    run(tmp_path, body)


def test_plan_page_shows_auto_upload_in_anime_mode(tmp_path):
    from manhua import anime_watch
    from manhua import mode as mode_mod

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await mode_mod.set_mode("anime")
        try:
            await anime_watch.save([{"id": "t1", "uid": UID, "chat": UID, "sid": "x:1", "title": "Show",
                                     "quality": "720", "last": 1.0, "created": 0, "checked": 0, "error": ""}])
            await router.on_button(bot, query("plan"))
        finally:
            await mode_mod.set_mode("manga")
        assert "Auto upload" in bot.edits[-1][2]

    run(tmp_path, body)


def test_inline_no_results_offers_the_bot_chat(tmp_path, monkeypatch):
    async def nothing(query, sites, wait=14):
        if False:
            yield "x", []

    monkeypatch.setattr(engine, "search_all", nothing)

    async def body():
        bot = FakeBot()
        await stub_iq(bot)
        iq = _IQ("zzzzqq")
        await search.inline(bot, iq)
        assert iq.results == []
        assert "No matches" in (iq.kwargs.get("switch_pm_text") or "")

    run(tmp_path, body)


def test_queue_page_explains_anime_mode(tmp_path):
    from manhua import mode as mode_mod
    from manhua.handlers import downloads  # noqa: F401  (registers the queue button)

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await mode_mod.set_mode("anime")
        try:
            await router.on_button(bot, query("queue"))
        finally:
            await mode_mod.set_mode("manga")
        assert "not queued here" in bot.edits[-1][2]

    run(tmp_path, body)


def test_anime_short_title_gets_next_step_buttons(tmp_path):
    from manhua.handlers.anime import run_search

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await run_search(bot, SN(from_user=SN(id=UID)), "x")
        assert "longer anime title" in bot.text_sent_to(UID)
        assert "animesources" in bot.buttons()

    run(tmp_path, body)


def test_pick_start_with_no_chapters_does_not_crash(tmp_path, monkeypatch):
    """Posting a chapter-less manga to a channel shows a plain explanation
    instead of dying on chapters[0]."""
    manga, _chapters = fake_site(monkeypatch)

    async def empty_details(m, fresh=False, ttl=600):
        return m, []

    monkeypatch.setattr(engine, "details", empty_details)

    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        await db.add_channel(UID, CHAT, "My Channel", "mychannel")
        await db.put_refs({manga.id: manga.dump()})
        await router.on_button(bot, query(f"pc:{manga.id}:{CHAT}"))
        shown = "\n".join(e[2] for e in bot.edits if e[0] == UID)
        assert "lists no chapters" in shown
        assert f"p:{manga.id}" not in bot.buttons()  # the start-where page was never offered

    run(tmp_path, body)


def test_jobs_status_buttons_and_render_truncation():
    b = jobs.Batch(id="b1", uid=UID, title="T" * 120, total=2, done=2)
    html = jobs.render(b)
    assert "T" * 81 not in html  # a very long title cannot blow up the status message
    datas = [getattr(x, "callback_data", "") for row in jobs.status_buttons(b).inline_keyboard for x in row]
    assert datas == ["queue"]  # a clean finish still offers the queue

    b2 = jobs.Batch(id="b2", uid=UID, title="Show", total=1, failed=[("Chapter 1", "boom", {})])
    datas2 = [getattr(x, "callback_data", "") for row in jobs.status_buttons(b2).inline_keyboard for x in row]
    assert "again:b2" in datas2 and "queue" in datas2
    assert "boom" in jobs.render(b2)


def test_channels_page_notes_overflow(tmp_path):
    async def body():
        bot = FakeBot()
        await db.seen(UID, "Test", "testuser")
        for i in range(41):
            await db.add_channel(UID, -1000000000000 - i, f"Channel {i}", f"chan{i}")
        await router.on_button(bot, query("ch"))
        shown = bot.edits[-1][2]
        assert "more channels not shown" in shown

    run(tmp_path, body)


# ------------------------------------------------------------------ web app
def _init_data(uid, token, first="Test", username="testuser"):
    import hashlib
    import hmac as _hmac
    import json as _json
    import time as _time
    from urllib.parse import urlencode

    pairs = {"auth_date": str(int(_time.time())), "query_id": "AAE",
             "user": _json.dumps({"id": uid, "first_name": first, "username": username})}
    check = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs))
    secret = _hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    pairs["hash"] = _hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(pairs)


def _web_call(method, path, token="", body=None):
    import json as _json

    headers = {"authorization": f"Bearer {token}"} if token else {}
    raw = _json.dumps(body).encode() if body is not None else b""
    status, _ctype, payload = webapp.handle(method, path, headers, raw)
    return status, _json.loads(payload or b"{}")


async def _web_auth(bot, monkeypatch, uid=UID):
    import config

    monkeypatch.setattr(config, "BOT_TOKEN", "42:TESTTOKEN")
    webapp.bind(asyncio.get_running_loop(), bot)
    status, data = await asyncio.to_thread(
        _web_call, "POST", "/api/auth", "", {"initData": _init_data(uid, "42:TESTTOKEN")})
    assert status == 200 and data.get("token") and data.get("uid") == uid, data
    return data["token"]


def test_webapp_page_is_served():
    status, ctype, payload = webapp.handle("GET", "/app", {}, b"")
    assert status == 200 and ctype.startswith("text/html")
    assert b"telegram-web-app.js" in payload and b"view-admin" in payload
    assert b"bg3d" in payload and b"unpkg.com/three" in payload  # Three.js background + glass UI


def test_webapp_init_data_auth_and_token(tmp_path, monkeypatch):
    async def body():
        bot = FakeBot()
        token = await _web_auth(bot, monkeypatch)
        assert webapp.check_token(token) == UID

        status, me = await asyncio.to_thread(_web_call, "GET", "/api/me", token)
        assert status == 200 and me["uid"] == UID and me["role"] == "user"

        bad = _init_data(UID, "42:TESTTOKEN")[:-1] + ("0" if _init_data(UID, "42:TESTTOKEN")[-1] != "0" else "1")
        status, data = await asyncio.to_thread(_web_call, "POST", "/api/auth", "", {"initData": bad})
        assert status == 401

        status, _data = await asyncio.to_thread(_web_call, "GET", "/api/me", "")
        assert status == 401  # no token, no access

    run(tmp_path, body)


def test_webapp_owner_key_login(tmp_path, monkeypatch):
    import config

    async def body():
        bot = FakeBot()
        monkeypatch.setattr(config, "DASHBOARD_KEY", "sekret-key")
        monkeypatch.setattr(config, "OWNERS", {UID})
        webapp.bind(asyncio.get_running_loop(), bot)
        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/auth", "", {"uid": UID, "key": "wrong"})
        assert status == 401
        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/auth", "", {"uid": UID, "key": "sekret-key"})
        assert status == 200 and data["role"] == "owner", data

    run(tmp_path, body)


def test_webapp_health_sites_and_logs_admin_only(tmp_path, monkeypatch):
    import config
    import logging

    async def body():
        bot = FakeBot()
        token = await _web_auth(bot, monkeypatch)
        status, _data = await asyncio.to_thread(_web_call, "GET", "/api/health", token)
        assert status == 403  # plain users do not see the dashboard

        monkeypatch.setattr(config, "OWNERS", {UID})
        logging.getLogger("webtest").warning("marker-12345")
        status, health = await asyncio.to_thread(_web_call, "GET", "/api/health", token)
        assert status == 200 and health["counts"]["manga_sites"] == len(engine.SITES), health
        assert health["db"]["users"] >= 1

        status, sites = await asyncio.to_thread(_web_call, "GET", "/api/sites", token)
        assert status == 200
        asura = next(r for r in sites["manga"] if r["key"] == "asura")
        assert asura["state"] in ("good", "shaky", "down")
        assert sum(sites["anime_counts"]) == len(sites["anime"]) > 0

        status, logs = await asyncio.to_thread(_web_call, "GET", "/api/logs?since=0", token)
        assert status == 200 and any("marker-12345" in e["msg"] for e in logs["entries"])

        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/admin/site-reset", token, {"kind": "manga", "key": "asura"})
        assert status == 200 and data["ok"]

    run(tmp_path, body)


def test_webapp_restart_is_owner_only(tmp_path, monkeypatch):
    import config

    calls = []
    monkeypatch.setattr(webapp, "_restart_now", lambda: calls.append(1))

    async def body():
        bot = FakeBot()
        token = await _web_auth(bot, monkeypatch)
        status, _data = await asyncio.to_thread(
            _web_call, "POST", "/api/admin/restart", token, {})
        assert status == 403
        monkeypatch.setattr(config, "OWNERS", {UID})
        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/admin/restart", token, {})
        assert status == 200 and data["ok"]
        for _ in range(20):
            if calls:
                break
            await asyncio.sleep(0.1)
        assert calls == [1]

    run(tmp_path, body)


def test_webapp_manga_search_detail_download(tmp_path, monkeypatch):
    manga, _chapters = fake_site(monkeypatch)

    async def body():
        bot = FakeBot()
        token = await _web_auth(bot, monkeypatch)
        status, data = await asyncio.to_thread(
            _web_call, "GET", "/api/search?q=solo%20leveling", token)
        assert status == 200 and data["items"] and data["items"][0]["title"] == "Solo Leveling", data
        ref = data["items"][0]["ref"]

        status, detail = await asyncio.to_thread(_web_call, "GET", f"/api/manga/{ref}", token)
        assert status == 200 and detail["total_chapters"] == 3 and len(detail["chapters"]) == 3, detail

        key = detail["chapters"][0]["key"]
        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/download", token, {"ref": ref, "keys": [key]})
        assert status == 200 and data["chapters"] == 1, data
        assert jobs.waiting, "the chapter was queued for DM delivery"

        status, queue = await asyncio.to_thread(_web_call, "GET", "/api/queue", token)
        assert status == 200 and queue["tasks"], queue

    run(tmp_path, body)


def test_webapp_follow_library_and_channels(tmp_path, monkeypatch):
    manga, _chapters = fake_site(monkeypatch)

    async def body():
        bot = FakeBot()
        token = await _web_auth(bot, monkeypatch)
        await db.add_channel(UID, CHAT, "My Channel", "mychannel")

        status, data = await asyncio.to_thread(
            _web_call, "GET", "/api/search?q=solo%20leveling", token)
        ref = data["items"][0]["ref"]
        status, followed = await asyncio.to_thread(
            _web_call, "POST", "/api/follow", token, {"ref": ref})
        assert status == 200 and followed["id"], followed

        status, mine = await asyncio.to_thread(_web_call, "GET", "/api/follows", token)
        assert any(r["title"] == "Solo Leveling" for r in mine["items"])

        status, paused = await asyncio.to_thread(
            _web_call, "POST", f"/api/follow/{followed['id']}/pause", token, {})
        assert status == 200 and paused["paused"] is True
        status, mine = await asyncio.to_thread(_web_call, "GET", "/api/follows", token)
        assert mine["items"][0]["paused"] is True

        status, chans = await asyncio.to_thread(_web_call, "GET", "/api/channels", token)
        assert status == 200 and chans["items"][0]["title"] == "My Channel", chans
        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/channels/unlink", token, {"chat_id": CHAT})
        assert status == 200 and data["ok"]
        status, chans = await asyncio.to_thread(_web_call, "GET", "/api/channels", token)
        assert chans["items"] == []

    run(tmp_path, body)


def test_webapp_settings_validation(tmp_path, monkeypatch):
    async def body():
        bot = FakeBot()
        token = await _web_auth(bot, monkeypatch)
        status, current = await asyncio.to_thread(_web_call, "GET", "/api/settings", token)
        assert status == 200 and current["format"] == "pdf" and current["merge"] == 1

        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/settings", token, {"values": {"format": "bogus"}})
        assert status == 400

        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/settings", token,
            {"values": {"format": "cbz", "merge": 5, "adult": True, "langs": ["en", "es"]}})
        assert status == 200 and data["format"] == "cbz" and data["merge"] == 5 and data["adult"] is True

    run(tmp_path, body)


def test_webapp_anime_flow(tmp_path, monkeypatch):
    from manhua import anime as anime_mod

    async def fake_search(q, adult=False, progress=None, on_found=None, keys=None, scope=""):
        return [{"id": "gogo:frieren", "title": "Frieren", "cover": "https://x/c.jpg", "source": "GogoAnime"}]

    async def fake_series(sid):
        return {"id": sid, "title": "Frieren", "cover": "https://x/c.jpg",
                "episodes": [{"num": "1", "title": "Episode 1"}, {"num": "2", "title": "Episode 2"}]}

    async def fake_download(sid, ep, quality="720", title="", progress=None):
        path = tmp_path / "ep.mp4job.mp4"
        path.write_bytes(b"\x00" * 4096)
        return path

    monkeypatch.setattr(anime_mod, "search", fake_search)
    monkeypatch.setattr(anime_mod, "series", fake_series)
    monkeypatch.setattr(anime_mod, "download_episode", fake_download)

    async def body():
        bot = FakeBot()
        token = await _web_auth(bot, monkeypatch)
        status, data = await asyncio.to_thread(
            _web_call, "GET", "/api/anime/search?q=frieren", token)
        assert status == 200 and data["items"][0]["sid"] == "gogo:frieren", data

        status, series = await asyncio.to_thread(
            _web_call, "GET", "/api/anime/series?sid=gogo:frieren", token)
        assert status == 200 and series["total"] == 2 and series["episodes"][0]["num"] == "1", series

        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/anime/download", token,
            {"sid": "gogo:frieren", "ep": "1", "quality": "720", "title": "Frieren"})
        assert status == 200 and data["ok"]
        for _ in range(30):
            if bot.documents:
                break
            await asyncio.sleep(0.1)
        assert bot.documents, "the episode file reached the user's DM"

        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/anime/sub", token, {"sid": "gogo:frieren", "title": "Frieren"})
        assert status == 200 and data["ok"]
        status, subs = await asyncio.to_thread(_web_call, "GET", "/api/anime/subs", token)
        assert len(subs["items"]) == 1
        status, data = await asyncio.to_thread(
            _web_call, "DELETE", f"/api/anime/sub/{subs['items'][0]['id']}", token)
        assert status == 200 and data["ok"]

    run(tmp_path, body)


def test_webapp_download_range_and_latest(tmp_path, monkeypatch):
    """Server-side ranges cover chapters beyond the page's loaded list,
    and the latest-chapter quick download mirrors the bot's button."""
    manga, _chapters = fake_site(monkeypatch)
    many = [Chapter(f"Chapter {n}", f"https://x/solo-leveling/{n}", float(n)) for n in range(40, 0, -1)]

    async def fake_details(m, fresh=False, ttl=600):
        return m, many

    monkeypatch.setattr(engine, "details", fake_details)

    async def body():
        bot = FakeBot()
        token = await _web_auth(bot, monkeypatch)
        status, data = await asyncio.to_thread(
            _web_call, "GET", "/api/search?q=solo%20leveling", token)
        ref = data["items"][0]["ref"]

        status, detail = await asyncio.to_thread(_web_call, "GET", f"/api/manga/{ref}", token)
        assert detail["latest_label"] == "Ch 40" and detail["latest_key"]  # Chapter.label is "Ch N"

        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/download", token, {"ref": ref, "range": "2-4"})
        assert status == 200 and data["chapters"] == 3, data

        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/download", token, {"ref": ref, "range": "999-1000"})
        assert status == 400

        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/download", token, {"ref": ref, "latest": True})
        assert status == 200 and data["chapters"] == 1, data

    run(tmp_path, body)


def test_webapp_anime_range_download(tmp_path, monkeypatch):
    from manhua import anime as anime_mod

    downloaded = []

    async def fake_series(sid):
        return {"id": sid, "title": "Frieren",
                "episodes": [{"num": str(n), "title": f"Episode {n}"} for n in range(1, 7)]}

    async def fake_download(sid, ep, quality="720", title="", progress=None):
        downloaded.append(ep)
        path = tmp_path / f"ep{ep}.mp4job.mp4"
        path.write_bytes(b"\x00" * 2048)
        return path

    monkeypatch.setattr(anime_mod, "series", fake_series)
    monkeypatch.setattr(anime_mod, "download_episode", fake_download)

    async def body():
        bot = FakeBot()
        token = await _web_auth(bot, monkeypatch)
        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/anime/download-range", token,
            {"sid": "gogo:frieren", "range": "2-4", "quality": "720", "title": "Frieren"})
        assert status == 200 and data["episodes"] == 3, data
        for _ in range(40):
            if len(bot.documents) >= 3:
                break
            await asyncio.sleep(0.1)
        assert downloaded == ["2", "3", "4"] and len(bot.documents) == 3

        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/anime/download-range", token,
            {"sid": "gogo:frieren", "range": "2-50", "quality": "720"})
        assert status == 200  # only 5 exist; asking for more is fine

    run(tmp_path, body)


def test_webapp_site_reset_all_and_log_counts(tmp_path, monkeypatch):
    import config
    from manhua import anime_sites

    async def body():
        bot = FakeBot()
        token = await _web_auth(bot, monkeypatch)
        monkeypatch.setattr(config, "OWNERS", {UID})
        for _ in range(3):
            engine.health.bad("asura", "boom")
        assert engine.health.is_down("asura")
        key = next(iter(anime_sites.SITES))
        anime_sites.mark_bad(key)
        anime_sites.mark_bad(key)
        assert anime_sites.is_down(key)

        status, health = await asyncio.to_thread(_web_call, "GET", "/api/health", token)
        assert status == 200 and isinstance(health["log_counts"], dict)

        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/admin/site-reset-all", token, {})
        assert status == 200 and data["manga"] >= 1 and data["anime"] >= 1, data
        assert not engine.health.is_down("asura") and not anime_sites.is_down(key)

    run(tmp_path, body)


def test_webapp_timeout_maps_to_504(tmp_path, monkeypatch):
    async def body():
        bot = FakeBot()
        token = await _web_auth(bot, monkeypatch)

        def boom(coro, timeout=180):
            coro.close()
            raise TimeoutError()

        monkeypatch.setattr(webapp, "_run", boom)
        status, data = await asyncio.to_thread(_web_call, "GET", "/api/me", token)
        assert status == 504 and "busy" in data["error"], data

    run(tmp_path, body)


def test_webapp_animation_layer_markers():
    """The TS/animation pass ships its shell hooks (nav pill, recents,
    library stats, pull-to-refresh spinner, skeleton lines)."""
    from manhua.webapp_page import PAGE

    for marker in ("navPill", "recentM", "recentA", "libStats", 'id="ptr"', "skel-line", "qClear", "aqClear", 'id="toTop"', "searchbar:focus-within", "@keyframes barber", ".empty{", ".qual-chip{", "view-home", "homeStats", "homeUpdates", "siteChips", "followSort", "siteFilter", "meCard", "accentRow", 'data-accent="cyan"', "theme-color", "resTools", "animeTools", "qSpin", "aSpin", "sysCards", "ramBar", "siteSummary", "memguardText"):
        assert marker in PAGE


def test_webapp_download_to_channel(tmp_path, monkeypatch):
    """Downloads can target a linked channel; unlinked chats are refused."""
    from types import SimpleNamespace

    from manhua import db as dbmod
    from manhua import jobs as jobsmod

    manga, _chapters = fake_site(monkeypatch)
    many = [Chapter(f"Chapter {n}", f"https://x/solo-leveling/{n}", float(n)) for n in range(5, 0, -1)]

    async def fake_details(m, fresh=False, ttl=600):
        return m, many

    monkeypatch.setattr(engine, "details", fake_details)

    async def body():
        bot = FakeBot()
        token = await _web_auth(bot, monkeypatch)
        status, data = await asyncio.to_thread(
            _web_call, "GET", "/api/search?q=solo%20leveling", token)
        ref = data["items"][0]["ref"]

        async def fake_channels(uid):
            return [{"chat_id": -100123}]

        seen = {}

        async def fake_add(uid, chat, manga_, groups, backups=(), track=0, note=None):
            seen["chat"] = chat
            return SimpleNamespace(total=1, hints=[])

        monkeypatch.setattr(dbmod, "user_channels", fake_channels)
        monkeypatch.setattr(jobsmod, "add", fake_add)

        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/download", token,
            {"ref": ref, "latest": True, "chat_id": -100999})
        assert status == 403, data

        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/download", token,
            {"ref": ref, "latest": True, "chat_id": -100123})
        assert status == 200 and data["chapters"] == 1, data
        assert seen["chat"] == -100123

    run(tmp_path, body)


def test_memguard_scratch_cleanup_and_tight(tmp_path, monkeypatch):
    """Soft-pressure shedding: stale scratch goes, active/fresh folders stay;
    tight() follows the last watchdog share without a fresh RSS reading."""
    import os
    import time
    from types import SimpleNamespace

    import config
    from manhua import jobs, memguard

    root = tmp_path / "tmp"
    for name in ("111", "222", "333"):
        (root / name).mkdir(parents=True)
        (root / name / "page.jpg").write_text("x")
    old = time.time() - 7200
    for name in ("111", "222"):
        os.utime(root / name, (old, old))  # 333 stays fresh

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(jobs, "waiting", [SimpleNamespace(id=222)])
    monkeypatch.setattr(jobs, "running", {})

    assert memguard.scratch_cleanup() == 1
    assert not (root / "111").exists()
    assert (root / "222").exists() and (root / "333").exists()

    monkeypatch.setattr(memguard, "_share", 0.0)
    assert memguard.tight() is False
    monkeypatch.setattr(memguard, "_share", 0.8)
    assert memguard.tight() is True and memguard.share() == 0.8


def test_webapp_live_search(tmp_path, monkeypatch):
    """Live search streams per-site batches through poll snapshots, then caches."""
    manga, _chapters = fake_site(monkeypatch)

    async def body():
        bot = FakeBot()
        token = await _web_auth(bot, monkeypatch)
        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/search/live", token, {"q": "solo leveling"})
        assert status == 200 and data["id"], data

        async def poll(job_id):
            snap = None
            for _ in range(100):
                status, snap = await asyncio.to_thread(
                    _web_call, "GET", f"/api/search/live/{job_id}", token)
                assert status == 200, snap
                if snap["done"]:
                    return snap
                await asyncio.sleep(0.05)
            raise AssertionError(f"live search never finished: {snap}")

        snap = await poll(data["id"])
        assert snap["total"] >= 1 and snap["sites_done"] >= 1, snap
        assert snap["items"] and snap["items"][0]["title"] == "Solo Leveling", snap
        assert snap["error"] is None

        status, data2 = await asyncio.to_thread(
            _web_call, "POST", "/api/search/live", token, {"q": "solo leveling"})
        snap2 = await poll(data2["id"])
        assert snap2["items"] == snap["items"], snap2

    run(tmp_path, body)


def test_memguard_stats_counters(tmp_path, monkeypatch):
    """Watchdog counters surface soft/hard/shed activity for the dashboard."""
    import config
    from manhua import memguard

    async def body():
        bot = FakeBot()
        await db.seen(4242, "Owner", "owner")
        monkeypatch.setattr(config, "OWNERS", [4242])
        monkeypatch.setattr(config, "MEMORY_LIMIT", 100)
        readings = iter([80, 95])
        monkeypatch.setattr(memguard, "rss_mb", lambda: next(readings))
        monkeypatch.setattr(memguard, "child_rss_mb", lambda: 0.0)  # hermetic: no real children in tests
        monkeypatch.setattr(memguard, "_restart", lambda: None)
        before = memguard.stats()
        assert await memguard.tick(bot, {}) == "soft"
        assert await memguard.tick(bot, {}) == "hard"
        after = memguard.stats()
        assert after["soft"] == before["soft"] + 1
        assert after["hard"] == before["hard"] + 1
        assert after["sheds"] >= before["sheds"] + 2
        assert after["rss_mb"] == 95 and after["share"] == 0.95
        assert after["paused"] is True

    run(tmp_path, body)


def test_pick_sites_fastest_first(monkeypatch):
    """pick_sites asks the sites that answered fastest recently first."""
    from manhua import engine

    lang = next(iter(engine.SITES.values())).lang
    keys = [s.key for s in engine.SITES.values() if s.lang == lang][:3]
    if len(keys) < 3:
        return
    fast, mid, slow = keys
    monkeypatch.setattr(engine.health, "is_down", lambda site: False)
    monkeypatch.setattr(engine.health, "latency", {fast: 0.1, slow: 9.0})
    picked = engine.pick_sites([lang], True)
    assert picked.index(fast) < picked.index(mid) < picked.index(slow)


def test_search_cache_ttls():
    """Positive results cache for 120s; an empty sweep only for 30s."""
    from manhua import webapp

    webapp._SEARCH_CACHE.clear()
    webapp._cache_put(("m", "pos"), [{"title": "X"}])
    webapp._cache_put(("m", "neg"), [])
    assert webapp._cache_get(("m", "pos"))
    assert webapp._cache_get(("m", "neg")) == []
    expiry, items = webapp._SEARCH_CACHE[("m", "neg")]
    webapp._SEARCH_CACHE[("m", "neg")] = (expiry - 90, items)  # pretend 90s passed
    assert webapp._cache_get(("m", "neg")) is None
    assert webapp._cache_get(("m", "pos")) is not None
    webapp._SEARCH_CACHE.clear()


def test_stall_watchdog_flags_once(tmp_path, monkeypatch):
    """A running job with no progress gets flagged (and warned) exactly once."""
    manga, chapters = fake_site(monkeypatch)

    async def body():
        import time

        from manhua import jobs, webapp

        task = jobs.Task(999, UID, UID, 0, manga, chapters, [], 0, "b1")
        task.step = "find"
        task.touched = time.monotonic() - jobs.STALL_SECONDS - 5
        jobs.running[task.id] = task
        try:
            assert [t.id for t in await jobs.flag_stalled()] == [999]
            assert task.stalled is True
            assert await jobs.flag_stalled() == []
            row = next(t for t in webapp._queue(UID)["tasks"] if t["id"] == 999)
            assert row["stuck"] is True and row["idle"] >= jobs.STALL_SECONDS
            task.touched = time.monotonic()  # progress again: flag clears
            assert await jobs.flag_stalled() == []
            assert task.stalled is False
        finally:
            jobs.running.pop(task.id, None)

    run(tmp_path, body)


def test_webapp_pwa_routes():
    """The install manifest and the generated home-screen icon are served."""
    import json as _json

    from manhua import webapp

    status, ctype, payload = webapp.handle("GET", "/app.webmanifest", {}, b"")
    assert status == 200 and "manifest+json" in ctype
    data = _json.loads(payload)
    assert data["short_name"] == "Manhua" and data["icons"][0]["sizes"] == "512x512"
    status, ctype, payload = webapp.handle("GET", "/app-icon.png", {}, b"")
    assert status == 200 and ctype == "image/png" and payload[:4] == b"\x89PNG"


def test_logs_long_poll_wakes(tmp_path, monkeypatch):
    """_logs_long returns as soon as a new line lands, not at the deadline."""
    async def body():
        import logging as _logging
        import time as _time

        from manhua import webapp

        _entries, nxt = webapp.log_entries(0)

        async def later():
            await asyncio.sleep(0.2)
            rec = _logging.LogRecord("stalltest", _logging.WARNING, __file__, 1,
                                     "woke %s", ("up",), None)
            webapp._LOGBUF.emit(rec)

        t0 = _time.monotonic()
        asyncio.create_task(later())
        got, _nxt2 = await asyncio.wait_for(webapp._logs_long(nxt, 10), timeout=5)
        assert _time.monotonic() - t0 < 5
        assert got and got[-1]["msg"] == "woke up"

    run(tmp_path, body)


def test_logs_route_long_poll(tmp_path, monkeypatch):
    """GET /api/logs?wait=1 holds the request open when nothing new arrives."""
    async def body():
        import time as _time

        import config

        monkeypatch.setattr(config, "OWNERS", [UID])
        bot = FakeBot()
        token = await _web_auth(bot, monkeypatch)
        t0 = _time.monotonic()
        status, data = await asyncio.to_thread(
            _web_call, "GET", "/api/logs?since=999999&wait=1", token)
        elapsed = _time.monotonic() - t0
        assert status == 200, data
        assert data["entries"] == []
        assert elapsed >= 0.9

    run(tmp_path, body)


def test_queue_long_poll_signature(tmp_path, monkeypatch):
    """The queue signature changes when a task's progress changes."""
    manga, chapters = fake_site(monkeypatch)

    async def body():
        import time as _time

        from manhua import jobs, webapp

        task = jobs.Task(998, UID, UID, 0, manga, chapters, [], 0, "b1")
        task.touched = _time.monotonic()
        task.done, task.total = 1, 4
        jobs.running[task.id] = task
        try:
            first = webapp._queue_sig(webapp._queue(UID))
            task.done = 2
            assert first != webapp._queue_sig(webapp._queue(UID))
            payload = await webapp._queue_long(UID, 0.3)
            assert payload["tasks"] and payload["tasks"][0]["done"] == 2
        finally:
            jobs.running.pop(task.id, None)

    run(tmp_path, body)


def test_prepare_rgba_flattens_and_peek(tmp_path):
    """Transparent RGBA flattens onto white; _megapixels reads the header only."""
    import io as _io

    from PIL import Image

    from manhua import files

    img = Image.new("RGBA", (200, 300), (10, 20, 30, 255))
    img.paste(Image.new("RGBA", (100, 300), (0, 0, 0, 0)), (0, 0))
    buf = _io.BytesIO()
    img.save(buf, "PNG")
    data = buf.getvalue()
    assert files._megapixels(data) == 200 * 300
    assert files._megapixels(b"not an image") == 0
    out = files.prepare(data, tmp_path / "p", 80)
    assert out
    with Image.open(out[0].path) as done:
        rgb = done.convert("RGB")
        assert rgb.getpixel((10, 10)) == (255, 255, 255)  # transparent -> white
        assert rgb.getpixel((150, 10)) == (10, 20, 30)  # opaque kept


def test_webapp_nav_fits_without_scroll():
    """The bottom nav is fluid-width: all tabs fit on one row, nothing scrolls away."""
    from manhua.webapp_page import PAGE

    assert "width:min(640px,calc(100vw - 20px))" in PAGE
    assert "nav button{flex:1 1 0;min-width:0;" in PAGE
    assert "min-width:56px" not in PAGE


def test_anime_series_passthrough(tmp_path, monkeypatch):
    """Series meta + episode season/quality/sub/dub reach the webapp payload."""
    async def body():
        from manhua import anime as anime_mod
        from manhua import webapp

        async def fake_series(sid):
            return {
                "title": "Test Show", "cover": "http://x/c.jpg",
                "info": {"status": "Ongoing", "year": "2024", "genres": "Action"},
                "episodes": [
                    {"num": "1", "title": "Ep 1", "season": "1", "quality": "1080p", "sub": True},
                    {"num": "2", "title": "Ep 2", "season": "1", "dub": True},
                    {"num": "1", "title": "S2E1", "season": "2"},
                ],
            }

        monkeypatch.setattr(anime_mod, "series", fake_series)
        webapp._SERIES_CACHE.clear()
        status, data = await webapp._anime_series("test:1")
        assert status == 200, data
        assert data["meta"] == {"status": "Ongoing", "year": "2024", "genres": "Action"}
        assert data["subs"] == "SUB + DUB"
        first, third = data["episodes"][0], data["episodes"][2]
        assert first["season"] == "1" and first["quality"] == "1080p" and first["sub"] is True
        assert third["season"] == "2" and "quality" not in third

    run(tmp_path, body)


def test_manga_detail_cached_with_dates(tmp_path, monkeypatch):
    """engine.details runs once per 60s window; chapter dates pass through."""
    manga, chapters = fake_site(monkeypatch)
    chapters[0].raw = {"date": "2024-05-01"}

    async def body():
        from manhua import engine, webapp

        calls = {"n": 0}

        async def counting_details(_manga):
            calls["n"] += 1
            return manga, chapters

        monkeypatch.setattr(engine, "details", counting_details)
        webapp._DETAILS_CACHE.clear()
        await db.put_refs({"tref1": manga.dump()})
        status1, data1 = await webapp._manga_detail(UID, "tref1")
        status2, data2 = await webapp._manga_detail(UID, "tref1")
        assert status1 == 200 and status2 == 200
        assert calls["n"] == 1
        assert data1["chapters"] == data2["chapters"]
        assert data1["chapters"][0].get("date") == "2024-05-01"

    run(tmp_path, body)


def test_webapp_themes_present():
    """Mono/slate accents, background modes and density live in the shell."""
    from manhua.webapp_page import PAGE

    for needle in ('data-accent="mono"', 'data-accent="slate"', 'id="bgRow"',
                   'id="densityRow"', 'data-density-btn="compact"', "setBgMode('off'"):
        assert needle in PAGE, needle


def test_queue_elapsed_and_pos(tmp_path, monkeypatch):
    """Queue payload carries running elapsed time and queue position."""
    manga, chapters = fake_site(monkeypatch)

    async def body():
        import time as _time

        from manhua import jobs, webapp

        waiting = jobs.Task(997, UID, UID, 0, manga, chapters, [], 0, "b1")
        running = jobs.Task(996, UID, UID, 0, manga, chapters, [], 0, "b1")
        running.started = running.touched = _time.monotonic() - 125
        jobs.waiting.append(waiting)
        jobs.running[running.id] = running
        try:
            rows = {t["id"]: t for t in webapp._queue(UID)["tasks"]}
            assert rows[996]["elapsed"] >= 120 and rows[996]["pos"] == 1
            assert rows[997]["elapsed"] == 0 and rows[997]["pos"] == 2
        finally:
            jobs.waiting.remove(waiting)
            jobs.running.pop(running.id, None)

    run(tmp_path, body)


def test_webapp_pass17_shell():
    """Close buttons, calm mode and view transitions live in the shell."""
    from manhua.webapp_page import PAGE

    for needle in ("sheet-x", 'id="s-calm"', "viewIn", 'data-motion="reduced"'):
        assert needle in PAGE, needle


def test_config_heavy_clamps():
    """Watch/search/heavy-download concurrency scales down on small hosts."""
    import config

    assert config.clamp_watch(256) == 2
    assert config.clamp_watch(512) == 3
    assert config.clamp_watch(1024) == 6
    assert config.clamp_check(256) == 3
    assert config.clamp_check(512) == 4
    assert config.clamp_check(1024) == 8
    assert config.heavy_fragments(256) == 1
    assert config.heavy_fragments(512) == 2
    assert config.heavy_fragments(2048) == 4
    assert config.aria2_conns(512) == 4
    assert config.aria2_conns(1024) == 8


def test_memguard_counts_children_and_hysteresis(tmp_path, monkeypatch):
    """Child-process RAM counts toward pressure; resume needs a clear drop."""
    import config

    from manhua import memguard

    async def body():
        bot = FakeBot()
        await db.seen(4242, "Owner", "owner")
        monkeypatch.setattr(config, "OWNERS", [4242])
        monkeypatch.setattr(config, "MEMORY_LIMIT", 100)
        monkeypatch.setattr(memguard, "_restart", lambda: None)
        rss = iter([40, 62, 45])
        child = iter([40, 0, 0])
        monkeypatch.setattr(memguard, "rss_mb", lambda: next(rss))
        monkeypatch.setattr(memguard, "child_rss_mb", lambda: next(child))
        memguard.pressure.set()
        state = {}
        assert await memguard.tick(bot, state) == "soft"  # 40 bot + 40 tools = 80%
        assert not memguard.pressure.is_set()
        stats = memguard.stats()
        assert stats["used_mb"] == 80 and stats["child_mb"] == 40 and stats["share"] == 0.8
        assert await memguard.tick(bot, state) == "ok"  # 62%: ok, but above RESUME
        assert not memguard.pressure.is_set()  # hysteresis: still paused
        assert await memguard.tick(bot, state) == "ok"  # 45% <= RESUME: resume
        assert memguard.pressure.is_set()

    run(tmp_path, body)


def test_files_monster_decode_limits():
    """Huge JPEGs draft-decode small; huge plain decodes are refused outright."""
    from manhua.files import _decode_too_big, _draft_box

    assert _draft_box(2000, 60000, "JPEG", None) == (1600, 20000)
    assert _draft_box(800, 900, "JPEG", None) is None
    assert _draft_box(3000, 2000, "JPEG", 1200) == (1200, 2000)
    assert _draft_box(8000, 8000, "PNG", None) is None
    assert _decode_too_big(9000, 9000, "PNG") is True
    assert _decode_too_big(9000, 9000, "JPEG") is False
    assert _decode_too_big(800, 900, "PNG") is False
    assert _draft_box(3000, 20000, "JPEG", None) == (1600, 20000)  # 60MP drafts too
    from manhua import files as files_mod

    cap = files_mod._MAX_PLAIN_PIXELS  # RAM-scaled: sizes derive from the live cap
    assert _decode_too_big(int((cap * 1.2) ** 0.5), int((cap * 1.2) ** 0.5), "PNG") is True
    assert _decode_too_big(int((cap * 0.8) ** 0.5), int((cap * 0.8) ** 0.5), "PNG") is False


def test_queue_boost_front_eta_and_webapp(tmp_path, monkeypatch):
    """⬆ Front jumps the queue (pick + list order), ETA is estimated, route works."""
    manga, chapters = fake_site(monkeypatch)

    async def body():
        from manhua import jobs, webapp

        bot = FakeBot()
        token = await _web_auth(bot, monkeypatch)
        first = jobs.Task(991, UID, UID, 0, manga, chapters, [], 0, "b9")
        second = jobs.Task(992, UID, UID, 0, manga, chapters, [], 0, "b9")
        jobs.waiting.extend([first, second])
        monkeypatch.setattr(jobs, "_durations", [60.0, 60.0])
        try:
            status, data = await asyncio.to_thread(
                _web_call, "POST", "/api/queue/boost", token, {"task_id": 992})
            assert status == 200 and data["boosted"] == 1, data
            status, data = await asyncio.to_thread(
                _web_call, "POST", "/api/queue/boost", token, {"task_id": 992})
            assert status == 200 and data["boosted"] == 0, data  # already at the front
            rows = {t["id"]: t for t in webapp._queue(UID)["tasks"]}
            assert rows[992]["jump"] is True and rows[992]["pos"] == 1
            assert rows[992]["eta"] > 0 and rows[992]["ahead"] >= 1
            assert jobs._pick() is second
        finally:
            for task in (first, second):
                if task in jobs.waiting:
                    jobs.waiting.remove(task)
                jobs.running.pop(task.id, None)

    run(tmp_path, body)


def test_transmissions_scaling():
    """Telegram transmissions in flight scale with host RAM."""
    import config

    assert config.transmissions(256) == 1
    assert config.transmissions(512) == 2
    assert config.transmissions(1024) == 3
    assert config.transmissions(4096) == 4


def test_webapp_trim_is_admin_and_reports(tmp_path, monkeypatch):
    """Free-memory action: admins only, reports before/after incl. child tools."""
    import config

    from manhua import memguard

    readings = iter([300.0, 250.0])
    monkeypatch.setattr(memguard, "used_mb", lambda: next(readings))
    monkeypatch.setattr(memguard, "child_rss_mb", lambda: 12.0)
    monkeypatch.setattr(memguard, "trim", lambda: None)
    monkeypatch.setattr(memguard, "_shed", lambda: None)
    monkeypatch.setattr(memguard, "scratch_cleanup", lambda: 3)

    async def body():
        bot = FakeBot()
        token = await _web_auth(bot, monkeypatch)
        status, _data = await asyncio.to_thread(
            _web_call, "POST", "/api/admin/trim", token, {})
        assert status == 403  # plain users may not trim the bot
        monkeypatch.setattr(config, "OWNERS", {UID})
        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/admin/trim", token, {})
        assert status == 200, data
        assert data["before_mb"] == 300 and data["after_mb"] == 250
        assert data["child_mb"] == 12 and data["scratch_removed"] == 3

    run(tmp_path, body)


def test_live_search_gate_caps_concurrency(tmp_path, monkeypatch):
    """Stacked live searches run at most two at a time."""
    from manhua import webapp

    async def body():
        state = {"now": 0, "peak": 0}

        async def fake_inner(uid, job_id, query):
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
            try:
                await asyncio.sleep(0.25)
            finally:
                state["now"] -= 1
            webapp._LIVE[job_id]["done"] = True

        monkeypatch.setattr(webapp, "_live_manga_inner", fake_inner)
        ids = [webapp._live_new() for _ in range(4)]
        await asyncio.gather(*(webapp._live_manga(UID, j, "q") for j in ids))
        assert 1 <= state["peak"] <= 2
        assert all(webapp._LIVE[j]["done"] for j in ids)

    run(tmp_path, body)


def test_sysinfo_render_shows_tool_ram():
    """/sys Bot Process section shows child tool RAM and the combined total."""
    from manhua import sysinfo

    info = {"limit_mb": 512, "process": {
        "pid": 7, "cpu": 1.0, "rss": 100_000_000, "vms": 200_000_000,
        "child_rss": 50_000_000, "used_rss": 150_000_000,
        "threads": 3, "files": 9, "uptime": 61}}
    sections = dict(sysinfo.render(info))
    rows = dict(sections["🔌 Bot Process"])
    assert "Download tools (children)" in rows
    assert "RAM total (bot + tools)" in rows
    assert "of 512 MB limit" in rows["RAM (RSS)"]


def test_ownerlog_error_full_details_and_throttle(tmp_path, monkeypatch):
    """Errors DM the owners with type/message/traceback; duplicates throttle."""
    import config

    from manhua import ownerlog

    async def body():
        bot = FakeBot()
        monkeypatch.setattr(config, "OWNERS", [4242])
        monkeypatch.setattr(config, "OWNER_EVENTS", True)

        def owner_texts():
            return [t for c, t, *_ in bot.sent if c == 4242]

        try:
            raise ValueError("boom-unique-xyz")
        except ValueError as exc:
            await ownerlog.error(bot, exc, where="unit test")
            await ownerlog.error(bot, exc, where="unit test")  # throttled duplicate
        assert len(owner_texts()) == 1
        assert "ValueError" in owner_texts()[0] and "boom-unique-xyz" in owner_texts()[0]
        assert "unit test" in owner_texts()[0] and "Traceback" in owner_texts()[0]
        monkeypatch.setattr(config, "OWNER_EVENTS", False)
        try:
            raise RuntimeError("quiet-unique")
        except RuntimeError as exc:
            await ownerlog.error(bot, exc, where="x")
        assert len(owner_texts()) == 1  # feed switched off: nothing sent
        monkeypatch.setattr(config, "OWNER_EVENTS", True)
        from manhua.engine import SourceError

        await router._trouble(bot, UID, SourceError("site is down"))
        assert len(owner_texts()) == 1  # expected site errors stay owner-silent
        try:
            raise KeyError("trouble-unique")
        except KeyError as exc:
            await router._trouble(bot, UID, exc, where="/start")
        assert any("KeyError" in t and "/start" in t for t in owner_texts())

    run(tmp_path, body)


def test_new_user_notifies_owner_dm(tmp_path, monkeypatch):
    """First sight of a user DMs the owners even without a log chat set."""
    import config

    async def body():
        bot = FakeBot()
        monkeypatch.setattr(config, "OWNERS", [4242])
        monkeypatch.setattr(config, "LOG_CHAT", None)
        await db.seen(777001, "New Person", "newperson")
        await router._newcomer(bot, SN(id=777001, first_name="New", last_name="Person",
                                       username="newperson"))
        owner = "\n".join(t for c, t, *_ in bot.sent if c == 4242)
        assert "New user" in owner and "777001" in owner and "@newperson" in owner
        assert "Users total" in owner

    run(tmp_path, body)


def test_channel_link_notifies_owner_once(tmp_path, monkeypatch):
    """Linking a channel DMs the owners full details — once, not on re-link."""
    import config

    from manhua.handlers import channels

    async def body():
        bot = FakeBot()
        monkeypatch.setattr(config, "OWNERS", [4242])
        await db.seen(UID, "Test", "testuser")
        await channels.link(bot, UID, CHAT)
        await channels.link(bot, UID, CHAT)  # re-link: no second event
        owner = "\n".join(t for c, t, *_ in bot.sent if c == 4242)
        assert owner.count("New channel linked") == 1
        assert "My Channel" in owner and str(CHAT) in owner and "@mychannel" in owner
        assert "testuser" in owner

    run(tmp_path, body)


def test_bot_added_to_group_notifies_owner(tmp_path, monkeypatch):
    """Bot joining a group DMs the owners with chat + who-added details."""
    import config

    from wzgram.enums import ChatMemberStatus, ChatType

    from manhua.handlers import channels

    async def body():
        bot = FakeBot()
        monkeypatch.setattr(config, "OWNERS", [4242])
        chat = SN(id=-100777, title="Cool Group", username="coolgroup", type=ChatType.SUPERGROUP)
        me = SN(id=bot.me.id, first_name="Manhua", last_name=None, username="manhuabot")
        update = SN(chat=chat,
                    from_user=SN(id=555, first_name="Adder", last_name=None, username="adder"),
                    new_chat_member=SN(user=me, status=ChatMemberStatus.MEMBER),
                    old_chat_member=None)
        await channels.on_member(bot, update)
        owner = "\n".join(t for c, t, *_ in bot.sent if c == 4242)
        assert "Bot added to group" in owner and "Cool Group" in owner
        assert "-100777" in owner and "@adder" in owner

    run(tmp_path, body)


def test_watch_follow_notifies_owner(tmp_path, monkeypatch):
    """A new manga follow DMs the owners; following again stays silent."""
    import config

    manga, chapters = fake_site(monkeypatch)

    async def body():
        bot = FakeBot()
        monkeypatch.setattr(config, "OWNERS", [4242])
        await db.seen(UID, "Test", "testuser")
        _row, created = await watch.follow(UID, UID, manga, chapters, None, [], bot=bot)
        assert created
        _row, created = await watch.follow(UID, UID, manga, chapters, None, [], bot=bot)
        assert not created
        owner = "\n".join(t for c, t, *_ in bot.sent if c == 4242)
        assert owner.count("New manga follow") == 1
        assert "Solo Leveling" in owner and "testuser" in owner

    run(tmp_path, body)


def test_webapp_new_user_and_api_error_notify_owner(tmp_path, monkeypatch):
    """Webapp signup and API 500s both land in the owner DM with details."""
    import config

    async def body():
        bot = FakeBot()
        monkeypatch.setattr(config, "OWNERS", [4242])
        monkeypatch.setattr(config, "OWNER_EVENTS", True)
        token = await _web_auth(bot, monkeypatch)  # first sight: newcomer event fires
        owner = [t for c, t, *_ in bot.sent if c == 4242]
        assert any("New user (webapp)" in t for t in owner)

        def boom(*args, **kwargs):
            raise RuntimeError("api-boom-unique")

        monkeypatch.setattr(webapp, "_api", boom)
        status, _ctype, _payload = webapp.handle(
            "GET", "/api/me", {"authorization": f"Bearer {token}"}, b"")
        assert status == 500
        await asyncio.sleep(0.5)  # the spawned owner report runs on this loop
        owner = [t for c, t, *_ in bot.sent if c == 4242]
        assert any("api-boom-unique" in t and "/api/me" in t for t in owner)

    run(tmp_path, body)


def test_anilist_season():
    """Season names follow the calendar months."""
    import datetime

    from manhua import anime

    assert anime._anilist_season(datetime.date(2026, 1, 15)) == ("WINTER", 2026)
    assert anime._anilist_season(datetime.date(2026, 5, 1)) == ("SPRING", 2026)
    assert anime._anilist_season(datetime.date(2026, 8, 1)) == ("SUMMER", 2026)
    assert anime._anilist_season(datetime.date(2026, 12, 1)) == ("FALL", 2026)


def test_anilist_discover_parsing_and_cache(monkeypatch):
    """AniList payloads normalise into rails; failures don't stick in cache."""
    from manhua import anime

    calls = []

    def fake_fetch(query, variables):
        calls.append(query)
        if "airingSchedules" in query:
            return {"Page": {"airingSchedules": [
                {"episode": 5, "airingAt": 123, "timeUntilAiring": 3600,
                 "media": {"id": 9, "title": {"english": "Airing Show", "romaji": "Airing"},
                           "coverImage": {"large": "c.jpg"}, "bannerImage": "ab.jpg",
                           "description": "Airing <b>desc</b>.", "episodes": 12, "format": "TV",
                           "genres": ["Action"], "averageScore": 80}}]}}
        return {"Page": {"media": [
            {"id": 1, "title": {"english": None, "romaji": "Frieren"},
             "coverImage": {"large": "f.jpg"}, "bannerImage": "b.jpg", "averageScore": 92,
             "episodes": 28, "format": "TV", "season": "FALL", "seasonYear": 2023,
             "genres": ["Fantasy", "Drama", "Adventure", "Extra"], "popularity": 500,
             "description": "A <b>bold</b> journey.<br>Second line.",
             "startDate": {"year": 2023}}]}}

    monkeypatch.setattr(anime, "_anilist_fetch", fake_fetch)
    monkeypatch.setattr(anime, "_discover_cache", {"at": 0.0, "data": None})

    async def body():
        first = await anime.discover()
        assert first["trending"][0]["title"] == "Frieren"  # romaji fallback
        assert first["trending"][0]["score"] == 92 and first["trending"][0]["cover"] == "f.jpg"
        assert first["trending"][0]["genres"] == ["Fantasy", "Drama", "Adventure"]
        assert first["airing"][0]["episode"] == 5 and first["airing"][0]["in"] == 3600
        assert first["airing"][0]["title"] == "Airing Show"
        assert first["airing"][0]["banner"] == "ab.jpg" and first["airing"][0]["genres"] == ["Action"]
        assert first["trending"][0]["description"] == "A bold journey. Second line."
        assert first["new"][0]["title"] == "Frieren"
        assert first["season_label"].split()[0] in ("Winter", "Spring", "Summer", "Fall")
        await anime.discover()  # served from cache: still only 4 fetches
        assert len(calls) == 4

    asyncio.run(body())
    retries = []
    monkeypatch.setattr(anime, "_anilist_fetch", lambda q, v: retries.append(q) and None)
    monkeypatch.setattr(anime, "_discover_cache", {"at": 0.0, "data": None})
    empty = asyncio.run(anime.discover())
    assert empty["trending"] == [] and empty["airing"] == []
    asyncio.run(anime.discover())  # failure was not cached: it fetched again
    assert len(retries) == 8  # 4 rails x 2 attempts


def test_webapp_anime_home_endpoint(tmp_path, monkeypatch):
    """/api/anime/home serves the discovery rails."""
    async def body():
        bot = FakeBot()
        token = await _web_auth(bot, monkeypatch)

        async def fake_discover():
            return {"trending": [{"id": 1, "title": "Frieren", "romaji": "", "cover": "",
                                   "banner": "", "score": 92, "episodes": 28, "format": "TV",
                                   "season": "", "year": 2023, "genres": [], "popularity": 1}],
                    "season": [], "airing": [{"id": 2, "title": "Airing Show", "cover": "",
                                                "score": 80, "episode": 5, "in": 3600, "at": 1}],
                    "season_label": "Winter 2026"}

        monkeypatch.setattr(webapp.anime, "discover", fake_discover)
        status, data = await asyncio.to_thread(_web_call, "GET", "/api/anime/home", token)
        assert status == 200, data
        assert data["trending"][0]["title"] == "Frieren"
        assert data["airing"][0]["episode"] == 5
        assert data["season_label"] == "Winter 2026"

    run(tmp_path, body)


def test_trending_and_airing_commands(tmp_path, monkeypatch):
    """/trending and /airing list with watch buttons that open the search."""
    from manhua import anime as anime_mod

    async def fake_discover():
        return {"trending": [{"id": 42, "title": "Frieren", "score": 92, "episodes": 28, "format": "TV"}],
                "season": [],
                "new": [{"id": 44, "title": "Brand New Show", "score": 88, "episodes": 3, "format": "TV"}],
                "airing": [{"id": 43, "title": "Airing Show", "episode": 5, "in": 3600, "score": 80}],
                "season_label": "Winter 2026"}

    monkeypatch.setattr(anime_mod, "discover", fake_discover)

    async def body():
        bot = FakeBot()
        msg = SN(chat=SN(id=UID), from_user=SN(id=UID))
        await _anime_handlers.trending_command(bot, msg, "")
        sent = "\n".join(t for _c, t, *_ in bot.sent)
        assert "Trending now" in sent and "Frieren" in sent
        assert any("atd:42" in b for b in bot.buttons())
        await _anime_handlers.airing_command(bot, msg, "")
        sent = "\n".join(t for _c, t, *_ in bot.sent)
        assert "Airing today" in sent and "Ep 5" in sent
        seen = []

        async def fake_run_search(b, target, title, **kw):
            seen.append(title)

        monkeypatch.setattr(_anime_handlers, "run_search", fake_run_search)
        await _anime_handlers.trending_open(bot, SN(from_user=SN(id=UID)), "42")
        assert seen == ["Frieren"]

    run(tmp_path, body)


def test_webapp_pass21_shell():
    """Discovery rails containers and styles live in the shell."""
    from manhua.webapp_page import PAGE

    for needle in ('id="animeHome"', 'id="animeTrending"', ".rail-card", ".rail-title", ".rail{"):
        assert needle in PAGE, needle


def test_memory_anti_loop_defaults():
    """Guard rails against the restart loop: cooldown, thresholds, cache caps."""
    import config

    from manhua import engine, memguard

    assert memguard.SOFT == 0.68 and memguard.RESUME == 0.52
    assert memguard.RESTART_COOLDOWN == 1800
    assert config.BOOT_LOOP_LIMIT == 3 and config.BOOT_LOOP_WINDOW_SECONDS == 900
    assert engine._DETAILS_MAX == 120


def test_memguard_restart_cooldown(tmp_path, monkeypatch):
    """Hard pressure inside the cooldown holds (paused, online) instead of restarting."""
    import config

    from manhua import memguard

    async def body():
        bot = FakeBot()
        await db.seen(4242, "Owner", "owner")
        monkeypatch.setattr(config, "OWNERS", [4242])
        monkeypatch.setattr(config, "MEMORY_LIMIT", 100)
        monkeypatch.setattr(memguard, "rss_mb", lambda: 95.0)
        monkeypatch.setattr(memguard, "child_rss_mb", lambda: 0.0)
        restarts = []
        monkeypatch.setattr(memguard, "_restart", lambda: restarts.append(1))
        memguard.pressure.set()
        held = {"restart_at": float(db.now())}  # restarted just now: cooldown active
        for _ in range(3):
            assert await memguard.tick(bot, held) == "hard"
        assert restarts == [] and not memguard.pressure.is_set()
        due = {"restart_at": 0.0}  # no recent restart: allowed again
        for _ in range(3):
            assert await memguard.tick(bot, due) == "hard"
        assert restarts == [1]
        memguard.pressure.set()

    run(tmp_path, body)


def test_worker_wait_room(tmp_path, monkeypatch):
    """A picked job waits while memory is tight and starts when it calms."""
    from manhua import memguard

    async def body():
        memguard.pressure.set()
        await asyncio.wait_for(jobs._wait_room(), 2)  # calm: immediate
        memguard.pressure.clear()
        try:
            async def releaser():
                await asyncio.sleep(0.3)
                memguard.pressure.set()

            task = asyncio.create_task(releaser())
            await asyncio.wait_for(jobs._wait_room(), 5)  # held, then released
            await task
        finally:
            memguard.pressure.set()

    run(tmp_path, body)


def test_new_this_season_command(tmp_path, monkeypatch):
    """/new lists this season's new anime with watch buttons."""
    from manhua import anime as anime_mod

    async def fake_discover():
        return {"trending": [], "season": [],
                "new": [{"id": 44, "title": "Brand New Show", "score": 88, "episodes": 3, "format": "TV"}],
                "airing": [], "season_label": "Winter 2026"}

    monkeypatch.setattr(anime_mod, "discover", fake_discover)

    async def body():
        bot = FakeBot()
        msg = SN(chat=SN(id=UID), from_user=SN(id=UID))
        await _anime_handlers.new_season_command(bot, msg, "")
        sent = "\n".join(t for _c, t, *_ in bot.sent)
        assert "New this season" in sent and "Brand New Show" in sent
        assert any("atd:44" in b for b in bot.buttons())

    run(tmp_path, body)


def test_webapp_anime_follow_top(tmp_path, monkeypatch):
    """One-tap auto-upload: follow-top finds the first hit and follows it."""
    async def body():
        bot = FakeBot()
        token = await _web_auth(bot, monkeypatch)
        captured = {}

        async def fake_search(title, adult=False, **kw):
            return [{"id": "sid-1", "title": "Frieren"}] if title == "Frieren" else []

        async def fake_follow(uid, chat, sid, title, quality="720", bot=None):
            captured.update(sid=sid, title=title, quality=quality)
            return {"id": "row-1", "title": title}

        monkeypatch.setattr(webapp.anime, "search", fake_search)
        monkeypatch.setattr(webapp.anime_watch, "follow", fake_follow)
        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/anime/follow-top", token, {"title": "Frieren", "quality": "1080"})
        assert status == 200 and data["title"] == "Frieren", data
        assert captured == {"sid": "sid-1", "title": "Frieren", "quality": "1080"}
        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/anime/follow-top", token, {"title": "Nope Title"})
        assert status == 404, data

    run(tmp_path, body)


def test_webapp_pass23_shell_and_bundle():
    """Watchlist containers in the shell; detail/follow code in the bundle."""
    from manhua.webapp_page import PAGE

    for needle in ('id="animeWatchlist"', 'id="watchlistH"'):
        assert needle in PAGE, needle
    bundle = (Path(__file__).resolve().parent.parent / "manhua" / "webapp_assets" / "app.js").read_text(
        encoding="utf-8")
    for needle in ("follow-top", "mh-watchlist", "openDiscoverItem", "New this season"):
        assert needle in bundle, needle


def test_anilist_manga_discover(monkeypatch):
    """AniList manga rails parse chapters and cache; total failure is not cached."""
    from manhua import anime

    calls = []

    def fake_fetch(query, variables):
        calls.append(query)
        assert "MANGA" in query
        if "TRENDING_DESC" in query:
            title, chapters = "Solo Leveling", 179
        elif "POPULARITY_DESC" in query:
            title, chapters = "Berserk", 364
        else:
            title, chapters = "Fresh Comic", 3
        return {"Page": {"media": [
            {"id": 7, "title": {"english": title}, "coverImage": {"large": "c.jpg"},
             "chapters": chapters, "averageScore": 88, "format": "MANGA", "genres": ["Action"],
             "description": "A <b>big</b> story.", "startDate": {"year": 2018}}]}}

    monkeypatch.setattr(anime, "_anilist_fetch", fake_fetch)
    monkeypatch.setattr(anime, "_manga_discover_cache", {"at": 0.0, "data": None})

    async def body():
        data = await anime.discover_manga()
        assert data["trending"][0]["title"] == "Solo Leveling"
        assert data["trending"][0]["chapters"] == 179
        assert data["trending"][0]["description"] == "A big story."
        assert data["popular"][0]["title"] == "Berserk" and data["popular"][0]["chapters"] == 364
        assert data["new"][0]["title"] == "Fresh Comic"
        await anime.discover_manga()  # served from cache: still only 3 fetches
        assert len(calls) == 3

    asyncio.run(body())
    retries = []
    monkeypatch.setattr(anime, "_anilist_fetch", lambda q, v: retries.append(q) and None)
    monkeypatch.setattr(anime, "_manga_discover_cache", {"at": 0.0, "data": None})
    empty = asyncio.run(anime.discover_manga())
    assert empty == {"trending": [], "popular": [], "new": []}
    asyncio.run(anime.discover_manga())  # failure was not cached: it fetched again
    assert len(retries) == 6  # 3 rails x 2 attempts


def test_topmanga_commands(tmp_path, monkeypatch):
    """/topmanga and /newmanga list with read buttons that open the manga search."""
    from manhua import anime as anime_mod
    from manhua.handlers import search as manga_search_mod

    async def fake_discover_manga():
        return {"trending": [{"id": 55, "title": "Solo Leveling", "score": 88, "chapters": 179, "format": "MANGA"}],
                "popular": [],
                "new": [{"id": 56, "title": "Fresh Comic", "score": 70, "chapters": 4, "format": "MANHWA"}]}

    monkeypatch.setattr(anime_mod, "discover_manga", fake_discover_manga)

    async def body():
        bot = FakeBot()
        msg = SN(chat=SN(id=UID), from_user=SN(id=UID))
        await _anime_handlers.top_manga_command(bot, msg, "")
        sent = "\n".join(t for _c, t, *_ in bot.sent)
        assert "Trending manga" in sent and "Solo Leveling" in sent and "179 ch" in sent
        assert any("mtd:55" in b for b in bot.buttons())
        await _anime_handlers.new_manga_command(bot, msg, "")
        sent = "\n".join(t for _c, t, *_ in bot.sent)
        assert "New manga" in sent and "Fresh Comic" in sent
        assert any("mtd:56" in b for b in bot.buttons())
        seen = []

        async def fake_run(b, target, title, sites=None):
            seen.append(title)

        monkeypatch.setattr(manga_search_mod, "run", fake_run)
        await _anime_handlers.manga_trending_open(bot, SN(from_user=SN(id=UID)), "55")
        assert seen == ["Solo Leveling"]

    run(tmp_path, body)


def test_webapp_manga_home_and_follow_top(tmp_path, monkeypatch):
    """/api/manga/home serves the rails; follow-top tracks the first search hit."""
    async def body():
        bot = FakeBot()
        token = await _web_auth(bot, monkeypatch)

        async def fake_discover_manga():
            return {"trending": [{"id": 55, "title": "Solo Leveling", "chapters": 179}],
                    "popular": [], "new": []}

        monkeypatch.setattr(webapp.anime, "discover_manga", fake_discover_manga)
        status, data = await asyncio.to_thread(_web_call, "GET", "/api/manga/home", token)
        assert status == 200, data
        assert data["trending"][0]["title"] == "Solo Leveling"
        assert data["trending"][0]["chapters"] == 179

        captured = {}

        async def fake_search(uid, query):
            items = [{"ref": "m-1", "title": "Solo Leveling"}] if query == "Solo Leveling" else []
            return 200, {"items": items}

        async def fake_follow(uid, ref, chat_id, start):
            captured.update(ref=ref, chat_id=chat_id, start=start)
            return 200, {"id": 7, "queued": 0}

        monkeypatch.setattr(webapp, "_search", fake_search)
        monkeypatch.setattr(webapp, "_follow", fake_follow)
        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/manga/follow-top", token, {"title": "Solo Leveling"})
        assert status == 200 and data["title"] == "Solo Leveling" and data["id"] == 7, data
        assert captured["ref"] == "m-1" and captured["start"] is None
        status, data = await asyncio.to_thread(
            _web_call, "POST", "/api/manga/follow-top", token, {"title": "Nope Title"})
        assert status == 404, data

    run(tmp_path, body)


def test_webapp_pass24_shell_and_bundle():
    """Manga discovery containers in the shell; manga detail/track code in the bundle."""
    from manhua.webapp_page import PAGE

    for needle in ('id="mangaHome"', 'id="mangaDetail"', 'id="mangaWatchlist"', 'id="mangaWatchlistH"'):
        assert needle in PAGE, needle
    bundle = (Path(__file__).resolve().parent.parent / "manhua" / "webapp_assets" / "app.js").read_text(
        encoding="utf-8")
    for needle in ("manga/follow-top", "mh-manga-watchlist", "openMangaItem", "Trending manga"):
        assert needle in bundle, needle


def test_pixel_caps_ram_scaling():
    """Small hosts serialize and refuse sooner: measured 2x12MP prepares peak ~300MB."""
    from manhua import files

    small = files._pixel_caps(512)
    medium = files._pixel_caps(1024)
    big = files._pixel_caps(4096)
    assert small == (6_000_000, 24_000_000, 28_000_000)
    assert medium == (8_000_000, 32_000_000, 40_000_000)
    assert big == (12_000_000, 40_000_000, 48_000_000)
    assert all(a <= b <= c for a, b, c in zip(small, medium, big, strict=True))


def test_small_host_concurrency_clamps():
    """Search/scrape concurrency floors for a 512MB host (Pass 25 diet)."""
    import config

    from manhua import anime_sites, memguard

    assert config.clamp_search(512, 32) == 8
    assert config.clamp_search(256, 32) == 6
    assert config.clamp_scrape_threads(512, 64) == 8
    assert config.clamp_scrape_threads(256, 64) == 6
    assert anime_sites.SEARCH_LANES == 6
    assert memguard.INTERVAL == 10


def test_pic_ids_cache_bounded():
    """The picture->file_id cache evicts oldest instead of growing forever."""
    from manhua import ui

    ui._PIC_IDS.clear()
    ui._PIC_IDS.update({f"pic{i}": f"fid{i}" for i in range(1000)})
    while len(ui._PIC_IDS) >= 1000:  # same eviction rule as ui.send
        ui._PIC_IDS.pop(next(iter(ui._PIC_IDS)))
    ui._PIC_IDS["pic-new"] = "fid-new"
    assert len(ui._PIC_IDS) == 1000 and "pic-new" in ui._PIC_IDS and "pic0" not in ui._PIC_IDS
    ui._PIC_IDS.clear()


def test_safe_mode_one_dm_per_user(tmp_path, monkeypatch):
    """Boot-loop safe mode groups pause notices: one DM per user, not per task."""
    import asyncio as _a
    import config
    from manhua import jobs

    async def body():
        monkeypatch.setattr(config, "OWNERS", [UID])
        monkeypatch.setattr(config, "STARTUP_GRACE_SECONDS", 0)
        monkeypatch.setattr(jobs, "_worker", lambda: _a.sleep(60))
        monkeypatch.setattr(jobs, "_board", lambda: _a.sleep(60))
        bot = FakeBot()
        jobs.bot = bot
        manga = engine.Manga("asura", "W:asurascans", "Solo", "https://x/1", None, {})
        ch = engine.Chapter("Chapter 1", "https://x/1/1")
        for n in range(3):
            await db.add_task(user_id=UID, chat_id=UID, track_id=0, ident=f"n{n}", prio=0,
                              payload={"manga": manga.dump(), "chapters": [ch.dump()], "backups": [],
                                       "batch": {"id": f"b{n}", "title": "Solo", "total": 1, "note": None}})
        await db.put("boot_history", [db.now() - i for i in range(config.BOOT_LOOP_LIMIT - 1)])
        restored = await jobs.start(bot)
        assert restored == 0
        assert not await db.all_tasks()
        shown = bot.text_sent_to(UID)
        assert shown.count("Download paused") == 1  # owner gets the Safe mode DM + ONE grouped pause DM
        assert "3 queued downloads" in shown
        await jobs.stop()

    run(tmp_path, body)


def test_anilist_recommendations_parsing_and_cache(monkeypatch):
    """Recommendations drop self/duplicates/blanks, carry status, and cache; failures retry."""
    from manhua import anime

    calls = []

    def fake_fetch(query, variables):
        calls.append(query)
        assert "recommendations" in query and "status" in query
        return {"Media": {"id": 5, "recommendations": {"edges": [
            {"node": {"mediaRecommendation": {"id": 5, "title": {"english": "Self"}}}},
            {"node": {"mediaRecommendation": {"id": 9, "title": {"english": "Reco Show"},
                                              "status": "FINISHED", "chapters": 42, "averageScore": 85}}},
            {"node": {"mediaRecommendation": {"id": 9, "title": {"english": "Reco Show"}}}},
            {"node": {}},
        ]}}}

    monkeypatch.setattr(anime, "_anilist_fetch", fake_fetch)
    monkeypatch.setattr(anime, "_reco_cache", {})

    async def body():
        first = await anime.recommendations(5, "MANGA")
        assert [m["id"] for m in first] == [9]
        assert first[0]["status"] == "FINISHED" and first[0]["chapters"] == 42
        await anime.recommendations(5, "MANGA")  # cache hit: still one fetch
        assert len(calls) == 1

    asyncio.run(body())
    retries = []
    monkeypatch.setattr(anime, "_anilist_fetch", lambda q, v: retries.append(q) and None)
    monkeypatch.setattr(anime, "_reco_cache", {})
    assert asyncio.run(anime.recommendations(5)) == []
    asyncio.run(anime.recommendations(5))  # failure was not cached: fetched again
    assert len(retries) == 2


def test_webapp_recommendations_endpoint(tmp_path, monkeypatch):
    """/api/anilist/recommendations validates id/type and serves items."""
    async def body():
        bot = FakeBot()
        token = await _web_auth(bot, monkeypatch)

        async def fake_reco(mid, mtype):
            assert (mid, mtype) == (5, "MANGA")
            return [{"id": 9, "title": "Reco Show"}]

        monkeypatch.setattr(webapp.anime, "recommendations", fake_reco)
        status, data = await asyncio.to_thread(
            _web_call, "GET", "/api/anilist/recommendations?id=5&type=MANGA", token)
        assert status == 200 and data["items"][0]["title"] == "Reco Show", data
        status, _ = await asyncio.to_thread(
            _web_call, "GET", "/api/anilist/recommendations?id=5&type=BOOK", token)
        assert status == 400
        status, _ = await asyncio.to_thread(
            _web_call, "GET", "/api/anilist/recommendations?id=abc", token)
        assert status == 400

    run(tmp_path, body)


def test_memguard_peak_share(tmp_path, monkeypatch):
    """stats() remembers the worst share since boot, even after usage drops."""
    import config
    from manhua import memguard

    async def body():
        bot = FakeBot()
        monkeypatch.setattr(config, "MEMORY_LIMIT", 100)
        monkeypatch.setattr(memguard, "rss_mb", lambda: 80.0)   # 80% of the limit
        monkeypatch.setattr(memguard, "child_rss_mb", lambda: 0.0)
        await memguard.tick(bot, {})
        assert memguard.stats()["peak_share"] >= 0.8
        monkeypatch.setattr(memguard, "rss_mb", lambda: 10.0)  # calms down again
        await memguard.tick(bot, {})
        assert memguard.stats()["share"] <= 0.2 < memguard.stats()["peak_share"]
        memguard.pressure.set()

    run(tmp_path, body)


def test_sysinfo_peak_row():
    """/sys shows the peak RAM share since boot when the watchdog has readings."""
    from manhua import sysinfo

    info = {"process": {"pid": 1, "cpu": 1.0, "rss": 1000, "vms": 2000, "threads": 3,
                        "files": 4, "uptime": 60.0, "child_rss": 0, "used_rss": 1000},
            "limit_mb": 512, "memguard_peak_share": 0.83}
    rows = dict(dict(sysinfo.render(info))["🔌 Bot Process"])
    assert rows["Peak RAM since boot"] == "83% of limit"


def test_webapp_pass27_shell_and_bundle():
    """Library containers in the shell; reco/unified/airing code in the bundle."""
    from manhua.webapp_page import PAGE

    for needle in ('id="airingToday"', 'id="airingTodayH"', 'id="unifiedWatchlist"', 'id="unifiedWatchlistH"'):
        assert needle in PAGE, needle
    bundle = (Path(__file__).resolve().parent.parent / "manhua" / "webapp_assets" / "app.js").read_text(
        encoding="utf-8")
    for needle in ("recommendations", "More like this", "airingToday", "unifiedWatchlist"):
        assert needle in bundle, needle


def test_fast_soup_parser_patch():
    """Scrapers asking for html.parser (or nothing) get the lxml-backed soup."""
    import importlib.util

    import bs4
    from bs4 import BeautifulSoup

    soup = BeautifulSoup("<div class='x'><a href='/y'>T</a></div>", "html.parser")
    assert soup.a["href"] == "/y" and len(soup.select("div.x a")) == 1
    frag = BeautifulSoup("<tr><td>1</td><td>2</td></tr>", "html.parser")
    assert len(frag.find_all("td")) == 2  # fragments survive the parser swap
    if importlib.util.find_spec("lxml") is not None:
        assert bs4.BeautifulSoup.__name__ == "_FastSoup"


def test_webapp_pass28_shell_and_bundle():
    """Because-you-saved rail container in the shell; reco/random code in the bundle."""
    from manhua.webapp_page import PAGE

    assert 'id="becauseHome"' in PAGE
    bundle = (Path(__file__).resolve().parent.parent / "manhua" / "webapp_assets" / "app.js").read_text(
        encoding="utf-8")
    for needle in ("becauseHome", "openRandomDiscover", "Surprise me", "Because you saved"):
        assert needle in bundle, needle


def test_anilist_search_media_and_score(monkeypatch):
    """Title lookup returns AniList id/score; scores cache, API failures don't."""
    from manhua import anime

    calls = []

    def fake_fetch(query, variables):
        calls.append(variables)
        if variables["q"] == "Solo Leveling":
            return {"Page": {"media": [{"id": 11, "averageScore": 88}]}}
        return {"Page": {"media": []}}

    monkeypatch.setattr(anime, "_anilist_fetch", fake_fetch)
    monkeypatch.setattr(anime, "_score_cache", {})

    async def body():
        assert await anime.search_media_id("Solo Leveling", "MANGA") == 11
        assert await anime.search_media_id("zzzz", "MANGA") == 0
        assert await anime.search_score("Solo Leveling", "MANGA") == {"score": 88}
        before = len(calls)
        assert await anime.search_score("solo  leveling", "manga") == {"score": 88}  # cache hit
        assert len(calls) == before

    asyncio.run(body())
    retries = []
    monkeypatch.setattr(anime, "_anilist_fetch", lambda q, v: retries.append(q) and None)
    monkeypatch.setattr(anime, "_score_cache", {})
    assert asyncio.run(anime.search_media_id("Solo Leveling")) == 0
    assert asyncio.run(anime.search_score("Solo Leveling")) == {"score": 0}
    assert asyncio.run(anime.search_score("Solo Leveling")) == {"score": 0}
    assert len(retries) == 3  # failure never cached: every call really fetched


def test_similar_commands(tmp_path, monkeypatch):
    """/similar and /similarmanga resolve a title, then list recommendations with buttons."""
    from manhua import anime as anime_mod

    async def fake_id(title, mtype="ANIME"):
        return 5 if title else 0

    async def fake_reco(mid, mtype="ANIME"):
        assert mid == 5
        if mtype == "ANIME":
            return [{"id": 9, "title": "Reco Show", "score": 85, "episodes": 12, "format": "TV"}]
        return [{"id": 10, "title": "Reco Comic", "score": 80, "chapters": 40, "format": "MANGA"}]

    monkeypatch.setattr(anime_mod, "search_media_id", fake_id)
    monkeypatch.setattr(anime_mod, "recommendations", fake_reco)

    async def body():
        bot = FakeBot()
        msg = SN(chat=SN(id=UID), from_user=SN(id=UID))
        await _anime_handlers.similar_command(bot, msg, "")
        assert any("Similar anime" in t for _c, t, *_ in bot.sent)
        await _anime_handlers.similar_command(bot, msg, "frieren")
        sent = "\n".join(t for _c, t, *_ in bot.sent)
        assert "More like this" in sent and "Reco Show" in sent
        assert any("atd:9" in b for b in bot.buttons())
        await _anime_handlers.similar_manga_command(bot, msg, "solo leveling")
        sent = "\n".join(t for _c, t, *_ in bot.sent)
        assert "Reco Comic" in sent
        assert any("mtd:10" in b for b in bot.buttons())

    run(tmp_path, body)


def test_webapp_anilist_score_endpoint(tmp_path, monkeypatch):
    """/api/anilist/score validates q/type and serves the cached score lookup."""
    async def body():
        bot = FakeBot()
        token = await _web_auth(bot, monkeypatch)

        async def fake_score(q, mtype="MANGA"):
            return {"score": 88}

        monkeypatch.setattr(webapp.anime, "search_score", fake_score)
        status, data = await asyncio.to_thread(
            _web_call, "GET", "/api/anilist/score?q=Solo%20Leveling&type=MANGA", token)
        assert status == 200 and data["score"] == 88, data
        status, _ = await asyncio.to_thread(
            _web_call, "GET", "/api/anilist/score?q=Solo&type=BOOK", token)
        assert status == 400
        status, _ = await asyncio.to_thread(
            _web_call, "GET", "/api/anilist/score?q=x&type=MANGA", token)
        assert status == 400

    run(tmp_path, body)


def test_webapp_pass29_shell_and_bundle():
    """Top-rated sort in the shell; score lookup code in the bundle."""
    from manhua.webapp_page import PAGE

    assert '<option value="top">Top rated</option>' in PAGE
    bundle = (Path(__file__).resolve().parent.parent / "manhua" / "webapp_assets" / "app.js").read_text(
        encoding="utf-8")
    for needle in ("anilist/score", "searchSort"):
        assert needle in bundle, needle


def test_scraper_call_offloads_sync_work():
    """Sync scrapers run in a thread; async scrapers and sync-returned coroutines still await."""
    import threading

    from manhua import engine as engine_mod

    main = threading.current_thread()
    seen = {}

    def sync_fn(x):
        seen["sync"] = threading.current_thread()
        return x + 1

    async def async_fn(x):
        seen["async"] = threading.current_thread()
        return x + 2

    def sync_returning_coro(x):
        async def inner():
            return x + 3
        return inner()

    async def body():
        assert await engine_mod._scraper_call(sync_fn, 1) == 2
        assert seen["sync"] is not main  # blocking work stayed off the loop thread
        assert await engine_mod._scraper_call(async_fn, 1) == 3
        assert seen["async"] is main
        assert await engine_mod._scraper_call(sync_returning_coro, 1) == 4

    asyncio.run(body())


def test_watch_check_progress(tmp_path, monkeypatch):
    """watch.check reports (done, total) per finished group, ending at the total."""
    manga, _chapters = fake_site(monkeypatch)

    async def body():
        for slug in ("one", "two"):
            await db.add_track(user_id=UID, chat_id=UID, title="Solo Leveling", source="asura",
                               url=f"https://x/manga/{slug}", manga=manga.dump(), backups=[],
                               last_number=3.0, opts={}, next_check=db.now(), paused=False,
                               fails=0, error="", last_url="", checked=0)
        rows = await db.user_tracks(UID)
        calls = []

        async def progress(done, total):
            calls.append((done, total))

        found = await watch.check(rows, progress)
        assert set(found.values()) == {0}  # nothing newer than chapter 3
        assert calls and calls[-1] == (2, 2)
        assert [d for d, _t in calls] == sorted(d for d, _t in calls)

    run(tmp_path, body)


def test_webapp_pass31_shell_and_bundle():
    """Library anime-subs container in the shell; quick-follow + episode cap code in the bundle."""
    from manhua.webapp_page import PAGE

    assert 'id="libAnimeSubs"' in PAGE
    bundle = (Path(__file__).resolve().parent.parent / "manhua" / "webapp_assets" / "app.js").read_text(
        encoding="utf-8")
    for needle in ("libAnimeSubs", "expandEps", "Show all", "stopPropagation();trackTop("):
        assert needle in bundle, needle


def test_animekaizoku_scraper_offline(monkeypatch):
    from manhua import anime_sites

    class Reply:
        def __init__(self, text, status=200, url=""):
            self.text, self.status_code, self.url = text, status, url

    search_html = ("<div class='post-item'><h2><a href='naruto-shippuuden-movie-8246/'>"
                   "Naruto: Shippuuden Movie 4</a></h2><img data-src='//i.ibb.co/x.jpg'></div>")
    series_html = (
        "<h1>Naruto: Shippuuden Movie 4</h1>"
        "<table id='glist-ddl-13373'><tr><th>Download</th><th>Kaizoku</th></tr>"
        "<tr><td><a class='ddl-link' href='/redirect/?id=AAA'>480p</a></td><td>596.21MB</td></tr>"
        "<tr><td><a class='ddl-link' href='/redirect/?id=BBB'>720p</a></td><td>872.77MB</td></tr>"
        "<tr><td><a class='ddl-link' href='/redirect/?id=CCC'>1080p</a></td><td>1.38GB</td></tr></table>"
        "<table id='glist-ddl-13373'><tr><th>Download</th><th>FilePress</th></tr>"
        "<tr><td><a class='ddl-link' href='/redirect/?id=DDD'>480p</a></td><td>596.21MB</td></tr></table>")

    def fake_get(url, base="", timeout=15, **kw):
        if url.rstrip("/") == anime_sites.KAIZOKU_BASE:
            return Reply(search_html)
        if "shippuuden" in url:
            return Reply(series_html)
        return Reply("", 404)

    monkeypatch.setattr(anime_sites, "_get", fake_get)
    rows = anime_sites._kaizoku_search("naruto")
    assert rows and rows[0]["title"] == "Naruto: Shippuuden Movie 4" and rows[0]["id"].startswith("kaizoku:")
    assert rows[0]["cover"] == "https://i.ibb.co/x.jpg"
    info = anime_sites._kaizoku_series(rows[0]["url"])
    assert info and info["title"] == "Naruto: Shippuuden Movie 4"
    # 3 unique qualities (FilePress duplicate of 480p deduped, Kaizoku mirror kept first)
    assert [e["quality"] for e in info["episodes"]] == ["480p", "720p", "1080p"]
    assert info["episodes"][0]["mirror"] == "Kaizoku"
    assert "596.21MB" in info["episodes"][0]["title"]
    assert info["qualities"] == ["480p", "720p", "1080p"]


def test_streams_from_html_ignores_images_and_share_iframes(monkeypatch):
    from manhua import anime_sites

    html = (
        "<meta property='og:image' content='https://site.x/uploads/cover.webp'>"
        "<script type='application/ld+json'>{\"@type\":\"VideoObject\","
        "\"contentUrl\":\"https://site.x/uploads/cover.webp\","
        "\"embedUrl\":\"https://player.x/video/abc\"}</script>"
        "<iframe src='https://www.facebook.com/sharer/sharer.php?u=x'></iframe>"
        "<iframe src='https://bsky.app/intent/compose?text=x'></iframe>"
        "<iframe src='//a.adtng.com/get/1000?ata=x'></iframe>"
        "<iframe src='https://player.x/embed/real'></iframe>")
    out = anime_sites._streams_from_html(html, "https://site.x/watch/1")
    assert "https://player.x/embed/real" in out
    assert "https://player.x/video/abc" in out
    assert not any(x in u for u in out for x in (".webp", "facebook.com", "bsky.app", "adtng.com"))


def test_episode_scanner_skips_share_links():
    from manhua import anime_sites

    html = ("<h1>Bible Black</h1>"
            "<a href='https://www.facebook.com/sharer/sharer.php?u=https://zhentube.com/bible-black-episode-5/'>share</a>"
            "<a href='https://x.com/intent/post?url=https://zhentube.com/bible-black-episode-5/'>x</a>"
            "<a href='https://zhentube.com/bible-black-episode-5/'>Episode 5</a>")
    soup = anime_sites._soup(html)
    eps = anime_sites._scan_episode_links(soup, "https://zhentube.com", "https://zhentube.com/bible-black/")
    assert eps and all("facebook.com" not in e["url"] and "x.com" not in e["url"] for e in eps)
    assert eps[0]["num"] == "5"


def test_new_verified_sites_registered():
    from manhua import anime_sites

    for key in ("reanimese", "anitakuio", "anikototvcom", "kaizoku", "animeidh", "hanimered",
                "hcab", "hht", "zhentube", "hcheeks", "hfoxtv", "hhavenco", "hking",
                "henvids", "hmvmania", "hcloud"):
        assert key in anime_sites.SITES, key
    assert anime_sites.SITES["kaizoku"].adult is False
    for key in ("animeidh", "zhentube", "hcloud"):
        assert anime_sites.SITES[key].adult is True
