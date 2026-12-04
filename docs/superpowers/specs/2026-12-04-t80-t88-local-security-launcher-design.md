# T80/T88 Local Security and Windows Launcher Design

| 项目项 | 内容 |
|---|---|
| 文档版本 | 1.0 |
| 日期 | 2026-12-04 |
| 负责人 | BE1 |
| 上游文档 | `Requirements.md` v1.1、`Design.md` v1.1、`tasks.md` v1.0 |
| 覆盖任务 | T80、T88 |
| 代码边界 | `backend/app/api/`、`backend/app/infrastructure/`、`backend/app/worker/`、`backend/app/launcher.py`、`frontend/src/lib/api/`、`frontend/src/main.tsx`、`start.cmd` |

## 1. 目标与非目标

T80 把 `Design.md` 8.6 的本地访问安全落地为统一 HTTP 安全边界：

1. 默认只接受回环地址访问。
2. 不在 API 中启用宽泛 CORS。
3. 页面首次加载时取得随机本地会话 Cookie。
4. 状态变更请求必须同时通过 Host、Origin、Cookie 和自定义请求头校验。
5. 所有响应带 CSP、禁止 MIME 嗅探、禁止 iframe 和限制 Referrer 的安全头。

T88 提供 Windows 单入口运行方式：

1. 一个用户可见入口完成环境检查、迁移、Worker 启动、API 启动、健康检查和浏览器打开。
2. Worker 和 API 使用独立进程，按 Worker 到 API 的顺序启动。
3. 退出时先停止 Worker，再停止 API，并清理 Office 自动化进程。
4. 交付入口由 FastAPI 同源托管 `frontend/dist`，支持 SPA 深层路由。

非目标：

- 不实现局域网或多用户部署模式。
- 不引入 OAuth、用户账户、HTTPS 证书管理或反向代理配置。
- 不改变现有下载、预览和删除接口的 UUID 契约。
- 不在 T80 中补齐 T81/T82 的文件解析安全。
- 不把 Windows COM smoke test 伪装成普通 Linux CI 结果。

## 2. 关键决定

### 2.1 生产默认安全，测试可显式关闭

`create_app()` 默认启用本地安全中间件，模块级 `app = create_app()` 因此天然安全。与安全无关的既有单元测试可在构造测试应用时显式传入 `enable_local_security=False`，避免测试夹具重复模拟浏览器 Cookie 流程。

安全专项测试和 Playwright 端到端测试必须启用安全层。关闭开关只用于隔离非安全用例的测试边界，不作为运行时配置暴露给最终用户。

### 2.2 Cookie 由安全 GET 初始化，不增加专用登录接口

FastAPI 守护的首页、`/health`、任务列表等安全 GET 响应负责下发会话 Cookie。前端在 React 首次渲染前请求 `/health` 完成初始化；失败时显示可见错误页和重试按钮。

这样既满足“页面首次从同源加载时设置 Cookie”，也兼容 Vite 开发代理，不需要新增登录、令牌交换或专用握手 API。

### 2.3 Origin 使用精确白名单

状态变更请求的 Origin 必须属于：

- 当前 API 的同源 Origin。
- `DOC_AGENT_ALLOWED_ORIGINS` 中以逗号分隔的显式 Origin。

开发环境在 `.env.example` 和 README 中给出 Vite 地址；Playwright 使用独立端口时显式配置自己的 Origin。不使用 `allow_origin_regex=".*"`，不返回 `Access-Control-Allow-Origin`。

### 2.4 独立进程由 Python 监督器管理

T88 使用 Python 监督器启动两个子进程：

```text
start.cmd
  -> uv run python -m app.launcher
       -> python -m app.worker.main
       -> python -m uvicorn app.api.main:app
```

监督器负责进程组、启动顺序、健康检查、退出顺序和错误可见性。Worker 或 API 任一进程失败都视为启动失败，避免出现“页面能打开但后台不工作”的假成功。

### 2.5 模型配置缺失时 Worker 保持可诊断

Worker 启动时若模型配置完整，则使用 `OpenAICompatGateway`；若配置缺失或无效，则使用一个始终抛出 `MODEL_UNAVAILABLE` 的网关。Worker 进程保持运行，任务明确失败并记录稳定错误码，不生成伪造结果，也不因缺少密钥而静默退出。

## 3. 配置契约

`AppSettings` 增加以下配置：

| 变量 | 默认值 | 约束 |
|---|---|---|
| `DOC_AGENT_API_HOST` | `127.0.0.1` | 安全层只接受回环 Host；默认监听地址必须为回环地址 |
| `DOC_AGENT_API_PORT` | `8000` | 1 至 65535 |
| `DOC_AGENT_FRONTEND_DIST` | `frontend/dist` | 相对路径按仓库根目录解析，必须位于仓库根目录内 |
| `DOC_AGENT_ALLOWED_ORIGINS` | 空 | 逗号分隔的完整 Origin；只允许 `http` 回环地址或显式 HTTPS 地址 |

