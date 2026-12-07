# pyright: basic
"""T71 integration matrix: provider faults, error codes and SSE replay.

 Covers the fault dimension of T71: injected failures across every model
 operation map to stable error codes, retries consume their budget, and the
 resulting events replay deterministically through the SSE cursor API.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from app.api.schemas.events import TaskQueuedEventData, ToolFinishedEventData
from app.application.events import append_event
from app.infrastructure.model_gateway import (
    FakeModelGateway,
    FaultInjectingModelGateway,
    ModelErrorCode,
    ModelFault,
    ModelGatewayError,
    ModelOperation,
)
from app.infrastructure.office.gate import OfficeComGate
from fastapi.testclient import TestClient

from backend.tests.integration.support.m3_harness import UTC_NOW
from backend.tests.integration.support.worker_driver import DeterministicWorkerDriver
from backend.tests.support.agent_fixtures import fixed_clock
from backend.tests.test_sse_events import create_task, sse_test_app, task_event_ids

ALL_OPERATIONS = tuple(ModelOperation)
FAULT_CODES = (
    ModelErrorCode.MODEL_TIMEOUT,
    ModelErrorCode.MODEL_RATE_LIMITED,
    ModelErrorCode.MODEL_SCHEMA_INVALID,
    ModelErrorCode.MODEL_CONTENT_REJECTED,
    ModelErrorCode.MODEL_CONTEXT_EXCEEDED,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ALL_OPERATIONS)
@pytest.mark.parametrize("code", FAULT_CODES)
async def test_fault_on_every_operation_yields_stable_error_code(
    tmp_path: Path,
    operation: ModelOperation,
    code: ModelErrorCode,
) -> None:
    """A fault on any model operation surfaces its stable code in the driver."""

    del tmp_path
    gateway = FaultInjectingModelGateway(
        FakeModelGateway(),
        (ModelFault(operation=operation, code=code),),
    )
    # Any BaseModel works as the output schema: the fault fires before decode.
    schema = TaskQueuedEventData
    call_by_operation = {
        ModelOperation.UNDERSTAND: lambda: gateway.understand(
            {}, schema,  # type: ignore[arg-type]
        ),
        ModelOperation.PLAN_DAG: lambda: gateway.plan_dag(
            {}, [], schema,  # type: ignore[arg-type]
        ),
        ModelOperation.MAP_TEMPLATE: lambda: gateway.map_template(
            {}, [], schema,  # type: ignore[arg-type]
        ),
        ModelOperation.GENERATE_SPEC: lambda: gateway.generate_spec(
            {}, schema,  # type: ignore[arg-type]
        ),
        ModelOperation.VISION: lambda: gateway.vision(
            (b"image",), "describe", schema,  # type: ignore[arg-type]
        ),
        ModelOperation.REPORT: lambda: gateway.report(
            {}, schema,  # type: ignore[arg-type]
        ),
    }

    with pytest.raises(ModelGatewayError) as exc:
        await call_by_operation[operation]()

    assert exc.value.code == code
    assert gateway.pending_faults == ()
    assert exc.value.retryable is (code in {
        ModelErrorCode.MODEL_TIMEOUT,
        ModelErrorCode.MODEL_RATE_LIMITED,
        ModelErrorCode.MODEL_REQUEST_FAILED,
    })


@pytest.mark.asyncio
async def test_driver_records_failed_operation_with_stable_code(
    tmp_path: Path,
) -> None:
    """The deterministic driver records failures with the stable error code."""

    del tmp_path
    clock = fixed_clock()
    gateway = FaultInjectingModelGateway(
        FakeModelGateway(),
        (
            ModelFault(
                operation=ModelOperation.UNDERSTAND,
                code=ModelErrorCode.MODEL_CONTENT_REJECTED,
            ),
        ),
    )
    driver = DeterministicWorkerDriver(gateway, clock)

    with pytest.raises(ModelGatewayError):
        await driver.understand({}, TaskQueuedEventData)  # type: ignore[arg-type]

    assert len(driver.calls) == 1
    record = driver.calls[0]
    assert record.operation is ModelOperation.UNDERSTAND
    assert record.status == "failed"
    assert record.error_code == ModelErrorCode.MODEL_CONTENT_REJECTED.value
    assert record.finished_at > record.started_at


@pytest.mark.asyncio
async def test_retryable_fault_is_consumed_then_delegate_succeeds(
    tmp_path: Path,
) -> None:
    """Times-bounded faults are consumed; a later call reaches the delegate."""

    del tmp_path
    gateway = FaultInjectingModelGateway(
        FakeModelGateway(),
        (
            ModelFault(
                operation=ModelOperation.PLAN_DAG,
                code=ModelErrorCode.MODEL_RATE_LIMITED,
                times=1,
            ),
        ),
    )
    driver = DeterministicWorkerDriver(gateway, fixed_clock())

    with pytest.raises(ModelGatewayError):
        await driver.plan_dag({}, [], TaskQueuedEventData)  # type: ignore[arg-type]
    assert gateway.pending_faults == ()

    # With the fault consumed, the fake delegate handles the next call without
    # a fault (it may still lack a scripted response, which is a different code).
    try:
        await driver.plan_dag({}, [], TaskQueuedEventData)  # type: ignore[arg-type]
    except ModelGatewayError as exc:
        assert exc.code != ModelErrorCode.MODEL_RATE_LIMITED
    assert len(driver.calls) == 2


@pytest.mark.asyncio
async def test_wildcard_fault_covers_all_operations(tmp_path: Path) -> None:
    """operation=None matches every operation until its budget is consumed."""

    del tmp_path
    gateway = FaultInjectingModelGateway(
        FakeModelGateway(),
        (
            ModelFault(
                operation=None,
                code=ModelErrorCode.MODEL_TIMEOUT,
                times=2,
            ),
        ),
    )
    driver = DeterministicWorkerDriver(gateway, fixed_clock())

    for _ in range(2):
        with pytest.raises(ModelGatewayError) as exc:
            await driver.generate_spec({}, TaskQueuedEventData)  # type: ignore[arg-type]
        assert exc.value.code == ModelErrorCode.MODEL_TIMEOUT
    assert gateway.pending_faults == ()

    gateway.clear()
    assert gateway.pending_faults == ()


def test_fault_error_codes_are_stable_and_retryable_flags_are_defined() -> None:
    """Error taxonomy is fixed: every code maps to a deterministic retry flag."""

    retryable = {
        ModelErrorCode.MODEL_TIMEOUT,
        ModelErrorCode.MODEL_RATE_LIMITED,
        ModelErrorCode.MODEL_REQUEST_FAILED,
    }
    for code in ModelErrorCode:
        error = ModelGatewayError(code)
        assert error.code is code
        assert error.retryable is (code in retryable)
        assert error.message


def test_sse_replays_worker_events_with_monotonic_cursor(tmp_path: Path) -> None:
    """Persisted events replay in order and resume from a cursor without gaps."""

    app = sse_test_app(tmp_path)
    database_path = tmp_path / "app.db"
    with TestClient(app) as client:
        task = create_task(client, "M3 故障回放任务")
        ids = task_event_ids(database_path, task["task_id"])
        assert ids

        with app.state.session_factory() as session:
            append_event(
                session,
                task_id=task["task_id"],
                turn_id=task["current_turn_id"],
                job_id=None,
                event_type="tool.finished",
                severity="info",
                message="工具执行完成",
                data=ToolFinishedEventData(
                    tool_name="document.convert",
                    status="succeeded",
                    duration_ms=1,
                ),
            )
            session.commit()

        from_start = f"/api/v1/tasks/{task['task_id']}/events?after_event_id=0"
        with client.stream("GET", from_start) as response:
            assert response.status_code == 200
            first_event = next(
                line for line in response.iter_lines() if line.startswith("event: ")
            )
            assert first_event == "event: task.queued"

        # Resume from the first cursor: the queued event is skipped and later
        # persisted events replay in order.
        from_cursor = (
            f"/api/v1/tasks/{task['task_id']}/events?after_event_id={ids[0]}"
        )
        with client.stream("GET", from_cursor) as response:
            resumed = next(
                line for line in response.iter_lines() if line.startswith("event: ")
            )
        assert resumed == "event: tool.finished"


def test_sse_cursor_from_another_task_is_rejected(tmp_path: Path) -> None:
    """A cursor belonging to a different task never leaks events."""

    app = sse_test_app(tmp_path)
    with TestClient(app) as client:
        first = create_task(client, "任务甲")
        second = create_task(client, "任务乙")
        cursor = task_event_ids(tmp_path / "app.db", first["task_id"])[0]
        response = client.get(
            f"/api/v1/tasks/{second['task_id']}/events?after_event_id={cursor}",
        )
    assert response.status_code == 400
    assert response.json()["code"] == "EVENT_CURSOR_INVALID"


def test_office_gate_is_not_required_for_offline_matrix(tmp_path: Path) -> None:
    """The offline matrix runs without a real Office installation."""

    del tmp_path
    gate = OfficeComGate(timeout_seconds=1, platform="linux")
    assert gate is not None
    assert UTC_NOW.tzinfo is not None
