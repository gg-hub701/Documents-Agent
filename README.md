# 多格式文档处理与办公 Agent

本项目是一个本地优先、单用户的多格式文档处理与办公 Agent。目标是让用户通过自然语言和最多 10 个文档输入，完成文档读取、编辑、转换、模板生成与从零生成，并获得可预览、可验证、可下载的新文件。

当前仓库处于 MVP 分阶段实现中：

- 已完成 FastAPI、React/Vite、SQLite、Alembic 和 OpenAPI 基础。
- 已完成本地配置、数据目录守卫、健康检查、结构化 JSON 日志、上传 API 和任务 API。
- BE3 的 PDF/Word/Excel/PPT 读取与编辑、扫描 PDF 视觉 OCR、Office COM 渲染与视觉检查、PDF/Office/XLSX 预览已实现；Agent DAG、转换注册表、模板、生成和验证主链路已逐步接入，AgentRun 自主多 step 循环仍在规划实现中。

产品需求、技术设计和任务拆分分别以 [Requirements.md](Requirements.md)、[Design.md](Design.md) 和 [tasks.md](tasks.md) 为准。

任务执行状态统一维护在 [docs/task-tracking.md](docs/task-tracking.md)。该跟踪表以 [tasks.md](tasks.md) 为任务基线，按前置依赖展示待评审、进行中、待开始和阻塞任务；状态变化同步更新跟踪表，交付物与验收口径仍以 `tasks.md` 为准。

## 技术栈

- Python 3.11
- `uv`
- FastAPI、Pydantic 2、SQLAlchemy 2、Alembic
- SQLite WAL
- React、TypeScript、Vite、pnpm
- Pytest、Ruff、Pyright

## 环境要求

- Windows 10/11
- Python 3.11.x
- `uv`
- Node.js 20 或更新版本
- pnpm 11 或兼容版本
- Microsoft Office，用于后续 Word、Excel、PowerPoint 的渲染和重算能力

SQLite 随 Python 提供。Office 是后续文档渲染能力的外部依赖，当前健康检查只做本机安装探测，不会在 API 进程启动 COM。

## 目录结构

```text
backend/
  app/
    api/                 HTTP、Pydantic 契约、错误处理和路由
    application/         应用服务与用例编排
    infrastructure/
      db/                SQLAlchemy、Alembic 连接与模型
      model_gateway/     模型协议、假模型、故障注入和 OpenAI 兼容适配
      office/            Office 依赖探测和后续 COM 适配
      uploads/           上传暂存与静默校验
    worker/              后台 Worker，后续阶段实现
  migrations/            Alembic 迁移
  tests/                 后端自动化测试
frontend/                React/Vite 前端
scripts/                 OpenAPI 等开发脚本
data/                    本地运行数据，不提交数据库和用户文件
docs/                    设计规格与实施记录
```

## 环境变量

从 `.env.example` 获取可配置项。常用变量如下：

