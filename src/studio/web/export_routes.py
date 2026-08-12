from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse

from studio.exporting import create_export, latest_export
from studio.web.inbox_routes import require_session


router = APIRouter(prefix="/api", tags=["export"])


# Both handlers are plain `def`, like every route in this package. That is
# not cosmetic: Starlette runs sync handlers in a threadpool, so a
# multi-second zip build never blocks the event loop and /health keeps
# answering inside the Dockerfile healthcheck's 5s timeout. Do not turn
# these into `async def`.


def _enforce_csrf(request: Request) -> None:
    security = request.app.state.security
    if security.enabled:
        security.require_csrf(request, "")


@router.post("/export")
def post_export(
    request: Request,
    session: dict | None = Depends(require_session),
):
    # Creating is a write, so it is a POST carrying CSRF. Downloading is a
    # separate GET the browser can navigate to; one GET that both built and
    # streamed would rebuild the archive on every retry.
    _enforce_csrf(request)
    summary = create_export(
        request.app.state.database, request.app.state.settings
    )
    # create_export's absolute path is for the CLI, where an operator is on
    # the box. This body lands in a browser, which has no use for a server
    # path and no business learning the deployment layout.
    summary["filename"] = Path(summary.pop("path")).name
    return summary


@router.get("/export/latest/file")
def get_latest_export_file(
    request: Request,
    session: dict | None = Depends(require_session),
):
    # No parameters: "newest" is resolved server-side and the export
    # directory is never mounted as static files.
    path = latest_export(request.app.state.settings)
    if path is None:
        raise HTTPException(status_code=404, detail="no export available")
    # RFC 5987 form, matching attachment_routes' download header. The name
    # is ASCII anyway; one convention beats two.
    encoded = quote(path.name, safe="")
    return FileResponse(
        path,
        media_type="application/zip",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded}"
        },
    )
