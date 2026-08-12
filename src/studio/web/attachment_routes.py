from __future__ import annotations

from urllib.parse import quote

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from studio.attachments import (
    AttachmentError,
    create_attachment,
    get_attachment_file,
    get_attachment_thumb,
    list_attachments,
    reorder_attachments,
    restore_attachment,
    soft_delete_attachment,
    update_attachment,
    upload_attachment,
)
from studio.web.inbox_routes import require_session


router = APIRouter(prefix="/api", tags=["attachments"])


# Serve-route caching (perf, not security): the user reopens the same project
# many times a day from a Tokyo-far client, and each visit was re-downloading
# every image because the global middleware slapped `no-store` on the file /
# thumb responses too. `private` keeps Cloudflare and any other shared cache
# from ever storing authenticated bytes; `max-age=86400` lets the browser
# skip a request entirely for a day, and the ETag lets a subsequent visit
# after the day pass through with a 304 instead of a full body.
_SERVE_CACHE_CONTROL = "private, max-age=86400"


# Required-but-validated-in-domain fields are declared optional here so a
# missing kind/location/… surfaces as the contract's 400, not pydantic's 422
# (same convention as project_routes).


class AttachmentCreateRequest(BaseModel):
    kind: str | None = None
    mother_project_id: int | None = None
    sub_project_id: int | None = None
    location: str | None = Field(None, max_length=2000)
    text_content: str | None = None
    role: str | None = Field(None, max_length=100)
    caption: str | None = Field(None, max_length=2000)


class AttachmentPatchRequest(BaseModel):
    revision: int
    caption: str | None = Field(None, max_length=2000)
    role: str | None = Field(None, max_length=100)


class AttachmentReorderRequest(BaseModel):
    mother_project_id: int | None = None
    sub_project_id: int | None = None
    storyboard_shot_id: int | None = None
    ordered_ids: list[int] | None = None
    expected_ordered_ids: list[int] | None = None


class AttachmentRevisionRequest(BaseModel):
    revision: int


