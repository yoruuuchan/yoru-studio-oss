from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient

from studio.web import create_app


def _client(settings) -> TestClient:
    return TestClient(create_app(settings), base_url="https://testserver")


def _with_state_dir(settings, state_dir: Path):
    return replace(
        settings, paths=replace(settings.paths, backup_state_dir=state_dir)
    )


def _write_capacity(state_dir: Path, payload: dict | str) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    text = payload if isinstance(payload, str) else json.dumps(payload)
    (state_dir / "capacity.json").write_text(text, encoding="utf-8")


def _capacity_payload(**overrides) -> dict:
    # Mirrors what backup-capacity-linux.sh writes (schema 1).
    payload = {
        "schema": 1,
        "checked_at": "2026-08-11T03:00:00Z",
        "target": "backup-host:/srv/restic/studio",
        "filesystem": "/dev/vda3",
        "mounted_on": "/srv",
        "size_bytes": 100_000_000_000,
        "used_bytes": 42_000_000_000,
        "available_bytes": 58_000_000_000,
        "used_percent": 42,
        "repo_bytes": 12_000_000_000,
        "thresholds": {"notice": 60, "warning": 70, "critical": 80},
        "level": "ok",
    }
    payload.update(overrides)
    return payload


def _insert_backup_row(client: TestClient, *, integrity: str = "ok") -> None:
    with client.app.state.database.transaction() as connection:
        connection.execute(
            """
            INSERT INTO database_backups(
                id, backup_path, created_at, database_path,
                sha256, byte_size, integrity_result, reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "backup_test0001",
                "/var/lib/studio/backups/studio-test.sqlite3",
                "2026-08-11T02:00:00Z",
                "/var/lib/studio/data/studio.sqlite3",
                "0" * 64,
                4096,
                integrity,
                "daily",
            ),
        )


def test_backup_status_ok(settings, tmp_path: Path) -> None:
    state_dir = tmp_path / "backup-state"
    _write_capacity(state_dir, _capacity_payload())
    client = _client(_with_state_dir(settings, state_dir))
    _insert_backup_row(client)

    body = client.get("/api/system/backup-status").json()

    db = body["database_backup"]
    assert db["status"] == "ok"
    assert db["created_at"] == "2026-08-11T02:00:00Z"
    assert db["integrity_check"] == "ok"
    assert db["backup_reason"] == "daily"

    cap = body["repository_capacity"]
    assert cap["status"] == "ok"
    assert cap["used_percent"] == 42
    assert cap["level"] == "ok"
    assert cap["checked_at"] == "2026-08-11T03:00:00Z"
    assert cap["thresholds"] == {"notice": 60, "warning": 70, "critical": 80}


def test_backup_status_over_threshold(settings, tmp_path: Path) -> None:
    # The script computes the level; the API passes it through untouched so
    # the panel reddens on exactly the thresholds 7.2b-1 defined.
    state_dir = tmp_path / "backup-state"
    _write_capacity(
        state_dir,
        _capacity_payload(
            used_percent=85,
            used_bytes=85_000_000_000,
            available_bytes=15_000_000_000,
            level="critical",
        ),
    )
    client = _client(_with_state_dir(settings, state_dir))

    cap = client.get("/api/system/backup-status").json()[
        "repository_capacity"
    ]
    assert cap["status"] == "ok"
    assert cap["used_percent"] == 85
    assert cap["level"] == "critical"


def test_backup_status_capacity_file_missing(settings, tmp_path: Path) -> None:
    state_dir = tmp_path / "backup-state"
    state_dir.mkdir(parents=True)
    client = _client(_with_state_dir(settings, state_dir))

    response = client.get("/api/system/backup-status")
    assert response.status_code == 200
    cap = response.json()["repository_capacity"]
    assert cap["status"] == "unknown"
    assert cap["reason"] == "file_missing"
    assert cap["used_percent"] is None


def test_backup_status_not_configured_and_no_rows(settings) -> None:
    # Bare local-dev settings: no state dir, empty database_backups. Both
    # halves must say "unknown" with a reason — never 500, never fake green.
    client = _client(settings)

    response = client.get("/api/system/backup-status")
    assert response.status_code == 200
    body = response.json()
    assert body["repository_capacity"]["status"] == "unknown"
    assert body["repository_capacity"]["reason"] == "not_configured"
    assert body["database_backup"]["status"] == "unknown"
    assert body["database_backup"]["reason"] == "no_rows"


def test_backup_status_invalid_json(settings, tmp_path: Path) -> None:
    state_dir = tmp_path / "backup-state"
    _write_capacity(state_dir, "{not json")
    client = _client(_with_state_dir(settings, state_dir))

    cap = client.get("/api/system/backup-status").json()[
        "repository_capacity"
    ]
    assert cap["status"] == "unknown"
    assert cap["reason"] == "invalid_json"


def test_backup_status_unrecognized_schema(settings, tmp_path: Path) -> None:
    state_dir = tmp_path / "backup-state"
    client = _client(_with_state_dir(settings, state_dir))

    # A future schema bump must land as unknown, not as misread numbers.
    _write_capacity(state_dir, _capacity_payload(schema=2))
    cap = client.get("/api/system/backup-status").json()[
        "repository_capacity"
    ]
    assert cap["status"] == "unknown"
    assert cap["reason"] == "unrecognized_schema"

    # Same for a recognised schema whose required fields are mistyped.
    _write_capacity(state_dir, _capacity_payload(level="fine"))
    cap = client.get("/api/system/backup-status").json()[
        "repository_capacity"
    ]
    assert cap["status"] == "unknown"
    assert cap["reason"] == "unrecognized_schema"


def test_backup_status_requires_session_in_remote_mode(remote_settings) -> None:
    client = _client(remote_settings)
    response = client.get("/api/system/backup-status")
    assert response.status_code == 401
