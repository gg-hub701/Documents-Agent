# T80/T88 Local Security and Windows Launcher Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver a secure loopback-only application boundary and a single-entry Windows launcher that starts Worker before FastAPI, serves the production frontend, reports failures visibly, and shuts down child processes in order.

**Architecture:** Add a local-security policy and middleware around the existing FastAPI application, bootstrap its session cookie before React mounts, and serve the Vite build through FastAPI after all API routes. Add a Worker production entrypoint and a Python process supervisor invoked by `start.cmd`; the supervisor performs migration, launches isolated Worker/API process groups, polls `/health`, opens the browser, and stops children in reverse order.

**Tech Stack:** Python 3.11, FastAPI, Starlette middleware, SQLAlchemy/Alembic, Uvicorn, pytest, React/TypeScript/Vitest, Playwright, PowerShell/cmd.exe.

**Spec:** `docs/superpowers/specs/2026-12-04-t80-t88-local-security-launcher-design.md`

## Global Constraints

- Target Windows 10/11 with Python 3.11.x, Node.js 20+, and pnpm 11 or compatible.
- Default runtime binds only to loopback; accepted Hosts are `127.0.0.1`, `localhost`, and `::1` with the configured API port.
- Do not add permissive CORS, `Access-Control-Allow-Origin: *`, or wildcard Origin matching.
- State-changing HTTP methods are exactly `POST`, `PUT`, `PATCH`, and `DELETE`.
- Session cookies are `HttpOnly`, `SameSite=Strict`, `Path=/`, and not persistent.
- The protected request header name/value are `X-Doc-Agent-Request: 1`.
- Production `create_app()` enables local security by default.
- Security-disabled test applications are allowed only for tests not exercising the security boundary.
- Worker and API run in separate process groups.
- Startup order is migration, Worker, API, health check, browser.
- Shutdown order is Worker, API, with each launcher-owned process tree bounded by one overall cleanup deadline. Managed shutdown does not scan Office executables globally.
- Unknown `/api/*` routes never return SPA HTML.
- Every behavior change follows red-green-refactor TDD.
- Branch names use type prefix plus task names and do not contain a role name.
- `docs/task-tracking.md` is updated before the T80/T88 PR.

---

### Task 1: Security Settings and Local Request Boundary

**Files:**

- Create: `backend/app/api/security.py`
- Modify: `backend/app/settings.py`
- Modify: `backend/app/api/errors.py`
- Modify: `backend/app/api/main.py`
- Modify: `backend/tests/test_settings.py`
- Create: `backend/tests/test_local_security.py`
- Modify: `backend/tests/test_api.py`
- Modify: `backend/tests/test_capabilities_api.py`
- Modify: `backend/tests/test_delivery_api.py`
- Modify: `backend/tests/test_office_preview_integration.py`
- Modify: `backend/tests/test_preview_api.py`
- Modify: `backend/tests/test_runtime_health.py`
- Modify: `backend/tests/test_sse_events.py`
- Modify: `backend/tests/test_startup_recovery.py`
- Modify: `backend/tests/test_tasks_api.py`
- Modify: `backend/tests/test_uploads_api.py`
- Modify: `.gitattributes`

**Interfaces:**

- Consumes: Existing `AppSettings.from_env()`, `create_app()`, `ErrorResponse`, and `install_exception_handlers()`.
- Produces: `LocalSecurityPolicy(api_port: int, allowed_origins: frozenset[str], session_token: str)` and `LocalSecurityMiddleware(app: ASGIApp, *, policy: LocalSecurityPolicy)`.
- Produces: `create_app(..., enable_local_security: bool = True) -> FastAPI`.
- Produces settings fields `api_host: str`, `api_port: int`, `frontend_dist: Path`, and `allowed_origins: tuple[str, ...]`.
- Produces `ErrorCode.LOCAL_ACCESS_FORBIDDEN`.

- [ ] **Step 1: Write failing settings tests**

Append these tests to `backend/tests/test_settings.py`:

```python
def test_settings_parse_launcher_and_security_defaults(tmp_path: Path) -> None:
    settings = AppSettings.from_env(env={}, cwd=tmp_path)

    assert settings.api_host == "127.0.0.1"
    assert settings.api_port == 8000
    assert settings.frontend_dist == (tmp_path / "frontend" / "dist").resolve()
    assert settings.allowed_origins == ()


def test_settings_reject_non_loopback_api_host(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError):
        AppSettings.from_env(
            env={"DOC_AGENT_API_HOST": "0.0.0.0"},
            cwd=tmp_path,
        )


def test_settings_parse_exact_allowed_origins(tmp_path: Path) -> None:
    settings = AppSettings.from_env(
        env={
            "DOC_AGENT_ALLOWED_ORIGINS": (
                "http://127.0.0.1:5173,http://localhost:15173"
            )
        },
        cwd=tmp_path,
    )

    assert settings.allowed_origins == (
        "http://127.0.0.1:5173",
        "http://localhost:15173",
    )


def test_settings_reject_allowed_origin_with_path(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError):
        AppSettings.from_env(
            env={"DOC_AGENT_ALLOWED_ORIGINS": "http://127.0.0.1:5173/tasks"},
            cwd=tmp_path,
        )
```

- [ ] **Step 2: Run settings tests and verify failure**

Run: `uv run pytest backend/tests/test_settings.py -q`

Expected: FAIL because `AppSettings` has no `api_host`, `allowed_origins`, or `frontend_dist`.

- [ ] **Step 3: Write failing local-security tests**

Create `backend/tests/test_local_security.py`:

