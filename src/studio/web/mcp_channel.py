from __future__ import annotations

import json
import time
import uuid
from typing import Any

from mcp.server import MCPServer
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.mcpserver.context import Context
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from starlette.authentication import AuthCredentials
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from studio import execution_records, inbox, projects, review_records, schedule, storyboard
from studio.auth import (
    MCP_AUTH_DETAIL,
    MCP_OAUTH_AUTH_FAILED_EVENT,
    SecurityManager,
    bearer_token,
)
from studio.db import Database
from studio.mcp_idempotency import IdempotencyConflict, run_idempotent
from studio.oauth import ACCESS_TOKEN_PREFIX, StudioOAuthProvider


# Spec v0.7 §7, verbatim: the behavioural ground rules every connected agent
# must see on whichever protocol path it negotiates. The SDK carries
# instructions in both the modern server/discover result and the legacy
# initialize result, so setting them once here covers both.
SERVER_INSTRUCTIONS = (
    "只有当 Yoru 明确要求把当前讨论结果记录进执行台时，才调用写工具。"
    "不要因为讨论中产生了想法就自行保存。"
    "写入现有项目/子项目前，先调用读工具确认目标实体存在且是她指的那一个。"
)

# "all" is a tool-level escape hatch, not a business lifecycle: the business
# function treats None as "no filter", and MCP tool schemas cannot express
# that nuance as cheaply as one extra enum member.
_LIFECYCLE_CHOICES = (*projects.MOTHER_LIFECYCLES, "all")

_LIST_PROJECTS_DESCRIPTION = (
    "列出执行台的母项目清单（每项含名称、分类、生命周期、下一步与子项目数量摘要），"
    "并附带全部生命周期的项目总数统计。什么时候用：Yoru 问到项目现状或进展时；"
    "或在把讨论结果写入某个项目之前，先用它确认目标项目存在且是她指的那一个。"
    f"默认只返回推进中（lifecycle='active'）的项目；lifecycle 可取 "
    f"{'/'.join(_LIFECYCLE_CHOICES)}，传 'all' 返回全部生命周期的项目。"
    "counts 字段始终给出不受筛选影响的全量统计。"
)

_GET_PROJECT_DESCRIPTION = (
    "读取单个母项目的完整详情（含其下所有子项目的摘要列表）。"
    "什么时候用：Yoru 提到某个具体母项目、或写入前需要看清它下面的子项目结构时。"
    "参数 project_id 是母项目 id（可从 list_projects 拿到）。"
    "找不到会返回错误；没有副作用。"
)

_GET_SUB_PROJECT_DESCRIPTION = (
    "读取一个子项目的详情：包括基本字段、清单、平台适配、分镜、执行记录、复盘。"
    "什么时候用：写分镜或执行记录前，用它确认目标子项目存在且是她指的那一个，"
    "并回看当前分镜顺序 / 已有执行记录以便追加新内容不冲突。"
    "分镜和执行记录都会按 limit 截断（默认 50），totals 字段给出全量条数，"
    "truncated 字段告诉你是否被截断——被截断时后续读取可提高 limit。"
    "没有副作用。"
)

_GET_SCHEDULE_DESCRIPTION = (
    "读取近期日程（默认未来 14 天窗口内的 planned 事件 + 全部逾期 + 模糊时段的近端事件），"
    "days 只接受 14 或 30。什么时候用：Yoru 问「最近有什么安排 / 是否有逾期」，"
    "或她想让你帮忙规划分镜/拍摄时先了解她已有的安排以避免撞车。"
    "本工具不会写入日程——v0.7 明确排除 agent 写日程（时间副作用太重）。"
    "overdue 列表按发生日期升序返回；如果 overdue 超过 overdue_limit（默认 50），"
    "会保留最早的 overdue_limit 条并在 truncated.overdue 里报告全量条数。"
    "没有副作用。"
)

