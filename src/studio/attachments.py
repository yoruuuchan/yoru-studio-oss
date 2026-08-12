from __future__ import annotations

import hashlib
import os
import shutil
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO

from PIL import Image, ImageOps

from studio.config import AppSettings
from studio.db import Database
from studio.timefmt import iso_z, utc_now_iso

# Single-account Alpha: one user, one workspace, both seeded as id 1.
WORKSPACE_ID = 1
USER_ID = 1

# Non-file material kinds creatable via the JSON endpoint. 'uploaded' rows
# only ever come from the multipart upload path.
MATERIAL_KINDS = ("path_ref", "external_link", "text_note")

# Alpha accepts bitmaps only (Assessment 5.2): SVG is script-capable and is
# rejected by simply not being on this whitelist. Extension maps to the
# Pillow format name the content sniff must agree with.
EXTENSION_FORMATS = {
    "jpg": "JPEG",
    "jpeg": "JPEG",
    "png": "PNG",
    "webp": "WEBP",
    "gif": "GIF",
}

# The served Content-Type comes from the sniffed format, never from the
# client-declared Content-Type (which is ignored entirely).
FORMAT_MIME = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
    "GIF": "image/gif",
}

RECYCLE_WINDOW_DAYS = 30
TMP_MAX_AGE_HOURS = 24
STREAM_CHUNK_BYTES = 1024 * 1024
ORIGINAL_NAME_MAX_CHARS = 200

THUMB_MAX_EDGE = 480
THUMB_JPEG_QUALITY = 80
THUMB_BATCH_LIMIT = 5
# Sentinel written to thumb_path when generation failed: keeps the failure
# visible in the row and excludes it from the "thumb_path IS NULL" work
# query, so a corrupt image never becomes a retry death-loop.
THUMB_FAILED = "FAILED"


class AttachmentError(Exception):
    def __init__(self, status_code: int, detail: Any) -> None:
        super().__init__(str(detail))
        self.status_code = status_code
        self.detail = detail


def _revision_conflict(current: dict[str, Any]) -> AttachmentError:
    return AttachmentError(
        409,
        {
            "code": "revision_conflict",
            "message": "revision conflict",
            "current": current,
        },
    )


def _order_conflict(ordered_ids: list[int]) -> AttachmentError:
    return AttachmentError(
        409,
        {
            "code": "order_conflict",
            "message": "order changed elsewhere",
            "current": {"ordered_ids": ordered_ids},
        },
    )


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def _clean_optional(value: str | None) -> str | None:
    cleaned = (value or "").strip()
    return cleaned or None


def _clean_role(value: str | None) -> str:
    # role is NOT NULL with default 'general'; empty input means default.
    return _clean_optional(value) or "general"


def _sanitize_original_name(raw: str | None) -> str:
    # Assessment 5.2: never trust client path components. Keep only the
    # basename (either separator convention), strip control characters, and
    # cap the length. The result is display data only — it never touches the
    # filesystem path (storage names are server-generated UUIDs).
    name = (raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if ord(ch) >= 32 and ord(ch) != 127)
    name = name.strip()
    if name in ("", ".", ".."):
        return ""
    return name[:ORIGINAL_NAME_MAX_CHARS]


def _extension_of(name: str) -> str | None:
    if "." not in name:
        return None
    return name.rsplit(".", 1)[1].lower() or None


def _sniff_format(head: bytes) -> str | None:
    # Content sniffing on magic bytes; the client Content-Type is ignored.
    if head.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "GIF"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "WEBP"
    return None


def _configure_pillow(settings: AppSettings) -> None:
    # Decompression-bomb ceiling for every Pillow decode in this process.
    # The explicit width*height check below gives a deterministic 400 at
    # exactly the configured limit; this global guards the decode paths
    # (verify / thumbnail) as defense in depth.
    Image.MAX_IMAGE_PIXELS = settings.uploads.max_image_pixels


# ---------------------------------------------------------------------------
# Activity log. activity_log has no attachment FK column, so entries hang on
# the mount itself (exactly one FK per row, as everywhere).
# ---------------------------------------------------------------------------