```python
# pyright: basic

from pathlib import Path

from alembic import command
from alembic.config import Config
from app.api.main import create_app
from app.api.schemas.common import OfficeHealth
from app.settings import AppSettings
from fastapi.testclient import TestClient

LOCAL_ORIGIN = "http://127.0.0.1:8000"
DEV_ORIGIN = "http://127.0.0.1:5173"


def secure_app(tmp_path: Path):
    settings = AppSettings.from_env(
        env={
            "DOC_AGENT_DATA_DIR": str(tmp_path),
            "DOC_AGENT_ALLOWED_ORIGINS": DEV_ORIGIN,
        },
        cwd=tmp_path,
    )
    config = Config("alembic.ini")
    config.set_main_option("script_location", "backend/migrations")
    config.set_main_option(
        "sqlalchemy.url",
        f"sqlite+pysqlite:///{settings.database_path.as_posix()}",
    )
    command.upgrade(config, "head")
    return create_app(
        settings=settings,
        office_probe=lambda: OfficeHealth(status="unavailable", detail=None),
    )


def test_secure_get_bootstraps_strict_http_only_cookie(tmp_path: Path) -> None:
    with TestClient(secure_app(tmp_path), base_url=LOCAL_ORIGIN) as client:
        response = client.get("/health")

    assert response.status_code == 200
    cookie = response.headers["set-cookie"]
    assert "doc_agent_session=" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=strict" in cookie.lower()
    assert "Secure" not in cookie


def test_security_rejects_non_local_host(tmp_path: Path) -> None:
    with TestClient(secure_app(tmp_path), base_url=LOCAL_ORIGIN) as client:
        response = client.get("/health", headers={"Host": "evil.example"})

    assert response.status_code == 403
    assert response.json()["code"] == "LOCAL_ACCESS_FORBIDDEN"
    assert response.headers["X-Request-ID"]
    assert response.headers["Content-Security-Policy"]


def test_mutating_request_requires_origin_cookie_and_header(tmp_path: Path) -> None:
    with TestClient(secure_app(tmp_path), base_url=LOCAL_ORIGIN) as client:
        assert client.get("/health").status_code == 200
        client.cookies.clear()
        missing_cookie = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "安全测试"},
            headers={
                "Origin": LOCAL_ORIGIN,
                "X-Doc-Agent-Request": "1",
            },
        )
        assert client.get("/health").status_code == 200
        missing_header = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "安全测试"},
            headers={"Origin": LOCAL_ORIGIN},
        )
        missing_origin = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "安全测试"},
            headers={
                "Origin": "",
                "X-Doc-Agent-Request": "1",
            },
        )
        bad_origin = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "安全测试"},
            headers={
                "Origin": "https://evil.example",
                "X-Doc-Agent-Request": "1",
            },
        )

    assert missing_cookie.status_code == 403
    assert missing_header.status_code == 403
    assert missing_origin.status_code == 403
    assert bad_origin.status_code == 403


def test_mutating_request_accepts_exact_allowed_origin(tmp_path: Path) -> None:
    with TestClient(secure_app(tmp_path), base_url=LOCAL_ORIGIN) as client:
        assert client.get("/health").status_code == 200
        response = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "创建安全任务"},
            headers={
                "Origin": DEV_ORIGIN,
                "X-Doc-Agent-Request": "1",
            },
        )

    assert response.status_code == 202


def test_security_headers_and_no_wildcard_cors(tmp_path: Path) -> None:
    with TestClient(secure_app(tmp_path), base_url=LOCAL_ORIGIN) as client:
        response = client.get("/health")

    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in response.headers[
        "Content-Security-Policy"
    ]
    assert "access-control-allow-origin" not in response.headers
    assert response.headers["Cache-Control"] == "no-store"
```

- [ ] **Step 4: Run local-security tests and verify failure**

Run: `uv run pytest backend/tests/test_local_security.py -q`

Expected: FAIL because `create_app()` has no local-security middleware and unknown `LOCAL_ACCESS_FORBIDDEN`.

- [ ] **Step 5: Implement settings parsing**

In `backend/app/settings.py`, add helpers for port and Origin parsing:

```python
def _port(source: Mapping[str, str], name: str, default: int) -> int:
    value = _positive_int(source, name, default)
    if value > 65535:
        raise ConfigurationError(f"{name} 必须小于等于 65535")
    return value


def _loopback_host(raw: str) -> str:
    host = raw.strip().lower()
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ConfigurationError("DOC_AGENT_API_HOST 只允许回环地址")
    return host


def _allowed_origins(raw: str) -> tuple[str, ...]:
    if not raw.strip():
        return ()
    origins: list[str] = []
    for item in raw.split(","):
        candidate = item.strip()
        parsed = urlsplit(candidate)
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.hostname is None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ConfigurationError("DOC_AGENT_ALLOWED_ORIGINS 包含无效 Origin")
        if parsed.scheme == "http" and parsed.hostname not in {
            "127.0.0.1",
            "localhost",
            "::1",
        }:
            raise ConfigurationError("明文 HTTP Origin 只允许回环地址")
        origins.append(candidate.rstrip("/"))
    return tuple(dict.fromkeys(origins))
```

Add fields to `AppSettings` and parse them in `from_env()`:

```python
api_host: str
api_port: int
frontend_dist: Path
allowed_origins: tuple[str, ...]
```

```python
frontend_value = Path(source.get("DOC_AGENT_FRONTEND_DIST", "frontend/dist"))
if not frontend_value.is_absolute():
    frontend_value = working_directory / frontend_value
frontend_dist = ensure_within(working_directory, frontend_value.resolve())
```

```python
api_host=_loopback_host(source.get("DOC_AGENT_API_HOST", "127.0.0.1")),
api_port=_port(source, "DOC_AGENT_API_PORT", 8000),
frontend_dist=frontend_dist,
allowed_origins=_allowed_origins(
    source.get("DOC_AGENT_ALLOWED_ORIGINS", "")
),
```

- [ ] **Step 6: Implement security policy and middleware**

Create `backend/app/api/security.py` with these public interfaces:

```python
from __future__ import annotations

import secrets
from dataclasses import dataclass
from urllib.parse import urlsplit

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response
from starlette.types import ASGIApp

from app.api.errors import ErrorCode, error_response

SESSION_COOKIE = "doc_agent_session"
REQUEST_HEADER = "X-Doc-Agent-Request"
STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def create_session_token() -> str:
    return secrets.token_urlsafe(32)


@dataclass(frozen=True, slots=True)
class LocalSecurityPolicy:
    api_port: int
    allowed_origins: frozenset[str]
    session_token: str

    def host_is_allowed(self, host_header: str | None) -> bool:
        ...

    def origin_is_allowed(self, request: Request) -> bool:
        ...

    def cookie_is_valid(self, request: Request) -> bool:
        ...
```

