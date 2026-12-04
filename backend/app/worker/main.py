from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys
from types import FrameType

from app.infrastructure.office.gate import cleanup_office_automation_processes
from app.settings import AppSettings
from app.worker.runner import WorkerRunner
from app.worker.runtime import build_worker_runner

LAUNCHER_MANAGED_ENV = "DOC_AGENT_LAUNCHER_MANAGED"


def _stop_signals() -> tuple[int, ...]:
    signals: list[int] = [signal.SIGINT, signal.SIGTERM]
    sigbreak = getattr(signal, "SIGBREAK", None)
    if sigbreak is not None:
        signals.append(sigbreak)
    return tuple(dict.fromkeys(signals))


async def run(
    runner: WorkerRunner,
    *,
    cleanup_office: bool = True,
) -> None:
    loop = asyncio.get_running_loop()

    def request_stop(_signal_number: int, _frame: FrameType | None) -> None:
        runner.stop()

    for signal_name in _stop_signals():
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(signal_name, runner.stop)
    if sys.platform == "win32":
        sigbreak = getattr(signal, "SIGBREAK", None)
        if sigbreak is not None:
            signal.signal(sigbreak, request_stop)
    try:
        await runner.run_forever()
    finally:
        if cleanup_office:
            cleanup_office_automation_processes()


def main() -> None:
    engine, runner = build_worker_runner(AppSettings.from_env())
    launcher_managed = os.environ.get(LAUNCHER_MANAGED_ENV) == "1"
    try:
        try:
            asyncio.run(
                run(
                    runner,
                    cleanup_office=not launcher_managed,
                ),
            )
        except KeyboardInterrupt:
            runner.stop()
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
