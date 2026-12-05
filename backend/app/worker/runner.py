"""Single-Worker serial scheduling loop (``Design.md`` 8.2 and 5.9).

One cycle:

1. recover tasks whose lease expired while a previous Worker was running;
2. atomically claim the oldest claimable task;
3. plan the current turn (understand -> ambiguity gate -> compile -> persist DAG);
4. dispatch ready jobs one at a time in deterministic topological order;
5. aggregate the turn and task status and release the lease.

The loop never keeps execution state in memory: every transition is written to
the database before the next step runs.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import TypeVar
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.agent.orchestrator import JobPlanEntry, TurnOrchestrator, TurnPlanResult
from app.agent.report import TurnReportService
from app.api.schemas.events import (
    ClarificationRequiredEventData,
    JobBlockedEventData,
    JobStatusEventData,
    JobWaitingEventData,
    PlanCreatedEventData,
    TaskFinishedEventData,
    TaskStartedEventData,
    TurnFinishedEventData,
)
from app.api.schemas.tasks import DependencyState, JobStatus, TaskStatus, TurnStatus
from app.application.events import append_event
from app.infrastructure.clock import Clock
from app.infrastructure.db.models.job import Job, JobAttempt, JobInput
from app.infrastructure.db.models.task import Task, TaskTurn
from app.infrastructure.model_gateway import ModelGateway
from app.scheduling.aggregation import (
    aggregate_counts,
    aggregate_task_status,
    aggregate_turn_status,
)
from app.scheduling.budget import (
    BudgetLimits,
    budget_exhausted,
    repair_allowed,
    task_timed_out,
)
from app.scheduling.capabilities import CapabilityDirectory
from app.scheduling.errors import DomainError
from app.scheduling.inputs import materialize_job_inputs, plan_job_row_ids
from app.scheduling.plan import PlanLimits
from app.scheduling.readiness import (
    TERMINAL_JOB_STATUSES,
    ReadinessUpdate,
    read_turn_jobs,
    recompute_readiness,
)
from app.worker.executor import JobExecutionOutcome, JobExecutionRequest, JobExecutor
from app.worker.lease import ClaimedTask, LeaseManager, RecoveredTask
from app.worker.recovery import append_recovery_events

_log = logging.getLogger("doc_agent.worker")
T = TypeVar("T")

IDLE_SLEEP_SECONDS = 1.0
IDLE_JITTER_SECONDS = 0.5

# A job is claimable before its first attempt (planned) and while a repair
# round is pending (repairing).
_RUNNABLE_JOB_STATUSES = frozenset(
    {JobStatus.PLANNED.value, JobStatus.REPAIRING.value},
)

TERMINAL_TURN_STATUSES = frozenset(
    {
        TurnStatus.SUCCEEDED,
        TurnStatus.PARTIAL_SUCCESS,
        TurnStatus.WARNING,
        TurnStatus.FAILED,
        TurnStatus.INTERRUPTED,
    },
)


@dataclass(frozen=True, slots=True)
class ReadyJob:
    """Detached snapshot of a ready job, safe to use outside its session."""

    job_row_id: str
    turn_id: str
    plan_job_id: str
    job_type: str
    goal: str
    artifact_slot: str | None
    target_format: str | None
    execution_spec: dict[str, object]
    attempt_count: int


@dataclass(frozen=True, slots=True)
class WorkerCycleResult:
    recovered: tuple[RecoveredTask, ...] = ()
    claimed: ClaimedTask | None = None
    plan: TurnPlanResult | None = None
    executed_job_ids: tuple[str, ...] = ()
    turn_status: TurnStatus | None = None
    task_status: TaskStatus | None = None
    idle: bool = False
    error: str | None = None


class LeaseLostError(RuntimeError):
    pass


class WorkerRunner:
    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        clock: Clock,
        gateway: ModelGateway,
        lease: LeaseManager,
        capabilities: CapabilityDirectory | None = None,
        limits: PlanLimits | None = None,
        budget: BudgetLimits | None = None,
        executor: JobExecutor | None = None,
        idle_sleep_seconds: float = IDLE_SLEEP_SECONDS,
        heartbeat_interval_seconds: float | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock
        self._gateway = gateway
        self._lease = lease
        self._capabilities = capabilities
        self._limits = limits
        self._budget = budget or BudgetLimits()
        self._executor = executor
        self._reports = TurnReportService(
            session_factory=session_factory,
            gateway=gateway,
            clock=clock,
        )
        self._idle_sleep_seconds = idle_sleep_seconds
        self._heartbeat_interval_seconds = (
            heartbeat_interval_seconds
            if heartbeat_interval_seconds is not None
            else max(0.1, min(15.0, lease.lease_seconds / 3))
        )
        if self._heartbeat_interval_seconds <= 0:
            raise ValueError("heartbeat_interval_seconds 必须为正数")
        self._stop = False

    @property
    def worker_id(self) -> str:
        return self._lease.worker_id

    @property
    def lease(self) -> LeaseManager:
        return self._lease

    @property
    def budget(self) -> BudgetLimits:
        return self._budget

    @property
    def executor(self) -> JobExecutor | None:
        return self._executor

    async def run_once(self) -> WorkerCycleResult:
        recovered = self._lease.recover_expired_leases(
            on_recovered=append_recovery_events,
        )

        claimed = self._lease.claim_next()
        if claimed is None:
            await self._sleep_idle()
            return WorkerCycleResult(recovered=recovered, idle=True)

        try:
            return await self._run_claimed(claimed, recovered)
        except DomainError as exc:
            return await self._fail(
                claimed,
                recovered,
                exc.code.value,
                exc.message,
                details=exc.details,
            )
        except Exception as exc:  # noqa: BLE001 - the worker must never die silently
            _log.exception("worker cycle failed")
            return await self._fail(claimed, recovered, "TOOL_FAILED", str(exc))

    async def run_forever(self, *, max_cycles: int | None = None) -> None:
        cycles = 0
        while not self._stop:
            await self.run_once()
            cycles += 1
            if max_cycles is not None and cycles >= max_cycles:
                return

    def stop(self) -> None:
        self._stop = True

    # ------------------------------------------------------------- internals

    async def _run_claimed(
        self,
        claimed: ClaimedTask,
        recovered: tuple[RecoveredTask, ...],
    ) -> WorkerCycleResult:
        if claimed.turn_id is None:
            return await self._fail(
                claimed,
                recovered,
                "TASK_NOT_READY",
                "任务缺少当前轮次",
            )

        self._emit_started(claimed)
        try:
            plan = await self._await_with_heartbeat(
                claimed.task_id,
                lambda: self._plan(claimed),
            )
        except LeaseLostError:
            return WorkerCycleResult(
                recovered=recovered,
                claimed=claimed,
                error="LEASE_LOST: 规划期间任务租约已失效",
            )
        if plan.clarification is not None:
            self._lease.release(claimed.task_id)
            return WorkerCycleResult(
                recovered=recovered,
                claimed=claimed,
                plan=plan,
                turn_status=TurnStatus.AWAITING_CLARIFICATION,
                task_status=TaskStatus.AWAITING_CLARIFICATION,
            )

        executed, lease_lost = await self._dispatch(claimed)
        if lease_lost:
            return WorkerCycleResult(
                recovered=recovered,
                claimed=claimed,
                plan=plan,
                executed_job_ids=executed,
                error="LEASE_LOST: 任务租约已失效，停止调度",
            )
        turn_status, task_status = await self._finish(claimed)
        self._lease.release(claimed.task_id)
        return WorkerCycleResult(
            recovered=recovered,
            claimed=claimed,
            plan=plan,
            executed_job_ids=executed,
            turn_status=turn_status,
            task_status=task_status,
        )

    def _emit_started(self, claimed: ClaimedTask) -> None:
        """Emit ``task.started`` once per turn, not once per polling cycle."""

        now = self._clock.now()
        with self._session_factory() as session:
            turn = session.get(TaskTurn, claimed.turn_id) if claimed.turn_id is not None else None
            if turn is not None and turn.started_at is not None:
                return
            append_event(
                session,
                task_id=claimed.task_id,
                turn_id=claimed.turn_id,
                job_id=None,
                event_type="task.started",
                severity="info",
                message="Worker 开始执行任务",
                data=TaskStartedEventData(worker_id=self.worker_id),
                created_at=now,
            )
            session.commit()

    async def _plan(self, claimed: ClaimedTask) -> TurnPlanResult:
        assert claimed.turn_id is not None
        with self._session_factory() as session:
            orchestrator = TurnOrchestrator(
                session=session,
                gateway=self._gateway,
                clock=self._clock,
                capabilities=self._capabilities,
                limits=self._limits,
            )
            plan = await orchestrator.plan_turn(
                task_id=claimed.task_id,
                turn_id=claimed.turn_id,
            )
            if not plan.already_planned:
                self._emit_plan(session, task_id=claimed.task_id, plan=plan)
            session.commit()
            return plan

    async def _dispatch(self, claimed: ClaimedTask) -> tuple[tuple[str, ...], bool]:
        if self._executor is None or claimed.turn_id is None:
            return (), False
        executed: list[str] = []
        while True:
            if self._task_timed_out(claimed):
                self._interrupt_unfinished_jobs(
                    claimed,
                    "TASK_TIMEOUT",
                    "任务超过硬超时上限，停止新增工具或模型调用",
                )
                return tuple(executed), False
            ready = self._claim_ready_job(claimed.task_id, claimed.turn_id)
            if ready is None:
                return tuple(executed), False
            opened = self._open_attempt(claimed, ready)
            if opened is None:
                continue
            attempt_id, attempt_no = opened
            try:
                outcome = await self._await_with_heartbeat(
                    claimed.task_id,
                    partial(
                        self._execute,
                        claimed,
                        ready,
                        attempt_id,
                        attempt_no,
                    ),
                )
            except LeaseLostError:
                _log.warning("lease lost while running job %s", ready.job_row_id)
                self._close_attempt(attempt_id, "interrupted", None)
                return tuple(executed), True
            self._record_outcome(claimed, ready, outcome, attempt_id)
            executed.append(ready.job_row_id)

    def _claim_ready_job(
        self,
        task_id: str,
        turn_id: str,
    ) -> ReadyJob | None:
        with self._session_factory() as session:
            updates = recompute_readiness(session, turn_id=turn_id)
            self._emit_readiness_updates(
                session,
                task_id=task_id,
                turn_id=turn_id,
                updates=updates,
            )
            session.commit()
            row_ids = plan_job_row_ids(session, turn_id)
            for job in read_turn_jobs(session, turn_id):
                if not (
                    job.dependency_state == DependencyState.READY.value
                    and job.status in _RUNNABLE_JOB_STATUSES
                ):
                    continue
                materialized = materialize_job_inputs(
                    session,
                    job=job,
                    row_ids=row_ids,
                )
                if not materialized.ready:
                    # A successor may not run on an unusable predecessor output:
                    # block it and keep scanning, so unrelated branches proceed.
                    job.status = JobStatus.BLOCKED.value
                    job.dependency_state = DependencyState.BLOCKED.value
                    job.error_json = {
                        "code": "JOB_INPUT_UNAVAILABLE",
                        "message": materialized.blocked_reason,
                    }
                    append_event(
                        session,
                        task_id=task_id,
                        turn_id=turn_id,
                        job_id=job.id,
                        event_type="job.blocked",
                        severity="error",
                        message=materialized.blocked_reason or "前驱产物不可用，Job 被阻塞",
                        data=JobBlockedEventData(
                            blocked_reason=materialized.blocked_reason or "前驱产物不可用",
                        ),
                        created_at=self._clock.now(),
                    )
                    session.commit()
                    continue
                exhausted = budget_exhausted(job, self._budget)
                if exhausted is not None:
                    job.status = JobStatus.FAILED.value
                    job.dependency_state = DependencyState.BLOCKED.value
                    job.error_json = {
                        "code": exhausted,
                        "message": "Job 调用预算已耗尽，不再打开新尝试",
                    }
                    job.finished_at = self._clock.now()
                    append_event(
                        session,
                        task_id=task_id,
                        turn_id=turn_id,
                        job_id=job.id,
                        event_type="job.status",
                        severity="error",
                        message="Job 模型/工具调用预算已耗尽",
                        data=JobStatusEventData(
                            status=JobStatus.FAILED,
                            dependency_state=DependencyState.BLOCKED,
                        ),
                        created_at=self._clock.now(),
                    )
                    session.commit()
                    continue
                session.commit()
                return ReadyJob(
                    job_row_id=job.id,
                    turn_id=job.turn_id,
                    plan_job_id=str(
                        job.execution_spec_json.get("plan_job_id", job.id),
                    ),
                    job_type=job.job_type,
                    goal=job.goal,
                    artifact_slot=job.artifact_slot,
                    target_format=job.target_format,
                    execution_spec=dict(job.execution_spec_json),
                    attempt_count=job.attempt_count,
                )
        return None

    def _open_attempt(
        self,
        claimed: ClaimedTask,
        ready: ReadyJob,
    ) -> tuple[str, int] | None:
        """Open a fresh ``job_attempts`` row for this execution (Design 5.9.5).

        Attempt ``no > 1`` is a repair round opened after
        :meth:`_handle_repairable_failure` marked the Job ``repairing``. The
        guard here is a backstop for a Job whose repair budget was spent
        elsewhere: it fails the Job instead of opening one more attempt.
        """

        now = self._clock.now()
        with self._session_factory() as session:
            persisted_max = session.scalar(
                select(func.max(JobAttempt.attempt_no)).where(
                    JobAttempt.job_id == ready.job_row_id,
                ),
            )
            attempt_no = (persisted_max or 0) + 1
            job = session.get(Job, ready.job_row_id)
            if (
                attempt_no > 1
                and job is not None
                and not repair_allowed(
                    job.repair_count,
                    self._budget.max_repair_rounds,
                )
            ):
                job.status = JobStatus.FAILED.value
                job.dependency_state = DependencyState.BLOCKED.value
                job.error_json = {
                    "code": "REPAIR_LIMIT_EXCEEDED",
                    "message": f"已超过 {self._budget.max_repair_rounds} 轮修复上限",
                }
                append_event(
                    session,
                    task_id=claimed.task_id,
                    turn_id=ready.turn_id,
                    job_id=job.id,
                    event_type="job.status",
                    severity="error",
                    message="修复轮次已达上限，不再打开新尝试",
                    data=JobStatusEventData(
                        status=JobStatus.FAILED,
                        dependency_state=DependencyState.BLOCKED,
                    ),
                    created_at=now,
                )
                session.commit()
                return None
            attempt = JobAttempt(
                job_id=ready.job_row_id,
                attempt_no=attempt_no,
                status="running",
                started_at=now,
            )
            session.add(attempt)
            if job is not None:
                job.attempt_count = attempt_no
                if attempt_no > 1:
                    job.repair_count += 1
            session.flush()
            attempt_id = attempt.id
            session.commit()
            return attempt_id, attempt_no

    def _close_attempt(
        self,
        attempt_id: str,
        status: str,
        error: dict[str, object] | None,
    ) -> None:
        now = self._clock.now()
        with self._session_factory() as session:
            attempt = session.get(JobAttempt, attempt_id)
            if attempt is None:
                return
            attempt.status = status
            attempt.finished_at = now
            if error is not None:
                attempt.error_json = dict(error)
            session.commit()

    async def _execute(
        self,
        claimed: ClaimedTask,
        ready: ReadyJob,
        attempt_id: str,
        attempt_no: int,
    ) -> JobExecutionOutcome:
        executor = self._executor
        if executor is None:
            return JobExecutionOutcome.failed("TOOL_FAILED", "未注册执行器")
        request = JobExecutionRequest(
            task_id=claimed.task_id,
            turn_id=ready.turn_id,
            job_id=ready.job_row_id,
            plan_job_id=ready.plan_job_id,
            job_type=ready.job_type,
            goal=ready.goal,
            artifact_slot=ready.artifact_slot,
            target_format=ready.target_format,
            execution_spec=ready.execution_spec,
            attempt_id=attempt_id,
            attempt_no=attempt_no,
            frozen_inputs=self._frozen_inputs(ready.job_row_id),
        )
        try:
            return await executor.execute(request)
        except Exception as exc:  # noqa: BLE001 - one tool failure must not stop the loop
            _log.warning("job execution raised", exc_info=exc)
            return JobExecutionOutcome.failed("TOOL_FAILED", str(exc))

    def _frozen_inputs(self, job_id: str) -> tuple[tuple[str, str, str, str], ...]:
        with self._session_factory() as session:
            rows = session.scalars(
                select(JobInput).where(JobInput.job_id == job_id).order_by(JobInput.ordinal.asc()),
            ).all()
        return tuple((row.input_kind, row.input_id, row.role, row.frozen_sha256) for row in rows)

    def _task_timed_out(self, claimed: ClaimedTask) -> bool:
        now = self._clock.now()
        with self._session_factory() as session:
            turn = session.get(TaskTurn, claimed.turn_id) if claimed.turn_id is not None else None
            task = session.get(Task, claimed.task_id)
            started_at = (
                turn.started_at if turn is not None and turn.started_at is not None else None
            )
            if started_at is None and task is not None:
                started_at = task.started_at
            return task_timed_out(
                started_at,
                now,
                self._budget.task_timeout_seconds,
            )

    def _interrupt_unfinished_jobs(
        self,
        claimed: ClaimedTask,
        code: str,
        message: str,
    ) -> None:
        if claimed.turn_id is None:
            return
        now = self._clock.now()
        with self._session_factory() as session:
            turn = session.get(TaskTurn, claimed.turn_id)
            if turn is not None and turn.error_json is None:
                # The turn keeps its aggregated status, but the reason must be
                # readable: only job rows otherwise carry the error code.
                turn.error_json = {"code": code, "message": message}
            for job in read_turn_jobs(session, claimed.turn_id):
                if job.status in TERMINAL_JOB_STATUSES:
                    continue
                job.status = JobStatus.INTERRUPTED.value
                job.dependency_state = DependencyState.BLOCKED.value
                job.finished_at = now
                job.error_json = {"code": code, "message": message}
                self._emit_job_status(
                    session,
                    claimed=claimed,
                    row=job,
                    status=JobStatus.INTERRUPTED,
                    dependency_state=DependencyState.BLOCKED,
                    severity="error",
                    message=message,
                    now=now,
                )
            session.commit()

    def _record_outcome(
        self,
        claimed: ClaimedTask,
        ready: ReadyJob,
        outcome: JobExecutionOutcome,
        attempt_id: str,
    ) -> None:
        now = self._clock.now()
        severity = {
            "succeeded": "success",
            "warning": "warning",
            "failed": "error",
        }[outcome.status]
        with self._session_factory() as session:
            row = session.get(Job, ready.job_row_id)
            if row is None:
                return
            attempt = session.get(JobAttempt, attempt_id)
            if attempt is not None:
                row.attempt_count = attempt.attempt_no
                attempt.status = outcome.status
                attempt.finished_at = now
                if outcome.status == "failed":
                    attempt.error_json = {
                        "code": outcome.error_code or "TOOL_FAILED",
                        "message": outcome.error_message or outcome.summary,
                    }
            if outcome.warning_codes:
                row.warning_codes_json = sorted(
                    {*row.warning_codes_json, *outcome.warning_codes},
                )
            if outcome.status == "failed":
                failure = {
                    "code": outcome.error_code or "TOOL_FAILED",
                    "message": outcome.error_message or outcome.summary,
                }
                # A repairable failure keeps the job schedulable as a new
                # repair attempt (Design 5.8 / 5.9.5) until the round budget is
                # spent; only then does it become a terminal failure.
                repaired = (
                    outcome.repairable
                    and self._executor is not None
                    and self._handle_repairable_failure(
                        session,
                        claimed=claimed,
                        row=row,
                        failure=failure,
                        now=now,
                    )
                )
                if repaired:
                    session.commit()
                    return
                row.status = JobStatus.FAILED.value
                row.finished_at = now
                row.error_json = failure
                self._emit_job_status(
                    session,
                    claimed=claimed,
                    row=row,
                    status=JobStatus.FAILED,
                    dependency_state=DependencyState.READY,
                    severity=severity,
                    message=outcome.summary,
                    now=now,
                )
            else:
                row.status = outcome.job_status.value
                row.finished_at = now
                row.error_json = None
                self._emit_job_status(
                    session,
                    claimed=claimed,
                    row=row,
                    status=outcome.job_status,
                    dependency_state=DependencyState.READY,
                    severity=severity,
                    message=outcome.summary,
                    now=now,
                )
            session.commit()

    def _handle_repairable_failure(
        self,
        session: Session,
        *,
        claimed: ClaimedTask,
        row: Job,
        failure: dict[str, str],
        now: datetime,
    ) -> bool:
        """Turn a repairable failure into the next repair round, or a final fail.

        Returns ``False`` when repairs are disabled by configuration, so the
        caller keeps the original failure instead of reporting a repair limit.
        """

        if repair_allowed(row.repair_count, self._budget.max_repair_rounds):
            row.status = JobStatus.REPAIRING.value
            row.dependency_state = DependencyState.READY.value
            row.error_json = failure
            row.finished_at = None
            self._emit_job_status(
                session,
                claimed=claimed,
                row=row,
                status=JobStatus.REPAIRING,
                dependency_state=DependencyState.READY,
                severity="warning",
                message=(f"进入第 {row.repair_count + 1} 轮修复：{failure['message']}"),
                now=now,
            )
            return True
        if self._budget.max_repair_rounds > 0:
            row.status = JobStatus.FAILED.value
            row.dependency_state = DependencyState.BLOCKED.value
            row.finished_at = now
            row.error_json = {
                "code": "REPAIR_LIMIT_EXCEEDED",
                "message": (
                    f"已用完 {self._budget.max_repair_rounds} 轮修复，"
                    f"仍存在未通过的验证项：{failure['message']}"
                ),
            }
            self._emit_job_status(
                session,
                claimed=claimed,
                row=row,
                status=JobStatus.FAILED,
                dependency_state=DependencyState.BLOCKED,
                severity="error",
                message="修复轮次已达上限，Job 不再重试",
                now=now,
            )
            return True
        return False

    def _emit_job_status(
        self,
        session: Session,
        *,
        claimed: ClaimedTask,
        row: Job,
        status: JobStatus,
        dependency_state: DependencyState,
        severity: str,
        message: str,
        now: datetime,
    ) -> None:
        append_event(
            session,
            task_id=claimed.task_id,
            turn_id=row.turn_id,
            job_id=row.id,
            event_type="job.status",
            severity=severity,
            message=message,
            data=JobStatusEventData(
                status=status,
                dependency_state=dependency_state,
            ),
            created_at=now,
        )

    async def _finish(
        self,
        claimed: ClaimedTask,
    ) -> tuple[TurnStatus, TaskStatus]:
        """Aggregate the turn, write the run report, then close the turn.

        The report is persisted before ``turn.finished``/``task.finished`` are
        emitted so a single client refetch already contains it. Report failures
        never change the aggregated outcome.
        """

        turn_status, task_status = self._aggregate(claimed)
        if turn_status not in TERMINAL_TURN_STATUSES:
            return turn_status, task_status
        try:
            await self._await_with_heartbeat(
                claimed.task_id,
                partial(self._write_report, claimed, turn_status),
            )
        except LeaseLostError:
            _log.warning("lease lost while writing the turn report")
        except Exception:  # noqa: BLE001 - never let the report mask the outcome
            _log.exception("turn report generation failed")
        self._close_turn(claimed, turn_status, task_status)
        return turn_status, task_status

    def _aggregate(self, claimed: ClaimedTask) -> tuple[TurnStatus, TaskStatus]:
        now = self._clock.now()
        assert claimed.turn_id is not None
        with self._session_factory() as session:
            task = session.get(Task, claimed.task_id)
            turn = session.get(TaskTurn, claimed.turn_id)
            if task is None:
                return TurnStatus.FAILED, TaskStatus.FAILED
            updates = recompute_readiness(session, turn_id=claimed.turn_id)
            self._emit_readiness_updates(
                session,
                task_id=claimed.task_id,
                turn_id=claimed.turn_id,
                updates=updates,
            )
            statuses = [job.status for job in read_turn_jobs(session, claimed.turn_id)]
            turn_status = aggregate_turn_status(
                statuses,
                awaiting_executor=self._executor is None,
            )
            task_status = aggregate_task_status(turn_status)
            if turn is not None:
                turn.status = turn_status.value
            # Keep the task lease-active until the report has been written;
            # ``_close_turn`` persists the terminal task status afterwards.
            task.status = (
                TaskStatus.RUNNING.value
                if turn_status in TERMINAL_TURN_STATUSES
                else task_status.value
            )
            task.aggregate_json = aggregate_counts(statuses)
            task.updated_at = now
            session.commit()
            return turn_status, task_status

    async def _write_report(
        self,
        claimed: ClaimedTask,
        turn_status: TurnStatus,
    ) -> None:
        if claimed.turn_id is None:
            return
        await self._reports.write_turn_report(
            task_id=claimed.task_id,
            turn_id=claimed.turn_id,
            turn_status=turn_status,
        )

    def _close_turn(
        self,
        claimed: ClaimedTask,
        turn_status: TurnStatus,
        task_status: TaskStatus,
    ) -> None:
        now = self._clock.now()
        assert claimed.turn_id is not None
        with self._session_factory() as session:
            task = session.get(Task, claimed.task_id)
            turn = session.get(TaskTurn, claimed.turn_id)
            if task is None:
                return
            if turn is not None:
                turn.status = turn_status.value
                turn.finished_at = now
            task.status = task_status.value
            task.finished_at = now
            task.updated_at = now
            append_event(
                session,
                task_id=task.id,
                turn_id=claimed.turn_id,
                job_id=None,
                event_type="turn.finished",
                severity="info",
                message="当前轮次结束",
                data=TurnFinishedEventData(turn_status=turn_status),
                created_at=now,
            )
            append_event(
                session,
                task_id=task.id,
                turn_id=claimed.turn_id,
                job_id=None,
                event_type="task.finished",
                severity="info",
                message="任务状态已聚合",
                data=TaskFinishedEventData(task_status=task_status),
                created_at=now,
            )
            session.commit()

    def _emit_plan(
        self,
        session: Session,
        *,
        task_id: str,
        plan: TurnPlanResult,
    ) -> None:
        now = self._clock.now()
        if plan.clarification is not None:
            append_event(
                session,
                task_id=task_id,
                turn_id=plan.turn_id,
                job_id=None,
                event_type="clarification.required",
                severity="info",
                message="任务等待用户补充信息",
                data=ClarificationRequiredEventData(
                    clarification_id=UUID(plan.clarification.clarification_id),
                    question=plan.clarification.question,
                ),
                created_at=now,
            )
            return
        if not plan.jobs:
            return
        append_event(
            session,
            task_id=task_id,
            turn_id=plan.turn_id,
            job_id=None,
            event_type="plan.created",
            severity="info",
            message=f"已生成 {len(plan.jobs)} 个 Job 的执行计划",
            data=PlanCreatedEventData(job_count=len(plan.jobs)),
            created_at=now,
        )
        for entry in plan.jobs:
            self._emit_job_entry(
                session,
                task_id=task_id,
                turn_id=plan.turn_id,
                entry=entry,
            )

    def _emit_job_entry(
        self,
        session: Session,
        *,
        task_id: str,
        turn_id: str,
        entry: JobPlanEntry,
    ) -> None:
        now = self._clock.now()
        if entry.dependency_state is DependencyState.BLOCKED:
            append_event(
                session,
                task_id=task_id,
                turn_id=turn_id,
                job_id=entry.job_row_id,
                event_type="job.blocked",
                severity="error",
                message="Job 因前驱失败被阻塞",
                data=JobBlockedEventData(blocked_reason="必要前驱失败或产物不可用"),
                created_at=now,
            )
            return
        if entry.dependency_state is DependencyState.WAITING:
            append_event(
                session,
                task_id=task_id,
                turn_id=turn_id,
                job_id=entry.job_row_id,
                event_type="job.waiting",
                severity="info",
                message="Job 等待前驱完成",
                data=JobWaitingEventData(
                    depends_on=[UUID(dependency) for dependency in entry.depends_on],
                ),
                created_at=now,
            )
            return
        append_event(
            session,
            task_id=task_id,
            turn_id=turn_id,
            job_id=entry.job_row_id,
            event_type="job.status",
            severity="info",
            message="Job 已就绪",
            data=JobStatusEventData(
                status=entry.status,
                dependency_state=entry.dependency_state,
            ),
            created_at=now,
        )

    def _emit_readiness_updates(
        self,
        session: Session,
        *,
        task_id: str,
        turn_id: str,
        updates: tuple[ReadinessUpdate, ...],
    ) -> None:
        now = self._clock.now()
        for update in updates:
            if update.status is JobStatus.BLOCKED:
                append_event(
                    session,
                    task_id=task_id,
                    turn_id=turn_id,
                    job_id=update.job_row_id,
                    event_type="job.blocked",
                    severity="error",
                    message=update.blocked_reason or "Job 因前驱失败被阻塞",
                    data=JobBlockedEventData(
                        blocked_reason=(update.blocked_reason or "必要前驱失败或产物不可用"),
                    ),
                    created_at=now,
                )
                continue
            append_event(
                session,
                task_id=task_id,
                turn_id=turn_id,
                job_id=update.job_row_id,
                event_type="job.status",
                severity="info",
                message="Job 依赖状态已更新",
                data=JobStatusEventData(
                    status=update.status,
                    dependency_state=update.dependency_state,
                ),
                created_at=now,
            )

    async def _fail(
        self,
        claimed: ClaimedTask,
        recovered: tuple[RecoveredTask, ...],
        code: str,
        message: str,
        *,
        details: dict[str, object] | None = None,
    ) -> WorkerCycleResult:
        now = self._clock.now()
        with self._session_factory() as session:
            task = session.get(Task, claimed.task_id)
            if task is not None:
                task.updated_at = now
                if claimed.turn_id is not None:
                    turn = session.get(TaskTurn, claimed.turn_id)
                    if turn is not None:
                        turn.status = TurnStatus.FAILED.value
                        turn.error_json = {
                            "code": code,
                            "message": message,
                            "details": details or {},
                        }
                session.commit()

        if claimed.turn_id is not None:
            try:
                await self._await_with_heartbeat(
                    claimed.task_id,
                    partial(
                        self._write_failure_report,
                        claimed,
                        code,
                        message,
                    ),
                )
            except LeaseLostError:
                _log.warning("lease lost while writing failure report")
            except Exception:  # noqa: BLE001 - keep the original failure
                _log.exception("failure report generation failed")

        with self._session_factory() as session:
            task = session.get(Task, claimed.task_id)
            if task is not None:
                task.status = TaskStatus.FAILED.value
                task.finished_at = now
                task.updated_at = now
                if claimed.turn_id is not None:
                    turn = session.get(TaskTurn, claimed.turn_id)
                    if turn is not None:
                        turn.finished_at = now
                    append_event(
                        session,
                        task_id=task.id,
                        turn_id=claimed.turn_id,
                        job_id=None,
                        event_type="task.finished",
                        severity="error",
                        message=message,
                        data=TaskFinishedEventData(
                            task_status=TaskStatus.FAILED,
                        ),
                        created_at=now,
                    )
                session.commit()
        self._lease.release(claimed.task_id)
        return WorkerCycleResult(
            recovered=recovered,
            claimed=claimed,
            turn_status=TurnStatus.FAILED,
            task_status=TaskStatus.FAILED,
            error=f"{code}: {message}",
        )

    async def _write_failure_report(
        self,
        claimed: ClaimedTask,
        code: str,
        message: str,
    ) -> None:
        if claimed.turn_id is None:
            return
        await self._reports.write_turn_report(
            task_id=claimed.task_id,
            turn_id=claimed.turn_id,
            turn_status=TurnStatus.FAILED,
            failure_code=code,
            failure_message=message,
        )

    async def _sleep_idle(self) -> None:
        jitter = random.uniform(0.0, IDLE_JITTER_SECONDS)
        await self._clock.sleep(self._idle_sleep_seconds + jitter)

    async def _await_with_heartbeat(
        self,
        task_id: str,
        operation: Callable[[], Awaitable[T]],
    ) -> T:
        if self._lease.heartbeat(task_id) is None:
            raise LeaseLostError
        work = asyncio.ensure_future(operation())
        try:
            while True:
                done, _ = await asyncio.wait(
                    {work},
                    timeout=self._heartbeat_interval_seconds,
                )
                if done:
                    return work.result()
                if self._lease.heartbeat(task_id) is None:
                    raise LeaseLostError
        finally:
            if not work.done():
                work.cancel()
                await asyncio.gather(work, return_exceptions=True)
