from __future__ import annotations

import re
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from studio.db import Database
from studio.timefmt import iso_z, utc_now_iso

# Single-account Alpha: one user, one workspace, both seeded as id 1.
WORKSPACE_ID = 1
USER_ID = 1

EVENT_TYPES = ("execution", "deadline", "publish", "review")
TIME_MODES = ("datetime", "all_day", "fuzzy")
FUZZY_TYPES = ("week", "month", "weekend")
EVENT_STATUSES = ("planned", "done", "cancelled", "missed", "superseded")
# 'superseded' is only ever written by the postpone path (PRD 5.1).
MANUAL_STATUSES = ("planned", "done", "cancelled", "missed")
BATCH_STATUSES = ("cancelled", "missed")
OFFSET_KINDS = ("d7", "d3", "d1", "day_of", "custom")
PRESET_OFFSET_DAYS = {"d7": 7, "d3": 3, "d1": 1, "day_of": 0}
# Preset reminders fire at 09:00 of the target day IN THE EVENT TIMEZONE.
PRESET_REMINDER_LOCAL_TIME = time(9, 0, 0)

DEFAULT_EVENT_TIMEZONE = "Asia/Shanghai"
# "Paused projects reaching their check date" uses her home calendar day
# (PRD 6.2), independent of per-event timezones.
OVERVIEW_TIMEZONE = "Asia/Shanghai"

DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
UTC_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

# Presence of any of these keys in a PATCH payload means "replace the whole
# time representation" (B.3 tri-state time is one atomic group).
TIME_FIELD_KEYS = (
    "time_mode",
    "starts_at",
    "local_date",
    "timezone",
    "fuzzy_type",
    "fuzzy_anchor",
)

DEADLINE_ONLY_FIELDS = (
    "is_hard",
    "deadline_type",
    "deadline_reason",
    "consequence_note",
)

OVERDUE_TIME_PATCH_DETAIL = (
    "overdue events must be postponed, cancelled or marked missed"
)


class ScheduleError(Exception):
    def __init__(self, status_code: int, detail: Any) -> None:
        super().__init__(str(detail))
        self.status_code = status_code
        self.detail = detail


