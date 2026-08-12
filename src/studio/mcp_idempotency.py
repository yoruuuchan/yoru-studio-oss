"""Idempotency ledger for the MCP write tools (spec v0.7 §6).

One helper, ``run_idempotent``, guards a business write with the four rules
the spec asks for:

* §6.1  same tool + same key + same payload → return the first response, no
  second write.
* §6.2  same tool + same key + different payload → ``IdempotencyConflict``,
  no write. (Also fires when a key is reused across tools: keys are opaque
  and agent-generated per operation, so a cross-tool collision is a bug
  worth telling the agent about, not silently splitting into two rows.)
* §6.3  failed writes do not occupy the key: an exception inside ``action``
  rolls the whole transaction back, ledger row and all.
* §6.4  ledger row and business write commit in the same transaction: they
  travel through one ``database.transaction()`` context, so no crash window
  can leave one committed without the other.

The ledger stores the serialized response, not a projection: §6.1 says the
retry sees the same result the first call did, and re-computing from live
tables would drift (e.g. an inbox row later discarded).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Callable

from studio.db import Database


class IdempotencyConflict(Exception):
    """Spec §6.2 conflict: key reused for a different tool or payload.

    Carries the two identifying strings so the tool layer can turn this into
    a structured CallToolResult (``code``: ``idempotency_conflict``,
    ``tool``, ``idempotency_key``, ``message``) without pattern-matching on
    the exception message.
    """

    def __init__(
        self,
        *,
        tool: str,
        key: str,
        stored_tool: str,
        message: str,
    ) -> None:
        super().__init__(message)
        self.tool = tool
        self.key = key
        self.stored_tool = stored_tool
        self.message = message


def canonical_hash(payload: Any) -> str:
    """Sha256 of a payload in a canonical JSON encoding.

    Dict keys are sorted so two calls with the same fields in different
    orders share a hash; lists keep their order because spec §6.5 makes
    ``append_storyboard_shots`` order-significant, and reordering other
    payload lists on the client side is a real semantic change we should
    catch as a payload mismatch, not swallow.
    """
    canonical = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def run_idempotent(
    database: Database,
    *,
    tool: str,
    key: str,
    payload: Any,
    action: Callable[[Any], dict[str, Any]],
) -> tuple[dict[str, Any], bool]:
    """Ledger-guarded write.

    ``action(connection)`` runs the business write on the ledger's own
    transaction, so any failure it raises rolls the ledger row back with it.
    Returns ``(response, created)`` — ``created`` is ``True`` on the first
    successful run and ``False`` on a replay of a stored response.
    """
    payload_hash = canonical_hash(payload)
    with database.transaction() as connection:
        row = connection.execute(
            "SELECT tool_name, payload_hash, response_json "
            "FROM mcp_idempotency_ledger WHERE idempotency_key = ?",
            (key,),
        ).fetchone()
        if row is not None:
            if row["tool_name"] != tool:
                raise IdempotencyConflict(
                    tool=tool,
                    key=key,
                    stored_tool=row["tool_name"],
                    message=(
                        f"idempotency key already used for tool "
                        f"{row['tool_name']!r}"
                    ),
                )
            if row["payload_hash"] != payload_hash:
                raise IdempotencyConflict(
                    tool=tool,
                    key=key,
                    stored_tool=tool,
                    message=(
                        "idempotency key already used with a different "
                        "payload"
                    ),
                )
            return json.loads(row["response_json"]), False
        response = action(connection)
        connection.execute(
            "INSERT INTO mcp_idempotency_ledger("
            "idempotency_key, tool_name, payload_hash, response_json"
            ") VALUES (?, ?, ?, ?)",
            (
                key,
                tool,
                payload_hash,
                json.dumps(response, ensure_ascii=False),
            ),
        )
        return response, True
