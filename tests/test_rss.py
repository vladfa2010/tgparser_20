"""RSS-отдача: /rss (env-каналы), /rss/{slug} (группа vs канал), /rss/opml,
title-resolution, XML-экранирование, лимиты, кеш, Cache-Control, без CORS."""
import time
from datetime import datetime, timezone

import pytest


class TestLegacyRss:
    async def test_env_channels_default(self, client, seed_feeds, monkeypatch):
        monkeypatch.setattr("web._RSS_CHANNELS", ["testnews"])
        r = await client.get("/rss")
        assert r.status_code == 200
        assert "Новость: рост рынка" in r.text
        assert "Аналитика: цель" not in r.text
        assert "<title>MarketTwits</title>" not in r.text  # многоканальный заголовок

    async def test_multi_channel_title(self, client, seed_feeds, monkeypatch):
        monkeypatch.setattr("web._RSS_CHANNELS", ["testnews", "testanalytics"])
        r = await client.get("/rss")
        assert "<title>MarketTwits</title>" in r.text
        assert "Финансы, рынки и экономика" in r.text

    async def test_channel_filter_param(self, client, seed_feeds):
        r = await client.get("/rss", params={"channel": "testanalytics"})
        assert r.status_code == 200
        assert "<title>testanalytics</title>" in r.text
        assert "Аналитика: цель" in r.text
        assert "Новость: рост" not in r.text
        # множественный фильтр
        r = await client.get("/rss", params={"channel": "testnews, testanalytics"})
        assert "Новость: рост" in r.text and "Аналитика: цель" in r.text

    async def test_limit_validation(self, client, seed_feeds):
        assert (await client.get("/rss", params={"limit": 0})).status_code == 422
        assert (await client.get("/rss", params={"limit": 201})).status_code == 422

    async def test_xml_escaping_and_headers(self, client, db, seed_feeds):
        ch_id = seed_feeds["testnews"].id
        async with db.async_session() as s:
            s.add(db.Post(channel_id=ch_id, telegram_message_id=99,
                          text="a & b <tag> \"q\"", views_count=1,
                          published_at=datetime.now(timezone.utc)))
            await s.commit()
        r = await client.get("/rss/testnews")
        assert r.status_code == 200
        assert "a &amp; b &lt;tag&gt;" in r.text
        assert "a & b <tag>" not in r.text
        assert r.headers["content-type"].startswith("application/rss+xml")
        assert r.headers["cache-control"] == "max-age=300, public"
        assert "<pubDate>" in r.text and "<guid>" in r.text
        assert 'url="https://t.me/testnews"' in r.text


class TestRssSlug:
    async def test_group_feed(self, client, seed_feeds):
        r = await client.get("/rss/news")
        assert r.status_code == 200
        assert "<title>Новости</title>" in r.text
        assert "Новость: рост рынка" in r.text
        assert "Аналитика: цель" not in r.text
        assert "Пост без потока" not in r.text

    async def test_channel_feed(self, client, seed_feeds):
        r = await client.get("/rss/unassigned")
        assert r.status_code == 200
        assert "<title>Без потока</title>" in r.text
        assert "Пост без потока" in r.text
        assert "Лента канала @unassigned" in r.text

    async def test_at_prefix_and_case(self, client, seed_feeds):
        assert (await client.get("/rss/@testnews")).status_code == 200
        r = await client.get("/rss/TESTNEWS")
        assert r.status_code == 200 and "Новость: рост" in r.text

    async def test_title_resolution_rss_title_priority(self, client, admin_client, seed_feeds):
        ch_id = seed_feeds["testanalytics"].id
        await admin_client.patch(f"/api/admin/channels/{ch_id}",
                                 json={"rss_title": "Кастом 2"})
        r = await client.get("/rss/testanalytics")
        assert "<title>Кастом 2</title>" in r.text
        await admin_client.patch(f"/api/admin/channels/{ch_id}", json={"rss_title": ""})
        r = await client.get("/rss/testanalytics")
        assert "<title>Тестовая Аналитика</title>" in r.text

    async def test_title_fallback_to_username(self, client, db, seed_feeds):
        # title=NULL → fallback на username
        async with db.async_session() as s:
            ch = await s.get(db.Channel, seed_feeds["unassigned"].id)
            ch.title = None
            await s.commit()
        r = await client.get("/rss/unassigned")
        assert "<title>unassigned</title>" in r.text

    async def test_group_wins_over_channel_with_same_name(self, client, db, seed_feeds):
        async with db.async_session() as s:
            g = db.FeedGroup(slug="twins", title="Группа-Близнец")
            s.add(g)
            ch_a = db.Channel(username="in-group", title="В группе", is_active=True)
            ch_b = db.Channel(username="twins", title="Канал-Близнец", is_active=True)
            s.add_all([ch_a, ch_b])
            await s.flush()
            now = datetime.now(timezone.utc)
            s.add_all([
                db.Post(channel_id=ch_a.id, telegram_message_id=1, text="Пост группы",
                        published_at=now),
                db.Post(channel_id=ch_b.id, telegram_message_id=1, text="Пост канала",
                        published_at=now),
            ])
            ch_a.group_id = g.id
            await s.commit()
        r = await client.get("/rss/twins")
        assert r.status_code == 200
        assert "<title>Группа-Близнец</title>" in r.text
        assert "Пост группы" in r.text
        assert "Пост канала" not in r.text  # совпадение: приоритет у группы

    async def test_inactive_channel_404_and_excluded_from_group(self, client, admin_client,
                                                                seed_feeds):
        ch_id = seed_feeds["testanalytics"].id
        await admin_client.patch(f"/api/admin/channels/{ch_id}", json={"is_active": False})
        assert (await client.get("/rss/testanalytics")).status_code == 404
        r = await client.get("/rss/analytics")
        assert "Аналитика: цель" not in r.text

    async def test_not_found(self, client, seed_feeds):
        r = await client.get("/rss/no_such_thing")
        assert r.status_code == 404
        assert "not found" in r.text

    async def test_limit_and_validation(self, client, db, seed_feeds):
        ch_id = seed_feeds["testnews"].id
        async with db.async_session() as s:
            for i in range(5):
                s.add(db.Post(channel_id=ch_id, telegram_message_id=100 + i,
                              text=f"пост {i}", published_at=datetime.now(timezone.utc)))
            await s.commit()
        r = await client.get("/rss/testnews", params={"limit": 1})
        assert r.status_code == 200 and r.text.count("<item>") == 1
        assert (await client.get("/rss/testnews", params={"limit": 0})).status_code == 422
        assert (await client.get("/rss/testnews", params={"limit": 500})).status_code == 422


