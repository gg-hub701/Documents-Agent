# pyright: basic

import hashlib
import io
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

import pytest
from app.api.schemas.uploads import SupportedFormat
from app.documents.snapshot import DocumentBlock, DocumentSnapshot
from app.infrastructure.db.models.artifact import Artifact, ResultGroup
from app.infrastructure.db.models.event import ExecutionEvent
from app.infrastructure.db.models.job import Job, JobAttempt, ValidationResult
from app.infrastructure.db.models.task import Message
from app.infrastructure.db.models.upload import (
    ContentChunk,
    UploadedFile,
)
from app.infrastructure.db.models.upload import (
    DocumentSnapshot as SnapshotRow,
)
from app.infrastructure.model_gateway import FakeModelGateway, ModelOperation
from app.infrastructure.office.gate import OfficeComGate
from app.worker.artifact_publisher import ArtifactPublisher
from app.worker.executor import JobExecutionRequest
from app.worker.tool_registry import (
    ResolvedInput,
    ToolContext,
    ToolOutput,
    ToolResult,
)
from docx import Document
from sqlalchemy import select

from backend.tests.support.agent_fixtures import (
    TestDatabase as DatabaseState,
)
from backend.tests.support.agent_fixtures import (
    create_task_with_turn,
    fixed_clock,
    prepare_database,
)


@dataclass
class ReadPublishFixture:
    database: DatabaseState
    request: JobExecutionRequest
    context: ToolContext
    publisher: ArtifactPublisher
    result: ToolResult

    def publish(self):
        return self.publisher.persist_read(self.context, self.result)


@dataclass
class EditPublishFixture:
    database: DatabaseState
    request: JobExecutionRequest
    context: ToolContext
    publisher: ArtifactPublisher
    staged_output: Path
    valid_bytes: bytes

    def publish(self, summary="edited.docx", execution_spec=None):
        context = self.context
        if execution_spec is not None:
            request = replace(
                self.context.request,
                execution_spec=execution_spec,
            )
            context = replace(self.context, request=request)
        result = ToolResult(
            status="succeeded",
            summary=summary,
            output_path=self.staged_output,
            output_format=SupportedFormat.DOCX,
            validation_expected={"contains": ["Published content"]},
            plan_json={
                "operations": [
                    {
                        "operation": "format_paragraph",
                        "locator": {"part": "body", "paragraph_index": 0},
                        "bold": True,
                    },
                ],
            },
        )
        return self.publisher.publish_edit(context, result)

    def publish_same_attempt(self):
        self.staged_output.write_bytes(self.valid_bytes)
        return self.publish()


