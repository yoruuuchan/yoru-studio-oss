"""Single-user OAuth Authorization Server + Resource Server for MCP (spec §5.1 M4).

Implements the `OAuthAuthorizationServerProvider` protocol from the official
MCP Python SDK against studio's SQLite. Follows the devspace pattern (see
`notes-oauth-reference.md` §1): opaque randomly-generated tokens stored as
sha256 hashes, PKCE-S256 mandatory, authorization codes single-use with a
short TTL, refresh rotation inside a single transaction.

Deliberately excluded (spec §5.1 keeps M4 minimal):
- JWT / JWKS. Tokens are opaque; validation is a hash lookup, no crypto.
- Multi-user / OIDC. Every issued token has ``subject = "yoru"``.
- Introspection / TokenVerifier separation. This provider covers both AS and RS
  duties in-process, matching devspace's single-binary shape.

The custom ``/authorize`` handler lives in ``studio.web.oauth_routes`` — we
bypass the SDK's AuthorizationHandler entirely because it expects
``provider.authorize()`` to return a URL for a 302, but our single-user model
needs to render an HTML password form first. ``authorize()`` here is a
protocol shim that raises: nothing in the wired route table calls it.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from typing import Any
from urllib.parse import urlparse

from pydantic import AnyUrl

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from studio.config import OAuthSettings
from studio.db import Database


# Prefixes exist so the /mcp middleware can dispatch by first four chars
# (`oat_` = OAuth path; anything else = static Bearer path). Devspace uses no
# prefix; webcodex prefixes every credential kind. We take webcodex's approach
# because we need the discriminator anyway to keep both bearer channels alive.
ACCESS_TOKEN_PREFIX = "oat_"
REFRESH_TOKEN_PREFIX = "ort_"
AUTHORIZATION_CODE_PREFIX = "oac_"

# Single-user constant `subject` claim; carried through AccessToken → session
# ownership. If this ever becomes multi-user, this constant becomes a real
# lookup — no schema change needed, since oauth_access_tokens.subject is a
# text column already.
SUBJECT = "yoru"

# Loopback hosts are always allowed as redirect targets: devspace precedent
# (`notes-oauth-reference.md` §1.4), and it lets tests use 127.0.0.1 without
# threading the allowlist into every fixture.
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def hash_token(token: str) -> str:
    """sha256 hex of an opaque token. Used both for lookup and storage."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _mint(prefix: str) -> str:
    """Return an opaque token of the form ``<prefix><32 base64url bytes>``.

    32 bytes = 256 bits of entropy, matching devspace and webcodex. The
    prefix keeps the type discoverable at a glance (in logs, in debug UIs)
    and gives the /mcp middleware a cheap dispatch key.
    """
    return f"{prefix}{secrets.token_urlsafe(32)}"


def redirect_host_allowed(
    redirect_uri: str, allowed_hosts: tuple[str, ...] | frozenset[str]
) -> bool:
    """True if ``redirect_uri``'s host is loopback or in the allowlist.

    Comparison is on hostname only: a whitelist entry ``chatgpt.com`` matches
    ``https://chatgpt.com/oauth/callback`` but not ``https://evil.example``.
    """
    try:
        host = urlparse(redirect_uri).hostname
    except Exception:
        return False
    if host is None:
        return False
    if host in _LOOPBACK_HOSTS:
        return True
    return host in set(allowed_hosts)


def _row_to_client(row: Any) -> OAuthClientInformationFull:
    """Materialise an ``oauth_clients`` row into the SDK's pydantic model."""
    return OAuthClientInformationFull.model_validate(
        {
            "client_id": row["client_id"],
            "client_secret": row["client_secret"],
            "redirect_uris": json.loads(row["redirect_uris"]),
            "grant_types": json.loads(row["grant_types"]),
            "response_types": json.loads(row["response_types"]),
            "token_endpoint_auth_method": row["token_endpoint_auth_method"],
            "scope": row["scope"],
            "client_name": row["client_name"],
            "application_type": row["application_type"],
            "client_id_issued_at": row["client_id_issued_at"],
            "client_secret_expires_at": row["client_secret_expires_at"],
        }
    )