配置错误必须在应用创建或启动器预检阶段以明确中文错误终止，不得回退到非本机监听或宽泛来源。

## 4. T80 本地安全设计

### 4.1 模块结构

新增 `backend/app/api/security.py`：

```text
LocalSecurityConfig
LocalSecurityMiddleware
create_session_token()
_allowed_host()
_allowed_origin()
_is_state_changing()
SECURITY_HEADERS
```

`create_app()` 负责创建配置和进程级随机会话令牌，并把安全中间件安装到路由之前。

### 4.2 Host 校验

除健康检查探针所需的本机 Host 外，不提供旁路。

允许的 Host：

- `127.0.0.1` 和 `127.0.0.1:<api_port>`
- `localhost` 和 `localhost:<api_port>`
- `[::1]` 和 `[::1]:<api_port>`

省略端口时按 HTTP 默认端口 `80` 规范化，因此裸回环 Host 只在 `DOC_AGENT_API_PORT=80` 时有效。

拒绝：

- 空 Host。
- `0.0.0.0`、具体局域网 IP、公网 IP 或任意域名。
- `localhost.evil.example` 等后缀伪装。
- 非标准端口但伪装成回环域名。

Host 校验在鉴权之前执行，失败返回 403 `LOCAL_ACCESS_FORBIDDEN`。

### 4.3 会话 Cookie

应用进程启动时使用 `secrets.token_urlsafe(32)` 生成令牌，只保存在进程内存。

Cookie 属性：

```text
doc_agent_session=<random>
Path=/
HttpOnly
SameSite=Strict
```

不在 HTTP 本地回环环境设置 `Secure`，否则浏览器不会回传。Cookie 不设置持久过期时间，关闭浏览器会话后失效。安全 GET 在 Cookie 缺失或不匹配时重新下发当前令牌。

### 4.4 状态变更请求校验

`POST`、`PUT`、`PATCH`、`DELETE` 被视为状态变更请求。校验顺序如下：

1. Host 合法。
2. `Origin` 存在且属于精确白名单。
3. `doc_agent_session` Cookie 存在并与进程令牌常量时间相等。
4. `X-Doc-Agent-Request` 精确等于 `1`。

任一失败返回 403 `LOCAL_ACCESS_FORBIDDEN`，统一错误结构包含 `request_id`，但不得在错误详情中回显 Cookie 值、来源列表或令牌。

`GET`、`HEAD` 和 `OPTIONS` 不要求 Origin、Cookie 和自定义请求头。服务端不启用 CORS 中间件，浏览器跨源状态变更不会获得许可。

### 4.5 前端初始化与会话

新增前端启动初始化：

- `main.tsx` 在挂载 React 之前请求 `/health`，使用 `credentials: "same-origin"`。
- 成功后保留 Cookie 并正常挂载应用。
- HTTP 非 200、网络错误或不合法响应时显示独立错误页，提供“重试”按钮。
- 现有 API 客户端继续为所有请求携带 `X-Doc-Agent-Request: 1` 和 `credentials: "same-origin"`。
- EventSource 继续使用 `withCredentials: true`；SSE 是 GET，不要求自定义请求头。

### 4.6 安全响应头

所有响应增加：

```text
Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'
X-Content-Type-Options: nosniff
X-Frame-Options: DENY
Referrer-Policy: no-referrer
Permissions-Policy: camera=(), microphone=(), geolocation=()
Cross-Origin-Opener-Policy: same-origin
```

API 和 HTML 响应使用 `Cache-Control: no-store`。带内容哈希的静态资源允许长期缓存。安全中间件不得覆盖下载响应的 `Content-Disposition`、ETag 或媒体类型。

所有非资源响应，包括 403、404 和未处理异常产生的 500，都必须经过安全最终处理并带 `X-Request-ID`、CSP 和其他安全头。只有成功的 `/assets/*` 响应保留不可变缓存头。

### 4.7 错误码

新增 `LOCAL_ACCESS_FORBIDDEN`。错误响应继续使用现有 `ErrorResponse`，状态码为 403，`details` 为空或只包含稳定分类值，不包含请求凭据。

## 5. T88 Windows 单入口设计

### 5.1 模块结构

新增：

```text
backend/app/launcher.py       # 监督器、预检、迁移、健康检查、浏览器打开
backend/app/worker/main.py    # 生产 Worker 入口
start.cmd                     # 用户可见单入口
```

`start.cmd` 使用 `uv run python -m app.launcher`，失败时保留窗口并显示退出码。脚本不接受额外终端操作要求。

### 5.2 启动顺序

