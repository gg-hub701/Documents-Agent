from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast
from uuid import UUID

import openpyxl
import pytest
from app.api.schemas.tasks import TurnStatus
from app.api.schemas.uploads import SupportedFormat
from app.infrastructure.db.models.artifact import Artifact
from app.infrastructure.db.models.job import Job, ValidationResult
from app.infrastructure.db.models.task import Message
from app.infrastructure.db.models.upload import (
    DocumentSnapshot as SnapshotRow,
)
from app.infrastructure.db.models.upload import (
    UploadedFile,
)
from app.infrastructure.model_gateway import FakeModelGateway, ModelOperation
from app.infrastructure.office.gate import OfficeComGate
from app.scheduling.capabilities import StaticCapabilityDirectory
from app.worker.composite_executor import CompositeJobExecutor
from app.worker.lease import LeaseManager
from app.worker.read_executor import ReadJobExecutor
from app.worker.runner import WorkerRunner
from app.worker.tool_registry import ToolHandler, ToolRegistry
from docx import Document
from pptx import Presentation
from sqlalchemy import select

from backend.app.worker.artifact_publisher import ArtifactPublisher
from backend.app.worker.office_edit import OfficeEditHandler
from backend.app.worker.office_read import OfficeReadHandler
from backend.tests.support.agent_fixtures import (
    create_task_with_turn,
    fixed_clock,
    intent_payload,
    prepare_database,
)

if TYPE_CHECKING:
    from backend.tests.support.agent_fixtures import TestDatabase


@dataclass
class WorkerOfficeFixture:
    database: TestDatabase
    runner: WorkerRunner
    gateway: FakeModelGateway
    source_path: Path
    file_id: UUID

    def sync_upload_hash(self) -> None:
        content = self.source_path.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        with self.database.sessions() as session:
            uploaded = session.get(UploadedFile, str(self.file_id))
            assert uploaded is not None
            uploaded.sha256 = digest
            uploaded.size_bytes = len(content)
            session.commit()


def make_worker_env(
    tmp_path: Path,
    *,
    file_name: str,
    file_format: str,
    instruction: str = "读取文档并总结",
) -> WorkerOfficeFixture:
    database = prepare_database(tmp_path)
    _, _, file_ids = create_task_with_turn(
        database.sessions,
        instruction=instruction,
        files=[(file_name, file_format, {})],
    )
    file_id = file_ids[file_name]
    with database.sessions() as session:
        uploaded = session.get(UploadedFile, str(file_id))
        assert uploaded is not None
        source_path = database.settings.data_dir / uploaded.stored_name
        source_path.parent.mkdir(parents=True, exist_ok=True)
        source_path.write_bytes(b"")
        session.commit()
    clock = fixed_clock()
    gateway = FakeModelGateway()
    legacy = ReadJobExecutor(
        session_factory=database.sessions,
        clock=clock,
        data_dir=database.settings.data_dir,
    )
    registry = ToolRegistry()
    office_read = OfficeReadHandler()
    office_edit = OfficeEditHandler()
    registry.register(
        "document.read",
        {SupportedFormat.TXT, SupportedFormat.MD, SupportedFormat.CSV},
        cast(ToolHandler, legacy),
    )
    registry.register(
        "document.read",
        {SupportedFormat.DOCX, SupportedFormat.XLSX, SupportedFormat.PPTX},
        office_read,
    )
    registry.register(
        "document.edit",
        {SupportedFormat.DOCX, SupportedFormat.XLSX, SupportedFormat.PPTX},
        office_edit,
    )
    publisher = ArtifactPublisher(
        session_factory=database.sessions,
        clock=clock,
        data_dir=database.settings.data_dir,
    )
    executor = CompositeJobExecutor(
        session_factory=database.sessions,
        clock=clock,
        data_dir=database.settings.data_dir,
        gateway=gateway,
        office_gate=OfficeComGate(timeout_seconds=1, platform="linux"),
        registry=registry,
        publisher=publisher,
        legacy_read=legacy,
    )
    runner = WorkerRunner(
        session_factory=database.sessions,
        clock=clock,
        gateway=gateway,
        lease=LeaseManager(
            database.sessions,
            clock,
            worker_id="office-worker-test",
        ),
        capabilities=StaticCapabilityDirectory.m1_default(),
        executor=executor,
        idle_sleep_seconds=0.0,
    )
    return WorkerOfficeFixture(database, runner, gateway, source_path, file_id)


@pytest.mark.asyncio
async def test_worker_reads_docx_end_to_end(tmp_path: Path) -> None:
    fixture = make_worker_env(tmp_path, file_name="report.docx", file_format="docx")
    document = Document()
    document.add_paragraph("Quarterly revenue grew.")
    document.save(str(fixture.source_path))
    fixture.sync_upload_hash()
    fixture.gateway.set_response(
        ModelOperation.UNDERSTAND,
        intent_payload(file_ids=(fixture.file_id,)),
    )

    result = await fixture.runner.run_once()

    assert result.turn_status is TurnStatus.SUCCEEDED
    with fixture.database.sessions() as session:
        answer = session.scalar(
            select(Message).where(Message.role == "assistant"),
        )
        snapshot = session.scalar(select(SnapshotRow))
        artifact = session.scalar(select(Artifact))
    assert answer is not None
    assert "Quarterly revenue grew" in answer.content
    assert snapshot is not None
    assert artifact is None


