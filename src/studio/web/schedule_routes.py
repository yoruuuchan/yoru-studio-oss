from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from studio.schedule import (
    ScheduleError,
    batch_postpone,
    batch_status,
    change_event_status,
    create_event,
    create_reminder,
    delete_reminder,
    get_event,
    list_events,
    list_notifications,
    mark_all_notifications_read,
    mark_notification_read,
    overview,
    postpone_event,
    schedule_range,
    schedule_upcoming,
    toggle_reminder,
    update_event,
)
from studio.web.inbox_routes import require_session


router = APIRouter(prefix="/api", tags=["schedule"])


# Required-but-validated-in-domain fields are declared optional here so a
# missing event_type/title/… surfaces as the contract's 400, not pydantic's
# 422 (same convention as project_routes).


class EventCreateRequest(BaseModel):
    event_type: str | None = None
    title: str | None = Field(None, max_length=500)
    mother_project_id: int | None = None
    sub_project_id: int | None = None
    time_mode: str | None = None
    starts_at: str | None = None
    local_date: str | None = None
    timezone: str | None = None
    fuzzy_type: str | None = None
    fuzzy_anchor: str | None = None
    note: str | None = None
    is_hard: bool | int | None = None
    deadline_type: str | None = None
    deadline_reason: str | None = None
    consequence_note: str | None = None
    reminders: list[dict[str, Any]] | None = None


class EventPatchRequest(BaseModel):
    revision: int
    title: str | None = Field(None, max_length=500)
    note: str | None = None
    is_hard: bool | int | None = None
    deadline_type: str | None = None
    deadline_reason: str | None = None
    consequence_note: str | None = None
    missed_reason: str | None = None
    time_mode: str | None = None
    starts_at: str | None = None
    local_date: str | None = None
    timezone: str | None = None
    fuzzy_type: str | None = None
    fuzzy_anchor: str | None = None


class EventStatusRequest(BaseModel):
    revision: int
    status: str | None = None
    missed_reason: str | None = None


class PostponeRequest(BaseModel):
    revision: int
    time_mode: str | None = None
    starts_at: str | None = None
    local_date: str | None = None
    timezone: str | None = None
    fuzzy_type: str | None = None
    fuzzy_anchor: str | None = None


class BatchStatusRequest(BaseModel):
    items: list[dict[str, Any]] | None = None
    status: str | None = None
    missed_reason: str | None = None


class BatchPostponeRequest(BaseModel):
    items: list[dict[str, Any]] | None = None
    time_mode: str | None = None
    starts_at: str | None = None
    local_date: str | None = None
    timezone: str | None = None
    fuzzy_type: str | None = None
    fuzzy_anchor: str | None = None


class ReminderCreateRequest(BaseModel):
    offset_kind: str | None = None
    remind_at: str | None = None


class ReminderToggleRequest(BaseModel):
    enabled: bool | None = None


_TIME_PAYLOAD_KEYS = (
    "time_mode",
    "starts_at",
    "local_date",
    "timezone",
    "fuzzy_type",
    "fuzzy_anchor",
)


def _time_payload(payload: BaseModel) -> dict[str, Any]:
    data = payload.model_dump()
    return {key: data[key] for key in _TIME_PAYLOAD_KEYS}


