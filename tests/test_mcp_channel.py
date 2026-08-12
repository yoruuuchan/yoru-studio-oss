from __future__ import annotations

import asyncio
import hashlib
import threading
import time
from dataclasses import replace

import httpx2
import pytest
import uvicorn
from fastapi.testclient import TestClient
from mcp import Client, MCPError
from mcp.client.streamable_http import streamable_http_client
from mcp.types import LATEST_PROTOCOL_VERSION

from studio import execution_records, inbox, projects, schedule, storyboard
from studio.config import AppSettings
from studio.web import app as web_app
from studio.web.app import create_app
from studio.web.mcp_channel import SERVER_INSTRUCTIONS


MCP_TOKEN = "mcp-test-token-0123456789abcdef"
MCP_TOKEN_HASH = hashlib.sha256(MCP_TOKEN.encode("utf-8")).hexdigest()


@pytest.fixture
def mcp_settings(settings: AppSettings) -> AppSettings:
    return replace(
        settings,
        security=replace(settings.security, mcp_token_hash=MCP_TOKEN_HASH),
    )


def _security_events(app) -> list[tuple[str, str]]:
    with app.state.database.connect() as connection:
        rows = connection.execute(
            """
            SELECT event_type, details_json FROM security_events
            ORDER BY id
            """
        ).fetchall()
    return [(row["event_type"], row["details_json"]) for row in rows]