@pytest.mark.asyncio
async def test_worker_edits_docx_and_publishes_artifact(tmp_path: Path) -> None:
    fixture = make_worker_env(
        tmp_path,
        file_name="report.docx",
        file_format="docx",
        instruction="把第一段改成更新后的内容",
    )
    document = Document()
    document.add_paragraph("Old content")
    document.save(str(fixture.source_path))
    fixture.sync_upload_hash()
    fixture.gateway.set_response(
        ModelOperation.UNDERSTAND,
        intent_payload(
            file_ids=(fixture.file_id,),
            task_kinds=("edit",),
            outputs=[{"label": "updated.docx", "format": "docx"}],
        ),
    )
    fixture.gateway.set_response(
        ModelOperation.GENERATE_SPEC,
        {
            "operations": [
                {
                    "operation": "replace_paragraph",
                    "locator": {"part": "body", "paragraph_index": 0},
                    "text": "Updated content",
                },
            ],
            "refresh_fields": False,
        },
    )

    result = await fixture.runner.run_once()

    assert result.turn_status is TurnStatus.SUCCEEDED
    with fixture.database.sessions() as session:
        artifact = session.scalar(select(Artifact))
        job = session.scalar(select(Job))
        assert artifact is not None
        assert job is not None
        validation = session.scalar(
            select(ValidationResult).where(ValidationResult.artifact_id == artifact.id),
        )
    assert artifact.state == "published"
    assert job.result_artifact_id == artifact.id
    assert validation is not None
    assert validation.status == "passed"
    output_path = fixture.database.settings.data_dir / artifact.relative_path
    assert "Updated content" in "\n".join(
        paragraph.text for paragraph in Document(str(output_path)).paragraphs
    )


@pytest.mark.asyncio
async def test_worker_rejects_negative_word_locator_without_artifact(
    tmp_path: Path,
) -> None:
    fixture = make_worker_env(
        tmp_path,
        file_name="report.docx",
        file_format="docx",
        instruction="把最后一段改成更新后的内容",
    )
    document = Document()
    document.add_paragraph("First content")
    document.add_paragraph("Last content")
    document.save(str(fixture.source_path))
    fixture.sync_upload_hash()
    fixture.gateway.set_response(
        ModelOperation.UNDERSTAND,
        intent_payload(
            file_ids=(fixture.file_id,),
            task_kinds=("edit",),
            outputs=[{"label": "updated.docx", "format": "docx"}],
        ),
    )
    fixture.gateway.set_response(
        ModelOperation.GENERATE_SPEC,
        {
            "operations": [
                {
                    "operation": "replace_paragraph",
                    "locator": {"part": "body", "paragraph_index": -1},
                    "text": "Updated content",
                },
            ],
            "refresh_fields": False,
        },
    )

    result = await fixture.runner.run_once()

    assert result.turn_status is TurnStatus.FAILED
    with fixture.database.sessions() as session:
        artifacts = session.scalars(select(Artifact)).all()
        job = session.scalar(select(Job))
    assert artifacts == []
    assert job is not None
    assert job.status == "failed"
    publish_dir = (
        fixture.database.settings.data_dir / "tasks" / job.task_id / "artifacts"
    )
    assert not publish_dir.exists() or not any(publish_dir.iterdir())


@pytest.mark.asyncio
async def test_worker_edits_xlsx_end_to_end(tmp_path: Path) -> None:
    fixture = make_worker_env(
        tmp_path,
        file_name="budget.xlsx",
        file_format="xlsx",
        instruction="清理表格空白",
    )
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Data"
    sheet.append([" Name "])
    workbook.save(str(fixture.source_path))
    fixture.sync_upload_hash()
    fixture.gateway.set_response(
        ModelOperation.UNDERSTAND,
        intent_payload(
            file_ids=(fixture.file_id,),
            task_kinds=("edit",),
            outputs=[{"label": "cleaned.xlsx", "format": "xlsx"}],
        ),
    )
    fixture.gateway.set_response(
        ModelOperation.GENERATE_SPEC,
        {
            "operations": [
                {"operation": "clean_whitespace", "sheet": "Data"},
            ],
            "expected_cells": {"Data!A1": "Name"},
        },
    )

    result = await fixture.runner.run_once()

    assert result.turn_status is TurnStatus.SUCCEEDED
    with fixture.database.sessions() as session:
        artifact = session.scalar(select(Artifact))
        assert artifact is not None
        validation = session.scalar(
            select(ValidationResult).where(ValidationResult.artifact_id == artifact.id),
        )
    assert validation is not None
    assert validation.status == "passed"
    output = openpyxl.load_workbook(
        fixture.database.settings.data_dir / artifact.relative_path,
        data_only=True,
    )
    assert output["Data"]["A1"].value == "Name"


@pytest.mark.asyncio
async def test_worker_reads_pptx_end_to_end(tmp_path: Path) -> None:
    fixture = make_worker_env(
        tmp_path,
        file_name="deck.pptx",
        file_format="pptx",
    )
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[1])
    slide_title = slide.shapes.title
    assert slide_title is not None
    slide_title.text = "Roadmap"
    presentation.save(str(fixture.source_path))
    fixture.sync_upload_hash()
    fixture.gateway.set_response(
        ModelOperation.UNDERSTAND,
        intent_payload(file_ids=(fixture.file_id,)),
    )

    result = await fixture.runner.run_once()

    assert result.turn_status is TurnStatus.SUCCEEDED
    with fixture.database.sessions() as session:
        answer = session.scalar(
            select(Message).where(Message.role == "assistant"),
        )
        snapshot = session.scalar(select(SnapshotRow))
        artifact = session.scalar(select(Artifact))
    assert answer is not None
    assert "slide:1" in answer.content
    assert snapshot is not None
    assert artifact is None
