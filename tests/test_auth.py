from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from studio.auth import SecurityManager, hash_password, verify_password
from studio.config import SecuritySettings
from studio.db import Database


PASSWORD = "correct horse battery staple"


def _security(tmp_path: Path, **security_overrides) -> tuple[SecurityManager, Database]:
    database = Database(tmp_path / "studio.sqlite3")
    database.migrate()
    settings = SecuritySettings(
        mode="remote",
        allowed_hosts=("testserver",),
        trusted_proxy_ips=(),
        session_cookie_name="studio_session",
        csrf_cookie_name="studio_csrf",
        session_ttl_hours=24,
        login_max_attempts=3,
        login_window_minutes=15,
        session_secret="s" * 64,
        password_hash=hash_password(PASSWORD),
    )
    for key, value in security_overrides.items():
        settings = replace(settings, **{key: value})
    return SecurityManager(settings, database), database


def _fake_request(client_host: str = "203.0.113.9") -> SimpleNamespace:
    return SimpleNamespace(
        client=SimpleNamespace(host=client_host),
        headers={},
        cookies={},
        state=SimpleNamespace(),
    )


def test_hash_verify_roundtrip() -> None:
    encoded = hash_password(PASSWORD)
    assert verify_password(PASSWORD, encoded)
    assert not verify_password("wrong password long enough", encoded)


def test_hash_rejects_short_password() -> None:
    with pytest.raises(ValueError):
        hash_password("short")


def test_rate_limit_after_max_failures(tmp_path: Path) -> None:
    security, _ = _security(tmp_path)
    request = _fake_request()
    for _ in range(security.settings.login_max_attempts):
        attempt_id = security.claim_login_attempt(request)
        assert attempt_id is not None
        security.complete_login_attempt(request, attempt_id, success=False)
    assert security.claim_login_attempt(request) is None

    other = _fake_request(client_host="198.51.100.42")
    assert security.claim_login_attempt(other) is not None


def test_create_get_revoke_session(tmp_path: Path) -> None:
    security, _ = _security(tmp_path)
    request = _fake_request()
    grant = security.create_session(request)

    replay = _fake_request()
    replay.cookies = {
        security.settings.session_cookie_name: grant.session_token,
        security.settings.csrf_cookie_name: grant.csrf_token,
    }
    session = security.get_session(replay)
    assert session is not None
    assert session["username"] == "yoru"

    security.revoke_session(replay)
    assert security.get_session(replay) is None


def test_get_session_requires_csrf_cookie(tmp_path: Path) -> None:
    security, _ = _security(tmp_path)
    grant = security.create_session(_fake_request())
    request = _fake_request()
    # Only session cookie, missing csrf cookie -> get_session returns None.
    request.cookies = {
        security.settings.session_cookie_name: grant.session_token,
    }
    assert security.get_session(request) is None


def test_require_csrf_passes_with_header(tmp_path: Path) -> None:
    security, _ = _security(tmp_path)
    grant = security.create_session(_fake_request())
    request = _fake_request()
    request.cookies = {
        security.settings.session_cookie_name: grant.session_token,
        security.settings.csrf_cookie_name: grant.csrf_token,
    }
    request.headers = {"x-csrf-token": grant.csrf_token}
    session = security.get_session(request)
    assert session is not None
    request.state.session = session
    security.require_csrf(request, "")


def test_require_csrf_rejects_missing_header(tmp_path: Path) -> None:
    security, _ = _security(tmp_path)
    grant = security.create_session(_fake_request())
    request = _fake_request()
    request.cookies = {
        security.settings.session_cookie_name: grant.session_token,
        security.settings.csrf_cookie_name: grant.csrf_token,
    }
    session = security.get_session(request)
    assert session is not None
    request.state.session = session
    with pytest.raises(HTTPException) as exc:
        security.require_csrf(request, "")
    assert exc.value.status_code == 403


def test_create_session_accepts_username(tmp_path: Path) -> None:
    security, _ = _security(tmp_path)
    grant = security.create_session(_fake_request(), username="assistant")
    request = _fake_request()
    request.cookies = {
        security.settings.session_cookie_name: grant.session_token,
        security.settings.csrf_cookie_name: grant.csrf_token,
    }
    session = security.get_session(request)
    assert session is not None
    assert session["username"] == "assistant"


def test_login_csrf_signature_roundtrip(tmp_path: Path) -> None:
    security, _ = _security(tmp_path)
    token, signed = security.issue_login_csrf()
    assert security.validate_login_csrf(token, signed) is True
    assert security.validate_login_csrf(token, "tampered.value") is False
    assert security.validate_login_csrf("", signed) is False