class StudioOAuthProvider(
    OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]
):
    """SQLite-backed provider covering DCR, token issuance, refresh, revoke.

    Client secrets are persisted plaintext in ``oauth_clients.client_secret``:
    the SDK's ClientAuthenticator compares the caller-supplied secret against
    the stored value using ``hmac.compare_digest`` on plaintext (see
    ``mcp/server/auth/middleware/client_auth.py:113``); hashing would require
    a separate verification path. Devspace's SQLite store does the same;
    webcodex hashes because it writes its own verifier. Tokens (access,
    refresh, authorization code) are still hashed — those are per-session
    ephemera, not machine credentials, so plaintext-at-rest is not equivalent.

    Note the missing ``authorize()`` semantics: the wiring in
    ``studio.web.oauth_routes`` never invokes the SDK's AuthorizationHandler,
    so this method is a protocol placeholder. If some future route decides to
    call it, we fail loud instead of doing a partial dance.
    """

    def __init__(self, database: Database, settings: OAuthSettings) -> None:
        self.database = database
        self.settings = settings

    # ------------------------------------------------------------------
    # DCR: client lifecycle
    # ------------------------------------------------------------------

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        with self.database.connect() as connection:
            row = connection.execute(
                """
                SELECT client_id, client_secret, redirect_uris, grant_types,
                       response_types, token_endpoint_auth_method, scope,
                       client_name, application_type, client_id_issued_at,
                       client_secret_expires_at
                FROM oauth_clients
                WHERE client_id = ?
                """,
                (client_id,),
            ).fetchone()
        if row is None:
            return None
        return _row_to_client(row)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        redirect_uris = [str(uri) for uri in (client_info.redirect_uris or [])]
        if not redirect_uris:
            raise RegistrationError(
                error="invalid_redirect_uri",
                error_description="at least one redirect_uri is required",
            )
        for uri in redirect_uris:
            if not redirect_host_allowed(uri, self.settings.allowed_redirect_hosts):
                raise RegistrationError(
                    error="invalid_redirect_uri",
                    error_description=(
                        f"redirect_uri host is not in the deployment allowlist: {uri}"
                    ),
                )

        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO oauth_clients(
                    client_id, client_secret, redirect_uris,
                    grant_types, response_types, scope,
                    token_endpoint_auth_method, client_name,
                    application_type, client_id_issued_at,
                    client_secret_expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    client_info.client_id,
                    client_info.client_secret,
                    json.dumps(redirect_uris),
                    json.dumps(list(client_info.grant_types)),
                    json.dumps(list(client_info.response_types)),
                    client_info.scope,
                    client_info.token_endpoint_auth_method
                    or "client_secret_post",
                    client_info.client_name,
                    client_info.application_type,
                    int(client_info.client_id_issued_at or time.time()),
                    client_info.client_secret_expires_at,
                ),
            )

    # ------------------------------------------------------------------
    # Authorize (protocol placeholder — never routed)
    # ------------------------------------------------------------------

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:  # pragma: no cover - not routed
        raise NotImplementedError(
            "authorize() is not wired: studio.web.oauth_routes registers a "
            "custom /authorize handler that owns the login flow."
        )

    # ------------------------------------------------------------------
    # Authorization code lifecycle
    # ------------------------------------------------------------------

    def issue_authorization_code(
        self,
        *,
        client_id: str,
        redirect_uri: str,
        redirect_uri_provided_explicitly: bool,
        code_challenge: str,
        scopes: list[str],
        resource: str | None,
    ) -> str:
        """Mint a plaintext auth code, persist its hash, return the plaintext.

        The plaintext is what /authorize hands the client in the 302 redirect;
        the DB only sees the hash. TTL comes from OAuthSettings so tests can
        speed it up if needed.
        """
        code = _mint(AUTHORIZATION_CODE_PREFIX)
        expires_at = int(time.time()) + self.settings.code_ttl_seconds
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO oauth_authorization_codes(
                    code_hash, client_id, redirect_uri,
                    redirect_uri_provided_explicitly, code_challenge,
                    scopes, resource, subject, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    hash_token(code),
                    client_id,
                    redirect_uri,
                    1 if redirect_uri_provided_explicitly else 0,
                    code_challenge,
                    json.dumps(scopes),
                    resource,
                    SUBJECT,
                    expires_at,
                ),
            )
        return code

    async def load_authorization_code(
        self,
        client: OAuthClientInformationFull,
        authorization_code: str,
    ) -> AuthorizationCode | None:
        with self.database.connect() as connection:
            row = connection.execute(
                """
                SELECT client_id, redirect_uri, redirect_uri_provided_explicitly,
                       code_challenge, scopes, resource, subject, expires_at,
                       consumed_at
                FROM oauth_authorization_codes
                WHERE code_hash = ?
                """,
                (hash_token(authorization_code),),
            ).fetchone()
        if row is None:
            return None
        # A code that has already been consumed must look identical to a
        # never-existed code, so replays are rejected at the same layer as
        # forgeries. SDK's TokenHandler treats a None here as invalid_grant.
        if row["consumed_at"] is not None:
            return None
        return AuthorizationCode(
            code=authorization_code,
            scopes=json.loads(row["scopes"]),
            expires_at=float(row["expires_at"]),
            client_id=row["client_id"],
            code_challenge=row["code_challenge"],
            redirect_uri=AnyUrl(row["redirect_uri"]),
            redirect_uri_provided_explicitly=bool(
                row["redirect_uri_provided_explicitly"]
            ),
            resource=row["resource"],
            subject=row["subject"],
        )

    async def exchange_authorization_code(
        self,
        client: OAuthClientInformationFull,
        authorization_code: AuthorizationCode,
    ) -> OAuthToken:
        """Consume the code + issue access/refresh in a single transaction.

        Spec §6 / webcodex precedent: the ledger row and the business rows
        must commit together. Consumption uses a conditional UPDATE so a
        concurrent second /token call sees 0 rows affected and gets
        invalid_grant, matching the spec's single-use guarantee.
        """
        now = int(time.time())
        access_plain = _mint(ACCESS_TOKEN_PREFIX)
        refresh_plain = _mint(REFRESH_TOKEN_PREFIX)
        access_expires_at = now + self.settings.access_token_ttl_seconds
        refresh_expires_at = now + self.settings.refresh_token_ttl_seconds
        code_hash = hash_token(authorization_code.code)

        with self.database.transaction() as connection:
            # Atomic single-use: WHERE consumed_at IS NULL prevents a second
            # concurrent exchange from succeeding. Rowcount tells the story.
            cursor = connection.execute(
                """
                UPDATE oauth_authorization_codes
                SET consumed_at = ?
                WHERE code_hash = ? AND consumed_at IS NULL
                """,
                (now, code_hash),
            )
            if cursor.rowcount == 0:
                # Someone else got here first (or we're racing our own load).
                # Either way the code no longer refers to a live grant.
                raise TokenError(
                    error="invalid_grant",
                    error_description="authorization code has already been used",
                )
            connection.execute(
                """
                INSERT INTO oauth_access_tokens(
                    token_hash, client_id, scopes, resource, subject,
                    expires_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    hash_token(access_plain),
                    authorization_code.client_id,
                    json.dumps(authorization_code.scopes),
                    authorization_code.resource,
                    authorization_code.subject,
                    access_expires_at,
                ),
            )
            connection.execute(
                """
                INSERT INTO oauth_refresh_tokens(
                    token_hash, client_id, scopes, subject, expires_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    hash_token(refresh_plain),
                    authorization_code.client_id,
                    json.dumps(authorization_code.scopes),
                    authorization_code.subject,
                    refresh_expires_at,
                ),
            )

        return OAuthToken(
            access_token=access_plain,
            token_type="Bearer",
            expires_in=self.settings.access_token_ttl_seconds,
            scope=" ".join(authorization_code.scopes) or None,
            refresh_token=refresh_plain,
        )

    # ------------------------------------------------------------------
    # Refresh lifecycle
    # ------------------------------------------------------------------

    async def load_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: str,
    ) -> RefreshToken | None:
        with self.database.connect() as connection:
            row = connection.execute(
                """
                SELECT token_hash, client_id, scopes, subject, expires_at,
                       revoked_at
                FROM oauth_refresh_tokens
                WHERE token_hash = ?
                """,
                (hash_token(refresh_token),),
            ).fetchone()
        if row is None or row["revoked_at"] is not None:
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=row["client_id"],
            scopes=json.loads(row["scopes"]),
            expires_at=int(row["expires_at"]) if row["expires_at"] else None,
            subject=row["subject"],
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        """Rotate: revoke old refresh + issue new pair in one transaction.

        Refresh rotation invariants (spec §5.1 / notes §1.4):
        - Old refresh is marked revoked (not deleted — keeps the audit chain).
        - New refresh's rotated_from_hash points at the old one.
        - New access token is issued; the old access token stays valid until
          its own expiry (SDK's rotation guidance is silent on this, but
          revoking the corresponding access would break in-flight requests).
        """
        now = int(time.time())
        old_hash = hash_token(refresh_token.token)
        new_access = _mint(ACCESS_TOKEN_PREFIX)
        new_refresh = _mint(REFRESH_TOKEN_PREFIX)
        access_expires_at = now + self.settings.access_token_ttl_seconds
        refresh_expires_at = now + self.settings.refresh_token_ttl_seconds
        scope_text = " ".join(scopes) or None

        with self.database.transaction() as connection:
            cursor = connection.execute(
                """
                UPDATE oauth_refresh_tokens
                SET revoked_at = ?
                WHERE token_hash = ? AND revoked_at IS NULL
                """,
                (now, old_hash),
            )
            if cursor.rowcount == 0:
                raise TokenError(
                    error="invalid_grant",
                    error_description="refresh token has already been used or revoked",
                )
            connection.execute(
                """
                INSERT INTO oauth_access_tokens(
                    token_hash, client_id, scopes, resource, subject,
                    expires_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    hash_token(new_access),
                    refresh_token.client_id,
                    json.dumps(scopes),
                    None,
                    refresh_token.subject,
                    access_expires_at,
                ),
            )
            connection.execute(
                """
                INSERT INTO oauth_refresh_tokens(
                    token_hash, client_id, scopes, subject, expires_at,
                    rotated_from_hash
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    hash_token(new_refresh),
                    refresh_token.client_id,
                    json.dumps(scopes),
                    refresh_token.subject,
                    refresh_expires_at,
                    old_hash,
                ),
            )

        return OAuthToken(
            access_token=new_access,
            token_type="Bearer",
            expires_in=self.settings.access_token_ttl_seconds,
            scope=scope_text,
            refresh_token=new_refresh,
        )

    # ------------------------------------------------------------------
    # Access token verification (used by /mcp bearer middleware)
    # ------------------------------------------------------------------

    async def load_access_token(self, token: str) -> AccessToken | None:
        with self.database.connect() as connection:
            row = connection.execute(
                """
                SELECT client_id, scopes, resource, subject, expires_at,
                       revoked_at
                FROM oauth_access_tokens
                WHERE token_hash = ?
                """,
                (hash_token(token),),
            ).fetchone()
        if row is None or row["revoked_at"] is not None:
            return None
        expires_at = int(row["expires_at"])
        if expires_at and expires_at < int(time.time()):
            return None
        return AccessToken(
            token=token,
            client_id=row["client_id"],
            scopes=json.loads(row["scopes"]),
            expires_at=expires_at,
            resource=row["resource"],
            subject=row["subject"],
        )

    # ------------------------------------------------------------------
    # Revoke (RFC 7009, idempotent, hides existence)
    # ------------------------------------------------------------------

    async def revoke_token(
        self,
        token: AccessToken | RefreshToken,
    ) -> None:
        """Idempotent revoke — RFC 7009 requires a 200 even for unknown tokens.

        The SDK's RevocationHandler always returns 200; the token existence
        check happened up-stack. Here we simply mark the row revoked (or leave
        it, if it's already revoked / gone — no-op is a valid outcome).
        """
        now = int(time.time())
        token_hash = hash_token(token.token)
        table = (
            "oauth_access_tokens"
            if isinstance(token, AccessToken)
            else "oauth_refresh_tokens"
        )
        with self.database.transaction() as connection:
            # COALESCE keeps the earliest revoke_at when a token is revoked
            # twice. Not strictly required for correctness, but it means the
            # audit row stays truthful about when the revoke actually landed.
            connection.execute(
                f"""
                UPDATE {table}
                SET revoked_at = COALESCE(revoked_at, ?)
                WHERE token_hash = ?
                """,
                (now, token_hash),
            )
