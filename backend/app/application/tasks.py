from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.api.schemas.common import CursorPage
from app.api.schemas.events import (
    TaskFinishedEventData,
    TaskQueuedEventData,
    TurnFinishedEventData,
)
from app.api.schemas.tasks import (
    ArtifactKind,
    ArtifactState,
    ArtifactSummary,
    ClarificationOptionSummary,
    ClarificationSummary,
    CreateTaskRequest,
    CreateTurnRequest,
    DependencyState,
    EventPreview,
    JobInputRef,
    JobStatus,
    JobSummary,
    JobType,
    MessageRole,
    MessageSummary,
    ResultGroupSummary,
    TaskDetail,
    TaskStatus,
    TaskSummary,
    TurnStatus,
    TurnSummary,
)
from app.api.schemas.uploads import (
    FileRole,
    SupportedFormat,
    UploadedFileSummary,
    UploadStatus,
)
from app.application.events import append_event
from app.application.template_inspections import create_template_inspections
from app.infrastructure.db.models.artifact import Artifact, ResultGroup
from app.infrastructure.db.models.event import ExecutionEvent
from app.infrastructure.db.models.idempotency import IdempotencyKey
from app.infrastructure.db.models.job import Job, JobDependency, JobInput
from app.infrastructure.db.models.task import Clarification, Message, Task, TaskTurn
from app.infrastructure.db.models.upload import Upload, UploadedFile
from app.infrastructure.db.time import as_utc
from app.infrastructure.paths import resolve_relative_path
from app.settings import AppSettings


class TaskNotFoundError(LookupError):
    pass


class TaskInputUnavailableError(ValueError):
    pass


class IdempotencyConflictError(ValueError):
    pass


class TaskNotReadyError(ValueError):
    pass


class InvalidCursorError(ValueError):
    pass


ACTIVE_TASK_STATUSES = frozenset(
    {
        TaskStatus.QUEUED,
        TaskStatus.RUNNING,
        TaskStatus.WAITING_DEPENDENCY,
        TaskStatus.VALIDATING,
        TaskStatus.REPAIRING,
        TaskStatus.AWAITING_CLARIFICATION,
        TaskStatus.DELETING,
    },
)

ACTIVE_TURN_STATUSES = frozenset(
    {
        TurnStatus.QUEUED,
        TurnStatus.PLANNING,
        TurnStatus.AWAITING_CLARIFICATION,
        TurnStatus.RUNNING,
        TurnStatus.WAITING_DEPENDENCY,
        TurnStatus.VALIDATING,
        TurnStatus.REPAIRING,
    },
)


