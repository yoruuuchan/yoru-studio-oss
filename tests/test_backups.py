from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

import studio.cli as studio_cli
from studio.backups import DatabaseBackupManager
from studio.db import Database


def _insert_project(database: Database, title: str) -> None:
    with database.transaction() as connection:
        connection.execute(
            """
            INSERT INTO mother_projects(
                workspace_id, created_by, name, lifecycle, revision,
                created_at, updated_at
            ) VALUES (1, 1, ?, 'active', 1,
                      '2026-08-09T00:00:00Z', '2026-08-09T00:00:00Z')
            """,
            (title,),
        )


def _project_titles(database: Database) -> list[str]:
    with database.connect() as connection:
        rows = connection.execute(
            "SELECT name FROM mother_projects ORDER BY id"
        ).fetchall()
    return [str(row["name"]) for row in rows]


def _old_schema_database(path: Path) -> Database:
    database = Database(path)
    migration = (
        Path(__file__).parents[1]
        / "src"
        / "studio"
        / "migrations"
        / "0001_initial.sql"
    )
    with database.connect() as connection:
        connection.execute(
            """
            CREATE TABLE schema_migrations (
                version TEXT PRIMARY KEY,
                applied_at TEXT NOT NULL,
                file_sha256 TEXT
            )
            """
        )
        connection.executescript(migration.read_text(encoding="utf-8"))
        connection.execute(
            """
            INSERT INTO schema_migrations(version, applied_at, file_sha256)
            VALUES ('0001_initial', '2026-08-01T00:00:00Z', NULL)
            """
        )
        connection.commit()
    return database


def test_restore_into_fresh_database_then_migrate(tmp_path: Path) -> None:
    source = Database(tmp_path / "source.sqlite3")
    source.migrate()
    _insert_project(source, "restored project")
    source_manager = DatabaseBackupManager(source, tmp_path / "source-backups")
    artifact = source_manager.create(reason="test")

    target = Database(tmp_path / "fresh" / "studio.sqlite3")
    target_manager = DatabaseBackupManager(target, tmp_path / "target-backups")
    result = target_manager.restore(
        artifact.path,
        confirmed_database_path=target.path,
    )

    applied = target.migrate()

    assert result["pre_restore_backup"] is None
    assert applied == []
    assert target.integrity_check() == "ok"
    assert target.foreign_key_check() == []
    assert _project_titles(target) == ["restored project"]


def test_restore_existing_database_keeps_pre_restore_artifact(
    tmp_path: Path,
) -> None:
    source = Database(tmp_path / "source.sqlite3")
    source.migrate()
    _insert_project(source, "wanted")
    artifact = DatabaseBackupManager(
        source, tmp_path / "source-backups"
    ).create(reason="test")

    target = Database(tmp_path / "target.sqlite3")
    target.migrate()
    _insert_project(target, "before restore")
    manager = DatabaseBackupManager(target, tmp_path / "target-backups")

    result = manager.restore(
        artifact.path,
        confirmed_database_path=target.path,
    )

    pre_restore = Path(str(result["pre_restore_backup"]))
    assert pre_restore.is_file()
    assert manager.verify(pre_restore)["integrity_check"] == "ok"
    assert _project_titles(target) == ["wanted"]


def test_restore_rejects_live_database_as_its_own_source(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "studio.sqlite3")
    database.migrate()
    _insert_project(database, "must survive")
    manager = DatabaseBackupManager(database, tmp_path / "backups")

    with pytest.raises(ValueError, match="must not be the target"):
        manager.restore(
            database.path,
            confirmed_database_path=database.path,
        )

    assert _project_titles(database) == ["must survive"]
    assert list((tmp_path / "backups").glob("*.sqlite3")) == []


def test_restore_rejects_hard_link_alias_of_live_database(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "studio.sqlite3")
    database.migrate()
    _insert_project(database, "must survive alias")
    alias = tmp_path / "alias.sqlite3"
    os.link(database.path, alias)
    manager = DatabaseBackupManager(database, tmp_path / "backups")

    with pytest.raises(ValueError, match="must not be the target"):
        manager.restore(alias, confirmed_database_path=database.path)

    assert _project_titles(database) == ["must survive alias"]


def test_cli_restore_reports_post_migration_checks(
    tmp_path: Path, monkeypatch
) -> None:
    source = _old_schema_database(tmp_path / "source.sqlite3")
    _insert_project(source, "restored through cli")
    artifact = DatabaseBackupManager(
        source, tmp_path / "source-backups"
    ).create(reason="test")

    data_dir = tmp_path / "runtime" / "data"
    target = Database(data_dir / "studio.sqlite3")
    target.migrate()
    _insert_project(target, "replace me")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("STUDIO_DATA_DIR", str(data_dir))
    monkeypatch.setenv(
        "STUDIO_UPLOADS_DIR", str(tmp_path / "runtime" / "uploads")
    )
    monkeypatch.setenv(
        "STUDIO_BACKUPS_DIR", str(tmp_path / "runtime" / "backups")
    )
    monkeypatch.setenv("STUDIO_LOGS_DIR", str(tmp_path / "runtime" / "logs"))
    monkeypatch.setenv("STUDIO_MODE", "local")

    printed: list[dict[str, object]] = []
    monkeypatch.setattr(
        studio_cli,
        "_print_json",
        lambda value, **_kwargs: printed.append(value),
    )

    studio_cli.main(
        [
            "db-restore",
            str(artifact.path),
            "--confirm-database",
            str(target.path),
        ]
    )

    result = printed[-1]
    assert result["status"] == "success"
    assert result["integrity_check"] == "ok"
    assert result["foreign_key_check"] == "ok"
    assert result["applied_migrations"] == [
        "0002_conflict_cas",
        "0003_mcp_idempotency_ledger",
        "0004_oauth_tables",
    ]
    assert _project_titles(target) == ["restored through cli"]
    with target.connect() as connection:
        attachment_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(attachments)"
            ).fetchall()
        }
    assert "revision" in attachment_columns


def test_cli_restore_reports_invalid_sqlite_as_stable_json(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    data_dir = tmp_path / "runtime" / "data"
    invalid = tmp_path / "invalid.sqlite3"
    invalid.write_bytes(b"not a sqlite database")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("STUDIO_DATA_DIR", str(data_dir))
    monkeypatch.setenv("STUDIO_UPLOADS_DIR", str(tmp_path / "runtime" / "uploads"))
    monkeypatch.setenv("STUDIO_BACKUPS_DIR", str(tmp_path / "runtime" / "backups"))
    monkeypatch.setenv("STUDIO_LOGS_DIR", str(tmp_path / "runtime" / "logs"))
    monkeypatch.setenv("STUDIO_MODE", "local")

    with pytest.raises(SystemExit) as exc_info:
        studio_cli.main(
            [
                "db-restore",
                str(invalid),
                "--confirm-database",
                str(data_dir / "studio.sqlite3"),
            ]
        )

    assert exc_info.value.code == 1
    payload = json.loads(capsys.readouterr().err)
    assert payload["status"] == "failed"
    assert payload["error_class"] in {
        sqlite3.DatabaseError.__name__,
        sqlite3.Error.__name__,
    }
