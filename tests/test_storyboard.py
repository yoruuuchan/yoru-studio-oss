from __future__ import annotations

import io
import re

from fastapi.testclient import TestClient
from PIL import Image

from studio.db import Database
from studio.scheduler import run_tick
from studio.timefmt import utc_now_iso
from studio.web import create_app


UTC_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

TEXT_KEYS = {
    "shot_size",
    "camera_position",
    "movement",
    "equipment",
    "location",
    "props",
    "sound",
    "field_note",
}

DETAIL_KEYS = {
    "id",
    "sub_project_id",
    "sort_order",
    "description",
    *TEXT_KEYS,
    "shot_status",
    "image_count",
    "cover_attachment_id",
    "revision",
    "created_at",
    "updated_at",
}


def _client(settings) -> TestClient:
    return TestClient(create_app(settings), base_url="https://testserver")


def _login(client: TestClient, password: str):
    csrf = client.get("/api/auth/login-csrf").json()["csrf"]
    return client.post(
        "/api/auth/login", json={"password": password, "csrf": csrf}
    )


def _create_project(client, name="母项目", category="personal", **extra) -> dict:
    response = client.post(
        "/api/projects", json={"name": name, "category": category, **extra}
    )
    assert response.status_code == 201
    return response.json()


def _create_sub(client, project_id, name="子项目", sub_type="video", **extra) -> dict:
    response = client.post(
        f"/api/projects/{project_id}/subs",
        json={"name": name, "sub_type": sub_type, **extra},
    )
    assert response.status_code == 201
    return response.json()


def _create_shot(client, sub_id, description="推镜到窗边", **extra) -> dict:
    response = client.post(
        f"/api/sub-projects/{sub_id}/shots",
        json={"description": description, **extra},
    )
    assert response.status_code == 201, response.json()
    return response.json()


def _patch_shot(client, shot_id, **body):
    return client.patch(f"/api/shots/{shot_id}", json=body)


def _reorder(client, sub_id, **body):
    if "ordered_ids" in body and "expected_ordered_ids" not in body:
        listed = client.get(f"/api/sub-projects/{sub_id}/shots")
        body["expected_ordered_ids"] = (
            [item["id"] for item in listed.json()["items"]]
            if listed.status_code == 200
            else body["ordered_ids"]
        )
    return client.post(f"/api/sub-projects/{sub_id}/shots/reorder", json=body)


def _shot_logs(settings, shot_id: int) -> list[tuple[str, str | None]]:
    database = Database(settings.paths.database_path)
    with database.connect() as connection:
        rows = connection.execute(
            """
            SELECT action, detail FROM activity_log
            WHERE storyboard_shot_id = ? ORDER BY id ASC
            """,
            (shot_id,),
        ).fetchall()
    return [(row["action"], row["detail"]) for row in rows]


def _sub_logs(settings, sub_id: int) -> list[tuple[str, str | None]]:
    database = Database(settings.paths.database_path)
    with database.connect() as connection:
        rows = connection.execute(
            """
            SELECT action, detail FROM activity_log
            WHERE sub_project_id = ? ORDER BY id ASC
            """,
            (sub_id,),
        ).fetchall()
    return [(row["action"], row["detail"]) for row in rows]


def _log_count(settings) -> int:
    database = Database(settings.paths.database_path)
    with database.connect() as connection:
        row = connection.execute(
            "SELECT COUNT(*) AS n FROM activity_log"
        ).fetchone()
    return int(row["n"])


def _shot_row_count(settings, sub_id: int) -> int:
    database = Database(settings.paths.database_path)
    with database.connect() as connection:
        row = connection.execute(
            """
            SELECT COUNT(*) AS n FROM storyboard_shots
            WHERE sub_project_id = ?
            """,
            (sub_id,),
        ).fetchone()
    return int(row["n"])


def _soft_delete_sub(settings, sub_id: int) -> None:
    # Sub-projects have no delete endpoint yet, so the soft-delete state is
    # written straight to the column the visibility rule reads.
    database = Database(settings.paths.database_path)
    with database.transaction() as connection:
        connection.execute(
            "UPDATE sub_projects SET deleted_at = ? WHERE id = ?",
            (utc_now_iso(), sub_id),
        )


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------


