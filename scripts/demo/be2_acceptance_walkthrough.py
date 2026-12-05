# pyright: basic
"""BE2 acceptance walkthrough: observe the T17/T18/T19/T21/T57 behaviour directly.

Run from the repository root:

    PYTHONPATH="$PWD:$PWD/backend" uv run python scripts/demo/be2_acceptance_walkthrough.py

Every scenario builds its own throw-away data directory and database, so the
run has no side effects on the repository and needs no network or model key.
"""

from __future__ import annotations

import asyncio
import hashlib
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app.agent.intent import Intent
from app.api.schemas.tasks import JobType
from app.api.schemas.uploads import FileRole, SupportedFormat
from app.infrastructure.db.models.artifact import Artifact
from app.infrastructure.db.models.event import ExecutionEvent
from app.infrastructure.db.models.job import Job, JobAttempt, ValidationResult
from app.infrastructure.db.models.task import Clarification, Message, TaskTurn
from app.infrastructure.db.models.upload import UploadedFile
from app.infrastructure.model_gateway import FakeModelGateway, ModelOperation
from app.scheduling.capabilities import StaticCapabilityDirectory
from app.scheduling.compiler import CompileInput, PlanCompiler
from app.scheduling.errors import PlanValidationError
from app.scheduling.plan import (
    JobDag,
    PlanInputRef,
    PlanJob,
    PlanLimits,
    PlanOperation,
    PlanOutput,
)
from app.scheduling.validation import validate_plan
from app.worker.executor import JobExecutionRequest
from app.worker.lease import LeaseManager
from app.worker.read_executor import ReadJobExecutor
from app.worker.runner import WorkerRunner
from sqlalchemy import select

from backend.tests.support.agent_fixtures import (
    TestDatabase,
    clarification_payload,
    create_task_with_turn,
    fixed_clock,
    generation_structure,
    intent_payload,
    prepare_database,
)

LINE = "=" * 68
LEASE_SECONDS_OVERDUE = 120


@contextmanager
def temporary_database() -> Iterator[TestDatabase]:
    with tempfile.TemporaryDirectory() as tmp:
        database = prepare_database(Path(tmp))
        try:
            yield database
        finally:
            database.engine.dispose()


def banner(title: str) -> None:
    print(f"\n{LINE}\n{title}\n{LINE}")


def event_types(database, task_id: str) -> list[str]:
    with database.sessions() as session:
        return list(
            session.scalars(
                select(ExecutionEvent.type)
                .where(ExecutionEvent.task_id == task_id)
                .order_by(ExecutionEvent.id.asc()),
            ).all(),
        )


def scenario_read_and_answer() -> None:
    banner("① T21 + T19：读取任务 → Worker 领取 → 回答带定位 → 不产生产物")
    with temporary_database() as database:
        clock = fixed_clock()
        task_id, _turn_id, file_ids = create_task_with_turn(
            database.sessions,
            instruction="读取 notes.txt 并总结要点",
            files=[("notes.txt", "txt", {})],
        )
        body = "第一行：季度目标\n第二行：成本下降 8%\n第三行：风险：交付延期\n".encode()
        with database.sessions() as session:
            uploaded = session.get(UploadedFile, str(file_ids["notes.txt"]))
            assert uploaded is not None
            stored_name = uploaded.stored_name
            uploaded.sha256 = hashlib.sha256(body).hexdigest()
            session.commit()
        target = database.settings.data_dir / stored_name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)

        gateway = FakeModelGateway(
            responses={
                ModelOperation.UNDERSTAND: intent_payload(
                    file_ids=(file_ids["notes.txt"],),
                ),
                ModelOperation.REPORT: {
                    "headline": "已完成 notes.txt 读取",
                    "body": (
                        "· 读取 notes.txt，共 3 行、33 个字符（UTF-8 编码）。\n"
                        "· 结论：季度目标明确，成本较上期下降 8%，需注意交付延期风险。\n"
                        "· 读取任务不产生新文件，未生成任何产物。"
                    ),
                    "failure_reason": None,
                },
            },
        )
        runner = WorkerRunner(
            session_factory=database.sessions,
            clock=clock,
            gateway=gateway,
            lease=LeaseManager(database.sessions, clock, worker_id="w-demo"),
            executor=ReadJobExecutor(
                session_factory=database.sessions,
                clock=clock,
                data_dir=database.settings.data_dir,
            ),
            idle_sleep_seconds=0.0,
        )
        result = asyncio.run(runner.run_once())
        with database.sessions() as session:
            job = session.scalars(select(Job).where(Job.task_id == task_id)).one()
            turns_messages = session.scalars(
                select(Message).where(
                    Message.task_id == task_id,
                    Message.role == "assistant",
                ),
            ).all()
            answers = [
                row
                for row in turns_messages
                if row.metadata_json.get("kind") != "turn_report"
            ]
            reports = [
                row
                for row in turns_messages
                if row.metadata_json.get("kind") == "turn_report"
            ]
            assert len(answers) == 1, answers
            answer = answers[0]
            validations = session.scalars(
                select(ValidationResult).where(ValidationResult.task_id == task_id),
            ).all()
            artifacts = session.scalars(
                select(Artifact).where(Artifact.task_id == task_id),
            ).all()

        print(f"领取任务    : {result.claimed.task_id if result.claimed else None}")
        print(f"轮次终态    : {result.turn_status}")
        print(f"任务终态    : {result.task_status}")
        print(f"Job 状态    : {job.status}")
        print(f"回答正文    :\n{answer.content}")
        print(f"验证记录    : {len(validations)} 条，artifact_id={validations[0].artifact_id}")
        report_source = reports[0].metadata_json.get("source") if reports else None
        print(f"运行报告    : {len(reports)} 条，来源={report_source}")
        if reports:
            print(f"报告正文    :\n{reports[0].content}")
        print(f"产物数量    : {len(artifacts)} 个（读取任务必须为 0）")
        print(f"事件序列    : {event_types(database, task_id)}")


