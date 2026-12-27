"""Общий conftest: тестовая БД на локальном PostgreSQL + env до импорта db/web.

ВАЖНО: DATABASE_URL и прочие переменные устанавливаются ЗДЕСЬ, на импорте
conftest (до импорта db.py / auth.py / web.py / markettwits_parser.py, которые
читают env на импорте). Боевая БД (render.com) не используется — только
локальный PostgreSQL localhost:5432, база tgparser_pytest (DROP/CREATE на сессию).
"""
import os
import sys
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TEST_DB = "tgparser_pytest"
ADMIN_DSN = "postgresql://vladislavbaklykov@localhost:5432/postgres"
TEST_DSN = f"postgresql+asyncpg://vladislavbaklykov@localhost:5432/{TEST_DB}"

# ─── env до импорта модулей проекта ──────────────────────────
os.environ["DATABASE_URL"] = TEST_DSN
os.environ.setdefault("JWT_SECRET", "test_secret_" + "0" * 32)
os.environ.setdefault("ADMIN_USERNAME", "admin")
os.environ.setdefault("ADMIN_PASSWORD", "test_password_123")
os.environ.setdefault("CHANNELS", "testnews,testanalytics,unassigned")
os.environ.setdefault("NEWS_CHANNELS", "testnews")
os.environ.setdefault("ANALYTICS_CHANNELS", "testanalytics")
# Расписание cron через Render API в тестах всегда подменяется monkeypatch-ами;
# убираем env из окружения, чтобы поведение было детерминированным.
os.environ.pop("RENDER_API_TOKEN", None)
os.environ.pop("RENDER_CRON_SERVICE_ID", None)
os.environ.pop("RSS_CHANNELS", None)
os.environ.pop("LIMIT", None)
os.environ.pop("HISTORY", None)
# db.py: NullPool для тестов (event loop у каждого теста свой, пул по умолчанию
# привязывает соединения к чужому loop → InterfaceError).
os.environ["TG_PARSER_TEST"] = "1"
# session-файл Telethon не нужен — клиент в тестах всегда фейк.
os.environ["TG_API_ID"] = "12345"
os.environ["TG_API_HASH"] = "test_hash"

# markettwits_parser делает load_dotenv() на импорте — под pytest это подтягивает
# чужой .env из родительских каталогов (и может перебить env). Отключаем.
import dotenv  # noqa: E402

dotenv.load_dotenv = lambda *a, **k: False


def _recreate_db():
    import psycopg2

    conn = psycopg2.connect(ADMIN_DSN)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    cur.execute(f"CREATE DATABASE {TEST_DB}")
    cur.close()
    conn.close()


def _drop_db():
    import psycopg2

    conn = psycopg2.connect(ADMIN_DSN)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    cur.close()
    conn.close()


_recreate_db()

import pytest  # noqa: E402


@pytest.fixture(scope="session")
def db_module():
    """Импорт db после выставления env + schema. В конце сессии — dispose engine и DROP БД."""
    import db as db_mod

    yield db_mod

    import asyncio

    asyncio.run(db_mod.engine.dispose())
    _drop_db()


@pytest.fixture()
async def db(db_module):
    """Чистая БД + засеянный админ перед каждым тестом."""
    import auth
    import rsscache
    from sqlalchemy import delete

    await db_module.ensure_schema()
    async with db_module.async_session() as s:
        for model in (db_module.Post, db_module.ParseLog,
                      db_module.Channel, db_module.FeedGroup, db_module.Settings):
            await s.execute(delete(model))
        await s.commit()
    rsscache.invalidate()
    auth._attempts.clear()
    await auth.ensure_admin()
    return db_module


@pytest.fixture()
async def client(db):
    """httpx-клиент поверх FastAPI app (ASGI transport, lifespan не запускается —
    схема и админ создаются фикстурой db вручную, как в smoke_v2_test.py)."""
    import httpx
    from web import app

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        follow_redirects=False,
    ) as c:
        yield c


@pytest.fixture()
async def admin_client(client):
    """Авторизованный клиент (кука tg_admin)."""
    r = await client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "test_password_123"},
    )
    assert r.status_code == 200, r.text
    return client


