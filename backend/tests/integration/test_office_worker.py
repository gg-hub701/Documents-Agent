# pyright: reportMissingTypeStubs=false, reportArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
from __future__ import annotations

import hashlib
import json
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast
from uuid import UUID

import openpyxl
import pymupdf
import pytest
from app.api.schemas.tasks import TurnStatus
from app.api.schemas.uploads import SupportedFormat
from app.application.delivery import DeliveryService
from app.infrastructure.db.models.artifact import Artifact, ResultGroup
from app.infrastructure.db.models.job import Job, ToolInvocation, ValidationResult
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
from app.worker.artifact_publisher import ArtifactPublisher
from app.worker.composite_executor import (
    CompositeJobExecutor,
    LegacyReadToolHandler,
)
from app.worker.csv_edit import CsvEditHandler
from app.worker.csv_read import CsvReadHandler
from app.worker.document_convert import DocumentConversionHandler
from app.worker.lease import LeaseManager
from app.worker.office_edit import OfficeEditHandler
from app.worker.office_read import OfficeReadHandler
from app.worker.read_executor import ReadJobExecutor
from app.worker.runner import WorkerRunner
from app.worker.tool_registry import ToolRegistry
from docx import Document
from PIL import Image
from pptx import Presentation
from sqlalchemy import select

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
    office_gate: object | None = None,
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
    csv_read = CsvReadHandler()
    csv_edit = CsvEditHandler()
    document_convert = DocumentConversionHandler()
    registry.register(
        "document.read",
        {SupportedFormat.TXT, SupportedFormat.MD},
        LegacyReadToolHandler(legacy),
    )
    registry.register(
        "document.read",
        {SupportedFormat.CSV},
        csv_read,
    )
    registry.register(
        "document.read",
        {
            SupportedFormat.DOCX,
            SupportedFormat.XLSX,
            SupportedFormat.PPTX,
            SupportedFormat.PDF,
        },
        office_read,
    )
    registry.register(
        "document.edit",
        {SupportedFormat.DOCX, SupportedFormat.XLSX, SupportedFormat.PPTX},
        office_edit,
    )
    registry.register(
        "document.edit",
        {SupportedFormat.CSV},
        csv_edit,
    )
    registry.register(
        "document.convert",
        {
            SupportedFormat.DOCX,
            SupportedFormat.PPTX,
            SupportedFormat.CSV,
            SupportedFormat.XLSX,
            SupportedFormat.PNG,
            SupportedFormat.JPEG,
            SupportedFormat.WEBP,
        },
        document_convert,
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
        office_gate=cast(
            "OfficeComGate",
            office_gate
            or OfficeComGate(timeout_seconds=1, platform="linux"),
        ),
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


class PdfWritingGate:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[str] = []

    def _write(self, source_path: Path, output_path: Path, kind: str) -> Path:
        self.calls.append(kind)
        if self.fail:
            raise RuntimeError("conversion failed")
        document = pymupdf.open()
        page = document.new_page()
        page.insert_text((72, 72), f"{kind} converted")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        document.save(output_path)
        document.close()
        return output_path

    def render_word_to_pdf(
        self,
        source_path: str | Path,
        output_path: str | Path,
        workspace_root: str | Path,
    ) -> Path:
        del workspace_root
        return self._write(Path(source_path), Path(output_path), "word")

    def render_powerpoint_to_pdf(
        self,
        source_path: str | Path,
        output_path: str | Path,
        workspace_root: str | Path,
    ) -> Path:
        del workspace_root
        return self._write(
            Path(source_path),
            Path(output_path),
            "powerpoint",
        )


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
    assert answer.metadata_json["snapshot_id"] == snapshot.id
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
    original_bytes = fixture.source_path.read_bytes()
    fixture.sync_upload_hash()
    fixture.gateway.set_response(
        ModelOperation.UNDERSTAND,
        intent_payload(
            file_ids=(fixture.file_id,),
            task_kinds=("edit",),
            goal="把第一段改成更新后的内容",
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
        validations = session.scalars(
            select(ValidationResult).where(ValidationResult.artifact_id == artifact.id),
        ).all()
    assert artifact.state == "published"
    assert job.result_artifact_id == artifact.id
    assert validations
    assert all(row.status == "passed" for row in validations)
    assert fixture.source_path.read_bytes() == original_bytes
    output_path = fixture.database.settings.data_dir / artifact.relative_path
    output_bytes = output_path.read_bytes()
    assert artifact.sha256 == hashlib.sha256(output_bytes).hexdigest()
    assert artifact.size_bytes == len(output_bytes)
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
            goal="把最后一段改成更新后的内容",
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
        invocation = session.scalar(select(ToolInvocation))
    assert artifacts == []
    assert job is not None
    assert job.status == "failed"
    assert invocation is not None
    assert "plan" not in invocation.request_json
    publish_dir = (
        fixture.database.settings.data_dir / "tasks" / job.task_id / "artifacts"
    )
    assert not publish_dir.exists() or not any(publish_dir.iterdir())


@pytest.mark.asyncio
async def test_worker_retains_validated_plan_when_execution_fails(
    tmp_path: Path,
) -> None:
    fixture = make_worker_env(
        tmp_path,
        file_name="report.docx",
        file_format="docx",
        instruction="把不存在的段落改成新内容",
    )
    document = Document()
    document.add_paragraph("Only paragraph")
    document.save(str(fixture.source_path))
    fixture.sync_upload_hash()
    fixture.gateway.set_response(
        ModelOperation.UNDERSTAND,
        intent_payload(
            file_ids=(fixture.file_id,),
            task_kinds=("edit",),
            goal="把不存在的段落改成新内容",
            outputs=[{"label": "updated.docx", "format": "docx"}],
        ),
    )
    fixture.gateway.set_response(
        ModelOperation.GENERATE_SPEC,
        {
            "operations": [
                {
                    "operation": "replace_paragraph",
                    "locator": {"part": "body", "paragraph_index": 99},
                    "text": "Updated content",
                },
            ],
            "refresh_fields": False,
        },
    )

    result = await fixture.runner.run_once()

    assert result.turn_status is TurnStatus.FAILED
    with fixture.database.sessions() as session:
        invocation = session.scalar(select(ToolInvocation))
        artifacts = session.scalars(select(Artifact)).all()
    assert invocation is not None
    assert invocation.request_json["plan"]["operations"][0]["locator"][
        "paragraph_index"
    ] == 99
    assert invocation.request_json["plan_sha256"]
    assert artifacts == []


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
            goal="清理表格空白",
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
        artifacts = session.scalars(select(Artifact)).all()
    assert answer is not None
    assert "slide:1" in answer.content
    assert "Roadmap" in answer.content
    assert snapshot is not None
    assert artifacts == []


@pytest.mark.asyncio
async def test_worker_reads_csv_end_to_end(tmp_path: Path) -> None:
    fixture = make_worker_env(
        tmp_path,
        file_name="orders.csv",
        file_format="csv",
    )
    fixture.source_path.write_text(
        "name,amount\nAlice,10\nBob,20\n",
        encoding="utf-8",
    )
    fixture.sync_upload_hash()
    fixture.gateway.set_response(
        ModelOperation.UNDERSTAND,
        intent_payload(
            file_ids=(fixture.file_id,),
            selected_role="data_source",
        ),
    )

    result = await fixture.runner.run_once()

    assert result.turn_status is TurnStatus.SUCCEEDED
    with fixture.database.sessions() as session:
        answer = session.scalar(
            select(Message).where(Message.role == "assistant"),
        )
        snapshot = session.scalar(select(SnapshotRow))
        artifacts = session.scalars(select(Artifact)).all()
    assert answer is not None
    assert "row:2" in answer.content
    assert snapshot is not None
    assert snapshot.format == "csv"
    assert artifacts == []


@pytest.mark.asyncio
async def test_worker_edits_csv_and_publishes_artifact(tmp_path: Path) -> None:
    fixture = make_worker_env(
        tmp_path,
        file_name="orders.csv",
        file_format="csv",
        instruction="清理表格空白并去重",
    )
    fixture.source_path.write_text(
        "name,amount\n Alice ,10\nAlice,10\nBob,20\n",
        encoding="utf-8",
    )
    original_bytes = fixture.source_path.read_bytes()
    fixture.sync_upload_hash()
    fixture.gateway.set_response(
        ModelOperation.UNDERSTAND,
        intent_payload(
            file_ids=(fixture.file_id,),
            task_kinds=("edit",),
            selected_role="data_source",
            goal="清理表格空白并去重",
            outputs=[{"label": "cleaned.csv", "format": "csv"}],
        ),
    )
    fixture.gateway.set_response(
        ModelOperation.GENERATE_SPEC,
        {
            "trim_whitespace": True,
            "deduplicate_columns": ["name", "amount"],
        },
    )

    result = await fixture.runner.run_once()

    assert result.turn_status is TurnStatus.SUCCEEDED
    with fixture.database.sessions() as session:
        artifact = session.scalar(select(Artifact))
        job = session.scalar(select(Job))
    assert artifact is not None
    assert job is not None
    assert job.result_artifact_id == artifact.id
    assert fixture.source_path.read_bytes() == original_bytes
    output_path = fixture.database.settings.data_dir / artifact.relative_path
    assert output_path.read_text(encoding="utf-8") == (
        "name,amount\nAlice,10\nBob,20\n"
    )


@pytest.mark.asyncio
async def test_worker_reads_pdf_end_to_end(tmp_path: Path) -> None:
    fixture = make_worker_env(
        tmp_path,
        file_name="invoice.pdf",
        file_format="pdf",
    )
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "Invoice total 42")
    document.save(fixture.source_path)
    document.close()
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
        artifacts = session.scalars(select(Artifact)).all()
    assert answer is not None
    assert "page:1" in answer.content
    assert snapshot is not None
    assert snapshot.format == "pdf"
    assert artifacts == []


@pytest.mark.asyncio
async def test_worker_uses_ocr_for_a_scanned_pdf(tmp_path: Path) -> None:
    fixture = make_worker_env(
        tmp_path,
        file_name="scan.pdf",
        file_format="pdf",
    )
    document = pymupdf.open()
    document.new_page(width=300, height=240)
    document.save(fixture.source_path)
    document.close()
    fixture.sync_upload_hash()
    fixture.gateway.set_response(
        ModelOperation.UNDERSTAND,
        intent_payload(file_ids=(fixture.file_id,)),
    )
    fixture.gateway.set_response(
        ModelOperation.VISION,
        {
            "pages": [
                {
                    "page_number": 1,
                    "text": "Scanned invoice total 42",
                    "confidence": 0.91,
                },
            ],
        },
    )

    result = await fixture.runner.run_once()

    assert result.turn_status is TurnStatus.WARNING
    with fixture.database.sessions() as session:
        answer = session.scalar(
            select(Message).where(Message.role == "assistant"),
        )
        snapshot = session.scalar(select(SnapshotRow))
    assert answer is not None
    assert "Scanned invoice total 42" in answer.content
    assert "page:1" in answer.content
    assert snapshot is not None
    assert "PDF_OCR_APPLIED:1" in snapshot.metadata_json["warnings"]


@pytest.mark.asyncio
async def test_worker_converts_docx_to_pdf_and_publishes(tmp_path: Path) -> None:
    gate = PdfWritingGate()
    fixture = make_worker_env(
        tmp_path,
        file_name="report.docx",
        file_format="docx",
        instruction="将 Word 转为 PDF",
        office_gate=gate,
    )
    document = Document()
    document.add_paragraph("Word content")
    document.save(fixture.source_path)
    original_bytes = fixture.source_path.read_bytes()
    fixture.sync_upload_hash()
    fixture.gateway.set_response(
        ModelOperation.UNDERSTAND,
        intent_payload(
            file_ids=(fixture.file_id,),
            task_kinds=("convert",),
            conversion_targets=[
                {"source_format": "docx", "target_format": "pdf"},
            ],
        ),
    )

    result = await fixture.runner.run_once()

    assert result.turn_status is TurnStatus.SUCCEEDED
    assert gate.calls == ["word"]
    assert fixture.source_path.read_bytes() == original_bytes
    with fixture.database.sessions() as session:
        artifact = session.scalar(select(Artifact))
        job = session.scalar(select(Job))
    assert artifact is not None
    assert artifact.format == "pdf"
    assert artifact.state == "published"
    assert job is not None
    assert job.result_artifact_id == artifact.id
    output_path = fixture.database.settings.data_dir / artifact.relative_path
    with pymupdf.open(output_path) as converted:
        assert len(converted) == 1


@pytest.mark.asyncio
async def test_worker_converts_pptx_to_pdf_and_publishes(tmp_path: Path) -> None:
    gate = PdfWritingGate()
    fixture = make_worker_env(
        tmp_path,
        file_name="deck.pptx",
        file_format="pptx",
        instruction="将 PPT 转为 PDF",
        office_gate=gate,
    )
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    box = slide.shapes.add_textbox(100, 100, 500, 100)
    box.text_frame.text = "Slide content"
    presentation.save(fixture.source_path)
    fixture.sync_upload_hash()
    fixture.gateway.set_response(
        ModelOperation.UNDERSTAND,
        intent_payload(
            file_ids=(fixture.file_id,),
            task_kinds=("convert",),
            conversion_targets=[
                {"source_format": "pptx", "target_format": "pdf"},
            ],
        ),
    )

    result = await fixture.runner.run_once()

    assert result.turn_status is TurnStatus.SUCCEEDED
    assert gate.calls == ["powerpoint"]
    with fixture.database.sessions() as session:
        artifact = session.scalar(select(Artifact))
    assert artifact is not None
    assert artifact.format == "pdf"


@pytest.mark.asyncio
async def test_worker_converts_csv_to_xlsx_and_publishes(tmp_path: Path) -> None:
    fixture = make_worker_env(
        tmp_path,
        file_name="orders.csv",
        file_format="csv",
        instruction="将 CSV 转为 Excel",
    )
    fixture.source_path.write_text(
        "name,amount\nAlice,10\nBob,20\n",
        encoding="utf-8",
    )
    original_bytes = fixture.source_path.read_bytes()
    fixture.sync_upload_hash()
    fixture.gateway.set_response(
        ModelOperation.UNDERSTAND,
        intent_payload(
            file_ids=(fixture.file_id,),
            task_kinds=("convert",),
            selected_role="conversion_input",
            conversion_targets=[
                {"source_format": "csv", "target_format": "xlsx"},
            ],
        ),
    )

    result = await fixture.runner.run_once()

    assert result.turn_status is TurnStatus.WARNING
    assert fixture.source_path.read_bytes() == original_bytes
    with fixture.database.sessions() as session:
        artifact = session.scalar(select(Artifact))
        job = session.scalar(select(Job))
        assert artifact is not None
        assert job is not None
        assert job.warning_codes_json == ["CSV_TYPES_INFERRED_AS_TEXT"]
    assert artifact.format == "xlsx"
    assert artifact.state == "published"
    assert job.result_artifact_id == artifact.id
    assert job.result_group_id is None
    output_path = fixture.database.settings.data_dir / artifact.relative_path
    workbook = openpyxl.load_workbook(output_path, data_only=False)
    assert workbook.sheetnames == ["Data"]
    assert workbook["Data"]["A2"].value == "Alice"
    workbook.close()


@pytest.mark.asyncio
async def test_worker_exports_every_xlsx_sheet_as_ordered_csv_group(
    tmp_path: Path,
) -> None:
    fixture = make_worker_env(
        tmp_path,
        file_name="book.xlsx",
        file_format="xlsx",
        instruction="将每个工作表导出为 CSV",
    )
    workbook = openpyxl.Workbook()
    sales = workbook.active
    assert sales is not None
    sales.title = "Sales"
    sales.append(["name", "amount"])
    sales.append(["Alice", 10])
    ops = workbook.create_sheet("Ops")
    ops.append(["name", "amount"])
    ops.append(["Bob", 20])
    empty = workbook.create_sheet("Empty")
    empty.cell(row=1, column=1, value=None)
    workbook.save(fixture.source_path)
    workbook.close()
    original_bytes = fixture.source_path.read_bytes()
    fixture.sync_upload_hash()
    fixture.gateway.set_response(
        ModelOperation.UNDERSTAND,
        intent_payload(
            file_ids=(fixture.file_id,),
            task_kinds=("convert",),
            selected_role="conversion_input",
            conversion_targets=[
                {"source_format": "xlsx", "target_format": "csv"},
            ],
        ),
    )

    result = await fixture.runner.run_once()

    assert result.turn_status is TurnStatus.WARNING
    assert fixture.source_path.read_bytes() == original_bytes
    with fixture.database.sessions() as session:
        group = session.scalar(select(ResultGroup))
        job = session.scalar(select(Job))
        artifacts = session.scalars(select(Artifact)).all()
        assert group is not None
        assert job is not None
        manifest_ids = [
            item["artifact_id"] for item in group.manifest_json["files"]
        ]
        by_id = {artifact.id: artifact for artifact in artifacts}
        ordered = [by_id[artifact_id] for artifact_id in manifest_ids]
        archive = DeliveryService(
            session,
            fixture.database.settings,
        ).result_group_archive(UUID(group.id))
    assert job.result_group_id == group.id
    assert job.result_artifact_id is None
    assert job.current_artifact_id == manifest_ids[0]
    assert "EMPTY_SHEET:Empty" in job.warning_codes_json
    assert [artifact.format for artifact in ordered] == ["csv", "csv", "csv"]
    assert [artifact.metadata_json["file_name"] for artifact in ordered] == [
        "Sales.csv",
        "Ops.csv",
        "Empty.csv",
    ]
    output_dir = fixture.database.settings.data_dir
    assert (output_dir / ordered[0].relative_path).read_text(
        encoding="utf-8",
    ) == "name,amount\nAlice,10\n"
    assert (output_dir / ordered[1].relative_path).read_text(
        encoding="utf-8",
    ) == "name,amount\nBob,20\n"
    assert (output_dir / ordered[2].relative_path).read_text(
        encoding="utf-8",
    ) == '""\n'
    with zipfile.ZipFile(archive.path) as zip_file:
        manifest = json.loads(zip_file.read("manifest.json"))
        assert [item["name"] for item in manifest["files"]] == [
            "Sales.csv",
            "Ops.csv",
            "Empty.csv",
        ]
        assert zip_file.read("Sales.csv") == b"name,amount\nAlice,10\n"


@pytest.mark.asyncio
async def test_worker_converts_transparent_png_to_jpeg_and_publishes(
    tmp_path: Path,
) -> None:
    fixture = make_worker_env(
        tmp_path,
        file_name="transparent.png",
        file_format="png",
        instruction="将 PNG 转为 JPEG",
    )
    with Image.new("RGBA", (32, 24), (0, 0, 0, 0)) as image:
        image.putpixel((10, 10), (20, 160, 80, 255))
        image.save(fixture.source_path, format="PNG")
    original_bytes = fixture.source_path.read_bytes()
    fixture.sync_upload_hash()
    fixture.gateway.set_response(
        ModelOperation.UNDERSTAND,
        intent_payload(
            file_ids=(fixture.file_id,),
            task_kinds=("convert",),
            selected_role="conversion_input",
            conversion_targets=[
                {"source_format": "png", "target_format": "jpeg"},
            ],
        ),
    )

    result = await fixture.runner.run_once()

    assert result.turn_status is TurnStatus.WARNING
    assert fixture.source_path.read_bytes() == original_bytes
    with fixture.database.sessions() as session:
        artifact = session.scalar(select(Artifact))
        job = session.scalar(select(Job))
        assert artifact is not None
        assert job is not None
        assert job.warning_codes_json == ["TRANSPARENT_BACKGROUND_FLATTENED"]
    assert artifact.format == "jpeg"
    assert artifact.state == "published"
    assert job.result_artifact_id == artifact.id
    output_path = fixture.database.settings.data_dir / artifact.relative_path
    with Image.open(output_path) as converted:
        assert converted.format == "JPEG"
        red, green, blue = cast(
            tuple[int, int, int],
            converted.convert("RGB").getpixel((0, 0)),
        )
    assert red > 240
    assert green > 240
    assert blue > 240


@pytest.mark.asyncio
async def test_worker_conversion_failure_publishes_no_artifact(
    tmp_path: Path,
) -> None:
    gate = PdfWritingGate(fail=True)
    fixture = make_worker_env(
        tmp_path,
        file_name="report.docx",
        file_format="docx",
        instruction="将 Word 转为 PDF",
        office_gate=gate,
    )
    document = Document()
    document.add_paragraph("Word content")
    document.save(fixture.source_path)
    fixture.sync_upload_hash()
    fixture.gateway.set_response(
        ModelOperation.UNDERSTAND,
        intent_payload(
            file_ids=(fixture.file_id,),
            task_kinds=("convert",),
            conversion_targets=[
                {"source_format": "docx", "target_format": "pdf"},
            ],
        ),
    )

    result = await fixture.runner.run_once()

    assert result.turn_status is TurnStatus.FAILED
    with fixture.database.sessions() as session:
        artifacts = session.scalars(select(Artifact)).all()
        job = session.scalar(select(Job))
    assert artifacts == []
    assert job is not None
    assert job.status == "failed"
