"""Execution port between the Worker loop and the document tool layer.

The port carries the ``job_attempts`` identity so an executor can attach tool
invocations and validation results to the exact attempt it ran under.

T19 delivered the serial scheduling skeleton only: a single Worker claims a task,
plans it and dispatches ready jobs in deterministic order. The document tools
themselves belong to T21/T58/T59, so execution is expressed as a protocol that
those tasks implement without touching the lease or scheduling code.

When no executor is registered the Worker stops after planning and leaves the
turn in ``waiting_dependency``. It never writes a fabricated success, failure or
artifact.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol

from app.api.schemas.tasks import JobStatus

ExecutionStatus = Literal["succeeded", "warning", "failed"]


@dataclass(frozen=True, slots=True)
class JobExecutionRequest:
    """Everything an executor may use, expressed with ids only."""

    task_id: str
    turn_id: str
    job_id: str
    plan_job_id: str
    job_type: str
    goal: str
    artifact_slot: str | None
    target_format: str | None
    execution_spec: dict[str, object]
    attempt_id: str = ""
    attempt_no: int = 1
    frozen_inputs: tuple[tuple[str, str, str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class JobExecutionOutcome:
    status: ExecutionStatus
    summary: str
    warning_codes: tuple[str, ...] = ()
    error_code: str | None = None
    error_message: str | None = None
    metadata: dict[str, object] = field(default_factory=dict[str, object])
    repairable: bool = False

    @classmethod
    def succeeded(cls, summary: str) -> JobExecutionOutcome:
        return cls(status="succeeded", summary=summary)

    @classmethod
    def warning(cls, summary: str, *codes: str) -> JobExecutionOutcome:
        return cls(status="warning", summary=summary, warning_codes=tuple(codes))

    @classmethod
    def failed(
        cls,
        code: str,
        message: str,
        *,
        repairable: bool = False,
    ) -> JobExecutionOutcome:
        return cls(
            status="failed",
            summary=message,
            error_code=code,
            error_message=message,
            repairable=repairable,
        )

    @property
    def job_status(self) -> JobStatus:
        if self.status == "succeeded":
            return JobStatus.SUCCEEDED
        if self.status == "warning":
            return JobStatus.WARNING
        return JobStatus.FAILED


class JobExecutor(Protocol):
    async def execute(self, request: JobExecutionRequest) -> JobExecutionOutcome: ...
