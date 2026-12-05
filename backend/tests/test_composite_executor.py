import hashlib
import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import openpyxl
import pytest
from app.api.schemas.uploads import SupportedFormat
from app.infrastructure.db.models.artifact import Artifact
from app.infrastructure.db.models.job import (
    Job,
    JobAttempt,
    ToolInvocation,
    ValidationResult,
)
from app.infrastructure.db.models.upload import ContentChunk, UploadedFile
from app.infrastructure.model_gateway import FakeModelGateway, ModelOperation
from app.infrastructure.office.gate import OfficeComGate
from app.worker.artifact_publisher import ArtifactPublisher
from app.worker.composite_executor import (
    CompositeJobExecutor,
    LegacyReadToolHandler,
)
from app.worker.csv_edit import CsvEditHandler
from app.worker.csv_read import CsvReadHandler
from app.worker.executor import JobExecutionOutcome, JobExecutionRequest
from app.worker.office_edit import OfficeEditHandler
from app.worker.office_read import OfficeReadHandler
from app.worker.tool_registry import ToolRegistry
from docx import Document
from pydantic import JsonValue
from sqlalchemy import func, select

from backend.tests.support.agent_fixtures import (
    TestDatabase,
    create_task_with_turn,
    fixed_clock,
    prepare_database,
)


class RecordingLegacyRead:
    def __init__(self) -> None:
        self.requests: list[JobExecutionRequest] = []

    async def execute(self, request: JobExecutionRequest) -> JobExecutionOutcome:
        self.requests.append(request)
        return JobExecutionOutcome.succeeded("legacy read")


@dataclass
class CompositeFixture:
    database: TestDatabase
    executor: CompositeJobExecutor
    request: JobExecutionRequest
    legacy: RecordingLegacyRead


def make_composite_fixture(
    tmp_path: Path,
    *,
    file_format: str = "docx",
    job_type: str = "read",
    tool_name: str = "document.read",
    edit_plan: dict[str, JsonValue] | None = None,
) -> CompositeFixture:
    database = prepare_database(tmp_path)
    file_name = f"source.{file_format}"
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[(file_name, file_format, {})],
    )
    if file_format == "docx":
        document = Document()
        document.add_paragraph("Quarterly revenue grew.")
        buffer = io.BytesIO()
        document.save(buffer)
        body = buffer.getvalue()
    elif file_format == "xlsx":
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        assert sheet is not None
        sheet.title = "Data"
        sheet.append(["Name", "Amount"])
        sheet.append(["Alice", 10])
        buffer = io.BytesIO()
        workbook.save(buffer)
        body = buffer.getvalue()
    elif file_format == "pptx":
        from pptx import Presentation

        presentation = Presentation()
        slide = presentation.slides.add_slide(presentation.slide_layouts[1])
        slide_title = slide.shapes.title
        assert slide_title is not None
        slide_title.text = "Roadmap"
        buffer = io.BytesIO()
        presentation.save(buffer)
        body = buffer.getvalue()
    elif file_format == "csv":
        body = b"name,amount\nAlice,10\nBob,20\n"
    else:
        body = b"plain text"
    digest = hashlib.sha256(body).hexdigest()
    with database.sessions() as session:
        uploaded = session.get(UploadedFile, str(file_ids[file_name]))
        assert uploaded is not None
        uploaded.sha256 = digest
        uploaded.size_bytes = len(body)
        source_path = database.settings.data_dir / uploaded.stored_name
        source_path.parent.mkdir(parents=True, exist_ok=True)
        source_path.write_bytes(body)
        job_id = str(uuid4())
        attempt_id = str(uuid4())
        session.add(
            Job(
                id=job_id,
                task_id=task_id,
                turn_id=turn_id,
                plan_index=0,
                job_type=job_type,
                goal="office job",
                status="planned",
                dependency_state="ready",
                artifact_slot=(
                    f"{job_type}-1-output" if job_type != "read" else None
                ),
                target_format=file_format if job_type != "read" else None,
                execution_spec_json={"tool": tool_name, "arguments": {}},
                created_at=fixed_clock().now(),
            ),
        )
        session.flush()
        session.add(
            JobAttempt(
                id=attempt_id,
                job_id=job_id,
                attempt_no=1,
                status="running",
                started_at=fixed_clock().now(),
            ),
        )
        session.commit()
    gateway = FakeModelGateway(
        responses=(
            {ModelOperation.GENERATE_SPEC: edit_plan}
            if edit_plan is not None
            else {}
        ),
    )
    registry = ToolRegistry()
    office_read = OfficeReadHandler()
    office_edit = OfficeEditHandler()
    csv_read = CsvReadHandler()
    csv_edit = CsvEditHandler()
    legacy = RecordingLegacyRead()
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
        {SupportedFormat.DOCX, SupportedFormat.XLSX, SupportedFormat.PPTX},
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
    publisher = ArtifactPublisher(
        session_factory=database.sessions,
        clock=fixed_clock(),
        data_dir=database.settings.data_dir,
    )
    executor = CompositeJobExecutor(
        session_factory=database.sessions,
        clock=fixed_clock(),
        data_dir=database.settings.data_dir,
        gateway=gateway,
        office_gate=OfficeComGate(timeout_seconds=1, platform="linux"),
        registry=registry,
        publisher=publisher,
        legacy_read=legacy,
    )
    request = JobExecutionRequest(
        task_id=task_id,
        turn_id=turn_id,
        job_id=job_id,
        plan_job_id=f"{job_type}-1",
        job_type=job_type,
        goal="office job",
        artifact_slot=(
            f"{job_type}-1-output" if job_type != "read" else None
        ),
        target_format=file_format if job_type != "read" else None,
        execution_spec={"tool": tool_name, "arguments": {}},
        attempt_id=attempt_id,
        frozen_inputs=(
            ("upload", str(file_ids[file_name]), "source_file", digest),
        ),
    )
    return CompositeFixture(database, executor, request, legacy)


