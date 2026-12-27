"""OAuth AS route wiring for the MCP channel (spec v0.7 §5.1 M4).

Builds the Starlette Route list that studio.web.app registers on the FastAPI
app **before** the SPA fallback. Uses the SDK's handlers for everything except
``/authorize``, which we own — the SDK's AuthorizationHandler expects
``provider.authorize()`` to return a URL for a 302 redirect (fine for a proxy
to an external IdP), but our single-user model needs to render an HTML
password form and validate the password against ``SecurityManager``. Doing
that inside a route we control keeps the SDK's protocol pieces intact while
letting the login step read the same scrypt password hash the site login uses.
"""

from __future__ import annotations

import html
from urllib.parse import urlencode

from pydantic import AnyHttpUrl, AnyUrl
from starlette.datastructures import FormData, QueryParams
from starlette.requests import Request
from starlette.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from starlette.routing import Route

from mcp.server.auth.routes import (
    AUTHORIZATION_PATH,
    create_auth_routes,
    create_protected_resource_routes,
)
from mcp.server.auth.settings import (
    ClientRegistrationOptions,
    RevocationOptions,
)
from mcp.shared.auth import InvalidRedirectUriError, InvalidScopeError

from studio.auth import (
    MCP_OAUTH_LOGIN_FAILED_EVENT,
    SecurityManager,
)
from studio.config import OAuthSettings
from studio.oauth import StudioOAuthProvider


# Path clients / metadata reach the MCP endpoint at. The SDK's
# create_protected_resource_routes derives the well-known route path from the
# resource URL's path, so this constant needs to match the path we mount the
# MCP transport at (studio.web.app registers it as Route("/mcp", ...)).
MCP_RESOURCE_PATH = "/mcp"
OAUTH_CSRF_COOKIE = "studio_oauth_csrf"


def _build_authorize_csp(allowed_redirect_hosts: tuple[str, ...]) -> str:
    """Return the /authorize response CSP with the OAuth redirect hosts merged.

    Keeps the rest of the policy verbatim identical to the global default in
    studio.web.app.security_headers so the only observable delta between the
    two is the ``form-action`` allowlist. Loopback (localhost / 127.0.0.1 /
    [::1]) is always allowed by the provider's redirect_host_allowed check,
    so we mirror that here — otherwise a local test client with a loopback
    redirect_uri would fail form submission under the same CSP.
    """
    hosts = [f"https://{host}" for host in allowed_redirect_hosts]
    # Loopback with both http and https so a local ChatGPT-like connector
    # test can complete the redirect regardless of how it registered.
    for loopback in ("localhost", "127.0.0.1", "[::1]"):
        hosts.append(f"http://{loopback}")
        hosts.append(f"https://{loopback}")
    form_action = " ".join(["'self'", *hosts])
    return (
        "default-src 'self'; img-src 'self' data:; "
        "style-src 'self' 'unsafe-inline'; script-src 'self'; "
        f"base-uri 'none'; form-action {form_action}; frame-ancestors 'none'"
    )


