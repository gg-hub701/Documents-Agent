from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

from app.infrastructure.paths import resolve_relative_path

_API_METHODS = [
    "GET",
    "HEAD",
    "POST",
    "PUT",
    "PATCH",
    "DELETE",
    "OPTIONS",
    "TRACE",
    "CONNECT",
]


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

    def api_not_found() -> None:
        raise HTTPException(status_code=404)

    app.add_api_route(
        "/api",
        api_not_found,
        methods=_API_METHODS,
        include_in_schema=False,
    )
    app.add_api_route(
        "/api/{path:path}",
        api_not_found,
        methods=_API_METHODS,
        include_in_schema=False,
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
        return FileResponse(index)
