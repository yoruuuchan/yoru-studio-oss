from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from studio.db import Database
from studio.exporting import (
    EXCLUDED_TABLES,
    EXPORT_KEEP,
    create_export,
    export_dir,
    latest_export,
    list_exports,
)
from studio.scheduler import run_tick
from studio.timefmt import utc_now_iso
from studio.web import create_app


UTC_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

SECURITY_TABLES = ("auth_sessions", "login_attempts", "security_events")
# Excluded for a different reason: they carry absolute server paths and no
# content she would miss.
OPS_TABLES = ("database_backups", "migration_audits")


def _client(settings) -> TestClient:
    return TestClient(create_app(settings), base_url="https://testserver")


def _login(client: TestClient, password: str):
    csrf = client.get("/api/auth/login-csrf").json()["csrf"]
    return client.post(
        "/api/auth/login", json={"password": password, "csrf": csrf}
    )


def _database(settings) -> Database:
    return Database(settings.paths.database_path)


def _export(settings, **kwargs) -> dict:
    return create_export(_database(settings), settings, **kwargs)


def _archive(result: dict) -> zipfile.ZipFile:
    return zipfile.ZipFile(Path(result["path"]))


def _read_json(result: dict, name: str) -> dict:
    with _archive(result) as archive:
        return json.loads(archive.read(name).decode("utf-8"))


def _image_bytes(
    fmt: str = "PNG", size=(32, 24), color=(200, 30, 30)
) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format=fmt)
    return buffer.getvalue()


def _create_project(client, name="母项目", category="personal") -> dict:
    response = client.post(
        "/api/projects", json={"name": name, "category": category}
    )
    assert response.status_code == 201, response.json()
    return response.json()


def _upload(client, data: bytes, filename: str, **fields):
    return client.post(
        "/api/attachments/upload",
        files={"file": (filename, io.BytesIO(data), "image/png")},
        data={key: str(value) for key, value in fields.items()},
    )


def _row(settings, attachment_id: int):
    with _database(settings).connect() as connection:
        return connection.execute(
            "SELECT * FROM attachments WHERE id = ?", (attachment_id,)
        ).fetchone()


def _storage_name(settings, attachment_id: int) -> str:
    return _row(settings, attachment_id)["storage_name"]


def _seed_security_rows(settings) -> None:
    # The three excluded tables must be non-empty, otherwise their absence
    # from data.json would prove nothing.
    now = utc_now_iso()
    with _database(settings).transaction() as connection:
        connection.execute(
            """
            INSERT INTO auth_sessions(
                token_hash, username, csrf_hash, created_at, expires_at,
                last_seen_at, client_ip_hash, user_agent_hash
            ) VALUES ('tokenhash', 'yoru', 'csrfhash', ?, ?, ?, 'ip', 'ua')
            """,
            (now, now, now),
        )
        connection.execute(
            """
            INSERT INTO login_attempts(client_ip_hash, attempted_at, success)
            VALUES ('iphash', ?, 0)
            """,
            (now,),
        )
        connection.execute(
            """
            INSERT INTO security_events(
                event_type, client_ip_hash, details_json, created_at
            ) VALUES ('csrf_failure', 'iphash', '{"path": "/api/inbox"}', ?)
            """,
            (now,),
        )


# ---------------------------------------------------------------------------
# 1. Archive layout
# ---------------------------------------------------------------------------


