from __future__ import annotations

import hashlib
import secrets
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from studio import inbox
from studio.config import AppSettings
from studio.db import Database
from studio.web import create_app


def _client(settings: AppSettings) -> TestClient:
    # https base URL so the cookie jar accepts Secure cookies in remote mode.
    return TestClient(create_app(settings), base_url="https://testserver")


def _radar_settings(settings: AppSettings, token: str) -> AppSettings:
    return replace(
        settings,
        security=replace(
            settings.security,
            radar_token_hash=hashlib.sha256(
                token.encode("utf-8")
            ).hexdigest(),
        ),
    )


@pytest.fixture
def radar(settings: AppSettings) -> SimpleNamespace:
    """An app that trusts exactly one freshly generated Radar token.

    The token is random per test and never leaves the process, so no real
    credential can ever end up in the repository.
    """
    token = secrets.token_urlsafe(32)
    return SimpleNamespace(
        settings=settings,
        token=token,
        client=_client(_radar_settings(settings, token)),
    )


def _deliver(radar: SimpleNamespace, **fields):
    return radar.client.post(
        "/api/inbox",
        json=fields,
        headers={"authorization": f"Bearer {radar.token}"},
    )


def _counts(radar: SimpleNamespace) -> dict[str, int]:
    return radar.client.get("/api/inbox").json()["counts"]


def _login(client: TestClient, password: str):
    csrf = client.get("/api/auth/login-csrf").json()["csrf"]
    return client.post(
        "/api/auth/login", json={"password": password, "csrf": csrf}
    )


def _row(radar: SimpleNamespace, item_id: int):
    database = Database(radar.settings.paths.database_path)
    with database.connect() as connection:
        return connection.execute(
            "SELECT * FROM inbox_items WHERE id = ?", (item_id,)
        ).fetchone()


# ---------------------------------------------------------------------------
# Delivery and the triple dedup (Assessment Q8)
# ---------------------------------------------------------------------------


def test_new_delivery_creates_radar_item(radar) -> None:
    response = _deliver(
        radar,
        title="Radar find",
        first_reaction="worth a look",
        links="https://example.invalid/a",
        radar_topic_id="topic-1",
        canonical_url="https://example.invalid/a",
        idempotency_key="delivery-1",
    )
    assert response.status_code == 201
    body = response.json()
    assert body["deduplicated"] is False
    item = body["item"]
    assert item["source"] == "radar"
    assert item["title"] == "Radar find"
    assert item["first_reaction"] == "worth a look"
    assert item["links"] == "https://example.invalid/a"
    assert item["status"] == "pending"

    # The dedup keys are not part of the item projection, so read the row.
    row = _row(radar, item["id"])
    assert row["source"] == "radar"
    assert row["radar_topic_id"] == "topic-1"
    assert row["canonical_url"] == "https://example.invalid/a"
    assert row["idempotency_key"] == "delivery-1"


def test_repeat_idempotency_key_returns_existing_id(radar) -> None:
    first = _deliver(radar, title="once", idempotency_key="d-1")
    assert first.status_code == 201

    second = _deliver(radar, title="twice", idempotency_key="d-1")
    assert second.status_code == 200
    body = second.json()
    assert body["deduplicated"] is True
    assert body["item"]["id"] == first.json()["item"]["id"]
    # The row that got there first keeps its own title; a repeat delivery
    # returns what exists and never overwrites it.
    assert body["item"]["title"] == "once"
    assert _counts(radar) == {"pending": 1, "discarded": 0}


def test_repeat_radar_topic_id_returns_existing_id(radar) -> None:
    first = _deliver(
        radar, title="topic", radar_topic_id="t-2", idempotency_key="d-2a"
    )
    assert first.status_code == 201

    second = _deliver(
        radar, title="same topic", radar_topic_id="t-2", idempotency_key="d-2b"
    )
    assert second.status_code == 200
    assert second.json()["deduplicated"] is True
    assert second.json()["item"]["id"] == first.json()["item"]["id"]
    assert _counts(radar) == {"pending": 1, "discarded": 0}


