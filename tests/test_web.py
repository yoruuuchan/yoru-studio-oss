from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock

from fastapi.testclient import TestClient

from studio.web import create_app


def _client(settings) -> TestClient:
    # https base URL so the cookie jar accepts Secure cookies in remote mode.
    return TestClient(create_app(settings), base_url="https://testserver")


def test_health_ok(settings) -> None:
    client = _client(settings)
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["version"]


def test_placeholder_page_when_frontend_missing(settings, tmp_path, monkeypatch) -> None:
    # Point the SPA root at an empty dir so the placeholder branch fires even
    # when a built bundle exists in the source tree.
    import studio.web.app as web_app
    monkeypatch.setattr(web_app, "SPA_ROOT", tmp_path / "no-spa")
    client = _client(settings)
    response = client.get("/")
    assert response.status_code == 200
    assert "frontend not built" in response.text


def test_local_mode_me_bypasses_auth(settings) -> None:
    client = _client(settings)
    response = client.get("/api/auth/me")
    assert response.status_code == 200
    assert response.json()["authenticated"] is True
    assert response.json()["mode"] == "local"


def _login(client: TestClient, password: str):
    csrf = client.get("/api/auth/login-csrf").json()["csrf"]
    return client.post(
        "/api/auth/login", json={"password": password, "csrf": csrf}
    )


def test_remote_full_login_flow(remote_settings) -> None:
    client = _client(remote_settings)

    # Unauthenticated /me is a 401
    assert client.get("/api/auth/me").status_code == 401

    response = _login(client, "correct horse battery staple")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    csrf_token = body["csrf_token"]
    assert csrf_token

    # Session cookies must be host-only: no Domain attribute at all.
    set_cookies = response.headers.get_list("set-cookie")
    session_cookies = [
        item for item in set_cookies if item.startswith("studio_session=")
    ]
    assert session_cookies
    assert all("domain=" not in item.lower() for item in set_cookies)

    me = client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["username"] == "yoru"
    assert me.json()["csrf_token"] == csrf_token

    logout = client.post(
        "/api/auth/logout", headers={"x-csrf-token": csrf_token}
    )
    assert logout.status_code == 200
    assert client.get("/api/auth/me").status_code == 401


def test_remote_wrong_password_401(remote_settings) -> None:
    client = _client(remote_settings)
    response = _login(client, "wrong password entirely")
    assert response.status_code == 401


def test_remote_login_without_csrf_cookie_403(remote_settings) -> None:
    client = _client(remote_settings)
    response = client.post(
        "/api/auth/login",
        json={"password": "correct horse battery staple", "csrf": "forged"},
    )
    assert response.status_code == 403


def test_remote_logout_requires_csrf_header(remote_settings) -> None:
    client = _client(remote_settings)
    assert _login(client, "correct horse battery staple").status_code == 200
    assert client.post("/api/auth/logout").status_code == 403


def test_remote_rate_limit_429(remote_settings) -> None:
    # conftest sets login_max_attempts=3
    client = _client(remote_settings)
    for _ in range(3):
        assert _login(client, "wrong password").status_code == 401
    assert _login(client, "wrong password").status_code == 429
    # Even the right password is refused while the window is hot.
    assert _login(client, "correct horse battery staple").status_code == 429
    with client.app.state.database.connect() as connection:
        attempts = connection.execute(
            "SELECT COUNT(*) FROM login_attempts"
        ).fetchone()[0]
        events = connection.execute(
            "SELECT COUNT(*) FROM security_events"
        ).fetchone()[0]
    assert attempts == 3
    assert events == 3


def test_remote_concurrent_login_burst_cannot_overclaim_scrypt_slots(
    remote_settings, monkeypatch
) -> None:
    app = create_app(remote_settings)
    entered = 0
    entered_lock = Lock()
    limit_reached = Event()
    release = Event()

    def slow_wrong_password(_password: str) -> bool:
        nonlocal entered
        with entered_lock:
            entered += 1
            if entered == remote_settings.security.login_max_attempts:
                limit_reached.set()
        assert release.wait(timeout=5)
        return False

    monkeypatch.setattr(
        app.state.security, "authenticate_password", slow_wrong_password
    )

    def attempt() -> int:
        with TestClient(app, base_url="https://testserver") as client:
            return _login(client, "wrong password").status_code

    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(attempt) for _ in range(8)]
            assert limit_reached.wait(timeout=5)
            release.set()
            statuses = [future.result(timeout=10) for future in futures]
    finally:
        release.set()

    limit = remote_settings.security.login_max_attempts
    assert statuses.count(401) == limit
    assert statuses.count(429) == 8 - limit
    assert entered == limit
    with app.state.database.connect() as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM login_attempts"
        ).fetchone()[0] == limit
        assert connection.execute(
            "SELECT COUNT(*) FROM security_events"
        ).fetchone()[0] == limit


def test_remote_oversize_body_rejected_before_auth_or_json_parsing(
    remote_settings,
) -> None:
    client = _client(remote_settings)
    response = client.post(
        "/api/inbox",
        content=b"{" + (b"x" * (1024 * 1024)),
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 413
    assert response.json() == {"detail": "Request body too large"}
    assert response.headers["cache-control"] == "no-store"


def test_remote_json_route_cannot_claim_multipart_upload_allowance(
    remote_settings,
) -> None:
    client = _client(remote_settings)
    response = client.post(
        "/api/auth/login",
        content=b"{" + (b"x" * (2 * 1024 * 1024)),
        headers={"content-type": "multipart/form-data; boundary=x"},
    )

    assert response.status_code == 413
    assert response.json() == {"detail": "Request body too large"}
    assert len(response.content) < 1024
    assert response.headers["cache-control"] == "no-store"


def test_api_unknown_route_is_json_404(settings) -> None:
    client = _client(settings)
    response = client.get("/api/does-not-exist")
    assert response.status_code == 404


IMMUTABLE = "public, max-age=31536000, immutable"
ASSET_URL = "/assets/index-DtCwIAd7.js"
ASSET_BODY = "console.log('build output')"
# Written as bytes so the favicon assertions can compare the response body to
# the file byte-for-byte rather than settling for "not empty".
FAVICON_BODY = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 46">'
    b'<path fill="#863bff" d="M0 0h48v46H0z"/></svg>'
)


