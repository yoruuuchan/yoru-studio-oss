#!/usr/bin/env python3
"""Boot the restored Studio app and probe its real HTTP health endpoint."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import tempfile
import time
from typing import Any
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener


STARTUP_TIMEOUT_SECONDS = 30.0


def _unused_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def _stop(process: subprocess.Popen[bytes] | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _output(handle: Any) -> str:
    handle.flush()
    handle.seek(0)
    value = handle.read().decode("utf-8", errors="replace")
    return value[-16_000:]


def main() -> int:
    process: subprocess.Popen[bytes] | None = None
    health: dict[str, Any] | None = None
    error: Exception | None = None
    child_output = ""
    try:
        port = _unused_loopback_port()
        environment = os.environ.copy()
        environment["STUDIO_BIND_HOST"] = "127.0.0.1"
        environment["STUDIO_BIND_PORT"] = str(port)
        direct_http = build_opener(ProxyHandler({}))
        with tempfile.TemporaryFile() as logs:
            try:
                process = subprocess.Popen(
                    ["studio", "serve"],
                    env=environment,
                    stdin=subprocess.DEVNULL,
                    stdout=logs,
                    stderr=subprocess.STDOUT,
                )
                deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
                last_probe_error = "server did not accept a connection"
                while time.monotonic() < deadline:
                    return_code = process.poll()
                    if return_code is not None:
                        raise RuntimeError(
                            f"studio serve exited before health check "
                            f"with code {return_code}"
                        )
                    try:
                        with direct_http.open(
                            f"http://127.0.0.1:{port}/health", timeout=1
                        ) as response:
                            payload = json.loads(response.read())
                            if response.status != 200:
                                raise RuntimeError(
                                    f"health endpoint returned HTTP {response.status}"
                                )
                            if not isinstance(payload, dict) or payload.get(
                                "status"
                            ) != "ok":
                                raise RuntimeError(
                                    "health endpoint returned an invalid payload: "
                                    f"{payload!r}"
                                )
                            health = payload
                            break
                    except (OSError, URLError, json.JSONDecodeError) as exc:
                        last_probe_error = str(exc)
                        time.sleep(0.2)
                if health is None:
                    raise TimeoutError(
                        "studio serve did not become healthy within "
                        f"{STARTUP_TIMEOUT_SECONDS:.0f}s: {last_probe_error}"
                    )
            except Exception as exc:  # every startup failure must be non-zero
                error = exc
            finally:
                _stop(process)
                child_output = _output(logs)
    except Exception as exc:  # startup failures must become a real non-zero exit
        error = exc

    if error is None and health is not None:
        result = {
            "status": "success",
            "server_command": ["studio", "serve"],
            "health": health,
        }
    else:
        result = {
            "status": "failed",
            "error_class": error.__class__.__name__ if error else "RuntimeError",
            "error": str(error or "health check did not complete"),
            "child_output": child_output,
        }
    # Child logs can contain bytes outside the host console encoding. Escaping
    # them keeps this evidence JSON writable even when the drill is invoked
    # from a non-UTF-8 administrative console.
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0 if result["status"] == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
