from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from studio.db import Database
from studio.timefmt import utc_now_iso


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _utc_now_iso() -> str:
    return utc_now_iso()


@dataclass(frozen=True, slots=True)
class BackupResult:
    backup_id: str
    path: Path
    sha256: str
    byte_size: int
    integrity_result: str
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": "success",
            "backup_id": self.backup_id,
            "path": str(self.path),
            "sha256": self.sha256,
            "byte_size": self.byte_size,
            "integrity_check": self.integrity_result,
            "reason": self.reason,
        }


class DatabaseBackupManager:
    def __init__(self, database: Database, backup_root: Path) -> None:
        self.database = database
        self.backup_root = backup_root.resolve()

    def create(self, *, reason: str) -> BackupResult:
        # Caller is responsible for having run database.migrate() beforehand:
        # taking a backup of an un-migrated file would freeze empty schema.
        self.backup_root.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        backup_id = f"backup_{uuid.uuid4().hex}"
        destination = (
            self.backup_root
            / f"studio-{timestamp}-{backup_id[-8:]}.sqlite3"
        )
        temporary = destination.with_suffix(".sqlite3.tmp")
        with self.database.connect() as source:
            target = sqlite3.connect(temporary)
            try:
                source.backup(target)
            finally:
                target.close()
        check = sqlite3.connect(temporary)
        try:
            integrity = str(
                check.execute("PRAGMA integrity_check").fetchone()[0]
            )
        finally:
            check.close()
        if integrity != "ok":
            temporary.unlink(missing_ok=True)
            raise sqlite3.DatabaseError(
                f"Backup integrity_check failed: {integrity}"
            )
        temporary.replace(destination)
        digest = sha256_file(destination)
        byte_size = destination.stat().st_size
        created_at = _utc_now_iso()
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO database_backups(
                    id, backup_path, created_at, database_path,
                    sha256, byte_size, integrity_result, reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    backup_id,
                    str(destination),
                    created_at,
                    str(self.database.path),
                    digest,
                    byte_size,
                    integrity,
                    reason,
                ),
            )
        return BackupResult(
            backup_id=backup_id,
            path=destination,
            sha256=digest,
            byte_size=byte_size,
            integrity_result=integrity,
            reason=reason,
        )

    def verify(self, path: Path) -> dict[str, Any]:
        selected = path.resolve()
        if not selected.is_file():
            raise FileNotFoundError(selected)
        connection = sqlite3.connect(selected)
        try:
            integrity = str(
                connection.execute("PRAGMA integrity_check").fetchone()[0]
            )
        finally:
            connection.close()
        return {
            "status": "success" if integrity == "ok" else "failed",
            "path": str(selected),
            "sha256": sha256_file(selected),
            "byte_size": selected.stat().st_size,
            "integrity_check": integrity,
        }

    def restore(
        self,
        path: Path,
        *,
        confirmed_database_path: Path,
    ) -> dict[str, Any]:
        target_path = self.database.path.resolve()
        if confirmed_database_path.resolve() != target_path:
            raise ValueError(
                "Restore confirmation must exactly match the target database path"
            )
        source_path = path.resolve()
        same_file = source_path == target_path
        if source_path.is_file() and target_path.is_file():
            same_file = same_file or source_path.samefile(target_path)
        if same_file:
            raise ValueError(
                "Restore source must not be the target database itself"
            )
        verification = self.verify(source_path)
        if verification["integrity_check"] != "ok":
            raise sqlite3.DatabaseError("Refusing to restore invalid backup")
        target_had_data = target_path.is_file() and target_path.stat().st_size > 0
        pre_restore = (
            self.create(reason="pre_restore") if target_had_data else None
        )
        target_path.parent.mkdir(parents=True, exist_ok=True)
        source = sqlite3.connect(source_path)
        target = sqlite3.connect(target_path)
        try:
            source.backup(target)
        finally:
            target.close()
            source.close()
        integrity = self.database.integrity_check()
        if integrity != "ok":
            raise sqlite3.DatabaseError(
                f"Restored database integrity_check failed: {integrity}"
            )
        return {
            "status": "success",
            "restored_from": str(source_path),
            "target_database": str(target_path),
            "pre_restore_backup": (
                str(pre_restore.path) if pre_restore is not None else None
            ),
            "integrity_check": integrity,
        }


