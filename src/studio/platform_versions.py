from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from studio.db import Database
from studio.timefmt import utc_now_iso

# Single-account Alpha: one user, one workspace, both seeded as id 1.
WORKSPACE_ID = 1
USER_ID = 1

# DDL CHECK locks the four states. The platform slug itself stays free text
# (PRD 11 extensibility); the app-layer common vocabulary is douyin /
# shipinhao / bilibili / xiaohongshu / gongzhonghao / other, never an
# enforced enum.
STATUSES = ("draft", "scheduled", "published", "cancelled")

# Optional, nullable free-text fields editable via PATCH (empty string clears
# to NULL). platform is deliberately not here: it must stay non-empty.
# metrics_note is the ultra-light backfill (PRD 7.4): editable in any status.
TEXT_FIELDS = (
    "title",
    "description",
    "tags",
    "link",
    "publish_note",
    "diff_note",
    "metrics_note",
)

UTC_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class PlatformVersionError(Exception):
    def __init__(self, status_code: int, detail: Any) -> None:
        super().__init__(str(detail))
        self.status_code = status_code
        self.detail = detail


def _revision_conflict(current: dict[str, Any]) -> PlatformVersionError:
    return PlatformVersionError(
        409,
        {
            "code": "revision_conflict",
            "message": "revision conflict",
            "current": current,
        },
    )


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def _require_platform(value: str | None) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        raise PlatformVersionError(400, "platform is required")
    return cleaned


def _clean_optional(value: str | None) -> str | None:
    # Empty string from the client means "clear this field" -> NULL.
    cleaned = (value or "").strip()
    return cleaned or None


def _require_enum(value: Any, allowed: tuple[str, ...], field: str) -> str:
    if value not in allowed:
        raise PlatformVersionError(
            400, f"{field} must be one of: {', '.join(allowed)}"
        )
    return value