class TestOpml:
    async def test_composition_and_escaping(self, client, admin_client, seed_feeds):
        ch_id = seed_feeds["testanalytics"].id
        await admin_client.patch(f"/api/admin/channels/{ch_id}",
                                 json={"rss_title": 'А & "Б"'})
        r = await client.get("/rss/opml")
        assert r.status_code == 200
        assert '<?xml version="1.0" encoding="UTF-8"?>' in r.text
        assert '<opml version="1.0">' in r.text
        # группы + каналы
        assert 'xmlUrl="http://test/rss/news"' in r.text
        assert 'xmlUrl="http://test/rss/analytics"' in r.text
        assert 'xmlUrl="http://test/rss/unassigned"' in r.text
        assert 'xmlUrl="http://test/rss/testnews"' in r.text
        # эскейпинг & и " в названии
        assert 'text="А &amp; &quot;Б&quot;"' in r.text
        assert r.headers["content-type"].startswith("text/x-opml")
        assert r.headers["cache-control"] == "max-age=300, public"

    async def test_https_via_forwarded_proto(self, client, seed_feeds):
        r = await client.get("/rss/opml",
                             headers={"x-forwarded-proto": "https"})
        assert 'xmlUrl="https://test/rss/news"' in r.text


class TestRssCache:
    async def test_same_object_until_invalidated(self, client, admin_client, seed_feeds):
        r1 = await client.get("/rss/news")
        # меняем данные напрямую в обход инвалидации — кеш должен отдать старое
        async def add():
            import db as db_mod
            async with db_mod.async_session() as s:
                s.add(db_mod.Post(channel_id=seed_feeds["testnews"].id,
                                  telegram_message_id=777, text="Свежий пост обхода",
                                  published_at=datetime.now(timezone.utc)))
                await s.commit()
        await add()
        r2 = await client.get("/rss/news")
        assert r1.text == r2.text
        assert "Свежий пост обхода" not in r2.text
        # мутация через админку инвалидирует кеш
        await admin_client.patch(f"/api/admin/channels/{seed_feeds['testnews'].id}",
                                 json={"rss_title": "Новое имя"})
        r3 = await client.get("/rss/news")
        assert "Свежий пост обхода" in r3.text
        # rss_title канала действует на ПЕРСОНАЛЬНЫЙ фид, не на групповой
        r4 = await client.get("/rss/testnews")
        assert "<title>Новое имя</title>" in r4.text

    async def test_ttl_expiry_via_monotonic(self, client, seed_feeds, monkeypatch):
        import rsscache
        fake_t = time.monotonic()
        monkeypatch.setattr(rsscache.time, "monotonic", lambda: fake_t)
        r1 = await client.get("/rss/news")
        async def add():
            import db as db_mod
            async with db_mod.async_session() as s:
                s.add(db_mod.Post(channel_id=seed_feeds["testnews"].id,
                                  telegram_message_id=778, text="Пост после TTL",
                                  published_at=datetime.now(timezone.utc)))
                await s.commit()
        await add()
        # в пределах TTL — кеш
        fake_t += rsscache.TTL_SEC - 1
        r2 = await client.get("/rss/news")
        assert r2.text == r1.text
        # TTL истёк — пересчёт
        fake_t += 2
        r3 = await client.get("/rss/news")
        assert "Пост после TTL" in r3.text

    async def test_opml_cached(self, client, seed_feeds):
        import rsscache
        r1 = await client.get("/rss/opml")
        assert "/rss/opml" in rsscache._store
        assert (await client.get("/rss/opml")).text == r1.text
