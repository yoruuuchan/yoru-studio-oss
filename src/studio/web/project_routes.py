from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from studio.projects import (
    ProjectError,
    change_project_lifecycle,
    change_sub_lifecycle,
    convert_inbox_item,
    copy_project,
    copy_sub_project,
    create_checklist_item,
    create_project,
    create_sub_project,
    delete_checklist_item,
    delete_project,
    fast_track_create,
    fast_track_inbox_item,
    get_project,
    get_sub_project,
    list_projects,
    reorder_checklist,
    reorder_sub_projects,
    update_checklist_item,
    update_project,
    update_sub_project,
)
from studio.schedule import ScheduleError
from studio.web.inbox_routes import require_session


router = APIRouter(prefix="/api", tags=["projects"])


# Required-but-validated-in-domain fields are declared optional here so a
# missing name/category/… surfaces as the contract's 400, not pydantic's 422.


class ProjectCreateRequest(BaseModel):
    name: str | None = Field(None, max_length=500)
    category: str | None = None
    topic: str | None = None
    creative_intent: str | None = None
    core_view: str | None = None
    target_audience: str | None = None
    narrative_direction: str | None = None
    default_column: str | None = None
    source_info: str | None = None
    test_environment: str | None = None
    conclusions: str | None = None
    risks: str | None = None
    uncertainties: str | None = None
    version_region: str | None = None
    next_step: str | None = None


class ProjectPatchRequest(BaseModel):
    revision: int
    name: str | None = Field(None, max_length=500)
    category: str | None = None
    topic: str | None = None
    creative_intent: str | None = None
    core_view: str | None = None
    target_audience: str | None = None
    narrative_direction: str | None = None
    default_column: str | None = None
    source_info: str | None = None
    test_environment: str | None = None
    conclusions: str | None = None
    risks: str | None = None
    uncertainties: str | None = None
    version_region: str | None = None
    next_step: str | None = None


class ProjectLifecycleRequest(BaseModel):
    revision: int
    lifecycle: str | None = None
    end_reason: str | None = None
    end_note: str | None = None
    pause_reason: str | None = None
    next_check_at: str | None = None


class RevisionRequest(BaseModel):
    revision: int


class SubCreateRequest(BaseModel):
    name: str | None = Field(None, max_length=500)
    sub_type: str | None = None
    content_column: str | None = None
    goal: str | None = None
    completion_criteria: str | None = None
    target_reader: str | None = None
    content_structure: str | None = None
    next_step: str | None = None


class SubPatchRequest(BaseModel):
    revision: int
    name: str | None = Field(None, max_length=500)
    sub_type: str | None = None
    publish_intent: str | None = None
    content_column: str | None = None
    review_status: str | None = None
    goal: str | None = None
    completion_criteria: str | None = None
    target_reader: str | None = None
    content_structure: str | None = None
    next_step: str | None = None


class SubLifecycleRequest(BaseModel):
    revision: int
    lifecycle: str | None = None
    pause_reason: str | None = None
    next_check_at: str | None = None
    abandon_reason: str | None = None


class ReorderRequest(BaseModel):
    ordered_ids: list[int] | None = None
    expected_ordered_ids: list[int] | None = None


class ChecklistCreateRequest(BaseModel):
    title: str | None = Field(None, max_length=500)


class ChecklistPatchRequest(BaseModel):
    revision: int
    title: str | None = Field(None, max_length=500)
    is_done: bool | None = None


class ConvertRequest(BaseModel):
    category: str | None = None
    name: str | None = Field(None, max_length=500)


class FastTrackRequest(BaseModel):
    name: str | None = Field(None, max_length=500)
    sub_type: str | None = None
    mother_project_id: int | None = None
    lifecycle: str | None = None
    # Optional deadline event created in the same transaction; validated in
    # studio.schedule (its errors surface as the schedule contract's 400s).
    deadline: dict[str, Any] | None = None


