"""Job DAG plan objects produced by the Plan Compiler (``Design.md`` 5.4).

The plan is a pure value object: it references uploads or published artifacts,
plan-local job ids, planned artifact slots and registered tools, never absolute
file paths.
"""

from __future__ import annotations

from typing import Literal, Self

from pydantic import Field, JsonValue, model_validator

from app.api.schemas.common import ContractModel
from app.api.schemas.tasks import JobType
from app.api.schemas.uploads import FileRole, SupportedFormat

PLAN_SCHEMA_VERSION = 1
JOB_ID_PATTERN = r"^[a-z][a-z0-9-]{0,63}$"

TERMINAL_SUCCESS_STATUSES = frozenset({"succeeded", "warning"})


class PlanLimits(ContractModel):
    """MVP execution limits from ``Design.md`` 5.5.

    Only the limits the Agent and Scheduler enforce are modelled here; budgets
    that belong to the executor (model/tool call counts, hard timeout) stay in
    ``AppSettings``.
    """

    max_jobs: int = Field(default=20, ge=1)
    max_dependency_depth: int = Field(default=3, ge=1)


class PlanInputRef(ContractModel):
    kind: Literal["uploaded_file", "artifact", "job_artifact"]
    id: str = Field(min_length=1, max_length=200)
    role: FileRole
    ordinal: int = Field(ge=0)


class PlanOutput(ContractModel):
    format: SupportedFormat
    artifact_slot: str = Field(min_length=1, max_length=200)


class PlanOperation(ContractModel):
    tool: str = Field(min_length=1, max_length=200)
    arguments: dict[str, JsonValue] = Field(default_factory=dict[str, JsonValue])
    expected_effect: str = Field(min_length=1, max_length=500)


class PlanJob(ContractModel):
    job_id: str = Field(pattern=JOB_ID_PATTERN)
    job_type: JobType
    goal: str = Field(min_length=1, max_length=1000)
    input_refs: list[PlanInputRef] = Field(default_factory=list[PlanInputRef])
    depends_on: list[str] = Field(default_factory=list[str])
    output: PlanOutput | None = None
    operation: PlanOperation
    verification_checks: list[str] = Field(default_factory=list[str])

    @model_validator(mode="after")
    def _no_self_dependency(self) -> Self:
        if self.job_id in self.depends_on:
            raise ValueError("Job 不能依赖自身")
        if len(set(self.depends_on)) != len(self.depends_on):
            raise ValueError("depends_on 不能重复")
        return self

    @property
    def is_delivery(self) -> bool:
        return self.job_type is not JobType.READ


class JobDag(ContractModel):
    """A complete, self-contained plan for one turn."""

    schema_version: Literal[1] = PLAN_SCHEMA_VERSION
    jobs: list[PlanJob] = Field(default_factory=list[PlanJob])

    @model_validator(mode="after")
    def _unique_job_ids(self) -> Self:
        seen: set[str] = set()
        for job in self.jobs:
            if job.job_id in seen:
                raise ValueError(f"job_id 重复: {job.job_id}")
            seen.add(job.job_id)
        return self

    def job_ids(self) -> tuple[str, ...]:
        return tuple(job.job_id for job in self.jobs)

    def by_id(self) -> dict[str, PlanJob]:
        return {job.job_id: job for job in self.jobs}