监督器严格执行：

1. 校验 Python 3.11.x。
2. 加载 `AppSettings`，校验数据目录和监听配置。
3. 检查 `frontend/dist/index.html` 是否存在。
4. 检查 Office 注册状态。不可用时显示警告，但允许不依赖 Office 的能力继续启动。
5. 对 SQLite 执行 Alembic `upgrade head`。
6. 启动 Worker 子进程并创建独立进程组。
7. 启动 FastAPI 子进程并创建独立进程组。
8. 轮询 `http://127.0.0.1:<port>/health`，直到 `status=ok` 或超时。
9. 健康后打开浏览器。

API 继续保留启动时迁移版本检查，防止有人绕过启动器直接运行 API。

### 5.3 Worker 进程

`app.worker.main` 负责：

1. 加载 `AppSettings`。
2. 创建数据库引擎与会话工厂。
3. 根据环境创建真实模型网关或不可用网关。
4. 注入现有 `ReadJobExecutor`。
5. 运行 `WorkerRunner.run_forever()`。
6. 响应退出信号，停止领取新任务并清理 Office 自动化进程。

Worker 不托管 HTTP，不修改安全设置，不共享 API 进程内存状态。

### 5.4 进程监控与退出

监督器使用 `subprocess.Popen`，Windows 下为子进程创建 `CREATE_NEW_PROCESS_GROUP`。

运行期间：

- Worker 提前退出：显示 Worker 退出码，停止 API，退出非零。
- API 提前退出：显示 API 退出码，停止 Worker，退出非零。
- 用户 Ctrl+C：先向 Worker 发送优雅停止信号，等待超时后强制终止。
- Worker 停止后向 API 发送优雅停止信号，等待超时后强制终止。
- Worker 和 API 的强制终止使用各自 PID 的进程树终止，覆盖其拥有的 Office/PowerShell 后代。
- Office COM 可能由 `svchost.exe` 托管，因此 Launcher 管理的 Office 清理不能只依赖 PowerShell 进程树。
- 每次受管 COM 操作开始前记录当前自动化 Office PID；超时或失败后只终止相对基线新增的自动化 PID 根节点及其后代。
- 受管路径的 Office 进程发现覆盖 Microsoft Office 和 WPS 自动化映像，且发现失败时在启动 COM 前失败关闭。
- Launcher 管理的路径不得按 Word、Excel、PowerPoint 可执行文件名扫描并终止其他自动化会话。

Worker 和 API 的顺序清理共用同一个硬截止时间，不允许退出过程无限挂起。

### 5.5 健康检查失败

健康检查失败时：

- 不打开浏览器。
- 打印失败阶段、URL、最后一个 HTTP 状态或网络错误。
- 停止 API 和 Worker。
- `start.cmd` 暂停窗口，保证用户能看到错误。

监督器和 HTTP 探针通过依赖注入实现，测试不启动真实服务或浏览器。

### 5.6 FastAPI 托管前端

FastAPI 在注册全部 `/api/v1`、`/health` 和 OpenAPI 路由后挂载前端。安全启用时不注册 `/docs` 和 `/redoc`，只保留 `/api/v1/openapi.json`：

- `/assets/*` 从 `frontend/dist/assets` 提供带哈希静态文件。
- `/`、`/tasks/*`、`/privacy` 返回 `frontend/dist/index.html`。
- 未知 `/api/*` 返回 404，不返回 SPA HTML。
- 不存在的静态文件返回 404，不回退到 index。
- 解析后的静态路径必须位于 `frontend_dist` 内。

开发模式仍可使用 Vite；静态托管只在构建产物存在时注册。

### 5.7 Windows 二进制夹具兼容

将 `.gitattributes` 中的模板文件扩展名修正为二进制处理，至少覆盖 DOCX、XLSX、PPTX。该修正防止 Windows checkout 把 Office ZIP 容器中的换行字节转成 CRLF，避免启动器验收前固定夹具哈希失真。

## 6. 测试设计

### 6.1 T80 后端

| 测试 | 断言 |
|---|---|
| 合法 Host | 回环 Host 和配置端口可访问 |
| 非法 Host | 公网 IP、局域网 IP、域名和伪装域名返回 403 |
| Cookie 初始化 | 安全 GET 返回 HttpOnly、SameSite=Strict Cookie |
| Cookie 校验 | 缺失、过期和不匹配 Cookie 的状态变更返回 403 |
| Origin 校验 | 缺失、非本机、未授权和非精确 Origin 返回 403 |
| 请求头校验 | 缺失或错误 `X-Doc-Agent-Request` 返回 403 |
| 合法状态变更 | 正确 Cookie、Origin 和请求头可以完成上传/建任务请求 |
| 安全响应头 | API、错误、下载和 HTML 都带 CSP、nosniff、DENY |
| 异常最终处理 | 未处理 500 仍带结构化错误、请求 ID、CSP 和安全头 |
| 无宽泛 CORS | 响应不含 `Access-Control-Allow-Origin: *` |
| UUID 路径 | 下载和预览不接收文件名或路径参数 |