Implement `host_is_allowed()` by parsing `urlsplit(f"//{host_header}")`, requiring the hostname to be `127.0.0.1`, `localhost`, or `::1`, and requiring the effective port to equal `api_port`. Implement `origin_is_allowed()` by accepting the request same-origin plus `allowed_origins`, stripping a trailing slash from both sides and using exact equality.

Implement middleware:

```python
class LocalSecurityMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp, *, policy: LocalSecurityPolicy) -> None:
        super().__init__(app)
        self._policy = policy

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        if not self._policy.host_is_allowed(request.headers.get("host")):
            response = error_response(
                request,
                status_code=403,
                code=ErrorCode.LOCAL_ACCESS_FORBIDDEN,
                message="仅允许本机访问",
            )
            apply_security_headers(response)
            return response
        if request.method in STATE_CHANGING_METHODS:
            if (
                not self._policy.origin_is_allowed(request)
                or not self._policy.cookie_is_valid(request)
                or request.headers.get(REQUEST_HEADER) != "1"
            ):
                response = error_response(
                    request,
                    status_code=403,
                    code=ErrorCode.LOCAL_ACCESS_FORBIDDEN,
                    message="请求缺少本地保护凭据",
                )
                apply_security_headers(response)
                return response
        response = await call_next(request)
        apply_security_headers(response)
        if request.url.path == "/health" or request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        if request.method in SAFE_METHODS and not self._policy.cookie_is_valid(
            request
        ):
            response.set_cookie(
                SESSION_COOKIE,
                self._policy.session_token,
                httponly=True,
                samesite="strict",
                path="/",
            )
        return response
```

Use this exact header set in `apply_security_headers()`:

```python
response.headers.setdefault(
    "Content-Security-Policy",
    "default-src 'self'; script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
    "font-src 'self' data:; connect-src 'self'; object-src 'none'; "
    "base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
)
response.headers.setdefault("X-Content-Type-Options", "nosniff")
response.headers.setdefault("X-Frame-Options", "DENY")
response.headers.setdefault("Referrer-Policy", "no-referrer")
response.headers.setdefault(
    "Permissions-Policy",
    "camera=(), microphone=(), geolocation=()",
)
response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
if response.headers.get("content-type", "").startswith("text/html"):
    response.headers["Cache-Control"] = "no-store"
```

- [ ] **Step 7: Expose the unified error builder and error code**

In `backend/app/api/errors.py`, rename `_error_response` to public `error_response` and update internal callers.

Add:

```python
LOCAL_ACCESS_FORBIDDEN = "LOCAL_ACCESS_FORBIDDEN"
```

- [ ] **Step 8: Install the middleware in application creation**

Update `backend/app/api/main.py`:

```python
from app.api.security import (
    LocalSecurityMiddleware,
    LocalSecurityPolicy,
    create_session_token,
)

def create_app(
    *,
    settings: AppSettings | None = None,
    office_probe: Callable[[], OfficeHealth] | None = None,
    office_gate: OfficePreviewRenderer | None = None,
    enable_local_security: bool = True,
) -> FastAPI:
    ...
```

After `install_exception_handlers(application)`, add:

```python
if enable_local_security:
    application.add_middleware(
        LocalSecurityMiddleware,
        policy=LocalSecurityPolicy(
            api_port=resolved_settings.api_port,
            allowed_origins=frozenset(
                {
                    *resolved_settings.allowed_origins,
                    (
                        f"http://127.0.0.1:{resolved_settings.api_port}"
                    ),
                    (
                        f"http://localhost:{resolved_settings.api_port}"
                    ),
                }
            ),
            session_token=create_session_token(),
        ),
    )
```

Keep `app = create_app()` security-enabled.

- [ ] **Step 9: Disable local security only in existing non-security test app factories**

Add `enable_local_security=False` to every `create_app()` call in these test files:

```text
backend/tests/test_api.py
backend/tests/test_capabilities_api.py
backend/tests/test_delivery_api.py
backend/tests/test_office_preview_integration.py
backend/tests/test_preview_api.py
backend/tests/test_runtime_health.py
backend/tests/test_sse_events.py
backend/tests/test_startup_recovery.py
backend/tests/test_tasks_api.py
backend/tests/test_uploads_api.py
```

Do not disable security in `backend/tests/test_local_security.py`.

- [ ] **Step 10: Fix Office fixture binary attributes**

Change `.gitattributes` to:

```text
data/fixture/** text eol=lf
data/fixture/samples/** -text
data/fixture/templates/*.docx binary
data/fixture/templates/*.xlsx binary
data/fixture/templates/*.pptx binary
```

Run:

```powershell
.\data\fixture\verify.ps1
```

Expected: all fixture hashes pass and `git status` no longer reports the XLSX template as modified after restoring the exact blob.

- [ ] **Step 11: Run focused tests**

Run:

```powershell
uv run pytest backend/tests/test_settings.py backend/tests/test_local_security.py -q
uv run pytest backend/tests/test_api.py backend/tests/test_tasks_api.py backend/tests/test_uploads_api.py -q
```

Expected: PASS; the security tests prove 403 behavior and the existing API suites still pass with explicit security opt-out.

- [ ] **Step 12: Commit Task 1**

```powershell
git add .gitattributes backend/app/api/security.py backend/app/api/errors.py `
  backend/app/api/main.py backend/app/settings.py backend/tests
git commit -m "feat: enforce local request security"
```

---

### Task 2: Frontend Session Bootstrap and Secure E2E Configuration

**Files:**

- Create: `frontend/src/lib/api/securitySession.ts`
- Create: `frontend/src/lib/api/securitySession.test.ts`
- Create: `frontend/src/SecurityBootstrapError.tsx`
- Create: `frontend/src/SecurityBootstrapError.test.tsx`
- Modify: `frontend/src/main.tsx`
- Modify: `tests/support/start_e2e_api.py`
- Modify: `README.md`
- Modify: `.env.example`

**Interfaces:**

- Consumes: Security middleware from Task 1 and `/health`.
- Produces: `initializeSecuritySession(fetcher?: typeof fetch): Promise<void>`.
- Produces: `SecurityBootstrapError({ onRetry }: { onRetry: () => void })`.
- Produces E2E Origin `http://127.0.0.1:15173` in `DOC_AGENT_ALLOWED_ORIGINS`.

- [ ] **Step 1: Write failing security-session tests**

Create `frontend/src/lib/api/securitySession.test.ts`:

