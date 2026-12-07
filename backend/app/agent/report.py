"""Turn-level run report produced by one final model call.

The worker calls this service after every tool step has finished (success,
warning, failure or interruption alike). It collects the facts the worker
already knows -- job goals/statuses, tool summaries, published artifacts, read
answers and error messages -- and asks the model for a short Chinese report.

The report is persisted as an ``assistant`` message on the turn, so the
conversation shows it as the last item. A model outage never fails the task:
the service falls back to a deterministic template built from the same facts.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, cast

from pydantic import Field, JsonValue
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.api.schemas.common import ContractModel
from app.api.schemas.tasks import TurnStatus
from app.infrastructure.clock import Clock
from app.infrastructure.db.models.artifact import Artifact
from app.infrastructure.db.models.job import Job, ToolInvocation
from app.infrastructure.db.models.task import Message, Task, TaskTurn
from app.infrastructure.model_gateway import ModelGateway

_log = logging.getLogger("doc_agent.report")

REPORT_MESSAGE_KIND = "turn_report"
READ_JOB_TYPES = frozenset({"read"})

MAX_ANSWERS = 6
MAX_ANSWER_CHARS = 1200
MAX_TEXT_CHARS = 500
WARNING_CONTENT_TERMS = frozenset({"警告", "告警", "风险提示", "注意事项"})

_READ_ANSWER_KINDS = frozenset({"read_answer", "office_read_answer"})

# Source markers such as ``[notes.txt line:1-3]`` belong to the answer message
# the user already sees; repeating them inside the report is noise.
_CITATION = re.compile(
    r"\[[^\[\]\n]{1,200}?"
    r"(?:"
    r"line:\d+(?:-\d+)?"
    r"|paragraph:\d+"
    r"|body:\d+"
    r"|table:\d+"
    r"|slide:\d+(?::[a-z]+)?"
    r"|[^\[\]\s!]+![A-Z]+\d+(?::[A-Z]+\d+)?"
    r")\]"
)

_JOB_TYPE_LABELS = {
    "read": "读取",
    "edit": "编辑",
    "convert": "转换",
    "template_generate": "模板生成",
    "generate_from_scratch": "从零生成",
    "image_compose": "图片合成",
}

_TURN_STATUS_LABELS = {
    TurnStatus.SUCCEEDED: "已完成",
    TurnStatus.WARNING: "已完成",
    TurnStatus.PARTIAL_SUCCESS: "部分完成",
    TurnStatus.FAILED: "失败",
    TurnStatus.INTERRUPTED: "已中断",
}

_STATUS_LABELS = {
    "succeeded": "已完成",
    "warning": "已完成",
    "failed": "失败",
    "blocked": "未执行",
    "interrupted": "已中断",
    "planned": "未开始",
    "waiting_dependency": "等待前一步",
}


class TurnReport(ContractModel):
    """Structured model output for one turn report."""

    headline: str = Field(
        min_length=1,
        max_length=120,
        description="一句话结论，例如「已完成 Word 转 PDF」或「本轮执行失败」",
    )
    body: str = Field(
        min_length=1,
        description="中文纯文本报告正文，只陈述给定事实；不要使用 Markdown 标记",
    )
    failure_reason: str | None = Field(
        default=None,
        max_length=1000,
        description="失败或阻塞原因；全部成功时为 null",
    )


@dataclass(frozen=True, slots=True)
class ReportDraft:
    content: str
    source: Literal["model", "fallback"]
    failure_reason: str | None = None


@dataclass(frozen=True, slots=True)
class _JobFact:
    job_id: str
    job_type: str
    goal: str
    status: str
    target_format: str | None
    error_code: str | None
    error_message: str | None
    deliverables: tuple[str, ...]
    tool_summaries: tuple[str, ...]

    def to_payload(self) -> dict[str, JsonValue]:
        return {
            "step_type": _JOB_TYPE_LABELS.get(self.job_type, self.job_type),
            "goal": self.goal,
            "status": _reportable_status(self.status),
            "target_format": self.target_format,
            "error_code": self.error_code,
            "error_message": self.error_message,
            "deliverables": list(self.deliverables),
            "tool_summaries": list(self.tool_summaries),
        }


@dataclass(frozen=True, slots=True)
class _ReportFacts:
    task_title: str
    instruction: str
    goal: str | None
    turn_status: TurnStatus
    jobs: tuple[_JobFact, ...]
    answers: tuple[tuple[str, str], ...]
    failure_code: str | None = None
    failure_message: str | None = None

    @property
    def is_read_only(self) -> bool:
        return bool(self.jobs) and all(
            job.job_type in READ_JOB_TYPES for job in self.jobs
        )

    def to_payload(self) -> dict[str, JsonValue]:
        return {
            "task_title": self.task_title,
            "instruction": self.instruction,
            "goal": self.goal,
            "turn_status": _reportable_status(self.turn_status.value),
            "report_style": (
                "read_summary" if self.is_read_only else "change_report"
            ),
            "steps": [job.to_payload() for job in self.jobs],
            "answers": [
                {"step": goal, "text": text} for goal, text in self.answers
            ],
            "failure": (
                None
                if self.failure_message is None
                else {
                    "code": self.failure_code,
                    "message": self.failure_message,
                }
            ),
        }


class TurnReportService:
    """Collect turn facts, call the model, persist one report message."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        gateway: ModelGateway,
        clock: Clock,
    ) -> None:
        self._session_factory = session_factory
        self._gateway = gateway
        self._clock = clock

    async def write_turn_report(
        self,
        *,
        task_id: str,
        turn_id: str,
        turn_status: TurnStatus,
        failure_code: str | None = None,
        failure_message: str | None = None,
    ) -> bool:
        """Write the report for one turn; return False when it already exists."""

        facts = self._collect(
            task_id=task_id,
            turn_id=turn_id,
            turn_status=turn_status,
            failure_code=failure_code,
            failure_message=failure_message,
        )
        if facts is None:
            return False
        draft = await self._render(facts)
        return self._persist(task_id=task_id, turn_id=turn_id, draft=draft)

    # ------------------------------------------------------------- collection

    def _collect(
        self,
        *,
        task_id: str,
        turn_id: str,
        turn_status: TurnStatus,
        failure_code: str | None,
        failure_message: str | None,
    ) -> _ReportFacts | None:
        with self._session_factory() as session:
            task = session.get(Task, task_id)
            turn = session.get(TaskTurn, turn_id)
            if task is None or turn is None:
                return None
            messages = session.scalars(
                select(Message)
                .where(Message.turn_id == turn_id)
                .order_by(Message.created_at.asc()),
            ).all()
            if any(
                message.metadata_json.get("kind") == REPORT_MESSAGE_KIND
                for message in messages
            ):
                return None
            jobs = session.scalars(
                select(Job)
                .where(Job.turn_id == turn_id)
                .order_by(Job.plan_index.asc()),
            ).all()
            job_ids = [job.id for job in jobs]
            artifacts: list[Artifact] = (
                list(
                    session.scalars(
                        select(Artifact).where(
                            Artifact.job_id.in_(job_ids),
                            Artifact.state == "published",
                        ),
                    ).all(),
                )
                if job_ids
                else []
            )
            invocations: list[ToolInvocation] = (
                list(
                    session.scalars(
                        select(ToolInvocation)
                        .where(ToolInvocation.job_id.in_(job_ids))
                        .order_by(ToolInvocation.created_at.asc()),
                    ).all(),
                )
                if job_ids
                else []
            )

            artifacts_by_job: dict[str, list[str]] = {}
            for artifact in artifacts:
                if artifact.job_id is None:
                    continue
                artifacts_by_job.setdefault(artifact.job_id, []).append(
                    _artifact_label(artifact),
                )
            summaries_by_job: dict[str, list[str]] = {}
            for invocation in invocations:
                raw_summary = invocation.result_json.get("summary")
                if isinstance(raw_summary, str) and raw_summary.strip():
                    summaries_by_job.setdefault(invocation.job_id, []).append(
                        _clip(_sanitize(raw_summary), MAX_TEXT_CHARS),
                    )

            job_facts = tuple(
                _JobFact(
                    job_id=job.id,
                    job_type=job.job_type,
                    goal=job.goal,
                    status=job.status,
                    target_format=job.target_format,
                    error_code=_error_field(job, "code"),
                    error_message=_error_field(job, "message"),
                    deliverables=tuple(artifacts_by_job.get(job.id, [])),
                    tool_summaries=tuple(summaries_by_job.get(job.id, [])),
                )
                for job in jobs
            )
            goals_by_job = {job.job_id: job.goal for job in job_facts}
            answers = tuple(
                (
                    goals_by_job.get(str(message.metadata_json.get("job_id", "")), "读取结论"),
                    _clip(_sanitize(message.content), MAX_ANSWER_CHARS),
                )
                for message in messages
                if message.role == "assistant"
                and message.metadata_json.get("kind") in _READ_ANSWER_KINDS
            )[:MAX_ANSWERS]
            return _ReportFacts(
                task_title=task.title,
                instruction=turn.instruction,
                goal=_intent_goal(turn),
                turn_status=turn_status,
                jobs=job_facts,
                answers=answers,
                failure_code=failure_code,
                failure_message=(
                    failure_message
                    if failure_message is not None
                    else _first_failure(job_facts)
                ),
            )

    # -------------------------------------------------------------- rendering

    async def _render(self, facts: _ReportFacts) -> ReportDraft:
        try:
            report = await self._gateway.report(facts.to_payload(), TurnReport)
        except Exception as exc:  # noqa: BLE001 - a report must never fail a task
            _log.warning("turn report model call failed: %s", exc)
            return _fallback_draft(facts)
        if _contains_warning_content(
            report.headline,
            report.body,
            report.failure_reason,
        ):
            return _fallback_draft(facts)
        headline = _sanitize(report.headline.strip())
        body = _sanitize(report.body.strip())
        if not headline or not body:
            return _fallback_draft(facts)
        failure_reason = (
            _sanitize(report.failure_reason.strip())
            if isinstance(report.failure_reason, str)
            and report.failure_reason.strip()
            else None
        )
        return ReportDraft(
            content=f"{headline}\n\n{body}",
            source="model",
            failure_reason=failure_reason,
        )

    def _persist(
        self,
        *,
        task_id: str,
        turn_id: str,
        draft: ReportDraft,
    ) -> bool:
        now = self._clock.now()
        with self._session_factory() as session:
            existing = session.scalars(
                select(Message).where(
                    Message.turn_id == turn_id,
                    Message.role == "assistant",
                ),
            ).all()
            if any(
                message.metadata_json.get("kind") == REPORT_MESSAGE_KIND
                for message in existing
            ):
                return False
            session.add(
                Message(
                    task_id=task_id,
                    turn_id=turn_id,
                    role="assistant",
                    content=draft.content,
                    metadata_json={
                        "kind": REPORT_MESSAGE_KIND,
                        "source": draft.source,
                        "failure_reason": draft.failure_reason,
                    },
                    created_at=now,
                ),
            )
            session.commit()
            return True


