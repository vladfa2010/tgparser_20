"""Добавочное покрытие: AI-эндпоинты (фейк-модулями), фолбэк тегов, углы auth/db."""
import sys
from datetime import datetime, timedelta, timezone

import pytest


class TestAiEndpoints:
    """/api/sentiment/ai* — через фейковый модуль sentiment_ai (без transformers/torch)."""

    @pytest.fixture()
    def fake_ai(self, monkeypatch):
        import web

        class FakeSentimentAI:
            @staticmethod
            def analyze(text):
                return {"label": "positive", "score": 0.9}

            @staticmethod
            def _ai_sentiment(text):
                if "плохо" in text.lower():
                    return "negative", 0.85, "ai"
                return "positive", 0.92, "lexicon"

            @staticmethod
            def get_stats():
                return {"model": "fake-rubert", "cache_hits": 0}

        monkeypatch.setitem(sys.modules, "sentiment_ai", FakeSentimentAI)
        monkeypatch.setattr(web, "_sentiment_ai", None)  # сброс lazy-кеша
        return FakeSentimentAI

    async def test_ai_single(self, admin_client, fake_ai):
        r = await admin_client.get("/api/sentiment/ai", params={"text": "Рынок растёт"})
        assert r.status_code == 200
        body = r.json()
        assert body["text"] == "Рынок растёт" and body["result"]["label"] == "positive"

    async def test_ai_timeline(self, admin_client, fake_ai, rich_posts):
        r = await admin_client.get("/api/sentiment/ai-timeline")
        assert r.status_code == 200
        body = r.json()
        assert len(body["days"]) == 8
        assert sum(body["positive"]) >= 1
        assert body["model"]["model"] == "fake-rubert"

    async def test_ai_posts_filter(self, admin_client, fake_ai, rich_posts):
        r = await admin_client.get("/api/sentiment/ai-posts", params={"sentiment": "negative"})
        assert r.status_code == 200
        for p in r.json()["posts"]:
            assert p["sentiment"] == "negative" and p["score"] >= 0.6

    async def test_ai_stats(self, admin_client, fake_ai):
        r = await admin_client.get("/api/sentiment/ai-stats")
        assert r.status_code == 200 and r.json()["model"] == "fake-rubert"

    async def test_ai_single_validation(self, admin_client, fake_ai):
        assert (await admin_client.get("/api/sentiment/ai", params={"text": ""})).status_code == 422

    async def test_ai_error_without_model(self, admin_client, monkeypatch):
        """Модуля sentiment_ai нет (ImportError) → 500 с текстом ошибки."""
        import web
        monkeypatch.delitem(sys.modules, "sentiment_ai", raising=False)
        # имитация отсутствующего модуля: блокируем импорт
        import builtins
        real_import = builtins.__import__

        def blocked(name, *a, **k):
            if name == "sentiment_ai":
                raise ImportError("No module named 'sentiment_ai'")
            return real_import(name, *a, **k)

        monkeypatch.setattr(web, "_sentiment_ai", None)
        monkeypatch.setattr(builtins, "__import__", blocked)
        r = await admin_client.get("/api/sentiment/ai", params={"text": "x"})
        assert r.status_code == 500


class TestTagsFallback:
    async def test_alltime_fallback_when_window_empty(self, admin_client, db):
        """В окне нет постов с тегами → фолбэк на всю историю."""
        ch = db.Channel(username="oldchan", is_active=True)
        async with db.async_session() as s:
            s.add(ch)
            await s.flush()
            s.add(db.Post(channel_id=ch.id, telegram_message_id=1, text="старое",
                          hashtags=["#старое"],
                          published_at=datetime.now(timezone.utc) - timedelta(days=30)))
            await s.commit()
        r = await admin_client.get("/api/tags", params={"hours": 24})
        assert r.status_code == 200
        tags = [t["tag"] for t in r.json()["tags"]]
        assert "#старое" in tags  # из фолбэка на всю историю


class TestAuthEdges:
    async def test_tampered_cookie_rejected(self, client, admin_client, db):
        """Подделанная подпись токена → get_current_user None → 401."""
        import auth
        async with db.async_session() as s:
            sv = await db.get_setting(s, "admin_session_version", "1")
        bad = auth._issue_token("admin", sv)[:-2] + "xx"
        r = await client.get("/api/admin/channels",
                             cookies={auth.COOKIE_NAME: bad})
        assert r.status_code == 401

    async def test_require_admin_raises_directly(self, db):
        """require_admin сам бросает 401 (auth_guard до эндпоинта не пускает)."""
        import auth
        from fastapi import HTTPException
        req = type("R", (), {"cookies": {}})()
        with pytest.raises(HTTPException) as ei:
            await auth.require_admin(req)
        assert ei.value.status_code == 401


class TestDbModuleReload:
    """Строки db.py, зависящие от env на импорте (URL-rewrite, пустой DATABASE_URL)."""

    async def test_postgres_scheme_rewritten(self, monkeypatch):
        import importlib
        import db as db_orig
        saved = db_orig
        monkeypatch.setenv("DATABASE_URL",
                           "postgresql://vladislavbaklykov@localhost:5432/tgparser_pytest")
        reloaded = importlib.reload(db_orig)
        assert reloaded.DATABASE_URL.startswith("postgresql+asyncpg://")
        monkeypatch.undo()
        importlib.reload(saved)  # вернуть модуль в исходное состояние

    async def test_postgres_old_scheme_rewritten(self, monkeypatch):
        import importlib
        import db as db_orig
        saved = db_orig
        monkeypatch.setenv("DATABASE_URL",
                           "postgres://vladislavbaklykov@localhost:5432/tgparser_pytest")
        reloaded = importlib.reload(db_orig)
        assert reloaded.DATABASE_URL.startswith("postgresql+asyncpg://")
        assert "postgres://" not in reloaded.DATABASE_URL.replace("postgresql+asyncpg://", "")
        monkeypatch.undo()
        importlib.reload(saved)

    async def test_no_database_url(self, monkeypatch):
        import importlib
        import db as db_orig
        saved = db_orig
        monkeypatch.delenv("DATABASE_URL", raising=False)
        reloaded = importlib.reload(db_orig)
        assert reloaded.engine is None
        with pytest.raises(RuntimeError):
            await reloaded.ensure_schema()
        monkeypatch.undo()
        importlib.reload(saved)


class TestAdminEdges:
    async def test_patch_group_slug_success(self, admin_client, seed_feeds):
        g = seed_feeds["news"]
        r = await admin_client.patch(f"/api/admin/groups/{g.id}",
                                     json={"slug": "renamed-slug"})
        assert r.status_code == 200
        import db as db_mod
        async with db_mod.async_session() as s:
            grp = await s.get(db_mod.FeedGroup, g.id)
            assert grp.slug == "renamed-slug"
