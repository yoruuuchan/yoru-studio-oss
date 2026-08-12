from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from studio.auth import bearer_token
from studio.inbox import (
    InboxError,
    create_item,
    discard_item,
    intake_from_radar,
    list_items,
    restore_item,
)


router = APIRouter(prefix="/api/inbox", tags=["inbox"])


class CreateItemRequest(BaseModel):
    # Required-but-validated-in-domain (same convention as project_routes):
    # a missing or blank title surfaces as the contract's 400, not 422.
    title: str | None = Field(None, max_length=500)
    first_reaction: str | None = None
    links: str | None = None
    # Radar's triple dedup keys (Assessment Q8). Read only on the Bearer
    # channel; ignored on the session channel, which always writes manual.
    radar_topic_id: str | None = Field(None, max_length=500)
    canonical_url: str | None = Field(None, max_length=2000)
    idempotency_key: str | None = Field(None, max_length=500)


def require_session(request: Request) -> dict | None:
    # Mirrors app.py's require_session closure. Local mode bypasses auth for
    # single-user development convenience; remote mode requires a valid session
    # and attaches it to request.state so require_csrf can find it.
    security = request.app.state.security
    if not security.enabled:
        return None
    session = security.get_session(request)
    if session is None:
        raise HTTPException(
            status_code=401,
            detail={"authenticated": False},
        )
    request.state.session = session
    return session


def require_session_or_radar(request: Request) -> dict | None:
    # POST /api/inbox is the only route with two channels. An
    # `Authorization: Bearer` header means Radar is delivering, so the
    # session rules must not fire — post_inbox always calls
    # require_radar_token on that branch before touching the database.
    # Every other inbox route keeps plain require_session: a Bearer header
    # buys nothing on GET, discard or restore.
    if bearer_token(request) is not None:
        return None
    return require_session(request)


def _to_http(exc: InboxError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


def _radar_intake(
    request: Request,
    response: Response,
    payload: CreateItemRequest,
    token: str,
) -> dict:
    # CSRF is deliberately not checked here, and only here. CSRF defends
    # against a third-party page making the browser replay cookies it
    # attaches automatically; no browser ever attaches an Authorization
    # header on another site's behalf, so there is nothing to forge.
    # Demanding a CSRF token from Radar would just make delivery
    # impossible. post_inbox's session branch still runs require_csrf.
    security = request.app.state.security
    security.require_radar_token(request, token)
    try:
        item, deduplicated = intake_from_radar(
            request.app.state.database,
            title=payload.title,
            first_reaction=payload.first_reaction,
            links=payload.links,
            radar_topic_id=payload.radar_topic_id,
            canonical_url=payload.canonical_url,
            idempotency_key=payload.idempotency_key,
        )
    except InboxError as exc:
        raise _to_http(exc) from exc
    # 200 on a repeat, 201 on a fresh row, same body shape either way, so
    # Radar can record the receipt without guessing which happened.
    response.status_code = 200 if deduplicated else 201
    return {"item": item, "deduplicated": deduplicated}


@router.get("")
def get_inbox(
    request: Request,
    status: str = Query("pending"),
    session: dict | None = Depends(require_session),
):
    database = request.app.state.database
    try:
        return list_items(database, status=status)
    except InboxError as exc:
        raise _to_http(exc) from exc


@router.post("", status_code=201)
def post_inbox(
    request: Request,
    payload: CreateItemRequest,
    response: Response,
    session: dict | None = Depends(require_session_or_radar),
):
    token = bearer_token(request)
    if token is not None:
        return _radar_intake(request, response, payload, token)
    security = request.app.state.security
    if security.enabled:
        security.require_csrf(request, "")
    database = request.app.state.database
    try:
        item = create_item(
            database,
            # title is optional on the model so a missing one reaches the
            # domain layer as the contract's 400 instead of pydantic's 422.
            title=payload.title or "",
            first_reaction=payload.first_reaction,
            links=payload.links,
        )
    except InboxError as exc:
        raise _to_http(exc) from exc
    return {"item": item}


@router.post("/{item_id}/discard")
def post_discard(
    request: Request,
    item_id: int,
    session: dict | None = Depends(require_session),
):
    security = request.app.state.security
    if security.enabled:
        security.require_csrf(request, "")
    database = request.app.state.database
    try:
        item = discard_item(database, item_id)
    except InboxError as exc:
        raise _to_http(exc) from exc
    return {"item": item}


@router.post("/{item_id}/restore")
def post_restore(
    request: Request,
    item_id: int,
    session: dict | None = Depends(require_session),
):
    security = request.app.state.security
    if security.enabled:
        security.require_csrf(request, "")
    database = request.app.state.database
    try:
        item = restore_item(database, item_id)
    except InboxError as exc:
        raise _to_http(exc) from exc
    return {"item": item}
