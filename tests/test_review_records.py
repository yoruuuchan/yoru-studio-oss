from __future__ import annotations

import re

from fastapi.testclient import TestClient

from studio.db import Database
from studio.timefmt import utc_now_iso
from studio.web import create_app


UTC_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

LIGHT_KEYS = {
    "satisfaction",
    "intent_realized",
    "biggest_problem",
    "next_adjustment",
    "reusable_assets_note",
}

FULL_KEYS = {
    "production_time_note",
    "publish_data_note",
    "platform_diff_note",
    "packaging_note",
    "workflow_issues",
    "derived_content_note",
}

DETAIL_KEYS = {
    "id",
    "sub_project_id",
    "review_kind",
    *LIGHT_KEYS,
    *FULL_KEYS,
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


def _create_review(client, sub_id, **extra) -> dict:
    response = client.post(
        f"/api/sub-projects/{sub_id}/review", json={**extra}
    )
    assert response.status_code == 201, response.json()
    return response.json()


def _patch_review(client, review_id, **body):
    return client.patch(f"/api/review-records/{review_id}", json=body)


def _delete_review(client, review_id, revision):
    return client.post(
        f"/api/review-records/{review_id}/delete",
        json={"revision": revision},
    )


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


def _review_status(settings, sub_id: int) -> str:
    database = Database(settings.paths.database_path)
    with database.connect() as connection:
        row = connection.execute(
            "SELECT review_status FROM sub_projects WHERE id = ?", (sub_id,)
        ).fetchone()
    return row["review_status"]


def _review_row_count(settings, sub_id: int) -> int:
    database = Database(settings.paths.database_path)
    with database.connect() as connection:
        row = connection.execute(
            """
            SELECT COUNT(*) AS n FROM review_records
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


def test_create_review_with_empty_body_is_an_all_null_light_record(
    settings,
) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    detail = _create_review(client, sub["id"])
    assert set(detail) == DETAIL_KEYS
    assert detail["sub_project_id"] == sub["id"]
    assert detail["review_kind"] == "light"
    for field in LIGHT_KEYS | FULL_KEYS:
        assert detail[field] is None, field
    assert detail["revision"] == 1
    assert _sub_logs(settings, sub["id"]) == [
        ("created", None),
        ("review_created", "light"),
    ]
    assert client.get(f"/api/sub-projects/{sub['id']}/review").json() == {
        "review": detail
    }


def test_create_review_stores_light_and_full_fields_stripped(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    detail = _create_review(
        client,
        sub["id"],
        review_kind="full",
        satisfaction="  7 分  ",
        intent_realized="想讲的东西讲清楚了",
        biggest_problem="中段节奏塌了",
        next_adjustment="下次先剪结构再配乐",
        reusable_assets_note="东湖空镜可以复用",
        production_time_note="拍 4 小时，剪 9 小时",
        publish_data_note="小红书 1.2 万曝光",
        platform_diff_note="B 站完播率更高",
        packaging_note="封面换成人像后点击翻倍",
        workflow_issues="素材命名太乱",
        derived_content_note="可以切三条竖版",
    )
    assert detail["review_kind"] == "full"
    assert detail["satisfaction"] == "7 分"  # stripped
    assert detail["intent_realized"] == "想讲的东西讲清楚了"
    assert detail["biggest_problem"] == "中段节奏塌了"
    assert detail["next_adjustment"] == "下次先剪结构再配乐"
    assert detail["reusable_assets_note"] == "东湖空镜可以复用"
    assert detail["production_time_note"] == "拍 4 小时，剪 9 小时"
    assert detail["publish_data_note"] == "小红书 1.2 万曝光"
    assert detail["platform_diff_note"] == "B 站完播率更高"
    assert detail["packaging_note"] == "封面换成人像后点击翻倍"
    assert detail["workflow_issues"] == "素材命名太乱"
    assert detail["derived_content_note"] == "可以切三条竖版"
    assert detail["revision"] == 1
    assert ("review_created", "full") in _sub_logs(settings, sub["id"])


def test_second_review_on_the_same_sub_conflicts(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    _create_review(client, sub["id"])
    duplicate = client.post(f"/api/sub-projects/{sub['id']}/review", json={})
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"] == "review already exists"
    assert _review_row_count(settings, sub["id"]) == 1


def test_create_review_rejects_unknown_kind(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    bad = client.post(
        f"/api/sub-projects/{sub['id']}/review", json={"review_kind": "deep"}
    )
    assert bad.status_code == 400
    assert bad.json()["detail"] == "invalid review_kind"
    assert _review_row_count(settings, sub["id"]) == 0


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------


def test_get_review_on_unreviewed_sub_is_200_with_null(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    response = client.get(f"/api/sub-projects/{sub['id']}/review")
    assert response.status_code == 200
    assert response.json() == {"review": None}


def test_missing_or_deleted_sub_returns_404(settings) -> None:
    client = _client(settings)
    assert client.get("/api/sub-projects/9999/review").status_code == 404
    assert (
        client.post("/api/sub-projects/9999/review", json={}).status_code
        == 404
    )

    project = _create_project(client)
    deleted_sub = _create_sub(client, project["id"], name="已删子项目")
    _soft_delete_sub(settings, deleted_sub["id"])
    assert (
        client.get(f"/api/sub-projects/{deleted_sub['id']}/review").status_code
        == 404
    )
    assert (
        client.post(
            f"/api/sub-projects/{deleted_sub['id']}/review", json={}
        ).status_code
        == 404
    )

    # the sub itself is untouched, but its mother is gone
    orphan = _create_sub(client, project["id"], name="母项目被删")
    client.post(f"/api/projects/{project['id']}/delete", json={"revision": 1})
    assert (
        client.get(f"/api/sub-projects/{orphan['id']}/review").status_code
        == 404
    )
    assert (
        client.post(
            f"/api/sub-projects/{orphan['id']}/review", json={}
        ).status_code
        == 404
    )


def test_archived_sub_still_serves_its_review(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    review = _create_review(client, sub["id"], satisfaction="8 分")
    detail = client.get(f"/api/sub-projects/{sub['id']}").json()
    archived = client.post(
        f"/api/sub-projects/{sub['id']}/lifecycle",
        json={"revision": detail["revision"], "lifecycle": "archived"},
    )
    assert archived.status_code == 200
    # lifecycle never hides a review, only soft-delete does
    fetched = client.get(f"/api/sub-projects/{sub['id']}/review")
    assert fetched.status_code == 200
    assert fetched.json()["review"] == review
    patched = _patch_review(
        client, review["id"], revision=1, satisfaction="9 分"
    )
    assert patched.status_code == 200


def test_stored_timestamps_are_z_suffixed(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    review = _create_review(client, sub["id"])
    assert UTC_Z.match(review["created_at"])
    assert UTC_Z.match(review["updated_at"])
    patched = _patch_review(
        client, review["id"], revision=1, biggest_problem="收尾太赶"
    ).json()
    assert UTC_Z.match(patched["created_at"])
    assert UTC_Z.match(patched["updated_at"])


# ---------------------------------------------------------------------------
# PATCH: CAS + field rules
# ---------------------------------------------------------------------------


def test_patch_review_updates_fields_and_bumps_revision(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    review = _create_review(client, sub["id"], satisfaction="6 分")

    patched = _patch_review(
        client,
        review["id"],
        revision=1,
        satisfaction="  8 分  ",
        next_adjustment="下次留一天做封面",
    )
    assert patched.status_code == 200
    body = patched.json()
    assert body["satisfaction"] == "8 分"
    assert body["next_adjustment"] == "下次留一天做封面"
    assert body["revision"] == 2
    assert body["created_at"] == review["created_at"]
    assert body["updated_at"] >= review["updated_at"]
    assert UTC_Z.match(body["updated_at"])
    assert _sub_logs(settings, sub["id"]) == [
        ("created", None),
        ("review_created", "light"),
        ("review_updated", None),
    ]


def test_patch_review_cas_and_404(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    review = _create_review(client, sub["id"])
    assert (
        _patch_review(
            client, review["id"], revision=1, satisfaction="7 分"
        ).status_code
        == 200
    )

    stale = _patch_review(
        client, review["id"], revision=1, satisfaction="过期"
    )
    assert stale.status_code == 409
    assert stale.json()["detail"] == "revision conflict"
    # 404 wins over 409: a missing record never reaches the CAS check
    missing = _patch_review(client, 9999, revision=99, satisfaction="x")
    assert missing.status_code == 404
    assert missing.json()["detail"] == "review record not found"


def test_patch_review_rejects_unknown_kind(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    review = _create_review(client, sub["id"])
    bad = _patch_review(client, review["id"], revision=1, review_kind="deep")
    assert bad.status_code == 400
    assert bad.json()["detail"] == "invalid review_kind"
    assert (
        client.get(f"/api/sub-projects/{sub['id']}/review").json()["review"][
            "revision"
        ]
        == 1
    )


def test_full_fields_survive_light_kind_and_kind_toggling(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    # review_kind is a rendering hint, never a validation gate: a light
    # record accepts the full-only fields (PRD 8.4).
    review = _create_review(
        client,
        sub["id"],
        workflow_issues="素材命名太乱",
        publish_data_note="小红书 1.2 万曝光",
    )
    assert review["review_kind"] == "light"
    assert review["workflow_issues"] == "素材命名太乱"
    assert review["publish_data_note"] == "小红书 1.2 万曝光"

    to_full = _patch_review(
        client, review["id"], revision=1, review_kind="full"
    ).json()
    assert to_full["review_kind"] == "full"
    assert to_full["workflow_issues"] == "素材命名太乱"
    assert to_full["publish_data_note"] == "小红书 1.2 万曝光"

    back_to_light = _patch_review(
        client, review["id"], revision=2, review_kind="light"
    ).json()
    assert back_to_light["review_kind"] == "light"
    assert back_to_light["workflow_issues"] == "素材命名太乱"
    assert back_to_light["publish_data_note"] == "小红书 1.2 万曝光"
    assert back_to_light["revision"] == 3


def test_patch_absent_keys_untouched_and_empty_strings_clear(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    review = _create_review(
        client,
        sub["id"],
        satisfaction="6 分",
        biggest_problem="中段节奏塌了",
        packaging_note="封面重做",
    )
    untouched = _patch_review(
        client, review["id"], revision=1, satisfaction="8 分"
    ).json()
    assert untouched["satisfaction"] == "8 分"
    assert untouched["biggest_problem"] == "中段节奏塌了"
    assert untouched["packaging_note"] == "封面重做"

    cleared = _patch_review(
        client,
        review["id"],
        revision=2,
        biggest_problem="",
        packaging_note="   ",
    ).json()
    assert cleared["biggest_problem"] is None
    assert cleared["packaging_note"] is None
    assert cleared["satisfaction"] == "8 分"
    assert cleared["revision"] == 3


# ---------------------------------------------------------------------------
# review_status stays the user's call (PRD 8.4)
# ---------------------------------------------------------------------------


def test_review_record_writes_never_touch_review_status(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    assert _review_status(settings, sub["id"]) == "none"
    marked = client.patch(
        f"/api/sub-projects/{sub['id']}",
        json={"revision": sub["revision"], "review_status": "pending"},
    )
    assert marked.status_code == 200
    assert _review_status(settings, sub["id"]) == "pending"

    review = _create_review(client, sub["id"], satisfaction="8 分")
    assert _review_status(settings, sub["id"]) == "pending"
    assert (
        _patch_review(
            client, review["id"], revision=1, next_adjustment="下次早点开工"
        ).status_code
        == 200
    )
    assert _review_status(settings, sub["id"]) == "pending"
    assert _delete_review(client, review["id"], 2).status_code == 200
    assert _review_status(settings, sub["id"]) == "pending"


# ---------------------------------------------------------------------------
# Delete (hard)
# ---------------------------------------------------------------------------


def test_delete_review_is_hard_and_logs_on_the_sub(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    review = _create_review(client, sub["id"], review_kind="full")

    stale = _delete_review(client, review["id"], 99)
    assert stale.status_code == 409
    assert stale.json()["detail"] == "revision conflict"
    # the rolled-back attempt left no log row behind
    assert _sub_logs(settings, sub["id"]) == [
        ("created", None),
        ("review_created", "full"),
    ]
    assert _review_row_count(settings, sub["id"]) == 1

    deleted = _delete_review(client, review["id"], 1)
    assert deleted.status_code == 200
    assert deleted.json() == {"ok": True}
    assert _review_row_count(settings, sub["id"]) == 0
    assert client.get(f"/api/sub-projects/{sub['id']}/review").json() == {
        "review": None
    }
    assert _delete_review(client, review["id"], 1).status_code == 404
    assert _sub_logs(settings, sub["id"]) == [
        ("created", None),
        ("review_created", "full"),
        ("review_deleted", "full"),
    ]
    # the sub-project can be reviewed again after a delete
    assert _create_review(client, sub["id"])["revision"] == 1


# ---------------------------------------------------------------------------
# Remote mode: session + CSRF
# ---------------------------------------------------------------------------


def test_remote_review_get_requires_session(remote_settings) -> None:
    client = _client(remote_settings)
    assert client.get("/api/sub-projects/1/review").status_code == 401


def test_remote_review_write_requires_csrf(remote_settings) -> None:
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
        f"/api/sub-projects/{sub['id']}/review", json={"review_kind": "full"}
    )
    assert missing.status_code == 403
    created = client.post(
        f"/api/sub-projects/{sub['id']}/review",
        json={"review_kind": "full"},
        headers=headers,
    )
    assert created.status_code == 201
    assert created.json()["review_kind"] == "full"
