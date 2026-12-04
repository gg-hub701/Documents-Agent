from __future__ import annotations

import asyncio
import contextlib
import signal

from app.infrastructure.office.gate import cleanup_office_automation_processes
from app.settings import AppSettings
from app.worker.runner import WorkerRunner
from app.worker.runtime import build_worker_runner


async def run(runner: WorkerRunner) -> None:
    loop = asyncio.get_running_loop()
    for signal_name in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(signal_name, runner.stop)
    try:
        await runner.run_forever()
    finally:
        cleanup_office_automation_processes()


def main() -> None:
    engine, runner = build_worker_runner(AppSettings.from_env())
    try:
        try:
            asyncio.run(run(runner))
        except KeyboardInterrupt:
            runner.stop()
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