def _spa_client(settings, tmp_path, monkeypatch) -> TestClient:
    # The real bundle is gitignored, so stand up a fake build tree instead:
    # index.html, one content-hashed asset, and the un-hashed favicon that
    # Vite copies from public/ to the bundle root — same shape as
    # `npm run build`.
    import studio.web.app as web_app

    spa_root = tmp_path / "spa"
    (spa_root / "assets").mkdir(parents=True)
    (spa_root / "index.html").write_text(
        "<!doctype html><title>studio</title>", encoding="utf-8"
    )
    (spa_root / "assets" / "index-DtCwIAd7.js").write_text(
        ASSET_BODY, encoding="utf-8"
    )
    (spa_root / "favicon.svg").write_bytes(FAVICON_BODY)
    monkeypatch.setattr(web_app, "SPA_ROOT", spa_root)
    return _client(settings)


def test_favicon_svg_serves_the_bundled_file(
    settings, tmp_path, monkeypatch
) -> None:
    # The bug this guards: the SPA catch-all used to answer /favicon.svg with
    # index.html, so the browser got HTML where it asked for an icon.
    client = _spa_client(settings, tmp_path, monkeypatch)
    response = client.get("/favicon.svg")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/svg+xml"
    assert response.content == FAVICON_BODY

    # And the catch-all still works for everything else.
    index = client.get("/")
    assert index.status_code == 200
    assert index.headers["content-type"].startswith("text/html")
    assert "<!doctype html>" in index.text


def test_remote_hashed_asset_is_immutable(
    remote_settings, tmp_path, monkeypatch
) -> None:
    client = _spa_client(remote_settings, tmp_path, monkeypatch)
    response = client.get(ASSET_URL)
    assert response.status_code == 200
    # Served by the StaticFiles mount, not by the SPA fallback.
    assert response.text == ASSET_BODY
    assert response.headers["cache-control"] == IMMUTABLE
    # The rest of the security headers are untouched.
    assert response.headers["strict-transport-security"].startswith(
        "max-age=31536000"
    )
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "default-src 'self'" in response.headers["content-security-policy"]


def test_remote_favicon_stays_no_store_while_assets_cache(
    remote_settings, tmp_path, monkeypatch
) -> None:
    # favicon.svg has no content hash in its name, so its URL can change
    # meaning across deploys and it must stay uncacheable. Only the
    # fingerprinted /assets output is allowed into the immutable branch.
    client = _spa_client(remote_settings, tmp_path, monkeypatch)

    favicon = client.get("/favicon.svg")
    assert favicon.status_code == 200
    assert favicon.content == FAVICON_BODY
    assert favicon.headers["cache-control"] == "no-store"

    assert client.get(ASSET_URL).headers["cache-control"] == IMMUTABLE


def test_remote_index_html_stays_no_store(
    remote_settings, tmp_path, monkeypatch
) -> None:
    # index.html names the hashed assets; caching it would pin browsers to an
    # old asset manifest after a deploy.
    client = _spa_client(remote_settings, tmp_path, monkeypatch)
    for path in ("/", "/projects/42"):
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html")
        assert response.headers["cache-control"] == "no-store"


def test_remote_api_stays_no_store(remote_settings) -> None:
    client = _client(remote_settings)
    anonymous = client.get("/api/auth/me")
    assert anonymous.status_code == 401
    assert anonymous.headers["cache-control"] == "no-store"

    assert _login(client, "correct horse battery staple").status_code == 200
    authenticated = client.get("/api/auth/me")
    assert authenticated.status_code == 200
    assert authenticated.headers["cache-control"] == "no-store"


def test_remote_asset_prefix_cannot_be_borrowed(
    remote_settings, tmp_path, monkeypatch
) -> None:
    # Neither uvicorn nor the TestClient collapses `..` segments, so a client
    # can hand the app a path that only looks like it belongs to /assets/.
    client = _spa_client(remote_settings, tmp_path, monkeypatch)

    # Starts with the prefix but climbs back out of it.
    escaped = client.get("/assets/..%2fapi/auth/me")
    assert escaped.headers["cache-control"] == "no-store"

    # Normalizes into the prefix, but routing answers it with index.html.
    disguised = client.get("/foo/..%2fassets/index-DtCwIAd7.js")
    assert disguised.headers["content-type"].startswith("text/html")
    assert disguised.headers["cache-control"] == "no-store"

    # The mount point itself is the SPA fallback, not an asset.
    assert client.get("/assets").headers["cache-control"] == "no-store"


def test_robots_txt_disallows_all_even_with_spa(
    settings, tmp_path, monkeypatch
) -> None:
    placeholder_client = _client(settings)
    res1 = placeholder_client.get("/robots.txt")
    assert res1.status_code == 200
    assert res1.headers["content-type"].startswith("text/plain")
    assert res1.text == "User-agent: *\nDisallow: /\n"

    spa_client = _spa_client(settings, tmp_path, monkeypatch)
    res2 = spa_client.get("/robots.txt")
    assert res2.status_code == 200
    assert res2.headers["content-type"].startswith("text/plain")
    assert res2.text == "User-agent: *\nDisallow: /\n"
