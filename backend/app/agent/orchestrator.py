"""Agent Orchestrator: the per-turn state machine entry point.

Order of operations follows ``Design.md`` 5.1:

``intake -> understand -> detect_file_roles -> ambiguity_gate -> compile_job_dag``

The orchestrator owns persistence of the understanding result and of the plan, but
it never writes execution events: the worker is the outer layer that turns these
facts into ``execution_events`` rows and SSE frames.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast
from uuid import UUID

from pydantic import JsonValue, TypeAdapter
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.intent import Intent, SuggestedAnswer
from app.agent.roles import (
    FileProfile,
    profile_from_artifact,
    profile_from_uploaded_file,
)
from app.agent.understand import UnderstandRequest, UnderstandService
from app.api.errors import ErrorCode
from app.api.schemas.tasks import DependencyState, JobStatus, TaskStatus, TurnStatus
from app.api.schemas.uploads import FileRole
from app.infrastructure.clock import Clock
from app.infrastructure.db.models.artifact import Artifact
from app.infrastructure.db.models.job import Job
from app.infrastructure.db.models.task import Clarification, Task, TaskTurn
from app.infrastructure.db.models.upload import UploadedFile
from app.infrastructure.model_gateway import ModelGateway
from app.scheduling.capabilities import CapabilityDirectory, StaticCapabilityDirectory
from app.scheduling.compiler import CompileInput, PlanCompiler
from app.scheduling.errors import DomainError
from app.scheduling.persistence import PersistedPlan, PlanStore
from app.scheduling.plan import JobDag, PlanLimits


@dataclass(frozen=True, slots=True)
class JobPlanEntry:
    """Plan-time facts about one persisted job, used to emit events.

    ``depends_on`` holds database job row ids so events can reference jobs the
    frontend already knows about.
    """

    plan_job_id: str
    job_row_id: str
    job_type: str
    status: JobStatus
    dependency_state: DependencyState
    depends_on: tuple[str, ...]
    target_format: str | None
    artifact_slot: str | None


@dataclass(frozen=True, slots=True)
class ClarificationRequest:
    clarification_id: str
    question: str
    options: tuple[SuggestedAnswer, ...]


@dataclass(frozen=True, slots=True)
class TurnPlanResult:
    task_id: str
    turn_id: str
    turn_status: TurnStatus
    intent: Intent
    plan: PersistedPlan | None
    jobs: tuple[JobPlanEntry, ...]
    clarification: ClarificationRequest | None
    already_planned: bool
    assumptions: tuple[str, ...] = ()


class TurnOrchestrator:
    def __init__(
        self,
        *,
        session: Session,
        gateway: ModelGateway,
        clock: Clock,
        capabilities: CapabilityDirectory | None = None,
        limits: PlanLimits | None = None,
    ) -> None:
        self._session = session
        self._clock = clock
        self._limits = limits or PlanLimits()
        self._understand = UnderstandService(gateway=gateway, limits=self._limits)
        self._compiler = PlanCompiler(
            capabilities=capabilities or StaticCapabilityDirectory.m1_default(),
            limits=self._limits,
        )

    async def plan_turn(self, *, task_id: str, turn_id: str) -> TurnPlanResult:
        task, turn = self._load(task_id, turn_id)
        if turn.plan_json is not None or turn.constraints_json.get("intent"):
            return self._existing_result(task, turn)

        now = self._clock.now()
        turn.status = TurnStatus.PLANNING.value
        if turn.started_at is None:
            turn.started_at = now
        task.status = TaskStatus.RUNNING.value
        task.updated_at = now
        self._session.flush()

        uploaded_files = self._uploaded_files(task.id)
        base_files = self._base_files(task.id, turn, uploaded_files)
        files = _merge_files(uploaded_files, base_files)
        outcome = await self._understand.understand(
            UnderstandRequest(
                instruction=turn.instruction,
                files=files,
                output_hints=_json_entries(turn.constraints_json.get("output_hints")),
                base_refs=_json_entries(turn.constraints_json.get("base_refs")),
                previous_goal=self._previous_goal(turn),
                clarification_answers=_json_entries(
                    turn.constraints_json.get("clarification_answers"),
                ),
            ),
        )
        self._persist_intent(turn, outcome.intent, outcome.assumptions, outcome.roles)

        if outcome.intent.clarification.required:
            return self._await_clarification(
                task,
                turn,
                outcome.intent,
                outcome.assumptions,
            )

        validated = self._compiler.compile(
            CompileInput(
                intent=outcome.intent,
                files=files,
                roles=dict(outcome.roles),
                base_files=base_files,
            ),
        )
        persisted = PlanStore(self._session).persist(
            task=task,
            turn=turn,
            plan=validated,
            now=now,
        )
        entries = _entries(persisted)
        turn_status = _turn_status_for(entries)
        turn.status = turn_status.value
        task.status = turn_status.value
        task.updated_at = now
        self._session.commit()
        return TurnPlanResult(
            task_id=task.id,
            turn_id=turn.id,
            turn_status=turn_status,
            intent=outcome.intent,
            plan=persisted,
            jobs=entries,
            clarification=None,
            already_planned=False,
            assumptions=outcome.assumptions,
        )

    # ------------------------------------------------------------- internals

    def _load(self, task_id: str, turn_id: str) -> tuple[Task, TaskTurn]:
        task = self._session.get(Task, task_id)
        if task is None:
            raise DomainError(ErrorCode.TASK_NOT_FOUND, "任务不存在")
        turn = self._session.get(TaskTurn, turn_id)
        if turn is None or turn.task_id != task.id:
            raise DomainError(ErrorCode.TASK_NOT_FOUND, "轮次不存在")
        return task, turn

    def _uploaded_files(self, task_id: str) -> tuple[FileProfile, ...]:
        rows = self._session.scalars(
            select(UploadedFile)
            .where(UploadedFile.task_id == task_id)
            .order_by(UploadedFile.created_at.asc(), UploadedFile.id.asc()),
        ).all()
        return tuple(
            profile_from_uploaded_file(
                file_id=row.id,
                original_name=row.original_name,
                file_format=row.format,
                sha256=row.sha256,
                size_bytes=row.size_bytes,
                preflight_json=row.preflight_json,
            )
            for row in rows
        )

    def _base_files(
        self,
        task_id: str,
        turn: TaskTurn,
        uploaded_files: tuple[FileProfile, ...],
    ) -> tuple[FileProfile, ...]:
        raw_refs = turn.constraints_json.get("base_refs")
        if not isinstance(raw_refs, list):
            return ()
        uploaded_by_id = {
            str(profile.file_id): profile for profile in uploaded_files
        }
        resolved: list[FileProfile] = []
        seen: set[str] = set()
        for raw_ref in cast(list[object], raw_refs):
            if not isinstance(raw_ref, dict):
                continue
            ref = cast(dict[object, object], raw_ref)
            kind = str(ref.get("kind", ""))
            ref_id = str(ref.get("id", ""))
            if not ref_id or ref_id in seen:
                continue
            seen.add(ref_id)
            if kind == "uploaded_file":
                profile = uploaded_by_id.get(ref_id)
                if profile is None:
                    raise DomainError(
                        ErrorCode.JOB_INPUT_UNAVAILABLE,
                        "基准文件不属于当前任务",
                    )
                resolved.append(profile)
                continue
            if kind != "artifact":
                continue
            artifact = self._session.get(Artifact, ref_id)
            if (
                artifact is None
                or artifact.task_id != task_id
                or artifact.state != "published"
            ):
                raise DomainError(
                    ErrorCode.JOB_INPUT_UNAVAILABLE,
                    "基准产物不可用",
                )
            configured_name = artifact.metadata_json.get("file_name")
            resolved.append(
                profile_from_artifact(
                    artifact_id=artifact.id,
                    file_name=(
                        str(configured_name)
                        if isinstance(configured_name, str) and configured_name
                        else None
                    ),
                    file_format=artifact.format,
                    sha256=artifact.sha256,
                    size_bytes=artifact.size_bytes,
                ),
            )
        return tuple(resolved)

    def _persist_intent(
        self,
        turn: TaskTurn,
        intent: Intent,
        assumptions: tuple[str, ...],
        roles: Mapping[UUID, FileRole],
    ) -> None:
        constraints = dict(turn.constraints_json)
        constraints["intent"] = intent.model_dump(mode="json")
        constraints["file_roles"] = {
            str(file_id): role.value for file_id, role in roles.items()
        }
        existing = constraints.get("assumptions")
        constraints["assumptions"] = [
            *(existing if isinstance(existing, list) else []),
            *assumptions,
        ]
        turn.constraints_json = constraints
        turn.task_kinds = [kind.value for kind in intent.task_kinds]

    def _await_clarification(
        self,
        task: Task,
        turn: TaskTurn,
        intent: Intent,
        assumptions: tuple[str, ...],
    ) -> TurnPlanResult:
        now = self._clock.now()
        record = Clarification(
            task_id=task.id,
            turn_id=turn.id,
            question=intent.clarification.question or "请补充任务信息",
            suggested_answers_json=[
                answer.model_dump(mode="json")
                for answer in intent.clarification.suggested_answers
            ],
            status="pending",
            created_at=now,
        )
        self._session.add(record)
        turn.status = TurnStatus.AWAITING_CLARIFICATION.value
        task.status = TaskStatus.AWAITING_CLARIFICATION.value
        task.updated_at = now
        self._session.commit()
        return TurnPlanResult(
            task_id=task.id,
            turn_id=turn.id,
            turn_status=TurnStatus.AWAITING_CLARIFICATION,
            intent=intent,
            plan=None,
            jobs=(),
            clarification=ClarificationRequest(
                clarification_id=record.id,
                question=record.question,
                options=tuple(intent.clarification.suggested_answers),
            ),
            already_planned=False,
            assumptions=assumptions,
        )

    def _existing_result(self, task: Task, turn: TaskTurn) -> TurnPlanResult:
        intent_payload = dict(turn.constraints_json).get("intent")
        if not isinstance(intent_payload, dict):
            raise DomainError(
                ErrorCode.TASK_NOT_READY,
                "轮次已存在计划但缺少理解结果",
                details={"turn_id": turn.id},
            )
        rows = self._session.scalars(
            select(Job).where(Job.turn_id == turn.id).order_by(Job.plan_index.asc()),
        ).all()
        plan = _rebuild_plan(turn)
        plan_to_row = plan[0]
        jobs_dag = plan[1]
        row_to_plan = {
            row_id: plan_job_id for plan_job_id, row_id in plan_to_row.items()
        }
        entries = tuple(
            JobPlanEntry(
                plan_job_id=row_to_plan.get(row.id, row.id),
                job_row_id=row.id,
                job_type=row.job_type,
                status=JobStatus(row.status),
                dependency_state=DependencyState(row.dependency_state),
                depends_on=_dependency_rows(
                    row_to_plan.get(row.id, row.id),
                    plan_to_row,
                    jobs_dag,
                ),
                target_format=row.target_format,
                artifact_slot=row.artifact_slot,
            )
            for row in rows
        )
        return TurnPlanResult(
            task_id=task.id,
            turn_id=turn.id,
            turn_status=TurnStatus(turn.status),
            intent=Intent.model_validate(intent_payload),
            plan=None,
            jobs=entries,
            clarification=self._pending_clarification(turn.id),
            already_planned=True,
        )

    def _pending_clarification(self, turn_id: str) -> ClarificationRequest | None:
        record = self._session.scalars(
            select(Clarification)
            .where(Clarification.turn_id == turn_id, Clarification.status == "pending")
            .order_by(Clarification.created_at.desc()),
        ).first()
        if record is None:
            return None
        return ClarificationRequest(
            clarification_id=record.id,
            question=record.question,
            options=tuple(
                SuggestedAnswer.model_validate(item)
                for item in record.suggested_answers_json
            ),
        )

    def _previous_goal(self, turn: TaskTurn) -> str | None:
        previous = self._session.scalars(
            select(TaskTurn)
            .where(
                TaskTurn.task_id == turn.task_id,
                TaskTurn.sequence < turn.sequence,
            )
            .order_by(TaskTurn.sequence.desc()),
        ).first()
        if previous is None:
            return None
        payload = _json_object(previous.constraints_json.get("intent"))
        if payload is None:
            return None
        goal = payload.get("goal")
        return goal if isinstance(goal, str) else None


def _entries(persisted: PersistedPlan) -> tuple[JobPlanEntry, ...]:
    row_id_by_plan_id = {
        job.plan_job_id: job.job_row_id for job in persisted.jobs
    }
    return tuple(
        JobPlanEntry(
            plan_job_id=job.plan_job_id,
            job_row_id=job.job_row_id,
            job_type=job.job_type,
            status=JobStatus(job.status),
            dependency_state=DependencyState(job.dependency_state),
            depends_on=tuple(
                row_id_by_plan_id.get(dependency, dependency)
                for dependency in job.depends_on
            ),
            target_format=(
                job.target_format.value if job.target_format is not None else None
            ),
            artifact_slot=job.artifact_slot,
        )
        for job in persisted.jobs
    )


def _dependency_rows(
    plan_job_id: str,
    plan_to_row: dict[str, str],
    dag: JobDag,
) -> tuple[str, ...]:
    by_id = dag.by_id()
    if plan_job_id not in by_id:
        return ()
    return tuple(
        plan_to_row.get(dependency, dependency)
        for dependency in by_id[plan_job_id].depends_on
    )


def _rebuild_plan(
    turn: TaskTurn,
) -> tuple[dict[str, str], JobDag]:
    payload = dict(turn.plan_json or {})
    plan_to_row = {
        str(key): str(value)
        for key, value in dict(payload.get("job_row_ids", {})).items()
    }
    jobs_payload = payload.get("jobs", [])
    dag = JobDag.model_validate({"jobs": jobs_payload})
    return plan_to_row, dag


def _turn_status_for(entries: tuple[JobPlanEntry, ...]) -> TurnStatus:
    if not entries:
        return TurnStatus.FAILED
    ready = any(entry.dependency_state is DependencyState.READY for entry in entries)
    return TurnStatus.RUNNING if ready else TurnStatus.WAITING_DEPENDENCY


def _merge_files(
    uploaded_files: tuple[FileProfile, ...],
    base_files: tuple[FileProfile, ...],
) -> tuple[FileProfile, ...]:
    merged = {str(profile.file_id): profile for profile in uploaded_files}
    for profile in base_files:
        merged.setdefault(str(profile.file_id), profile)
    return tuple(merged.values())


_JSON_VALUE: TypeAdapter[JsonValue] = TypeAdapter(JsonValue)


def _json_object(value: object) -> dict[str, JsonValue] | None:
    """Validate an arbitrary stored JSON value as a JSON object."""

    if not isinstance(value, dict):
        return None
    validated = _JSON_VALUE.validate_python(value)
    if not isinstance(validated, dict):
        return None
    return cast("dict[str, JsonValue]", validated)


def _json_entries(value: object) -> tuple[dict[str, JsonValue], ...]:
    if not isinstance(value, list):
        return ()
    entries: list[dict[str, JsonValue]] = []
    for item in cast("list[object]", value):
        payload = _json_object(item)
        if payload is not None:
            entries.append(payload)
    return tuple(entries)
