"""db.py: ensure_schema (идемпотентность), get/set_setting, migrate_groups (идемпотентность,
кастомные названия из settings, неизвестный feed_type)."""


class TestEnsureSchema:
    async def test_runs_twice(self, db):
        await db.ensure_schema()
        await db.ensure_schema()  # IF NOT EXISTS — не падает

    async def test_models_roundtrip(self, db):
        async with db.async_session() as s:
            ch = db.Channel(username="m", title="t", feed_type="news")
            s.add(ch)
            await s.flush()
            assert ch.id and ch.is_active is True and ch.backfill_full is False
            g = db.FeedGroup(slug="s", title="T")
            s.add(g)
            await s.flush()
            s.add(db.Post(channel_id=ch.id, telegram_message_id=1, text="x",
                          hashtags=["#a"], published_at=None))
            s.add(db.ParseLog(channel_id=ch.id, posts_parsed=1))
            await s.commit()


class TestSettings:
    async def test_get_default(self, db):
        async with db.async_session() as s:
            assert await db.get_setting(s, "missing_key", "dflt") == "dflt"
            assert await db.get_setting(s, "missing_key") == ""

    async def test_set_and_update(self, db):
        async with db.async_session() as s:
            await db.set_setting(s, "k", "v1")
            await s.commit()
            assert await db.get_setting(s, "k") == "v1"
            await db.set_setting(s, "k", "v2")
            await s.commit()
        async with db.async_session() as s:
            assert await db.get_setting(s, "k") == "v2"

    async def test_none_value_returns_default(self, db):
        async with db.async_session() as s:
            s.add(db.Settings(key="n", value=None))
            await s.commit()
        async with db.async_session() as s:
            assert await db.get_setting(s, "n", "fallback") == "fallback"


class TestMigrateGroups:
    async def test_feed_type_to_groups(self, db):
        async with db.async_session() as s:
            s.add(db.Channel(username="a", feed_type="news"))
            s.add(db.Channel(username="b", feed_type="analytics"))
            s.add(db.Channel(username="c", feed_type=None))
            await s.commit()
        await db.migrate_groups()
        async with db.async_session() as s:
            groups = (await s.execute(db.select(db.FeedGroup))).scalars().all()
            by_slug = {g.slug: g for g in groups}
            assert by_slug["news"].title == "Новости"
            assert by_slug["analytics"].title == "Аналитика"
            for u in ("a", "b", "c"):
                ch = (await s.execute(
                    db.select(db.Channel).where(db.Channel.username == u))).scalar_one()
            ch_a = (await s.execute(
                db.select(db.Channel).where(db.Channel.username == "a"))).scalar_one()
            ch_b = (await s.execute(
                db.select(db.Channel).where(db.Channel.username == "b"))).scalar_one()
            assert ch_a.group_id == by_slug["news"].id and ch_a.feed_type is None
            assert ch_b.group_id == by_slug["analytics"].id and ch_b.feed_type is None

    async def test_custom_title_from_settings(self, db):
        async with db.async_session() as s:
            await db.set_setting(s, "rss_news_title", "Мои Новости")
            s.add(db.Channel(username="a", feed_type="news"))
            await s.commit()
        await db.migrate_groups()
        async with db.async_session() as s:
            g = (await s.execute(
                db.select(db.FeedGroup).where(db.FeedGroup.slug == "news"))).scalar_one()
            assert g.title == "Мои Новости"

    async def test_unknown_feed_type_falls_back_to_slug(self, db):
        async with db.async_session() as s:
            s.add(db.Channel(username="w", feed_type="weird"))
            await s.commit()
        await db.migrate_groups()
        async with db.async_session() as s:
            g = (await s.execute(
                db.select(db.FeedGroup).where(db.FeedGroup.slug == "weird"))).scalar_one()
            assert g.title == "weird"

    async def test_idempotent(self, db):
        async with db.async_session() as s:
            s.add(db.Channel(username="a", feed_type="news"))
            await s.commit()
        await db.migrate_groups()
        await db.migrate_groups()
        await db.migrate_groups()
        async with db.async_session() as s:
            groups = (await s.execute(db.select(db.FeedGroup))).scalars().all()
            assert len(groups) == 1  # дубликатов групп нет
            ch = (await s.execute(
                db.select(db.Channel).where(db.Channel.username == "a"))).scalar_one()
            assert ch.feed_type is None

    async def test_empty_no_commit_ok(self, db):
        await db.migrate_groups()  # нет feed_type — просто ничего не делает