def _to_http(exc: ProjectError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


def _enforce_csrf(request: Request) -> None:
    security = request.app.state.security
    if security.enabled:
        security.require_csrf(request, "")


# ---------------------------------------------------------------------------
# Mother projects
# ---------------------------------------------------------------------------


@router.get("/projects")
def get_projects_route(
    request: Request,
    lifecycle: str | None = Query(None),
    category: str | None = Query(None),
    session: dict | None = Depends(require_session),
):
    try:
        return list_projects(
            request.app.state.database, lifecycle=lifecycle, category=category
        )
    except ProjectError as exc:
        raise _to_http(exc) from exc


@router.post("/projects", status_code=201)
def post_project(
    request: Request,
    payload: ProjectCreateRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    fields = payload.model_dump()
    try:
        return create_project(
            request.app.state.database,
            name=fields.pop("name"),
            category=fields.pop("category"),
            extras=fields,
        )
    except ProjectError as exc:
        raise _to_http(exc) from exc


@router.get("/projects/{project_id}")
def get_project_route(
    request: Request,
    project_id: int,
    session: dict | None = Depends(require_session),
):
    try:
        return get_project(request.app.state.database, project_id)
    except ProjectError as exc:
        raise _to_http(exc) from exc


@router.patch("/projects/{project_id}")
def patch_project(
    request: Request,
    project_id: int,
    payload: ProjectPatchRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    fields = payload.model_dump(exclude_unset=True)
    revision = fields.pop("revision")
    try:
        return update_project(
            request.app.state.database,
            project_id,
            revision=revision,
            fields=fields,
        )
    except ProjectError as exc:
        raise _to_http(exc) from exc


@router.post("/projects/{project_id}/lifecycle")
def post_project_lifecycle(
    request: Request,
    project_id: int,
    payload: ProjectLifecycleRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return change_project_lifecycle(
            request.app.state.database,
            project_id,
            revision=payload.revision,
            lifecycle=payload.lifecycle,
            end_reason=payload.end_reason,
            end_note=payload.end_note,
            pause_reason=payload.pause_reason,
            next_check_at=payload.next_check_at,
        )
    except ProjectError as exc:
        raise _to_http(exc) from exc


@router.post("/projects/{project_id}/copy", status_code=201)
def post_project_copy(
    request: Request,
    project_id: int,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return copy_project(request.app.state.database, project_id)
    except ProjectError as exc:
        raise _to_http(exc) from exc


@router.post("/projects/{project_id}/delete")
def post_project_delete(
    request: Request,
    project_id: int,
    payload: RevisionRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return delete_project(
            request.app.state.database, project_id, revision=payload.revision
        )
    except ProjectError as exc:
        raise _to_http(exc) from exc


# ---------------------------------------------------------------------------
# Sub-projects
# ---------------------------------------------------------------------------


@router.post("/projects/{project_id}/subs", status_code=201)
def post_sub_project(
    request: Request,
    project_id: int,
    payload: SubCreateRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    fields = payload.model_dump()
    try:
        return create_sub_project(
            request.app.state.database,
            project_id,
            name=fields.pop("name"),
            sub_type=fields.pop("sub_type"),
            extras=fields,
        )
    except ProjectError as exc:
        raise _to_http(exc) from exc


@router.post("/projects/{project_id}/subs/reorder")
def post_subs_reorder(
    request: Request,
    project_id: int,
    payload: ReorderRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return reorder_sub_projects(
            request.app.state.database,
            project_id,
            ordered_ids=payload.ordered_ids,
            expected_ordered_ids=payload.expected_ordered_ids,
        )
    except ProjectError as exc:
        raise _to_http(exc) from exc


@router.get("/sub-projects/{sub_id}")
def get_sub_project_route(
    request: Request,
    sub_id: int,
    session: dict | None = Depends(require_session),
):
    try:
        return get_sub_project(request.app.state.database, sub_id)
    except ProjectError as exc:
        raise _to_http(exc) from exc


@router.patch("/sub-projects/{sub_id}")
def patch_sub_project(
    request: Request,
    sub_id: int,
    payload: SubPatchRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    fields = payload.model_dump(exclude_unset=True)
    revision = fields.pop("revision")
    try:
        return update_sub_project(
            request.app.state.database,
            sub_id,
            revision=revision,
            fields=fields,
        )
    except ProjectError as exc:
        raise _to_http(exc) from exc


@router.post("/sub-projects/{sub_id}/lifecycle")
def post_sub_lifecycle(
    request: Request,
    sub_id: int,
    payload: SubLifecycleRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return change_sub_lifecycle(
            request.app.state.database,
            sub_id,
            revision=payload.revision,
            lifecycle=payload.lifecycle,
            pause_reason=payload.pause_reason,
            next_check_at=payload.next_check_at,
            abandon_reason=payload.abandon_reason,
        )
    except ProjectError as exc:
        raise _to_http(exc) from exc


@router.post("/sub-projects/{sub_id}/copy", status_code=201)
def post_sub_copy(
    request: Request,
    sub_id: int,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return copy_sub_project(request.app.state.database, sub_id)
    except ProjectError as exc:
        raise _to_http(exc) from exc


# ---------------------------------------------------------------------------
# Checklist
# ---------------------------------------------------------------------------


@router.post("/sub-projects/{sub_id}/checklist", status_code=201)
def post_checklist_item(
    request: Request,
    sub_id: int,
    payload: ChecklistCreateRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return create_checklist_item(
            request.app.state.database, sub_id, title=payload.title
        )
    except ProjectError as exc:
        raise _to_http(exc) from exc


@router.post("/sub-projects/{sub_id}/checklist/reorder")
def post_checklist_reorder(
    request: Request,
    sub_id: int,
    payload: ReorderRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return reorder_checklist(
            request.app.state.database,
            sub_id,
            ordered_ids=payload.ordered_ids,
            expected_ordered_ids=payload.expected_ordered_ids,
        )
    except ProjectError as exc:
        raise _to_http(exc) from exc


@router.patch("/checklist/{item_id}")
def patch_checklist_item(
    request: Request,
    item_id: int,
    payload: ChecklistPatchRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    fields = payload.model_dump(exclude_unset=True)
    revision = fields.pop("revision")
    try:
        return update_checklist_item(
            request.app.state.database,
            item_id,
            revision=revision,
            fields=fields,
        )
    except ProjectError as exc:
        raise _to_http(exc) from exc


@router.post("/checklist/{item_id}/delete")
def post_checklist_delete(
    request: Request,
    item_id: int,
    payload: RevisionRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return delete_checklist_item(
            request.app.state.database, item_id, revision=payload.revision
        )
    except ProjectError as exc:
        raise _to_http(exc) from exc


# ---------------------------------------------------------------------------
# Inbox conversion + fast track
# ---------------------------------------------------------------------------


@router.post("/inbox/{item_id}/convert", status_code=201)
def post_inbox_convert(
    request: Request,
    item_id: int,
    payload: ConvertRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return convert_inbox_item(
            request.app.state.database,
            item_id,
            category=payload.category,
            name=payload.name,
        )
    except ProjectError as exc:
        raise _to_http(exc) from exc


@router.post("/inbox/{item_id}/fast-track", status_code=201)
def post_inbox_fast_track(
    request: Request,
    item_id: int,
    payload: FastTrackRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return fast_track_inbox_item(
            request.app.state.database,
            item_id,
            name=payload.name,
            sub_type=payload.sub_type,
            mother_project_id=payload.mother_project_id,
            lifecycle=payload.lifecycle,
            deadline=payload.deadline,
        )
    except ProjectError as exc:
        raise _to_http(exc) from exc
    except ScheduleError as exc:
        raise HTTPException(
            status_code=exc.status_code, detail=exc.detail
        ) from exc


@router.post("/fast-track", status_code=201)
def post_fast_track(
    request: Request,
    payload: FastTrackRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return fast_track_create(
            request.app.state.database,
            name=payload.name,
            sub_type=payload.sub_type,
            mother_project_id=payload.mother_project_id,
            lifecycle=payload.lifecycle,
            deadline=payload.deadline,
        )
    except ProjectError as exc:
        raise _to_http(exc) from exc
    except ScheduleError as exc:
        raise HTTPException(
            status_code=exc.status_code, detail=exc.detail
        ) from exc
