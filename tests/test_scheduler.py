from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import studio.cli as studio_cli
from studio.db import Database
from studio.scheduler import run_tick
from studio.timefmt import iso_z


def _seed_event(database: Database, *, status: str = "planned") -> int:
    # Ownership CHECK requires exactly one owner at INSERT time, so create
    # the mother project first and insert the event already attached to it.
    with database.transaction() as connection:
        mother_id = _seed_mother_project(connection)
        cursor = connection.execute(
            """
            INSERT INTO schedule_events(
                workspace_id, created_by, event_type, title,
                mother_project_id, time_mode, starts_at, timezone, status
            ) VALUES (1, 1, 'execution', 'Test event', ?,
                      'datetime', ?, 'Asia/Shanghai', ?)
            """,
            (
                mother_id,
                iso_z(datetime.now(UTC) + timedelta(hours=1)),
                status,
            ),
        )
        event_id = cursor.lastrowid
    return event_id


def _seed_mother_project(connection) -> int:
    cursor = connection.execute(
        """
        INSERT INTO mother_projects(workspace_id, created_by, name)
        VALUES (1, 1, 'Test mother')
        """
    )
    return cursor.lastrowid


def _seed_reminder(
    database: Database,
    event_id: int,
    *,
    remind_at: str,
    enabled: bool = True,
) -> int:
    with database.transaction() as connection:
        cursor = connection.execute(
            """
            INSERT INTO event_reminders(
                workspace_id, created_by, event_id, offset_kind,
                remind_at, channel, enabled
            ) VALUES (1, 1, ?, 'd1', ?, 'in_app', ?)
            """,
            (event_id, remind_at, 1 if enabled else 0),
        )
    return cursor.lastrowid


def _prepared_db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "data" / "studio.sqlite3")
    database.migrate()
    return database


def test_daily_backup_created_once_per_day(tmp_path: Path, settings) -> None:
    # Rebind settings paths to tmp_path
    from dataclasses import replace
    from studio.config import PathSettings

    paths = PathSettings(
        root=tmp_path,
        data_dir=tmp_path / "data",
        uploads_dir=tmp_path / "uploads",
        backups_dir=tmp_path / "backups",
        logs_dir=tmp_path / "logs",
    )
    local_settings = replace(settings, paths=paths)
    _prepared_db(tmp_path)

    result1 = run_tick(local_settings)
    result2 = run_tick(local_settings)
    assert result1["status"] == "ok"
    assert result2["status"] == "ok"
    assert result1["steps"]["daily_backup"]["created"] is True
    assert result2["steps"]["daily_backup"]["created"] is False

    database = Database(paths.data_dir / "studio.sqlite3")
    with database.connect() as connection:
        rows = connection.execute(
            "SELECT COUNT(*) FROM database_backups WHERE reason = 'daily'"
        ).fetchone()
    assert rows[0] == 1


def test_reminders_generated_and_idempotent(tmp_path: Path, settings) -> None:
    from dataclasses import replace
    from studio.config import PathSettings

    paths = PathSettings(
        root=tmp_path,
        data_dir=tmp_path / "data",
        uploads_dir=tmp_path / "uploads",
        backups_dir=tmp_path / "backups",
        logs_dir=tmp_path / "logs",
    )
    local_settings = replace(settings, paths=paths)
    database = _prepared_db(tmp_path)

    event_id = _seed_event(database)
    past = iso_z(datetime.now(UTC) - timedelta(minutes=5))
    _seed_reminder(database, event_id, remind_at=past)

    first = run_tick(local_settings)
    second = run_tick(local_settings)
    assert first["steps"]["reminders"]["generated"] == 1
    # Second run: reminder already marked generated_at -> no new candidates.
    assert second["steps"]["reminders"]["candidates"] == 0

    with database.connect() as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM notifications"
        ).fetchone()[0]
    assert count == 1


def test_reminder_skipped_when_event_not_planned(
    tmp_path: Path, settings
) -> None:
    from dataclasses import replace
    from studio.config import PathSettings

    paths = PathSettings(
        root=tmp_path,
        data_dir=tmp_path / "data",
        uploads_dir=tmp_path / "uploads",
        backups_dir=tmp_path / "backups",
        logs_dir=tmp_path / "logs",
    )
    local_settings = replace(settings, paths=paths)
    database = _prepared_db(tmp_path)

    event_id = _seed_event(database, status="done")
    past = iso_z(datetime.now(UTC) - timedelta(minutes=5))
    _seed_reminder(database, event_id, remind_at=past)

    result = run_tick(local_settings)
    assert result["steps"]["reminders"]["generated"] == 0
    with database.connect() as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM notifications"
        ).fetchone()[0]
    assert count == 0


