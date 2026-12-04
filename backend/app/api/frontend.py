from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from starlette.responses import Response
from starlette.routing import Match, Router
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

from app.infrastructure.paths import resolve_relative_path

_EXACT_CLIENT_ROUTES = frozenset({"", "tasks", "privacy"})


class ApiNamespaceMiddleware:
    def __init__(self, app: ASGIApp, *, router: Router) -> None:
        self.app = app
        self.router = router

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        if scope["type"] == "http":
            path = scope["path"]
            if (
                path == "/api" or path.startswith("/api/")
            ) and not self._matches_api_route(scope):
                response = JSONResponse(
                    {"detail": "Not Found"},
                    status_code=404,
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)

    def _matches_api_route(self, scope: Scope) -> bool:
        for route in self.router.routes:
            path = getattr(route, "path", "")
            included_router = getattr(route, "original_router", None)
            prefix = getattr(included_router, "prefix", "")
            if not (
                path == "/api"
                or path.startswith("/api/")
                or prefix == "/api"
                or prefix.startswith("/api/")
            ):
                continue
            match, _ = route.matches(scope)
            if match is not Match.NONE:
                return True
        return False


def install_api_namespace_middleware(app: FastAPI) -> None:
    app.add_middleware(
        ApiNamespaceMiddleware,
        router=app.router,
    )


class ImmutableStaticFiles(StaticFiles):
    async def check_config(self) -> None:
        if self.directory is None or not Path(self.directory).is_dir():
            return
        await super().check_config()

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
    app.mount(
        "/assets",
        ImmutableStaticFiles(directory=assets, check_dir=False),
        name="frontend-assets",
    )

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str) -> FileResponse:
        if path:
            try:
                candidate = resolve_relative_path(dist_dir, path)
            except (OSError, ValueError) as exc:
                raise HTTPException(status_code=404) from exc
            if candidate.is_file() and candidate.suffix != ".html":
                return FileResponse(candidate)
        if not _is_client_route(path):
            raise HTTPException(status_code=404)
        return FileResponse(index)


def _is_client_route(path: str) -> bool:
    normalized = path.strip("/")
    if normalized in _EXACT_CLIENT_ROUTES:
        return True
    parts = normalized.split("/")
    return len(parts) == 2 and parts[0] == "tasks" and bool(parts[1])
