from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from studio.review_records import (
    ReviewRecordError,
    create_review,
    delete_review,
    get_review,
    update_review,
)
from studio.web.inbox_routes import require_session


router = APIRouter(prefix="/api", tags=["review-records"])


# Every content field is optional prose with no length cap (PRD 8.4:
# structure, not obligation). review_kind is declared optional here so a bad
# value surfaces as the contract's 400 from the domain layer, not pydantic's
# 422 — same convention as execution_record_routes.


class ReviewCreateRequest(BaseModel):
    review_kind: str | None = None
    satisfaction: str | None = None
    intent_realized: str | None = None
    biggest_problem: str | None = None
    next_adjustment: str | None = None
    reusable_assets_note: str | None = None
    production_time_note: str | None = None
    publish_data_note: str | None = None
    platform_diff_note: str | None = None
    packaging_note: str | None = None
    workflow_issues: str | None = None
    derived_content_note: str | None = None


class ReviewPatchRequest(BaseModel):
    revision: int
    review_kind: str | None = None
    satisfaction: str | None = None
    intent_realized: str | None = None
    biggest_problem: str | None = None
    next_adjustment: str | None = None
    reusable_assets_note: str | None = None
    production_time_note: str | None = None
    publish_data_note: str | None = None
    platform_diff_note: str | None = None
    packaging_note: str | None = None
    workflow_issues: str | None = None
    derived_content_note: str | None = None


class RevisionRequest(BaseModel):
    revision: int


def _to_http(exc: ReviewRecordError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


def _enforce_csrf(request: Request) -> None:
    security = request.app.state.security
    if security.enabled:
        security.require_csrf(request, "")


@router.get("/sub-projects/{sub_id}/review")
def get_sub_review(
    request: Request,
    sub_id: int,
    session: dict | None = Depends(require_session),
):
    try:
        return get_review(request.app.state.database, sub_id)
    except ReviewRecordError as exc:
        raise _to_http(exc) from exc


@router.post("/sub-projects/{sub_id}/review", status_code=201)
def post_sub_review(
    request: Request,
    sub_id: int,
    payload: ReviewCreateRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return create_review(
            request.app.state.database, sub_id, fields=payload.model_dump()
        )
    except ReviewRecordError as exc:
        raise _to_http(exc) from exc


@router.patch("/review-records/{review_id}")
def patch_review_record(
    request: Request,
    review_id: int,
    payload: ReviewPatchRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    # exclude_unset keeps "absent" distinguishable from "cleared to empty".
    fields = payload.model_dump(exclude_unset=True)
    revision = fields.pop("revision")
    try:
        return update_review(
            request.app.state.database,
            review_id,
            revision=revision,
            fields=fields,
        )
    except ReviewRecordError as exc:
        raise _to_http(exc) from exc


@router.post("/review-records/{review_id}/delete")
def post_review_record_delete(
    request: Request,
    review_id: int,
    payload: RevisionRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return delete_review(
            request.app.state.database, review_id, revision=payload.revision
        )
    except ReviewRecordError as exc:
        raise _to_http(exc) from exc
