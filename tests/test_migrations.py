from __future__ import annotations

from pathlib import Path

from studio.db import Database


CORE_TABLES = {
    "users",
    "workspaces",
    "inbox_items",
    "mother_projects",
    "sub_projects",
    "checklist_items",
    "platform_versions",
    "schedule_events",
    "event_platform_versions",
    "event_execution_records",
    "event_reminders",
    "notifications",
    "execution_records",
    "storyboard_shots",
    "assets",
    "asset_links",
    "review_records",
    "attachments",
    "activity_log",
    "auth_sessions",
    "login_attempts",
    "security_events",
    "database_backups",
    "migration_audits",
    "mcp_idempotency_ledger",
    "oauth_clients",
    "oauth_authorization_codes",
    "oauth_access_tokens",
    "oauth_refresh_tokens",
}


def _tables(database: Database) -> set[str]:
    with database.connect() as connection:
        rows = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    return {row["name"] for row in rows}


def test_fresh_migrate_applies_all(tmp_path: Path) -> None:
    database = Database(tmp_path / "studio.sqlite3")
    applied = database.migrate()
    assert applied == [
        "0001_initial",
        "0002_conflict_cas",
        "0003_mcp_idempotency_ledger",
        "0004_oauth_tables",
    ]

    tables = _tables(database)
    missing = CORE_TABLES - tables
    assert not missing, f"missing tables: {missing}"
    assert len(CORE_TABLES) == 29
    assert "schema_migrations" in tables


def test_migrate_is_idempotent(tmp_path: Path) -> None:
    database = Database(tmp_path / "studio.sqlite3")
    first = database.migrate()
    second = database.migrate()
    assert first == [
        "0001_initial",
        "0002_conflict_cas",
        "0003_mcp_idempotency_ledger",
        "0004_oauth_tables",
    ]
    assert second == []


def test_schema_migrations_records_file_sha256(tmp_path: Path) -> None:
    database = Database(tmp_path / "studio.sqlite3")
    database.migrate()
    with database.connect() as connection:
        row = connection.execute(
            "SELECT version, file_sha256 FROM schema_migrations "
            "WHERE version = '0001_initial'"
        ).fetchone()
    assert row is not None
    assert row["file_sha256"] and len(row["file_sha256"]) == 64


def test_conflict_cas_columns_are_added(tmp_path: Path) -> None:
    database = Database(tmp_path / "studio.sqlite3")
    database.migrate()
    with database.connect() as connection:
        checklist = {
            row["name"] for row in connection.execute("PRAGMA table_info(checklist_items)")
        }
        attachments = {
            row["name"] for row in connection.execute("PRAGMA table_info(attachments)")
        }
    assert "revision" in checklist
    assert "revision" in attachments


def test_migration_audit_row_recorded(tmp_path: Path) -> None:
    database = Database(tmp_path / "studio.sqlite3")
    database.migrate()
    with database.connect() as connection:
        row = connection.execute(
            "SELECT version, file_sha256, integrity_result FROM migration_audits"
        ).fetchone()
    assert row is not None
    assert row["version"] == "0001_initial"
    assert row["file_sha256"] and len(row["file_sha256"]) == 64
    assert row["integrity_result"] == "ok"


def test_pragma_synchronous_normal(tmp_path: Path) -> None:
    database = Database(tmp_path / "studio.sqlite3")
    database.migrate()
    with database.connect() as connection:
        # synchronous = NORMAL == 1
        value = connection.execute("PRAGMA synchronous").fetchone()[0]
    assert value == 1
