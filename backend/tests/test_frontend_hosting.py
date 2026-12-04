# pyright: basic

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from app.api.main import create_app
from app.api.schemas.common import OfficeHealth
from app.settings import AppSettings
from fastapi.testclient import TestClient


def hosted_app(tmp_path: Path, *, create_assets: bool = True):
    dist = tmp_path / "frontend" / "dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text(
        "<!doctype html><div id=\"root\"></div>",
        encoding="utf-8",
    )
    if not create_assets:
        return _migrated_hosted_app(tmp_path, dist)
    (dist / "assets").mkdir()
    (dist / "assets" / "app-123.js").write_text(
        "console.log('app')",
        encoding="utf-8",
    )
    return _migrated_hosted_app(tmp_path, dist)


def _migrated_hosted_app(tmp_path: Path, dist: Path):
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
    assert response.headers["Cache-Control"] == (
        "public, max-age=31536000, immutable"
    )


def test_api_root_is_404_not_index_html(tmp_path: Path) -> None:
    with TestClient(hosted_app(tmp_path), base_url="http://127.0.0.1:8000") as client:
        response = client.get("/api")

    assert response.status_code == 404
    assert "<div id=\"root\">" not in response.text


def test_unknown_non_file_route_is_404_not_spa(tmp_path: Path) -> None:
    with TestClient(hosted_app(tmp_path), base_url="http://127.0.0.1:8000") as client:
        response = client.get("/apiary")

    assert response.status_code == 404
    assert '<div id="root">' not in response.text


@pytest.mark.parametrize("path", ["/missing.txt", "/favicon.ico"])
def test_missing_top_level_files_are_404_not_spa(
    tmp_path: Path,
    path: str,
) -> None:
    with TestClient(hosted_app(tmp_path), base_url="http://127.0.0.1:8000") as client:
        response = client.get(path)

    assert response.status_code == 404
    assert '<div id="root">' not in response.text


def test_unknown_api_get_is_404_not_index_html(tmp_path: Path) -> None:
    with TestClient(hosted_app(tmp_path), base_url="http://127.0.0.1:8000") as client:
        response = client.get("/api/v1/missing")

    assert response.status_code == 404
    assert "<div id=\"root\">" not in response.text


def test_unknown_api_post_is_404_not_index_html(tmp_path: Path) -> None:
    with TestClient(hosted_app(tmp_path), base_url="http://127.0.0.1:8000") as client:
        response = client.post("/api/v1/missing")

    assert response.status_code == 404
    assert "<div id=\"root\">" not in response.text


@pytest.mark.parametrize("path", ["/api", "/api/v1/missing"])
def test_unknown_api_arbitrary_method_is_404(tmp_path: Path, path: str) -> None:
    with TestClient(hosted_app(tmp_path), base_url="http://127.0.0.1:8000") as client:
        response = client.request("PROPFIND", path)

    assert response.status_code == 404
    assert "<div id=\"root\">" not in response.text


def test_known_api_unsupported_method_remains_405(tmp_path: Path) -> None:
    with TestClient(hosted_app(tmp_path), base_url="http://127.0.0.1:8000") as client:
        response = client.put("/api/v1/tasks")

    assert response.status_code == 405
    assert "<div id=\"root\">" not in response.text


@pytest.mark.parametrize("path", ["/%00", "/foo%00bar"])
def test_malformed_paths_are_404(tmp_path: Path, path: str) -> None:
    app = hosted_app(tmp_path)

    with TestClient(
        app,
        base_url="http://127.0.0.1:8000",
        raise_server_exceptions=False,
    ) as client:
        response = client.get(path)

    assert response.status_code == 404


def test_serves_direct_non_html_file_from_dist(tmp_path: Path) -> None:
    app = hosted_app(tmp_path)
    direct_file = tmp_path / "frontend" / "dist" / "robots.txt"
    direct_file.write_text("User-agent: *", encoding="utf-8")

    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        response = client.get("/robots.txt")

    assert response.status_code == 200
    assert response.text == "User-agent: *"


def test_missing_asset_is_404(tmp_path: Path) -> None:
    with TestClient(hosted_app(tmp_path), base_url="http://127.0.0.1:8000") as client:
        response = client.get("/assets/missing.js")

    assert response.status_code == 404


def test_missing_asset_is_404_without_assets_directory(tmp_path: Path) -> None:
    app = hosted_app(tmp_path, create_assets=False)

    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        response = client.get("/assets/missing.js")

    assert response.status_code == 404


def test_asset_path_traversal_does_not_leave_dist_root(tmp_path: Path) -> None:
    app = hosted_app(tmp_path)
    outside = tmp_path / "frontend" / "outside.js"
    outside.write_text("secret", encoding="utf-8")

    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        response = client.get("/assets/%2e%2e/outside.js")

    assert response.status_code == 404
    assert "secret" not in response.text


def test_catch_all_path_traversal_does_not_leave_dist_root(tmp_path: Path) -> None:
    app = hosted_app(tmp_path)
    outside = tmp_path / "frontend" / "outside.txt"
    outside.write_text("secret", encoding="utf-8")

    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        response = client.get("/%2e%2e/outside.txt")

    assert response.status_code == 404
    assert "secret" not in response.text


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
