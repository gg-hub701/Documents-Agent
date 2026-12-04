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
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _normalize_origin(origin: str) -> str:
    return origin.removesuffix("/")


def create_session_token() -> str:
    return secrets.token_urlsafe(32)


@dataclass(frozen=True, slots=True)
class LocalSecurityPolicy:
    api_port: int
    allowed_origins: frozenset[str]
    session_token: str

    def host_is_allowed(self, host_header: str | None) -> bool:
        if not host_header:
            return False
        try:
            parsed = urlsplit(f"//{host_header}")
            port = parsed.port
        except ValueError:
            return False
        if parsed.netloc.endswith(":"):
            return False
        effective_port = 80 if port is None else port
        return (
            parsed.hostname in LOOPBACK_HOSTS
            and effective_port == self.api_port
            and parsed.username is None
            and parsed.password is None
            and not parsed.path
            and not parsed.query
            and not parsed.fragment
        )

    def origin_is_allowed(self, request: Request) -> bool:
        origin = request.headers.get("origin")
        if not origin:
            return False
        candidate = _normalize_origin(origin)
        same_origin = _normalize_origin(
            f"{request.url.scheme}://{request.url.netloc}",
        )
        allowed_origins = {
            _normalize_origin(allowed) for allowed in self.allowed_origins
        }
        return candidate == same_origin or candidate in allowed_origins

    def cookie_is_valid(self, request: Request) -> bool:
        value = request.cookies.get(SESSION_COOKIE, "")
        try:
            provided = value.encode("utf-8")
            expected = self.session_token.encode("utf-8")
        except UnicodeError:
            return False
        return secrets.compare_digest(provided, expected)


def apply_security_headers(response: Response) -> None:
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


class LocalSecurityMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp, *, policy: LocalSecurityPolicy) -> None:
        super().__init__(app)
        self._policy = policy

    def _finalize_response(
        self,
        request: Request,
        response: Response,
        *,
        issue_cookie: bool,
    ) -> Response:
        apply_security_headers(response)
        immutable_asset = (
            response.status_code < 400
            and request.url.path.startswith("/assets/")
        )
        if not immutable_asset:
            response.headers["Cache-Control"] = "no-store"
        if (
            issue_cookie
            and request.method in SAFE_METHODS
            and not self._policy.cookie_is_valid(request)
        ):
            response.set_cookie(
                SESSION_COOKIE,
                self._policy.session_token,
                httponly=True,
                samesite="strict",
                path="/",
            )
        return response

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
            return self._finalize_response(
                request,
                response,
                issue_cookie=False,
            )
        if request.method in STATE_CHANGING_METHODS and (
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
            return self._finalize_response(
                request,
                response,
                issue_cookie=False,
            )
        try:
            response = await call_next(request)
        except Exception:  # noqa: BLE001 - unhandled errors still need hardening
            response = error_response(
                request,
                status_code=500,
                code=ErrorCode.INTERNAL_ERROR,
                message="服务器内部错误",
            )
            return self._finalize_response(
                request,
                response,
                issue_cookie=False,
            )
        return self._finalize_response(
            request,
            response,
            issue_cookie=True,
        )
