from __future__ import annotations

import io
from datetime import UTC, datetime
from urllib.parse import quote, unquote

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from studio.storyboard_export import (
    COLUMN_SPEC,
    SHOT_STATUS_ZH,
    build_storyboard_xlsx,
)
from studio.db import Database
from studio.web import create_app


XLSX_MEDIA_TYPE = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
)


def _client(settings) -> TestClient:
    return TestClient(create_app(settings), base_url="https://testserver")


def _remote_client(remote_settings) -> tuple[TestClient, dict[str, str]]:
    client = TestClient(
        create_app(remote_settings), base_url="https://testserver"
    )
    csrf = client.get("/api/auth/login-csrf").json()["csrf"]
    login = client.post(
        "/api/auth/login",
        json={
            "password": "correct horse battery staple",
            "csrf": csrf,
        },
    )
    assert login.status_code == 200, login.json()
    csrf_header = {"X-CSRF-Token": login.json()["csrf_token"]}
    return client, csrf_header


def _create_project(client, name="母项目", category="personal") -> dict:
    response = client.post(
        "/api/projects", json={"name": name, "category": category}
    )
    assert response.status_code == 201, response.json()
    return response.json()


def _create_sub(client, project_id, name="子项目", sub_type="video") -> dict:
    response = client.post(
        f"/api/projects/{project_id}/subs",
        json={"name": name, "sub_type": sub_type},
    )
    assert response.status_code == 201, response.json()
    return response.json()


def _create_shot(client, sub_id, **body) -> dict:
    payload = {"description": "推镜到窗边"}
    payload.update(body)
    response = client.post(
        f"/api/sub-projects/{sub_id}/shots", json=payload
    )
    assert response.status_code == 201, response.json()
    return response.json()


def _headers(sheet) -> list[str]:
    return [cell.value for cell in sheet[1]]


def _row_values(sheet, row_index: int) -> list:
    return [cell.value for cell in sheet[row_index]]


def _load(payload: bytes):
    return load_workbook(io.BytesIO(payload)).active


# ---------------------------------------------------------------------------
# Column spec is locked (spec §5)
# ---------------------------------------------------------------------------


def test_column_spec_headers_and_keys_are_locked() -> None:
    # This is the snapshot the spec calls for: any reorder, rename, or
    # addition trips this test on purpose. Edit both lists together, then
    # update the frontend labels + tests in the same commit.
    assert [column["key"] for column in COLUMN_SPEC] == [
        "index",
        "description",
        "shot_size",
        "camera_position",
        "movement",
        "equipment",
        "location",
        "props",
        "sound",
        "shot_status",
        "field_note",
        "image_count",
    ]
    assert [column["header"] for column in COLUMN_SPEC] == [
        "序号",
        "画面描述",
        "景别",
        "机位",
        "运动",
        "设备",
        "地点",
        "道具",
        "声音",
        "状态",
        "现场备注",
        "参考图数",
    ]


def test_shot_status_zh_covers_every_enum_value() -> None:
    # Every DDL CHECK value must translate. A silent gap would fall back to
    # a KeyError at export time.
    assert SHOT_STATUS_ZH == {
        "pending": "未拍",
        "done": "完成",
        "retake": "需补拍",
        "failed": "失败",
        "cancelled": "取消",
    }


# ---------------------------------------------------------------------------
# Reopen structure verification (spec §5)
# ---------------------------------------------------------------------------