def has_turn_report(session: Session, turn_id: str) -> bool:
    rows = session.scalars(
        select(Message).where(
            Message.turn_id == turn_id,
            Message.role == "assistant",
        ),
    ).all()
    return any(
        row.metadata_json.get("kind") == REPORT_MESSAGE_KIND for row in rows
    )


# --------------------------------------------------------------------- helpers


def _clip(value: str, limit: int) -> str:
    text = value.strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "…"


def _sanitize(value: str) -> str:
    """Remove duplicated source markers.

    Source markers such as ``[notes.txt line:1-3]`` already live in the answer
    message, so the report drops them instead of repeating the excerpt.
    """

    cleaned = _CITATION.sub("", value)
    return cleaned


def _reportable_status(status: str) -> str:
    return "succeeded" if status == TurnStatus.WARNING.value else status


def _contains_warning_content(*values: object) -> bool:
    return any(
        isinstance(value, str) and any(term in value for term in WARNING_CONTENT_TERMS)
        for value in values
    )


def _artifact_label(artifact: Artifact) -> str:
    configured = artifact.metadata_json.get("file_name")
    if isinstance(configured, str) and configured.strip():
        name = configured.strip()
    else:
        name = f"{artifact.id}.{artifact.format}"
    return f"{name}（{artifact.format.upper()}，{_format_bytes(artifact.size_bytes)}）"


