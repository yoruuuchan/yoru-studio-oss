from __future__ import annotations

import posixpath
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.routing import Route

from studio import __version__
from studio.auth import SecurityManager
from studio.config import AppSettings, ensure_runtime_directories
from studio.db import Database
from studio.web.attachment_routes import router as attachment_router
from studio.web.body_limit import (
    MULTIPART_OVERHEAD_BYTES,
    RequestBodyLimitMiddleware,
)
from studio.web.execution_record_routes import (
    router as execution_record_router,
)
from studio.web.export_routes import router as export_router
from studio.web.inbox_routes import router as inbox_router
from studio.oauth import StudioOAuthProvider
from studio.web.mcp_channel import build_mcp_channel
from studio.web.oauth_routes import MCP_RESOURCE_PATH, build_oauth_routes
from studio.web.platform_version_routes import router as platform_version_router
from studio.web.project_routes import router as project_router
from studio.web.review_record_routes import router as review_record_router
from studio.web.schedule_routes import router as schedule_router
from studio.web.storyboard_routes import router as storyboard_router
from studio.web.system_routes import router as system_router


LOGIN_CSRF_COOKIE = "studio_login_csrf"
LOGIN_CSRF_PATH = "/api/auth"
# Module-level so tests can monkeypatch the SPA away regardless of whether
# a built bundle exists in the source tree.
SPA_ROOT = Path(__file__).resolve().parent / "static" / "app"
PLACEHOLDER_HTML = (
    "<!doctype html>"
    "<meta charset=\"utf-8\">"
    "<title>Yoru Studio</title>"
    "<h1>Yoru Studio</h1>"
    "<p>backend running, frontend not built</p>"
)
# The only URL prefix allowed to escape `no-store`: the Vite build output,
# where every filename carries a content hash, so a URL never changes meaning.
IMMUTABLE_ASSET_PREFIX = "/assets/"
IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"


class LoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=200)
    csrf: str = Field(min_length=1, max_length=256)


def _is_immutable_asset(path: str) -> bool:
    """True only for URLs the `/assets` StaticFiles mount really serves.

    Routing matches the percent-decoded but *not* dot-normalized path, so the
    raw prefix decides which handler runs and has to be checked as-is:
    `/foo/..%2fassets/x.js` normalizes into `/assets/` yet is answered by the
    SPA fallback with index.html, which must never be cached. Checking the
    normalized path as well rejects the mirror case, `/assets/..%2fapi/...`,
    which borrows the prefix and then climbs back out of it.
    """
    return path.startswith(IMMUTABLE_ASSET_PREFIX) and posixpath.normpath(
        path
    ).startswith(IMMUTABLE_ASSET_PREFIX)


