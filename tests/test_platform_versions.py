from __future__ import annotations

import re

from fastapi.testclient import TestClient

from studio.db import Database
from studio.web import create_app


UTC_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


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


def _create_pv(client, sub_id, platform="douyin", **extra) -> dict:
    response = client.post(
        f"/api/sub-projects/{sub_id}/platform-versions",
        json={"platform": platform, **extra},
    )
    assert response.status_code == 201
    return response.json()


def _set_status(client, pv_id, revision, status, **extra) -> dict:
    response = client.post(
        f"/api/platform-versions/{pv_id}/status",
        json={"revision": revision, "status": status, **extra},
    )
    assert response.status_code == 200, response.json()
    return response.json()


def _create_event(
    client,
    *,
    sub_id=None,
    mother_id=None,
    event_type="publish",
    title="发布事件",
    starts_at="2026-09-01T12:00:00Z",
) -> dict:
    payload = {
        "event_type": event_type,
        "title": title,
        "time_mode": "datetime",
        "starts_at": starts_at,
    }
    if sub_id is not None:
        payload["sub_project_id"] = sub_id
    if mother_id is not None:
        payload["mother_project_id"] = mother_id
    response = client.post("/api/events", json=payload)
    assert response.status_code == 201
    return response.json()


def _logs(settings, entity_id: int) -> list[tuple[str, str | None]]:
    database = Database(settings.paths.database_path)
    with database.connect() as connection:
        rows = connection.execute(
            """
            SELECT action, detail FROM activity_log
            WHERE platform_version_id = ? ORDER BY id ASC
            """,
            (entity_id,),
        ).fetchall()
    return [(row["action"], row["detail"]) for row in rows]


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------