@pytest.fixture()
async def seed_feeds(db):
    """Базовый набор: группа news (testnews) + группа analytics (testanalytics) +
    канал unassigned без группы, у каждого по одному свежему посту."""
    from datetime import datetime, timezone

    async with db.async_session() as s:
        g_news = db.FeedGroup(slug="news", title="Новости")
        g_ana = db.FeedGroup(slug="analytics", title="Аналитика")
        s.add_all([g_news, g_ana])
        await s.flush()  # важно: id групп до назначения group_id
        ch_news = db.Channel(username="testnews", title="Тестовые Новости",
                             is_active=True, telegram_id=111, group_id=g_news.id)
        ch_ana = db.Channel(username="testanalytics", title="Тестовая Аналитика",
                            is_active=True, telegram_id=222, group_id=g_ana.id)
        ch_none = db.Channel(username="unassigned", title="Без потока",
                             is_active=True, telegram_id=333)
        s.add_all([ch_news, ch_ana, ch_none])
        await s.flush()
        now = datetime.now(timezone.utc)
        s.add_all([
            db.Post(channel_id=ch_news.id, telegram_message_id=1,
                    text="Новость: рост рынка & дивиденды", views_count=100,
                    hashtags=["#рост"], published_at=now),
            db.Post(channel_id=ch_ana.id, telegram_message_id=1,
                    text="Аналитика: цель по Сберу", views_count=50,
                    hashtags=["#сбер"], published_at=now),
            db.Post(channel_id=ch_none.id, telegram_message_id=1,
                    text="Пост без потока", views_count=10,
                    hashtags=["#прочее"], published_at=now),
        ])
        await s.commit()
    return {"news": g_news, "analytics": g_ana,
            "testnews": ch_news, "testanalytics": ch_ana, "unassigned": ch_none}


@pytest.fixture()
async def rich_posts(db, seed_feeds):
    now = datetime.now(timezone.utc)
    ch_news = seed_feeds["testnews"].id
    ch_ana = seed_feeds["testanalytics"].id
    today_at = lambda h: now.replace(hour=h, minute=0, second=0, microsecond=0)
    last_week = now - timedelta(days=8) + timedelta(hours=12)  # строго внутри (now-8d, now-1d]
    async with db.async_session() as s:
        s.add_all([
            # «эта неделя»: #СБЕР×2 + #MOEX×2 (пара повторяется ≥2 раза).
            # Фиксированные часы UTC — детерминированно независимо от времени прогона.
            db.Post(channel_id=ch_news, telegram_message_id=10,
                    text="Сбер растёт, рост капитализации #СБЕР #MOEX",
                    views_count=12000, hashtags=["#СБЕР", "#MOEX"],
                    published_at=today_at(10)),
            db.Post(channel_id=ch_news, telegram_message_id=11,
                    text="Сбер в плюсе, индекс moex рванул #СБЕР #MOEX",
                    views_count=9000, hashtags=["#СБЕР", "#MOEX"],
                    published_at=today_at(12)),
            db.Post(channel_id=ch_news, telegram_message_id=12,
                    text="Нефть падает, риск коррекции #НЕФТЬ",
                    views_count=800, hashtags=["#НЕФТЬ"],
                    published_at=today_at(8)),
            # прошлая неделя — строго внутри (now-8d, now-1d] при любом часе прогона
            db.Post(channel_id=ch_ana, telegram_message_id=13,
                    text="Дивиденды по Сберу #СБЕР", views_count=5000,
                    hashtags=["#СБЕР"], published_at=last_week),
            db.Post(channel_id=ch_ana, telegram_message_id=14,
                    text="Обвал индекса #MOEX", views_count=300,
                    hashtags=["#MOEX"], published_at=last_week + timedelta(hours=1)),
            # макро-ключевые слова (crossmarket) + граничные часы
            db.Post(channel_id=ch_ana, telegram_message_id=15,
                    text="Brent usd доллар ставка цб нефть",
                    views_count=100, hashtags=[],
                    published_at=today_at(14)),
            db.Post(channel_id=ch_ana, telegram_message_id=16,
                    text="утренний пост до открытия", views_count=50, hashtags=[],
                    published_at=today_at(6)),
        ])
        await s.commit()
    return seed_feeds
