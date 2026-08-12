from __future__ import annotations

import json
import sqlite3
import uuid
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from studio import __version__

# Reuses backups.py's streaming 1MiB-chunk hasher rather than growing a
# second copy of the same loop.
from studio.backups import sha256_file
from studio.config import AppSettings
from studio.db import Database
from studio.timefmt import iso_z


EXPORT_SCHEMA_VERSION = 1

# Tables deliberately kept out of every export, each with the reason it is
# out. The manifest carries this map verbatim so the omission is visible in
# the artifact itself and not only in the spec that produced it.
EXCLUDED_TABLES: dict[str, str] = {
    "auth_sessions": "live session and CSRF token hashes",
    "login_attempts": "security telemetry, not her content",
    "security_events": "details_json may carry raw request data",
    "sqlite_sequence": "SQLite internal bookkeeping",
    "schema_migrations": "migration bookkeeping",
    "database_backups": "deployment paths, no content value",
    "migration_audits": "deployment paths, no content value",
}

# Exports are large and the production box has one small shared disk, so
# only the newest few survive. The number is deliberately the same as
# scheduler.DAILY_BACKUP_KEEP.
EXPORT_KEEP = 3

_EXPORT_GLOB = "studio-export-*.zip"


def export_dir(settings: AppSettings) -> Path:
    # ensure_runtime_directories() does not know about this subdirectory,
    # so create_export() is responsible for creating it.
    return settings.paths.backups_dir / "exports"


def list_exports(settings: AppSettings) -> list[Path]:
    """Existing export archives, newest first.

    Sorted by filename rather than by mtime: Windows only ticks mtime every
    few milliseconds, so two exports written back to back can share one and
    could not be ordered by it. The name's leading microsecond timestamp
    orders them instead. The random suffix behind that timestamp is what
    keeps two exports reading the same clock tick from colliding on one
    name; their relative order is then arbitrary, which is correct, because
    they are simultaneous.
    """
    directory = export_dir(settings)
    if not directory.is_dir():
        return []
    return sorted(
        directory.glob(_EXPORT_GLOB),
        key=lambda path: path.name,
        reverse=True,
    )


def latest_export(settings: AppSettings) -> Path | None:
    exports = list_exports(settings)
    return exports[0] if exports else None


def _dump(value: Any) -> str:
    # ensure_ascii=False keeps Chinese readable in the artifact; indent=2
    # matches cli.py's existing convention.
    return json.dumps(value, ensure_ascii=False, indent=2)


def _exported_table_names(connection: sqlite3.Connection) -> list[str]:
    # Read from the live schema instead of a hardcoded list, so a table
    # added by a later migration is exported automatically rather than
    # silently dropped out of her data.
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
    ).fetchall()
    return [
        row["name"] for row in rows if row["name"] not in EXCLUDED_TABLES
    ]


def create_export(
    database: Database, settings: AppSettings, *, reason: str = "manual"
) -> dict[str, Any]:
    """Write one zip holding every content table plus the live originals.

    This is a walk-away copy of her data, not a restorable backup:
    backups.py covers SQLite backups and nothing consumes the zip
    programmatically.
    """
    directory = export_dir(settings)
    directory.mkdir(parents=True, exist_ok=True)

    now = datetime.now(UTC)
    created_at = iso_z(now)
    # Microseconds order two exports made inside the same second; the random
    # suffix keeps two that complete inside one system-clock tick (~0.3ms on
    # Windows, so consecutive reads really do return one value) from landing
    # on the same name, where the second would silently replace the first.
    # Same <timestamp>-<8 hex> shape backups.py already uses.
    destination = directory / (
        f"studio-export-{now.strftime('%Y%m%dT%H%M%S%fZ')}"
        f"-{uuid.uuid4().hex[:8]}.zip"
    )
    temporary = destination.with_suffix(".zip.tmp")

    with database.connect() as connection:
        data = {
            table: [
                dict(row)
                for row in connection.execute(f'SELECT * FROM "{table}"')
            ]
            for table in _exported_table_names(connection)
        }
        # Only live uploaded originals: thumbs are regenerated, recycled
        # files are pending deletions, tmp is in-flight garbage.
        uploaded = connection.execute(
            """
            SELECT id, storage_name
            FROM attachments
            WHERE kind = 'uploaded' AND deleted_at IS NULL
            ORDER BY id
            """
        ).fetchall()

    missing_files: list[dict[str, Any]] = []
    file_count = 0
    file_bytes = 0
    # Build under <name>.tmp and rename into place: the HTTP route serves
    # whichever export is newest, so a half-written zip must never appear
    # under the real name.
    with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
        for row in uploaded:
            storage_name = row["storage_name"]
            source = settings.paths.uploads_originals_dir / storage_name
            if not source.is_file():
                # A partial export that names what is missing beats no
                # export at all.
                missing_files.append(
                    {
                        "attachment_id": row["id"],
                        "storage_name": storage_name,
                    }
                )
                continue
            archive.write(source, f"uploads/originals/{storage_name}")
            file_count += 1
            file_bytes += source.stat().st_size
        archive.writestr("data.json", _dump(data))
        counts = {table: len(rows) for table, rows in data.items()}
        manifest = {
            "schema_version": EXPORT_SCHEMA_VERSION,
            "exported_at": created_at,
            "studio_version": __version__,
            "reason": reason,
            "tables": counts,
            "excluded_tables": EXCLUDED_TABLES,
            "file_count": file_count,
            "file_bytes": file_bytes,
            "missing_files": missing_files,
        }
        archive.writestr("manifest.json", _dump(manifest))
    temporary.replace(destination)

    pruned: list[str] = []
    for stale in list_exports(settings)[EXPORT_KEEP:]:
        stale.unlink(missing_ok=True)
        pruned.append(stale.name)

    return {
        "status": "success",
        "path": str(destination),
        "bytes": destination.stat().st_size,
        "sha256": sha256_file(destination),
        "created_at": created_at,
        "reason": reason,
        "tables": counts,
        "excluded_tables": EXCLUDED_TABLES,
        "file_count": file_count,
        "file_bytes": file_bytes,
        "missing_files": missing_files,
        "pruned": pruned,
    }
