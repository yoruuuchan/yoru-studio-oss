from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


DEFAULT_TIMEZONE = "Asia/Shanghai"


class ConfigError(ValueError):
    """Raised when user-controlled configuration is invalid."""


@dataclass(frozen=True)
class PathSettings:
    root: Path
    data_dir: Path
    uploads_dir: Path
    backups_dir: Path
    logs_dir: Path
    # Where the host's backup jobs drop their status files (capacity.json,
    # written by scripts/backup-capacity-linux.sh into /var/lib/studio-backup).
    # In production docker-compose bind-mounts that directory read-only and
    # points STUDIO_BACKUP_STATE_DIR at it; unset (the local-dev norm) simply
    # means the backup-status endpoint reports "unknown". Never created by
    # ensure_runtime_directories — it belongs to the host, not the app.
    backup_state_dir: Path | None = None

    @property
    def database_path(self) -> Path:
        return self.data_dir / "studio.sqlite3"

    # Attachment storage layout (Assessment 5.2): finalized originals,
    # generated thumbnails, a 30-day recycle bin for soft-deleted files and
    # a scratch dir for in-flight uploads (atomic rename into originals).
    @property
    def uploads_originals_dir(self) -> Path:
        return self.uploads_dir / "originals"

    @property
    def uploads_thumbs_dir(self) -> Path:
        return self.uploads_dir / "thumbs"

    @property
    def uploads_recycle_dir(self) -> Path:
        return self.uploads_dir / "recycle"

    @property
    def uploads_tmp_dir(self) -> Path:
        return self.uploads_dir / "tmp"


@dataclass(frozen=True)
class UploadSettings:
    # Assessment 5.2 hard limits: 25MB per file, 2GB per mother-project
    # subtree (mother + its sub-projects combined), 40M pixels per image
    # (decompression-bomb guard). All overridable via STUDIO_UPLOAD_* env.
    max_file_bytes: int = 25 * 1024 * 1024
    quota_bytes: int = 2 * 1024 * 1024 * 1024
    max_image_pixels: int = 40_000_000


@dataclass(frozen=True)
class OAuthSettings:
    """Configuration for the MCP OAuth channel (spec v0.7 §5.1 M4).

    Absence of an OAuthSettings on SecuritySettings means the whole OAuth
    subsystem is off: no AS routes, no protected-resource metadata, no OAuth
    token path in the /mcp middleware. Same "unconfigured = not mounted"
    contract as the static Bearer channel.
    """

    # Public issuer URL — this is what goes into the well-known metadata and
    # what OAuth clients (ChatGPT) will use to build the authorization/token
    # URLs. In production that is the public hostname behind Cloudflare
    # Tunnel; in tests it is the loopback URL of the ephemeral uvicorn.
    issuer_url: str
    access_token_ttl_seconds: int
    refresh_token_ttl_seconds: int
    code_ttl_seconds: int
    # Hostnames a DCR-registered client may put in its redirect_uris. Loopback
    # hosts (localhost / 127.0.0.1 / [::1]) are always allowed; this list is
    # for public hosts. Default follows devspace's chatgpt.com precedent.
    allowed_redirect_hosts: tuple[str, ...]


@dataclass(frozen=True)
class SecuritySettings:
    mode: str
    allowed_hosts: tuple[str, ...]
    trusted_proxy_ips: tuple[str, ...]
    session_cookie_name: str
    csrf_cookie_name: str
    session_ttl_hours: int
    login_max_attempts: int
    login_window_minutes: int
    session_secret: str | None
    password_hash: str | None
    # sha256 hex digest of Radar's delivery token (Assessment Q8), never the
    # token itself: a leaked .env then yields nothing replayable against
    # POST /api/inbox. Optional — unset simply means Radar is not wired up,
    # and the app still starts.
    radar_token_hash: str | None = None
    # sha256 hex digest of the MCP channel's static bearer token (spec v0.7
    # §5.1). Same storage rules as radar_token_hash, but an independent
    # credential domain: the two rotate separately. Unset means the /mcp
    # endpoint is never mounted — absence of config is absence of the
    # feature, not a half-open door.
    mcp_token_hash: str | None = None
    # OAuth channel (spec v0.7 §5.1 M4). None = OAuth off. When set alongside
    # mcp_token_hash the two auth paths coexist behind the /mcp route,
    # dispatched by token prefix.
    mcp_oauth: OAuthSettings | None = None


