from __future__ import annotations

from fastapi.testclient import TestClient

from studio.db import Database
from studio.web import create_app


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


def _logs(settings, column: str, entity_id: int) -> list[tuple[str, str | None]]:
    database = Database(settings.paths.database_path)
    with database.connect() as connection:
        rows = connection.execute(
            f"""
            SELECT action, detail FROM activity_log
            WHERE {column} = ? ORDER BY id ASC
            """,
            (entity_id,),
        ).fetchall()
    return [(row["action"], row["detail"]) for row in rows]


def _inbox_row(settings, item_id: int):
    database = Database(settings.paths.database_path)
    with database.connect() as connection:
        return connection.execute(
            "SELECT * FROM inbox_items WHERE id = ?", (item_id,)
        ).fetchone()


# ---------------------------------------------------------------------------
# Mother project creation + validation
# ---------------------------------------------------------------------------


def test_create_project_missing_name_returns_400(settings) -> None:
    client = _client(settings)
    assert client.post("/api/projects", json={"category": "personal"}).status_code == 400


def test_create_project_whitespace_name_returns_400(settings) -> None:
    client = _client(settings)
    response = client.post(
        "/api/projects", json={"name": "   ", "category": "personal"}
    )
    assert response.status_code == 400


def test_create_project_invalid_category_returns_400(settings) -> None:
    client = _client(settings)
    response = client.post(
        "/api/projects", json={"name": "x", "category": "nope"}
    )
    assert response.status_code == 400


def test_create_project_missing_category_returns_400(settings) -> None:
    client = _client(settings)
    assert client.post("/api/projects", json={"name": "x"}).status_code == 400


def test_create_project_returns_detail(settings) -> None:
    client = _client(settings)
    detail = _create_project(
        client,
        name="AI 热点",
        category="creation_spread",
        topic="模型评测",
        next_step="收集素材",
    )
    assert detail["lifecycle"] == "unsorted"
    assert detail["revision"] == 1
    assert detail["category"] == "creation_spread"
    assert detail["topic"] == "模型评测"
    assert detail["next_step"] == "收集素材"
    assert detail["end_reason"] is None
    assert detail["subs"] == []
    assert _logs(settings, "mother_project_id", detail["id"]) == [("created", None)]


# ---------------------------------------------------------------------------
# List: filters, full-scope counts, ordering, sub_counts
# ---------------------------------------------------------------------------


def test_list_projects_filters_and_full_scope_counts(settings) -> None:
    client = _client(settings)
    m1 = _create_project(client, name="个人", category="personal")
    m2 = _create_project(client, name="商单", category="business")
    m3 = _create_project(client, name="未分类", category="unclassified")
    client.post(
        f"/api/projects/{m2['id']}/lifecycle",
        json={"revision": 1, "lifecycle": "active"},
    )
    client.post(
        f"/api/projects/{m3['id']}/lifecycle",
        json={"revision": 1, "lifecycle": "paused"},
    )

    body = client.get("/api/projects", params={"lifecycle": "active"}).json()
    assert [item["id"] for item in body["items"]] == [m2["id"]]
    # counts are always full-scope, unaffected by the filter.
    assert body["counts"] == {
        "unsorted": 1,
        "active": 1,
        "paused": 1,
        "ended": 0,
        "archived": 0,
        "unclassified": 1,
    }
    assert body["concurrency"] == {"active_mothers": 1, "active_subs": 0}

    by_category = client.get(
        "/api/projects", params={"category": "personal"}
    ).json()
    assert [item["id"] for item in by_category["items"]] == [m1["id"]]

    both = client.get(
        "/api/projects",
        params={"lifecycle": "active", "category": "personal"},
    ).json()
    assert both["items"] == []  # AND semantics


def test_list_projects_invalid_filter_returns_400(settings) -> None:
    client = _client(settings)
    assert (
        client.get("/api/projects", params={"lifecycle": "bogus"}).status_code
        == 400
    )
    assert (
        client.get("/api/projects", params={"category": "bogus"}).status_code
        == 400
    )


