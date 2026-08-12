from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from studio.db import Database
from studio.timefmt import utc_now_iso

# Single-account Alpha: one user, one workspace, both seeded as id 1.
WORKSPACE_ID = 1
USER_ID = 1

# DDL CHECK locks the four outcomes. record_type stays free TEXT on purpose
# (PRD 8.3: 主拍/补拍/录屏/测试/写作/排版 or anything she types) — the
# suggested values are a frontend concern, never an enforced enum here.
RESULTS = ("completed", "partial", "failed", "cancelled")
RECORD_TYPE_MAX = 100

# Optional, nullable free-text fields accepted on create and editable via
# PATCH (empty string clears to NULL). record_type is deliberately not here:
# it must stay non-empty. actual_at and result have their own validation.
TEXT_FIELDS = (
    "title",
    "planned_note",
    "actual_note",
    "location",
    "weather",
    "network",
    "equipment",
    "tools",
    "people",
    "props",
    "preparation",
    "problems_next",
)

UTC_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class ExecutionRecordError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def _require_record_type(value: str | None) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        raise ExecutionRecordError(400, "record_type is required")
    if len(cleaned) > RECORD_TYPE_MAX:
        raise ExecutionRecordError(
            400, f"record_type must be at most {RECORD_TYPE_MAX} characters"
        )
    return cleaned


def _clean_optional(value: str | None) -> str | None:
    # Empty string from the client means "clear this field" -> NULL.
    cleaned = (value or "").strip()
    return cleaned or None


def _clean_result(value: Any) -> str | None:
    cleaned = _clean_optional(value)
    if cleaned is None:
        return None
    if cleaned not in RESULTS:
        raise ExecutionRecordError(
            400, f"result must be one of: {', '.join(RESULTS)}"
        )
    return cleaned


