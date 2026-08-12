from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from studio.execution_records import (
    ExecutionRecordError,
    create_execution_record,
    delete_execution_record,
    get_execution_record,
    link_event,
    list_execution_records,
    unlink_event,
    update_execution_record,
)
from studio.web.inbox_routes import require_session


router = APIRouter(prefix="/api", tags=["execution-records"])


# Required-but-validated-in-domain fields are declared optional here so a
# missing record_type surfaces as the contract's 400, not pydantic's 422
# (same convention as project_routes). record_type carries no max_length for
# the same reason: its 100-character limit is a domain 400.


class ExecutionRecordCreateRequest(BaseModel):
    record_type: str | None = None
    title: str | None = Field(None, max_length=500)
    planned_note: str | None = None
    actual_at: str | None = None
    actual_note: str | None = None
    location: str | None = None
    weather: str | None = None
    network: str | None = None
    equipment: str | None = None
    tools: str | None = None
    people: str | None = None
    props: str | None = None
    preparation: str | None = None
    result: str | None = None
    problems_next: str | None = None


class ExecutionRecordPatchRequest(BaseModel):
    revision: int
    record_type: str | None = None
    title: str | None = Field(None, max_length=500)
    planned_note: str | None = None
    actual_at: str | None = None
    actual_note: str | None = None
    location: str | None = None
    weather: str | None = None
    network: str | None = None
    equipment: str | None = None
    tools: str | None = None
    people: str | None = None
    props: str | None = None
    preparation: str | None = None
    result: str | None = None
    problems_next: str | None = None


class RevisionRequest(BaseModel):
    revision: int


class EventLinkRequest(BaseModel):
    event_id: int | None = None


def _to_http(exc: ExecutionRecordError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


def _enforce_csrf(request: Request) -> None:
    security = request.app.state.security
    if security.enabled:
        security.require_csrf(request, "")


@router.post("/projects/{project_id}/execution-records", status_code=201)
def post_mother_execution_record(
    request: Request,
    project_id: int,
    payload: ExecutionRecordCreateRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    fields = payload.model_dump()
    try:
        return create_execution_record(
            request.app.state.database,
            mother_project_id=project_id,
            record_type=fields.pop("record_type"),
            extras=fields,
        )
    except ExecutionRecordError as exc:
        raise _to_http(exc) from exc


@router.post("/sub-projects/{sub_id}/execution-records", status_code=201)
def post_sub_execution_record(
    request: Request,
    sub_id: int,
    payload: ExecutionRecordCreateRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    fields = payload.model_dump()
    try:
        return create_execution_record(
            request.app.state.database,
            sub_project_id=sub_id,
            record_type=fields.pop("record_type"),
            extras=fields,
        )
    except ExecutionRecordError as exc:
        raise _to_http(exc) from exc


@router.get("/projects/{project_id}/execution-records")
def get_mother_execution_records(
    request: Request,
    project_id: int,
    session: dict | None = Depends(require_session),
):
    try:
        return list_execution_records(
            request.app.state.database, mother_project_id=project_id
        )
    except ExecutionRecordError as exc:
        raise _to_http(exc) from exc


@router.get("/sub-projects/{sub_id}/execution-records")
def get_sub_execution_records(
    request: Request,
    sub_id: int,
    session: dict | None = Depends(require_session),
):
    try:
        return list_execution_records(
            request.app.state.database, sub_project_id=sub_id
        )
    except ExecutionRecordError as exc:
        raise _to_http(exc) from exc


@router.get("/execution-records/{record_id}")
def get_execution_record_route(
    request: Request,
    record_id: int,
    session: dict | None = Depends(require_session),
):
    try:
        return get_execution_record(request.app.state.database, record_id)
    except ExecutionRecordError as exc:
        raise _to_http(exc) from exc


@router.patch("/execution-records/{record_id}")
def patch_execution_record(
    request: Request,
    record_id: int,
    payload: ExecutionRecordPatchRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    fields = payload.model_dump(exclude_unset=True)
    revision = fields.pop("revision")
    try:
        return update_execution_record(
            request.app.state.database,
            record_id,
            revision=revision,
            fields=fields,
        )
    except ExecutionRecordError as exc:
        raise _to_http(exc) from exc


@router.post("/execution-records/{record_id}/delete")
def post_execution_record_delete(
    request: Request,
    record_id: int,
    payload: RevisionRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return delete_execution_record(
            request.app.state.database, record_id, revision=payload.revision
        )
    except ExecutionRecordError as exc:
        raise _to_http(exc) from exc


@router.post("/execution-records/{record_id}/link-event")
def post_execution_record_link_event(
    request: Request,
    record_id: int,
    payload: EventLinkRequest,
    response: Response,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        result = link_event(
            request.app.state.database, record_id, event_id=payload.event_id
        )
    except ExecutionRecordError as exc:
        raise _to_http(exc) from exc
    # Idempotent contract: a fresh association answers 201, an existing
    # one answers 200 with the same linked_events body.
    if result.pop("created"):
        response.status_code = 201
    return result


@router.post("/execution-records/{record_id}/unlink-event")
def post_execution_record_unlink_event(
    request: Request,
    record_id: int,
    payload: EventLinkRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return unlink_event(
            request.app.state.database, record_id, event_id=payload.event_id
        )
    except ExecutionRecordError as exc:
        raise _to_http(exc) from exc
