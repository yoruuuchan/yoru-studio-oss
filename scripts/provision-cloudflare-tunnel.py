#!/usr/bin/env python3
"""Provision one remotely managed Cloudflare Tunnel without printing its token."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


API_ROOT = "https://api.cloudflare.com/client/v4"


def request(
    token: str,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    query: dict[str, str] | None = None,
) -> dict[str, Any]:
    url = f"{API_ROOT}{path}"
    if query:
        url = f"{url}?{urllib.parse.urlencode(query)}"
    payload = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "yoru-studio-tunnel-provisioner/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            result = json.load(response)
    except urllib.error.HTTPError as exc:
        try:
            detail = json.load(exc)
        except (json.JSONDecodeError, UnicodeDecodeError):
            detail = {"errors": [{"message": f"HTTP {exc.code}"}]}
        messages = ", ".join(
            str(item.get("message", "unknown error"))
            for item in detail.get("errors", [])
        )
        raise RuntimeError(
            f"Cloudflare API {method} {path} failed: {messages or exc.reason}"
        ) from exc
    if not result.get("success"):
        messages = ", ".join(
            str(item.get("message", "unknown error"))
            for item in result.get("errors", [])
        )
        raise RuntimeError(
            f"Cloudflare API {method} {path} failed: {messages or 'unknown error'}"
        )
    return result


def find_tunnel(token: str, account_id: str, name: str) -> dict[str, Any] | None:
    response = request(
        token,
        "GET",
        f"/accounts/{account_id}/cfd_tunnel",
        query={"name": name, "is_deleted": "false"},
    )
    exact = [item for item in response["result"] if item.get("name") == name]
    if len(exact) > 1:
        raise RuntimeError(f"More than one active tunnel is named {name!r}")
    return exact[0] if exact else None


def find_dns_record(
    token: str, zone_id: str, hostname: str
) -> dict[str, Any] | None:
    response = request(
        token,
        "GET",
        f"/zones/{zone_id}/dns_records",
        query={"type": "CNAME", "name": hostname},
    )
    exact = [item for item in response["result"] if item.get("name") == hostname]
    if len(exact) > 1:
        raise RuntimeError(f"More than one CNAME exists for {hostname!r}")
    return exact[0] if exact else None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--zone-id", required=True)
    parser.add_argument("--tunnel-name", required=True)
    parser.add_argument("--hostname", required=True)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--token-output", type=Path, required=True)
    args = parser.parse_args()

    token = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    if not token:
        raise RuntimeError("CLOUDFLARE_API_TOKEN is required")

    tunnel = find_tunnel(token, args.account_id, args.tunnel_name)
    created = False
    if tunnel is None:
        tunnel_secret = secrets.token_bytes(32)
        response = request(
            token,
            "POST",
            f"/accounts/{args.account_id}/cfd_tunnel",
            body={
                "name": args.tunnel_name,
                "config_src": "cloudflare",
                "tunnel_secret": __import__("base64").b64encode(
                    tunnel_secret
                ).decode("ascii"),
            },
        )
        tunnel = response["result"]
        created = True

    tunnel_id = str(tunnel["id"])
    request(
        token,
        "PUT",
        (
            f"/accounts/{args.account_id}/cfd_tunnel/"
            f"{tunnel_id}/configurations"
        ),
        body={
            "config": {
                "ingress": [
                    {"hostname": args.hostname, "service": args.origin},
                    {"service": "http_status:404"},
                ],
                "warp-routing": {"enabled": False},
            }
        },
    )

    expected_target = f"{tunnel_id}.cfargotunnel.com"
    dns_record = find_dns_record(token, args.zone_id, args.hostname)
    if dns_record is None:
        request(
            token,
            "POST",
            f"/zones/{args.zone_id}/dns_records",
            body={
                "type": "CNAME",
                "name": args.hostname,
                "content": expected_target,
                "proxied": True,
                "ttl": 1,
                "comment": "Yoru Studio private application tunnel",
            },
        )
    elif (
        dns_record.get("content") != expected_target
        or dns_record.get("proxied") is not True
    ):
        raise RuntimeError(
            f"Existing DNS record for {args.hostname!r} does not match this tunnel"
        )

    connector_token = request(
        token,
        "GET",
        f"/accounts/{args.account_id}/cfd_tunnel/{tunnel_id}/token",
    )["result"]
    args.token_output.parent.mkdir(parents=True, exist_ok=True)
    args.token_output.write_text(str(connector_token), encoding="utf-8")
    try:
        args.token_output.chmod(0o600)
    except OSError:
        pass

    print(
        json.dumps(
            {
                "status": "ready",
                "created": created,
                "tunnel_id": tunnel_id,
                "tunnel_name": args.tunnel_name,
                "hostname": args.hostname,
                "origin": args.origin,
                "token_output": str(args.token_output),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        raise SystemExit(2)