def test_repeat_canonical_url_returns_existing_id(radar) -> None:
    first = _deliver(
        radar,
        title="link",
        canonical_url="https://example.invalid/same",
        radar_topic_id="t-3a",
        idempotency_key="d-3a",
    )
    assert first.status_code == 201

    second = _deliver(
        radar,
        title="same link",
        canonical_url="https://example.invalid/same",
        radar_topic_id="t-3b",
        idempotency_key="d-3b",
    )
    assert second.status_code == 200
    assert second.json()["deduplicated"] is True
    assert second.json()["item"]["id"] == first.json()["item"]["id"]
    assert _counts(radar) == {"pending": 1, "discarded": 0}


def test_three_distinct_keys_create_two_items(radar) -> None:
    first = _deliver(
        radar,
        title="one",
        radar_topic_id="t-4a",
        canonical_url="https://example.invalid/4a",
        idempotency_key="d-4a",
    )
    second = _deliver(
        radar,
        title="two",
        radar_topic_id="t-4b",
        canonical_url="https://example.invalid/4b",
        idempotency_key="d-4b",
    )
    assert first.status_code == 201
    assert second.status_code == 201
    assert second.json()["deduplicated"] is False
    assert second.json()["item"]["id"] != first.json()["item"]["id"]
    assert _counts(radar) == {"pending": 2, "discarded": 0}


def test_all_keys_null_never_deduplicates(radar) -> None:
    # The three unique indexes are partial (WHERE ... IS NOT NULL), so SQLite
    # never compares NULLs and two keyless deliveries are two items. Pinning
    # the DDL's behaviour here so it cannot drift silently.
    first = _deliver(radar, title="keyless")
    second = _deliver(radar, title="keyless")
    assert first.status_code == 201
    assert second.status_code == 201
    assert second.json()["item"]["id"] != first.json()["item"]["id"]
    assert _counts(radar) == {"pending": 2, "discarded": 0}


def test_repeat_of_discarded_item_returns_it_without_reviving(radar) -> None:
    first = _deliver(radar, title="junk", idempotency_key="d-7").json()["item"]
    discard = radar.client.post(f"/api/inbox/{first['id']}/discard")
    assert discard.status_code == 200

    repeat = _deliver(radar, title="junk again", idempotency_key="d-7")
    assert repeat.status_code == 200
    item = repeat.json()["item"]
    assert item["id"] == first["id"]
    # Yoru already threw this topic away; a re-delivery must not overturn
    # her judgement, nor stack a second copy behind it.
    assert item["status"] == "discarded"
    assert item["discarded_at"] is not None
    assert _counts(radar) == {"pending": 0, "discarded": 1}


def test_repeat_of_converted_item_returns_it_without_reviving(radar) -> None:
    first = _deliver(
        radar, title="promoted", idempotency_key="d-8"
    ).json()["item"]
    convert = radar.client.post(
        f"/api/inbox/{first['id']}/convert", json={"category": "personal"}
    )
    assert convert.status_code == 201

    repeat = _deliver(radar, title="promoted again", idempotency_key="d-8")
    assert repeat.status_code == 200
    item = repeat.json()["item"]
    assert item["id"] == first["id"]
    assert item["status"] == "converted"
    assert _counts(radar) == {"pending": 0, "discarded": 0}


def test_missing_or_blank_title_returns_400(radar) -> None:
    assert _deliver(radar, idempotency_key="d-13a").status_code == 400
    blank = _deliver(radar, title="   ", idempotency_key="d-13b")
    assert blank.status_code == 400
    assert _counts(radar) == {"pending": 0, "discarded": 0}


