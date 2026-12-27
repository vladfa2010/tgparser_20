"""web.py: статистика/посты/теги/графики/аналитика/сен-тимент/внешние MOEX-прокси.
Цель — покрытие всей внутренней логики web.py (кроме AI-эндпоинтов с transformers)."""
import json
from datetime import datetime, timedelta, timezone

import pytest


class TestPages:
    @pytest.mark.parametrize("path", [
        "/", "/charts", "/analytics", "/tag-daily", "/sentiment",
        "/viral", "/sectors", "/wordcloud", "/crossmarket", "/admin",
    ])
    async def test_pages_ok(self, admin_client, path):
        r = await admin_client.get(path)
        assert r.status_code == 200, path
        assert r.headers["content-type"].startswith("text/html")


class TestStatsAndPosts:
    async def test_stats(self, admin_client, rich_posts):
        r = await admin_client.get("/api/stats")
        assert r.status_code == 200
        body = r.json()
        assert body["total_posts"] == 10  # 3 из seed_feeds + 7 rich
        assert body["today_posts"] >= 5
        assert body["week_posts"] >= 5
        assert body["avg_views"] > 0

    async def test_posts_default_and_sort(self, admin_client, rich_posts):
        r = await admin_client.get("/api/posts")
        assert r.status_code == 200
        posts = r.json()["posts"]
        assert len(posts) == 10
        # сортировка по просмотрам
        r = await admin_client.get("/api/posts", params={"sort": "views", "limit": 2})
        views = [p["views"] for p in r.json()["posts"]]
        assert views == sorted(views, reverse=True) and views[0] == 12000
        # пагинация
        r = await admin_client.get("/api/posts", params={"page": 2, "limit": 4})
        assert len(r.json()["posts"]) == 4  # page=2, limit=4
        # поиск
        r = await admin_client.get("/api/posts", params={"search": "дивиденды"})
        assert all("дивиденды" in (p["text"] or "").lower() for p in r.json()["posts"])
        assert len(r.json()["posts"]) >= 1


class TestTagsAndCharts:
    async def test_tags_and_24h(self, admin_client, rich_posts):
        r = await admin_client.get("/api/tags")
        assert r.status_code == 200
        tags = {t["tag"]: t["count"] for t in r.json()["tags"]}
        assert tags["#СБЕР"] == 2 and tags["#MOEX"] == 2  # в окне 24ч
        r = await admin_client.get("/api/tags/24h")
        assert r.status_code == 200

    async def test_charts(self, admin_client, rich_posts):
        r = await admin_client.get("/api/charts/tags")
        assert r.status_code == 200 and r.json()["total_posts"] > 0
        r = await admin_client.get("/api/charts/activity")
        assert r.status_code == 200 and len(r.json()["hours"]) == 168
        r = await admin_client.get("/api/charts/views")
        labels = [b["label"] for b in r.json()["bins"]]
        assert labels == ['0-1K', '1-5K', '5-10K', '10-50K', '50-100K', '100K+']
        r = await admin_client.get("/api/charts/timeline")
        assert r.status_code == 200 and len(r.json()["tags"]) >= 1
        r = await admin_client.get("/api/charts/pairs")
        pairs = [p["pair"] for p in r.json()["pairs"]]
        assert any("#MOEX" in p and "#СБЕР" in p for p in pairs)

    async def test_charts_validation(self, admin_client, rich_posts):
        assert (await admin_client.get("/api/charts/tags", params={"days": 0})).status_code == 422
        assert (await admin_client.get("/api/charts/tags", params={"days": 91})).status_code == 422