def test_list_projects_orders_newest_first_and_reports_sub_counts(settings) -> None:
    client = _client(settings)
    m1 = _create_project(client, name="一")
    m2 = _create_project(client, name="二")
    m3 = _create_project(client, name="三")
    body = client.get("/api/projects").json()
    # updated_at DESC, id DESC — later creations first.
    assert [item["id"] for item in body["items"]] == [m3["id"], m2["id"], m1["id"]]

    sub_active = _create_sub(client, m1["id"], name="拍摄")
    client.post(
        f"/api/sub-projects/{sub_active['id']}/lifecycle",
        json={"revision": 1, "lifecycle": "active"},
    )
    _create_sub(client, m1["id"], name="候选")
    body = client.get("/api/projects").json()
    item = next(i for i in body["items"] if i["id"] == m1["id"])
    assert item["sub_counts"] == {
        "total": 2,
        "active": 1,
        "candidate": 1,
        "completed": 0,
    }
    assert body["concurrency"]["active_subs"] == 1


# ---------------------------------------------------------------------------
# PATCH mother: CAS optimistic locking
# ---------------------------------------------------------------------------


def test_patch_project_applies_fields_and_bumps_revision(settings) -> None:
    client = _client(settings)
    project = _create_project(client, topic="旧主题")
    response = client.patch(
        f"/api/projects/{project['id']}",
        json={"revision": 1, "name": "新名字", "topic": "新主题"},
    )
    assert response.status_code == 200
    detail = response.json()
    assert detail["name"] == "新名字"
    assert detail["topic"] == "新主题"
    assert detail["revision"] == 2
    # Empty string clears an optional text field to NULL.
    cleared = client.patch(
        f"/api/projects/{project['id']}", json={"revision": 2, "topic": ""}
    ).json()
    assert cleared["topic"] is None
    assert cleared["revision"] == 3