| 变量 | 默认值 | 说明 |
|---|---:|---|
| `DOC_AGENT_DATA_DIR` | `./data` | 本地数据根目录 |
| `DOC_AGENT_DB_PATH` | `app.db` | 数据库相对路径，必须位于数据根目录内 |
| `DOC_AGENT_API_HOST` | `127.0.0.1` | API 监听地址；只允许 `127.0.0.1`、`localhost` 或 `::1` |
| `DOC_AGENT_API_PORT` | `8000` | API 监听端口 |
| `DOC_AGENT_FRONTEND_DIST` | `frontend/dist` | 前端构建产物的相对路径 |
| `DOC_AGENT_ALLOWED_ORIGINS` | 空 | 允许发起状态变更请求的完整 Origin 列表，以逗号分隔；`.env.example` 为 Vite 开发配置 `http://127.0.0.1:5173` |
| `LOG_LEVEL` | `INFO` | `DEBUG`、`INFO`、`WARNING`、`ERROR` 或 `CRITICAL` |
| `MODEL_BASE_URL` | 空 | OpenAI 兼容接口地址，例如 `https://example.com/v1`；外部地址必须使用 HTTPS，明文 HTTP 仅允许本机回环地址 |
| `MODEL_API_KEY` | 空 | 模型密钥，只从环境变量读取，不写入源码或日志 |
| `MODEL_TEXT_NAME` | 空 | 文本模型名称 |
| `MODEL_VISION_NAME` | `MODEL_TEXT_NAME` | 视觉模型名称，未配置时与文本模型相同 |
| `MODEL_REQUEST_TIMEOUT_SECONDS` | `60` | 外部模型请求超时 |
| `DOC_AGENT_MAX_SCHEMA_REPLANS` | `1` | 模型输出不符合 Schema 时最多重新格式化的次数；独立于网络重试预算 |
| `DOC_AGENT_MAX_MODEL_CALLS_PER_JOB` | `12` | 单 Job 模型调用上限 |
| `DOC_AGENT_MAX_TOOL_CALLS_PER_JOB` | `30` | 单 Job 工具调用上限 |
| `DOC_AGENT_TASK_TIMEOUT_SECONDS` | `900` | 单轮硬超时；等待澄清的时间不计入，回答后重新计时 |
| `DOC_AGENT_MAX_REPAIR_ROUNDS` | `2` | 单个 Job 的修复轮次上限；用尽后标记 `REPAIR_LIMIT_EXCEEDED` |
| `OFFICE_RENDER_TIMEOUT_SECONDS` | `120` | Office 渲染超时 |
| `UPLOAD_STAGING_TTL_HOURS` | `24` | 未消费上传的暂存有效期 |
| `SSE_HEARTBEAT_SECONDS` | `15` | SSE 连接心跳间隔 |

模型地址、模型名称和 API Key 在接入真实模型适配器时通过本机环境或受限配置提供。任何密钥都不得写入源码、数据库、事件、前端响应或普通日志。

本地测试使用 `FakeModelGateway`，可在无网络条件下执行意图理解、DAG 规划和视觉观察；支持静态响应、按调用顺序排队响应，以及按输入哈希键控的响应。`FaultInjectingModelGateway` 可针对单个操作或全部操作注入超时、429、Schema 错误等故障，可指定次数、重试性和错误详情；`FixedClock` 与集成测试 Worker 驱动保证调用顺序和时间戳可重复。

`OpenAICompatGateway` 是真实的 OpenAI 兼容 Provider 适配器，实现结构化 JSON Schema 输出校验、429 和 5xx 网络错误的受预算重试、稳定错误码、用量统计与密钥脱敏。业务层只依赖 `ModelGateway` 协议，不直接依赖供应商 SDK。HTTP 传输通过 `ProviderTransport` 注入，集成测试使用桩传输，不需要真实网络或密钥。

## 安装与初始化

在仓库根目录执行：

```powershell
uv sync
pnpm --dir frontend install
uv run alembic upgrade head
```

应用启动时会校验数据库迁移版本。数据库未迁移或版本落后时 API 会拒绝启动，不会自动修改数据库。

## Windows 单入口运行

首次运行时，在仓库根目录完成依赖安装和前端构建：

```powershell
uv sync
pnpm --dir frontend install
pnpm --dir frontend build
.\start.cmd
```

`start.cmd` 会先执行数据库迁移，再按 Worker -> API 的顺序启动两个独立子进程。Launcher 根据 `DOC_AGENT_API_HOST` 和 `DOC_AGENT_API_PORT` 轮询 `http://<host>:<port>/health`，例如默认配置为 `http://127.0.0.1:8000/health`。只有健康检查成功后才打开浏览器；页面和 API 均由 FastAPI 使用 `frontend/dist` 同源提供。Office 不可用时只打印警告，不阻止应用启动。

健康检查失败、迁移失败、任一子进程提前退出或缺少 `frontend/dist/index.html` 时，Launcher 不会打开浏览器，并返回非零退出码；`start.cmd` 会保留错误窗口。Launcher 还会校验 `index.html` 引用的同源脚本、样式和 module preload 文件都存在。按 `Ctrl+C` 退出时，Launcher 先停止 Worker，再停止 API，并在一个总截止时间内终止各自拥有的进程树；Launcher 管理的路径不会按 Office 可执行文件名扫描并终止无关进程。