def test_insert_race_returns_existing_row(settings, monkeypatch) -> None:
    database = Database(settings.paths.database_path)
    database.migrate()
    first, deduplicated = inbox.intake_from_radar(
        database, title="winner", idempotency_key="d-14"
    )
    assert deduplicated is False

    real_lookup = inbox._find_radar_duplicate
    calls: list[dict] = []

    def blind_first_lookup(connection, keys):
        # Stands in for a competing delivery committing between the dedup
        # lookup and our INSERT: the lookup sees nothing, then the partial
        # unique index rejects the row.
        calls.append(keys)
        if len(calls) == 1:
            return None
        return real_lookup(connection, keys)

    monkeypatch.setattr(inbox, "_find_radar_duplicate", blind_first_lookup)
    second, deduplicated = inbox.intake_from_radar(
        database, title="loser", idempotency_key="d-14"
    )
    # IntegrityError is caught and turned back into the existing row, not
    # into a 500 that would leave Radar unsure whether we took the item.
    assert deduplicated is True
    assert second["id"] == first["id"]
    assert second["title"] == "winner"
    assert len(calls) == 2


# ---------------------------------------------------------------------------
# Bearer channel auth (Assessment Q8)
# ---------------------------------------------------------------------------


def test_radar_auth_failures_share_one_message(radar) -> None:
    empty = radar.client.post(
        "/api/inbox", json={"title": "x"}, headers={"authorization": "Bearer"}
    )
    wrong = radar.client.post(
        "/api/inbox",
        json={"title": "x"},
        headers={"authorization": f"Bearer {secrets.token_urlsafe(32)}"},
    )
    # Same data dir, but this app has no radar_token_hash configured: a
    # caller must not be able to tell "Radar not wired up here" from
    # "wrong token", because that would leak the deployment's state.
    unconfigured = _client(radar.settings).post(
        "/api/inbox",
        json={"title": "x"},
        headers={"authorization": f"Bearer {radar.token}"},
    )
    responses = (empty, wrong, unconfigured)
    assert [response.status_code for response in responses] == [401, 401, 401]
    assert len({response.json()["detail"] for response in responses}) == 1
    assert _counts(radar) == {"pending": 0, "discarded": 0}


def test_auth_failure_records_security_event_without_token(radar) -> None:
    wrong = secrets.token_urlsafe(32)
    response = radar.client.post(
        "/api/inbox",
        json={"title": "x"},
        headers={"authorization": f"Bearer {wrong}"},
    )
    assert response.status_code == 401

    database = Database(radar.settings.paths.database_path)
    with database.connect() as connection:
        rows = connection.execute(
            """
            SELECT * FROM security_events
            WHERE event_type = 'radar_auth_failed'
            """
        ).fetchall()
    assert len(rows) == 1
    recorded = " ".join(str(value) for value in tuple(rows[0]))
    for token in (wrong, radar.token):
        assert token not in recorded
        # Not even a fragment, from either end, at any length worth having.
        for size in (8, 12, 16):
            assert token[:size] not in recorded
            assert token[-size:] not in recorded


def test_repeated_radar_auth_failure_is_coalesced_per_client(radar) -> None:
    for _ in range(5):
        response = radar.client.post(
            "/api/inbox",
            json={"title": "x"},
            headers={
                "authorization": f"Bearer {secrets.token_urlsafe(32)}"
            },
        )
        assert response.status_code == 401

    database = Database(radar.settings.paths.database_path)
    with database.connect() as connection:
        count = connection.execute(
            """
            SELECT COUNT(*) FROM security_events
            WHERE event_type = 'radar_auth_failed'
            """
        ).fetchone()[0]
    assert count == 1


def test_no_authorization_header_stays_on_the_session_channel(
    remote_settings,
) -> None:
    token = secrets.token_urlsafe(32)
    client = _client(_radar_settings(remote_settings, token))
    response = client.post("/api/inbox", json={"title": "anonymous"})
    # No Bearer header means this was never a Radar request, so it gets the
    # session channel's own 401 rather than Radar's.
    assert response.status_code == 401
    assert response.json()["detail"] == {"authenticated": False}


