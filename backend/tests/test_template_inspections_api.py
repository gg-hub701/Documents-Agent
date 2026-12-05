# pyright: basic

from pathlib import Path

from alembic import command
from alembic.config import Config
from app.api.main import create_app
from app.api.schemas.common import OfficeHealth
from app.infrastructure.db.models.event import ExecutionEvent
from app.infrastructure.db.models.task import Task
from app.infrastructure.db.models.upload import TemplateInspection, Upload, UploadedFile
from app.settings import AppSettings
from fastapi.testclient import TestClient
from sqlalchemy import select


def template_test_app(tmp_path: Path):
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


def seed_inspection(app, *, task_id: str, uploaded_file_id: str) -> str:
    upload_id = "11111111-1111-1111-1111-111111111111"
    inspection_id = "22222222-2222-2222-2222-222222222222"
    with app.state.session_factory() as session:
        session.add(Task(id=task_id, title="模板任务", status="running"))
        session.add(
            Upload(
                id=upload_id,
                original_name="template.docx",
                stored_name="template.docx",
                sha256="a" * 64,
                format="docx",
                size_bytes=42,
                status="consumed",
            )
        )
        session.flush()
        session.add(
            UploadedFile(
                id=uploaded_file_id,
                task_id=task_id,
                upload_id=upload_id,
                original_name="template.docx",
                stored_name="template.docx",
                sha256="a" * 64,
                format="docx",
                size_bytes=42,
            )
        )
        session.flush()
        session.add(
            TemplateInspection(
                id=inspection_id,
                uploaded_file_id=uploaded_file_id,
                format="docx",
                engine_version=1,
                status="blocked",
                manifest_json={"required_fields": ["name", "address"]},
                diagnostics_json=[
                    {
                        "code": "TEMPLATE_MARKER_UNCLOSED",
                        "severity": "error",
                        "message": "模板控制块未闭合",
                        "locator": {
                            "part": "body",
                            "paragraph_index": 2,
                            "char_start": 12,
                            "char_end": 20,
                        },
                        "suggestion": "补齐闭合标记",
                        "blocks_generation": True,
                    }
                ],
                mapping_json={
                    "mappings": [
                        {
                            "field_path": "name",
                            "source_id": "src-1",
                            "selector": "name",
                        }
                    ],
                    "data_sources": [
                        {
                            "source_id": "src-1",
                            "label": "客户名单.xlsx",
                            "role": "data_source",
                        }
                    ],
                },
            )
        )
        session.commit()
    return inspection_id


def test_template_inspection_detail_is_task_scoped(tmp_path: Path) -> None:
    app = template_test_app(tmp_path)
    task_id = "33333333-3333-3333-3333-333333333333"
    other_task_id = "44444444-4444-4444-4444-444444444444"
    uploaded_file_id = "55555555-5555-5555-5555-555555555555"
    inspection_id = seed_inspection(
        app,
        task_id=task_id,
        uploaded_file_id=uploaded_file_id,
    )

    with TestClient(app) as client:
        response = client.get(
            f"/api/v1/tasks/{task_id}/template-inspections/{inspection_id}"
        )
        foreign_response = client.get(
            f"/api/v1/tasks/{other_task_id}/template-inspections/{inspection_id}"
        )

    assert response.status_code == 200
    assert response.json() == {
        "inspection_id": inspection_id,
        "task_id": task_id,
        "status": "blocked",
        "diagnostics": [
            {
                "code": "TEMPLATE_MARKER_UNCLOSED",
                "severity": "error",
                "message": "模板控制块未闭合",
                "locator": {
                    "part": "body",
                    "paragraph_index": 2,
                    "run_start": None,
                    "run_end": None,
                    "char_start": 12,
                    "char_end": 20,
                    "table_index": None,
                    "row_index": None,
                    "cell_index": None,
                    "sheet_name": None,
                    "row_number": None,
                    "column_number": None,
                    "unit_start_row": None,
                    "unit_end_row": None,
                    "slide_index": None,
                    "slide_number": None,
                    "shape_id": None,
                    "shape_name": None,
                    "shape_path": [],
                },
                "suggestion": "补齐闭合标记",
                "blocks_generation": True,
            }
        ],
        "required_fields": ["name", "address"],
        "mappings": [
            {
                "field_path": "name",
                "source_id": "src-1",
                "selector": "name",
            }
        ],
        "data_sources": [
            {
                "source_id": "src-1",
                "label": "客户名单.xlsx",
                "role": "data_source",
            }
        ],
    }
    assert foreign_response.status_code == 404


def test_task_creation_persists_and_announces_template_inspection(
    tmp_path: Path,
) -> None:
    app = template_test_app(tmp_path)
    fixture = (
        Path(__file__).resolve().parents[2]
        / "data"
        / "fixture"
        / "templates"
        / "docx-template-v01.docx"
    )

    with TestClient(app) as client:
        upload = client.post(
            "/api/v1/uploads",
            files={
                "file": (
                    fixture.name,
                    fixture.read_bytes(),
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        ).json()
        task = client.post(
            "/api/v1/tasks",
            json={
                "upload_ids": [upload["upload_id"]],
                "instruction": "使用模板生成客户报告",
            },
        ).json()

        with app.state.session_factory() as session:
            inspection = session.scalars(
                select(TemplateInspection)
                .join(
                    UploadedFile,
                    UploadedFile.id == TemplateInspection.uploaded_file_id,
                )
                .where(UploadedFile.task_id == task["task_id"])
            ).one()
            event = session.scalars(
                select(ExecutionEvent).where(
                    ExecutionEvent.task_id == task["task_id"],
                    ExecutionEvent.type == "template.diagnosed",
                )
            ).one()

    assert inspection.status in {"succeeded", "warning", "blocked"}
    assert inspection.diagnostics_json
    assert event.payload_json == {
        "inspection_id": inspection.id,
        "status": inspection.status,
    }


def test_task_creation_ignores_office_files_without_template_markers(
    tmp_path: Path,
) -> None:
    app = template_test_app(tmp_path)
    fixture = (
        Path(__file__).resolve().parents[2]
        / "data"
        / "fixture"
        / "samples"
        / "xlsx-minimal-v02.xlsx"
    )

    with TestClient(app) as client:
        upload = client.post(
            "/api/v1/uploads",
            files={
                "file": (
                    fixture.name,
                    fixture.read_bytes(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        ).json()
        response = client.post(
            "/api/v1/tasks",
            json={
                "upload_ids": [upload["upload_id"]],
                "instruction": "读取表格内容",
            },
        )

        with app.state.session_factory() as session:
            inspections = session.scalars(
                select(TemplateInspection)
                .join(
                    UploadedFile,
                    UploadedFile.id == TemplateInspection.uploaded_file_id,
                )
                .where(UploadedFile.task_id == response.json()["task_id"])
            ).all()

    assert response.status_code == 202
    assert inspections == []