def test_create_pv_requires_platform(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    missing = client.post(
        f"/api/sub-projects/{sub['id']}/platform-versions", json={}
    )
    assert missing.status_code == 400
    blank = client.post(
        f"/api/sub-projects/{sub['id']}/platform-versions",
        json={"platform": "   "},
    )
    assert blank.status_code == 400


def test_create_pv_missing_sub_or_deleted_mother_returns_404(settings) -> None:
    client = _client(settings)
    assert (
        client.post(
            "/api/sub-projects/9999/platform-versions",
            json={"platform": "douyin"},
        ).status_code
        == 404
    )
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    client.post(f"/api/projects/{project['id']}/delete", json={"revision": 1})
    response = client.post(
        f"/api/sub-projects/{sub['id']}/platform-versions",
        json={"platform": "douyin"},
    )
    assert response.status_code == 404


def test_create_pv_returns_draft_detail(settings) -> None:
    client = _client(settings)
    project = _create_project(client, name="母")
    sub = _create_sub(client, project["id"], name="子")
    bad_time = client.post(
        f"/api/sub-projects/{sub['id']}/platform-versions",
        json={"platform": "douyin", "publish_at": "2026-09-01 12:00"},
    )
    assert bad_time.status_code == 400

    detail = _create_pv(
        client,
        sub["id"],
        platform=" bilibili ",
        title="B站版",
        description="长版本",
        tags="ai,测评",
        publish_at="2026-09-01T12:00:00Z",
        diff_note="开头加30秒引入",
    )
    assert detail["platform"] == "bilibili"  # stripped
    assert detail["status"] == "draft"
    assert detail["title"] == "B站版"
    assert detail["description"] == "长版本"
    assert detail["tags"] == "ai,测评"
    assert detail["publish_at"] == "2026-09-01T12:00:00Z"
    assert detail["diff_note"] == "开头加30秒引入"
    assert detail["link"] is None
    assert detail["publish_note"] is None
    assert detail["metrics_note"] is None
    assert detail["revision"] == 1
    assert detail["sub_project_id"] == sub["id"]
    assert detail["sub"] == {
        "id": sub["id"],
        "name": "子",
        "sub_type": "video",
        "publish_intent": "undecided",
        "review_status": "none",
        "mother_id": project["id"],
        "mother_name": "母",
    }
    assert detail["linked_events"] == []
    assert _logs(settings, detail["id"]) == [("created", None)]


def test_get_pv_404_when_chain_soft_deleted(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    pv = _create_pv(client, sub["id"])
    assert client.get(f"/api/platform-versions/{pv['id']}").status_code == 200
    assert client.get("/api/platform-versions/9999").status_code == 404
    client.post(f"/api/projects/{project['id']}/delete", json={"revision": 1})
    assert client.get(f"/api/platform-versions/{pv['id']}").status_code == 404


# ---------------------------------------------------------------------------
# PATCH: CAS + field rules
# ---------------------------------------------------------------------------


def test_patch_pv_cas_and_404(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    pv = _create_pv(client, sub["id"])
    patched = client.patch(
        f"/api/platform-versions/{pv['id']}",
        json={"revision": 1, "title": "新标题", "link": "https://b23.tv/x"},
    )
    assert patched.status_code == 200
    body = patched.json()
    assert body["title"] == "新标题"
    assert body["link"] == "https://b23.tv/x"
    assert body["revision"] == 2

    stale = client.patch(
        f"/api/platform-versions/{pv['id']}",
        json={"revision": 1, "title": "过期"},
    )
    assert stale.status_code == 409
    assert (
        client.patch(
            "/api/platform-versions/9999", json={"revision": 1, "title": "x"}
        ).status_code
        == 404
    )
    actions = [a for a, _ in _logs(settings, pv["id"])]
    assert actions == ["created", "updated"]


def test_patch_pv_platform_blank_400_and_empty_strings_clear(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    pv = _create_pv(
        client,
        sub["id"],
        title="标题",
        tags="a,b",
        publish_at="2026-09-01T12:00:00Z",
        diff_note="差异",
    )
    assert (
        client.patch(
            f"/api/platform-versions/{pv['id']}",
            json={"revision": 1, "platform": "  "},
        ).status_code
        == 400
    )
    assert (
        client.patch(
            f"/api/platform-versions/{pv['id']}",
            json={"revision": 1, "publish_at": "next week"},
        ).status_code
        == 400
    )

    cleared = client.patch(
        f"/api/platform-versions/{pv['id']}",
        json={
            "revision": 1,
            "platform": "shipinhao",
            "title": "",
            "tags": "",
            "publish_at": "",
            "diff_note": "",
        },
    ).json()
    assert cleared["platform"] == "shipinhao"
    assert cleared["title"] is None
    assert cleared["tags"] is None
    assert cleared["publish_at"] is None
    assert cleared["diff_note"] is None
    assert cleared["revision"] == 2


def test_patch_metrics_note_editable_in_any_status(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    pv = _create_pv(client, sub["id"])
    in_draft = client.patch(
        f"/api/platform-versions/{pv['id']}",
        json={"revision": 1, "metrics_note": "草稿期先记一笔"},
    ).json()
    assert in_draft["metrics_note"] == "草稿期先记一笔"

    published = _set_status(
        client, pv["id"], in_draft["revision"], "published", link="https://v.douyin.com/x"
    )
    after_publish = client.patch(
        f"/api/platform-versions/{pv['id']}",
        json={"revision": published["revision"], "metrics_note": "首日1.2w播放"},
    ).json()
    assert after_publish["metrics_note"] == "首日1.2w播放"

    cancelled = _set_status(
        client, pv["id"], after_publish["revision"], "cancelled"
    )
    after_cancel = client.patch(
        f"/api/platform-versions/{pv['id']}",
        json={"revision": cancelled["revision"], "metrics_note": ""},
    ).json()
    assert after_cancel["metrics_note"] is None


# ---------------------------------------------------------------------------
# Status: publish link rule (PRD 7.4)
# ---------------------------------------------------------------------------


def test_publish_without_link_or_note_returns_400(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    pv = _create_pv(client, sub["id"])
    response = client.post(
        f"/api/platform-versions/{pv['id']}/status",
        json={"revision": 1, "status": "published"},
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "published requires link or publish_note"
    # failed validation leaves the row untouched
    detail = client.get(f"/api/platform-versions/{pv['id']}").json()
    assert detail["status"] == "draft"
    assert detail["revision"] == 1


def test_publish_with_body_link_defaults_publish_at_to_now(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    pv = _create_pv(client, sub["id"])
    body = _set_status(
        client, pv["id"], 1, "published", link="https://v.douyin.com/abc"
    )
    assert body["status"] == "published"
    assert body["link"] == "https://v.douyin.com/abc"
    assert body["publish_at"] is not None
    assert UTC_Z.match(body["publish_at"])
    assert body["revision"] == 2
    assert body["sub_review_status"] == "none"
    assert ("status_changed", "draft→published") in _logs(settings, pv["id"])


def test_publish_with_stored_link_needs_no_resend(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    pv = _create_pv(client, sub["id"])
    client.patch(
        f"/api/platform-versions/{pv['id']}",
        json={"revision": 1, "link": "https://b23.tv/xyz"},
    )
    body = _set_status(client, pv["id"], 2, "published")
    assert body["status"] == "published"
    assert body["link"] == "https://b23.tv/xyz"


def test_publish_with_publish_note_only(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    pv = _create_pv(client, sub["id"], platform="gongzhonghao")
    body = _set_status(
        client, pv["id"], 1, "published", publish_note="公众号后台已推送，无外链"
    )
    assert body["status"] == "published"
    assert body["link"] is None
    assert body["publish_note"] == "公众号后台已推送，无外链"


def test_publish_with_explicit_publish_at(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    pv = _create_pv(client, sub["id"])
    invalid = client.post(
        f"/api/platform-versions/{pv['id']}/status",
        json={
            "revision": 1,
            "status": "published",
            "link": "https://x",
            "publish_at": "2026-09-01T12:00:00+08:00",
        },
    )
    assert invalid.status_code == 400
    body = _set_status(
        client,
        pv["id"],
        1,
        "published",
        link="https://x",
        publish_at="2026-08-01T02:30:00Z",
    )
    assert body["publish_at"] == "2026-08-01T02:30:00Z"


# ---------------------------------------------------------------------------
# Status: scheduled
# ---------------------------------------------------------------------------


def test_scheduled_requires_publish_at(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    pv = _create_pv(client, sub["id"])
    response = client.post(
        f"/api/platform-versions/{pv['id']}/status",
        json={"revision": 1, "status": "scheduled"},
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "scheduled requires publish_at"

    body = _set_status(
        client, pv["id"], 1, "scheduled", publish_at="2026-09-10T04:00:00Z"
    )
    assert body["status"] == "scheduled"
    assert body["publish_at"] == "2026-09-10T04:00:00Z"


def test_scheduled_uses_stored_publish_at_when_not_resent(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    pv = _create_pv(client, sub["id"], publish_at="2026-09-10T04:00:00Z")
    body = _set_status(client, pv["id"], 1, "scheduled")
    assert body["status"] == "scheduled"
    assert body["publish_at"] == "2026-09-10T04:00:00Z"


# ---------------------------------------------------------------------------
# Status: idempotency, draft rollback, cancelled, CAS
# ---------------------------------------------------------------------------


def test_same_status_is_idempotent_without_log(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    pv = _create_pv(client, sub["id"])
    body = _set_status(client, pv["id"], 1, "draft")
    assert body["status"] == "draft"
    assert body["revision"] == 1  # no write
    assert body["sub_review_status"] == "none"
    actions = [a for a, _ in _logs(settings, pv["id"])]
    assert actions == ["created"]


def test_back_to_draft_keeps_publish_fields(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    pv = _create_pv(client, sub["id"])
    published = _set_status(
        client,
        pv["id"],
        1,
        "published",
        link="https://v.douyin.com/keep",
        publish_note="备用凭据",
    )
    rolled_back = _set_status(client, pv["id"], published["revision"], "draft")
    assert rolled_back["status"] == "draft"
    assert rolled_back["link"] == "https://v.douyin.com/keep"
    assert rolled_back["publish_note"] == "备用凭据"
    assert rolled_back["publish_at"] == published["publish_at"]
    # stored link still satisfies the publish rule on the second pass
    republished = _set_status(
        client, pv["id"], rolled_back["revision"], "published"
    )
    assert republished["status"] == "published"
    assert ("status_changed", "published→draft") in _logs(settings, pv["id"])


def test_status_validation_cas_and_cancelled(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    pv = _create_pv(client, sub["id"])
    assert (
        client.post(
            f"/api/platform-versions/{pv['id']}/status",
            json={"revision": 1, "status": "flying"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/platform-versions/9999/status",
            json={"revision": 1, "status": "cancelled"},
        ).status_code
        == 404
    )
    stale = client.post(
        f"/api/platform-versions/{pv['id']}/status",
        json={"revision": 99, "status": "cancelled"},
    )
    assert stale.status_code == 409

    cancelled = _set_status(client, pv["id"], 1, "cancelled")
    assert cancelled["status"] == "cancelled"
    assert ("status_changed", "draft→cancelled") in _logs(settings, pv["id"])


# ---------------------------------------------------------------------------
# Derived publish progress (five values) on get_sub_project
# ---------------------------------------------------------------------------


def test_publish_progress_five_values(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    url = f"/api/sub-projects/{sub['id']}"

    # no platform versions at all
    detail = client.get(url).json()
    assert detail["platform_versions"] == []
    assert detail["publish_progress"] == "none"

    # all draft
    first = _create_pv(client, sub["id"], platform="douyin")
    second = _create_pv(client, sub["id"], platform="bilibili")
    assert client.get(url).json()["publish_progress"] == "unpublished"

    # scheduled present, no published
    _set_status(
        client, second["id"], 1, "scheduled", publish_at="2026-09-10T04:00:00Z"
    )
    assert client.get(url).json()["publish_progress"] == "scheduled"

    # some published, not all
    _set_status(client, first["id"], 1, "published", link="https://a")
    assert client.get(url).json()["publish_progress"] == "partial_published"

    # all published
    _set_status(client, second["id"], 2, "published", link="https://b")
    assert client.get(url).json()["publish_progress"] == "all_published"


def test_publish_progress_ignores_cancelled(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    url = f"/api/sub-projects/{sub['id']}"
    kept = _create_pv(client, sub["id"], platform="douyin")
    dropped = _create_pv(client, sub["id"], platform="xiaohongshu")
    _set_status(client, dropped["id"], 1, "cancelled")
    _set_status(client, kept["id"], 1, "published", link="https://a")
    # one cancelled + one published → all_published
    assert client.get(url).json()["publish_progress"] == "all_published"

    # only cancelled left → planned set empty → none
    other_sub = _create_sub(client, project["id"], name="另一个")
    only = _create_pv(client, other_sub["id"])
    _set_status(client, only["id"], 1, "cancelled")
    other = client.get(f"/api/sub-projects/{other_sub['id']}").json()
    assert other["publish_progress"] == "none"
    assert len(other["platform_versions"]) == 1  # list still shows it


def test_get_sub_project_block_shape_and_old_keys_unchanged(settings) -> None:
    client = _client(settings)
    project = _create_project(client, name="母", default_column="ai_hotspot")
    sub = _create_sub(client, project["id"], goal="发出去")
    client.post(
        f"/api/sub-projects/{sub['id']}/checklist", json={"title": "写脚本"}
    )
    first = _create_pv(client, sub["id"], platform="douyin", title="抖音版")
    second = _create_pv(client, sub["id"], platform="bilibili")

    detail = client.get(f"/api/sub-projects/{sub['id']}").json()
    # pre-existing keys stay exactly as before (regression guard)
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
    # new block: created_at ASC, id ASC with the locked summary shape
    assert [entry["id"] for entry in detail["platform_versions"]] == [
        first["id"],
        second["id"],
    ]
    assert detail["platform_versions"][0] == {
        "id": first["id"],
        "platform": "douyin",
        "status": "draft",
        "title": "抖音版",
        "publish_at": None,
        "link": None,
        "revision": 1,
        "updated_at": first["updated_at"],
    }
    assert detail["publish_progress"] == "unpublished"

    # the mother detail's subs list stays lightweight
    mother = client.get(f"/api/projects/{project['id']}").json()
    assert "platform_versions" not in mother["subs"][0]
    assert "publish_progress" not in mother["subs"][0]


# ---------------------------------------------------------------------------
# Event association (PRD 2.4 / 5.2)
# ---------------------------------------------------------------------------


def test_link_event_validations(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    other_sub = _create_sub(client, project["id"], name="别的子项目")
    pv = _create_pv(client, sub["id"])

    foreign = _create_event(client, sub_id=other_sub["id"])
    cross = client.post(
        f"/api/platform-versions/{pv['id']}/link-event",
        json={"event_id": foreign["id"]},
    )
    assert cross.status_code == 400
    assert cross.json()["detail"] == "event must belong to the same sub-project"

    direct = _create_event(
        client, mother_id=project["id"], event_type="execution"
    )
    mother_owned = client.post(
        f"/api/platform-versions/{pv['id']}/link-event",
        json={"event_id": direct["id"]},
    )
    assert mother_owned.status_code == 400

    assert (
        client.post(
            f"/api/platform-versions/{pv['id']}/link-event",
            json={"event_id": 9999},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/platform-versions/{pv['id']}/link-event", json={}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/platform-versions/9999/link-event", json={"event_id": 1}
        ).status_code
        == 404
    )


def test_link_event_success_idempotent_and_detail_consistent(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    pv = _create_pv(client, sub["id"])
    event = _create_event(client, sub_id=sub["id"])

    linked = client.post(
        f"/api/platform-versions/{pv['id']}/link-event",
        json={"event_id": event["id"]},
    )
    assert linked.status_code == 201
    body = linked.json()
    assert body == {
        "linked_events": [
            {
                "id": event["id"],
                "title": "发布事件",
                "event_type": "publish",
                "status": "planned",
                "time_mode": "datetime",
                "starts_at": "2026-09-01T12:00:00Z",
                "local_date": None,
                "timezone": "Asia/Shanghai",
                "fuzzy_type": None,
                "fuzzy_anchor": None,
            }
        ]
    }

    again = client.post(
        f"/api/platform-versions/{pv['id']}/link-event",
        json={"event_id": event["id"]},
    )
    assert again.status_code == 200  # idempotent
    assert again.json() == body

    detail = client.get(f"/api/platform-versions/{pv['id']}").json()
    assert detail["linked_events"] == body["linked_events"]


def test_unlink_event_is_idempotent(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    pv = _create_pv(client, sub["id"])
    event = _create_event(client, sub_id=sub["id"])
    client.post(
        f"/api/platform-versions/{pv['id']}/link-event",
        json={"event_id": event["id"]},
    )

    unlinked = client.post(
        f"/api/platform-versions/{pv['id']}/unlink-event",
        json={"event_id": event["id"]},
    )
    assert unlinked.status_code == 200
    assert unlinked.json() == {"linked_events": []}

    again = client.post(
        f"/api/platform-versions/{pv['id']}/unlink-event",
        json={"event_id": event["id"]},
    )
    assert again.status_code == 200
    assert again.json() == {"linked_events": []}
    assert client.get(
        f"/api/platform-versions/{pv['id']}"
    ).json()["linked_events"] == []


# ---------------------------------------------------------------------------
# Remote mode: session + CSRF
# ---------------------------------------------------------------------------


def test_remote_pv_get_requires_session(remote_settings) -> None:
    client = _client(remote_settings)
    assert client.get("/api/platform-versions/1").status_code == 401


def test_remote_pv_write_requires_csrf(remote_settings) -> None:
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
        json={"name": "子", "sub_type": "video"},
        headers=headers,
    ).json()

    missing = client.post(
        f"/api/sub-projects/{sub['id']}/platform-versions",
        json={"platform": "douyin"},
    )
    assert missing.status_code == 403
    created = client.post(
        f"/api/sub-projects/{sub['id']}/platform-versions",
        json={"platform": "douyin"},
        headers=headers,
    )
    assert created.status_code == 201
    assert created.json()["platform"] == "douyin"