class TaskService:
    def __init__(self, session: Session, settings: AppSettings) -> None:
        self._session = session
        self._settings = settings

    def create(
        self,
        request: CreateTaskRequest,
        idempotency_key: str | None = None,
    ) -> TaskDetail:
        request_hash = self._request_hash(request.model_dump(mode="json"))
        now = datetime.now(UTC)
        replay_id = self._idempotency_replay(
            idempotency_key,
            "create_task",
            request_hash,
            now,
        )
        if replay_id is not None:
            return self.get(UUID(replay_id))

        upload_ids = [str(upload_id) for upload_id in request.upload_ids]
        if len(set(upload_ids)) != len(upload_ids):
            raise TaskInputUnavailableError("上传 ID 不能重复")

        uploads: list[Upload] = []
        for upload_id in upload_ids:
            upload = self._session.get(Upload, upload_id)
            if upload is None or upload.status != UploadStatus.VALIDATED.value:
                raise TaskInputUnavailableError("上传不存在或未通过预检")
            expires_at = as_utc(upload.expires_at)
            if expires_at is not None and expires_at <= now:
                raise TaskInputUnavailableError("上传已过期")
            uploads.append(upload)

        task_id = uuid4()
        turn_id = uuid4()
        task_dir = resolve_relative_path(
            self._settings.data_dir,
            f"tasks/{task_id}",
        )
        input_dir = task_dir / "input"
        input_dir.mkdir(parents=True, exist_ok=True)
        moved_files: list[tuple[Path, Path]] = []
        try:
            uploaded_files = [
                self._move_upload_to_task(upload, task_id, input_dir, moved_files)
                for upload in uploads
            ]
            title = self._title_from_instruction(request.instruction)
            task = Task(
                id=str(task_id),
                title=title,
                status=TaskStatus.QUEUED.value,
                current_turn_id=str(turn_id),
                aggregate_json={
                    "succeeded": 0,
                    "warning": 0,
                    "failed": 0,
                    "blocked": 0,
                },
                created_at=now,
                updated_at=now,
            )
            turn = TaskTurn(
                id=str(turn_id),
                task_id=str(task_id),
                sequence=1,
                instruction=request.instruction,
                task_kinds=[],
                status=TurnStatus.QUEUED.value,
                constraints_json={
                    "output_hints": [
                        hint.model_dump(mode="json") for hint in request.output_hints
                    ]
                },
                created_at=now,
            )
            message = Message(
                task_id=str(task_id),
                turn_id=str(turn_id),
                role=MessageRole.USER.value,
                content=request.instruction,
                metadata_json={"output_hints": turn.constraints_json["output_hints"]},
                created_at=now,
            )
            self._session.add(task)
            self._session.flush()
            self._session.add(turn)
            self._session.flush()
            append_event(
                self._session,
                task_id=str(task_id),
                turn_id=str(turn_id),
                job_id=None,
                event_type="task.queued",
                severity="info",
                message="任务已进入队列",
                data=TaskQueuedEventData(queue_position=0),
                created_at=now,
            )
            self._session.add_all([message, *uploaded_files])
            create_template_inspections(
                self._session,
                task_id=str(task_id),
                turn_id=str(turn_id),
                workspace_root=self._settings.data_dir,
                uploaded_files=uploaded_files,
                created_at=now,
            )
            if idempotency_key is not None:
                self._session.add(
                    self._idempotency_record(
                        idempotency_key,
                        "create_task",
                        request_hash,
                        str(task_id),
                        now,
                    )
                )
            self._session.commit()
        except Exception:
            self._session.rollback()
            self._restore_moved_files(moved_files)
            shutil.rmtree(task_dir, ignore_errors=True)
            raise
        return self.get(task_id)

    def list(
        self,
        *,
        limit: int,
        cursor: str | None,
    ) -> CursorPage[TaskSummary]:
        statement = select(Task).order_by(Task.created_at.desc(), Task.id.desc())
        if cursor is not None:
            cursor_time, cursor_id = self._decode_cursor(cursor)
            statement = statement.where(
                or_(
                    Task.created_at < cursor_time,
                    and_(Task.created_at == cursor_time, Task.id < cursor_id),
                )
            )
        tasks = self._session.scalars(statement.limit(limit + 1)).all()
        has_more = len(tasks) > limit
        visible = tasks[:limit]
        next_cursor = (
            self._encode_cursor(visible[-1]) if has_more and visible else None
        )
        return CursorPage[TaskSummary](
            items=[
                TaskSummary(
                    task_id=UUID(task.id),
                    title=task.title,
                    status=TaskStatus(task.status),
                    created_at=as_utc(task.created_at) or datetime.now(UTC),
                    updated_at=as_utc(task.updated_at) or datetime.now(UTC),
                )
                for task in visible
            ],
            next_cursor=next_cursor,
            has_more=has_more,
        )

    def create_turn(
        self,
        task_id: UUID,
        request: CreateTurnRequest,
        idempotency_key: str | None = None,
    ) -> TaskDetail:
        task = self._session.get(Task, str(task_id))
        if task is None:
            raise TaskNotFoundError(str(task_id))
        request_hash = self._request_hash(request.model_dump(mode="json"))
        now = datetime.now(UTC)
        replay_id = self._idempotency_replay(
            idempotency_key,
            "task_turn",
            request_hash,
            now,
        )
        if replay_id is not None:
            replay_turn = self._session.get(TaskTurn, replay_id)
            if replay_turn is None or replay_turn.task_id != str(task_id):
                raise IdempotencyConflictError("幂等键已绑定其他请求")
            return self.get(UUID(replay_turn.task_id))
        current_turn = (
            self._session.get(TaskTurn, task.current_turn_id)
            if task.current_turn_id is not None
            else None
        )
        if (
            TaskStatus(task.status) in ACTIVE_TASK_STATUSES
            or (
                current_turn is not None
                and TurnStatus(current_turn.status) in ACTIVE_TURN_STATUSES
            )
        ):
            raise TaskNotReadyError("当前轮次尚未结束，不能创建新轮次")
        self._validate_base_refs(task_id, request)

        max_sequence = self._session.scalar(
            select(func.max(TaskTurn.sequence)).where(TaskTurn.task_id == str(task_id))
        )
        turn_id = uuid4()
        turn = TaskTurn(
            id=str(turn_id),
            task_id=str(task_id),
            sequence=(max_sequence or 0) + 1,
            instruction=request.instruction,
            task_kinds=[],
            status=TurnStatus.QUEUED.value,
            constraints_json={
                "base_refs": [
                    base_ref.model_dump(mode="json") for base_ref in request.base_refs
                ]
            },
            created_at=now,
        )
        message = Message(
            task_id=str(task_id),
            turn_id=str(turn_id),
            role=MessageRole.USER.value,
            content=request.instruction,
            metadata_json={"base_refs": turn.constraints_json["base_refs"]},
            created_at=now,
        )
        task.current_turn_id = str(turn_id)
        task.status = TaskStatus.QUEUED.value
        task.updated_at = now
        try:
            self._session.add(turn)
            self._session.flush()
            append_event(
                self._session,
                task_id=str(task_id),
                turn_id=str(turn_id),
                job_id=None,
                event_type="task.queued",
                severity="info",
                message="新一轮已进入队列",
                data=TaskQueuedEventData(queue_position=0),
                created_at=now,
            )
            self._session.add(message)
            if idempotency_key is not None:
                self._session.add(
                    self._idempotency_record(
                        idempotency_key,
                        "task_turn",
                        request_hash,
                        str(turn_id),
                        now,
                    )
                )
            self._session.commit()
        except Exception:
            self._session.rollback()
            raise
        return self.get(task_id)

    def answer_clarification(
        self,
        task_id: UUID,
        clarification_id: UUID,
        answer: str,
    ) -> TaskDetail:
        """Record the user's answer and resume the same turn (Design 9.6).

        The turn is re-planned from the stored answer: the previous partial
        understanding is discarded, no new task or turn is created, and no file
        has been modified while the turn was waiting.
        """

        task = self._session.get(Task, str(task_id))
        if task is None:
            raise TaskNotFoundError(str(task_id))
        clarification = self._session.get(Clarification, str(clarification_id))
        if clarification is None or clarification.task_id != str(task_id):
            raise TaskNotFoundError(str(clarification_id))
        if TaskStatus(task.status) is not TaskStatus.AWAITING_CLARIFICATION:
            raise TaskNotReadyError("任务当前不在等待澄清状态")
        if clarification.status != "pending":
            raise TaskNotReadyError("该澄清已处理")
        turn = self._session.get(TaskTurn, clarification.turn_id)
        if turn is None or turn.task_id != str(task_id):
            raise TaskNotFoundError(str(clarification_id))
        if task.current_turn_id is not None and task.current_turn_id != turn.id:
            raise TaskNotReadyError("该澄清不属于当前轮次")

        trimmed = answer.strip()
        if not trimmed:
            raise TaskInputUnavailableError("澄清回答不能为空")

        now = datetime.now(UTC)
        # Two concurrent submissions must not both resume the turn: only the
        # request that flips the row out of ``pending`` owns the answer and the
        # follow-up message.
        answered = cast(
            CursorResult[Any],
            self._session.execute(
                update(Clarification)
                .where(
                    Clarification.id == str(clarification_id),
                    Clarification.status == "pending",
                )
                .values(status="answered", answer=trimmed, answered_at=now),
            ),
        )
        if answered.rowcount != 1:
            raise TaskNotReadyError("该澄清已处理")

        constraints = dict(turn.constraints_json)
        answers = list(constraints.get("clarification_answers") or [])
        answers.append(
            {
                "clarification_id": str(clarification_id),
                "question": clarification.question,
                "answer": trimmed,
                "answered_at": now.isoformat(),
            },
        )
        constraints["clarification_answers"] = answers
        # Drop the previous understanding so the orchestrator re-runs
        # intake/understanding with the stored answer instead of reusing the
        # unresolved intent that triggered the clarification.
        constraints.pop("intent", None)
        constraints.pop("file_roles", None)
        constraints["assumptions"] = []
        turn.constraints_json = constraints
        turn.status = TurnStatus.QUEUED.value
        turn.error_json = None
        turn.finished_at = None
        # Waiting for a human is not execution time: restart the turn clock so
        # the resumed run gets a full hard-timeout window.
        turn.started_at = now

        task.status = TaskStatus.QUEUED.value
        task.lease_owner = None
        task.lease_expires_at = None
        task.finished_at = None
        task.updated_at = now

        self._session.add(
            Message(
                task_id=str(task_id),
                turn_id=turn.id,
                role=MessageRole.USER.value,
                content=trimmed,
                metadata_json={
                    "kind": "clarification_answer",
                    "clarification_id": str(clarification_id),
                },
                created_at=now,
            ),
        )
        append_event(
            self._session,
            task_id=str(task_id),
            turn_id=turn.id,
            job_id=None,
            event_type="task.queued",
            severity="info",
            message="已根据澄清回答继续规划",
            data=TaskQueuedEventData(queue_position=0),
            created_at=now,
        )
        self._session.commit()
        return self.get(task_id)

    def cancel_clarification(
        self,
        task_id: UUID,
        clarification_id: UUID,
    ) -> TaskDetail:
        """Cancel the pending clarification; the turn ends without file changes."""

        task = self._session.get(Task, str(task_id))
        if task is None:
            raise TaskNotFoundError(str(task_id))
        clarification = self._session.get(Clarification, str(clarification_id))
        if clarification is None or clarification.task_id != str(task_id):
            raise TaskNotFoundError(str(clarification_id))
        if TaskStatus(task.status) is not TaskStatus.AWAITING_CLARIFICATION:
            raise TaskNotReadyError("任务当前不在等待澄清状态")
        if clarification.status != "pending":
            raise TaskNotReadyError("该澄清已处理")
        turn = self._session.get(TaskTurn, clarification.turn_id)
        if turn is None or turn.task_id != str(task_id):
            raise TaskNotFoundError(str(clarification_id))
        if task.current_turn_id is not None and task.current_turn_id != turn.id:
            raise TaskNotReadyError("该澄清不属于当前轮次")

        now = datetime.now(UTC)
        # ``answered_at`` records when the clarification was closed, whether by
        # an answer or by this cancellation; ``status`` carries the outcome.
        cancelled = cast(
            CursorResult[Any],
            self._session.execute(
                update(Clarification)
                .where(
                    Clarification.id == str(clarification_id),
                    Clarification.status == "pending",
                )
                .values(status="cancelled", answer=None, answered_at=now),
            ),
        )
        if cancelled.rowcount != 1:
            raise TaskNotReadyError("该澄清已处理")

        turn.status = TurnStatus.CANCELLED.value
        turn.finished_at = now
        turn.error_json = {
            "code": "CLARIFICATION_CANCELLED",
            "message": "用户取消了澄清，未产生文件修改",
        }
        task.status = TaskStatus.FAILED.value
        task.lease_owner = None
        task.lease_expires_at = None
        task.finished_at = now
        task.updated_at = now

        self._session.add(
            Message(
                task_id=str(task_id),
                turn_id=turn.id,
                role=MessageRole.SYSTEM_NOTICE.value,
                content="用户取消了澄清，任务结束，未修改任何文件。",
                metadata_json={
                    "kind": "clarification_cancelled",
                    "clarification_id": str(clarification_id),
                },
                created_at=now,
            ),
        )
        append_event(
            self._session,
            task_id=str(task_id),
            turn_id=turn.id,
            job_id=None,
            event_type="turn.finished",
            severity="info",
            message="澄清已取消，当前轮次结束",
            data=TurnFinishedEventData(turn_status=TurnStatus.CANCELLED),
            created_at=now,
        )
        append_event(
            self._session,
            task_id=str(task_id),
            turn_id=turn.id,
            job_id=None,
            event_type="task.finished",
            severity="warning",
            message="用户取消了澄清，任务未产生产物",
            data=TaskFinishedEventData(task_status=TaskStatus.FAILED),
            created_at=now,
        )
        self._session.commit()
        return self.get(task_id)

    def get(self, task_id: UUID) -> TaskDetail:
        task = self._session.get(Task, str(task_id))
        if task is None:
            raise TaskNotFoundError(str(task_id))
        turns = self._session.scalars(
            select(TaskTurn)
            .where(TaskTurn.task_id == str(task_id))
            .order_by(TaskTurn.sequence.asc())
        ).all()
        messages = self._session.scalars(
            select(Message)
            .where(Message.task_id == str(task_id))
            .order_by(Message.created_at.asc(), Message.id.asc())
        ).all()
        uploaded_files = self._session.scalars(
            select(UploadedFile)
            .where(UploadedFile.task_id == str(task_id))
            .order_by(UploadedFile.created_at.asc())
        ).all()
        recent_events = self._session.scalars(
            select(ExecutionEvent)
            .where(ExecutionEvent.task_id == str(task_id))
            .order_by(ExecutionEvent.id.desc())
            .limit(20)
        ).all()
        artifacts = self._session.scalars(
            select(Artifact)
            .where(Artifact.task_id == str(task_id))
            .order_by(Artifact.created_at.asc(), Artifact.id.asc())
        ).all()
        result_groups = self._session.scalars(
            select(ResultGroup)
            .where(ResultGroup.task_id == str(task_id))
            .order_by(ResultGroup.created_at.asc(), ResultGroup.id.asc())
        ).all()
        pending_clarification = self._pending_clarification(task)
        artifact_summaries = [
            ArtifactSummary(
                artifact_id=UUID(artifact.id),
                job_id=UUID(artifact.job_id) if artifact.job_id is not None else None,
                kind=ArtifactKind(artifact.kind),
                format=SupportedFormat(artifact.format),
                sha256=artifact.sha256,
                size_bytes=artifact.size_bytes,
                state=ArtifactState(artifact.state),
                published_at=as_utc(artifact.published_at),
            )
            for artifact in artifacts
        ]
        jobs = self._session.scalars(
            select(Job)
            .where(
                Job.task_id == str(task_id),
                Job.turn_id == task.current_turn_id,
            )
            .order_by(Job.plan_index.asc(), Job.created_at.asc(), Job.id.asc()),
        ).all()
        job_ids = [job.id for job in jobs]
        dependencies_by_job: dict[str, list[str]] = {}
        inputs_by_job: dict[str, list[JobInput]] = {}
        if job_ids:
            dependencies = self._session.scalars(
                select(JobDependency)
                .where(JobDependency.job_id.in_(job_ids))
                .order_by(
                    JobDependency.job_id.asc(),
                    JobDependency.created_at.asc(),
                ),
            ).all()
            for dependency in dependencies:
                dependencies_by_job.setdefault(dependency.job_id, []).append(
                    dependency.depends_on_job_id,
                )
            inputs = self._session.scalars(
                select(JobInput)
                .where(JobInput.job_id.in_(job_ids))
                .order_by(JobInput.job_id.asc(), JobInput.ordinal.asc()),
            ).all()
            for job_input in inputs:
                inputs_by_job.setdefault(job_input.job_id, []).append(job_input)

        group_artifact_ids = {
            group.id: self._group_artifact_ids(group, artifacts)
            for group in result_groups
        }
        job_summaries = [
            JobSummary(
                job_id=UUID(job.id),
                job_type=JobType(job.job_type),
                goal=job.goal,
                status=JobStatus(job.status),
                depends_on=[
                    UUID(dependency_id)
                    for dependency_id in dependencies_by_job.get(job.id, [])
                ],
                input_refs=[
                    JobInputRef(
                        kind=(
                            "upload"
                            if job_input.input_kind == "upload"
                            else "artifact"
                        ),
                        id=UUID(job_input.input_id),
                        role=FileRole(job_input.role),
                        ordinal=job_input.ordinal,
                    )
                    for job_input in inputs_by_job.get(job.id, [])
                ],
                target_format=(
                    SupportedFormat(job.target_format)
                    if job.target_format is not None
                    else None
                ),
                dependency_state=DependencyState(job.dependency_state),
                result_artifact_id=(
                    UUID(job.result_artifact_id)
                    if job.result_artifact_id is not None
                    else None
                ),
                result_group_id=(
                    UUID(job.result_group_id)
                    if job.result_group_id is not None
                    else None
                ),
                result_artifact_ids=[
                    UUID(artifact_id)
                    for artifact_id in (
                        group_artifact_ids.get(job.result_group_id, [])
                        if job.result_group_id is not None
                        else []
                    )
                ],
                warnings=[
                    str(warning)
                    for warning in cast(
                        list[object],
                        job.warning_codes_json,
                    )
                ],
                blocked_reason=(
                    str(job.error_json.get("message"))
                    if job.status == JobStatus.BLOCKED.value
                    and job.error_json is not None
                    and job.error_json.get("message") is not None
                    else None
                ),
            )
            for job in jobs
        ]
        return TaskDetail(
            task_id=UUID(task.id),
            title=task.title,
            status=TaskStatus(task.status),
            current_turn_id=(
                UUID(task.current_turn_id) if task.current_turn_id is not None else None
            ),
            aggregate=task.aggregate_json,
            turns=[
                TurnSummary(
                    turn_id=UUID(turn.id),
                    sequence=turn.sequence,
                    instruction=turn.instruction,
                    task_kinds=[],
                    status=TurnStatus(turn.status),
                    created_at=as_utc(turn.created_at) or datetime.now(UTC),
                    started_at=as_utc(turn.started_at),
                    finished_at=as_utc(turn.finished_at),
                )
                for turn in turns
            ],
            messages=[
                MessageSummary(
                    message_id=UUID(message.id),
                    turn_id=UUID(message.turn_id),
                    role=MessageRole(message.role),
                    content=message.content,
                    created_at=as_utc(message.created_at) or datetime.now(UTC),
                )
                for message in messages
            ],
            jobs=job_summaries,
            uploaded_files=[
                UploadedFileSummary(
                    file_id=UUID(uploaded.id),
                    upload_id=UUID(uploaded.upload_id),
                    original_name=uploaded.original_name,
                    format=SupportedFormat(uploaded.format),
                    size_bytes=uploaded.size_bytes,
                    sha256=uploaded.sha256,
                )
                for uploaded in uploaded_files
            ],
            artifacts=artifact_summaries,
            result_groups=[
                ResultGroupSummary(
                    result_group_id=UUID(group.id),
                    job_id=UUID(group.job_id),
                    target_format=SupportedFormat(group.target_format),
                    label=group.label,
                    artifact_ids=[
                        UUID(artifact_id)
                        for artifact_id in self._group_artifact_ids(group, artifacts)
                    ],
                    state=ArtifactState(group.state),
                )
                for group in result_groups
            ],
            recent_events=[
                EventPreview(
                    event_id=event.id,
                    type=event.type,
                    message=event.message,
                    severity=event.severity,
                    created_at=as_utc(event.created_at) or datetime.now(UTC),
                )
                for event in reversed(recent_events)
            ],
            pending_clarification=pending_clarification,
            created_at=as_utc(task.created_at) or datetime.now(UTC),
            updated_at=as_utc(task.updated_at) or datetime.now(UTC),
            started_at=as_utc(task.started_at),
            finished_at=as_utc(task.finished_at),
        )

    @staticmethod
    def _group_artifact_ids(
        group: ResultGroup,
        artifacts: Sequence[Artifact],
    ) -> list[str]:
        group_artifacts = {
            artifact.id: artifact
            for artifact in artifacts
            if artifact.result_group_id == group.id
        }
        ordered: list[str] = []
        manifest = cast(dict[str, object], group.manifest_json)
        files = manifest.get("files", [])
        if not isinstance(files, list):
            files = []
        files = cast(list[object], files)
        for raw_item in files:
            if not isinstance(raw_item, dict):
                continue
            item = cast(dict[object, object], raw_item)
            artifact_id = str(item.get("artifact_id", ""))
            if artifact_id in group_artifacts and artifact_id not in ordered:
                ordered.append(artifact_id)
        ordered.extend(
            artifact_id
            for artifact_id in group_artifacts
            if artifact_id not in ordered
        )
        return ordered

    def _pending_clarification(self, task: Task) -> ClarificationSummary | None:
        if task.current_turn_id is None:
            return None
        row = self._session.scalars(
            select(Clarification)
            .where(
                Clarification.turn_id == task.current_turn_id,
                Clarification.status == "pending",
            )
            .order_by(Clarification.created_at.desc())
        ).first()
        if row is None:
            return None
        options: list[ClarificationOptionSummary] = []
        for raw in row.suggested_answers_json:
            if not isinstance(raw, dict):
                continue
            item = cast(dict[str, object], raw)
            options.append(
                ClarificationOptionSummary(
                    label=str(item.get("label", "")),
                    value=str(item.get("value", "")),
                    rationale=str(item.get("rationale", "")),
                    recommended=bool(item.get("recommended", False)),
                ),
            )
        status = cast(Literal["pending", "answered", "cancelled"], row.status)
        return ClarificationSummary(
            clarification_id=UUID(row.id),
            question=row.question,
            options=options,
            answer=row.answer,
            status=status,
        )

    def _move_upload_to_task(
        self,
        upload: Upload,
        task_id: UUID,
        input_dir: Path,
        moved_files: list[tuple[Path, Path]],
    ) -> UploadedFile:
        source = resolve_relative_path(
            self._settings.data_dir / "staging",
            upload.stored_name,
        )
        file_id = uuid4()
        destination = input_dir / f"{file_id}.bin"
        os.replace(source, destination)
        moved_files.append((source, destination))
        upload.status = UploadStatus.CONSUMED.value
        stored_name = destination.relative_to(self._settings.data_dir).as_posix()
        return UploadedFile(
            id=str(file_id),
            task_id=str(task_id),
            upload_id=upload.id,
            original_name=upload.original_name,
            stored_name=stored_name,
            sha256=upload.sha256,
            format=upload.format,
            size_bytes=upload.size_bytes,
            preflight_json=upload.preflight_json,
            created_at=datetime.now(UTC),
        )

    def _validate_base_refs(
        self,
        task_id: UUID,
        request: CreateTurnRequest,
    ) -> None:
        for base_ref in request.base_refs:
            if base_ref.kind == "uploaded_file":
                uploaded = self._session.get(UploadedFile, str(base_ref.id))
                if uploaded is None or uploaded.task_id != str(task_id):
                    raise TaskInputUnavailableError("基准文件不属于当前任务")
            else:
                artifact = self._session.get(Artifact, str(base_ref.id))
                if (
                    artifact is None
                    or artifact.task_id != str(task_id)
                    or artifact.state != "published"
                ):
                    raise TaskInputUnavailableError("基准产物不可用")

    def _idempotency_replay(
        self,
        raw_key: str | None,
        scope: str,
        request_hash: str,
        now: datetime,
    ) -> str | None:
        if raw_key is None:
            return None
        key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
        record = self._session.get(IdempotencyKey, key_hash)
        if record is None:
            return None
        if (as_utc(record.expires_at) or now) <= now:
            self._session.delete(record)
            return None
        if record.scope != scope or record.request_hash != request_hash:
            raise IdempotencyConflictError("幂等键已被不同请求使用")
        return record.response_resource_id

    @staticmethod
    def _idempotency_record(
        raw_key: str,
        scope: str,
        request_hash: str,
        resource_id: str,
        now: datetime,
    ) -> IdempotencyKey:
        return IdempotencyKey(
            key_hash=hashlib.sha256(raw_key.encode()).hexdigest(),
            scope=scope,
            request_hash=request_hash,
            response_resource_id=resource_id,
            created_at=now,
            expires_at=now + timedelta(hours=24),
        )

    @staticmethod
    def _request_hash(payload: dict[str, object]) -> str:
        canonical = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode()).hexdigest()

    @staticmethod
    def _encode_cursor(task: Task) -> str:
        created_at = as_utc(task.created_at) or datetime.now(UTC)
        payload = {
            "created_at": created_at.isoformat(),
            "id": task.id,
        }
        raw = json.dumps(payload, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    @staticmethod
    def _decode_cursor(cursor: str) -> tuple[datetime, str]:
        try:
            padding = "=" * (-len(cursor) % 4)
            decoded = base64.urlsafe_b64decode(cursor + padding)
            payload = json.loads(decoded)
            created_at = datetime.fromisoformat(str(payload["created_at"]))
            cursor_id = str(payload["id"])
            if created_at.tzinfo is None or not cursor_id:
                raise ValueError
            return created_at.astimezone(UTC), cursor_id
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            raise InvalidCursorError("任务游标无效") from exc

    @staticmethod
    def _restore_moved_files(moved_files: list[tuple[Path, Path]]) -> None:
        for source, destination in reversed(moved_files):
            if destination.exists():
                source.parent.mkdir(parents=True, exist_ok=True)
                os.replace(destination, source)

    @staticmethod
    def _title_from_instruction(instruction: str) -> str:
        title = instruction.strip().splitlines()[0]
        return title[:80]