def create_app(settings: AppSettings) -> FastAPI:
    ensure_runtime_directories(settings)
    database = Database(settings.paths.database_path)
    # Startup requires a successful migration; propagating the exception aborts
    # boot so a broken schema never serves traffic.
    database.migrate()

    security = SecurityManager(settings.security, database)

    # MCP channel (spec v0.7 §5.1): either the static bearer hash or the OAuth
    # channel is enough to wake it up; without both nothing MCP-related exists
    # — no route, no lifespan — so a deployment that sets neither is byte-for-
    # byte today's. When both are configured the two auth paths coexist behind
    # /mcp, dispatched by the middleware's token-prefix check.
    lifespan = None
    mcp_asgi_app = None
    oauth_routes: list = []
    mcp_enabled = bool(
        settings.security.mcp_token_hash or settings.security.mcp_oauth
    )
    if mcp_enabled:
        oauth_provider: StudioOAuthProvider | None = None
        resource_metadata_url: str | None = None
        if settings.security.mcp_oauth is not None:
            oauth_provider = StudioOAuthProvider(
                database, settings.security.mcp_oauth
            )
            oauth_routes = build_oauth_routes(
                oauth_provider, security, settings.security.mcp_oauth
            )
            # The 401 challenge on /mcp advertises this URL so clients can
            # discover the AS from a fresh failure. Same host as the issuer,
            # per RFC 9728 §3.1 shape.
            issuer = settings.security.mcp_oauth.issuer_url.rstrip("/")
            resource_metadata_url = (
                f"{issuer}/.well-known/oauth-protected-resource{MCP_RESOURCE_PATH}"
            )
        mcp_server, mcp_asgi_app = build_mcp_channel(
            database,
            security,
            oauth_provider=oauth_provider,
            resource_metadata_url=resource_metadata_url,
        )

        @asynccontextmanager
        async def lifespan(_app: FastAPI):
            # Starlette does not forward lifespan into mounted apps, so the
            # host app must drive the MCP session manager itself; without
            # this the first /mcp request fails with "Task group is not
            # initialized".
            async with mcp_server.session_manager.run():
                yield

    app = FastAPI(
        title="Yoru Studio",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.database = database
    app.state.security = security

    allowed_hosts = list(settings.security.allowed_hosts)
    if not security.enabled:
        allowed_hosts = list(
            dict.fromkeys(
                [
                    *allowed_hosts,
                    "127.0.0.1",
                    "localhost",
                    "testserver",
                ]
            )
        )
    if not allowed_hosts:
        allowed_hosts = ["127.0.0.1", "localhost", "testserver"]
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=allowed_hosts,
    )
    app.add_middleware(
        RequestBodyLimitMiddleware,
        multipart_limit=(
            settings.uploads.max_file_bytes + MULTIPART_OVERHEAD_BYTES
        ),
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        # Read the path before routing runs: a matched Mount rewrites
        # `scope["root_path"]`, which some Starlette versions fold into
        # `request.url`.
        request_path = request.url.path
        response = await call_next(request)
        # SPA-friendly minimal CSP: no external CDNs, inline styles allowed
        # because Vite dev builds ship them; scripts must be self-hosted.
        # Routes that need a tighter or wider CSP (currently only /authorize,
        # which must allow a cross-origin form-action for the DCR-registered
        # redirect_uri host) set their own header before the middleware runs;
        # we defer to that value instead of clobbering it, so the CSP policy
        # lives next to the code that needs it and one file's edit does not
        # need a matching edit here.
        if "content-security-policy" not in {
            key.lower() for key in response.headers.keys()
        }:
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; img-src 'self' data:; "
                "style-src 'self' 'unsafe-inline'; script-src 'self'; "
                "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
            )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = (
            "camera=(), microphone=(), geolocation=(), payment=()"
        )
        if security.enabled:
            response.headers["Strict-Transport-Security"] = (
                "max-age=31536000; includeSubDomains"
            )
            # Whitelist, never a blacklist: the app sits behind a login and
            # serves Yoru's private project data, so everything defaults to
            # no-store. Only the fingerprinted build output is public and
            # identical for every visitor, and `public` is what lets the
            # Cloudflare edge stop round-tripping to Tokyo for 4.3 MB.
            # Same "route can override" shape as the CSP branch above: a route
            # that pre-sets Cache-Control (attachment file/thumb serve routes,
            # which need `private, max-age=…` for browser revalidation) wins,
            # so cache policy lives next to the code that has the requirement
            # and a new opt-in route does not need a matching edit here.
            if _is_immutable_asset(request_path):
                response.headers["Cache-Control"] = IMMUTABLE_CACHE_CONTROL
            elif "cache-control" not in {
                key.lower() for key in response.headers.keys()
            }:
                response.headers["Cache-Control"] = "no-store"
        return response

    def require_session(request: Request) -> dict | None:
        # local mode intentionally bypasses auth for solo-developer convenience;
        # remote mode always requires a valid session + matching CSRF cookie.
        if not security.enabled:
            return None
        session = security.get_session(request)
        if session is None:
            raise HTTPException(
                status_code=401,
                detail={"authenticated": False},
            )
        request.state.session = session
        return session

    @app.get("/health")
    def health():
        return {"status": "ok", "version": __version__}

    @app.get("/robots.txt", include_in_schema=False)
    def robots_txt() -> PlainTextResponse:
        return PlainTextResponse(
            "User-agent: *\nDisallow: /\n",
            media_type="text/plain",
        )

    @app.get("/api/auth/login-csrf")
    def login_csrf():
        token, signed = security.issue_login_csrf()
        response = JSONResponse({"csrf": token})
        response.set_cookie(
            LOGIN_CSRF_COOKIE,
            signed,
            max_age=600,
            httponly=True,
            secure=security.enabled,
            samesite="strict",
            path=LOGIN_CSRF_PATH,
        )
        return response

    @app.post("/api/auth/login")
    def login(request: Request, payload: LoginRequest):
        if not security.validate_login_csrf(
            payload.csrf, request.cookies.get(LOGIN_CSRF_COOKIE)
        ):
            raise HTTPException(
                status_code=403, detail="Login CSRF invalid"
            )
        attempt_id = security.claim_login_attempt(request)
        if attempt_id is None:
            raise HTTPException(
                status_code=429, detail="Too many login attempts"
            )
        authenticated = security.authenticate_password(payload.password)
        security.complete_login_attempt(
            request, attempt_id, success=authenticated
        )
        if not authenticated:
            raise HTTPException(
                status_code=401, detail="Invalid password"
            )
        grant = security.create_session(request)
        response = JSONResponse(
            {
                "ok": True,
                "csrf_token": grant.csrf_token,
                "expires_at": grant.expires_at,
            }
        )
        # Host-only cookies (no `domain` argument) so the browser scopes them
        # to the exact host and never leaks to sibling subdomains.
        cookie_options = {
            "max_age": settings.security.session_ttl_hours * 3600,
            "secure": security.enabled,
            "httponly": True,
            "samesite": "lax",
            "path": "/",
        }
        response.set_cookie(
            settings.security.session_cookie_name,
            grant.session_token,
            **cookie_options,
        )
        response.set_cookie(
            settings.security.csrf_cookie_name,
            grant.csrf_token,
            **cookie_options,
        )
        response.delete_cookie(LOGIN_CSRF_COOKIE, path=LOGIN_CSRF_PATH)
        return response

    @app.get("/api/auth/me")
    def me(request: Request):
        if not security.enabled:
            return {
                "authenticated": True,
                "username": "yoru",
                "csrf_token": "",
                "mode": "local",
            }
        session = security.get_session(request)
        if session is None:
            return JSONResponse(
                {"authenticated": False}, status_code=401
            )
        return {
            "authenticated": True,
            "username": session["username"],
            "csrf_token": session["csrf_token"],
            "mode": "remote",
        }

    @app.post("/api/auth/logout")
    def logout(
        request: Request,
        session: dict | None = Depends(require_session),
    ):
        if security.enabled:
            # require_session already attached; enforce CSRF header presence.
            security.require_csrf(request, "")
        security.revoke_session(request)
        response = JSONResponse({"ok": True})
        response.delete_cookie(
            settings.security.session_cookie_name, path="/"
        )
        response.delete_cookie(
            settings.security.csrf_cookie_name, path="/"
        )
        return response

    app.include_router(inbox_router)
    app.include_router(project_router)
    app.include_router(schedule_router)
    app.include_router(platform_version_router)
    app.include_router(execution_record_router)
    app.include_router(review_record_router)
    app.include_router(storyboard_router)
    # All attachment files are served through these authenticated routes;
    # the uploads dir is never mounted as public StaticFiles (5.2).
    app.include_router(attachment_router)
    app.include_router(export_router)
    app.include_router(system_router)

    if mcp_asgi_app is not None:
        # An exact Route, not a Mount: Mount("/mcp") compiles to
        # "^/mcp/(?P<path>.*)$" and never matches the bare /mcp that MCP
        # clients actually call. A Route with an ASGI endpoint is also how
        # the SDK registers this app internally. Must come before the SPA
        # catch-all below — same registration-order rule as /favicon.svg:
        # Starlette serves the first match, and /{spa_path:path} would
        # otherwise answer /mcp with index.html.
        app.router.routes.append(Route("/mcp", endpoint=mcp_asgi_app))
    # OAuth AS routes (spec §5.1 M4): registered before the SPA fallback for
    # the same reason /mcp is — /{spa_path:path} would answer well-known /
    # authorize / token / register / revoke with index.html otherwise. When
    # oauth_routes is empty this loop is a no-op and the router is unchanged.
    for route in oauth_routes:
        app.router.routes.append(route)

    spa_root = SPA_ROOT
    spa_index = spa_root / "index.html"
    assets_dir = spa_root / "assets"
    spa_favicon = spa_root / "favicon.svg"

    if spa_index.is_file():
        if assets_dir.is_dir():
            app.mount(
                "/assets",
                StaticFiles(directory=assets_dir),
                name="spa_assets",
            )

        @app.get("/", response_class=HTMLResponse, include_in_schema=False)
        def spa_root_route() -> HTMLResponse:
            return HTMLResponse(spa_index.read_text(encoding="utf-8"))

        if spa_favicon.is_file():
            # index.html declares `<link rel="icon" href="/favicon.svg">`, but
            # the build puts favicon.svg in the bundle *root*, and only
            # `/assets` is mounted. Without this route the catch-all below
            # answers the browser's icon request with index.html, so the tab
            # icon never renders. Registration order is what makes this work:
            # Starlette serves the first route that matches, so a fixed path
            # declared before `/{spa_path:path}` beats the catch-all.
            @app.get(
                "/favicon.svg",
                response_class=FileResponse,
                include_in_schema=False,
            )
            def spa_favicon_route() -> FileResponse:
                # Fixed filename resolved at startup: no part of this path
                # comes from the request, so there is nothing to traverse.
                return FileResponse(
                    spa_favicon, media_type="image/svg+xml"
                )

        @app.get(
            "/{spa_path:path}",
            response_class=HTMLResponse,
            include_in_schema=False,
        )
        def spa_fallback(spa_path: str) -> HTMLResponse:
            if (
                spa_path.startswith("api/")
                or spa_path == "health"
                or spa_path == "favicon.ico"
                or spa_path.startswith("assets/")
            ):
                raise HTTPException(status_code=404, detail="Not Found")
            return HTMLResponse(spa_index.read_text(encoding="utf-8"))
    else:

        @app.get("/", response_class=HTMLResponse, include_in_schema=False)
        def placeholder() -> HTMLResponse:
            return HTMLResponse(PLACEHOLDER_HTML)

    return app
