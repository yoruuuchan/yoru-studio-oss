from __future__ import annotations

from typing import Any

# Storage-path helpers, borrowed rather than re-derived: deleting a shot has
# to delete its reference images' files, and attachments.py is the one place
# that knows where those live.
from studio.attachments import (
    _original_path,
    _recycle_original_path,
    _recycle_thumb_path,
    _thumb_abs_path,
)
from studio.config import AppSettings
from studio.db import Database
from studio.timefmt import utc_now_iso

# Single-account Alpha: one user, one workspace, both seeded as id 1.
WORKSPACE_ID = 1
USER_ID = 1

# DDL CHECK locks the five field-mode marks (PRD 7.2): 未拍/完成/需补拍/失败/取消.
# 'pending' is also the column default.
SHOT_STATUSES = ("pending", "done", "retake", "failed", "cancelled")
DEFAULT_SHOT_STATUS = "pending"

# Optional, nullable free-text fields (PRD 7.2). description is deliberately
# not here: it is NOT NULL and must stay non-empty. Empty string clears any of
# these to NULL.
TEXT_FIELDS = (
    "shot_size",
    "camera_position",
    "movement",
    "equipment",
    "location",
    "props",
    "sound",
    "field_note",
)

# How much of a deleted shot's description survives in the trace.
DELETED_DETAIL_MAX = 40


class StoryboardError(Exception):
    def __init__(self, status_code: int, detail: Any) -> None:
        super().__init__(str(detail))
        self.status_code = status_code
        self.detail = detail


class BatchValidationError(Exception):
    """append_storyboard_shots atomic-batch rejection (spec §6, storyboard §6).

    Carries the per-shot failure list — ``[{index, reason}]`` with 0-based
    input indexes — so the tool layer can surface it as a structured
    ``CallToolResult(is_error=True)`` without pattern-matching on any
    message string.
    """

    def __init__(self, failures: list[dict[str, Any]]) -> None:
        super().__init__(f"batch rejected: {len(failures)} failure(s)")
        self.failures = failures


def _revision_conflict(current: dict[str, Any]) -> StoryboardError:
    return StoryboardError(
        409,
        {
            "code": "revision_conflict",
            "message": "revision conflict",
            "current": current,
        },
    )


def _order_conflict(ordered_ids: list[int]) -> StoryboardError:
    return StoryboardError(
        409,
        {
            "code": "order_conflict",
            "message": "order changed elsewhere",
            "current": {"ordered_ids": ordered_ids},
        },
    )


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def _clean_optional(value: str | None) -> str | None:
    # Empty string from the client means "clear this field" -> NULL.
    cleaned = (value or "").strip()
    return cleaned or None


def _require_description(value: Any) -> str:
    cleaned = (str(value) if value is not None else "").strip()
    if not cleaned:
        raise StoryboardError(400, "description is required")
    return cleaned


def _require_shot_status(value: Any) -> str:
    # shot_status is NOT NULL, so there is no "clear it" value: anything
    # explicitly supplied must be one of the five marks.
    cleaned = (str(value) if value is not None else "").strip()
    if cleaned not in SHOT_STATUSES:
        raise StoryboardError(400, "invalid shot_status")
    return cleaned


def _shot_status_for_create(value: Any) -> str:
    if value is None:
        return DEFAULT_SHOT_STATUS
    return _require_shot_status(value)


# ---------------------------------------------------------------------------
# Activity log
# ---------------------------------------------------------------------------