@pytest.mark.asyncio
async def test_composite_executor_runs_office_read_and_persists_snapshot(
    tmp_path: Path,
) -> None:
    fixture = make_composite_fixture(tmp_path)

    outcome = await fixture.executor.execute(fixture.request)

    assert outcome.status == "succeeded"
    with fixture.database.sessions() as session:
        assert session.scalar(select(func.count(ContentChunk.id))) == 1
        assert session.scalar(select(func.count(Artifact.id))) == 0
        invocation = session.scalar(select(ToolInvocation))
        job = session.get(Job, fixture.request.job_id)
        attempt = session.get(JobAttempt, fixture.request.attempt_id)
    assert invocation is not None
    assert invocation.status == "succeeded"
    assert job is not None
    assert job.model_call_count == 0
    assert job.tool_call_count == 1
    assert attempt is not None
    assert attempt.tool_call_count == 1


@pytest.mark.asyncio
async def test_composite_executor_runs_office_edit_and_publishes(
    tmp_path: Path,
) -> None:
    edit_plan: dict[str, JsonValue] = {
        "operations": [
            {
                "operation": "replace_paragraph",
                "locator": {"part": "body", "paragraph_index": 0},
                "text": "Updated content",
            },
        ],
        "refresh_fields": False,
    }
    fixture = make_composite_fixture(
        tmp_path,
        job_type="edit",
        tool_name="document.edit",
        edit_plan=edit_plan,
    )
    outcome = await fixture.executor.execute(
        fixture.request,
    )

    assert outcome.status == "succeeded"
    with fixture.database.sessions() as session:
        artifact = session.scalar(select(Artifact))
        job = session.get(Job, fixture.request.job_id)
        invocation = session.scalar(select(ToolInvocation))
        validation = session.scalar(select(ValidationResult))
    assert artifact is not None
    assert job is not None
    assert invocation is not None
    assert validation is not None
    assert artifact.state == "published"
    assert job.result_artifact_id == artifact.id
    expected_plan: dict[str, Any] = {
        "operations": [
            {
                "operation": "replace_paragraph",
                "locator": {"part": "body", "paragraph_index": 0},
                "text": "Updated content",
                "style_name": None,
                "font_name": None,
                "font_color": None,
                "font_size_pt": None,
                "bold": None,
                "italic": None,
                "underline": None,
                "alignment": None,
                "line_spacing": None,
                "space_before_pt": None,
                "space_after_pt": None,
                "first_line_indent_pt": None,
                "left_indent_pt": None,
                "right_indent_pt": None,
                "page_break_before": None,
                "section_index": None,
                "margins_pt": {},
                "row_values": [],
            },
        ],
        "refresh_fields": False,
    }
    canonical = json.dumps(
        expected_plan,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    expected_digest = hashlib.sha256(canonical).hexdigest()
    for payload in (
        invocation.request_json,
        invocation.result_json,
        validation.evidence_json,
        artifact.metadata_json,
    ):
        assert payload["plan"] == expected_plan
        assert payload["plan_sha256"] == expected_digest


@pytest.mark.asyncio
@pytest.mark.parametrize("file_format", ["txt", "md"])
async def test_composite_executor_delegates_legacy_read(
    tmp_path: Path,
    file_format: str,
) -> None:
    fixture = make_composite_fixture(tmp_path, file_format=file_format)
    outcome = await fixture.executor.execute(fixture.request)

    assert outcome.status == "succeeded"
    assert fixture.legacy.requests == [fixture.request]


@pytest.mark.asyncio
async def test_composite_executor_reports_unregistered_tool(
    tmp_path: Path,
) -> None:
    fixture = make_composite_fixture(tmp_path, tool_name="missing.tool")
    outcome = await fixture.executor.execute(fixture.request)

    assert outcome.status == "failed"
    assert outcome.error_code == "TOOL_NOT_REGISTERED"


@pytest.mark.asyncio
async def test_composite_executor_can_replay_same_attempt(
    tmp_path: Path,
) -> None:
    fixture = make_composite_fixture(
        tmp_path,
        job_type="edit",
        tool_name="document.edit",
        edit_plan={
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

    first = await fixture.executor.execute(fixture.request)
    second = await fixture.executor.execute(fixture.request)

    assert first.status == "succeeded"
    assert second.status == "succeeded"
    with fixture.database.sessions() as session:
        invocations = session.scalars(select(ToolInvocation)).all()
        artifacts = session.scalars(select(Artifact)).all()
    assert [item.attempt for item in invocations] == [1, 2]
    assert len(artifacts) == 1


def test_composite_executor_exposes_registered_tool_names(
    tmp_path: Path,
) -> None:
    fixture = make_composite_fixture(tmp_path)

    assert fixture.executor.registered_tool_names == (
        "document.read",
        "document.edit",
    )


@pytest.mark.asyncio
async def test_composite_executor_counts_model_calls_on_job_and_attempt(
    tmp_path: Path,
) -> None:
    edit_plan: dict[str, JsonValue] = {
        "operations": [
            {
                "operation": "replace_paragraph",
                "locator": {"part": "body", "paragraph_index": 0},
                "text": "Counted content",
            },
        ],
        "refresh_fields": False,
    }
    fixture = make_composite_fixture(
        tmp_path,
        job_type="edit",
        tool_name="document.edit",
        edit_plan=edit_plan,
    )

    outcome = await fixture.executor.execute(fixture.request)

    assert outcome.status == "succeeded"
    with fixture.database.sessions() as session:
        job = session.get(Job, fixture.request.job_id)
        attempt = session.get(JobAttempt, fixture.request.attempt_id)
    # One generate_spec request: the per-job model budget must see it, otherwise
    # BUDGET_MODEL_EXHAUSTED can never trigger.
    assert job is not None
    assert attempt is not None
    assert job.model_call_count == 1
    assert attempt.model_call_count == 1
