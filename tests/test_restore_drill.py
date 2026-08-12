from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
VERIFY_PATH = ROOT / "scripts" / "restore-drill-verify.py"
DRILL_PATH = ROOT / "scripts" / "restore-drill-linux.sh"
SMOKE_PATH = ROOT / "scripts" / "restore-drill-smoke.py"
INSTALL_PATH = ROOT / "scripts" / "install-backup-automation-linux.sh"
SPEC = importlib.util.spec_from_file_location("restore_drill_verify", VERIFY_PATH)
assert SPEC is not None and SPEC.loader is not None
verify_tool = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = verify_tool
SPEC.loader.exec_module(verify_tool)


def _database(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        PRAGMA foreign_keys = OFF;
        CREATE TABLE schema_migrations (
            version TEXT PRIMARY KEY,
            applied_at TEXT NOT NULL,
            file_sha256 TEXT
        );
        INSERT INTO schema_migrations(version, applied_at, file_sha256)
        VALUES ('0001_initial', '2026-08-09T00:00:00Z', 'fixture');

        CREATE TABLE workspaces(id INTEGER PRIMARY KEY);
        INSERT INTO workspaces(id) VALUES (1);

        CREATE TABLE attachments (
            id INTEGER PRIMARY KEY,
            workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
            kind TEXT NOT NULL,
            storage_name TEXT,
            relative_path TEXT,
            sha256 TEXT,
            byte_size INTEGER,
            deleted_at TEXT
        );
        """
    )
    return connection


def _insert_uploaded(
    connection: sqlite3.Connection,
    *,
    attachment_id: int,
    payload: bytes,
    deleted_at: str | None = None,
    workspace_id: int = 1,
    relative_path: str | None = None,
) -> str:
    storage_name = f"{attachment_id}.jpg"
    connection.execute(
        """
        INSERT INTO attachments(
            id, workspace_id, kind, storage_name, relative_path,
            sha256, byte_size, deleted_at
        ) VALUES (?, ?, 'uploaded', ?, ?, ?, ?, ?)
        """,
        (
            attachment_id,
            workspace_id,
            storage_name,
            relative_path or f"originals/{storage_name}",
            hashlib.sha256(payload).hexdigest(),
            len(payload),
            deleted_at,
        ),
    )
    return storage_name


def test_verifier_checks_live_original_hash_and_ignores_recycle_rows(
    tmp_path: Path,
) -> None:
    database = tmp_path / "studio.sqlite3"
    uploads = tmp_path / "uploads"
    originals = uploads / "originals"
    originals.mkdir(parents=True)
    connection = _database(database)
    live_payload = b"same-snapshot-live-original"
    live_name = _insert_uploaded(
        connection, attachment_id=1, payload=live_payload
    )
    _insert_uploaded(
        connection,
        attachment_id=2,
        payload=b"deleted file belongs in recycle",
        deleted_at="2026-08-09T01:00:00Z",
    )
    connection.execute(
        """
        INSERT INTO attachments(id, workspace_id, kind, deleted_at)
        VALUES (3, 1, 'path_ref', NULL)
        """
    )
    connection.commit()
    connection.close()
    (originals / live_name).write_bytes(live_payload)

    result = verify_tool.verify_restored_snapshot(database, uploads)

    assert result["status"] == "success"
    assert result["integrity_check"] == "ok"
    assert result["foreign_key_check"] == {
        "status": "ok",
        "violations": [],
    }
    assert result["live_uploaded_attachments"] == 1
    assert result["verified_originals"] == 1
    assert result["errors"] == []


def test_verifier_fails_for_missing_or_wrong_live_original(tmp_path: Path) -> None:
    database = tmp_path / "studio.sqlite3"
    uploads = tmp_path / "uploads"
    (uploads / "originals").mkdir(parents=True)
    connection = _database(database)
    _insert_uploaded(connection, attachment_id=10, payload=b"expected")
    connection.commit()
    connection.close()

    missing = verify_tool.verify_restored_snapshot(database, uploads)
    assert missing["status"] == "failed"
    assert missing["verified_originals"] == 0
    assert any("original is missing" in error for error in missing["errors"])

    (uploads / "originals" / "10.jpg").write_bytes(b"wrong")
    wrong = verify_tool.verify_restored_snapshot(database, uploads)
    assert wrong["status"] == "failed"
    assert any(
        "byte_size mismatch" in error or "sha256 mismatch" in error
        for error in wrong["errors"]
    )


def test_verifier_requires_recorded_size_and_sha256(tmp_path: Path) -> None:
    database = tmp_path / "studio.sqlite3"
    uploads = tmp_path / "uploads"
    originals = uploads / "originals"
    originals.mkdir(parents=True)
    connection = _database(database)
    storage_name = _insert_uploaded(
        connection, attachment_id=11, payload=b"metadata is required"
    )
    connection.execute(
        "UPDATE attachments SET byte_size = NULL WHERE id = 11"
    )
    connection.commit()
    connection.close()
    (originals / storage_name).write_bytes(b"metadata is required")

    missing_size = verify_tool.verify_restored_snapshot(database, uploads)
    assert missing_size["status"] == "failed"
    assert any("no recorded byte_size" in error for error in missing_size["errors"])

    connection = sqlite3.connect(database)
    connection.execute(
        "UPDATE attachments SET byte_size = ?, sha256 = NULL WHERE id = 11",
        (len(b"metadata is required"),),
    )
    connection.commit()
    connection.close()
    missing_sha = verify_tool.verify_restored_snapshot(database, uploads)
    assert missing_sha["status"] == "failed"
    assert any("invalid sha256" in error for error in missing_sha["errors"])


def test_verifier_fails_foreign_keys_and_path_traversal(tmp_path: Path) -> None:
    database = tmp_path / "studio.sqlite3"
    uploads = tmp_path / "uploads"
    (uploads / "originals").mkdir(parents=True)
    connection = _database(database)
    _insert_uploaded(
        connection,
        attachment_id=20,
        payload=b"unsafe",
        workspace_id=999,
        relative_path="../outside.jpg",
    )
    connection.commit()
    connection.close()

    result = verify_tool.verify_restored_snapshot(database, uploads)

    assert result["status"] == "failed"
    assert result["foreign_key_check"]["status"] == "failed"
    assert result["foreign_key_check"]["violations"]
    assert any("unsafe or inconsistent" in error for error in result["errors"])


def test_verifier_cli_exit_code_matches_result(tmp_path: Path) -> None:
    database = tmp_path / "studio.sqlite3"
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    connection = _database(database)
    _insert_uploaded(connection, attachment_id=30, payload=b"missing")
    connection.commit()
    connection.close()

    completed = subprocess.run(
        [
            sys.executable,
            str(VERIFY_PATH),
            "--database",
            str(database),
            "--uploads",
            str(uploads),
        ],
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    result = json.loads(completed.stdout)
    assert completed.returncode == 1
    assert result["status"] == "failed"

    originals = uploads / "originals"
    originals.mkdir()
    (originals / "30.jpg").write_bytes(b"missing")
    completed = subprocess.run(
        [
            sys.executable,
            str(VERIFY_PATH),
            "--database",
            str(database),
            "--uploads",
            str(uploads),
        ],
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    result = json.loads(completed.stdout)
    assert completed.returncode == 0
    assert result["status"] == "success"


def _smoke_environment(tmp_path: Path) -> dict[str, str]:
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("STUDIO_")
    }
    environment.update(
        {
            "STUDIO_CONFIG": str(ROOT / "config" / "config.example.toml"),
            "STUDIO_MODE": "local",
            "STUDIO_DATA_DIR": str(tmp_path / "data"),
            "STUDIO_UPLOADS_DIR": str(tmp_path / "uploads"),
            "STUDIO_BACKUPS_DIR": str(tmp_path / "backups"),
            "STUDIO_LOGS_DIR": str(tmp_path / "logs"),
        }
    )
    return environment


def test_application_smoke_boots_real_server_and_probes_health(
    tmp_path: Path,
) -> None:
    completed = subprocess.run(
        [sys.executable, str(SMOKE_PATH)],
        cwd=ROOT,
        env=_smoke_environment(tmp_path),
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=40,
    )

    result = json.loads(completed.stdout)
    assert completed.returncode == 0, result
    assert result["status"] == "success"
    assert result["server_command"] == ["studio", "serve"]
    assert result["health"]["status"] == "ok"
    assert result["health"]["version"]


def test_application_smoke_returns_nonzero_when_server_cannot_start(
    tmp_path: Path,
) -> None:
    data_path = tmp_path / "data-is-a-file"
    data_path.write_text("not a runtime directory", encoding="utf-8")
    environment = _smoke_environment(tmp_path)
    environment["STUDIO_DATA_DIR"] = str(data_path)

    completed = subprocess.run(
        [sys.executable, str(SMOKE_PATH)],
        cwd=ROOT,
        env=environment,
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=40,
    )

    result = json.loads(completed.stdout)
    assert completed.returncode == 1
    assert result["status"] == "failed"
    assert "exited before health check" in result["error"]
    assert '"status": "failed"' in result["child_output"]


def test_restore_drill_never_targets_production_volumes() -> None:
    script = DRILL_PATH.read_text(encoding="utf-8")
    installer = INSTALL_PATH.read_text(encoding="utf-8")

    assert 'restic restore "$selected_snapshot" --target "$restore_tree"' in script
    assert '--volume "$runtime_data:/var/lib/studio/data"' in script
    assert '--volume "$restored_uploads:/drill/uploads:ro"' in script
    assert "--network none" in script
    assert "--read-only" in script
    assert "--cap-drop ALL" in script
    assert '"$STUDIO_APP_IMAGE" id -u' in script
    assert 'chown -R "$image_uid:$image_gid"' in script
    assert "--user 0:0" not in script
    assert "python /drill/smoke.py" in script
    assert "safe_cleanup" in script
    assert "evidence retained" in script
    assert "STUDIO_DATA_VOLUME" not in script
    assert "STUDIO_UPLOADS_VOLUME" not in script
    assert "docker compose" not in script
    assert "docker volume" not in script
    assert '"$src/restore-drill-linux.sh"' in installer
    assert '"$src/restore-drill-verify.py"' in installer
    assert '"$src/restore-drill-smoke.py"' in installer
