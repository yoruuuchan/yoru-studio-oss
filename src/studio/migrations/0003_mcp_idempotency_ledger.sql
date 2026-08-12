-- 0003_mcp_idempotency_ledger: back the three MCP write tools' idempotency
-- contract with a real store (spec v0.7 §6).
--
-- The three MCP write tools promise `idempotentHint=true`, and the spec
-- requires: (§6.1) same tool + same key + same payload replays the first
-- result without a second write; (§6.2) same tool + same key + different
-- payload is a hard conflict, no write; (§6.3) failed requests do not occupy
-- the key; (§6.4) if a ledger is used, its row and the business row must
-- commit in the SAME transaction (otherwise "retry-safe" is a lie about
-- crash windows). This table is that ledger. Its row and the tool's business
-- write happen inside one transaction opened by the ledger helper.
--
-- Design notes:
--   * PK is the key itself: keys are opaque, agent-generated random values
--     (§6.0), so treating them as globally unique is spec-consistent and
--     the primary index gives us the fast lookup path we need per call.
--   * `tool_name` and `payload_hash` together let us report the two
--     conflict modes precisely: "you reused this key for a different tool"
--     and "you reused this key with different arguments".
--   * `response_json` is what the first successful call returned to the
--     wire; §6.1 wants the second call to see the same result, not a
--     freshly-computed one that might have drifted (row now discarded,
--     etc.). Storing the response, not a projection, is the honest
--     interpretation of "return first result".
--   * No workspace_id: MCP is single-account Alpha like the rest of the
--     schema; adding the column here would advertise a multi-tenancy
--     boundary the surrounding code does not implement.

CREATE TABLE mcp_idempotency_ledger (
    idempotency_key TEXT PRIMARY KEY,
    tool_name TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
