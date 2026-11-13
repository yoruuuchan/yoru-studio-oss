# Yoru Studio

一个人的自托管创作执行台。

Read this in [English](README.md).

Yoru Studio 是一个独立创作者的工作台，陪一个想法走完整段创作。想法先扔进收件箱，再拉进母项目，拆成子项目：视频、图文、长文、资产交付。然后排分镜，去现场拍（网断了有本地队列兜着），把真实发生的事记进执行记录，最后写一份复盘收尾。同一个成片按平台版本发出去，抖音、B 站、小红书图组各算一个"发行版"，不用把整个项目复制一遍。

它只为一个人写：创作者本人。装好之后，整套系统都在你自己控制的一台机器上。没有多租户，没有团队席位，也没有 SaaS 后端。

![日程页：月历里排着外拍、截止和复盘，上方是「周末」这类模糊事项，右边是接下来 14 天](docs/images/schedule.png)

<sub>截图里都是演示数据。</sub>

## 它能做什么

代码才是"它到底做了什么"的最终答案。下面这份清单是地图，不是地形。

- **收件箱 → 母项目 → 子项目 → 平台版本**：一整条创作主线。好想法已经知道该归哪时，可以走快速通道，直接跳进一个进行中的子项目。
- **分镜**：清单视图和故事板视图都有。能拖拽排序，每个镜头能挂参考图，能导出 XLSX，还有一份可以打印带去现场的版本。
- **日程与日历**：精确时间、全天日期、模糊时段（"本周""周末"）放在同一个日历里。逾期是算出来的，不是靠记的。错过就是错过，历史不说谎。
- **提醒与站内通知**：在数据库层去重，重启也不会重复轰炸。
- **执行记录**：主拍、补拍、录屏、写作、排版都能记，挂到实际对应的那一层（母项目或子项目）。
- **复盘**：轻复盘或完整复盘都行，所有字段都能留空。
- **附件**有四种形态，一张表管完：上传图片（带缩略图）、路径引用（比如 `NAS/2026/八月拍摄/`）、外链、文本片段。删掉的文件进回收站，留 30 天。
- **现场模式**：手机优先的现场页面。网断了，改动先存进 IndexedDB 队列，联网后自动同步。
- **全量导出**：JSON 加上传文件打成一个包。CLI 和设置页按钮都能触发。
- **备份**：SQLite 每日在线备份。可选的 restic 脚本把加密副本放到异地仓库，还附带真跑起来的恢复演练。
- **MCP 通道**：给 AI agent（Claude / ChatGPT / Codex 等）用，见[用 MCP 接入 AI agent](#用-mcp-接入-ai-agent)。

![一个视频子项目：状态按钮、任务清单，以及带景别、运镜和拍摄状态的五个分镜](docs/images/storyboard.png)

## 设计取舍

- 单用户、单账号。数据模型里带着 workspace 列，给将来的多用户版本留了地基，不用重建表结构。但现在的代码默认就只有一个人。
- 不依赖任何外部服务。SQLite 落盘，文件落盘。没有 Redis，没有消息队列，没有第三方登录。一台 5 美元/月的 VPS 就跑得动。
- 占用小。目标是 app 512 MiB、scheduler 256 MiB、反代 sidecar 128 MiB（可选）。2 GiB 内存的机器够用。
- 服务器不构建前端。Vite 产物在本地或 CI 里构建好，直接上线。生产机器上永远不需要装 Node。
- 内容优先于仪式感。复盘表单一个必填字段都没有：结构是提醒你该想什么的，不是拦着你不让保存的。

## 技术栈

- 后端：Python 3.12、FastAPI、SQLite，依赖用 `uv` 管理。
- 前端：React 19 + TypeScript，Vite 打包。
- 部署：Docker Compose（单机）。反代和 TLS 你自己挑，可选方案见 [Docker Compose](#docker-compose) 一节。
- 测试：后端 pytest，前端 vitest。

## 用 MCP 接入 AI agent

Yoru Studio 自带一个 MCP（Model Context Protocol）server。支持 MCP 的 agent，比如 Claude Desktop、ChatGPT desktop、Codex CLI、Claude Code，可以直接读你的执行台，也能往里追加内容，不用你再手动复制粘贴。

一共 8 个工具。写工具全部只追加、全部幂等。

读工具（5 个）：

- `list_projects`：母项目清单和计数。
- `get_project`：单个母项目的完整详情，含子项目列表。
- `get_sub_project`：单个子项目详情，含分镜、执行记录、复盘。
- `get_schedule`：近期日程（14 或 30 天窗口）、全部逾期、近期的模糊事件。
- `get_inbox`：收件箱条目（pending 或 discarded）。

写工具（3 个，全部只追加、全部幂等）：

- `capture_inspiration`：把灵感投进收件箱。
- `append_storyboard_shots`：往某个视频子项目原子地批量追加分镜。
- `append_execution_record`：追加一条执行记录（拍摄、写作、测试）。

每个写工具都要带 `idempotency_key`。同一个 key、同样的内容重投，返回第一次的结果；同一个 key 换了内容，直接报冲突。agent 无论怎么操作，都不能悄悄覆盖你已有的东西。

同一个 `/mcp` 端点后面有两条鉴权路径：

- 静态 Bearer token，适合个人或单个 agent。你自己生成一串长随机字符，把它的 `sha256` 放进环境变量，原 token 交给 agent。生成方法见[生成 token 和 hash](#生成-token-和-hash)。
- OAuth 2.0（PKCE + Dynamic Client Registration），给需要 OAuth 的连接器用。目前 ChatGPT 的连接器必须走这条。

两条可以同时开。两条也都是可选的：都不配置的话，`/mcp` 路由根本不挂载。

## 安装和运行

两种跑法。从源码跑，适合开发，或者你想自己管 Python。用 Docker Compose，适合单机稳定安装。

### 从源码跑

需要 Python 3.12 和 [`uv`](https://docs.astral.sh/uv/)；前端还要 Node 20+。

```bash
# 1. 安装 Python 依赖、建 venv
uv sync

# 2. 初始化 / 迁移数据库（会在 ./data/studio.sqlite3 生成）
uv run studio init-db

# 3. 起 API 服务，监听 http://127.0.0.1:8000（本地模式——不启用鉴权）
uv run studio serve

# 4. 另开一个终端起前端 dev 服务
cd frontend
npm install
npm run dev        # http://localhost:5173，会代理到 API
```

本地模式只绑本机回环地址（loopback），跳过鉴权，方便开发。想在本机试鉴权流程，看下面的[开启远端模式](#开启远端模式)。

其他 CLI 命令：

```bash
uv run studio db-backup            # 带完整性校验的在线 SQLite 备份
uv run studio db-restore <path> --confirm-database ./data/studio.sqlite3
uv run studio export               # 全量导出（JSON + 上传物）
uv run studio schedule-tick        # 手动跑一次所有周期维护任务
uv run studio hash-password        # 交互式为 STUDIO_AUTH_PASSWORD_HASH 生成 hash
```

跑测试：

```bash
uv run pytest                      # 后端
cd frontend && npm test            # 前端
```

### Docker Compose

仓库里的 `docker-compose.yml` 定义了三个服务：

- `app`：FastAPI 加打好的前端（SPA）。
- `scheduler`：每 60 秒跑一轮，负责备份、提醒和保留策略。
- `cloudflared`：反代 sidecar 的参考实现，按你的实际情况换掉。

反代和 TLS 故意不归应用管，你自己挑。合理的选择有：

- Cloudflare Tunnel：`docker-compose.yml` 里的 `cloudflared` 就是这一版参考，配套脚本是 `scripts/provision-cloudflare-tunnel.py`。
- Caddy 或 Nginx：作为宿主机反代，自己签 TLS 证书。
- Tailscale Funnel：私网优先。
- 只想自己用的话，SSH `-L 8000` 直接转发也行。

用 Cloudflare Tunnel 就保留或改写 `cloudflared` 服务。换别的反代，就把 `cloudflared` 从 compose 里删掉，再把 `.env.production` 里的 `STUDIO_TRUSTED_PROXY_IPS` 改成你自己反代的 IP，这样审计日志里记下的才是真实的客户端 IP。

Docker 主机准备好之后，按这几步部署：

```bash
# 1. 本地构建前端——服务器上永远不构建
cd frontend && npm ci && npm run build && cd ..

# 2. 复制环境模板、填必填的秘密
cp deploy/env.production.example .env.production
chmod 600 .env.production
$EDITOR .env.production

# 3. 为 STUDIO_AUTH_PASSWORD_HASH 生成 scrypt hash
uv run studio hash-password
# 把 password_hash 值粘进 .env.production，务必用单引号包起来

# 4. 构建并启动
docker compose --env-file .env.production build
docker compose --env-file .env.production up -d
```

更详细的部署说明在 [`docs/deploy.md`](docs/deploy.md)，包括参考布局、`scripts/` 下的备份自动化脚本，以及部署和备份任务共用的操作锁。

### 开启远端模式

远端模式（remote）把它从"本地开发、不鉴权"切成"挂在反代后面、用会话 cookie 登录的公网地址"。至少要设这几项：

- `STUDIO_MODE=remote`
- `STUDIO_SESSION_SECRET`：随机字符串，至少 32 个字符。
- `STUDIO_AUTH_PASSWORD_HASH`：`uv run studio hash-password` 的输出。
- `STUDIO_ALLOWED_HOSTS`：应用会响应的确切域名。不能用通配符，写 `*` 会拒绝启动。
- `STUDIO_TRUSTED_PROXY_IPS`：前面有反代的话，填反代连应用时用的 IP。

remote 模式下，任何一个必填的密钥缺失，或者 `allowed_hosts` 为空，应用都会拒绝启动。这是故意的：不存在"悄悄公网裸奔"的配置。

## 配置

大多数配置走环境变量，这样对 Docker 友好。一部分也可以写进 TOML 文件，用 `--config` 或 `STUDIO_CONFIG` 加载，格式看 [`config/config.example.toml`](config/config.example.toml)。

密钥**只走环境变量**，程序永远不从 TOML 里读它们。所以部署包里带着 TOML 文件，也不会泄密。

| 变量 | 用途 | 默认值 |
|---|---|---|
| `STUDIO_MODE` | `local`（只绑 loopback、无鉴权）或 `remote`（会话 cookie + 密码） | `local` |
| `STUDIO_BIND_HOST` | 服务绑定地址 | `127.0.0.1` |
| `STUDIO_BIND_PORT` | 服务绑定端口 | `8000` |
| `STUDIO_ALLOWED_HOSTS` | 逗号分隔的 `Host:` 白名单（remote 模式必填） | *(空)* |
| `STUDIO_TRUSTED_PROXY_IPS` | 逗号分隔的可信反代 IP，用它决定要不要信任 `CF-Connecting-IP` / `X-Forwarded-For` | *(空)* |
| `STUDIO_SESSION_SECRET` | ≥32 字符随机串，用来签会话 cookie（remote 模式必填） | *(空)* |
| `STUDIO_AUTH_PASSWORD_HASH` | `studio hash-password` 生成的 scrypt 密码 hash（remote 模式必填） | *(空)* |
| `STUDIO_DATA_DIR` | SQLite 库文件目录 | `./data` |
| `STUDIO_UPLOADS_DIR` | 上传附件目录 | `<data-dir>/uploads` |
| `STUDIO_BACKUPS_DIR` | 在线备份产物目录 | `./backups` |
| `STUDIO_LOGS_DIR` | 应用日志目录 | `./logs` |
| `STUDIO_BACKUP_STATE_DIR` | 可选：宿主机备份任务写 `capacity.json` 的只读目录，供设置页展示状态 | *(未设 → 状态显示 `unknown`)* |
| `STUDIO_UPLOAD_MAX_FILE_BYTES` | 单文件上传上限 | `26214400`（25 MiB） |
| `STUDIO_UPLOAD_QUOTA_BYTES` | 母项目子树的总上传配额 | `2147483648`（2 GiB） |
| `STUDIO_UPLOAD_MAX_IMAGE_PIXELS` | 解压炸弹防护 | `40000000`（40M px） |
| `STUDIO_RADAR_TOKEN_HASH` | 外部信息源投递 token 的 `sha256` hex；不设则接口关闭 | *(未设)* |
| `STUDIO_MCP_TOKEN_HASH` | MCP 静态 Bearer token 的 `sha256` hex；不设则静态通道关闭 | *(未设)* |
| `STUDIO_MCP_OAUTH_ISSUER_URL` | OAuth AS metadata 的公网 URL；设了才唤醒 OAuth 通道 | *(未设)* |
| `STUDIO_MCP_OAUTH_ALLOWED_REDIRECT_HOSTS` | DCR 注册时允许的 redirect URI 域名（loopback 恒允许） | `chatgpt.com` |
| `STUDIO_MCP_OAUTH_ACCESS_TOKEN_TTL_SECONDS` | OAuth access token 生命周期 | `3600` |
| `STUDIO_MCP_OAUTH_REFRESH_TOKEN_TTL_SECONDS` | OAuth refresh token 生命周期 | `2592000`（30 天） |
| `STUDIO_MCP_OAUTH_CODE_TTL_SECONDS` | OAuth authorization code 生命周期 | `300` |

### 生成 token 和 hash

投递接口和 MCP 静态 Bearer 通道存的都是 `sha256(token)`，从不存 token 本身。所以就算 `.env.production` 泄漏，也拿不到能重放的东西。

```bash
# 生成 token 和它的 hash。token 交给需要的调用方（你的外部投递源、你的 MCP 客户端），
# hash 塞进 .env.production。
TOKEN=$(python -c "import secrets; print(secrets.token_urlsafe(32))")
printf %s "$TOKEN" | sha256sum | cut -d' ' -f1   # → STUDIO_RADAR_TOKEN_HASH / STUDIO_MCP_TOKEN_HASH
echo "$TOKEN"                                     # → 只交给调用方，不进任何日志
```

## 从外部往收件箱投递

有一个 HTTP 端点专门接收外部投递：RSS 抓取器、话题雷达、定时抓取脚本，任何替你收集内容的工具都行。你自己准备上游，接到这里，条目就落进收件箱，由你决定要不要用。

代码里管这条通道叫 "radar"，因为它最初接的就是某个外部内容雷达。但端点本身是通用的，任何会说 HTTP 的投递源都能接上。

端点：`POST /api/inbox`

鉴权：`Authorization: Bearer <token>`。服务器对 `sha256(token)` 和 `STUDIO_RADAR_TOKEN_HASH` 做常数时间比较。这个环境变量没设的话，所有带 Bearer 的调用都返回 401，投递通道完全关闭。

这条路径不校验 CSRF。CSRF cookie 防的是浏览器会话被第三方页面重放；调用方自己带 Bearer header 时，不存在这个威胁。

请求体（JSON）：

| 字段 | 类型 | 说明 |
|---|---|---|
| `title` | string，必填，≤500 字符 | 收件箱条目标题。空 / 缺失 → `400`。 |
| `first_reaction` | string，可选 | 你的一句话第一反应。 |
| `links` | string，可选 | 自由文本，粘贴 URL 也可以。 |
| `radar_topic_id` | string，可选，≤500 字符 | 你的投递源给这个话题的 ID。次强去重键。 |
| `canonical_url` | string，可选，≤2000 字符 | 内容的规范 URL。第三强去重键。 |
| `idempotency_key` | string，可选，≤500 字符 | 单次投递的唯一 key。最强去重键。 |

去重优先级：`idempotency_key` > `radar_topic_id` > `canonical_url`。重复投递时，服务器返回已经存在的那条，不会新建第二条，即便那条已经被丢弃或转化了。重投不能推翻你已经做过的决定。

响应：

- `201 Created`：新建了一条。
- `200 OK`：重投命中了已有条目（不管它现在是什么状态，包括 discarded / converted）。返回体结构相同。
- `400 Bad Request`：`title` 缺失或不合法。
- `401 Unauthorized`：Bearer token 错误或缺失，或者投递通道没配置。

响应体：

```json
{
  "item": {
    "id": 42,
    "title": "…",
    "source": "radar",
    "status": "pending",
    "created_at": "2026-08-12T12:34:56Z",
    "…": "…"
  },
  "deduplicated": false
}
```

curl 示例：

```bash
curl -X POST https://studio.example.com/api/inbox \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "title": "值得一看的字体系统 minisite",
    "first_reaction": "下一期长文可以用",
    "links": "https://example.com/article",
    "canonical_url": "https://example.com/article",
    "idempotency_key": "myfeed-2026-08-12-a3f9"
  }'
```

## 许可证

Copyright (C) 2026 yoruuuchan.

Yoru Studio 采用 **GNU Affero General Public License, version 3, only**（AGPL-3.0-only）。`LICENSE` 是许可证原文。

大意是：你可以自由地自托管、使用、修改这些代码，做你自己的创作。但如果你把修改过的版本作为网络服务提供给别人用，就必须把你修改的那份也开源出来。这正是 AGPL 想要的：它的"网络使用"条款（§13）让开源义务在"运行时"就触发，不用等到"分发时"。

## 先说在前面

这是个人项目。它存在，是因为一个创作者需要它，然后决定把它分享出来。

- 它不是产品。没有对外承诺的路线图，没有支持 SLA，下一版也可能破坏你现在的部署。
- 按作者自己的节奏维护。欢迎提 issue 和 PR，但回复随缘。
- 要你自己托管。没有官方托管版，也没这个计划。
- 数据在你自己的机器上。不往外回传，不发给第三方。这是自托管的意义，也是你丢了数据没人能救你的原因。记得做备份。

以上任何一条让你觉得"不适合我"，那就是最诚实的信号。请去找别的，没有芥蒂。

## 参与贡献

欢迎报 bug。请附上足够的细节，让问题能在干净的仓库里复现。

功能请求：这个项目故意做得小，只在真实使用暴露出需要时才加功能。"我想要试着用，卡在了这里"比"这是个不错的功能"被采纳的几率高得多。

Pull request：比单文件 bug 修复更大的改动，请先开 issue 对齐方向。本项目是 AGPL-3.0-only，贡献必须与之兼容。提交 PR 即表示你同意你的贡献按同一 license 授权。

## 署名

由 Yoru、Claude Fable 5 和 GPT 5.6 Sol 共同构建——我们三个。