def _revision_conflict(current: dict[str, Any]) -> ScheduleError:
    return ScheduleError(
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


def _require_enum(value: Any, allowed: tuple[str, ...], field: str) -> str:
    if value not in allowed:
        raise ScheduleError(
            400, f"{field} must be one of: {', '.join(allowed)}"
        )
    return value


def _clean_optional(value: str | None) -> str | None:
    # Empty string from the client means "clear this field" -> NULL.
    cleaned = (value or "").strip()
    return cleaned or None


def _require_title(value: str | None) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        raise ScheduleError(400, "title is required")
    return cleaned


def _parse_date(value: Any, field: str) -> date:
    cleaned = (str(value) if value is not None else "").strip()
    if not cleaned or not DATE_PATTERN.match(cleaned):
        raise ScheduleError(400, f"{field} must be YYYY-MM-DD")
    try:
        return date.fromisoformat(cleaned)
    except ValueError:
        raise ScheduleError(400, f"{field} must be a valid date") from None


def _parse_utc(value: Any, field: str) -> str:
    cleaned = (str(value) if value is not None else "").strip()
    if not cleaned or not UTC_PATTERN.match(cleaned):
        raise ScheduleError(
            400, f'{field} must be UTC "YYYY-MM-DDTHH:MM:SSZ"'
        )
    try:
        datetime.strptime(cleaned, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise ScheduleError(400, f"{field} must be a valid UTC instant") from None
    return cleaned


def _parse_timezone(value: Any) -> str:
    name = (str(value) if value is not None else "").strip()
    if not name:
        return DEFAULT_EVENT_TIMEZONE
    try:
        ZoneInfo(name)
    except Exception:
        raise ScheduleError(400, f"unknown timezone: {name}") from None
    return name


def _parse_is_hard(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, bool):
        return 1 if value else 0
    if value in (0, 1):
        return int(value)
    raise ScheduleError(400, "is_hard must be a boolean")


def _coerce_optional_id(value: Any, field: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ScheduleError(400, f"{field} must be an integer")
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text:
        return None
    if not text.isdigit():
        raise ScheduleError(400, f"{field} must be an integer")
    return int(text)


# ---------------------------------------------------------------------------
# Time math (B.3 tri-state)
# ---------------------------------------------------------------------------


def _date_str(value: date) -> str:
    return value.strftime("%Y-%m-%d")


def _starts_at_dt(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def _normalize_anchor(fuzzy_type: str, anchor: date) -> date:
    # Anchor is normalized to the period start: Monday for week, Saturday
    # for weekend (of the same Mon-Sun week), 1st for month (DDL B.3).
    monday = anchor - timedelta(days=anchor.weekday())
    if fuzzy_type == "week":
        return monday
    if fuzzy_type == "weekend":
        return monday + timedelta(days=5)
    return anchor.replace(day=1)


def _month_end(anchor: date) -> date:
    if anchor.month == 12:
        next_first = date(anchor.year + 1, 1, 1)
    else:
        next_first = date(anchor.year, anchor.month + 1, 1)
    return next_first - timedelta(days=1)


def _fuzzy_period(fuzzy_type: str, anchor: date) -> tuple[date, date]:
    if fuzzy_type == "week":
        return anchor, anchor + timedelta(days=6)
    if fuzzy_type == "weekend":
        return anchor, anchor + timedelta(days=1)
    return anchor, _month_end(anchor)


def _parse_time_fields(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate one complete tri-state time group into DB column values."""
    mode = payload.get("time_mode")
    _require_enum(mode, TIME_MODES, "time_mode")
    fields: dict[str, Any] = {
        "time_mode": mode,
        "starts_at": None,
        "local_date": None,
        "timezone": _parse_timezone(payload.get("timezone")),
        "fuzzy_type": None,
        "fuzzy_anchor": None,
    }
    if mode == "datetime":
        fields["starts_at"] = _parse_utc(payload.get("starts_at"), "starts_at")
    elif mode == "all_day":
        fields["local_date"] = _date_str(
            _parse_date(payload.get("local_date"), "local_date")
        )
    else:
        fuzzy_type = payload.get("fuzzy_type")
        _require_enum(fuzzy_type, FUZZY_TYPES, "fuzzy_type")
        anchor = _parse_date(payload.get("fuzzy_anchor"), "fuzzy_anchor")
        fields["fuzzy_type"] = fuzzy_type
        fields["fuzzy_anchor"] = _date_str(
            _normalize_anchor(fuzzy_type, anchor)
        )
    return fields


def _describe_time(row: Any) -> str:
    mode = row["time_mode"]
    if mode == "datetime":
        return f"datetime {row['starts_at']}"
    if mode == "all_day":
        return f"all_day {row['local_date']}"
    return f"fuzzy {row['fuzzy_type']} {row['fuzzy_anchor']}"


def _effective_date(row: Any) -> date:
    mode = row["time_mode"]
    if mode == "datetime":
        instant = _starts_at_dt(row["starts_at"])
        return instant.astimezone(ZoneInfo(row["timezone"])).date()
    if mode == "all_day":
        return date.fromisoformat(row["local_date"])
    return date.fromisoformat(row["fuzzy_anchor"])


def _sort_key(row: Any) -> tuple[str, str, int]:
    return (_date_str(_effective_date(row)), row["starts_at"] or "", row["id"])


def _is_overdue(row: Any, now: datetime) -> bool:
    # Overdue is computed, never stored (PRD 5.1). Fuzzy events never
    # become overdue and never show a precise countdown.
    if row["status"] != "planned":
        return False
    mode = row["time_mode"]
    if mode == "datetime":
        return now > _starts_at_dt(row["starts_at"])
    if mode == "all_day":
        day = date.fromisoformat(row["local_date"])
        end_of_day = datetime.combine(
            day, time(23, 59, 59), tzinfo=ZoneInfo(row["timezone"])
        )
        return now > end_of_day
    return False


def _event_local_today(row: Any, now: datetime) -> date:
    return now.astimezone(ZoneInfo(row["timezone"])).date()


def _delta_days(row: Any, now: datetime) -> int:
    return (_effective_date(row) - _event_local_today(row, now)).days


def _d_label(delta: int) -> str:
    if delta == 0:
        return "今天"
    if delta > 0:
        return f"D-{delta}"
    return f"D+{-delta}"


def _preset_remind_at(offset_kind: str, event: Any) -> str:
    # Target day = the event's local date minus the preset offset; fire at
    # 09:00 in the event timezone, stored as UTC (PRD 8.2).
    tz = ZoneInfo(event["timezone"])
    if event["time_mode"] == "datetime":
        local_day = _starts_at_dt(event["starts_at"]).astimezone(tz).date()
    else:
        local_day = date.fromisoformat(event["local_date"])
    target = local_day - timedelta(days=PRESET_OFFSET_DAYS[offset_kind])
    return iso_z(
        datetime.combine(target, PRESET_REMINDER_LOCAL_TIME, tzinfo=tz)
    )


# ---------------------------------------------------------------------------
# Activity log (exactly one entity FK per row, same as projects._log)
# ---------------------------------------------------------------------------


def _log(
    connection, *, event_id: int, action: str, detail: str | None = None
) -> None:
    connection.execute(
        """
        INSERT INTO activity_log(
            workspace_id, actor_user_id, schedule_event_id, action, detail
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (WORKSPACE_ID, USER_ID, event_id, action, detail),
    )


# ---------------------------------------------------------------------------
# Row fetch + serialization
# ---------------------------------------------------------------------------

# One shared SELECT joins both possible owners; deleted owners join as NULL
# so their events disappear everywhere (mirrors projects' soft-delete rules).
_EVENT_SELECT = """
    SELECT e.*,
           dm.id AS _direct_mother_id,
           dm.name AS _direct_mother_name,
           dm.lifecycle AS _direct_mother_lifecycle,
           s.id AS _sub_id,
           s.name AS _sub_name,
           s.lifecycle AS _sub_lifecycle,
           sm.id AS _sub_mother_id,
           sm.name AS _sub_mother_name
    FROM schedule_events e
    LEFT JOIN mother_projects dm
           ON dm.id = e.mother_project_id AND dm.deleted_at IS NULL
    LEFT JOIN sub_projects s
           ON s.id = e.sub_project_id AND s.deleted_at IS NULL
    LEFT JOIN mother_projects sm
           ON sm.id = s.mother_project_id AND sm.deleted_at IS NULL
"""

_OWNER_ALIVE = """
    ((e.mother_project_id IS NOT NULL AND dm.id IS NOT NULL)
     OR (e.sub_project_id IS NOT NULL AND s.id IS NOT NULL
         AND sm.id IS NOT NULL))
"""

# Calendar / countdown / upcoming / overview visibility (PRD 2.3 / 5.2):
# mother-direct events show unless the mother is archived (paused mothers DO
# show); sub events show only while the sub-project is active.
_VISIBLE = """
    ((e.mother_project_id IS NOT NULL AND dm.id IS NOT NULL
      AND dm.lifecycle != 'archived')
     OR (e.sub_project_id IS NOT NULL AND s.id IS NOT NULL
         AND sm.id IS NOT NULL AND s.lifecycle = 'active'))
"""


def _owner_alive(row: Any) -> bool:
    if row["mother_project_id"] is not None:
        return row["_direct_mother_id"] is not None
    return row["_sub_id"] is not None and row["_sub_mother_id"] is not None


def _get_event_row(connection, event_id: int) -> Any:
    row = connection.execute(
        _EVENT_SELECT + " WHERE e.id = ? AND e.workspace_id = ?",
        (event_id, WORKSPACE_ID),
    ).fetchone()
    if row is None or not _owner_alive(row):
        raise ScheduleError(404, "event not found")
    return row


def _event_fields(row: Any, now: datetime) -> dict[str, Any]:
    return {
        "id": row["id"],
        "event_type": row["event_type"],
        "title": row["title"],
        "mother_project_id": row["mother_project_id"],
        "sub_project_id": row["sub_project_id"],
        "time_mode": row["time_mode"],
        "starts_at": row["starts_at"],
        "local_date": row["local_date"],
        "timezone": row["timezone"],
        "fuzzy_type": row["fuzzy_type"],
        "fuzzy_anchor": row["fuzzy_anchor"],
        "status": row["status"],
        "is_hard": None if row["is_hard"] is None else bool(row["is_hard"]),
        "deadline_type": row["deadline_type"],
        "deadline_reason": row["deadline_reason"],
        "consequence_note": row["consequence_note"],
        "missed_reason": row["missed_reason"],
        "supersedes_id": row["supersedes_id"],
        "note": row["note"],
        "revision": row["revision"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "is_overdue": _is_overdue(row, now),
    }


def _owner_summary(row: Any) -> dict[str, Any]:
    if row["mother_project_id"] is not None:
        return {
            "kind": "mother",
            "id": row["mother_project_id"],
            "name": row["_direct_mother_name"],
        }
    return {
        "kind": "sub",
        "id": row["sub_project_id"],
        "name": row["_sub_name"],
        "mother_id": row["_sub_mother_id"],
        "mother_name": row["_sub_mother_name"],
    }


def _reminder_fields(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "event_id": row["event_id"],
        "offset_kind": row["offset_kind"],
        "remind_at": row["remind_at"],
        "channel": row["channel"],
        "enabled": bool(row["enabled"]),
        "generated_at": row["generated_at"],
        "failure_reason": row["failure_reason"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _event_detail(
    connection, event_id: int, now: datetime | None = None
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    row = _get_event_row(connection, event_id)
    detail = _event_fields(row, now)
    detail["owner"] = _owner_summary(row)
    reminders = connection.execute(
        "SELECT * FROM event_reminders WHERE event_id = ? ORDER BY id ASC",
        (event_id,),
    ).fetchall()
    detail["reminders"] = [_reminder_fields(item) for item in reminders]
    successor = connection.execute(
        """
        SELECT id FROM schedule_events
        WHERE supersedes_id = ? ORDER BY id ASC LIMIT 1
        """,
        (event_id,),
    ).fetchone()
    detail["superseded_by_id"] = successor["id"] if successor else None
    return detail


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------


def _resolve_owner(
    connection, mother_project_id: Any, sub_project_id: Any
) -> tuple[int | None, int | None]:
    has_mother = mother_project_id is not None
    has_sub = sub_project_id is not None
    if has_mother == has_sub:
        raise ScheduleError(
            400,
            "exactly one of mother_project_id or sub_project_id is required",
        )
    if has_mother:
        row = connection.execute(
            """
            SELECT id FROM mother_projects
            WHERE id = ? AND workspace_id = ? AND deleted_at IS NULL
            """,
            (mother_project_id, WORKSPACE_ID),
        ).fetchone()
        if row is None:
            raise ScheduleError(404, "mother project not found")
        return int(mother_project_id), None
    row = connection.execute(
        """
        SELECT s.id FROM sub_projects s
        JOIN mother_projects m ON m.id = s.mother_project_id
        WHERE s.id = ? AND s.workspace_id = ?
          AND s.deleted_at IS NULL AND m.deleted_at IS NULL
        """,
        (sub_project_id, WORKSPACE_ID),
    ).fetchone()
    if row is None:
        raise ScheduleError(404, "sub-project not found")
    return None, int(sub_project_id)


def _validate_deadline_fields_for_create(
    event_type: str, payload: dict[str, Any]
) -> dict[str, Any]:
    provided = [
        field
        for field in DEADLINE_ONLY_FIELDS
        if payload.get(field) is not None
    ]
    if event_type != "deadline":
        if provided:
            raise ScheduleError(
                400, "deadline fields are only allowed for deadline events"
            )
        return {
            "is_hard": None,
            "deadline_type": None,
            "deadline_reason": None,
            "consequence_note": None,
        }
    return {
        "is_hard": _parse_is_hard(payload.get("is_hard")),
        "deadline_type": _clean_optional(payload.get("deadline_type")),
        "deadline_reason": _clean_optional(payload.get("deadline_reason")),
        "consequence_note": _clean_optional(payload.get("consequence_note")),
    }


def _parse_reminder_spec(spec: Any, event_time: Any) -> dict[str, Any]:
    if not isinstance(spec, dict):
        raise ScheduleError(400, "each reminder must be an object")
    kind = spec.get("offset_kind")
    _require_enum(kind, OFFSET_KINDS, "offset_kind")
    if kind == "custom":
        remind_at = _parse_utc(spec.get("remind_at"), "remind_at")
    else:
        # PRD 8.2: reminders only make sense against a determined time.
        if event_time["time_mode"] == "fuzzy":
            raise ScheduleError(
                400, "fuzzy events only allow custom reminders"
            )
        remind_at = _preset_remind_at(kind, event_time)
    return {"offset_kind": kind, "remind_at": remind_at}


def _insert_reminder(
    connection,
    event_id: int,
    offset_kind: str,
    remind_at: str,
    now: str,
    *,
    enabled: int = 1,
) -> int:
    cursor = connection.execute(
        """
        INSERT INTO event_reminders(
            workspace_id, created_by, event_id, offset_kind, remind_at,
            channel, enabled, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, 'in_app', ?, ?, ?)
        """,
        (
            WORKSPACE_ID,
            USER_ID,
            event_id,
            offset_kind,
            remind_at,
            enabled,
            now,
            now,
        ),
    )
    return int(cursor.lastrowid)


def create_event(
    database: Database, payload: dict[str, Any]
) -> dict[str, Any]:
    event_type = payload.get("event_type")
    _require_enum(event_type, EVENT_TYPES, "event_type")
    title = _require_title(payload.get("title"))
    note = _clean_optional(payload.get("note"))
    time_fields = _parse_time_fields(payload)
    deadline_fields = _validate_deadline_fields_for_create(
        event_type, payload
    )
    reminder_specs = payload.get("reminders") or []
    if not isinstance(reminder_specs, list):
        raise ScheduleError(400, "reminders must be a list")
    parsed_reminders = [
        _parse_reminder_spec(spec, time_fields) for spec in reminder_specs
    ]
    now = utc_now_iso()
    with database.transaction() as connection:
        mother_id, sub_id = _resolve_owner(
            connection,
            payload.get("mother_project_id"),
            payload.get("sub_project_id"),
        )
        cursor = connection.execute(
            """
            INSERT INTO schedule_events(
                workspace_id, created_by, event_type, title,
                mother_project_id, sub_project_id,
                time_mode, starts_at, local_date, timezone,
                fuzzy_type, fuzzy_anchor,
                is_hard, deadline_type, deadline_reason, consequence_note,
                note, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                WORKSPACE_ID,
                USER_ID,
                event_type,
                title,
                mother_id,
                sub_id,
                time_fields["time_mode"],
                time_fields["starts_at"],
                time_fields["local_date"],
                time_fields["timezone"],
                time_fields["fuzzy_type"],
                time_fields["fuzzy_anchor"],
                deadline_fields["is_hard"],
                deadline_fields["deadline_type"],
                deadline_fields["deadline_reason"],
                deadline_fields["consequence_note"],
                note,
                now,
                now,
            ),
        )
        event_id = int(cursor.lastrowid)
        for reminder in parsed_reminders:
            _insert_reminder(
                connection,
                event_id,
                reminder["offset_kind"],
                reminder["remind_at"],
                now,
            )
        _log(connection, event_id=event_id, action="created")
        detail = _event_detail(connection, event_id)
    return detail


# ---------------------------------------------------------------------------
# List (detail-page block) + nearest hard deadline aggregation (PRD 5.2)
# ---------------------------------------------------------------------------


def _nearest_hard(
    connection, mother_id: int, now: datetime
) -> dict[str, Any] | None:
    rows = connection.execute(
        _EVENT_SELECT
        + """
        WHERE e.workspace_id = ? AND e.status = 'planned'
          AND e.event_type = 'deadline' AND e.is_hard = 1
          AND ((e.mother_project_id = ? AND dm.id IS NOT NULL)
               OR (s.id IS NOT NULL AND sm.id IS NOT NULL
                   AND s.mother_project_id = ? AND s.lifecycle = 'active'))
        """,
        (WORKSPACE_ID, mother_id, mother_id),
    ).fetchall()
    if not rows:
        return None
    best = min(rows, key=_sort_key)
    entry = _event_fields(best, now)
    if best["mother_project_id"] is not None:
        entry["source"] = "direct"
        entry["sub_name"] = None
    else:
        entry["source"] = "sub"
        entry["sub_name"] = best["_sub_name"]
    return entry


def list_events(
    database: Database,
    *,
    mother_project_id: Any = None,
    sub_project_id: Any = None,
    status: str | None = None,
) -> dict[str, Any]:
    mother_id = _coerce_optional_id(mother_project_id, "mother_project_id")
    sub_id = _coerce_optional_id(sub_project_id, "sub_project_id")
    status = status or None
    if status is not None:
        _require_enum(status, EVENT_STATUSES, "status")
    now = datetime.now(UTC)
    with database.connect() as connection:
        query = (
            _EVENT_SELECT
            + " WHERE e.workspace_id = ? AND "
            + _OWNER_ALIVE
        )
        params: list[Any] = [WORKSPACE_ID]
        if mother_id is not None:
            query += " AND e.mother_project_id = ?"
            params.append(mother_id)
        if sub_id is not None:
            query += " AND e.sub_project_id = ?"
            params.append(sub_id)
        if status is not None:
            query += " AND e.status = ?"
            params.append(status)
        rows = connection.execute(query, params).fetchall()
        rows.sort(key=_sort_key)
        result: dict[str, Any] = {
            "items": [_event_fields(row, now) for row in rows]
        }
        if mother_id is not None:
            result["nearest_hard"] = _nearest_hard(connection, mother_id, now)
    return result


def get_event(database: Database, event_id: int) -> dict[str, Any]:
    with database.connect() as connection:
        return _event_detail(connection, event_id)


# ---------------------------------------------------------------------------
# PATCH (postponement path 1: not-yet-overdue time edits)
# ---------------------------------------------------------------------------


def _recalculate_preset_reminders(
    connection, event_id: int, event_row: Any, now: str
) -> None:
    # DDL contract: recalculated reminders clear generated_at so they fire
    # again for the new time; custom reminders keep their absolute time.
    presets = connection.execute(
        """
        SELECT id, offset_kind FROM event_reminders
        WHERE event_id = ? AND offset_kind != 'custom'
        """,
        (event_id,),
    ).fetchall()
    for reminder in presets:
        connection.execute(
            """
            UPDATE event_reminders
            SET remind_at = ?, generated_at = NULL, failure_reason = NULL,
                updated_at = ?
            WHERE id = ?
            """,
            (
                _preset_remind_at(reminder["offset_kind"], event_row),
                now,
                reminder["id"],
            ),
        )


def update_event(
    database: Database,
    event_id: int,
    *,
    revision: int,
    fields: dict[str, Any],
) -> dict[str, Any]:
    assignments: dict[str, Any] = {}
    if "title" in fields:
        assignments["title"] = _require_title(fields["title"])
    if "note" in fields:
        assignments["note"] = _clean_optional(fields["note"])
    if "missed_reason" in fields:
        assignments["missed_reason"] = _clean_optional(
            fields["missed_reason"]
        )
    deadline_edits = {
        field: fields[field]
        for field in DEADLINE_ONLY_FIELDS
        if field in fields
    }
    time_change = any(key in fields for key in TIME_FIELD_KEYS)
    time_fields = _parse_time_fields(fields) if time_change else None
    now_dt = datetime.now(UTC)
    now = iso_z(now_dt)
    with database.transaction() as connection:
        row = _get_event_row(connection, event_id)
        if row["revision"] != revision:
            raise _revision_conflict(_event_detail(connection, event_id, now_dt))
        if deadline_edits:
            if row["event_type"] != "deadline":
                raise ScheduleError(
                    400,
                    "deadline fields are only allowed for deadline events",
                )
            if "is_hard" in deadline_edits:
                assignments["is_hard"] = _parse_is_hard(
                    deadline_edits["is_hard"]
                )
            for field in (
                "deadline_type",
                "deadline_reason",
                "consequence_note",
            ):
                if field in deadline_edits:
                    assignments[field] = _clean_optional(
                        deadline_edits[field]
                    )
        old_time_desc = None
        if time_change:
            # Path 1 is only for events whose time has not passed yet;
            # overdue events must go through postpone / cancel / missed.
            if _is_overdue(row, now_dt):
                raise ScheduleError(409, OVERDUE_TIME_PATCH_DETAIL)
            if time_fields["time_mode"] == "fuzzy":
                preset_count = int(
                    connection.execute(
                        """
                        SELECT COUNT(*) AS n FROM event_reminders
                        WHERE event_id = ? AND offset_kind != 'custom'
                        """,
                        (event_id,),
                    ).fetchone()["n"]
                )
                if preset_count:
                    raise ScheduleError(
                        400,
                        "preset reminders cannot follow a fuzzy time; "
                        "delete them first",
                    )
            old_time_desc = _describe_time(row)
            assignments.update(time_fields)
        set_sql = "".join(f"{field} = ?, " for field in assignments)
        cursor = connection.execute(
            f"""
            UPDATE schedule_events
            SET {set_sql}revision = revision + 1, updated_at = ?
            WHERE id = ? AND workspace_id = ? AND revision = ?
            """,
            (*assignments.values(), now, event_id, WORKSPACE_ID, revision),
        )
        if cursor.rowcount == 0:
            raise _revision_conflict(_event_detail(connection, event_id, now_dt))
        _log(connection, event_id=event_id, action="updated")
        if time_change:
            fresh = connection.execute(
                "SELECT * FROM schedule_events WHERE id = ?", (event_id,)
            ).fetchone()
            _recalculate_preset_reminders(connection, event_id, fresh, now)
            # Old values live in the log; hard deadlines keep their original
            # date this way (PRD 5.1).
            _log(
                connection,
                event_id=event_id,
                action="time_changed",
                detail=f"{old_time_desc} → {_describe_time(fresh)}",
            )
        detail = _event_detail(connection, event_id, now_dt)
    return detail


# ---------------------------------------------------------------------------
# Status changes
# ---------------------------------------------------------------------------


def change_event_status(
    database: Database,
    event_id: int,
    *,
    revision: int,
    status: str | None,
    missed_reason: str | None = None,
) -> dict[str, Any]:
    if status == "superseded":
        raise ScheduleError(400, "superseded cannot be set manually")
    _require_enum(status, MANUAL_STATUSES, "status")
    cleaned_reason = _clean_optional(missed_reason)
    if cleaned_reason is not None and status != "missed":
        raise ScheduleError(
            400, "missed_reason is only allowed when status is missed"
        )
    now_dt = datetime.now(UTC)
    now = iso_z(now_dt)
    with database.transaction() as connection:
        row = _get_event_row(connection, event_id)
        old = row["status"]
        if row["revision"] != revision:
            raise _revision_conflict(_event_detail(connection, event_id, now_dt))
        if old == "superseded":
            raise ScheduleError(
                409, "superseded events cannot change status"
            )
        if status == "missed":
            new_reason = (
                row["missed_reason"]
                if old == "missed" and missed_reason is None
                else cleaned_reason
            )
        elif status == "planned":
            new_reason = None
        else:
            new_reason = row["missed_reason"]
        if old == status and row["missed_reason"] == new_reason:
            return _event_detail(connection, event_id, now_dt)
        cursor = connection.execute(
            """
            UPDATE schedule_events
            SET status = ?, missed_reason = ?,
                revision = revision + 1, updated_at = ?
            WHERE id = ? AND workspace_id = ? AND revision = ?
            """,
            (status, new_reason, now, event_id, WORKSPACE_ID, revision),
        )
        if cursor.rowcount == 0:
            raise _revision_conflict(_event_detail(connection, event_id, now_dt))
        _log(
            connection,
            event_id=event_id,
            action="status_changed",
            detail=f"{old}→{status}",
        )
        detail = _event_detail(connection, event_id, now_dt)
    return detail


# ---------------------------------------------------------------------------
# Postpone (path 2: supersede + new event)
# ---------------------------------------------------------------------------


def postpone_event(
    database: Database,
    event_id: int,
    *,
    revision: int,
    time_payload: dict[str, Any],
) -> dict[str, Any]:
    time_fields = _parse_time_fields(time_payload)
    now_dt = datetime.now(UTC)
    now = iso_z(now_dt)
    with database.transaction() as connection:
        row = _get_event_row(connection, event_id)
        if row["status"] != "planned":
            raise ScheduleError(409, "only planned events can be postponed")
        cursor = connection.execute(
            """
            UPDATE schedule_events
            SET status = 'superseded', revision = revision + 1,
                updated_at = ?
            WHERE id = ? AND workspace_id = ?
              AND revision = ? AND status = 'planned'
            """,
            (now, event_id, WORKSPACE_ID, revision),
        )
        if cursor.rowcount == 0:
            raise _revision_conflict(_event_detail(connection, event_id, now_dt))
        new_cursor = connection.execute(
            """
            INSERT INTO schedule_events(
                workspace_id, created_by, event_type, title,
                mother_project_id, sub_project_id,
                time_mode, starts_at, local_date, timezone,
                fuzzy_type, fuzzy_anchor,
                is_hard, deadline_type, deadline_reason, consequence_note,
                supersedes_id, note, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                      ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                WORKSPACE_ID,
                USER_ID,
                row["event_type"],
                row["title"],
                row["mother_project_id"],
                row["sub_project_id"],
                time_fields["time_mode"],
                time_fields["starts_at"],
                time_fields["local_date"],
                time_fields["timezone"],
                time_fields["fuzzy_type"],
                time_fields["fuzzy_anchor"],
                row["is_hard"],
                row["deadline_type"],
                row["deadline_reason"],
                row["consequence_note"],
                event_id,
                row["note"],
                now,
                now,
            ),
        )
        new_id = int(new_cursor.lastrowid)
        if time_fields["time_mode"] != "fuzzy":
            # Presets follow the postponed event with recalculated times;
            # custom reminders belong to the old moment and stay behind.
            presets = connection.execute(
                """
                SELECT offset_kind, enabled FROM event_reminders
                WHERE event_id = ? AND offset_kind != 'custom'
                ORDER BY id ASC
                """,
                (event_id,),
            ).fetchall()
            for reminder in presets:
                _insert_reminder(
                    connection,
                    new_id,
                    reminder["offset_kind"],
                    _preset_remind_at(reminder["offset_kind"], time_fields),
                    now,
                    enabled=reminder["enabled"],
                )
        _log(
            connection,
            event_id=event_id,
            action="status_changed",
            detail="planned→superseded",
        )
        _log(
            connection,
            event_id=new_id,
            action="created",
            detail=f"postponed from #{event_id}",
        )
        new_detail = _event_detail(connection, new_id, now_dt)
        old_detail = _event_detail(connection, event_id, now_dt)
    return {"event": new_detail, "superseded": old_detail}


# ---------------------------------------------------------------------------
# Batch operations (PRD 5.3): per-item transactions, no whole-batch rollback
# ---------------------------------------------------------------------------


def _iter_batch_items(items: Any) -> list[Any]:
    if not isinstance(items, list) or not items:
        raise ScheduleError(400, "items is required")
    return items


def _batch_item_id_revision(item: Any) -> tuple[int, int]:
    if (
        not isinstance(item, dict)
        or not isinstance(item.get("id"), int)
        or isinstance(item.get("id"), bool)
        or not isinstance(item.get("revision"), int)
        or isinstance(item.get("revision"), bool)
    ):
        raise ScheduleError(400, "each item requires id and revision")
    return item["id"], item["revision"]


def batch_status(
    database: Database,
    *,
    items: Any,
    status: str | None,
    missed_reason: str | None = None,
) -> dict[str, Any]:
    _require_enum(status, BATCH_STATUSES, "status")
    if _clean_optional(missed_reason) is not None and status != "missed":
        raise ScheduleError(
            400, "missed_reason is only allowed when status is missed"
        )
    batch = _iter_batch_items(items)
    ok: list[int] = []
    failed: list[dict[str, Any]] = []
    for item in batch:
        raw_id = item.get("id") if isinstance(item, dict) else None
        try:
            item_id, item_revision = _batch_item_id_revision(item)
            change_event_status(
                database,
                item_id,
                revision=item_revision,
                status=status,
                missed_reason=missed_reason,
            )
            ok.append(item_id)
        except ScheduleError as exc:
            failed.append(
                {
                    "id": raw_id,
                    "status_code": exc.status_code,
                    "detail": exc.detail,
                }
            )
    return {"ok": ok, "failed": failed}


def batch_postpone(
    database: Database, *, items: Any, time_payload: dict[str, Any]
) -> dict[str, Any]:
    # Validate the shared target time up front: a bad time is a 400 for the
    # whole batch, not one failed entry per item.
    _parse_time_fields(time_payload)
    batch = _iter_batch_items(items)
    ok: list[int] = []
    failed: list[dict[str, Any]] = []
    for item in batch:
        raw_id = item.get("id") if isinstance(item, dict) else None
        try:
            item_id, item_revision = _batch_item_id_revision(item)
            postpone_event(
                database,
                item_id,
                revision=item_revision,
                time_payload=time_payload,
            )
            ok.append(item_id)
        except ScheduleError as exc:
            failed.append(
                {
                    "id": raw_id,
                    "status_code": exc.status_code,
                    "detail": exc.detail,
                }
            )
    return {"ok": ok, "failed": failed}


# ---------------------------------------------------------------------------
# Reminder management
# ---------------------------------------------------------------------------


def _get_reminder_row(connection, reminder_id: int) -> Any:
    row = connection.execute(
        "SELECT * FROM event_reminders WHERE id = ? AND workspace_id = ?",
        (reminder_id, WORKSPACE_ID),
    ).fetchone()
    if row is None:
        raise ScheduleError(404, "reminder not found")
    return row


def create_reminder(
    database: Database,
    event_id: int,
    *,
    offset_kind: str | None,
    remind_at: str | None = None,
) -> dict[str, Any]:
    now = utc_now_iso()
    with database.transaction() as connection:
        row = _get_event_row(connection, event_id)
        spec = _parse_reminder_spec(
            {"offset_kind": offset_kind, "remind_at": remind_at}, row
        )
        reminder_id = _insert_reminder(
            connection, event_id, spec["offset_kind"], spec["remind_at"], now
        )
        reminder = connection.execute(
            "SELECT * FROM event_reminders WHERE id = ?", (reminder_id,)
        ).fetchone()
    return _reminder_fields(reminder)


def delete_reminder(database: Database, reminder_id: int) -> dict[str, Any]:
    with database.transaction() as connection:
        _get_reminder_row(connection, reminder_id)
        connection.execute(
            "DELETE FROM event_reminders WHERE id = ?", (reminder_id,)
        )
    return {"ok": True}


def toggle_reminder(
    database: Database, reminder_id: int, *, enabled: Any
) -> dict[str, Any]:
    if not isinstance(enabled, bool):
        raise ScheduleError(400, "enabled must be a boolean")
    now = utc_now_iso()
    with database.transaction() as connection:
        _get_reminder_row(connection, reminder_id)
        # Re-enabling a reminder whose remind_at already passed lets the
        # scheduler fire it late — honest behavior, deliberately unhandled.
        connection.execute(
            "UPDATE event_reminders SET enabled = ?, updated_at = ? "
            "WHERE id = ?",
            (1 if enabled else 0, now, reminder_id),
        )
        row = connection.execute(
            "SELECT * FROM event_reminders WHERE id = ?", (reminder_id,)
        ).fetchone()
    return _reminder_fields(row)


# ---------------------------------------------------------------------------
# Calendar range (PRD 5.2)
# ---------------------------------------------------------------------------


def _in_range(row: Any, start: date, end: date) -> bool:
    if row["time_mode"] == "fuzzy":
        period_start, period_end = _fuzzy_period(
            row["fuzzy_type"], date.fromisoformat(row["fuzzy_anchor"])
        )
        return period_start <= end and period_end >= start
    return start <= _effective_date(row) <= end


def schedule_range(
    database: Database,
    *,
    date_from: str | None,
    date_to: str | None,
    mother_project_id: Any = None,
    event_type: str | None = None,
    sub_type: str | None = None,
    content_column: str | None = None,
    deadline_type: str | None = None,
    include_inactive: bool = False,
) -> dict[str, Any]:
    start = _parse_date(date_from, "from")
    end = _parse_date(date_to, "to")
    if start > end:
        raise ScheduleError(400, "from must be on or before to")
    if (end - start).days + 1 > 62:
        raise ScheduleError(400, "range must be at most 62 days")
    mother_id = _coerce_optional_id(mother_project_id, "mother_project_id")
    event_type = event_type or None
    if event_type is not None:
        _require_enum(event_type, EVENT_TYPES, "event_type")
    sub_type = _clean_optional(sub_type)
    content_column = _clean_optional(content_column)
    deadline_type = _clean_optional(deadline_type)
    now = datetime.now(UTC)
    with database.connect() as connection:
        query = _EVENT_SELECT + " WHERE e.workspace_id = ? AND " + _VISIBLE
        params: list[Any] = [WORKSPACE_ID]
        if not include_inactive:
            query += " AND e.status NOT IN ('cancelled', 'superseded')"
        if mother_id is not None:
            query += (
                " AND (e.mother_project_id = ? OR s.mother_project_id = ?)"
            )
            params += [mother_id, mother_id]
        if event_type is not None:
            query += " AND e.event_type = ?"
            params.append(event_type)
        if sub_type is not None:
            query += " AND s.sub_type = ?"
            params.append(sub_type)
        if content_column is not None:
            query += " AND s.content_column = ?"
            params.append(content_column)
        if deadline_type is not None:
            query += " AND e.deadline_type = ?"
            params.append(deadline_type)
        rows = [
            row
            for row in connection.execute(query, params).fetchall()
            if _in_range(row, start, end)
        ]
        rows.sort(key=_sort_key)
        events = []
        for row in rows:
            entry = _event_fields(row, now)
            entry["owner"] = _owner_summary(row)
            events.append(entry)
    return {"events": events}


# ---------------------------------------------------------------------------
# Upcoming (PRD 5.2 countdowns; fuzzy stays a separate, pressure-free group)
# ---------------------------------------------------------------------------


def schedule_upcoming(database: Database, *, days: Any = None) -> dict[str, Any]:
    if days is None or (isinstance(days, str) and not days.strip()):
        window = 14
    else:
        try:
            window = int(days)
        except (TypeError, ValueError):
            raise ScheduleError(400, "days must be 14 or 30") from None
    if window not in (14, 30):
        raise ScheduleError(400, "days must be 14 or 30")
    now = datetime.now(UTC)
    with database.connect() as connection:
        rows = connection.execute(
            _EVENT_SELECT
            + " WHERE e.workspace_id = ? AND e.status = 'planned' AND "
            + _VISIBLE,
            (WORKSPACE_ID,),
        ).fetchall()
        rows.sort(key=_sort_key)
        overdue: list[dict[str, Any]] = []
        upcoming: list[dict[str, Any]] = []
        fuzzy: list[dict[str, Any]] = []
        for row in rows:
            entry = _event_fields(row, now)
            entry["owner"] = _owner_summary(row)
            delta = _delta_days(row, now)
            if row["time_mode"] == "fuzzy":
                if 0 <= delta <= window:
                    fuzzy.append(entry)
                continue
            if entry["is_overdue"]:
                overdue.append(entry)
                continue
            if 0 <= delta <= window:
                entry["d_label"] = _d_label(delta)
                upcoming.append(entry)
    return {"overdue": overdue, "upcoming": upcoming, "fuzzy": fuzzy}


# ---------------------------------------------------------------------------
# Overview (PRD 6.2)
# ---------------------------------------------------------------------------


def _sub_ref(row: Any) -> dict[str, Any]:
    return {
        "sub_id": row["id"],
        "name": row["name"],
        "mother_id": row["mother_id"],
        "mother_name": row["mother_name"],
    }


def _is_future_plan(row: Any, now: datetime) -> bool:
    # "Has an upcoming plan": planned and not yet passed. Fuzzy periods count
    # while the period has not fully ended in the event timezone.
    if _is_overdue(row, now):
        return False
    if row["time_mode"] == "fuzzy":
        _, period_end = _fuzzy_period(
            row["fuzzy_type"], date.fromisoformat(row["fuzzy_anchor"])
        )
        return period_end >= _event_local_today(row, now)
    return True


def overview(database: Database) -> dict[str, Any]:
    now = datetime.now(UTC)
    today_home = _date_str(now.astimezone(ZoneInfo(OVERVIEW_TIMEZONE)).date())
    with database.connect() as connection:
        # Hard deadlines: everything overdue plus the next 7 days (PRD 6.2).
        hard_rows = connection.execute(
            _EVENT_SELECT
            + """
            WHERE e.workspace_id = ? AND e.status = 'planned'
              AND e.event_type = 'deadline' AND e.is_hard = 1 AND
            """
            + _VISIBLE,
            (WORKSPACE_ID,),
        ).fetchall()
        hard_rows.sort(key=_sort_key)
        hard_deadlines: list[dict[str, Any]] = []
        for row in hard_rows:
            overdue_flag = _is_overdue(row, now)
            delta = _delta_days(row, now)
            if not overdue_flag and not 0 <= delta <= 7:
                continue
            entry = _event_fields(row, now)
            entry["owner"] = _owner_summary(row)
            entry["d_label"] = (
                None if row["time_mode"] == "fuzzy" else _d_label(delta)
            )
            hard_deadlines.append(entry)

        inbox_pending = int(
            connection.execute(
                """
                SELECT COUNT(*) AS n FROM inbox_items
                WHERE workspace_id = ? AND status = 'pending'
                """,
                (WORKSPACE_ID,),
            ).fetchone()["n"]
        )

        subs = connection.execute(
            """
            SELECT s.id, s.name, s.next_step, s.lifecycle, s.review_status,
                   s.next_check_at,
                   m.id AS mother_id, m.name AS mother_name
            FROM sub_projects s
            JOIN mother_projects m ON m.id = s.mother_project_id
            WHERE s.workspace_id = ? AND s.deleted_at IS NULL
              AND m.deleted_at IS NULL
            ORDER BY s.id ASC
            """,
            (WORKSPACE_ID,),
        ).fetchall()
        active_subs = [row for row in subs if row["lifecycle"] == "active"]

        plan_rows = connection.execute(
            _EVENT_SELECT
            + """
            WHERE e.workspace_id = ? AND e.status = 'planned'
              AND e.event_type IN ('execution', 'publish')
              AND e.sub_project_id IS NOT NULL AND
            """
            + _OWNER_ALIVE,
            (WORKSPACE_ID,),
        ).fetchall()
        scheduled_sub_ids = {
            row["sub_project_id"]
            for row in plan_rows
            if _is_future_plan(row, now)
        }
        unscheduled = [
            _sub_ref(row)
            for row in active_subs
            if row["id"] not in scheduled_sub_ids
        ]
        no_next_step = [
            _sub_ref(row)
            for row in active_subs
            if not (row["next_step"] or "").strip()
        ]

        paused_check_due: list[dict[str, Any]] = []
        paused_mothers = connection.execute(
            """
            SELECT id, name, next_check_at FROM mother_projects
            WHERE workspace_id = ? AND deleted_at IS NULL
              AND lifecycle = 'paused' AND next_check_at IS NOT NULL
            ORDER BY id ASC
            """,
            (WORKSPACE_ID,),
        ).fetchall()
        for row in paused_mothers:
            if row["next_check_at"] <= today_home:
                paused_check_due.append(
                    {
                        "kind": "mother",
                        "id": row["id"],
                        "name": row["name"],
                        "next_check_at": row["next_check_at"],
                    }
                )
        for row in subs:
            if (
                row["lifecycle"] == "paused"
                and row["next_check_at"]
                and row["next_check_at"] <= today_home
            ):
                paused_check_due.append(
                    {
                        "kind": "sub",
                        "id": row["id"],
                        "name": row["name"],
                        "next_check_at": row["next_check_at"],
                    }
                )

        near_rows = connection.execute(
            _EVENT_SELECT
            + """
            WHERE e.workspace_id = ? AND e.status = 'planned'
              AND e.event_type IN ('execution', 'publish') AND
            """
            + _VISIBLE,
            (WORKSPACE_ID,),
        ).fetchall()
        near_rows.sort(key=_sort_key)
        today_near: list[dict[str, Any]] = []
        for row in near_rows:
            if _is_overdue(row, now):
                continue
            delta = _delta_days(row, now)
            if not 0 <= delta <= 3:
                continue
            entry = _event_fields(row, now)
            entry["owner"] = _owner_summary(row)
            entry["d_label"] = (
                None if row["time_mode"] == "fuzzy" else _d_label(delta)
            )
            today_near.append(entry)

        review_pending = [
            _sub_ref(row)
            for row in subs
            if row["review_status"] == "pending"
        ]

        active_mothers = int(
            connection.execute(
                """
                SELECT COUNT(*) AS n FROM mother_projects
                WHERE workspace_id = ? AND deleted_at IS NULL
                  AND lifecycle = 'active'
                """,
                (WORKSPACE_ID,),
            ).fetchone()["n"]
        )

    return {
        "hard_deadlines_7d": hard_deadlines,
        "inbox_pending": inbox_pending,
        "attention": {
            "unscheduled": unscheduled,
            "no_next_step": no_next_step,
        },
        "paused_check_due": paused_check_due,
        "today_near": today_near,
        "review_pending": review_pending,
        "concurrency": {
            "active_mothers": active_mothers,
            "active_subs": len(active_subs),
        },
    }


# ---------------------------------------------------------------------------
# Notifications (PRD 8.2 in-app display; generation lives in scheduler.py)
# ---------------------------------------------------------------------------

_NOTIFICATION_COLUMNS = (
    "id, event_id, event_reminder_id, title, body, "
    "scheduled_for, generated_at, read_at"
)


def list_notifications(
    database: Database, *, unread: bool = False, limit: Any = None
) -> dict[str, Any]:
    if limit is None or (isinstance(limit, str) and not limit.strip()):
        limit_value = 50
    else:
        try:
            limit_value = int(limit)
        except (TypeError, ValueError):
            raise ScheduleError(
                400, "limit must be a positive integer"
            ) from None
    if limit_value < 1:
        raise ScheduleError(400, "limit must be a positive integer")
    with database.connect() as connection:
        query = (
            f"SELECT {_NOTIFICATION_COLUMNS} FROM notifications "
            "WHERE workspace_id = ?"
        )
        params: list[Any] = [WORKSPACE_ID]
        if unread:
            query += " AND read_at IS NULL"
        query += " ORDER BY generated_at DESC, id DESC LIMIT ?"
        params.append(limit_value)
        rows = connection.execute(query, params).fetchall()
        unread_count = int(
            connection.execute(
                """
                SELECT COUNT(*) AS n FROM notifications
                WHERE workspace_id = ? AND read_at IS NULL
                """,
                (WORKSPACE_ID,),
            ).fetchone()["n"]
        )
    return {
        "items": [dict(row) for row in rows],
        "unread_count": unread_count,
    }


def mark_notification_read(
    database: Database, notification_id: int
) -> dict[str, Any]:
    now = utc_now_iso()
    with database.transaction() as connection:
        row = connection.execute(
            "SELECT id, read_at FROM notifications "
            "WHERE id = ? AND workspace_id = ?",
            (notification_id, WORKSPACE_ID),
        ).fetchone()
        if row is None:
            raise ScheduleError(404, "notification not found")
        if row["read_at"] is None:
            connection.execute(
                "UPDATE notifications SET read_at = ? WHERE id = ?",
                (now, notification_id),
            )
        fresh = connection.execute(
            f"SELECT {_NOTIFICATION_COLUMNS} FROM notifications WHERE id = ?",
            (notification_id,),
        ).fetchone()
    return dict(fresh)


def mark_all_notifications_read(database: Database) -> dict[str, Any]:
    now = utc_now_iso()
    with database.transaction() as connection:
        cursor = connection.execute(
            """
            UPDATE notifications SET read_at = ?
            WHERE workspace_id = ? AND read_at IS NULL
            """,
            (now, WORKSPACE_ID),
        )
        marked = int(cursor.rowcount)
    return {"marked": marked}


# ---------------------------------------------------------------------------
# Fast-track deadline (PRD 2.6 / 9.5): called by projects.fast_track_* inside
# their own transaction so the sub-project and its deadline land atomically.
# ---------------------------------------------------------------------------


def create_fast_track_deadline(
    connection, *, sub_project_id: int, payload: Any, now: str
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ScheduleError(400, "deadline must be an object")
    if payload.get("time_mode") not in ("all_day", "datetime"):
        raise ScheduleError(
            400, "deadline time_mode must be all_day or datetime"
        )
    time_fields = _parse_time_fields(payload)
    is_hard = _parse_is_hard(payload.get("is_hard"))
    cursor = connection.execute(
        """
        INSERT INTO schedule_events(
            workspace_id, created_by, event_type, title,
            sub_project_id, time_mode, starts_at, local_date, timezone,
            is_hard, created_at, updated_at
        ) VALUES (?, ?, 'deadline', '截止', ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            WORKSPACE_ID,
            USER_ID,
            sub_project_id,
            time_fields["time_mode"],
            time_fields["starts_at"],
            time_fields["local_date"],
            time_fields["timezone"],
            is_hard,
            now,
            now,
        ),
    )
    event_id = int(cursor.lastrowid)
    if is_hard:
        # PRD 8.2: hard deadlines default to at least one advance reminder;
        # soft deadlines stay silent.
        _insert_reminder(
            connection,
            event_id,
            "d1",
            _preset_remind_at("d1", time_fields),
            now,
        )
    _log(connection, event_id=event_id, action="created")
    return _event_detail(connection, event_id)
