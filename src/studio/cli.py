from __future__ import annotations

import argparse
import getpass
import json
import sqlite3
import sys
from pathlib import Path

import uvicorn

from studio import __version__
from studio.auth import hash_password
from studio.backups import DatabaseBackupManager
from studio.config import ConfigError, ensure_runtime_directories, load_settings
from studio.db import Database
from studio.exporting import create_export
from studio.scheduler import run_tick


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="studio", description="Yoru Studio local CLI"
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument(
        "--config",
        default=None,
        help="Path to TOML config (default: STUDIO_CONFIG env or none)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init-db", help="Initialize or migrate SQLite")
    commands.add_parser("serve", help="Start the local FastAPI server")
    backup = commands.add_parser(
        "db-backup", help="Create and verify an online SQLite backup"
    )
    backup.add_argument("--reason", default="manual")
    restore = commands.add_parser(
        "db-restore", help="Restore the database from a verified backup"
    )
    restore.add_argument("backup_path", type=Path)
    restore.add_argument(
        "--confirm-database",
        type=Path,
        required=True,
        help="Must exactly match the target database path (safety latch)",
    )
    export = commands.add_parser(
        "export", help="Write a full JSON + uploads export archive"
    )
    export.add_argument("--reason", default="manual")
    commands.add_parser(
        "schedule-tick",
        help="Run the three periodic maintenance jobs once",
    )
    commands.add_parser(
        "hash-password",
        help="Interactively hash a password for STUDIO_AUTH_PASSWORD_HASH",
    )
    return parser


def _print_json(value: object, *, stream=sys.stdout) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2), file=stream)


def main(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    try:
        if args.command == "hash-password":
            password = getpass.getpass("Password: ")
            confirmation = getpass.getpass("Confirm password: ")
            if password != confirmation:
                raise ValueError("Password confirmation does not match")
            _print_json(
                {
                    "status": "success",
                    "password_hash": hash_password(password),
                }
            )
            return

        settings = load_settings(args.config)
        ensure_runtime_directories(settings)

        if args.command == "init-db":
            database = Database(settings.paths.database_path)
            applied = database.migrate()
            _print_json(
                {
                    "status": "success",
                    "database": str(settings.paths.database_path),
                    "applied": applied,
                    "stats": database.last_migration_stats,
                }
            )
            return

        if args.command == "db-backup":
            database = Database(settings.paths.database_path)
            database.migrate()
            manager = DatabaseBackupManager(
                database, settings.paths.backups_dir / "database"
            )
            _print_json(manager.create(reason=args.reason).as_dict())
            return

        if args.command == "db-restore":
            database = Database(settings.paths.database_path)
            manager = DatabaseBackupManager(
                database, settings.paths.backups_dir / "database"
            )
            result = manager.restore(
                args.backup_path,
                confirmed_database_path=args.confirm_database,
            )
            # Restore first, then migrate the restored database.  Migrating the
            # old target before overwriting it leaves an old-schema backup in
            # place while still reporting a superficially healthy restore.
            applied = database.migrate()
            integrity = database.integrity_check()
            foreign_key_errors = database.foreign_key_check()
            if integrity != "ok":
                raise RuntimeError(
                    f"post-migration restore integrity_check failed: {integrity}"
                )
            if foreign_key_errors:
                raise RuntimeError(
                    "post-migration restore foreign_key_check failed: "
                    + json.dumps(foreign_key_errors, ensure_ascii=False)
                )
            result.update(
                {
                    "applied_migrations": applied,
                    "migration_stats": database.last_migration_stats,
                    "integrity_check": integrity,
                    "foreign_key_check": "ok",
                }
            )
            _print_json(result)
            return

        if args.command == "export":
            database = Database(settings.paths.database_path)
            database.migrate()
            _print_json(create_export(database, settings, reason=args.reason))
            return

        if args.command == "schedule-tick":
            # migrate ensures the tables the tick reads exist even if init-db
            # was skipped.
            database = Database(settings.paths.database_path)
            database.migrate()
            result = run_tick(settings)
            _print_json(result)
            if result["status"] != "ok":
                raise SystemExit(1)
            return

        if args.command == "serve":
            from studio.web import create_app

            uvicorn.run(
                create_app(settings),
                host=settings.server.bind_host,
                port=settings.server.bind_port,
                log_level="info",
            )
            return

        raise AssertionError(f"Unhandled command: {args.command}")
    except (
        ConfigError,
        OSError,
        ValueError,
        RuntimeError,
        sqlite3.Error,
    ) as exc:
        _print_json(
            {
                "status": "failed",
                "error_class": exc.__class__.__name__,
                "error": str(exc),
            },
            stream=sys.stderr,
        )
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