def _log(
    connection,
    *,
    action: str,
    detail: str | None,
    mother_project_id: int | None,
    sub_project_id: int | None,
    storyboard_shot_id: int | None = None,
) -> None:
    connection.execute(
        """
        INSERT INTO activity_log(
            workspace_id, actor_user_id,
            mother_project_id, sub_project_id, storyboard_shot_id,
            action, detail
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            WORKSPACE_ID,
            USER_ID,
            mother_project_id,
            sub_project_id,
            storyboard_shot_id,
            action,
            detail,
        ),
    )


# ---------------------------------------------------------------------------
# Mount resolution. Three of the four DDL mount columns are open: a mother
# project, a sub-project, and a storyboard shot (its 参考图, PRD 7.2). The
# fourth, asset_id, is still refused — long-term assets are a later unit and
# the API must not accept that mount before the unit that owns it exists.
# ---------------------------------------------------------------------------


def _resolve_mount(
    connection,
    mother_project_id: int | None,
    sub_project_id: int | None,
    storyboard_shot_id: int | None = None,
) -> dict[str, Any]:
    supplied = [
        value
        for value in (mother_project_id, sub_project_id, storyboard_shot_id)
        if value is not None
    ]
    if len(supplied) != 1:
        raise AttachmentError(
            400,
            "exactly one of mother_project_id, sub_project_id or "
            "storyboard_shot_id is required",
        )
    if mother_project_id is not None:
        row = connection.execute(
            """
            SELECT id FROM mother_projects
            WHERE id = ? AND workspace_id = ? AND deleted_at IS NULL
            """,
            (mother_project_id, WORKSPACE_ID),
        ).fetchone()
        if row is None:
            raise AttachmentError(404, "project not found")
        return {
            "mother_project_id": mother_project_id,
            "sub_project_id": None,
            "storyboard_shot_id": None,
            "quota_mother_id": mother_project_id,
        }
    if sub_project_id is not None:
        row = connection.execute(
            """
            SELECT s.id, s.mother_project_id FROM sub_projects s
            JOIN mother_projects m ON m.id = s.mother_project_id
            WHERE s.id = ? AND s.workspace_id = ?
              AND s.deleted_at IS NULL AND m.deleted_at IS NULL
            """,
            (sub_project_id, WORKSPACE_ID),
        ).fetchone()
        if row is None:
            raise AttachmentError(404, "sub-project not found")
        return {
            "mother_project_id": None,
            "sub_project_id": sub_project_id,
            "storyboard_shot_id": None,
            "quota_mother_id": int(row["mother_project_id"]),
        }
    # A shot is reachable through two hops, and both must be alive: its
    # sub-project and that sub's mother. Lifecycle is deliberately not
    # filtered — an archived or completed sub-project still serves its
    # shots' images, exactly as it still serves the shots themselves.
    row = connection.execute(
        """
        SELECT sh.id, s.mother_project_id
        FROM storyboard_shots sh
        JOIN sub_projects s ON s.id = sh.sub_project_id
        JOIN mother_projects m ON m.id = s.mother_project_id
        WHERE sh.id = ? AND sh.workspace_id = ?
          AND s.deleted_at IS NULL AND m.deleted_at IS NULL
        """,
        (storyboard_shot_id, WORKSPACE_ID),
    ).fetchone()
    if row is None:
        raise AttachmentError(404, "shot not found")
    return {
        "mother_project_id": None,
        "sub_project_id": None,
        "storyboard_shot_id": storyboard_shot_id,
        "quota_mother_id": int(row["mother_project_id"]),
    }


def _subtree_used_bytes(connection, quota_mother_id: int) -> int:
    # Quota scope (Assessment 5.2): the mother-project subtree — bytes of
    # live uploaded attachments mounted on the mother OR on any of its
    # sub-projects OR on any shot inside one of those sub-projects.
    # Soft-deleted files sit in the recycle bin awaiting purge and no longer
    # count against the working quota.
    #
    # The shot pair of LEFT JOINs is what keeps reference images inside the
    # quota: a shot-mounted row has both mother_project_id and
    # sub_project_id NULL, so without walking shot -> sub -> mother it would
    # match no branch of the predicate, weigh nothing, and make the
    # per-project limit trivially bypassable by mounting on a shot.
    row = connection.execute(
        """
        SELECT COALESCE(SUM(a.byte_size), 0) AS used
        FROM attachments a
        LEFT JOIN sub_projects s ON s.id = a.sub_project_id
        LEFT JOIN storyboard_shots sh ON sh.id = a.storyboard_shot_id
        LEFT JOIN sub_projects ss ON ss.id = sh.sub_project_id
        WHERE a.workspace_id = ? AND a.kind = 'uploaded'
          AND a.deleted_at IS NULL
          AND (a.mother_project_id = ? OR s.mother_project_id = ?
               OR ss.mother_project_id = ?)
        """,
        (
            WORKSPACE_ID,
            quota_mother_id,
            quota_mother_id,
            quota_mother_id,
        ),
    ).fetchone()
    return int(row["used"])


# ---------------------------------------------------------------------------
# Row fetch + serialization
# ---------------------------------------------------------------------------


def _get_row(connection, attachment_id: int, *, include_deleted: bool) -> Any:
    row = connection.execute(
        """
        SELECT * FROM attachments
        WHERE id = ? AND workspace_id = ?
        """,
        (attachment_id, WORKSPACE_ID),
    ).fetchone()
    if row is None:
        raise AttachmentError(404, "attachment not found")
    if not include_deleted and row["deleted_at"] is not None:
        raise AttachmentError(404, "attachment not found")
    return row


def _fields(row: Any) -> dict[str, Any]:
    if row["mother_project_id"] is not None:
        mount = {"kind": "mother", "id": row["mother_project_id"]}
    elif row["sub_project_id"] is not None:
        mount = {"kind": "sub", "id": row["sub_project_id"]}
    else:
        mount = {"kind": "shot", "id": row["storyboard_shot_id"]}
    data: dict[str, Any] = {
        "id": row["id"],
        "kind": row["kind"],
        "role": row["role"],
        "caption": row["caption"],
        "sort_order": row["sort_order"],
        "revision": row["revision"],
        "created_at": row["created_at"],
        "mount": mount,
    }
    if row["kind"] == "uploaded":
        data["original_name"] = row["original_name"]
        data["byte_size"] = row["byte_size"]
        data["mime_type"] = row["mime_type"]
        data["image_width"] = row["image_width"]
        data["image_height"] = row["image_height"]
        # Boolean only — storage paths never leave the server (5.2).
        data["has_thumb"] = (
            row["thumb_path"] is not None and row["thumb_path"] != THUMB_FAILED
        )
    elif row["kind"] in ("path_ref", "external_link"):
        data["location"] = row["location"]
    else:
        data["text_content"] = row["text_content"]
    if row["deleted_at"] is not None:
        data["deleted_at"] = row["deleted_at"]
    return data


def _log_target(row: Any) -> dict[str, int | None]:
    return {
        "mother_project_id": row["mother_project_id"],
        "sub_project_id": row["sub_project_id"],
        "storyboard_shot_id": row["storyboard_shot_id"],
    }


# ---------------------------------------------------------------------------
# Filesystem helpers (storage paths are built from server-generated names
# only; no user input ever reaches a path)
# ---------------------------------------------------------------------------


def _original_path(settings: AppSettings, row: Any):
    return settings.paths.uploads_originals_dir / row["storage_name"]


def _thumb_file_name(attachment_id: int) -> str:
    return f"{attachment_id}.jpg"


def _thumb_abs_path(settings: AppSettings, attachment_id: int):
    return settings.paths.uploads_thumbs_dir / _thumb_file_name(attachment_id)


def _recycle_original_path(settings: AppSettings, row: Any):
    # Recycle names carry the attachment id to stay collision-proof.
    return (
        settings.paths.uploads_recycle_dir
        / f"{row['id']}_{row['storage_name']}"
    )


def _recycle_thumb_path(settings: AppSettings, attachment_id: int):
    return settings.paths.uploads_recycle_dir / f"{attachment_id}_thumb.jpg"


def _sync_directory(path: Path) -> None:
    """Best-effort directory fsync where the platform supports it."""
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def _stage_copy(source: Path, destination: Path) -> bool:
    """Make destination durable without removing source.

    A hard link is atomic and cheap on the normal single-volume layout. The
    copy fallback writes a private temporary file first, so an interruption
    can never expose a partial destination. Existing destinations are from a
    previous interrupted attempt and are safe to reuse because uploaded files
    are immutable.
    """
    if destination.is_file():
        return True
    if not source.is_file():
        return False
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, destination)
    except FileExistsError:
        return destination.is_file()
    except FileNotFoundError:
        return destination.is_file()
    except OSError:
        temporary = (
            destination.parent
            / f".{destination.name}.{uuid.uuid4().hex}.stage"
        )
        try:
            with open(source, "rb") as incoming, open(
                temporary, "xb"
            ) as outgoing:
                shutil.copyfileobj(incoming, outgoing, STREAM_CHUNK_BYTES)
                outgoing.flush()
                os.fsync(outgoing.fileno())
            os.replace(temporary, destination)
        except FileNotFoundError:
            return destination.is_file()
        finally:
            temporary.unlink(missing_ok=True)
    try:
        with open(destination, "rb") as handle:
            os.fsync(handle.fileno())
    except OSError:
        pass
    _sync_directory(destination.parent)
    return True


def _unlink_committed(path: Path) -> None:
    path.unlink(missing_ok=True)
    _sync_directory(path.parent)


def _cleanup_if_current(
    database: Database,
    *,
    attachment_id: int,
    target_revision: int,
    expect_deleted: bool,
    paths: tuple[Path | None, ...],
) -> None:
    """Clean one side only while this operation is still the latest one.

    The second write lock closes the delete/restore interleaving window. For
    example, an old delete cleanup must not remove a live file after a newer
    restore has committed and consumed its recycle copy.
    """
    with database.transaction() as connection:
        current = connection.execute(
            """
            SELECT revision, deleted_at FROM attachments
            WHERE id = ? AND workspace_id = ?
            """,
            (attachment_id, WORKSPACE_ID),
        ).fetchone()
        if current is None or int(current["revision"]) != target_revision:
            return
        is_deleted = current["deleted_at"] is not None
        if is_deleted != expect_deleted:
            return
        for path in paths:
            if path is not None:
                _unlink_committed(path)


def _has_live_thumb(row: Any) -> bool:
    return row["thumb_path"] is not None and row["thumb_path"] != THUMB_FAILED


def _stage_for_delete(
    settings: AppSettings, row: Any
) -> tuple[Path, Path | None]:
    """Stage recycle copies while keeping every currently-live file."""
    original = _original_path(settings, row)
    recycled = _recycle_original_path(settings, row)
    if not original.is_file() and recycled.is_file():
        # Heal an interruption from the former move-before-commit behavior.
        _stage_copy(recycled, original)
    if not _stage_copy(original, recycled):
        raise AttachmentError(409, "attachment file unavailable")

    staged_thumb: Path | None = None
    if _has_live_thumb(row):
        thumb = _thumb_abs_path(settings, int(row["id"]))
        recycled_thumb = _recycle_thumb_path(settings, int(row["id"]))
        if not thumb.is_file() and recycled_thumb.is_file():
            _stage_copy(recycled_thumb, thumb)
        if _stage_copy(thumb, recycled_thumb):
            staged_thumb = thumb
    return original, staged_thumb


def _stage_for_restore(
    settings: AppSettings, row: Any, *, was_deleted: bool
) -> tuple[Path, Path | None, bool]:
    """Stage live copies while retaining recycle copies until DB commit."""
    original = _original_path(settings, row)
    recycled = _recycle_original_path(settings, row)
    if not original.is_file() and not _stage_copy(recycled, original):
        detail = (
            "recycle window elapsed"
            if was_deleted
            else "attachment file unavailable"
        )
        raise AttachmentError(409, detail)

    restored_thumb: Path | None = None
    thumb_missing = False
    if _has_live_thumb(row):
        thumb = _thumb_abs_path(settings, int(row["id"]))
        recycled_thumb = _recycle_thumb_path(settings, int(row["id"]))
        if thumb.is_file() or _stage_copy(recycled_thumb, thumb):
            restored_thumb = recycled_thumb
        else:
            thumb_missing = True
    return recycled, restored_thumb, thumb_missing


# ---------------------------------------------------------------------------
# Upload (multipart)
# ---------------------------------------------------------------------------


def _stream_to_tmp(
    stream: BinaryIO, tmp_path, max_file_bytes: int
) -> tuple[int, str]:
    # Stream into the tmp dir counting bytes; abort with 413 the moment the
    # limit is crossed instead of buffering the whole body.
    hasher = hashlib.sha256()
    size = 0
    with open(tmp_path, "wb") as out:
        while True:
            chunk = stream.read(STREAM_CHUNK_BYTES)
            if not chunk:
                break
            size += len(chunk)
            if size > max_file_bytes:
                raise AttachmentError(413, "file exceeds size limit")
            hasher.update(chunk)
            out.write(chunk)
    return size, hasher.hexdigest()


def _validate_image_file(
    tmp_path, expected_format: str, settings: AppSettings
) -> tuple[int, int]:
    # Server-side truth: magic-byte sniff AND Pillow verify must both agree
    # with the extension. Any failure is an explicit 400, never silent.
    with open(tmp_path, "rb") as handle:
        head = handle.read(16)
    sniffed = _sniff_format(head)
    if sniffed is None:
        raise AttachmentError(400, "file content is not a supported image")
    if sniffed != expected_format:
        raise AttachmentError(400, "file content does not match extension")
    _configure_pillow(settings)
    try:
        with Image.open(tmp_path) as image:
            if image.format != expected_format:
                raise AttachmentError(
                    400, "file content does not match extension"
                )
            width, height = image.size
            if width * height > settings.uploads.max_image_pixels:
                raise AttachmentError(400, "image exceeds pixel limit")
            image.verify()
        # verify() closes the image; reopen to read the EXIF Orientation
        # tag and return the visual (post-transpose) dimensions, so the
        # stored image_width/image_height match what the browser paints.
        with Image.open(tmp_path) as image:
            oriented = ImageOps.exif_transpose(image)
            width, height = oriented.size
    except AttachmentError:
        raise
    except Exception:
        raise AttachmentError(400, "invalid or corrupted image") from None
    return width, height


def upload_attachment(
    database: Database,
    settings: AppSettings,
    *,
    stream: BinaryIO,
    original_name: str | None,
    mother_project_id: int | None,
    sub_project_id: int | None,
    storyboard_shot_id: int | None = None,
    role: str | None = None,
    caption: str | None = None,
) -> dict[str, Any]:
    # Validation order is contractual: mount -> extension -> size -> quota
    # -> sniff/verify -> atomic finalize.
    with database.connect() as connection:
        mount = _resolve_mount(
            connection, mother_project_id, sub_project_id, storyboard_shot_id
        )

    cleaned_name = _sanitize_original_name(original_name)
    extension = _extension_of(cleaned_name)
    if extension is None or extension not in EXTENSION_FORMATS:
        raise AttachmentError(
            400,
            "file extension must be one of: "
            + ", ".join(sorted(set(EXTENSION_FORMATS))),
        )
    expected_format = EXTENSION_FORMATS[extension]

    tmp_dir = settings.paths.uploads_tmp_dir
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = tmp_dir / f"upload-{uuid.uuid4().hex}.tmp"
    try:
        byte_size, sha256 = _stream_to_tmp(
            stream, tmp_path, settings.uploads.max_file_bytes
        )

        # Quota precedes content checks in the contract; the authoritative
        # re-check happens inside the insert transaction below.
        with database.connect() as connection:
            used = _subtree_used_bytes(connection, mount["quota_mother_id"])
        if used + byte_size > settings.uploads.quota_bytes:
            raise AttachmentError(400, "project upload quota exceeded")

        width, height = _validate_image_file(
            tmp_path, expected_format, settings
        )

        storage_name = f"{uuid.uuid4().hex}.{extension}"
        relative_path = f"originals/{storage_name}"
        mime_type = FORMAT_MIME[expected_format]
        now = utc_now_iso()

        with database.transaction() as connection:
            mount = _resolve_mount(
                connection,
                mother_project_id,
                sub_project_id,
                storyboard_shot_id,
            )
            used = _subtree_used_bytes(connection, mount["quota_mother_id"])
            if used + byte_size > settings.uploads.quota_bytes:
                raise AttachmentError(400, "project upload quota exceeded")
            cursor = connection.execute(
                """
                INSERT INTO attachments(
                    workspace_id, created_by,
                    mother_project_id, sub_project_id, storyboard_shot_id,
                    kind, role, caption,
                    storage_name, original_name, relative_path,
                    sha256, byte_size, mime_type,
                    image_width, image_height, created_at
                ) VALUES (?, ?, ?, ?, ?, 'uploaded', ?, ?, ?, ?, ?, ?, ?, ?,
                          ?, ?, ?)
                """,
                (
                    WORKSPACE_ID,
                    USER_ID,
                    mount["mother_project_id"],
                    mount["sub_project_id"],
                    mount["storyboard_shot_id"],
                    _clean_role(role),
                    _clean_optional(caption),
                    storage_name,
                    cleaned_name,
                    relative_path,
                    sha256,
                    byte_size,
                    mime_type,
                    width,
                    height,
                    now,
                ),
            )
            attachment_id = int(cursor.lastrowid)
            # A shot's reference-image churn logs on the shot, not on its
            # sub-project: a shoot generates a lot of it and it must not bury
            # the sub-project's own history (same call as shot_created /
            # shot_updated). Mother/sub mounts keep logging where they always
            # have.
            _log(
                connection,
                action="created",
                detail=f"attachment #{attachment_id} (uploaded)",
                mother_project_id=mount["mother_project_id"],
                sub_project_id=mount["sub_project_id"],
                storyboard_shot_id=mount["storyboard_shot_id"],
            )
            # Finalize inside the transaction: a failed rename rolls the row
            # back; a rolled-back transaction leaves only the tmp file, which
            # the cleanup below (and the tick job) removes.
            final_path = settings.paths.uploads_originals_dir / storage_name
            final_path.parent.mkdir(parents=True, exist_ok=True)
            os.replace(tmp_path, final_path)
            row = connection.execute(
                "SELECT * FROM attachments WHERE id = ?", (attachment_id,)
            ).fetchone()
        return _fields(row)
    finally:
        tmp_path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Non-file material (JSON)
# ---------------------------------------------------------------------------


def create_attachment(
    database: Database,
    *,
    # No storyboard_shot_id on purpose: PRD 7.2 asks a shot for 参考图, not
    # 参考素材, and a shot already has field_note for prose. Because the
    # signature does not take it the route cannot pass it, and a caller who
    # tries anyway gets the "exactly one of ..." 400 for free.
    kind: str | None,
    mother_project_id: int | None,
    sub_project_id: int | None,
    location: str | None = None,
    text_content: str | None = None,
    role: str | None = None,
    caption: str | None = None,
) -> dict[str, Any]:
    if kind not in MATERIAL_KINDS:
        raise AttachmentError(
            400, "kind must be one of: " + ", ".join(MATERIAL_KINDS)
        )
    cleaned_location = _clean_optional(location)
    cleaned_text = _clean_optional(text_content)
    if kind in ("path_ref", "external_link") and cleaned_location is None:
        raise AttachmentError(400, "location is required")
    if kind == "external_link" and not cleaned_location.startswith(
        ("http://", "https://")
    ):
        raise AttachmentError(
            400, "external_link location must start with http:// or https://"
        )
    # path_ref locations are stored verbatim and never accessed or verified
    # (assessment contract) — they are labels, not filesystem operations.
    if kind == "text_note" and cleaned_text is None:
        raise AttachmentError(400, "text_content is required")
    now = utc_now_iso()
    with database.transaction() as connection:
        mount = _resolve_mount(connection, mother_project_id, sub_project_id)
        cursor = connection.execute(
            """
            INSERT INTO attachments(
                workspace_id, created_by,
                mother_project_id, sub_project_id,
                kind, role, caption, location, text_content, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                WORKSPACE_ID,
                USER_ID,
                mount["mother_project_id"],
                mount["sub_project_id"],
                kind,
                _clean_role(role),
                _clean_optional(caption),
                cleaned_location if kind != "text_note" else None,
                cleaned_text if kind == "text_note" else None,
                now,
            ),
        )
        attachment_id = int(cursor.lastrowid)
        _log(
            connection,
            action="created",
            detail=f"attachment #{attachment_id} ({kind})",
            mother_project_id=mount["mother_project_id"],
            sub_project_id=mount["sub_project_id"],
        )
        row = connection.execute(
            "SELECT * FROM attachments WHERE id = ?", (attachment_id,)
        ).fetchone()
    return _fields(row)


