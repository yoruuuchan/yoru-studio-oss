from __future__ import annotations

import io

from fastapi.testclient import TestClient
from PIL import Image

from studio.web import create_app


def _client(settings) -> TestClient:
    return TestClient(create_app(settings), base_url="https://testserver")


def _project(client: TestClient, name: str = "母项目") -> dict:
    response = client.post(
        "/api/projects", json={"name": name, "category": "personal"}
    )
    assert response.status_code == 201
    return response.json()


def _sub(client: TestClient, project_id: int, name: str) -> dict:
    response = client.post(
        f"/api/projects/{project_id}/subs",
        json={"name": name, "sub_type": "video"},
    )
    assert response.status_code == 201
    return response.json()


def _png() -> io.BytesIO:
    data = io.BytesIO()
    Image.new("RGB", (2, 2), "red").save(data, format="PNG")
    data.seek(0)
    return data


def _assert_revision_conflict(response, revision: int) -> dict:
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "revision_conflict"
    assert detail["message"] == "revision conflict"
    assert detail["current"]["revision"] == revision
    return detail["current"]


def _assert_order_conflict(response, ordered_ids: list[int]) -> None:
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail == {
        "code": "order_conflict",
        "message": "order changed elsewhere",
        "current": {"ordered_ids": ordered_ids},
    }


def test_same_mother_lifecycle_checks_revision_and_updates_aux_fields(settings) -> None:
    client = _client(settings)
    project = _project(client)

    paused = client.post(
        f"/api/projects/{project['id']}/lifecycle",
        json={
            "revision": project["revision"],
            "lifecycle": "paused",
            "pause_reason": "等场地",
        },
    ).json()
    assert paused["revision"] == 2

    idempotent = client.post(
        f"/api/projects/{project['id']}/lifecycle",
        json={"revision": paused["revision"], "lifecycle": "paused"},
    ).json()
    assert idempotent["revision"] == 2
    assert idempotent["pause_reason"] == "等场地"

    stale = client.post(
        f"/api/projects/{project['id']}/lifecycle",
        json={"revision": 1, "lifecycle": "paused", "pause_reason": "旧原因"},
    )
    current = _assert_revision_conflict(stale, 2)
    assert current["pause_reason"] == "等场地"

    updated = client.post(
        f"/api/projects/{project['id']}/lifecycle",
        json={
            "revision": paused["revision"],
            "lifecycle": "paused",
            "pause_reason": "等天气",
        },
    )
    assert updated.status_code == 200
    assert updated.json()["revision"] == 3
    assert updated.json()["pause_reason"] == "等天气"


def test_same_sub_lifecycle_checks_revision_and_updates_aux_fields(settings) -> None:
    client = _client(settings)
    project = _project(client)
    sub = _sub(client, project["id"], "视频")

    paused = client.post(
        f"/api/sub-projects/{sub['id']}/lifecycle",
        json={
            "revision": sub["revision"],
            "lifecycle": "paused",
            "pause_reason": "等脚本",
        },
    ).json()
    stale = client.post(
        f"/api/sub-projects/{sub['id']}/lifecycle",
        json={"revision": 1, "lifecycle": "paused", "pause_reason": "旧原因"},
    )
    current = _assert_revision_conflict(stale, 2)
    assert current["pause_reason"] == "等脚本"

    updated = client.post(
        f"/api/sub-projects/{sub['id']}/lifecycle",
        json={
            "revision": paused["revision"],
            "lifecycle": "paused",
            "pause_reason": "等器材",
        },
    ).json()
    assert updated["revision"] == 3
    assert updated["pause_reason"] == "等器材"


def test_same_platform_status_checks_revision_and_updates_publish_at(settings) -> None:
    client = _client(settings)
    project = _project(client)
    sub = _sub(client, project["id"], "视频")
    pv = client.post(
        f"/api/sub-projects/{sub['id']}/platform-versions",
        json={"platform": "douyin"},
    ).json()

    scheduled = client.post(
        f"/api/platform-versions/{pv['id']}/status",
        json={
            "revision": pv["revision"],
            "status": "scheduled",
            "publish_at": "2026-08-10T03:00:00Z",
        },
    ).json()
    idempotent = client.post(
        f"/api/platform-versions/{pv['id']}/status",
        json={"revision": scheduled["revision"], "status": "scheduled"},
    ).json()
    assert idempotent["revision"] == 2
    assert idempotent["publish_at"] == "2026-08-10T03:00:00Z"
    stale = client.post(
        f"/api/platform-versions/{pv['id']}/status",
        json={
            "revision": 1,
            "status": "scheduled",
            "publish_at": "2026-08-11T03:00:00Z",
        },
    )
    _assert_revision_conflict(stale, 2)

    changed = client.post(
        f"/api/platform-versions/{pv['id']}/status",
        json={
            "revision": scheduled["revision"],
            "status": "scheduled",
            "publish_at": "2026-08-11T03:00:00Z",
        },
    ).json()
    assert changed["revision"] == 3
    assert changed["publish_at"] == "2026-08-11T03:00:00Z"