```typescript
import { describe, expect, it, vi } from 'vitest';

import {
  SecuritySessionError,
  initializeSecuritySession,
} from './securitySession';

describe('initializeSecuritySession', () => {
  it('loads health with same-origin credentials', async () => {
    const fetcher = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ status: 'ok' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    await initializeSecuritySession(fetcher);

    expect(fetcher).toHaveBeenCalledWith('/health', {
      credentials: 'same-origin',
      cache: 'no-store',
    });
  });

  it('throws a stable error when health is unavailable', async () => {
    const fetcher = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ status: 'error' }), {
        status: 503,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    await expect(initializeSecuritySession(fetcher)).rejects.toBeInstanceOf(
      SecuritySessionError,
    );
  });
});
```

- [ ] **Step 2: Run the test and verify failure**

Run: `pnpm --dir frontend test -- securitySession.test.ts`

Expected: FAIL because `securitySession.ts` does not exist.

- [ ] **Step 3: Add the visible bootstrap error test**

Create `frontend/src/SecurityBootstrapError.test.tsx`:

```tsx
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { SecurityBootstrapError } from './SecurityBootstrapError';

describe('SecurityBootstrapError', () => {
  it('shows a visible failure and retries', () => {
    const onRetry = vi.fn();
    render(<SecurityBootstrapError onRetry={onRetry} />);

    expect(screen.getByRole('alert')).toHaveTextContent(
      '本地服务连接失败',
    );
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(onRetry).toHaveBeenCalledOnce();
  });
});
```

Run: `pnpm --dir frontend test -- SecurityBootstrapError.test.tsx`

Expected: FAIL because the component does not exist.

- [ ] **Step 4: Implement security session and error component**

Create `frontend/src/lib/api/securitySession.ts`:

```typescript
export class SecuritySessionError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'SecuritySessionError';
  }
}

export async function initializeSecuritySession(
  fetcher: typeof fetch = fetch,
): Promise<void> {
  let response: Response;
  try {
    response = await fetcher('/health', {
      credentials: 'same-origin',
      cache: 'no-store',
    });
  } catch {
    throw new SecuritySessionError('本地健康检查请求失败');
  }
  if (!response.ok) {
    throw new SecuritySessionError(
      `本地服务健康检查失败 (${response.status})`,
    );
  }
  const body = (await response.json()) as { status?: string };
  if (body.status !== 'ok') {
    throw new SecuritySessionError('本地服务未处于可用状态');
  }
}
```

Create `frontend/src/SecurityBootstrapError.tsx` with a full-page alert and a button:

```tsx
import { Alert, Button } from 'antd';

export interface SecurityBootstrapErrorProps {
  onRetry: () => void;
}

export function SecurityBootstrapError({
  onRetry,
}: SecurityBootstrapErrorProps) {
  return (
    <main className="security-bootstrap-error" role="alert">
      <Alert
        type="error"
        showIcon
        message="本地服务连接失败"
        description="请确认启动器仍在运行，然后重试。"
        action={
          <Button type="primary" onClick={onRetry}>
            重试
          </Button>
        }
      />
    </main>
  );
}
```

- [ ] **Step 5: Bootstrap before mounting React**

Replace the direct render block in `frontend/src/main.tsx` with:

```tsx
import {
  initializeSecuritySession,
} from './lib/api/securitySession';
import { SecurityBootstrapError } from './SecurityBootstrapError';

const rootElement = document.getElementById('root');

if (rootElement === null) {
  throw new Error('Root element not found');
}

const root = createRoot(rootElement);

function renderApplication(): void {
  root.render(
    <StrictMode>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </StrictMode>,
  );
}

async function boot(): Promise<void> {
  try {
    await initializeSecuritySession();
    renderApplication();
  } catch {
    root.render(
      <SecurityBootstrapError
        onRetry={() => window.location.reload()}
      />,
    );
  }
}

void boot();
```

- [ ] **Step 6: Enable secure Playwright API traffic**

In `tests/support/start_e2e_api.py`, set this before importing `app.api.main`:

```python
os.environ["DOC_AGENT_ALLOWED_ORIGINS"] = "http://127.0.0.1:15173"
```

Keep the existing `DOC_AGENT_DATA_DIR` setup before `AppSettings.from_env()`.

- [ ] **Step 7: Update environment documentation**

Append to `.env.example`:

```text
DOC_AGENT_FRONTEND_DIST=frontend/dist
DOC_AGENT_ALLOWED_ORIGINS=http://127.0.0.1:5173
```

In `README.md`, document that the development API must be started with the Vite Origin allowed:

```powershell
$env:DOC_AGENT_ALLOWED_ORIGINS = "http://127.0.0.1:5173"
uv run uvicorn app.api.main:app --host 127.0.0.1 --port 8000 --reload
```

- [ ] **Step 8: Run frontend and secure integration tests**

Run:

```powershell
pnpm --dir frontend test -- securitySession.test.ts SecurityBootstrapError.test.tsx
pnpm --dir frontend typecheck
pnpm --dir tests test
```

Expected: PASS; browser obtains a Cookie from `/health`, and upload/create-task requests include the allowed Vite Origin and protection header.

- [ ] **Step 9: Commit Task 2**

```powershell
git add frontend/src/lib/api/securitySession.ts `
  frontend/src/lib/api/securitySession.test.ts `
  frontend/src/SecurityBootstrapError.tsx `
  frontend/src/SecurityBootstrapError.test.tsx `
  frontend/src/main.tsx tests/support/start_e2e_api.py `
  README.md .env.example