# ---------------------------------------------------------------------------
# The session channel must not lose anything to the Bearer channel
# ---------------------------------------------------------------------------


def test_bearer_channel_needs_no_csrf_in_remote_mode(remote_settings) -> None:
    token = secrets.token_urlsafe(32)
    client = _client(_radar_settings(remote_settings, token))
    # No login, no cookies, no X-CSRF-Token: exactly what Radar can send.
    response = client.post(
        "/api/inbox",
        json={"title": "from radar", "idempotency_key": "d-11"},
        headers={"authorization": f"Bearer {token}"},
    )
    assert response.status_code == 201
    assert response.json()["item"]["source"] == "radar"


def test_session_channel_csrf_survives_radar_being_configured(
    remote_settings,
) -> None:
    token = secrets.token_urlsafe(32)
    client = _client(_radar_settings(remote_settings, token))
    csrf = _login(client, "correct horse battery staple").json()["csrf_token"]

    # The regression this change could most plausibly cause: skipping CSRF
    # on the Bearer branch must not skip it on the session branch.
    missing_csrf = client.post("/api/inbox", json={"title": "no csrf"})
    assert missing_csrf.status_code == 403

    accepted = client.post(
        "/api/inbox",
        json={"title": "manual"},
        headers={"x-csrf-token": csrf},
    )
    assert accepted.status_code == 201
    assert accepted.json()["item"]["source"] == "manual"


def test_no_cors_lets_a_page_forge_the_bearer_channel(remote_settings) -> None:
    # Skipping CSRF on the Bearer branch is only safe because no browser
    # attaches an Authorization header on another site's behalf, and a
    # script that sets one cross-origin must first pass a preflight. This
    # app answers none, so the preflight fails and the request is never
    # sent. If CORS middleware is ever added, this test must be revisited
    # before the Bearer branch can keep skipping CSRF.
    token = secrets.token_urlsafe(32)
    client = _client(_radar_settings(remote_settings, token))
    preflight = client.options(
        "/api/inbox",
        headers={
            "origin": "https://evil.invalid",
            "access-control-request-method": "POST",
            "access-control-request-headers": "authorization,content-type",
        },
    )
    assert preflight.status_code == 405
    assert "access-control-allow-origin" not in preflight.headers
    assert "access-control-allow-credentials" not in preflight.headers


def test_bearer_does_not_bypass_session_on_other_routes(
    remote_settings,
) -> None:
    token = secrets.token_urlsafe(32)
    client = _client(_radar_settings(remote_settings, token))
    auth = {"authorization": f"Bearer {token}"}
    # A valid Radar token is a delivery credential, not a login. Only
    # POST /api/inbox consults it; every other route still wants a session.
    assert client.get("/api/inbox", headers=auth).status_code == 401
    assert client.post("/api/inbox/1/discard", headers=auth).status_code == 401
    assert client.post("/api/inbox/1/restore", headers=auth).status_code == 401
    assert client.get("/api/projects", headers=auth).status_code == 401


def test_session_request_with_bogus_bearer_is_rejected(
    remote_settings,
) -> None:
    token = secrets.token_urlsafe(32)
    client = _client(_radar_settings(remote_settings, token))
    csrf = _login(client, "correct horse battery staple").json()["csrf_token"]
    response = client.post(
        "/api/inbox",
        json={"title": "smuggled"},
        headers={
            "authorization": f"Bearer {secrets.token_urlsafe(32)}",
            "x-csrf-token": csrf,
        },
    )
    # The header alone picks the channel, so a logged-in caller waving a bad
    # Bearer gets Radar's 401 — it is never a free pass into either channel.
    assert response.status_code == 401
    assert client.get("/api/inbox").json()["counts"]["pending"] == 0
