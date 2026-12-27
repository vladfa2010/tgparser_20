"""Фейковый Telethon-клиент для тестов парсера — без сети.

Имитирует нужные парсеру части API TelegramClient:
  - await client.get_entity(username) → FakeEntity (id/title/about/participants_count)
  - async for m in client.iter_messages(entity, limit=..., max_id=...) → FakeMessage

Поддерживает сценарии:
  - fail_calls: на заданных (1-based) вызовах iter_messages бросает ошибку
    либо сразу (fail_after=None, «битая страница» до первого сообщения),
    либо после fail_after yielded сообщений (страница ломается посреди потока);
  - BrokenMessage: сообщение, чьи атрибуты бросают — проверка per-message try/except.
"""
from datetime import datetime, timezone


class FakeEntity:
    def __init__(self, id=100500, title="Test Channel", about="Описание канала",
                 participants_count=1000):
        self.id = id
        self.title = title
        self.about = about
        self.participants_count = participants_count


class FakeReplies:
    def __init__(self, n):
        self.replies = n


class FakeForwardChat:
    def __init__(self, username=None, title=None):
        self.username = username
        self.title = title


class FakeForward:
    def __init__(self, chat=None):
        self.chat = chat


class _Media:
    """Прозрачный маркер наличия медиа."""

    def __init__(self, kind="photo"):
        self.kind = kind


class FakeMessage:
    def __init__(self, id, text="", media=None, photo=None, video=None, document=None,
                 views=None, forwards=None, replies=None, date=None, edit_date=None,
                 forward=None):
        self.id = id
        self.text = text
        self.media = media
        self.photo = photo
        self.video = video
        self.document = document
        self.views = views
        self.forwards = forwards
        self.replies = replies
        self.date = date or datetime.now(timezone.utc)
        self.edit_date = edit_date
        self.forward = forward

    @classmethod
    def with_photo(cls, id, **kw):
        return cls(id, media=_Media(), photo=object(), **kw)

    @classmethod
    def with_video(cls, id, **kw):
        return cls(id, media=_Media(), video=object(), **kw)

    @classmethod
    def with_document(cls, id, **kw):
        return cls(id, media=_Media(), document=object(), **kw)

    @classmethod
    def with_other_media(cls, id, **kw):
        return cls(id, media=_Media(), **kw)


class BrokenMessage:
    """Сообщение-ловушка: базовые атрибуты (.id/.text/.media) работают, а доступ
    к «тяжёлым» полям (views/replies/...) бросает — имитация экзотического конструктора,
    который ломается внутри _message_values (покрытый per-message try/except участок)."""

    def __init__(self, id):
        self.id = id
        self.text = "нечитаемое сообщение"
        self.media = None

    def __getattr__(self, item):
        raise ValueError("unknown constructor 0xBAD")


class _FakeAsyncIter:
    def __init__(self, messages, fail, fail_after):
        self._messages = messages
        self._fail = fail
        self._fail_after = fail_after

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        if self._fail and self._fail_after is None:
            raise ValueError("unknown constructor 0x1234 (page corrupted)")
        n = 0
        for m in self._messages:
            if self._fail and self._fail_after is not None and n >= self._fail_after:
                raise ValueError("unknown constructor 0x1234 (page corrupted)")
            yield m
            n += 1


class FakeTelethonClient:
    def __init__(self, messages=(), entity=None, fail_calls=None, fail_after=None):
        # newest first, как отдаёт Telethon
        self.messages = sorted(messages, key=lambda m: -m.id)
        self.entity = entity or FakeEntity()
        self.fail_calls = set(fail_calls or ())
        self.fail_after = fail_after
        self.calls = 0
        self.kw_calls = []  # kwargs каждого вызова iter_messages

    async def get_entity(self, username):
        if isinstance(self.entity, Exception):
            raise self.entity
        if isinstance(self.entity, dict):
            return self.entity[username]
        return self.entity

    async def get_input_entity(self, entity_id):
        # парсер ходит по закэшированному telegram_id — имитация сессионного кеша Telethon
        if isinstance(self.entity, Exception):
            raise self.entity
        if isinstance(self.entity, dict):
            for v in self.entity.values():
                if getattr(v, "id", None) == entity_id:
                    return v
            raise ValueError(f"entity {entity_id} not in cache")
        return self.entity

    def iter_messages(self, entity, **kwargs):
        self.calls += 1
        self.kw_calls.append(dict(kwargs))
        msgs = self.messages
        max_id = kwargs.get("max_id")
        if max_id is not None:
            msgs = [m for m in msgs if m.id < max_id]
        limit = kwargs.get("limit")
        if limit:
            msgs = msgs[:limit]
        return _FakeAsyncIter(msgs, fail=self.calls in self.fail_calls,
                              fail_after=self.fail_after)