# ---------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------


def _mount_filter(mount: dict[str, Any]) -> tuple[str, int]:
    if mount["mother_project_id"] is not None:
        return "mother_project_id = ?", mount["mother_project_id"]
    if mount["sub_project_id"] is not None:
        return "sub_project_id = ?", mount["sub_project_id"]
    return "storyboard_shot_id = ?", mount["storyboard_shot_id"]


def list_attachments(
    database: Database,
    *,
    mother_project_id: int | None,
    sub_project_id: int | None,
    storyboard_shot_id: int | None = None,
    deleted: bool = False,
) -> dict[str, Any]:
    with database.connect() as connection:
        mount = _resolve_mount(
            connection, mother_project_id, sub_project_id, storyboard_shot_id
        )
        where, param = _mount_filter(mount)
        if deleted:
            # Recycle view: only rows still inside the 30-day window, most
            # recently deleted first (the "recently deleted" restore UI).
            cutoff = iso_z(
                datetime.now(UTC) - timedelta(days=RECYCLE_WINDOW_DAYS)
            )
            rows = connection.execute(
                f"""
                SELECT * FROM attachments
                WHERE workspace_id = ? AND {where}
                  AND deleted_at IS NOT NULL AND deleted_at > ?
                ORDER BY deleted_at DESC, id DESC
                """,
                (WORKSPACE_ID, param, cutoff),
            ).fetchall()
        else:
            rows = connection.execute(
                f"""
                SELECT * FROM attachments
                WHERE workspace_id = ? AND {where} AND deleted_at IS NULL
                ORDER BY sort_order ASC, id ASC
                """,
                (WORKSPACE_ID, param),
            ).fetchall()
    return {"items": [_fields(row) for row in rows]}


