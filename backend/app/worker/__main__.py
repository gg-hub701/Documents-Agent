"""Worker process entry point: ``python -m app.worker``.

Wires the pieces the API deliberately does not own — the lease manager that
claims queued tasks, the model gateway used while planning, and the tool
executor that performs document work — then runs the serial loop until it is
stopped. ``--once`` runs a single cycle for cron jobs and smoke tests.

The worker refuses to start without model configuration instead of burning
claim cycles: planning needs the gateway, and a missing key is a deployment
mistake, not a runtime condition.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Engine

from app.infrastructure.clock import Clock, SystemClock
from app.infrastructure.db.engine import create_engine_for_path
from app.infrastructure.db.migrations import check_database_migrations
from app.infrastructure.db.session import create_session_factory
from app.infrastructure.model_gateway import (
    ModelConfigurationError,
    ModelGateway,
    OpenAICompatConfig,
    OpenAICompatGateway,
)
from app.infrastructure.observability import configure_logging
from app.scheduling.capabilities import (
    BE4CapabilityDirectory,
    CapabilityDirectory,
)
from app.settings import AppSettings
from app.tools import ToolJobExecutor, ToolRegistry, default_tool_registry
from app.worker.executor import JobExecutor
from app.worker.lease import LeaseManager
from app.worker.runner import WorkerRunner

_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class WorkerRuntime:
    """Everything ``main`` builds, kept separate so tests can drive the loop."""

    runner: WorkerRunner
    engine: Engine
    settings: AppSettings
    executor: JobExecutor
    capabilities: CapabilityDirectory


def build_runtime(
    *,
    settings: AppSettings | None = None,
    clock: Clock | None = None,
    worker_id: str | None = None,
    gateway: ModelGateway | None = None,
    executor: JobExecutor | None = None,
    registry: ToolRegistry | None = None,
    capabilities: CapabilityDirectory | None = None,
) -> WorkerRuntime:
    """Assemble a runnable worker without touching process globals."""

    resolved_settings = settings or AppSettings.from_env()
    resolved_clock = clock or SystemClock()
    resolved_capabilities: CapabilityDirectory = capabilities or BE4CapabilityDirectory.default()
    engine = create_engine_for_path(resolved_settings.database_path)
    check_database_migrations(engine)
    sessions = create_session_factory(engine)
    resolved_registry = registry or default_tool_registry()

    resolved_executor = executor or ToolJobExecutor(
        session_factory=sessions,
        clock=resolved_clock,
        data_dir=resolved_settings.data_dir,
        registry=resolved_registry,
    )
    resolved_gateway = gateway or _gateway_from_env(resolved_clock)
    lease = LeaseManager(
        sessions,
        resolved_clock,
        worker_id=worker_id or f"worker-{os.getpid()}",
    )
    runner = WorkerRunner(
        session_factory=sessions,
        clock=resolved_clock,
        gateway=resolved_gateway,
        lease=lease,
        executor=resolved_executor,
        capabilities=resolved_capabilities,
        idle_sleep_seconds=float(os.environ.get("WORKER_IDLE_SLEEP_SECONDS", "1.0")),
    )
    return WorkerRuntime(
        runner=runner,
        engine=engine,
        settings=resolved_settings,
        executor=resolved_executor,
        capabilities=resolved_capabilities,
    )


def _gateway_from_env(clock: Clock) -> ModelGateway:
    try:
        config = OpenAICompatConfig.from_env()
    except ModelConfigurationError as exc:
        raise SystemExit(
            "worker 需要模型配置才能规划任务：请设置 MODEL_BASE_URL、"
            f"MODEL_API_KEY、MODEL_TEXT_NAME（{exc}）",
        ) from exc
    return OpenAICompatGateway(config, clock=clock)


async def run_once(runtime: WorkerRuntime) -> int:
    await runtime.runner.run_once()
    runtime.engine.dispose()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DocAgent worker loop")
    parser.add_argument(
        "--once",
        action="store_true",
        help="run a single cycle instead of looping (cron and smoke tests)",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="override DOC_AGENT_DATA_DIR for this process",
    )
    args = parser.parse_args(argv)

    if args.data_dir is not None:
        os.environ["DOC_AGENT_DATA_DIR"] = str(args.data_dir)
    configure_logging(os.environ.get("LOG_LEVEL", "INFO"))

    runtime = build_runtime()
    _log.info("worker started", extra={"data_dir": str(runtime.settings.data_dir)})

    if args.once:
        return asyncio.run(run_once(runtime))

    try:
        asyncio.run(runtime.runner.run_forever())
    except KeyboardInterrupt:
        runtime.runner.stop()
    finally:
        runtime.engine.dispose()
    return 0


if __name__ == "__main__":  # pragma: no cover - process entry
    sys.exit(main())