### 6.2 T80 前端

- 启动时先请求 `/health`。
- 健康检查成功后挂载应用。
- 健康检查失败显示可见错误和重试入口。
- 所有 fetch 保持 `credentials: "same-origin"` 和保护请求头。
- EventSource 保持 `withCredentials: true`。

### 6.3 T88

| 测试 | 断言 |
|---|---|
| 启动顺序 | 迁移、Worker、API、健康检查、浏览器严格按序 |
| Worker 提前退出 | 不打开浏览器，停止 API，返回非零 |
| API 提前退出 | 停止 Worker，返回非零 |
| 健康超时 | 显示可诊断错误并清理全部子进程 |
| 正常退出 | 先停 Worker 后停 API，并在统一截止时间内处理拥有的进程树 |
| 强制退出 | 对 Worker/API 使用 `/T` 进程树终止，不扫描无关 Office 进程 |
| Office 归属 | 托管在进程树外的新 Office PID 被终止，操作前已存在的自动化 PID 保留 |
| 前端引用 | `index.html` 的每个同源脚本、样式和 module preload 都存在 |
| 缺失前端构建 | 启动前失败并给出 `pnpm --dir frontend build` 提示 |
| 静态首页 | `/` 返回 index |
| SPA 深层路由 | `/tasks/{id}`、`/privacy` 返回 index |
| 静态资产 | `/assets/*` 返回正确文件与缓存头 |
| 未知 API | `/api/v1/missing` 返回 404，不返回 index |
| 路径守卫 | `../` 和跨目录静态请求被拒绝 |
| Worker 网关选择 | 完整配置使用真实网关；缺失配置使用 `MODEL_UNAVAILABLE` 网关 |

### 6.4 端到端

Playwright E2E 启用安全层：

- Vite 请求配置允许的 Origin。
- 浏览器通过 `/health` 取得 Cookie。
- 上传、创建任务、删除和 SSE 流程在安全模式下通过。

Windows 启动器真实 smoke test 作为独立 Windows 任务执行，不纳入 Linux CI 的替代证明。

## 7. 验收映射

| 验收项 | 证据 |
|---|---|
| `tasks.md` T80：非本机 Host/Origin 和缺少保护头返回 403 | `test_local_security.py` |
| `tasks.md` T80：无宽泛 CORS | 安全头与响应头测试 |
| `tasks.md` T80：UUID 下载 | 现有下载测试加安全模式集成测试 |
| `tasks.md` T88：启动顺序 Worker -> API | `test_launcher.py` |
| `tasks.md` T88：健康检查失败可见 | 监督器错误与前端初始化错误页测试 |
| `tasks.md` T88：退出清理 Worker 和 Office | 监督器顺序与清理注入测试 |
| AC-020 | 安全模式下路径/UUID 守卫测试 |

## 8. 完成标准

- [x] `uv run ruff check .` 通过。
- [x] `uv run pyright backend app scripts` 零错误。
- [x] `uv run pytest backend/tests` 全绿。
- [x] `uv run alembic check` 无差异。
- [x] `pnpm --dir frontend lint` 通过。
- [x] `pnpm --dir frontend typecheck` 通过。
- [x] `pnpm --dir frontend test` 通过。
- [x] `pnpm --dir frontend build` 通过。
- [x] 契约生成检查无漂移。
- [x] Playwright 在启用安全层时通过。
- [x] `docs/task-tracking.md` 将 T80、T88 更新为待评审。
- [x] PR #51 通过 GitHub Actions 后请求评审。

## 9. 风险与边界

- Windows 的 Cookie 和回环 Host 行为以 Chromium/Edge 为主；不使用 Secure Cookie 是本地 HTTP 的明确取舍。
- `localhost` 可能解析到 IPv4 或 IPv6，安全层同时接受 `127.0.0.1`、`localhost` 和 `::1`。
- 如果用户通过其他端口访问前端，必须把该 Origin 加入显式白名单，避免任意本机网页借用 Cookie。
- Launcher 只终止 Worker/API 进程树后代，以及相对每次 COM 操作基线新增的自动化 Office PID，不按可执行文件名扫描无关自动化进程。
- 静态前端构建缺失被视为交付配置错误；开发模式继续使用 Vite，不依赖 FastAPI 静态托管。
- 交互式 `cmd.exe` 宿主在 Ctrl+C 后可能显示 `Terminate batch job (Y/N)?`；Launcher 的 Worker/API 清理已经完成，批处理宿主的提示作为 Windows UX 残余限制记录。