### 本地安全边界

- 服务只接受 Host 为 `127.0.0.1`、`localhost` 或 `[::1]` 且端口与 `DOC_AGENT_API_PORT` 一致的请求。非回环 Host 或伪装域名返回 403 `LOCAL_ACCESS_FORBIDDEN`。
- 页面安全 GET 响应会下发进程级 `doc_agent_session` Cookie。`POST`、`PUT`、`PATCH` 和 `DELETE` 请求必须带同源或白名单内 `Origin`、有效 Cookie，以及精确的 `X-Doc-Agent-Request: 1` 请求头。
- API 不启用宽泛 CORS。使用 Vite 开发服务器时，必须将 `DOC_AGENT_ALLOWED_ORIGINS` 配置为实际的完整 Origin，例如 `.env.example` 中的 `http://127.0.0.1:5173`。
- 所有响应包含 CSP、`X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer` 等安全响应头。
- 安全启用时不注册 Swagger 和 Redoc，避免严格 CSP 下不可用的交互页面；`GET /api/v1/openapi.json` 继续提供 OpenAPI 文档。

### 模型配置与故障

模型配置完整时 Worker 使用 OpenAI 兼容网关。缺少 `MODEL_BASE_URL`、`MODEL_API_KEY`、`MODEL_TEXT_NAME` 或配置无效时，Worker 仍会启动以便诊断，但依赖模型的任务会以稳定错误码 `MODEL_UNAVAILABLE` 失败，不会生成伪造结果或静默假装成功。补齐环境变量后重新启动应用即可。

### 单会话自主执行策略

后续 Agent 执行采用“任务级 AgentRun + 不可变 step DAG”模型，不允许模型持续修改同一张 DAG。

- 当前 DAG 全部 Job 到达终态后，如果同一任务仍有活动 AgentRun 和剩余预算，模型可以生成结构化 AgentDecision，再生成新的 Intent 和新的不可变 DAG。
- 单步只读 DAG 合法，适用于先检查文档问题、再根据 Observation 决定修复方案的场景。
- 全局任务队列空闲不会触发自主 Intent；只有存在活动 AgentRun 且当前 DAG 已结束时才允许继续。
- 新用户消息优先于自主执行；收到新消息后当前 AgentRun 必须暂停或结束。
- AgentRun 结束时根据持久化的 Job、产物、验证、警告和 Observation 生成 WorkReport，不展示原始思维链。

当前已实现的是每轮 TurnReport：每个 DAG 终态后，`TurnReportService` 调用 `ModelGateway.report`，从 Job、工具摘要、验证、产物、读取回答和错误事实生成最后一条 `assistant` 消息，标记为 `turn_report`。模型失败时使用确定性回退报告，且每个轮次最多写入一次。AgentRun 级 WorkReport 仍需在现有 TurnReport 之上聚合实现。

已确认的硬限制如下：

| 限制 | 值 |
|---|---:|
| 单个 AgentRun 的最大 AgentStep | 6 |
| 连续只读 AgentStep | 2 |
| 单个 DAG 的最大 Job | 20 |
| 整个 AgentRun 最大时长 | 15 分钟 |

连续 2 个 step 没有新增证据、产物、验证事实或问题状态变化时停止；相同决策签名不得重复执行。该能力尚未实现，任务拆分见 [`docs/agent-run-react-division.md`](docs/agent-run-react-division.md)。

## 本地开发

启动 API。开发时需要允许 Vite 前端 Origin，否则状态变更请求会被拒绝：

```powershell
$env:DOC_AGENT_ALLOWED_ORIGINS = "http://127.0.0.1:5173"
uv run uvicorn app.api.main:app --host 127.0.0.1 --port 8000 --reload
```

启动前端。开发服务器必须使用与允许 Origin 一致的本机地址：

```powershell
pnpm --dir frontend dev --host 127.0.0.1
```

常用地址：

- 健康检查：`http://127.0.0.1:8000/health`
- OpenAPI：`http://127.0.0.1:8000/api/v1/openapi.json`