def test_create_shot_with_only_description(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    detail = _create_shot(client, sub["id"], description="  推镜到窗边  ")
    assert set(detail) == DETAIL_KEYS
    assert detail["description"] == "推镜到窗边"  # stripped
    assert detail["sub_project_id"] == sub["id"]
    assert detail["shot_status"] == "pending"
    for field in TEXT_KEYS:
        assert detail[field] is None, field
    assert detail["revision"] == 1
    assert detail["sort_order"] == 0
    assert client.get(f"/api/shots/{detail['id']}").json() == detail


def test_create_shot_with_every_field(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    detail = _create_shot(
        client,
        sub["id"],
        description=" 女主推门 ",
        shot_size=" 中景 ",
        camera_position=" 过肩 ",
        movement=" 手持跟 ",
        equipment=" FX3 + 稳定器 ",
        location=" 东湖老屋 ",
        props=" 旧门把手 ",
        sound=" 现场同期 ",
        shot_status="done",
        field_note=" 第三条最好 ",
    )
    assert detail["description"] == "女主推门"
    assert detail["shot_size"] == "中景"
    assert detail["camera_position"] == "过肩"
    assert detail["movement"] == "手持跟"
    assert detail["equipment"] == "FX3 + 稳定器"
    assert detail["location"] == "东湖老屋"
    assert detail["props"] == "旧门把手"
    assert detail["sound"] == "现场同期"
    assert detail["shot_status"] == "done"
    assert detail["field_note"] == "第三条最好"


def test_description_is_required_on_create_and_patch(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    url = f"/api/sub-projects/{sub['id']}/shots"
    assert client.post(url, json={}).status_code == 400
    assert client.post(url, json={"description": "   "}).status_code == 400
    bad = client.post(url, json={"description": ""})
    assert bad.status_code == 400
    assert bad.json()["detail"] == "description is required"

    shot = _create_shot(client, sub["id"])
    for value in ("", "  "):
        assert (
            _patch_shot(
                client, shot["id"], revision=1, description=value
            ).status_code
            == 400
        ), value


def test_invalid_shot_status_on_create_and_patch(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    bad = client.post(
        f"/api/sub-projects/{sub['id']}/shots",
        json={"description": "空镜", "shot_status": "未拍"},
    )
    assert bad.status_code == 400
    assert bad.json()["detail"] == "invalid shot_status"
    assert (
        client.post(
            f"/api/sub-projects/{sub['id']}/shots",
            json={"description": "空镜", "shot_status": ""},
        ).status_code
        == 400
    )
    for value in ("pending", "done", "retake", "failed", "cancelled"):
        assert _create_shot(client, sub["id"], shot_status=value)[
            "shot_status"
        ] == value

    shot = _create_shot(client, sub["id"])
    bad_patch = _patch_shot(client, shot["id"], revision=1, shot_status="x")
    assert bad_patch.status_code == 400
    # no state machine: any mark may follow any other, in any direction
    assert (
        _patch_shot(client, shot["id"], revision=1, shot_status="done").json()[
            "shot_status"
        ]
        == "done"
    )
    assert (
        _patch_shot(
            client, shot["id"], revision=2, shot_status="pending"
        ).json()["shot_status"]
        == "pending"
    )


def test_sort_order_climbs_and_client_value_is_ignored(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    first = _create_shot(client, sub["id"], description="镜头一")
    second = _create_shot(client, sub["id"], description="镜头二")
    third = _create_shot(client, sub["id"], description="镜头三", sort_order=99)
    orders = [shot["sort_order"] for shot in (first, second, third)]
    assert orders == [0, 1, 2]
    # a client-supplied sort_order is not even echoed back as a stored value
    assert third["sort_order"] == 2

    # a second sub-project starts its own numbering
    other = _create_sub(client, project["id"], name="另一个子项目")
    assert _create_shot(client, other["id"])["sort_order"] == 0


def test_missing_owner_returns_404(settings) -> None:
    client = _client(settings)
    assert client.get("/api/sub-projects/9999/shots").status_code == 404
    assert (
        client.post(
            "/api/sub-projects/9999/shots", json={"description": "x"}
        ).status_code
        == 404
    )
    assert client.get("/api/shots/9999").status_code == 404
    assert (
        _patch_shot(client, 9999, revision=1, description="x").status_code
        == 404
    )
    assert client.post("/api/shots/9999/copy").status_code == 404
    assert (
        client.post("/api/shots/9999/delete", json={"revision": 1}).status_code
        == 404
    )


# ---------------------------------------------------------------------------
# List + reorder
# ---------------------------------------------------------------------------


def test_list_is_sort_order_ordered_before_and_after_reorder(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    other = _create_sub(client, project["id"], name="另一个子项目")
    first = _create_shot(client, sub["id"], description="镜头一")
    second = _create_shot(client, sub["id"], description="镜头二")
    third = _create_shot(client, sub["id"], description="镜头三")
    _create_shot(client, other["id"], description="别的子项目的镜头")

    listed = client.get(f"/api/sub-projects/{sub['id']}/shots").json()["items"]
    assert [item["id"] for item in listed] == [
        first["id"],
        second["id"],
        third["id"],
    ]
    assert set(listed[0]) == DETAIL_KEYS

    reordered = _reorder(
        client,
        sub["id"],
        ordered_ids=[third["id"], first["id"], second["id"]],
    )
    assert reordered.status_code == 200
    assert reordered.json() == {"ok": True}
    listed = client.get(f"/api/sub-projects/{sub['id']}/shots").json()["items"]
    assert [item["id"] for item in listed] == [
        third["id"],
        first["id"],
        second["id"],
    ]
    assert [item["sort_order"] for item in listed] == [0, 1, 2]
    # the other sub-project's storyboard is untouched
    others = client.get(f"/api/sub-projects/{other['id']}/shots").json()
    assert len(others["items"]) == 1


def test_reorder_rejects_anything_but_an_exact_permutation(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    other = _create_sub(client, project["id"], name="另一个子项目")
    first = _create_shot(client, sub["id"], description="镜头一")
    second = _create_shot(client, sub["id"], description="镜头二")
    foreign = _create_shot(client, other["id"], description="别人的镜头")

    for ordered_ids in (
        [first["id"]],  # wrong length
        [first["id"], first["id"]],  # duplicate
        [first["id"], 9999],  # unknown id
        [first["id"], foreign["id"]],  # id from another sub-project
    ):
        response = _reorder(client, sub["id"], ordered_ids=ordered_ids)
        assert response.status_code == 400, ordered_ids
        assert (
            response.json()["detail"]
            == "ordered_ids must match the shot ids exactly"
        )

    missing = _reorder(client, sub["id"])
    assert missing.status_code == 400
    assert missing.json()["detail"] == "ordered_ids is required"
    assert (
        _reorder(client, 9999, ordered_ids=[first["id"]]).status_code == 404
    )
    # nothing moved
    listed = client.get(f"/api/sub-projects/{sub['id']}/shots").json()["items"]
    assert [item["id"] for item in listed] == [first["id"], second["id"]]


# ---------------------------------------------------------------------------
# PATCH: CAS + field rules
# ---------------------------------------------------------------------------


def test_patch_shot_cas_and_404(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    shot = _create_shot(client, sub["id"])

    patched = _patch_shot(
        client, shot["id"], revision=1, movement="推轨", shot_status="retake"
    )
    assert patched.status_code == 200
    body = patched.json()
    assert body["movement"] == "推轨"
    assert body["shot_status"] == "retake"
    assert body["revision"] == 2

    stale = _patch_shot(client, shot["id"], revision=1, movement="过期")
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "revision_conflict"
    assert stale.json()["detail"]["current"]["revision"] == 2
    # 404 wins over 409: a missing shot never reaches the CAS check
    missing = _patch_shot(client, 9999, revision=99, movement="x")
    assert missing.status_code == 404
    assert [action for action, _ in _shot_logs(settings, shot["id"])] == [
        "shot_created",
        "shot_updated",
    ]


def test_patch_absent_keys_untouched_and_empty_strings_clear(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    shot = _create_shot(
        client,
        sub["id"],
        description="女主推门",
        shot_size="中景",
        location="东湖老屋",
        field_note="第三条最好",
        shot_status="done",
    )
    untouched = _patch_shot(client, shot["id"], revision=1, movement="手持跟")
    body = untouched.json()
    assert body["movement"] == "手持跟"
    assert body["shot_size"] == "中景"
    assert body["location"] == "东湖老屋"
    assert body["field_note"] == "第三条最好"
    assert body["shot_status"] == "done"

    cleared = _patch_shot(
        client, shot["id"], revision=2, shot_size="", field_note="  "
    ).json()
    assert cleared["shot_size"] is None
    assert cleared["field_note"] is None
    assert cleared["location"] == "东湖老屋"
    assert cleared["description"] == "女主推门"
    assert cleared["revision"] == 3

    # sort_order is not patchable: it is not part of the request contract
    renamed = _patch_shot(
        client, shot["id"], revision=3, description=" 女主推门（改） ", sort_order=7
    ).json()
    assert renamed["description"] == "女主推门（改）"
    assert renamed["sort_order"] == 0


# ---------------------------------------------------------------------------
# Copy
# ---------------------------------------------------------------------------


def test_copy_shot_appends_and_resets_status_and_field_note(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    source = _create_shot(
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
    _create_shot(client, sub["id"], description="占位镜头")

    response = client.post(f"/api/shots/{source['id']}/copy")
    assert response.status_code == 201
    copy = response.json()
    assert set(copy) == DETAIL_KEYS
    assert copy["id"] != source["id"]
    assert copy["sub_project_id"] == sub["id"]
    assert copy["sort_order"] == 2  # appended at the end
    assert copy["revision"] == 1
    assert copy["description"] == "女主推门"
    assert copy["shot_size"] == "中景"
    assert copy["camera_position"] == "过肩"
    assert copy["movement"] == "手持跟"
    assert copy["equipment"] == "FX3"
    assert copy["location"] == "东湖老屋"
    assert copy["props"] == "旧门把手"
    assert copy["sound"] == "现场同期"
    # a copy is work not yet done, and the field note belongs to the原 take
    assert copy["shot_status"] == "pending"
    assert copy["field_note"] is None
    # the source is untouched
    assert client.get(f"/api/shots/{source['id']}").json() == source
    assert _shot_logs(settings, copy["id"]) == [
        ("shot_created", f"from #{source['id']}")
    ]


# ---------------------------------------------------------------------------
# Delete (hard)
# ---------------------------------------------------------------------------


def test_delete_shot_is_hard_and_logs_on_the_sub_project(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    long_description = "女" * 60
    shot = _create_shot(client, sub["id"], description=long_description)
    before = _sub_logs(settings, sub["id"])

    stale = client.post(
        f"/api/shots/{shot['id']}/delete", json={"revision": 99}
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "revision_conflict"
    assert stale.json()["detail"]["current"]["revision"] == 1
    # the rolled-back attempt left no orphan log row on the sub-project
    assert _sub_logs(settings, sub["id"]) == before
    assert _shot_row_count(settings, sub["id"]) == 1

    deleted = client.post(
        f"/api/shots/{shot['id']}/delete", json={"revision": 1}
    )
    assert deleted.status_code == 200
    assert deleted.json() == {"ok": True}
    assert client.get(f"/api/shots/{shot['id']}").status_code == 404
    assert (
        client.post(
            f"/api/shots/{shot['id']}/delete", json={"revision": 1}
        ).status_code
        == 404
    )
    assert client.get(f"/api/sub-projects/{sub['id']}/shots").json() == {
        "items": []
    }
    assert _shot_row_count(settings, sub["id"]) == 0
    assert _sub_logs(settings, sub["id"]) == [
        *before,
        ("shot_deleted", "女" * 40),
    ]
    # the shot's own log rows cascaded away with it
    assert _shot_logs(settings, shot["id"]) == []


# ---------------------------------------------------------------------------
# Delete: the shot's reference images go with it (6.4b)
# ---------------------------------------------------------------------------


def _image_bytes(size=(32, 24), color=(200, 30, 30)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


def _upload_to_shot(client, shot_id, filename="ref.png", size=(32, 24)):
    response = client.post(
        "/api/attachments/upload",
        files={
            "file": (
                filename,
                io.BytesIO(_image_bytes(size=size)),
                "application/octet-stream",
            )
        },
        data={"storyboard_shot_id": str(shot_id)},
    )
    assert response.status_code == 201, response.json()
    return response.json()


def _attachment_row(settings, attachment_id: int):
    database = Database(settings.paths.database_path)
    with database.connect() as connection:
        return connection.execute(
            "SELECT * FROM attachments WHERE id = ?", (attachment_id,)
        ).fetchone()


def _original_file(settings, attachment_id: int):
    row = _attachment_row(settings, attachment_id)
    return settings.paths.uploads_originals_dir / row["storage_name"]


def test_delete_shot_removes_its_reference_images(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    shot = _create_shot(client, sub["id"])
    first = _upload_to_shot(client, shot["id"], "a.png")
    second = _upload_to_shot(client, shot["id"], "b.png")
    files = [
        _original_file(settings, image["id"]) for image in (first, second)
    ]
    for path in files:
        assert path.is_file()

    deleted = client.post(
        f"/api/shots/{shot['id']}/delete", json={"revision": 1}
    )
    assert deleted.status_code == 200, deleted.json()
    assert client.get(f"/api/shots/{shot['id']}").status_code == 404
    assert _shot_row_count(settings, sub["id"]) == 0
    # Rows and files both, for real: a shot delete has no recycle bin.
    assert _attachment_row(settings, first["id"]) is None
    assert _attachment_row(settings, second["id"]) is None
    for path in files:
        assert not path.exists()


def test_delete_shot_removes_already_recycled_images(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    shot = _create_shot(client, sub["id"])
    image = _upload_to_shot(client, shot["id"], "a.png", size=(960, 480))
    run_tick(settings)  # generates the thumbnail
    storage_name = _attachment_row(settings, image["id"])["storage_name"]
    assert (
        settings.paths.uploads_thumbs_dir / f"{image['id']}.jpg"
    ).is_file()

    # A soft-deleted image still holds the foreign key, and its files have
    # already moved into the recycle dir.
    assert (
        client.post(
            f"/api/attachments/{image['id']}/delete",
            json={"revision": image["revision"]},
        ).status_code
        == 200
    )
    recycled_original = (
        settings.paths.uploads_recycle_dir / f"{image['id']}_{storage_name}"
    )
    recycled_thumb = (
        settings.paths.uploads_recycle_dir / f"{image['id']}_thumb.jpg"
    )
    assert recycled_original.is_file()
    assert recycled_thumb.is_file()

    deleted = client.post(
        f"/api/shots/{shot['id']}/delete", json={"revision": 1}
    )
    assert deleted.status_code == 200, deleted.json()
    assert _attachment_row(settings, image["id"]) is None
    assert not recycled_original.exists()
    assert not recycled_thumb.exists()


def test_stale_revision_delete_leaves_images_untouched(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    shot = _create_shot(client, sub["id"])
    image = _upload_to_shot(client, shot["id"], "a.png")
    original = _original_file(settings, image["id"])

    stale = client.post(
        f"/api/shots/{shot['id']}/delete", json={"revision": 99}
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "revision_conflict"
    assert stale.json()["detail"]["current"]["revision"] == 1
    # The rollback has to reach the files too, not just the rows.
    assert client.get(f"/api/shots/{shot['id']}").status_code == 200
    assert _attachment_row(settings, image["id"]) is not None
    assert original.is_file()
    served = client.get(f"/api/attachments/{image['id']}/file")
    assert served.status_code == 200


def test_delete_shot_without_images_touches_nothing(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    shot = _create_shot(client, sub["id"])
    keeper = _create_shot(client, sub["id"], description="别的镜头")
    image = _upload_to_shot(client, keeper["id"], "a.png")
    original = _original_file(settings, image["id"])

    deleted = client.post(
        f"/api/shots/{shot['id']}/delete", json={"revision": 1}
    )
    assert deleted.status_code == 200
    assert deleted.json() == {"ok": True}
    # The neighbouring shot's image is none of this delete's business.
    assert _attachment_row(settings, image["id"]) is not None
    assert original.is_file()


def test_shot_deleted_log_detail_carries_the_image_count(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    with_images = _create_shot(client, sub["id"], description="女主推门")
    _upload_to_shot(client, with_images["id"], "a.png")
    _upload_to_shot(client, with_images["id"], "b.png")
    bare = _create_shot(client, sub["id"], description="空镜")
    before = _sub_logs(settings, sub["id"])

    client.post(
        f"/api/shots/{with_images['id']}/delete", json={"revision": 1}
    )
    client.post(f"/api/shots/{bare['id']}/delete", json={"revision": 1})
    # The description prefix survives; the count is appended to it.
    assert _sub_logs(settings, sub["id"]) == [
        *before,
        ("shot_deleted", "女主推门 (+2 images)"),
        ("shot_deleted", "空镜"),
    ]


# ---------------------------------------------------------------------------
# Card-view cover fields (image_count / cover_attachment_id)
# ---------------------------------------------------------------------------


def test_shot_without_images_has_no_count_and_no_cover(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    shot = _create_shot(client, sub["id"])
    # Every serialization carries them, so the frontend never has to guess
    # which response is which.
    for body in (
        shot,
        client.get(f"/api/shots/{shot['id']}").json(),
        client.get(f"/api/sub-projects/{sub['id']}/shots").json()["items"][0],
        _patch_shot(client, shot["id"], revision=1, movement="推轨").json(),
    ):
        assert body["image_count"] == 0
        assert body["cover_attachment_id"] is None


def test_cover_is_first_image_by_sort_order_then_id(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    shot = _create_shot(client, sub["id"])
    first = _upload_to_shot(client, shot["id"], "a.png")
    second = _upload_to_shot(client, shot["id"], "b.png")

    detail = client.get(f"/api/shots/{shot['id']}").json()
    assert detail["image_count"] == 2
    # Fresh uploads all tie at sort_order 0, so the lower id wins.
    assert detail["cover_attachment_id"] == first["id"]

    reordered = client.post(
        "/api/attachments/reorder",
        json={
            "storyboard_shot_id": shot["id"],
            "ordered_ids": [second["id"], first["id"]],
            "expected_ordered_ids": [first["id"], second["id"]],
        },
    )
    assert reordered.status_code == 200, reordered.json()
    listed = client.get(f"/api/sub-projects/{sub['id']}/shots").json()["items"]
    assert listed[0]["image_count"] == 2
    # sort_order decides before the id tie-break does.
    assert listed[0]["cover_attachment_id"] == second["id"]


def test_soft_deleting_the_cover_moves_it_along(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    shot = _create_shot(client, sub["id"])
    cover = _upload_to_shot(client, shot["id"], "a.png")
    other = _upload_to_shot(client, shot["id"], "b.png")
    assert (
        client.get(f"/api/shots/{shot['id']}").json()["cover_attachment_id"]
        == cover["id"]
    )

    client.post(
        f"/api/attachments/{cover['id']}/delete",
        json={"revision": cover["revision"]},
    )
    detail = client.get(f"/api/shots/{shot['id']}").json()
    assert detail["image_count"] == 1
    assert detail["cover_attachment_id"] == other["id"]

    client.post(
        f"/api/attachments/{other['id']}/delete",
        json={"revision": other["revision"]},
    )
    emptied = client.get(f"/api/shots/{shot['id']}").json()
    assert emptied["image_count"] == 0
    assert emptied["cover_attachment_id"] is None


def test_copy_shot_does_not_copy_its_images(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    shot = _create_shot(client, sub["id"])
    _upload_to_shot(client, shot["id"], "a.png")
    _upload_to_shot(client, shot["id"], "b.png")

    copy = client.post(f"/api/shots/{shot['id']}/copy").json()
    assert copy["image_count"] == 0
    assert copy["cover_attachment_id"] is None
    assert (
        client.get(
            f"/api/attachments?storyboard_shot_id={copy['id']}"
        ).json()["items"]
        == []
    )
    # The source keeps its own.
    assert client.get(f"/api/shots/{shot['id']}").json()["image_count"] == 2


# ---------------------------------------------------------------------------
# Activity log placement
# ---------------------------------------------------------------------------


def test_create_and_update_log_on_the_shot_not_the_sub(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    before = _sub_logs(settings, sub["id"])
    shot = _create_shot(client, sub["id"])
    _patch_shot(client, shot["id"], revision=1, field_note="第二条 OK")

    assert _shot_logs(settings, shot["id"]) == [
        ("shot_created", None),
        ("shot_updated", None),
    ]
    assert _sub_logs(settings, sub["id"]) == before


def test_reorder_writes_no_activity_log_row(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    first = _create_shot(client, sub["id"], description="镜头一")
    second = _create_shot(client, sub["id"], description="镜头二")
    before = _log_count(settings)

    assert (
        _reorder(
            client, sub["id"], ordered_ids=[second["id"], first["id"]]
        ).status_code
        == 200
    )
    assert _log_count(settings) == before


# ---------------------------------------------------------------------------
# Visibility
# ---------------------------------------------------------------------------


def test_soft_deleted_sub_or_mother_hides_shots(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    shot = _create_shot(client, sub["id"])
    _soft_delete_sub(settings, sub["id"])
    listed = client.get(f"/api/sub-projects/{sub['id']}/shots")
    assert listed.status_code == 404
    assert client.get(f"/api/shots/{shot['id']}").status_code == 404
    assert (
        client.post(
            f"/api/sub-projects/{sub['id']}/shots", json={"description": "x"}
        ).status_code
        == 404
    )
    assert (
        _patch_shot(client, shot["id"], revision=1, movement="x").status_code
        == 404
    )
    assert client.post(f"/api/shots/{shot['id']}/copy").status_code == 404
    assert (
        client.post(
            f"/api/shots/{shot['id']}/delete", json={"revision": 1}
        ).status_code
        == 404
    )

    # the sub itself is untouched, but its mother is gone
    orphan_sub = _create_sub(client, project["id"], name="母项目被删")
    orphan_shot = _create_shot(client, orphan_sub["id"])
    client.post(f"/api/projects/{project['id']}/delete", json={"revision": 1})
    assert (
        client.get(f"/api/sub-projects/{orphan_sub['id']}/shots").status_code
        == 404
    )
    assert client.get(f"/api/shots/{orphan_shot['id']}").status_code == 404


def test_archived_sub_still_serves_its_shots(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    shot = _create_shot(client, sub["id"])
    detail = client.get(f"/api/sub-projects/{sub['id']}").json()
    archived = client.post(
        f"/api/sub-projects/{sub['id']}/lifecycle",
        json={"revision": detail["revision"], "lifecycle": "archived"},
    )
    assert archived.status_code == 200
    # lifecycle never hides a shot, only soft-delete does
    assert client.get(f"/api/shots/{shot['id']}").status_code == 200
    listed = client.get(f"/api/sub-projects/{sub['id']}/shots").json()["items"]
    assert [item["id"] for item in listed] == [shot["id"]]
    patched = _patch_shot(client, shot["id"], revision=1, shot_status="done")
    assert patched.status_code == 200


# ---------------------------------------------------------------------------
# Timestamps
# ---------------------------------------------------------------------------


def test_stored_timestamps_are_z_suffixed(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    shot = _create_shot(client, sub["id"])
    assert UTC_Z.match(shot["created_at"])
    assert UTC_Z.match(shot["updated_at"])
    patched = _patch_shot(client, shot["id"], revision=1, sound="同期").json()
    assert UTC_Z.match(patched["created_at"])
    assert UTC_Z.match(patched["updated_at"])
    copy = client.post(f"/api/shots/{shot['id']}/copy").json()
    assert UTC_Z.match(copy["created_at"])
    assert UTC_Z.match(copy["updated_at"])


# ---------------------------------------------------------------------------
# Remote mode: session + CSRF
# ---------------------------------------------------------------------------


def test_remote_shot_get_requires_session(remote_settings) -> None:
    client = _client(remote_settings)
    assert client.get("/api/shots/1").status_code == 401
    assert client.get("/api/sub-projects/1/shots").status_code == 401


def test_remote_shot_write_requires_csrf(remote_settings) -> None:
    client = _client(remote_settings)
    csrf_token = _login(client, "correct horse battery staple").json()[
        "csrf_token"
    ]
    headers = {"x-csrf-token": csrf_token}
    project = client.post(
        "/api/projects",
        json={"name": "远程", "category": "personal"},
        headers=headers,
    ).json()
    sub = client.post(
        f"/api/projects/{project['id']}/subs",
        json={"name": "远程子项目", "sub_type": "video"},
        headers=headers,
    ).json()

    missing = client.post(
        f"/api/sub-projects/{sub['id']}/shots", json={"description": "空镜"}
    )
    assert missing.status_code == 403
    created = client.post(
        f"/api/sub-projects/{sub['id']}/shots",
        json={"description": "空镜"},
        headers=headers,
    )
    assert created.status_code == 201
    assert created.json()["description"] == "空镜"
