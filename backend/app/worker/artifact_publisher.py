"""Persists tool outputs without exposing absolute paths to the model layer."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.api.schemas.events import ValidationFinishedEventData
from app.application.events import append_event
from app.infrastructure.clock import Clock
from app.infrastructure.db.models.task import Message
from app.infrastructure.db.models.upload import (
    ContentChunk,
)
from app.infrastructure.db.models.upload import (
    DocumentSnapshot as SnapshotRow,
)
from app.infrastructure.paths import resolve_relative_path
from app.validation.models import ValidationCheck, ValidationReport
from app.validation.store import ValidationStore
from app.worker.tool_registry import ResolvedInput, ToolContext, ToolResult


@dataclass(frozen=True, slots=True)
class ReadPublishResult:
    snapshot_id: str
    validation_status: str


class ArtifactPublisher:
    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        clock: Clock,
        data_dir: Path,
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock
        self._data_dir = data_dir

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
                snapshot_id = existing.id

            session.add(
                Message(
                    task_id=context.request.task_id,
                    turn_id=context.request.turn_id,
                    role="assistant",
                    content=result.message,
                    metadata_json={
                        "kind": "office_read_answer",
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