class _AuthorizeHandler:
    """Custom /authorize route: render form on GET, mint code on POST.

    Written as a class so the provider / security / settings refs stay bound.
    Both request methods land on ``handle`` and dispatch internally — the SDK
    registers a single Route with methods=["GET","POST"] and expects one
    handler, so we mirror that.

    Every response this handler emits carries a bespoke
    ``Content-Security-Policy`` whose ``form-action`` allowlist adds
    ``https://<host>`` for each configured OAuth redirect host (chatgpt.com
    by default). The global CSP middleware (studio.web.app) sets
    ``form-action 'self'``, and Chromium enforces the form-owner's CSP
    across the redirect chain that a form POST triggers — the 302 to
    ``chatgpt.com/connector/oauth/…`` after the user submits the password
    is blocked without this widening. Sourcing the hostlist from settings
    (rather than hard-coding chatgpt.com) means the CSP tracks whatever
    ``STUDIO_MCP_OAUTH_ALLOWED_REDIRECT_HOSTS`` says without a code edit.
    """

    def __init__(
        self,
        provider: StudioOAuthProvider,
        security: SecurityManager,
        settings: OAuthSettings,
    ) -> None:
        self.provider = provider
        self.security = security
        self.settings = settings
        self._csp = _build_authorize_csp(settings.allowed_redirect_hosts)

    async def handle(self, request: Request) -> Response:
        if request.method == "GET":
            response = await self._handle_get(request)
        else:
            response = await self._handle_post(request)
        # Set uniformly on every code path so the middleware (which now
        # defers to a pre-set CSP) does not overwrite ours. Belt-and-braces:
        # a future 4xx branch that forgets to set it would inherit the
        # global default with the tight form-action 'self', which is safe
        # even if slightly annoying — a redirect that browser blocks is a
        # much better failure than a redirect the browser silently follows.
        response.headers["Content-Security-Policy"] = self._csp
        return response

    async def _handle_get(self, request: Request) -> Response:
        params = request.query_params
        validated = await self._validate_params(params)
        if isinstance(validated, Response):
            return validated
        return self._render_with_csrf(validated, error=None)

    def _render_with_csrf(
        self, validated: _ValidatedAuthorize, *, error: str | None
    ) -> HTMLResponse:
        csrf_token, csrf_signed = self.security.issue_login_csrf()
        response = _render_form(
            validated, error=error, csrf_token=csrf_token
        )
        response.set_cookie(
            OAUTH_CSRF_COOKIE,
            csrf_signed,
            max_age=600,
            httponly=True,
            secure=self.security.enabled,
            samesite="lax",
            path=AUTHORIZATION_PATH,
        )
        return response

    async def _handle_post(self, request: Request) -> Response:
        form = await request.form()
        csrf_token = form.get("csrf")
        if not isinstance(
            csrf_token, str
        ) or not self.security.validate_login_csrf(
            csrf_token, request.cookies.get(OAUTH_CSRF_COOKIE)
        ):
            return _render_error_page(
                status_code=403,
                title="安全校验失败",
                message="授权请求已过期或 CSRF 校验无效，请返回并重新发起授权。",
            )
        validated = await self._validate_params(form)
        if isinstance(validated, Response):
            return validated
        attempt_id = self.security.claim_login_attempt(request)
        if attempt_id is None:
            return _render_error_page(
                status_code=429,
                title="尝试次数过多",
                message="登录尝试次数过多，请稍后再试。",
            )
        password = form.get("password")
        if not isinstance(password, str) or not password:
            self.security.complete_login_attempt(
                request, attempt_id, success=False
            )
            self.security.record_mcp_oauth_failure(
                request, MCP_OAUTH_LOGIN_FAILED_EVENT, "missing_password"
            )
            return self._render_with_csrf(validated, error="密码不能为空。")
        authenticated = self.security.authenticate_password(password)
        self.security.complete_login_attempt(
            request, attempt_id, success=authenticated
        )
        if not authenticated:
            self.security.record_mcp_oauth_failure(
                request, MCP_OAUTH_LOGIN_FAILED_EVENT, "password_mismatch"
            )
            # Same HTML the browser saw; devspace precedent — errors always
            # come back on the same form so the user just retypes.
            return self._render_with_csrf(validated, error="密码错误，请重试。")

        code = self.provider.issue_authorization_code(
            client_id=validated.client_id,
            redirect_uri=str(validated.redirect_uri),
            redirect_uri_provided_explicitly=validated.redirect_uri_provided_explicitly,
            code_challenge=validated.code_challenge,
            scopes=validated.scopes,
            resource=validated.resource,
        )
        redirect_query = {"code": code}
        if validated.state:
            redirect_query["state"] = validated.state
        redirect_target = _append_query(
            str(validated.redirect_uri), redirect_query
        )
        response = RedirectResponse(
            url=redirect_target,
            status_code=302,
            headers={"Cache-Control": "no-store"},
        )
        response.delete_cookie(OAUTH_CSRF_COOKIE, path=AUTHORIZATION_PATH)
        return response

    async def _validate_params(
        self, params: QueryParams | FormData
    ) -> "_ValidatedAuthorize | JSONResponse":
        """Do the SDK-equivalent request validation ourselves.

        Errors are returned as JSON 400 — since we're rendering our own form
        anyway, the SDK's "redirect back with error" behaviour would only
        matter after we've minted a valid grant, which we haven't.
        """
        response_type = params.get("response_type")
        if response_type != "code":
            return _error_response(
                400, "unsupported_response_type", "response_type must be 'code'"
            )
        client_id = params.get("client_id")
        if not isinstance(client_id, str) or not client_id:
            return _error_response(400, "invalid_request", "missing client_id")
        client = await self.provider.get_client(client_id)
        if client is None:
            return _error_response(400, "invalid_request", "unknown client_id")

        redirect_uri_raw = params.get("redirect_uri")
        redirect_uri_provided_explicitly = isinstance(redirect_uri_raw, str) and bool(
            redirect_uri_raw
        )
        try:
            # client.redirect_uris is list[AnyUrl] in the SDK, so use the same
            # type here — AnyHttpUrl would reject loopback custom schemes some
            # clients register (matching SDK's AuthorizationHandler behaviour).
            redirect_uri = client.validate_redirect_uri(
                AnyUrl(redirect_uri_raw)
                if isinstance(redirect_uri_raw, str) and redirect_uri_raw
                else None
            )
        except InvalidRedirectUriError as exc:
            return _error_response(400, "invalid_request", exc.message)

        code_challenge = params.get("code_challenge")
        if not isinstance(code_challenge, str) or not code_challenge:
            return _error_response(400, "invalid_request", "missing code_challenge")
        code_challenge_method = params.get("code_challenge_method", "S256")
        if code_challenge_method != "S256":
            return _error_response(
                400,
                "invalid_request",
                "code_challenge_method must be S256",
            )

        scope_raw = params.get("scope")
        try:
            scopes = client.validate_scope(scope_raw if isinstance(scope_raw, str) else None)
        except InvalidScopeError as exc:
            return _error_response(400, "invalid_scope", exc.message)

        state = params.get("state")
        if state is not None and not isinstance(state, str):  # pragma: no cover - typing paranoia
            state = None
        resource = params.get("resource")
        if resource is not None and not isinstance(resource, str):  # pragma: no cover
            resource = None

        client_name = client.client_name or client.client_id
        return _ValidatedAuthorize(
            client_id=client.client_id,
            client_name=client_name,
            redirect_uri=str(redirect_uri),
            redirect_uri_provided_explicitly=redirect_uri_provided_explicitly,
            code_challenge=code_challenge,
            scopes=scopes or [],
            scope_raw=scope_raw if isinstance(scope_raw, str) else None,
            state=state,
            resource=resource,
        )