# ---------------------------------------------------------------------------
# File serving lookups (routes stream the returned paths)
# ---------------------------------------------------------------------------


def get_attachment_file(
    database: Database, settings: AppSettings, attachment_id: int
) -> dict[str, Any]:
    with database.connect() as connection:
        row = _get_row(connection, attachment_id, include_deleted=False)
    if row["kind"] != "uploaded":
        raise AttachmentError(404, "attachment not found")
    path = _original_path(settings, row)
    if not path.is_file():
        raise AttachmentError(404, "attachment file missing")
    return {
        "path": path,
        "mime_type": row["mime_type"],
        "original_name": row["original_name"] or row["storage_name"],
        # sha256 is content-derived; the serve route uses it as a strong ETag
        # for If-None-Match revalidation. Stored at upload time, so no I/O.
        "sha256": row["sha256"],
    }


def get_attachment_thumb(
    database: Database, settings: AppSettings, attachment_id: int
) -> dict[str, Any]:
    with database.connect() as connection:
        row = _get_row(connection, attachment_id, include_deleted=False)
    if row["kind"] != "uploaded" or not _has_live_thumb(row):
        raise AttachmentError(404, "thumbnail not found")
    path = _thumb_abs_path(settings, attachment_id)
    if not path.is_file():
        raise AttachmentError(404, "thumbnail not found")
    return {"path": path, "mime_type": "image/jpeg"}


