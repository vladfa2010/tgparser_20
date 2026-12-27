"""Эндпоинты расписания: choices, Render API (monkeypatch urllib), запись в settings."""
import json
import urllib.error
import urllib.request


class FakeResp:
    def __init__(self, payload=b"", status=200):
        self._payload = payload
        self.status = status

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TestCronScheduleParser:
    def test_variants(self):
        import admin
        assert admin._cron_schedule_to_minutes("* * * * *") == 1
        assert admin._cron_schedule_to_minutes("*/5 * * * *") == 5
        assert admin._cron_schedule_to_minutes("  */15 * * * * ") == 15
        assert admin._cron_schedule_to_minutes("0 0 * * *") is None
        assert admin._cron_schedule_to_minutes("*/x * * * *") is None
        assert admin._cron_schedule_to_minutes("") is None


class TestGetSchedule:
    async def test_defaults_without_env(self, admin_client):
        r = await admin_client.get("/api/admin/schedule")
        assert r.status_code == 200
        body = r.json()
        assert body["minutes"] == 5
        assert body["applied"] is None
        assert body["choices"] == [1, 2, 3, 5, 10, 15, 30]

    async def test_minutes_from_settings(self, admin_client, db):
        async with db.async_session() as s:
            await db.set_setting(s, "refresh_interval_min", "15")
            await s.commit()
        r = await admin_client.get("/api/admin/schedule")
        assert r.json()["minutes"] == 15

    async def test_applied_from_render_api(self, admin_client, monkeypatch):
        import admin
        monkeypatch.setenv("RENDER_API_TOKEN", "tok")
        monkeypatch.setenv("RENDER_CRON_SERVICE_ID", "cron-id")
        monkeypatch.setattr(urllib.request, "urlopen",
                            lambda req, timeout=None: FakeResp(
                                json.dumps({"serviceDetails": {"schedule": "*/10 * * * *"}}).encode()))
        r = await admin_client.get("/api/admin/schedule")
        assert r.json()["applied"] == 10
        # каждую минуту
        monkeypatch.setattr(urllib.request, "urlopen",
                            lambda req, timeout=None: FakeResp(
                                json.dumps({"serviceDetails": {"schedule": "* * * * *"}}).encode()))
        assert (await admin_client.get("/api/admin/schedule")).json()["applied"] == 1

    async def test_applied_none_when_render_unavailable(self, admin_client, monkeypatch):
        monkeypatch.setenv("RENDER_API_TOKEN", "tok")
        monkeypatch.setenv("RENDER_CRON_SERVICE_ID", "cron-id")
        monkeypatch.setattr(urllib.request, "urlopen",
                            lambda req, timeout=None: (_ for _ in ()).throw(OSError("boom")))
        r = await admin_client.get("/api/admin/schedule")
        assert r.json()["applied"] is None


class TestSetSchedule:
    async def test_invalid_choice_400(self, admin_client):
        for bad in (0, 4, 7, 31, -5):
            r = await admin_client.post("/api/admin/schedule", json={"minutes": bad})
            assert r.status_code == 400, bad
            assert "Допустимые значения" in r.text

    async def test_500_without_render_env(self, admin_client):
        r = await admin_client.post("/api/admin/schedule", json={"minutes": 5})
        assert r.status_code == 500
        assert "RENDER_API_TOKEN" in r.text

    async def test_502_on_urlerror(self, admin_client, monkeypatch):
        monkeypatch.setenv("RENDER_API_TOKEN", "tok")
        monkeypatch.setenv("RENDER_CRON_SERVICE_ID", "cron-id")
        monkeypatch.setattr(urllib.request, "urlopen",
                            lambda req, timeout=None: (_ for _ in ()).throw(
                                urllib.error.URLError("no route")))
        r = await admin_client.post("/api/admin/schedule", json={"minutes": 5})
        assert r.status_code == 502

    async def test_502_on_httperror(self, admin_client, monkeypatch):
        monkeypatch.setenv("RENDER_API_TOKEN", "tok")
        monkeypatch.setenv("RENDER_CRON_SERVICE_ID", "cron-id")

        def raise_http(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 401, "unauthorized", {}, None)

        monkeypatch.setattr(urllib.request, "urlopen", raise_http)
        r = await admin_client.post("/api/admin/schedule", json={"minutes": 5})
        assert r.status_code == 502
        assert "HTTP 401" in r.text

    async def test_502_on_bad_status(self, admin_client, monkeypatch):
        monkeypatch.setenv("RENDER_API_TOKEN", "tok")
        monkeypatch.setenv("RENDER_CRON_SERVICE_ID", "cron-id")
        monkeypatch.setattr(urllib.request, "urlopen",
                            lambda req, timeout=None: FakeResp(status=500))
        assert (await admin_client.post("/api/admin/schedule",
                                        json={"minutes": 5})).status_code == 502

    async def test_success_writes_settings(self, admin_client, monkeypatch, db):
        monkeypatch.setenv("RENDER_API_TOKEN", "tok")
        monkeypatch.setenv("RENDER_CRON_SERVICE_ID", "cron-id")
        requests = []

        def fake_urlopen(req, timeout=None):
            requests.append(req)
            return FakeResp()

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        r = await admin_client.post("/api/admin/schedule", json={"minutes": 2})
        assert r.status_code == 200
        assert r.json()["minutes"] == 2
        assert r.json()["schedule"] == "*/2 * * * *"
        async with db.async_session() as s:
            assert await db.get_setting(s, "refresh_interval_min", "") == "2"
        # PATCH-запрос к Render ушёл с правильным телом
        assert len(requests) == 1
        sent = json.loads(requests[0].data.decode())
        assert sent == {"serviceDetails": {"schedule": "*/2 * * * *"}}
        assert requests[0].get_method() == "PATCH"

    async def test_success_every_minute(self, admin_client, monkeypatch):
        monkeypatch.setenv("RENDER_API_TOKEN", "tok")
        monkeypatch.setenv("RENDER_CRON_SERVICE_ID", "cron-id")
        monkeypatch.setattr(urllib.request, "urlopen",
                            lambda req, timeout=None: FakeResp())
        r = await admin_client.post("/api/admin/schedule", json={"minutes": 1})
        assert r.status_code == 200 and r.json()["schedule"] == "* * * * *"
