# pyright: basic

from __future__ import annotations

import hashlib
import io
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import openpyxl
import pymupdf
from alembic import command
from alembic.config import Config
from app.api.main import create_app
from app.api.schemas.common import OfficeHealth
from app.application.preview import OfficePreviewRenderer
from app.infrastructure.db.models.artifact import Artifact
from app.settings import AppSettings
from fastapi.testclient import TestClient


def _app(
    tmp_path: Path,
    *,
    office_gate: OfficePreviewRenderer | None = None,
):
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
        office_probe=lambda: OfficeHealth(status="available", detail=None),
        office_gate=office_gate,
        enable_local_security=False,
    )


def _task(client: TestClient) -> dict:
    response = client.post(
        "/api/v1/tasks",
        json={"upload_ids": [], "instruction": "Office preview"},
    )
    assert response.status_code == 202
    return response.json()


def _seed(
    app,
    task: dict,
    data_dir: Path,
    *,
    name: str,
    content: bytes,
) -> Artifact:
    artifact_id = str(uuid4())
    relative_path = f"tasks/{task['task_id']}/artifacts/{artifact_id}-{name}"
    path = data_dir / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    artifact = Artifact(
        id=artifact_id,
        task_id=task["task_id"],
        turn_id=task["current_turn_id"],
        job_id=None,
        kind="result",
        format=Path(name).suffix.lstrip(".").lower(),
        relative_path=relative_path,
        sha256=hashlib.sha256(content).hexdigest(),
        size_bytes=len(content),
        state="published",
        metadata_json={"file_name": name},
        created_at=datetime.now(UTC),
        published_at=datetime.now(UTC),
    )
    with app.state.session_factory() as session:
        session.add(artifact)
        session.commit()
        session.refresh(artifact)
        session.expunge(artifact)
    return artifact


def _pdf_bytes(page_count: int) -> bytes:
    document = pymupdf.open()
    for index in range(page_count):
        page = document.new_page(width=300, height=240)
        page.insert_text((36, 48), f"Page {index + 1}")
    output = document.tobytes()
    document.close()
    return output


class FakeOfficeGate:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def _write(self, output: Path) -> None:
        output.write_bytes(_pdf_bytes(2))

    def render_word_to_pdf(
        self,
        source_path: str | Path,
        output_path: str | Path,
        workspace_root: str | Path,
    ) -> Path:
        del source_path, workspace_root
        self.calls.append("word")
        path = Path(output_path)
        self._write(path)
        return path

    def render_powerpoint_to_pdf(
        self,
        source_path: str | Path,
        output_path: str | Path,
        workspace_root: str | Path,
    ) -> Path:
        del source_path, workspace_root
        self.calls.append("powerpoint")
        path = Path(output_path)
        self._write(path)
        return path