def _log_on_shot(
    connection, *, shot_id: int, action: str, detail: str | None = None
) -> None:
    # activity_log has a storyboard_shot_id column (0001:621), so a shot's own
    # churn stays on the shot instead of burying the sub-project's history.
    # Exactly one entity FK per row, same as projects._log.
    connection.execute(
        """
        INSERT INTO activity_log(
            workspace_id, actor_user_id, storyboard_shot_id, action, detail
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (WORKSPACE_ID, USER_ID, shot_id, action, detail),
    )


def _log_on_sub(
    connection, *, sub_id: int, action: str, detail: str | None = None
) -> None:
    # A deleted shot takes its own log rows with it (FK CASCADE), so the
    # deletion trace has to hang off the sub-project instead.
    connection.execute(
        """
        INSERT INTO activity_log(
            workspace_id, actor_user_id, sub_project_id, action, detail
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (WORKSPACE_ID, USER_ID, sub_id, action, detail),
    )


# ---------------------------------------------------------------------------
# Row fetch + serialization
# ---------------------------------------------------------------------------

# A soft-deleted sub-project — or a soft-deleted mother above it — hides the
# shot. Lifecycle never does: an archived sub-project still shows its own
# storyboard on its own detail page (shots have no calendar or overview feed).
#
# The two attachment subqueries are what let the 故事板 card view draw one
# cover thumbnail per shot from the list response alone, instead of firing a
# GET /api/attachments per card. Counting only live uploaded rows keeps a
# recycled image out of the count the moment it is deleted.
_SHOT_SELECT = """
    SELECT t.*,
           (SELECT COUNT(*) FROM attachments a
             WHERE a.storyboard_shot_id = t.id
               AND a.kind = 'uploaded' AND a.deleted_at IS NULL)
             AS image_count,
           (SELECT a.id FROM attachments a
             WHERE a.storyboard_shot_id = t.id
               AND a.kind = 'uploaded' AND a.deleted_at IS NULL
             ORDER BY a.sort_order ASC, a.id ASC LIMIT 1)
             AS cover_attachment_id
    FROM storyboard_shots t
    JOIN sub_projects s
      ON s.id = t.sub_project_id AND s.deleted_at IS NULL
    JOIN mother_projects m
      ON m.id = s.mother_project_id AND m.deleted_at IS NULL
"""


def _get_sub_row(connection, sub_id: int) -> Any:
    # A soft-deleted mother hides its sub-projects entirely.
    row = connection.execute(
        """
        SELECT s.id FROM sub_projects s
        JOIN mother_projects m ON m.id = s.mother_project_id
        WHERE s.id = ? AND s.workspace_id = ?
          AND s.deleted_at IS NULL AND m.deleted_at IS NULL
        """,
        (sub_id, WORKSPACE_ID),
    ).fetchone()
    if row is None:
        raise StoryboardError(404, "sub-project not found")
    return row


def _get_shot_row(connection, shot_id: int) -> Any:
    row = connection.execute(
        _SHOT_SELECT + " WHERE t.id = ? AND t.workspace_id = ?",
        (shot_id, WORKSPACE_ID),
    ).fetchone()
    if row is None:
        raise StoryboardError(404, "shot not found")
    return row


def _shot_fields(row: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "id": row["id"],
        "sub_project_id": row["sub_project_id"],
        "sort_order": row["sort_order"],
        "description": row["description"],
    }
    for field in TEXT_FIELDS:
        fields[field] = row[field]
    fields["shot_status"] = row["shot_status"]
    # Read-only, computed by _SHOT_SELECT: how many reference images this
    # shot has and which one the card view shows.
    fields["image_count"] = int(row["image_count"])
    fields["cover_attachment_id"] = row["cover_attachment_id"]
    fields["revision"] = row["revision"]
    fields["created_at"] = row["created_at"]
    fields["updated_at"] = row["updated_at"]
    return fields


def _next_sort_order(connection, sub_id: int) -> int:
    # Mirrors create_checklist_item: append at the end of this sub's list.
    return int(
        connection.execute(
            """
            SELECT COALESCE(MAX(sort_order) + 1, 0) AS next_order
            FROM storyboard_shots WHERE sub_project_id = ?
            """,
            (sub_id,),
        ).fetchone()["next_order"]
    )


def _insert_shot(
    connection,
    *,
    sub_id: int,
    description: str,
    shot_status: str,
    text_values: dict[str, Any],
    now: str,
) -> int:
    columns = ", ".join(text_values)
    placeholders = ", ".join("?" for _ in text_values)
    cursor = connection.execute(
        f"""
        INSERT INTO storyboard_shots(
            workspace_id, created_by, sub_project_id, sort_order,
            description, shot_status, {columns}, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, {placeholders}, ?, ?)
        """,
        (
            WORKSPACE_ID,
            USER_ID,
            sub_id,
            _next_sort_order(connection, sub_id),
            description,
            shot_status,
            *text_values.values(),
            now,
            now,
        ),
    )
    return int(cursor.lastrowid)


# ---------------------------------------------------------------------------
# Read / create / update
# ---------------------------------------------------------------------------


def list_shots(database: Database, sub_id: int) -> dict[str, Any]:
    with database.connect() as connection:
        _get_sub_row(connection, sub_id)
        rows = connection.execute(
            _SHOT_SELECT
            + """
             WHERE t.sub_project_id = ? AND t.workspace_id = ?
             ORDER BY t.sort_order ASC, t.id ASC
            """,
            (sub_id, WORKSPACE_ID),
        ).fetchall()
        items = [_shot_fields(row) for row in rows]
    return {"items": items}


def get_shot(database: Database, shot_id: int) -> dict[str, Any]:
    with database.connect() as connection:
        return _shot_fields(_get_shot_row(connection, shot_id))


def create_shot(
    database: Database,
    sub_id: int,
    *,
    fields: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a shot appended at the end of the sub-project's storyboard."""
    provided = fields or {}
    description = _require_description(provided.get("description"))
    status = _shot_status_for_create(provided.get("shot_status"))
    text_values: dict[str, Any] = {
        field: _clean_optional(provided.get(field)) for field in TEXT_FIELDS
    }
    now = utc_now_iso()
    with database.transaction() as connection:
        _get_sub_row(connection, sub_id)
        # sort_order is server-assigned: a client-supplied one is ignored.
        shot_id = _insert_shot(
            connection,
            sub_id=sub_id,
            description=description,
            shot_status=status,
            text_values=text_values,
            now=now,
        )
        _log_on_shot(connection, shot_id=shot_id, action="shot_created")
        detail = _shot_fields(_get_shot_row(connection, shot_id))
    return detail


def create_shots_batch(
    connection,
    sub_id: int,
    shots: list[dict[str, Any]],
    *,
    log_detail: str | None = None,
) -> list[dict[str, Any]]:
    """Atomic batch append (spec v0.7 §6): all-or-nothing on one connection.

    Runs on the caller's already-open transaction so the MCP idempotency
    ledger row and every shot commit together (§6.4). The whole batch is
    validated first; if any shot fails, ``BatchValidationError`` is raised
    with per-shot ``{index, reason}`` entries and NOTHING is written. Only
    when every shot passes does the loop insert them in input order,
    letting ``_next_sort_order`` extend the sequence one at a time so the
    order the agent typed is the order they land in.

    ``log_detail`` is the same string on every shot's activity_log row —
    the MCP tool passes its channel/tool/request_id JSON here so one call's
    audit trace is recoverable per shot after the fact.

    Rejected batches leave zero business rows behind; the MCP tool layer
    lets the exception bubble past ``run_idempotent``, which rolls the
    ledger row back with it, so a corrected retry can reuse the same key
    (spec §6.3).
    """
    if not isinstance(shots, list):
        raise StoryboardError(400, "shots must be a list")
    if not shots:
        raise StoryboardError(400, "shots must not be empty")
    _get_sub_row(connection, sub_id)  # 404 before any per-shot work
    validated: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    for index, shot in enumerate(shots):
        provided = shot if isinstance(shot, dict) else None
        if provided is None:
            failures.append(
                {"index": index, "reason": "shot must be an object"}
            )
            continue
        try:
            description = _require_description(provided.get("description"))
            status = _shot_status_for_create(provided.get("shot_status"))
            text_values = {
                field: _clean_optional(provided.get(field))
                for field in TEXT_FIELDS
            }
        except StoryboardError as exc:
            # exc.detail is the human string (e.g. "description is required")
            # from _require_description / _shot_status_for_create; the tool
            # layer will forward it verbatim inside the failure JSON.
            failures.append({"index": index, "reason": str(exc.detail)})
            continue
        validated.append(
            {
                "description": description,
                "shot_status": status,
                "text_values": text_values,
            }
        )
    if failures:
        raise BatchValidationError(failures)
    now = utc_now_iso()
    created: list[dict[str, Any]] = []
    for entry in validated:
        shot_id = _insert_shot(
            connection,
            sub_id=sub_id,
            description=entry["description"],
            shot_status=entry["shot_status"],
            text_values=entry["text_values"],
            now=now,
        )
        _log_on_shot(
            connection,
            shot_id=shot_id,
            action="shot_created",
            detail=log_detail,
        )
        created.append(_shot_fields(_get_shot_row(connection, shot_id)))
    return created


def update_shot(
    database: Database,
    shot_id: int,
    *,
    revision: int,
    fields: dict[str, Any],
) -> dict[str, Any]:
    assignments: dict[str, Any] = {}
    if "description" in fields:
        assignments["description"] = _require_description(
            fields["description"]
        )
    if "shot_status" in fields:
        # Any mark may follow any other: PRD 7.2 defines no state machine.
        assignments["shot_status"] = _require_shot_status(
            fields["shot_status"]
        )
    for field in TEXT_FIELDS:
        if field in fields:
            assignments[field] = _clean_optional(fields[field])
    # sort_order is not patchable — ordering goes through reorder_shots only.
    now = utc_now_iso()
    with database.transaction() as connection:
        _get_shot_row(connection, shot_id)  # 404 before CAS check
        set_sql = "".join(f"{field} = ?, " for field in assignments)
        cursor = connection.execute(
            f"""
            UPDATE storyboard_shots
            SET {set_sql}revision = revision + 1, updated_at = ?
            WHERE id = ? AND workspace_id = ? AND revision = ?
            """,
            (*assignments.values(), now, shot_id, WORKSPACE_ID, revision),
        )
        if cursor.rowcount == 0:
            raise _revision_conflict(
                _shot_fields(_get_shot_row(connection, shot_id))
            )
        _log_on_shot(connection, shot_id=shot_id, action="shot_updated")
        detail = _shot_fields(_get_shot_row(connection, shot_id))
    return detail


def copy_shot(database: Database, shot_id: int) -> dict[str, Any]:
    """Duplicate a shot at the end of the same sub-project's storyboard."""
    now = utc_now_iso()
    with database.transaction() as connection:
        row = _get_shot_row(connection, shot_id)
        text_values: dict[str, Any] = {
            field: row[field] for field in TEXT_FIELDS
        }
        # A copy is work not yet done, and 现场备注 records what happened on the
        # original take — so the copy starts at 'pending' with no field note,
        # the same way copy_sub_project re-inserts checklist titles undone.
        # Reference images stay behind for the same reason: they are pictures
        # of a take that happened, so the copy starts at image_count 0.
        text_values["field_note"] = None
        new_id = _insert_shot(
            connection,
            sub_id=row["sub_project_id"],
            description=row["description"],
            shot_status=DEFAULT_SHOT_STATUS,
            text_values=text_values,
            now=now,
        )
        _log_on_shot(
            connection,
            shot_id=new_id,
            action="shot_created",
            detail=f"from #{shot_id}",
        )
        detail = _shot_fields(_get_shot_row(connection, new_id))
    return detail


# ---------------------------------------------------------------------------
# Delete: hard DELETE, there is no deleted_at column on this table
# ---------------------------------------------------------------------------


def _remove_image_files(settings: AppSettings, row: Any) -> None:
    # Both locations, unconditionally: a live image sits in originals/thumbs,
    # one that was already soft-deleted has moved into the recycle dir. Only
    # 'uploaded' rows can mount on a shot (attachments.create_attachment
    # refuses the mount), so every row here has storage files.
    _original_path(settings, row).unlink(missing_ok=True)
    _thumb_abs_path(settings, row["id"]).unlink(missing_ok=True)
    _recycle_original_path(settings, row).unlink(missing_ok=True)
    _recycle_thumb_path(settings, row["id"]).unlink(missing_ok=True)


def delete_shot(
    database: Database,
    settings: AppSettings,
    shot_id: int,
    *,
    revision: int,
) -> dict[str, Any]:
    with database.transaction() as connection:
        row = _get_shot_row(connection, shot_id)  # 404 before CAS check
        # A shot's reference images die with it, rows and files both — no
        # 30-day recycle. A shot is already a permanent delete (6.4a) and an
        # image whose shot is gone has no page left to live on. Leaving the
        # rows behind is not an option the schema allows: the CHECK wants
        # exactly one mount, so storyboard_shot_id cannot be NULLed out. And
        # moving them into the recycle bin with no live parent would only
        # leak files that purge_expired_attachments deletes 30 days later
        # anyway — the same outcome, minus the honesty.
        #
        # It is also mandatory, not just tidy: attachments.storyboard_shot_id
        # carries no ON DELETE clause, so with PRAGMA foreign_keys = ON any
        # surviving child — including an already soft-deleted one — makes the
        # shot's own DELETE below fail with FOREIGN KEY constraint failed.
        images = connection.execute(
            "SELECT * FROM attachments WHERE storyboard_shot_id = ?",
            (shot_id,),
        ).fetchall()
        detail = row["description"][:DELETED_DETAIL_MAX]
        if images:
            detail += f" (+{len(images)} images)"
        # Logged on the sub-project, not the shot: the shot's own log rows
        # cascade away with it, so a delete logged there would erase its own
        # trace. Written before the CAS so a stale-revision 409 rolls the
        # trace back and leaves no orphan row on the sub-project.
        _log_on_sub(
            connection,
            sub_id=row["sub_project_id"],
            action="shot_deleted",
            detail=detail,
        )
        connection.execute(
            "DELETE FROM attachments WHERE storyboard_shot_id = ?",
            (shot_id,),
        )
        cursor = connection.execute(
            """
            DELETE FROM storyboard_shots
            WHERE id = ? AND workspace_id = ? AND revision = ?
            """,
            (shot_id, WORKSPACE_ID, revision),
        )
        if cursor.rowcount == 0:
            raise _revision_conflict(
                _shot_fields(_get_shot_row(connection, shot_id))
            )
    # Files go only after the commit. A stale-revision 409 rolls the rows
    # back, and the images have to still be on disk when it does.
    for image in images:
        _remove_image_files(settings, image)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Reorder (no activity log by design — noise, same as reorder_checklist)
# ---------------------------------------------------------------------------


def reorder_shots(
    database: Database,
    sub_id: int,
    *,
    ordered_ids: list[int] | None,
    expected_ordered_ids: list[int] | None,
) -> dict[str, Any]:
    if ordered_ids is None:
        raise StoryboardError(400, "ordered_ids is required")
    if expected_ordered_ids is None:
        raise StoryboardError(400, "expected_ordered_ids is required")
    if len(expected_ordered_ids) != len(set(expected_ordered_ids)):
        raise StoryboardError(
            400, "expected_ordered_ids must not contain duplicates"
        )
    now = utc_now_iso()
    with database.transaction() as connection:
        _get_sub_row(connection, sub_id)
        current_order = [
            row["id"]
            for row in connection.execute(
                """
                SELECT id FROM storyboard_shots WHERE sub_project_id = ?
                ORDER BY sort_order ASC, id ASC
                """,
                (sub_id,),
            ).fetchall()
        ]
        if expected_ordered_ids != current_order:
            raise _order_conflict(current_order)
        if len(ordered_ids) != len(current_order) or set(ordered_ids) != set(
            current_order
        ):
            raise StoryboardError(
                400, "ordered_ids must match the shot ids exactly"
            )
        for index, shot_id in enumerate(ordered_ids):
            connection.execute(
                """
                UPDATE storyboard_shots SET sort_order = ?, updated_at = ?
                WHERE id = ?
                """,
                (index, now, shot_id),
            )
    return {"ok": True}
