"""Middleware: security-заголовки на всех ответах, auth_guard (allowlist/redirect/401),
отсутствие CORS-заголовков — включая preflight OPTIONS (осознанное решение проекта)."""

SECURITY_HEADERS = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "strict-origin-when-cross-origin",
}


def _check_security_headers(r):
    for k, v in SECURITY_HEADERS.items():
        assert r.headers.get(k) == v, f"{k} на {r.status_code}"
    csp = r.headers.get("content-security-policy", "")
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "cdn.jsdelivr.net" in csp


class TestSecurityHeaders:
    async def test_health(self, client):
        _check_security_headers(await client.get("/health"))

    async def test_rss(self, client, seed_feeds):
        _check_security_headers(await client.get("/rss/news"))

    async def test_login_page(self, client):
        _check_security_headers(await client.get("/login"))

    async def test_unauthorized_api(self, client):
        _check_security_headers(await client.get("/api/admin/channels"))

    async def test_redirect(self, client):
        _check_security_headers(await client.get("/"))

    async def test_404(self, client):
        _check_security_headers(await client.get("/no-such-page"))


class TestAuthGuard:
    async def test_root_redirects_to_login(self, client):
        r = await client.get("/")
        assert r.status_code in (301, 302, 307)
        assert r.headers["location"] == "/login"

    async def test_admin_page_redirects(self, client):
        r = await client.get("/admin")
        assert r.status_code in (301, 302, 307)
        assert "/login" in r.headers["location"]

    async def test_api_requires_auth(self, client):
        for path in ("/api/admin/channels", "/api/admin/groups",
                     "/api/admin/schedule", "/api/posts", "/api/stats"):
            r = await client.get(path)
            assert r.status_code == 401, path
            assert r.json() == {"error": "unauthorized"}

    async def test_api_mutations_require_auth(self, client):
        assert (await client.post("/api/admin/channels", json={"username": "x"})).status_code == 401
        assert (await client.patch("/api/admin/channels/1", json={"is_active": False})).status_code == 401
        assert (await client.delete("/api/admin/channels/1")).status_code == 401
        assert (await client.post("/api/admin/groups", json={"title": "x"})).status_code == 401
        assert (await client.post("/api/auth/change-password",
                                  json={"current": "a", "new": "bbbbbbbb"})).status_code == 401

    async def test_health_is_public(self, client):
        assert (await client.get("/health")).status_code == 200

    async def test_login_is_public(self, client):
        assert (await client.get("/login")).status_code == 200
        assert (await client.post("/api/auth/login",
                                  json={"username": "a", "password": "b"})).status_code == 401

    async def test_rss_public(self, client, seed_feeds):
        assert (await client.get("/rss")).status_code == 200
        assert (await client.get("/rss/news")).status_code == 200
        assert (await client.get("/rss/opml")).status_code == 200
        assert (await client.get("/rss/@testnews")).status_code == 200

    async def test_rss_prefix_matches_slash_only(self, client):
        """/rssfoo не входит в allowlist (только точный /rss и префикс /rss/)."""
        r = await client.get("/rssfoo")
        assert r.status_code in (301, 302, 307)
        assert "/login" in r.headers["location"]

    async def test_authenticated_passes(self, admin_client):
        assert (await admin_client.get("/")).status_code == 200
        assert (await admin_client.get("/admin")).status_code == 200
        assert (await admin_client.get("/api/admin/channels")).status_code == 200
        assert (await admin_client.get("/charts")).status_code == 200


class TestNoCors:
    """Проект сознательно без CORS: same-origin админка, RSS читается сервером."""

    async def _assert_no_cors(self, r):
        assert "access-control-allow-origin" not in {k.lower() for k in r.headers.keys()}
        assert "access-control-allow-methods" not in {k.lower() for k in r.headers.keys()}
        assert "access-control-allow-headers" not in {k.lower() for k in r.headers.keys()}

    async def test_no_cors_on_public_feeds(self, client, seed_feeds):
        for path in ("/rss", "/rss/news", "/rss/testnews", "/rss/opml", "/health", "/login"):
            await self._assert_no_cors(await client.get(path))

    async def test_no_cors_on_private_responses(self, client, admin_client):
        await self._assert_no_cors(await client.get("/api/admin/channels"))  # 401
        await self._assert_no_cors(await client.get("/"))  # redirect
        await self._assert_no_cors(await admin_client.get("/api/admin/channels"))

    async def test_preflight_options_api_no_cors_grants(self, client, admin_client):
        """Preflight к /api/*: браузер не получит разрешений (ответ 401/405 без CORS)."""
        for c in (client, admin_client):
            r = await c.options("/api/admin/channels",
                                headers={"Origin": "https://evil.example",
                                         "Access-Control-Request-Method": "POST"})
            assert r.status_code in (401, 405)
            await self._assert_no_cors(r)

    async def test_preflight_options_rss_no_cors(self, client, seed_feeds):
        r = await client.options("/rss/news",
                                 headers={"Origin": "https://evil.example",
                                          "Access-Control-Request-Method": "GET"})
        assert r.status_code in (200, 405)
        await self._assert_no_cors(r)
