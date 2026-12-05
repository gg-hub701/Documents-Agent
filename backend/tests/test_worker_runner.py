# pyright: basic
"""T19 end-to-end tests: claim -> plan -> persist -> events -> aggregate."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import pytest
from app.agent.report import REPORT_MESSAGE_KIND
from app.api.schemas.tasks import (
    DependencyState,
    JobStatus,
    TaskStatus,
    TurnStatus,
)
from app.application.tasks import TaskService
from app.infrastructure.db.models.artifact import Artifact
from app.infrastructure.db.models.event import ExecutionEvent
from app.infrastructure.db.models.job import (
    Job,
    JobAttempt,
    JobDependency,
    JobInput,
    ValidationResult,
)
from app.infrastructure.db.models.task import Message, Task, TaskTurn
from app.infrastructure.db.models.upload import UploadedFile
from app.infrastructure.model_gateway import FakeModelGateway, ModelOperation
from app.scheduling.aggregation import aggregate_turn_status
from app.scheduling.budget import BudgetLimits
from app.worker.executor import JobExecutionOutcome, JobExecutionRequest
from app.worker.lease import ClaimedTask, LeaseManager
from app.worker.read_executor import ReadJobExecutor
from app.worker.runner import ReadyJob, WorkerRunner
from sqlalchemy import select

from backend.tests.support.agent_fixtures import (
    TestDatabase,
    clarification_payload,
    create_task_with_turn,
    fixed_clock,
    intent_payload,
    prepare_database,
)


class RecordingExecutor:
    """Publishes a fake artifact for delivery jobs so successors can run.

    T59 requires a published artifact before a dependent job is schedulable, so a
    delivery job that returns success without publishing would block its
    successor on purpose.
    """

    def __init__(
        self,
        outcomes: list[JobExecutionOutcome] | None = None,
        *,
        database: TestDatabase | None = None,
    ) -> None:
        self.requests: list[JobExecutionRequest] = []
        self._outcomes = list(outcomes or [])
        self._database = database
        self.completed = 0

    def _publish(self, request: JobExecutionRequest) -> None:
        if self._database is None:
            return
        sessions = self._database.sessions
        with sessions() as session:
            artifact = Artifact(
                task_id=request.task_id,
                turn_id=request.turn_id,
                job_id=request.job_id,
                kind="result",
                format=request.target_format or "docx",
                relative_path=f"tasks/{request.task_id}/artifacts/{request.job_id}.bin",
                sha256="f" * 64,
                size_bytes=8,
                state="published",
                is_latest_working=False,
                metadata_json={},
            )
            session.add(artifact)
            session.flush()
            job = session.get(Job, request.job_id)
            if job is not None:
                job.result_artifact_id = artifact.id
            session.commit()

    async def execute(self, request: JobExecutionRequest) -> JobExecutionOutcome:
        self.requests.append(request)
        if self._outcomes:
            outcome = self._outcomes.pop(0)
        else:
            outcome = JobExecutionOutcome.succeeded(f"{request.job_type} 完成")
        if outcome.status != "failed" and request.job_type != "read":
            self._publish(request)
        self.completed += 1
        return outcome


class LeaseLostAfterOneJob(LeaseManager):
    def __init__(
        self,
        *args,
        executor: RecordingExecutor,
        **kwargs,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._executor = executor

    def heartbeat(self, task_id: str):  # pyright: ignore[reportUnknownParameterType]
        if self._executor.completed >= 1:
            return None
        return super().heartbeat(task_id)


class RecordingLease(LeaseManager):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.heartbeat_count = 0

    def heartbeat(self, task_id: str):  # pyright: ignore[reportUnknownParameterType]
        self.heartbeat_count += 1
        return super().heartbeat(task_id)


class SlowExecutor(RecordingExecutor):
    async def execute(self, request: JobExecutionRequest) -> JobExecutionOutcome:
        await asyncio.sleep(0.05)
        return await super().execute(request)


class RepairableFailureExecutor(RecordingExecutor):
    """Fails validation like an edit job, then succeeds after N repairs."""

    def __init__(self, failures: int) -> None:
        super().__init__()
        self._remaining = failures

    async def execute(self, request: JobExecutionRequest) -> JobExecutionOutcome:
        self.requests.append(request)
        self.completed += 1
        if self._remaining > 0:
            self._remaining -= 1
            return JobExecutionOutcome.failed(
                "VALIDATION_FAILED",
                "编辑产物未通过验证",
                repairable=True,
            )
        return JobExecutionOutcome.succeeded("修复后通过验证")


def _runner(database, clock, gateway, *, executor=None, budget=None) -> WorkerRunner:
    lease = LeaseManager(database.sessions, clock, worker_id="worker-test")
    return WorkerRunner(
        session_factory=database.sessions,
        clock=clock,
        gateway=gateway,
        lease=lease,
        executor=executor,
        budget=budget,
        idle_sleep_seconds=0.0,
    )


def _event_types(database, task_id: str) -> list[str]:
    with database.sessions() as session:
        return list(
            session.scalars(
                select(ExecutionEvent.type)
                .where(ExecutionEvent.task_id == task_id)
                .order_by(ExecutionEvent.id.asc()),
            ).all(),
        )


def test_aggregation_does_not_finalize_mixed_job_statuses() -> None:
    assert (
        aggregate_turn_status(["succeeded", "planned"], awaiting_executor=False)
        is TurnStatus.RUNNING
    )
    assert (
        aggregate_turn_status(
            ["succeeded", "waiting_dependency"],
            awaiting_executor=False,
        )
        is TurnStatus.WAITING_DEPENDENCY
    )


def test_open_attempt_uses_persisted_max_after_previous_crash(
    tmp_path: Path,
) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, _ = create_task_with_turn(database.sessions)
    with database.sessions() as session:
        job = Job(
            task_id=task_id,
            turn_id=turn_id,
            plan_index=0,
            job_type="read",
            goal="Read the file",
            status="planned",
            dependency_state="ready",
            execution_spec_json={"plan_job_id": "read-1"},
        )
        session.add(job)
        session.flush()
        session.add(
            JobAttempt(
                job_id=job.id,
                attempt_no=1,
                status="interrupted",
            ),
        )
        session.commit()
        job_id = job.id

    runner = _runner(database, clock, FakeModelGateway(responses={}))
    claimed = ClaimedTask(
        task_id=task_id,
        turn_id=turn_id,
        worker_id="worker-test",
        lease_expires_at=clock.now() + timedelta(seconds=60),
    )
    ready = ReadyJob(
        job_row_id=job_id,
        turn_id=turn_id,
        plan_job_id="read-1",
        job_type="read",
        goal="Read the file",
        artifact_slot=None,
        target_format=None,
        execution_spec={"plan_job_id": "read-1"},
        attempt_count=0,
    )

    opened = runner._open_attempt(claimed, ready)

    assert opened is not None
    attempt_id, attempt_no = opened
    assert attempt_no == 2
    with database.sessions() as session:
        attempt = session.get(JobAttempt, attempt_id)
        job = session.get(Job, job_id)
        attempt_numbers = session.scalars(
            select(JobAttempt.attempt_no)
            .where(JobAttempt.job_id == job_id)
            .order_by(JobAttempt.attempt_no),
        ).all()
    assert attempt is not None and attempt.attempt_no == 2
    assert job is not None and job.attempt_count == 2
    assert job.repair_count == 1
    assert list(attempt_numbers) == [1, 2]


def test_successful_retry_clears_previous_job_error(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, _ = create_task_with_turn(database.sessions)
    with database.sessions() as session:
        job = Job(
            task_id=task_id,
            turn_id=turn_id,
            plan_index=0,
            job_type="convert",
            goal="Convert the file",
            status=JobStatus.FAILED.value,
            dependency_state="ready",
            execution_spec_json={"plan_job_id": "convert-1"},
            error_json={"code": "TOOL_FAILED", "message": "first attempt failed"},
        )
        session.add(job)
        session.flush()
        attempt = JobAttempt(
            job_id=job.id,
            attempt_no=2,
            status="running",
        )
        session.add(attempt)
        session.flush()
        job_id = job.id
        attempt_id = attempt.id
        session.commit()

    runner = _runner(database, clock, FakeModelGateway(responses={}))
    claimed = ClaimedTask(
        task_id=task_id,
        turn_id=turn_id,
        worker_id="worker-test",
        lease_expires_at=clock.now() + timedelta(seconds=60),
    )
    ready = ReadyJob(
        job_row_id=job_id,
        turn_id=turn_id,
        plan_job_id="convert-1",
        job_type="convert",
        goal="Convert the file",
        artifact_slot=None,
        target_format="pdf",
        execution_spec={"plan_job_id": "convert-1"},
        attempt_count=1,
    )

    runner._record_outcome(
        claimed,
        ready,
        JobExecutionOutcome.succeeded("retry succeeded"),
        attempt_id,
    )

    with database.sessions() as session:
        stored_job = session.get(Job, job_id)
        stored_attempt = session.get(JobAttempt, attempt_id)
    assert stored_job is not None
    assert stored_job.status == JobStatus.SUCCEEDED.value
    assert stored_job.error_json is None
    assert stored_attempt is not None
    assert stored_attempt.status == "succeeded"


@pytest.mark.asyncio
async def test_worker_plans_a_read_task_and_persists_the_dag(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[("notes.txt", "txt", {})],
    )
    gateway = FakeModelGateway(
        responses={
            ModelOperation.UNDERSTAND: intent_payload(
                file_ids=(file_ids["notes.txt"],),
            ),
        },
    )

    result = await _runner(database, clock, gateway).run_once()

    assert result.claimed is not None
    assert result.claimed.task_id == task_id
    assert result.plan is not None
    assert [job.plan_job_id for job in result.plan.jobs] == ["read-1"]
    # No executor is registered, so nothing may be reported as finished.
    assert result.turn_status is TurnStatus.WAITING_DEPENDENCY
    assert result.task_status is TaskStatus.WAITING_DEPENDENCY

    with database.sessions() as session:
        jobs = session.scalars(select(Job).where(Job.task_id == task_id)).all()
        inputs = session.scalars(
            select(JobInput).where(JobInput.job_id == jobs[0].id),
        ).all()
        turn = session.get(TaskTurn, turn_id)
        task = session.get(Task, task_id)

    assert len(jobs) == 1
    assert jobs[0].artifact_slot is None
    assert jobs[0].status == JobStatus.PLANNED.value
    assert jobs[0].dependency_state == "ready"
    assert inputs[0].frozen_sha256 == "b" * 64
    assert turn is not None
    assert turn.task_kinds == ["read"]
    assert turn.plan_json is not None
    assert turn.plan_json["order"] == ["read-1"]
    assert task is not None
    assert task.lease_owner is None

    types = _event_types(database, task_id)
    assert types[0] == "task.started"
    assert "plan.created" in types
    assert "job.status" in types
    # A waiting turn must not emit closing events on every poll.
    assert "turn.finished" not in types


@pytest.mark.asyncio
async def test_second_cycle_reuses_the_plan_without_new_plan_events(
    tmp_path: Path,
) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, _, file_ids = create_task_with_turn(
        database.sessions,
        files=[("notes.txt", "txt", {})],
    )
    gateway = FakeModelGateway(
        responses={
            ModelOperation.UNDERSTAND: intent_payload(
                file_ids=(file_ids["notes.txt"],),
            ),
        },
    )
    runner = _runner(database, clock, gateway)
    await runner.run_once()
    first_events = _event_types(database, task_id)

    second = await runner.run_once()

    assert second.claimed is not None
    assert second.plan is not None
    assert second.plan.already_planned is True
    assert _event_types(database, task_id) == first_events


@pytest.mark.asyncio
async def test_reused_plan_reports_persisted_dependency_row_ids(
    tmp_path: Path,
) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, _, file_ids = create_task_with_turn(
        database.sessions,
        instruction="修改报告并转换为 PDF",
        files=[("report.docx", "docx", {})],
    )
    gateway = FakeModelGateway(
        responses={
            ModelOperation.UNDERSTAND: intent_payload(
                file_ids=(file_ids["report.docx"],),
                task_kinds=("edit", "convert"),
                outputs=[{"label": "report", "format": "pdf"}],
                conversion_targets=[
                    {"source_format": "docx", "target_format": "pdf"},
                ],
            ),
        },
    )
    runner = _runner(database, clock, gateway)
    await runner.run_once()

    second = await runner.run_once()

    assert second.plan is not None
    with database.sessions() as session:
        jobs = session.scalars(
            select(Job).where(Job.task_id == task_id).order_by(Job.plan_index.asc()),
        ).all()
    assert second.plan.jobs[1].depends_on == (jobs[0].id,)


@pytest.mark.asyncio
async def test_clarification_pauses_the_turn(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        instruction="改一下销售额",
        files=[("sales.xlsx", "xlsx", {})],
    )
    gateway = FakeModelGateway(
        responses={
            ModelOperation.UNDERSTAND: intent_payload(
                file_ids=(file_ids["sales.xlsx"],),
                task_kinds=("edit",),
                selected_role="data_source",
                clarification={
                    "required": True,
                    "question": "修改哪个工作表？",
                    "suggested_answers": [
                        {
                            "label": "第 1 个工作表",
                            "value": "第 1 个",
                            "rationale": "明细表通常在第 1 个",
                            "recommended": True,
                        },
                        {
                            "label": "第 2 个工作表",
                            "value": "第 2 个",
                            "rationale": "统计口径可能在第 2 个",
                            "recommended": False,
                        },
                    ],
                },
            ),
        },
    )

    result = await _runner(database, clock, gateway).run_once()

    assert result.turn_status is TurnStatus.AWAITING_CLARIFICATION
    assert result.task_status is TaskStatus.AWAITING_CLARIFICATION
    assert result.plan is not None
    assert result.plan.clarification is not None
    UUID(result.plan.clarification.clarification_id)
    with database.sessions() as session:
        turn = session.get(TaskTurn, turn_id)
        task = session.get(Task, task_id)
        jobs = session.scalars(select(Job).where(Job.task_id == task_id)).all()
    assert turn is not None
    assert turn.status == TurnStatus.AWAITING_CLARIFICATION.value
    assert turn.plan_json is None
    assert task is not None
    assert task.lease_owner is None
    assert jobs == []
    assert "clarification.required" in _event_types(database, task_id)


@pytest.mark.asyncio
async def test_answer_clarification_resumes_the_same_turn(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        instruction="改一下销售额",
        files=[("sales.xlsx", "xlsx", {})],
    )
    clarification_intent = intent_payload(
        file_ids=(file_ids["sales.xlsx"],),
        task_kinds=("edit",),
        selected_role="data_source",
        clarification=clarification_payload(),
    )
    resolved_intent = intent_payload(
        file_ids=(file_ids["sales.xlsx"],),
        task_kinds=("read",),
    )
    gateway = FakeModelGateway(
        responses={ModelOperation.UNDERSTAND: [clarification_intent, resolved_intent]},
    )
    runner = _runner(database, clock, gateway)

    paused = await runner.run_once()
    assert paused.plan is not None
    assert paused.plan.clarification is not None
    clarification_id = paused.plan.clarification.clarification_id

    with database.sessions() as session:
        TaskService(session, database.settings).answer_clarification(
            UUID(task_id),
            UUID(clarification_id),
            "按第 1 个工作表修改",
        )

    resumed = await runner.run_once()

    assert resumed.plan is not None
    assert resumed.plan.turn_id == turn_id
    assert [job.plan_job_id for job in resumed.plan.jobs] == ["read-1"]
    understand_calls = [
        call for call in gateway.calls if call.operation == ModelOperation.UNDERSTAND
    ]
    assert len(understand_calls) == 2
    assert "clarification_answers" in understand_calls[1].context_keys
    with database.sessions() as session:
        turns = session.scalars(
            select(TaskTurn).where(TaskTurn.task_id == task_id),
        ).all()
    assert [turn.id for turn in turns] == [turn_id]


@pytest.mark.asyncio
async def test_answer_clarification_restarts_the_hard_timeout_window(
    tmp_path: Path,
) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        instruction="改一下销售额",
        files=[("sales.xlsx", "xlsx", {})],
    )
    gateway = FakeModelGateway(
        responses={
            ModelOperation.UNDERSTAND: [
                intent_payload(
                    file_ids=(file_ids["sales.xlsx"],),
                    task_kinds=("edit",),
                    selected_role="data_source",
                    clarification=clarification_payload(),
                ),
                intent_payload(
                    file_ids=(file_ids["sales.xlsx"],),
                    task_kinds=("read",),
                ),
            ],
        },
    )
    executor = RecordingExecutor()
    runner = _runner(
        database,
        clock,
        gateway,
        executor=executor,
        budget=BudgetLimits(task_timeout_seconds=900),
    )

    paused = await runner.run_once()
    assert paused.plan is not None
    assert paused.plan.clarification is not None
    clarification_id = paused.plan.clarification.clarification_id

    # The user takes longer than the hard timeout to answer.
    with database.sessions() as session:
        turn = session.get(TaskTurn, turn_id)
        assert turn is not None
        started = clock.now() - timedelta(minutes=16)
        turn.started_at = started
        session.commit()

    with database.sessions() as session:
        TaskService(session, database.settings).answer_clarification(
            UUID(task_id),
            UUID(clarification_id),
            "按第 1 个工作表修改",
        )

    resumed = await runner.run_once()

    # Without restarting the clock the resumed turn would be interrupted and no
    # job would run (the timeout window is spent while waiting for the user).
    assert resumed.turn_status is TurnStatus.SUCCEEDED
    assert len(executor.requests) == 1


@pytest.mark.asyncio
async def test_model_failure_marks_the_turn_failed(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, _ = create_task_with_turn(database.sessions)
    gateway = FakeModelGateway(responses={})

    result = await _runner(database, clock, gateway).run_once()

    assert result.error is not None
    assert result.task_status is TaskStatus.FAILED
    with database.sessions() as session:
        turn = session.get(TaskTurn, turn_id)
        task = session.get(Task, task_id)
    assert turn is not None
    assert turn.status == TurnStatus.FAILED.value
    assert turn.error_json is not None
    assert turn.error_json["code"] == "MODEL_UNAVAILABLE"
    details = turn.error_json["details"]
    assert isinstance(details, dict)
    assert details["model_error"] == "MODEL_RESPONSE_UNAVAILABLE"
    assert task is not None
    assert task.status == TaskStatus.FAILED.value
    assert task.lease_owner is None


@pytest.mark.asyncio
async def test_executor_runs_ready_jobs_serially_and_aggregates(
    tmp_path: Path,
) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        instruction="把 notes.txt 转成 md",
        files=[("notes.txt", "txt", {})],
    )
    gateway = FakeModelGateway(
        responses={
            ModelOperation.UNDERSTAND: intent_payload(
                file_ids=(file_ids["notes.txt"],),
                task_kinds=("convert",),
                conversion_targets=[{"source_format": "txt", "target_format": "md"}],
            ),
        },
    )
    executor = RecordingExecutor(database=database)

    result = await _runner(database, clock, gateway, executor=executor).run_once()

    assert result.turn_status is TurnStatus.SUCCEEDED
    assert result.task_status is TaskStatus.SUCCEEDED
    assert len(executor.requests) == 1
    assert len(result.executed_job_ids) == 1
    with database.sessions() as session:
        jobs = session.scalars(
            select(Job).where(Job.task_id == task_id).order_by(Job.plan_index),
        ).all()
        dependencies = session.scalars(
            select(JobDependency).where(JobDependency.job_id == jobs[0].id),
        ).all()
        turn = session.get(TaskTurn, turn_id)
        task = session.get(Task, task_id)
    assert jobs[0].status == JobStatus.SUCCEEDED.value
    assert jobs[0].attempt_count == 1
    assert jobs[0].finished_at is not None
    assert dependencies == []
    assert turn is not None
    assert turn.status == TurnStatus.SUCCEEDED.value
    assert turn.finished_at is not None
    assert task is not None
    assert task.status == TaskStatus.SUCCEEDED.value
    assert task.aggregate_json["succeeded"] == 1
    types = _event_types(database, task_id)
    assert "job.status" in types
    assert types[-2:] == ["turn.finished", "task.finished"]


@pytest.mark.asyncio
async def test_worker_heartbeats_while_a_job_is_running(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    _, _, file_ids = create_task_with_turn(
        database.sessions,
        files=[("notes.txt", "txt", {})],
    )
    gateway = FakeModelGateway(
        responses={
            ModelOperation.UNDERSTAND: intent_payload(
                file_ids=(file_ids["notes.txt"],),
                task_kinds=("convert",),
                conversion_targets=[
                    {"source_format": "txt", "target_format": "md"},
                ],
            ),
        },
    )
    executor = SlowExecutor()
    lease = RecordingLease(
        database.sessions,
        clock,
        worker_id="worker-test",
    )
    runner = WorkerRunner(
        session_factory=database.sessions,
        clock=clock,
        gateway=gateway,
        lease=lease,
        executor=executor,
        idle_sleep_seconds=0.0,
        heartbeat_interval_seconds=0.01,
    )

    result = await runner.run_once()

    assert result.turn_status is TurnStatus.SUCCEEDED
    assert lease.heartbeat_count >= 2


@pytest.mark.asyncio
async def test_dependent_job_runs_after_its_predecessor(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, _, file_ids = create_task_with_turn(
        database.sessions,
        instruction="修改季度报告并转成 PDF",
        files=[("report.docx", "docx", {})],
    )
    gateway = FakeModelGateway(
        responses={
            ModelOperation.UNDERSTAND: intent_payload(
                file_ids=(file_ids["report.docx"],),
                task_kinds=("edit", "convert"),
                outputs=[{"label": "季度报告打印版", "format": "pdf"}],
                conversion_targets=[
                    {"source_format": "docx", "target_format": "pdf"},
                ],
            ),
        },
    )
    executor = RecordingExecutor(database=database)

    result = await _runner(database, clock, gateway, executor=executor).run_once()

    assert result.turn_status is TurnStatus.SUCCEEDED
    assert [request.job_type for request in executor.requests] == [
        "edit",
        "convert",
    ]
    with database.sessions() as session:
        jobs = session.scalars(
            select(Job).where(Job.task_id == task_id).order_by(Job.plan_index),
        ).all()
        edges = session.scalars(select(JobDependency)).all()
    assert [job.status for job in jobs] == [
        JobStatus.SUCCEEDED.value,
        JobStatus.SUCCEEDED.value,
    ]
    assert len(edges) == 1
    assert edges[0].job_id == jobs[1].id
    assert edges[0].depends_on_job_id == jobs[0].id


@pytest.mark.asyncio
async def test_failed_predecessor_blocks_the_dependent_job(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        instruction="修改季度报告并转成 PDF",
        files=[("report.docx", "docx", {})],
    )
    gateway = FakeModelGateway(
        responses={
            ModelOperation.UNDERSTAND: intent_payload(
                file_ids=(file_ids["report.docx"],),
                task_kinds=("edit", "convert"),
                outputs=[{"label": "季度报告打印版", "format": "pdf"}],
                conversion_targets=[
                    {"source_format": "docx", "target_format": "pdf"},
                ],
            ),
        },
    )
    executor = RecordingExecutor(
        [JobExecutionOutcome.failed("TOOL_FAILED", "构建失败")],
        database=database,
    )

    result = await _runner(database, clock, gateway, executor=executor).run_once()

    assert result.turn_status is TurnStatus.FAILED
    assert len(executor.requests) == 1
    with database.sessions() as session:
        jobs = session.scalars(
            select(Job).where(Job.task_id == task_id).order_by(Job.plan_index),
        ).all()
        turn = session.get(TaskTurn, turn_id)
    assert jobs[0].status == JobStatus.FAILED.value
    assert jobs[1].status == JobStatus.BLOCKED.value
    assert jobs[1].dependency_state == "blocked"
    assert turn is not None
    assert turn.status == TurnStatus.FAILED.value
    assert "job.blocked" in _event_types(database, task_id)


@pytest.mark.asyncio
async def test_idle_cycle_reports_no_claim(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    gateway = FakeModelGateway(responses={})

    result = await _runner(database, clock, gateway).run_once()

    assert result.idle is True
    assert result.claimed is None


@pytest.mark.asyncio
async def test_startup_recovery_interrupts_the_abandoned_task(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, _ = create_task_with_turn(database.sessions)
    crash_lease = LeaseManager(database.sessions, clock, worker_id="worker-crashed")
    assert crash_lease.claim_next() is not None

    clock.advance(120)
    runner = _runner(database, clock, FakeModelGateway(responses={}))
    result = await runner.run_once()

    assert result.recovered
    assert result.recovered[0].task_id == task_id
    with database.sessions() as session:
        task = session.get(Task, task_id)
        turn = session.get(TaskTurn, turn_id)
    assert task is not None
    assert task.status == TaskStatus.INTERRUPTED.value
    assert turn is not None
    assert turn.status == TurnStatus.INTERRUPTED.value
    types = _event_types(database, task_id)
    assert "turn.finished" in types
    assert types.count("task.finished") == 1


@pytest.mark.asyncio
async def test_lease_loss_mid_dispatch_does_not_finalize_the_task(
    tmp_path: Path,
) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        instruction="读取 notes.txt 并转换为 md",
        files=[("notes.txt", "txt", {})],
    )
    gateway = FakeModelGateway(
        responses={
            ModelOperation.UNDERSTAND: intent_payload(
                file_ids=(file_ids["notes.txt"],),
                task_kinds=("read", "convert"),
                conversion_targets=[
                    {"source_format": "txt", "target_format": "md"},
                ],
            ),
        },
    )
    executor = RecordingExecutor(database=database)
    lease = LeaseLostAfterOneJob(
        database.sessions,
        clock,
        worker_id="worker-test",
        executor=executor,
    )
    runner = WorkerRunner(
        session_factory=database.sessions,
        clock=clock,
        gateway=gateway,
        lease=lease,
        executor=executor,
        idle_sleep_seconds=0.0,
    )

    result = await runner.run_once()

    assert result.error is not None
    assert result.turn_status is not TurnStatus.SUCCEEDED
    with database.sessions() as session:
        task = session.get(Task, task_id)
        turn = session.get(TaskTurn, turn_id)
        jobs = session.scalars(
            select(Job).where(Job.task_id == task_id).order_by(Job.plan_index.asc()),
        ).all()

    assert task is not None
    assert task.status == TaskStatus.RUNNING.value
    assert turn is not None
    assert turn.status == TurnStatus.RUNNING.value
    assert [job.status for job in jobs] == [
        JobStatus.SUCCEEDED.value,
        JobStatus.PLANNED.value,
    ]


@pytest.mark.asyncio
async def test_read_task_end_to_end_publishes_answer_but_no_artifact(
    tmp_path: Path,
) -> None:
    """T21 acceptance: one M1 read run produces an answer, no artifact."""

    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        instruction="读取 notes.txt 并总结要点",
        files=[("notes.txt", "txt", {})],
    )
    body = "第一行：季度目标\n第二行：成本下降\n".encode()
    data_dir = database.settings.data_dir
    with database.sessions() as session:
        uploaded = session.get(UploadedFile, str(file_ids["notes.txt"]))
        assert uploaded is not None
        stored_name = uploaded.stored_name
        uploaded.sha256 = hashlib.sha256(body).hexdigest()
        session.commit()
    target = data_dir / stored_name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(body)

    gateway = FakeModelGateway(
        responses={
            ModelOperation.UNDERSTAND: intent_payload(
                file_ids=(file_ids["notes.txt"],),
            ),
        },
    )
    executor = ReadJobExecutor(
        session_factory=database.sessions,
        clock=clock,
        data_dir=data_dir,
    )

    result = await _runner(database, clock, gateway, executor=executor).run_once()

    assert result.turn_status is TurnStatus.SUCCEEDED
    assert result.task_status is TaskStatus.SUCCEEDED
    with database.sessions() as session:
        messages = session.scalars(
            select(Message).where(Message.task_id == task_id),
        ).all()
        validations = session.scalars(
            select(ValidationResult).where(ValidationResult.task_id == task_id),
        ).all()
        artifacts = session.scalars(
            select(Artifact).where(Artifact.task_id == task_id),
        ).all()
        attempts = session.scalars(select(JobAttempt)).all()
        job = session.scalars(select(Job).where(Job.task_id == task_id)).one()
    answers = [
        row
        for row in messages
        if row.role == "assistant" and row.metadata_json.get("kind") != REPORT_MESSAGE_KIND
    ]
    reports = [row for row in messages if row.metadata_json.get("kind") == REPORT_MESSAGE_KIND]
    assert len(answers) == 1
    assert "[notes.txt line:1-" in answers[0].content
    assert len(reports) == 1
    assert len(validations) == 1
    assert validations[0].artifact_id is None
    assert artifacts == []
    assert job.status == JobStatus.SUCCEEDED.value
    assert job.attempt_count == 1
    assert [attempt.status for attempt in attempts] == ["succeeded"]
    types = _event_types(database, task_id)
    for expected in ("tool.started", "tool.finished", "validation.finished"):
        assert expected in types
    assert types[-2:] == ["turn.finished", "task.finished"]


@pytest.mark.asyncio
async def test_empty_input_read_ends_as_warning_not_success(tmp_path: Path) -> None:
    """A warning Job must surface as a warning task, never as a clean success."""

    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, _, file_ids = create_task_with_turn(
        database.sessions,
        instruction="读取 notes.txt 并总结要点",
        files=[("notes.txt", "txt", {})],
    )
    body = b"\n\n"
    data_dir = database.settings.data_dir
    with database.sessions() as session:
        uploaded = session.get(UploadedFile, str(file_ids["notes.txt"]))
        assert uploaded is not None
        stored_name = uploaded.stored_name
        uploaded.sha256 = hashlib.sha256(body).hexdigest()
        session.commit()
    target = data_dir / stored_name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(body)

    gateway = FakeModelGateway(
        responses={
            ModelOperation.UNDERSTAND: intent_payload(
                file_ids=(file_ids["notes.txt"],),
            ),
        },
    )
    executor = ReadJobExecutor(
        session_factory=database.sessions,
        clock=clock,
        data_dir=data_dir,
    )

    result = await _runner(database, clock, gateway, executor=executor).run_once()

    assert result.turn_status is TurnStatus.WARNING
    assert result.task_status is TaskStatus.WARNING
    with database.sessions() as session:
        job = session.scalars(select(Job).where(Job.task_id == task_id)).one()
        artifacts = session.scalars(
            select(Artifact).where(Artifact.task_id == task_id),
        ).all()
    assert job.status == JobStatus.WARNING.value
    assert job.warning_codes_json == ["EMPTY_DOCUMENT"]
    assert artifacts == []


@pytest.mark.asyncio
async def test_job_over_tool_budget_is_failed_without_execution(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[("notes.txt", "txt", {})],
    )
    gateway = FakeModelGateway(
        responses={
            ModelOperation.UNDERSTAND: intent_payload(
                file_ids=(file_ids["notes.txt"],),
            ),
        },
    )
    # First cycle persists the plan; with no executor the Job stays planned.
    await _runner(database, clock, gateway).run_once()

    with database.sessions() as session:
        job = session.scalars(select(Job).where(Job.task_id == task_id)).one()
        job.tool_call_count = 30
        session.commit()
        job_id = job.id

    executor = RecordingExecutor()
    runner = _runner(
        database,
        clock,
        gateway,
        executor=executor,
        budget=BudgetLimits(
            max_model_calls=12,
            max_tool_calls=30,
            task_timeout_seconds=900,
        ),
    )
    await runner.run_once()

    assert executor.requests == []
    with database.sessions() as session:
        job = session.get(Job, job_id)
    assert job is not None
    assert job.status == JobStatus.FAILED.value
    assert job.error_json is not None
    assert job.error_json["code"] == "BUDGET_TOOL_EXHAUSTED"


@pytest.mark.asyncio
async def test_hard_timeout_interrupts_unfinished_jobs(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[("notes.txt", "txt", {})],
    )
    gateway = FakeModelGateway(
        responses={
            ModelOperation.UNDERSTAND: intent_payload(
                file_ids=(file_ids["notes.txt"],),
            ),
        },
    )
    await _runner(database, clock, gateway).run_once()

    with database.sessions() as session:
        turn = session.get(TaskTurn, turn_id)
        task = session.get(Task, task_id)
        assert turn is not None and task is not None
        started = clock.now() - timedelta(seconds=1000)
        turn.started_at = started
        task.started_at = started
        session.commit()
        job = session.scalars(select(Job).where(Job.task_id == task_id)).one()
        job_id = job.id

    executor = RecordingExecutor()
    runner = _runner(
        database,
        clock,
        gateway,
        executor=executor,
        budget=BudgetLimits(task_timeout_seconds=900),
    )
    result = await runner.run_once()

    assert executor.requests == []
    with database.sessions() as session:
        job = session.get(Job, job_id)
    assert job is not None
    assert job.status == JobStatus.INTERRUPTED.value
    assert job.dependency_state == DependencyState.BLOCKED.value
    assert job.error_json is not None
    assert job.error_json["code"] == "TASK_TIMEOUT"
    with database.sessions() as session:
        turn = session.get(TaskTurn, turn_id)
    assert turn is not None
    assert turn.error_json is not None
    assert turn.error_json["code"] == "TASK_TIMEOUT"
    assert result.turn_status is TurnStatus.INTERRUPTED
    assert result.task_status is TaskStatus.INTERRUPTED


@pytest.mark.asyncio
async def test_repairable_failure_runs_repair_rounds_until_success(
    tmp_path: Path,
) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[("notes.txt", "txt", {})],
    )
    gateway = FakeModelGateway(
        responses={
            ModelOperation.UNDERSTAND: intent_payload(
                file_ids=(file_ids["notes.txt"],),
            ),
        },
    )
    await _runner(database, clock, gateway).run_once()

    executor = RepairableFailureExecutor(failures=2)
    runner = _runner(
        database,
        clock,
        gateway,
        executor=executor,
        budget=BudgetLimits(max_repair_rounds=2),
    )
    result = await runner.run_once()

    assert len(executor.requests) == 3
    assert [request.attempt_no for request in executor.requests] == [1, 2, 3]
    assert result.turn_status is TurnStatus.SUCCEEDED
    with database.sessions() as session:
        job = session.scalars(select(Job).where(Job.task_id == task_id)).one()
        attempts = session.scalars(
            select(JobAttempt)
            .where(JobAttempt.job_id == job.id)
            .order_by(JobAttempt.attempt_no.asc()),
        ).all()
    assert job.status == JobStatus.SUCCEEDED.value
    assert job.repair_count == 2
    assert [attempt.attempt_no for attempt in attempts] == [1, 2, 3]


@pytest.mark.asyncio
async def test_repair_rounds_are_capped_and_report_the_limit(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[("notes.txt", "txt", {})],
    )
    gateway = FakeModelGateway(
        responses={
            ModelOperation.UNDERSTAND: intent_payload(
                file_ids=(file_ids["notes.txt"],),
            ),
        },
    )
    await _runner(database, clock, gateway).run_once()

    executor = RepairableFailureExecutor(failures=10)
    runner = _runner(
        database,
        clock,
        gateway,
        executor=executor,
        budget=BudgetLimits(max_repair_rounds=1),
    )
    result = await runner.run_once()

    assert len(executor.requests) == 2
    assert result.turn_status is TurnStatus.FAILED
    with database.sessions() as session:
        job = session.scalars(select(Job).where(Job.task_id == task_id)).one()
    assert job.status == JobStatus.FAILED.value
    assert job.repair_count == 1
    assert job.error_json is not None
    assert job.error_json["code"] == "REPAIR_LIMIT_EXCEEDED"
