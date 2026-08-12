from __future__ import annotations

from typing import Any

from studio.db import Database
from studio.timefmt import utc_now_iso

# Single-account Alpha: one user, one workspace, both seeded as id 1.
WORKSPACE_ID = 1
USER_ID = 1

# DDL CHECK locks the two kinds; 'light' is also the column default.
REVIEW_KINDS = ("light", "full")
DEFAULT_REVIEW_KIND = "light"

# PRD 8.4 轻复盘: the five questions she answers every time.
LIGHT_FIELDS = (
    "satisfaction",
    "intent_realized",
    "biggest_problem",
    "next_adjustment",
    "reusable_assets_note",
)

# PRD 8.4 完整复盘: the six extras layered on top of the light five.
FULL_FIELDS = (
    "production_time_note",
    "publish_data_note",
    "platform_diff_note",
    "packaging_note",
    "workflow_issues",
    "derived_content_note",
)

# Every content field is nullable and optional (PRD 8.4:
# 「所有字段允许留空；此处定义的是结构，不是义务」). Empty string clears to NULL.
TEXT_FIELDS = LIGHT_FIELDS + FULL_FIELDS


class ReviewRecordError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def _clean_optional(value: str | None) -> str | None:
    # Empty string from the client means "clear this field" -> NULL.
    cleaned = (value or "").strip()
    return cleaned or None


def _require_review_kind(value: Any) -> str:
    # review_kind is NOT NULL, so there is no "clear it" value: anything
    # explicitly supplied must be one of the two kinds.
    cleaned = (str(value) if value is not None else "").strip()
    if cleaned not in REVIEW_KINDS:
        raise ReviewRecordError(400, "invalid review_kind")
    return cleaned


def _review_kind_for_create(value: Any) -> str:
    if value is None:
        return DEFAULT_REVIEW_KIND
    return _require_review_kind(value)


# ---------------------------------------------------------------------------
# Activity log
# ---------------------------------------------------------------------------


def _log(
    connection, *, sub_id: int, action: str, detail: str | None = None
) -> None:
    # activity_log has no review_record_id column (0001:610-634), so review
    # history hangs off the sub-project — which is also the page she reads it
    # on. Exactly one entity FK per row, same as projects._log.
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
# review. Lifecycle never does: an archived sub-project still shows its own
# review on its own detail page (reviews have no calendar or overview feed).
_REVIEW_SELECT = """
    SELECT r.*
    FROM review_records r
    JOIN sub_projects s
      ON s.id = r.sub_project_id AND s.deleted_at IS NULL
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
        raise ReviewRecordError(404, "sub-project not found")
    return row


def _get_review_row(connection, review_id: int) -> Any:
    row = connection.execute(
        _REVIEW_SELECT + " WHERE r.id = ? AND r.workspace_id = ?",
        (review_id, WORKSPACE_ID),
    ).fetchone()
    if row is None:
        raise ReviewRecordError(404, "review record not found")
    return row


def _review_row_for_sub(connection, sub_id: int) -> Any:
    # UNIQUE(sub_project_id) makes this at most one row.
    return connection.execute(
        _REVIEW_SELECT + " WHERE r.sub_project_id = ? AND r.workspace_id = ?",
        (sub_id, WORKSPACE_ID),
    ).fetchone()


def _review_fields(row: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "id": row["id"],
        "sub_project_id": row["sub_project_id"],
        "review_kind": row["review_kind"],
    }
    for field in TEXT_FIELDS:
        fields[field] = row[field]
    fields["revision"] = row["revision"]
    fields["created_at"] = row["created_at"]
    fields["updated_at"] = row["updated_at"]
    return fields


# ---------------------------------------------------------------------------
# Read / create / update
# ---------------------------------------------------------------------------


def get_review(database: Database, sub_id: int) -> dict[str, Any]:
    with database.connect() as connection:
        _get_sub_row(connection, sub_id)
        row = _review_row_for_sub(connection, sub_id)
        # A sub-project with no review yet answers 200 with null, never 404:
        # the frontend must tell "does not exist" from "not reviewed yet"
        # without parsing error strings.
        review = None if row is None else _review_fields(row)
    return {"review": review}


def create_review(
    database: Database,
    sub_id: int,
    *,
    fields: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create the one review a sub-project is allowed to have."""
    provided = fields or {}
    kind = _review_kind_for_create(provided.get("review_kind"))
    # review_kind gates rendering, never storage: 完整复盘 is 轻复盘 plus six
    # fields, so a 'light' record accepts the full extras too. Toggling the
    # kind must never destroy or refuse text she already typed — do not add
    # "the field does not belong to this kind" validation here.
    values: dict[str, Any] = {
        field: _clean_optional(provided.get(field)) for field in TEXT_FIELDS
    }
    columns = ", ".join(values)
    placeholders = ", ".join("?" for _ in values)
    now = utc_now_iso()
    with database.transaction() as connection:
        _get_sub_row(connection, sub_id)
        # Queried, not caught: the UNIQUE IntegrityError would abort the
        # transaction before we could turn it into a clean 409.
        if _review_row_for_sub(connection, sub_id) is not None:
            raise ReviewRecordError(409, "review already exists")
        cursor = connection.execute(
            f"""
            INSERT INTO review_records(
                workspace_id, created_by, sub_project_id, review_kind,
                {columns}, created_at, updated_at
            ) VALUES (?, ?, ?, ?, {placeholders}, ?, ?)
            """,
            (
                WORKSPACE_ID,
                USER_ID,
                sub_id,
                kind,
                *values.values(),
                now,
                now,
            ),
        )
        review_id = int(cursor.lastrowid)
        # sub_projects.review_status is deliberately untouched: 复盘完成与否以
        # 复盘状态为准，不以字段是否填写判断 (PRD 8.4). Only the user changes it,
        # through the sub-project PATCH.
        _log(
            connection,
            sub_id=sub_id,
            action="review_created",
            detail=kind,
        )
        detail = _review_fields(_get_review_row(connection, review_id))
    return detail


