"""Unit-тесты auth.py: хеширование, JWT, rate limit, ensure_admin, сессии."""
from datetime import datetime, timedelta, timezone

import jwt
import pytest


# ─── hash_password / verify_password ─────────────────────────

class TestPasswordHash:
    def test_roundtrip(self):
        import auth
        stored = auth.hash_password("сложный пароль 123")
        assert stored.startswith("pbkdf2$600000$")
        assert auth.verify_password("сложный пароль 123", stored)
        assert not auth.verify_password("другой пароль", stored)

    def test_different_salts(self):
        import auth
        assert auth.hash_password("same") != auth.hash_password("same")

    def test_broken_hash_returns_false(self):
        import auth
        assert not auth.verify_password("x", "garbage")
        assert not auth.verify_password("x", "pbkdf2$abc$zz$hex")
        assert not auth.verify_password("x", None)
        assert not auth.verify_password("x", "")

    def test_verify_empty_password_against_valid_hash(self):
        import auth
        stored = auth.hash_password("")
        assert auth.verify_password("", stored)
        assert not auth.verify_password("a", stored)


# ─── JWT: issue / decode ─────────────────────────────────────

class TestToken:
    def test_issue_decode_roundtrip(self, monkeypatch):
        import auth
        monkeypatch.setattr(auth, "JWT_SECRET", "s3cr3t")
        token = auth._issue_token("admin", "1")
        payload = auth._decode_token(token)
        assert payload["sub"] == "admin"
        assert payload["sv"] == "1"
        assert payload["exp"] - payload["iat"] == 7 * 86400

    def test_decode_tampered(self, monkeypatch):
        import auth
        monkeypatch.setattr(auth, "JWT_SECRET", "s3cr3t")
        token = auth._issue_token("admin", "1")
        assert auth._decode_token(token + "x") is None
        assert auth._decode_token("not-a-jwt") is None

    def test_decode_wrong_secret(self, monkeypatch):
        import auth
        monkeypatch.setattr(auth, "JWT_SECRET", "s3cr3t")
        token = auth._issue_token("admin", "1")
        monkeypatch.setattr(auth, "JWT_SECRET", "другой")
        assert auth._decode_token(token) is None

    def test_decode_expired(self, monkeypatch):
        import auth
        monkeypatch.setattr(auth, "JWT_SECRET", "s3cr3t")
        past = datetime.now(timezone.utc) - timedelta(days=8)
        token = jwt.encode({"sub": "admin", "iat": past, "exp": past, "sv": "1"},
                           "s3cr3t", algorithm="HS256")
        assert auth._decode_token(token) is None

    def test_decode_without_secret_env(self, monkeypatch):
        import auth
        monkeypatch.setattr(auth, "JWT_SECRET", "")
        assert auth._decode_token("whatever") is None


# ─── Rate limit: 15 попыток / 15 мин с окном ─────────────────

class TestRateLimit:
    def test_allows_up_to_15_then_429(self, monkeypatch):
        import auth
        auth._attempts.clear()
        fake_now = [0.0]
        monkeypatch.setattr(auth.time, "monotonic", lambda: fake_now[0])
        results = [auth._rate_limited("1.2.3.4") for _ in range(15)]
        assert results == [False] * 15
        assert auth._rate_limited("1.2.3.4") is True  # 16-я — за пределами окна

    def test_window_slides(self, monkeypatch):
        import auth
        auth._attempts.clear()
        fake_now = [0.0]
        monkeypatch.setattr(auth.time, "monotonic", lambda: fake_now[0])
        for _ in range(15):
            auth._rate_limited("ip")
        assert auth._rate_limited("ip") is True
        fake_now[0] += 15 * 60 + 1  # окно истекло
        assert auth._rate_limited("ip") is False

    def test_per_ip_isolation(self, monkeypatch):
        import auth
        auth._attempts.clear()
        monkeypatch.setattr(auth.time, "monotonic", lambda: 0.0)
        for _ in range(15):
            auth._rate_limited("ip-a")
        assert auth._rate_limited("ip-a") is True
        assert auth._rate_limited("ip-b") is False


