# pyright: basic
"""T71 integration matrix: DAG branching, warning propagation, blocking, events.

Verifies the worker-level behaviour that ``test_dag_scheduler`` only checks at
the materialisation layer: an unrelated branch keeps running, a warning reaches
the final job input and terminal status, blocked jobs never publish empty
artifacts, and re-running a finished turn is idempotent.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from app.api.schemas.tasks import JobStatus, TaskStatus, TurnStatus
from app.infrastructure.db.models.job import Job
from app.infrastructure.db.models.task import Task, TaskTurn
from app.worker.executor import JobExecutionOutcome

from backend.tests.integration.support.m3_harness import (
    ScriptedExecutor,
    artifacts_of,
    dag_runner,
    event_types,
    job_inputs_of,
    seed_dag_turn,
)
from backend.tests.support.agent_fixtures import prepare_database


@pytest.mark.asyncio
async def test_branch_failure_blocks_successor_and_partial_success(
    tmp_path: Path,
) -> None:
    """AC-038: failed branch blocks its child; independent branch still succeeds."""

    database = prepare_database(tmp_path)
    task_id, turn_id, row_ids = seed_dag_turn(
        database,
        [
            {"plan_job_id": "fail-root", "artifact_slot": "a"},
            {"plan_job_id": "child", "depends_on": ("fail-root",), "artifact_slot": "b"},
            {"plan_job_id": "independent", "artifact_slot": "c"},
        ],
    )
    executor = ScriptedExecutor(
        database,
        {"fail-root": JobExecutionOutcome.failed("TOOL_FAILED", "转换失败")},
    )

    result = await dag_runner(database, executor).run_once()

    assert result.turn_status is TurnStatus.PARTIAL_SUCCESS
    assert result.task_status is TaskStatus.PARTIAL_SUCCESS
    executed = {request.plan_job_id for request in executor.requests}
    assert executed == {"fail-root", "independent"}
    with database.sessions() as session:
        child = session.get(Job, row_ids["child"])
        independent = session.get(Job, row_ids["independent"])
    assert child is not None and child.status == JobStatus.BLOCKED.value
    assert independent is not None and independent.status == JobStatus.SUCCEEDED.value
    # No empty artifact for the blocked branch.
    assert set(executor.published) == {"independent"}
    types = event_types(database.sessions, task_id)
    assert "job.blocked" in types
    assert types[-2:] == ["turn.finished", "task.finished"]


@pytest.mark.asyncio
async def test_warning_predecessor_reaches_successor_input_and_terminal_status(
    tmp_path: Path,
) -> None:
    """AC-044: a warning predecessor drives the child and is never cleared."""

    database = prepare_database(tmp_path)
    task_id, _, row_ids = seed_dag_turn(
        database,
        [
            {"plan_job_id": "warn-root", "artifact_slot": "a"},
            {
                "plan_job_id": "child",
                "depends_on": ("warn-root",),
                "artifact_inputs": ("warn-root",),
                "artifact_slot": "b",
            },
        ],
    )
    executor = ScriptedExecutor(
        database,
        {
            "warn-root": JobExecutionOutcome.warning(
                "部分内容降级", "DOCX_UNSUPPORTED_OBJECT"
            ),
        },
    )

    result = await dag_runner(database, executor).run_once()

    assert result.turn_status is TurnStatus.WARNING
    with database.sessions() as session:
        root = session.get(Job, row_ids["warn-root"])
        child = session.get(Job, row_ids["child"])
    assert root is not None and root.status == JobStatus.WARNING.value
    assert child is not None and child.status == JobStatus.SUCCEEDED.value
    # The child ran despite the warning, and inherited the warning metadata.
    assert "child" in {req.plan_job_id for req in executor.requests}
    inputs = job_inputs_of(database.sessions, row_ids["child"])
    assert inputs
    inherited = [
        code
        for input_row in inputs
        for code in input_row.metadata_json.get("inherited_warning_codes", [])
    ]
    assert "DOCX_UNSUPPORTED_OBJECT" in inherited
    types = event_types(database.sessions, task_id)
    assert "turn.finished" in types
    assert any(t == "job.status" for t in types)


@pytest.mark.asyncio
async def test_missing_output_blocks_successor_without_fabricated_artifact(
    tmp_path: Path,
) -> None:
    """A success outcome without a published artifact still blocks the child."""

    database = prepare_database(tmp_path)
    task_id, _, row_ids = seed_dag_turn(
        database,
        [
            {"plan_job_id": "no-artifact", "artifact_slot": "a"},
            {
                "plan_job_id": "child",
                "depends_on": ("no-artifact",),
                "artifact_inputs": ("no-artifact",),
                "artifact_slot": "b",
            },
        ],
    )
    executor = ScriptedExecutor(
        database,
        {"no-artifact": JobExecutionOutcome.succeeded("未产出文件")},
        publish=False,
    )

    result = await dag_runner(database, executor).run_once()

    assert result.turn_status is TurnStatus.PARTIAL_SUCCESS
    with database.sessions() as session:
        child = session.get(Job, row_ids["child"])
    assert child is not None and child.status == JobStatus.BLOCKED.value
    assert all(
        artifact.job_id != row_ids["no-artifact"]
        for artifact in artifacts_of(database.sessions, task_id)
    )


@pytest.mark.asyncio
async def test_serial_branch_execution_is_deterministic(tmp_path: Path) -> None:
    """Multi-branch DAG executes in stable topological order across runs."""

    orders: list[list[str]] = []
    for seed in range(2):
        database = prepare_database(tmp_path / f"run-{seed}")
        _, _, _ = seed_dag_turn(
            database,
            [
                {"plan_job_id": "root-a", "artifact_slot": "a"},
                {"plan_job_id": "root-b", "artifact_slot": "b"},
                {
                    "plan_job_id": "join",
                    "depends_on": ("root-a", "root-b"),
                    "artifact_inputs": ("root-a", "root-b"),
                    "artifact_slot": "c",
                },
            ],
        )
        executor = ScriptedExecutor(database, {})
        result = await dag_runner(database, executor).run_once()
        assert result.turn_status is TurnStatus.SUCCEEDED
        orders.append([req.plan_job_id for req in executor.requests])

    assert orders[0] == orders[1]
    assert orders[0][-1] == "join"
    assert set(orders[0]) == {"root-a", "root-b", "join"}


@pytest.mark.asyncio
async def test_finished_turn_replay_is_idempotent(tmp_path: Path) -> None:
    """A repeated run over a terminal turn does not duplicate events/artifacts."""

    database = prepare_database(tmp_path)
    task_id, turn_id, _ = seed_dag_turn(
        database,
        [{"plan_job_id": "only", "artifact_slot": "a"}],
    )
    executor = ScriptedExecutor(database, {})

    first = await dag_runner(database, executor).run_once()
    events_after_first = event_types(database.sessions, task_id)
    artifacts_after_first = len(artifacts_of(database.sessions, task_id))

    second = await dag_runner(database, executor).run_once()

    assert first.turn_status is TurnStatus.SUCCEEDED
    assert second.idle is True
    assert event_types(database.sessions, task_id) == events_after_first
    assert len(artifacts_of(database.sessions, task_id)) == artifacts_after_first
    with database.sessions() as session:
        turn = session.get(TaskTurn, turn_id)
        task = session.get(Task, task_id)
    assert turn is not None and turn.status == TurnStatus.SUCCEEDED.value
    assert task is not None and task.lease_owner is None