def make_edit_publish_fixture(tmp_path: Path) -> EditPublishFixture:
    database = prepare_database(tmp_path)
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[("source.docx", "docx", {})],
    )
    source_body = b"source bytes"
    source_digest = hashlib.sha256(source_body).hexdigest()
    document = Document()
    document.add_paragraph("Published content")
    buffer = io.BytesIO()
    document.save(buffer)
    valid_bytes = buffer.getvalue()
    with database.sessions() as session:
        uploaded = session.get(UploadedFile, str(file_ids["source.docx"]))
        assert uploaded is not None
        uploaded.sha256 = source_digest
        uploaded.size_bytes = len(source_body)
        source_path = database.settings.data_dir / uploaded.stored_name
        source_path.parent.mkdir(parents=True, exist_ok=True)
        source_path.write_bytes(source_body)
        job_id = str(uuid4())
        attempt_id = str(uuid4())
        session.add(
            Job(
                id=job_id,
                task_id=task_id,
                turn_id=turn_id,
                plan_index=0,
                job_type="edit",
                goal="edit source.docx",
                status="planned",
                dependency_state="ready",
                artifact_slot="edit-1-output",
                target_format="docx",
                execution_spec_json={"tool": "document.edit", "arguments": {}},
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
    request = JobExecutionRequest(
        task_id=task_id,
        turn_id=turn_id,
        job_id=job_id,
        plan_job_id="edit-1",
        job_type="edit",
        goal="edit source.docx",
        artifact_slot="edit-1-output",
        target_format="docx",
        execution_spec={
            "tool": "document.edit",
            "arguments": {"output_label": "edited.docx", "hard_constraints": []},
        },
        attempt_id=attempt_id,
        frozen_inputs=(
            ("upload", str(file_ids["source.docx"]), "source_file", source_digest),
        ),
    )
    staged = database.settings.data_dir / "staged"
    staged.mkdir(parents=True, exist_ok=True)
    staged_output = staged / "result.docx"
    staged_output.write_bytes(valid_bytes)
    context = ToolContext(
        request=request,
        tool_name="document.edit",
        inputs=(
            ResolvedInput(
                kind="upload",
                id=str(file_ids["source.docx"]),
                format=SupportedFormat.DOCX,
                path=source_path,
                sha256=source_digest,
                role="source_file",
                ordinal=0,
                original_name="source.docx",
            ),
        ),
        data_dir=database.settings.data_dir,
        workspace_root=database.settings.data_dir,
        staged_dir=staged,
        gateway=FakeModelGateway(),
        office_gate=OfficeComGate(timeout_seconds=1, platform="linux"),
    )
    publisher = ArtifactPublisher(
        session_factory=database.sessions,
        clock=fixed_clock(),
        data_dir=database.settings.data_dir,
    )
    return EditPublishFixture(
        database,
        request,
        context,
        publisher,
        staged_output,
        valid_bytes,
    )


def make_read_publish_fixture(tmp_path: Path) -> ReadPublishFixture:
    database = prepare_database(tmp_path)
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[("report.docx", "docx", {})],
    )
    body = b"document bytes"
    digest = hashlib.sha256(body).hexdigest()
    with database.sessions() as session:
        uploaded = session.get(UploadedFile, str(file_ids["report.docx"]))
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
                job_type="read",
                goal="read report.docx",
                status="planned",
                dependency_state="ready",
                execution_spec_json={
                    "tool": "document.read",
                    "arguments": {},
                },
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
    request = JobExecutionRequest(
        task_id=task_id,
        turn_id=turn_id,
        job_id=job_id,
        plan_job_id="read-1",
        job_type="read",
        goal="read report.docx",
        artifact_slot=None,
        target_format=None,
        execution_spec={"tool": "document.read", "arguments": {}},
        attempt_id=attempt_id,
        frozen_inputs=(
            ("upload", str(file_ids["report.docx"]), "source_file", digest),
        ),
    )
    snapshot = DocumentSnapshot(
        source_kind="uploaded_file",
        source_id=str(file_ids["report.docx"]),
        format="docx",
        content_hash=digest,
        blocks=[
            DocumentBlock(
                id="p1",
                kind="paragraph",
                text="Quarterly revenue grew.",
                locator={"part": "body", "paragraph_index": 1},
            ),
        ],
    )
    context = ToolContext(
        request=request,
        tool_name="document.read",
        inputs=(
            ResolvedInput(
                kind="upload",
                id=str(file_ids["report.docx"]),
                format=SupportedFormat.DOCX,
                path=source_path,
                sha256=digest,
                role="source_file",
                ordinal=0,
                original_name="report.docx",
            ),
        ),
        data_dir=database.settings.data_dir,
        workspace_root=database.settings.data_dir,
        staged_dir=database.settings.data_dir / "staged",
        gateway=FakeModelGateway(),
        office_gate=OfficeComGate(timeout_seconds=1, platform="linux"),
    )
    result = ToolResult(
        status="succeeded",
        summary="read",
        message="[report.docx paragraph:1]\nQuarterly revenue grew.",
        snapshot=snapshot,
        evidence={"citations": [{"locator": "paragraph:1"}]},
    )
    publisher = ArtifactPublisher(
        session_factory=database.sessions,
        clock=fixed_clock(),
        data_dir=database.settings.data_dir,
    )
    return ReadPublishFixture(database, request, context, publisher, result)


@pytest.mark.asyncio
async def test_persist_read_writes_snapshot_chunks_message_and_validation(
    tmp_path: Path,
) -> None:
    fixture = make_read_publish_fixture(tmp_path)

    published = fixture.publish()

    with fixture.database.sessions() as session:
        snapshot_row = session.scalar(select(SnapshotRow))
        assert snapshot_row is not None
        chunks = session.scalars(select(ContentChunk)).all()
        messages = session.scalars(
            select(Message).where(Message.role == "assistant"),
        ).all()
        artifacts = session.scalars(select(Artifact)).all()
        validations = session.scalars(select(ValidationResult)).all()
    assert published.snapshot_id == snapshot_row.id
    assert snapshot_row.content_hash == fixture.context.inputs[0].sha256
    assert len(chunks) == 1
    assert len(messages) == 1
    assert artifacts == []
    assert len(validations) == 1
    assert validations[0].artifact_id is None
    assert Path(
        fixture.database.settings.data_dir / snapshot_row.snapshot_path,
    ).is_file()


def test_persist_read_reuses_snapshot_for_same_upload(
    tmp_path: Path,
) -> None:
    fixture = make_read_publish_fixture(tmp_path)
    first = fixture.publish()
    second = fixture.publish()

    assert first.snapshot_id == second.snapshot_id


def test_persist_read_reuse_does_not_duplicate_chunks_or_messages(
    tmp_path: Path,
) -> None:
    fixture = make_read_publish_fixture(tmp_path)
    fixture.publish()
    fixture.publish()

    with fixture.database.sessions() as session:
        chunks = session.scalars(select(ContentChunk)).all()
        messages = session.scalars(
            select(Message).where(Message.role == "assistant"),
        ).all()

    assert len(chunks) == 1
    assert len(messages) == 1


def test_persist_read_suppresses_assistant_message_for_auxiliary_read(
    tmp_path: Path,
) -> None:
    fixture = make_read_publish_fixture(tmp_path)
    with fixture.database.sessions() as session:
        session.add(
            Job(
                task_id=fixture.request.task_id,
                turn_id=fixture.request.turn_id,
                plan_index=1,
                job_type="edit",
                goal="edit the same document",
                status="planned",
                dependency_state="ready",
                artifact_slot="edit-1-output",
                target_format="docx",
                execution_spec_json={"tool": "document.edit", "arguments": {}},
                created_at=fixed_clock().now(),
            ),
        )
        session.commit()

    fixture.publish()

    with fixture.database.sessions() as session:
        assistant_messages = session.scalars(
            select(Message).where(Message.role == "assistant"),
        ).all()
    assert assistant_messages == []


def test_publish_edit_creates_published_artifact(tmp_path: Path) -> None:
    fixture = make_edit_publish_fixture(tmp_path)

    published = fixture.publish()

    assert published.validation_status == "passed"
    assert published.artifact_id is not None
    with fixture.database.sessions() as session:
        artifact = session.get(Artifact, published.artifact_id)
        job = session.get(Job, fixture.request.job_id)
    assert artifact is not None
    assert job is not None
    assert artifact.state == "published"
    assert artifact.kind == "result"
    assert artifact.sha256 == hashlib.sha256(fixture.valid_bytes).hexdigest()
    assert artifact.metadata_json["file_name"] == "edited.docx"
    assert job.result_artifact_id == artifact.id
    assert not fixture.staged_output.exists()


def test_publish_outputs_creates_result_group_with_ordered_artifacts(
    tmp_path: Path,
) -> None:
    fixture = make_edit_publish_fixture(tmp_path)
    first = fixture.context.staged_dir / "first.csv"
    second = fixture.context.staged_dir / "second.csv"
    first.write_text("name,value\nAlice,1\n", encoding="utf-8")
    second.write_text("name,value\nBob,2\n", encoding="utf-8")
    result = ToolResult(
        status="succeeded",
        summary="exported sheets",
        output_format=SupportedFormat.CSV,
        outputs=(
            ToolOutput(path=first, label="first.csv"),
            ToolOutput(path=second, label="second.csv"),
        ),
    )

    published = fixture.publisher.publish_outputs(
        fixture.context,
        result,
    )

    assert published.validation_status == "passed"
    assert published.result_group_id is not None
    assert len(published.artifact_ids) == 2
    with fixture.database.sessions() as session:
        group = session.get(ResultGroup, published.result_group_id)
        artifacts = session.scalars(
            select(Artifact).where(
                Artifact.result_group_id == published.result_group_id,
            ),
        ).all()
        job = session.get(Job, fixture.request.job_id)
    assert group is not None
    assert group.state == "published"
    assert [item["artifact_id"] for item in group.manifest_json["files"]] == list(
        published.artifact_ids,
    )
    assert len(artifacts) == 2
    assert job is not None
    assert job.result_group_id == group.id


def test_publish_outputs_reuses_same_attempt_group_without_duplicates(
    tmp_path: Path,
) -> None:
    fixture = make_edit_publish_fixture(tmp_path)
    first = fixture.context.staged_dir / "first.csv"
    second = fixture.context.staged_dir / "second.csv"
    result = ToolResult(
        status="succeeded",
        summary="exported sheets",
        output_format=SupportedFormat.CSV,
        outputs=(
            ToolOutput(path=first, label="first.csv"),
            ToolOutput(path=second, label="second.csv"),
        ),
    )
    first.write_text("name,value\nAlice,1\n", encoding="utf-8")
    second.write_text("name,value\nBob,2\n", encoding="utf-8")
    published = fixture.publisher.publish_outputs(fixture.context, result)
    first.write_text("changed,value\nAlice,1\n", encoding="utf-8")
    second.write_text("changed,value\nBob,2\n", encoding="utf-8")

    replay = fixture.publisher.publish_outputs(fixture.context, result)

    assert replay.artifact_ids == published.artifact_ids
    assert replay.result_group_id == published.result_group_id
    assert not first.exists()
    assert not second.exists()
    with fixture.database.sessions() as session:
        groups = session.scalars(select(ResultGroup)).all()
        artifacts = session.scalars(select(Artifact)).all()
    assert len(groups) == 1
    assert len(artifacts) == 2


def test_publish_edit_does_not_publish_invalid_output(
    tmp_path: Path,
) -> None:
    fixture = make_edit_publish_fixture(tmp_path)
    fixture.staged_output.write_bytes(b"not a docx")

    published = fixture.publish()

    assert published.validation_status == "failed"
    assert published.artifact_id is None
    with fixture.database.sessions() as session:
        assert session.scalars(select(Artifact)).all() == []


def test_publish_edit_reuses_same_attempt_artifact(tmp_path: Path) -> None:
    fixture = make_edit_publish_fixture(tmp_path)
    first = fixture.publish()
    with fixture.database.sessions() as session:
        first_validation_count = len(
            session.scalars(select(ValidationResult)).all(),
        )
        first_event_count = len(
            session.scalars(
                select(ExecutionEvent).where(
                    ExecutionEvent.type == "validation.finished",
                ),
            ).all(),
        )
    second = fixture.publish_same_attempt()

    assert first.artifact_id == second.artifact_id
    with fixture.database.sessions() as session:
        artifacts = session.scalars(select(Artifact)).all()
        validations = session.scalars(select(ValidationResult)).all()
        validation_events = session.scalars(
            select(ExecutionEvent).where(
                ExecutionEvent.type == "validation.finished",
            ),
        ).all()
    assert len(artifacts) == 1
    assert len(validations) == first_validation_count * 2
    assert {validation.artifact_id for validation in validations} == {
        first.artifact_id,
    }
    assert len(validation_events) == first_event_count * 2


def test_publish_edit_ignores_non_result_artifact_for_same_attempt(
    tmp_path: Path,
) -> None:
    fixture = make_edit_publish_fixture(tmp_path)
    non_result_id = str(uuid4())
    with fixture.database.sessions() as session:
        session.add(
            Artifact(
                id=non_result_id,
                task_id=fixture.request.task_id,
                turn_id=fixture.request.turn_id,
                job_id=fixture.request.job_id,
                kind="working",
                format="docx",
                relative_path="tasks/unused/working.docx",
                sha256="a" * 64,
                size_bytes=1,
                state="published",
                is_latest_working=True,
                metadata_json={"job_attempt_id": fixture.request.attempt_id},
                created_at=fixed_clock().now(),
                published_at=fixed_clock().now(),
            ),
        )
        session.commit()

    published = fixture.publish()

    assert published.artifact_id is not None
    assert published.artifact_id != non_result_id
    with fixture.database.sessions() as session:
        results = session.scalars(
            select(Artifact).where(Artifact.kind == "result"),
        ).all()
    assert [artifact.id for artifact in results] == [published.artifact_id]


def test_publish_edit_cleans_destination_on_db_failure(
    tmp_path: Path,
    monkeypatch,
) -> None:
    fixture = make_edit_publish_fixture(tmp_path)

    def raise_error(*args, **kwargs):
        del args, kwargs
        raise RuntimeError("db failed")

    monkeypatch.setattr(fixture.publisher, "_persist_validation", raise_error)
    with pytest.raises(RuntimeError):
        fixture.publish()
    assert list((fixture.database.settings.data_dir / "tasks").rglob("*.docx")) == []


@pytest.mark.parametrize(
    ("execution_spec", "expected_label"),
    [
        (
            {"tool": "document.edit", "arguments": {"output_label": "edited.docx"}},
            "edited.docx",
        ),
        ({"tool": "document.edit", "arguments": {}}, "source.docx"),
    ],
)
def test_publish_edit_metadata_output_label_is_path_safe(
    tmp_path: Path,
    execution_spec: dict[str, object],
    expected_label: str,
) -> None:
    fixture = make_edit_publish_fixture(tmp_path)

    published = fixture.publish(
        summary=r"C:\Users\archy\Documents\source.docx",
        execution_spec=execution_spec,
    )

    with fixture.database.sessions() as session:
        artifact = session.get(Artifact, published.artifact_id)
    assert artifact is not None
    output_label = artifact.metadata_json["output_label"]
    assert output_label == expected_label
    assert "/" not in output_label
    assert "\\" not in output_label


def test_publish_edit_runs_visual_validator_when_dependencies_are_available(
    tmp_path: Path,
) -> None:
    fixture = make_edit_publish_fixture(tmp_path)

    class Gate:
        def render_word_to_pdf(
            self,
            source_path: str | Path,
            output_path: str | Path,
            workspace_root: str | Path,
        ) -> Path:
            del source_path, workspace_root
            destination = Path(output_path)
            import pymupdf

            document = pymupdf.open()
            page = document.new_page()
            page.insert_text((72, 72), "rendered")
            document.save(destination)
            document.close()
            return destination

    publisher = ArtifactPublisher(
        session_factory=fixture.database.sessions,
        clock=fixed_clock(),
        data_dir=fixture.database.settings.data_dir,
        office_gate=Gate(),  # type: ignore[arg-type]
        gateway=FakeModelGateway(
            responses={ModelOperation.VISION: {"issues": []}},
        ),
    )
    fixture.publisher = publisher
    result = fixture.publish()
    assert result.validation_status == "passed"
    with fixture.database.sessions() as session:
        validations = session.scalars(select(ValidationResult)).all()
    assert any(
        validation.validator == "office_visual" for validation in validations
    )
