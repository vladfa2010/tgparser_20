"""rsscache.py: TTL-кеш — чистые юнит-тесты без БД."""


class TestRssCache:
    async def test_producer_called_once(self, monkeypatch):
        import rsscache
        monkeypatch.setattr(rsscache.time, "monotonic", lambda: 1000.0)
        calls = []

        async def producer():
            calls.append(1)
            return {"rss": "body"}

        v1 = await rsscache.get("k", producer)
        v2 = await rsscache.get("k", producer)
        assert v1 is v2  # тот же объект из кеша
        assert len(calls) == 1

    async def test_ttl_expiry(self, monkeypatch):
        import rsscache
        fake_t = [0.0]
        monkeypatch.setattr(rsscache.time, "monotonic", lambda: fake_t[0])
        calls = []

        async def producer():
            calls.append(1)
            return len(calls)

        assert await rsscache.get("k2", producer) == 1
        fake_t[0] += rsscache.TTL_SEC - 0.001
        assert await rsscache.get("k2", producer) == 1  # ещё жив
        fake_t[0] += 0.002  # TTL истёк
        assert await rsscache.get("k2", producer) == 2
        assert len(calls) == 2

    async def test_invalidate_clears(self, monkeypatch):
        import rsscache
        monkeypatch.setattr(rsscache.time, "monotonic", lambda: 0.0)
        calls = []

        async def producer():
            calls.append(1)
            return len(calls)

        assert await rsscache.get("k3", producer) == 1
        rsscache.invalidate()
        assert await rsscache.get("k3", producer) == 2
        assert len(calls) == 2

    async def test_keys_are_isolated(self, monkeypatch):
        import rsscache
        monkeypatch.setattr(rsscache.time, "monotonic", lambda: 0.0)
        async def producer():
            return object()
        a = await rsscache.get("a", producer)
        b = await rsscache.get("b", producer)
        assert a is not b
