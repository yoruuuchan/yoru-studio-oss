from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from studio.attachments import (
    generate_missing_thumbnails,
    purge_expired_attachments,
)
from studio.backups import DatabaseBackupManager
from studio.config import AppSettings
from studio.db import Database
from studio.timefmt import iso_z, utc_now_iso


DAILY_BACKUP_KEEP = 3
LOGIN_ATTEMPT_RETENTION_DAYS = 30
SECURITY_EVENT_RETENTION_DAYS = 90


def _utc_now_iso() -> str:
    return utc_now_iso()


def _today_prefix() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _run_daily_backup(database: Database, backup_root) -> dict[str, Any]:
    today_prefix = _today_prefix()
    with database.connect() as connection:
        existing = connection.execute(
            """
            SELECT id, backup_path
            FROM database_backups
            WHERE reason = 'daily' AND substr(created_at, 1, 10) = ?
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (today_prefix,),
        ).fetchone()
    if existing is not None:
        created = False
        result = {
            "status": "ok",
            "created": False,
            "backup_id": existing["id"],
            "backup_path": existing["backup_path"],
        }
    else:
        manager = DatabaseBackupManager(database, backup_root)
        backup = manager.create(reason="daily")
        created = True
        result = {
            "status": "ok",
            "created": True,
            "backup_id": backup.backup_id,
            "backup_path": str(backup.path),
        }

    # Retention: keep newest DAILY_BACKUP_KEEP files, delete older ones.
    with database.transaction() as connection:
        rows = connection.execute(
            """
            SELECT id, backup_path
            FROM database_backups
            WHERE reason = 'daily'
            ORDER BY created_at DESC
            """
        ).fetchall()
        to_delete = list(rows)[DAILY_BACKUP_KEEP:]
        removed: list[str] = []
        for row in to_delete:
            path = row["backup_path"]
            try:
                from pathlib import Path as _P

                _P(path).unlink(missing_ok=True)
            except OSError:
                pass
            connection.execute(
                "DELETE FROM database_backups WHERE id = ?", (row["id"],)
            )
            removed.append(row["id"])
    result["pruned"] = removed
    return result


def _run_reminder_generation(database: Database) -> dict[str, Any]:
    now = _utc_now_iso()
    generated = 0
    skipped = 0
    failures: list[dict[str, Any]] = []
    with database.transaction() as connection:
        due = connection.execute(
            """
            SELECT r.id AS reminder_id,
                   r.workspace_id,
                   r.event_id,
                   r.offset_kind,
                   r.remind_at,
                   e.title AS event_title,
                   e.time_mode,
                   e.starts_at,
                   e.local_date,
                   e.timezone,
                   e.status AS event_status
            FROM event_reminders r
            JOIN schedule_events e ON e.id = r.event_id
            WHERE r.enabled = 1
              AND r.generated_at IS NULL
              AND r.remind_at <= ?
              AND e.status = 'planned'
            """,
            (now,),
        ).fetchall()
        for row in due:
            try:
                event_time_desc = _describe_event_time(row)
                body = (
                    f"Reminder [{row['offset_kind']}] for event at "
                    f"{event_time_desc}"
                )
                cursor = connection.execute(
                    """
                    INSERT OR IGNORE INTO notifications(
                        workspace_id, event_reminder_id, event_id,
                        title, body, scheduled_for
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row["workspace_id"],
                        row["reminder_id"],
                        row["event_id"],
                        row["event_title"],
                        body,
                        row["remind_at"],
                    ),
                )
                if cursor.rowcount:
                    generated += 1
                else:
                    skipped += 1
                connection.execute(
                    """
                    UPDATE event_reminders
                    SET generated_at = ?, failure_reason = NULL
                    WHERE id = ?
                    """,
                    (now, row["reminder_id"]),
                )
            except Exception as exc:
                failures.append(
                    {
                        "reminder_id": row["reminder_id"],
                        "error": f"{exc.__class__.__name__}: {exc}"[:500],
                    }
                )
                connection.execute(
                    """
                    UPDATE event_reminders
                    SET failure_reason = ?
                    WHERE id = ?
                    """,
                    (
                        f"{exc.__class__.__name__}: {exc}"[:500],
                        row["reminder_id"],
                    ),
                )
    return {
        "status": "ok",
        "candidates": len(due),
        "generated": generated,
        "skipped_duplicate": skipped,
        "failures": failures,
    }


def _describe_event_time(row: Any) -> str:
    mode = row["time_mode"]
    if mode == "datetime":
        return f"{row['starts_at']} UTC"
    if mode == "all_day":
        return f"{row['local_date']} ({row['timezone']})"
    return "fuzzy schedule"


def _run_inbox_purge(database: Database) -> dict[str, Any]:
    now = _utc_now_iso()
    with database.transaction() as connection:
        cursor = connection.execute(
            """
            DELETE FROM inbox_items
            WHERE status = 'discarded' AND purge_after <= ?
            """,
            (now,),
        )
        deleted = int(cursor.rowcount)
    return {"status": "ok", "deleted": deleted}


def _run_security_retention(database: Database) -> dict[str, Any]:
    now = datetime.now(UTC)
    login_cutoff = iso_z(
        now - timedelta(days=LOGIN_ATTEMPT_RETENTION_DAYS)
    )
    event_cutoff = iso_z(
        now - timedelta(days=SECURITY_EVENT_RETENTION_DAYS)
    )
    now_iso = iso_z(now)
    with database.transaction() as connection:
        sessions = connection.execute(
            """
            DELETE FROM auth_sessions
            WHERE expires_at <= ? OR revoked_at IS NOT NULL
            """,
            (now_iso,),
        ).rowcount
        login_attempts = connection.execute(
            "DELETE FROM login_attempts WHERE attempted_at < ?",
            (login_cutoff,),
        ).rowcount
        security_events = connection.execute(
            "DELETE FROM security_events WHERE created_at < ?",
            (event_cutoff,),
        ).rowcount
    return {
        "status": "ok",
        "auth_sessions": int(sessions),
        "login_attempts": int(login_attempts),
        "security_events": int(security_events),
    }


def run_tick(settings: AppSettings) -> dict[str, Any]:
    """Run the periodic maintenance jobs; each failure is isolated."""
    database = Database(settings.paths.database_path)
    backup_root = settings.paths.backups_dir / "database"
    steps: dict[str, Any] = {}

    for name, func in (
        ("daily_backup", lambda: _run_daily_backup(database, backup_root)),
        ("reminders", lambda: _run_reminder_generation(database)),
        ("inbox_purge", lambda: _run_inbox_purge(database)),
        ("security_retention", lambda: _run_security_retention(database)),
        (
            "thumbnails",
            lambda: generate_missing_thumbnails(database, settings),
        ),
        (
            "attachment_purge",
            lambda: purge_expired_attachments(database, settings),
        ),
    ):
        try:
            steps[name] = func()
        except Exception as exc:
            steps[name] = {
                "status": "failed",
                "error_class": exc.__class__.__name__,
                "error": str(exc)[:500],
            }

    all_ok = all(step.get("status") == "ok" for step in steps.values())
    return {
        "status": "ok" if all_ok else "partial",
        "ran_at": _utc_now_iso(),
        "steps": steps,
    }
