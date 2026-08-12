from __future__ import annotations

from collections.abc import Awaitable, Callable

import pytest
from starlette.types import Message, Receive, Scope, Send

from studio.web.body_limit import RequestBodyLimitMiddleware


def _scope(
    headers: list[tuple[bytes, bytes]],
    *,
    path: str = "/api/inbox",
    method: str = "POST",
) -> Scope:
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "https",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": ("203.0.113.1", 12345),
        "server": ("testserver", 443),
        "state": {},
    }


async def _run(
    middleware: RequestBodyLimitMiddleware,
    scope: Scope,
    chunks: list[bytes],
) -> list[Message]:
    queued = [
        {
            "type": "http.request",
            "body": chunk,
            "more_body": index < len(chunks) - 1,
        }
        for index, chunk in enumerate(chunks)
    ]
    sent: list[Message] = []

    async def receive() -> Message:
        if queued:
            return queued.pop(0)  # type: ignore[return-value]
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(message)

    await middleware(scope, receive, send)
    return sent


def _reader_app(
    captured: list[bytes],
) -> Callable[[Scope, Receive, Send], Awaitable[None]]:
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            body.extend(message.get("body", b""))
            if not message.get("more_body", False):
                break
        captured.append(bytes(body))
        await send(
            {
                "type": "http.response.start",
                "status": 204,
                "headers": [],
            }
        )
        await send({"type": "http.response.body", "body": b""})

    return app


@pytest.mark.anyio
async def test_declared_oversize_rejected_before_app_reads_body() -> None:
    captured: list[bytes] = []
    middleware = RequestBodyLimitMiddleware(
        _reader_app(captured), json_limit=8, multipart_limit=16
    )
    sent = await _run(
        middleware,
        _scope(
            [
                (b"content-type", b"application/json"),
                (b"content-length", b"9"),
            ]
        ),
        [b"123456789"],
    )

    assert captured == []
    assert sent[0]["status"] == 413


@pytest.mark.anyio
async def test_chunked_oversize_rejected_without_content_length() -> None:
    captured: list[bytes] = []
    middleware = RequestBodyLimitMiddleware(
        _reader_app(captured), json_limit=8, multipart_limit=16
    )
    sent = await _run(
        middleware,
        _scope([(b"content-type", b"application/json")]),
        [b"1234", b"56789"],
    )

    assert captured == []
    assert sent[0]["status"] == 413


@pytest.mark.anyio
async def test_multipart_uses_file_limit_plus_overhead() -> None:
    captured: list[bytes] = []
    middleware = RequestBodyLimitMiddleware(
        _reader_app(captured), json_limit=4, multipart_limit=12
    )
    sent = await _run(
        middleware,
        _scope(
            [(b"content-type", b"multipart/form-data; boundary=x")],
            path="/api/attachments/upload",
        ),
        [b"123456", b"7890"],
    )

    assert captured == [b"1234567890"]
    assert sent[0]["status"] == 204


@pytest.mark.anyio
async def test_multipart_label_cannot_raise_limit_on_json_route() -> None:
    captured: list[bytes] = []
    middleware = RequestBodyLimitMiddleware(
        _reader_app(captured), json_limit=4, multipart_limit=12
    )
    sent = await _run(
        middleware,
        _scope(
            [(b"content-type", b"multipart/form-data; boundary=x")],
            path="/api/auth/login",
        ),
        [b"12345"],
    )

    assert captured == []
    assert sent[0]["status"] == 413