# ---------------------------------------------------------------------------
# Small edits
# ---------------------------------------------------------------------------


def update_attachment(
    database: Database,
    attachment_id: int,
    *,
    revision: int,
    fields: dict[str, Any],
) -> dict[str, Any]:
    assignments: dict[str, Any] = {}
    if "caption" in fields:
        assignments["caption"] = _clean_optional(fields["caption"])
    if "role" in fields:
        role = _clean_optional(fields["role"])
        if role is None:
            raise AttachmentError(400, "role must not be empty")
        assignments["role"] = role
    with database.transaction() as connection:
        # Read recycled rows for the revision check first.  Otherwise a
        # caption PATCH racing a soft delete is reported as an ordinary 404,
        # hiding the newer server revision from a client that can safely
        # distinguish a stale edit from a genuinely unknown id.
        current = _get_row(connection, attachment_id, include_deleted=True)
        if current["revision"] != revision:
            raise _revision_conflict(_fields(current))
        if current["deleted_at"] is not None:
            raise AttachmentError(404, "attachment not found")
        if assignments:
            set_sql = ", ".join(f"{field} = ?" for field in assignments)
            cursor = connection.execute(
                f"""
                UPDATE attachments
                SET {set_sql}, revision = revision + 1
                WHERE id = ? AND revision = ?
                """,
                (*assignments.values(), attachment_id, revision),
            )
            if cursor.rowcount == 0:
                fresh = _get_row(
                    connection, attachment_id, include_deleted=False
                )
                raise _revision_conflict(_fields(fresh))
        row = connection.execute(
            "SELECT * FROM attachments WHERE id = ?", (attachment_id,)
        ).fetchone()
    return _fields(row)