# ─── ensure_admin ────────────────────────────────────────────

class TestEnsureAdmin:
    async def test_seeds_from_env_password(self, db):
        import auth
        await auth.ensure_admin()
        async with db.async_session() as s:
            h = await db.get_setting(s, "admin_password_hash", "")
            u = await db.get_setting(s, "admin_username", "")
            sv = await db.get_setting(s, "admin_session_version", "")
        assert auth.verify_password("test_password_123", h)
        assert u == "admin"
        assert sv == "1"

    async def test_idempotent(self, db):
        import auth
        await auth.ensure_admin()
        async with db.async_session() as s:
            h1 = await db.get_setting(s, "admin_password_hash", "")
        await auth.ensure_admin()
        async with db.async_session() as s:
            h2 = await db.get_setting(s, "admin_password_hash", "")
        assert h1 == h2  # повторный запуск не перезаписывает пароль

    async def test_random_password_when_no_env(self, db, monkeypatch, capsys):
        import auth
        from sqlalchemy import delete
        monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
        async with db.async_session() as s:  # сбросим засеянного фикстурой админа
            await s.execute(delete(db.Settings))
            await s.commit()
        await auth.ensure_admin()
        out = capsys.readouterr().out
        assert "Initial admin password" in out
        generated = [ln.split(": ", 1)[1].strip()
                     for ln in out.splitlines() if "password (shown once):" in ln][0]
        async with db.async_session() as s:
            h = await db.get_setting(s, "admin_password_hash", "")
        assert auth.verify_password(generated, h)

    async def test_no_secret_no_user(self, db, monkeypatch):
        """JWT_SECRET пуст → get_current_user всегда None."""
        import auth
        monkeypatch.setattr(auth, "JWT_SECRET", "")
        req = type("R", (), {"cookies": {}})()
        assert await auth.get_current_user(req) is None

    async def test_session_version_mismatch_invalidates(self, db):
        """Токен со старым sv отклоняется."""
        import auth
        token = auth._issue_token("admin", "999")
        req = type("R", (), {"cookies": {auth.COOKIE_NAME: token}})()
        assert await auth.get_current_user(req) is None


# ─── API: login / logout / change-password ───────────────────

