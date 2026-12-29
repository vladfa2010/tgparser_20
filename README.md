# TG Parser — Telegram Channel Parser

Parser for @markettwits Telegram channel. Saves posts to PostgreSQL with full hashtag analytics, daily histograms, trend detection, and CSV export.

## v2.0 — логин, админка каналов и раздельные RSS-потоки

v2 (репозиторий `tgparser_20`) разворачивается **параллельно v1**: старый `tgparser`
продолжает работать, пока v2 не принят. Изоляция по всем осям — репо, Render-сервисы,
база данных, TG-сессия. План внедрения и критерии приёмки: ТЗ-tgparser-01.
**Пошаговая инструкция по развёртыванию: [DEPLOY-v2.md](DEPLOY-v2.md).**

**Что нового в 2.0:**

- **Авторизация** — весь дашборд и API под логином (JWT в httpOnly-cookie, 7 дней;
  PBKDF2-хеш пароля; смена пароля мгновенно инвалидирует все сессии; rate limit на
  логин 15 попыток / 15 мин). Публичны только RSS-фиды. Админка: `/admin`.
  Если `ADMIN_PASSWORD` не задан — случайный пароль генерируется и **один раз**
  печатается в лог контейнера.
- **Админка: статистика и настройки** — под-табы: «Управление» (каналы, группы,
  «Название в RSS», «Постов в ленте» 1–200 с дефолтом 20 — паритет с прогоном Pulse,
  «Частота обновления» 1–30 минут) и «Статистика» (общие карточки: посты всего/за
  24ч/7д, каналы, группы, ошибки; таблица по каждому источнику: посты, средние и
  максимальные просмотры, циклы, статус последнего прогона).
  «Частота обновления» меняет расписание cron на Render через их API.
- **Админка** — вкладка «⚙️ Admin» в навигации дашборда: каналы (добавление,
  отключение, удаление, смена @username, группа, кастомное название в RSS,
  «Докачать всё», ошибки парсинга, ссылка на фид) и полный CRUD групп фидов
  (создать, переименовать, удалить). Каналы живут в БД, а не в env — парсер
  подхватывает изменения на ближайшем прогоне крона.
- **Группы каналов → свои RSS-потоки** — админ создаёт группу, даёт ей название и
  назначает каналы (канал — в одной группе). Каждая группа = фид `/rss/{slug}`
  (slug генерируется из названия). «Новости» и «Аналитика» — просто первые две
  группы, появляются миграцией из старой разметки.
- **Персональный фид на каждый канал** — `/rss/{username}`, «Название в RSS»
  настраивается на канал (приоритет над названием из Telegram). Плюс `/rss/opml` —
  все фиды одним файлом для импорта в Пульс пачкой. Старый `/rss` без изменений.
- **Название в RSS** — на каждый канал задаётся кастомное название фида (колонка в
  админке): приоритет над названием из Telegram, применяется в `/rss/{username}` и
  OPML. Пустое поле = «как в TG».
- **Парсер v2** — upsert (`ON CONFLICT DO UPDATE`) вместо N+1: каждый прогон
  обновляет просмотры/репосты и подхватывает отредактированные посты; новый канал
  докачивается последними 2000 постов; обычный прогон — окно последних 500.

### Развёртывание v2 на Render

1. New → PostgreSQL → имя `tgparser-v2-db` (free). Или «New → Blueprint» — `render.yaml` создаст всё сам (веб + крон + БД).
2. Сгенерировать **отдельную** TG-сессию: `python generate_session.py` (локально, см. ниже).
3. Env vars сервиса web: `JWT_SECRET` (render.yaml генерирует сам), `ADMIN_PASSWORD` (secret, вручную).
4. Env vars крона: `TG_API_ID`, `TG_API_HASH`, `TG_STRING_SESSION` (secrets).
5. Первый запуск крона с `HISTORY=1` (Manual Deploy) — полный бэкфилл @markettwits в свежую БД.
6. В Пульсе фиды: `/rss/news` и `/rss/analytics`.

## Stack

- **Telethon** — MTProto client for reading Telegram channels
- **PostgreSQL** — data storage (334K+ posts)
- **SQLAlchemy 2.0** — async ORM
- **FastAPI** — web dashboard with SPA
- **ECharts 5.5** — interactive charts (bubble, heatmap, histogram, timeline)
- **Docker** — containerization
- **Render** — hosting (cron job + web service + managed PostgreSQL)

## Known Issues

### Tags 24h tab — infinite loading
**Status:** Fixed in commit `TBD`  
**Root cause:** `showTab()` used `event.target` which is undefined in some browsers. `tagsLoaded` flag prevented retry on error.  
**Fix:** Pass button element explicitly (`this`), replace boolean flag with `tagsLoading` guard, add error handling + retry button.

### Cold start on Render Starter
**Status:** Mitigated  
**Root cause:** Render Starter plan puts service to sleep after 15 min of inactivity. First request takes 10-30s to wake up.  
**Workaround:** SPA architecture — static HTML renders instantly, data loads via async API calls. Welcome overlay with loader animation shown during wake-up.

## Quick Start (Docker Compose locally)

```bash
# 1. Clone
git clone https://github.com/vladfa2010/tgparser.git
cd tgparser

# 2. Env
cp .env.example .env
# Edit .env: TG_API_ID, TG_API_HASH (from https://my.telegram.org/apps)

# 3. First run — generate session
docker compose run --rm parser python generate_session.py
# Copy the output string

# 4. Add TG_STRING_SESSION to .env

# 5. Run
export HISTORY=1  # First run: full history
docker compose up --build
```

