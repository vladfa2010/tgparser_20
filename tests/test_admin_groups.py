"""API групп фидов: CRUD, slugify (кириллица/мусор), дубликаты, удаление → каналы без группы."""
import pytest


class TestNormalizeSlug:
    @pytest.mark.parametrize("raw,expected", [
        ("Мои Новости", "мои-новости"),
        ("  Дивиденды 2024! ", "дивиденды-2024"),
        ("Oil & Gas", "oil-gas"),
        ("a--b___c", "a-b-c"),
        ("!!!", ""),
        ("---", ""),
    ])
    def test_slugify(self, raw, expected):
        import admin
        assert admin.normalize_slug(raw) == expected


class TestGroupCRUD:
    async def test_create_slug_from_title(self, admin_client):
        r = await admin_post_group(admin_client, "Дивиденды")
        assert r.status_code == 201
        body = r.json()
        assert body["slug"] == "дивиденды"
        assert body["feed"] == "/rss/дивиденды"

    async def test_create_explicit_slug(self, admin_client):
        r = await admin_post_group(admin_client, "!!! Мусор !!!", slug="clean-slug")
        assert r.status_code == 201 and r.json()["slug"] == "clean-slug"

    async def test_create_garbage_title_no_slug_400(self, admin_client):
        r = await admin_post_group(admin_client, "!!!")
        assert r.status_code == 400
        assert "slug" in r.text

    async def test_duplicate_slug_409(self, admin_client):
        await admin_post_group(admin_client, "Первый", slug="dup")
        r = await admin_post_group(admin_client, "Второй", slug="DUP")
        assert r.status_code == 409

    async def test_list_counts_channels(self, admin_client, seed_feeds):
        groups = (await admin_client.get("/api/admin/groups")).json()["groups"]
        news = [g for g in groups if g["slug"] == "news"][0]
        assert news["title"] == "Новости"
        assert news["channel_count"] == 1

    async def test_patch_rename_and_slug_conflict(self, admin_client, seed_feeds):
        g_news = seed_feeds["news"]
        r = await admin_client.patch(f"/api/admin/groups/{g_news.id}",
                                     json={"title": "Лента Новостей v2"})
        assert r.status_code == 200
        # slug конфликт
        r = await admin_client.patch(f"/api/admin/groups/{g_news.id}",
                                     json={"slug": "analytics"})
        assert r.status_code == 409
        # пустой slug
        r = await admin_client.patch(f"/api/admin/groups/{g_news.id}", json={"slug": "!!!"})
        assert r.status_code == 400

    async def test_patch_404(self, admin_client):
        assert (await admin_client.patch("/api/admin/groups/9999",
                                         json={"title": "x"})).status_code == 404

    async def test_delete_detaches_channels(self, admin_client, seed_feeds):
        g_news = seed_feeds["news"]
        r = await admin_client.delete(f"/api/admin/groups/{g_news.id}")
        assert r.status_code == 200
        import db as db_mod
        async with db_mod.async_session() as s:
            ch = await s.get(db_mod.Channel, seed_feeds["testnews"].id)
            assert ch.group_id is None  # канал жив, но без группы
        # фид группы исчез
        r = await admin_client.get("/rss/news")
        assert r.status_code == 404
        # персональный фид канала на месте
        assert (await admin_client.get("/rss/testnews")).status_code == 200
        # повторное удаление → 404
        assert (await admin_client.delete(f"/api/admin/groups/{g_news.id}")).status_code == 404


async def admin_post_group(client, title, slug=None):
    body = {"title": title}
    if slug is not None:
        body["slug"] = slug
    return await client.post("/api/admin/groups", json=body)
