"""Persists tool outputs without exposing absolute paths to the model layer."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.api.schemas.events import (
    ArtifactReadyEventData,
    ValidationFinishedEventData,
)
from app.application.events import append_event
from app.infrastructure.clock import Clock
from app.infrastructure.db.models.artifact import Artifact, ResultGroup
from app.infrastructure.db.models.job import Job
from app.infrastructure.db.models.task import Message
from app.infrastructure.db.models.upload import (
    ContentChunk,
)
from app.infrastructure.db.models.upload import (
    DocumentSnapshot as SnapshotRow,
)
from app.infrastructure.model_gateway import ModelGateway
from app.infrastructure.paths import resolve_relative_path
from app.validation import ValidationContext, register_default_validators
from app.validation.models import ValidationCheck, ValidationReport
from app.validation.pipeline import ValidationPipeline
from app.validation.store import ValidationStore
from app.validation.validators import OfficeVisualValidator
from app.worker.edit_plan_audit import edit_plan_audit
from app.worker.tool_registry import (
    ResolvedInput,
    ToolContext,
    ToolOutput,
    ToolResult,
)


@dataclass(frozen=True, slots=True)
class ReadPublishResult:
    snapshot_id: str
    validation_status: str


@dataclass(frozen=True, slots=True)
class EditPublishResult:
    validation_status: str
    artifact_id: str | None


@dataclass(frozen=True, slots=True)
class MultiPublishResult:
    validation_status: str
    artifact_ids: tuple[str, ...]
    result_group_id: str | None


class ArtifactPublisher:
    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        clock: Clock,
        data_dir: Path,
        office_gate: object | None = None,
        gateway: ModelGateway | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock
        self._data_dir = data_dir
        self._office_gate = office_gate
        self._gateway = gateway

    def persist_read(
        self,
        context: ToolContext,
        result: ToolResult,
    ) -> ReadPublishResult:
        snapshot = result.snapshot
        if snapshot is None or result.message is None:
            raise ValueError("read result requires snapshot and message")
        source = context.inputs[0]
        now = self._clock.now()
        with self._session_factory() as session:
            existing = self._existing_snapshot(session, source)
            if existing is None:
                snapshot_id = str(uuid4())
                snapshot_path = (
                    f"tasks/{context.request.task_id}/snapshots/{snapshot_id}.json"
                )
                absolute = resolve_relative_path(self._data_dir, snapshot_path)
                absolute.parent.mkdir(parents=True, exist_ok=True)
                absolute.write_text(
                    json.dumps(
                        snapshot.model_dump(mode="json"),
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                row = SnapshotRow(
                    id=snapshot_id,
                    artifact_id=source.id if source.kind == "artifact" else None,
                    uploaded_file_id=source.id if source.kind == "upload" else None,
                    format=snapshot.format,
                    schema_version=snapshot.schema_version,
                    content_hash=snapshot.content_hash,
                    snapshot_path=snapshot_path,
                    metadata_json={
                        "metadata": snapshot.metadata,
                        "outline": [
                            block.model_dump(mode="json")
                            for block in snapshot.outline
                        ],
                        "warnings": snapshot.warnings,
                    },
                    created_at=now,
                )
                session.add(row)
                session.flush()
                for ordinal, block in enumerate(snapshot.blocks):
                    session.add(
                        ContentChunk(
                            snapshot_id=snapshot_id,
                            ordinal=ordinal,
                            block_id=block.id,
                            text=block.text,
                            search_text=block.text.casefold(),
                            locator_json=block.locator,
                            token_estimate=max(1, len(block.text) // 4),
                        ),
                    )
            else:
                if existing.content_hash != snapshot.content_hash:
                    raise ValueError("existing snapshot hash does not match source")
                snapshot_id = existing.id

            has_delivery_job = session.scalar(
                select(Job.id)
                .where(
                    Job.turn_id == context.request.turn_id,
                    Job.job_type != "read",
                )
                .limit(1),
            )
            if existing is None and has_delivery_job is None:
                session.add(
                    Message(
                        task_id=context.request.task_id,
                        turn_id=context.request.turn_id,
                        role="assistant",
                        content=result.message,
                        metadata_json={
                            "kind": "document_read_answer",
                            "snapshot_id": snapshot_id,
                            **result.evidence,
                        },
                        created_at=now,
                    ),
                )
            report = ValidationReport(
                checks=(
                    ValidationCheck(
                        validator="office.snapshot",
                        status="warning" if result.status == "warning" else "passed",
                        severity="warning" if result.status == "warning" else "info",
                        summary=result.summary,
                        evidence=result.evidence,
                        code="OFFICE_SNAPSHOT",
                    ),
                ),
            )
            ValidationStore.persist(
                session,
                task_id=context.request.task_id,
                turn_id=context.request.turn_id,
                job_id=context.request.job_id,
                job_attempt_id=context.request.attempt_id,
                artifact_id=None,
                report=report,
            )
            append_event(
                session,
                task_id=context.request.task_id,
                turn_id=context.request.turn_id,
                job_id=context.request.job_id,
                event_type="validation.finished",
                severity="warning" if result.status == "warning" else "success",
                message=result.summary,
                data=ValidationFinishedEventData(
                    validator="office.snapshot",
                    status=report.status,
                ),
                created_at=now,
            )
            session.commit()
        return ReadPublishResult(
            snapshot_id=snapshot_id,
            validation_status=report.status,
        )

    def publish_edit(
        self,
        context: ToolContext,
        result: ToolResult,
    ) -> EditPublishResult:
        output = result.output_path
        output_format = result.output_format
        if output is None or output_format is None:
            raise ValueError("edit result requires output_path and output_format")
        validators = list(register_default_validators())
        if self._office_gate is not None and self._gateway is not None:
            validators.append(
                OfficeVisualValidator(self._office_gate, self._gateway),
            )
        report = ValidationPipeline(validators).run(
            ValidationContext(
                path=output,
                source_path=context.inputs[0].path,
                file_format=output_format,
                workspace_root=context.workspace_root,
                expected=result.validation_expected,
            ),
        )
        audit = edit_plan_audit(result.plan_json)
        if audit:
            report = ValidationReport(
                checks=tuple(
                    replace(
                        check,
                        evidence={**check.evidence, **audit},
                    )
                    for check in report.checks
                ),
            )
        with self._session_factory() as session:
            if report.status == "failed":
                self._persist_validation(session, context, None, report)
                self._append_validation_event(session, context, report)
                session.commit()
                output.unlink(missing_ok=True)
                return EditPublishResult("failed", None)
            existing = self._existing_attempt_artifact(session, context)
            if existing is not None:
                self._persist_validation(session, context, existing.id, report)
                self._append_validation_event(session, context, report)
                session.commit()
                output.unlink(missing_ok=True)
                return EditPublishResult(
                    "warning" if report.status == "warning" else "passed",
                    existing.id,
                )
            artifact_id = str(uuid4())
            relative_path = (
                f"tasks/{context.request.task_id}/artifacts/"
                f"{artifact_id}.{output_format.value}"
            )
            destination = resolve_relative_path(self._data_dir, relative_path)
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.replace(output, destination)
            try:
                content = destination.read_bytes()
                file_name = _metadata_output_label(context, result.summary)
                if not file_name.lower().endswith(f".{output_format.value}"):
                    file_name = f"{file_name}.{output_format.value}"
                row = Artifact(
                    id=artifact_id,
                    task_id=context.request.task_id,
                    turn_id=context.request.turn_id,
                    job_id=context.request.job_id,
                    kind="result",
                    format=output_format.value,
                    relative_path=relative_path,
                    sha256=hashlib.sha256(content).hexdigest(),
                    size_bytes=len(content),
                    state="published",
                    is_latest_working=False,
                    metadata_json={
                        "file_name": _safe_file_name(file_name),
                        "source_input_ids": [item.id for item in context.inputs],
                        "source_sha256": context.inputs[0].sha256,
                        "tool_name": context.tool_name,
                        "tool_version": 1,
                        "job_attempt_id": context.request.attempt_id,
                        "output_label": _metadata_output_label(
                            context,
                            result.summary,
                        ),
                        **audit,
                    },
                    created_at=self._clock.now(),
                    published_at=self._clock.now(),
                )
                session.add(row)
                job = session.get(Job, context.request.job_id)
                if job is None:
                    raise LookupError(context.request.job_id)
                job.current_artifact_id = artifact_id
                job.result_artifact_id = artifact_id
                self._persist_validation(session, context, artifact_id, report)
                self._append_validation_event(session, context, report)
                append_event(
                    session,
                    task_id=context.request.task_id,
                    turn_id=context.request.turn_id,
                    job_id=context.request.job_id,
                    event_type="artifact.ready",
                    severity="success",
                    message="编辑产物已发布",
                    data=ArtifactReadyEventData(artifact_id=UUID(artifact_id)),
                    created_at=self._clock.now(),
                )
                session.commit()
            except Exception:
                session.rollback()
                destination.unlink(missing_ok=True)
                raise
        return EditPublishResult(
            "warning" if report.status == "warning" else "passed",
            artifact_id,
        )

    def publish_outputs(
        self,
        context: ToolContext,
        result: ToolResult,
    ) -> MultiPublishResult:
        output_format = result.output_format
        if not result.outputs or output_format is None:
            raise ValueError("multi-output result requires outputs and format")
        reports: list[tuple[ToolOutput, ValidationReport]] = []
        for output in result.outputs:
            report = ValidationPipeline(register_default_validators()).run(
                ValidationContext(
                    path=output.path,
                    file_format=output_format,
                    workspace_root=context.workspace_root,
                    expected=result.validation_expected,
                ),
            )
            reports.append((output, report))
        combined = ValidationReport(
            checks=tuple(
                check
                for _, report in reports
                for check in report.checks
            ),
        )
        if combined.status == "failed":
            with self._session_factory() as session:
                self._persist_validation(session, context, None, combined)
                self._append_validation_event(
                    session,
                    context,
                    combined,
                    validator="document.convert",
                )
                session.commit()
            for output, _ in reports:
                output.path.unlink(missing_ok=True)
            return MultiPublishResult("failed", (), None)

        now = self._clock.now()
        group_id = str(uuid4())
        group_label = _safe_file_name(
            _metadata_output_label(context, result.summary),
        )
        moved: list[Path] = []
        with self._session_factory() as session:
            existing = self._existing_attempt_group(session, context)
            if existing is not None:
                for output, _ in reports:
                    output.path.unlink(missing_ok=True)
                artifacts = session.scalars(
                    select(Artifact).where(
                        Artifact.result_group_id == existing.id,
                    ),
                ).all()
                by_id = {artifact.id: artifact for artifact in artifacts}
                manifest_files = existing.manifest_json.get("files", [])
                if not isinstance(manifest_files, list):
                    manifest_files = []
                existing_artifact_ids: list[str] = []
                for item in cast("list[object]", manifest_files):
                    if not isinstance(item, dict):
                        continue
                    artifact_id = str(
                        cast("dict[object, object]", item).get("artifact_id", ""),
                    )
                    if (
                        artifact_id in by_id
                        and artifact_id not in existing_artifact_ids
                    ):
                        existing_artifact_ids.append(artifact_id)
                existing_artifact_ids.extend(
                    artifact.id
                    for artifact in artifacts
                    if artifact.id not in existing_artifact_ids
                )
                return MultiPublishResult(
                    "warning" if combined.status == "warning" else "passed",
                    tuple(existing_artifact_ids),
                    existing.id,
                )
            group = ResultGroup(
                id=group_id,
                task_id=context.request.task_id,
                turn_id=context.request.turn_id,
                job_id=context.request.job_id,
                target_format=output_format.value,
                label=group_label,
                manifest_json={
                    "job_attempt_id": context.request.attempt_id,
                    "files": [],
                },
                state="published",
                created_at=now,
                published_at=now,
            )
            session.add(group)
            session.flush()
            artifact_ids: list[str] = []
            try:
                for order, (output, report) in enumerate(reports, start=1):
                    artifact_id = str(uuid4())
                    relative_path = (
                        f"tasks/{context.request.task_id}/artifacts/"
                        f"{artifact_id}.{output_format.value}"
                    )
                    destination = resolve_relative_path(
                        self._data_dir,
                        relative_path,
                    )
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(output.path, destination)
                    moved.append(destination)
                    content = destination.read_bytes()
                    file_name = _safe_file_name(output.label)
                    session.add(
                        Artifact(
                            id=artifact_id,
                            task_id=context.request.task_id,
                            turn_id=context.request.turn_id,
                            job_id=context.request.job_id,
                            kind="result",
                            format=output_format.value,
                            relative_path=relative_path,
                            sha256=hashlib.sha256(content).hexdigest(),
                            size_bytes=len(content),
                            state="published",
                            is_latest_working=False,
                            result_group_id=group_id,
                            metadata_json={
                                "file_name": file_name,
                                "source_input_ids": [
                                    item.id for item in context.inputs
                                ],
                                "source_sha256": context.inputs[0].sha256,
                                "tool_name": context.tool_name,
                                "tool_version": 1,
                                "job_attempt_id": context.request.attempt_id,
                                "order": order,
                            },
                            created_at=now,
                            published_at=now,
                        ),
                    )
                    artifact_ids.append(artifact_id)
                    self._persist_validation(
                        session,
                        context,
                        artifact_id,
                        report,
                    )
                group.manifest_json = {
                    "job_attempt_id": context.request.attempt_id,
                    "files": [
                        {
                            "artifact_id": artifact_id,
                            "name": _safe_file_name(output.label),
                            "order": order,
                        }
                        for order, (artifact_id, (output, _)) in enumerate(
                            zip(artifact_ids, reports, strict=True),
                            start=1,
                        )
                    ],
                }
                job = session.get(Job, context.request.job_id)
                if job is None:
                    raise LookupError(context.request.job_id)
                job.current_artifact_id = artifact_ids[0]
                job.result_artifact_id = None
                job.result_group_id = group_id
                self._append_validation_event(
                    session,
                    context,
                    combined,
                    validator="document.convert",
                )
                for artifact_id in artifact_ids:
                    append_event(
                        session,
                        task_id=context.request.task_id,
                        turn_id=context.request.turn_id,
                        job_id=context.request.job_id,
                        event_type="artifact.ready",
                        severity="success",
                        message="转换产物已发布",
                        data=ArtifactReadyEventData(
                            artifact_id=UUID(artifact_id),
                        ),
                        created_at=now,
                    )
                session.commit()
            except Exception:
                session.rollback()
                for path in moved:
                    path.unlink(missing_ok=True)
                for output, _ in reports:
                    output.path.unlink(missing_ok=True)
                raise
        return MultiPublishResult(
            "warning" if combined.status == "warning" else "passed",
            tuple(artifact_ids),
            group_id,
        )

    def _existing_attempt_artifact(
        self,
        session: Session,
        context: ToolContext,
    ) -> Artifact | None:
        artifacts = session.scalars(
            select(Artifact).where(
                Artifact.job_id == context.request.job_id,
                Artifact.kind == "result",
            ),
        ).all()
        for artifact in artifacts:
            if (
                artifact.state == "published"
                and artifact.metadata_json.get("job_attempt_id")
                == context.request.attempt_id
            ):
                return artifact
        return None

    @staticmethod
    def _existing_attempt_group(
        session: Session,
        context: ToolContext,
    ) -> ResultGroup | None:
        groups = session.scalars(
            select(ResultGroup).where(
                ResultGroup.job_id == context.request.job_id,
            ),
        ).all()
        for group in groups:
            if (
                group.state == "published"
                and group.manifest_json.get("job_attempt_id")
                == context.request.attempt_id
            ):
                return group
        return None

    def _persist_validation(
        self,
        session: Session,
        context: ToolContext,
        artifact_id: str | None,
        report: ValidationReport,
    ) -> None:
        ValidationStore.persist(
            session,
            task_id=context.request.task_id,
            turn_id=context.request.turn_id,
            job_id=context.request.job_id,
            job_attempt_id=context.request.attempt_id,
            artifact_id=artifact_id,
            report=report,
        )

    def _append_validation_event(
        self,
        session: Session,
        context: ToolContext,
        report: ValidationReport,
        *,
        validator: str = "office.edit",
    ) -> None:
        append_event(
            session,
            task_id=context.request.task_id,
            turn_id=context.request.turn_id,
            job_id=context.request.job_id,
            event_type="validation.finished",
            severity=(
                "error"
                if report.status == "failed"
                else "warning"
                if report.status == "warning"
                else "success"
            ),
            message=f"产物验证状态：{report.status}",
            data=ValidationFinishedEventData(
                validator=validator,
                status=report.status,
            ),
            created_at=self._clock.now(),
        )

    @staticmethod
    def _existing_snapshot(
        session: Session,
        source: ResolvedInput,
    ) -> SnapshotRow | None:
        if source.kind == "upload":
            return session.scalar(
                select(SnapshotRow).where(
                    SnapshotRow.uploaded_file_id == source.id,
                ),
            )
        return session.scalar(
            select(SnapshotRow).where(SnapshotRow.artifact_id == source.id),
        )


def _safe_file_name(value: str) -> str:
    name = value.replace("\\", "/").rsplit("/", 1)[-1].strip()
    return name or "result"


def _metadata_output_label(context: ToolContext, summary: str) -> str:
    arguments = context.request.execution_spec.get("arguments")
    if isinstance(arguments, dict):
        output_label = cast("dict[str, object]", arguments).get("output_label")
        if isinstance(output_label, str) and output_label.strip():
            return _safe_file_name(output_label)
    return _safe_file_name(summary)