def _no_spa(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(web_app, "SPA_ROOT", tmp_path / "no-spa")


def _fake_spa(tmp_path, monkeypatch) -> str:
    spa_root = tmp_path / "spa"
    spa_root.mkdir()
    index_html = "<!doctype html><title>spa</title><div id=app></div>"
    (spa_root / "index.html").write_text(index_html, encoding="utf-8")
    monkeypatch.setattr(web_app, "SPA_ROOT", spa_root)
    return index_html


# ---------------------------------------------------------------------------
# Static bearer auth on /mcp (spec §5.1)
# ---------------------------------------------------------------------------


def test_mcp_without_token_is_401(mcp_settings, tmp_path, monkeypatch) -> None:
    _no_spa(tmp_path, monkeypatch)
    client = TestClient(create_app(mcp_settings))
    response = client.post("/mcp", json={})
    assert response.status_code == 401
    assert response.json() == {"detail": "invalid mcp credentials"}
    assert response.headers["www-authenticate"] == "Bearer"
    events = _security_events(client.app)
    assert events == [("mcp_auth_failed", '{"reason": "missing_bearer"}')]


def test_mcp_with_wrong_token_is_401_and_recorded(
    mcp_settings, tmp_path, monkeypatch
) -> None:
    _no_spa(tmp_path, monkeypatch)
    client = TestClient(create_app(mcp_settings))
    response = client.post(
        "/mcp", json={}, headers={"Authorization": "Bearer wrong-token"}
    )
    assert response.status_code == 401
    assert response.json() == {"detail": "invalid mcp credentials"}
    events = _security_events(client.app)
    assert events == [("mcp_auth_failed", '{"reason": "token_mismatch"}')]


def test_repeated_mcp_failures_coalesce_into_one_event(
    mcp_settings, tmp_path, monkeypatch
) -> None:
    _no_spa(tmp_path, monkeypatch)
    client = TestClient(create_app(mcp_settings))
    for _ in range(3):
        client.post(
            "/mcp", json={}, headers={"Authorization": "Bearer wrong-token"}
        )
    events = _security_events(client.app)
    assert events == [("mcp_auth_failed", '{"reason": "token_mismatch"}')]


def test_mcp_get_without_token_is_401_not_spa(
    mcp_settings, tmp_path, monkeypatch
) -> None:
    # The auth gate answers before the SDK's method/Accept handling and
    # before any SPA fallback could: a browser poking GET /mcp sees a 401
    # JSON body, never index.html.
    index_html = _fake_spa(tmp_path, monkeypatch)
    client = TestClient(create_app(mcp_settings))
    response = client.get("/mcp")
    assert response.status_code == 401
    assert response.json() == {"detail": "invalid mcp credentials"}
    assert response.text != index_html


def test_mcp_auth_does_not_touch_session_or_radar_channels(
    mcp_settings, tmp_path, monkeypatch
) -> None:
    _no_spa(tmp_path, monkeypatch)
    client = TestClient(create_app(mcp_settings))
    assert client.get("/health").status_code == 200
    # Local-mode session channel works with no MCP token anywhere in sight.
    assert client.get("/api/inbox").status_code == 200


# ---------------------------------------------------------------------------
# Unconfigured = not mounted (spec §5.1)
# ---------------------------------------------------------------------------


def test_unconfigured_mcp_has_no_route_without_spa(
    settings, tmp_path, monkeypatch
) -> None:
    _no_spa(tmp_path, monkeypatch)
    client = TestClient(create_app(settings))
    assert client.post("/mcp", json={}).status_code == 404
    assert client.get("/mcp").status_code == 404
    assert client.get("/health").status_code == 200
    assert client.get("/api/inbox").status_code == 200


def test_unconfigured_mcp_behaves_like_any_unknown_path_with_spa(
    settings, tmp_path, monkeypatch
) -> None:
    # "Equivalent nonexistence": with no token hash configured, /mcp gets
    # exactly the treatment of any path the app never heard of — the SPA
    # catch-all answers GET with index.html and rejects POST as 405.
    index_html = _fake_spa(tmp_path, monkeypatch)
    client = TestClient(create_app(settings))
    response = client.get("/mcp")
    assert response.status_code == 200
    assert response.text == index_html
    assert response.text == client.get("/definitely-not-a-route").text
    assert client.post("/mcp", json={}).status_code == 405
    events = _security_events(client.app)
    assert events == []


def test_unconfigured_app_has_no_mcp_route_object(settings) -> None:
    # Not merely a 404: the route object itself must be absent, so the
    # unconfigured app's routing table is byte-for-byte today's.
    app = create_app(settings)
    assert all(
        getattr(route, "path", None) != "/mcp" for route in app.router.routes
    )


# ---------------------------------------------------------------------------
# Protocol-level validation (spec §8 M1): a real MCP client over real
# streamable HTTP against a real uvicorn server running create_app's app.
# ---------------------------------------------------------------------------


@pytest.fixture
def mcp_app(mcp_settings, tmp_path, monkeypatch):
    _no_spa(tmp_path, monkeypatch)
    return create_app(mcp_settings)


@pytest.fixture
def mcp_base_url(mcp_app):
    # A real server, not httpx2's ASGI shim: the SDK transport speaks SSE
    # and per-request streams, and only a live socket exercises them the
    # way production Cloudflare traffic will. Port 0 lets the OS pick.
    config = uvicorn.Config(
        mcp_app, host="127.0.0.1", port=0, log_level="warning"
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("uvicorn did not start within 15s")
        time.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


def _seed_projects(database) -> None:
    active = projects.create_project(
        database, name="活跃项目A", category="creation_spread"
    )
    projects.change_project_lifecycle(
        database,
        active["id"],
        revision=active["revision"],
        lifecycle="active",
    )
    paused = projects.create_project(
        database, name="暂停项目B", category="personal"
    )
    projects.change_project_lifecycle(
        database,
        paused["id"],
        revision=paused["revision"],
        lifecycle="paused",
    )


async def _protocol_flow(
    base_url: str, token: str, *, mode: str, arguments: dict | None = None
):
    """discover/initialize → tools/list → tools/call, returning evidence."""
    async with httpx2.AsyncClient(
        headers={"Authorization": f"Bearer {token}"}
    ) as http_client:
        transport = streamable_http_client(
            f"{base_url}/mcp", http_client=http_client
        )
        async with Client(transport, mode=mode) as client:
            tools = await client.list_tools()
            call = await client.call_tool("list_projects", arguments)
            return {
                "protocol_version": client.protocol_version,
                "instructions": client.instructions,
                "tools": tools.tools,
                "call": call,
            }


async def _call(
    base_url: str, tool: str, arguments: dict | None = None
):
    """One tool call over real streamable HTTP; returns the CallToolResult.

    The M2 tests need to drive many tools per file — helper that lets each
    test name the tool and pass arguments without going through the full
    protocol probe again.
    """
    async with httpx2.AsyncClient(
        headers={"Authorization": f"Bearer {MCP_TOKEN}"}
    ) as http_client:
        transport = streamable_http_client(
            f"{base_url}/mcp", http_client=http_client
        )
        async with Client(transport, mode="auto") as client:
            return await client.call_tool(tool, arguments)


def _call_sync(base_url: str, tool: str, arguments: dict | None = None):
    return asyncio.run(_call(base_url, tool, arguments))


def test_modern_path_negotiates_latest_and_calls_tool(
    mcp_base_url, mcp_app
) -> None:
    _seed_projects(mcp_app.state.database)
    flow = asyncio.run(_protocol_flow(mcp_base_url, MCP_TOKEN, mode="auto"))
    # auto mode probing our SDK v2 server must land on the modern,
    # stateless 2026-07-28 revision — proof the server/discover path ran.
    assert flow["protocol_version"] == LATEST_PROTOCOL_VERSION == "2026-07-28"
    assert flow["instructions"] == SERVER_INSTRUCTIONS
    tools = {tool.name: tool for tool in flow["tools"]}
    assert "list_projects" in tools
    assert tools["list_projects"].annotations.read_only_hint is True
    assert "母项目" in tools["list_projects"].description
    call = flow["call"]
    assert call.is_error is not True
    data = call.structured_content
    # Volume control (spec §7): only active projects by default, but the
    # counts block always reports full-scope totals.
    assert [item["name"] for item in data["items"]] == ["活跃项目A"]
    assert data["counts"]["active"] == 1
    assert data["counts"]["paused"] == 1


def test_lifecycle_filter_and_all_escape_hatch(mcp_base_url, mcp_app) -> None:
    _seed_projects(mcp_app.state.database)
    paused = asyncio.run(
        _protocol_flow(
            mcp_base_url,
            MCP_TOKEN,
            mode="auto",
            arguments={"lifecycle": "paused"},
        )
    )
    assert [item["name"] for item in paused["call"].structured_content["items"]] == [
        "暂停项目B"
    ]
    everything = asyncio.run(
        _protocol_flow(
            mcp_base_url,
            MCP_TOKEN,
            mode="auto",
            arguments={"lifecycle": "all"},
        )
    )
    names = {
        item["name"]
        for item in everything["call"].structured_content["items"]
    }
    assert names == {"活跃项目A", "暂停项目B"}


def test_invalid_lifecycle_surfaces_as_tool_error(
    mcp_base_url, mcp_app
) -> None:
    flow = asyncio.run(
        _protocol_flow(
            mcp_base_url,
            MCP_TOKEN,
            mode="auto",
            arguments={"lifecycle": "nonsense"},
        )
    )
    call = flow["call"]
    assert call.is_error is True


def test_legacy_initialize_path_still_serves_everything(
    mcp_base_url, mcp_app
) -> None:
    # Forced legacy mode: initialize/initialized handshake instead of
    # server/discover. Instructions and annotations must be visible on
    # this path too (spec §8: dual-path validation).
    _seed_projects(mcp_app.state.database)
    flow = asyncio.run(_protocol_flow(mcp_base_url, MCP_TOKEN, mode="legacy"))
    assert flow["protocol_version"] != LATEST_PROTOCOL_VERSION
    assert flow["instructions"] == SERVER_INSTRUCTIONS
    tools = {tool.name: tool for tool in flow["tools"]}
    assert tools["list_projects"].annotations.read_only_hint is True
    assert flow["call"].structured_content["items"][0]["name"] == "活跃项目A"


def _leaf_exceptions(exc: BaseException):
    if isinstance(exc, BaseExceptionGroup):
        for sub in exc.exceptions:
            yield from _leaf_exceptions(sub)
    else:
        yield exc


def test_mcp_client_with_wrong_token_cannot_connect(
    mcp_base_url, mcp_app
) -> None:
    # The SDK client surfaces the 401 as an MCPError buried in anyio task
    # groups; unwrap instead of depending on the nesting depth. The
    # security_events row is the server-side proof of the rejection.
    with pytest.raises(BaseException) as exc_info:
        asyncio.run(_protocol_flow(mcp_base_url, "wrong-token", mode="auto"))
    assert any(
        isinstance(leaf, MCPError)
        for leaf in _leaf_exceptions(exc_info.value)
    )
    events = _security_events(mcp_app)
    assert ("mcp_auth_failed", '{"reason": "token_mismatch"}') in events


# ---------------------------------------------------------------------------
# M2 read tools (spec §2.1 / §7)
# ---------------------------------------------------------------------------


def _seed_video_sub(database) -> dict:
    """One mother + one active sub + a mother-owned schedule event.

    Kept out of _seed_projects so the older read tests keep their exact
    two-project shape.
    """
    mother = projects.create_project(
        database, name="视频母项目", category="creation_spread"
    )
    projects.change_project_lifecycle(
        database,
        mother["id"],
        revision=mother["revision"],
        lifecycle="active",
    )
    sub = projects.create_sub_project(
        database,
        mother["id"],
        name="第一支视频",
        sub_type="video",
    )
    projects.change_sub_lifecycle(
        database,
        sub["id"],
        revision=sub["revision"],
        lifecycle="active",
    )
    return {"mother_id": mother["id"], "sub_id": sub["id"]}


def test_all_expected_tools_are_registered(mcp_base_url) -> None:
    async def _list():
        async with httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {MCP_TOKEN}"}
        ) as http_client:
            transport = streamable_http_client(
                f"{mcp_base_url}/mcp", http_client=http_client
            )
            async with Client(transport, mode="auto") as client:
                return await client.list_tools()

    tools = {tool.name: tool for tool in asyncio.run(_list()).tools}
    # Spec §2.1 tool set — five read (M1 had one) + three write.
    assert set(tools) == {
        "list_projects",
        "get_project",
        "get_sub_project",
        "get_schedule",
        "get_inbox",
        "capture_inspiration",
        "append_storyboard_shots",
        "append_execution_record",
    }
    # Annotations §7: reads are read-only, writes are non-destructive and
    # idempotent — the wire promise the ledger backs.
    for name in ("list_projects", "get_project", "get_sub_project",
                 "get_schedule", "get_inbox"):
        assert tools[name].annotations.read_only_hint is True
    for name in ("capture_inspiration", "append_storyboard_shots",
                 "append_execution_record"):
        assert tools[name].annotations.destructive_hint is False
        assert tools[name].annotations.idempotent_hint is True


def test_get_project_returns_full_detail(mcp_base_url, mcp_app) -> None:
    ids = _seed_video_sub(mcp_app.state.database)
    call = _call_sync(mcp_base_url, "get_project", {"project_id": ids["mother_id"]})
    assert call.is_error is not True
    detail = call.structured_content
    assert detail["id"] == ids["mother_id"]
    assert detail["name"] == "视频母项目"
    assert detail["lifecycle"] == "active"
    # The subs list is the reason to prefer get_project over list_projects
    # when the agent is about to write into a sub.
    assert [sub["id"] for sub in detail["subs"]] == [ids["sub_id"]]


def test_get_project_missing_is_tool_error(mcp_base_url, mcp_app) -> None:
    call = _call_sync(mcp_base_url, "get_project", {"project_id": 999_999})
    assert call.is_error is True


def test_get_sub_project_reports_truncation(mcp_base_url, mcp_app) -> None:
    ids = _seed_video_sub(mcp_app.state.database)
    for index in range(3):
        storyboard.create_shot(
            mcp_app.state.database,
            ids["sub_id"],
            fields={"description": f"shot {index}"},
        )
    for index in range(2):
        execution_records.create_execution_record(
            mcp_app.state.database,
            sub_project_id=ids["sub_id"],
            record_type=f"take {index}",
        )
    # limit smaller than either collection — truncation reporting is what
    # tells the agent to widen; the collections themselves stay ordered.
    call = _call_sync(
        mcp_base_url,
        "get_sub_project",
        {"sub_project_id": ids["sub_id"], "limit": 1},
    )
    detail = call.structured_content
    assert call.is_error is not True
    assert len(detail["storyboard"]) == 1
    assert len(detail["execution_records"]) == 1
    assert detail["totals"] == {"storyboard": 3, "execution_records": 2}
    assert detail["truncated"] == {
        "storyboard": True,
        "execution_records": True,
    }
    # No review record yet: the field is present as null so the agent can
    # tell "not reviewed" from "sub-project does not exist".
    assert detail["review"] is None


def test_get_schedule_forwards_window_and_reports_totals(
    mcp_base_url, mcp_app
) -> None:
    ids = _seed_video_sub(mcp_app.state.database)
    schedule.create_event(
        mcp_app.state.database,
        {
            "event_type": "execution",
            "title": "近期一件事",
            "sub_project_id": ids["sub_id"],
            "time_mode": "all_day",
            "local_date": "2099-01-01",  # far future keeps it "upcoming"
        },
    )
    call = _call_sync(mcp_base_url, "get_schedule", {"days": 30})
    body = call.structured_content
    assert call.is_error is not True
    assert body["days"] == 30
    # Real overdue events are timezone-sensitive; the shape is what
    # matters — totals and truncation surfaces regardless of content.
    assert "overdue" in body and "upcoming" in body and "fuzzy" in body
    assert "overdue" in body["totals"]
    assert body["truncated"]["overdue"] is False


def test_get_inbox_status_filter_and_truncation(mcp_base_url, mcp_app) -> None:
    database = mcp_app.state.database
    for index in range(3):
        inbox.create_item(database, title=f"item {index}")
    call = _call_sync(
        mcp_base_url,
        "get_inbox",
        {"status": "pending", "limit": 2},
    )
    body = call.structured_content
    assert call.is_error is not True
    assert body["status"] == "pending"
    assert len(body["items"]) == 2
    assert body["totals"]["items"] == 3
    assert body["truncated"]["items"] is True
    assert body["counts"]["pending"] == 3
    # A different status filter shows the counts still cover the full inbox.
    call2 = _call_sync(mcp_base_url, "get_inbox", {"status": "discarded"})
    body2 = call2.structured_content
    assert body2["items"] == []
    assert body2["counts"]["pending"] == 3


# ---------------------------------------------------------------------------
# M2 write tools: capture_inspiration (spec §2.1 / §6 idempotency contract)
# ---------------------------------------------------------------------------


def _activity_details(database, *, action: str) -> list[str | None]:
    with database.connect() as connection:
        rows = connection.execute(
            "SELECT detail FROM activity_log WHERE action = ? ORDER BY id",
            (action,),
        ).fetchall()
    return [row["detail"] for row in rows]


def _inbox_count(database) -> int:
    with database.connect() as connection:
        row = connection.execute(
            "SELECT COUNT(*) AS n FROM inbox_items"
        ).fetchone()
    return int(row["n"])


def _ledger_rows(database) -> list[dict]:
    with database.connect() as connection:
        rows = connection.execute(
            "SELECT idempotency_key, tool_name FROM mcp_idempotency_ledger "
            "ORDER BY created_at, idempotency_key"
        ).fetchall()
    return [dict(row) for row in rows]


def test_capture_inspiration_creates_manual_inbox_item(
    mcp_base_url, mcp_app
) -> None:
    import json

    call = _call_sync(
        mcp_base_url,
        "capture_inspiration",
        {
            "idempotency_key": "mcp:test-capture-1",
            "title": "选题灵感",
            "first_reaction": "值得聊",
            "links": "https://example.invalid/a",
            "client_hint": "chatgpt",
        },
    )
    body = call.structured_content
    assert call.is_error is not True
    assert body["created"] is True
    item = body["item"]
    # The item projection stays the same as the session channel (§2.1
    # writes go through the same domain helpers) — so an agent inspecting
    # the response sees the same fields Yoru's UI does.
    assert item["source"] == "manual"
    assert item["title"] == "选题灵感"
    assert item["status"] == "pending"
    # activity_log carries the structured audit line for the write (§6).
    details = _activity_details(mcp_app.state.database, action="created")
    assert details, "expected an activity_log row for the new item"
    parsed = json.loads(details[-1])
    assert parsed["channel"] == "mcp"
    assert parsed["tool"] == "capture_inspiration"
    assert parsed["client_hint"] == "chatgpt"
    assert isinstance(parsed["request_id"], str) and parsed["request_id"]


def test_capture_inspiration_requires_idempotency_key(
    mcp_base_url, mcp_app
) -> None:
    # Missing key surfaces as a tool error — spec §6.0 makes the key part
    # of the tool contract, not an optional convenience.
    call = _call_sync(
        mcp_base_url,
        "capture_inspiration",
        {"idempotency_key": "", "title": "x"},
    )
    assert call.is_error is True


def test_capture_inspiration_replays_first_response_on_same_payload(
    mcp_base_url, mcp_app
) -> None:
    args = {
        "idempotency_key": "mcp:test-capture-replay",
        "title": "重投测试",
    }
    first = _call_sync(mcp_base_url, "capture_inspiration", args)
    second = _call_sync(mcp_base_url, "capture_inspiration", args)
    assert first.structured_content["created"] is True
    assert second.structured_content["created"] is False
    # Same item back — the ledger returns the stored response verbatim
    # (spec §6.1). Only one inbox row exists.
    assert (
        second.structured_content["item"]["id"]
        == first.structured_content["item"]["id"]
    )
    assert _inbox_count(mcp_app.state.database) == 1


def test_capture_inspiration_reports_conflict_on_payload_mismatch(
    mcp_base_url, mcp_app
) -> None:
    args = {
        "idempotency_key": "mcp:test-capture-conflict",
        "title": "第一版",
    }
    _call_sync(mcp_base_url, "capture_inspiration", args)
    # Same key, different title — spec §6.2 wants a hard conflict, not a
    # silent second write.
    clashing = _call_sync(
        mcp_base_url,
        "capture_inspiration",
        {**args, "title": "第二版"},
    )
    assert clashing.is_error is True
    body = clashing.structured_content
    assert body["code"] == "idempotency_conflict"
    assert body["tool"] == "capture_inspiration"
    assert body["idempotency_key"] == "mcp:test-capture-conflict"
    # And nothing extra was written.
    assert _inbox_count(mcp_app.state.database) == 1


def test_capture_inspiration_failure_does_not_occupy_key(
    mcp_base_url, mcp_app
) -> None:
    # Blank title → business error → transaction rolls back → key is free.
    # Spec §6.3: only successful writes occupy the key.
    bad = _call_sync(
        mcp_base_url,
        "capture_inspiration",
        {"idempotency_key": "mcp:test-recovery", "title": "   "},
    )
    assert bad.is_error is True
    assert _inbox_count(mcp_app.state.database) == 0
    assert _ledger_rows(mcp_app.state.database) == []
    # Corrected retry with the same key succeeds — no leftover conflict.
    ok = _call_sync(
        mcp_base_url,
        "capture_inspiration",
        {"idempotency_key": "mcp:test-recovery", "title": "有效标题"},
    )
    assert ok.is_error is not True
    assert ok.structured_content["created"] is True
    assert _inbox_count(mcp_app.state.database) == 1


# ---------------------------------------------------------------------------
# M2 write tools: append_storyboard_shots (§2.1 atomic batch + §6 ledger)
# ---------------------------------------------------------------------------


def _shot_ids(database, sub_id: int) -> list[int]:
    with database.connect() as connection:
        rows = connection.execute(
            "SELECT id FROM storyboard_shots WHERE sub_project_id = ? "
            "ORDER BY sort_order ASC, id ASC",
            (sub_id,),
        ).fetchall()
    return [row["id"] for row in rows]


def test_append_storyboard_shots_atomic_batch_creates_all_in_order(
    mcp_base_url, mcp_app
) -> None:
    ids = _seed_video_sub(mcp_app.state.database)
    shots = [
        {"description": f"镜头 {i}", "shot_status": "pending"}
        for i in range(4)
    ]
    call = _call_sync(
        mcp_base_url,
        "append_storyboard_shots",
        {
            "idempotency_key": "mcp:sb-1",
            "sub_project_id": ids["sub_id"],
            "shots": shots,
            "client_hint": "claude",
        },
    )
    body = call.structured_content
    assert call.is_error is not True
    assert body["created"] is True
    # Server-assigned sort_order is a contiguous sequence starting at 0
    # (spec §6.5: batch is order-significant; input order = storyboard order).
    orders = [entry["sort_order"] for entry in body["shots"]]
    assert orders == [0, 1, 2, 3]
    descriptions = [entry["description"] for entry in body["shots"]]
    assert descriptions == [f"镜头 {i}" for i in range(4)]


def test_append_storyboard_shots_requires_idempotency_key(
    mcp_base_url, mcp_app
) -> None:
    ids = _seed_video_sub(mcp_app.state.database)
    call = _call_sync(
        mcp_base_url,
        "append_storyboard_shots",
        {
            "idempotency_key": "",
            "sub_project_id": ids["sub_id"],
            "shots": [{"description": "x"}],
        },
    )
    assert call.is_error is True


def test_append_storyboard_shots_replay_returns_first_response(
    mcp_base_url, mcp_app
) -> None:
    ids = _seed_video_sub(mcp_app.state.database)
    args = {
        "idempotency_key": "mcp:sb-replay",
        "sub_project_id": ids["sub_id"],
        "shots": [{"description": "a"}, {"description": "b"}],
    }
    first = _call_sync(mcp_base_url, "append_storyboard_shots", args)
    second = _call_sync(mcp_base_url, "append_storyboard_shots", args)
    assert first.structured_content["created"] is True
    assert second.structured_content["created"] is False
    # Same shot ids back — the store's shot count stays 2.
    first_ids = [s["id"] for s in first.structured_content["shots"]]
    second_ids = [s["id"] for s in second.structured_content["shots"]]
    assert first_ids == second_ids
    assert _shot_ids(mcp_app.state.database, ids["sub_id"]) == first_ids


def test_append_storyboard_shots_bad_entry_rejects_whole_batch_and_frees_key(
    mcp_base_url, mcp_app
) -> None:
    ids = _seed_video_sub(mcp_app.state.database)
    args = {
        "idempotency_key": "mcp:sb-batch-fail",
        "sub_project_id": ids["sub_id"],
        "shots": [
            {"description": "good 1"},
            {"description": "good 2"},
            {"description": "good 3", "shot_status": "nonsense"},
            {"description": "good 4"},
        ],
    }
    call = _call_sync(mcp_base_url, "append_storyboard_shots", args)
    assert call.is_error is True
    body = call.structured_content
    assert body["code"] == "batch_validation_failed"
    # 0-based index locates the offending entry — spec §6 wants this
    # precise enough that the agent can point to which shot to fix.
    assert body["failures"] == [{"index": 2, "reason": "invalid shot_status"}]
    # Atomicity: zero rows written, zero ledger rows — spec §6.3 + §6
    # atomic-batch rule.
    assert _shot_ids(mcp_app.state.database, ids["sub_id"]) == []
    assert _ledger_rows(mcp_app.state.database) == []
    # Corrected retry with the SAME key succeeds — spec §6.3 dry run.
    fixed = dict(args)
    fixed["shots"] = [
        {"description": "good 1"},
        {"description": "good 2"},
        {"description": "good 3"},
        {"description": "good 4"},
    ]
    ok = _call_sync(mcp_base_url, "append_storyboard_shots", fixed)
    assert ok.is_error is not True
    assert ok.structured_content["created"] is True
    assert len(_shot_ids(mcp_app.state.database, ids["sub_id"])) == 4


def test_append_storyboard_shots_conflict_on_different_payload(
    mcp_base_url, mcp_app
) -> None:
    ids = _seed_video_sub(mcp_app.state.database)
    _call_sync(
        mcp_base_url,
        "append_storyboard_shots",
        {
            "idempotency_key": "mcp:sb-conflict",
            "sub_project_id": ids["sub_id"],
            "shots": [{"description": "first"}],
        },
    )
    clash = _call_sync(
        mcp_base_url,
        "append_storyboard_shots",
        {
            "idempotency_key": "mcp:sb-conflict",
            "sub_project_id": ids["sub_id"],
            "shots": [{"description": "second"}],
        },
    )
    assert clash.is_error is True
    assert clash.structured_content["code"] == "idempotency_conflict"
    # Second write did not land.
    assert len(_shot_ids(mcp_app.state.database, ids["sub_id"])) == 1


def test_append_storyboard_shots_missing_sub_project_is_tool_error(
    mcp_base_url, mcp_app
) -> None:
    # 404 from the domain layer surfaces as SDK is_error text (no ledger
    # row involved because _get_sub_row raises before any ledger insert).
    call = _call_sync(
        mcp_base_url,
        "append_storyboard_shots",
        {
            "idempotency_key": "mcp:sb-404",
            "sub_project_id": 999_999,
            "shots": [{"description": "x"}],
        },
    )
    assert call.is_error is True
    assert _ledger_rows(mcp_app.state.database) == []


# ---------------------------------------------------------------------------
# M2 write tools: append_execution_record (§2.1 + §6 ledger + audit)
# ---------------------------------------------------------------------------


def _record_count(database) -> int:
    with database.connect() as connection:
        row = connection.execute(
            "SELECT COUNT(*) AS n FROM execution_records"
        ).fetchone()
    return int(row["n"])


def test_append_execution_record_on_sub_project(mcp_base_url, mcp_app) -> None:
    ids = _seed_video_sub(mcp_app.state.database)
    call = _call_sync(
        mcp_base_url,
        "append_execution_record",
        {
            "idempotency_key": "mcp:er-sub",
            "sub_project_id": ids["sub_id"],
            "record_type": "主拍",
            "extras": {"result": "completed", "problems_next": "顺利"},
        },
    )
    body = call.structured_content
    assert call.is_error is not True
    assert body["created"] is True
    record = body["record"]
    assert record["sub_project_id"] == ids["sub_id"]
    assert record["mother_project_id"] is None
    assert record["record_type"] == "主拍"
    assert record["result"] == "completed"


def test_append_execution_record_on_mother_project(
    mcp_base_url, mcp_app
) -> None:
    ids = _seed_video_sub(mcp_app.state.database)
    call = _call_sync(
        mcp_base_url,
        "append_execution_record",
        {
            "idempotency_key": "mcp:er-mother",
            "mother_project_id": ids["mother_id"],
            "record_type": "补拍",
        },
    )
    body = call.structured_content
    assert call.is_error is not True
    record = body["record"]
    assert record["mother_project_id"] == ids["mother_id"]
    assert record["sub_project_id"] is None


def test_append_execution_record_owner_xor_is_enforced(
    mcp_base_url, mcp_app
) -> None:
    ids = _seed_video_sub(mcp_app.state.database)
    # Both provided — tool error.
    both = _call_sync(
        mcp_base_url,
        "append_execution_record",
        {
            "idempotency_key": "mcp:er-both",
            "mother_project_id": ids["mother_id"],
            "sub_project_id": ids["sub_id"],
            "record_type": "主拍",
        },
    )
    assert both.is_error is True
    # Neither provided — tool error.
    neither = _call_sync(
        mcp_base_url,
        "append_execution_record",
        {
            "idempotency_key": "mcp:er-neither",
            "record_type": "主拍",
        },
    )
    assert neither.is_error is True
    assert _record_count(mcp_app.state.database) == 0


def test_append_execution_record_requires_idempotency_key(
    mcp_base_url, mcp_app
) -> None:
    ids = _seed_video_sub(mcp_app.state.database)
    call = _call_sync(
        mcp_base_url,
        "append_execution_record",
        {
            "idempotency_key": "",
            "sub_project_id": ids["sub_id"],
            "record_type": "主拍",
        },
    )
    assert call.is_error is True


def test_append_execution_record_replays_first_response(
    mcp_base_url, mcp_app
) -> None:
    ids = _seed_video_sub(mcp_app.state.database)
    args = {
        "idempotency_key": "mcp:er-replay",
        "sub_project_id": ids["sub_id"],
        "record_type": "主拍",
    }
    first = _call_sync(mcp_base_url, "append_execution_record", args)
    second = _call_sync(mcp_base_url, "append_execution_record", args)
    assert first.structured_content["created"] is True
    assert second.structured_content["created"] is False
    assert (
        second.structured_content["record"]["id"]
        == first.structured_content["record"]["id"]
    )
    assert _record_count(mcp_app.state.database) == 1


def test_append_execution_record_conflict_on_payload_mismatch(
    mcp_base_url, mcp_app
) -> None:
    ids = _seed_video_sub(mcp_app.state.database)
    _call_sync(
        mcp_base_url,
        "append_execution_record",
        {
            "idempotency_key": "mcp:er-conflict",
            "sub_project_id": ids["sub_id"],
            "record_type": "主拍",
        },
    )
    clash = _call_sync(
        mcp_base_url,
        "append_execution_record",
        {
            "idempotency_key": "mcp:er-conflict",
            "sub_project_id": ids["sub_id"],
            "record_type": "补拍",
        },
    )
    assert clash.is_error is True
    assert clash.structured_content["code"] == "idempotency_conflict"
    assert _record_count(mcp_app.state.database) == 1


# ---------------------------------------------------------------------------
# Cross-tool: reusing an existing key on a different write tool
# ---------------------------------------------------------------------------


def test_idempotency_key_is_globally_unique_across_tools(
    mcp_base_url, mcp_app
) -> None:
    # Spec §6.0 makes keys opaque and per-operation; a cross-tool collision
    # is an agent bug worth surfacing (with which stored tool owns the key)
    # rather than silently splitting into two rows.
    ids = _seed_video_sub(mcp_app.state.database)
    first = _call_sync(
        mcp_base_url,
        "capture_inspiration",
        {"idempotency_key": "mcp:crossuse", "title": "先来的"},
    )
    assert first.is_error is not True
    clash = _call_sync(
        mcp_base_url,
        "append_execution_record",
        {
            "idempotency_key": "mcp:crossuse",
            "sub_project_id": ids["sub_id"],
            "record_type": "主拍",
        },
    )
    assert clash.is_error is True
    body = clash.structured_content
    assert body["code"] == "idempotency_conflict"
    assert body["tool"] == "append_execution_record"
    assert body["stored_tool"] == "capture_inspiration"
    # And no execution record was written by the losing call.
    assert _record_count(mcp_app.state.database) == 0