def test_inbox_purge_only_expired(tmp_path: Path, settings) -> None:
    from dataclasses import replace
    from studio.config import PathSettings

    paths = PathSettings(
        root=tmp_path,
        data_dir=tmp_path / "data",
        uploads_dir=tmp_path / "uploads",
        backups_dir=tmp_path / "backups",
        logs_dir=tmp_path / "logs",
    )
    local_settings = replace(settings, paths=paths)
    database = _prepared_db(tmp_path)

    now = datetime.now(UTC)
    with database.transaction() as connection:
        connection.execute(
            """
            INSERT INTO inbox_items(
                workspace_id, created_by, title, status,
                discarded_at, purge_after
            ) VALUES (1, 1, 'expired', 'discarded', ?, ?)
            """,
            (
                iso_z(now - timedelta(days=8)),
                iso_z(now - timedelta(days=1)),
            ),
        )
        connection.execute(
            """
            INSERT INTO inbox_items(
                workspace_id, created_by, title, status,
                discarded_at, purge_after
            ) VALUES (1, 1, 'still active', 'discarded', ?, ?)
            """,
            (
                iso_z(now),
                iso_z(now + timedelta(days=7)),
            ),
        )
        connection.execute(
            """
            INSERT INTO inbox_items(
                workspace_id, created_by, title, status
            ) VALUES (1, 1, 'pending', 'pending')
            """
        )

    result = run_tick(local_settings)
    assert result["steps"]["inbox_purge"]["deleted"] == 1

    with database.connect() as connection:
        remaining = connection.execute(
            "SELECT title FROM inbox_items ORDER BY id"
        ).fetchall()
    assert [row["title"] for row in remaining] == ["still active", "pending"]


def test_security_retention_bounds_audit_tables(
    tmp_path: Path, settings
) -> None:
    from dataclasses import replace
    from studio.config import PathSettings

    paths = PathSettings(
        root=tmp_path,
        data_dir=tmp_path / "data",
        uploads_dir=tmp_path / "uploads",
        backups_dir=tmp_path / "backups",
        logs_dir=tmp_path / "logs",
    )
    local_settings = replace(settings, paths=paths)
    database = _prepared_db(tmp_path)
    now = datetime.now(UTC)

    with database.transaction() as connection:
        for token, expires_at, revoked_at in (
            ("expired", now - timedelta(days=1), None),
            ("revoked", now + timedelta(days=1), iso_z(now)),
            ("active", now + timedelta(days=1), None),
        ):
            connection.execute(
                """
                INSERT INTO auth_sessions(
                    token_hash, username, csrf_hash, created_at, expires_at,
                    last_seen_at, revoked_at, client_ip_hash, user_agent_hash
                ) VALUES (?, 'yoru', 'csrf', ?, ?, ?, ?, 'ip', 'ua')
                """,
                (
                    token,
                    iso_z(now - timedelta(days=2)),
                    iso_z(expires_at),
                    iso_z(now),
                    revoked_at,
                ),
            )
        connection.executemany(
            """
            INSERT INTO login_attempts(
                client_ip_hash, attempted_at, success
            ) VALUES ('ip', ?, 0)
            """,
            [
                (iso_z(now - timedelta(days=31)),),
                (iso_z(now - timedelta(days=29)),),
            ],
        )
        connection.executemany(
            """
            INSERT INTO security_events(
                event_type, client_ip_hash, details_json, created_at
            ) VALUES ('test', 'ip', '{}', ?)
            """,
            [
                (iso_z(now - timedelta(days=91)),),
                (iso_z(now - timedelta(days=89)),),
            ],
        )

    result = run_tick(local_settings)
    retention = result["steps"]["security_retention"]
    assert retention == {
        "status": "ok",
        "auth_sessions": 2,
        "login_attempts": 1,
        "security_events": 1,
    }

    with database.connect() as connection:
        sessions = connection.execute(
            "SELECT token_hash FROM auth_sessions"
        ).fetchall()
        attempts = connection.execute(
            "SELECT COUNT(*) FROM login_attempts"
        ).fetchone()[0]
        events = connection.execute(
            "SELECT COUNT(*) FROM security_events"
        ).fetchone()[0]
    assert [row["token_hash"] for row in sessions] == ["active"]
    assert attempts == 1
    assert events == 1


def test_schedule_tick_cli_exits_nonzero_on_partial(
    settings, monkeypatch
) -> None:
    monkeypatch.setattr(studio_cli, "load_settings", lambda _path: settings)
    monkeypatch.setattr(
        studio_cli,
        "run_tick",
        lambda _settings: {
            "status": "partial",
            "ran_at": "2026-08-09T00:00:00Z",
            "steps": {"reminders": {"status": "failed"}},
        },
    )

    with pytest.raises(SystemExit) as exc:
        studio_cli.main(["schedule-tick"])

    assert exc.value.code == 1
