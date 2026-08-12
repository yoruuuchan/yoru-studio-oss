from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from studio.platform_versions import (
    PlatformVersionError,
    change_platform_version_status,
    create_platform_version,
    get_platform_version,
    link_event,
    unlink_event,
    update_platform_version,
)
from studio.web.inbox_routes import require_session


router = APIRouter(prefix="/api", tags=["platform-versions"])


# Required-but-validated-in-domain fields are declared optional here so a
# missing platform/status/… surfaces as the contract's 400, not pydantic's
# 422 (same convention as project_routes).


class PlatformVersionCreateRequest(BaseModel):
    platform: str | None = Field(None, max_length=500)
    title: str | None = Field(None, max_length=500)
    description: str | None = None
    tags: str | None = None
    publish_at: str | None = None
    diff_note: str | None = None


class PlatformVersionPatchRequest(BaseModel):
    revision: int
    platform: str | None = Field(None, max_length=500)
    title: str | None = Field(None, max_length=500)
    description: str | None = None
    tags: str | None = None
    publish_at: str | None = None
    link: str | None = None
    publish_note: str | None = None
    diff_note: str | None = None
    metrics_note: str | None = None
    cover_attachment_id: int | None = None


class PlatformVersionStatusRequest(BaseModel):
    revision: int
    status: str | None = None
    link: str | None = None
    publish_note: str | None = None
    publish_at: str | None = None


class EventLinkRequest(BaseModel):
    event_id: int | None = None


def _to_http(exc: PlatformVersionError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


def _enforce_csrf(request: Request) -> None:
    security = request.app.state.security
    if security.enabled:
        security.require_csrf(request, "")


@router.post("/sub-projects/{sub_id}/platform-versions", status_code=201)
def post_platform_version(
    request: Request,
    sub_id: int,
    payload: PlatformVersionCreateRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    fields = payload.model_dump()
    try:
        return create_platform_version(
            request.app.state.database,
            sub_id,
            platform=fields.pop("platform"),
            extras=fields,
        )
    except PlatformVersionError as exc:
        raise _to_http(exc) from exc


@router.get("/platform-versions/{pv_id}")
def get_platform_version_route(
    request: Request,
    pv_id: int,
    session: dict | None = Depends(require_session),
):
    try:
        return get_platform_version(request.app.state.database, pv_id)
    except PlatformVersionError as exc:
        raise _to_http(exc) from exc


@router.patch("/platform-versions/{pv_id}")
def patch_platform_version(
    request: Request,
    pv_id: int,
    payload: PlatformVersionPatchRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    fields = payload.model_dump(exclude_unset=True)
    revision = fields.pop("revision")
    try:
        return update_platform_version(
            request.app.state.database,
            pv_id,
            revision=revision,
            fields=fields,
        )
    except PlatformVersionError as exc:
        raise _to_http(exc) from exc


@router.post("/platform-versions/{pv_id}/status")
def post_platform_version_status(
    request: Request,
    pv_id: int,
    payload: PlatformVersionStatusRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return change_platform_version_status(
            request.app.state.database,
            pv_id,
            revision=payload.revision,
            status=payload.status,
            link=payload.link,
            publish_note=payload.publish_note,
            publish_at=payload.publish_at,
        )
    except PlatformVersionError as exc:
        raise _to_http(exc) from exc


@router.post("/platform-versions/{pv_id}/link-event")
def post_platform_version_link_event(
    request: Request,
    pv_id: int,
    payload: EventLinkRequest,
    response: Response,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        result = link_event(
            request.app.state.database, pv_id, event_id=payload.event_id
        )
    except PlatformVersionError as exc:
        raise _to_http(exc) from exc
    # Idempotent contract: a fresh association answers 201, an existing
    # one answers 200 with the same linked_events body.
    if result.pop("created"):
        response.status_code = 201
    return result


@router.post("/platform-versions/{pv_id}/unlink-event")
def post_platform_version_unlink_event(
    request: Request,
    pv_id: int,
    payload: EventLinkRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return unlink_event(
            request.app.state.database, pv_id, event_id=payload.event_id
        )
    except PlatformVersionError as exc:
        raise _to_http(exc) from exc
