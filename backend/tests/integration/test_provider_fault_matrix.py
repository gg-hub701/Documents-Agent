# pyright: basic

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Literal

import pytest
from app.infrastructure.clock import FixedClock
from app.infrastructure.model_gateway import (
    FakeModelGateway,
    FaultInjectingModelGateway,
    ModelErrorCode,
    ModelFault,
    ModelGateway,
    ModelGatewayError,
    ModelOperation,
)
from pydantic import BaseModel, ConfigDict

from backend.tests.integration.support.worker_driver import DeterministicWorkerDriver


class Output(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["read"]


RESPONSES = {operation: {"kind": "read"} for operation in ModelOperation}

OperationCall = Callable[[ModelGateway], Awaitable[Output]]
CALLS: dict[ModelOperation, OperationCall] = {
    ModelOperation.UNDERSTAND: lambda gateway: gateway.understand({"instruction": "读取"}, Output),
    ModelOperation.PLAN_DAG: lambda gateway: gateway.plan_dag(
        {"kind": "read"}, ["table.read"], Output
    ),
    ModelOperation.MAP_TEMPLATE: lambda gateway: gateway.map_template(
        {"markers": []}, [], Output
    ),
    ModelOperation.GENERATE_SPEC: lambda gateway: gateway.generate_spec(
        {"instruction": "生成"}, Output
    ),
    ModelOperation.VISION: lambda gateway: gateway.vision([b"image"], "读取", Output),
    ModelOperation.REPORT: lambda gateway: gateway.report(
        {"instruction": "运行报告"}, Output
    ),
}


def make_gateway(
    faults: tuple[ModelFault, ...] = (),
) -> tuple[FakeModelGateway, FaultInjectingModelGateway]:
    delegate = FakeModelGateway(responses=RESPONSES)
    return delegate, FaultInjectingModelGateway(delegate, faults)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", list(ModelOperation))
async def test_every_operation_raises_injected_fault(
    operation: ModelOperation,
) -> None:
    delegate, gateway = make_gateway(
        (ModelFault(operation=operation, code=ModelErrorCode.MODEL_TIMEOUT),)
    )

    with pytest.raises(ModelGatewayError) as exc_info:
        await CALLS[operation](gateway)

    assert exc_info.value.code is ModelErrorCode.MODEL_TIMEOUT
    assert delegate.calls == []
    assert gateway.pending_faults == ()


@pytest.mark.asyncio
async def test_wildcard_and_repeated_faults_are_consumed_in_order() -> None:
    delegate, gateway = make_gateway(
        (
            ModelFault(
                operation=None,
                code=ModelErrorCode.MODEL_RATE_LIMITED,
                times=2,
            ),
        )
    )

    with pytest.raises(ModelGatewayError) as first:
        await gateway.understand({"instruction": "一"}, Output)
    with pytest.raises(ModelGatewayError) as second:
        await gateway.plan_dag({"kind": "read"}, [], Output)

    assert first.value.code is ModelErrorCode.MODEL_RATE_LIMITED
    assert second.value.code is ModelErrorCode.MODEL_RATE_LIMITED
    assert first.value.http_status == 429
    assert delegate.calls == []
    assert gateway.pending_faults == ()

    result = await gateway.generate_spec({"instruction": "生成"}, Output)
    assert result == Output(kind="read")
    assert len(delegate.calls) == 1


@pytest.mark.asyncio
async def test_fault_details_and_retryable_override_are_preserved() -> None:
    _, gateway = make_gateway(
        (
            ModelFault(
                operation=ModelOperation.VISION,
                code=ModelErrorCode.MODEL_SCHEMA_INVALID,
                message="模型输出结构错误",
                retryable=False,
                details=("response:invalid_json",),
            ),
        )
    )

    with pytest.raises(ModelGatewayError) as exc_info:
        await gateway.vision([b"image"], "读取", Output)

    assert exc_info.value.message == "模型输出结构错误"
    assert exc_info.value.retryable is False
    assert exc_info.value.details == ("response:invalid_json",)


@pytest.mark.asyncio
async def test_clear_removes_pending_faults() -> None:
    delegate, gateway = make_gateway(
        (
            ModelFault(
                operation=ModelOperation.UNDERSTAND,
                code=ModelErrorCode.MODEL_TIMEOUT,
            ),
        )
    )

    gateway.clear()

    assert gateway.pending_faults == ()
    result = await gateway.understand({"instruction": "读取"}, Output)
    assert result == Output(kind="read")
    assert len(delegate.calls) == 1


@pytest.mark.asyncio
async def test_injected_fault_is_recorded_by_worker_driver() -> None:
    delegate, gateway = make_gateway()
    gateway.inject(
        ModelFault(
            operation=ModelOperation.UNDERSTAND,
            code=ModelErrorCode.MODEL_CONTENT_REJECTED,
        )
    )
    driver = DeterministicWorkerDriver(
        gateway,
        FixedClock(now=datetime(2026, 11, 20, tzinfo=UTC)),
    )

    with pytest.raises(ModelGatewayError) as exc_info:
        await driver.understand({"instruction": "读取"}, Output)

    assert exc_info.value.code is ModelErrorCode.MODEL_CONTENT_REJECTED
    assert len(driver.calls) == 1
    assert driver.calls[0].status == "failed"
    assert driver.calls[0].error_code == "MODEL_CONTENT_REJECTED"
    assert delegate.calls == []