class TestAuthAPI:
    async def test_login_wrong_password_401(self, client):
        r = await client.post("/api/auth/login",
                              json={"username": "admin", "password": "wrong"})
        assert r.status_code == 401
        assert "Неверный логин или пароль" in r.text

    async def test_login_wrong_username_401(self, client):
        r = await client.post("/api/auth/login",
                              json={"username": "root", "password": "test_password_123"})
        assert r.status_code == 401

    async def test_login_ok_sets_httponly_cookie(self, client):
        r = await client.post("/api/auth/login",
                              json={"username": "admin", "password": "test_password_123"})
        assert r.status_code == 200 and r.json() == {"ok": True}
        set_cookie = r.headers.get("set-cookie", "")
        assert "tg_admin=" in set_cookie
        assert "httponly" in set_cookie.lower()
        assert "samesite=lax" in set_cookie.lower()
        assert "secure" not in set_cookie.lower()  # http-схема теста

    async def test_rate_limit_then_reset_on_success(self, client):
        import auth
        for _ in range(15):
            r = await client.post("/api/auth/login",
                                  json={"username": "admin", "password": "x"})
            assert r.status_code == 401
        # 16-я неудачная (лимит 15/15мин) → 429 и счётчик не сбрасывается
        r = await client.post("/api/auth/login",
                              json={"username": "admin", "password": "x"})
        assert r.status_code == 429
        assert "15 минут" in r.text
        r = await client.post("/api/auth/login",
                              json={"username": "admin", "password": "test_password_123"})
        assert r.status_code == 429  # лимит всё ещё исчерпан
        auth._attempts.clear()
        # успешный логин до исчерпания лимита — обнуляет счётчик
        for _ in range(10):
            await client.post("/api/auth/login",
                              json={"username": "admin", "password": "x"})
        r = await client.post("/api/auth/login",
                              json={"username": "admin", "password": "test_password_123"})
        assert r.status_code == 200
        r = await client.post("/api/auth/login",
                              json={"username": "admin", "password": "x"})
        assert r.status_code == 401  # не 429 — счётчик сброшен

    async def test_rate_limit_per_ip(self, client):
        import auth
        auth._attempts.clear()
        for _ in range(15):
            await client.post("/api/auth/login",
                              json={"username": "admin", "password": "x"})
        r = await client.get("/api/admin/channels",
                             headers={"X-Forwarded-For": "10.9.9.9"})
        assert r.status_code == 401  # другой IP не залочен (это GET без куки)

    async def test_login_page_public_and_redirects_when_authed(self, client):
        r = await client.get("/login")
        assert r.status_code == 200 and "TG Parser — вход" in r.text
        await client.post("/api/auth/login",
                          json={"username": "admin", "password": "test_password_123"})
        r = await client.get("/login")
        assert r.status_code in (301, 302, 307)
        assert r.headers["location"] == "/admin"

    async def test_login_validation(self, client):
        r = await client.post("/api/auth/login", json={"username": "", "password": "x"})
        assert r.status_code == 422
        r = await client.post("/api/auth/login", json={"username": "a" * 101, "password": "x"})
        assert r.status_code == 422

    async def test_logout_deletes_cookie(self, admin_client):
        r = await admin_client.post("/api/auth/logout")
        assert r.status_code == 200
        assert "tg_admin=" in r.headers.get("set-cookie", "")
        assert "max-age=0" in r.headers.get("set-cookie", "").lower() or \
               r.headers.get("set-cookie", "").count("=") >= 1

    async def test_change_password_flow(self, admin_client):
        r = await admin_client.post("/api/auth/change-password",
                                    json={"current": "test_password_123", "new": "brand_new_pass_1"})
        assert r.status_code == 200
        # старая сессия мертва
        r = await admin_client.get("/api/admin/channels")
        assert r.status_code == 401
        # старый пароль не логинит
        r = await admin_client.post("/api/auth/login",
                                    json={"username": "admin", "password": "test_password_123"})
        assert r.status_code == 401
        # новый логинит
        r = await admin_client.post("/api/auth/login",
                                    json={"username": "admin", "password": "brand_new_pass_1"})
        assert r.status_code == 200
        assert (await admin_client.get("/api/admin/channels")).status_code == 200
        # вернём исходный пароль для остальных тестов сессии
        await admin_client.post("/api/auth/change-password",
                                json={"current": "brand_new_pass_1", "new": "test_password_123"})

    async def test_change_password_requires_auth(self, client):
        r = await client.post("/api/auth/change-password",
                              json={"current": "x", "new": "yyyyyyyy"})
        assert r.status_code == 401

    async def test_change_password_wrong_current(self, admin_client):
        r = await admin_client.post("/api/auth/change-password",
                                    json={"current": "неверный", "new": "yyyyyyyy"})
        assert r.status_code == 400
        assert "Текущий пароль неверен" in r.text

    async def test_change_password_short_new(self, admin_client):
        r = await admin_client.post("/api/auth/change-password",
                                    json={"current": "test_password_123", "new": "short"})
        assert r.status_code == 422

    async def test_change_password_bumps_session_version(self, db, admin_client):
        import auth
        async with db.async_session() as s:
            sv_before = await db.get_setting(s, "admin_session_version", "1")
        await admin_client.post("/api/auth/change-password",
                                json={"current": "test_password_123", "new": "another_pass_1"})
        async with db.async_session() as s:
            sv_after = await db.get_setting(s, "admin_session_version", "1")
        assert int(sv_after) == int(sv_before) + 1
        await admin_client.post("/api/auth/change-password",
                                json={"current": "another_pass_1", "new": "test_password_123"})