def test_pdf_preview_manifest_and_page_image(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        task = _task(client)
        artifact = _seed(
            app,
            task,
            tmp_path,
            name="report.pdf",
            content=_pdf_bytes(2),
        )

        manifest = client.get(f"/api/v1/artifacts/{artifact.id}/preview")
        second = client.get(
            f"/api/v1/artifacts/{artifact.id}/preview/pages/2",
        )

    assert manifest.status_code == 200
    payload = manifest.json()
    assert payload["kind"] == "pages"
    assert payload["page_count"] == 2
    assert [page["page"] for page in payload["pages"]] == [1, 2]
    assert second.status_code == 200
    assert second.headers["content-type"].startswith("image/png")
    assert second.content.startswith(b"\x89PNG")


def test_xlsx_preview_pages_rows_and_selects_sheet(tmp_path: Path) -> None:
    output = io.BytesIO()
    workbook = openpyxl.Workbook()
    first = workbook.active
    assert first is not None
    first.title = "Orders"
    first.append(["id", "amount"])
    for index in range(1, 151):
        first.append([index, index * 2])
    second = workbook.create_sheet("Notes")
    second.append(["key", "value"])
    second.append(["status", "ready"])
    workbook.save(output)
    workbook.close()

    app = _app(tmp_path)
    with TestClient(app) as client:
        task = _task(client)
        artifact = _seed(
            app,
            task,
            tmp_path,
            name="orders.xlsx",
            content=output.getvalue(),
        )

        manifest = client.get(f"/api/v1/artifacts/{artifact.id}/preview")
        second_page = client.get(
            f"/api/v1/artifacts/{artifact.id}/preview/pages/2",
        )
        notes_page = client.get(
            f"/api/v1/artifacts/{artifact.id}/preview/pages/1",
            params={"sheet": "Notes"},
        )

    assert manifest.status_code == 200
    payload = manifest.json()
    assert payload["kind"] == "table"
    assert [sheet["name"] for sheet in payload["sheets"]] == ["Orders", "Notes"]
    assert payload["table"]["total_rows"] == 150
    assert len(payload["table"]["rows"]) == 100
    assert second_page.status_code == 200
    assert len(second_page.json()["rows"]) == 50
    assert notes_page.status_code == 200
    assert notes_page.json()["sheet_name"] == "Notes"
    assert notes_page.json()["rows"] == [["status", "ready"]]


def test_docx_preview_uses_hash_bound_office_render_cache(tmp_path: Path) -> None:
    gate = FakeOfficeGate()
    app = _app(tmp_path, office_gate=gate)
    with TestClient(app) as client:
        task = _task(client)
        artifact = _seed(
            app,
            task,
            tmp_path,
            name="document.docx",
            content=b"deterministic fake docx content",
        )

        first = client.get(f"/api/v1/artifacts/{artifact.id}/preview")
        page = client.get(f"/api/v1/artifacts/{artifact.id}/preview/pages/1")
        second = client.get(f"/api/v1/artifacts/{artifact.id}/preview")

    assert first.status_code == 200
    assert first.json()["kind"] == "pages"
    assert first.json()["page_count"] == 2
    assert page.status_code == 200
    assert page.content.startswith(b"\x89PNG")
    assert second.status_code == 200
    assert gate.calls == ["word"]
    cache_pdfs = list(
        (tmp_path / "tasks" / task["task_id"] / "previews").rglob("*.pdf"),
    )
    assert len(cache_pdfs) == 1
    assert artifact.sha256 in str(cache_pdfs[0])


def test_pptx_preview_uses_office_renderer(tmp_path: Path) -> None:
    gate = FakeOfficeGate()
    app = _app(tmp_path, office_gate=gate)
    with TestClient(app) as client:
        task = _task(client)
        artifact = _seed(
            app,
            task,
            tmp_path,
            name="deck.pptx",
            content=b"deterministic fake pptx content",
        )
        manifest = client.get(f"/api/v1/artifacts/{artifact.id}/preview")

    assert manifest.status_code == 200
    assert manifest.json()["kind"] == "pages"
    assert manifest.json()["page_count"] == 2
    assert gate.calls == ["powerpoint"]


def test_corrupt_office_render_cache_is_rebuilt(tmp_path: Path) -> None:
    gate = FakeOfficeGate()
    app = _app(tmp_path, office_gate=gate)
    with TestClient(app) as client:
        task = _task(client)
        artifact = _seed(
            app,
            task,
            tmp_path,
            name="cached.docx",
            content=b"deterministic fake docx content",
        )
        first = client.get(f"/api/v1/artifacts/{artifact.id}/preview")
        assert first.status_code == 200
        cache_pdf = next(
            (tmp_path / "tasks" / task["task_id"] / "previews").rglob("*.pdf"),
        )
        cache_pdf.write_bytes(b"corrupt cache")

        second = client.get(f"/api/v1/artifacts/{artifact.id}/preview")

    assert second.status_code == 200
    assert second.json()["page_count"] == 2
    assert gate.calls == ["word", "word"]
