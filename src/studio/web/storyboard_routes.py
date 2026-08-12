from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel

from studio.storyboard import (
    StoryboardError,
    copy_shot,
    create_shot,
    delete_shot,
    get_shot,
    list_shots,
    reorder_shots,
    update_shot,
)
from studio.storyboard_export import build_storyboard_xlsx
from studio.web.inbox_routes import require_session


XLSX_MEDIA_TYPE = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
)


router = APIRouter(prefix="/api", tags=["storyboard"])


# description and shot_status are declared optional here so a missing or bad
# value surfaces as the contract's 400 from the domain layer, not pydantic's
# 422 — same convention as execution_record_routes. sort_order is absent on
# purpose: it is server-assigned on create and only reorder can change it.


class ShotCreateRequest(BaseModel):
    description: str | None = None
    shot_size: str | None = None
    camera_position: str | None = None
    movement: str | None = None
    equipment: str | None = None
    location: str | None = None
    props: str | None = None
    sound: str | None = None
    shot_status: str | None = None
    field_note: str | None = None


class ShotPatchRequest(BaseModel):
    revision: int
    description: str | None = None
    shot_size: str | None = None
    camera_position: str | None = None
    movement: str | None = None
    equipment: str | None = None
    location: str | None = None
    props: str | None = None
    sound: str | None = None
    shot_status: str | None = None
    field_note: str | None = None


class ShotReorderRequest(BaseModel):
    ordered_ids: list[int] | None = None
    expected_ordered_ids: list[int] | None = None


class RevisionRequest(BaseModel):
    revision: int


def _to_http(exc: StoryboardError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


def _enforce_csrf(request: Request) -> None:
    security = request.app.state.security
    if security.enabled:
        security.require_csrf(request, "")


@router.get("/sub-projects/{sub_id}/shots")
def get_sub_shots(
    request: Request,
    sub_id: int,
    session: dict | None = Depends(require_session),
):
    try:
        return list_shots(request.app.state.database, sub_id)
    except StoryboardError as exc:
        raise _to_http(exc) from exc


@router.get("/sub-projects/{sub_id}/storyboard/export.xlsx")
def get_storyboard_export_xlsx(
    request: Request,
    sub_id: int,
    session: dict | None = Depends(require_session),
):
    # GET with no side effects, cookie auth only — same pattern as
    # /api/export/latest/file. Skips CSRF for the same reason: an <a href>
    # download is the point, and no third-party site can add an
    # Authorization header to forge one. 401 comes from require_session, 404
    # from build_storyboard_xlsx via StoryboardError.
    try:
        payload, filename = build_storyboard_xlsx(
            request.app.state.database, sub_id
        )
    except StoryboardError as exc:
        raise _to_http(exc) from exc
    encoded = quote(filename, safe="")
    return Response(
        content=payload,
        media_type=XLSX_MEDIA_TYPE,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded}"
        },
    )


@router.post("/sub-projects/{sub_id}/shots", status_code=201)
def post_sub_shot(
    request: Request,
    sub_id: int,
    payload: ShotCreateRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return create_shot(
            request.app.state.database, sub_id, fields=payload.model_dump()
        )
    except StoryboardError as exc:
        raise _to_http(exc) from exc


@router.post("/sub-projects/{sub_id}/shots/reorder")
def post_sub_shots_reorder(
    request: Request,
    sub_id: int,
    payload: ShotReorderRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return reorder_shots(
            request.app.state.database,
            sub_id,
            ordered_ids=payload.ordered_ids,
            expected_ordered_ids=payload.expected_ordered_ids,
        )
    except StoryboardError as exc:
        raise _to_http(exc) from exc


@router.get("/shots/{shot_id}")
def get_shot_route(
    request: Request,
    shot_id: int,
    session: dict | None = Depends(require_session),
):
    try:
        return get_shot(request.app.state.database, shot_id)
    except StoryboardError as exc:
        raise _to_http(exc) from exc


@router.patch("/shots/{shot_id}")
def patch_shot(
    request: Request,
    shot_id: int,
    payload: ShotPatchRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    # exclude_unset keeps "absent" distinguishable from "cleared to empty".
    fields = payload.model_dump(exclude_unset=True)
    revision = fields.pop("revision")
    try:
        return update_shot(
            request.app.state.database,
            shot_id,
            revision=revision,
            fields=fields,
        )
    except StoryboardError as exc:
        raise _to_http(exc) from exc


@router.post("/shots/{shot_id}/copy", status_code=201)
def post_shot_copy(
    request: Request,
    shot_id: int,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return copy_shot(request.app.state.database, shot_id)
    except StoryboardError as exc:
        raise _to_http(exc) from exc


@router.post("/shots/{shot_id}/delete")
def post_shot_delete(
    request: Request,
    shot_id: int,
    payload: RevisionRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return delete_shot(
            request.app.state.database,
            request.app.state.settings,
            shot_id,
            revision=payload.revision,
        )
    except StoryboardError as exc:
        raise _to_http(exc) from exc