# ---------------------------------------------------------------------------
# Image group ordering (PRD 7.3). The client supplies its rendered base order
# as the collection CAS token; an exact-set reorder elsewhere returns 409.
# ---------------------------------------------------------------------------


def reorder_attachments(
    database: Database,
    *,
    mother_project_id: int | None,
    sub_project_id: int | None,
    storyboard_shot_id: int | None = None,
    ordered_ids: list[int] | None,
    expected_ordered_ids: list[int] | None,
) -> dict[str, Any]:
    if ordered_ids is None:
        raise AttachmentError(400, "ordered_ids is required")
    if expected_ordered_ids is None:
        raise AttachmentError(400, "expected_ordered_ids is required")
    if len(expected_ordered_ids) != len(set(expected_ordered_ids)):
        raise AttachmentError(
            400, "expected_ordered_ids must not contain duplicates"
        )
    with database.transaction() as connection:
        mount = _resolve_mount(
            connection, mother_project_id, sub_project_id, storyboard_shot_id
        )
        where, param = _mount_filter(mount)
        # Images only, deliberately. The 图组 PRD 7.3 asks to order is the
        # picture carousel; path_ref / external_link / text_note materials
        # render in a separate list where sequence carries no meaning. Do
        # not widen this to all kinds.
        current_order = [
            row["id"]
            for row in connection.execute(
                f"""
                SELECT id FROM attachments
                WHERE workspace_id = ? AND {where}
                  AND kind = 'uploaded' AND deleted_at IS NULL
                ORDER BY sort_order ASC, id ASC
                """,
                (WORKSPACE_ID, param),
            ).fetchall()
        ]
        if expected_ordered_ids != current_order:
            raise _order_conflict(current_order)
        if len(ordered_ids) != len(current_order) or set(ordered_ids) != set(
            current_order
        ):
            raise AttachmentError(
                400,
                "ordered_ids must match the image ids on this mount exactly",
            )
        for index, attachment_id in enumerate(ordered_ids):
            connection.execute(
                "UPDATE attachments SET sort_order = ? WHERE id = ?",
                (index, attachment_id),
            )
        # No activity_log row on purpose: reorder_checklist, the only other
        # reorder, logs nothing either, and one row per drop would bury the
        # history block under 「重新排序」 noise.
    return {"ok": True}


# ---------------------------------------------------------------------------
# Soft delete / restore (files move to the recycle dir, 30-day window)
# ---------------------------------------------------------------------------