_GET_INBOX_DESCRIPTION = (
    "读取收件箱条目（默认 pending，最近若干条 + 全量 counts）。"
    "什么时候用：Yoru 问收件箱现状；或投递 capture_inspiration 前先看看有没有"
    "已经在里面的相似条目，避免重复投递。"
    "status 可取 pending / discarded；limit 默认 50。"
    "truncated 字段告诉你是否被截断。没有副作用。"
)

# ---------------------------------------------------------------------------
# Write-tool descriptions (spec §7 requires: 什么时候用 / 什么时候不要用 /
# 副作用 / append-only / 不修改已有内容)
# ---------------------------------------------------------------------------

_IDEMPOTENCY_KEY_NOTE = (
    "idempotency_key 是必填的 opaque 值（UUID/随机唯一），"
    "每个新逻辑写操作生成一个新 key；断线、超时、结果未知时的重试要复用原 key。"
    "不要从标题或内容拼接 key（同 key + 不同 payload 会明确报冲突）。"
    "建议加 'mcp:' 前缀以与其他通道区分。"
)

_CAPTURE_INSPIRATION_DESCRIPTION = (
    "把 Yoru 明确要求记录的灵感/选题追加到执行台的收件箱（source=manual、状态 pending）。"
    "什么时候用：她明确说「把这个记进执行台/收件箱」；不要因为聊出想法就自行保存。"
    "副作用：新增一条收件箱待处理条目并写 activity_log。追加型：不会修改已有条目，"
    "不会激活/转化任何项目——是否走进项目由 Yoru 在收件箱里裁决。"
    + _IDEMPOTENCY_KEY_NOTE
    + "重投同 key 同 payload 返回首次结果（created=false）；同 key 不同 payload 报冲突。"
)

_APPEND_STORYBOARD_SHOTS_DESCRIPTION = (
    "给一个视频子项目原子批量追加分镜镜头（sort_order 服务端按输入顺序分配）。"
    "什么时候用：Yoru 明确说把讨论定稿的分镜写进某个子项目；写之前先用 "
    "get_sub_project 确认目标 sub_project_id 存在且是她指的那一个，并回看当前分镜。"
    "不要在分镜还没定稿时提前投递。"
    "副作用：整批成功时新增 N 条分镜并写 N 条 activity_log；"
    "追加型：不会修改或删除任何已有分镜，任一条校验失败则整批不写、错误里逐条给出 {index, reason}。"
    "shots 是有序列表：每条必须含非空 description，shot_status 可选（默认 pending，"
    "枚举 pending/done/retake/failed/cancelled），"
    "其余可选文本字段：shot_size / camera_position / movement / equipment / location / props / sound / field_note。"
    + _IDEMPOTENCY_KEY_NOTE
    + "key 对整个 batch 生效——重投同 key 同 payload 返回首次结果（created=false）；"
    "校验失败不占用 key，修正后可用原 key 整批重投。"
)

_APPEND_EXECUTION_RECORD_DESCRIPTION = (
    "在某个母项目或子项目上追加一条执行记录（拍摄/补拍/录屏/测试/写作/排版等）。"
    "什么时候用：Yoru 拍摄/测试/录屏回来后口述当天情况并明确说记进执行台。"
    "只填其中一个 owner：mother_project_id 或 sub_project_id（互斥；母项目级用于跨子项目的共拍）。"
    "副作用：新增一条执行记录并写 activity_log；追加型：不会修改任何已有记录。"
    "record_type 必填、自由文本（PRD 8.3 建议值：主拍 / 补拍 / 录屏 / 测试 / 写作 / 排版，也可自定义）。"
    "extras 可选，含 title / planned_note / actual_at (UTC YYYY-MM-DDTHH:MM:SSZ) / actual_note / "
    "location / weather / network / equipment / tools / people / props / preparation / problems_next / "
    "result (completed / partial / failed / cancelled)。"
    + _IDEMPOTENCY_KEY_NOTE
    + "重投同 key 同 payload 返回首次结果（created=false）。"
)


