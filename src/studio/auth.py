from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException, Request

from studio.config import SecuritySettings
from studio.timefmt import iso_z
from studio.db import Database


SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1

# One message for every Radar auth failure — wrong token, malformed header,
# or no STUDIO_RADAR_TOKEN_HASH configured at all. A distinct "not enabled"
# reply would tell an unauthenticated caller how this box is deployed.
RADAR_AUTH_DETAIL = "invalid radar credentials"
# Same single-message rule for the MCP channel (spec v0.7 §5.1): a missing
# and a wrong bearer token are indistinguishable from outside.
MCP_AUTH_DETAIL = "invalid mcp credentials"
# Event types written to security_events for the OAuth channel (spec §5.1 M4).
# Segregated from mcp_auth_failed so a stats query can tell the two channels
# apart when both are enabled.
MCP_OAUTH_AUTH_FAILED_EVENT = "mcp_oauth_auth_failed"
MCP_OAUTH_LOGIN_FAILED_EVENT = "mcp_oauth_login_failed"
# Shared by both bearer channels: repeat failures from one client collapse
# into one security_events row per window.
AUTH_FAILURE_EVENT_WINDOW = timedelta(minutes=5)


def bearer_token(request: Request) -> str | None:
    """Return the token from `Authorization: Bearer <token>`, else None.

    Presence of the header is what selects the Radar channel; whether the
    token is any good is decided separately by require_radar_token. A str
    return — even an empty one — means "the caller asked for the Radar
    channel", so callers must test `is not None`, not truthiness.
    """
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.casefold() != "bearer":
        return None
    return value.strip()


def hash_password(password: str) -> str:
    if len(password) < 12:
        raise ValueError("Remote password must contain at least 12 characters")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=32,
    )
    return "$".join(
        (
            "scrypt",
            str(SCRYPT_N),
            str(SCRYPT_R),
            str(SCRYPT_P),
            base64.urlsafe_b64encode(salt).decode("ascii").rstrip("="),
            base64.urlsafe_b64encode(digest).decode("ascii").rstrip("="),
        )
    )


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, n, r, p, salt_value, expected_value = encoded.split("$")
        if algorithm != "scrypt":
            return False
        digest = hashlib.scrypt(
            password.encode("utf-8"),
            salt=_b64decode(salt_value),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(_b64decode(expected_value)),
        )
        return hmac.compare_digest(digest, _b64decode(expected_value))
    except (ValueError, TypeError):
        return False


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime) -> str:
    return iso_z(value)


@dataclass(frozen=True, slots=True)
class SessionGrant:
    session_token: str
    csrf_token: str
    expires_at: str