def test_attachment_and_checklist_row_writes_are_revision_cas(settings) -> None:
    client = _client(settings)
    project = _project(client)
    sub = _sub(client, project["id"], "视频")

    attachment = client.post(
        "/api/attachments",
        json={
            "kind": "path_ref",
            "mother_project_id": project["id"],
            "location": "D:/素材",
        },
    ).json()
    first_attachment_write = client.patch(
        f"/api/attachments/{attachment['id']}",
        json={"revision": 1, "caption": "电脑端说明"},
    ).json()
    stale_attachment = client.patch(
        f"/api/attachments/{attachment['id']}",
        json={"revision": 1, "caption": "手机端说明"},
    )
    current_attachment = _assert_revision_conflict(stale_attachment, 2)
    assert current_attachment["caption"] == "电脑端说明"
    assert first_attachment_write["revision"] == 2
    stale_attachment_delete = client.post(
        f"/api/attachments/{attachment['id']}/delete",
        json={"revision": 1},
    )
    current_attachment = _assert_revision_conflict(stale_attachment_delete, 2)
    assert "deleted_at" not in current_attachment
    deleted_attachment = client.post(
        f"/api/attachments/{attachment['id']}/delete",
        json={"revision": first_attachment_write["revision"]},
    )
    assert deleted_attachment.status_code == 200
    assert deleted_attachment.json()["revision"] == 3
    stale_patch_after_delete = client.patch(
        f"/api/attachments/{attachment['id']}",
        json={
            "revision": first_attachment_write["revision"],
            "caption": "迟到的说明",
        },
    )
    deleted_current = _assert_revision_conflict(stale_patch_after_delete, 3)
    assert "deleted_at" in deleted_current
    assert client.post(
        f"/api/attachments/{attachment['id']}/delete",
        json={"revision": deleted_attachment.json()["revision"]},
    ).status_code == 200

    item = client.post(
        f"/api/sub-projects/{sub['id']}/checklist", json={"title": "写脚本"}
    ).json()
    first_item_write = client.patch(
        f"/api/checklist/{item['id']}",
        json={"revision": 1, "title": "定稿"},
    ).json()
    stale_item = client.patch(
        f"/api/checklist/{item['id']}",
        json={"revision": 1, "is_done": True},
    )
    current_item = _assert_revision_conflict(stale_item, 2)
    assert current_item["title"] == "定稿"
    stale_delete = client.post(
        f"/api/checklist/{item['id']}/delete", json={"revision": 1}
    )
    _assert_revision_conflict(stale_delete, 2)
    assert first_item_write["revision"] == 2
    deleted_item = client.post(
        f"/api/checklist/{item['id']}/delete",
        json={"revision": first_item_write["revision"]},
    )
    assert deleted_item.status_code == 200
    assert client.patch(
        f"/api/checklist/{item['id']}",
        json={"revision": first_item_write["revision"], "is_done": True},
    ).status_code == 404


def test_all_reorders_reject_stale_same_set_orders(settings) -> None:
    client = _client(settings)
    project = _project(client)
    subs = [_sub(client, project["id"], name) for name in ("甲", "乙", "丙")]
    sub_ids = [item["id"] for item in subs]

    first_sub_order = [sub_ids[1], sub_ids[0], sub_ids[2]]
    assert client.post(
        f"/api/projects/{project['id']}/subs/reorder",
        json={
            "ordered_ids": first_sub_order,
            "expected_ordered_ids": sub_ids,
        },
    ).status_code == 200
    _assert_order_conflict(
        client.post(
            f"/api/projects/{project['id']}/subs/reorder",
            json={
                "ordered_ids": list(reversed(sub_ids)),
                "expected_ordered_ids": sub_ids,
            },
        ),
        first_sub_order,
    )

    owner_sub = subs[0]
    checklist = [
        client.post(
            f"/api/sub-projects/{owner_sub['id']}/checklist", json={"title": title}
        ).json()["id"]
        for title in ("一", "二", "三")
    ]
    first_checklist_order = [checklist[1], checklist[0], checklist[2]]
    assert client.post(
        f"/api/sub-projects/{owner_sub['id']}/checklist/reorder",
        json={
            "ordered_ids": first_checklist_order,
            "expected_ordered_ids": checklist,
        },
    ).status_code == 200
    _assert_order_conflict(
        client.post(
            f"/api/sub-projects/{owner_sub['id']}/checklist/reorder",
            json={
                "ordered_ids": list(reversed(checklist)),
                "expected_ordered_ids": checklist,
            },
        ),
        first_checklist_order,
    )

    shots = [
        client.post(
            f"/api/sub-projects/{owner_sub['id']}/shots",
            json={"description": description},
        ).json()["id"]
        for description in ("一号", "二号", "三号")
    ]
    first_shot_order = [shots[1], shots[0], shots[2]]
    assert client.post(
        f"/api/sub-projects/{owner_sub['id']}/shots/reorder",
        json={
            "ordered_ids": first_shot_order,
            "expected_ordered_ids": shots,
        },
    ).status_code == 200
    _assert_order_conflict(
        client.post(
            f"/api/sub-projects/{owner_sub['id']}/shots/reorder",
            json={
                "ordered_ids": list(reversed(shots)),
                "expected_ordered_ids": shots,
            },
        ),
        first_shot_order,
    )

    attachments = []
    for name in ("a.png", "b.png", "c.png"):
        response = client.post(
            "/api/attachments/upload",
            files={"file": (name, _png(), "image/png")},
            data={"sub_project_id": str(owner_sub["id"])},
        )
        assert response.status_code == 201
        attachments.append(response.json()["id"])
    first_attachment_order = [attachments[1], attachments[0], attachments[2]]
    assert client.post(
        "/api/attachments/reorder",
        json={
            "sub_project_id": owner_sub["id"],
            "ordered_ids": first_attachment_order,
            "expected_ordered_ids": attachments,
        },
    ).status_code == 200
    _assert_order_conflict(
        client.post(
            "/api/attachments/reorder",
            json={
                "sub_project_id": owner_sub["id"],
                "ordered_ids": list(reversed(attachments)),
                "expected_ordered_ids": attachments,
            },
        ),
        first_attachment_order,
    )
