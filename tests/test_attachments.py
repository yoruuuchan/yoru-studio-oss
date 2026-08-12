from __future__ import annotations

import io
import os
import re
import sqlite3
import time
import hashlib
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from studio.attachments import (
    _subtree_used_bytes,
    purge_expired_attachments,
    restore_attachment,
    soft_delete_attachment,
)
from studio.config import load_settings
from studio.db import Database
from studio.scheduler import run_tick
from studio.timefmt import iso_z, utc_now_iso
from studio.web import create_app


UTC_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
UUID_STORAGE = re.compile(r"^[0-9a-f]{32}\.(jpg|jpeg|png|webp|gif)$")

STUDIO_ENV_VARS = (
    "STUDIO_CONFIG",
    "STUDIO_DATA_DIR",
    "STUDIO_UPLOADS_DIR",
    "STUDIO_BACKUPS_DIR",
    "STUDIO_LOGS_DIR",
    "STUDIO_MODE",
    "STUDIO_ALLOWED_HOSTS",
    "STUDIO_TRUSTED_PROXY_IPS",
    "STUDIO_SESSION_SECRET",
    "STUDIO_AUTH_PASSWORD_HASH",
    "STUDIO_BIND_HOST",
    "STUDIO_BIND_PORT",
    "STUDIO_UPLOAD_MAX_FILE_BYTES",
    "STUDIO_UPLOAD_QUOTA_BYTES",
    "STUDIO_UPLOAD_MAX_IMAGE_PIXELS",
)


def _client(settings) -> TestClient:
    return TestClient(create_app(settings), base_url="https://testserver")


def _login(client: TestClient, password: str):
    csrf = client.get("/api/auth/login-csrf").json()["csrf"]
    return client.post(
        "/api/auth/login", json={"password": password, "csrf": csrf}
    )


def _env_settings(tmp_path: Path, monkeypatch, **env):
    for name in STUDIO_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, str(value))
    return load_settings(root=tmp_path)


def _image_bytes(fmt: str, size=(32, 24), color=(200, 30, 30)) -> bytes:
    buffer = io.BytesIO()
    image = Image.new("RGB", size, color)
    image.save(buffer, format=fmt)
    return buffer.getvalue()


def _create_project(client, name="母项目", category="personal") -> dict:
    response = client.post(
        "/api/projects", json={"name": name, "category": category}
    )
    assert response.status_code == 201
    return response.json()


def _create_sub(client, project_id, name="子项目", sub_type="video") -> dict:
    response = client.post(
        f"/api/projects/{project_id}/subs",
        json={"name": name, "sub_type": sub_type},
    )
    assert response.status_code == 201
    return response.json()


def _create_pv(client, sub_id, platform="douyin") -> dict:
    response = client.post(
        f"/api/sub-projects/{sub_id}/platform-versions",
        json={"platform": platform},
    )
    assert response.status_code == 201
    return response.json()


def _upload(client, data: bytes, filename: str, **fields):
    # Content-Type is deliberately junk: the server must ignore the
    # client-declared type entirely.
    return client.post(
        "/api/attachments/upload",
        files={"file": (filename, io.BytesIO(data), "application/octet-stream")},
        data={key: str(value) for key, value in fields.items()},
    )


def _reorder(client, ordered_ids, *, expected_ordered_ids=None, **mount):
    if expected_ordered_ids is None:
        listed = client.get("/api/attachments", params=mount)
        expected_ordered_ids = (
            [
                item["id"]
                for item in listed.json()["items"]
                if item["kind"] == "uploaded"
            ]
            if listed.status_code == 200
            else ordered_ids
        )
    return client.post(
        "/api/attachments/reorder",
        json={
            "ordered_ids": ordered_ids,
            "expected_ordered_ids": expected_ordered_ids,
            **mount,
        },
    )


def _delete(client, attachment):
    return client.post(
        f"/api/attachments/{attachment['id']}/delete",
        json={"revision": attachment["revision"]},
    )


def _row(settings, attachment_id: int):
    database = Database(settings.paths.database_path)
    with database.connect() as connection:
        return connection.execute(
            "SELECT * FROM attachments WHERE id = ?", (attachment_id,)
        ).fetchone()


def _set_deleted_at(settings, attachment_id: int, deleted_at: str) -> None:
    database = Database(settings.paths.database_path)
    with database.transaction() as connection:
        connection.execute(
            "UPDATE attachments SET deleted_at = ? WHERE id = ?",
            (deleted_at, attachment_id),
        )


def _logs(settings, *, mother_id=None, sub_id=None):
    database = Database(settings.paths.database_path)
    with database.connect() as connection:
        if mother_id is not None:
            rows = connection.execute(
                """
                SELECT action, detail FROM activity_log
                WHERE mother_project_id = ? ORDER BY id ASC
                """,
                (mother_id,),
            ).fetchall()
        else:
            rows = connection.execute(
                """
                SELECT action, detail FROM activity_log
                WHERE sub_project_id = ? ORDER BY id ASC
                """,
                (sub_id,),
            ).fetchall()
    return [(row["action"], row["detail"]) for row in rows]


class _CommitFailureDatabase(Database):
    """Fault injection: execute the unit of work, then fail before commit."""

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.rollback()
            raise sqlite3.OperationalError("injected commit failure")
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()


class _PauseSecondTransactionDatabase(Database):
    """Pause after the lifecycle commit but before guarded file cleanup."""

    def __init__(self, path: Path, reached: Event, release: Event) -> None:
        super().__init__(path)
        self.reached = reached
        self.release = release
        self.transaction_calls = 0

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        self.transaction_calls += 1
        if self.transaction_calls == 2:
            self.reached.set()
            if not self.release.wait(timeout=5):
                raise TimeoutError("interleaving test was not released")
        with super().transaction() as connection:
            yield connection


# ---------------------------------------------------------------------------
# 1. Normal uploads: all four formats
# ---------------------------------------------------------------------------