def _to_http(exc: AttachmentError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


def _enforce_csrf(request: Request) -> None:
    security = request.app.state.security
    if security.enabled:
        security.require_csrf(request, "")


@router.post("/attachments/upload", status_code=201)
def post_attachment_upload(
    request: Request,
    file: UploadFile | None = File(None),
    mother_project_id: int | None = Form(None),
    sub_project_id: int | None = Form(None),
    storyboard_shot_id: int | None = Form(None),
    role: str | None = Form(None),
    caption: str | None = Form(None),
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    if file is None:
        raise HTTPException(status_code=400, detail="file is required")
    try:
        return upload_attachment(
            request.app.state.database,
            request.app.state.settings,
            stream=file.file,
            original_name=file.filename,
            mother_project_id=mother_project_id,
            sub_project_id=sub_project_id,
            storyboard_shot_id=storyboard_shot_id,
            role=role,
            caption=caption,
        )
    except AttachmentError as exc:
        raise _to_http(exc) from exc


@router.post("/attachments", status_code=201)
def post_attachment(
    request: Request,
    payload: AttachmentCreateRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return create_attachment(
            request.app.state.database,
            kind=payload.kind,
            mother_project_id=payload.mother_project_id,
            sub_project_id=payload.sub_project_id,
            location=payload.location,
            text_content=payload.text_content,
            role=payload.role,
            caption=payload.caption,
        )
    except AttachmentError as exc:
        raise _to_http(exc) from exc


@router.post("/attachments/reorder")
def post_attachments_reorder(
    request: Request,
    payload: AttachmentReorderRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return reorder_attachments(
            request.app.state.database,
            mother_project_id=payload.mother_project_id,
            sub_project_id=payload.sub_project_id,
            storyboard_shot_id=payload.storyboard_shot_id,
            ordered_ids=payload.ordered_ids,
            expected_ordered_ids=payload.expected_ordered_ids,
        )
    except AttachmentError as exc:
        raise _to_http(exc) from exc


@router.get("/attachments")
def get_attachments(
    request: Request,
    mother_project_id: int | None = Query(None),
    sub_project_id: int | None = Query(None),
    storyboard_shot_id: int | None = Query(None),
    deleted: int = Query(0),
    session: dict | None = Depends(require_session),
):
    try:
        return list_attachments(
            request.app.state.database,
            mother_project_id=mother_project_id,
            sub_project_id=sub_project_id,
            storyboard_shot_id=storyboard_shot_id,
            deleted=bool(deleted),
        )
    except AttachmentError as exc:
        raise _to_http(exc) from exc


@router.get("/attachments/{attachment_id}/file")
def get_attachment_file_route(
    request: Request,
    attachment_id: int,
    download: int = Query(0),
    session: dict | None = Depends(require_session),
):
    try:
        info = get_attachment_file(
            request.app.state.database,
            request.app.state.settings,
            attachment_id,
        )
    except AttachmentError as exc:
        raise _to_http(exc) from exc
    # sha256 is content-derived so this is a strong ETag: the same original's
    # bytes always produce the same tag, and the only way to change the tag
    # is to change the bytes (uploads immutably store their sha256).
    etag = f'"{info["sha256"]}"'
    cache_headers = {
        "Cache-Control": _SERVE_CACHE_CONTROL,
        "ETag": etag,
    }
    if request.headers.get("if-none-match") == etag:
        # 304 responses MUST re-carry Cache-Control so the browser can extend
        # the freshness window without another round-trip (RFC 9111 §4.3.4).
        return Response(status_code=304, headers=cache_headers)
    headers = dict(cache_headers)
    if download:
        # RFC 5987 encoded filename; inline serving (no download param)
        # deliberately sends no Content-Disposition — validated bitmaps are
        # safe to render, and the global nosniff header is already set.
        encoded = quote(info["original_name"], safe="")
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{encoded}"
    return FileResponse(
        info["path"], media_type=info["mime_type"], headers=headers
    )


@router.get("/attachments/{attachment_id}/thumb")
def get_attachment_thumb_route(
    request: Request,
    attachment_id: int,
    session: dict | None = Depends(require_session),
):
    try:
        info = get_attachment_thumb(
            request.app.state.database,
            request.app.state.settings,
            attachment_id,
        )
    except AttachmentError as exc:
        raise _to_http(exc) from exc
    # Thumbnails have no stored content hash — the generation pipeline writes
    # the JPEG once and the row only records that it exists. size+mtime_ns of
    # the JPEG on disk changes iff the file is (re)written, which is exactly
    # when we need the ETag to move. Hex-encoded so it stays short in headers.
    stat = info["path"].stat()
    etag = f'"{stat.st_size:x}-{stat.st_mtime_ns:x}"'
    cache_headers = {
        "Cache-Control": _SERVE_CACHE_CONTROL,
        "ETag": etag,
    }
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=cache_headers)
    return FileResponse(
        info["path"], media_type=info["mime_type"], headers=cache_headers
    )


@router.patch("/attachments/{attachment_id}")
def patch_attachment(
    request: Request,
    attachment_id: int,
    payload: AttachmentPatchRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    fields = payload.model_dump(exclude_unset=True)
    revision = fields.pop("revision")
    try:
        return update_attachment(
            request.app.state.database,
            attachment_id,
            revision=revision,
            fields=fields,
        )
    except AttachmentError as exc:
        raise _to_http(exc) from exc


@router.post("/attachments/{attachment_id}/delete")
def post_attachment_delete(
    request: Request,
    attachment_id: int,
    payload: AttachmentRevisionRequest,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return soft_delete_attachment(
            request.app.state.database,
            request.app.state.settings,
            attachment_id,
            revision=payload.revision,
        )
    except AttachmentError as exc:
        raise _to_http(exc) from exc


@router.post("/attachments/{attachment_id}/restore")
def post_attachment_restore(
    request: Request,
    attachment_id: int,
    session: dict | None = Depends(require_session),
):
    _enforce_csrf(request)
    try:
        return restore_attachment(
            request.app.state.database,
            request.app.state.settings,
            attachment_id,
        )
    except AttachmentError as exc:
        raise _to_http(exc) from exc