class TestAnalytics:
    async def test_alltime_tags(self, admin_client, rich_posts):
        r = await admin_client.get("/api/analytics/alltime-tags")
        assert r.status_code == 200
        tags = {t["tag"]: t for t in r.json()["tags"]}
        assert tags["#СБЕР"]["count"] == 3
        assert tags["#СБЕР"]["total_views"] == 12000 + 9000 + 5000

    async def test_trends(self, admin_client, rich_posts):
        r = await admin_client.get("/api/analytics/trends")
        assert r.status_code == 200
        trends = {t["tag"]: t for t in r.json()["trends"]}
        assert trends["#СБЕР"]["this_week"] == 2
        assert trends["#СБЕР"]["last_week"] == 1
        assert trends["#СБЕР"]["pct"] == 100

    async def test_posts_by_tag(self, admin_client, rich_posts):
        r = await admin_client.get("/api/analytics/posts-by-tag", params={"tag": "#НЕФТЬ"})
        assert r.status_code == 200
        posts = r.json()["posts"]
        assert len(posts) == 1 and "Нефть" in posts[0]["text"]

    async def test_tag_daily(self, admin_client, rich_posts):
        r = await admin_client.get("/api/analytics/tag-daily",
                                   params={"tag": "#СБЕР", "days": 14})
        assert r.status_code == 200
        body = r.json()
        assert len(body["days"]) == 15 and sum(body["counts"]) == 3

    async def test_tag_posts_by_day(self, admin_client, rich_posts):
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        r = await admin_client.get("/api/analytics/tag-posts-by-day",
                                   params={"tag": "#СБЕР", "date": today})
        assert r.status_code == 200 and len(r.json()["posts"]) == 2

    async def test_export_csv(self, admin_client, rich_posts):
        r = await admin_client.get("/api/analytics/export-csv")
        assert r.status_code == 200
        body = r.json()
        assert body["rows"] == 6  # #СБЕР #MOEX #НЕФТЬ + #сбер #рост #прочее (seed)
        assert body["csv"].startswith("hashtag,count,total_views,avg_views")
        assert "#СБЕР,3," in body["csv"]


class TestSentiment:
    async def test_timeline(self, admin_client, rich_posts):
        r = await admin_client.get("/api/sentiment/timeline")
        assert r.status_code == 200
        body = r.json()
        assert len(body["days"]) == 8  # days=7 → 8 точек
        assert sum(body["positive"]) >= 2  # "рост", "растёт", "плюс", "рванул"
        assert sum(body["negative"]) >= 1  # "падает", "коррекция", "обвал"

    async def test_top_words_both_polarities(self, admin_client, rich_posts):
        r = await admin_client.get("/api/sentiment/top-words",
                                   params={"sentiment": "positive"})
        assert r.status_code == 200
        words = {w["text"] for w in r.json()["words"]}
        assert "рост" in words or "растёт" in words
        r = await admin_client.get("/api/sentiment/top-words",
                                   params={"sentiment": "negative"})
        words = {w["text"] for w in r.json()["words"]}
        assert "обвал" in words or "падает" in words


class TestVelocityCorrelationEtc:
    async def test_velocity_alerts(self, admin_client, rich_posts):
        r = await admin_client.get("/api/velocity/alerts")
        assert r.status_code == 200
        alerts = {a["tag"]: a for a in r.json()["alerts"]}
        assert alerts["#СБЕР"]["current"] == 2 and alerts["#СБЕР"]["previous"] == 1

    async def test_correlation_matrix(self, admin_client, rich_posts):
        r = await admin_client.get("/api/correlation/matrix")
        assert r.status_code == 200
        body = r.json()
        assert "#СБЕР" in body["tags"] and "#MOEX" in body["tags"]
        i, j = body["tags"].index("#СБЕР"), body["tags"].index("#MOEX")
        assert body["matrix"][i][j] == 2

    async def test_premarket_intel(self, admin_client, rich_posts):
        r = await admin_client.get("/api/premarket/intel")
        assert r.status_code == 200
        body = r.json()
        assert len(body["days"]) == 8
        assert sum(body["premarket"]) >= 1  # пост в 6:00 UTC (+ seed в течение часа)
        assert sum(body["market"]) >= 4  # посты в 8/10/12/14 UTC

    async def test_viral_posts(self, admin_client, rich_posts):
        r = await admin_client.get("/api/viral/posts")
        assert r.status_code == 200
        posts = r.json()["posts"]
        assert posts[0]["views"] == 12000
        assert len(posts) <= 10

    async def test_sector_rotation(self, admin_client, rich_posts):
        r = await admin_client.get("/api/sector/rotation")
        assert r.status_code == 200
        sectors = {s["name"] for s in r.json()["sectors"]}
        assert "Finance" in sectors  # латинский #MOEX → Finance
        assert "Other" in sectors  # кириллический #СБЕР не мапится на SBER

    async def test_wordcloud(self, admin_client, rich_posts):
        r = await admin_client.get("/api/wordcloud")
        assert r.status_code == 200
        words = {w["text"]: w["count"] for w in r.json()["words"]}
        assert words["#СБЕР"] == 2  # окно 7 дней

    async def test_crossmarket_links(self, admin_client, rich_posts):
        r = await admin_client.get("/api/crossmarket/links")
        assert r.status_code == 200
        body = r.json()
        assert len(body["posts"]) == 4  # #MOEX (хэштег) + moex + нефть + brent/usd
        assert any("Brent" in p["text"] for p in body["posts"])