class SecurityManager:
    def __init__(
        self,
        settings: SecuritySettings,
        database: Database,
    ) -> None:
        self.settings = settings
        self.database = database
        configured = settings.session_secret
        self._secret = (
            configured.encode("utf-8")
            if configured
            else secrets.token_bytes(32)
        )

    @property
    def enabled(self) -> bool:
        return self.settings.mode == "remote"

    def _sign(self, value: str) -> str:
        signature = hmac.new(
            self._secret, value.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return f"{value}.{signature}"

    def _verify_signed(self, signed: str) -> str | None:
        try:
            value, signature = signed.rsplit(".", 1)
        except ValueError:
            return None
        expected = hmac.new(
            self._secret, value.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return value if hmac.compare_digest(signature, expected) else None

    def issue_login_csrf(self) -> tuple[str, str]:
        token = secrets.token_urlsafe(32)
        return token, self._sign(token)

    def validate_login_csrf(
        self, form_token: str, cookie_value: str | None
    ) -> bool:
        if not form_token or not cookie_value:
            return False
        cookie_token = self._verify_signed(cookie_value)
        return bool(
            cookie_token
            and hmac.compare_digest(form_token, cookie_token)
        )

    def client_address(self, request: Request) -> str:
        direct = request.client.host if request.client else "unknown"
        try:
            direct_ip = str(ipaddress.ip_address(direct))
        except ValueError:
            direct_ip = direct
        if direct_ip not in self.settings.trusted_proxy_ips:
            return direct_ip
        forwarded = (
            request.headers.get("cf-connecting-ip")
            or request.headers.get("x-forwarded-for", "").split(",", 1)[0]
        ).strip()
        try:
            return str(ipaddress.ip_address(forwarded))
        except ValueError:
            return direct_ip

    def client_hash(self, request: Request) -> str:
        return _hash(self.client_address(request))

    def claim_login_attempt(self, request: Request) -> int | None:
        """Atomically reserve one password-verification slot for this client.

        An uncompleted reservation counts as a failure. That keeps a burst of
        concurrent requests from all observing the same old count and then
        running memory-hard scrypt work beyond the configured limit. Requests
        that arrive after the limit do not write another row.
        """
        now = _utc_now()
        attempted_at = _iso(now)
        cutoff = _iso(
            now - timedelta(minutes=self.settings.login_window_minutes)
        )
        client_hash = self.client_hash(request)
        with self.database.transaction() as connection:
            failures = int(
                connection.execute(
                    """
                    SELECT COUNT(*)
                    FROM login_attempts
                    WHERE client_ip_hash = ?
                      AND attempted_at >= ?
                      AND success = 0
                    """,
                    (client_hash, cutoff),
                ).fetchone()[0]
            )
            if failures >= self.settings.login_max_attempts:
                return None
            cursor = connection.execute(
                """
                INSERT INTO login_attempts(
                    client_ip_hash, attempted_at, success
                ) VALUES (?, ?, ?)
                """,
                (client_hash, attempted_at, 0),
            )
            return int(cursor.lastrowid)

    def complete_login_attempt(
        self,
        request: Request,
        attempt_id: int,
        *,
        success: bool,
    ) -> None:
        now = _iso(_utc_now())
        client_hash = self.client_hash(request)
        with self.database.transaction() as connection:
            connection.execute(
                """
                UPDATE login_attempts SET success = ?
                WHERE id = ? AND client_ip_hash = ?
                """,
                (int(success), attempt_id, client_hash),
            )
            connection.execute(
                """
                INSERT INTO security_events(
                    event_type, client_ip_hash, details_json, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    "login_success" if success else "login_failed",
                    client_hash,
                    "{}",
                    now,
                ),
            )

    def authenticate_password(self, password: str) -> bool:
        encoded = self.settings.password_hash or ""
        return verify_password(password, encoded)

    def _record_auth_failure(
        self, request: Request, event_type: str, reason: str
    ) -> None:
        # Only why it failed — no token material, not even a prefix. No
        # login_attempts row either: rate limiting a 256-bit random token
        # buys nothing against brute force and adds a mechanism that could
        # lock genuine deliveries out.
        now = _utc_now()
        client_hash = self.client_hash(request)
        details = json.dumps({"reason": reason}, sort_keys=True)
        cutoff = _iso(now - AUTH_FAILURE_EVENT_WINDOW)
        with self.database.transaction() as connection:
            recent = connection.execute(
                """
                SELECT 1
                FROM security_events
                WHERE event_type = ?
                  AND client_ip_hash = ?
                  AND details_json = ?
                  AND created_at >= ?
                LIMIT 1
                """,
                (event_type, client_hash, details, cutoff),
            ).fetchone()
            if recent is None:
                connection.execute(
                    """
                    INSERT INTO security_events(
                        event_type, client_ip_hash, details_json, created_at
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (event_type, client_hash, details, _iso(now)),
                )

    def require_radar_token(self, request: Request, token: str) -> None:
        expected = self.settings.radar_token_hash
        if not expected:
            self._record_auth_failure(
                request, "radar_auth_failed", "not_configured"
            )
            raise HTTPException(status_code=401, detail=RADAR_AUTH_DETAIL)
        # compare_digest, not ==: a short-circuiting compare would leak the
        # stored digest one byte at a time through response timing. Both
        # sides are encoded so a mistyped non-ASCII env value cannot turn
        # into a TypeError (and a 500) here.
        if not hmac.compare_digest(
            _hash(token).encode("utf-8"), expected.encode("utf-8")
        ):
            self._record_auth_failure(
                request, "radar_auth_failed", "token_mismatch"
            )
            raise HTTPException(status_code=401, detail=RADAR_AUTH_DETAIL)

    def record_mcp_oauth_failure(
        self, request: Request, event_type: str, reason: str
    ) -> None:
        """Public wrapper so the OAuth middleware/handler can log failures.

        Same 5-minute dedup rule as the other bearer channels; reason strings
        are picked at call site (``invalid_token`` / ``expired_token`` /
        ``password_mismatch`` etc.).
        """
        self._record_auth_failure(request, event_type, reason)

    def verify_mcp_token(self, request: Request, token: str | None) -> bool:
        """True only for a valid MCP-channel bearer token (spec v0.7 §5.1).

        Returns a verdict instead of raising: the caller is a plain ASGI
        middleware in front of the mounted MCP app, which writes its own
        401 rather than routing through FastAPI's exception rendering.
        """
        if token is None:
            self._record_auth_failure(
                request, "mcp_auth_failed", "missing_bearer"
            )
            return False
        # create_app only mounts /mcp when the hash is configured, so
        # `or ""` never masks a missing credential — it just keeps the
        # comparison total for the type checker.
        expected = self.settings.mcp_token_hash or ""
        if not hmac.compare_digest(
            _hash(token).encode("utf-8"), expected.encode("utf-8")
        ):
            self._record_auth_failure(
                request, "mcp_auth_failed", "token_mismatch"
            )
            return False
        return True

    def create_session(
        self, request: Request, *, username: str = "yoru"
    ) -> SessionGrant:
        session_token = secrets.token_urlsafe(48)
        csrf_token = secrets.token_urlsafe(32)
        now = _utc_now()
        expires = now + timedelta(hours=self.settings.session_ttl_hours)
        user_agent = request.headers.get("user-agent", "")[:500]
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO auth_sessions(
                    token_hash, username, csrf_hash, created_at, expires_at,
                    last_seen_at, revoked_at, client_ip_hash, user_agent_hash
                ) VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                (
                    _hash(session_token),
                    username,
                    _hash(csrf_token),
                    _iso(now),
                    _iso(expires),
                    _iso(now),
                    self.client_hash(request),
                    _hash(user_agent),
                ),
            )
        return SessionGrant(
            session_token=session_token,
            csrf_token=csrf_token,
            expires_at=_iso(expires),
        )

    def get_session(
        self, request: Request
    ) -> dict[str, Any] | None:
        token = request.cookies.get(self.settings.session_cookie_name)
        if not token:
            return None
        now = _iso(_utc_now())
        token_hash = _hash(token)
        with self.database.transaction() as connection:
            row = connection.execute(
                """
                SELECT *
                FROM auth_sessions
                WHERE token_hash = ?
                  AND revoked_at IS NULL
                  AND expires_at > ?
                """,
                (token_hash, now),
            ).fetchone()
            if row is None:
                return None
            csrf_token = request.cookies.get(
                self.settings.csrf_cookie_name
            )
            if not csrf_token or not hmac.compare_digest(
                _hash(csrf_token), row["csrf_hash"]
            ):
                return None
            connection.execute(
                """
                UPDATE auth_sessions
                SET last_seen_at = ?
                WHERE token_hash = ?
                """,
                (now, token_hash),
            )
        session = dict(row)
        session["csrf_token"] = csrf_token
        return session

    def require_csrf(
        self,
        request: Request,
        form_token: str,
    ) -> None:
        if not self.enabled:
            return
        session = getattr(request.state, "session", None)
        cookie_token = request.cookies.get(
            self.settings.csrf_cookie_name
        )
        header_token = request.headers.get("x-csrf-token")
        candidate = header_token or form_token
        if (
            not session
            or not cookie_token
            or not candidate
            or not hmac.compare_digest(cookie_token, candidate)
            or not hmac.compare_digest(
                _hash(candidate), session["csrf_hash"]
            )
        ):
            raise HTTPException(status_code=403, detail="CSRF validation failed")

    def revoke_session(self, request: Request) -> None:
        token = request.cookies.get(self.settings.session_cookie_name)
        if not token:
            return
        with self.database.transaction() as connection:
            connection.execute(
                """
                UPDATE auth_sessions
                SET revoked_at = ?
                WHERE token_hash = ? AND revoked_at IS NULL
                """,
                (_iso(_utc_now()), _hash(token)),
            )

    def cleanup_expired(self) -> int:
        now = _iso(_utc_now())
        with self.database.transaction() as connection:
            cursor = connection.execute(
                """
                DELETE FROM auth_sessions
                WHERE expires_at <= ? OR revoked_at IS NOT NULL
                """,
                (now,),
            )
        return int(cursor.rowcount)
