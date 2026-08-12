from __future__ import annotations

import re
from typing import Any

from studio.db import Database
from studio.timefmt import utc_now_iso

# Single-account Alpha: one user, one workspace, both seeded as id 1.
WORKSPACE_ID = 1
USER_ID = 1

MOTHER_LIFECYCLES = ("unsorted", "active", "paused", "ended", "archived")
CATEGORIES = ("personal", "creation_spread", "business", "unclassified")
END_REASONS = ("completed", "abandoned", "discontinued", "other")
SUB_TYPES = ("video", "xhs_post", "article", "asset_delivery", "other")
SUB_LIFECYCLES = (
    "candidate",
    "active",
    "completed",
    "paused",
    "abandoned",
    "archived",
)
PUBLISH_INTENTS = ("undecided", "planned", "not_planned")
REVIEW_STATUSES = ("none", "pending", "done", "skipped")

# Optional, nullable free-text fields editable on a mother project.
MOTHER_TEXT_FIELDS = (
    "topic",
    "creative_intent",
    "core_view",
    "target_audience",
    "narrative_direction",
    "default_column",
    "source_info",
    "test_environment",
    "conclusions",
    "risks",
    "uncertainties",
    "version_region",
    "next_step",
)

# Optional, nullable free-text fields editable on a sub-project.
SUB_TEXT_FIELDS = (
    "goal",
    "completion_criteria",
    "target_reader",
    "content_structure",
    "next_step",
)

# next_check_at is a LOCAL date ("the day she wants to look again"), never a
# UTC timestamp (PRD 4.3 / B.3).
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ProjectError(Exception):
    def __init__(self, status_code: int, detail: Any) -> None:
        super().__init__(str(detail))
        self.status_code = status_code
        self.detail = detail


def _revision_conflict(current: dict[str, Any]) -> ProjectError:
    return ProjectError(
        409,
        {
            "code": "revision_conflict",
            "message": "revision conflict",
            "current": current,
        },
    )