def _format_bytes(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def _error_field(job: Job, key: str) -> str | None:
    payload = job.error_json
    if not isinstance(payload, Mapping):
        return None
    value = payload.get(key)
    return _sanitize(str(value)) if value is not None else None


def _intent_goal(turn: TaskTurn) -> str | None:
    payload = turn.constraints_json.get("intent")
    if not isinstance(payload, Mapping):
        return None
    payload_map = cast("Mapping[str, object]", payload)
    goal = payload_map.get("goal")
    return goal if isinstance(goal, str) and goal.strip() else None


def _first_failure(jobs: Sequence[_JobFact]) -> str | None:
    for job in jobs:
        if job.status in {"failed", "blocked", "interrupted"}:
            return job.error_message or f"步骤「{job.goal}」未完成"
    return None


def _fallback_draft(facts: _ReportFacts) -> ReportDraft:
    label = _TURN_STATUS_LABELS.get(facts.turn_status, "已结束")
    failed = facts.turn_status in {TurnStatus.FAILED, TurnStatus.INTERRUPTED}
    headline = "本轮执行失败" if failed else f"本轮{label}"
    lines: list[str] = [headline, "", "结果概览"]
    if facts.goal:
        lines.append(f"- 目标：{facts.goal}")
    lines.append(f"- 状态：{label}")
    if facts.failure_message:
        lines.append(f"- 原因：{facts.failure_message}")

    if facts.jobs:
        lines.append("")
        lines.append("步骤结果")
        for job in facts.jobs:
            step_type = _JOB_TYPE_LABELS.get(job.job_type, job.job_type)
            detail = (
                f"- 「{job.goal}」（{step_type}）："
                f"{_STATUS_LABELS.get(job.status, job.status)}"
            )
            if job.error_message:
                detail += f"，原因：{job.error_message}"
            lines.append(detail)

    deliverables = [name for job in facts.jobs for name in job.deliverables]
    if deliverables:
        lines.append("")
        lines.append("产出")
        lines.extend(f"- {name}" for name in deliverables)

    if facts.answers:
        lines.append("")
        lines.append("读取结论")
        lines.append(
            f"- 已在上面给出 {len(facts.answers)} 条带来源定位的回答，这里不再重复。"
        )

    return ReportDraft(
        content="\n".join(lines).strip(),
        source="fallback",
        failure_reason=facts.failure_message,
    )