## Deploy to Render

### Step 1: Create PostgreSQL

Render Dashboard → **New** → **PostgreSQL**:
- Name: `tgparser-db`
- Plan: **Free** (1 GB)
- Region: closest to you

Wait for it to be ready. Copy the **Internal Database URL**.

### Step 2: Generate String Session (locally)

```bash
git clone https://github.com/vladfa2010/tgparser.git
cd tgparser
pip install telethon

export TG_API_ID=your_api_id
export TG_API_HASH=your_api_hash
python generate_session.py
# Enter phone → code from Telegram
# Copy the long string output
```

### Step 3: Create Cron Job

Render Dashboard → **New** → **Cron Job**:

| Field | Value |
|-------|-------|
| Name | `tgparser-cron` |
| Runtime | **Docker** |
| Root Directory | *(empty)* |
| Schedule | `*/5 * * * *` (every 5 min) |

**Build Command**: *(Docker uses Dockerfile, leave empty)*

**Env Vars**:

| Key | Value | Secret? |
|-----|-------|---------|
| `DATABASE_URL` | From Step 1 (Internal Database URL) | No |
| `TG_API_ID` | Your API ID | **Yes** |
| `TG_API_HASH` | Your API hash | **Yes** |
| `TG_STRING_SESSION` | From Step 2 | **Yes** |
| `CHANNEL_USERNAME` | `markettwits` | No |

### Step 4: First history run (optional)

To backfill history, run manually once:

Render Dashboard → tgparser-cron → **Manual Deploy** with env var `HISTORY=1`.

Or create a **Background Worker** (Starter plan) for initial import, then delete it.

### Step 5: Done

Cron job will run every 5 minutes, parse new posts, save to PostgreSQL.

Check logs in Render dashboard.

## Database Schema

```
channels     — tracked channel info
posts        — posts (text, hashtags, views, media, forwards)
parse_logs   — parsing history (posts count, duration, errors)
```

## Dashboard Pages

| Page | Path | Features |
|------|------|----------|
| **Posts** | `/` | Browse posts, search, pagination, tags 24h tab |
| **Charts** | `/charts` | 5 ECharts visualizations: bubble, heatmap, histogram, timeline, pairs |
| **Analytics** | `/analytics` | All-time top tags, trending, tag cloud, search by tag, CSV export |
| **Stock & Tag** | `/tag-daily` | MOEX OHLC candlestick + news histogram + 5-min intraday with news markers |

## RSS-фиды

| Фид | Состав | Название |
|---|---|---|
| `/rss/{slug}` | посты каналов группы (slug группы; `news` и `analytics` — стандартные группы) | название группы |
| `/rss/{username}` | посты одного канала | кастомное «Название в RSS» → название из TG |
| `/rss/opml` | файл-оглавление: все группы + все каналы | — |
| `/rss` | все каналы (как в v1) | как в v1 |

Один URL работает и как группа, и как канал: сначала ищется группа с таким slug,
если нет — канал с таким username. По умолчанию фиды отдают **20 постов**
(`?limit=` — до 200): столько же Pulse забирает за один прогон, хвост не теряется.
Дефолт меняется в админке — «Постов в ленте» (с иконкой-подсказкой).

Все фиды кешируются в памяти на 120 с (снижает нагрузку на БД от поллинга ридеров);
правки в админке сбрасывают кеш мгновенно, свежие посты появляются в фидах не позднее TTL.
Под сортировку фидов созданы индексы `posts(published_at DESC)` и `(channel_id, published_at DESC)`.

## Тесты

Полный набор — **212 pytest-тестов, покрытие 92%** (auth/db/rsscache/admin — 100%,
парсер 94%, web 87%): авторизация и rate limit, middleware и отсутствие CORS,
CRUD каналов/групп, RSS-отдача и кеш, upsert и режимы окна парсера, schedule.

```bash
pip install -r requirements-dev.txt   # pytest, pytest-asyncio, pytest-cov
pytest -q                             # нужен локальный PostgreSQL (создаст tgparser_pytest)
```

Плюс `tests/smoke_v2_test.py` — 38 end-to-end проверок против живой БД.

## Траблшутинг

**«Could not find a matching Constructor ID» у всех/части каналов.** Telegram перекатывает
новый MTProto-layer: свежие версии Telethon анонсируют более новый layer, и сервер начинает
отвечать конструкторами, которых библиотека ещё не знает. Лечение: понизить пин Telethon в
`requirements.txt` до версии, которая работает (сейчас `1.40.0`), и пересобрать крон.
Симптом виден сразу в табе «Статистика» (красным) — это главный индикатор.

## Files

| File | Purpose |
|------|---------|
| `markettwits_parser.py` | Main parser |
| `web.py` | FastAPI dashboard (SPA + 15 API endpoints) |
| `generate_session.py` | Generate TG_STRING_SESSION locally |
| `fix_hashtags.py` | Retroactive hashtag extraction for old posts |
| `query.py` | CLI database query tool |
| `Dockerfile` | Container image |
| `docker-compose.yml` | Local dev stack |
| `render.yaml` | Render blueprint |
| `requirements.txt` | Python deps |
| `.env.example` | Env template |