# ---------------------------------------------------------------------------
# Structured error responses (spec §6): idempotency conflicts and batch
# validation failures both need a structured shape the agent can read
# without pattern-matching on error text. We return CallToolResult
# directly — the SDK preserves both is_error and structured_content when
# a tool does that (func_metadata.convert_result short-circuits on any
# CallToolResult it receives).
# ---------------------------------------------------------------------------


def _idempotency_conflict_result(exc: IdempotencyConflict) -> CallToolResult:
    payload: dict[str, Any] = {
        "code": "idempotency_conflict",
        "tool": exc.tool,
        "idempotency_key": exc.key,
        "stored_tool": exc.stored_tool,
        "message": exc.message,
    }
    return CallToolResult(
        is_error=True,
        content=[TextContent(type="text", text=json.dumps(payload))],
        structured_content=payload,
    )


def _batch_validation_result(
    exc: storyboard.BatchValidationError,
) -> CallToolResult:
    payload: dict[str, Any] = {
        "code": "batch_validation_failed",
        "message": (
            f"one or more shots failed validation ({len(exc.failures)}); "
            "nothing written"
        ),
        "failures": exc.failures,
    }
    return CallToolResult(
        is_error=True,
        content=[TextContent(type="text", text=json.dumps(payload))],
        structured_content=payload,
    )


def _audit_detail(
    tool: str, request_id: str, client_hint: str | None
) -> str:
    """The activity_log.detail JSON spec §6 asks every MCP write to leave.

    Fixed shape (channel/tool/request_id/client_hint) so a later query
    can reconstruct which agent call created which row — no credentials,
    no conversation text, no free-form additions.
    """
    return json.dumps(
        {
            "channel": "mcp",
            "tool": tool,
            "request_id": request_id,
            "client_hint": client_hint,
        },
        ensure_ascii=False,
    )


def _request_id_from_context(ctx: Context | None) -> str:
    """Prefer the SDK request_id; fall back to a fresh UUID.

    ``ctx.request_id`` raises when the tool is invoked outside a request
    context (SDK's ``call_tool`` used directly, e.g. in unit tests that do
    not spin up a transport). The audit trail wants a string either way.
    """
    if ctx is None:
        return f"mcp-{uuid.uuid4().hex}"
    try:
        return ctx.request_id
    except Exception:
        return f"mcp-{uuid.uuid4().hex}"


