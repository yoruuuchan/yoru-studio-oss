from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from studio.config import (
    AppSettings,
    PathSettings,
    SecuritySettings,
    ServerSettings,
    DEFAULT_TIMEZONE,
)


@pytest.fixture
def settings(tmp_path: Path) -> AppSettings:
    paths = PathSettings(
        root=tmp_path,
        data_dir=tmp_path / "data",
        uploads_dir=tmp_path / "uploads",
        backups_dir=tmp_path / "backups",
        logs_dir=tmp_path / "logs",
    )
    security = SecuritySettings(
        mode="local",
        allowed_hosts=(),
        trusted_proxy_ips=(),
        session_cookie_name="studio_session",
        csrf_cookie_name="studio_csrf",
        session_ttl_hours=24,
        login_max_attempts=3,
        login_window_minutes=15,
        session_secret=None,
        password_hash=None,
    )
    server = ServerSettings(bind_host="127.0.0.1", bind_port=8000)
    return AppSettings(
        timezone=DEFAULT_TIMEZONE,
        paths=paths,
        security=security,
        server=server,
        config_path=None,
    )


@pytest.fixture
def remote_settings(settings: AppSettings) -> AppSettings:
    from studio.auth import hash_password

    return replace(
        settings,
        security=replace(
            settings.security,
            mode="remote",
            allowed_hosts=("testserver",),
            session_secret="s" * 64,
            password_hash=hash_password("correct horse battery staple"),
            login_max_attempts=3,
        ),
    )