class TestMoexProxy:
    CANDLE = [100.5, 101.2, 99.1, 102.0, 1000, 5, "2026-12-20 00:00:00"]

    async def test_stock_price_ok(self, admin_client, monkeypatch):
        import urllib.request

        class Resp:
            status = 200

            def read(self):
                return json.dumps({"candles": {"data": [TestMoexProxy.CANDLE]}}).encode()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: Resp())
        r = await admin_client.get("/api/stock/price", params={"ticker": "sber"})
        assert r.status_code == 200
        body = r.json()
        assert body["ticker"] == "SBER"
        assert body["ohlc"] == [[100.5, 101.2, 102.0, 99.1]]  # [open, close, high, low]
        assert body["days"] == ["12-20"]

    async def test_stock_price_no_data(self, admin_client, monkeypatch):
        import urllib.request

        class Resp:
            status = 200

            def read(self):
                return json.dumps({"candles": {"data": []}}).encode()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: Resp())
        r = await admin_client.get("/api/stock/price", params={"ticker": "xxx"})
        assert r.status_code == 200
        assert r.json()["error"] == "No data from MOEX"

    async def test_stock_price_error_500(self, admin_client, monkeypatch):
        import urllib.request

        def boom(req, timeout=None):
            raise OSError("network down")

        monkeypatch.setattr(urllib.request, "urlopen", boom)
        r = await admin_client.get("/api/stock/price", params={"ticker": "sber"})
        assert r.status_code == 500
        assert r.json()["ohlc"] == []

    async def test_intraday_ok_and_error(self, admin_client, monkeypatch):
        import urllib.request

        class Resp:
            status = 200

            def read(self):
                return json.dumps({"candles": {"data": [TestMoexProxy.CANDLE]}}).encode()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: Resp())
        r = await admin_client.get("/api/stock/intraday",
                                   params={"ticker": "sber", "date": "2026-12-20"})
        assert r.status_code == 200
        assert r.json()["times"] == ["00:00"]
        assert r.json()["ticker"] == "SBER"

        def boom(req, timeout=None):
            raise OSError("down")

        monkeypatch.setattr(urllib.request, "urlopen", boom)
        r = await admin_client.get("/api/stock/intraday",
                                   params={"ticker": "sber", "date": "2026-12-20"})
        assert r.status_code == 500


class TestGetSince:
    async def test_anchors_to_future_max_published_at(self, db, seed_feeds):
        import web
        future = datetime.now(timezone.utc).replace(year=2099)
        async with db.async_session() as s:
            s.add(db.Post(channel_id=seed_feeds["testnews"].id,
                          telegram_message_id=500, text="future",
                          published_at=future))
            await s.commit()
        async with db.async_session() as s:
            since = await web.get_since(s, timedelta(days=7))
        assert since.year == 2099
        assert since <= future

    async def test_normal_now_minus_delta(self, db):
        import web
        async with db.async_session() as s:
            since = await web.get_since(s, timedelta(days=3))
        assert (datetime.now(timezone.utc) - since) > timedelta(days=2)