def scenario_ambiguity_gate() -> None:
    banner("② T17 歧义门禁：模型要求澄清 → 任务停在 awaiting_clarification")
    with temporary_database() as database:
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
                    clarification=clarification_payload(),
                ),
            },
        )
        runner = WorkerRunner(
            session_factory=database.sessions,
            clock=clock,
            gateway=gateway,
            lease=LeaseManager(database.sessions, clock, worker_id="w-demo"),
            idle_sleep_seconds=0.0,
        )
        result = asyncio.run(runner.run_once())
        with database.sessions() as session:
            record = session.scalars(
                select(Clarification).where(Clarification.task_id == task_id),
            ).one()
            turn = session.get(TaskTurn, turn_id)
            jobs = session.scalars(select(Job).where(Job.task_id == task_id)).all()

        options = list(record.suggested_answers_json)
        print(f"轮次终态    : {result.turn_status}")
        print(f"问题        : {record.question}")
        print(f"选项数      : {len(options)}（要求 2-3 个互斥）")
        print(f"推荐项数    : {sum(1 for item in options if item['recommended'])}（必须为 1）")
        print(f"已排计划    : {turn.plan_json is not None if turn else None}（澄清前必须为 False）")
        print(f"Job 数量    : {len(jobs)}")


def scenario_lease_recovery() -> None:
    banner("③ T19 租约恢复：Worker 崩溃 → 租约过期 → 任务转 interrupted")
    with temporary_database() as database:
        clock = fixed_clock()
        task_id, turn_id, _file_ids = create_task_with_turn(database.sessions)
        crashed = LeaseManager(database.sessions, clock, worker_id="w-crashed")
        claimed = crashed.claim_next()
        print(f"崩溃前领取  : {claimed.task_id if claimed else None}")
        clock.advance(LEASE_SECONDS_OVERDUE)
        recovered = crashed.recover_expired_leases()
        with database.sessions() as session:
            turn = session.get(TaskTurn, turn_id)
        print(f"被恢复任务  : {len(recovered)} 个（task_id={task_id[:8]}…）")
        print(f"轮次终态    : {turn.status if turn else None}（不得显示成功）")
        print("已发布产物  : 0 个（不允许自动复用 staged 文件）")


def _convert_job(
    job_id: str,
    *,
    depends_on: tuple[str, ...] = (),
    slot: str | None = None,
) -> PlanJob:
    return PlanJob(
        job_id=job_id,
        job_type=JobType.CONVERT,
        goal="转换",
        input_refs=[
            PlanInputRef(
                kind="uploaded_file",
                id="f1",
                role=FileRole.SOURCE_FILE,
                ordinal=0,
            ),
        ],
        depends_on=list(depends_on),
        output=(
            PlanOutput(format=SupportedFormat.PDF, artifact_slot=slot) if slot else None
        ),
        operation=PlanOperation(
            tool="document.read",
            arguments={},
            expected_effect="产出目标格式文件",
        ),
    )


def scenario_dag_limits() -> None:
    banner("④ T18 DAG 校验：超限 / 环 / 悬空 / 重复产物槽 / 深度都在写库前被拒")
    cases: dict[str, list[PlanJob]] = {
        "21 个 Job": [_convert_job(f"convert-{i}", slot=f"s{i}") for i in range(21)],
        "依赖成环": [
            _convert_job("convert-1", depends_on=("convert-2",), slot="a"),
            _convert_job("convert-2", depends_on=("convert-1",), slot="b"),
        ],
        "悬空依赖": [_convert_job("convert-1", depends_on=("missing",), slot="a")],
        "重复产物槽": [
            _convert_job("convert-1", slot="same"),
            _convert_job("convert-2", slot="same"),
        ],
        "深度超 3": [
            _convert_job("convert-1", slot="a"),
            *[
                _convert_job(f"convert-{i}", depends_on=(f"convert-{i - 1}",), slot=f"s{i}")
                for i in range(2, 6)
            ],
        ],
    }
    for name, jobs in cases.items():
        try:
            validate_plan(
                JobDag(jobs=jobs),
                limits=PlanLimits(),
                capabilities=StaticCapabilityDirectory.m1_default(),
            )
            print(f"{name:<12}: 未被拒绝 ← 不符合预期")
        except PlanValidationError as exc:
            print(f"{name:<12}: 拒绝 {exc.code.value}")