def test_upload_all_four_formats(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    cases = [
        ("PNG", "photo.png", "image/png"),
        ("JPEG", "photo.jpg", "image/jpeg"),
        ("WEBP", "photo.webp", "image/webp"),
        ("GIF", "photo.gif", "image/gif"),
    ]
    for fmt, filename, mime in cases:
        data = _image_bytes(fmt)
        response = _upload(client, data, filename, sub_project_id=sub["id"])
        assert response.status_code == 201, response.json()
        body = response.json()
        assert body["kind"] == "uploaded"
        assert body["role"] == "general"
        assert body["original_name"] == filename
        assert body["byte_size"] == len(data)
        assert body["mime_type"] == mime
        assert body["image_width"] == 32
        assert body["image_height"] == 24
        assert body["has_thumb"] is False
        assert body["sort_order"] == 0
        assert UTC_Z.match(body["created_at"])
        assert body["mount"] == {"kind": "sub", "id": sub["id"]}
        assert "thumb_path" not in body  # paths never leak
        assert "storage_name" not in body

        row = _row(settings, body["id"])
        assert UUID_STORAGE.match(row["storage_name"])
        assert row["sha256"] == hashlib.sha256(data).hexdigest()
        assert row["relative_path"] == f"originals/{row['storage_name']}"
        stored = settings.paths.uploads_originals_dir / row["storage_name"]
        assert stored.is_file()
        assert stored.read_bytes() == data


def test_upload_mount_validation(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    data = _image_bytes("PNG")
    # Mother mount works too.
    ok = _upload(client, data, "m.png", mother_project_id=project["id"])
    assert ok.status_code == 201
    assert ok.json()["mount"] == {"kind": "mother", "id": project["id"]}
    # XOR violations -> 400.
    neither = client.post(
        "/api/attachments/upload",
        files={"file": ("a.png", io.BytesIO(data), "image/png")},
    )
    assert neither.status_code == 400
    both = _upload(
        client,
        data,
        "a.png",
        mother_project_id=project["id"],
        sub_project_id=sub["id"],
    )
    assert both.status_code == 400
    # Unknown mounts -> 404; mount check precedes file validation.
    missing = _upload(client, b"junk", "a.png", mother_project_id=9999)
    assert missing.status_code == 404
    # Soft-deleted mother hides the chain.
    client.post(f"/api/projects/{project['id']}/delete", json={"revision": 1})
    hidden = _upload(client, data, "a.png", sub_project_id=sub["id"])
    assert hidden.status_code == 404
    no_file = client.post(
        "/api/attachments/upload", data={"sub_project_id": str(sub["id"])}
    )
    assert no_file.status_code == 400


# ---------------------------------------------------------------------------
# 2. Forgery / masquerade attacks
# ---------------------------------------------------------------------------


def test_upload_rejects_masquerades(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    mount = {"mother_project_id": project["id"]}
    # Plain text renamed to .jpg -> sniff fails.
    text = _upload(client, b"hello, not an image at all", "fake.jpg", **mount)
    assert text.status_code == 400
    # Disallowed extension.
    exe = _upload(client, _image_bytes("PNG"), "evil.exe", **mount)
    assert exe.status_code == 400
    # SVG rejected outright (Alpha accepts bitmaps only).
    svg = _upload(
        client, b"<svg xmlns='http://www.w3.org/2000/svg'></svg>", "pic.svg", **mount
    )
    assert svg.status_code == 400
    # Real PNG bytes but .jpg extension -> content/extension mismatch.
    mismatch = _upload(client, _image_bytes("PNG"), "sneaky.jpg", **mount)
    assert mismatch.status_code == 400
    assert "does not match" in mismatch.json()["detail"]
    # Nothing slipped into the originals dir.
    assert list(settings.paths.uploads_originals_dir.iterdir()) == []


# ---------------------------------------------------------------------------
# 3. Size limit and subtree quota
# ---------------------------------------------------------------------------


def test_upload_over_size_limit_413(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    oversized = b"\x00" * (26 * 1024 * 1024)
    response = _upload(
        client, oversized, "big.png", mother_project_id=project["id"]
    )
    assert response.status_code == 413
    # The aborted stream leaves nothing behind in tmp.
    assert list(settings.paths.uploads_tmp_dir.iterdir()) == []


def test_quota_env_configurable_and_counts_subtree(
    tmp_path: Path, monkeypatch
) -> None:
    first = _image_bytes("PNG", color=(10, 20, 30))
    second = _image_bytes("PNG", color=(40, 50, 60))
    quota = len(first) + len(second) - 1
    env_settings = _env_settings(
        tmp_path, monkeypatch, STUDIO_UPLOAD_QUOTA_BYTES=quota
    )
    assert env_settings.uploads.quota_bytes == quota
    client = _client(env_settings)
    mother = _create_project(client)
    sub = _create_sub(client, mother["id"])
    other = _create_project(client, name="别的母项目")

    ok = _upload(client, first, "a.png", mother_project_id=mother["id"])
    assert ok.status_code == 201
    # Second file mounts on the SUB of the same mother: subtree accounting
    # merges mother-mounted and sub-mounted bytes.
    blocked = _upload(client, second, "b.png", sub_project_id=sub["id"])
    assert blocked.status_code == 400
    assert blocked.json()["detail"] == "project upload quota exceeded"
    # A different mother subtree has its own quota.
    elsewhere = _upload(
        client, second, "c.png", mother_project_id=other["id"]
    )
    assert elsewhere.status_code == 201


def test_max_file_bytes_env_configurable(tmp_path: Path, monkeypatch) -> None:
    env_settings = _env_settings(
        tmp_path, monkeypatch, STUDIO_UPLOAD_MAX_FILE_BYTES=500
    )
    assert env_settings.uploads.max_file_bytes == 500
    client = _client(env_settings)
    project = _create_project(client)
    data = _image_bytes("PNG", size=(200, 200))
    assert len(data) > 500
    response = _upload(client, data, "a.png", mother_project_id=project["id"])
    assert response.status_code == 413


def test_uploads_dir_defaults_under_data(tmp_path: Path, monkeypatch) -> None:
    env_settings = _env_settings(tmp_path, monkeypatch)
    assert env_settings.paths.uploads_dir == (
        env_settings.paths.data_dir / "uploads"
    )
    # ensure_runtime_directories builds the four working subdirectories.
    from studio.config import ensure_runtime_directories

    ensure_runtime_directories(env_settings)
    for sub in ("originals", "thumbs", "recycle", "tmp"):
        assert (env_settings.paths.uploads_dir / sub).is_dir()


# ---------------------------------------------------------------------------
# 4. Path components stripped from original_name
# ---------------------------------------------------------------------------


def test_original_name_path_components_stripped(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    data = _image_bytes("PNG")
    response = _upload(
        client, data, "../../evil.png", mother_project_id=project["id"]
    )
    assert response.status_code == 201
    body = response.json()
    assert body["original_name"] == "evil.png"
    row = _row(settings, body["id"])
    assert row["original_name"] == "evil.png"
    # Storage path is entirely server-generated: UUID name inside originals.
    assert UUID_STORAGE.match(row["storage_name"])
    assert "evil" not in row["storage_name"]
    assert "evil" not in row["relative_path"]
    assert ".." not in row["relative_path"]

    windows = _upload(
        client, data, "..\\..\\win\\evil2.png", mother_project_id=project["id"]
    )
    assert windows.status_code == 201
    assert windows.json()["original_name"] == "evil2.png"


# ---------------------------------------------------------------------------
# 5. Pixel bomb
# ---------------------------------------------------------------------------


def test_pixel_limit_rejected(tmp_path: Path, monkeypatch) -> None:
    env_settings = _env_settings(
        tmp_path, monkeypatch, STUDIO_UPLOAD_MAX_IMAGE_PIXELS=10_000
    )
    assert env_settings.uploads.max_image_pixels == 10_000
    client = _client(env_settings)
    project = _create_project(client)
    bomb = _image_bytes("PNG", size=(200, 100))  # 20k pixels > 10k limit
    response = _upload(
        client, bomb, "bomb.png", mother_project_id=project["id"]
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "image exceeds pixel limit"
    small = _image_bytes("PNG", size=(50, 50))
    assert (
        _upload(
            client, small, "ok.png", mother_project_id=project["id"]
        ).status_code
        == 201
    )


# ---------------------------------------------------------------------------
# 6. File serving
# ---------------------------------------------------------------------------


def test_file_serving_inline_and_download(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    data = _image_bytes("PNG")
    uploaded = _upload(
        client, data, "封面图.png", mother_project_id=project["id"]
    ).json()

    inline = client.get(f"/api/attachments/{uploaded['id']}/file")
    assert inline.status_code == 200
    assert inline.headers["content-type"] == "image/png"
    assert inline.headers["x-content-type-options"] == "nosniff"
    assert "content-disposition" not in inline.headers
    assert inline.content == data

    download = client.get(
        f"/api/attachments/{uploaded['id']}/file?download=1"
    )
    assert download.status_code == 200
    assert download.headers["content-disposition"] == (
        "attachment; filename*=UTF-8''%E5%B0%81%E9%9D%A2%E5%9B%BE.png"
    )

    assert client.get("/api/attachments/9999/file").status_code == 404
    # Non-uploaded kinds have no file.
    note = client.post(
        "/api/attachments",
        json={
            "kind": "text_note",
            "mother_project_id": project["id"],
            "text_content": "备忘",
        },
    ).json()
    assert client.get(f"/api/attachments/{note['id']}/file").status_code == 404
    # Deleted -> 404.
    _delete(client, uploaded)
    assert (
        client.get(f"/api/attachments/{uploaded['id']}/file").status_code
        == 404
    )


def test_attachment_routes_require_auth_in_remote_mode(
    remote_settings,
) -> None:
    client = _client(remote_settings)
    assert client.get("/api/attachments/1/file").status_code == 401
    assert client.get("/api/attachments/1/thumb").status_code == 401
    assert (
        client.get("/api/attachments?mother_project_id=1").status_code == 401
    )
    response = client.post(
        "/api/attachments/upload",
        files={"file": ("a.png", io.BytesIO(b"x"), "image/png")},
        data={"mother_project_id": "1"},
    )
    assert response.status_code == 401


# ---------------------------------------------------------------------------
# 7. Non-file material kinds + listing
# ---------------------------------------------------------------------------


def test_material_kinds_create_and_validate(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    mount = {"mother_project_id": project["id"]}

    path_ref = client.post(
        "/api/attachments",
        json={"kind": "path_ref", "location": "D:/素材/母项目", **mount},
    )
    assert path_ref.status_code == 201
    assert path_ref.json()["location"] == "D:/素材/母项目"

    link = client.post(
        "/api/attachments",
        json={
            "kind": "external_link",
            "location": "https://example.com/ref",
            **mount,
        },
    )
    assert link.status_code == 201

    note = client.post(
        "/api/attachments",
        json={"kind": "text_note", "text_content": "共享 prompt", **mount},
    )
    assert note.status_code == 201
    assert note.json()["text_content"] == "共享 prompt"

    # Validation failures.
    assert (
        client.post(
            "/api/attachments",
            json={"kind": "external_link", "location": "ftp://x", **mount},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/attachments", json={"kind": "path_ref", **mount}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/attachments",
            json={"kind": "text_note", "text_content": "   ", **mount},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/attachments", json={"kind": "uploaded", **mount}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/attachments", json={"kind": "text_note", "text_content": "x"}
        ).status_code
        == 400
    )


def test_list_mixed_kinds_ordered_by_sort_order(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    mount = {"mother_project_id": project["id"]}
    note = client.post(
        "/api/attachments",
        json={"kind": "text_note", "text_content": "n", **mount},
    ).json()
    uploaded = _upload(
        client, _image_bytes("PNG"), "a.png", **mount
    ).json()
    link = client.post(
        "/api/attachments",
        json={"kind": "external_link", "location": "https://x.example", **mount},
    ).json()
    database = Database(settings.paths.database_path)
    with database.transaction() as connection:
        for attachment_id, order in (
            (note["id"], 2),
            (uploaded["id"], 0),
            (link["id"], 1),
        ):
            connection.execute(
                "UPDATE attachments SET sort_order = ? WHERE id = ?",
                (order, attachment_id),
            )
    listing = client.get(
        f"/api/attachments?mother_project_id={project['id']}"
    ).json()
    assert [item["id"] for item in listing["items"]] == [
        uploaded["id"],
        link["id"],
        note["id"],
    ]
    # Exactly one mount selector required.
    assert client.get("/api/attachments").status_code == 400
    sub = _create_sub(client, project["id"])
    assert (
        client.get(
            "/api/attachments?mother_project_id="
            f"{project['id']}&sub_project_id={sub['id']}"
        ).status_code
        == 400
    )
    assert (
        client.get("/api/attachments?mother_project_id=9999").status_code
        == 404
    )


def test_patch_caption_and_role(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    uploaded = _upload(
        client, _image_bytes("PNG"), "a.png", mother_project_id=project["id"]
    ).json()
    patched = client.patch(
        f"/api/attachments/{uploaded['id']}",
        json={
            "revision": uploaded["revision"],
            "caption": "首页封面",
            "role": "cover",
        },
    )
    assert patched.status_code == 200
    assert patched.json()["caption"] == "首页封面"
    assert patched.json()["role"] == "cover"
    cleared = client.patch(
        f"/api/attachments/{uploaded['id']}",
        json={"revision": patched.json()["revision"], "caption": ""},
    )
    assert cleared.json()["caption"] is None
    assert (
        client.patch(
            f"/api/attachments/{uploaded['id']}",
            json={"revision": cleared.json()["revision"], "role": "  "},
        ).status_code
        == 400
    )
    assert (
        client.patch(
            "/api/attachments/9999", json={"revision": 1, "caption": "x"}
        ).status_code
        == 404
    )


# ---------------------------------------------------------------------------
# 8. Soft delete / recycle / restore / purge / tmp cleanup
# ---------------------------------------------------------------------------


def test_soft_delete_moves_file_and_hides_from_list(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    uploaded = _upload(
        client, _image_bytes("PNG"), "a.png", mother_project_id=project["id"]
    ).json()
    row = _row(settings, uploaded["id"])
    original = settings.paths.uploads_originals_dir / row["storage_name"]
    assert original.is_file()

    deleted = _delete(client, uploaded)
    assert deleted.status_code == 200
    assert deleted.json()["deleted_at"] is not None
    assert not original.exists()
    recycled = (
        settings.paths.uploads_recycle_dir
        / f"{uploaded['id']}_{row['storage_name']}"
    )
    assert recycled.is_file()

    # Idempotent second delete.
    again = _delete(client, deleted.json())
    assert again.status_code == 200

    listing = client.get(
        f"/api/attachments?mother_project_id={project['id']}"
    ).json()
    assert listing["items"] == []
    recycle_view = client.get(
        f"/api/attachments?mother_project_id={project['id']}&deleted=1"
    ).json()
    assert [item["id"] for item in recycle_view["items"]] == [uploaded["id"]]
    assert recycle_view["items"][0]["deleted_at"] is not None

    actions = [entry[0] for entry in _logs(settings, mother_id=project["id"])]
    assert actions.count("soft_deleted") == 1


def test_restore_within_window(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    data = _image_bytes("PNG")
    uploaded = _upload(
        client, data, "a.png", mother_project_id=project["id"]
    ).json()
    row = _row(settings, uploaded["id"])
    _delete(client, uploaded)

    restored = client.post(f"/api/attachments/{uploaded['id']}/restore")
    assert restored.status_code == 200
    assert "deleted_at" not in restored.json()
    original = settings.paths.uploads_originals_dir / row["storage_name"]
    assert original.is_file()
    served = client.get(f"/api/attachments/{uploaded['id']}/file")
    assert served.status_code == 200
    assert served.content == data
    actions = [entry[0] for entry in _logs(settings, mother_id=project["id"])]
    assert "restored" in actions


def test_restore_after_window_409(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    uploaded = _upload(
        client, _image_bytes("PNG"), "a.png", mother_project_id=project["id"]
    ).json()
    _delete(client, uploaded)
    _set_deleted_at(
        settings,
        uploaded["id"],
        iso_z(datetime.now(UTC) - timedelta(days=31)),
    )
    response = client.post(f"/api/attachments/{uploaded['id']}/restore")
    assert response.status_code == 409
    assert response.json()["detail"] == "recycle window elapsed"
    # Expired rows leave the recycle listing too.
    view = client.get(
        f"/api/attachments?mother_project_id={project['id']}&deleted=1"
    ).json()
    assert view["items"] == []


def test_soft_delete_commit_failure_keeps_live_files_and_retry_heals(
    settings,
) -> None:
    client = _client(settings)
    project = _create_project(client)
    uploaded = _upload(
        client,
        _image_bytes("PNG", size=(960, 480)),
        "a.png",
        mother_project_id=project["id"],
    ).json()
    run_tick(settings)
    row = _row(settings, uploaded["id"])
    original = settings.paths.uploads_originals_dir / row["storage_name"]
    thumb = settings.paths.uploads_thumbs_dir / f"{uploaded['id']}.jpg"
    recycled = (
        settings.paths.uploads_recycle_dir
        / f"{uploaded['id']}_{row['storage_name']}"
    )
    recycled_thumb = (
        settings.paths.uploads_recycle_dir / f"{uploaded['id']}_thumb.jpg"
    )

    failing = _CommitFailureDatabase(settings.paths.database_path)
    with pytest.raises(sqlite3.OperationalError, match="commit failure"):
        soft_delete_attachment(
            failing,
            settings,
            uploaded["id"],
            revision=uploaded["revision"],
        )

    rolled_back = _row(settings, uploaded["id"])
    assert rolled_back["deleted_at"] is None
    assert rolled_back["revision"] == uploaded["revision"]
    assert original.is_file()
    assert thumb.is_file()
    assert recycled.is_file()
    assert recycled_thumb.is_file()

    deleted = soft_delete_attachment(
        Database(settings.paths.database_path),
        settings,
        uploaded["id"],
        revision=uploaded["revision"],
    )
    assert deleted["deleted_at"] is not None
    assert not original.exists()
    assert not thumb.exists()
    assert recycled.is_file()
    assert recycled_thumb.is_file()


def test_restore_commit_failure_keeps_recycle_files_and_retry_heals(
    settings,
) -> None:
    client = _client(settings)
    project = _create_project(client)
    data = _image_bytes("PNG", size=(960, 480))
    uploaded = _upload(
        client, data, "a.png", mother_project_id=project["id"]
    ).json()
    run_tick(settings)
    row = _row(settings, uploaded["id"])
    original = settings.paths.uploads_originals_dir / row["storage_name"]
    thumb = settings.paths.uploads_thumbs_dir / f"{uploaded['id']}.jpg"
    recycled = (
        settings.paths.uploads_recycle_dir
        / f"{uploaded['id']}_{row['storage_name']}"
    )
    recycled_thumb = (
        settings.paths.uploads_recycle_dir / f"{uploaded['id']}_thumb.jpg"
    )
    _delete(client, uploaded)

    failing = _CommitFailureDatabase(settings.paths.database_path)
    with pytest.raises(sqlite3.OperationalError, match="commit failure"):
        restore_attachment(failing, settings, uploaded["id"])

    rolled_back = _row(settings, uploaded["id"])
    assert rolled_back["deleted_at"] is not None
    # Restore staging never consumes the recovery copies before commit.
    assert original.is_file()
    assert thumb.is_file()
    assert recycled.is_file()
    assert recycled_thumb.is_file()

    restored = restore_attachment(
        Database(settings.paths.database_path), settings, uploaded["id"]
    )
    assert "deleted_at" not in restored
    assert original.is_file()
    assert thumb.is_file()
    assert not recycled.exists()
    assert not recycled_thumb.exists()


def test_restore_supersedes_paused_delete_cleanup(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    uploaded = _upload(
        client,
        _image_bytes("PNG", size=(960, 480)),
        "a.png",
        mother_project_id=project["id"],
    ).json()
    run_tick(settings)
    row = _row(settings, uploaded["id"])
    original = settings.paths.uploads_originals_dir / row["storage_name"]
    thumb = settings.paths.uploads_thumbs_dir / f"{uploaded['id']}.jpg"
    recycled = (
        settings.paths.uploads_recycle_dir
        / f"{uploaded['id']}_{row['storage_name']}"
    )
    recycled_thumb = (
        settings.paths.uploads_recycle_dir / f"{uploaded['id']}_thumb.jpg"
    )
    reached = Event()
    release = Event()
    paused = _PauseSecondTransactionDatabase(
        settings.paths.database_path, reached, release
    )

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            soft_delete_attachment,
            paused,
            settings,
            uploaded["id"],
            revision=uploaded["revision"],
        )
        try:
            assert reached.wait(timeout=5)
            committed_delete = _row(settings, uploaded["id"])
            assert committed_delete["deleted_at"] is not None
            assert original.is_file()
            assert thumb.is_file()
            assert recycled.is_file()
            assert recycled_thumb.is_file()

            restored = restore_attachment(
                Database(settings.paths.database_path),
                settings,
                uploaded["id"],
            )
            assert "deleted_at" not in restored
        finally:
            release.set()
        future.result(timeout=5)

    final = _row(settings, uploaded["id"])
    assert final["deleted_at"] is None
    assert original.is_file()
    assert thumb.is_file()
    assert not recycled.exists()
    assert not recycled_thumb.exists()


def test_delete_supersedes_paused_restore_cleanup(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    uploaded = _upload(
        client,
        _image_bytes("PNG", size=(960, 480)),
        "a.png",
        mother_project_id=project["id"],
    ).json()
    run_tick(settings)
    row = _row(settings, uploaded["id"])
    original = settings.paths.uploads_originals_dir / row["storage_name"]
    thumb = settings.paths.uploads_thumbs_dir / f"{uploaded['id']}.jpg"
    recycled = (
        settings.paths.uploads_recycle_dir
        / f"{uploaded['id']}_{row['storage_name']}"
    )
    recycled_thumb = (
        settings.paths.uploads_recycle_dir / f"{uploaded['id']}_thumb.jpg"
    )
    deleted = _delete(client, uploaded).json()
    reached = Event()
    release = Event()
    paused = _PauseSecondTransactionDatabase(
        settings.paths.database_path, reached, release
    )

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            restore_attachment, paused, settings, uploaded["id"]
        )
        try:
            assert reached.wait(timeout=5)
            committed_restore = _row(settings, uploaded["id"])
            assert committed_restore["deleted_at"] is None
            assert original.is_file()
            assert thumb.is_file()
            assert recycled.is_file()
            assert recycled_thumb.is_file()

            deleted_again = soft_delete_attachment(
                Database(settings.paths.database_path),
                settings,
                uploaded["id"],
                revision=int(committed_restore["revision"]),
            )
            assert deleted_again["deleted_at"] is not None
        finally:
            release.set()
        future.result(timeout=5)

    final = _row(settings, uploaded["id"])
    assert final["deleted_at"] is not None
    assert int(final["revision"]) > int(deleted["revision"])
    assert not original.exists()
    assert not thumb.exists()
    assert recycled.is_file()
    assert recycled_thumb.is_file()


def test_purge_commit_failure_keeps_recoverable_row_and_files(
    settings,
) -> None:
    client = _client(settings)
    project = _create_project(client)
    uploaded = _upload(
        client, _image_bytes("PNG"), "a.png", mother_project_id=project["id"]
    ).json()
    row = _row(settings, uploaded["id"])
    _delete(client, uploaded)
    _set_deleted_at(
        settings,
        uploaded["id"],
        iso_z(datetime.now(UTC) - timedelta(days=31)),
    )
    recycled = (
        settings.paths.uploads_recycle_dir
        / f"{uploaded['id']}_{row['storage_name']}"
    )

    failing = _CommitFailureDatabase(settings.paths.database_path)
    with pytest.raises(sqlite3.OperationalError, match="commit failure"):
        purge_expired_attachments(failing, settings)
    assert _row(settings, uploaded["id"])["deleted_at"] is not None
    assert recycled.is_file()

    result = purge_expired_attachments(
        Database(settings.paths.database_path), settings
    )
    assert result["purged"] == 1
    assert result["orphan_files_removed"] >= 1
    assert _row(settings, uploaded["id"]) is None
    assert not recycled.exists()


def test_purge_next_tick_cleans_files_left_after_committed_row_delete(
    settings,
) -> None:
    client = _client(settings)
    project = _create_project(client)
    uploaded = _upload(
        client, _image_bytes("PNG"), "a.png", mother_project_id=project["id"]
    ).json()
    row = _row(settings, uploaded["id"])
    _delete(client, uploaded)
    recycled = (
        settings.paths.uploads_recycle_dir
        / f"{uploaded['id']}_{row['storage_name']}"
    )
    # Simulate a process stop immediately after the purge transaction commits
    # but before its filesystem cleanup phase begins.
    database = Database(settings.paths.database_path)
    with database.transaction() as connection:
        connection.execute(
            "DELETE FROM attachments WHERE id = ?", (uploaded["id"],)
        )
    assert recycled.is_file()

    result = purge_expired_attachments(database, settings)
    assert result["purged"] == 0
    assert result["orphan_files_removed"] >= 1
    assert not recycled.exists()


def test_purge_tick_removes_expired_and_stale_tmp(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    uploaded = _upload(
        client, _image_bytes("PNG"), "a.png", mother_project_id=project["id"]
    ).json()
    keep = _upload(
        client, _image_bytes("PNG"), "b.png", mother_project_id=project["id"]
    ).json()
    row = _row(settings, uploaded["id"])
    _delete(client, uploaded)
    _delete(client, keep)
    _set_deleted_at(
        settings,
        uploaded["id"],
        iso_z(datetime.now(UTC) - timedelta(days=31)),
    )
    recycled = (
        settings.paths.uploads_recycle_dir
        / f"{uploaded['id']}_{row['storage_name']}"
    )
    assert recycled.is_file()

    stale_tmp = settings.paths.uploads_tmp_dir / "upload-stale.tmp"
    stale_tmp.write_bytes(b"stale")
    old = time.time() - 25 * 3600
    os.utime(stale_tmp, (old, old))
    fresh_tmp = settings.paths.uploads_tmp_dir / "upload-fresh.tmp"
    fresh_tmp.write_bytes(b"fresh")

    result = run_tick(settings)
    step = result["steps"]["attachment_purge"]
    assert step["status"] == "ok"
    assert step["purged"] == 1
    assert step["tmp_removed"] == 1
    assert not recycled.exists()
    assert not stale_tmp.exists()
    assert fresh_tmp.exists()
    assert _row(settings, uploaded["id"]) is None
    # The recently-deleted row survives untouched.
    assert _row(settings, keep["id"]) is not None


# ---------------------------------------------------------------------------
# 9. Thumbnail generation tick
# ---------------------------------------------------------------------------


def test_thumbnail_tick_generates_and_serves(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    uploaded = _upload(
        client,
        _image_bytes("PNG", size=(960, 480)),
        "wide.png",
        mother_project_id=project["id"],
    ).json()
    assert client.get(
        f"/api/attachments/{uploaded['id']}/thumb"
    ).status_code == 404

    first = run_tick(settings)
    assert first["steps"]["thumbnails"]["generated"] == 1
    row = _row(settings, uploaded["id"])
    assert row["thumb_path"] == f"thumbs/{uploaded['id']}.jpg"
    assert row["image_width"] == 960
    assert row["image_height"] == 480

    thumb = client.get(f"/api/attachments/{uploaded['id']}/thumb")
    assert thumb.status_code == 200
    assert thumb.headers["content-type"] == "image/jpeg"
    Image.MAX_IMAGE_PIXELS = None  # test-side decode guard reset
    with Image.open(io.BytesIO(thumb.content)) as thumb_image:
        assert thumb_image.format == "JPEG"
        assert max(thumb_image.size) == 480

    listing = client.get(
        f"/api/attachments?mother_project_id={project['id']}"
    ).json()
    assert listing["items"][0]["has_thumb"] is True

    # Idempotent: nothing left to do on the second tick.
    second = run_tick(settings)
    assert second["steps"]["thumbnails"]["candidates"] == 0


def test_thumbnail_failure_marks_row_and_never_loops(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    uploaded = _upload(
        client, _image_bytes("PNG"), "a.png", mother_project_id=project["id"]
    ).json()
    row = _row(settings, uploaded["id"])
    # Corrupt the stored original before the tick runs.
    (settings.paths.uploads_originals_dir / row["storage_name"]).write_bytes(
        b"corrupted beyond repair"
    )

    first = run_tick(settings)
    step = first["steps"]["thumbnails"]
    assert step["generated"] == 0
    assert len(step["failures"]) == 1
    assert _row(settings, uploaded["id"])["thumb_path"] == "FAILED"
    assert (
        client.get(f"/api/attachments/{uploaded['id']}/thumb").status_code
        == 404
    )
    listing = client.get(
        f"/api/attachments?mother_project_id={project['id']}"
    ).json()
    assert listing["items"][0]["has_thumb"] is False

    second = run_tick(settings)
    assert second["steps"]["thumbnails"]["candidates"] == 0


def test_thumbnail_moves_with_delete_and_restore(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    uploaded = _upload(
        client,
        _image_bytes("PNG", size=(960, 480)),
        "a.png",
        mother_project_id=project["id"],
    ).json()
    run_tick(settings)
    thumb_file = settings.paths.uploads_thumbs_dir / f"{uploaded['id']}.jpg"
    assert thumb_file.is_file()

    _delete(client, uploaded)
    assert not thumb_file.exists()
    assert (
        settings.paths.uploads_recycle_dir / f"{uploaded['id']}_thumb.jpg"
    ).is_file()

    client.post(f"/api/attachments/{uploaded['id']}/restore")
    assert thumb_file.is_file()
    assert (
        client.get(f"/api/attachments/{uploaded['id']}/thumb").status_code
        == 200
    )


def test_thumbnail_respects_exif_orientation(settings) -> None:
    # A phone camera JPEG stamped with EXIF Orientation=6 is stored as
    # landscape pixels but rendered rotated 90 CW by the browser (CSS
    # image-orientation: from-image is the default). Pillow's image.size /
    # thumbnail() / save() do NOT apply the transform, and the JPEG we
    # write carries no EXIF, so the thumbnail is served as-is. If we skip
    # the transpose, the thumbnail's pixels stay landscape and the browser
    # shows it sideways next to a portrait original. Fix: apply
    # ImageOps.exif_transpose before measuring and thumbnailing so the
    # thumbnail's pixels match the original's visual orientation.
    client = _client(settings)
    project = _create_project(client)

    buffer = io.BytesIO()
    source = Image.new("RGB", (640, 480), (200, 30, 30))
    exif = source.getexif()
    exif[0x0112] = 6  # Orientation: rotate 90 CW on display
    source.save(buffer, format="JPEG", exif=exif.tobytes())
    data = buffer.getvalue()

    uploaded = _upload(
        client, data, "phone.jpg", mother_project_id=project["id"]
    ).json()
    # Upload-time dimensions reflect the visual (post-transpose) orientation
    # — the only consumer is a "W×H" line in the viewer, and users read it
    # against what they see, not against raw sensor pixels.
    assert uploaded["image_width"] == 480
    assert uploaded["image_height"] == 640

    run_tick(settings)
    thumb = client.get(f"/api/attachments/{uploaded['id']}/thumb")
    assert thumb.status_code == 200
    Image.MAX_IMAGE_PIXELS = None
    with Image.open(io.BytesIO(thumb.content)) as thumb_image:
        thumb_size = thumb_image.size
    assert max(thumb_size) == 480
    assert thumb_size[1] > thumb_size[0], (
        f"thumbnail must be portrait to match visual orientation; "
        f"got {thumb_size}"
    )

    row = _row(settings, uploaded["id"])
    assert row["image_width"] == 480
    assert row["image_height"] == 640


# ---------------------------------------------------------------------------
# 10. Platform version cover
# ---------------------------------------------------------------------------


def test_pv_cover_set_validate_and_clear(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub_a = _create_sub(client, project["id"], name="子A")
    sub_b = _create_sub(client, project["id"], name="子B")
    pv = _create_pv(client, sub_a["id"])
    on_a = _upload(
        client, _image_bytes("PNG"), "cover.png", sub_project_id=sub_a["id"]
    ).json()
    on_b = _upload(
        client, _image_bytes("PNG"), "other.png", sub_project_id=sub_b["id"]
    ).json()
    on_mother = _upload(
        client, _image_bytes("PNG"), "mom.png", mother_project_id=project["id"]
    ).json()

    ok = client.patch(
        f"/api/platform-versions/{pv['id']}",
        json={"revision": pv["revision"], "cover_attachment_id": on_a["id"]},
    )
    assert ok.status_code == 200, ok.json()
    assert ok.json()["cover_attachment_id"] == on_a["id"]
    revision = ok.json()["revision"]

    # Attachment on another sub-project -> 400.
    cross = client.patch(
        f"/api/platform-versions/{pv['id']}",
        json={"revision": revision, "cover_attachment_id": on_b["id"]},
    )
    assert cross.status_code == 400
    # Attachment on the mother (not this sub) -> 400.
    mom = client.patch(
        f"/api/platform-versions/{pv['id']}",
        json={"revision": revision, "cover_attachment_id": on_mother["id"]},
    )
    assert mom.status_code == 400
    # Unknown id -> 400.
    unknown = client.patch(
        f"/api/platform-versions/{pv['id']}",
        json={"revision": revision, "cover_attachment_id": 9999},
    )
    assert unknown.status_code == 400
    # Deleted attachment -> 400.
    _delete(client, on_b)
    client.post(
        f"/api/attachments/{on_b['id']}/restore"
    )  # restore B for reuse below
    _delete(client, on_a)
    restored = client.get(f"/api/platform-versions/{pv['id']}").json()
    # Soft delete cleared the cover (application-level SET NULL).
    assert restored["cover_attachment_id"] is None
    stale = client.patch(
        f"/api/platform-versions/{pv['id']}",
        json={
            "revision": restored["revision"],
            "cover_attachment_id": on_a["id"],
        },
    )
    assert stale.status_code == 400

    # Explicit null clears (no-op here, still 200 and stays null).
    cleared = client.patch(
        f"/api/platform-versions/{pv['id']}",
        json={
            "revision": restored["revision"],
            "cover_attachment_id": None,
        },
    )
    assert cleared.status_code == 200
    assert cleared.json()["cover_attachment_id"] is None


def test_pv_cover_cleared_on_attachment_soft_delete(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    pv = _create_pv(client, sub["id"])
    cover = _upload(
        client, _image_bytes("PNG"), "c.png", sub_project_id=sub["id"]
    ).json()
    set_cover = client.patch(
        f"/api/platform-versions/{pv['id']}",
        json={"revision": pv["revision"], "cover_attachment_id": cover["id"]},
    )
    assert set_cover.status_code == 200
    _delete(client, cover)
    detail = client.get(f"/api/platform-versions/{pv['id']}").json()
    assert detail["cover_attachment_id"] is None


# ---------------------------------------------------------------------------
# 11. Image group ordering (PRD 7.3)
# ---------------------------------------------------------------------------


def _upload_images(client, names, **mount) -> list[int]:
    return [
        _upload(client, _image_bytes("PNG"), name, **mount).json()["id"]
        for name in names
    ]


def test_reorder_images_on_sub(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    mount = {"sub_project_id": sub["id"]}
    ids = _upload_images(client, ("a.png", "b.png", "c.png"), **mount)

    response = _reorder(client, [ids[2], ids[0], ids[1]], **mount)
    assert response.status_code == 200, response.json()
    assert response.json() == {"ok": True}
    assert [_row(settings, i)["sort_order"] for i in ids] == [1, 2, 0]

    listing = client.get(f"/api/attachments?sub_project_id={sub['id']}").json()
    assert [item["id"] for item in listing["items"]] == [
        ids[2],
        ids[0],
        ids[1],
    ]
    assert [item["sort_order"] for item in listing["items"]] == [0, 1, 2]


def test_reorder_images_on_mother(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    mount = {"mother_project_id": project["id"]}
    ids = _upload_images(client, ("a.png", "b.png", "c.png"), **mount)

    response = _reorder(client, [ids[1], ids[2], ids[0]], **mount)
    assert response.status_code == 200, response.json()
    listing = client.get(
        f"/api/attachments?mother_project_id={project['id']}"
    ).json()
    assert [item["id"] for item in listing["items"]] == [
        ids[1],
        ids[2],
        ids[0],
    ]
    assert [item["sort_order"] for item in listing["items"]] == [0, 1, 2]


def test_fresh_uploads_default_to_sort_order_zero(settings) -> None:
    # Pins the current default: nothing writes sort_order at upload time, so
    # an untouched group ties at 0 and falls back to id order.
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    ids = []
    for name in ("a.png", "b.png", "c.png"):
        body = _upload(
            client, _image_bytes("PNG"), name, sub_project_id=sub["id"]
        ).json()
        assert body["sort_order"] == 0
        ids.append(body["id"])
    assert [_row(settings, i)["sort_order"] for i in ids] == [0, 0, 0]
    listing = client.get(f"/api/attachments?sub_project_id={sub['id']}").json()
    assert [item["id"] for item in listing["items"]] == ids


def test_reorder_requires_exact_permutation(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    other = _create_sub(client, project["id"], name="别的子项目")
    mount = {"sub_project_id": sub["id"]}
    ids = _upload_images(client, ("a.png", "b.png", "c.png"), **mount)
    stranger = _upload_images(
        client, ("d.png",), sub_project_id=other["id"]
    )[0]

    short = _reorder(client, ids[:2], **mount)
    assert short.status_code == 400
    assert short.json()["detail"] == (
        "ordered_ids must match the image ids on this mount exactly"
    )
    duplicate = _reorder(client, [ids[0], ids[1], ids[1]], **mount)
    assert duplicate.status_code == 400
    unknown = _reorder(client, [ids[0], ids[1], 9999], **mount)
    assert unknown.status_code == 400
    cross_mount = _reorder(client, [ids[0], ids[1], stranger], **mount)
    assert cross_mount.status_code == 400
    # Every rejection left the stored order alone.
    assert [_row(settings, i)["sort_order"] for i in ids] == [0, 0, 0]

    # A soft-deleted image drops out of the expected set: its id is no
    # longer reorderable, and the two survivors are the whole permutation.
    client.post(
        f"/api/attachments/{ids[2]}/delete",
        json={"revision": _row(settings, ids[2])["revision"]},
    )
    assert _reorder(client, ids, **mount).status_code == 400
    assert _reorder(client, [ids[1], ids[0]], **mount).status_code == 200


def test_reorder_scope_is_images_only(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    mount = {"mother_project_id": project["id"]}
    ids = _upload_images(client, ("a.png", "b.png"), **mount)
    materials = [
        client.post(
            "/api/attachments",
            json={"kind": "path_ref", "location": "D:/素材", **mount},
        ).json()["id"],
        client.post(
            "/api/attachments",
            json={
                "kind": "external_link",
                "location": "https://example.com/ref",
                **mount,
            },
        ).json()["id"],
        client.post(
            "/api/attachments",
            json={"kind": "text_note", "text_content": "备忘", **mount},
        ).json()["id"],
    ]

    # Listing only the images succeeds while the materials sit alongside.
    ok = _reorder(client, [ids[1], ids[0]], **mount)
    assert ok.status_code == 200, ok.json()
    assert [_row(settings, i)["sort_order"] for i in ids] == [1, 0]
    assert [_row(settings, i)["sort_order"] for i in materials] == [0, 0, 0]
    # A material's id is not part of the expected set.
    included = _reorder(client, [ids[0], ids[1], materials[0]], **mount)
    assert included.status_code == 400


def test_reorder_missing_ordered_ids_400(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    response = client.post(
        "/api/attachments/reorder", json={"mother_project_id": project["id"]}
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "ordered_ids is required"


def test_reorder_unknown_or_deleted_mount_404(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    assert _reorder(client, [], mother_project_id=9999).status_code == 404
    assert _reorder(client, [], sub_project_id=9999).status_code == 404
    client.post(f"/api/projects/{project['id']}/delete", json={"revision": 1})
    assert (
        _reorder(client, [], mother_project_id=project["id"]).status_code
        == 404
    )
    # The soft-deleted mother hides its sub-projects too.
    assert _reorder(client, [], sub_project_id=sub["id"]).status_code == 404


def test_reorder_writes_no_activity_log_row(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    mount = {"sub_project_id": sub["id"]}
    ids = _upload_images(client, ("a.png", "b.png"), **mount)
    before = _logs(settings, sub_id=sub["id"])
    assert _reorder(client, [ids[1], ids[0]], **mount).status_code == 200
    assert _logs(settings, sub_id=sub["id"]) == before


def test_reorder_remote_requires_session_and_csrf(remote_settings) -> None:
    client = _client(remote_settings)
    payload = {
        "mother_project_id": 1,
        "ordered_ids": [],
        "expected_ordered_ids": [],
    }
    assert (
        client.post("/api/attachments/reorder", json=payload).status_code
        == 401
    )
    csrf_token = _login(client, "correct horse battery staple").json()[
        "csrf_token"
    ]
    # Logged in but no X-CSRF-Token header on the write.
    missing = client.post("/api/attachments/reorder", json=payload)
    assert missing.status_code == 403
    # With the header the request passes the gate and reaches domain
    # validation (unknown mount -> contract 404).
    reached = client.post(
        "/api/attachments/reorder",
        json={
            "mother_project_id": 9999,
            "ordered_ids": [],
            "expected_ordered_ids": [],
        },
        headers={"x-csrf-token": csrf_token},
    )
    assert reached.status_code == 404


# ---------------------------------------------------------------------------
# 12. Shot reference images (PRD 7.2): the third mount point
# ---------------------------------------------------------------------------

MOUNT_REQUIRED = (
    "exactly one of mother_project_id, sub_project_id or "
    "storyboard_shot_id is required"
)


def _create_shot(client, sub_id, description="推镜到窗边") -> dict:
    response = client.post(
        f"/api/sub-projects/{sub_id}/shots", json={"description": description}
    )
    assert response.status_code == 201, response.json()
    return response.json()


def _soft_delete_sub(settings, sub_id: int) -> None:
    # Sub-projects have no delete endpoint yet, so the soft-delete state is
    # written straight to the column the visibility rule reads.
    database = Database(settings.paths.database_path)
    with database.transaction() as connection:
        connection.execute(
            "UPDATE sub_projects SET deleted_at = ? WHERE id = ?",
            (utc_now_iso(), sub_id),
        )


def _shot_log_rows(settings, shot_id: int):
    database = Database(settings.paths.database_path)
    with database.connect() as connection:
        return connection.execute(
            """
            SELECT action, mother_project_id, sub_project_id
            FROM activity_log
            WHERE storyboard_shot_id = ? ORDER BY id ASC
            """,
            (shot_id,),
        ).fetchall()


def test_upload_to_a_shot(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    shot = _create_shot(client, sub["id"])
    data = _image_bytes("PNG")

    response = _upload(client, data, "ref.png", storyboard_shot_id=shot["id"])
    assert response.status_code == 201, response.json()
    body = response.json()
    assert body["mount"] == {"kind": "shot", "id": shot["id"]}
    assert body["kind"] == "uploaded"
    assert body["byte_size"] == len(data)
    row = _row(settings, body["id"])
    assert row["storyboard_shot_id"] == shot["id"]
    assert row["mother_project_id"] is None
    assert row["sub_project_id"] is None
    assert (
        client.get(f"/api/attachments/{body['id']}/file").content == data
    )


def test_list_by_shot_is_scoped_to_that_shot(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    shot = _create_shot(client, sub["id"], description="镜头一")
    sibling = _create_shot(client, sub["id"], description="镜头二")
    mine = _upload_images(
        client, ("a.png", "b.png"), storyboard_shot_id=shot["id"]
    )
    theirs = _upload_images(
        client, ("c.png",), storyboard_shot_id=sibling["id"]
    )[0]
    on_sub = _upload_images(client, ("d.png",), sub_project_id=sub["id"])[0]

    listed = client.get(
        f"/api/attachments?storyboard_shot_id={shot['id']}"
    ).json()["items"]
    assert [item["id"] for item in listed] == mine
    assert theirs not in [item["id"] for item in listed]
    assert on_sub not in [item["id"] for item in listed]
    # The sub-project's own gallery does not absorb its shots' images.
    on_sub_listed = client.get(
        f"/api/attachments?sub_project_id={sub['id']}"
    ).json()["items"]
    assert [item["id"] for item in on_sub_listed] == [on_sub]


def test_quota_counts_shot_mounted_bytes(tmp_path: Path, monkeypatch) -> None:
    # Without the shot -> sub -> mother walk in _subtree_used_bytes a
    # shot-mounted row weighs nothing and the per-project quota is free to
    # bypass. This is the test that catches that regression.
    first = _image_bytes("PNG", color=(10, 20, 30))
    second = _image_bytes("PNG", color=(40, 50, 60))
    quota = len(first) + len(second) - 1
    env_settings = _env_settings(
        tmp_path, monkeypatch, STUDIO_UPLOAD_QUOTA_BYTES=quota
    )
    client = _client(env_settings)
    mother = _create_project(client)
    sub = _create_sub(client, mother["id"])
    shot = _create_shot(client, sub["id"])
    other = _create_project(client, name="别的母项目")

    on_shot = _upload(client, first, "a.png", storyboard_shot_id=shot["id"])
    assert on_shot.status_code == 201, on_shot.json()

    database = Database(env_settings.paths.database_path)
    with database.connect() as connection:
        assert _subtree_used_bytes(connection, mother["id"]) == len(first)
        # ... and only against its own mother's subtree.
        assert _subtree_used_bytes(connection, other["id"]) == 0

    # The same bytes now block a mother-mounted upload in that subtree.
    blocked = _upload(client, second, "b.png", mother_project_id=mother["id"])
    assert blocked.status_code == 400
    assert blocked.json()["detail"] == "project upload quota exceeded"
    elsewhere = _upload(client, second, "c.png", mother_project_id=other["id"])
    assert elsewhere.status_code == 201


def test_mount_errors_name_all_three_mounts(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    shot = _create_shot(client, sub["id"])
    data = _image_bytes("PNG")

    two = _upload(
        client,
        data,
        "a.png",
        sub_project_id=sub["id"],
        storyboard_shot_id=shot["id"],
    )
    assert two.status_code == 400
    assert two.json()["detail"] == MOUNT_REQUIRED
    three = client.get(
        "/api/attachments"
        f"?mother_project_id={project['id']}&sub_project_id={sub['id']}"
        f"&storyboard_shot_id={shot['id']}"
    )
    assert three.status_code == 400
    assert three.json()["detail"] == MOUNT_REQUIRED
    none_at_all = client.get("/api/attachments")
    assert none_at_all.status_code == 400
    assert none_at_all.json()["detail"] == MOUNT_REQUIRED
    # Nothing reached the disk on the rejected upload.
    assert list(settings.paths.uploads_originals_dir.iterdir()) == []


def test_shot_visibility_resolves_through_two_hops(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    shot = _create_shot(client, sub["id"])
    data = _image_bytes("PNG")

    # Lifecycle never hides anything: an archived sub-project still serves
    # its shots' images, exactly as it still serves the shots.
    sub_detail = client.get(f"/api/sub-projects/{sub['id']}").json()
    archived = client.post(
        f"/api/sub-projects/{sub['id']}/lifecycle",
        json={"revision": sub_detail["revision"], "lifecycle": "archived"},
    )
    assert archived.status_code == 200, archived.json()
    assert (
        _upload(
            client, data, "a.png", storyboard_shot_id=shot["id"]
        ).status_code
        == 201
    )
    assert (
        client.get(
            f"/api/attachments?storyboard_shot_id={shot['id']}"
        ).status_code
        == 200
    )

    # A soft-deleted sub-project hides its shots — first hop.
    _soft_delete_sub(settings, sub["id"])
    hidden = _upload(client, data, "b.png", storyboard_shot_id=shot["id"])
    assert hidden.status_code == 404
    assert hidden.json()["detail"] == "shot not found"
    assert (
        client.get(
            f"/api/attachments?storyboard_shot_id={shot['id']}"
        ).status_code
        == 404
    )

    # A soft-deleted mother hides them too — second hop, sub still alive.
    other_sub = _create_sub(client, project["id"], name="母项目将被删")
    other_shot = _create_shot(client, other_sub["id"])
    assert (
        _upload(
            client, data, "c.png", storyboard_shot_id=other_shot["id"]
        ).status_code
        == 201
    )
    project_detail = client.get(f"/api/projects/{project['id']}").json()
    client.post(
        f"/api/projects/{project['id']}/delete",
        json={"revision": project_detail["revision"]},
    )
    assert (
        _upload(
            client, data, "d.png", storyboard_shot_id=other_shot["id"]
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/attachments?storyboard_shot_id={other_shot['id']}"
        ).status_code
        == 404
    )
    # An unknown shot id is a 404 as well.
    assert (
        _upload(client, data, "e.png", storyboard_shot_id=9999).status_code
        == 404
    )


def test_material_create_still_refuses_a_shot_mount(settings) -> None:
    # JSON materials on a shot are out of scope: create_attachment does not
    # take the parameter, so the field is ignored and the mount check fires.
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    shot = _create_shot(client, sub["id"])
    response = client.post(
        "/api/attachments",
        json={
            "kind": "path_ref",
            "location": "D:/素材/镜头一",
            "storyboard_shot_id": shot["id"],
        },
    )
    assert response.status_code == 400
    assert response.json()["detail"] == MOUNT_REQUIRED


def test_shot_image_soft_delete_and_restore(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    shot = _create_shot(client, sub["id"])
    data = _image_bytes("PNG")
    uploaded = _upload(
        client, data, "ref.png", storyboard_shot_id=shot["id"]
    ).json()
    row = _row(settings, uploaded["id"])
    original = settings.paths.uploads_originals_dir / row["storage_name"]
    assert original.is_file()

    deleted = _delete(client, uploaded)
    assert deleted.status_code == 200
    assert deleted.json()["mount"] == {"kind": "shot", "id": shot["id"]}
    assert not original.exists()
    assert (
        settings.paths.uploads_recycle_dir
        / f"{uploaded['id']}_{row['storage_name']}"
    ).is_file()
    live = client.get(
        f"/api/attachments?storyboard_shot_id={shot['id']}"
    ).json()
    assert live["items"] == []
    recycled = client.get(
        f"/api/attachments?storyboard_shot_id={shot['id']}&deleted=1"
    ).json()
    assert [item["id"] for item in recycled["items"]] == [uploaded["id"]]

    restored = client.post(f"/api/attachments/{uploaded['id']}/restore")
    assert restored.status_code == 200
    assert original.is_file()
    assert (
        client.get(f"/api/attachments/{uploaded['id']}/file").content == data
    )


def test_shot_image_logs_land_on_the_shot(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    shot = _create_shot(client, sub["id"])
    sub_before = _logs(settings, sub_id=sub["id"])
    mother_before = _logs(settings, mother_id=project["id"])
    uploaded = _upload(
        client, _image_bytes("PNG"), "ref.png", storyboard_shot_id=shot["id"]
    ).json()
    _delete(client, uploaded)
    client.post(f"/api/attachments/{uploaded['id']}/restore")

    rows = _shot_log_rows(settings, shot["id"])
    assert [row["action"] for row in rows] == [
        "shot_created",
        "created",
        "soft_deleted",
        "restored",
    ]
    for row in rows:
        assert row["sub_project_id"] is None
        assert row["mother_project_id"] is None
    # Reference-image churn never lands on the sub-project or the mother.
    assert _logs(settings, sub_id=sub["id"]) == sub_before
    assert _logs(settings, mother_id=project["id"]) == mother_before


def test_reorder_works_on_a_shot_mount(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    shot = _create_shot(client, sub["id"])
    mount = {"storyboard_shot_id": shot["id"]}
    ids = _upload_images(client, ("a.png", "b.png", "c.png"), **mount)

    response = _reorder(client, [ids[2], ids[0], ids[1]], **mount)
    assert response.status_code == 200, response.json()
    listed = client.get(
        f"/api/attachments?storyboard_shot_id={shot['id']}"
    ).json()["items"]
    assert [item["id"] for item in listed] == [ids[2], ids[0], ids[1]]


# ---------------------------------------------------------------------------
# 11. Cache headers on the file / thumb serve routes (perf, not security).
# The user reopens the same project many times from a Tokyo-far client. Before
# this, the global no-store middleware forced a full re-download of every
# original and every thumbnail on every visit. These tests pin the new
# `private, max-age=86400` + ETag / If-None-Match contract and — via the two
# guarded routes in test_web.py that assert `no-store` on /api/auth/me and
# other API endpoints — the middleware regression.
# ---------------------------------------------------------------------------


_SERVE_CACHE_CONTROL = "private, max-age=86400"


def test_file_route_serves_cache_headers_and_honours_if_none_match(
    settings,
) -> None:
    client = _client(settings)
    project = _create_project(client)
    data = _image_bytes("PNG", size=(320, 240))
    uploaded = _upload(
        client, data, "cover.png", mother_project_id=project["id"]
    ).json()

    first = client.get(f"/api/attachments/{uploaded['id']}/file")
    assert first.status_code == 200
    assert first.headers["cache-control"] == _SERVE_CACHE_CONTROL
    etag = first.headers["etag"]
    # sha256 hex is 64 chars; formatted as a quoted-string per RFC 7232.
    assert re.fullmatch(r'"[0-9a-f]{64}"', etag)
    assert hashlib.sha256(data).hexdigest() == etag.strip('"')
    assert first.content == data

    # If-None-Match hit → 304, no body, Cache-Control + ETag re-shipped so
    # the browser can extend the freshness window without another RTT.
    revalidate = client.get(
        f"/api/attachments/{uploaded['id']}/file",
        headers={"If-None-Match": etag},
    )
    assert revalidate.status_code == 304
    assert revalidate.headers["cache-control"] == _SERVE_CACHE_CONTROL
    assert revalidate.headers["etag"] == etag
    assert revalidate.content == b""

    # Miss (client believes a different version is cached) → 200 with body.
    stale = client.get(
        f"/api/attachments/{uploaded['id']}/file",
        headers={"If-None-Match": '"deadbeef"'},
    )
    assert stale.status_code == 200
    assert stale.content == data
    assert stale.headers["etag"] == etag

    # The `download=1` branch still gets the cache headers on top of
    # Content-Disposition — a download URL that the browser has already
    # fetched inline should not force another byte-for-byte re-fetch.
    download = client.get(
        f"/api/attachments/{uploaded['id']}/file?download=1"
    )
    assert download.status_code == 200
    assert download.headers["cache-control"] == _SERVE_CACHE_CONTROL
    assert download.headers["etag"] == etag
    assert download.headers["content-disposition"].startswith("attachment;")


def test_thumb_route_serves_cache_headers_and_honours_if_none_match(
    settings,
) -> None:
    client = _client(settings)
    project = _create_project(client)
    uploaded = _upload(
        client,
        _image_bytes("PNG", size=(960, 480)),
        "wide.png",
        mother_project_id=project["id"],
    ).json()
    run_tick(settings)  # generate the thumbnail JPEG

    first = client.get(f"/api/attachments/{uploaded['id']}/thumb")
    assert first.status_code == 200
    assert first.headers["cache-control"] == _SERVE_CACHE_CONTROL
    etag = first.headers["etag"]
    # size-mtime hex, both non-empty.
    assert re.fullmatch(r'"[0-9a-f]+-[0-9a-f]+"', etag)

    revalidate = client.get(
        f"/api/attachments/{uploaded['id']}/thumb",
        headers={"If-None-Match": etag},
    )
    assert revalidate.status_code == 304
    assert revalidate.headers["cache-control"] == _SERVE_CACHE_CONTROL
    assert revalidate.headers["etag"] == etag
    assert revalidate.content == b""

    stale = client.get(
        f"/api/attachments/{uploaded['id']}/thumb",
        headers={"If-None-Match": '"0-0"'},
    )
    assert stale.status_code == 200
    assert stale.headers["etag"] == etag
    assert len(stale.content) > 0

    # Regenerate the thumb (simulate a fix pass) → mtime moves → new ETag,
    # so the previously-cached client's If-None-Match no longer matches.
    thumb_path = settings.paths.uploads_thumbs_dir / f"{uploaded['id']}.jpg"
    new_bytes = stale.content + b"\x00"  # any byte change alters size too
    thumb_path.write_bytes(new_bytes)
    reissued = client.get(
        f"/api/attachments/{uploaded['id']}/thumb",
        headers={"If-None-Match": etag},
    )
    assert reissued.status_code == 200
    assert reissued.headers["etag"] != etag
    assert reissued.content == new_bytes


def test_remote_attachment_serve_routes_ship_cache_headers(
    remote_settings,
) -> None:
    # The middleware in remote mode replaces Cache-Control on every response;
    # the perf-cache change adds a "defer to route-set value" branch. Without
    # that branch the ETag / max-age combo below would be overwritten by
    # `no-store` and this test fails. In effect this is the parallel of the
    # CSP fix's test_non_authorize_route_csp_unchanged: prove the middleware
    # still runs the way we expect on a route that opted in.
    client = _client(remote_settings)
    csrf_token = _login(client, "correct horse battery staple").json()[
        "csrf_token"
    ]
    client.headers["x-csrf-token"] = csrf_token

    project = _create_project(client)
    uploaded = _upload(
        client,
        _image_bytes("PNG", size=(320, 240)),
        "a.png",
        mother_project_id=project["id"],
    ).json()
    run_tick(remote_settings)

    file_resp = client.get(f"/api/attachments/{uploaded['id']}/file")
    assert file_resp.status_code == 200
    assert file_resp.headers["cache-control"] == _SERVE_CACHE_CONTROL
    assert file_resp.headers["etag"].startswith('"')

    thumb_resp = client.get(f"/api/attachments/{uploaded['id']}/thumb")
    assert thumb_resp.status_code == 200
    assert thumb_resp.headers["cache-control"] == _SERVE_CACHE_CONTROL
    assert thumb_resp.headers["etag"].startswith('"')

    # Guardrail: a sibling API route that did NOT opt in still gets no-store
    # from the middleware — the defer branch must be strictly opt-in.
    listing = client.get(
        f"/api/attachments?mother_project_id={project['id']}"
    )
    assert listing.status_code == 200
    assert listing.headers["cache-control"] == "no-store"
