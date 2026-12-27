"""API каналов: CRUD, нормализация username, дубликаты 409, PATCH-опции, backfill, last_error."""
import pytest


class TestNormalizeUsername:
    @pytest.mark.parametrize("raw,expected", [
        ("@SomeName", "somename"),
        ("  @Spaced  ", "spaced"),
        ("https://t.me/SomeName", "somename"),
        ("http://telegram.me/SomeName", "somename"),
        ("https://t.me/some_name/123", "some_name/123"),  # путь не режется
        ("UPPER_case", "upper_case"),
    ])
    def test_variants(self, raw, expected):
        import admin
        assert admin.normalize_username(raw) == expected

    def test_bare_tme_prefix_without_scheme_is_not_stripped(self):
        """Фактическое поведение: префикс режется только со схемой http(s)://.
        Известное расхождение с docstring («t.me/name → name») — зафиксировано как баг."""
        import admin
        assert admin.normalize_username("t.me/SomeName/") == "t.me/somename"

    def test_empty(self):
        import admin
        assert admin.normalize_username("@@@") == ""
        assert admin.normalize_username("https://t.me/") == ""


class TestChannelCRUD:
    async def test_create_normalizes_username(self, admin_client):
        r = await admin_client.post("/api/admin/channels",
                                    json={"username": "https://t.me/NewChannel"})
        assert r.status_code == 201
        assert r.json()["username"] == "newchannel"
        assert "докачка" in r.json()["note"]
        # legacy feed_type игнорируется — канал без группы
        r = await admin_client.post("/api/admin/channels",
                                    json={"username": "@Legacy", "feed_type": "news"})
        assert r.status_code == 201
        chans = (await admin_client.get("/api/admin/channels")).json()["channels"]
        legacy = [c for c in chans if c["username"] == "legacy"][0]
        assert legacy["group_id"] is None

    async def test_create_empty_username_400(self, admin_client):
        r = await admin_client.post("/api/admin/channels", json={"username": "@@@"})
        assert r.status_code == 400
        assert "Пустой username" in r.text
        r = await admin_client.post("/api/admin/channels", json={"username": ""})
        assert r.status_code == 422  # pydantic min_length

    async def test_duplicate_409(self, admin_client):
        await admin_client.post("/api/admin/channels", json={"username": "@dup"})
        r = await admin_client.post("/api/admin/channels", json={"username": "https://t.me/DUP"})
        assert r.status_code == 409

    async def test_list_shows_post_count_and_error(self, admin_client, seed_feeds, db):
        from datetime import datetime, timezone
        async with db.async_session() as s:
            s.add(db.ParseLog(channel_id=seed_feeds["testnews"].id,
                              error_message="[testnews] channel not found",
                              finished_at=datetime.now(timezone.utc)))
            await s.commit()
        chans = (await admin_client.get("/api/admin/channels")).json()["channels"]
        news = [c for c in chans if c["username"] == "testnews"][0]
        assert news["post_count"] == 1
        assert news["group_title"] == "Новости"
        assert news["last_error"] == "[testnews] channel not found"
        assert news["is_active"] is True
        assert news["last_run_at"] is not None

    async def test_patch_rename_and_conflict(self, admin_client, seed_feeds):
        ch_id = seed_feeds["testnews"].id
        r = await admin_client.patch(f"/api/admin/channels/{ch_id}",
                                     json={"username": "@renamed_news"})
        assert r.status_code == 200
        # конфликт с другим каналом
        r = await admin_client.patch(f"/api/admin/channels/{ch_id}",
                                     json={"username": "testanalytics"})
        assert r.status_code == 409
        # пустой username
        r = await admin_client.patch(f"/api/admin/channels/{ch_id}",
                                     json={"username": "@@@"})
        assert r.status_code == 400

    async def test_patch_rss_title_set_and_reset(self, admin_client, seed_feeds):
        ch_id = seed_feeds["testanalytics"].id
        assert (await admin_client.patch(f"/api/admin/channels/{ch_id}",
                                         json={"rss_title": "  Кастомное имя  "})).status_code == 200
        import db as db_mod
        async with db_mod.async_session() as s:
            ch = await s.get(db_mod.Channel, ch_id)
            assert ch.rss_title == "Кастомное имя"
        # пустая строка → сброс в None
        await admin_client.patch(f"/api/admin/channels/{ch_id}", json={"rss_title": ""})
        async with db_mod.async_session() as s:
            ch = await s.get(db_mod.Channel, ch_id)
            assert ch.rss_title is None

    async def test_patch_group_assignment(self, admin_client, seed_feeds):
        ch_id = seed_feeds["unassigned"].id
        g_id = seed_feeds["news"].id
        r = await admin_client.patch(f"/api/admin/channels/{ch_id}", json={"group_id": g_id})
        assert r.status_code == 200
        # несуществующая группа → 404
        r = await admin_client.patch(f"/api/admin/channels/{ch_id}", json={"group_id": 9999})
        assert r.status_code == 404
        assert "Группа не найдена" in r.text
        # 0 → убрать из группы
        r = await admin_client.patch(f"/api/admin/channels/{ch_id}", json={"group_id": 0})
        assert r.status_code == 200
        import db as db_mod
        async with db_mod.async_session() as s:
            ch = await s.get(db_mod.Channel, ch_id)
            assert ch.group_id is None

    async def test_patch_is_active(self, admin_client, seed_feeds):
        ch_id = seed_feeds["unassigned"].id
        await admin_client.patch(f"/api/admin/channels/{ch_id}", json={"is_active": False})
        import db as db_mod
        async with db_mod.async_session() as s:
            assert (await s.get(db_mod.Channel, ch_id)).is_active is False
        await admin_client.patch(f"/api/admin/channels/{ch_id}", json={"is_active": True})
        async with db_mod.async_session() as s:
            assert (await s.get(db_mod.Channel, ch_id)).is_active is True

    async def test_patch_404(self, admin_client):
        assert (await admin_client.patch("/api/admin/channels/9999",
                                         json={"is_active": False})).status_code == 404

    async def test_delete(self, admin_client):
        r = await admin_client.post("/api/admin/channels", json={"username": "todelete"})
        chans = (await admin_client.get("/api/admin/channels")).json()["channels"]
        cid = [c["id"] for c in chans if c["username"] == "todelete"][0]
        assert (await admin_client.delete(f"/api/admin/channels/{cid}")).status_code == 200
        assert (await admin_client.delete(f"/api/admin/channels/{cid}")).status_code == 404

    async def test_backfill_flag(self, admin_client, seed_feeds):
        ch_id = seed_feeds["testnews"].id
        r = await admin_client.post(f"/api/admin/channels/{ch_id}/backfill")
        assert r.status_code == 200 and "докачка" in r.json()["note"]
        import db as db_mod
        async with db_mod.async_session() as s:
            assert (await s.get(db_mod.Channel, ch_id)).backfill_full is True
        assert (await admin_client.post("/api/admin/channels/9999/backfill")).status_code == 404
