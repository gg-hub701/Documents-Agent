# pyright: basic

from __future__ import annotations

import signal
import sys
from pathlib import Path
from typing import Any

import pytest
from app.api.schemas.uploads import SupportedFormat
from app.infrastructure.model_gateway import (
    ModelGatewayError,
    OpenAICompatGateway,
)
from app.infrastructure.model_gateway.errors import ModelErrorCode
from app.settings import AppSettings
from app.worker.composite_executor import (
    CompositeJobExecutor,
    LegacyReadToolHandler,
)
from app.worker.csv_edit import CsvEditHandler
from app.worker.csv_read import CsvReadHandler
from app.worker.document_convert import DocumentConversionHandler
from app.worker.office_read import OfficeReadHandler
from app.worker.runtime import (
    UnavailableModelGateway,
    build_model_gateway,
    build_worker_runner,
)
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


def test_build_worker_runner_uses_composite_executor(tmp_path: Path) -> None:
    settings = AppSettings.from_env(env={}, cwd=tmp_path)
    engine, runner = build_worker_runner(settings)
    try:
        assert isinstance(runner.executor, CompositeJobExecutor)
    finally:
        engine.dispose()


def test_build_worker_runner_wires_budget_settings(tmp_path: Path) -> None:
    settings = AppSettings.from_env(
        env={
            "DOC_AGENT_DATA_DIR": str(tmp_path),
            "DOC_AGENT_MAX_MODEL_CALLS_PER_JOB": "3",
            "DOC_AGENT_MAX_TOOL_CALLS_PER_JOB": "7",
            "DOC_AGENT_MAX_REPAIR_ROUNDS": "1",
            "DOC_AGENT_TASK_TIMEOUT_SECONDS": "120",
        },
        cwd=tmp_path,
    )
    engine, runner = build_worker_runner(settings)
    try:
        # The production worker must not fall back to the hard-coded defaults.
        assert runner.budget.max_model_calls == 3
        assert runner.budget.max_tool_calls == 7
        assert runner.budget.max_repair_rounds == 1
        assert runner.budget.task_timeout_seconds == 120
    finally:
        engine.dispose()


def test_composite_registry_contains_office_tools(tmp_path: Path) -> None:
    settings = AppSettings.from_env(env={}, cwd=tmp_path)
    engine, runner = build_worker_runner(settings)
    try:
        executor = runner.executor
        assert isinstance(executor, CompositeJobExecutor)
        assert {
            "document.read",
            "document.edit",
            "word.read",
            "word.edit",
            "word.format",
            "excel.read",
            "excel.transform",
            "ppt.read",
            "ppt.edit",
            "ppt.layout",
            "csv.read",
            "csv.transform",
            "pdf.read",
        }.issubset(set(executor.registered_tool_names))
    finally:
        engine.dispose()


def test_composite_registry_maps_csv_pdf_and_legacy_formats(
    tmp_path: Path,
) -> None:
    settings = AppSettings.from_env(env={}, cwd=tmp_path)
    engine, runner = build_worker_runner(settings)
    try:
        executor = runner.executor
        assert isinstance(executor, CompositeJobExecutor)
        assert isinstance(
            executor.handler_for("document.read", SupportedFormat.TXT),
            LegacyReadToolHandler,
        )
        assert isinstance(
            executor.handler_for("csv.read", SupportedFormat.CSV),
            CsvReadHandler,
        )
        assert isinstance(
            executor.handler_for("csv.transform", SupportedFormat.CSV),
            CsvEditHandler,
        )
        assert isinstance(
            executor.handler_for("pdf.read", SupportedFormat.PDF),
            OfficeReadHandler,
        )
        assert isinstance(
            executor.handler_for("document.edit", SupportedFormat.CSV),
            CsvEditHandler,
        )
        assert isinstance(
            executor.handler_for("document.convert", SupportedFormat.DOCX),
            DocumentConversionHandler,
        )
        assert isinstance(
            executor.handler_for("document.convert", SupportedFormat.PPTX),
            DocumentConversionHandler,
        )
        assert isinstance(
            executor.handler_for("document.convert", SupportedFormat.CSV),
            DocumentConversionHandler,
        )
        assert isinstance(
            executor.handler_for("document.convert", SupportedFormat.XLSX),
            DocumentConversionHandler,
        )
        assert isinstance(
            executor.handler_for("document.convert", SupportedFormat.PNG),
            DocumentConversionHandler,
        )
        assert isinstance(
            executor.handler_for("document.convert", SupportedFormat.JPEG),
            DocumentConversionHandler,
        )
        assert isinstance(
            executor.handler_for("document.convert", SupportedFormat.WEBP),
            DocumentConversionHandler,
        )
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


@pytest.mark.asyncio
async def test_worker_run_can_defer_office_cleanup(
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
        await worker_main.run(  # type: ignore[call-arg]
            Runner(),  # type: ignore[arg-type]
            cleanup_office=False,
        )

    assert events == ["run"]


@pytest.mark.asyncio
async def test_worker_registers_windows_sigbreak_to_stop_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.worker import main as worker_main

    events: list[str] = []
    registered: dict[int, Any] = {}
    attempted: list[int] = []

    class Loop:
        def add_signal_handler(self, signal_name: int, _handler: object) -> None:
            attempted.append(signal_name)
            raise NotImplementedError

    class Runner:
        async def run_forever(self) -> None:
            events.append("run")

        def stop(self) -> None:
            events.append("stop")

    def register(signal_name: int, handler: Any) -> object:
        registered[signal_name] = handler
        return signal.SIG_DFL

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(worker_main.signal, "SIGBREAK", 21, raising=False)
    monkeypatch.setattr(worker_main.signal, "signal", register)
    monkeypatch.setattr(worker_main.asyncio, "get_running_loop", Loop)
    monkeypatch.setattr(
        worker_main,
        "cleanup_office_automation_processes",
        lambda: None,
    )

    await worker_main.run(Runner())  # type: ignore[arg-type]

    assert 21 in attempted
    assert 21 in registered
    registered[21](21, None)
    assert events == ["run", "stop"]


@pytest.mark.parametrize(
    ("managed_value", "expected_cleanup"),
    [(None, True), ("1", False)],
)
def test_worker_main_selects_office_cleanup_ownership_from_launcher_flag(
    monkeypatch: pytest.MonkeyPatch,
    managed_value: str | None,
    expected_cleanup: bool,
) -> None:
    from app.worker import main as worker_main

    captured: list[bool] = []
    events: list[str] = []

    if managed_value is None:
        monkeypatch.delenv("DOC_AGENT_LAUNCHER_MANAGED", raising=False)
    else:
        monkeypatch.setenv("DOC_AGENT_LAUNCHER_MANAGED", managed_value)

    class Engine:
        def dispose(self) -> None:
            events.append("engine-dispose")

    class Runner:
        def stop(self) -> None:
            events.append("runner-stop")

    async def fake_run(
        _runner: object,
        *,
        cleanup_office: bool = True,
    ) -> None:
        captured.append(cleanup_office)

    monkeypatch.setattr(worker_main, "AppSettings", type("Settings", (), {
        "from_env": staticmethod(lambda: object()),
    }))
    monkeypatch.setattr(
        worker_main,
        "build_worker_runner",
        lambda _settings: (Engine(), Runner()),
    )
    monkeypatch.setattr(worker_main, "run", fake_run)

    worker_main.main()

    assert captured == [expected_cleanup]
    assert events == ["engine-dispose"]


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