def test_generated_xlsx_reopens_with_headers_freeze_and_data(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    _create_shot(
        client,
        sub["id"],
        description="女主推门",
        shot_size="中景",
        camera_position="过肩",
        movement="手持跟",
        equipment="FX3",
        location="东湖老屋",
        props="旧门把手",
        sound="现场同期",
        shot_status="done",
        field_note="第三条最好",
    )
    _create_shot(client, sub["id"], description="窗外远景", shot_status="retake")

    database = Database(settings.paths.database_path)
    payload, filename = build_storyboard_xlsx(database, sub["id"])
    sheet = _load(payload)

    # Header row is exactly the column spec, in order.
    assert _headers(sheet) == [column["header"] for column in COLUMN_SPEC]

    # Two data rows, indexed 1 and 2.
    row_one = _row_values(sheet, 2)
    assert row_one[0] == 1
    # index is 1-based; description column comes second per spec.
    assert row_one[1] == "女主推门"
    assert row_one[2] == "中景"
    assert row_one[3] == "过肩"
    assert row_one[4] == "手持跟"
    assert row_one[5] == "FX3"
    assert row_one[6] == "东湖老屋"
    assert row_one[7] == "旧门把手"
    assert row_one[8] == "现场同期"
    # Status writes out the Chinese, not the raw enum.
    assert row_one[9] == "完成"
    assert row_one[10] == "第三条最好"
    # image_count is 0 for a fresh shot with no reference images uploaded.
    assert row_one[11] == 0

    row_two = _row_values(sheet, 3)
    assert row_two[0] == 2
    assert row_two[1] == "窗外远景"
    # NULL fields render as blank cells (openpyxl reads back as None); an
    # empty cell prints as empty either way.
    for column_index in (2, 3, 4, 5, 6, 7, 8, 10):
        assert row_two[column_index] is None, column_index
    assert row_two[9] == "需补拍"

    # Header row is frozen, auto filter covers the full range.
    assert sheet.freeze_panes == "A2"
    # Column L is the 12th (index_count) — auto filter must span every column
    # and at least the header + one row (spec §3).
    assert sheet.auto_filter.ref == "A1:L3"

    # Filename is the spec's ``分镜表-<子项目名>-<YYYYMMDD>.xlsx``. Rebuild
    # the date without freezing UTC.
    today = datetime.now(UTC).strftime("%Y%m%d")
    assert filename == f"分镜表-{sub['name']}-{today}.xlsx"


def test_empty_storyboard_returns_header_only_sheet(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])

    database = Database(settings.paths.database_path)
    payload, filename = build_storyboard_xlsx(database, sub["id"])
    sheet = _load(payload)

    assert _headers(sheet) == [column["header"] for column in COLUMN_SPEC]
    # No data rows past the header — sheet.max_row still reports 1 for the
    # header alone.
    assert sheet.max_row == 1
    assert sheet.freeze_panes == "A2"
    # Auto filter widens to A1:L2 even without data (spec §3 empty shot list
    # still returns a valid file); WPS renders no dropdown otherwise.
    assert sheet.auto_filter.ref == "A1:L2"
    assert filename.startswith(f"分镜表-{sub['name']}-")


# ---------------------------------------------------------------------------
# Hellish samples: long text, NULLs, special characters, large volume
# ---------------------------------------------------------------------------