def _clean_publish_at(value: Any) -> str | None:
    cleaned = (str(value) if value is not None else "").strip()
    if not cleaned:
        return None
    if not UTC_PATTERN.match(cleaned):
        raise PlatformVersionError(
            400, 'publish_at must be UTC "YYYY-MM-DDTHH:MM:SSZ"'
        )
    try:
        datetime.strptime(cleaned, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise PlatformVersionError(
            400, "publish_at must be a valid UTC instant"
        ) from None
    return cleaned


# ---------------------------------------------------------------------------
# Activity log (exactly one entity FK per row, same as projects._log)
# ---------------------------------------------------------------------------


def _log(
    connection, *, pv_id: int, action: str, detail: str | None = None
) -> None:
    connection.execute(
        """
        INSERT INTO activity_log(
            workspace_id, actor_user_id, platform_version_id, action, detail
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (WORKSPACE_ID, USER_ID, pv_id, action, detail),
    )


# ---------------------------------------------------------------------------
# Row fetch + serialization
# ---------------------------------------------------------------------------

# A soft-deleted mother (or sub) hides the whole ownership chain, mirroring
# projects._get_sub_row.
_PV_SELECT = """
    SELECT pv.*,
           s.name AS _sub_name,
           s.sub_type AS _sub_type,
           s.publish_intent AS _sub_publish_intent,
           s.review_status AS _sub_review_status,
           m.id AS _mother_id,
           m.name AS _mother_name
    FROM platform_versions pv
    JOIN sub_projects s ON s.id = pv.sub_project_id
    JOIN mother_projects m ON m.id = s.mother_project_id
"""


def _get_pv_row(connection, pv_id: int) -> Any:
    row = connection.execute(
        _PV_SELECT
        + """
        WHERE pv.id = ? AND pv.workspace_id = ?
          AND s.deleted_at IS NULL AND m.deleted_at IS NULL
        """,
        (pv_id, WORKSPACE_ID),
    ).fetchone()
    if row is None:
        raise PlatformVersionError(404, "platform version not found")
    return row


def _get_sub_row(connection, sub_id: int) -> Any:
    row = connection.execute(
        """
        SELECT s.* FROM sub_projects s
        JOIN mother_projects m ON m.id = s.mother_project_id
        WHERE s.id = ? AND s.workspace_id = ?
          AND s.deleted_at IS NULL AND m.deleted_at IS NULL
        """,
        (sub_id, WORKSPACE_ID),
    ).fetchone()
    if row is None:
        raise PlatformVersionError(404, "sub-project not found")
    return row


def _pv_fields(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "sub_project_id": row["sub_project_id"],
        "platform": row["platform"],
        "status": row["status"],
        "title": row["title"],
        "description": row["description"],
        "tags": row["tags"],
        "publish_at": row["publish_at"],
        "link": row["link"],
        "publish_note": row["publish_note"],
        "diff_note": row["diff_note"],
        "metrics_note": row["metrics_note"],
        "cover_attachment_id": row["cover_attachment_id"],
        "revision": row["revision"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _pv_summary(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "platform": row["platform"],
        "status": row["status"],
        "title": row["title"],
        "publish_at": row["publish_at"],
        "link": row["link"],
        "revision": row["revision"],
        "updated_at": row["updated_at"],
    }


def _linked_events(connection, pv_id: int) -> list[dict[str, Any]]:
    rows = connection.execute(
        """
        SELECT e.id, e.title, e.event_type, e.status,
               e.time_mode, e.starts_at, e.local_date, e.timezone,
               e.fuzzy_type, e.fuzzy_anchor
        FROM event_platform_versions epv
        JOIN schedule_events e ON e.id = epv.event_id
        WHERE epv.platform_version_id = ?
        ORDER BY epv.created_at ASC, e.id ASC
        """,
        (pv_id,),
    ).fetchall()
    return [
        {
            "id": row["id"],
            "title": row["title"],
            "event_type": row["event_type"],
            "status": row["status"],
            "time_mode": row["time_mode"],
            "starts_at": row["starts_at"],
            "local_date": row["local_date"],
            "timezone": row["timezone"],
            "fuzzy_type": row["fuzzy_type"],
            "fuzzy_anchor": row["fuzzy_anchor"],
        }
        for row in rows
    ]


def _detail(connection, pv_id: int) -> dict[str, Any]:
    row = _get_pv_row(connection, pv_id)
    detail = _pv_fields(row)
    detail["sub"] = {
        "id": row["sub_project_id"],
        "name": row["_sub_name"],
        "sub_type": row["_sub_type"],
        "publish_intent": row["_sub_publish_intent"],
        "review_status": row["_sub_review_status"],
        "mother_id": row["_mother_id"],
        "mother_name": row["_mother_name"],
    }
    detail["linked_events"] = _linked_events(connection, pv_id)
    return detail


# ---------------------------------------------------------------------------
# Derived publish progress (Assessment Q2: derived, never stored)
# ---------------------------------------------------------------------------


def _derive_progress(statuses: list[str]) -> str:
    # Planned set = versions with status != 'cancelled'.
    planned = [status for status in statuses if status != "cancelled"]
    if not planned:
        return "none"
    if all(status == "published" for status in planned):
        return "all_published"
    if any(status == "published" for status in planned):
        return "partial_published"
    if any(status == "scheduled" for status in planned):
        return "scheduled"
    return "unpublished"


def sub_project_publish_summary(
    connection, sub_id: int
) -> tuple[list[dict[str, Any]], str]:
    """Summaries + derived progress for projects.get_sub_project (additive)."""
    rows = connection.execute(
        """
        SELECT * FROM platform_versions
        WHERE sub_project_id = ?
        ORDER BY created_at ASC, id ASC
        """,
        (sub_id,),
    ).fetchall()
    versions = [_pv_summary(row) for row in rows]
    progress = _derive_progress([row["status"] for row in rows])
    return versions, progress


# ---------------------------------------------------------------------------
# Create / read / update
# ---------------------------------------------------------------------------


def create_platform_version(
    database: Database,
    sub_id: int,
    *,
    platform: str | None,
    extras: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cleaned_platform = _require_platform(platform)
    provided = extras or {}
    title = _clean_optional(provided.get("title"))
    description = _clean_optional(provided.get("description"))
    tags = _clean_optional(provided.get("tags"))
    diff_note = _clean_optional(provided.get("diff_note"))
    publish_at = _clean_publish_at(provided.get("publish_at"))
    now = utc_now_iso()
    with database.transaction() as connection:
        _get_sub_row(connection, sub_id)
        cursor = connection.execute(
            """
            INSERT INTO platform_versions(
                workspace_id, created_by, sub_project_id, platform, status,
                title, description, tags, publish_at, diff_note,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, 'draft', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                WORKSPACE_ID,
                USER_ID,
                sub_id,
                cleaned_platform,
                title,
                description,
                tags,
                publish_at,
                diff_note,
                now,
                now,
            ),
        )
        pv_id = int(cursor.lastrowid)
        _log(connection, pv_id=pv_id, action="created")
        detail = _detail(connection, pv_id)
    return detail


def get_platform_version(database: Database, pv_id: int) -> dict[str, Any]:
    with database.connect() as connection:
        return _detail(connection, pv_id)


def update_platform_version(
    database: Database,
    pv_id: int,
    *,
    revision: int,
    fields: dict[str, Any],
) -> dict[str, Any]:
    assignments: dict[str, Any] = {}
    if "platform" in fields:
        assignments["platform"] = _require_platform(fields["platform"])
    if "publish_at" in fields:
        assignments["publish_at"] = _clean_publish_at(fields["publish_at"])
    if "cover_attachment_id" in fields:
        # Validated against the pv's own sub-project inside the transaction
        # below; explicit null clears the cover.
        assignments["cover_attachment_id"] = fields["cover_attachment_id"]
    for field in TEXT_FIELDS:
        if field in fields:
            assignments[field] = _clean_optional(fields[field])
    now = utc_now_iso()
    with database.transaction() as connection:
        row = _get_pv_row(connection, pv_id)  # 404 before CAS check
        if row["revision"] != revision:
            raise _revision_conflict(_detail(connection, pv_id))
        cover_id = assignments.get("cover_attachment_id")
        if cover_id is not None:
            attachment = connection.execute(
                """
                SELECT kind, deleted_at, sub_project_id FROM attachments
                WHERE id = ? AND workspace_id = ?
                """,
                (cover_id, WORKSPACE_ID),
            ).fetchone()
            if (
                attachment is None
                or attachment["deleted_at"] is not None
                or attachment["kind"] != "uploaded"
                or attachment["sub_project_id"] != row["sub_project_id"]
            ):
                raise PlatformVersionError(
                    400,
                    "cover_attachment_id must be a live uploaded attachment"
                    " on this sub-project",
                )
        set_sql = "".join(f"{field} = ?, " for field in assignments)
        cursor = connection.execute(
            f"""
            UPDATE platform_versions
            SET {set_sql}revision = revision + 1, updated_at = ?
            WHERE id = ? AND workspace_id = ? AND revision = ?
            """,
            (*assignments.values(), now, pv_id, WORKSPACE_ID, revision),
        )
        if cursor.rowcount == 0:
            raise _revision_conflict(_detail(connection, pv_id))
        _log(connection, pv_id=pv_id, action="updated")
        detail = _detail(connection, pv_id)
    return detail


# ---------------------------------------------------------------------------
# Status machine (PRD 7.4 link rule)
# ---------------------------------------------------------------------------


def change_platform_version_status(
    database: Database,
    pv_id: int,
    *,
    revision: int,
    status: str | None,
    link: str | None = None,
    publish_note: str | None = None,
    publish_at: str | None = None,
) -> dict[str, Any]:
    _require_enum(status, STATUSES, "status")
    body_link = _clean_optional(link)
    body_note = _clean_optional(publish_note)
    body_publish_at = _clean_publish_at(publish_at)
    now = utc_now_iso()
    with database.transaction() as connection:
        row = _get_pv_row(connection, pv_id)
        old = row["status"]
        if row["revision"] != revision:
            raise _revision_conflict(_detail(connection, pv_id))
        assignments: dict[str, Any] = {"status": status}
        if status == "published":
            # PRD 7.4: link is required unless publish_note substitutes for
            # platforms without an accessible URL. Body and stored values
            # merge — an already-stored link needs no resend.
            new_link = body_link if body_link is not None else row["link"]
            new_note = (
                body_note if body_note is not None else row["publish_note"]
            )
            if new_link is None and new_note is None:
                raise PlatformVersionError(
                    400, "published requires link or publish_note"
                )
            assignments["link"] = new_link
            assignments["publish_note"] = new_note
            # On the transition, publish_at defaults to now. A same-status
            # retry preserves the stored instant unless it supplies another.
            assignments["publish_at"] = (
                body_publish_at
                or (row["publish_at"] if old == "published" else now)
            )
        elif status == "scheduled":
            new_publish_at = body_publish_at or row["publish_at"]
            if new_publish_at is None:
                raise PlatformVersionError(
                    400, "scheduled requires publish_at"
                )
            assignments["publish_at"] = new_publish_at
        # cancelled / draft: status only. Leaving published never clears
        # link / publish_note / publish_at — data is not destroyed.
        if all(row[field] == value for field, value in assignments.items()):
            detail = _detail(connection, pv_id)
            detail["sub_review_status"] = detail["sub"]["review_status"]
            return detail
        set_sql = ", ".join(f"{field} = ?" for field in assignments)
        cursor = connection.execute(
            f"""
            UPDATE platform_versions
            SET {set_sql}, revision = revision + 1, updated_at = ?
            WHERE id = ? AND workspace_id = ? AND revision = ?
            """,
            (*assignments.values(), now, pv_id, WORKSPACE_ID, revision),
        )
        if cursor.rowcount == 0:
            raise _revision_conflict(_detail(connection, pv_id))
        _log(
            connection,
            pv_id=pv_id,
            action="status_changed",
            detail=f"{old}→{status}",
        )
        detail = _detail(connection, pv_id)
        # Post-publish the frontend shows a NON-mandatory review nudge from
        # this value (PRD 8.4); review_status itself is never auto-touched.
        detail["sub_review_status"] = detail["sub"]["review_status"]
    return detail


# ---------------------------------------------------------------------------
# Shared publish events (PRD 2.4 / 5.2): explicit association, idempotent
# ---------------------------------------------------------------------------


def link_event(
    database: Database, pv_id: int, *, event_id: int | None
) -> dict[str, Any]:
    if event_id is None:
        raise PlatformVersionError(400, "event_id is required")
    now = utc_now_iso()
    with database.transaction() as connection:
        pv = _get_pv_row(connection, pv_id)
        event = connection.execute(
            """
            SELECT id, sub_project_id FROM schedule_events
            WHERE id = ? AND workspace_id = ?
            """,
            (event_id, WORKSPACE_ID),
        ).fetchone()
        if event is None:
            raise PlatformVersionError(404, "event not found")
        # Primary ownership must be the SAME sub-project. Mother-direct
        # events (sub_project_id NULL) fail this check too.
        if event["sub_project_id"] != pv["sub_project_id"]:
            raise PlatformVersionError(
                400, "event must belong to the same sub-project"
            )
        existing = connection.execute(
            """
            SELECT 1 FROM event_platform_versions
            WHERE event_id = ? AND platform_version_id = ?
            """,
            (event_id, pv_id),
        ).fetchone()
        created = existing is None
        if created:
            connection.execute(
                """
                INSERT INTO event_platform_versions(
                    event_id, platform_version_id, workspace_id, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                (event_id, pv_id, WORKSPACE_ID, now),
            )
        events = _linked_events(connection, pv_id)
    return {"created": created, "linked_events": events}


def unlink_event(
    database: Database, pv_id: int, *, event_id: int | None
) -> dict[str, Any]:
    if event_id is None:
        raise PlatformVersionError(400, "event_id is required")
    with database.transaction() as connection:
        _get_pv_row(connection, pv_id)
        # Idempotent: deleting a non-existent association is a no-op.
        connection.execute(
            """
            DELETE FROM event_platform_versions
            WHERE event_id = ? AND platform_version_id = ?
            """,
            (event_id, pv_id),
        )
        events = _linked_events(connection, pv_id)
    return {"linked_events": events}