def test_export_contains_manifest_data_and_originals(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    first = _image_bytes(color=(10, 20, 30))
    second = _image_bytes(color=(40, 50, 60))
    ids = [
        _upload(
            client, data, name, mother_project_id=project["id"]
        ).json()["id"]
        for data, name in ((first, "a.png"), (second, "b.png"))
    ]
    names = [_storage_name(settings, item) for item in ids]

    result = _export(settings)
    assert result["status"] == "success"
    with _archive(result) as archive:
        assert set(archive.namelist()) == {
            "manifest.json",
            "data.json",
            f"uploads/originals/{names[0]}",
            f"uploads/originals/{names[1]}",
        }
        # The originals ride along byte-for-byte.
        assert archive.read(f"uploads/originals/{names[0]}") == first
        assert archive.read(f"uploads/originals/{names[1]}") == second
    assert result["file_count"] == 2
    assert result["file_bytes"] == len(first) + len(second)


# ---------------------------------------------------------------------------
# 2. The three security tables never leave the box
# ---------------------------------------------------------------------------


def test_security_tables_are_never_exported(settings) -> None:
    client = _client(settings)
    _create_project(client)
    _seed_security_rows(settings)
    # A real backup row, so the ops tables are non-empty as well.
    run_tick(settings)

    result = _export(settings)
    data = _read_json(result, "data.json")
    manifest = _read_json(result, "manifest.json")
    for table in (*SECURITY_TABLES, *OPS_TABLES):
        assert table not in data
        assert table not in manifest["tables"]
        assert table in manifest["excluded_tables"]
    # The manifest names every exclusion, not just the security three.
    assert set(manifest["excluded_tables"]) == set(EXCLUDED_TABLES)
    # Her content is still all there.
    assert "mother_projects" in data
    assert "attachments" in data
    assert "activity_log" in data


# ---------------------------------------------------------------------------
# 3. The table list is read at runtime, not hardcoded
# ---------------------------------------------------------------------------


def test_table_added_after_the_exclusion_list_is_exported(settings) -> None:
    _client(settings)
    with _database(settings).transaction() as connection:
        connection.execute(
            """
            CREATE TABLE scratch_notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                note TEXT NOT NULL
            )
            """
        )
        connection.execute(
            "INSERT INTO scratch_notes(note) VALUES ('后来加的表')"
        )

    result = _export(settings)
    data = _read_json(result, "data.json")
    assert data["scratch_notes"] == [{"id": 1, "note": "后来加的表"}]
    assert result["tables"]["scratch_notes"] == 1


# ---------------------------------------------------------------------------
# 4. Chinese content survives unescaped
# ---------------------------------------------------------------------------


def test_chinese_content_round_trips_unescaped(settings) -> None:
    client = _client(settings)
    name = "重启：第一支片子"
    _create_project(client, name=name)

    result = _export(settings)
    with _archive(result) as archive:
        raw = archive.read("data.json").decode("utf-8")
    assert name in raw
    assert "\\u91cd" not in raw  # ensure_ascii would have escaped 重
    rows = json.loads(raw)["mother_projects"]
    assert [row["name"] for row in rows] == [name]


# ---------------------------------------------------------------------------
# 5. Only live uploaded originals
# ---------------------------------------------------------------------------


def test_only_live_uploaded_originals_are_copied(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    mount = {"mother_project_id": project["id"]}
    kept = _upload(client, _image_bytes(), "keep.png", **mount).json()
    dropped = _upload(client, _image_bytes(), "drop.png", **mount).json()
    kept_name = _storage_name(settings, kept["id"])
    dropped_name = _storage_name(settings, dropped["id"])
    # A thumbnail for each, then soft-delete one so its file sits in recycle.
    run_tick(settings)
    assert (settings.paths.uploads_thumbs_dir / f"{kept['id']}.jpg").is_file()
    client.post(
        f"/api/attachments/{dropped['id']}/delete",
        json={"revision": dropped["revision"]},
    )
    assert (
        settings.paths.uploads_recycle_dir
        / f"{dropped['id']}_{dropped_name}"
    ).is_file()
    (settings.paths.uploads_tmp_dir / "upload-in-flight.tmp").write_bytes(
        b"half an upload"
    )

    result = _export(settings)
    with _archive(result) as archive:
        entries = set(archive.namelist())
    assert entries == {
        "manifest.json",
        "data.json",
        f"uploads/originals/{kept_name}",
    }
    assert dropped_name not in "\n".join(entries)
    assert result["file_count"] == 1


# ---------------------------------------------------------------------------
# 6. A referenced file missing from disk does not fail the export
# ---------------------------------------------------------------------------


def test_missing_file_is_recorded_and_export_still_succeeds(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    mount = {"mother_project_id": project["id"]}
    gone = _upload(client, _image_bytes(), "gone.png", **mount).json()
    kept = _upload(client, _image_bytes(), "here.png", **mount).json()
    gone_name = _storage_name(settings, gone["id"])
    kept_name = _storage_name(settings, kept["id"])
    (settings.paths.uploads_originals_dir / gone_name).unlink()

    result = _export(settings)
    assert result["status"] == "success"
    assert result["missing_files"] == [
        {"attachment_id": gone["id"], "storage_name": gone_name}
    ]
    assert result["file_count"] == 1
    manifest = _read_json(result, "manifest.json")
    assert manifest["missing_files"] == result["missing_files"]
    with _archive(result) as archive:
        assert f"uploads/originals/{kept_name}" in archive.namelist()
    # The row itself is still exported — only its bytes are gone.
    data = _read_json(result, "data.json")
    assert gone["id"] in [row["id"] for row in data["attachments"]]


# ---------------------------------------------------------------------------
# 7. Retention
# ---------------------------------------------------------------------------


def test_retention_keeps_the_newest_three(settings) -> None:
    client = _client(settings)
    _create_project(client)
    results = [_export(settings) for _ in range(EXPORT_KEEP + 1)]
    names = [Path(result["path"]).name for result in results]

    # Four exports must be four archives. Two that complete inside one
    # clock tick share a timestamp, so without the random suffix the second
    # would replace the first and retention would count a file that is no
    # longer there.
    assert len(set(names)) == EXPORT_KEEP + 1

    survivors = [path.name for path in list_exports(settings)]
    assert survivors == sorted(names, reverse=True)[:EXPORT_KEEP]
    assert all((export_dir(settings) / name).is_file() for name in survivors)

    oldest = sorted(names)[0]
    assert oldest not in survivors
    assert not (export_dir(settings) / oldest).is_file()
    assert results[-1]["pruned"] == [oldest]
    assert results[0]["pruned"] == []


def test_two_exports_in_one_clock_tick_do_not_collide(
    settings, monkeypatch
) -> None:
    # The flake this pins down was rare in the wild: it needed two exports
    # to complete inside one ~0.3ms tick. Freezing the clock makes the
    # collision certain instead of occasional, so the random suffix in the
    # filename is what this asserts, not the machine's timing.
    client = _client(settings)
    _create_project(client)
    frozen = datetime(2026, 8, 8, 1, 2, 3, 456789, tzinfo=UTC)

    class _FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return frozen

    monkeypatch.setattr("studio.exporting.datetime", _FrozenDatetime)
    first = _export(settings)
    second = _export(settings)

    assert first["created_at"] == second["created_at"]
    assert first["path"] != second["path"]
    assert Path(first["path"]).is_file()
    assert Path(second["path"]).is_file()
    assert len(list_exports(settings)) == 2
    assert second["pruned"] == []


# ---------------------------------------------------------------------------
# 8. Reported digest matches the artifact
# ---------------------------------------------------------------------------


def test_sha256_and_size_match_the_file_on_disk(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    _upload(
        client, _image_bytes(), "a.png", mother_project_id=project["id"]
    )

    result = _export(settings, reason="settings-page")
    path = Path(result["path"])
    assert path.parent == export_dir(settings)
    assert result["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert result["bytes"] == path.stat().st_size
    assert result["reason"] == "settings-page"
    assert UTC_Z.match(result["created_at"])
    # The atomic build leaves no scratch file behind.
    assert list(export_dir(settings).glob("*.tmp")) == []


# ---------------------------------------------------------------------------
# 9. HTTP: auth gates in remote mode
# ---------------------------------------------------------------------------


def test_export_routes_require_session_and_csrf(remote_settings) -> None:
    client = _client(remote_settings)
    assert client.post("/api/export").status_code == 401
    assert client.get("/api/export/latest/file").status_code == 401

    csrf_token = _login(client, "correct horse battery staple").json()[
        "csrf_token"
    ]
    # Logged in but no X-CSRF-Token header on the write.
    assert client.post("/api/export").status_code == 403
    assert list_exports(remote_settings) == []

    created = client.post(
        "/api/export", headers={"x-csrf-token": csrf_token}
    )
    assert created.status_code == 200, created.json()
    assert len(list_exports(remote_settings)) == 1
    # The session alone is enough to fetch it back.
    assert client.get("/api/export/latest/file").status_code == 200


# ---------------------------------------------------------------------------
# 10. HTTP: create, then download the newest
# ---------------------------------------------------------------------------


def test_post_creates_and_get_serves_the_newest_export(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    _upload(
        client, _image_bytes(), "a.png", mother_project_id=project["id"]
    )

    empty = client.get("/api/export/latest/file")
    assert empty.status_code == 404
    assert empty.json()["detail"] == "no export available"

    older = _export(settings)
    # Change the database so the two archives are distinguishable: two
    # exports of an untouched database compress to identical bytes.
    _create_project(client, name="第二个母项目")
    created = client.post("/api/export")
    assert created.status_code == 200
    body = created.json()
    assert body["status"] == "success"
    assert body["reason"] == "manual"
    # The browser is told the filename, never the server's absolute path.
    assert "path" not in body
    assert body["filename"] == Path(latest_export(settings)).name
    assert "/" not in body["filename"]
    assert "\\" not in body["filename"]
    assert body["filename"] > Path(older["path"]).name

    download = client.get("/api/export/latest/file")
    assert download.status_code == 200
    assert download.headers["content-type"] == "application/zip"
    assert download.headers["content-disposition"] == (
        f"attachment; filename*=UTF-8''{body['filename']}"
    )
    assert hashlib.sha256(download.content).hexdigest() == body["sha256"]
    # The newest one, not the first: two projects, not one.
    with zipfile.ZipFile(io.BytesIO(download.content)) as served:
        rows = json.loads(served.read("data.json"))["mother_projects"]
    assert len(rows) == 2
    assert len(_read_json(older, "data.json")["mother_projects"]) == 1


# ---------------------------------------------------------------------------
# 11. The manifest inside the zip describes the real database
# ---------------------------------------------------------------------------


def test_manifest_counts_match_the_database(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    client.post(
        f"/api/projects/{project['id']}/subs",
        json={"name": "子项目", "sub_type": "video"},
    )
    client.post("/api/inbox", json={"title": "灵感一条"})
    _upload(
        client, _image_bytes(), "a.png", mother_project_id=project["id"]
    )

    result = _export(settings)
    manifest = _read_json(result, "manifest.json")
    assert manifest["schema_version"] == 1
    assert manifest["exported_at"] == result["created_at"]
    assert UTC_Z.match(manifest["exported_at"])
    assert manifest["tables"] == result["tables"]

    data = _read_json(result, "data.json")
    with _database(settings).connect() as connection:
        for table, count in manifest["tables"].items():
            actual = connection.execute(
                f'SELECT COUNT(*) FROM "{table}"'
            ).fetchone()[0]
            assert actual == count, table
            assert len(data[table]) == count, table
    assert manifest["tables"]["mother_projects"] == 1
    assert manifest["tables"]["sub_projects"] == 1
    assert manifest["tables"]["inbox_items"] == 1