class MCPBearerAuthMiddleware:
    """Bearer gate in front of the mounted MCP ASGI app (spec §5.1).

    Dispatches by token prefix (spec §5.1 M4): a token beginning with
    ``oat_`` is looked up in the OAuth tables; anything else is compared to
    the static ``STUDIO_MCP_TOKEN_HASH``. Either channel may be individually
    disabled, in which case the corresponding branch just fails auth.

    Written as plain ASGI, not BaseHTTPMiddleware: the MCP transport
    streams SSE responses, and BaseHTTPMiddleware would buffer them.
    """

    def __init__(
        self,
        app: Any,
        security: SecurityManager,
        *,
        oauth_provider: StudioOAuthProvider | None = None,
        resource_metadata_url: str | None = None,
    ) -> None:
        self.app = app
        self.security = security
        self.oauth_provider = oauth_provider
        self.resource_metadata_url = resource_metadata_url

    async def __call__(
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        # Request is only a header/client view over the scope here; no body
        # is consumed, so the inner app still receives the full stream.
        request = Request(scope)
        token = bearer_token(request)

        # OAuth path (spec §5.1 M4): oat_-prefixed tokens are looked up in the
        # AS's own tables. When OAuth is disabled we fall through to the
        # static path so a stray oat_ token can't skip the audit.
        if (
            self.oauth_provider is not None
            and token is not None
            and token.startswith(ACCESS_TOKEN_PREFIX)
        ):
            access = await self.oauth_provider.load_access_token(token)
            if access is None:
                self.security.record_mcp_oauth_failure(
                    request, MCP_OAUTH_AUTH_FAILED_EVENT, "invalid_or_expired_token"
                )
                await self._respond_401(scope, receive, send)
                return
            if access.expires_at and access.expires_at < int(time.time()):
                self.security.record_mcp_oauth_failure(
                    request, MCP_OAUTH_AUTH_FAILED_EVENT, "expired_token"
                )
                await self._respond_401(scope, receive, send)
                return
            # Populate scope for the SDK's session_manager: it binds each
            # session to (client_id, issuer, subject), and without a
            # scope["user"] every OAuth-authenticated connection would look
            # anonymous (same as static bearer, which is fine there because
            # only one credential exists).
            scope["user"] = AuthenticatedUser(access)
            scope["auth"] = AuthCredentials(access.scopes)
            await self.app(scope, receive, send)
            return

        # Static bearer path (unchanged).
        if not self.security.verify_mcp_token(request, token):
            await self._respond_401(scope, receive, send)
            return
        await self.app(scope, receive, send)

    async def _respond_401(
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        # RFC 6750: WWW-Authenticate carries the scheme and, when we operate
        # a discoverable Resource Server, the resource_metadata URL so a MCP
        # client can find our AS. Without OAuth we keep the bare "Bearer"
        # from the M1 behaviour — no metadata to advertise.
        header = "Bearer"
        if self.resource_metadata_url:
            header = f'Bearer resource_metadata="{self.resource_metadata_url}"'
        response = JSONResponse(
            {"detail": MCP_AUTH_DETAIL},
            status_code=401,
            headers={"WWW-Authenticate": header},
        )
        await response(scope, receive, send)


def build_mcp_channel(
    database: Database,
    security: SecurityManager,
    *,
    oauth_provider: StudioOAuthProvider | None = None,
    resource_metadata_url: str | None = None,
) -> tuple[MCPServer, Any]:
    """Build the MCP server and its auth-wrapped ASGI app.

    Returns both because they land in different places: create_app mounts
    the ASGI app at /mcp, and its lifespan must drive
    ``server.session_manager.run()`` (Starlette never forwards lifespan to
    mounted apps, and without the session manager the first request dies
    with "Task group is not initialized").

    ``oauth_provider`` and ``resource_metadata_url`` are optional (spec §5.1
    M4). When both are set, the /mcp middleware learns the OAuth verification
    path and 401 responses carry ``resource_metadata="…"`` so an MCP client
    can discover the AS from a fresh challenge.
    """
    server = MCPServer("Yoru Studio", instructions=SERVER_INSTRUCTIONS)

    @server.tool(
        name="list_projects",
        description=_LIST_PROJECTS_DESCRIPTION,
        annotations=ToolAnnotations(read_only_hint=True),
    )
    def list_projects(lifecycle: str = "active") -> dict[str, Any]:
        # Calls the business function directly (spec §7): validation and
        # enum checks live there, and a ProjectError's str() is the
        # message the SDK hands back as the tool error.
        selected = None if lifecycle == "all" else lifecycle
        return projects.list_projects(database, lifecycle=selected)

    @server.tool(
        name="get_project",
        description=_GET_PROJECT_DESCRIPTION,
        annotations=ToolAnnotations(read_only_hint=True),
    )
    def get_project(project_id: int) -> dict[str, Any]:
        # projects.get_project returns the full mother detail + a subs list
        # (id/name/lifecycle/sort_order/etc). No pagination needed —
        # projects and their sub-lists stay small by design.
        return projects.get_project(database, project_id)

    @server.tool(
        name="get_sub_project",
        description=_GET_SUB_PROJECT_DESCRIPTION,
        annotations=ToolAnnotations(read_only_hint=True),
    )
    def get_sub_project(
        sub_project_id: int, limit: int = 50
    ) -> dict[str, Any]:
        # Spec §7 volume control: one target id + one limit, no query DSL.
        # We always include storyboard/execution/review (a fixed shape is
        # easier for the agent than an "include" enum), and each collection
        # gets its own truncation report so the agent knows when to widen.
        if limit < 1:
            raise projects.ProjectError(400, "limit must be a positive integer")
        detail = projects.get_sub_project(database, sub_project_id)
        all_shots = storyboard.list_shots(database, sub_project_id)["items"]
        all_records = execution_records.list_execution_records(
            database, sub_project_id=sub_project_id
        )["items"]
        review = review_records.get_review(database, sub_project_id)["review"]
        detail["storyboard"] = all_shots[:limit]
        detail["execution_records"] = all_records[:limit]
        detail["review"] = review
        detail["totals"] = {
            "storyboard": len(all_shots),
            "execution_records": len(all_records),
        }
        detail["truncated"] = {
            "storyboard": len(all_shots) > limit,
            "execution_records": len(all_records) > limit,
        }
        return detail

    @server.tool(
        name="get_schedule",
        description=_GET_SCHEDULE_DESCRIPTION,
        annotations=ToolAnnotations(read_only_hint=True),
    )
    def get_schedule(
        days: int = 14, overdue_limit: int = 50
    ) -> dict[str, Any]:
        # schedule_upcoming's 14/30 clamp comes from the calendar-window
        # design (PRD 5.2); forwarding it verbatim keeps the agent honest
        # about the two supported horizons.
        if overdue_limit < 1:
            raise schedule.ScheduleError(
                400, "overdue_limit must be a positive integer"
            )
        window = schedule.schedule_upcoming(database, days=days)
        overdue = window["overdue"]
        overdue_total = len(overdue)
        return {
            "days": days,
            "overdue": overdue[:overdue_limit],
            "upcoming": window["upcoming"],
            "fuzzy": window["fuzzy"],
            "totals": {"overdue": overdue_total},
            "truncated": {"overdue": overdue_total > overdue_limit},
        }

    @server.tool(
        name="get_inbox",
        description=_GET_INBOX_DESCRIPTION,
        annotations=ToolAnnotations(read_only_hint=True),
    )
    def get_inbox(
        status: str = "pending", limit: int = 50
    ) -> dict[str, Any]:
        if limit < 1:
            raise inbox.InboxError(400, "limit must be a positive integer")
        data = inbox.list_items(database, status=status)
        items = data["items"]
        return {
            "status": status,
            "items": items[:limit],
            "counts": data["counts"],
            "totals": {"items": len(items)},
            "truncated": {"items": len(items) > limit},
        }

    # -----------------------------------------------------------------------
    # Write tools (spec §2.1 / §6): append-only, idempotent, non-destructive.
    # -----------------------------------------------------------------------

    @server.tool(
        name="capture_inspiration",
        description=_CAPTURE_INSPIRATION_DESCRIPTION,
        annotations=ToolAnnotations(
            destructive_hint=False, idempotent_hint=True
        ),
    )
    def capture_inspiration(
        idempotency_key: str,
        title: str,
        first_reaction: str | None = None,
        links: str | None = None,
        client_hint: str | None = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        if not idempotency_key or not idempotency_key.strip():
            raise inbox.InboxError(400, "idempotency_key is required")
        payload = {
            "title": title,
            "first_reaction": first_reaction,
            "links": links,
        }
        detail = _audit_detail(
            "capture_inspiration",
            _request_id_from_context(ctx),
            client_hint,
        )
        try:
            response, created = run_idempotent(
                database,
                tool="capture_inspiration",
                key=idempotency_key,
                payload=payload,
                action=lambda connection: {
                    "item": inbox._insert_manual_row(
                        connection,
                        title=title,
                        first_reaction=first_reaction,
                        links=links,
                        log_detail=detail,
                    ),
                },
            )
        except IdempotencyConflict as exc:
            return _idempotency_conflict_result(exc)
        return {"item": response["item"], "created": created}

    @server.tool(
        name="append_storyboard_shots",
        description=_APPEND_STORYBOARD_SHOTS_DESCRIPTION,
        annotations=ToolAnnotations(
            destructive_hint=False, idempotent_hint=True
        ),
    )
    def append_storyboard_shots(
        idempotency_key: str,
        sub_project_id: int,
        shots: list[dict[str, Any]],
        client_hint: str | None = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        if not idempotency_key or not idempotency_key.strip():
            raise storyboard.StoryboardError(
                400, "idempotency_key is required"
            )
        payload = {"sub_project_id": sub_project_id, "shots": shots}
        detail = _audit_detail(
            "append_storyboard_shots",
            _request_id_from_context(ctx),
            client_hint,
        )
        try:
            response, created = run_idempotent(
                database,
                tool="append_storyboard_shots",
                key=idempotency_key,
                payload=payload,
                action=lambda connection: {
                    "shots": storyboard.create_shots_batch(
                        connection,
                        sub_project_id,
                        shots,
                        log_detail=detail,
                    ),
                },
            )
        except IdempotencyConflict as exc:
            return _idempotency_conflict_result(exc)
        except storyboard.BatchValidationError as exc:
            # BatchValidationError bubbled past run_idempotent so the ledger
            # row rolled back with it — spec §6.3, key stays free.
            return _batch_validation_result(exc)
        return {"shots": response["shots"], "created": created}

    @server.tool(
        name="append_execution_record",
        description=_APPEND_EXECUTION_RECORD_DESCRIPTION,
        annotations=ToolAnnotations(
            destructive_hint=False, idempotent_hint=True
        ),
    )
    def append_execution_record(
        idempotency_key: str,
        record_type: str,
        mother_project_id: int | None = None,
        sub_project_id: int | None = None,
        extras: dict[str, Any] | None = None,
        client_hint: str | None = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        if not idempotency_key or not idempotency_key.strip():
            raise execution_records.ExecutionRecordError(
                400, "idempotency_key is required"
            )
        if (mother_project_id is None) == (sub_project_id is None):
            raise execution_records.ExecutionRecordError(
                400,
                "exactly one of mother_project_id or sub_project_id is required",
            )
        payload = {
            "mother_project_id": mother_project_id,
            "sub_project_id": sub_project_id,
            "record_type": record_type,
            "extras": extras,
        }
        detail = _audit_detail(
            "append_execution_record",
            _request_id_from_context(ctx),
            client_hint,
        )
        try:
            response, created = run_idempotent(
                database,
                tool="append_execution_record",
                key=idempotency_key,
                payload=payload,
                action=lambda connection: {
                    "record": execution_records._insert_record_row(
                        connection,
                        mother_project_id=mother_project_id,
                        sub_project_id=sub_project_id,
                        record_type=record_type,
                        extras=extras,
                        log_detail=detail,
                    ),
                },
            )
        except IdempotencyConflict as exc:
            return _idempotency_conflict_result(exc)
        return {"record": response["record"], "created": created}

    # streamable_http_path keeps the SDK default "/mcp": create_app
    # registers this app under an exact Route("/mcp"), which passes the
    # scope through with its path untouched (a Route never strips prefixes
    # the way a Mount does), so the inner router must match the full path
    # itself.
    #
    # DNS-rebinding protection is explicitly off: left at None the SDK
    # auto-enables it with a localhost-only Host allowlist, which would 400
    # every request arriving under the real deployment domain. Host header
    # enforcement already belongs to the app's TrustedHostMiddleware, fed
    # by the deployment's actual security.allowed_hosts — one mechanism,
    # one config source.
    inner = server.streamable_http_app(
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )
    return server, MCPBearerAuthMiddleware(
        inner,
        security,
        oauth_provider=oauth_provider,
        resource_metadata_url=resource_metadata_url,
    )
