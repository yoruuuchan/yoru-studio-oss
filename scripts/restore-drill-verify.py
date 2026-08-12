#!/usr/bin/env python3
"""Verify a migrated Studio database against restored upload originals.

This deliberately uses only the Python standard library so the root-owned
restore drill can bind it read-only into the already-built application image.
It never changes the database or uploads tree.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from pathlib import Path, PurePosixPath
from typing import Any


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_restored_snapshot(database: Path, uploads: Path) -> dict[str, Any]:
    database = database.resolve()
    uploads = uploads.resolve()
    errors: list[str] = []
    integrity = "not-run"
    foreign_key_violations: list[dict[str, Any]] = []
    live_count = 0
    verified_count = 0
    migrations: list[str] = []

    if not database.is_file():
        errors.append(f"restored database is missing: {database}")
    if not uploads.is_dir():
        errors.append(f"restored uploads directory is missing: {uploads}")

    if not errors:
        connection = sqlite3.connect(
            f"file:{database.as_posix()}?mode=ro", uri=True
        )
        connection.row_factory = sqlite3.Row
        try:
            integrity_rows = [
                str(row[0])
                for row in connection.execute("PRAGMA integrity_check").fetchall()
            ]
            integrity = (
                "ok" if integrity_rows == ["ok"] else "; ".join(integrity_rows)
            )
            if integrity != "ok":
                errors.append(f"PRAGMA integrity_check failed: {integrity}")

            foreign_key_violations = [
                dict(row)
                for row in connection.execute("PRAGMA foreign_key_check").fetchall()
            ]
            if foreign_key_violations:
                errors.append(
                    "PRAGMA foreign_key_check found "
                    f"{len(foreign_key_violations)} violation(s)"
                )

            tables = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            if "schema_migrations" not in tables:
                errors.append("schema_migrations table is missing after migration")
            else:
                migrations = [
                    str(row[0])
                    for row in connection.execute(
                        "SELECT version FROM schema_migrations ORDER BY version"
                    ).fetchall()
                ]
                if not migrations:
                    errors.append("no applied migrations were recorded")

            if "attachments" not in tables:
                errors.append("attachments table is missing after migration")
                rows: list[sqlite3.Row] = []
            else:
                rows = connection.execute(
                    """
                    SELECT id, storage_name, relative_path, sha256, byte_size
                    FROM attachments
                    WHERE kind = 'uploaded' AND deleted_at IS NULL
                    ORDER BY id
                    """
                ).fetchall()
        finally:
            connection.close()

        uploads_root = uploads.resolve()
        live_count = len(rows)
        for row in rows:
            attachment_id = int(row["id"])
            storage_name = str(row["storage_name"] or "")
            relative_path = str(row["relative_path"] or "")
            expected_sha = str(row["sha256"] or "").lower()
            expected_size = row["byte_size"]
            rel = PurePosixPath(relative_path)

            if (
                not relative_path
                or rel.is_absolute()
                or ".." in rel.parts
                or rel.parts[:1] != ("originals",)
                or rel.name != storage_name
            ):
                errors.append(
                    f"attachment {attachment_id} has unsafe or inconsistent "
                    f"original path: {relative_path!r}"
                )
                continue

            candidate = uploads_root.joinpath(*rel.parts)
            try:
                resolved = candidate.resolve(strict=True)
                resolved.relative_to(uploads_root)
            except (FileNotFoundError, RuntimeError, ValueError):
                errors.append(
                    f"attachment {attachment_id} original is missing or escapes "
                    f"the uploads root: {relative_path}"
                )
                continue
            if candidate.is_symlink() or not resolved.is_file():
                errors.append(
                    f"attachment {attachment_id} original is not a regular file: "
                    f"{relative_path}"
                )
                continue

            if expected_size is None:
                errors.append(
                    f"attachment {attachment_id} has no recorded byte_size"
                )
                continue
            try:
                recorded_size = int(expected_size)
            except (TypeError, ValueError):
                errors.append(
                    f"attachment {attachment_id} has invalid byte_size: "
                    f"{expected_size!r}"
                )
                continue
            if re.fullmatch(r"[0-9a-f]{64}", expected_sha) is None:
                errors.append(
                    f"attachment {attachment_id} has invalid sha256: "
                    f"{expected_sha or '<empty>'}"
                )
                continue
            actual_size = resolved.stat().st_size
            if actual_size != recorded_size:
                errors.append(
                    f"attachment {attachment_id} byte_size mismatch: "
                    f"database={recorded_size}, file={actual_size}"
                )
                continue
            actual_sha = _sha256(resolved)
            if actual_sha != expected_sha:
                errors.append(
                    f"attachment {attachment_id} sha256 mismatch: "
                    f"database={expected_sha or '<empty>'}, file={actual_sha}"
                )
                continue
            verified_count += 1

    return {
        "status": "success" if not errors else "failed",
        "database": str(database),
        "uploads": str(uploads),
        "integrity_check": integrity,
        "foreign_key_check": {
            "status": "ok" if not foreign_key_violations else "failed",
            "violations": foreign_key_violations,
        },
        "applied_migrations": migrations,
        "live_uploaded_attachments": live_count,
        "verified_originals": verified_count,
        "errors": errors,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Verify an isolated Studio DB+uploads restore"
    )
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--uploads", required=True, type=Path)
    return parser


def main() -> int:
    args = _parser().parse_args()
    try:
        result = verify_restored_snapshot(args.database, args.uploads)
    except (OSError, sqlite3.DatabaseError) as exc:
        result = {
            "status": "failed",
            "database": str(args.database),
            "uploads": str(args.uploads),
            "error_class": exc.__class__.__name__,
            "errors": [str(exc)],
        }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