def soft_delete_attachment(
    database: Database,
    settings: AppSettings,
    attachment_id: int,
    *,
    revision: int,
) -> dict[str, Any]:
    now = utc_now_iso()
    cleanup_original: Path | None = None
    cleanup_thumb: Path | None = None
    with database.transaction() as connection:
        row = _get_row(connection, attachment_id, include_deleted=True)
        if row["revision"] != revision:
            raise _revision_conflict(_fields(row))
        if row["kind"] == "uploaded":
            cleanup_original, cleanup_thumb = _stage_for_delete(
                settings, row
            )
        if row["deleted_at"] is not None:
            # Idempotent only for a caller that has already observed this
            # exact deleted revision. A stale live snapshot must not delete
            # (or silently accept the deletion of) a newer edit.
            refreshed = row
        else:
            cursor = connection.execute(
                """
                UPDATE attachments
                SET deleted_at = ?, revision = revision + 1
                WHERE id = ? AND revision = ?
                """,
                (now, attachment_id, revision),
            )
            if cursor.rowcount == 0:
                fresh = _get_row(
                    connection, attachment_id, include_deleted=True
                )
                raise _revision_conflict(_fields(fresh))
            # DDL has ON DELETE SET NULL for hard deletes; a soft delete never
            # fires the FK, so the application clears covers itself. Mirrors
            # FK semantics: no revision bump on the platform version.
            connection.execute(
                """
                UPDATE platform_versions SET cover_attachment_id = NULL
                WHERE cover_attachment_id = ?
                """,
                (attachment_id,),
            )
            _log(
                connection,
                action="soft_deleted",
                detail=f"attachment #{attachment_id}",
                **_log_target(row),
            )
            refreshed = connection.execute(
                "SELECT * FROM attachments WHERE id = ?", (attachment_id,)
            ).fetchone()
    # The database now says "deleted" and the recycle copies are durable.
    # Removing the live copies before commit would strand a live row whenever
    # commit/rollback failed. An interrupted cleanup is harmless and the
    # idempotent delete path above completes it on the next attempt.
    if cleanup_original is not None:
        _cleanup_if_current(
            database,
            attachment_id=attachment_id,
            target_revision=int(refreshed["revision"]),
            expect_deleted=True,
            paths=(cleanup_original, cleanup_thumb),
        )
    return _fields(refreshed)


def restore_attachment(
    database: Database, settings: AppSettings, attachment_id: int
) -> dict[str, Any]:
    cleanup_original: Path | None = None
    cleanup_thumb: Path | None = None
    with database.transaction() as connection:
        row = _get_row(connection, attachment_id, include_deleted=True)
        if row["deleted_at"] is not None:
            cutoff = iso_z(
                datetime.now(UTC) - timedelta(days=RECYCLE_WINDOW_DAYS)
            )
            if row["deleted_at"] <= cutoff:
                raise AttachmentError(409, "recycle window elapsed")
        thumb_cleared = False
        if row["kind"] == "uploaded":
            cleanup_original, cleanup_thumb, thumb_cleared = (
                _stage_for_restore(
                    settings,
                    row,
                    was_deleted=row["deleted_at"] is not None,
                )
            )
        if row["deleted_at"] is None:
            # Idempotent restoring also heals leftovers from an interrupted
            # prior restore. A missing thumbnail is made retryable by the
            # thumbnail job instead of leaving a permanently broken pointer.
            if thumb_cleared:
                connection.execute(
                    """
                    UPDATE attachments
                    SET thumb_path = NULL, revision = revision + 1
                    WHERE id = ?
                    """,
                    (attachment_id,),
                )
        else:
            if thumb_cleared:
                connection.execute(
                    """
                    UPDATE attachments
                    SET deleted_at = NULL, thumb_path = NULL,
                        revision = revision + 1
                    WHERE id = ?
                    """,
                    (attachment_id,),
                )
            else:
                connection.execute(
                    """
                    UPDATE attachments
                    SET deleted_at = NULL, revision = revision + 1
                    WHERE id = ?
                    """,
                    (attachment_id,),
                )
            _log(
                connection,
                action="restored",
                detail=f"attachment #{attachment_id}",
                **_log_target(row),
            )
        refreshed = connection.execute(
            "SELECT * FROM attachments WHERE id = ?", (attachment_id,)
        ).fetchone()
    # The live files were staged without consuming the recycle copies. Only
    # after a successful commit can those recovery copies be discarded.
    if cleanup_original is not None:
        _cleanup_if_current(
            database,
            attachment_id=attachment_id,
            target_revision=int(refreshed["revision"]),
            expect_deleted=False,
            paths=(cleanup_original, cleanup_thumb),
        )
    return _fields(refreshed)


# ---------------------------------------------------------------------------
# Scheduler jobs (wired into scheduler.run_tick)
# ---------------------------------------------------------------------------


def generate_missing_thumbnails(
    database: Database, settings: AppSettings
) -> dict[str, Any]:
    _configure_pillow(settings)
    with database.connect() as connection:
        rows = connection.execute(
            """
            SELECT id, storage_name FROM attachments
            WHERE workspace_id = ? AND kind = 'uploaded'
              AND deleted_at IS NULL AND thumb_path IS NULL
            ORDER BY id ASC
            LIMIT ?
            """,
            (WORKSPACE_ID, THUMB_BATCH_LIMIT),
        ).fetchall()
    generated = 0
    failures: list[dict[str, Any]] = []
    thumbs_dir = settings.paths.uploads_thumbs_dir
    for row in rows:
        attachment_id = int(row["id"])
        source = settings.paths.uploads_originals_dir / row["storage_name"]
        try:
            with Image.open(source) as image:
                # Apply EXIF Orientation up front so the thumbnail pixels
                # match the visual orientation the browser renders for the
                # original (image-orientation: from-image is the default).
                # We do not write EXIF on the JPEG we save, so any
                # orientation baked into the pixels here is what ships.
                image = ImageOps.exif_transpose(image)
                width, height = image.size
                image.thumbnail((THUMB_MAX_EDGE, THUMB_MAX_EDGE))
                if image.mode not in ("RGB", "L"):
                    image = image.convert("RGB")
                thumbs_dir.mkdir(parents=True, exist_ok=True)
                image.save(
                    thumbs_dir / _thumb_file_name(attachment_id),
                    "JPEG",
                    quality=THUMB_JPEG_QUALITY,
                )
            with database.transaction() as connection:
                connection.execute(
                    """
                    UPDATE attachments
                    SET thumb_path = ?, image_width = ?, image_height = ?
                    WHERE id = ? AND thumb_path IS NULL
                    """,
                    (
                        f"thumbs/{_thumb_file_name(attachment_id)}",
                        width,
                        height,
                        attachment_id,
                    ),
                )
            generated += 1
        except Exception as exc:
            # Leave a trace and never retry: the FAILED sentinel takes the
            # row out of the work query for good.
            with database.transaction() as connection:
                connection.execute(
                    """
                    UPDATE attachments SET thumb_path = ?
                    WHERE id = ? AND thumb_path IS NULL
                    """,
                    (THUMB_FAILED, attachment_id),
                )
            failures.append(
                {
                    "attachment_id": attachment_id,
                    "error": f"{exc.__class__.__name__}: {exc}"[:500],
                }
            )
    return {
        "status": "ok",
        "candidates": len(rows),
        "generated": generated,
        "failures": failures,
    }