def test_patch_project_with_stale_revision_returns_409(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    assert (
        client.patch(
            f"/api/projects/{project['id']}",
            json={"revision": 1, "name": "第一次"},
        ).status_code
        == 200
    )
    response = client.patch(
        f"/api/projects/{project['id']}",
        json={"revision": 1, "name": "过期修改"},
    )
    assert response.status_code == 409


def test_patch_project_validation_and_404(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    assert (
        client.patch(
            f"/api/projects/{project['id']}",
            json={"revision": 1, "name": " "},
        ).status_code
        == 400
    )
    assert (
        client.patch(
            f"/api/projects/{project['id']}",
            json={"revision": 1, "category": "nope"},
        ).status_code
        == 400
    )
    assert (
        client.patch(
            "/api/projects/9999", json={"revision": 1, "name": "x"}
        ).status_code
        == 404
    )


# ---------------------------------------------------------------------------
# Mother lifecycle
# ---------------------------------------------------------------------------


def test_end_without_reason_returns_400(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    response = client.post(
        f"/api/projects/{project['id']}/lifecycle",
        json={"revision": 1, "lifecycle": "ended"},
    )
    assert response.status_code == 400
    invalid = client.post(
        f"/api/projects/{project['id']}/lifecycle",
        json={"revision": 1, "lifecycle": "ended", "end_reason": "nope"},
    )
    assert invalid.status_code == 400
    bad_state = client.post(
        f"/api/projects/{project['id']}/lifecycle",
        json={"revision": 1, "lifecycle": "flying"},
    )
    assert bad_state.status_code == 400


def test_end_stores_reason_and_leaving_clears_it(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    ended = client.post(
        f"/api/projects/{project['id']}/lifecycle",
        json={
            "revision": 1,
            "lifecycle": "ended",
            "end_reason": "completed",
            "end_note": "发完了",
        },
    )
    assert ended.status_code == 200
    body = ended.json()
    assert body["lifecycle"] == "ended"
    assert body["end_reason"] == "completed"
    assert body["end_note"] == "发完了"
    assert body["revision"] == 2
    assert body["active_subs"] == 0

    reopened = client.post(
        f"/api/projects/{project['id']}/lifecycle",
        json={"revision": 2, "lifecycle": "active"},
    ).json()
    assert reopened["lifecycle"] == "active"
    assert reopened["end_reason"] is None
    assert reopened["end_note"] is None
    actions = [a for a, _ in _logs(settings, "mother_project_id", project["id"])]
    assert actions == ["created", "lifecycle_changed", "lifecycle_changed"]


def test_pause_fields_stored_and_cleared_on_mother(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    bad_date = client.post(
        f"/api/projects/{project['id']}/lifecycle",
        json={
            "revision": 1,
            "lifecycle": "paused",
            "next_check_at": "09/01/2026",
        },
    )
    assert bad_date.status_code == 400

    paused = client.post(
        f"/api/projects/{project['id']}/lifecycle",
        json={
            "revision": 1,
            "lifecycle": "paused",
            "pause_reason": "先忙毕业",
            "next_check_at": "2026-09-01",
        },
    ).json()
    assert paused["pause_reason"] == "先忙毕业"
    assert paused["next_check_at"] == "2026-09-01"

    resumed = client.post(
        f"/api/projects/{project['id']}/lifecycle",
        json={"revision": 2, "lifecycle": "active"},
    ).json()
    assert resumed["pause_reason"] is None
    assert resumed["next_check_at"] is None


def test_same_lifecycle_is_idempotent_without_log(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    response = client.post(
        f"/api/projects/{project['id']}/lifecycle",
        json={"revision": 1, "lifecycle": "unsorted"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["lifecycle"] == "unsorted"
    assert body["revision"] == 1  # no write
    assert body["active_subs"] == 0
    actions = [a for a, _ in _logs(settings, "mother_project_id", project["id"])]
    assert actions == ["created"]


def test_archive_cascades_to_all_subs(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub_active = _create_sub(client, project["id"], name="进行中")
    sub_candidate = _create_sub(client, project["id"], name="备选")
    client.post(
        f"/api/sub-projects/{sub_active['id']}/lifecycle",
        json={"revision": 1, "lifecycle": "active"},
    )
    # auto-activation bumped the mother to revision 2
    archived = client.post(
        f"/api/projects/{project['id']}/lifecycle",
        json={"revision": 2, "lifecycle": "archived"},
    )
    assert archived.status_code == 200
    body = archived.json()
    assert body["lifecycle"] == "archived"
    assert body["active_subs"] == 0
    assert {sub["lifecycle"] for sub in body["subs"]} == {"archived"}

    assert ("lifecycle_changed", "active→archived") in _logs(
        settings, "sub_project_id", sub_active["id"]
    )
    assert ("lifecycle_changed", "candidate→archived") in _logs(
        settings, "sub_project_id", sub_candidate["id"]
    )


# ---------------------------------------------------------------------------
# Copy + soft delete (mother)
# ---------------------------------------------------------------------------


def test_copy_project_copies_fields_without_subs(settings) -> None:
    client = _client(settings)
    project = _create_project(
        client, name="原始", topic="主题", risks="有风险"
    )
    _create_sub(client, project["id"])
    client.post(
        f"/api/projects/{project['id']}/lifecycle",
        json={
            "revision": 1,
            "lifecycle": "ended",
            "end_reason": "completed",
            "end_note": "n",
        },
    )
    response = client.post(f"/api/projects/{project['id']}/copy")
    assert response.status_code == 201
    copy = response.json()
    assert copy["id"] != project["id"]
    assert copy["name"] == "原始（副本）"
    assert copy["topic"] == "主题"
    assert copy["risks"] == "有风险"
    assert copy["lifecycle"] == "unsorted"
    assert copy["end_reason"] is None
    assert copy["end_note"] is None
    assert copy["revision"] == 1
    assert copy["subs"] == []  # sub-projects are not copied
    assert _logs(settings, "mother_project_id", copy["id"]) == [
        ("copied", f"from #{project['id']}")
    ]


def test_soft_delete_hides_project_and_its_subs(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    stale = client.post(
        f"/api/projects/{project['id']}/delete", json={"revision": 99}
    )
    assert stale.status_code == 409
    deleted = client.post(
        f"/api/projects/{project['id']}/delete", json={"revision": 1}
    )
    assert deleted.status_code == 200
    assert deleted.json() == {"ok": True}

    assert client.get(f"/api/projects/{project['id']}").status_code == 404
    assert client.get(f"/api/sub-projects/{sub['id']}").status_code == 404
    assert (
        client.patch(
            f"/api/sub-projects/{sub['id']}",
            json={"revision": 1, "name": "x"},
        ).status_code
        == 404
    )
    listing = client.get("/api/projects").json()
    assert project["id"] not in {item["id"] for item in listing["items"]}
    assert listing["counts"]["unsorted"] == 0
    actions = [a for a, _ in _logs(settings, "mother_project_id", project["id"])]
    assert actions[-1] == "soft_deleted"


# ---------------------------------------------------------------------------
# Sub-project creation
# ---------------------------------------------------------------------------


def test_create_sub_validation_and_missing_mother(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    assert (
        client.post(
            f"/api/projects/{project['id']}/subs", json={"sub_type": "video"}
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"/api/projects/{project['id']}/subs",
            json={"name": "x", "sub_type": "podcast"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/projects/9999/subs", json={"name": "x", "sub_type": "video"}
        ).status_code
        == 404
    )


def test_create_sub_content_column_inheritance(settings) -> None:
    client = _client(settings)
    plain = _create_project(client, name="无默认栏目")
    with_default = _create_project(
        client, name="有默认栏目", default_column="ai_coding"
    )

    fallback = _create_sub(client, plain["id"], name="a")
    assert fallback["content_column"] == "special"
    inherited = _create_sub(client, with_default["id"], name="b")
    assert inherited["content_column"] == "ai_coding"
    explicit = _create_sub(
        client, with_default["id"], name="c", content_column="solo_works"
    )
    assert explicit["content_column"] == "solo_works"

    assert fallback["lifecycle"] == "candidate"
    assert fallback["sort_order"] == 0
    assert inherited["sort_order"] == 0
    assert explicit["sort_order"] == 1
    assert _logs(settings, "sub_project_id", fallback["id"]) == [("created", None)]


def test_sub_detail_includes_checklist_and_mother(settings) -> None:
    client = _client(settings)
    project = _create_project(client, name="母", default_column="ai_hotspot")
    sub = _create_sub(client, project["id"], goal="发出去")
    client.post(f"/api/sub-projects/{sub['id']}/checklist", json={"title": "写脚本"})
    detail = client.get(f"/api/sub-projects/{sub['id']}").json()
    assert detail["goal"] == "发出去"
    assert detail["review_status"] == "none"
    assert detail["publish_intent"] == "undecided"
    assert [item["title"] for item in detail["checklist"]] == ["写脚本"]
    assert detail["mother"] == {
        "id": project["id"],
        "name": "母",
        "lifecycle": "unsorted",
        "category": "personal",
        "default_column": "ai_hotspot",
    }
    assert client.get("/api/sub-projects/9999").status_code == 404


# ---------------------------------------------------------------------------
# Sub-project PATCH + lifecycle
# ---------------------------------------------------------------------------


def test_patch_sub_cas_and_fields(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    patched = client.patch(
        f"/api/sub-projects/{sub['id']}",
        json={
            "revision": 1,
            "publish_intent": "planned",
            "review_status": "pending",
            "goal": "涨粉",
        },
    )
    assert patched.status_code == 200
    body = patched.json()
    assert body["publish_intent"] == "planned"
    assert body["review_status"] == "pending"
    assert body["goal"] == "涨粉"
    assert body["revision"] == 2

    assert (
        client.patch(
            f"/api/sub-projects/{sub['id']}",
            json={"revision": 1, "name": "过期"},
        ).status_code
        == 409
    )
    assert (
        client.patch(
            f"/api/sub-projects/{sub['id']}",
            json={"revision": 2, "publish_intent": "maybe"},
        ).status_code
        == 400
    )


def test_sub_activation_auto_activates_unsorted_mother(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    first = _create_sub(client, project["id"], name="一号")
    second = _create_sub(client, project["id"], name="二号")

    response = client.post(
        f"/api/sub-projects/{first['id']}/lifecycle",
        json={"revision": 1, "lifecycle": "active"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["lifecycle"] == "active"
    assert body["mother_lifecycle"] == "active"
    mother = client.get(f"/api/projects/{project['id']}").json()
    assert mother["lifecycle"] == "active"
    assert mother["revision"] == 2
    mother_actions = [
        a for a, _ in _logs(settings, "mother_project_id", project["id"])
    ]
    assert mother_actions == ["created", "auto_activated"]

    # Second activation must not re-trigger the linkage.
    again = client.post(
        f"/api/sub-projects/{second['id']}/lifecycle",
        json={"revision": 1, "lifecycle": "active"},
    ).json()
    assert again["mother_lifecycle"] == "active"
    mother_actions = [
        a for a, _ in _logs(settings, "mother_project_id", project["id"])
    ]
    assert mother_actions.count("auto_activated") == 1
    assert client.get(f"/api/projects/{project['id']}").json()["revision"] == 2


def test_sub_pause_and_abandon_fields_roundtrip(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    paused = client.post(
        f"/api/sub-projects/{sub['id']}/lifecycle",
        json={
            "revision": 1,
            "lifecycle": "paused",
            "pause_reason": "等素材",
            "next_check_at": "2026-08-20",
        },
    ).json()
    assert paused["pause_reason"] == "等素材"
    assert paused["next_check_at"] == "2026-08-20"

    resumed = client.post(
        f"/api/sub-projects/{sub['id']}/lifecycle",
        json={"revision": 2, "lifecycle": "active"},
    ).json()
    assert resumed["pause_reason"] is None
    assert resumed["next_check_at"] is None

    abandoned = client.post(
        f"/api/sub-projects/{sub['id']}/lifecycle",
        json={
            "revision": 3,
            "lifecycle": "abandoned",
            "abandon_reason": "方向不对",
        },
    ).json()
    assert abandoned["abandon_reason"] == "方向不对"

    revived = client.post(
        f"/api/sub-projects/{sub['id']}/lifecycle",
        json={"revision": 4, "lifecycle": "candidate"},
    ).json()
    assert revived["abandon_reason"] is None

    bad_date = client.post(
        f"/api/sub-projects/{sub['id']}/lifecycle",
        json={"revision": 5, "lifecycle": "paused", "next_check_at": "soon"},
    )
    assert bad_date.status_code == 400


def test_completed_does_not_touch_review_status(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    reviewed = _create_sub(client, project["id"], name="已设复盘")
    client.patch(
        f"/api/sub-projects/{reviewed['id']}",
        json={"revision": 1, "review_status": "pending"},
    )
    completed = client.post(
        f"/api/sub-projects/{reviewed['id']}/lifecycle",
        json={"revision": 2, "lifecycle": "completed"},
    ).json()
    assert completed["lifecycle"] == "completed"
    assert completed["review_status"] == "pending"

    plain = _create_sub(client, project["id"], name="默认")
    finished = client.post(
        f"/api/sub-projects/{plain['id']}/lifecycle",
        json={"revision": 1, "lifecycle": "completed"},
    ).json()
    assert finished["review_status"] == "none"


def test_sub_same_lifecycle_is_idempotent(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    response = client.post(
        f"/api/sub-projects/{sub['id']}/lifecycle",
        json={"revision": 1, "lifecycle": "candidate"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["revision"] == 1
    assert body["mother_lifecycle"] == "unsorted"
    actions = [a for a, _ in _logs(settings, "sub_project_id", sub["id"])]
    assert actions == ["created"]


# ---------------------------------------------------------------------------
# Copy sub + reorder
# ---------------------------------------------------------------------------


def test_copy_sub_resets_checklist_and_state(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(
        client, project["id"], name="视频", goal="拍完", content_column="ai_hotspot"
    )
    client.patch(
        f"/api/sub-projects/{sub['id']}",
        json={"revision": 1, "publish_intent": "planned"},
    )
    first = client.post(
        f"/api/sub-projects/{sub['id']}/checklist", json={"title": "脚本"}
    ).json()
    client.post(f"/api/sub-projects/{sub['id']}/checklist", json={"title": "拍摄"})
    client.patch(
        f"/api/checklist/{first['id']}",
        json={"revision": first["revision"], "is_done": True},
    )
    client.post(
        f"/api/sub-projects/{sub['id']}/lifecycle",
        json={"revision": 2, "lifecycle": "active"},
    )

    response = client.post(f"/api/sub-projects/{sub['id']}/copy")
    assert response.status_code == 201
    copy = response.json()
    assert copy["name"] == "视频（副本）"
    assert copy["lifecycle"] == "candidate"
    assert copy["review_status"] == "none"
    assert copy["publish_intent"] == "planned"
    assert copy["content_column"] == "ai_hotspot"
    assert copy["goal"] == "拍完"
    assert copy["pause_reason"] is None
    assert copy["abandon_reason"] is None
    assert copy["sort_order"] == 1  # appended after the original
    assert copy["revision"] == 1
    assert [item["title"] for item in copy["checklist"]] == ["脚本", "拍摄"]
    assert all(not item["is_done"] for item in copy["checklist"])
    assert all(item["done_at"] is None for item in copy["checklist"])
    assert _logs(settings, "sub_project_id", copy["id"]) == [
        ("copied", f"from #{sub['id']}")
    ]


def test_reorder_subs_validates_id_set_and_applies_order(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    a = _create_sub(client, project["id"], name="a")["id"]
    b = _create_sub(client, project["id"], name="b")["id"]
    c = _create_sub(client, project["id"], name="c")["id"]

    subset = client.post(
        f"/api/projects/{project['id']}/subs/reorder", json={"ordered_ids": [a]}
    )
    assert subset.status_code == 400
    stranger = client.post(
        f"/api/projects/{project['id']}/subs/reorder",
        json={"ordered_ids": [a, b, 9999], "expected_ordered_ids": [a, b, c]},
    )
    assert stranger.status_code == 400
    duplicated = client.post(
        f"/api/projects/{project['id']}/subs/reorder",
        json={"ordered_ids": [a, b, c, c], "expected_ordered_ids": [a, b, c]},
    )
    assert duplicated.status_code == 400

    response = client.post(
        f"/api/projects/{project['id']}/subs/reorder",
        json={"ordered_ids": [c, a, b], "expected_ordered_ids": [a, b, c]},
    )
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    detail = client.get(f"/api/projects/{project['id']}").json()
    assert [sub["id"] for sub in detail["subs"]] == [c, a, b]
    assert [sub["sort_order"] for sub in detail["subs"]] == [0, 1, 2]


# ---------------------------------------------------------------------------
# Checklist
# ---------------------------------------------------------------------------


def test_checklist_create_toggle_done_and_delete(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])

    assert (
        client.post(
            f"/api/sub-projects/{sub['id']}/checklist", json={}
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"/api/sub-projects/{sub['id']}/checklist", json={"title": "  "}
        ).status_code
        == 400
    )

    first = client.post(
        f"/api/sub-projects/{sub['id']}/checklist", json={"title": "写脚本"}
    )
    assert first.status_code == 201
    item = first.json()
    assert item["sort_order"] == 0
    assert item["is_done"] is False
    assert item["done_at"] is None
    second = client.post(
        f"/api/sub-projects/{sub['id']}/checklist", json={"title": "剪辑"}
    ).json()
    assert second["sort_order"] == 1

    done = client.patch(
        f"/api/checklist/{item['id']}",
        json={"revision": item["revision"], "is_done": True},
    ).json()
    assert done["is_done"] is True
    assert done["done_at"] is not None
    undone = client.patch(
        f"/api/checklist/{item['id']}",
        json={"revision": done["revision"], "is_done": False},
    ).json()
    assert undone["is_done"] is False
    assert undone["done_at"] is None

    renamed = client.patch(
        f"/api/checklist/{item['id']}",
        json={"revision": undone["revision"], "title": "改脚本"},
    ).json()
    assert renamed["title"] == "改脚本"
    assert (
        client.patch(
            f"/api/checklist/{item['id']}",
            json={"revision": renamed["revision"], "title": " "},
        ).status_code
        == 400
    )

    deleted = client.post(
        f"/api/checklist/{item['id']}/delete",
        json={"revision": renamed["revision"]},
    )
    assert deleted.status_code == 200
    assert deleted.json() == {"ok": True}
    assert (
        client.patch(
            f"/api/checklist/{item['id']}",
            json={"revision": renamed["revision"], "is_done": True},
        ).status_code
        == 404
    )
    remaining = client.get(f"/api/sub-projects/{sub['id']}").json()["checklist"]
    assert [entry["id"] for entry in remaining] == [second["id"]]


def test_checklist_reorder_and_no_activity_log(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    ids = [
        client.post(
            f"/api/sub-projects/{sub['id']}/checklist", json={"title": title}
        ).json()["id"]
        for title in ("一", "二", "三")
    ]

    mismatch = client.post(
        f"/api/sub-projects/{sub['id']}/checklist/reorder",
        json={"ordered_ids": ids[:2]},
    )
    assert mismatch.status_code == 400
    response = client.post(
        f"/api/sub-projects/{sub['id']}/checklist/reorder",
        json={
            "ordered_ids": [ids[2], ids[0], ids[1]],
            "expected_ordered_ids": ids,
        },
    )
    assert response.status_code == 200
    checklist = client.get(f"/api/sub-projects/{sub['id']}").json()["checklist"]
    assert [entry["id"] for entry in checklist] == [ids[2], ids[0], ids[1]]

    current = {entry["id"]: entry for entry in checklist}
    client.patch(
        f"/api/checklist/{ids[0]}",
        json={"revision": current[ids[0]]["revision"], "is_done": True},
    )
    client.post(
        f"/api/checklist/{ids[1]}/delete",
        json={"revision": current[ids[1]]["revision"]},
    )
    # Checklist operations never write the activity log.
    actions = [a for a, _ in _logs(settings, "sub_project_id", sub["id"])]
    assert actions == ["created"]


# ---------------------------------------------------------------------------
# Inbox → mother project conversion
# ---------------------------------------------------------------------------


def test_convert_pending_item_creates_mother_with_source_info(settings) -> None:
    client = _client(settings)
    item = client.post(
        "/api/inbox",
        json={
            "title": "拍一期评测",
            "first_reaction": "有点意思",
            "links": "https://a\nhttps://b",
        },
    ).json()["item"]
    response = client.post(
        f"/api/inbox/{item['id']}/convert", json={"category": "creation_spread"}
    )
    assert response.status_code == 201
    mother = response.json()["mother_project"]
    assert mother["name"] == "拍一期评测"
    assert mother["category"] == "creation_spread"
    assert mother["lifecycle"] == "unsorted"
    assert mother["source_info"] == (
        "来自收件箱（manual）\n第一反应：有点意思\n链接：https://a\nhttps://b"
    )

    row = _inbox_row(settings, item["id"])
    assert row["status"] == "converted"
    assert row["converted_via"] == "standard"
    assert row["converted_mother_project_id"] == mother["id"]
    item_actions = [a for a, _ in _logs(settings, "inbox_item_id", item["id"])]
    assert item_actions == ["created", "converted"]
    assert _logs(settings, "mother_project_id", mother["id"]) == [
        ("created", f"from inbox #{item['id']}")
    ]


def test_convert_without_optional_parts_has_short_source_info(settings) -> None:
    client = _client(settings)
    item = client.post("/api/inbox", json={"title": "光题目"}).json()["item"]
    mother = client.post(
        f"/api/inbox/{item['id']}/convert", json={"category": "personal"}
    ).json()["mother_project"]
    assert mother["source_info"] == "来自收件箱（manual）"


def test_convert_non_pending_returns_409(settings) -> None:
    client = _client(settings)
    converted = client.post("/api/inbox", json={"title": "已转化"}).json()["item"]
    client.post(
        f"/api/inbox/{converted['id']}/convert", json={"category": "personal"}
    )
    again = client.post(
        f"/api/inbox/{converted['id']}/convert", json={"category": "personal"}
    )
    assert again.status_code == 409

    discarded = client.post("/api/inbox", json={"title": "已丢弃"}).json()["item"]
    client.post(f"/api/inbox/{discarded['id']}/discard")
    response = client.post(
        f"/api/inbox/{discarded['id']}/convert", json={"category": "personal"}
    )
    assert response.status_code == 409
    assert client.post(
        "/api/inbox/9999/convert", json={"category": "personal"}
    ).status_code == 404


def test_convert_name_override_and_validation(settings) -> None:
    client = _client(settings)
    item = client.post("/api/inbox", json={"title": "原标题"}).json()["item"]
    bad_category = client.post(
        f"/api/inbox/{item['id']}/convert", json={"category": "nope"}
    )
    assert bad_category.status_code == 400
    blank_name = client.post(
        f"/api/inbox/{item['id']}/convert",
        json={"category": "personal", "name": "  "},
    )
    assert blank_name.status_code == 400
    assert _inbox_row(settings, item["id"])["status"] == "pending"

    mother = client.post(
        f"/api/inbox/{item['id']}/convert",
        json={"category": "personal", "name": "改个名"},
    ).json()["mother_project"]
    assert mother["name"] == "改个名"


# ---------------------------------------------------------------------------
# Fast track
# ---------------------------------------------------------------------------


def test_fast_track_from_inbox_creates_active_mother(settings) -> None:
    client = _client(settings)
    item = client.post(
        "/api/inbox", json={"title": "快点做", "first_reaction": "冲"}
    ).json()["item"]
    response = client.post(
        f"/api/inbox/{item['id']}/fast-track",
        json={"name": "快项目", "sub_type": "video"},
    )
    assert response.status_code == 201
    body = response.json()
    mother = body["mother_project"]
    sub = body["sub_project"]
    assert mother["name"] == "快项目"
    assert mother["category"] == "unclassified"
    assert mother["lifecycle"] == "active"  # linkage ran inside fast track
    assert mother["source_info"] == "来自收件箱（manual）\n第一反应：冲"
    assert sub["lifecycle"] == "active"
    assert sub["content_column"] == "special"
    assert [s["id"] for s in mother["subs"]] == [sub["id"]]

    row = _inbox_row(settings, item["id"])
    assert row["status"] == "converted"
    assert row["converted_via"] == "fast_track"
    assert row["converted_mother_project_id"] == mother["id"]
    mother_actions = [
        a for a, _ in _logs(settings, "mother_project_id", mother["id"])
    ]
    assert mother_actions == ["created", "auto_activated"]


def test_fast_track_into_existing_mother(settings) -> None:
    client = _client(settings)
    project = _create_project(
        client, name="已有母项目", default_column="ai_coding"
    )
    item = client.post("/api/inbox", json={"title": "挂进去"}).json()["item"]
    body = client.post(
        f"/api/inbox/{item['id']}/fast-track",
        json={
            "name": "挂靠子项目",
            "sub_type": "article",
            "mother_project_id": project["id"],
        },
    ).json()
    assert body["mother_project"]["id"] == project["id"]
    assert body["mother_project"]["lifecycle"] == "active"  # was unsorted
    assert body["sub_project"]["content_column"] == "ai_coding"
    # no second mother was created
    listing = client.get("/api/projects").json()
    assert len(listing["items"]) == 1


def test_fast_track_endpoint_defaults_to_active(settings) -> None:
    client = _client(settings)
    response = client.post(
        "/api/fast-track", json={"name": "直接建", "sub_type": "video"}
    )
    assert response.status_code == 201
    body = response.json()
    assert body["mother_project"]["lifecycle"] == "active"
    assert body["mother_project"]["source_info"] is None
    assert body["sub_project"]["lifecycle"] == "active"


def test_fast_track_candidate_keeps_mother_unsorted(settings) -> None:
    client = _client(settings)
    body = client.post(
        "/api/fast-track",
        json={"name": "备选", "sub_type": "video", "lifecycle": "candidate"},
    ).json()
    assert body["mother_project"]["lifecycle"] == "unsorted"
    assert body["sub_project"]["lifecycle"] == "candidate"
    bad = client.post(
        "/api/fast-track",
        json={"name": "x", "sub_type": "video", "lifecycle": "flying"},
    )
    assert bad.status_code == 400


def test_fast_track_missing_mother_rolls_back(settings) -> None:
    client = _client(settings)
    item = client.post("/api/inbox", json={"title": "别丢"}).json()["item"]
    response = client.post(
        f"/api/inbox/{item['id']}/fast-track",
        json={"name": "x", "sub_type": "video", "mother_project_id": 9999},
    )
    assert response.status_code == 404
    assert _inbox_row(settings, item["id"])["status"] == "pending"
    assert client.get("/api/projects").json()["items"] == []


# ---------------------------------------------------------------------------
# Remote mode: session + CSRF
# ---------------------------------------------------------------------------


def test_remote_project_get_requires_session(remote_settings) -> None:
    client = _client(remote_settings)
    assert client.get("/api/projects").status_code == 401


def test_remote_project_write_requires_csrf(remote_settings) -> None:
    client = _client(remote_settings)
    csrf_token = _login(client, "correct horse battery staple").json()[
        "csrf_token"
    ]
    missing = client.post(
        "/api/projects", json={"name": "远程", "category": "personal"}
    )
    assert missing.status_code == 403
    created = client.post(
        "/api/projects",
        json={"name": "远程", "category": "personal"},
        headers={"x-csrf-token": csrf_token},
    )
    assert created.status_code == 201
    assert created.json()["name"] == "远程"
