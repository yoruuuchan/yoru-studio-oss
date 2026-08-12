from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from studio.db import Database
from studio.timefmt import iso_z, utc_now_iso

# Single-account Alpha: one user, one workspace, both seeded as id 1.
WORKSPACE_ID = 1
USER_ID = 1

RECYCLE_DAYS = 7  # PRD 2.1: fixed, not a setting

# Radar's dedup keys in Assessment Q8's priority order: strongest first —
# one key per delivery, then per topic, then per link. These are also the
# columns of the three partial unique indexes in 0001_initial.sql. Fixed
# literals, never caller-supplied, so interpolating them into SQL below is
# not an injection surface.
RADAR_DEDUP_COLUMNS = ("idempotency_key", "radar_topic_id", "canonical_url")


class InboxError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _row_to_item(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "source": row["source"],
        "first_reaction": row["first_reaction"],
        "links": row["links"],
        "status": row["status"],
        "discarded_at": row["discarded_at"],
        "purge_after": row["purge_after"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _log(connection, item_id: int, action: str, detail: str | None = None) -> None:
    connection.execute(
        """
        INSERT INTO activity_log(
            workspace_id, actor_user_id, inbox_item_id, action, detail
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (WORKSPACE_ID, USER_ID, item_id, action, detail),
    )


def list_items(database: Database, *, status: str = "pending") -> dict[str, Any]:
    if status not in {"pending", "discarded"}:
        raise InboxError(400, "status must be pending or discarded")
    with database.connect() as connection:
        rows = connection.execute(
            """
            SELECT * FROM inbox_items
            WHERE workspace_id = ? AND status = ?
            ORDER BY created_at DESC, id DESC
            """,
            (WORKSPACE_ID, status),
        ).fetchall()
        counts = {
            row["status"]: row["n"]
            for row in connection.execute(
                """
                SELECT status, COUNT(*) AS n FROM inbox_items
                WHERE workspace_id = ?
                GROUP BY status
                """,
                (WORKSPACE_ID,),
            ).fetchall()
        }
    return {
        "items": [_row_to_item(row) for row in rows],
        "counts": {
            "pending": counts.get("pending", 0),
            "discarded": counts.get("discarded", 0),
        },
    }


def _insert_manual_row(
    connection,
    *,
    title: str,
    first_reaction: str | None,
    links: str | None,
    log_detail: str | None,
) -> dict[str, Any]:
    """Connection-taking manual insertion; shared by session create_item and
    the MCP capture_inspiration tool.

    The MCP path needs to sit inside the idempotency ledger's shared
    transaction (spec §6.4), so the write logic lives here rather than
    inside a function that opens its own; ``create_item`` wraps this with a
    transaction, MCP passes the ledger's connection through.

    ``log_detail`` lets each channel attach its own structured trace to
    ``activity_log.detail`` (MCP writes the ``channel``/``tool``/... JSON
    that spec §6 defines; the session channel passes ``None``).
    """
    cleaned = title.strip()
    if not cleaned:
        raise InboxError(400, "title is required")
    now = utc_now_iso()
    cursor = connection.execute(
        """
        INSERT INTO inbox_items(
            workspace_id, created_by, title, source,
            first_reaction, links, created_at, updated_at
        ) VALUES (?, ?, ?, 'manual', ?, ?, ?, ?)
        """,
        (
            WORKSPACE_ID,
            USER_ID,
            cleaned,
            _clean(first_reaction),
            _clean(links),
            now,
            now,
        ),
    )
    item_id = int(cursor.lastrowid)
    _log(connection, item_id, "created", log_detail)
    row = connection.execute(
        "SELECT * FROM inbox_items WHERE id = ?", (item_id,)
    ).fetchone()
    return _row_to_item(row)


def create_item(
    database: Database,
    *,
    title: str,
    first_reaction: str | None = None,
    links: str | None = None,
) -> dict[str, Any]:
    with database.transaction() as connection:
        return _insert_manual_row(
            connection,
            title=title,
            first_reaction=first_reaction,
            links=links,
            log_detail=None,
        )


def _clean(value: str | None) -> str | None:
    return (value or "").strip() or None


def _find_radar_duplicate(connection, keys: dict[str, str | None]) -> Any:
    for column in RADAR_DEDUP_COLUMNS:
        value = keys[column]
        if value is None:
            # A NULL key matches nothing, exactly as the partial unique
            # indexes (WHERE ... IS NOT NULL) treat it.
            continue
        row = connection.execute(
            f"""
            SELECT * FROM inbox_items
            WHERE workspace_id = ? AND {column} = ?
            """,
            (WORKSPACE_ID, value),
        ).fetchone()
        if row is not None:
            return row
    return None


def intake_from_radar(
    database: Database,
    *,
    title: str | None,
    first_reaction: str | None = None,
    links: str | None = None,
    radar_topic_id: str | None = None,
    canonical_url: str | None = None,
    idempotency_key: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """Accept one Radar delivery. Returns (item, deduplicated).

    A repeat delivery is not an error (Assessment Q8): it hands back the
    row that already exists, which is how Radar clears its "delivered but
    shown as failed" limbo. That holds even when the existing row was
    already discarded or converted — Yoru has judged that topic, and a
    re-delivery must neither overturn her nor slip a second copy past her
    into the inbox.
    """
    cleaned = _clean(title)
    if not cleaned:
        raise InboxError(400, "title is required")
    keys = {
        "idempotency_key": _clean(idempotency_key),
        "radar_topic_id": _clean(radar_topic_id),
        "canonical_url": _clean(canonical_url),
    }
    now = utc_now_iso()
    with database.transaction() as connection:
        row = _find_radar_duplicate(connection, keys)
        if row is not None:
            return _row_to_item(row), True
        try:
            cursor = connection.execute(
                """
                INSERT INTO inbox_items(
                    workspace_id, created_by, title, source,
                    first_reaction, links, radar_topic_id, canonical_url,
                    idempotency_key, created_at, updated_at
                ) VALUES (?, ?, ?, 'radar', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    WORKSPACE_ID,
                    USER_ID,
                    cleaned,
                    _clean(first_reaction),
                    _clean(links),
                    keys["radar_topic_id"],
                    keys["canonical_url"],
                    keys["idempotency_key"],
                    now,
                    now,
                ),
            )
        except sqlite3.IntegrityError:
            # A competing delivery landed between the lookup and this
            # insert, and one of the partial unique indexes rejected us.
            # Re-run the same lookup and return the winner: a 500 here
            # would drop Radar straight back into the limbo Q8 removes.
            row = _find_radar_duplicate(connection, keys)
            if row is None:
                raise  # not a dedup clash — a genuine constraint failure
            return _row_to_item(row), True
        item_id = int(cursor.lastrowid)
        _log(connection, item_id, "created", "radar")
        row = connection.execute(
            "SELECT * FROM inbox_items WHERE id = ?", (item_id,)
        ).fetchone()
    return _row_to_item(row), False


def _get_row(connection, item_id: int) -> Any:
    row = connection.execute(
        "SELECT * FROM inbox_items WHERE id = ? AND workspace_id = ?",
        (item_id, WORKSPACE_ID),
    ).fetchone()
    if row is None:
        raise InboxError(404, "inbox item not found")
    return row


def discard_item(database: Database, item_id: int) -> dict[str, Any]:
    now_dt = datetime.now(UTC)
    with database.transaction() as connection:
        row = _get_row(connection, item_id)
        if row["status"] == "discarded":
            return _row_to_item(row)  # idempotent
        if row["status"] == "converted":
            raise InboxError(409, "converted items cannot be discarded")
        connection.execute(
            """
            UPDATE inbox_items
            SET status = 'discarded', discarded_at = ?, purge_after = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                iso_z(now_dt),
                iso_z(now_dt + timedelta(days=RECYCLE_DAYS)),
                iso_z(now_dt),
                item_id,
            ),
        )
        _log(connection, item_id, "discarded")
        row = connection.execute(
            "SELECT * FROM inbox_items WHERE id = ?", (item_id,)
        ).fetchone()
    return _row_to_item(row)


def restore_item(database: Database, item_id: int) -> dict[str, Any]:
    now = utc_now_iso()
    with database.transaction() as connection:
        row = _get_row(connection, item_id)
        if row["status"] == "pending":
            return _row_to_item(row)  # idempotent
        if row["status"] != "discarded":
            raise InboxError(409, "only discarded items can be restored")
        connection.execute(
            """
            UPDATE inbox_items
            SET status = 'pending', discarded_at = NULL, purge_after = NULL,
                updated_at = ?
            WHERE id = ?
            """,
            (now, item_id),
        )
        _log(connection, item_id, "restored")
        row = connection.execute(
            "SELECT * FROM inbox_items WHERE id = ?", (item_id,)
        ).fetchone()
    return _row_to_item(row)