# ---------------------------------------------------------------------------
# Backup status aggregation (7.2b-2 read-only panel). Two sources: the
# database_backups registry above, and the restic capacity file the host's
# backup-capacity-linux.sh script maintains. Both readers degrade to
# status="unknown" plus a machine reason instead of raising: the panel's one
# job is honesty, and "cannot tell" said plainly beats a 500 or a fake green.
# Reason strings are stable codes the frontend maps to Chinese; `detail`
# carries the English specifics for whoever is debugging.
# ---------------------------------------------------------------------------

CAPACITY_STATUS_FILENAME = "capacity.json"
# Must match the `schema: 1` the shell script writes; anything else means the
# contract changed under us and guessing at fields would be lying.
CAPACITY_SCHEMA_VERSION = 1
_CAPACITY_LEVELS = frozenset({"ok", "notice", "warning", "critical"})


def latest_database_backup(database: Database) -> dict[str, Any]:
    with database.connect() as connection:
        row = connection.execute(
            """
            SELECT id, created_at, byte_size, integrity_result, reason
            FROM database_backups
            ORDER BY created_at DESC
            LIMIT 1
            """
        ).fetchone()
    if row is None:
        return {
            "status": "unknown",
            "reason": "no_rows",
            "detail": "database_backups table has no rows yet",
            "created_at": None,
            "integrity_check": None,
            "byte_size": None,
            "backup_reason": None,
        }
    # Rows only exist for backups that passed PRAGMA integrity_check, so
    # "failed" is unreachable today — mapped anyway so a future writer that
    # records failures shows up red, not green.
    return {
        "status": "ok" if row["integrity_result"] == "ok" else "failed",
        "reason": None,
        "detail": None,
        "created_at": row["created_at"],
        "integrity_check": row["integrity_result"],
        "byte_size": row["byte_size"],
        "backup_reason": row["reason"],
    }


def _capacity_unknown(reason: str, detail: str) -> dict[str, Any]:
    return {
        "status": "unknown",
        "reason": reason,
        "detail": detail,
        "checked_at": None,
        "used_percent": None,
        "level": None,
        "thresholds": None,
    }


def read_capacity_status(state_dir: Path | None) -> dict[str, Any]:
    if state_dir is None:
        return _capacity_unknown(
            "not_configured",
            "STUDIO_BACKUP_STATE_DIR is not set (normal outside production)",
        )
    path = state_dir / CAPACITY_STATUS_FILENAME
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _capacity_unknown("file_missing", f"{path} does not exist")
    except OSError as exc:
        return _capacity_unknown("unreadable", f"{path}: {exc}")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return _capacity_unknown("invalid_json", f"{path}: {exc}")
    if not isinstance(data, dict):
        return _capacity_unknown(
            "invalid_json", f"{path}: top level is not an object"
        )
    if data.get("schema") != CAPACITY_SCHEMA_VERSION:
        return _capacity_unknown(
            "unrecognized_schema",
            f"schema is {data.get('schema')!r}, expected {CAPACITY_SCHEMA_VERSION}",
        )
    checked_at = data.get("checked_at")
    used_percent = data.get("used_percent")
    level = data.get("level")
    thresholds = data.get("thresholds")
    if (
        not isinstance(checked_at, str)
        or not isinstance(used_percent, int)
        or isinstance(used_percent, bool)
        or level not in _CAPACITY_LEVELS
        or not isinstance(thresholds, dict)
    ):
        return _capacity_unknown(
            "unrecognized_schema",
            f"{path}: required fields missing or of unexpected type",
        )
    return {
        "status": "ok",
        "reason": None,
        "detail": None,
        "checked_at": checked_at,
        "used_percent": used_percent,
        "level": level,
        "thresholds": thresholds,
    }
