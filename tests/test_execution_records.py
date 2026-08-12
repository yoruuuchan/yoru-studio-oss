from __future__ import annotations

import re

from fastapi.testclient import TestClient

from studio.db import Database
from studio.web import create_app


UTC_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

DETAIL_KEYS = {
    "id",
    "mother_project_id",
    "sub_project_id",
    "record_type",
    "title",
    "planned_note",
    "actual_at",
    "actual_note",
    "location",
    "weather",
    "network",
    "equipment",
    "tools",
    "people",
    "props",
    "preparation",
    "result",
    "problems_next",
    "revision",
    "created_at",
    "updated_at",
    "linked_events",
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


def _create_record(client, project_id, record_type="主拍", **extra) -> dict:
    response = client.post(
        f"/api/projects/{project_id}/execution-records",
        json={"record_type": record_type, **extra},
    )
    assert response.status_code == 201, response.json()
    return response.json()


def _create_sub_record(client, sub_id, record_type="录屏", **extra) -> dict:
    response = client.post(
        f"/api/sub-projects/{sub_id}/execution-records",
        json={"record_type": record_type, **extra},
    )
    assert response.status_code == 201, response.json()
    return response.json()


def _create_event(
    client,
    *,
    sub_id=None,
    mother_id=None,
    event_type="execution",
    title="拍摄事件",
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


def _logs(settings, record_id: int) -> list[tuple[str, str | None]]:
    database = Database(settings.paths.database_path)
    with database.connect() as connection:
        rows = connection.execute(
            """
            SELECT action, detail FROM activity_log
            WHERE execution_record_id = ? ORDER BY id ASC
            """,
            (record_id,),
        ).fetchall()
    return [(row["action"], row["detail"]) for row in rows]


def _owner_logs(
    settings, *, mother_project_id=None, sub_project_id=None
) -> list[tuple[str, str | None]]:
    column = "mother_project_id" if mother_project_id else "sub_project_id"
    owner_id = mother_project_id or sub_project_id
    database = Database(settings.paths.database_path)
    with database.connect() as connection:
        rows = connection.execute(
            f"""
            SELECT action, detail FROM activity_log
            WHERE {column} = ? ORDER BY id ASC
            """,
            (owner_id,),
        ).fetchall()
    return [(row["action"], row["detail"]) for row in rows]


def _associations(settings, record_id: int) -> list[int]:
    database = Database(settings.paths.database_path)
    with database.connect() as connection:
        rows = connection.execute(
            """
            SELECT event_id FROM event_execution_records
            WHERE execution_record_id = ? ORDER BY event_id ASC
            """,
            (record_id,),
        ).fetchall()
    return [row["event_id"] for row in rows]


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------


def test_create_record_on_mother_returns_detail(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    detail = _create_record(
        client,
        project["id"],
        record_type="  主拍  ",
        title="第一次外拍",
        planned_note="下周末，等设备到货",
        location="东湖",
        equipment="FX3 + 稳定器",
        preparation="电池全充",
    )
    assert set(detail) == DETAIL_KEYS
    assert detail["record_type"] == "主拍"  # stripped
    assert detail["mother_project_id"] == project["id"]
    assert detail["sub_project_id"] is None
    assert detail["title"] == "第一次外拍"
    assert detail["planned_note"] == "下周末，等设备到货"
    assert detail["location"] == "东湖"
    assert detail["equipment"] == "FX3 + 稳定器"
    assert detail["preparation"] == "电池全充"
    # everything not supplied defaults to NULL
    assert detail["actual_at"] is None
    assert detail["actual_note"] is None
    assert detail["weather"] is None
    assert detail["network"] is None
    assert detail["tools"] is None
    assert detail["people"] is None
    assert detail["props"] is None
    assert detail["result"] is None
    assert detail["problems_next"] is None
    assert detail["revision"] == 1
    assert detail["linked_events"] == []
    assert _logs(settings, detail["id"]) == [("created", None)]


def test_create_record_on_sub(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    detail = _create_sub_record(client, sub["id"], record_type="录屏")
    assert detail["sub_project_id"] == sub["id"]
    assert detail["mother_project_id"] is None
    assert detail["record_type"] == "录屏"
    assert detail["revision"] == 1
    assert client.get(
        f"/api/execution-records/{detail['id']}"
    ).json() == detail


def test_create_record_requires_record_type(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    for url in (
        f"/api/projects/{project['id']}/execution-records",
        f"/api/sub-projects/{sub['id']}/execution-records",
    ):
        assert client.post(url, json={}).status_code == 400
        assert (
            client.post(url, json={"record_type": "   "}).status_code == 400
        )
        assert (
            client.post(
                url, json={"record_type": "拍" * 101}
            ).status_code
            == 400
        )


def test_create_record_missing_or_deleted_owner_returns_404(settings) -> None:
    client = _client(settings)
    assert (
        client.post(
            "/api/projects/9999/execution-records", json={"record_type": "主拍"}
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/sub-projects/9999/execution-records",
            json={"record_type": "主拍"},
        ).status_code
        == 404
    )
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    client.post(f"/api/projects/{project['id']}/delete", json={"revision": 1})
    assert (
        client.post(
            f"/api/projects/{project['id']}/execution-records",
            json={"record_type": "主拍"},
        ).status_code
        == 404
    )
    # the sub itself is untouched, but its mother is gone
    assert (
        client.post(
            f"/api/sub-projects/{sub['id']}/execution-records",
            json={"record_type": "主拍"},
        ).status_code
        == 404
    )


def test_archived_mother_still_serves_its_records(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    record = _create_record(client, project["id"])
    detail = client.get(f"/api/projects/{project['id']}").json()
    client.post(
        f"/api/projects/{project['id']}/lifecycle",
        json={"revision": detail["revision"], "lifecycle": "archived"},
    )
    # lifecycle never hides execution records, only soft-delete does
    assert client.get(f"/api/execution-records/{record['id']}").status_code == 200
    listed = client.get(
        f"/api/projects/{project['id']}/execution-records"
    ).json()
    assert [item["id"] for item in listed["items"]] == [record["id"]]


# ---------------------------------------------------------------------------
# Field validation
# ---------------------------------------------------------------------------


def test_result_must_be_one_of_four_values(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    bad = client.post(
        f"/api/projects/{project['id']}/execution-records",
        json={"record_type": "主拍", "result": "done"},
    )
    assert bad.status_code == 400
    for value in ("completed", "partial", "failed", "cancelled"):
        detail = _create_record(client, project["id"], result=value)
        assert detail["result"] == value
    # empty string is "no result", not an invalid one
    assert _create_record(client, project["id"], result="")["result"] is None


def test_actual_at_must_be_utc_z_instant(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    for bad_value in ("2026-08-07", "2026-08-07T10:00:00+00:00", "上周三"):
        response = client.post(
            f"/api/projects/{project['id']}/execution-records",
            json={"record_type": "主拍", "actual_at": bad_value},
        )
        assert response.status_code == 400, bad_value
    detail = _create_record(client, project["id"], actual_at="2026-08-07T10:00:00Z")
    assert detail["actual_at"] == "2026-08-07T10:00:00Z"


def test_stored_timestamps_are_z_suffixed(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    detail = _create_record(client, project["id"])
    assert UTC_Z.match(detail["created_at"])
    assert UTC_Z.match(detail["updated_at"])
    patched = client.patch(
        f"/api/execution-records/{detail['id']}",
        json={"revision": 1, "actual_note": "拍了三条"},
    ).json()
    assert UTC_Z.match(patched["created_at"])
    assert UTC_Z.match(patched["updated_at"])


# ---------------------------------------------------------------------------
# PATCH: CAS + field rules
# ---------------------------------------------------------------------------


def test_patch_record_cas_and_404(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    record = _create_record(client, project["id"])
    patched = client.patch(
        f"/api/execution-records/{record['id']}",
        json={"revision": 1, "result": "partial", "problems_next": "补一条空镜"},
    )
    assert patched.status_code == 200
    body = patched.json()
    assert body["result"] == "partial"
    assert body["problems_next"] == "补一条空镜"
    assert body["revision"] == 2

    stale = client.patch(
        f"/api/execution-records/{record['id']}",
        json={"revision": 1, "actual_note": "过期"},
    )
    assert stale.status_code == 409
    assert stale.json()["detail"] == "revision conflict"
    # 404 wins over 409: a missing record never reaches the CAS check
    missing = client.patch(
        "/api/execution-records/9999", json={"revision": 99, "title": "x"}
    )
    assert missing.status_code == 404
    assert [action for action, _ in _logs(settings, record["id"])] == [
        "created",
        "updated",
    ]


def test_patch_absent_keys_untouched_and_empty_strings_clear(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    record = _create_record(
        client,
        project["id"],
        title="外拍",
        planned_note="周六上午",
        actual_at="2026-08-07T10:00:00Z",
        weather="晴",
        result="completed",
    )
    untouched = client.patch(
        f"/api/execution-records/{record['id']}",
        json={"revision": 1, "weather": "多云"},
    ).json()
    assert untouched["weather"] == "多云"
    assert untouched["title"] == "外拍"
    assert untouched["planned_note"] == "周六上午"
    assert untouched["actual_at"] == "2026-08-07T10:00:00Z"
    assert untouched["result"] == "completed"

    cleared = client.patch(
        f"/api/execution-records/{record['id']}",
        json={
            "revision": 2,
            "title": "",
            "planned_note": "",
            "actual_at": "",
            "result": "",
        },
    ).json()
    assert cleared["title"] is None
    assert cleared["planned_note"] is None
    assert cleared["actual_at"] is None
    assert cleared["result"] is None
    assert cleared["weather"] == "多云"
    assert cleared["revision"] == 3

    # record_type can be changed but never cleared
    assert (
        client.patch(
            f"/api/execution-records/{record['id']}",
            json={"revision": 3, "record_type": ""},
        ).status_code
        == 400
    )
    assert (
        client.patch(
            f"/api/execution-records/{record['id']}",
            json={"revision": 3, "actual_at": "2026-08-07"},
        ).status_code
        == 400
    )
    renamed = client.patch(
        f"/api/execution-records/{record['id']}",
        json={"revision": 3, "record_type": " 补拍 "},
    ).json()
    assert renamed["record_type"] == "补拍"


# ---------------------------------------------------------------------------
# List
# ---------------------------------------------------------------------------


def test_list_records_per_owner_in_creation_order(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    other = _create_project(client, name="别的母项目")
    first = _create_record(client, project["id"], record_type="主拍")
    second = _create_record(client, project["id"], record_type="补拍")
    sub_record = _create_sub_record(client, sub["id"])
    _create_record(client, other["id"])

    mother_items = client.get(
        f"/api/projects/{project['id']}/execution-records"
    ).json()["items"]
    assert [item["id"] for item in mother_items] == [
        first["id"],
        second["id"],
    ]
    assert set(mother_items[0]) == DETAIL_KEYS

    sub_items = client.get(
        f"/api/sub-projects/{sub['id']}/execution-records"
    ).json()["items"]
    assert [item["id"] for item in sub_items] == [sub_record["id"]]

    assert (
        client.get("/api/projects/9999/execution-records").status_code == 404
    )
    assert (
        client.get("/api/sub-projects/9999/execution-records").status_code
        == 404
    )
    client.post(f"/api/projects/{project['id']}/delete", json={"revision": 1})
    assert (
        client.get(
            f"/api/projects/{project['id']}/execution-records"
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/sub-projects/{sub['id']}/execution-records"
        ).status_code
        == 404
    )


# ---------------------------------------------------------------------------
# Delete (hard)
# ---------------------------------------------------------------------------


def test_delete_record_is_hard_and_logs_on_owner(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    record = _create_record(client, project["id"], title="外拍第一天")

    stale = client.post(
        f"/api/execution-records/{record['id']}/delete", json={"revision": 99}
    )
    assert stale.status_code == 409
    assert stale.json()["detail"] == "revision conflict"
    # the rolled-back attempt left no owner log behind
    assert _owner_logs(settings, mother_project_id=project["id"]) == [
        ("created", None)
    ]

    deleted = client.post(
        f"/api/execution-records/{record['id']}/delete", json={"revision": 1}
    )
    assert deleted.status_code == 200
    assert deleted.json() == {"ok": True}
    assert client.get(f"/api/execution-records/{record['id']}").status_code == 404
    assert (
        client.post(
            f"/api/execution-records/{record['id']}/delete",
            json={"revision": 1},
        ).status_code
        == 404
    )
    assert (
        client.get(f"/api/projects/{project['id']}/execution-records").json()
        == {"items": []}
    )
    assert _owner_logs(settings, mother_project_id=project["id"]) == [
        ("created", None),
        ("execution_record_deleted", "主拍 · 外拍第一天"),
    ]
    # the record's own log rows cascaded away with it
    assert _logs(settings, record["id"]) == []


def test_delete_sub_record_logs_record_type_without_title(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    record = _create_sub_record(client, sub["id"], record_type="测试")
    assert (
        client.post(
            f"/api/execution-records/{record['id']}/delete",
            json={"revision": 1},
        ).status_code
        == 200
    )
    assert (
        "execution_record_deleted",
        "测试",
    ) in _owner_logs(settings, sub_project_id=sub["id"])


# ---------------------------------------------------------------------------
# Event association (PRD 6.3 / 6.4)
# ---------------------------------------------------------------------------


def test_link_event_validations(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    other = _create_project(client, name="别的母项目")
    record = _create_record(client, project["id"])

    # a sub event on the record's own mother is still a different entity
    sub_event = _create_event(client, sub_id=sub["id"])
    cross = client.post(
        f"/api/execution-records/{record['id']}/link-event",
        json={"event_id": sub_event["id"]},
    )
    assert cross.status_code == 400
    assert cross.json()["detail"] == "event must belong to the same project"

    foreign = _create_event(client, mother_id=other["id"])
    assert (
        client.post(
            f"/api/execution-records/{record['id']}/link-event",
            json={"event_id": foreign["id"]},
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"/api/execution-records/{record['id']}/link-event",
            json={"event_id": 9999},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/execution-records/{record['id']}/link-event", json={}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/execution-records/9999/link-event", json={"event_id": 1}
        ).status_code
        == 404
    )


def test_link_event_success_idempotent_and_detail_consistent(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    record = _create_record(client, project["id"])
    event = _create_event(client, mother_id=project["id"])

    linked = client.post(
        f"/api/execution-records/{record['id']}/link-event",
        json={"event_id": event["id"]},
    )
    assert linked.status_code == 201
    body = linked.json()
    assert body == {
        "linked_events": [
            {
                "id": event["id"],
                "title": "拍摄事件",
                "event_type": "execution",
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
        f"/api/execution-records/{record['id']}/link-event",
        json={"event_id": event["id"]},
    )
    assert again.status_code == 200  # idempotent
    assert again.json() == body

    detail = client.get(f"/api/execution-records/{record['id']}").json()
    assert detail["linked_events"] == body["linked_events"]
    assert detail["revision"] == 1  # linking never bumps the record
    listed = client.get(
        f"/api/projects/{project['id']}/execution-records"
    ).json()["items"]
    assert listed[0]["linked_events"] == body["linked_events"]


def test_link_event_on_sub_record(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    sub = _create_sub(client, project["id"])
    record = _create_sub_record(client, sub["id"])
    mother_event = _create_event(client, mother_id=project["id"])
    assert (
        client.post(
            f"/api/execution-records/{record['id']}/link-event",
            json={"event_id": mother_event["id"]},
        ).status_code
        == 400
    )
    sub_event = _create_event(client, sub_id=sub["id"])
    assert (
        client.post(
            f"/api/execution-records/{record['id']}/link-event",
            json={"event_id": sub_event["id"]},
        ).status_code
        == 201
    )


def test_unlink_event_is_idempotent(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    record = _create_record(client, project["id"])
    event = _create_event(client, mother_id=project["id"])
    client.post(
        f"/api/execution-records/{record['id']}/link-event",
        json={"event_id": event["id"]},
    )

    unlinked = client.post(
        f"/api/execution-records/{record['id']}/unlink-event",
        json={"event_id": event["id"]},
    )
    assert unlinked.status_code == 200
    assert unlinked.json() == {"linked_events": []}

    again = client.post(
        f"/api/execution-records/{record['id']}/unlink-event",
        json={"event_id": event["id"]},
    )
    assert again.status_code == 200
    assert again.json() == {"linked_events": []}
    assert (
        client.get(f"/api/execution-records/{record['id']}").json()[
            "linked_events"
        ]
        == []
    )


def test_deleting_record_removes_associations(settings) -> None:
    client = _client(settings)
    project = _create_project(client)
    record = _create_record(client, project["id"])
    event = _create_event(client, mother_id=project["id"])
    client.post(
        f"/api/execution-records/{record['id']}/link-event",
        json={"event_id": event["id"]},
    )
    assert _associations(settings, record["id"]) == [event["id"]]

    client.post(
        f"/api/execution-records/{record['id']}/delete", json={"revision": 1}
    )
    assert _associations(settings, record["id"]) == []
    # the event itself survives its record
    assert client.get(f"/api/events/{event['id']}").status_code == 200


# ---------------------------------------------------------------------------
# Remote mode: session + CSRF
# ---------------------------------------------------------------------------


def test_remote_record_get_requires_session(remote_settings) -> None:
    client = _client(remote_settings)
    assert client.get("/api/execution-records/1").status_code == 401


def test_remote_record_write_requires_csrf(remote_settings) -> None:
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

    missing = client.post(
        f"/api/projects/{project['id']}/execution-records",
        json={"record_type": "主拍"},
    )
    assert missing.status_code == 403
    created = client.post(
        f"/api/projects/{project['id']}/execution-records",
        json={"record_type": "主拍"},
        headers=headers,
    )
    assert created.status_code == 201
    assert created.json()["record_type"] == "主拍"