git commit -m "feat: bootstrap local session before frontend"
```

---

### Task 3: Production SPA Hosting

**Files:**

- Create: `backend/app/api/frontend.py`
- Modify: `backend/app/api/main.py`
- Create: `backend/tests/test_frontend_hosting.py`

**Interfaces:**

- Consumes: `AppSettings.frontend_dist: Path`.
- Produces: `install_frontend_hosting(app: FastAPI, dist_dir: Path) -> None`.
- Produces `ImmutableStaticFiles` behavior for `/assets/*` with `Cache-Control: public, max-age=31536000, immutable`.

- [ ] **Step 1: Write failing hosting tests**

Create `backend/tests/test_frontend_hosting.py`:

```python
# pyright: basic

from pathlib import Path

from alembic import command
from alembic.config import Config
from app.api.main import create_app
from app.api.schemas.common import OfficeHealth
from app.settings import AppSettings
from fastapi.testclient import TestClient


def hosted_app(tmp_path: Path):
    dist = tmp_path / "frontend" / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(
        "<!doctype html><div id=\"root\"></div>",
        encoding="utf-8",
    )
    (dist / "assets" / "app-123.js").write_text(
        "console.log('app')",
        encoding="utf-8",
    )
    settings = AppSettings.from_env(
        env={
            "DOC_AGENT_DATA_DIR": str(tmp_path / "data"),
            "DOC_AGENT_FRONTEND_DIST": str(dist),
        },
        cwd=tmp_path,
    )
    config = Config("alembic.ini")
    config.set_main_option("script_location", "backend/migrations")
    config.set_main_option(
        "sqlalchemy.url",
        f"sqlite+pysqlite:///{settings.database_path.as_posix()}",
    )
    command.upgrade(config, "head")
    return create_app(
        settings=settings,
        office_probe=lambda: OfficeHealth(status="unavailable", detail=None),
        enable_local_security=False,
    )


def test_serves_index_and_spa_deep_links(tmp_path: Path) -> None:
    with TestClient(hosted_app(tmp_path), base_url="http://127.0.0.1:8000") as client:
        root = client.get("/")
        task = client.get("/tasks/123")
        privacy = client.get("/privacy")

    assert root.status_code == 200
    assert task.status_code == 200
    assert privacy.status_code == 200
    assert '<div id="root">' in task.text


def test_serves_hashed_assets_with_immutable_cache(tmp_path: Path) -> None:
    with TestClient(hosted_app(tmp_path), base_url="http://127.0.0.1:8000") as client:
        response = client.get("/assets/app-123.js")

    assert response.status_code == 200
    assert response.text == "console.log('app')"
    assert "immutable" in response.headers["Cache-Control"]


def test_unknown_api_is_404_not_index_html(tmp_path: Path) -> None:
    with TestClient(hosted_app(tmp_path), base_url="http://127.0.0.1:8000") as client:
        response = client.get("/api/v1/missing")

    assert response.status_code == 404
    assert "<div id=\"root\">" not in response.text


def test_missing_frontend_build_does_not_register_spa(tmp_path: Path) -> None:
    settings = AppSettings.from_env(
        env={
            "DOC_AGENT_DATA_DIR": str(tmp_path / "data"),
            "DOC_AGENT_FRONTEND_DIST": str(tmp_path / "missing"),
        },
        cwd=tmp_path,
    )
    config = Config("alembic.ini")
    config.set_main_option("script_location", "backend/migrations")
    config.set_main_option(
        "sqlalchemy.url",
        f"sqlite+pysqlite:///{settings.database_path.as_posix()}",
    )
    command.upgrade(config, "head")
    app = create_app(
        settings=settings,
        office_probe=lambda: OfficeHealth(status="unavailable", detail=None),
        enable_local_security=False,
    )

    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        response = client.get("/")

    assert response.status_code == 404
```

- [ ] **Step 2: Run hosting tests and verify failure**

Run: `uv run pytest backend/tests/test_frontend_hosting.py -q`

Expected: FAIL because FastAPI does not serve `/`, deep links, or `/assets`.

- [ ] **Step 3: Implement static hosting**

Create `backend/app/api/frontend.py`:

```python
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

from app.infrastructure.paths import PathForbiddenError, resolve_relative_path


class ImmutableStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = (
            "public, max-age=31536000, immutable"
        )
        return response


def install_frontend_hosting(app: FastAPI, dist_dir: Path) -> None:
    index = dist_dir / "index.html"
    if not index.is_file():
        return
    assets = dist_dir / "assets"
    if assets.is_dir():
        app.mount(
            "/assets",
            ImmutableStaticFiles(directory=assets),
            name="frontend-assets",
        )

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str) -> FileResponse:
        if path.startswith("api/"):
            raise HTTPException(status_code=404)
        if path:
            try:
                candidate = resolve_relative_path(dist_dir, path)
            except PathForbiddenError as exc:
                raise HTTPException(status_code=404) from exc
            if candidate.is_file() and candidate.suffix != ".html":
                return FileResponse(candidate)
        return FileResponse(index)
```

In `backend/app/api/main.py`, call this after all routers and contract components:

```python
install_frontend_hosting(application, resolved_settings.frontend_dist)
```

- [ ] **Step 4: Run hosting tests**

Run: `uv run pytest backend/tests/test_frontend_hosting.py -q`

Expected: PASS.

- [ ] **Step 5: Run adjacent API tests**

Run:

```powershell
uv run pytest backend/tests/test_api.py backend/tests/test_preview_api.py `
  backend/tests/test_delivery_api.py -q
```

Expected: PASS; catch-all SPA route does not shadow API routes.

- [ ] **Step 6: Commit Task 3**

```powershell
git add backend/app/api/frontend.py backend/app/api/main.py `
  backend/tests/test_frontend_hosting.py
git commit -m "feat: serve production frontend through fastapi"
```

---

### Task 4: Worker Entrypoint and Process Supervisor

**Files:**

- Create: `backend/app/worker/runtime.py`
- Create: `backend/app/worker/main.py`
- Create: `backend/app/launcher.py`
- Create: `start.cmd`
- Modify: `backend/app/infrastructure/office/gate.py`
- Create: `backend/tests/test_worker_runtime.py`
- Create: `backend/tests/test_launcher.py`
- Modify: `backend/tests/infrastructure/office/test_gate.py`

**Interfaces:**

- Consumes: `AppSettings`, `create_engine_for_path()`, `create_session_factory()`, `OpenAICompatConfig`, `OpenAICompatGateway`, `ReadJobExecutor`, `WorkerRunner`, `LeaseManager`, `detect_office_status()`, and Office cleanup helpers.
- Produces: `UnavailableModelGateway`.
- Produces: `build_model_gateway(env: Mapping[str, str] | None = None) -> ModelGateway`.
- Produces: `build_worker_runner(settings: AppSettings) -> tuple[Engine, WorkerRunner]`.
- Produces: `cleanup_office_automation_processes() -> None`.
- Produces: `LauncherConfig` and `Launcher.run() -> int`.

- [ ] **Step 1: Write failing gateway-selection tests**

Create `backend/tests/test_worker_runtime.py`:

```python
# pyright: basic

import pytest
from app.infrastructure.model_gateway import (
    ModelGatewayError,
    OpenAICompatGateway,
)
from app.infrastructure.model_gateway.errors import ModelErrorCode
from app.worker.runtime import UnavailableModelGateway, build_model_gateway


def test_build_model_gateway_uses_real_adapter_when_configured() -> None:
    gateway = build_model_gateway(
        {
            "MODEL_BASE_URL": "https://api.example.com/v1",
            "MODEL_API_KEY": "test-secret",
            "MODEL_TEXT_NAME": "text-model",
        }
    )

    assert isinstance(gateway, OpenAICompatGateway)


@pytest.mark.asyncio
async def test_missing_model_configuration_returns_visible_unavailable_error() -> None:
    gateway = build_model_gateway({})

    assert isinstance(gateway, UnavailableModelGateway)
    with pytest.raises(ModelGatewayError) as exc_info:
        await gateway.understand({}, object)
    assert exc_info.value.code is ModelErrorCode.MODEL_RESPONSE_UNAVAILABLE
```

- [ ] **Step 2: Run runtime tests and verify failure**

Run: `uv run pytest backend/tests/test_worker_runtime.py -q`

Expected: FAIL because `app.worker.runtime` does not exist.

- [ ] **Step 3: Implement worker runtime**

Create `backend/app/worker/runtime.py` with:

```python
from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Never, cast

from pydantic import JsonValue
from sqlalchemy import Engine

from app.infrastructure.clock import SystemClock
from app.infrastructure.db.engine import create_engine_for_path
from app.infrastructure.db.session import create_session_factory
from app.infrastructure.model_gateway import (
    ModelGateway,
    OpenAICompatConfig,
    OpenAICompatGateway,
)
from app.infrastructure.model_gateway.gateway import SchemaT
from app.infrastructure.model_gateway.errors import (
    ModelErrorCode,
    ModelGatewayError,
)
from app.settings import AppSettings
from app.worker.lease import LeaseManager
from app.worker.read_executor import ReadJobExecutor
from app.worker.runner import WorkerRunner


class UnavailableModelGateway:
    def _raise(self) -> Never:
        raise ModelGatewayError(ModelErrorCode.MODEL_RESPONSE_UNAVAILABLE)

    async def understand(
        self,
        context: Mapping[str, JsonValue],
        schema: type[SchemaT],
    ) -> SchemaT:
        self._raise()

    async def plan_dag(
        self,
        intent: Mapping[str, JsonValue],
        capabilities: Sequence[str],
        schema: type[SchemaT],
    ) -> SchemaT:
        self._raise()

    async def map_template(
        self,
        manifest: Mapping[str, JsonValue],
        data_profiles: Sequence[Mapping[str, JsonValue]],
        schema: type[SchemaT],
    ) -> SchemaT:
        self._raise()

    async def generate_spec(
        self,
        context: Mapping[str, JsonValue],
        output_schema: type[SchemaT],
    ) -> SchemaT:
        self._raise()

    async def vision(
        self,
        images_or_regions: Sequence[bytes],
        prompt: str,
        output_schema: type[SchemaT],
    ) -> SchemaT:
        self._raise()


def build_model_gateway(
    env: Mapping[str, str] | None = None,
) -> ModelGateway:
    try:
        config = OpenAICompatConfig.from_env(env=env)
    except ValueError:
        return cast(ModelGateway, UnavailableModelGateway())
    return OpenAICompatGateway(config)


def build_worker_runner(
    settings: AppSettings,
) -> tuple[Engine, WorkerRunner]:
    clock = SystemClock()
    engine = create_engine_for_path(settings.database_path)
    sessions = create_session_factory(engine)
    runner = WorkerRunner(
        session_factory=sessions,
        clock=clock,
        gateway=build_model_gateway(),
        lease=LeaseManager(sessions, clock),
        executor=ReadJobExecutor(
            session_factory=sessions,
            clock=clock,
            data_dir=settings.data_dir,
        ),
    )
    return engine, runner
```

- [ ] **Step 4: Implement Worker main and Office cleanup**

Add to `backend/app/infrastructure/office/gate.py`:

```python
def cleanup_office_automation_processes() -> None:
    for application in _OFFICE_IMAGES:
        _terminate_office_automation_processes(application)
```

Add this regression to `backend/tests/infrastructure/office/test_gate.py`:

```python
def test_cleanup_covers_all_office_automation_applications(
    monkeypatch,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        gate_module,
        "_terminate_office_automation_processes",
        calls.append,
    )

    gate_module.cleanup_office_automation_processes()

    assert calls == ["word", "excel", "powerpoint"]
```

Create `backend/app/worker/main.py`:

```python
from __future__ import annotations

import asyncio
import signal

from app.infrastructure.office.gate import cleanup_office_automation_processes
from app.settings import AppSettings
from app.worker.runtime import build_worker_runner


async def run(runner) -> None:
    loop = asyncio.get_running_loop()
    for signal_name in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signal_name, runner.stop)
        except NotImplementedError:
            pass
    try:
        await runner.run_forever()
    finally:
        cleanup_office_automation_processes()


def main() -> None:
    engine, runner = build_worker_runner(AppSettings.from_env())
    try:
        asyncio.run(run(runner))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
```

On Windows, catch `KeyboardInterrupt` in `main()` and call `runner.stop()` before `asyncio.run()` exits.

- [ ] **Step 5: Write failing launcher tests**

Create `backend/tests/test_launcher.py` with fake process and probe classes:

```python
# pyright: basic

from pathlib import Path

import pytest
from app.launcher import LauncherConfig, run_launcher


class FakeProcess:
    def __init__(self, name: str, events: list[str], exit_after: int) -> None:
        self.name = name
        self.events = events
        self.exit_after = exit_after
        self.polls = 0
        self.exit_code: int | None = None

    def poll(self) -> int | None:
        self.polls += 1
        if self.exit_after >= 0 and self.polls >= self.exit_after:
            self.exit_code = 9
        return self.exit_code

    def send_signal(self, _signal) -> None:
        self.events.append(f"stop:{self.name}")
        self.exit_code = 0

    def terminate(self) -> None:
        self.events.append(f"terminate:{self.name}")
        self.exit_code = 0

    def kill(self) -> None:
        self.events.append(f"kill:{self.name}")
        self.exit_code = 1

    def wait(self, timeout: float) -> int:
        del timeout
        return self.exit_code or 0


def test_launcher_starts_and_stops_in_required_order(tmp_path: Path) -> None:
    events: list[str] = []
    processes: list[FakeProcess] = []
    frontend_dist = tmp_path / "frontend" / "dist"
    frontend_dist.mkdir(parents=True)
    (frontend_dist / "index.html").write_text("<div id=\"root\"></div>")

    def factory(command, **kwargs):
        del kwargs
        name = "worker" if "app.worker.main" in command else "api"
        events.append(f"start:{name}")
        process = FakeProcess(name, events, exit_after=-1)
        processes.append(process)
        return process

    code = run_launcher(
        LauncherConfig(
            root=tmp_path,
            frontend_dist=frontend_dist,
            host="127.0.0.1",
            port=8000,
        ),
        migrate=lambda: events.append("migrate"),
        office_probe=lambda: "available",
        process_factory=factory,
        health_probe=lambda _url: events.append("health") or True,
        browser_open=lambda _url: events.append("browser"),
        sleep=lambda _seconds: None,
        shutdown_requested=lambda: "browser" in events,
        cleanup_office=lambda: events.append("office-cleanup"),
    )

    assert code == 0
    assert events[:5] == [
        "migrate",
        "start:worker",
        "start:api",
        "health",
        "browser",
    ]
    assert events[-3:] == [
        "stop:worker",
        "stop:api",
        "office-cleanup",
    ]


def test_launcher_does_not_open_browser_when_health_times_out(tmp_path: Path) -> None:
    events: list[str] = []
    frontend_dist = tmp_path / "frontend" / "dist"
    frontend_dist.mkdir(parents=True)
    (frontend_dist / "index.html").write_text("<div id=\"root\"></div>")
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    code = run_launcher(
        LauncherConfig(
            root=tmp_path,
            frontend_dist=frontend_dist,
            host="127.0.0.1",
            port=8000,
            health_timeout_seconds=1.0,
            health_interval_seconds=0.1,
        ),
        migrate=lambda: events.append("migrate"),
        office_probe=lambda: "available",
        process_factory=lambda command, **kwargs: FakeProcess(
            "worker" if "app.worker.main" in command else "api",
            events,
            exit_after=-1,
        ),
        health_probe=lambda _url: False,
        browser_open=lambda _url: events.append("browser"),
        sleep=sleep,
        monotonic=lambda: now[0],
        shutdown_requested=lambda: False,
        cleanup_office=lambda: events.append("office-cleanup"),
    )

    assert code != 0
    assert "browser" not in events
    assert "office-cleanup" in events


@pytest.mark.parametrize("failing_name", ["worker", "api"])
def test_launcher_stops_when_a_child_exits_early(
    tmp_path: Path,
    failing_name: str,
) -> None:
    events: list[str] = []
    frontend_dist = tmp_path / "frontend" / "dist"
    frontend_dist.mkdir(parents=True)
    (frontend_dist / "index.html").write_text("<div id=\"root\"></div>")

    def factory(command, **kwargs):
        del kwargs
        name = "worker" if "app.worker.main" in command else "api"
        events.append(f"start:{name}")
        return FakeProcess(
            name,
            events,
            exit_after=1 if name == failing_name else -1,
        )

    code = run_launcher(
        LauncherConfig(
            root=tmp_path,
            frontend_dist=frontend_dist,
            host="127.0.0.1",
            port=8000,
        ),
        migrate=lambda: events.append("migrate"),
        office_probe=lambda: "available",
        process_factory=factory,
        health_probe=lambda _url: True,
        browser_open=lambda _url: events.append("browser"),
        sleep=lambda _seconds: None,
        shutdown_requested=lambda: False,
        cleanup_office=lambda: events.append("office-cleanup"),
    )

    assert code != 0
    assert "browser" not in events
    assert "office-cleanup" in events


def test_launcher_rejects_missing_frontend_build(tmp_path: Path) -> None:
    events: list[str] = []

    code = run_launcher(
        LauncherConfig(
            root=tmp_path,
            frontend_dist=tmp_path / "missing",
            host="127.0.0.1",
            port=8000,
        ),
        migrate=lambda: events.append("migrate"),
        office_probe=lambda: "available",
        cleanup_office=lambda: events.append("office-cleanup"),
    )

    assert code != 0
    assert "migrate" not in events
```

- [ ] **Step 6: Run launcher tests and verify failure**

Run: `uv run pytest backend/tests/test_launcher.py -q`

Expected: FAIL because `app.launcher` does not exist.

- [ ] **Step 7: Implement launcher**

Create `backend/app/launcher.py` with these public interfaces:

```python
@dataclass(frozen=True, slots=True)
class LauncherConfig:
    root: Path
    frontend_dist: Path
    host: str = "127.0.0.1"
    port: int = 8000
    health_timeout_seconds: float = 30.0
    health_interval_seconds: float = 0.25
    stop_timeout_seconds: float = 10.0


def run_launcher(
    config: LauncherConfig,
    *,
    migrate: Callable[[], None] | None = None,
    office_probe: Callable[[], str] | None = None,
    process_factory: Callable[..., object] | None = None,
    health_probe: Callable[[str], bool] | None = None,
    browser_open: Callable[[str], object] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    shutdown_requested: Callable[[], bool] | None = None,
    cleanup_office: Callable[[], None] | None = None,
) -> int:
    ...
```

Implementation requirements:

1. Validate Python 3.11.x before any child process starts.
2. Raise or return non-zero before starting children when `frontend_dist/index.html` is missing.
3. Print the Office status as warning/information without blocking startup.
4. Run migration before constructing Worker.
5. Use `sys.executable` and commands `["-m", "app.worker.main"]` and `["-m", "uvicorn", "app.api.main:app", "--host", host, "--port", str(port), "--no-access-log"]`.
6. Add root/backend to `PYTHONPATH` in the child environment.
7. Check both child `poll()` results before and during health polling.
8. Poll `http://{host}:{port}/health` with `urllib.request.urlopen`, using the injected `monotonic()` and `sleep()` functions to enforce the deadline.
9. Open `http://{host}:{port}` only after health.
10. Stop Worker before API using CTRL_BREAK_EVENT/send_signal on Windows, terminate fallback on other platforms, then kill after timeout.
11. Terminate each launcher-owned Worker/API process tree and never call the blanket Office automation sweep from the managed launcher path.
12. Return `0` only after a requested clean shutdown.

Create root `start.cmd`:

```bat
@echo off
setlocal
pushd "%~dp0"
uv run python -m app.launcher
set "EXIT_CODE=%ERRORLEVEL%"
popd
if not "%EXIT_CODE%"=="0" (
  echo.
  echo Doc Agent failed to start. Review the error above.
  pause
)
exit /b %EXIT_CODE%
```

- [ ] **Step 8: Run launcher and runtime tests**

Run:

```powershell
uv run pytest backend/tests/test_worker_runtime.py `
  backend/tests/test_launcher.py `
  backend/tests/infrastructure/office/test_gate.py -q
uv run pyright backend app
```

Expected: PASS; launcher tests assert startup/shutdown ordering and health-timeout cleanup.

- [ ] **Step 9: Commit Task 4**

```powershell
git add backend/app/worker/runtime.py backend/app/worker/main.py `
  backend/app/launcher.py backend/app/infrastructure/office/gate.py `
  backend/tests/test_worker_runtime.py backend/tests/test_launcher.py `
  backend/tests/infrastructure/office/test_gate.py `
  start.cmd
git commit -m "feat: add windows worker and api supervisor"
```

---

### Task 5: Documentation, Tracking, and Full Verification

**Files:**

- Modify: `README.md`
- Modify: `.env.example`
- Modify: `docs/task-tracking.md`
- Modify: `docs/superpowers/specs/2026-12-04-t80-t88-local-security-launcher-design.md`
- Modify: `pyproject.toml` only if new package files require no change.

**Interfaces:**

- Consumes: Completed security middleware, frontend bootstrap, SPA hosting, Worker entrypoint, and launcher.
- Produces: user-facing Windows start instructions, security variables, fault-troubleshooting guidance, and T80/T88 review status.

- [ ] **Step 1: Update README runtime instructions**

Add a production section:

```markdown
## Windows 单入口运行

首次运行：

```powershell
uv sync
pnpm --dir frontend install
pnpm --dir frontend build
.\start.cmd
```

`start.cmd` 会执行数据库迁移，按 Worker -> API 顺序启动两个子进程，健康检查通过后打开 `http://127.0.0.1:8000`。退出时先停止 Worker，再停止 API，并清理超时 Office 自动化进程。
```

Document:

- Non-loopback Host is rejected.
- Mutating requests need same-origin Cookie and `X-Doc-Agent-Request: 1`.
- Vite development must configure `DOC_AGENT_ALLOWED_ORIGINS`.
- Missing `frontend/dist` is a production launch error.
- Missing model configuration fails tasks with `MODEL_UNAVAILABLE`.

- [ ] **Step 2: Update task tracking**

Change T80 and T88 rows in `docs/task-tracking.md` to `待评审` and update the summary counts exactly once implementation verification is complete. Include:

```text
T80：本地 Host/Origin/Cookie/保护头、CSP 与安全响应头、安全模式 E2E 已完成
T88：Windows 单入口、Worker->API 生命周期、SPA 托管和静态路径守卫已完成
```

- [ ] **Step 3: Update the spec completion checklist**

Change completed items in section 8 from `- [ ]` to `- [x]` only after the corresponding command in Step 4 passes.

- [ ] **Step 4: Run full quality gates**

Run:

```powershell
uv run ruff check .
uv run pyright backend app scripts
uv run pytest backend/tests -q
uv run alembic check
pnpm --dir frontend lint
pnpm --dir frontend typecheck
pnpm --dir frontend test
pnpm --dir frontend build
uv run python -m scripts.contracts.generate_frontend_contracts --check
pnpm --dir tests typecheck
pnpm --dir tests test
```

Expected: every command exits 0; tests show no failures; Alembic reports no new upgrade operations; contract check reports no drift.

- [ ] **Step 5: Run fixture and Windows-specific evidence**

Run:

```powershell
.\data\fixture\verify.ps1
.\data\fixture\expected\verify-expected.ps1
```

Expected: fixture hashes and expected snapshots pass. Record a Windows manual smoke result for `start.cmd` with a built frontend, successful `/health`, opened browser, Ctrl+C, and Worker-before-API shutdown.

- [ ] **Step 6: Inspect the final diff**

Run:

```powershell
git diff --check
git status --short --branch
git diff --stat origin/master..HEAD
```

Expected: no whitespace errors; only T80/T88 implementation, tests, design, README, env template, fixture attributes, and tracking changes.

- [ ] **Step 7: Commit Task 5**

```powershell
git add README.md .env.example docs/task-tracking.md `
  docs/superpowers/specs/2026-12-04-t80-t88-local-security-launcher-design.md
git commit -m "docs: document T80 local security and T88 launcher"
```

---

## Plan Self-Review

### Spec Coverage

- T80 Host, Origin, Cookie, request header, CSP, response headers, no CORS, and UUID boundaries: Task 1 and Task 5.
- T80 frontend Cookie bootstrap and visible failure: Task 2.
- T88 single entry, migration, process isolation, order, health, browser, shutdown, Office cleanup: Task 4.
- T88 production SPA hosting and route boundaries: Task 3.
- Worker model configuration and `MODEL_UNAVAILABLE`: Task 4.
- Windows fixture binary compatibility: Task 1.
- Documentation and tracking: Task 5.

### Type and Naming Consistency

- Session cookie name is always `doc_agent_session`.
- Request header is always `X-Doc-Agent-Request: 1`.
- Security error code is always `LOCAL_ACCESS_FORBIDDEN`.
- Worker commands use `app.worker.main`.
- Launcher public function is always `run_launcher()` and config is `LauncherConfig`.
- Static hosting interface is always `install_frontend_hosting(app, dist_dir)`.
- Frontend bootstrap function is always `initializeSecuritySession()`.

### Placeholder Scan

The plan contains explicit files, commands, test assertions, public signatures, and commit messages for every task. No unresolved placeholder or deferred behavior remains.
