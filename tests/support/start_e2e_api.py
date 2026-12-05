"""Start an isolated, migrated API process for Playwright tests."""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from alembic import command
from alembic.config import Config

ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = ROOT / "backend"
DATA_ROOT = ROOT / "tests" / ".artifacts" / "e2e-data"
os.environ["DOC_AGENT_ALLOWED_ORIGINS"] = "http://127.0.0.1:15173"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def main() -> None:
    from app.settings import AppSettings

    resolved = DATA_ROOT.resolve()
    resolved.relative_to(ROOT.resolve())
    if resolved.exists():
        shutil.rmtree(resolved)
    resolved.mkdir(parents=True)

    os.environ["DOC_AGENT_DATA_DIR"] = str(resolved)
    os.environ["DOC_AGENT_API_PORT"] = os.environ.get("E2E_API_PORT", "18000")
    settings = AppSettings.from_env(cwd=ROOT)

    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "backend" / "migrations"))
    config.set_main_option(
        "sqlalchemy.url",
        f"sqlite+pysqlite:///{settings.database_path.as_posix()}",
    )
    command.upgrade(config, "head")

    from app.agent.intent import Intent
    from app.api.main import app
    from app.infrastructure.clock import SystemClock
    from app.scheduling.budget import BudgetLimits
    from app.worker.lease import LeaseManager
    from app.worker.read_executor import ReadJobExecutor
    from app.worker.runner import WorkerRunner

    class DeterministicGateway:
        async def understand(self, context: Any, schema: type[Intent]) -> Intent:
            files = context.get("files")
            declared_files = []
            for item in files if isinstance(files, list) else []:
                if not isinstance(item, dict):
                    continue
                candidates = item.get("candidate_roles")
                candidate_roles = candidates if isinstance(candidates, list) else []
                selected_role = (
                    candidate_roles[0].get("role")
                    if candidate_roles and isinstance(candidate_roles[0], dict)
                    else None
                )
                declared_files.append(
                    {
                        "file_id": item.get("file_id"),
                        "candidate_roles": candidate_roles,
                        "selected_role": selected_role,
                        "confidence": 0.9,
                        "evidence": ["deterministic E2E gateway"],
                    },
                )
            return schema.model_validate(
                {
                    "steps": [
                        {
                            "task_kind": "read",
                            "goal": context.get("instruction")
                            or "读取上传文件并给出来源定位",
                        },
                    ],
                    "goal": context.get("instruction") or "读取上传文件并给出来源定位",
                    "files": declared_files,
                    "outputs": [],
                    "conversion_targets": [],
                    "generation": {
                        "requested": False,
                        "source_file_ids": [],
                        "structure": None,
                    },
                    "required_operations": [],
                    "hard_constraints": [],
                    "assumptions": [],
                    "clarification": {
                        "required": False,
                        "question": None,
                        "suggested_answers": [],
                    },
                },
            )

        async def plan_dag(self, *_args: object, **_kwargs: object) -> Any:
            raise RuntimeError("E2E gateway does not implement plan_dag")

        async def map_template(self, *_args: object, **_kwargs: object) -> Any:
            raise RuntimeError("E2E gateway does not implement map_template")

        async def generate_spec(self, *_args: object, **_kwargs: object) -> Any:
            raise RuntimeError("E2E gateway does not implement generate_spec")

        async def vision(self, *_args: object, **_kwargs: object) -> Any:
            raise RuntimeError("E2E gateway does not implement vision")

        async def report(self, context: Any, schema: Any) -> Any:
            steps = context.get("steps")
            step_count = len(steps) if isinstance(steps, list) else 0
            status = str(context.get("turn_status") or "succeeded")
            failure = context.get("failure")
            reason = (
                str(failure.get("message"))
                if isinstance(failure, dict) and failure.get("message")
                else None
            )
            failed = status in {"failed", "interrupted"}
            return schema.model_validate(
                {
                    "headline": "本轮执行失败" if failed else "本轮已完成",
                    "body": (
                        f"· 共 {step_count} 个步骤\n"
                        "· 详细结论见上一条回答"
                    ),
                    "failure_reason": reason,
                },
            )

    base_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan_with_worker(application: Any):
        async with base_lifespan(application):
            clock = SystemClock()
            session_factory = application.state.session_factory
            runner = WorkerRunner(
                session_factory=session_factory,
                clock=clock,
                gateway=DeterministicGateway(),
                lease=LeaseManager(
                    session_factory,
                    clock,
                    worker_id="e2e-worker",
                ),
                executor=ReadJobExecutor(
                    session_factory=session_factory,
                    clock=clock,
                    data_dir=application.state.settings.data_dir,
                ),
                budget=BudgetLimits(
                    max_model_calls=settings.max_model_calls_per_job,
                    max_tool_calls=settings.max_tool_calls_per_job,
                    max_repair_rounds=settings.max_repair_rounds,
                    task_timeout_seconds=settings.task_timeout_seconds,
                ),
                idle_sleep_seconds=0.1,
            )
            worker_task = asyncio.create_task(runner.run_forever())
            try:
                yield
            finally:
                runner.stop()
                worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)

    app.router.lifespan_context = lifespan_with_worker

    port = int(os.environ.get("E2E_API_PORT", "18000"))
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
    )


if __name__ == "__main__":
    main()