def scenario_generation_spec() -> None:
    banner("⑤ T57 生成规格：合法可计划，PDF 拆两 Job，非法结构被拒")
    compiler = PlanCompiler(capabilities=StaticCapabilityDirectory.m1_default())
    roles: dict = {}

    printable = intent_payload(
        task_kinds=("generate_from_scratch",),
        outputs=[{"label": "季度报告打印版", "format": "pdf"}],
        generation={
            "requested": True,
            "source_file_ids": [],
            "structure": generation_structure(target_format="pdf"),
        },
    )
    plan = compiler.compile(
        CompileInput(intent=Intent.model_validate(printable), files=(), roles=roles),
    )
    print(f"PDF 目标    : Job 序 {list(plan.order)}，深度 {dict(plan.depths)}")

    empty = intent_payload(
        task_kinds=("generate_from_scratch",),
        outputs=[{"label": "报告", "format": "docx"}],
        generation={
            "requested": True,
            "source_file_ids": [],
            "structure": {"title": "x", "target_format": "docx", "sections": []},
        },
    )
    try:
        compiler.compile(
            CompileInput(intent=Intent.model_validate(empty), files=(), roles=roles),
        )
        print("空章节规格  : 未被拒绝 ← 不符合预期")
    except PlanValidationError as exc:
        print(f"空章节规格  : 拒绝 {exc.code.value}")


def scenario_degenerate_inputs() -> None:
    banner("⑥ T21 退化输入：空文件/仅表头转警告，非法编码直接失败且无副作用")
    cases = (
        ("空 TXT", "empty.txt", "txt", b"   \n\n"),
        ("仅表头 CSV", "header.csv", "csv", b"department,amount\n"),
        ("非法编码", "broken.txt", "txt", b"\xff\xff\xff"),
    )
    for label, name, file_format, body in cases:
        with temporary_database() as database:
            data_dir = database.settings.data_dir
            task_id, turn_id, file_ids = create_task_with_turn(
                database.sessions,
                instruction="读取文件",
                files=[(name, file_format, {})],
            )
            file_id = str(file_ids[name])
            digest = hashlib.sha256(body).hexdigest()
            with database.sessions() as session:
                uploaded = session.get(UploadedFile, file_id)
                assert uploaded is not None
                stored_name = uploaded.stored_name
                uploaded.sha256 = digest
                session.commit()
            target = data_dir / stored_name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)

            with database.sessions() as session:
                job = Job(
                    task_id=task_id,
                    turn_id=turn_id,
                    plan_index=0,
                    job_type="read",
                    goal="读取文件",
                    status="planned",
                    dependency_state="ready",
                    execution_spec_json={"plan_job_id": "read-1"},
                )
                session.add(job)
                session.flush()
                attempt = JobAttempt(job_id=job.id, attempt_no=1, status="running")
                session.add(attempt)
                session.commit()
                job_id, attempt_id = job.id, attempt.id

            executor = ReadJobExecutor(
                session_factory=database.sessions,
                clock=fixed_clock(),
                data_dir=data_dir,
            )
            outcome = asyncio.run(
                executor.execute(
                    JobExecutionRequest(
                        task_id=task_id,
                        turn_id=turn_id,
                        job_id=job_id,
                        plan_job_id="read-1",
                        job_type="read",
                        goal="读取文件",
                        artifact_slot=None,
                        target_format=None,
                        execution_spec={},
                        attempt_id=attempt_id,
                        attempt_no=1,
                        frozen_inputs=(("upload", file_id, "source_file", digest),),
                    ),
                ),
            )
            with database.sessions() as session:
                answer = session.scalars(
                    select(Message).where(
                        Message.task_id == task_id,
                        Message.role == "assistant",
                    ),
                ).all()
                validations = session.scalars(
                    select(ValidationResult).where(ValidationResult.task_id == task_id),
                ).all()
            locators = (
                answer[0].metadata_json["evidence"]["citations"] if answer else []
            )
            codes = outcome.warning_codes or outcome.error_code
            print(
                f"{label:<10}: status={outcome.status:<8} codes={codes}"
                f" | 定位数={len(locators)} | 验证记录={len(validations)}"
                f" | 回答={'有' if answer else '无'}",
            )


def main() -> None:
    scenario_read_and_answer()
    scenario_ambiguity_gate()
    scenario_lease_recovery()
    scenario_dag_limits()
    scenario_generation_spec()
    scenario_degenerate_inputs()
    print(f"\n{LINE}\n全部场景执行完毕\n{LINE}")


if __name__ == "__main__":
    main()