def _order_conflict(ordered_ids: list[int]) -> ProjectError:
    return ProjectError(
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


def _require_name(value: str | None, field: str = "name") -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        raise ProjectError(400, f"{field} is required")
    return cleaned


def _clean_optional(value: str | None) -> str | None:
    # Empty string from the client means "clear this field" -> NULL.
    cleaned = (value or "").strip()
    return cleaned or None


def _require_enum(value: Any, allowed: tuple[str, ...], field: str) -> str:
    if value not in allowed:
        raise ProjectError(
            400, f"{field} must be one of: {', '.join(allowed)}"
        )
    return value


def _clean_date(value: str | None, field: str = "next_check_at") -> str | None:
    cleaned = (value or "").strip()
    if not cleaned:
        return None
    if not DATE_PATTERN.match(cleaned):
        raise ProjectError(400, f"{field} must be YYYY-MM-DD")
    return cleaned


# ---------------------------------------------------------------------------
# Activity log (exactly one entity FK per row, same as inbox._log)
# ---------------------------------------------------------------------------


def _log(
    connection,
    *,
    action: str,
    detail: str | None = None,
    mother_project_id: int | None = None,
    sub_project_id: int | None = None,
    inbox_item_id: int | None = None,
) -> None:
    connection.execute(
        """
        INSERT INTO activity_log(
            workspace_id, actor_user_id,
            mother_project_id, sub_project_id, inbox_item_id,
            action, detail
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            WORKSPACE_ID,
            USER_ID,
            mother_project_id,
            sub_project_id,
            inbox_item_id,
            action,
            detail,
        ),
    )


# ---------------------------------------------------------------------------
# Row serialization
# ---------------------------------------------------------------------------


def _mother_fields(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "category": row["category"],
        "topic": row["topic"],
        "creative_intent": row["creative_intent"],
        "core_view": row["core_view"],
        "target_audience": row["target_audience"],
        "narrative_direction": row["narrative_direction"],
        "default_column": row["default_column"],
        "source_info": row["source_info"],
        "test_environment": row["test_environment"],
        "conclusions": row["conclusions"],
        "risks": row["risks"],
        "uncertainties": row["uncertainties"],
        "version_region": row["version_region"],
        "next_step": row["next_step"],
        "lifecycle": row["lifecycle"],
        "end_reason": row["end_reason"],
        "end_note": row["end_note"],
        "pause_reason": row["pause_reason"],
        "next_check_at": row["next_check_at"],
        "revision": row["revision"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _sub_summary(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "sub_type": row["sub_type"],
        "lifecycle": row["lifecycle"],
        "publish_intent": row["publish_intent"],
        "content_column": row["content_column"],
        "next_step": row["next_step"],
        "review_status": row["review_status"],
        "sort_order": row["sort_order"],
        "updated_at": row["updated_at"],
        "revision": row["revision"],
    }


def _sub_fields(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "mother_project_id": row["mother_project_id"],
        "name": row["name"],
        "sub_type": row["sub_type"],
        "lifecycle": row["lifecycle"],
        "publish_intent": row["publish_intent"],
        "content_column": row["content_column"],
        "goal": row["goal"],
        "completion_criteria": row["completion_criteria"],
        "target_reader": row["target_reader"],
        "content_structure": row["content_structure"],
        "next_step": row["next_step"],
        "review_status": row["review_status"],
        "pause_reason": row["pause_reason"],
        "next_check_at": row["next_check_at"],
        "abandon_reason": row["abandon_reason"],
        "sort_order": row["sort_order"],
        "revision": row["revision"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _checklist_entry(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "is_done": bool(row["is_done"]),
        "done_at": row["done_at"],
        "sort_order": row["sort_order"],
        "revision": row["revision"],
    }


# ---------------------------------------------------------------------------
# Row fetchers (connection level, raise 404 on miss)
# ---------------------------------------------------------------------------


def _get_mother_row(connection, project_id: int) -> Any:
    row = connection.execute(
        """
        SELECT * FROM mother_projects
        WHERE id = ? AND workspace_id = ? AND deleted_at IS NULL
        """,
        (project_id, WORKSPACE_ID),
    ).fetchone()
    if row is None:
        raise ProjectError(404, "project not found")
    return row


def _mother_detail(connection, project_id: int) -> dict[str, Any]:
    row = _get_mother_row(connection, project_id)
    subs = connection.execute(
        """
        SELECT * FROM sub_projects
        WHERE mother_project_id = ? AND deleted_at IS NULL
        ORDER BY sort_order ASC, id ASC
        """,
        (project_id,),
    ).fetchall()
    detail = _mother_fields(row)
    detail["subs"] = [_sub_summary(sub) for sub in subs]
    return detail


def _get_sub_row(connection, sub_id: int) -> Any:
    # A soft-deleted mother hides its sub-projects entirely.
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
        raise ProjectError(404, "sub-project not found")
    return row


def _sub_detail(connection, sub_id: int) -> dict[str, Any]:
    row = _get_sub_row(connection, sub_id)
    checklist = connection.execute(
        """
        SELECT * FROM checklist_items
        WHERE sub_project_id = ?
        ORDER BY sort_order ASC, id ASC
        """,
        (sub_id,),
    ).fetchall()
    mother = connection.execute(
        """
        SELECT id, name, lifecycle, category, default_column
        FROM mother_projects WHERE id = ?
        """,
        (row["mother_project_id"],),
    ).fetchone()
    detail = _sub_fields(row)
    detail["checklist"] = [_checklist_entry(item) for item in checklist]
    detail["mother"] = {
        "id": mother["id"],
        "name": mother["name"],
        "lifecycle": mother["lifecycle"],
        "category": mother["category"],
        "default_column": mother["default_column"],
    }
    return detail


def _count_active_subs(connection, mother_id: int) -> int:
    row = connection.execute(
        """
        SELECT COUNT(*) AS n FROM sub_projects
        WHERE mother_project_id = ? AND deleted_at IS NULL
          AND lifecycle = 'active'
        """,
        (mother_id,),
    ).fetchone()
    return int(row["n"])


# ---------------------------------------------------------------------------
# Insert helpers shared by create / copy / convert / fast-track
# ---------------------------------------------------------------------------


def _insert_mother(
    connection,
    *,
    name: str,
    category: str,
    text_values: dict[str, Any],
    now: str,
) -> int:
    cursor = connection.execute(
        """
        INSERT INTO mother_projects(
            workspace_id, created_by, name, category,
            topic, creative_intent, core_view, target_audience,
            narrative_direction, default_column, source_info,
            test_environment, conclusions, risks, uncertainties,
            version_region, next_step,
            lifecycle, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                  'unsorted', ?, ?)
        """,
        (
            WORKSPACE_ID,
            USER_ID,
            name,
            category,
            text_values.get("topic"),
            text_values.get("creative_intent"),
            text_values.get("core_view"),
            text_values.get("target_audience"),
            text_values.get("narrative_direction"),
            text_values.get("default_column"),
            text_values.get("source_info"),
            text_values.get("test_environment"),
            text_values.get("conclusions"),
            text_values.get("risks"),
            text_values.get("uncertainties"),
            text_values.get("version_region"),
            text_values.get("next_step"),
            now,
            now,
        ),
    )
    return int(cursor.lastrowid)


def _next_sub_sort_order(connection, mother_id: int) -> int:
    row = connection.execute(
        """
        SELECT COALESCE(MAX(sort_order) + 1, 0) AS next_order
        FROM sub_projects
        WHERE mother_project_id = ? AND deleted_at IS NULL
        """,
        (mother_id,),
    ).fetchone()
    return int(row["next_order"])


def _insert_sub(
    connection,
    *,
    mother_id: int,
    name: str,
    sub_type: str,
    lifecycle: str,
    publish_intent: str,
    content_column: str,
    review_status: str,
    text_values: dict[str, Any],
    now: str,
) -> int:
    cursor = connection.execute(
        """
        INSERT INTO sub_projects(
            workspace_id, created_by, mother_project_id, name, sub_type,
            lifecycle, publish_intent, content_column,
            goal, completion_criteria, target_reader, content_structure,
            next_step, review_status, sort_order, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            WORKSPACE_ID,
            USER_ID,
            mother_id,
            name,
            sub_type,
            lifecycle,
            publish_intent,
            content_column,
            text_values.get("goal"),
            text_values.get("completion_criteria"),
            text_values.get("target_reader"),
            text_values.get("content_structure"),
            text_values.get("next_step"),
            review_status,
            _next_sub_sort_order(connection, mother_id),
            now,
            now,
        ),
    )
    return int(cursor.lastrowid)


def _auto_activate_mother(
    connection, mother_id: int, sub_id: int, now: str
) -> None:
    # PRD 4.1: the single automatic linkage — starting a sub-project pulls an
    # unsorted mother into 'active'. One direction only, nothing else.
    connection.execute(
        """
        UPDATE mother_projects
        SET lifecycle = 'active', revision = revision + 1, updated_at = ?
        WHERE id = ? AND deleted_at IS NULL
        """,
        (now, mother_id),
    )
    _log(
        connection,
        mother_project_id=mother_id,
        action="auto_activated",
        detail=f"unsorted→active by sub #{sub_id}",
    )


# ---------------------------------------------------------------------------
# Mother projects
# ---------------------------------------------------------------------------


def list_projects(
    database: Database,
    *,
    lifecycle: str | None = None,
    category: str | None = None,
) -> dict[str, Any]:
    lifecycle = lifecycle or None
    category = category or None
    if lifecycle is not None:
        _require_enum(lifecycle, MOTHER_LIFECYCLES, "lifecycle")
    if category is not None:
        _require_enum(category, CATEGORIES, "category")
    with database.connect() as connection:
        query = (
            "SELECT * FROM mother_projects "
            "WHERE workspace_id = ? AND deleted_at IS NULL"
        )
        params: list[Any] = [WORKSPACE_ID]
        if lifecycle is not None:
            query += " AND lifecycle = ?"
            params.append(lifecycle)
        if category is not None:
            query += " AND category = ?"
            params.append(category)
        query += " ORDER BY updated_at DESC, id DESC"
        rows = connection.execute(query, params).fetchall()

        sub_counts: dict[int, dict[str, int]] = {}
        for row in connection.execute(
            """
            SELECT mother_project_id AS mid,
                   COUNT(*) AS total,
                   SUM(CASE WHEN lifecycle = 'active' THEN 1 ELSE 0 END)
                       AS active,
                   SUM(CASE WHEN lifecycle = 'candidate' THEN 1 ELSE 0 END)
                       AS candidate,
                   SUM(CASE WHEN lifecycle = 'completed' THEN 1 ELSE 0 END)
                       AS completed
            FROM sub_projects
            WHERE workspace_id = ? AND deleted_at IS NULL
            GROUP BY mother_project_id
            """,
            (WORKSPACE_ID,),
        ).fetchall():
            sub_counts[row["mid"]] = {
                "total": int(row["total"]),
                "active": int(row["active"]),
                "candidate": int(row["candidate"]),
                "completed": int(row["completed"]),
            }

        # Full-scope counts: never narrowed by the filter parameters.
        lifecycle_counts = {
            row["lifecycle"]: int(row["n"])
            for row in connection.execute(
                """
                SELECT lifecycle, COUNT(*) AS n FROM mother_projects
                WHERE workspace_id = ? AND deleted_at IS NULL
                GROUP BY lifecycle
                """,
                (WORKSPACE_ID,),
            ).fetchall()
        }
        unclassified = int(
            connection.execute(
                """
                SELECT COUNT(*) AS n FROM mother_projects
                WHERE workspace_id = ? AND deleted_at IS NULL
                  AND category = 'unclassified'
                """,
                (WORKSPACE_ID,),
            ).fetchone()["n"]
        )
        active_subs = int(
            connection.execute(
                """
                SELECT COUNT(*) AS n
                FROM sub_projects s
                JOIN mother_projects m ON m.id = s.mother_project_id
                WHERE s.workspace_id = ? AND s.deleted_at IS NULL
                  AND m.deleted_at IS NULL AND s.lifecycle = 'active'
                """,
                (WORKSPACE_ID,),
            ).fetchone()["n"]
        )

    items = []
    for row in rows:
        items.append(
            {
                "id": row["id"],
                "name": row["name"],
                "category": row["category"],
                "lifecycle": row["lifecycle"],
                "end_reason": row["end_reason"],
                "next_step": row["next_step"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "revision": row["revision"],
                "sub_counts": sub_counts.get(
                    row["id"],
                    {"total": 0, "active": 0, "candidate": 0, "completed": 0},
                ),
            }
        )
    return {
        "items": items,
        "counts": {
            "unsorted": lifecycle_counts.get("unsorted", 0),
            "active": lifecycle_counts.get("active", 0),
            "paused": lifecycle_counts.get("paused", 0),
            "ended": lifecycle_counts.get("ended", 0),
            "archived": lifecycle_counts.get("archived", 0),
            "unclassified": unclassified,
        },
        "concurrency": {
            # PRD 4.4: concurrency counts only lifecycle = 'active'.
            "active_mothers": lifecycle_counts.get("active", 0),
            "active_subs": active_subs,
        },
    }


def create_project(
    database: Database,
    *,
    name: str | None,
    category: str | None,
    extras: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cleaned_name = _require_name(name)
    _require_enum(category, CATEGORIES, "category")
    provided = extras or {}
    text_values = {
        field: _clean_optional(provided.get(field))
        for field in MOTHER_TEXT_FIELDS
    }
    now = utc_now_iso()
    with database.transaction() as connection:
        project_id = _insert_mother(
            connection,
            name=cleaned_name,
            category=category,
            text_values=text_values,
            now=now,
        )
        _log(connection, mother_project_id=project_id, action="created")
        detail = _mother_detail(connection, project_id)
    return detail


def get_project(database: Database, project_id: int) -> dict[str, Any]:
    with database.connect() as connection:
        return _mother_detail(connection, project_id)


def update_project(
    database: Database,
    project_id: int,
    *,
    revision: int,
    fields: dict[str, Any],
) -> dict[str, Any]:
    assignments: dict[str, Any] = {}
    if "name" in fields:
        assignments["name"] = _require_name(fields["name"])
    if "category" in fields:
        assignments["category"] = _require_enum(
            fields["category"], CATEGORIES, "category"
        )
    for field in MOTHER_TEXT_FIELDS:
        if field in fields:
            assignments[field] = _clean_optional(fields[field])
    now = utc_now_iso()
    with database.transaction() as connection:
        current = _get_mother_row(connection, project_id)  # 404 before CAS check
        set_sql = "".join(f"{field} = ?, " for field in assignments)
        cursor = connection.execute(
            f"""
            UPDATE mother_projects
            SET {set_sql}revision = revision + 1, updated_at = ?
            WHERE id = ? AND workspace_id = ?
              AND deleted_at IS NULL AND revision = ?
            """,
            (*assignments.values(), now, project_id, WORKSPACE_ID, revision),
        )
        if cursor.rowcount == 0:
            raise _revision_conflict(_mother_detail(connection, current["id"]))
        _log(connection, mother_project_id=project_id, action="updated")
        detail = _mother_detail(connection, project_id)
    return detail


def change_project_lifecycle(
    database: Database,
    project_id: int,
    *,
    revision: int,
    lifecycle: str | None,
    end_reason: str | None = None,
    end_note: str | None = None,
    pause_reason: str | None = None,
    next_check_at: str | None = None,
) -> dict[str, Any]:
    _require_enum(lifecycle, MOTHER_LIFECYCLES, "lifecycle")
    if end_reason:
        _require_enum(end_reason, END_REASONS, "end_reason")
    checked_date = _clean_date(next_check_at)
    now = utc_now_iso()
    with database.transaction() as connection:
        row = _get_mother_row(connection, project_id)
        if row["revision"] != revision:
            raise _revision_conflict(_mother_detail(connection, project_id))
        old = row["lifecycle"]
        new_end_reason = None
        new_end_note = None
        new_pause_reason = None
        new_next_check = None
        if lifecycle == "ended":
            if old != "ended" and not end_reason:
                raise ProjectError(
                    400, "end_reason is required when ending a project"
                )
            new_end_reason = end_reason or row["end_reason"]
            new_end_note = (
                row["end_note"]
                if old == "ended" and end_note is None
                else _clean_optional(end_note)
            )
        if lifecycle == "paused":
            new_pause_reason = (
                row["pause_reason"]
                if old == "paused" and pause_reason is None
                else _clean_optional(pause_reason)
            )
            new_next_check = (
                row["next_check_at"]
                if old == "paused" and next_check_at is None
                else checked_date
            )
        intended_state = (
            lifecycle,
            new_end_reason,
            new_end_note,
            new_pause_reason,
            new_next_check,
        )
        current_state = (
            old,
            row["end_reason"],
            row["end_note"],
            row["pause_reason"],
            row["next_check_at"],
        )
        if current_state == intended_state:
            # A retry is idempotent only when both revision and the complete
            # intended post-state match. Auxiliary fields are never ignored.
            detail = _mother_detail(connection, project_id)
            detail["active_subs"] = _count_active_subs(connection, project_id)
            return detail
        cursor = connection.execute(
            """
            UPDATE mother_projects
            SET lifecycle = ?, end_reason = ?, end_note = ?,
                pause_reason = ?, next_check_at = ?,
                revision = revision + 1, updated_at = ?
            WHERE id = ? AND workspace_id = ?
              AND deleted_at IS NULL AND revision = ?
            """,
            (
                lifecycle,
                new_end_reason,
                new_end_note,
                new_pause_reason,
                new_next_check,
                now,
                project_id,
                WORKSPACE_ID,
                revision,
            ),
        )
        if cursor.rowcount == 0:
            raise _revision_conflict(_mother_detail(connection, project_id))
        _log(
            connection,
            mother_project_id=project_id,
            action="lifecycle_changed",
            detail=f"{old}→{lifecycle}",
        )
        if lifecycle == "archived":
            # PRD 4.2: archiving a mother archives its sub-projects with it.
            sub_rows = connection.execute(
                """
                SELECT id, lifecycle FROM sub_projects
                WHERE mother_project_id = ? AND deleted_at IS NULL
                  AND lifecycle != 'archived'
                """,
                (project_id,),
            ).fetchall()
            for sub in sub_rows:
                connection.execute(
                    """
                    UPDATE sub_projects
                    SET lifecycle = 'archived', pause_reason = NULL,
                        next_check_at = NULL, abandon_reason = NULL,
                        revision = revision + 1, updated_at = ?
                    WHERE id = ?
                    """,
                    (now, sub["id"]),
                )
                _log(
                    connection,
                    sub_project_id=sub["id"],
                    action="lifecycle_changed",
                    detail=f"{sub['lifecycle']}→archived",
                )
        detail = _mother_detail(connection, project_id)
        detail["active_subs"] = _count_active_subs(connection, project_id)
    return detail


def copy_project(database: Database, project_id: int) -> dict[str, Any]:
    now = utc_now_iso()
    with database.transaction() as connection:
        row = _get_mother_row(connection, project_id)
        text_values = {field: row[field] for field in MOTHER_TEXT_FIELDS}
        new_id = _insert_mother(
            connection,
            name=row["name"] + "（副本）",
            category=row["category"],
            text_values=text_values,
            now=now,
        )
        _log(
            connection,
            mother_project_id=new_id,
            action="copied",
            detail=f"from #{project_id}",
        )
        detail = _mother_detail(connection, new_id)
    return detail


def delete_project(
    database: Database, project_id: int, *, revision: int
) -> dict[str, Any]:
    now = utc_now_iso()
    with database.transaction() as connection:
        _get_mother_row(connection, project_id)
        cursor = connection.execute(
            """
            UPDATE mother_projects
            SET deleted_at = ?, revision = revision + 1, updated_at = ?
            WHERE id = ? AND workspace_id = ?
              AND deleted_at IS NULL AND revision = ?
            """,
            (now, now, project_id, WORKSPACE_ID, revision),
        )
        if cursor.rowcount == 0:
            raise _revision_conflict(_mother_detail(connection, project_id))
        _log(connection, mother_project_id=project_id, action="soft_deleted")
    return {"ok": True}


# ---------------------------------------------------------------------------
# Sub-projects
# ---------------------------------------------------------------------------


def create_sub_project(
    database: Database,
    project_id: int,
    *,
    name: str | None,
    sub_type: str | None,
    extras: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cleaned_name = _require_name(name)
    _require_enum(sub_type, SUB_TYPES, "sub_type")
    provided = extras or {}
    text_values = {
        field: _clean_optional(provided.get(field))
        for field in SUB_TEXT_FIELDS
    }
    requested_column = _clean_optional(provided.get("content_column"))
    now = utc_now_iso()
    with database.transaction() as connection:
        mother = _get_mother_row(connection, project_id)
        content_column = (
            requested_column or mother["default_column"] or "special"
        )
        sub_id = _insert_sub(
            connection,
            mother_id=project_id,
            name=cleaned_name,
            sub_type=sub_type,
            lifecycle="candidate",
            publish_intent="undecided",
            content_column=content_column,
            review_status="none",
            text_values=text_values,
            now=now,
        )
        _log(connection, sub_project_id=sub_id, action="created")
        detail = _sub_detail(connection, sub_id)
    return detail


def get_sub_project(database: Database, sub_id: int) -> dict[str, Any]:
    with database.connect() as connection:
        detail = _sub_detail(connection, sub_id)
        # Additive platform-version block (PRD 7.4): summaries + derived
        # publish progress, on the detail endpoint only — the mother's subs
        # list stays lightweight. Local import; platform_versions never
        # imports projects.
        from studio.platform_versions import sub_project_publish_summary

        versions, progress = sub_project_publish_summary(connection, sub_id)
        detail["platform_versions"] = versions
        detail["publish_progress"] = progress
    return detail


def update_sub_project(
    database: Database,
    sub_id: int,
    *,
    revision: int,
    fields: dict[str, Any],
) -> dict[str, Any]:
    assignments: dict[str, Any] = {}
    if "name" in fields:
        assignments["name"] = _require_name(fields["name"])
    if "sub_type" in fields:
        assignments["sub_type"] = _require_enum(
            fields["sub_type"], SUB_TYPES, "sub_type"
        )
    if "publish_intent" in fields:
        assignments["publish_intent"] = _require_enum(
            fields["publish_intent"], PUBLISH_INTENTS, "publish_intent"
        )
    if "review_status" in fields:
        # Manual review-status edits are the legitimate entry point (PRD 8.4).
        assignments["review_status"] = _require_enum(
            fields["review_status"], REVIEW_STATUSES, "review_status"
        )
    if "content_column" in fields:
        # content_column is NOT NULL in the schema; no clear-to-NULL here.
        assignments["content_column"] = _require_name(
            fields["content_column"], "content_column"
        )
    for field in SUB_TEXT_FIELDS:
        if field in fields:
            assignments[field] = _clean_optional(fields[field])
    now = utc_now_iso()
    with database.transaction() as connection:
        current = _get_sub_row(connection, sub_id)  # 404 before CAS check
        set_sql = "".join(f"{field} = ?, " for field in assignments)
        cursor = connection.execute(
            f"""
            UPDATE sub_projects
            SET {set_sql}revision = revision + 1, updated_at = ?
            WHERE id = ? AND deleted_at IS NULL AND revision = ?
            """,
            (*assignments.values(), now, sub_id, revision),
        )
        if cursor.rowcount == 0:
            raise _revision_conflict(_sub_detail(connection, current["id"]))
        _log(connection, sub_project_id=sub_id, action="updated")
        detail = _sub_detail(connection, sub_id)
    return detail


def change_sub_lifecycle(
    database: Database,
    sub_id: int,
    *,
    revision: int,
    lifecycle: str | None,
    pause_reason: str | None = None,
    next_check_at: str | None = None,
    abandon_reason: str | None = None,
) -> dict[str, Any]:
    _require_enum(lifecycle, SUB_LIFECYCLES, "lifecycle")
    checked_date = _clean_date(next_check_at)
    now = utc_now_iso()
    with database.transaction() as connection:
        row = _get_sub_row(connection, sub_id)
        mother = connection.execute(
            "SELECT * FROM mother_projects WHERE id = ?",
            (row["mother_project_id"],),
        ).fetchone()
        old = row["lifecycle"]
        new_pause_reason = None
        new_next_check = None
        new_abandon_reason = None
        if lifecycle == "paused":
            new_pause_reason = (
                row["pause_reason"]
                if old == "paused" and pause_reason is None
                else _clean_optional(pause_reason)
            )
            new_next_check = (
                row["next_check_at"]
                if old == "paused" and next_check_at is None
                else checked_date
            )
        if lifecycle == "abandoned":
            new_abandon_reason = (
                row["abandon_reason"]
                if old == "abandoned" and abandon_reason is None
                else _clean_optional(abandon_reason)
            )
        if row["revision"] != revision:
            raise _revision_conflict(_sub_detail(connection, sub_id))
        intended_state = (
            lifecycle,
            new_pause_reason,
            new_next_check,
            new_abandon_reason,
        )
        current_state = (
            old,
            row["pause_reason"],
            row["next_check_at"],
            row["abandon_reason"],
        )
        if current_state == intended_state:
            detail = _sub_detail(connection, sub_id)
            detail["mother_lifecycle"] = mother["lifecycle"]
            return detail
        # review_status deliberately untouched — completing a sub-project must
        # not manufacture review debt (PRD 8.4).
        cursor = connection.execute(
            """
            UPDATE sub_projects
            SET lifecycle = ?, pause_reason = ?, next_check_at = ?,
                abandon_reason = ?, revision = revision + 1, updated_at = ?
            WHERE id = ? AND deleted_at IS NULL AND revision = ?
            """,
            (
                lifecycle,
                new_pause_reason,
                new_next_check,
                new_abandon_reason,
                now,
                sub_id,
                revision,
            ),
        )
        if cursor.rowcount == 0:
            raise _revision_conflict(_sub_detail(connection, sub_id))
        _log(
            connection,
            sub_project_id=sub_id,
            action="lifecycle_changed",
            detail=f"{old}→{lifecycle}",
        )
        mother_lifecycle = mother["lifecycle"]
        if lifecycle == "active" and mother["lifecycle"] == "unsorted":
            _auto_activate_mother(connection, mother["id"], sub_id, now)
            mother_lifecycle = "active"
        detail = _sub_detail(connection, sub_id)
        detail["mother_lifecycle"] = mother_lifecycle
    return detail


def copy_sub_project(database: Database, sub_id: int) -> dict[str, Any]:
    now = utc_now_iso()
    with database.transaction() as connection:
        row = _get_sub_row(connection, sub_id)
        text_values = {field: row[field] for field in SUB_TEXT_FIELDS}
        new_id = _insert_sub(
            connection,
            mother_id=row["mother_project_id"],
            name=row["name"] + "（副本）",
            sub_type=row["sub_type"],
            lifecycle="candidate",
            publish_intent=row["publish_intent"],
            content_column=row["content_column"],
            review_status="none",
            text_values=text_values,
            now=now,
        )
        checklist = connection.execute(
            """
            SELECT title FROM checklist_items
            WHERE sub_project_id = ?
            ORDER BY sort_order ASC, id ASC
            """,
            (sub_id,),
        ).fetchall()
        for index, item in enumerate(checklist):
            # Copied checklist starts fresh: is_done = 0, done_at = NULL.
            connection.execute(
                """
                INSERT INTO checklist_items(
                    workspace_id, created_by, sub_project_id, title,
                    is_done, sort_order, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 0, ?, ?, ?)
                """,
                (WORKSPACE_ID, USER_ID, new_id, item["title"], index, now, now),
            )
        _log(
            connection,
            sub_project_id=new_id,
            action="copied",
            detail=f"from #{sub_id}",
        )
        detail = _sub_detail(connection, new_id)
    return detail


def reorder_sub_projects(
    database: Database,
    project_id: int,
    *,
    ordered_ids: list[int] | None,
    expected_ordered_ids: list[int] | None,
) -> dict[str, Any]:
    if ordered_ids is None:
        raise ProjectError(400, "ordered_ids is required")
    if expected_ordered_ids is None:
        raise ProjectError(400, "expected_ordered_ids is required")
    if len(expected_ordered_ids) != len(set(expected_ordered_ids)):
        raise ProjectError(400, "expected_ordered_ids must not contain duplicates")
    now = utc_now_iso()
    with database.transaction() as connection:
        _get_mother_row(connection, project_id)
        current_order = [
            row["id"]
            for row in connection.execute(
                """
                SELECT id FROM sub_projects
                WHERE mother_project_id = ? AND deleted_at IS NULL
                ORDER BY sort_order ASC, id ASC
                """,
                (project_id,),
            ).fetchall()
        ]
        if expected_ordered_ids != current_order:
            raise _order_conflict(current_order)
        if len(ordered_ids) != len(current_order) or set(ordered_ids) != set(
            current_order
        ):
            raise ProjectError(
                400,
                "ordered_ids must match the project's sub-project ids exactly",
            )
        for index, sub_id in enumerate(ordered_ids):
            connection.execute(
                """
                UPDATE sub_projects SET sort_order = ?, updated_at = ?
                WHERE id = ?
                """,
                (index, now, sub_id),
            )
    return {"ok": True}


# ---------------------------------------------------------------------------
# Checklist (no activity log by design — noise)
# ---------------------------------------------------------------------------


def _get_checklist_row(connection, item_id: int) -> Any:
    row = connection.execute(
        """
        SELECT c.* FROM checklist_items c
        JOIN sub_projects s ON s.id = c.sub_project_id
        JOIN mother_projects m ON m.id = s.mother_project_id
        WHERE c.id = ? AND c.workspace_id = ?
          AND s.deleted_at IS NULL AND m.deleted_at IS NULL
        """,
        (item_id, WORKSPACE_ID),
    ).fetchone()
    if row is None:
        raise ProjectError(404, "checklist item not found")
    return row


def create_checklist_item(
    database: Database, sub_id: int, *, title: str | None
) -> dict[str, Any]:
    cleaned = _require_name(title, "title")
    now = utc_now_iso()
    with database.transaction() as connection:
        _get_sub_row(connection, sub_id)
        next_order = int(
            connection.execute(
                """
                SELECT COALESCE(MAX(sort_order) + 1, 0) AS next_order
                FROM checklist_items WHERE sub_project_id = ?
                """,
                (sub_id,),
            ).fetchone()["next_order"]
        )
        cursor = connection.execute(
            """
            INSERT INTO checklist_items(
                workspace_id, created_by, sub_project_id, title,
                is_done, sort_order, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 0, ?, ?, ?)
            """,
            (WORKSPACE_ID, USER_ID, sub_id, cleaned, next_order, now, now),
        )
        row = connection.execute(
            "SELECT * FROM checklist_items WHERE id = ?",
            (cursor.lastrowid,),
        ).fetchone()
    return _checklist_entry(row)


def update_checklist_item(
    database: Database,
    item_id: int,
    *,
    revision: int,
    fields: dict[str, Any],
) -> dict[str, Any]:
    assignments: dict[str, Any] = {}
    if "title" in fields:
        assignments["title"] = _require_name(fields["title"], "title")
    now = utc_now_iso()
    with database.transaction() as connection:
        current = _get_checklist_row(connection, item_id)
        if current["revision"] != revision:
            raise _revision_conflict(_checklist_entry(current))
        if fields.get("is_done") is not None:
            done = bool(fields["is_done"])
            assignments["is_done"] = 1 if done else 0
            assignments["done_at"] = now if done else None
        if assignments:
            set_sql = ", ".join(f"{field} = ?" for field in assignments)
            cursor = connection.execute(
                f"""
                UPDATE checklist_items
                SET {set_sql}, revision = revision + 1, updated_at = ?
                WHERE id = ? AND revision = ?
                """,
                (*assignments.values(), now, item_id, revision),
            )
            if cursor.rowcount == 0:
                fresh = _get_checklist_row(connection, item_id)
                raise _revision_conflict(_checklist_entry(fresh))
        row = connection.execute(
            "SELECT * FROM checklist_items WHERE id = ?", (item_id,)
        ).fetchone()
    return _checklist_entry(row)


def delete_checklist_item(
    database: Database, item_id: int, *, revision: int
) -> dict[str, Any]:
    with database.transaction() as connection:
        current = _get_checklist_row(connection, item_id)
        cursor = connection.execute(
            "DELETE FROM checklist_items WHERE id = ? AND revision = ?",
            (item_id, revision),
        )
        if cursor.rowcount == 0:
            raise _revision_conflict(_checklist_entry(current))
    return {"ok": True}


def reorder_checklist(
    database: Database,
    sub_id: int,
    *,
    ordered_ids: list[int] | None,
    expected_ordered_ids: list[int] | None,
) -> dict[str, Any]:
    if ordered_ids is None:
        raise ProjectError(400, "ordered_ids is required")
    if expected_ordered_ids is None:
        raise ProjectError(400, "expected_ordered_ids is required")
    if len(expected_ordered_ids) != len(set(expected_ordered_ids)):
        raise ProjectError(400, "expected_ordered_ids must not contain duplicates")
    now = utc_now_iso()
    with database.transaction() as connection:
        _get_sub_row(connection, sub_id)
        current_order = [
            row["id"]
            for row in connection.execute(
                """
                SELECT id FROM checklist_items WHERE sub_project_id = ?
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
            raise ProjectError(
                400, "ordered_ids must match the checklist item ids exactly"
            )
        for index, item_id in enumerate(ordered_ids):
            connection.execute(
                """
                UPDATE checklist_items SET sort_order = ?, updated_at = ?
                WHERE id = ?
                """,
                (index, now, item_id),
            )
    return {"ok": True}


# ---------------------------------------------------------------------------
# Inbox conversion (PRD 9.1) and fast track (PRD 2.6 / 9.5 / 9.6).
# These operate on inbox_items directly; inbox.py stays untouched.
# ---------------------------------------------------------------------------


def _get_pending_inbox_item(connection, item_id: int) -> Any:
    row = connection.execute(
        "SELECT * FROM inbox_items WHERE id = ? AND workspace_id = ?",
        (item_id, WORKSPACE_ID),
    ).fetchone()
    if row is None:
        raise ProjectError(404, "inbox item not found")
    if row["status"] != "pending":
        raise ProjectError(409, "only pending items can be converted")
    return row


def _inbox_source_info(item: Any) -> str | None:
    # Keep the inbox context on the new mother project: source, first
    # reaction and links, one line each, skipping empty parts.
    lines = []
    source = (item["source"] or "").strip()
    if source:
        lines.append(f"来自收件箱（{source}）")
    first_reaction = (item["first_reaction"] or "").strip()
    if first_reaction:
        lines.append(f"第一反应：{first_reaction}")
    links = (item["links"] or "").strip()
    if links:
        lines.append(f"链接：{links}")
    return "\n".join(lines) or None


def _mark_item_converted(
    connection, item_id: int, mother_id: int, via: str, now: str
) -> None:
    connection.execute(
        """
        UPDATE inbox_items
        SET status = 'converted', converted_mother_project_id = ?,
            converted_via = ?, updated_at = ?
        WHERE id = ?
        """,
        (mother_id, via, now, item_id),
    )
    _log(
        connection,
        inbox_item_id=item_id,
        action="converted",
        detail=f"→ mother #{mother_id}",
    )


def convert_inbox_item(
    database: Database,
    item_id: int,
    *,
    category: str | None,
    name: str | None = None,
) -> dict[str, Any]:
    _require_enum(category, CATEGORIES, "category")
    cleaned_name = _require_name(name) if name is not None else None
    now = utc_now_iso()
    with database.transaction() as connection:
        item = _get_pending_inbox_item(connection, item_id)
        text_values: dict[str, Any] = {}
        text_values["source_info"] = _inbox_source_info(item)
        mother_id = _insert_mother(
            connection,
            name=cleaned_name or item["title"],
            category=category,
            text_values=text_values,
            now=now,
        )
        _mark_item_converted(connection, item_id, mother_id, "standard", now)
        _log(
            connection,
            mother_project_id=mother_id,
            action="created",
            detail=f"from inbox #{item_id}",
        )
        detail = _mother_detail(connection, mother_id)
    return {"mother_project": detail}


def _fast_track_core(
    connection,
    *,
    name: str,
    sub_type: str,
    mother_project_id: int | None,
    lifecycle: str,
    source_info: str | None,
    inbox_item_id: int | None,
    now: str,
) -> tuple[int, int]:
    if mother_project_id is not None:
        mother = _get_mother_row(connection, mother_project_id)
        mother_id = int(mother["id"])
        default_column = mother["default_column"]
        mother_lifecycle = mother["lifecycle"]
    else:
        # Minimal mother: same name, transitional category, unsorted.
        mother_id = _insert_mother(
            connection,
            name=name,
            category="unclassified",
            text_values={"source_info": source_info},
            now=now,
        )
        _log(
            connection,
            mother_project_id=mother_id,
            action="created",
            detail=(
                f"from inbox #{inbox_item_id}"
                if inbox_item_id is not None
                else None
            ),
        )
        default_column = None
        mother_lifecycle = "unsorted"
    sub_id = _insert_sub(
        connection,
        mother_id=mother_id,
        name=name,
        sub_type=sub_type,
        lifecycle=lifecycle,
        publish_intent="undecided",
        content_column=default_column or "special",
        review_status="none",
        text_values={},
        now=now,
    )
    _log(connection, sub_project_id=sub_id, action="created")
    # Fast track goes through the exact same activation linkage — it never
    # gets a special state machine (PRD 9.5).
    if lifecycle == "active" and mother_lifecycle == "unsorted":
        _auto_activate_mother(connection, mother_id, sub_id, now)
    return mother_id, sub_id


def fast_track_inbox_item(
    database: Database,
    item_id: int,
    *,
    name: str | None,
    sub_type: str | None,
    mother_project_id: int | None = None,
    lifecycle: str | None = None,
    deadline: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cleaned_name = _require_name(name)
    _require_enum(sub_type, SUB_TYPES, "sub_type")
    final_lifecycle = lifecycle if lifecycle is not None else "active"
    _require_enum(final_lifecycle, SUB_LIFECYCLES, "lifecycle")
    now = utc_now_iso()
    with database.transaction() as connection:
        item = _get_pending_inbox_item(connection, item_id)
        mother_id, sub_id = _fast_track_core(
            connection,
            name=cleaned_name,
            sub_type=sub_type,
            mother_project_id=mother_project_id,
            lifecycle=final_lifecycle,
            source_info=_inbox_source_info(item),
            inbox_item_id=item_id,
            now=now,
        )
        deadline_event = None
        if deadline is not None:
            # Same transaction: an invalid deadline rolls the whole fast
            # track back. Local import; schedule never imports projects.
            from studio.schedule import create_fast_track_deadline

            deadline_event = create_fast_track_deadline(
                connection, sub_project_id=sub_id, payload=deadline, now=now
            )
        _mark_item_converted(connection, item_id, mother_id, "fast_track", now)
        mother_detail = _mother_detail(connection, mother_id)
        sub_detail = _sub_detail(connection, sub_id)
    return {
        "mother_project": mother_detail,
        "sub_project": sub_detail,
        "deadline_event": deadline_event,
    }


def fast_track_create(
    database: Database,
    *,
    name: str | None,
    sub_type: str | None,
    mother_project_id: int | None = None,
    lifecycle: str | None = None,
    deadline: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cleaned_name = _require_name(name)
    _require_enum(sub_type, SUB_TYPES, "sub_type")
    final_lifecycle = lifecycle if lifecycle is not None else "active"
    _require_enum(final_lifecycle, SUB_LIFECYCLES, "lifecycle")
    now = utc_now_iso()
    with database.transaction() as connection:
        mother_id, sub_id = _fast_track_core(
            connection,
            name=cleaned_name,
            sub_type=sub_type,
            mother_project_id=mother_project_id,
            lifecycle=final_lifecycle,
            source_info=None,
            inbox_item_id=None,
            now=now,
        )
        deadline_event = None
        if deadline is not None:
            # Same transaction: an invalid deadline rolls the whole fast
            # track back. Local import; schedule never imports projects.
            from studio.schedule import create_fast_track_deadline

            deadline_event = create_fast_track_deadline(
                connection, sub_project_id=sub_id, payload=deadline, now=now
            )
        mother_detail = _mother_detail(connection, mother_id)
        sub_detail = _sub_detail(connection, sub_id)
    return {
        "mother_project": mother_detail,
        "sub_project": sub_detail,
        "deadline_event": deadline_event,
    }
