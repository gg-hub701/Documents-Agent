"""Per-Job 调用预算、修复轮次与任务硬超时策略 (``Design.md`` 5.5, 5.8).

These guards are pure and read only persisted counters/timestamps, so the
scheduler can enforce them deterministically before opening another attempt.

Limits:

* 每个 Job 模型调用上限 ``max_model_calls``、工具调用上限 ``max_tool_calls``;
  模型/工具重试同样计入对应计数。
* 每个 Job 最多 ``max_repair_rounds`` 轮修复; 第 ``max_repair_rounds + 1`` 次
  修复被拒绝。
* 整个任务在 ``task_timeout_seconds`` 内必须完成; 超过硬超时后不再新增任何
  工具或模型调用。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.infrastructure.db.models.job import Job
from app.infrastructure.db.time import as_utc


@dataclass(frozen=True, slots=True)
class BudgetLimits:
    max_model_calls: int = 12
    max_tool_calls: int = 30
    max_repair_rounds: int = 2
    task_timeout_seconds: int = 900


def budget_exhausted(job: Job, limits: BudgetLimits) -> str | None:
    """Return a stable budget error code when the Job counters are over limit."""

    if job.model_call_count >= limits.max_model_calls:
        return "BUDGET_MODEL_EXHAUSTED"
    if job.tool_call_count >= limits.max_tool_calls:
        return "BUDGET_TOOL_EXHAUSTED"
    return None


def repair_allowed(repair_count: int, max_rounds: int) -> bool:
    """Whether another repair round may be opened for this Job."""

    return repair_count < max_rounds


def task_timed_out(started_at: datetime | None, now: datetime, timeout_seconds: int) -> bool:
    if started_at is None or timeout_seconds <= 0:
        return False
    started = as_utc(started_at)
    if started is None:
        return False
    return (now - started).total_seconds() > timeout_seconds