@dataclass(frozen=True)
class ServerSettings:
    bind_host: str
    bind_port: int


@dataclass(frozen=True)
class AppSettings:
    timezone: str
    paths: PathSettings
    security: SecuritySettings
    server: ServerSettings
    config_path: Path | None
    uploads: UploadSettings = field(default_factory=UploadSettings)


def _resolve_path(root: Path, value: str) -> Path:
    path = Path(value)
    return path.resolve() if path.is_absolute() else (root / path).resolve()


def _positive_int(value: Any, name: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise ConfigError(f"{name} must be greater than zero")
    return parsed


def _env_list(env_name: str, fallback: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    raw = os.environ.get(env_name, ",".join(fallback))
    return tuple(value.strip() for value in raw.split(",") if value.strip())


# Devspace's chatgpt.com precedent (see notes-oauth-reference.md §1.4): loopback
# hosts are always allowed and are NOT in this default — the allowlist is for
# public hosts only. ChatGPT connector needs chatgpt.com; nothing else in v1.
_DEFAULT_OAUTH_REDIRECT_HOSTS: tuple[str, ...] = ("chatgpt.com",)
# One hour access / thirty day refresh / five minute code — the pair
# webcodex ships and devspace's env defaults land near. Small enough that a
# leaked token dies quickly; large enough that ChatGPT's connector loop does
# not thrash refresh.
_DEFAULT_OAUTH_ACCESS_TTL = 3600
_DEFAULT_OAUTH_REFRESH_TTL = 30 * 24 * 3600
_DEFAULT_OAUTH_CODE_TTL = 5 * 60


def _load_oauth_settings() -> "OAuthSettings | None":
    """Read STUDIO_MCP_OAUTH_* env vars into an OAuthSettings, or return None.

    Presence of `STUDIO_MCP_OAUTH_ISSUER_URL` is the mount switch: with it, the
    OAuth AS+RS wakes up; without it, no OAuth routes ever get registered.
    Same "unconfigured = not mounted" contract as `STUDIO_MCP_TOKEN_HASH`.
    """
    issuer = os.environ.get("STUDIO_MCP_OAUTH_ISSUER_URL", "").strip()
    if not issuer:
        return None
    # AnyHttpUrl in the SDK's OAuthMetadata refuses trailing components, so
    # normalising here catches typos at boot rather than at first /authorize.
    if issuer.endswith("/"):
        issuer = issuer.rstrip("/")
    if not (issuer.startswith("http://") or issuer.startswith("https://")):
        raise ConfigError(
            "STUDIO_MCP_OAUTH_ISSUER_URL must include the scheme (http:// or https://)"
        )
    access_ttl = _positive_int(
        os.environ.get(
            "STUDIO_MCP_OAUTH_ACCESS_TOKEN_TTL_SECONDS", _DEFAULT_OAUTH_ACCESS_TTL
        ),
        "STUDIO_MCP_OAUTH_ACCESS_TOKEN_TTL_SECONDS",
    )
    refresh_ttl = _positive_int(
        os.environ.get(
            "STUDIO_MCP_OAUTH_REFRESH_TOKEN_TTL_SECONDS", _DEFAULT_OAUTH_REFRESH_TTL
        ),
        "STUDIO_MCP_OAUTH_REFRESH_TOKEN_TTL_SECONDS",
    )
    code_ttl = _positive_int(
        os.environ.get("STUDIO_MCP_OAUTH_CODE_TTL_SECONDS", _DEFAULT_OAUTH_CODE_TTL),
        "STUDIO_MCP_OAUTH_CODE_TTL_SECONDS",
    )
    allowed_hosts = _env_list(
        "STUDIO_MCP_OAUTH_ALLOWED_REDIRECT_HOSTS",
        _DEFAULT_OAUTH_REDIRECT_HOSTS,
    )
    return OAuthSettings(
        issuer_url=issuer,
        access_token_ttl_seconds=access_ttl,
        refresh_token_ttl_seconds=refresh_ttl,
        code_ttl_seconds=code_ttl,
        allowed_redirect_hosts=allowed_hosts,
    )


def load_settings(
    config_path: str | Path | None = None,
    *,
    root: str | Path | None = None,
) -> AppSettings:
    project_root = Path(root or Path.cwd()).resolve()

    env_config = os.environ.get("STUDIO_CONFIG")
    selected: Path | None = None
    if config_path is not None:
        selected = Path(config_path)
    elif env_config:
        selected = Path(env_config)

    data: dict[str, Any] = {}
    resolved_config: Path | None = None
    if selected is not None:
        if not selected.is_absolute():
            selected = project_root / selected
        selected = selected.resolve()
        try:
            with selected.open("rb") as handle:
                data = tomllib.load(handle)
        except FileNotFoundError as exc:
            raise ConfigError(
                f"Configuration file not found: {selected}"
            ) from exc
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"Invalid TOML in {selected}: {exc}") from exc
        resolved_config = selected

    paths_table = data.get("paths", {}) if isinstance(data.get("paths"), dict) else {}
    security_table = (
        data.get("security", {}) if isinstance(data.get("security"), dict) else {}
    )
    server_table = (
        data.get("server", {}) if isinstance(data.get("server"), dict) else {}
    )
    app_table = data.get("app", {}) if isinstance(data.get("app"), dict) else {}

    data_dir = _resolve_path(
        project_root,
        os.environ.get("STUDIO_DATA_DIR", str(paths_table.get("data_dir", "data"))),
    )
    # Default uploads under the data dir (Assessment 5.2): the production
    # docker volume already persists it and deploy rsync excludes data/, so
    # local files never ride along on a deploy. Explicit env/TOML still wins
    # (docker-compose sets STUDIO_UPLOADS_DIR to its own volume).
    uploads_value = os.environ.get("STUDIO_UPLOADS_DIR") or paths_table.get(
        "uploads_dir"
    )
    uploads_dir = (
        _resolve_path(project_root, str(uploads_value))
        if uploads_value
        else data_dir / "uploads"
    )
    # Same env-over-TOML precedence as uploads_dir, but with no default: a
    # missing value means "no host backup state here", not a guessed path.
    backup_state_value = os.environ.get(
        "STUDIO_BACKUP_STATE_DIR"
    ) or paths_table.get("backup_state_dir")
    path_settings = PathSettings(
        root=project_root,
        data_dir=data_dir,
        uploads_dir=uploads_dir,
        backups_dir=_resolve_path(
            project_root,
            os.environ.get(
                "STUDIO_BACKUPS_DIR", str(paths_table.get("backups_dir", "backups"))
            ),
        ),
        logs_dir=_resolve_path(
            project_root,
            os.environ.get(
                "STUDIO_LOGS_DIR", str(paths_table.get("logs_dir", "logs"))
            ),
        ),
        backup_state_dir=(
            _resolve_path(project_root, str(backup_state_value))
            if backup_state_value
            else None
        ),
    )

    security_settings = SecuritySettings(
        mode=os.environ.get(
            "STUDIO_MODE", str(security_table.get("mode", "local"))
        ).casefold(),
        allowed_hosts=_env_list(
            "STUDIO_ALLOWED_HOSTS", security_table.get("allowed_hosts", [])
        ),
        trusted_proxy_ips=_env_list(
            "STUDIO_TRUSTED_PROXY_IPS",
            security_table.get("trusted_proxy_ips", []),
        ),
        session_cookie_name=str(
            security_table.get("session_cookie_name", "studio_session")
        ),
        csrf_cookie_name=str(
            security_table.get("csrf_cookie_name", "studio_csrf")
        ),
        session_ttl_hours=_positive_int(
            security_table.get("session_ttl_hours", 24),
            "security.session_ttl_hours",
        ),
        login_max_attempts=_positive_int(
            security_table.get("login_max_attempts", 5),
            "security.login_max_attempts",
        ),
        login_window_minutes=_positive_int(
            security_table.get("login_window_minutes", 15),
            "security.login_window_minutes",
        ),
        # Secrets are env-only, never persisted in the TOML config that
        # a repo/deployment bundle may hold.
        session_secret=os.environ.get("STUDIO_SESSION_SECRET"),
        password_hash=os.environ.get("STUDIO_AUTH_PASSWORD_HASH"),
        # Lower-cased on the way in: hashlib prints lower-case hex while
        # PowerShell's Get-FileHash prints upper-case, and a case mismatch
        # here would silently 401 every delivery.
        radar_token_hash=(
            os.environ.get("STUDIO_RADAR_TOKEN_HASH", "").strip().casefold()
            or None
        ),
        mcp_token_hash=(
            os.environ.get("STUDIO_MCP_TOKEN_HASH", "").strip().casefold()
            or None
        ),
        mcp_oauth=_load_oauth_settings(),
    )

    server_settings = ServerSettings(
        bind_host=os.environ.get(
            "STUDIO_BIND_HOST", str(server_table.get("bind_host", "127.0.0.1"))
        ),
        bind_port=int(
            os.environ.get(
                "STUDIO_BIND_PORT", str(server_table.get("bind_port", 8000))
            )
        ),
    )

    uploads_table = (
        data.get("uploads", {}) if isinstance(data.get("uploads"), dict) else {}
    )
    defaults = UploadSettings()
    upload_settings = UploadSettings(
        max_file_bytes=_positive_int(
            os.environ.get(
                "STUDIO_UPLOAD_MAX_FILE_BYTES",
                uploads_table.get("max_file_bytes", defaults.max_file_bytes),
            ),
            "uploads.max_file_bytes",
        ),
        quota_bytes=_positive_int(
            os.environ.get(
                "STUDIO_UPLOAD_QUOTA_BYTES",
                uploads_table.get("quota_bytes", defaults.quota_bytes),
            ),
            "uploads.quota_bytes",
        ),
        max_image_pixels=_positive_int(
            os.environ.get(
                "STUDIO_UPLOAD_MAX_IMAGE_PIXELS",
                uploads_table.get(
                    "max_image_pixels", defaults.max_image_pixels
                ),
            ),
            "uploads.max_image_pixels",
        ),
    )

    settings = AppSettings(
        timezone=str(app_table.get("timezone", DEFAULT_TIMEZONE)),
        paths=path_settings,
        security=security_settings,
        server=server_settings,
        config_path=resolved_config,
        uploads=upload_settings,
    )

    if settings.security.mode not in {"local", "remote"}:
        raise ConfigError("security.mode must be local or remote")
    if settings.security.mode == "local" and settings.server.bind_host not in {
        "127.0.0.1",
        "::1",
        "localhost",
    }:
        raise ConfigError(
            "local mode refuses non-loopback bind_host; set STUDIO_MODE=remote explicitly"
        )
    if settings.security.mode == "remote":
        if (
            not settings.security.session_secret
            or len(settings.security.session_secret) < 32
        ):
            raise ConfigError(
                "remote mode requires STUDIO_SESSION_SECRET with at least 32 characters"
            )
        if not settings.security.password_hash:
            raise ConfigError(
                "remote mode requires STUDIO_AUTH_PASSWORD_HASH"
            )
        if (
            not settings.security.allowed_hosts
            or "*" in settings.security.allowed_hosts
        ):
            raise ConfigError(
                "remote mode requires explicit security.allowed_hosts without wildcard"
            )
    if settings.security.mcp_oauth is not None and not settings.security.password_hash:
        # Spec §5.1 M4: the authorize page verifies the site login password
        # (via SecurityManager.authenticate_password). Without a configured
        # password hash the login step could never succeed, so booting the
        # OAuth AS in that state would only mint 401 responses. Fail loud at
        # config-load rather than silently at first /authorize POST.
        raise ConfigError(
            "STUDIO_MCP_OAUTH_ISSUER_URL requires STUDIO_AUTH_PASSWORD_HASH to be set"
        )
    return settings


def ensure_runtime_directories(settings: AppSettings) -> None:
    for path in (
        settings.paths.data_dir,
        settings.paths.uploads_dir,
        settings.paths.uploads_originals_dir,
        settings.paths.uploads_thumbs_dir,
        settings.paths.uploads_recycle_dir,
        settings.paths.uploads_tmp_dir,
        settings.paths.backups_dir,
        settings.paths.logs_dir,
    ):
        path.mkdir(parents=True, exist_ok=True)
