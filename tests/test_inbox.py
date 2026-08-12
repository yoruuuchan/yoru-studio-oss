from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from studio.db import Database
from studio.web import create_app


def _client(settings) -> TestClient:
    # https base URL so the cookie jar accepts Secure cookies in remote mode.
    return TestClient(create_app(settings), base_url="https://testserver")


def _login(client: TestClient, password: str):
    csrf = client.get("/api/auth/login-csrf").json()["csrf"]
    return client.post(
        "/api/auth/login", json={"password": password, "csrf": csrf}
    )


def _parse_iso_z(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


# ---------------------------------------------------------------------------
# Local mode: auth bypassed, CSRF not required.
# ---------------------------------------------------------------------------


def test_create_item_returns_201_with_echoed_fields(settings) -> None:
    client = _client(settings)
    response = client.post(
        "/api/inbox",
        json={"title": "Test title", "first_reaction": "hot", "links": "https://x"},
    )
    assert response.status_code == 201
    item = response.json()["item"]
    assert item["title"] == "Test title"
    assert item["first_reaction"] == "hot"
    assert item["links"] == "https://x"
    assert item["status"] == "pending"
    assert item["source"] == "manual"
    assert item["discarded_at"] is None
    assert item["purge_after"] is None
    assert item["id"] >= 1


def test_create_whitespace_title_returns_400(settings) -> None:
    # pydantic only guards the type and the 500-char ceiling; a blank or
    # missing title is the business layer's 400.
    client = _client(settings)
    response = client.post("/api/inbox", json={"title": " "})
    assert response.status_code == 400


def test_create_missing_title_returns_400_wrong_type_422(settings) -> None:
    # The session channel's full title contract, pinned because unit 7.1a
    # moved absent/null off pydantic and onto the business layer.
    client = _client(settings)
    absent = client.post("/api/inbox", json={})
    null = client.post("/api/inbox", json={"title": None})
    wrong_type = client.post("/api/inbox", json={"title": 123})
    assert (absent.status_code, absent.json()["detail"]) == (
        400,
        "title is required",
    )
    assert (null.status_code, null.json()["detail"]) == (
        400,
        "title is required",
    )
    assert wrong_type.status_code == 422


def test_list_returns_items_newest_first(settings) -> None:
    client = _client(settings)
    ids = []
    for title in ("first", "second", "third"):
        response = client.post("/api/inbox", json={"title": title})
        ids.append(response.json()["item"]["id"])

    response = client.get("/api/inbox")
    assert response.status_code == 200
    body = response.json()
    returned_ids = [item["id"] for item in body["items"]]
    # created_at DESC, id DESC — most recent insert first.
    assert returned_ids == list(reversed(ids))


def test_counts_reflect_both_buckets(settings) -> None:
    client = _client(settings)
    kept_a = client.post("/api/inbox", json={"title": "keep-a"}).json()["item"]["id"]
    kept_b = client.post("/api/inbox", json={"title": "keep-b"}).json()["item"]["id"]
    discarded = client.post("/api/inbox", json={"title": "toss"}).json()["item"]["id"]
    assert client.post(f"/api/inbox/{discarded}/discard").status_code == 200

    counts = client.get("/api/inbox").json()["counts"]
    assert counts == {"pending": 2, "discarded": 1}
    _ = (kept_a, kept_b)  # referenced above to make the intent explicit


def test_list_discarded_bucket(settings) -> None:
    client = _client(settings)
    kept = client.post("/api/inbox", json={"title": "keep"}).json()["item"]["id"]
    tossed = client.post("/api/inbox", json={"title": "toss"}).json()["item"]["id"]
    client.post(f"/api/inbox/{tossed}/discard")

    body = client.get("/api/inbox", params={"status": "discarded"}).json()
    assert [item["id"] for item in body["items"]] == [tossed]
    assert kept not in {item["id"] for item in body["items"]}


def test_discard_sets_timestamps_with_seven_day_purge(settings) -> None:
    client = _client(settings)
    item_id = client.post("/api/inbox", json={"title": "gone"}).json()["item"]["id"]
    response = client.post(f"/api/inbox/{item_id}/discard")
    assert response.status_code == 200
    item = response.json()["item"]
    assert item["status"] == "discarded"
    assert item["discarded_at"] is not None
    assert item["purge_after"] is not None
    discarded_at = _parse_iso_z(item["discarded_at"])
    purge_after = _parse_iso_z(item["purge_after"])
    # RECYCLE_DAYS = 7; both timestamps derive from a single now_dt so the
    # difference is exact once serialised to second precision.
    assert purge_after - discarded_at == timedelta(days=7)


def test_discard_twice_is_idempotent(settings) -> None:
    client = _client(settings)
    item_id = client.post("/api/inbox", json={"title": "twice"}).json()["item"]["id"]
    first = client.post(f"/api/inbox/{item_id}/discard").json()["item"]
    second = client.post(f"/api/inbox/{item_id}/discard").json()["item"]
    assert second["status"] == "discarded"
    # Second call short-circuits without rewriting the timestamps.
    assert second["discarded_at"] == first["discarded_at"]
    assert second["purge_after"] == first["purge_after"]


def test_restore_clears_timestamps(settings) -> None:
    client = _client(settings)
    item_id = client.post("/api/inbox", json={"title": "oops"}).json()["item"]["id"]
    client.post(f"/api/inbox/{item_id}/discard")
    response = client.post(f"/api/inbox/{item_id}/restore")
    assert response.status_code == 200
    item = response.json()["item"]
    assert item["status"] == "pending"
    assert item["discarded_at"] is None
    assert item["purge_after"] is None


def test_restore_twice_is_idempotent(settings) -> None:
    client = _client(settings)
    item_id = client.post("/api/inbox", json={"title": "still-here"}).json()["item"]["id"]
    # A pending item should tolerate a repeated restore.
    first = client.post(f"/api/inbox/{item_id}/restore").json()["item"]
    second = client.post(f"/api/inbox/{item_id}/restore").json()["item"]
    assert first["status"] == "pending"
    assert second["status"] == "pending"


def test_discard_missing_item_returns_404(settings) -> None:
    client = _client(settings)
    response = client.post("/api/inbox/9999/discard")
    assert response.status_code == 404


def test_restore_missing_item_returns_404(settings) -> None:
    client = _client(settings)
    response = client.post("/api/inbox/9999/restore")
    assert response.status_code == 404


def test_activity_log_records_lifecycle_actions(settings) -> None:
    client = _client(settings)
    item_id = client.post("/api/inbox", json={"title": "audit"}).json()["item"]["id"]
    client.post(f"/api/inbox/{item_id}/discard")
    client.post(f"/api/inbox/{item_id}/restore")

    database = Database(settings.paths.database_path)
    with database.connect() as connection:
        rows = connection.execute(
            """
            SELECT action FROM activity_log
            WHERE inbox_item_id = ?
            ORDER BY id ASC
            """,
            (item_id,),
        ).fetchall()
    assert [row["action"] for row in rows] == ["created", "discarded", "restored"]


# ---------------------------------------------------------------------------
# Remote mode: session required, CSRF enforced on writes.
# ---------------------------------------------------------------------------


def test_remote_get_without_session_returns_401(remote_settings) -> None:
    client = _client(remote_settings)
    response = client.get("/api/inbox")
    assert response.status_code == 401


def test_remote_post_without_session_returns_401(remote_settings) -> None:
    client = _client(remote_settings)
    response = client.post("/api/inbox", json={"title": "no auth"})
    assert response.status_code == 401


def test_remote_post_without_csrf_header_returns_403(remote_settings) -> None:
    client = _client(remote_settings)
    assert _login(client, "correct horse battery staple").status_code == 200
    # Logged in but no X-CSRF-Token header on the write.
    response = client.post("/api/inbox", json={"title": "missing csrf"})
    assert response.status_code == 403


def test_remote_post_with_csrf_header_creates_item(remote_settings) -> None:
    client = _client(remote_settings)
    csrf_token = _login(client, "correct horse battery staple").json()["csrf_token"]
    response = client.post(
        "/api/inbox",
        json={"title": "with csrf"},
        headers={"x-csrf-token": csrf_token},
    )
    assert response.status_code == 201
    assert response.json()["item"]["title"] == "with csrf"