def _to_http(exc: ScheduleError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


def _enforce_csrf(request: Request) -> None:
    security = request.app.state.security
    if security.enabled:
        security.require_csrf(request, "")


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------


@router.post("/events", status_code=201)
def post_event(
    request: Request,
    payload: EventCreateRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return create_event(request.app.state.database, payload.model_dump())
    except ScheduleError as exc:
        raise _to_http(exc) from exc


@router.get("/events")
def get_events_route(
    request: Request,
    mother_project_id: str | None = Query(None),
    sub_project_id: str | None = Query(None),
    status: str | None = Query(None),
    session: dict | None = Depends(require_session),
):
    try:
        return list_events(
            request.app.state.database,
            mother_project_id=mother_project_id,
            sub_project_id=sub_project_id,
            status=status,
        )
    except ScheduleError as exc:
        raise _to_http(exc) from exc


@router.post("/events/batch-status")
def post_events_batch_status(
    request: Request,
    payload: BatchStatusRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return batch_status(
            request.app.state.database,
            items=payload.items,
            status=payload.status,
            missed_reason=payload.missed_reason,
        )
    except ScheduleError as exc:
        raise _to_http(exc) from exc


@router.post("/events/batch-postpone")
def post_events_batch_postpone(
    request: Request,
    payload: BatchPostponeRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return batch_postpone(
            request.app.state.database,
            items=payload.items,
            time_payload=_time_payload(payload),
        )
    except ScheduleError as exc:
        raise _to_http(exc) from exc


@router.get("/events/{event_id}")
def get_event_route(
    request: Request,
    event_id: int,
    session: dict | None = Depends(require_session),
):
    try:
        return get_event(request.app.state.database, event_id)
    except ScheduleError as exc:
        raise _to_http(exc) from exc


@router.patch("/events/{event_id}")
def patch_event(
    request: Request,
    event_id: int,
    payload: EventPatchRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    fields = payload.model_dump(exclude_unset=True)
    revision = fields.pop("revision")
    try:
        return update_event(
            request.app.state.database,
            event_id,
            revision=revision,
            fields=fields,
        )
    except ScheduleError as exc:
        raise _to_http(exc) from exc


@router.post("/events/{event_id}/status")
def post_event_status(
    request: Request,
    event_id: int,
    payload: EventStatusRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return change_event_status(
            request.app.state.database,
            event_id,
            revision=payload.revision,
            status=payload.status,
            missed_reason=payload.missed_reason,
        )
    except ScheduleError as exc:
        raise _to_http(exc) from exc


@router.post("/events/{event_id}/postpone")
def post_event_postpone(
    request: Request,
    event_id: int,
    payload: PostponeRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return postpone_event(
            request.app.state.database,
            event_id,
            revision=payload.revision,
            time_payload=_time_payload(payload),
        )
    except ScheduleError as exc:
        raise _to_http(exc) from exc


# ---------------------------------------------------------------------------
# Reminders
# ---------------------------------------------------------------------------


@router.post("/events/{event_id}/reminders", status_code=201)
def post_event_reminder(
    request: Request,
    event_id: int,
    payload: ReminderCreateRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return create_reminder(
            request.app.state.database,
            event_id,
            offset_kind=payload.offset_kind,
            remind_at=payload.remind_at,
        )
    except ScheduleError as exc:
        raise _to_http(exc) from exc


@router.post("/reminders/{reminder_id}/delete")
def post_reminder_delete(
    request: Request,
    reminder_id: int,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return delete_reminder(request.app.state.database, reminder_id)
    except ScheduleError as exc:
        raise _to_http(exc) from exc


@router.post("/reminders/{reminder_id}/toggle")
def post_reminder_toggle(
    request: Request,
    reminder_id: int,
    payload: ReminderToggleRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return toggle_reminder(
            request.app.state.database,
            reminder_id,
            enabled=payload.enabled,
        )
    except ScheduleError as exc:
        raise _to_http(exc) from exc


# ---------------------------------------------------------------------------
# Calendar, upcoming, overview
# ---------------------------------------------------------------------------


@router.get("/schedule")
def get_schedule_route(
    request: Request,
    date_from: str | None = Query(None, alias="from"),
    date_to: str | None = Query(None, alias="to"),
    mother_project_id: str | None = Query(None),
    event_type: str | None = Query(None),
    sub_type: str | None = Query(None),
    content_column: str | None = Query(None),
    deadline_type: str | None = Query(None),
    include_inactive: str | None = Query(None),
    session: dict | None = Depends(require_session),
):
    try:
        return schedule_range(
            request.app.state.database,
            date_from=date_from,
            date_to=date_to,
            mother_project_id=mother_project_id,
            event_type=event_type,
            sub_type=sub_type,
            content_column=content_column,
            deadline_type=deadline_type,
            include_inactive=include_inactive == "1",
        )
    except ScheduleError as exc:
        raise _to_http(exc) from exc


@router.get("/schedule/upcoming")
def get_schedule_upcoming_route(
    request: Request,
    days: str | None = Query(None),
    session: dict | None = Depends(require_session),
):
    try:
        return schedule_upcoming(request.app.state.database, days=days)
    except ScheduleError as exc:
        raise _to_http(exc) from exc


@router.get("/overview")
def get_overview_route(
    request: Request,
    session: dict | None = Depends(require_session),
):
    try:
        return overview(request.app.state.database)
    except ScheduleError as exc:
        raise _to_http(exc) from exc


# ---------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------


@router.get("/notifications")
def get_notifications_route(
    request: Request,
    unread: str | None = Query(None),
    limit: str | None = Query(None),
    session: dict | None = Depends(require_session),
):
    try:
        return list_notifications(
            request.app.state.database,
            unread=unread == "1",
            limit=limit,
        )
    except ScheduleError as exc:
        raise _to_http(exc) from exc


@router.post("/notifications/read-all")
def post_notifications_read_all(
    request: Request,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return mark_all_notifications_read(request.app.state.database)
    except ScheduleError as exc:
        raise _to_http(exc) from exc


@router.post("/notifications/{notification_id}/read")
def post_notification_read(
    request: Request,
    notification_id: int,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return mark_notification_read(
            request.app.state.database, notification_id
        )
    except ScheduleError as exc:
        raise _to_http(exc) from exc