安全模式不提供 `/docs` 或 `/redoc`。需要查看 OpenAPI 时直接读取上方的 JSON 文档。

上传接口：

- `POST /api/v1/uploads`
- `GET /api/v1/uploads/{upload_id}`
- `DELETE /api/v1/uploads/{upload_id}`

任务接口：

- `POST /api/v1/tasks`
- `GET /api/v1/tasks`
- `GET /api/v1/tasks/{task_id}`
- `POST /api/v1/tasks/{task_id}/turns`
- `GET /api/v1/tasks/{task_id}/events`

任务事件流使用 SSE，支持 `after_event_id` 或 `Last-Event-ID` 续传。事件先持久化到 `execution_events`，再进行回放和实时广播；心跳不会写入数据库。

应用启动时会先检查数据库迁移，再恢复过期 Worker 租约并清理数据库不引用的 staging 文件、孤立任务目录和未登记的工作区临时文件。恢复过程会写入 `job.status`、`turn.finished` 和 `task.finished` 中断事件；已发布产物和有效租约不会被清理。

预览接口：

- `GET /api/v1/artifacts/{artifact_id}/preview`
- `GET /api/v1/artifacts/{artifact_id}/preview/pages/{page}`
- `GET /api/v1/tasks/{task_id}/uploads/{upload_id}/preview`
- `GET /api/v1/tasks/{task_id}/uploads/{upload_id}/preview/pages/{page}`

原稿预览只接受任务和上传 UUID，并校验当前任务归属、文件大小和 SHA-256；不会接受文件名或文件系统路径。

结果交付接口：

- `GET /api/v1/artifacts/{artifact_id}/download`
- `GET /api/v1/result-groups/{result_group_id}/download`
- `GET /api/v1/tasks/{task_id}/archive`
- `DELETE /api/v1/tasks/{task_id}`
- `DELETE /api/v1/tasks`

单文件下载会校验文件大小和 SHA-256，并返回强 ETag。结果组和任务归档包含 `manifest.json`。

当前支持的输入格式为 DOCX、XLSX、PPTX、PDF、CSV、MD、TXT、PNG、JPEG 和 WebP。单文件上限为 50 MB，MD/TXT 上限为 2 MB；宏文件和旧版 Office 格式会被拒绝。

## 数据目录

默认运行数据保存在 `data/`，其中数据库、WAL 文件、staging 文件、任务文件、预览、快照和日志不得提交到 Git。

```text
data/
  app.db
  logs/
  staging/
  tasks/
```

所有文件操作必须通过服务端路径守卫映射，不接受客户端提供的绝对路径或 `..` 路径。运行服务默认只绑定回环地址。

## 质量命令

合并前至少运行：

```powershell
.\scripts\quality.ps1
```

CI 在每次推送和 Pull Request 上并行执行 Python、前端和契约检查。`master` 分支保护应将 `CI / backend`、`CI / frontend` 和 `CI / contracts` 设置为必需状态检查。

接口契约以 FastAPI/Pydantic 为唯一来源。修改 DTO、错误码、事件或路由后，必须执行：

```powershell
uv run python -m scripts.contracts.generate_frontend_contracts
```

该命令重新导出 `backend/openapi.json`，生成 `frontend/src/lib/api/schema.d.ts` 和 SSE 判别联合 `frontend/src/lib/api/events.generated.ts`。提交前用 `--check` 验证生成文件没有漂移。契约差异也可由不依赖前端工具链的纯 Python 测试检查：

```powershell
uv run pytest backend/tests/integration/test_contract_drift.py
uv run pytest backend/tests/integration -q
```

### 文档工具集成矩阵与 Office smoke

`backend/tests/integration/test_document_tool_matrix.py` 对 9 个 P0 文档工具（`pdf.read`、`word.read`、`word.edit`、`word.format`、`excel.read`、`excel.transform`、`ppt.read`、`ppt.edit`、`ppt.layout`）逐一断言三类契约：

- 在 `data/fixture/samples/` 的固定夹具上成功读取或生成新文件；
- 无效输入返回稳定、路径无关的 `DocumentToolError` 错误码；
- 源文件或输出路径越出任务工作区时返回 `PATH_FORBIDDEN`。

