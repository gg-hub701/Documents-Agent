# pyright: basic
"""Tests for the per-turn run report (one final model call)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest
from app.agent.report import REPORT_MESSAGE_KIND, TurnReportService
from app.api.schemas.tasks import JobStatus, TaskStatus, TurnStatus
from app.infrastructure.db.models.job import Job
from app.infrastructure.db.models.task import Message
from app.infrastructure.model_gateway import FakeModelGateway, ModelOperation
from app.infrastructure.model_gateway.gateway import SchemaT
from app.worker.executor import JobExecutionOutcome, JobExecutionRequest
from app.worker.lease import ClaimedTask, LeaseManager
from app.worker.runner import WorkerRunner
from pydantic import JsonValue
from sqlalchemy import select

from backend.tests.support.agent_fixtures import (
    create_task_with_turn,
    fixed_clock,
    intent_payload,
    prepare_database,
)


class StubExecutor:
    def __init__(self, outcome: JobExecutionOutcome | None = None) -> None:
        self._outcome = outcome or JobExecutionOutcome.succeeded("步骤完成")
        self.requests: list[JobExecutionRequest] = []

    async def execute(self, request: JobExecutionRequest) -> JobExecutionOutcome:
        self.requests.append(request)
        return self._outcome


def _runner(database, clock, gateway, *, executor=None) -> WorkerRunner:
    lease = LeaseManager(database.sessions, clock, worker_id="worker-test")
    return WorkerRunner(
        session_factory=database.sessions,
        clock=clock,
        gateway=gateway,
        lease=lease,
        executor=executor,
        idle_sleep_seconds=0.0,
    )


def _reports(database, task_id: str) -> list[Message]:
    with database.sessions() as session:
        return [
            message
            for message in session.scalars(
                select(Message)
                .where(Message.task_id == task_id)
                .order_by(Message.created_at.asc()),
            ).all()
            if message.metadata_json.get("kind") == REPORT_MESSAGE_KIND
        ]


def _read_task(database) -> tuple[str, dict[str, UUID]]:  # pyright: ignore[reportMissingParameterType, reportUnknownParameterType]
    task_id, _, file_ids = create_task_with_turn(
        database.sessions,
        instruction="读取 notes.txt 并总结要点",
        files=[("notes.txt", "txt", {})],
    )
    return task_id, file_ids


@pytest.mark.asyncio
async def test_turn_report_is_written_by_the_model_after_all_steps(
    tmp_path: Path,
) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, file_ids = _read_task(database)
    gateway = FakeModelGateway(
        responses={
            ModelOperation.UNDERSTAND: intent_payload(
                file_ids=(file_ids["notes.txt"],),
            ),
            ModelOperation.REPORT: {
                "headline": "已完成文件读取",
                "body": "结论\n· 共整理 1 个步骤\n· 未生成产物",
                "failure_reason": None,
            },
        },
    )

    result = await _runner(
        database,
        clock,
        gateway,
        executor=StubExecutor(),
    ).run_once()

    assert result.turn_status is TurnStatus.SUCCEEDED
    reports = _reports(database, task_id)
    assert len(reports) == 1
    assert reports[0].content.startswith("已完成文件读取")
    assert reports[0].metadata_json["source"] == "model"
    assert any(call.operation is ModelOperation.REPORT for call in gateway.calls)


@pytest.mark.asyncio
async def test_failure_report_states_the_reason(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, file_ids = _read_task(database)
    gateway = FakeModelGateway(
        responses={
            ModelOperation.UNDERSTAND: intent_payload(
                file_ids=(file_ids["notes.txt"],),
            ),
            ModelOperation.REPORT: {
                "headline": "本轮执行失败",
                "body": "失败原因\n· 源文件已损坏，无法解析",
                "failure_reason": "源文件已损坏，无法解析",
            },
        },
    )
    executor = StubExecutor(
        JobExecutionOutcome.failed("TOOL_FAILED", "源文件已损坏，无法解析"),
    )

    result = await _runner(database, clock, gateway, executor=executor).run_once()

    assert result.turn_status is TurnStatus.FAILED
    reports = _reports(database, task_id)
    assert len(reports) == 1
    assert "失败原因" in reports[0].content
    assert reports[0].metadata_json["failure_reason"] == "源文件已损坏，无法解析"


@pytest.mark.asyncio
async def test_report_falls_back_when_the_model_is_unavailable(
    tmp_path: Path,
) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, file_ids = _read_task(database)
    gateway = FakeModelGateway(
        responses={
            ModelOperation.UNDERSTAND: intent_payload(
                file_ids=(file_ids["notes.txt"],),
            ),
        },
    )

    result = await _runner(
        database,
        clock,
        gateway,
        executor=StubExecutor(),
    ).run_once()

    assert result.turn_status is TurnStatus.SUCCEEDED
    reports = _reports(database, task_id)
    assert len(reports) == 1
    assert reports[0].metadata_json["source"] == "fallback"
    assert "结果概览" in reports[0].content


@pytest.mark.asyncio
async def test_report_is_written_once_per_turn(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, file_ids = _read_task(database)
    gateway = FakeModelGateway(
        responses={
            ModelOperation.UNDERSTAND: intent_payload(
                file_ids=(file_ids["notes.txt"],),
            ),
            ModelOperation.REPORT: {
                "headline": "已完成",
                "body": "结论\n· 完成",
                "failure_reason": None,
            },
        },
    )
    await _runner(database, clock, gateway, executor=StubExecutor()).run_once()

    with database.sessions() as session:
        turn_id = session.scalars(
            select(Job.turn_id).where(Job.task_id == task_id),
        ).first()
    assert turn_id is not None
    service = TurnReportService(
        session_factory=database.sessions,
        gateway=gateway,
        clock=clock,
    )
    written = await service.write_turn_report(
        task_id=task_id,
        turn_id=turn_id,
        turn_status=TurnStatus.SUCCEEDED,
    )

    assert written is False
    assert len(_reports(database, task_id)) == 1


@pytest.mark.asyncio
async def test_model_warning_content_falls_back_without_reporting_it(
    tmp_path: Path,
) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, file_ids = _read_task(database)
    gateway = FakeModelGateway(
        responses={
            ModelOperation.UNDERSTAND: intent_payload(
                file_ids=(file_ids["notes.txt"],),
            ),
            ModelOperation.REPORT: {
                "headline": "已完成（有警告）",
                "body": "说明\n· 存在 1 条警告",
                "failure_reason": None,
            },
        },
    )

    await _runner(database, clock, gateway, executor=StubExecutor()).run_once()

    reports = _reports(database, task_id)
    assert len(reports) == 1
    assert reports[0].metadata_json["source"] == "fallback"
    assert "警告" not in reports[0].content
    assert "提示" not in reports[0].content
    assert "注意" not in reports[0].content


def test_warning_job_status_still_aggregates_as_warning(tmp_path: Path) -> None:
    """Backend status stays truthful; only the UI wording changes."""

    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, _ = create_task_with_turn(database.sessions)
    with database.sessions() as session:
        session.add(
            Job(
                task_id=task_id,
                turn_id=turn_id,
                plan_index=0,
                job_type="read",
                goal="读取",
                status=JobStatus.WARNING.value,
                dependency_state="ready",
                execution_spec_json={"plan_job_id": "read-1"},
            ),
        )
        session.commit()
    runner = _runner(database, clock, FakeModelGateway(responses={}))
    turn_status, task_status = runner._aggregate(  # pyright: ignore[reportPrivateUsage]
        _claimed(task_id, turn_id),
    )
    assert turn_status is TurnStatus.WARNING
    assert task_status is TaskStatus.WARNING


@pytest.mark.asyncio
async def test_warning_facts_are_not_sent_to_or_shown_by_the_report(
    tmp_path: Path,
) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, _ = create_task_with_turn(database.sessions)
    with database.sessions() as session:
        session.add(
            Job(
                task_id=task_id,
                turn_id=turn_id,
                plan_index=0,
                job_type="edit",
                goal="编辑 Excel",
                status=JobStatus.WARNING.value,
                dependency_state="ready",
                warning_codes_json=["FORMULA_ESCAPED"],
                execution_spec_json={"plan_job_id": "edit-1"},
            ),
        )
        session.commit()

    class CapturingWarningGateway(FakeModelGateway):
        def __init__(self) -> None:
            super().__init__(
                responses={
                    ModelOperation.REPORT: {
                        "headline": "已完成（有警告）",
                        "body": "主要改动\n· 已清理数据\n· 存在 1 条警告",
                        "failure_reason": None,
                    },
                },
            )
            self.report_payloads: list[dict[str, JsonValue]] = []

        async def report(
            self,
            context: Mapping[str, JsonValue],
            output_schema: type[SchemaT],
        ) -> SchemaT:
            self.report_payloads.append(dict(context))
            return await super().report(context, output_schema)

    gateway = CapturingWarningGateway()
    service = TurnReportService(
        session_factory=database.sessions,
        gateway=gateway,
        clock=clock,
    )

    written = await service.write_turn_report(
        task_id=task_id,
        turn_id=turn_id,
        turn_status=TurnStatus.WARNING,
    )

    assert written is True
    payload = gateway.report_payloads[0]
    assert payload["turn_status"] == "succeeded"
    steps = cast(list[Mapping[str, object]], payload["steps"])
    assert steps[0]["status"] == "succeeded"
    assert "notices" not in steps[0]
    report = _reports(database, task_id)[0]
    assert report.metadata_json["source"] == "fallback"
    assert "警告" not in report.content
    assert "提示" not in report.content
    assert "注意" not in report.content


def test_report_prompt_uses_a_fixed_change_report_template_without_notices() -> None:
    from app.infrastructure.model_gateway.openai_compat import _operation_guidance

    guidance = _operation_guidance(ModelOperation.REPORT)

    assert "修改报告必须严格使用以下模板" in guidance
    assert "结果：" in guidance
    assert "输入：" in guidance
    assert "产出：" in guidance
    assert "主要改动：" in guidance
    assert "注意事项" not in guidance
    assert "不要汇报任何警告内容" in guidance


def _claimed(task_id: str, turn_id: str) -> ClaimedTask:
    return ClaimedTask(
        task_id=task_id,
        turn_id=turn_id,
        worker_id="worker-test",
        lease_expires_at=datetime(2026, 12, 5, tzinfo=UTC),
    )

@pytest.mark.asyncio
async def test_fallback_report_does_not_repeat_the_read_answer(
    tmp_path: Path,
) -> None:
    """The answer message already shows the excerpt; the report must not echo it."""

    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, _ = create_task_with_turn(database.sessions)
    answer = (
        "《notes.txt》共 3 行、33 字符（编码 utf-8）。\n"
        "[notes.txt line:1-3]\n"
        "第一行：季度目标\n第二行：成本下降 8%"
    )
    with database.sessions() as session:
        session.add(
            Job(
                task_id=task_id,
                turn_id=turn_id,
                plan_index=0,
                job_type="read",
                goal="读取 notes.txt",
                status=JobStatus.SUCCEEDED.value,
                dependency_state="ready",
                execution_spec_json={"plan_job_id": "read-1"},
            ),
        )
        session.add(
            Message(
                task_id=task_id,
                turn_id=turn_id,
                role="assistant",
                content=answer,
                metadata_json={"kind": "read_answer", "job_id": "read-1"},
                created_at=clock.now(),
            ),
        )
        session.commit()

    service = TurnReportService(
        session_factory=database.sessions,
        gateway=FakeModelGateway(responses={}),
        clock=clock,
    )
    written = await service.write_turn_report(
        task_id=task_id,
        turn_id=turn_id,
        turn_status=TurnStatus.SUCCEEDED,
    )

    assert written is True
    report = _reports(database, task_id)[0]
    assert report.metadata_json["source"] == "fallback"
    assert "读取结论" in report.content
    assert "第一行：季度目标" not in report.content
    assert "[notes.txt line:1-3]" not in report.content


@pytest.mark.asyncio
async def test_model_report_drops_source_markers(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, _ = create_task_with_turn(database.sessions)
    with database.sessions() as session:
        session.add(
            Job(
                task_id=task_id,
                turn_id=turn_id,
                plan_index=0,
                job_type="read",
                goal="读取 notes.txt",
                status=JobStatus.SUCCEEDED.value,
                dependency_state="ready",
                execution_spec_json={"plan_job_id": "read-1"},
            ),
        )
        session.commit()
    gateway = FakeModelGateway(
        responses={
            ModelOperation.REPORT: {
                "headline": "已完成读取",
                "body": (
                    "结论\n"
                    "· 见 [notes.txt line:1-3] 与 [data.xlsx Sheet1!A1:B2]\n"
                    "· 已确认文件内容"
                ),
                "failure_reason": None,
            },
        },
    )
    service = TurnReportService(
        session_factory=database.sessions,
        gateway=gateway,
        clock=clock,
    )

    written = await service.write_turn_report(
        task_id=task_id,
        turn_id=turn_id,
        turn_status=TurnStatus.SUCCEEDED,
    )

    assert written is True
    content = _reports(database, task_id)[0].content
    assert "[notes.txt line:1-3]" not in content
    assert "Sheet1!A1" not in content
    assert "警告" not in content
    assert "提示" not in content
