"""Persist a validated plan as jobs, frozen inputs, dependencies and plan JSON.

Design 10.6 to 10.8 and 5.4 define the storage contract. Uploaded files and
already-published baseline artifacts get frozen hashes here; a `job_artifact`
input has no artifact yet, so it is stored as a dependency edge and materialised
by the executor that owns T59.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.errors import ErrorCode
from app.api.schemas.tasks import DependencyState, JobStatus
from app.api.schemas.uploads import SupportedFormat
from app.infrastructure.db.models.artifact import Artifact
from app.infrastructure.db.models.job import (
    Job,
    JobDependency,
    JobInput,
)
from app.infrastructure.db.models.task import Task, TaskTurn
from app.infrastructure.db.models.upload import UploadedFile
from app.scheduling.errors import PlanValidationError
from app.scheduling.plan import PLAN_SCHEMA_VERSION, PlanJob
from app.scheduling.validation import ValidatedPlan


@dataclass(frozen=True, slots=True)
class PersistedJob:
    plan_job_id: str
    job_row_id: str
    job_type: str
    depends_on: tuple[str, ...]
    status: str
    dependency_state: str
    artifact_slot: str | None
    target_format: SupportedFormat | None


@dataclass(frozen=True, slots=True)
class PersistedPlan:
    schema_version: int
    jobs: tuple[PersistedJob, ...]

    def row_id_for(self, plan_job_id: str) -> str:
        for job in self.jobs:
            if job.plan_job_id == plan_job_id:
                return job.job_row_id
        raise KeyError(plan_job_id)


class PlanStore:
    def __init__(self, session: Session) -> None:
        self._session = session

    def persist(
        self,
        *,
        task: Task,
        turn: TaskTurn,
        plan: ValidatedPlan,
        now: datetime,
    ) -> PersistedPlan:
        frozen_inputs = self._frozen_inputs(task.id, plan)
        rows: dict[str, Job] = {}

        for plan_index, plan_job_id in enumerate(plan.order):
            plan_job = plan.dag.by_id()[plan_job_id]
            depends_on = [rows[dependency] for dependency in plan_job.depends_on]
            dependency_state = (
                DependencyState.READY
                if not plan_job.depends_on
                else DependencyState.WAITING
            )
            status = (
                JobStatus.PLANNED
                if dependency_state is DependencyState.READY
                else JobStatus.WAITING_DEPENDENCY
            )
            row = Job(
                task_id=task.id,
                turn_id=turn.id,
                plan_index=plan_index,
                job_type=plan_job.job_type.value,
                goal=plan_job.goal,
                status=status.value,
                dependency_state=dependency_state.value,
                artifact_slot=(
                    plan_job.output.artifact_slot
                    if plan_job.output is not None
                    else None
                ),
                target_format=(
                    plan_job.output.format.value
                    if plan_job.output is not None
                    else None
                ),
                execution_spec_json=_execution_spec(plan_job),
                created_at=now,
            )
            self._session.add(row)
            self._session.flush()
            rows[plan_job_id] = row

            for dependency_row in depends_on:
                self._session.add(
                    JobDependency(
                        job_id=row.id,
                        depends_on_job_id=dependency_row.id,
                        required_status="published_success_or_warning",
                        created_at=now,
                    ),
                )
            for ref in plan_job.input_refs:
                if ref.kind == "job_artifact":
                    continue
                input_kind, frozen_sha256 = frozen_inputs[(ref.kind, ref.id)]
                self._session.add(
                    JobInput(
                        job_id=row.id,
                        input_kind=input_kind,
                        input_id=ref.id,
                        role=ref.role.value,
                        ordinal=ref.ordinal,
                        frozen_sha256=frozen_sha256,
                        metadata_json={"planned_from": "plan_compiler"},
                    ),
                )

        turn.plan_json = {
            "schema_version": PLAN_SCHEMA_VERSION,
            "order": list(plan.order),
            "depths": dict(plan.depths),
            "job_row_ids": {
                plan_job_id: row.id for plan_job_id, row in rows.items()
            },
            "jobs": [job.model_dump(mode="json") for job in plan.dag.jobs],
        }
        self._session.flush()
        return PersistedPlan(
            schema_version=PLAN_SCHEMA_VERSION,
            jobs=tuple(
                PersistedJob(
                    plan_job_id=plan_job_id,
                    job_row_id=row.id,
                    job_type=row.job_type,
                    depends_on=_depends_on(plan, plan_job_id),
                    status=row.status,
                    dependency_state=row.dependency_state,
                    artifact_slot=row.artifact_slot,
                    target_format=(
                        SupportedFormat(row.target_format)
                        if row.target_format is not None
                        else None
                    ),
                )
                for plan_job_id, row in rows.items()
            ),
        )

    def _frozen_inputs(
        self,
        task_id: str,
        plan: ValidatedPlan,
    ) -> Mapping[tuple[str, str], tuple[str, str]]:
        """Freeze every referenced upload or published artifact."""

        refs = {
            (ref.kind, ref.id)
            for job in plan.dag.jobs
            for ref in job.input_refs
            if ref.kind in {"uploaded_file", "artifact"}
        }
        if not refs:
            return {}
        upload_ids = {ref_id for kind, ref_id in refs if kind == "uploaded_file"}
        artifact_ids = {ref_id for kind, ref_id in refs if kind == "artifact"}
        frozen: dict[tuple[str, str], tuple[str, str]] = {}
        if upload_ids:
            uploads = self._session.scalars(
                select(UploadedFile).where(UploadedFile.id.in_(upload_ids)),
            ).all()
            for uploaded in uploads:
                if uploaded.task_id != task_id:
                    raise PlanValidationError(
                        ErrorCode.JOB_INPUT_UNAVAILABLE,
                        "计划引用了其他任务的文件",
                        details={"file_id": uploaded.id},
                    )
                frozen[("uploaded_file", uploaded.id)] = (
                    "upload",
                    uploaded.sha256,
                )
        if artifact_ids:
            artifacts = self._session.scalars(
                select(Artifact).where(Artifact.id.in_(artifact_ids)),
            ).all()
            for artifact in artifacts:
                if artifact.task_id != task_id or artifact.state != "published":
                    raise PlanValidationError(
                        ErrorCode.JOB_INPUT_UNAVAILABLE,
                        "计划引用了不可用的基准产物",
                        details={"artifact_id": artifact.id},
                    )
                frozen[("artifact", artifact.id)] = ("artifact", artifact.sha256)
        missing = sorted(refs - set(frozen))
        if missing:
            raise PlanValidationError(
                ErrorCode.JOB_INPUT_UNAVAILABLE,
                "计划引用了不存在的输入",
                details={
                    "missing_inputs": [
                        {"kind": kind, "id": ref_id}
                        for kind, ref_id in missing
                    ],
                },
            )
        return frozen


def _depends_on(plan: ValidatedPlan, plan_job_id: str) -> tuple[str, ...]:
    job = plan.dag.by_id().get(plan_job_id)
    if job is None:
        return ()
    return tuple(job.depends_on)


def _execution_spec(job: PlanJob) -> dict[str, object]:
    return {
        "plan_job_id": job.job_id,
        "tool": job.operation.tool,
        "arguments": job.operation.arguments,
        "expected_effect": job.operation.expected_effect,
        "verification_checks": list(job.verification_checks),
        "job_artifact_inputs": [
            {"job_id": ref.id, "role": ref.role.value, "ordinal": ref.ordinal}
            for ref in job.input_refs
            if ref.kind == "job_artifact"
        ],
    }