def _clean_actual_at(value: Any) -> str | None:
    cleaned = (str(value) if value is not None else "").strip()
    if not cleaned:
        return None
    if not UTC_PATTERN.match(cleaned):
        raise ExecutionRecordError(
            400, 'actual_at must be UTC "YYYY-MM-DDTHH:MM:SSZ"'
        )
    try:
        datetime.strptime(cleaned, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise ExecutionRecordError(
            400, "actual_at must be a valid UTC instant"
        ) from None
    return cleaned


# ---------------------------------------------------------------------------
# Activity log (exactly one entity FK per row, same as projects._log)
# ---------------------------------------------------------------------------


def _log(
    connection, *, record_id: int, action: str, detail: str | None = None
) -> None:
    connection.execute(
        """
        INSERT INTO activity_log(
            workspace_id, actor_user_id, execution_record_id, action, detail
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (WORKSPACE_ID, USER_ID, record_id, action, detail),
    )


def _log_on_owner(
    connection, row: Any, *, action: str, detail: str | None = None
) -> None:
    # A deleted record takes its own log rows with it (FK CASCADE), so the
    # deletion trace hangs off the owning project instead — the same
    # parent-logged child event shape as projects' auto_activated.
    connection.execute(
        """
        INSERT INTO activity_log(
            workspace_id, actor_user_id, mother_project_id, sub_project_id,
            action, detail
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            WORKSPACE_ID,
            USER_ID,
            row["mother_project_id"],
            row["sub_project_id"],
            action,
            detail,
        ),
    )


# ---------------------------------------------------------------------------
# Row fetch + serialization
# ---------------------------------------------------------------------------

# One shared SELECT joins both possible owners; soft-deleted owners join as
# NULL so their records disappear (mirrors schedule._EVENT_SELECT). Lifecycle
# never hides a record: an archived mother still shows its own shooting log.
_RECORD_SELECT = """
    SELECT r.*
    FROM execution_records r
    LEFT JOIN mother_projects m
           ON m.id = r.mother_project_id AND m.deleted_at IS NULL
    LEFT JOIN sub_projects s
           ON s.id = r.sub_project_id AND s.deleted_at IS NULL
    LEFT JOIN mother_projects sm
           ON sm.id = s.mother_project_id AND sm.deleted_at IS NULL
"""

_OWNER_ALIVE = """
    ((r.mother_project_id IS NOT NULL AND m.id IS NOT NULL)
     OR (r.sub_project_id IS NOT NULL AND s.id IS NOT NULL
         AND sm.id IS NOT NULL))
"""


def _get_record_row(connection, record_id: int) -> Any:
    row = connection.execute(
        _RECORD_SELECT
        + " WHERE r.id = ? AND r.workspace_id = ? AND "
        + _OWNER_ALIVE,
        (record_id, WORKSPACE_ID),
    ).fetchone()
    if row is None:
        raise ExecutionRecordError(404, "execution record not found")
    return row


def _get_mother_row(connection, project_id: int) -> Any:
    row = connection.execute(
        """
        SELECT id FROM mother_projects
        WHERE id = ? AND workspace_id = ? AND deleted_at IS NULL
        """,
        (project_id, WORKSPACE_ID),
    ).fetchone()
    if row is None:
        raise ExecutionRecordError(404, "project not found")
    return row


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
        raise ExecutionRecordError(404, "sub-project not found")
    return row


def _record_fields(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "mother_project_id": row["mother_project_id"],
        "sub_project_id": row["sub_project_id"],
        "record_type": row["record_type"],
        "title": row["title"],
        "planned_note": row["planned_note"],
        "actual_at": row["actual_at"],
        "actual_note": row["actual_note"],
        "location": row["location"],
        "weather": row["weather"],
        "network": row["network"],
        "equipment": row["equipment"],
        "tools": row["tools"],
        "people": row["people"],
        "props": row["props"],
        "preparation": row["preparation"],
        "result": row["result"],
        "problems_next": row["problems_next"],
        "revision": row["revision"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _linked_events(connection, record_id: int) -> list[dict[str, Any]]:
    rows = connection.execute(
        """
        SELECT e.id, e.title, e.event_type, e.status,
               e.time_mode, e.starts_at, e.local_date, e.timezone,
               e.fuzzy_type, e.fuzzy_anchor
        FROM event_execution_records eer
        JOIN schedule_events e ON e.id = eer.event_id
        WHERE eer.execution_record_id = ?
        ORDER BY eer.created_at ASC, e.id ASC
        """,
        (record_id,),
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


def _detail_from_row(connection, row: Any) -> dict[str, Any]:
    detail = _record_fields(row)
    detail["linked_events"] = _linked_events(connection, row["id"])
    return detail


def _detail(connection, record_id: int) -> dict[str, Any]:
    return _detail_from_row(connection, _get_record_row(connection, record_id))


# ---------------------------------------------------------------------------
# Create / read / update
# ---------------------------------------------------------------------------


def _insert_record_row(
    connection,
    *,
    mother_project_id: int | None,
    sub_project_id: int | None,
    record_type: str | None,
    extras: dict[str, Any] | None,
    log_detail: str | None,
) -> dict[str, Any]:
    """Connection-taking record insertion; shared by session
    create_execution_record and the MCP append_execution_record tool.

    Ownership validation, field normalisation and the activity_log write all
    happen here on the caller's connection, so the MCP tool can sit inside
    the idempotency ledger's shared transaction (spec §6.4). ``log_detail``
    lets each channel attach its own structured audit trace to
    ``activity_log.detail``.
    """
    cleaned_type = _require_record_type(record_type)
    provided = extras or {}
    values: dict[str, Any] = {
        field: _clean_optional(provided.get(field)) for field in TEXT_FIELDS
    }
    values["actual_at"] = _clean_actual_at(provided.get("actual_at"))
    values["result"] = _clean_result(provided.get("result"))
    columns = ", ".join(values)
    placeholders = ", ".join("?" for _ in values)
    now = utc_now_iso()
    if mother_project_id is not None:
        _get_mother_row(connection, mother_project_id)
    else:
        _get_sub_row(connection, sub_project_id)
    cursor = connection.execute(
        f"""
        INSERT INTO execution_records(
            workspace_id, created_by, mother_project_id, sub_project_id,
            record_type, {columns}, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, {placeholders}, ?, ?)
        """,
        (
            WORKSPACE_ID,
            USER_ID,
            mother_project_id,
            sub_project_id,
            cleaned_type,
            *values.values(),
            now,
            now,
        ),
    )
    record_id = int(cursor.lastrowid)
    _log(connection, record_id=record_id, action="created", detail=log_detail)
    return _detail(connection, record_id)


def create_execution_record(
    database: Database,
    *,
    mother_project_id: int | None = None,
    sub_project_id: int | None = None,
    record_type: str | None,
    extras: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a record; its single owner comes from the URL path, not body."""
    with database.transaction() as connection:
        return _insert_record_row(
            connection,
            mother_project_id=mother_project_id,
            sub_project_id=sub_project_id,
            record_type=record_type,
            extras=extras,
            log_detail=None,
        )


def list_execution_records(
    database: Database,
    *,
    mother_project_id: int | None = None,
    sub_project_id: int | None = None,
) -> dict[str, Any]:
    with database.connect() as connection:
        if mother_project_id is not None:
            _get_mother_row(connection, mother_project_id)
            owner_clause = " AND r.mother_project_id = ?"
            owner_id = mother_project_id
        else:
            _get_sub_row(connection, sub_project_id)
            owner_clause = " AND r.sub_project_id = ?"
            owner_id = sub_project_id
        rows = connection.execute(
            _RECORD_SELECT
            + " WHERE r.workspace_id = ? AND "
            + _OWNER_ALIVE
            + owner_clause
            # House convention for child collections: reads as a diary.
            + " ORDER BY r.created_at ASC, r.id ASC",
            (WORKSPACE_ID, owner_id),
        ).fetchall()
        items = [_detail_from_row(connection, row) for row in rows]
    return {"items": items}


def get_execution_record(
    database: Database, record_id: int
) -> dict[str, Any]:
    with database.connect() as connection:
        return _detail(connection, record_id)


def update_execution_record(
    database: Database,
    record_id: int,
    *,
    revision: int,
    fields: dict[str, Any],
) -> dict[str, Any]:
    assignments: dict[str, Any] = {}
    if "record_type" in fields:
        assignments["record_type"] = _require_record_type(
            fields["record_type"]
        )
    if "actual_at" in fields:
        assignments["actual_at"] = _clean_actual_at(fields["actual_at"])
    if "result" in fields:
        assignments["result"] = _clean_result(fields["result"])
    for field in TEXT_FIELDS:
        if field in fields:
            assignments[field] = _clean_optional(fields[field])
    now = utc_now_iso()
    with database.transaction() as connection:
        _get_record_row(connection, record_id)  # 404 before CAS check
        set_sql = "".join(f"{field} = ?, " for field in assignments)
        cursor = connection.execute(
            f"""
            UPDATE execution_records
            SET {set_sql}revision = revision + 1, updated_at = ?
            WHERE id = ? AND workspace_id = ? AND revision = ?
            """,
            (*assignments.values(), now, record_id, WORKSPACE_ID, revision),
        )
        if cursor.rowcount == 0:
            raise ExecutionRecordError(409, "revision conflict")
        _log(connection, record_id=record_id, action="updated")
        detail = _detail(connection, record_id)
    return detail


# ---------------------------------------------------------------------------
# Delete: hard DELETE, there is no deleted_at column on this table
# ---------------------------------------------------------------------------


def delete_execution_record(
    database: Database, record_id: int, *, revision: int
) -> dict[str, Any]:
    with database.transaction() as connection:
        row = _get_record_row(connection, record_id)  # 404 before CAS check
        trace = row["record_type"]
        if row["title"]:
            trace += f" · {row['title']}"
        _log_on_owner(
            connection,
            row,
            action="execution_record_deleted",
            detail=trace,
        )
        cursor = connection.execute(
            """
            DELETE FROM execution_records
            WHERE id = ? AND workspace_id = ? AND revision = ?
            """,
            (record_id, WORKSPACE_ID, revision),
        )
        if cursor.rowcount == 0:
            # Rolls back the owner log row with it.
            raise ExecutionRecordError(409, "revision conflict")
        # activity_log and event_execution_records rows cascade away.
    return {"ok": True}


# ---------------------------------------------------------------------------
# Schedule event association (PRD 6.3 / 6.4): explicit, idempotent
# ---------------------------------------------------------------------------


def link_event(
    database: Database, record_id: int, *, event_id: int | None
) -> dict[str, Any]:
    if event_id is None:
        raise ExecutionRecordError(400, "event_id is required")
    now = utc_now_iso()
    with database.transaction() as connection:
        record = _get_record_row(connection, record_id)
        event = connection.execute(
            """
            SELECT id, mother_project_id, sub_project_id FROM schedule_events
            WHERE id = ? AND workspace_id = ?
            """,
            (event_id, WORKSPACE_ID),
        ).fetchone()
        if event is None:
            raise ExecutionRecordError(404, "event not found")
        # Primary ownership must be the SAME entity: a mother-owned record
        # takes only mother-direct events on that mother, a sub-owned record
        # only events on that sub. Both sides are XOR-constrained, so
        # comparing both columns is the whole rule.
        if (
            event["mother_project_id"] != record["mother_project_id"]
            or event["sub_project_id"] != record["sub_project_id"]
        ):
            raise ExecutionRecordError(
                400, "event must belong to the same project"
            )
        existing = connection.execute(
            """
            SELECT 1 FROM event_execution_records
            WHERE event_id = ? AND execution_record_id = ?
            """,
            (event_id, record_id),
        ).fetchone()
        created = existing is None
        if created:
            connection.execute(
                """
                INSERT INTO event_execution_records(
                    event_id, execution_record_id, workspace_id, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                (event_id, record_id, WORKSPACE_ID, now),
            )
        events = _linked_events(connection, record_id)
    return {"created": created, "linked_events": events}


def unlink_event(
    database: Database, record_id: int, *, event_id: int | None
) -> dict[str, Any]:
    if event_id is None:
        raise ExecutionRecordError(400, "event_id is required")
    with database.transaction() as connection:
        _get_record_row(connection, record_id)
        # Idempotent: deleting a non-existent association is a no-op.
        connection.execute(
            """
            DELETE FROM event_execution_records
            WHERE event_id = ? AND execution_record_id = ?
            """,
            (event_id, record_id),
        )
        events = _linked_events(connection, record_id)
    return {"linked_events": events}
