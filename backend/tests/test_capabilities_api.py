# pyright: basic

from pathlib import Path

from alembic import command
from alembic.config import Config
from app.api.main import create_app
from app.api.schemas.common import OfficeHealth
from app.settings import AppSettings
from fastapi.testclient import TestClient


def _migrated_app(tmp_path: Path):
    settings = AppSettings.from_env(
        env={"DOC_AGENT_DATA_DIR": str(tmp_path)},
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


def test_conversion_capabilities_are_versioned_and_deterministic(tmp_path: Path) -> None:
    with TestClient(_migrated_app(tmp_path)) as client:
        first = client.get("/api/v1/capabilities/conversions")
        second = client.get("/api/v1/capabilities/conversions")

    assert first.status_code == 200
    payload = first.json()
    assert payload["version"] == 1
    pairs = [(item["source"], item["target"]) for item in payload["items"]]
    assert pairs == sorted(pairs)
    assert ("pdf", "docx") not in pairs
    assert first.json() == second.json()