class _ValidatedAuthorize:
    """Bag of validated /authorize params, ready for form-rendering / code-minting."""

    __slots__ = (
        "client_id",
        "client_name",
        "redirect_uri",
        "redirect_uri_provided_explicitly",
        "code_challenge",
        "scopes",
        "scope_raw",
        "state",
        "resource",
    )

    def __init__(
        self,
        *,
        client_id: str,
        client_name: str,
        redirect_uri: str,
        redirect_uri_provided_explicitly: bool,
        code_challenge: str,
        scopes: list[str],
        scope_raw: str | None,
        state: str | None,
        resource: str | None,
    ) -> None:
        self.client_id = client_id
        self.client_name = client_name
        self.redirect_uri = redirect_uri
        self.redirect_uri_provided_explicitly = redirect_uri_provided_explicitly
        self.code_challenge = code_challenge
        self.scopes = scopes
        self.scope_raw = scope_raw
        self.state = state
        self.resource = resource


def _error_response(
    status_code: int, error: str, description: str
) -> JSONResponse:
    return JSONResponse(
        {"error": error, "error_description": description},
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


def _append_query(url: str, extra: dict[str, str]) -> str:
    """Append query parameters to an existing URL, preserving what's there."""
    joiner = "&" if "?" in url else "?"
    return f"{url}{joiner}{urlencode(extra)}"


_FORM_TEMPLATE = """\
<!doctype html>
<html lang="zh">
<head>
  <meta charset="utf-8">
  <meta name="robots" content="noindex, nofollow">
  <title>Studio · 授权 MCP 客户端</title>
  <style>
    body {{ font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
           background: #0f172a; color: #e2e8f0; margin: 0; padding: 0; }}
    .card {{ max-width: 440px; margin: 80px auto; padding: 32px;
             background: #1e293b; border-radius: 10px;
             box-shadow: 0 10px 30px rgba(0,0,0,0.35); }}
    h1 {{ margin: 0 0 12px; font-size: 20px; }}
    p.meta {{ color: #94a3b8; margin: 6px 0; word-break: break-all; }}
    label {{ display: block; margin-top: 18px; font-size: 14px; }}
    input[type=password] {{ width: 100%; padding: 10px 12px; margin-top: 6px;
                           box-sizing: border-box; border: 1px solid #334155;
                           background: #0f172a; color: #e2e8f0; border-radius: 6px; }}
    button {{ width: 100%; padding: 12px; margin-top: 20px;
             background: #6366f1; color: white; border: 0; border-radius: 6px;
             font-size: 15px; cursor: pointer; }}
    button:hover {{ background: #4f46e5; }}
    .error {{ background: #7f1d1d; color: #fecaca; padding: 10px 12px;
             border-radius: 6px; margin-top: 16px; font-size: 14px; }}
    code {{ background: #0f172a; padding: 2px 5px; border-radius: 3px; }}
  </style>
</head>
<body>
  <div class="card">
    <h1>Studio · 授权 MCP 客户端</h1>
    <p class="meta"><strong>{client_name}</strong> 想连接你的 Studio MCP。</p>
    <p class="meta">回调地址：<code>{redirect_uri}</code></p>
    {scope_line}
    {error_block}
    <form method="post" action="/authorize" autocomplete="off">
      {hidden_fields}
      <label>Studio 登录密码
        <input type="password" name="password" autofocus autocomplete="current-password">
      </label>
      <button type="submit">授权</button>
    </form>
    <p class="meta" style="margin-top:18px;font-size:12px">只有你自己发起的连接才应该在这里授权。</p>
  </div>
</body>
</html>
"""


_ERROR_PAGE_TEMPLATE = """\
<!doctype html>
<html lang="zh">
<head>
  <meta charset="utf-8">
  <meta name="robots" content="noindex, nofollow">
  <title>Studio · {title}</title>
  <style>
    body {{ font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
           background: #0f172a; color: #e2e8f0; margin: 0; padding: 0; }}
    .card {{ max-width: 440px; margin: 80px auto; padding: 32px;
             background: #1e293b; border-radius: 10px;
             box-shadow: 0 10px 30px rgba(0,0,0,0.35); }}
    h1 {{ margin: 0 0 12px; font-size: 20px; }}
    .error {{ background: #7f1d1d; color: #fecaca; padding: 10px 12px;
             border-radius: 6px; margin-top: 16px; font-size: 14px; }}
  </style>
</head>
<body>
  <div class="card">
    <h1>Studio · {title}</h1>
    <div class="error">{message}</div>
  </div>
</body>
</html>
"""


def _render_error_page(
    *, status_code: int, title: str, message: str
) -> HTMLResponse:
    body = _ERROR_PAGE_TEMPLATE.format(
        title=html.escape(title),
        message=html.escape(message),
    )
    return HTMLResponse(
        body,
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


def _render_form(
    v: _ValidatedAuthorize, *, error: str | None, csrf_token: str
) -> HTMLResponse:
    hidden_fields = "\n      ".join(
        _hidden_field(name, value)
        for name, value in (
            ("response_type", "code"),
            ("client_id", v.client_id),
            ("redirect_uri", v.redirect_uri if v.redirect_uri_provided_explicitly else None),
            ("code_challenge", v.code_challenge),
            ("code_challenge_method", "S256"),
            ("state", v.state),
            ("scope", v.scope_raw),
            ("resource", v.resource),
            ("csrf", csrf_token),
        )
        if value is not None
    )
    scope_line = (
        f'<p class="meta">申请权限：<code>{html.escape(v.scope_raw)}</code></p>'
        if v.scope_raw
        else ""
    )
    error_block = (
        f'<div class="error">{html.escape(error)}</div>' if error else ""
    )
    body = _FORM_TEMPLATE.format(
        client_name=html.escape(v.client_name),
        redirect_uri=html.escape(v.redirect_uri),
        scope_line=scope_line,
        error_block=error_block,
        hidden_fields=hidden_fields,
    )
    # A wrong password on a POST is a 401 semantically (401 Unauthorized: the
    # request lacked valid authentication). Success 200 GET keeps browsers
    # happy; a fresh GET is always 200.
    status = 401 if error else 200
    return HTMLResponse(
        body,
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


def _hidden_field(name: str, value: str) -> str:
    return (
        f'<input type="hidden" name="{html.escape(name)}" '
        f'value="{html.escape(value)}">'
    )


def build_oauth_routes(
    provider: StudioOAuthProvider,
    security: SecurityManager,
    settings: OAuthSettings,
) -> list[Route]:
    """Return the full OAuth Route list for FastAPI to register.

    Uses SDK's create_auth_routes for metadata / token / register / revoke,
    then replaces the /authorize route with our custom handler. Also appends
    the protected-resource metadata (RFC 9728) route for /mcp.
    """
    issuer_url = AnyHttpUrl(settings.issuer_url)
    resource_url = AnyHttpUrl(settings.issuer_url.rstrip("/") + MCP_RESOURCE_PATH)

    sdk_routes = create_auth_routes(
        provider=provider,
        issuer_url=issuer_url,
        # DCR is on by default (spec §5.1 M4: ChatGPT depends on it for one-
        # step connector wiring). No scope allowlist — DCR clients register
        # with whatever scope they need, matching devspace's permissive stance.
        client_registration_options=ClientRegistrationOptions(enabled=True),
        revocation_options=RevocationOptions(enabled=True),
    )
    # Swap out the SDK's /authorize for ours (see module docstring).
    custom_authorize = Route(
        AUTHORIZATION_PATH,
        endpoint=_AuthorizeHandler(provider, security, settings).handle,
        methods=["GET", "POST"],
    )
    routes: list[Route] = [
        custom_authorize if route.path == AUTHORIZATION_PATH else route
        for route in sdk_routes
    ]
    # Protected-resource metadata for /mcp. The SDK's build_resource_metadata_url
    # will place this at /.well-known/oauth-protected-resource/mcp; register it
    # here so it lands ahead of the SPA fallback.
    routes.extend(
        create_protected_resource_routes(
            resource_url=resource_url,
            authorization_servers=[issuer_url],
            resource_name="Yoru Studio",
        )
    )
    return routes
