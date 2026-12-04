# pyright: basic

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from app.infrastructure.model_gateway import (
    ModelGatewayError,
    OpenAICompatGateway,
)
from app.infrastructure.model_gateway.errors import ModelErrorCode
from app.settings import AppSettings
from app.worker.runtime import UnavailableModelGateway, build_model_gateway
from pydantic import BaseModel


class EmptyOutput(BaseModel):
    pass


def test_build_model_gateway_uses_real_adapter_when_configured() -> None:
    gateway = build_model_gateway(
        {
            "MODEL_BASE_URL": "https://api.example.com/v1",
            "MODEL_API_KEY": "test-secret",
            "MODEL_TEXT_NAME": "text-model",
        },
    )

    assert isinstance(gateway, OpenAICompatGateway)


@pytest.mark.asyncio
async def test_missing_model_configuration_returns_visible_unavailable_error() -> None:
    gateway = build_model_gateway({})

    assert isinstance(gateway, UnavailableModelGateway)
    with pytest.raises(ModelGatewayError) as exc_info:
        await gateway.understand({}, EmptyOutput)
    assert exc_info.value.code is ModelErrorCode.MODEL_RESPONSE_UNAVAILABLE


@pytest.mark.asyncio
async def test_unavailable_gateway_rejects_every_model_operation() -> None:
    gateway = UnavailableModelGateway()

    with pytest.raises(ModelGatewayError) as exc_info:
        await gateway.plan_dag({}, ("read",), EmptyOutput)
    assert exc_info.value.code is ModelErrorCode.MODEL_RESPONSE_UNAVAILABLE

    with pytest.raises(ModelGatewayError) as exc_info:
        await gateway.map_template({}, ({},), EmptyOutput)
    assert exc_info.value.code is ModelErrorCode.MODEL_RESPONSE_UNAVAILABLE

    with pytest.raises(ModelGatewayError) as exc_info:
        await gateway.generate_spec({}, EmptyOutput)
    assert exc_info.value.code is ModelErrorCode.MODEL_RESPONSE_UNAVAILABLE

    with pytest.raises(ModelGatewayError) as exc_info:
        await gateway.vision((b"image",), "describe", EmptyOutput)
    assert exc_info.value.code is ModelErrorCode.MODEL_RESPONSE_UNAVAILABLE


def test_build_worker_runner_uses_configured_database(
    tmp_path: Path,
) -> None:
    from app.worker.runtime import build_worker_runner

    settings = AppSettings.from_env(env={}, cwd=tmp_path)
    engine, runner = build_worker_runner(settings)
    try:
        database = engine.url.database
        assert database is not None
        assert Path(database).resolve() == settings.database_path
        assert runner.lease.lease_seconds == 60
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_worker_run_cleans_office_after_interrupt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.worker import main as worker_main

    events: list[str] = []

    class Loop:
        def add_signal_handler(self, _signal: object, _handler: object) -> None:
            raise NotImplementedError

    class Runner:
        async def run_forever(self) -> None:
            events.append("run")
            raise KeyboardInterrupt

        def stop(self) -> None:
            events.append("stop")

    monkeypatch.setattr(worker_main.asyncio, "get_running_loop", Loop)
    monkeypatch.setattr(
        worker_main,
        "cleanup_office_automation_processes",
        lambda: events.append("office-cleanup"),
    )

    with pytest.raises(KeyboardInterrupt):
        await worker_main.run(Runner())  # type: ignore[arg-type]

    assert events == ["run", "office-cleanup"]


def test_worker_main_stops_runner_after_keyboard_interrupt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.worker import main as worker_main

    events: list[str] = []

    class Engine:
        def dispose(self) -> None:
            events.append("engine-dispose")

    class Runner:
        def stop(self) -> None:
            events.append("runner-stop")

    runner = Runner()

    def interrupt(coroutine: Any) -> None:
        coroutine.close()
        raise KeyboardInterrupt

    monkeypatch.setattr(
        worker_main,
        "build_worker_runner",
        lambda _settings: (Engine(), runner),
    )
    monkeypatch.setattr(worker_main.asyncio, "run", interrupt)

    worker_main.main()

    assert events == ["runner-stop", "engine-dispose"]
