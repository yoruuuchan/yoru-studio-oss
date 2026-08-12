from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from studio.db import Database
from studio.timefmt import iso_z
from studio.web import create_app


SH = ZoneInfo("Asia/Shanghai")


def _client(settings) -> TestClient:
    return TestClient(create_app(settings), base_url="https://testserver")


def _login(client: TestClient, password: str):
    csrf = client.get("/api/auth/login-csrf").json()["csrf"]
    return client.post(
        "/api/auth/login", json={"password": password, "csrf": csrf}
    )


def _db(settings) -> Database:
    return Database(settings.paths.database_path)


def _sh_today() -> date:
    return datetime.now(SH).date()


def _d(value: date) -> str:
    return value.strftime("%Y-%m-%d")


def _sh_utc(day: date, hour: int = 9, minute: int = 0) -> str:
    # A local wall-clock moment in Asia/Shanghai rendered as the stored UTC
    # string (09:00 CST == 01:00 UTC; no DST in China).
    return iso_z(datetime.combine(day, time(hour, minute), tzinfo=SH))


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


def _activate_sub(client, sub: dict) -> dict:
    response = client.post(
        f"/api/sub-projects/{sub['id']}/lifecycle",
        json={"revision": sub["revision"], "lifecycle": "active"},
    )
    assert response.status_code == 200
    return response.json()


