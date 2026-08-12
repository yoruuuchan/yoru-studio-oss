from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from studio.backups import latest_database_backup, read_capacity_status
from studio.web.inbox_routes import require_session


router = APIRouter(prefix="/api/system", tags=["system"])


# Plain `def` like every route in this package: Starlette runs sync handlers
# in a threadpool, so the file read never blocks the event loop.


@router.get("/backup-status")
def get_backup_status(
    request: Request,
    session: dict | None = Depends(require_session),
):
    # Read-only aggregation (7.2b-2): the latest database_backups row plus
    # the host's restic capacity file. Both readers report "unknown" with a
    # reason instead of raising, so this endpoint never turns a missing file
    # into a 500 — see studio.backups for the degradation rules.
    settings = request.app.state.settings
    return {
        "database_backup": latest_database_backup(
            request.app.state.database
        ),
        "repository_capacity": read_capacity_status(
            settings.paths.backup_state_dir
        ),
    }