def update_review(
    database: Database,
    review_id: int,
    *,
    revision: int,
    fields: dict[str, Any],
) -> dict[str, Any]:
    assignments: dict[str, Any] = {}
    if "review_kind" in fields:
        assignments["review_kind"] = _require_review_kind(
            fields["review_kind"]
        )
    # Switching light <-> full rewrites nothing else: the six full-only
    # columns keep their text across the toggle (PRD 8.4).
    for field in TEXT_FIELDS:
        if field in fields:
            assignments[field] = _clean_optional(fields[field])
    now = utc_now_iso()
    with database.transaction() as connection:
        row = _get_review_row(connection, review_id)  # 404 before CAS check
        set_sql = "".join(f"{field} = ?, " for field in assignments)
        cursor = connection.execute(
            f"""
            UPDATE review_records
            SET {set_sql}revision = revision + 1, updated_at = ?
            WHERE id = ? AND workspace_id = ? AND revision = ?
            """,
            (*assignments.values(), now, review_id, WORKSPACE_ID, revision),
        )
        if cursor.rowcount == 0:
            raise ReviewRecordError(409, "revision conflict")
        _log(
            connection,
            sub_id=row["sub_project_id"],
            action="review_updated",
        )
        detail = _review_fields(_get_review_row(connection, review_id))
    return detail


# ---------------------------------------------------------------------------
# Delete: hard DELETE, there is no deleted_at column on this table
# ---------------------------------------------------------------------------


def delete_review(
    database: Database, review_id: int, *, revision: int
) -> dict[str, Any]:
    with database.transaction() as connection:
        row = _get_review_row(connection, review_id)  # 404 before CAS check
        # Logged before the CAS so a stale-revision 409 rolls the trace back
        # with it and leaves no orphan row on the sub-project.
        _log(
            connection,
            sub_id=row["sub_project_id"],
            action="review_deleted",
            detail=row["review_kind"],
        )
        cursor = connection.execute(
            """
            DELETE FROM review_records
            WHERE id = ? AND workspace_id = ? AND revision = ?
            """,
            (review_id, WORKSPACE_ID, revision),
        )
        if cursor.rowcount == 0:
            raise ReviewRecordError(409, "revision conflict")
    return {"ok": True}
