-- 0004_oauth_tables: back the MCP OAuth channel with the four tables the
-- single-user Authorization Server needs (spec v0.7 §5.1 OAuth 通道; layout
-- distilled from `notes-oauth-reference.md` §1/§2, common to devspace and
-- webcodex).
--
-- Design invariants shared across all four tables:
--   * only sha256 hashes of credential material are ever stored; the plaintext
--     lives briefly in a response body and is never persisted.
--   * client_id is the join key; every downstream row cascades on client
--     deletion so a revoke_client wipes its tokens/codes in one go.
--   * expiry columns use unix seconds (INTEGER) so comparisons stay cheap
--     and match the SDK's AccessToken/RefreshToken schema (int expires_at);
--     created_at uses the schema-wide UTC ISO text convention.
--   * no workspace_id / user_id column: MCP is single-account Alpha, matching
--     the rest of the schema. Adding one now would advertise a boundary the
--     surrounding code does not implement.

CREATE TABLE oauth_clients (
    -- SDK's RegistrationHandler mints client_id as str(uuid4()); we store it
    -- verbatim so /token can join by the value the client sends back.
    client_id TEXT PRIMARY KEY,
    -- Client secret is stored plaintext, not hashed: SDK's ClientAuthenticator
    -- compares the incoming secret against the stored value with
    -- ``hmac.compare_digest`` on the plaintext (mcp/server/auth/middleware/
    -- client_auth.py). Hashing would require a totally different verification
    -- path. Devspace persists secrets the same way (its store is SQLite too);
    -- webcodex hashes because it writes its own verifier. Since we lean on the
    -- SDK's verifier, we match its expectation. NULL when
    -- token_endpoint_auth_method = 'none' (public client — DCR default for MCP
    -- connectors that own the redirect but not a server-side secret). Column
    -- is a machine credential, not a user credential; it is never exposed by
    -- any query outside the OAuth token endpoint's compare_digest.
    client_secret TEXT,
    -- JSON array of registered redirect URIs; validated against a host allowlist
    -- at register time, then compared to /authorize's redirect_uri by the SDK.
    redirect_uris TEXT NOT NULL,
    -- JSON arrays of the client's registered OAuth capabilities. Stored as
    -- text so we can round-trip whatever the client sent and echo it back.
    grant_types TEXT NOT NULL,
    response_types TEXT NOT NULL,
    scope TEXT,
    token_endpoint_auth_method TEXT NOT NULL,
    client_name TEXT,
    application_type TEXT,
    client_id_issued_at INTEGER NOT NULL,
    -- Per RFC 7591 §3.2.1: 0 means never expires; NULL when there is no secret.
    client_secret_expires_at INTEGER,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE oauth_authorization_codes (
    -- sha256(code_string); the code string is a single-use random token
    -- returned only in the /authorize redirect and never persisted.
    code_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
    redirect_uri TEXT NOT NULL,
    -- 0/1: whether the client actually sent a redirect_uri in the /authorize
    -- call, or relied on the single-registered-URI shortcut. The SDK's
    -- TokenHandler compares token-side redirect_uri to auth-side using this
    -- flag; propagating it is the only way to keep that check honest.
    redirect_uri_provided_explicitly INTEGER NOT NULL,
    code_challenge TEXT NOT NULL,
    scopes TEXT NOT NULL,
    resource TEXT,
    subject TEXT,
    expires_at INTEGER NOT NULL,
    -- Consumption is done atomically by a conditional UPDATE
    -- (SET consumed_at = ? WHERE code_hash = ? AND consumed_at IS NULL);
    -- a zero-row change tells exchange_authorization_code that the code was
    -- already used, and it fails the exchange with invalid_grant.
    consumed_at INTEGER,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE oauth_access_tokens (
    -- sha256(access_token_plaintext); the plaintext leaves the AS only via
    -- the /token response and lives in the client's memory + WWW-Authenticate
    -- header of failed calls.
    token_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
    scopes TEXT NOT NULL,
    -- RFC 8707 resource indicator, if the client bound the token to a resource
    -- server URL at /token time. Currently informational — we do one MCP
    -- server per deployment, so no runtime enforcement here.
    resource TEXT,
    -- Resource owner. Single-user provider: constant "yoru" for anything the
    -- password flow issues. Kept as a column instead of a hard-coded value so
    -- a future migration to multi-user does not require a schema change.
    subject TEXT,
    expires_at INTEGER NOT NULL,
    -- NULL for live tokens; set to a unix timestamp when /revoke fires or when
    -- refresh rotation invalidates the pair.
    revoked_at INTEGER,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE oauth_refresh_tokens (
    token_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
    scopes TEXT NOT NULL,
    subject TEXT,
    -- NULL = never expires. Per SDK protocol, the AS decides; we use the
    -- configured refresh TTL for concrete values.
    expires_at INTEGER,
    revoked_at INTEGER,
    -- Audit only: points to the token_hash this one rotated from, so a leaked
    -- refresh chain can be traced. Not indexed — rotation happens in-process
    -- so the query load is negligible.
    rotated_from_hash TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- Client-scoped scans (list-all-tokens-for-client, revoke-cascade) are the
-- only non-PK access pattern we anticipate. Two small indexes keep them
-- from becoming a full-table scan if the token table ever grows.
CREATE INDEX idx_oauth_access_tokens_client ON oauth_access_tokens(client_id);
CREATE INDEX idx_oauth_refresh_tokens_client ON oauth_refresh_tokens(client_id);
