# pyright: basic

from datetime import UTC, datetime, timedelta

from app.infrastructure.db.models.job import Job
from app.scheduling.budget import (
    BudgetLimits,
    budget_exhausted,
    repair_allowed,
    task_timed_out,
)


def _job(*, model_calls: int = 0, tool_calls: int = 0) -> Job:
    job = Job(
        task_id="task-1",
        turn_id="turn-1",
        plan_index=0,
        job_type="read",
        goal="读取文件",
        execution_spec_json={},
    )
    job.model_call_count = model_calls
    job.tool_call_count = tool_calls
    return job


def test_budget_allows_under_limit() -> None:
    limits = BudgetLimits(max_model_calls=12, max_tool_calls=30)
    assert budget_exhausted(_job(model_calls=11, tool_calls=29), limits) is None


def test_budget_flags_model_and_tool_exhaustion() -> None:
    limits = BudgetLimits(max_model_calls=12, max_tool_calls=30)
    assert budget_exhausted(_job(model_calls=12), limits) == "BUDGET_MODEL_EXHAUSTED"
    assert budget_exhausted(_job(tool_calls=30), limits) == "BUDGET_TOOL_EXHAUSTED"


def test_repair_allowed_boundary() -> None:
    assert repair_allowed(0, 2) is True
    assert repair_allowed(1, 2) is True
    # 第 3 次修复被拒绝: 已用满 2 轮修复。
    assert repair_allowed(2, 2) is False


def test_task_timeout_compares_elapsed_seconds() -> None:
    now = datetime(2026, 11, 28, 9, 30, tzinfo=UTC)
    started = now - timedelta(seconds=899)
    assert task_timed_out(started, now, 900) is False
    started_over = now - timedelta(seconds=901)
    assert task_timed_out(started_over, now, 900) is True
    assert task_timed_out(None, now, 900) is False