def _create_event(client, **payload) -> dict:
    response = client.post("/api/events", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _event_logs(settings, event_id: int) -> list[tuple[str, str | None]]:
    database = _db(settings)
    with database.connect() as connection:
        rows = connection.execute(
            """
            SELECT action, detail FROM activity_log
            WHERE schedule_event_id = ? ORDER BY id ASC
            """,
            (event_id,),
        ).fetchall()
    return [(row["action"], row["detail"]) for row in rows]


# ---------------------------------------------------------------------------
# 1. Tri-state creation + CHECK-backed validation
# ---------------------------------------------------------------------------


def test_create_datetime_event(settings) -> None:
    client = _client(settings)
    mother = _create_project(client, name="出海计划")
    starts = iso_z(datetime.now(UTC) + timedelta(days=5))
    detail = _create_event(
        client,
        event_type="execution",
        title="拍摄",
        mother_project_id=mother["id"],
        time_mode="datetime",
        starts_at=starts,
        note="记得带备用电池",
    )
    assert detail["time_mode"] == "datetime"
    assert detail["starts_at"] == starts
    assert detail["local_date"] is None
    assert detail["timezone"] == "Asia/Shanghai"
    assert detail["status"] == "planned"
    assert detail["is_overdue"] is False
    assert detail["is_hard"] is None
    assert detail["note"] == "记得带备用电池"
    assert detail["revision"] == 1
    assert detail["owner"] == {
        "kind": "mother",
        "id": mother["id"],
        "name": "出海计划",
    }
    assert detail["reminders"] == []
    assert detail["superseded_by_id"] is None
    assert _event_logs(settings, detail["id"]) == [("created", None)]


def test_create_all_day_event_on_sub(settings) -> None:
    client = _client(settings)
    mother = _create_project(client)
    sub = _create_sub(client, mother["id"], name="第一支视频")
    day = _d(_sh_today() + timedelta(days=9))
    detail = _create_event(
        client,
        event_type="publish",
        title="全平台发布",
        sub_project_id=sub["id"],
        time_mode="all_day",
        local_date=day,
        timezone="Asia/Tokyo",
    )
    assert detail["time_mode"] == "all_day"
    assert detail["local_date"] == day
    assert detail["starts_at"] is None
    assert detail["timezone"] == "Asia/Tokyo"
    assert detail["owner"] == {
        "kind": "sub",
        "id": sub["id"],
        "name": "第一支视频",
        "mother_id": mother["id"],
        "mother_name": mother["name"],
    }


def test_create_fuzzy_event(settings) -> None:
    client = _client(settings)
    mother = _create_project(client)
    detail = _create_event(
        client,
        event_type="review",
        title="月度复盘",
        mother_project_id=mother["id"],
        time_mode="fuzzy",
        fuzzy_type="month",
        fuzzy_anchor="2030-06-01",
    )
    assert detail["time_mode"] == "fuzzy"
    assert detail["fuzzy_type"] == "month"
    assert detail["fuzzy_anchor"] == "2030-06-01"
    assert detail["starts_at"] is None
    assert detail["local_date"] is None
    assert detail["is_overdue"] is False


def test_create_deadline_fields(settings) -> None:
    client = _client(settings)
    mother = _create_project(client)
    hard = _create_event(
        client,
        event_type="deadline",
        title="活动截稿",
        mother_project_id=mother["id"],
        time_mode="all_day",
        local_date="2030-06-20",
        is_hard=True,
        deadline_type="平台活动",
        deadline_reason="活动报名要求",
        consequence_note="错过就没有流量扶持",
    )
    assert hard["is_hard"] is True
    assert hard["deadline_type"] == "平台活动"
    assert hard["deadline_reason"] == "活动报名要求"
    assert hard["consequence_note"] == "错过就没有流量扶持"
    # is_hard defaults to soft (0) when omitted.
    soft = _create_event(
        client,
        event_type="deadline",
        title="自定目标",
        mother_project_id=mother["id"],
        time_mode="all_day",
        local_date="2030-06-25",
    )
    assert soft["is_hard"] is False


def test_create_validation_errors(settings) -> None:
    client = _client(settings)
    mother = _create_project(client)
    base = {
        "event_type": "execution",
        "title": "测试",
        "mother_project_id": mother["id"],
    }

    def _post(**overrides):
        return client.post("/api/events", json={**base, **overrides})

    # Missing per-mode time fields.
    assert _post(time_mode="datetime").status_code == 400
    assert _post(time_mode="all_day").status_code == 400
    assert _post(time_mode="fuzzy", fuzzy_type="week").status_code == 400
    assert _post(time_mode="soon").status_code == 400
    # Format checks: local dates are YYYY-MM-DD, instants are UTC "Z".
    assert _post(time_mode="all_day", local_date="2030/06/20").status_code == 400
    assert (
        _post(time_mode="datetime", starts_at="2030-06-20 10:00:00").status_code
        == 400
    )
    assert (
        _post(
            time_mode="datetime", starts_at="2030-06-20T10:00:00+00:00"
        ).status_code
        == 400
    )
    # Timezone must resolve through zoneinfo.
    assert (
        _post(
            time_mode="all_day", local_date="2030-06-20", timezone="Mars/Olympus"
        ).status_code
        == 400
    )
    # Ownership XOR.
    payload = {
        "event_type": "execution",
        "title": "x",
        "time_mode": "all_day",
        "local_date": "2030-06-20",
    }
    assert client.post("/api/events", json=payload).status_code == 400
    assert (
        client.post(
            "/api/events",
            json={**payload, "mother_project_id": 1, "sub_project_id": 1},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/events", json={**payload, "mother_project_id": 999}
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/events", json={**payload, "sub_project_id": 999}
        ).status_code
        == 404
    )
    # Deadline-only fields rejected on other event types.
    assert (
        _post(time_mode="all_day", local_date="2030-06-20", is_hard=True).status_code
        == 400
    )
    assert (
        _post(
            time_mode="all_day",
            local_date="2030-06-20",
            deadline_reason="不该有",
        ).status_code
        == 400
    )
    # Enum and title checks.
    assert _post(event_type="party", time_mode="all_day", local_date="2030-06-20").status_code == 400
    assert _post(title="   ", time_mode="all_day", local_date="2030-06-20").status_code == 400


# ---------------------------------------------------------------------------
# 2. Fuzzy anchor normalization
# ---------------------------------------------------------------------------


def test_fuzzy_anchor_normalization(settings) -> None:
    client = _client(settings)
    mother = _create_project(client)
    assert date(2026, 8, 12).weekday() == 2  # Wednesday
    assert date(2026, 8, 16).weekday() == 6  # Sunday

    def _fuzzy(fuzzy_type, anchor):
        return _create_event(
            client,
            event_type="execution",
            title="模糊",
            mother_project_id=mother["id"],
            time_mode="fuzzy",
            fuzzy_type=fuzzy_type,
            fuzzy_anchor=anchor,
        )["fuzzy_anchor"]

    assert _fuzzy("week", "2026-08-12") == "2026-08-10"  # Wed -> Monday
    assert _fuzzy("month", "2026-08-15") == "2026-08-01"  # mid-month -> 1st
    assert _fuzzy("weekend", "2026-08-16") == "2026-08-15"  # Sun -> Saturday
    assert _fuzzy("weekend", "2026-08-12") == "2026-08-15"  # Wed -> Saturday


# ---------------------------------------------------------------------------
# 3. Overdue boundaries
# ---------------------------------------------------------------------------


def test_all_day_overdue_boundary_and_fuzzy_never_overdue(settings) -> None:
    client = _client(settings)
    mother = _create_project(client)
    today = _sh_today()
    # Today in the event timezone: before 23:59:59 -> not overdue.
    todays = _create_event(
        client,
        event_type="execution",
        title="今天",
        mother_project_id=mother["id"],
        time_mode="all_day",
        local_date=_d(today),
    )
    assert todays["is_overdue"] is False
    # Yesterday in the event timezone: 23:59:59 has passed -> overdue.
    yesterdays = _create_event(
        client,
        event_type="execution",
        title="昨天",
        mother_project_id=mother["id"],
        time_mode="all_day",
        local_date=_d(today - timedelta(days=1)),
    )
    assert yesterdays["is_overdue"] is True
    # Fuzzy events never become overdue, even long past their period.
    fuzzy = _create_event(
        client,
        event_type="execution",
        title="很久以前的某周",
        mother_project_id=mother["id"],
        time_mode="fuzzy",
        fuzzy_type="week",
        fuzzy_anchor="2020-01-06",
    )
    assert fuzzy["is_overdue"] is False


# ---------------------------------------------------------------------------
# 4. Preset reminder computation
# ---------------------------------------------------------------------------


def test_preset_reminder_remind_at(settings) -> None:
    client = _client(settings)
    mother = _create_project(client)
    # all_day 2030-06-20 (Asia/Shanghai): target day 09:00 CST == 01:00 UTC.
    detail = _create_event(
        client,
        event_type="deadline",
        title="截稿",
        mother_project_id=mother["id"],
        time_mode="all_day",
        local_date="2030-06-20",
        reminders=[{"offset_kind": "d7"}, {"offset_kind": "day_of"}],
    )
    by_kind = {r["offset_kind"]: r for r in detail["reminders"]}
    assert by_kind["d7"]["remind_at"] == "2030-06-13T01:00:00Z"
    assert by_kind["day_of"]["remind_at"] == "2030-06-20T01:00:00Z"
    assert by_kind["d7"]["generated_at"] is None
    assert by_kind["d7"]["enabled"] is True

    # datetime 2030-06-20T18:30:00Z is 2030-06-21 02:30 in Shanghai, so the
    # local event day is the 21st and d7 lands on the 14th.
    dt_detail = _create_event(
        client,
        event_type="execution",
        title="深夜直播",
        mother_project_id=mother["id"],
        time_mode="datetime",
        starts_at="2030-06-20T18:30:00Z",
        reminders=[{"offset_kind": "d7"}],
    )
    assert dt_detail["reminders"][0]["remind_at"] == "2030-06-14T01:00:00Z"

    # Fuzzy events: presets rejected, custom allowed.
    fuzzy_payload = {
        "event_type": "execution",
        "title": "某周拍摄",
        "mother_project_id": mother["id"],
        "time_mode": "fuzzy",
        "fuzzy_type": "week",
        "fuzzy_anchor": "2030-06-03",
    }
    rejected = client.post(
        "/api/events",
        json={**fuzzy_payload, "reminders": [{"offset_kind": "d1"}]},
    )
    assert rejected.status_code == 400
    custom_ok = client.post(
        "/api/events",
        json={
            **fuzzy_payload,
            "reminders": [
                {"offset_kind": "custom", "remind_at": "2030-06-02T12:00:00Z"}
            ],
        },
    )
    assert custom_ok.status_code == 201
    assert custom_ok.json()["reminders"][0]["remind_at"] == "2030-06-02T12:00:00Z"


def test_reminder_endpoints(settings) -> None:
    client = _client(settings)
    mother = _create_project(client)
    event = _create_event(
        client,
        event_type="execution",
        title="拍摄",
        mother_project_id=mother["id"],
        time_mode="all_day",
        local_date="2030-06-20",
    )
    event_id = event["id"]
    created = client.post(
        f"/api/events/{event_id}/reminders", json={"offset_kind": "d3"}
    )
    assert created.status_code == 201
    reminder = created.json()
    assert reminder["remind_at"] == "2030-06-17T01:00:00Z"
    assert reminder["enabled"] is True
    # Custom requires an explicit UTC instant.
    assert (
        client.post(
            f"/api/events/{event_id}/reminders", json={"offset_kind": "custom"}
        ).status_code
        == 400
    )
    custom = client.post(
        f"/api/events/{event_id}/reminders",
        json={"offset_kind": "custom", "remind_at": "2030-06-01T00:00:00Z"},
    ).json()
    assert custom["remind_at"] == "2030-06-01T00:00:00Z"
    # Toggle.
    toggled = client.post(
        f"/api/reminders/{reminder['id']}/toggle", json={"enabled": False}
    )
    assert toggled.status_code == 200
    assert toggled.json()["enabled"] is False
    assert (
        client.post(f"/api/reminders/{reminder['id']}/toggle", json={}).status_code
        == 400
    )
    # Delete.
    deleted = client.post(f"/api/reminders/{custom['id']}/delete")
    assert deleted.status_code == 200
    assert deleted.json() == {"ok": True}
    assert (
        client.post(f"/api/reminders/{custom['id']}/delete").status_code == 404
    )
    # Preset on a fuzzy event is rejected at this endpoint too.
    fuzzy = _create_event(
        client,
        event_type="execution",
        title="某周",
        mother_project_id=mother["id"],
        time_mode="fuzzy",
        fuzzy_type="week",
        fuzzy_anchor="2030-06-03",
    )
    assert (
        client.post(
            f"/api/events/{fuzzy['id']}/reminders", json={"offset_kind": "d7"}
        ).status_code
        == 400
    )
    # Non-planned events may still gain reminders (generation filters them).
    done = client.post(
        f"/api/events/{event_id}/status",
        json={"revision": event["revision"], "status": "done"},
    )
    assert done.status_code == 200
    late = client.post(
        f"/api/events/{event_id}/reminders",
        json={"offset_kind": "custom", "remind_at": "2030-06-02T00:00:00Z"},
    )
    assert late.status_code == 201


# ---------------------------------------------------------------------------
# 5. PATCH: time changes (path 1)
# ---------------------------------------------------------------------------


def test_patch_time_recalculates_presets_only(settings) -> None:
    client = _client(settings)
    mother = _create_project(client)
    today = _sh_today()
    d1 = today + timedelta(days=10)
    d2 = today + timedelta(days=20)
    event = _create_event(
        client,
        event_type="deadline",
        title="截稿",
        mother_project_id=mother["id"],
        time_mode="all_day",
        local_date=_d(d1),
        reminders=[
            {"offset_kind": "d3"},
            {"offset_kind": "custom", "remind_at": "2030-06-01T00:00:00Z"},
        ],
    )
    # Simulate both reminders having fired already.
    with _db(settings).transaction() as connection:
        connection.execute(
            """
            UPDATE event_reminders
            SET generated_at = '2020-01-01T00:00:00Z', failure_reason = 'boom'
            WHERE event_id = ?
            """,
            (event["id"],),
        )
    patched = client.patch(
        f"/api/events/{event['id']}",
        json={
            "revision": event["revision"],
            "time_mode": "all_day",
            "local_date": _d(d2),
        },
    )
    assert patched.status_code == 200
    body = patched.json()
    assert body["local_date"] == _d(d2)
    by_kind = {r["offset_kind"]: r for r in body["reminders"]}
    # Preset recalculated for the new date and re-armed.
    assert by_kind["d3"]["remind_at"] == _sh_utc(d2 - timedelta(days=3))
    assert by_kind["d3"]["generated_at"] is None
    assert by_kind["d3"]["failure_reason"] is None
    # Custom keeps its absolute time and its generation state.
    assert by_kind["custom"]["remind_at"] == "2030-06-01T00:00:00Z"
    assert by_kind["custom"]["generated_at"] == "2020-01-01T00:00:00Z"
    assert by_kind["custom"]["failure_reason"] == "boom"
    assert _event_logs(settings, event["id"]) == [
        ("created", None),
        ("updated", None),
        ("time_changed", f"all_day {_d(d1)} → all_day {_d(d2)}"),
    ]
    # Presets cannot be recalculated against a fuzzy time: switching to
    # fuzzy while presets exist is rejected instead of silently dropping
    # or freezing them (fuzzy events only ever carry custom reminders).
    to_fuzzy = client.patch(
        f"/api/events/{event['id']}",
        json={
            "revision": body["revision"],
            "time_mode": "fuzzy",
            "fuzzy_type": "week",
            "fuzzy_anchor": "2030-06-03",
        },
    )
    assert to_fuzzy.status_code == 400
    client.post(f"/api/reminders/{by_kind['d3']['id']}/delete")
    to_fuzzy_ok = client.patch(
        f"/api/events/{event['id']}",
        json={
            "revision": body["revision"],
            "time_mode": "fuzzy",
            "fuzzy_type": "week",
            "fuzzy_anchor": "2030-06-03",
        },
    )
    assert to_fuzzy_ok.status_code == 200
    assert to_fuzzy_ok.json()["fuzzy_anchor"] == "2030-06-03"
    assert to_fuzzy_ok.json()["local_date"] is None


def test_patch_time_rejected_when_overdue(settings) -> None:
    client = _client(settings)
    mother = _create_project(client)
    today = _sh_today()
    event = _create_event(
        client,
        event_type="execution",
        title="逾期了",
        mother_project_id=mother["id"],
        time_mode="all_day",
        local_date=_d(today - timedelta(days=2)),
    )
    blocked = client.patch(
        f"/api/events/{event['id']}",
        json={
            "revision": event["revision"],
            "time_mode": "all_day",
            "local_date": _d(today + timedelta(days=5)),
        },
    )
    assert blocked.status_code == 409
    assert blocked.json()["detail"] == (
        "overdue events must be postponed, cancelled or marked missed"
    )
    # Non-time fields remain editable on overdue events.
    renamed = client.patch(
        f"/api/events/{event['id']}",
        json={"revision": event["revision"], "title": "新标题"},
    )
    assert renamed.status_code == 200
    assert renamed.json()["title"] == "新标题"
    # Stale revision -> CAS conflict.
    assert (
        client.patch(
            f"/api/events/{event['id']}",
            json={"revision": 99, "title": "x"},
        ).status_code
        == 409
    )


def test_patch_deadline_fields_guarded_by_event_type(settings) -> None:
    client = _client(settings)
    mother = _create_project(client)
    execution = _create_event(
        client,
        event_type="execution",
        title="拍摄",
        mother_project_id=mother["id"],
        time_mode="all_day",
        local_date="2030-06-20",
    )
    assert (
        client.patch(
            f"/api/events/{execution['id']}",
            json={"revision": 1, "is_hard": True},
        ).status_code
        == 400
    )
    deadline = _create_event(
        client,
        event_type="deadline",
        title="截稿",
        mother_project_id=mother["id"],
        time_mode="all_day",
        local_date="2030-06-20",
    )
    edited = client.patch(
        f"/api/events/{deadline['id']}",
        json={
            "revision": 1,
            "is_hard": True,
            "deadline_type": "商单交付",
            "consequence_note": "违约金",
        },
    )
    assert edited.status_code == 200
    body = edited.json()
    assert body["is_hard"] is True
    assert body["deadline_type"] == "商单交付"
    assert body["consequence_note"] == "违约金"


# ---------------------------------------------------------------------------
# 7. Status machine
# ---------------------------------------------------------------------------


def test_status_transitions(settings) -> None:
    client = _client(settings)
    mother = _create_project(client)
    event = _create_event(
        client,
        event_type="execution",
        title="拍摄",
        mother_project_id=mother["id"],
        time_mode="all_day",
        local_date=_d(_sh_today() - timedelta(days=1)),
    )
    event_id = event["id"]
    missed = client.post(
        f"/api/events/{event_id}/status",
        json={"revision": 1, "status": "missed", "missed_reason": "台风"},
    )
    assert missed.status_code == 200
    assert missed.json()["status"] == "missed"
    assert missed.json()["missed_reason"] == "台风"
    assert missed.json()["revision"] == 2
    # Same status is idempotent: 200, no write, no extra log.
    again = client.post(
        f"/api/events/{event_id}/status",
        json={"revision": 2, "status": "missed"},
    )
    assert again.status_code == 200
    assert again.json()["revision"] == 2
    assert again.json()["missed_reason"] == "台风"
    # Returning to planned clears missed_reason.
    replanned = client.post(
        f"/api/events/{event_id}/status",
        json={"revision": 2, "status": "planned"},
    )
    assert replanned.status_code == 200
    assert replanned.json()["missed_reason"] is None
    # superseded is never a manual target.
    assert (
        client.post(
            f"/api/events/{event_id}/status",
            json={"revision": 3, "status": "superseded"},
        ).status_code
        == 400
    )
    # missed_reason only travels with missed.
    assert (
        client.post(
            f"/api/events/{event_id}/status",
            json={"revision": 3, "status": "done", "missed_reason": "x"},
        ).status_code
        == 400
    )
    assert _event_logs(settings, event_id) == [
        ("created", None),
        ("status_changed", "planned→missed"),
        ("status_changed", "missed→planned"),
    ]


# ---------------------------------------------------------------------------
# 6. Postpone (path 2)
# ---------------------------------------------------------------------------


def test_postpone_supersedes_and_copies_presets(settings) -> None:
    client = _client(settings)
    mother = _create_project(client)
    today = _sh_today()
    event = _create_event(
        client,
        event_type="deadline",
        title="截稿",
        mother_project_id=mother["id"],
        time_mode="all_day",
        local_date=_d(today - timedelta(days=1)),
        is_hard=True,
        deadline_type="商单交付",
        note="客户要的",
        reminders=[
            {"offset_kind": "d1"},
            {"offset_kind": "custom", "remind_at": "2030-06-01T00:00:00Z"},
        ],
    )
    assert event["is_overdue"] is True
    new_day = today + timedelta(days=5)
    response = client.post(
        f"/api/events/{event['id']}/postpone",
        json={
            "revision": event["revision"],
            "time_mode": "all_day",
            "local_date": _d(new_day),
        },
    )
    assert response.status_code == 200
    body = response.json()
    old = body["superseded"]
    new = body["event"]
    assert old["id"] == event["id"]
    assert old["status"] == "superseded"
    assert old["is_overdue"] is False  # no longer planned
    assert new["status"] == "planned"
    assert new["supersedes_id"] == event["id"]
    assert new["event_type"] == "deadline"
    assert new["title"] == "截稿"
    assert new["is_hard"] is True
    assert new["deadline_type"] == "商单交付"
    assert new["note"] == "客户要的"
    assert new["local_date"] == _d(new_day)
    # Presets copied and recalculated; custom stays behind.
    assert [r["offset_kind"] for r in new["reminders"]] == ["d1"]
    assert new["reminders"][0]["remind_at"] == _sh_utc(new_day - timedelta(days=1))
    assert new["reminders"][0]["generated_at"] is None
    # Old event keeps its reminders and now points at its successor.
    old_detail = client.get(f"/api/events/{event['id']}").json()
    assert old_detail["superseded_by_id"] == new["id"]
    assert len(old_detail["reminders"]) == 2
    assert _event_logs(settings, event["id"]) == [
        ("created", None),
        ("status_changed", "planned→superseded"),
    ]
    assert _event_logs(settings, new["id"]) == [
        ("created", f"postponed from #{event['id']}")
    ]


def test_postpone_guards(settings) -> None:
    client = _client(settings)
    mother = _create_project(client)
    event = _create_event(
        client,
        event_type="execution",
        title="拍摄",
        mother_project_id=mother["id"],
        time_mode="all_day",
        local_date="2030-06-20",
    )
    # Stale revision -> conflict, event untouched.
    stale = client.post(
        f"/api/events/{event['id']}/postpone",
        json={"revision": 99, "time_mode": "all_day", "local_date": "2030-06-25"},
    )
    assert stale.status_code == 409
    assert client.get(f"/api/events/{event['id']}").json()["status"] == "planned"
    # Non-planned events cannot be postponed.
    client.post(
        f"/api/events/{event['id']}/status",
        json={"revision": 1, "status": "done"},
    )
    blocked = client.post(
        f"/api/events/{event['id']}/postpone",
        json={"revision": 2, "time_mode": "all_day", "local_date": "2030-06-25"},
    )
    assert blocked.status_code == 409


# ---------------------------------------------------------------------------
# 8. Batch operations: partial failure semantics
# ---------------------------------------------------------------------------


def test_batch_status_partial_failure(settings) -> None:
    client = _client(settings)
    mother = _create_project(client)
    yesterday = _d(_sh_today() - timedelta(days=1))
    e1 = _create_event(
        client,
        event_type="execution",
        title="一",
        mother_project_id=mother["id"],
        time_mode="all_day",
        local_date=yesterday,
    )
    e2 = _create_event(
        client,
        event_type="execution",
        title="二",
        mother_project_id=mother["id"],
        time_mode="all_day",
        local_date=yesterday,
    )
    response = client.post(
        "/api/events/batch-status",
        json={
            "items": [
                {"id": e1["id"], "revision": 1},
                {"id": e2["id"], "revision": 99},
            ],
            "status": "missed",
            "missed_reason": "整批错过",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] == [e1["id"]]
    assert len(body["failed"]) == 1
    failed = body["failed"][0]
    assert failed["id"] == e2["id"]
    assert failed["status_code"] == 409
    assert failed["detail"]["code"] == "revision_conflict"
    assert failed["detail"]["current"]["revision"] == 1
    assert client.get(f"/api/events/{e1['id']}").json()["status"] == "missed"
    assert (
        client.get(f"/api/events/{e1['id']}").json()["missed_reason"]
        == "整批错过"
    )
    assert client.get(f"/api/events/{e2['id']}").json()["status"] == "planned"
    # Batch only handles the overdue cleanup verbs.
    assert (
        client.post(
            "/api/events/batch-status",
            json={"items": [{"id": e2["id"], "revision": 1}], "status": "done"},
        ).status_code
        == 400
    )


def test_batch_postpone_partial_failure(settings) -> None:
    client = _client(settings)
    mother = _create_project(client)
    yesterday = _d(_sh_today() - timedelta(days=1))
    target = _d(_sh_today() + timedelta(days=7))
    e1 = _create_event(
        client,
        event_type="execution",
        title="一",
        mother_project_id=mother["id"],
        time_mode="all_day",
        local_date=yesterday,
    )
    e2 = _create_event(
        client,
        event_type="execution",
        title="二",
        mother_project_id=mother["id"],
        time_mode="all_day",
        local_date=yesterday,
    )
    response = client.post(
        "/api/events/batch-postpone",
        json={
            "items": [
                {"id": e1["id"], "revision": 1},
                {"id": e2["id"], "revision": 99},
            ],
            "time_mode": "all_day",
            "local_date": target,
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] == [e1["id"]]
    assert [entry["id"] for entry in body["failed"]] == [e2["id"]]
    assert body["failed"][0]["status_code"] == 409
    old1 = client.get(f"/api/events/{e1['id']}").json()
    assert old1["status"] == "superseded"
    successor = client.get(f"/api/events/{old1['superseded_by_id']}").json()
    assert successor["local_date"] == target
    assert client.get(f"/api/events/{e2['id']}").json()["status"] == "planned"
    # A bad shared time is a top-level 400, not a per-item failure.
    assert (
        client.post(
            "/api/events/batch-postpone",
            json={
                "items": [{"id": e2["id"], "revision": 1}],
                "time_mode": "all_day",
            },
        ).status_code
        == 400
    )


# ---------------------------------------------------------------------------
# 14. GET /api/events + nearest_hard aggregation
# ---------------------------------------------------------------------------


def test_events_list_and_nearest_hard(settings) -> None:
    client = _client(settings)
    mother = _create_project(client, name="母")
    active_sub = _create_sub(client, mother["id"], name="活跃子")
    _activate_sub(client, active_sub)
    candidate_sub = _create_sub(client, mother["id"], name="候选子")
    today = _sh_today()

    def _deadline(owner_key, owner_id, offset, hard):
        return _create_event(
            client,
            event_type="deadline",
            title=f"D{offset}",
            **{owner_key: owner_id},
            time_mode="all_day",
            local_date=_d(today + timedelta(days=offset)),
            is_hard=hard,
        )

    direct_soft = _deadline("mother_project_id", mother["id"], 1, False)
    direct_hard = _deadline("mother_project_id", mother["id"], 20, True)
    sub_hard = _deadline("sub_project_id", active_sub["id"], 10, True)
    cand_hard = _deadline("sub_project_id", candidate_sub["id"], 5, True)

    body = client.get(
        "/api/events", params={"mother_project_id": mother["id"]}
    ).json()
    # The detail list holds direct events only, ascending by effective time.
    assert [item["id"] for item in body["items"]] == [
        direct_soft["id"],
        direct_hard["id"],
    ]
    # nearest_hard aggregates direct + ACTIVE subs; the candidate sub's
    # earlier deadline never competes (PRD 2.3: candidates create no anxiety).
    nearest = body["nearest_hard"]
    assert nearest["id"] == sub_hard["id"]
    assert nearest["source"] == "sub"
    assert nearest["sub_name"] == "活跃子"

    # Cancel the sub deadline: the direct hard deadline takes over.
    client.post(
        f"/api/events/{sub_hard['id']}/status",
        json={"revision": 1, "status": "cancelled"},
    )
    nearest2 = client.get(
        "/api/events", params={"mother_project_id": mother["id"]}
    ).json()["nearest_hard"]
    assert nearest2["id"] == direct_hard["id"]
    assert nearest2["source"] == "direct"
    assert nearest2["sub_name"] is None

    # Without the mother filter there is no aggregation key.
    everything = client.get("/api/events").json()
    assert "nearest_hard" not in everything
    assert len(everything["items"]) == 4

    by_sub = client.get(
        "/api/events", params={"sub_project_id": candidate_sub["id"]}
    ).json()
    assert [item["id"] for item in by_sub["items"]] == [cand_hard["id"]]
    by_status = client.get(
        "/api/events", params={"status": "cancelled"}
    ).json()
    assert [item["id"] for item in by_status["items"]] == [sub_hard["id"]]
    assert client.get("/api/events", params={"status": "nope"}).status_code == 400


# ---------------------------------------------------------------------------
# 9. /api/schedule range logic
# ---------------------------------------------------------------------------


def test_schedule_range_tri_state_membership(settings) -> None:
    client = _client(settings)
    mother = _create_project(client)
    assert date(2030, 6, 3).weekday() == 0  # Monday
    assert date(2030, 6, 8).weekday() == 5  # Saturday

    def _event(title, **payload):
        return _create_event(
            client,
            event_type="execution",
            title=title,
            mother_project_id=mother["id"],
            **payload,
        )

    # 2030-06-09T17:00:00Z is already 2030-06-10 01:00 in Asia/Shanghai.
    boundary = _event(
        "边界", time_mode="datetime", starts_at="2030-06-09T17:00:00Z"
    )
    allday = _event("全天", time_mode="all_day", local_date="2030-06-15")
    week = _event(
        "某周", time_mode="fuzzy", fuzzy_type="week", fuzzy_anchor="2030-06-03"
    )
    weekend = _event(
        "周末", time_mode="fuzzy", fuzzy_type="weekend", fuzzy_anchor="2030-06-08"
    )
    month = _event(
        "当月", time_mode="fuzzy", fuzzy_type="month", fuzzy_anchor="2030-06-15"
    )

    def _ids(date_from, date_to, **params):
        response = client.get(
            "/api/schedule",
            params={"from": date_from, "to": date_to, **params},
        )
        assert response.status_code == 200, response.text
        return [entry["id"] for entry in response.json()["events"]]

    # Datetime membership follows the EVENT-TIMEZONE date, not the UTC date.
    assert boundary["id"] in _ids("2030-06-10", "2030-06-10")
    assert boundary["id"] not in _ids("2030-06-09", "2030-06-09")
    # Fuzzy periods: week Mon-Sun, weekend Sat-Sun, month calendar month.
    on_the_9th = _ids("2030-06-09", "2030-06-09")
    assert week["id"] in on_the_9th
    assert weekend["id"] in on_the_9th
    assert month["id"] in on_the_9th
    assert week["id"] not in _ids("2030-06-10", "2030-06-20")
    assert weekend["id"] not in _ids("2030-06-10", "2030-06-20")
    assert allday["id"] in _ids("2030-06-14", "2030-06-16")
    assert month["id"] in _ids("2030-06-25", "2030-06-30")
    assert _ids("2030-07-01", "2030-07-05") == []
    # Ordering: fuzzy sorts by anchor.
    assert on_the_9th == [month["id"], week["id"], weekend["id"]]
    # Owner summary rides along.
    first = client.get(
        "/api/schedule", params={"from": "2030-06-15", "to": "2030-06-15"}
    ).json()["events"][0]
    assert first["owner"]["kind"] == "mother"


def test_schedule_range_validation_and_filters(settings) -> None:
    client = _client(settings)
    mother = _create_project(client)
    sub = _create_sub(client, mother["id"], name="视频子")
    _activate_sub(client, sub)
    plain = _create_event(
        client,
        event_type="execution",
        title="拍摄",
        mother_project_id=mother["id"],
        time_mode="all_day",
        local_date="2030-06-15",
    )
    deadline = _create_event(
        client,
        event_type="deadline",
        title="活动截稿",
        mother_project_id=mother["id"],
        time_mode="all_day",
        local_date="2030-06-16",
        deadline_type="平台活动",
    )
    sub_event = _create_event(
        client,
        event_type="publish",
        title="发布",
        sub_project_id=sub["id"],
        time_mode="all_day",
        local_date="2030-06-17",
    )
    cancelled = _create_event(
        client,
        event_type="execution",
        title="取消的",
        mother_project_id=mother["id"],
        time_mode="all_day",
        local_date="2030-06-18",
    )
    client.post(
        f"/api/events/{cancelled['id']}/status",
        json={"revision": 1, "status": "cancelled"},
    )

    def _ids(**params):
        return [
            entry["id"]
            for entry in client.get(
                "/api/schedule",
                params={"from": "2030-06-01", "to": "2030-06-30", **params},
            ).json()["events"]
        ]

    assert _ids() == [plain["id"], deadline["id"], sub_event["id"]]
    assert _ids(include_inactive="1") == [
        plain["id"],
        deadline["id"],
        sub_event["id"],
        cancelled["id"],
    ]
    assert _ids(event_type="deadline") == [deadline["id"]]
    assert _ids(deadline_type="平台活动") == [deadline["id"]]
    assert _ids(sub_type="video") == [sub_event["id"]]
    assert _ids(content_column="special") == [sub_event["id"]]
    assert _ids(mother_project_id=str(mother["id"])) == [
        plain["id"],
        deadline["id"],
        sub_event["id"],
    ]
    # from/to are mandatory, well-formed, ordered, and capped at 62 days.
    assert client.get("/api/schedule").status_code == 400
    assert (
        client.get(
            "/api/schedule", params={"from": "2030-06-01"}
        ).status_code
        == 400
    )
    assert (
        client.get(
            "/api/schedule", params={"from": "2030/06/01", "to": "2030-06-30"}
        ).status_code
        == 400
    )
    assert (
        client.get(
            "/api/schedule", params={"from": "2030-06-10", "to": "2030-06-01"}
        ).status_code
        == 400
    )
    # 62 days inclusive is fine, 63 is not.
    assert (
        client.get(
            "/api/schedule", params={"from": "2030-06-01", "to": "2030-08-01"}
        ).status_code
        == 200
    )
    assert (
        client.get(
            "/api/schedule", params={"from": "2030-06-01", "to": "2030-08-02"}
        ).status_code
        == 400
    )


def test_schedule_visibility_rules(settings) -> None:
    client = _client(settings)
    window = {"from": "2030-06-01", "to": "2030-06-30"}

    def _event(title, **owner):
        return _create_event(
            client,
            event_type="execution",
            title=title,
            time_mode="all_day",
            local_date="2030-06-15",
            **owner,
        )

    m_active = _create_project(client, name="活跃母")
    direct_active = _event("直挂", mother_project_id=m_active["id"])
    active_sub = _create_sub(client, m_active["id"], name="活跃子")
    _activate_sub(client, active_sub)
    sub_visible = _event("活跃子事件", sub_project_id=active_sub["id"])
    candidate_sub = _create_sub(client, m_active["id"], name="候选子")
    _event("候选子事件", sub_project_id=candidate_sub["id"])

    m_paused = _create_project(client, name="暂停母")
    direct_paused = _event("暂停直挂", mother_project_id=m_paused["id"])
    client.post(
        f"/api/projects/{m_paused['id']}/lifecycle",
        json={"revision": 1, "lifecycle": "paused"},
    )

    m_archived = _create_project(client, name="归档母")
    _event("归档直挂", mother_project_id=m_archived["id"])
    client.post(
        f"/api/projects/{m_archived['id']}/lifecycle",
        json={"revision": 1, "lifecycle": "archived"},
    )

    ids = [
        entry["id"]
        for entry in client.get("/api/schedule", params=window).json()["events"]
    ]
    # Candidate-sub events and archived-mother direct events stay out;
    # paused-mother direct events stay in (PRD 5.2).
    assert set(ids) == {
        direct_active["id"],
        sub_visible["id"],
        direct_paused["id"],
    }


# ---------------------------------------------------------------------------
# 10. /api/schedule/upcoming grouping + d_label
# ---------------------------------------------------------------------------


def test_upcoming_groups_and_d_label(settings) -> None:
    client = _client(settings)
    mother = _create_project(client)
    today = _sh_today()

    def _event(title, **payload):
        return _create_event(
            client,
            event_type="execution",
            title=title,
            mother_project_id=mother["id"],
            **payload,
        )

    overdue = _event(
        "已逾期",
        time_mode="datetime",
        starts_at=iso_z(datetime.now(UTC) - timedelta(hours=2)),
    )
    todays = _event("今天", time_mode="all_day", local_date=_d(today))
    in_three = _event(
        "三天后", time_mode="all_day", local_date=_d(today + timedelta(days=3))
    )
    far = _event(
        "二十天后", time_mode="all_day", local_date=_d(today + timedelta(days=20))
    )
    next_monday = today + timedelta(days=7 - today.weekday())
    fuzzy = _event(
        "下周某天",
        time_mode="fuzzy",
        fuzzy_type="week",
        fuzzy_anchor=_d(next_monday),
    )
    done = _event("完成的", time_mode="all_day", local_date=_d(today))
    client.post(
        f"/api/events/{done['id']}/status",
        json={"revision": 1, "status": "done"},
    )

    body = client.get("/api/schedule/upcoming").json()
    assert [entry["id"] for entry in body["overdue"]] == [overdue["id"]]
    assert [entry["id"] for entry in body["upcoming"]] == [
        todays["id"],
        in_three["id"],
    ]
    assert [entry["d_label"] for entry in body["upcoming"]] == ["今天", "D-3"]
    assert [entry["id"] for entry in body["fuzzy"]] == [fuzzy["id"]]
    assert body["upcoming"][0]["is_hard"] is None  # field present per contract

    wide = client.get("/api/schedule/upcoming", params={"days": "30"}).json()
    assert far["id"] in [entry["id"] for entry in wide["upcoming"]]
    assert far["id"] not in [entry["id"] for entry in body["upcoming"]]
    assert (
        client.get("/api/schedule/upcoming", params={"days": "15"}).status_code
        == 400
    )
    assert (
        client.get("/api/schedule/upcoming", params={"days": "abc"}).status_code
        == 400
    )


# ---------------------------------------------------------------------------
# 11. /api/overview
# ---------------------------------------------------------------------------


def test_overview_fields(settings) -> None:
    client = _client(settings)
    today = _sh_today()
    m1 = _create_project(client, name="主母")
    s1 = _create_sub(client, m1["id"], name="有安排", next_step="剪辑")
    _activate_sub(client, s1)
    s2 = _create_sub(client, m1["id"], name="没安排", next_step="写脚本")
    _activate_sub(client, s2)
    s3 = _create_sub(client, m1["id"], name="只有截止")
    _activate_sub(client, s3)

    exec_event = _create_event(
        client,
        event_type="execution",
        title="拍摄",
        sub_project_id=s1["id"],
        time_mode="all_day",
        local_date=_d(today + timedelta(days=2)),
    )
    _create_event(
        client,
        event_type="deadline",
        title="软截止",
        sub_project_id=s3["id"],
        time_mode="all_day",
        local_date=_d(today + timedelta(days=2)),
    )
    hard_sub = _create_event(
        client,
        event_type="deadline",
        title="硬截止",
        sub_project_id=s1["id"],
        time_mode="all_day",
        local_date=_d(today + timedelta(days=5)),
        is_hard=True,
    )
    hard_overdue = _create_event(
        client,
        event_type="deadline",
        title="逾期硬截止",
        mother_project_id=m1["id"],
        time_mode="all_day",
        local_date=_d(today - timedelta(days=1)),
        is_hard=True,
    )
    _create_event(
        client,
        event_type="deadline",
        title="太远的硬截止",
        mother_project_id=m1["id"],
        time_mode="all_day",
        local_date=_d(today + timedelta(days=20)),
        is_hard=True,
    )

    m2 = _create_project(client, name="暂停到期")
    client.post(
        f"/api/projects/{m2['id']}/lifecycle",
        json={
            "revision": 1,
            "lifecycle": "paused",
            "next_check_at": _d(today),
        },
    )
    m3 = _create_project(client, name="暂停未到期")
    client.post(
        f"/api/projects/{m3['id']}/lifecycle",
        json={
            "revision": 1,
            "lifecycle": "paused",
            "next_check_at": _d(today + timedelta(days=1)),
        },
    )
    s4 = _create_sub(client, m1["id"], name="暂停子")
    client.post(
        f"/api/sub-projects/{s4['id']}/lifecycle",
        json={
            "revision": 1,
            "lifecycle": "paused",
            "next_check_at": _d(today - timedelta(days=1)),
        },
    )
    s5 = _create_sub(client, m1["id"], name="待复盘")
    client.patch(
        f"/api/sub-projects/{s5['id']}",
        json={"revision": 1, "review_status": "pending"},
    )
    client.post("/api/inbox", json={"title": "灵感一"})
    client.post("/api/inbox", json={"title": "灵感二"})

    body = client.get("/api/overview").json()

    hard = body["hard_deadlines_7d"]
    assert [entry["id"] for entry in hard] == [
        hard_overdue["id"],
        hard_sub["id"],
    ]
    assert hard[0]["is_overdue"] is True
    assert hard[0]["d_label"] == "D+1"
    assert hard[0]["owner"]["kind"] == "mother"
    assert hard[1]["d_label"] == "D-5"
    assert hard[1]["owner"] == {
        "kind": "sub",
        "id": s1["id"],
        "name": "有安排",
        "mother_id": m1["id"],
        "mother_name": "主母",
    }

    assert body["inbox_pending"] == 2

    unscheduled_ids = [e["sub_id"] for e in body["attention"]["unscheduled"]]
    # s1 has a future execution event; a deadline alone does not count as
    # having a plan, so s3 stays "unscheduled" alongside empty s2.
    assert unscheduled_ids == [s2["id"], s3["id"]]
    no_next = body["attention"]["no_next_step"]
    assert [e["sub_id"] for e in no_next] == [s3["id"]]
    assert no_next[0] == {
        "sub_id": s3["id"],
        "name": "只有截止",
        "mother_id": m1["id"],
        "mother_name": "主母",
    }

    assert body["paused_check_due"] == [
        {
            "kind": "mother",
            "id": m2["id"],
            "name": "暂停到期",
            "next_check_at": _d(today),
        },
        {
            "kind": "sub",
            "id": s4["id"],
            "name": "暂停子",
            "next_check_at": _d(today - timedelta(days=1)),
        },
    ]

    near = body["today_near"]
    assert [entry["id"] for entry in near] == [exec_event["id"]]
    assert near[0]["d_label"] == "D-2"

    assert [e["sub_id"] for e in body["review_pending"]] == [s5["id"]]
    assert body["concurrency"] == {"active_mothers": 1, "active_subs": 3}


# ---------------------------------------------------------------------------
# 12. Notifications: list / unread / read / read-all
# ---------------------------------------------------------------------------


def test_notifications_endpoints(settings) -> None:
    client = _client(settings)
    mother = _create_project(client)
    event = _create_event(
        client,
        event_type="execution",
        title="拍摄",
        mother_project_id=mother["id"],
        time_mode="all_day",
        local_date="2030-06-20",
    )
    reminder = client.post(
        f"/api/events/{event['id']}/reminders",
        json={"offset_kind": "custom", "remind_at": "2030-06-19T01:00:00Z"},
    ).json()
    with _db(settings).transaction() as connection:
        cursor = connection.execute(
            """
            INSERT INTO notifications(
                workspace_id, event_reminder_id, event_id, title, body,
                scheduled_for, generated_at
            ) VALUES (1, ?, ?, '第一条', 'B1',
                      '2030-06-18T01:00:00Z', '2030-06-18T01:00:05Z')
            """,
            (reminder["id"], event["id"]),
        )
        first_id = cursor.lastrowid
        cursor = connection.execute(
            """
            INSERT INTO notifications(
                workspace_id, event_reminder_id, event_id, title, body,
                scheduled_for, generated_at
            ) VALUES (1, ?, ?, '第二条', 'B2',
                      '2030-06-19T01:00:00Z', '2030-06-19T01:00:05Z')
            """,
            (reminder["id"], event["id"]),
        )
        second_id = cursor.lastrowid

    body = client.get("/api/notifications").json()
    assert [item["id"] for item in body["items"]] == [second_id, first_id]
    assert body["unread_count"] == 2
    entry = body["items"][0]
    assert entry["event_id"] == event["id"]
    assert entry["event_reminder_id"] == reminder["id"]
    assert entry["title"] == "第二条"
    assert entry["scheduled_for"] == "2030-06-19T01:00:00Z"
    assert entry["read_at"] is None

    read = client.post(f"/api/notifications/{first_id}/read")
    assert read.status_code == 200
    read_at = read.json()["read_at"]
    assert read_at is not None
    # Idempotent: a second read keeps the original timestamp.
    assert client.post(f"/api/notifications/{first_id}/read").json()[
        "read_at"
    ] == read_at

    unread_only = client.get(
        "/api/notifications", params={"unread": "1"}
    ).json()
    assert [item["id"] for item in unread_only["items"]] == [second_id]
    assert unread_only["unread_count"] == 1

    limited = client.get("/api/notifications", params={"limit": "1"}).json()
    assert len(limited["items"]) == 1
    assert (
        client.get("/api/notifications", params={"limit": "0"}).status_code
        == 400
    )

    marked = client.post("/api/notifications/read-all")
    assert marked.status_code == 200
    assert marked.json() == {"marked": 1}
    assert client.get("/api/notifications").json()["unread_count"] == 0
    assert client.post("/api/notifications/9999/read").status_code == 404


# ---------------------------------------------------------------------------
# 13. Fast-track deadline extension
# ---------------------------------------------------------------------------


def test_fast_track_deadline_all_day_soft(settings) -> None:
    client = _client(settings)
    day = _d(_sh_today() + timedelta(days=10))
    response = client.post(
        "/api/fast-track",
        json={
            "name": "快子",
            "sub_type": "video",
            "deadline": {"time_mode": "all_day", "local_date": day},
        },
    )
    assert response.status_code == 201
    body = response.json()
    event = body["deadline_event"]
    assert event is not None
    assert event["event_type"] == "deadline"
    assert event["title"] == "截止"
    assert event["is_hard"] is False
    assert event["deadline_type"] is None
    assert event["local_date"] == day
    assert event["sub_project_id"] == body["sub_project"]["id"]
    # Soft deadlines create no reminder.
    assert event["reminders"] == []
    listed = client.get(
        "/api/events", params={"sub_project_id": body["sub_project"]["id"]}
    ).json()
    assert [item["id"] for item in listed["items"]] == [event["id"]]


def test_fast_track_deadline_datetime_hard_creates_d1(settings) -> None:
    client = _client(settings)
    # 2030-06-20T02:00:00Z is 10:00 in Shanghai; d1 fires 06-19 09:00 CST.
    response = client.post(
        "/api/fast-track",
        json={
            "name": "硬截止快子",
            "sub_type": "article",
            "deadline": {
                "time_mode": "datetime",
                "starts_at": "2030-06-20T02:00:00Z",
                "is_hard": True,
            },
        },
    )
    assert response.status_code == 201
    event = response.json()["deadline_event"]
    assert event["is_hard"] is True
    assert event["starts_at"] == "2030-06-20T02:00:00Z"
    assert [r["offset_kind"] for r in event["reminders"]] == ["d1"]
    assert event["reminders"][0]["remind_at"] == "2030-06-19T01:00:00Z"
    assert event["reminders"][0]["generated_at"] is None


def test_fast_track_without_deadline_unchanged(settings) -> None:
    client = _client(settings)
    response = client.post(
        "/api/fast-track", json={"name": "普通快子", "sub_type": "video"}
    )
    assert response.status_code == 201
    body = response.json()
    assert body["deadline_event"] is None
    assert body["sub_project"]["lifecycle"] == "active"
    assert body["mother_project"]["lifecycle"] == "active"


def test_fast_track_deadline_fuzzy_rejected_and_rolled_back(settings) -> None:
    client = _client(settings)
    before = client.get("/api/projects").json()["counts"]
    response = client.post(
        "/api/fast-track",
        json={
            "name": "坏截止",
            "sub_type": "video",
            "deadline": {
                "time_mode": "fuzzy",
                "fuzzy_type": "week",
                "fuzzy_anchor": "2030-06-03",
            },
        },
    )
    assert response.status_code == 400
    # Same-transaction guarantee: nothing was created.
    assert client.get("/api/projects").json()["counts"] == before
    assert client.get("/api/events").json()["items"] == []


def test_inbox_fast_track_with_deadline(settings) -> None:
    client = _client(settings)
    item = client.post("/api/inbox", json={"title": "热点想法"}).json()["item"]
    day = _d(_sh_today() + timedelta(days=6))
    response = client.post(
        f"/api/inbox/{item['id']}/fast-track",
        json={
            "name": "热点视频",
            "sub_type": "video",
            "deadline": {
                "time_mode": "all_day",
                "local_date": day,
                "is_hard": True,
            },
        },
    )
    assert response.status_code == 201
    body = response.json()
    event = body["deadline_event"]
    assert event["is_hard"] is True
    assert [r["offset_kind"] for r in event["reminders"]] == ["d1"]
    database = _db(settings)
    with database.connect() as connection:
        row = connection.execute(
            "SELECT status, converted_via FROM inbox_items WHERE id = ?",
            (item["id"],),
        ).fetchone()
    assert row["status"] == "converted"
    assert row["converted_via"] == "fast_track"


# ---------------------------------------------------------------------------
# Remote mode: session + CSRF (same gate as the projects surface)
# ---------------------------------------------------------------------------


def test_remote_schedule_requires_session_and_csrf(remote_settings) -> None:
    client = _client(remote_settings)
    assert client.get("/api/events").status_code == 401
    assert client.get("/api/overview").status_code == 401
    assert client.get("/api/notifications").status_code == 401
    csrf_token = _login(client, "correct horse battery staple").json()[
        "csrf_token"
    ]
    assert client.post("/api/events", json={}).status_code == 403
    # With the CSRF header the request passes the gate and reaches domain
    # validation (empty payload -> contract 400).
    reached = client.post(
        "/api/events", json={}, headers={"x-csrf-token": csrf_token}
    )
    assert reached.status_code == 400