def purge_expired_attachments(
    database: Database, settings: AppSettings
) -> dict[str, Any]:
    now = datetime.now(UTC)
    cutoff = iso_z(now - timedelta(days=RECYCLE_WINDOW_DAYS))
    purged = 0
    with database.transaction() as connection:
        rows = connection.execute(
            """
            SELECT * FROM attachments
            WHERE workspace_id = ? AND deleted_at IS NOT NULL
              AND deleted_at <= ?
            """,
            (WORKSPACE_ID, cutoff),
        ).fetchall()
        for row in rows:
            connection.execute(
                "DELETE FROM attachments WHERE id = ?", (row["id"],)
            )
            purged += 1

    # File deletion follows the durable row deletion. If the process stops
    # between these phases, the next tick's orphan sweep finishes the work;
    # a failed database commit can therefore never consume a recoverable file.
    # Enumerate before taking SQLite's writer lock. The final eligibility
    # check and atomic move happen under BEGIN IMMEDIATE below: upload
    # finalization also holds that lock, so a file from an uncommitted upload
    # can never be mistaken for an orphan. Only short metadata renames happen
    # while writers are blocked; the slower directory scan and unlinks do not.
    original_candidates: list[Path] = []
    originals_dir = settings.paths.uploads_originals_dir
    if originals_dir.is_dir():
        for entry in originals_dir.iterdir():
            stem, separator, extension = entry.name.rpartition(".")
            if (
                separator == "."
                and len(stem) == 32
                and all(char in "0123456789abcdef" for char in stem)
                and extension in EXTENSION_FORMATS
                and entry.is_file()
            ):
                original_candidates.append(entry)

    thumb_candidates: list[Path] = []
    thumbs_dir = settings.paths.uploads_thumbs_dir
    if thumbs_dir.is_dir():
        thumb_candidates = [
            entry
            for entry in thumbs_dir.iterdir()
            if entry.is_file()
            and entry.suffix == ".jpg"
            and entry.stem.isdigit()
        ]

    recycle_candidates: list[Path] = []
    recycle_dir = settings.paths.uploads_recycle_dir
    if recycle_dir.is_dir():
        recycle_candidates = [
            entry
            for entry in recycle_dir.iterdir()
            if entry.is_file()
            and entry.name.partition("_")[0].isdigit()
            and entry.name.partition("_")[1] == "_"
        ]

    quarantined: list[Path] = []
    quarantine_dir = settings.paths.uploads_tmp_dir
    quarantine_dir.mkdir(parents=True, exist_ok=True)

    def quarantine(entry: Path) -> None:
        destination = quarantine_dir / f"purge-{uuid.uuid4().hex}.tmp"
        try:
            os.replace(entry, destination)
        except FileNotFoundError:
            return
        quarantined.append(destination)

    with database.transaction() as connection:
        referenced = connection.execute(
            """
            SELECT id, storage_name FROM attachments
            WHERE kind = 'uploaded'
            """
        ).fetchall()
        referenced_ids = {int(row["id"]) for row in referenced}
        referenced_names = {
            str(row["storage_name"])
            for row in referenced
            if row["storage_name"] is not None
        }

        for entry in original_candidates:
            if entry.name not in referenced_names:
                quarantine(entry)
        for entry in thumb_candidates:
            if int(entry.stem) not in referenced_ids:
                quarantine(entry)
        for entry in recycle_candidates:
            attachment_id = int(entry.name.partition("_")[0])
            if attachment_id not in referenced_ids:
                quarantine(entry)

    for entry in quarantined:
        _unlink_committed(entry)
    orphan_files_removed = len(quarantined)

    # Stray in-flight upload files older than 24h (crashed/aborted uploads).
    tmp_removed = 0
    tmp_dir = settings.paths.uploads_tmp_dir
    if tmp_dir.is_dir():
        threshold = time.time() - TMP_MAX_AGE_HOURS * 3600
        for entry in tmp_dir.iterdir():
            try:
                if entry.is_file() and entry.stat().st_mtime < threshold:
                    entry.unlink()
                    tmp_removed += 1
            except OSError:
                continue
    return {
        "status": "ok",
        "purged": purged,
        "orphan_files_removed": orphan_files_removed,
        "tmp_removed": tmp_removed,
    }
