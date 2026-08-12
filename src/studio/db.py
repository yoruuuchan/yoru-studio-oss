from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from studio.timefmt import utc_now_iso
from typing import Iterator


class Database:
    def __init__(self, path: Path):
        self.path = path
        self.last_migration_backup: Path | None = None
        self.last_migration_stats: dict[str, object] = {}

    def connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        connection.execute("PRAGMA journal_mode = WAL")
        # Assessment 5.1 baseline: durable but crash-safe against fsync loss.
        connection.execute("PRAGMA synchronous = NORMAL")
        return connection

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _sql_statements(script: str) -> Iterator[str]:
        buffer = ""
        for line in script.splitlines(keepends=True):
            buffer += line
            if sqlite3.complete_statement(buffer):
                statement = buffer.strip()
                buffer = ""
                if statement:
                    yield statement
        if buffer.strip():
            raise sqlite3.OperationalError("incomplete migration statement")

    @staticmethod
    def _database_stats(connection: sqlite3.Connection) -> dict[str, int]:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        wanted = (
            "inbox_items",
            "mother_projects",
            "sub_projects",
            "checklist_items",
            "platform_versions",
            "schedule_events",
            "event_reminders",
            "notifications",
            "execution_records",
            "storyboard_shots",
            "assets",
            "asset_links",
            "review_records",
            "attachments",
            "activity_log",
        )
        return {
            table: int(
                connection.execute(
                    f'SELECT COUNT(*) FROM "{table}"'
                ).fetchone()[0]
            )
            for table in wanted
            if table in tables
        }

    def _backup_path(self) -> Path:
        root = (
            self.path.parent.parent
            if self.path.parent.name.casefold() == "data"
            else self.path.parent
        )
        backup_dir = root / "backups" / "database"
        backup_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        suffix = uuid.uuid4().hex[:8]
        return (
            backup_dir
            / f"{self.path.stem}-{timestamp}-{suffix}-pre-migration.sqlite3"
        )

    def _online_backup(self) -> Path:
        destination_path = self._backup_path()
        source = self.connect()
        try:
            destination = sqlite3.connect(destination_path)
            try:
                source.backup(destination)
            finally:
                destination.close()
        finally:
            source.close()
        check = sqlite3.connect(destination_path)
        try:
            result = str(check.execute("PRAGMA integrity_check").fetchone()[0])
        finally:
            check.close()
        if result != "ok":
            raise sqlite3.DatabaseError(
                f"migration backup integrity_check failed: {result}"
            )
        self.last_migration_backup = destination_path
        return destination_path

    def migrate(self) -> list[str]:
        migration_dir = Path(__file__).with_name("migrations")
        database_existed = self.path.exists() and self.path.stat().st_size > 0
        with self.connect() as connection:
            # file_sha256 stored per Assessment 5.1: migration files are
            # code-signed by content hash so re-applied on a fresh clone match.
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version TEXT PRIMARY KEY,
                    applied_at TEXT NOT NULL,
                    file_sha256 TEXT
                )
                """
            )
            applied = {
                row["version"]
                for row in connection.execute(
                    "SELECT version FROM schema_migrations"
                ).fetchall()
            }
            connection.commit()
            before_stats = self._database_stats(connection)
        initial_stats = dict(before_stats)

        pending = [
            path
            for path in sorted(migration_dir.glob("*.sql"))
            if path.stem not in applied
        ]
        if not pending:
            self.last_migration_stats = {
                "applied": [],
                "backup_path": None,
                "before": before_stats,
                "after": before_stats,
                "integrity_check": self.integrity_check(),
            }
            return []

        backup_path: Path | None = None
        backup_sha256: str | None = None
        if database_existed and applied:
            backup_path = self._online_backup()
            backup_sha256 = hashlib.sha256(
                backup_path.read_bytes()
            ).hexdigest()

        applied_now: list[str] = []
        for path in pending:
            version = path.stem
            started_at = utc_now_iso()
            script = path.read_text(encoding="utf-8")
            file_sha256 = hashlib.sha256(script.encode("utf-8")).hexdigest()
            connection = self.connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                for statement in self._sql_statements(script):
                    connection.execute(statement)
                connection.execute(
                    """
                    INSERT INTO schema_migrations(version, applied_at, file_sha256)
                    VALUES (?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), ?)
                    """,
                    (version, file_sha256),
                )
                after_version = self._database_stats(connection)
                integrity = str(
                    connection.execute("PRAGMA integrity_check").fetchone()[0]
                )
                if integrity != "ok":
                    raise sqlite3.DatabaseError(
                        f"{version} integrity_check failed: {integrity}"
                    )
                # migration_audits is created by 0001; the first migration in a
                # fresh database can only write its audit row after the script
                # completes and the table exists.
                migration_audits_exists = connection.execute(
                    """
                    SELECT 1
                    FROM sqlite_master
                    WHERE type = 'table' AND name = 'migration_audits'
                    """
                ).fetchone()
                if migration_audits_exists:
                    connection.execute(
                        """
                        INSERT INTO migration_audits(
                            version, file_sha256, backup_path,
                            started_at, completed_at,
                            before_json, after_json, integrity_result
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            version,
                            file_sha256,
                            str(backup_path) if backup_path else None,
                            started_at,
                            utc_now_iso(),
                            json.dumps(before_stats, sort_keys=True),
                            json.dumps(after_version, sort_keys=True),
                            integrity,
                        ),
                    )
                connection.commit()
                applied_now.append(version)
                before_stats = after_version
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

        final_integrity = self.integrity_check()
        self.last_migration_stats = {
            "applied": applied_now,
            "backup_path": str(backup_path) if backup_path else None,
            "backup_sha256": backup_sha256,
            "before": initial_stats,
            "after": before_stats,
            "integrity_check": final_integrity,
        }
        return applied_now

    def integrity_check(self) -> str:
        with self.connect() as connection:
            row = connection.execute("PRAGMA integrity_check").fetchone()
        return str(row[0])

    def foreign_key_check(self) -> list[dict[str, object]]:
        with self.connect() as connection:
            rows = connection.execute("PRAGMA foreign_key_check").fetchall()
        return [dict(row) for row in rows]
