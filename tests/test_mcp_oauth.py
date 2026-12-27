"""Protocol-level tests for the MCP OAuth channel (spec v0.7 §5.1 M4).

Rather than mocking the SDK's handlers we spin up the whole studio app under
uvicorn and drive the full OAuth dance with httpx2 — the only way to catch
things like SPA fallback stealing a well-known route, DCR interacting badly
with the FastAPI route order, or the token endpoint's PKCE check tripping
over string-vs-AnyUrl comparisons. Every test in this file goes through a
real socket.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import re
import secrets
import threading
import time
from dataclasses import replace
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from studio.auth import hash_password
from studio.config import AppSettings, OAuthSettings, SecuritySettings
from studio.oauth import (
    ACCESS_TOKEN_PREFIX,
    AUTHORIZATION_CODE_PREFIX,
    REFRESH_TOKEN_PREFIX,
)
from studio.web import app as web_app
from studio.web.app import create_app


PASSWORD = "correct horse battery staple oauth"
MCP_STATIC_TOKEN = "static-oauth-coexist-token-abcdef01"
MCP_STATIC_TOKEN_HASH = hashlib.sha256(
    MCP_STATIC_TOKEN.encode("utf-8")
).hexdigest()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _no_spa(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(web_app, "SPA_ROOT", tmp_path / "no-spa")


def _fake_spa(tmp_path, monkeypatch) -> str:
    spa_root = tmp_path / "spa"
    spa_root.mkdir()
    index_html = "<!doctype html><title>spa</title><div id=app></div>"
    (spa_root / "index.html").write_text(index_html, encoding="utf-8")
    monkeypatch.setattr(web_app, "SPA_ROOT", spa_root)
    return index_html


def _remote_settings(base: AppSettings, *, with_static: bool) -> AppSettings:
    """Take the shared settings fixture and coerce it into remote+OAuth mode."""
    security = replace(
        base.security,
        mode="remote",
        allowed_hosts=("testserver", "127.0.0.1", "localhost"),
        session_secret="s" * 64,
        password_hash=hash_password(PASSWORD),
        mcp_token_hash=MCP_STATIC_TOKEN_HASH if with_static else None,
    )
    return replace(base, security=security)


def _oauth_settings(issuer_url: str) -> OAuthSettings:
    return OAuthSettings(
        issuer_url=issuer_url,
        access_token_ttl_seconds=3600,
        refresh_token_ttl_seconds=86_400,
        code_ttl_seconds=300,
        allowed_redirect_hosts=("chatgpt.com",),
    )


import socket


def _bind_and_serve(app) -> tuple[str, uvicorn.Server, threading.Thread, socket.socket]:
    """Bind a fresh loopback socket, hand it to uvicorn, no close→rebind race.

    The earlier version pre-picked a port via ``bind(0) → getsockname → close``
    and then let uvicorn re-bind on the same port. On a slow machine, if a
    previous test's uvicorn thread was still winding down, its lingering socket
    could poach requests meant for the new server — and since each test's
    SecurityManager has its own scrypt-hashed password, the correct password
    would land on the wrong SecurityManager and get rejected. Passing the
    already-bound socket via ``run(sockets=[sock])`` keeps ownership on our
    side start-to-finish; no window for anyone else to grab the port.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]
    config = uvicorn.Config(app, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(
        target=lambda: server.run(sockets=[sock]), daemon=True
    )
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("uvicorn did not start within 15s")
        time.sleep(0.02)
    return f"http://127.0.0.1:{port}", server, thread, sock


@pytest.fixture
def oauth_env(settings, tmp_path, monkeypatch):
    """Live app + base_url + oauth settings, with both channels enabled.

    Two-phase startup: we pre-bind a socket to know the port, then use the
    port to configure the OAuth issuer URL, build the app, and hand the
    already-bound socket to uvicorn. No pre-bind→close→rebind race.
    """
    _no_spa(tmp_path, monkeypatch)
    # Pre-bind and keep the socket open — uvicorn adopts it.
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]
    base_url = f"http://127.0.0.1:{port}"

    remote = _remote_settings(settings, with_static=True)
    remote = replace(
        remote,
        security=replace(remote.security, mcp_oauth=_oauth_settings(base_url)),
    )
    app = create_app(remote)

    config = uvicorn.Config(app, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(
        target=lambda: server.run(sockets=[sock]), daemon=True
    )
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("uvicorn did not start within 15s")
        time.sleep(0.02)
    yield base_url, app
    server.should_exit = True
    thread.join(timeout=10)


# ---------------------------------------------------------------------------
# PKCE + OAuth flow helpers (small enough to stay in one file)
# ---------------------------------------------------------------------------


def _pkce_pair() -> tuple[str, str]:
    """(verifier, S256 challenge) — the shape the SDK's TokenHandler expects."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    return verifier, challenge


def _register_client(
    base_url: str,
    *,
    redirect_uris: list[str] | None = None,
) -> dict[str, Any]:
    redirect_uris = redirect_uris or ["http://localhost:8765/callback"]
    resp = httpx2.post(
        f"{base_url}/register",
        json={
            "redirect_uris": redirect_uris,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "client_secret_post",
            "client_name": "test-client",
        },
        timeout=10.0,
    )
    return {"status": resp.status_code, "body": resp.json()}


def _extract_csrf_token(html_text: str) -> str:
    match = re.search(
        r'<input[^>]+name="csrf"[^>]+value="([^"]+)"', html_text
    )
    assert match is not None, "missing hidden csrf input in authorize form"
    return html.unescape(match.group(1))


def _authorize_get(
    base_url: str,
    *,
    client_id: str,
    redirect_uri: str,
    code_challenge: str,
    state: str = "s-tate",
    scope: str | None = None,
    resource: str | None = None,
    include_redirect_uri: bool = True,
) -> httpx2.Response:
    params: dict[str, str] = {
        "response_type": "code",
        "client_id": client_id,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "state": state,
    }
    if include_redirect_uri:
        params["redirect_uri"] = redirect_uri
    if scope is not None:
        params["scope"] = scope
    if resource is not None:
        params["resource"] = resource
    return httpx2.get(
        f"{base_url}/authorize",
        params=params,
        timeout=10.0,
    )


def _authorize_post(
    base_url: str,
    *,
    client_id: str,
    redirect_uri: str,
    code_challenge: str,
    password: str,
    state: str = "s-tate",
    scope: str | None = None,
    resource: str | None = None,
    include_redirect_uri: bool = True,
    include_csrf: bool = True,
    include_csrf_cookie: bool = True,
    csrf_override: str | None = None,
) -> httpx2.Response:
    get_resp = _authorize_get(
        base_url,
        client_id=client_id,
        redirect_uri=redirect_uri,
        code_challenge=code_challenge,
        state=state,
        scope=scope,
        resource=resource,
        include_redirect_uri=include_redirect_uri,
    )
    assert get_resp.status_code == 200, get_resp.text
    csrf_token = _extract_csrf_token(get_resp.text)
    cookies = dict(get_resp.cookies) if include_csrf_cookie else {}

    data: dict[str, str] = {
        "response_type": "code",
        "client_id": client_id,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "state": state,
        "password": password,
    }
    if include_redirect_uri:
        data["redirect_uri"] = redirect_uri
    if scope is not None:
        data["scope"] = scope
    if resource is not None:
        data["resource"] = resource
    if include_csrf:
        data["csrf"] = csrf_override if csrf_override is not None else csrf_token
    return httpx2.post(
        f"{base_url}/authorize",
        data=data,
        cookies=cookies,
        follow_redirects=False,
        timeout=10.0,
    )


def _code_from_redirect(response: httpx2.Response) -> tuple[str, str]:
    assert response.status_code == 302, response.text
    location = response.headers["location"]
    params = parse_qs(urlparse(location).query)
    return params["code"][0], params.get("state", [""])[0]


def _exchange_code(
    base_url: str,
    *,
    code: str,
    verifier: str,
    client_id: str,
    client_secret: str,
    redirect_uri: str | None = None,
) -> httpx2.Response:
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "code_verifier": verifier,
        "client_id": client_id,
        "client_secret": client_secret,
    }
    if redirect_uri is not None:
        data["redirect_uri"] = redirect_uri
    return httpx2.post(
        f"{base_url}/token",
        data=data,
        timeout=10.0,
    )


def _security_events(app, event_type: str | None = None) -> list[dict[str, str]]:
    with app.state.database.connect() as connection:
        if event_type is None:
            rows = connection.execute(
                "SELECT event_type, details_json FROM security_events ORDER BY id"
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT event_type, details_json FROM security_events "
                "WHERE event_type = ? ORDER BY id",
                (event_type,),
            ).fetchall()
    return [{"event_type": r["event_type"], "details_json": r["details_json"]} for r in rows]


# ---------------------------------------------------------------------------
# Config surface tests (no HTTP)
# ---------------------------------------------------------------------------


def test_settings_reject_oauth_without_password(settings, monkeypatch) -> None:
    from studio.config import ConfigError, load_settings

    monkeypatch.setenv("STUDIO_MODE", "remote")
    monkeypatch.setenv("STUDIO_ALLOWED_HOSTS", "example.com")
    monkeypatch.setenv("STUDIO_SESSION_SECRET", "s" * 64)
    monkeypatch.setenv("STUDIO_MCP_OAUTH_ISSUER_URL", "https://example.com")
    # No STUDIO_AUTH_PASSWORD_HASH — the login form would never succeed.
    monkeypatch.delenv("STUDIO_AUTH_PASSWORD_HASH", raising=False)
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert "STUDIO_AUTH_PASSWORD_HASH" in str(exc.value)


def test_settings_missing_scheme_is_rejected(monkeypatch) -> None:
    from studio.config import ConfigError, load_settings

    monkeypatch.setenv("STUDIO_MCP_OAUTH_ISSUER_URL", "example.com")
    monkeypatch.setenv("STUDIO_AUTH_PASSWORD_HASH", "x" * 40)
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert "scheme" in str(exc.value)


def test_settings_load_full_oauth(monkeypatch, tmp_path) -> None:
    from studio.config import load_settings

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("STUDIO_MODE", "remote")
    monkeypatch.setenv("STUDIO_ALLOWED_HOSTS", "example.com")
    monkeypatch.setenv("STUDIO_SESSION_SECRET", "s" * 64)
    monkeypatch.setenv(
        "STUDIO_AUTH_PASSWORD_HASH", hash_password("correct horse battery staple")
    )
    monkeypatch.setenv("STUDIO_MCP_OAUTH_ISSUER_URL", "https://example.com")
    monkeypatch.setenv("STUDIO_MCP_OAUTH_ACCESS_TOKEN_TTL_SECONDS", "1800")
    monkeypatch.setenv(
        "STUDIO_MCP_OAUTH_ALLOWED_REDIRECT_HOSTS", "chatgpt.com,foo.example"
    )
    s = load_settings()
    assert s.security.mcp_oauth is not None
    assert s.security.mcp_oauth.issuer_url == "https://example.com"
    assert s.security.mcp_oauth.access_token_ttl_seconds == 1800
    assert s.security.mcp_oauth.allowed_redirect_hosts == (
        "chatgpt.com",
        "foo.example",
    )


# ---------------------------------------------------------------------------
# Discovery: well-known routes return JSON, beat the SPA
# ---------------------------------------------------------------------------


def test_well_known_authorization_server_returns_json(oauth_env) -> None:
    base_url, _ = oauth_env
    resp = httpx2.get(
        f"{base_url}/.well-known/oauth-authorization-server", timeout=10.0
    )
    assert resp.status_code == 200
    assert "application/json" in resp.headers["content-type"]
    body = resp.json()
    assert body["issuer"].rstrip("/") == base_url.rstrip("/")
    assert body["authorization_endpoint"] == f"{base_url}/authorize"
    assert body["token_endpoint"] == f"{base_url}/token"
    assert body["registration_endpoint"] == f"{base_url}/register"
    assert body["revocation_endpoint"] == f"{base_url}/revoke"
    assert body["code_challenge_methods_supported"] == ["S256"]


def test_well_known_protected_resource_returns_json(oauth_env) -> None:
    base_url, _ = oauth_env
    resp = httpx2.get(
        f"{base_url}/.well-known/oauth-protected-resource/mcp", timeout=10.0
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["resource"] == f"{base_url}/mcp"
    assert body["authorization_servers"][0].rstrip("/") == base_url.rstrip("/")


def test_well_known_beats_spa_fallback(settings, tmp_path, monkeypatch) -> None:
    """A pure SPA-serving app would 200-HTML on well-known; ours must not."""
    _fake_spa(tmp_path, monkeypatch)
    # Same socket-adoption pattern as oauth_env — see _bind_and_serve's
    # docstring for why pre-binding then handing to uvicorn beats
    # close→rebind under load.
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]
    base_url = f"http://127.0.0.1:{port}"
    remote = _remote_settings(settings, with_static=False)
    remote = replace(
        remote,
        security=replace(remote.security, mcp_oauth=_oauth_settings(base_url)),
    )
    app = create_app(remote)
    config = uvicorn.Config(app, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(
        target=lambda: server.run(sockets=[sock]), daemon=True
    )
    thread.start()
    try:
        deadline = time.monotonic() + 15
        while not server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("uvicorn did not start")
            time.sleep(0.02)
        resp = httpx2.get(
            f"{base_url}/.well-known/oauth-authorization-server",
            timeout=10.0,
        )
        assert resp.status_code == 200
        assert "application/json" in resp.headers["content-type"]
        assert "<html" not in resp.text.lower()
    finally:
        server.should_exit = True
        thread.join(timeout=10)


# ---------------------------------------------------------------------------
# DCR
# ---------------------------------------------------------------------------


def test_dcr_registration_returns_client_id_and_secret(oauth_env) -> None:
    base_url, _ = oauth_env
    result = _register_client(base_url)
    assert result["status"] == 201
    body = result["body"]
    assert body["client_id"]
    assert body["client_secret"]
    assert body["redirect_uris"] == ["http://localhost:8765/callback"]
    assert body["token_endpoint_auth_method"] == "client_secret_post"


def test_dcr_rejects_disallowed_redirect_host(oauth_env) -> None:
    base_url, _ = oauth_env
    result = _register_client(
        base_url, redirect_uris=["https://evil.example.com/cb"]
    )
    assert result["status"] == 400
    assert result["body"]["error"] == "invalid_redirect_uri"


def test_dcr_accepts_chatgpt_com(oauth_env) -> None:
    base_url, _ = oauth_env
    result = _register_client(
        base_url, redirect_uris=["https://chatgpt.com/connector/callback"]
    )
    assert result["status"] == 201


def test_dcr_stored_client_visible_via_get_client(oauth_env) -> None:
    base_url, app = oauth_env
    body = _register_client(base_url)["body"]
    with app.state.database.connect() as connection:
        row = connection.execute(
            "SELECT client_name, token_endpoint_auth_method FROM oauth_clients "
            "WHERE client_id = ?",
            (body["client_id"],),
        ).fetchone()
    assert row is not None
    assert row["client_name"] == "test-client"
    assert row["token_endpoint_auth_method"] == "client_secret_post"


def test_client_secret_survives_provider_rebuild(oauth_env) -> None:
    """A fresh StudioOAuthProvider (as after a process restart) must be able
    to authenticate a client registered by a previous instance.

    Without this, every deploy would break every ChatGPT connector: DCR-issued
    secrets would live only in a memory dict and evaporate on restart. Devspace
    persists client_secret in its SQLite store for exactly this reason; we
    now do the same in oauth_clients.client_secret.
    """
    base_url, app = oauth_env
    client = _register_client(base_url)["body"]
    verifier, challenge = _pkce_pair()
    auth = _authorize_post(
        base_url,
        client_id=client["client_id"],
        redirect_uri="http://localhost:8765/callback",
        code_challenge=challenge,
        password=PASSWORD,
    )
    code, _ = _code_from_redirect(auth)

    # Simulate a process restart: throw away the running provider, build a
    # fresh one from the same database + settings, and try the /token exchange
    # against it. If client_secret only lived in memory, get_client would
    # return a client with secret=None and ClientAuthenticator would either
    # accept anything or fail every request.
    from studio.oauth import StudioOAuthProvider

    fresh = StudioOAuthProvider(
        app.state.database, app.state.settings.security.mcp_oauth
    )
    fetched = asyncio.run(fresh.get_client(client["client_id"]))
    assert fetched is not None
    assert fetched.client_secret == client["client_secret"]

    # And the real /token endpoint (which built its own provider at app-init
    # time — different instance from `fresh`) still accepts the original
    # secret. Same store, same value, no in-memory ledger required.
    resp = _exchange_code(
        base_url,
        code=code,
        verifier=verifier,
        client_id=client["client_id"],
        client_secret=client["client_secret"],
        redirect_uri="http://localhost:8765/callback",
    )
    assert resp.status_code == 200, resp.text


# ---------------------------------------------------------------------------
# /authorize — form rendering and password verification
# ---------------------------------------------------------------------------


def test_authorize_get_renders_form(oauth_env) -> None:
    base_url, _ = oauth_env
    client = _register_client(base_url)["body"]
    _, challenge = _pkce_pair()
    resp = httpx2.get(
        f"{base_url}/authorize",
        params={
            "response_type": "code",
            "client_id": client["client_id"],
            "redirect_uri": "http://localhost:8765/callback",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "abc",
        },
        timeout=10.0,
    )
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert 'name="password"' in resp.text
    assert 'name="client_id"' in resp.text
    assert 'name="code_challenge"' in resp.text
    assert challenge in resp.text  # hidden field carries the challenge


def test_authorize_get_rejects_missing_pkce(oauth_env) -> None:
    base_url, _ = oauth_env
    client = _register_client(base_url)["body"]
    resp = httpx2.get(
        f"{base_url}/authorize",
        params={
            "response_type": "code",
            "client_id": client["client_id"],
            "redirect_uri": "http://localhost:8765/callback",
        },
        timeout=10.0,
    )
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_request"


def test_authorize_get_rejects_unknown_client(oauth_env) -> None:
    base_url, _ = oauth_env
    _, challenge = _pkce_pair()
    resp = httpx2.get(
        f"{base_url}/authorize",
        params={
            "response_type": "code",
            "client_id": "unknown-client",
            "redirect_uri": "http://localhost:8765/callback",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
        timeout=10.0,
    )
    assert resp.status_code == 400
    assert "unknown client_id" in resp.text


def test_authorize_post_wrong_password_re_renders_and_logs(oauth_env) -> None:
    base_url, app = oauth_env
    client = _register_client(base_url)["body"]
    _, challenge = _pkce_pair()
    resp = _authorize_post(
        base_url,
        client_id=client["client_id"],
        redirect_uri="http://localhost:8765/callback",
        code_challenge=challenge,
        password="wrong password wrong",
    )
    assert resp.status_code == 401
    assert 'name="password"' in resp.text
    assert "密码错误" in resp.text
    events = _security_events(app, "mcp_oauth_login_failed")
    assert len(events) == 1
    assert '"reason": "password_mismatch"' in events[0]["details_json"]


def test_authorize_post_repeated_failures_dedup_within_window(oauth_env) -> None:
    base_url, app = oauth_env
    client = _register_client(base_url)["body"]
    _, challenge = _pkce_pair()
    for _ in range(3):
        _authorize_post(
            base_url,
            client_id=client["client_id"],
            redirect_uri="http://localhost:8765/callback",
            code_challenge=challenge,
            password="wrong password wrong",
        )
    events = _security_events(app, "mcp_oauth_login_failed")
    # Same client_ip + same reason within 5 min collapse into one row.
    assert len(events) == 1


def test_authorize_post_correct_password_returns_302_with_code(oauth_env) -> None:
    base_url, app = oauth_env
    client = _register_client(base_url)["body"]
    _, challenge = _pkce_pair()
    resp = _authorize_post(
        base_url,
        client_id=client["client_id"],
        redirect_uri="http://localhost:8765/callback",
        code_challenge=challenge,
        password=PASSWORD,
        state="fixed-state-x",
    )
    code, state = _code_from_redirect(resp)
    assert state == "fixed-state-x"
    assert code.startswith(AUTHORIZATION_CODE_PREFIX)
    # No login-failed event when we succeed.
    assert _security_events(app, "mcp_oauth_login_failed") == []
    with app.state.database.connect() as connection:
        rows = connection.execute(
            "SELECT success FROM login_attempts ORDER BY id"
        ).fetchall()
    assert [row["success"] for row in rows] == [1]


def test_authorize_get_sets_csrf_cookie_and_hidden_field(oauth_env) -> None:
    base_url, _ = oauth_env
    client = _register_client(base_url)["body"]
    _, challenge = _pkce_pair()
    resp = _authorize_get(
        base_url,
        client_id=client["client_id"],
        redirect_uri="http://localhost:8765/callback",
        code_challenge=challenge,
    )
    assert resp.status_code == 200
    assert _extract_csrf_token(resp.text)
    set_cookie = resp.headers.get("set-cookie", "")
    assert "studio_oauth_csrf=" in set_cookie
    assert "httponly" in set_cookie.lower()
    assert "samesite=lax" in set_cookie.lower()
    assert "secure" in set_cookie.lower()
    assert "path=/authorize" in set_cookie.lower()


def test_authorize_post_missing_or_invalid_csrf_returns_403(oauth_env) -> None:
    base_url, _ = oauth_env
    client = _register_client(base_url)["body"]
    _, challenge = _pkce_pair()
    redirect_uri = "http://localhost:8765/callback"

    missing_field = _authorize_post(
        base_url,
        client_id=client["client_id"],
        redirect_uri=redirect_uri,
        code_challenge=challenge,
        password=PASSWORD,
        include_csrf=False,
    )
    assert missing_field.status_code == 403

    missing_cookie = _authorize_post(
        base_url,
        client_id=client["client_id"],
        redirect_uri=redirect_uri,
        code_challenge=challenge,
        password=PASSWORD,
        include_csrf_cookie=False,
    )
    assert missing_cookie.status_code == 403

    mismatched = _authorize_post(
        base_url,
        client_id=client["client_id"],
        redirect_uri=redirect_uri,
        code_challenge=challenge,
        password=PASSWORD,
        csrf_override="forged-csrf-token",
    )
    assert mismatched.status_code == 403


def test_authorize_post_retry_after_wrong_password_succeeds(oauth_env) -> None:
    base_url, _ = oauth_env
    client = _register_client(base_url)["body"]
    _, challenge = _pkce_pair()
    redirect_uri = "http://localhost:8765/callback"

    wrong = _authorize_post(
        base_url,
        client_id=client["client_id"],
        redirect_uri=redirect_uri,
        code_challenge=challenge,
        password="wrong password wrong",
        state="retry-state",
    )
    assert wrong.status_code == 401
    retry_csrf = _extract_csrf_token(wrong.text)
    retry_cookies = dict(wrong.cookies)
    assert "studio_oauth_csrf" in retry_cookies

    retry = httpx2.post(
        f"{base_url}/authorize",
        data={
            "response_type": "code",
            "client_id": client["client_id"],
            "redirect_uri": redirect_uri,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "retry-state",
            "password": PASSWORD,
            "csrf": retry_csrf,
        },
        cookies=retry_cookies,
        follow_redirects=False,
        timeout=10.0,
    )
    code, state = _code_from_redirect(retry)
    assert state == "retry-state"
    assert code.startswith(AUTHORIZATION_CODE_PREFIX)


def test_authorize_post_rate_limit_lockout_429(oauth_env) -> None:
    base_url, app = oauth_env
    client = _register_client(base_url)["body"]
    _, challenge = _pkce_pair()
    redirect_uri = "http://localhost:8765/callback"

    # conftest sets login_max_attempts=3
    for _ in range(3):
        resp = _authorize_post(
            base_url,
            client_id=client["client_id"],
            redirect_uri=redirect_uri,
            code_challenge=challenge,
            password="wrong password wrong",
        )
        assert resp.status_code == 401

    locked_wrong = _authorize_post(
        base_url,
        client_id=client["client_id"],
        redirect_uri=redirect_uri,
        code_challenge=challenge,
        password="wrong password wrong",
    )
    assert locked_wrong.status_code == 429

    # Even the correct password must be refused while locked out.
    locked_right = _authorize_post(
        base_url,
        client_id=client["client_id"],
        redirect_uri=redirect_uri,
        code_challenge=challenge,
        password=PASSWORD,
    )
    assert locked_right.status_code == 429

    with app.state.database.connect() as connection:
        attempts = connection.execute(
            "SELECT COUNT(*) FROM login_attempts"
        ).fetchone()[0]
    assert attempts == 3


def test_authorize_post_lockout_shared_with_web_login(oauth_env) -> None:
    base_url, _ = oauth_env
    client = _register_client(base_url)["body"]
    _, challenge = _pkce_pair()
    redirect_uri = "http://localhost:8765/callback"

    for _ in range(3):
        resp = _authorize_post(
            base_url,
            client_id=client["client_id"],
            redirect_uri=redirect_uri,
            code_challenge=challenge,
            password="wrong password wrong",
        )
        assert resp.status_code == 401

    # Web login from the same IP must also be locked out (429).
    csrf_resp = httpx2.get(f"{base_url}/api/auth/login-csrf", timeout=10.0)
    assert csrf_resp.status_code == 200
    web_login = httpx2.post(
        f"{base_url}/api/auth/login",
        json={"password": PASSWORD, "csrf": csrf_resp.json()["csrf"]},
        cookies=dict(csrf_resp.cookies),
        timeout=10.0,
    )
    assert web_login.status_code == 429


# ---------------------------------------------------------------------------
# /token exchange
# ---------------------------------------------------------------------------


def _run_flow(base_url: str) -> dict[str, Any]:
    """One end-to-end run: register → authorize → token. Returns tokens."""
    client = _register_client(base_url)["body"]
    verifier, challenge = _pkce_pair()
    auth = _authorize_post(
        base_url,
        client_id=client["client_id"],
        redirect_uri="http://localhost:8765/callback",
        code_challenge=challenge,
        password=PASSWORD,
    )
    code, _ = _code_from_redirect(auth)
    token_resp = _exchange_code(
        base_url,
        code=code,
        verifier=verifier,
        client_id=client["client_id"],
        client_secret=client["client_secret"],
        redirect_uri="http://localhost:8765/callback",
    )
    assert token_resp.status_code == 200, token_resp.text
    body = token_resp.json()
    body["_client"] = client
    body["_verifier"] = verifier
    body["_code"] = code
    return body


def test_code_exchange_correct_pkce_returns_tokens(oauth_env) -> None:
    base_url, _ = oauth_env
    tokens = _run_flow(base_url)
    assert tokens["token_type"].lower() == "bearer"
    assert tokens["access_token"].startswith(ACCESS_TOKEN_PREFIX)
    assert tokens["refresh_token"].startswith(REFRESH_TOKEN_PREFIX)
    assert tokens["expires_in"] > 0


def test_code_exchange_wrong_pkce_rejected(oauth_env) -> None:
    base_url, _ = oauth_env
    client = _register_client(base_url)["body"]
    _, challenge = _pkce_pair()
    auth = _authorize_post(
        base_url,
        client_id=client["client_id"],
        redirect_uri="http://localhost:8765/callback",
        code_challenge=challenge,
        password=PASSWORD,
    )
    code, _ = _code_from_redirect(auth)
    wrong_verifier, _ = _pkce_pair()  # different verifier
    token_resp = _exchange_code(
        base_url,
        code=code,
        verifier=wrong_verifier,
        client_id=client["client_id"],
        client_secret=client["client_secret"],
        redirect_uri="http://localhost:8765/callback",
    )
    assert token_resp.status_code == 400
    assert token_resp.json()["error"] == "invalid_grant"


def test_code_replay_is_rejected(oauth_env) -> None:
    base_url, _ = oauth_env
    tokens = _run_flow(base_url)
    client = tokens["_client"]
    resp = _exchange_code(
        base_url,
        code=tokens["_code"],
        verifier=tokens["_verifier"],
        client_id=client["client_id"],
        client_secret=client["client_secret"],
        redirect_uri="http://localhost:8765/callback",
    )
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_grant"


def test_code_exchange_wrong_client_secret_rejected(oauth_env) -> None:
    base_url, _ = oauth_env
    client = _register_client(base_url)["body"]
    verifier, challenge = _pkce_pair()
    auth = _authorize_post(
        base_url,
        client_id=client["client_id"],
        redirect_uri="http://localhost:8765/callback",
        code_challenge=challenge,
        password=PASSWORD,
    )
    code, _ = _code_from_redirect(auth)
    resp = _exchange_code(
        base_url,
        code=code,
        verifier=verifier,
        client_id=client["client_id"],
        client_secret="not-the-real-secret",
        redirect_uri="http://localhost:8765/callback",
    )
    assert resp.status_code == 401
    assert resp.json()["error"] == "invalid_client"


# ---------------------------------------------------------------------------
# /mcp calls with OAuth access token
# ---------------------------------------------------------------------------


async def _call_list_projects(base_url: str, access_token: str):
    async with httpx2.AsyncClient(
        headers={"Authorization": f"Bearer {access_token}"}
    ) as http_client:
        transport = streamable_http_client(
            f"{base_url}/mcp", http_client=http_client
        )
        async with Client(transport, mode="auto") as client:
            call = await client.call_tool("list_projects", None)
            return call


def test_mcp_call_with_oauth_access_token_succeeds(oauth_env) -> None:
    base_url, _ = oauth_env
    tokens = _run_flow(base_url)
    call = asyncio.run(_call_list_projects(base_url, tokens["access_token"]))
    assert call.is_error is not True
    assert "items" in call.structured_content


def test_mcp_call_with_bogus_oauth_token_is_401(oauth_env) -> None:
    base_url, app = oauth_env
    resp = httpx2.post(
        f"{base_url}/mcp",
        headers={"Authorization": f"Bearer {ACCESS_TOKEN_PREFIX}not-a-real-token"},
        json={},
        timeout=10.0,
    )
    assert resp.status_code == 401
    header = resp.headers["www-authenticate"]
    assert "resource_metadata=" in header
    assert "/.well-known/oauth-protected-resource/mcp" in header
    events = _security_events(app, "mcp_oauth_auth_failed")
    assert len(events) == 1


def test_mcp_call_with_revoked_oauth_token_is_401(oauth_env) -> None:
    base_url, _ = oauth_env
    tokens = _run_flow(base_url)
    # Manually revoke via /revoke
    revoke = httpx2.post(
        f"{base_url}/revoke",
        data={
            "token": tokens["access_token"],
            "client_id": tokens["_client"]["client_id"],
            "client_secret": tokens["_client"]["client_secret"],
        },
        timeout=10.0,
    )
    assert revoke.status_code == 200
    resp = httpx2.post(
        f"{base_url}/mcp",
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
        json={},
        timeout=10.0,
    )
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Refresh rotation + revoke
# ---------------------------------------------------------------------------


def _refresh(base_url: str, *, refresh_token: str, client_id: str, client_secret: str) -> httpx2.Response:
    return httpx2.post(
        f"{base_url}/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
            "client_secret": client_secret,
        },
        timeout=10.0,
    )


def test_refresh_rotation_issues_new_pair(oauth_env) -> None:
    base_url, _ = oauth_env
    tokens = _run_flow(base_url)
    client = tokens["_client"]
    resp = _refresh(
        base_url,
        refresh_token=tokens["refresh_token"],
        client_id=client["client_id"],
        client_secret=client["client_secret"],
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["access_token"].startswith(ACCESS_TOKEN_PREFIX)
    assert body["refresh_token"].startswith(REFRESH_TOKEN_PREFIX)
    assert body["access_token"] != tokens["access_token"]
    assert body["refresh_token"] != tokens["refresh_token"]


def test_refresh_rotation_invalidates_old_refresh(oauth_env) -> None:
    base_url, _ = oauth_env
    tokens = _run_flow(base_url)
    client = tokens["_client"]
    first = _refresh(
        base_url,
        refresh_token=tokens["refresh_token"],
        client_id=client["client_id"],
        client_secret=client["client_secret"],
    )
    assert first.status_code == 200
    replay = _refresh(
        base_url,
        refresh_token=tokens["refresh_token"],
        client_id=client["client_id"],
        client_secret=client["client_secret"],
    )
    assert replay.status_code == 400
    assert replay.json()["error"] == "invalid_grant"


def test_revoke_is_idempotent_and_hides_existence(oauth_env) -> None:
    base_url, _ = oauth_env
    tokens = _run_flow(base_url)
    client = tokens["_client"]
    # Real token
    resp1 = httpx2.post(
        f"{base_url}/revoke",
        data={
            "token": tokens["access_token"],
            "client_id": client["client_id"],
            "client_secret": client["client_secret"],
        },
        timeout=10.0,
    )
    # Same token again
    resp2 = httpx2.post(
        f"{base_url}/revoke",
        data={
            "token": tokens["access_token"],
            "client_id": client["client_id"],
            "client_secret": client["client_secret"],
        },
        timeout=10.0,
    )
    # Bogus token — RFC 7009 says still 200
    resp3 = httpx2.post(
        f"{base_url}/revoke",
        data={
            "token": "oat_definitely-not-a-real-token",
            "client_id": client["client_id"],
            "client_secret": client["client_secret"],
        },
        timeout=10.0,
    )
    assert resp1.status_code == 200
    assert resp2.status_code == 200
    assert resp3.status_code == 200


# ---------------------------------------------------------------------------
# Coexistence with the static Bearer channel
# ---------------------------------------------------------------------------


def test_static_bearer_still_works_when_oauth_enabled(oauth_env) -> None:
    base_url, _ = oauth_env
    call = asyncio.run(_call_list_projects(base_url, MCP_STATIC_TOKEN))
    assert call.is_error is not True
    assert "items" in call.structured_content


def test_static_bearer_401_carries_oauth_metadata_when_oauth_enabled(
    oauth_env,
) -> None:
    base_url, _ = oauth_env
    resp = httpx2.post(
        f"{base_url}/mcp",
        headers={"Authorization": "Bearer wrong-static"},
        json={},
        timeout=10.0,
    )
    assert resp.status_code == 401
    header = resp.headers["www-authenticate"]
    assert "resource_metadata=" in header
    assert "/.well-known/oauth-protected-resource/mcp" in header


# ---------------------------------------------------------------------------
# CSP form-action allowlist (spec §5.1 M4 real-machine follow-up)
# ---------------------------------------------------------------------------
#
# Chromium enforces the form-owner's `form-action` across the whole redirect
# chain that a form POST triggers. The global CSP middleware sets
# `form-action 'self'`, which blocks the 302 to chatgpt.com after the user
# submits the /authorize password. /authorize's response has to widen the
# allowlist with every configured redirect host, and unaffected routes must
# stay on the strict global CSP so this widening does not leak.


def _default_global_csp() -> str:
    return (
        "default-src 'self'; img-src 'self' data:; "
        "style-src 'self' 'unsafe-inline'; script-src 'self'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    )


def test_authorize_csp_includes_configured_redirect_hosts(oauth_env) -> None:
    base_url, _ = oauth_env
    client = _register_client(base_url)["body"]
    _, challenge = _pkce_pair()
    resp = httpx2.get(
        f"{base_url}/authorize",
        params={
            "response_type": "code",
            "client_id": client["client_id"],
            "redirect_uri": "http://localhost:8765/callback",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
        timeout=10.0,
    )
    assert resp.status_code == 200
    csp = resp.headers["content-security-policy"]
    # The oauth_env fixture configures allowed_redirect_hosts=("chatgpt.com",)
    # via _oauth_settings, so the /authorize CSP must let a form POST
    # redirect to chatgpt.com or Chromium blocks the whole flow.
    assert "form-action" in csp
    assert "https://chatgpt.com" in csp
    # And the rest of the directives are still there — this is the same
    # policy, only widened for form-action, not weakened elsewhere.
    for directive in (
        "default-src 'self'",
        "script-src 'self'",
        "frame-ancestors 'none'",
        "base-uri 'none'",
    ):
        assert directive in csp, f"missing directive: {directive}"


def test_non_authorize_route_csp_unchanged(oauth_env) -> None:
    base_url, _ = oauth_env
    resp = httpx2.get(f"{base_url}/health", timeout=10.0)
    assert resp.status_code == 200
    # Byte-for-byte comparison against the pre-fix policy — regressing the
    # global CSP is what the middleware's "respect existing CSP header"
    # branch is guarded against.
    assert resp.headers["content-security-policy"] == _default_global_csp()


def test_authorize_post_302_still_lands_on_redirect_uri(oauth_env) -> None:
    """The POST success path must keep returning 302 — the whole CSP fix is
    about letting Chromium follow that 302 cross-origin. If the redirect
    itself broke, the form-action widening would be meaningless."""
    base_url, _ = oauth_env
    client = _register_client(base_url)["body"]
    _, challenge = _pkce_pair()
    resp = _authorize_post(
        base_url,
        client_id=client["client_id"],
        redirect_uri="http://localhost:8765/callback",
        code_challenge=challenge,
        password=PASSWORD,
        state="csp-test-state",
    )
    assert resp.status_code == 302
    location = resp.headers["location"]
    assert location.startswith("http://localhost:8765/callback")
    params = parse_qs(urlparse(location).query)
    assert params["code"][0].startswith(AUTHORIZATION_CODE_PREFIX)
    assert params["state"][0] == "csp-test-state"
    # And the response itself carries the widened CSP so a browser reading
    # the response headers sees a consistent policy across the redirect chain.
    assert "https://chatgpt.com" in resp.headers["content-security-policy"]
