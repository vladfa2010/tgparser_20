"""markettwits_parser.py: helpers, get_channels (DB-first / env-seed), upsert-хранение,
режимы окна, page-skip (битые страницы), per-message skip, parse_logs. Telethon — фейк."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func

from tests.fakes import (BrokenMessage, FakeEntity, FakeForward, FakeForwardChat,
                         FakeMessage, FakeReplies, FakeTelethonClient)


def make_parser(client):
    """MarketTwitsParser без __init__ (без создания реального TelegramClient)."""
    import markettwits_parser as mtp
    p = mtp.MarketTwitsParser.__new__(mtp.MarketTwitsParser)
    p.client = client
    return p


async def add_channel(db, username="chan", **kw):
    kw.setdefault("is_active", True)
    ch = db.Channel(username=username, **kw)
    async with db.async_session() as s:
        s.add(ch)
        await s.commit()
        await s.refresh(ch)
    return ch


# ─── helpers ─────────────────────────────────────────────────

class TestHelpers:
    def test_extract_hashtags(self):
        import markettwits_parser as mtp
        assert mtp.extract_hashtags("купил #СБЕР и #imoex сегодня") == ["#СБЕР", "#imoex"]
        assert mtp.extract_hashtags(None) == []
        assert mtp.extract_hashtags("") == []

    def test_extract_mentions_and_urls(self):
        import markettwits_parser as mtp
        assert mtp.extract_mentions("via @user и @user2") == ["@user", "@user2"]
        assert mtp.extract_urls("см. https://t.me/x?a=1 и http://y.ru") == \
            ["https://t.me/x?a=1", "http://y.ru"]

    def test_make_text_hash(self):
        import markettwits_parser as mtp
        assert mtp.make_text_hash("abc") == mtp.make_text_hash("abc")
        assert mtp.make_text_hash("abc") != mtp.make_text_hash("abd")
        assert mtp.make_text_hash("") == ""

    def test_get_media_type(self):
        import markettwits_parser as mtp
        assert mtp.get_media_type(FakeMessage(1)) is None
        assert mtp.get_media_type(FakeMessage.with_photo(1)) == "photo"
        assert mtp.get_media_type(FakeMessage.with_video(1)) == "video"
        assert mtp.get_media_type(FakeMessage.with_document(1)) == "document"
        assert mtp.get_media_type(FakeMessage.with_other_media(1)) == "other"

    def test_normalize_username(self):
        import markettwits_parser as mtp
        assert mtp._normalize_username("  @AbC ") == "abc"


# ─── get_channels: DB-first, env-seed ────────────────────────

class TestGetChannels:
    async def test_db_first(self, db, monkeypatch):
        import markettwits_parser as mtp
        monkeypatch.setattr(mtp, "CHANNELS", ["envchan"])  # env игнорируется
        await add_channel(db, "dbchan")
        p = make_parser(FakeTelethonClient())
        async with db.async_session() as s:
            rows = await p.get_channels(s)
            await s.commit()
        assert [c.username for c in rows] == ["dbchan"]

    async def test_empty_db_seeds_from_env_with_feed_type(self, db):
        import markettwits_parser as mtp
        p = make_parser(FakeTelethonClient())
        async with db.async_session() as s:
            rows = await p.get_channels(s)
            await s.commit()
        usernames = {c.username for c in rows}
        assert usernames == {"testnews", "testanalytics", "unassigned"}
        by_name = {c.username: c for c in rows}
        assert by_name["testnews"].feed_type == "news"
        assert by_name["testanalytics"].feed_type == "analytics"
        assert by_name["unassigned"].feed_type is None
        assert by_name["testnews"].title == "@testnews"

    async def test_empty_db_no_env_channels(self, db, monkeypatch):
        import markettwits_parser as mtp
        monkeypatch.setattr(mtp, "CHANNELS", [])
        p = make_parser(FakeTelethonClient())
        async with db.async_session() as s:
            assert await p.get_channels(s) == []

    async def test_inactive_excluded(self, db):
        await add_channel(db, "onchan")
        await add_channel(db, "offchan", is_active=False)
        p = make_parser(FakeTelethonClient())
        async with db.async_session() as s:
            rows = await p.get_channels(s)
        assert [c.username for c in rows] == ["onchan"]


# ─── sync_channel ────────────────────────────────────────────

class TestSyncChannel:
    async def test_metadata_mapped(self, db):
        entity = FakeEntity(id=4242, title="TG Title", about="desc",
                            participants_count=555)
        p = make_parser(FakeTelethonClient(entity=entity))
        ch = await add_channel(db, "syncchan")
        async with db.async_session() as s:
            await p.sync_channel(s, await s.get(db.Channel, ch.id))
            await s.commit()
        async with db.async_session() as s:
            ch = await s.get(db.Channel, ch.id)
            assert ch.telegram_id == 4242
            assert ch.title == "TG Title"
            assert ch.description == "desc"
            assert ch.subscriber_count == 555

    async def test_none_participants_becomes_zero(self, db):
        entity = FakeEntity(participants_count=None)
        p = make_parser(FakeTelethonClient(entity=entity))
        ch = await add_channel(db, "sync2")
        async with db.async_session() as s:
            await p.sync_channel(s, await s.get(db.Channel, ch.id))
            assert ch.subscriber_count == 0


# ─── upsert-хранение через parse_channel ─────────────────────

class TestUpsert:
    async def test_insert_and_counters(self, db):
        msgs = [
            FakeMessage(3, text="купил #СБЕР смотри https://t.me/x @author",
                        views=10, forwards=2, replies=FakeReplies(5)),
            FakeMessage.with_photo(2, text="фото пост", views=None, forwards=None),
            FakeMessage(1, text="репост", forward=FakeForward(
                FakeForwardChat(username="src_chan"))),
        ]
        p = make_parser(FakeTelethonClient(messages=msgs))
        ch = await add_channel(db, "upchan")
        async with db.async_session() as s:
            parsed, new = await p.parse_channel(s, await s.get(db.Channel, ch.id))
            # last_parsed_at/backfill ставятся после последнего flush-чекпоинта —
            # при прямом вызове commit на совести вызывающего (в parse() его
            # делает commit parse-лога)
            await s.commit()
        assert (parsed, new) == (3, 3)
        async with db.async_session() as s:
            rows = (await s.execute(
                db.select(db.Post).where(db.Post.channel_id == ch.id)
                .order_by(db.Post.telegram_message_id))).scalars().all()
        assert len(rows) == 3
        top = rows[2]  # id=3
        assert top.views_count == 10 and top.forwards_count == 2 and top.replies_count == 5
        assert top.hashtags == ["#СБЕР"]
        assert top.mentions == ["@author"]
        assert top.urls == ["https://t.me/x"]
        assert top.has_media is False and top.media_type is None
        assert top.published_at is not None and top.edited_at is None
        photo = rows[1]
        assert photo.has_media is True and photo.media_type == "photo"
        assert photo.views_count == 0  # None → 0
        rep = rows[0]
        assert rep.forward_from == "src_chan"
        # метаданные канала обновлены
        async with db.async_session() as s:
            ch2 = await s.get(db.Channel, ch.id)
            assert ch2.telegram_id is not None and ch2.last_parsed_at is not None

    async def test_update_preserves_published_at(self, db):
        date1 = datetime(2026, 1, 1, tzinfo=timezone.utc)
        date2 = datetime(2026, 6, 1, tzinfo=timezone.utc)
        ch = await add_channel(db, "updchan")
        p1 = make_parser(FakeTelethonClient(
            [FakeMessage(1, text="v1", views=10, date=date1)]))
        async with db.async_session() as s:
            assert await p1.parse_channel(s, await s.get(db.Channel, ch.id)) == (1, 1)
        p2 = make_parser(FakeTelethonClient(
            [FakeMessage(1, text="v2 edited", views=99, date=date2,
                         edit_date=date2)]))
        async with db.async_session() as s:
            assert await p2.parse_channel(s, await s.get(db.Channel, ch.id)) == (1, 0)  # update
        async with db.async_session() as s:
            rows = (await s.execute(
                db.select(db.Post).where(db.Post.channel_id == ch.id))).scalars().all()
        assert len(rows) == 1
        assert rows[0].text == "v2 edited"
        assert rows[0].views_count == 99
        assert rows[0].edited_at == date2
        assert rows[0].published_at == date1  # дата первой публикации не трогается

    async def test_batch_flush_over_200(self, db):
        msgs = [FakeMessage(i, text=f"пост {i}") for i in range(1, 251)]
        p = make_parser(FakeTelethonClient(messages=msgs))
        ch = await add_channel(db, "batchchan")
        async with db.async_session() as s:
            parsed, new = await p.parse_channel(s, await s.get(db.Channel, ch.id))
        assert (parsed, new) == (250, 250)
        async with db.async_session() as s:
            cnt = (await s.execute(
                db.select(func.count()).select_from(db.Post)
                .where(db.Post.channel_id == ch.id))).scalar()
        assert cnt == 250

    async def test_empty_message_skipped(self, db):
        msgs = [FakeMessage(2, text="", media=None), FakeMessage(1, text="ok")]
        p = make_parser(FakeTelethonClient(messages=msgs))
        ch = await add_channel(db, "skipchan")
        async with db.async_session() as s:
            parsed, new = await p.parse_channel(s, await s.get(db.Channel, ch.id))
        assert (parsed, new) == (1, 1)

    async def test_broken_message_skipped_run_continues(self, db):
        msgs = [FakeMessage(3, text="good1"), BrokenMessage(2), FakeMessage(1, text="good2")]
        p = make_parser(FakeTelethonClient(messages=msgs))
        ch = await add_channel(db, "brokenchan")
        async with db.async_session() as s:
            parsed, new = await p.parse_channel(s, await s.get(db.Channel, ch.id))
        assert (parsed, new) == (2, 2)  # экзотика пропущена, прогон жив


# ─── режимы окна ─────────────────────────────────────────────

class TestWindowModes:
    async def test_first_import_2000(self, db, monkeypatch):
        import markettwits_parser as mtp
        monkeypatch.setattr(mtp, "LIMIT", None)
        p = make_parser(FakeTelethonClient([FakeMessage(1, "x")]))
        ch = await add_channel(db, "w1")
        async with db.async_session() as s:
            await p.parse_channel(s, await s.get(db.Channel, ch.id))
        assert p.client.kw_calls[0]["limit"] == 2000

    async def test_update_mode_500(self, db, monkeypatch):
        import markettwits_parser as mtp
        monkeypatch.setattr(mtp, "LIMIT", None)
        ch = await add_channel(db, "w2")
        async with db.async_session() as s:
            s.add(db.Post(channel_id=ch.id, telegram_message_id=1, text="old",
                          published_at=datetime.now(timezone.utc)))
            await s.commit()
        p = make_parser(FakeTelethonClient([FakeMessage(2, "x")]))
        async with db.async_session() as s:
            await p.parse_channel(s, await s.get(db.Channel, ch.id))
        assert p.client.kw_calls[0]["limit"] == 500

    async def test_backfill_full_window_and_flag_cleared(self, db, monkeypatch):
        import markettwits_parser as mtp
        monkeypatch.setattr(mtp, "LIMIT", None)
        ch = await add_channel(db, "w3", backfill_full=True)
        p = make_parser(FakeTelethonClient([FakeMessage(1, "x")]))
        async with db.async_session() as s:
            await p.parse_channel(s, await s.get(db.Channel, ch.id))
            await s.commit()  # flag/last_parsed_at ставятся после flush
        assert p.client.kw_calls[0]["limit"] is None  # полная история (limit=None)
        async with db.async_session() as s:
            assert (await s.get(db.Channel, ch.id)).backfill_full is False

    async def test_backfill_flag_kept_when_nothing_parsed(self, db, monkeypatch):
        import markettwits_parser as mtp
        monkeypatch.setattr(mtp, "LIMIT", None)
        ch = await add_channel(db, "w4", backfill_full=True)
        p = make_parser(FakeTelethonClient([]))  # пустой канал
        async with db.async_session() as s:
            await p.parse_channel(s, await s.get(db.Channel, ch.id))
        async with db.async_session() as s:
            assert (await s.get(db.Channel, ch.id)).backfill_full is True

    async def test_history_flag_full(self, db, monkeypatch):
        import markettwits_parser as mtp
        monkeypatch.setattr(mtp, "LIMIT", None)
        ch = await add_channel(db, "w5")
        p = make_parser(FakeTelethonClient([FakeMessage(1, "x")]))
        async with db.async_session() as s:
            await p.parse_channel(s, await s.get(db.Channel, ch.id), history=True)
        assert p.client.kw_calls[0]["limit"] is None

    async def test_limit_env_overrides(self, db, monkeypatch):
        import markettwits_parser as mtp
        monkeypatch.setattr(mtp, "LIMIT", 42)
        ch = await add_channel(db, "w6", backfill_full=True)  # даже бэкфилл перекрывается
        p = make_parser(FakeTelethonClient([FakeMessage(i, "x") for i in range(100)]))
        async with db.async_session() as s:
            parsed, _ = await p.parse_channel(s, await s.get(db.Channel, ch.id))
        assert p.client.kw_calls[0]["limit"] == 42
        assert parsed == 42


# ─── page-skip: битые страницы ───────────────────────────────

class TestPageSkip:
    async def test_page_error_jumps_cursor_minus_100(self, db, monkeypatch):
        import markettwits_parser as mtp
        monkeypatch.setattr(mtp, "LIMIT", None)
        msgs = [FakeMessage(i, f"m{i}") for i in (400, 350, 300, 250, 200, 150, 100)]
        client = FakeTelethonClient(messages=msgs, fail_calls={1}, fail_after=2)
        p = make_parser(client)
        ch = await add_channel(db, "ps1")
        async with db.async_session() as s:
            parsed, new = await p.parse_channel(s, await s.get(db.Channel, ch.id))
        assert parsed == 5  # 400,350 + 200,150,100 (сообщения старше 250 — без потерь)
        assert client.calls == 2
        assert client.kw_calls[1]["max_id"] == 250  # курсор прыгнул на -100
        async with db.async_session() as s:
            ids = set((await s.execute(
                db.select(db.Post.telegram_message_id)
                .where(db.Post.channel_id == ch.id))).scalars().all())
        assert ids == {400, 350, 200, 150, 100}

    async def test_two_bad_pages_then_success(self, db, monkeypatch):
        import markettwits_parser as mtp
        monkeypatch.setattr(mtp, "LIMIT", None)
        msgs = [FakeMessage(i, f"m{i}") for i in (400, 350, 300, 250, 200, 150, 100)]
        client = FakeTelethonClient(messages=msgs, fail_calls={1, 2}, fail_after=2)
        p = make_parser(client)
        ch = await add_channel(db, "ps2")
        async with db.async_session() as s:
            parsed, _ = await p.parse_channel(s, await s.get(db.Channel, ch.id))
        assert client.calls == 3
        assert parsed == 4  # 400,350 + 200,150 (300 и 100 — жертвы битых страниц)
        assert client.kw_calls[1]["max_id"] == 250
        assert client.kw_calls[2]["max_id"] == 50

    async def test_bad_page_before_first_message_raises(self, db, monkeypatch):
        import markettwits_parser as mtp
        monkeypatch.setattr(mtp, "LIMIT", None)
        client = FakeTelethonClient(messages=[FakeMessage(1, "x")], fail_calls={1})
        p = make_parser(client)
        ch = await add_channel(db, "ps3")
        async with db.async_session() as s:
            with pytest.raises(ValueError):
                await p.parse_channel(s, await s.get(db.Channel, ch.id))


# ─── parse(): полный прогон + parse_logs ─────────────────────

class TestParse:
    async def test_full_run_writes_logs(self, db, monkeypatch):
        import markettwits_parser as mtp
        monkeypatch.setattr(mtp, "LIMIT", None)
        await add_channel(db, "run1")
        await add_channel(db, "run2")
        # у каждого канала свой telegram_id (уникальный в БД)
        p = make_parser(FakeTelethonClient(
            [FakeMessage(2, "b"), FakeMessage(1, "a")],
            entity={"run1": FakeEntity(id=9001), "run2": FakeEntity(id=9002)}))
        await p.parse()
        async with db.async_session() as s:
            logs = (await s.execute(db.select(db.ParseLog))).scalars().all()
            posts = (await s.execute(db.select(db.Post))).scalars().all()
        assert len(logs) == 2
        assert all(l.posts_parsed == 2 and l.posts_new == 2 for l in logs)
        assert all(l.duration_ms is not None and l.finished_at for l in logs)
        assert len(posts) == 4

    async def test_channel_error_logged_and_truncated(self, db, monkeypatch):
        import markettwits_parser as mtp
        monkeypatch.setattr(mtp, "LIMIT", None)
        ch = await add_channel(db, "failchan")
        long_error = "первая строка\n" + "x" * 500
        client = FakeTelethonClient()

        async def boom(username):
            raise RuntimeError(long_error)

        client.get_entity = boom
        p = make_parser(client)
        await p.parse()
        async with db.async_session() as s:
            log = (await s.execute(
                db.select(db.ParseLog).where(db.ParseLog.channel_id == ch.id))).scalar_one()
        assert log.posts_parsed == 0
        assert log.error_message.startswith("[failchan] первая строка")
        assert len(log.error_message) <= 300 + len("[failchan] ")
        assert "\n" not in log.error_message  # только первая строка

    async def test_failing_channel_does_not_stop_others(self, db, monkeypatch):
        import markettwits_parser as mtp
        monkeypatch.setattr(mtp, "LIMIT", None)
        await add_channel(db, "okchan")
        bad = await add_channel(db, "badchan")
        good_client = FakeTelethonClient([FakeMessage(1, "fine")])
        p = make_parser(good_client)

        orig_get_entity = good_client.get_entity

        async def selective(username):
            if username == "badchan":
                raise RuntimeError("private channel")
            return await orig_get_entity(username)

        good_client.get_entity = selective
        await p.parse()
        async with db.async_session() as s:
            logs = (await s.execute(db.select(db.ParseLog))).scalars().all()
            posts = (await s.execute(db.select(db.Post))).scalars().all()
        assert len(logs) == 2
        assert len(posts) == 1  # okchan распарсился несмотря на падение badchan

    async def test_no_channels_noop(self, db, monkeypatch):
        import markettwits_parser as mtp
        monkeypatch.setattr(mtp, "CHANNELS", [])
        p = make_parser(FakeTelethonClient())
        await p.parse()  # ничего не падает, логов нет
        async with db.async_session() as s:
            assert (await s.execute(db.select(db.ParseLog))).scalars().all() == []


# ─── _validate ───────────────────────────────────────────────

class TestValidate:
    def test_missing_api_id_exits(self, monkeypatch, capsys):
        import markettwits_parser as mtp
        monkeypatch.setattr(mtp, "TG_API_ID", 0)
        with pytest.raises(SystemExit):
            mtp._validate()
        assert "TG_API_ID" in capsys.readouterr().out

    def test_missing_hash_exits(self, monkeypatch, capsys):
        import markettwits_parser as mtp
        monkeypatch.setattr(mtp, "TG_API_HASH", "")
        with pytest.raises(SystemExit):
            mtp._validate()
        assert "TG_API_HASH" in capsys.readouterr().out

    def test_missing_session_exits(self, monkeypatch, capsys):
        import markettwits_parser as mtp
        monkeypatch.setattr(mtp, "TG_STRING_SESSION", "")
        monkeypatch.setattr(mtp, "TG_SESSION", "/nonexistent/path/session")
        with pytest.raises(SystemExit):
            mtp._validate()
        assert "session" in capsys.readouterr().out.lower()

    def test_ok_with_string_session(self, monkeypatch):
        import markettwits_parser as mtp
        monkeypatch.setattr(mtp, "TG_API_ID", 1)
        monkeypatch.setattr(mtp, "TG_API_HASH", "h")
        monkeypatch.setattr(mtp, "TG_STRING_SESSION", "sess")
        mtp._validate()  # не падает


class _EmptyIter:
    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration


class TestRunLoops:
    """run_once/run_scheduled/init_db с фейк-клиентом (без сети)."""

    class _Client:
        def __init__(self):
            self.started = False
            self.disconnected = False
            self.entity = FakeEntity()

        async def start(self):
            self.started = True

        async def disconnect(self):
            self.disconnected = True

        async def get_me(self):
            return type("Me", (), {"first_name": "Test", "username": "tester"})()

        async def get_entity(self, username):
            return self.entity

        def iter_messages(self, entity, **kwargs):
            return _EmptyIter()

    async def test_init_db_runs_schema_and_migration(self, db, monkeypatch):
        import markettwits_parser as mtp
        monkeypatch.setattr(mtp, "CHANNELS", [])
        p = make_parser(self._Client())
        await p.init_db()  # ensure_schema + migrate_groups — не падает

    async def test_run_once_full_cycle(self, db, monkeypatch):
        import markettwits_parser as mtp
        monkeypatch.setattr(mtp, "LIMIT", None)
        monkeypatch.setattr(mtp, "TG_STRING_SESSION", "sess")  # _validate ок
        await add_channel(db, "once")
        client = self._Client()
        p = make_parser(client)
        await p.run_once()
        assert client.started and client.disconnected

    async def test_run_scheduled_loop_interrupts_cleanly(self, db, monkeypatch):
        import asyncio
        import markettwits_parser as mtp
        monkeypatch.setattr(mtp, "LIMIT", None)
        monkeypatch.setattr(mtp, "TG_STRING_SESSION", "sess")
        monkeypatch.setattr(mtp, "INTERVAL_SEC", 1)
        await add_channel(db, "sched")

        async def interrupt(_):
            raise KeyboardInterrupt

        monkeypatch.setattr(asyncio, "sleep", interrupt)
        client = self._Client()
        p = make_parser(client)
        with pytest.raises(KeyboardInterrupt):
            await p.run_scheduled()
        assert client.started and client.disconnected