def test_extreme_content_survives_round_trip(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    long_description = "描述" * 3000  # 6000 chars, well past the ≥5000 target
    weird = (
        "第一行\n第二行\t换行\"引号'嵌套\n"
        "emoji 🎬🚁 半角/全角 －—— "
        "HTTPS://example.com/path?q=v&b=2 "
        "中英 mixed 内容 & symbols <>&"
    )
    _create_shot(
        client,
        sub["id"],
        description=long_description,
        field_note=weird,
    )
    _create_shot(client, sub["id"], description="全空可选字段")

    database = Database(settings.paths.database_path)
    payload, filename = build_storyboard_xlsx(database, sub["id"])
    assert filename  # smoke: no raise
    sheet = _load(payload)

    row_one = _row_values(sheet, 2)
    assert row_one[1] == long_description
    assert row_one[10] == weird
    # NULL optional fields still render as empty strings, not None or "None"
    row_two = _row_values(sheet, 3)
    assert row_two[1] == "全空可选字段"
    for column_index in (2, 3, 4, 5, 6, 7, 8, 10):
        assert row_two[column_index] is None, column_index


def test_two_hundred_shots_export_in_order(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    total = 200
    for i in range(total):
        _create_shot(
            client, sub["id"], description=f"镜头 {i:03d}"
        )

    database = Database(settings.paths.database_path)
    payload, _filename = build_storyboard_xlsx(database, sub["id"])
    sheet = _load(payload)

    assert sheet.max_row == total + 1  # +1 header
    # Index column is 1..N and the description matches insertion order.
    for offset in range(total):
        row = _row_values(sheet, offset + 2)
        assert row[0] == offset + 1
        assert row[1] == f"镜头 {offset:03d}"

    # Auto filter still covers everything.
    assert sheet.auto_filter.ref == f"A1:L{total + 1}"


# ---------------------------------------------------------------------------
# Route protocol: auth, 404, filename encoding
# ---------------------------------------------------------------------------


def test_export_route_returns_xlsx_with_encoded_filename(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"], name="第一支重启：镜头集")
    _create_shot(client, sub["id"], description="片头空镜")

    response = client.get(
        f"/api/sub-projects/{sub['id']}/storyboard/export.xlsx"
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == XLSX_MEDIA_TYPE
    disposition = response.headers["content-disposition"]
    assert disposition.startswith("attachment; filename*=UTF-8''")
    encoded = disposition.removeprefix("attachment; filename*=UTF-8''")
    filename = unquote(encoded)
    assert filename.startswith("分镜表-第一支重启：镜头集-")
    assert filename.endswith(".xlsx")
    # The header carries only what quote(safe="") produced — no plain
    # non-ASCII bytes, no unescaped semicolons or quotes.
    assert quote(filename, safe="") == encoded

    sheet = _load(response.content)
    assert _headers(sheet) == [column["header"] for column in COLUMN_SPEC]
    assert sheet.cell(row=2, column=2).value == "片头空镜"


def test_export_route_missing_sub_returns_404(settings) -> None:
    client = _client(settings)
    response = client.get(
        "/api/sub-projects/9999/storyboard/export.xlsx"
    )
    assert response.status_code == 404


def test_export_route_soft_deleted_sub_returns_404(settings) -> None:
    from studio.timefmt import utc_now_iso

    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    _create_shot(client, sub["id"], description="片头空镜")

    database = Database(settings.paths.database_path)
    with database.transaction() as connection:
        connection.execute(
            "UPDATE sub_projects SET deleted_at = ? WHERE id = ?",
            (utc_now_iso(), sub["id"]),
        )

    response = client.get(
        f"/api/sub-projects/{sub['id']}/storyboard/export.xlsx"
    )
    assert response.status_code == 404


def test_export_route_401_without_session(remote_settings) -> None:
    client = TestClient(
        create_app(remote_settings), base_url="https://testserver"
    )
    response = client.get(
        "/api/sub-projects/1/storyboard/export.xlsx"
    )
    assert response.status_code == 401


def test_export_route_works_with_session_cookie(remote_settings) -> None:
    client, csrf = _remote_client(remote_settings)
    # Session mutations still need the CSRF header; the export GET below is
    # the read-only path this test is here to check.
    project = client.post(
        "/api/projects",
        json={"name": "远端母项目", "category": "personal"},
        headers=csrf,
    ).json()
    sub = client.post(
        f"/api/projects/{project['id']}/subs",
        json={"name": "远端子项目", "sub_type": "video"},
        headers=csrf,
    ).json()
    client.post(
        f"/api/sub-projects/{sub['id']}/shots",
        json={"description": "片头空镜"},
        headers=csrf,
    )
    response = client.get(
        f"/api/sub-projects/{sub['id']}/storyboard/export.xlsx"
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == XLSX_MEDIA_TYPE
    sheet = _load(response.content)
    assert sheet.cell(row=2, column=2).value == "片头空镜"


def test_export_route_non_video_sub_type_is_allowed(settings) -> None:
    # Spec §3: "non-video 子项目 also allowed" — the endpoint follows the
    # frontend gate rather than fencing sub_type server-side.
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"], sub_type="article")
    _create_shot(client, sub["id"], description="纯文本项目里的镜头兜底")

    response = client.get(
        f"/api/sub-projects/{sub['id']}/storyboard/export.xlsx"
    )
    assert response.status_code == 200
    sheet = _load(response.content)
    assert sheet.cell(row=2, column=2).value == "纯文本项目里的镜头兜底"


def test_export_route_empty_sub_returns_headers_and_200(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])

    response = client.get(
        f"/api/sub-projects/{sub['id']}/storyboard/export.xlsx"
    )
    assert response.status_code == 200
    sheet = _load(response.content)
    assert _headers(sheet) == [column["header"] for column in COLUMN_SPEC]
    assert sheet.max_row == 1


# ---------------------------------------------------------------------------
# Fixed-clock filename check (frees the test from wall-clock races)
# ---------------------------------------------------------------------------


def test_filename_uses_utc_date_at_call_time(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"], name="镜头集")
    _create_shot(client, sub["id"], description="片头")

    database = Database(settings.paths.database_path)
    _payload, filename = build_storyboard_xlsx(
        database,
        sub["id"],
        now=datetime(2026, 8, 12, 3, 45, tzinfo=UTC),
    )
    assert filename == "分镜表-镜头集-20260812.xlsx"


# ---------------------------------------------------------------------------
# Sanity: the export never counts a soft-deleted image
# ---------------------------------------------------------------------------


def test_image_count_excludes_soft_deleted_attachments(settings) -> None:
    from PIL import Image

    def _bytes():
        buf = io.BytesIO()
        Image.new("RGB", (24, 16), (10, 10, 10)).save(buf, format="PNG")
        return buf.getvalue()

    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    shot = _create_shot(client, sub["id"], description="片头空镜")

    kept = client.post(
        "/api/attachments/upload",
        files={"file": ("keep.png", io.BytesIO(_bytes()), "image/png")},
        data={"storyboard_shot_id": str(shot["id"])},
    ).json()
    dropped = client.post(
        "/api/attachments/upload",
        files={"file": ("drop.png", io.BytesIO(_bytes()), "image/png")},
        data={"storyboard_shot_id": str(shot["id"])},
    ).json()
    remove = client.post(
        f"/api/attachments/{dropped['id']}/delete",
        json={"revision": dropped["revision"]},
    )
    assert remove.status_code == 200

    database = Database(settings.paths.database_path)
    payload, _filename = build_storyboard_xlsx(database, sub["id"])
    sheet = _load(payload)
    # image_count is the 12th column; only the surviving image is counted.
    assert sheet.cell(row=2, column=12).value == 1
    assert kept  # avoid unused warning