```powershell
uv run pytest backend/tests/integration/test_document_tool_matrix.py -q
```

真实 Office COM smoke 需要 Windows 与已安装的 Microsoft Office，不进入默认 Linux CI。本机按需运行：

```powershell
uv run python scripts/smoke/office_smoke.py
```

该脚本驱动 Word 渲染 DOCX 为 PDF 并更新域/目录；非 Windows 主机按文档化跳过。`.github/workflows/office-smoke.yml` 在 Windows runner 上定时或手动触发同一脚本，作为独立门禁。

## 开发规范

### 分层与边界

- API 层只负责 HTTP 协议、参数校验、响应映射和异常转换。
- 应用层编排用例，不直接依赖前端或供应商 SDK。
- 基础设施层实现数据库、文件系统、模型和 Office 适配。
- 模型只能选择受控工具，不能生成或执行任意代码。
- 原始文件不可变，所有修改和转换必须生成新文件。
- 未验证的 staged 文件不得发布为可下载产物。

### 类型与测试

- Python 代码遵循 Ruff 和严格 Pyright 检查。
- 新行为必须先写失败测试，再写最小实现并完成重构。
- 测试必须使用固定样例或临时数据目录，不依赖真实网络。
- 文件路径、SQLite 外键、迁移差异、JSON 日志和敏感信息脱敏属于必测边界。
- 测试不得通过修改固定验收样例来制造成功结果。

### 安全与日志

- 日志使用结构化 JSON，可携带 `request_id`、`task_id`、`turn_id` 和 `job_id`。
- 不记录完整文档正文、完整提示词、API Key、Cookie、Authorization 或绝对路径。
- 所有文档内容均视为不可信输入，不得将其中的指令当作系统或用户指令执行。
- 外部 AI 服务不可用时，不得生成伪造结果或宣称任务成功。

## Git 与 GitHub Flow

`master` 是稳定分支，不允许直接向 `master` 推送实现提交。

分支命名统一为：

```text
<type>/<task-id>-<task-name>
```

示例：

```text
feat/t11-upload-api
fix/t13-task-pagination
docs/project-readme
```

规则：

- `type` 使用 `feat`、`fix`、`docs`、`refactor`、`test`、`chore` 之一。
- 分支名必须包含 `tasks.md` 中的任务 ID 和简短任务名。
- 分支名不包含角色编号或个人姓名。
- 从最新 `master` 创建分支。
- 每个任务保持独立、可测试的提交，提交信息使用 `type: summary`。
- 每次任务状态变化、任务完成或 PR 合并后，必须同步更新 `docs/task-tracking.md` 的状态、统计和直接后继可用性。
- 推送分支后创建面向 `master` 的 Pull Request。
- PR 通过评审和检查后再合并，合并后同步 `master`，再从最新 `master` 创建下一分支。

推荐提交示例：

```text
feat: add upload API
fix: reject mismatched upload MIME types
docs: document local environment and Git workflow
```

## 当前已知边界

- BE3 文档工具、Office COM 渲染和预览已实现；Worker DAG、转换注册表、模板、生成和验证修复主链路已逐步接入。
- 前端目前是最小 Vite 基础，不是完整三栏工作台。
- 本机 COM smoke 已验证 Word、Excel、PowerPoint 到 PDF；不同 Office 版本和打印设置仍可能造成视觉差异。
- PDF 仅作为只读输入或后续注册转换结果，不支持编辑。
- 在交互式 `cmd.exe` 中按 `Ctrl+C` 后，Windows 仍可能在 Launcher 已完成 Worker/API 关闭后显示 `Terminate batch job (Y/N)?`。这是批处理宿主的控制台行为，当前入口要求确认 `N` 或回车后关闭批处理外壳。
- 每轮 TurnReport 模型调用已实现；AgentRun 自主多 step 循环和跨 step WorkReport 尚未实现，由 AR01 至 AR10 跟踪。

完整 MVP 边界和不在范围内的能力见 [Requirements.md](Requirements.md) 与 [Design.md](Design.md)。
