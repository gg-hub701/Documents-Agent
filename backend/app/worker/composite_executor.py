"""Resolve the frozen inputs a Worker job may read.

A job plan freezes which upload or published artifact feeds each job, together
with the digest observed at planning time. Resolution is the single place that
turns those frozen ids into real files: it re-checks ownership, publication
state, path containment, existence, and the digest before handing a
``ResolvedInput`` to a handler, so handlers never re-derive trust and never
learn an absolute filesystem path from the model. A frozen entry is only usable
when its digest is a lowercase 64-character hex string, so an unfrozen or
corrupted plan entry fails closed instead of passing an unchecked file through.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import time
from dataclasses import replace
from pathlib import Path
from typing import Protocol, cast

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.schemas.events import (
    ToolFinishedEventData,
    ToolStartedEventData,
)
from app.api.schemas.uploads import SupportedFormat
from app.application.events import append_event
from app.infrastructure.clock import Clock
from app.infrastructure.db.models.artifact import Artifact
from app.infrastructure.db.models.job import Job, JobAttempt, ToolInvocation
from app.infrastructure.db.models.upload import UploadedFile
from app.infrastructure.model_gateway import ModelGateway
from app.infrastructure.office.gate import OfficeComGate
from app.infrastructure.paths import (
    PathForbiddenError,
    ensure_within,
    resolve_relative_path,
)
from app.worker.artifact_publisher import ArtifactPublisher
from app.worker.edit_plan_audit import edit_plan_audit
from app.worker.executor import JobExecutionOutcome, JobExecutionRequest
from app.worker.read_executor import ReadJobExecutor
from app.worker.tool_registry import (
    ResolvedInput,
    ToolContext,
    ToolDispatchError,
    ToolHandler,
    ToolRegistry,
    ToolResult,
)


class InputResolutionError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _LegacyReadExecutor(Protocol):
    async def execute(
        self,
        request: JobExecutionRequest,
    ) -> JobExecutionOutcome: ...


class LegacyReadToolHandler:
    """Typed registry adapter for the legacy request-based read executor."""

    def __init__(self, executor: ReadJobExecutor | _LegacyReadExecutor) -> None:
        self._executor = executor

    async def execute(self, context: ToolContext) -> ToolResult:
        outcome = await self.execute_request(context.request)
        return ToolResult(
            status=outcome.status,
            summary=outcome.summary,
            warnings=outcome.warning_codes,
            error_code=outcome.error_code,
            error_message=outcome.error_message,
        )

    async def execute_request(
        self,
        request: JobExecutionRequest,
    ) -> JobExecutionOutcome:
        return await self._executor.execute(request)


# Producers store digests via ``hexdigest()``, so the frozen form is lowercase hex.
_FROZEN_DIGEST = re.compile(r"\A[0-9a-f]{64}\Z")


def _model_call_count(gateway: object) -> int:
    """Best-effort count of model requests made through ``gateway``.

    The OpenAI-compatible adapter records one ``usage`` entry per request and
    the deterministic test double records one ``calls`` entry, so either list
    length is a usable per-Job model-call counter.
    """

    for attribute in ("usage", "calls"):
        value = getattr(gateway, attribute, None)
        if isinstance(value, list):
            return len(cast(list[object], value))
    return 0


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _supported_format(raw_format: str) -> SupportedFormat:
    try:
        return SupportedFormat(raw_format)
    except ValueError as exc:
        raise InputResolutionError(
            "TOOL_INPUT_INVALID",
            "输入文件格式不受支持",
        ) from exc


def resolve_job_inputs(
    session: Session,
    data_dir: Path,
    request: JobExecutionRequest,
) -> tuple[ResolvedInput, ...]:
    resolved: list[ResolvedInput] = []
    for kind, input_id, role, frozen_hash in request.frozen_inputs:
        if not _FROZEN_DIGEST.match(frozen_hash):
            raise InputResolutionError(
                "TOOL_INPUT_INVALID",
                "输入冻结哈希无效",
            )
        if kind == "upload":
            uploaded = session.get(UploadedFile, input_id)
            if uploaded is None or uploaded.task_id != request.task_id:
                raise InputResolutionError(
                    "TOOL_INPUT_INVALID",
                    "输入文件不属于当前任务",
                )
            relative_path = uploaded.stored_name
            file_format = _supported_format(uploaded.format)
            original_name = uploaded.original_name
            expected_size = uploaded.size_bytes
        elif kind == "artifact":
            artifact = session.get(Artifact, input_id)
            if (
                artifact is None
                or artifact.task_id != request.task_id
                or artifact.state != "published"
            ):
                raise InputResolutionError(
                    "TOOL_INPUT_INVALID",
                    "输入产物不存在或未发布",
                )
            relative_path = artifact.relative_path
            file_format = _supported_format(artifact.format)
            configured_name = artifact.metadata_json.get("file_name")
            original_name = (
                str(configured_name)
                if isinstance(configured_name, str) and configured_name
                else f"{artifact.id}.{artifact.format}"
            )
            expected_size = artifact.size_bytes
        else:
            raise InputResolutionError(
                "TOOL_INPUT_INVALID",
                f"不支持的输入类型: {kind}",
            )
        normalized_role = role.strip()
        if not normalized_role:
            raise InputResolutionError(
                "TOOL_INPUT_INVALID",
                "输入文件角色不能为空",
            )
        try:
            path = resolve_relative_path(data_dir, relative_path)
            path = ensure_within(data_dir, path)
        except PathForbiddenError as exc:
            raise InputResolutionError(
                "TOOL_INPUT_INVALID",
                "输入路径不可用",
            ) from exc
        if not path.is_file():
            raise InputResolutionError(
                "TOOL_INPUT_INVALID",
                "输入文件不存在",
            )
        try:
            actual_size = path.stat().st_size
            actual_hash = _sha256(path)
        except OSError as exc:
            raise InputResolutionError(
                "TOOL_INPUT_INVALID",
                "输入文件不可读",
            ) from exc
        if actual_size != expected_size:
            raise InputResolutionError(
                "TOOL_INPUT_INVALID",
                "输入文件大小与记录不一致",
            )
        if actual_hash != frozen_hash:
            raise InputResolutionError(
                "TOOL_INPUT_INVALID",
                "输入文件哈希与冻结值不一致",
            )
        resolved.append(
            ResolvedInput(
                kind=kind,
                id=input_id,
                format=file_format,
                path=path,
                sha256=actual_hash,
                role=normalized_role,
                ordinal=len(resolved),
                original_name=original_name,
            ),
        )
    return tuple(resolved)


class CompositeJobExecutor:
    """Dispatch frozen jobs to the registered text or Office tool layer."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        clock: Clock,
        data_dir: Path,
        gateway: ModelGateway,
        office_gate: OfficeComGate,
        registry: ToolRegistry,
        publisher: ArtifactPublisher,
        legacy_read: ReadJobExecutor | _LegacyReadExecutor,
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock
        self._data_dir = data_dir
        self._gateway = gateway
        self._office_gate = office_gate
        self._registry = registry
        self._publisher = publisher
        self._legacy_read = legacy_read

    @property
    def registered_tool_names(self) -> tuple[str, ...]:
        return self._registry.registered_names()

    def handler_for(
        self,
        tool_name: str,
        file_format: SupportedFormat,
    ) -> ToolHandler:
        return self._registry.resolve(tool_name, file_format)

    async def execute(
        self,
        request: JobExecutionRequest,
    ) -> JobExecutionOutcome:
        try:
            with self._session_factory() as session:
                inputs = resolve_job_inputs(session, self._data_dir, request)
            if not inputs:
                return JobExecutionOutcome.failed(
                    "TOOL_INPUT_INVALID",
                    "Job 缺少输入文件",
                )
            file_format = inputs[0].format
            tool_name = str(request.execution_spec.get("tool", ""))
            handler = self._registry.resolve(tool_name, file_format)
            if isinstance(handler, LegacyReadToolHandler):
                return await handler.execute_request(request)
            return await self._execute_tool(
                request,
                tool_name,
                inputs,
                handler,
            )
        except (InputResolutionError, ToolDispatchError) as exc:
            return JobExecutionOutcome.failed(exc.code, exc.message)
        except ValueError as exc:
            if getattr(exc, "code", None) == "TOOL_NOT_REGISTERED":
                message = getattr(exc, "message", None)
                return JobExecutionOutcome.failed(
                    "TOOL_NOT_REGISTERED",
                    message
                    if isinstance(message, str)
                    else "工具未注册或不受支持",
                )
            return JobExecutionOutcome.failed("TOOL_FAILED", "工具执行失败")
        except Exception:
            return JobExecutionOutcome.failed("TOOL_FAILED", "工具执行失败")

    async def _execute_tool(
        self,
        request: JobExecutionRequest,
        tool_name: str,
        inputs: tuple[ResolvedInput, ...],
        handler: ToolHandler,
    ) -> JobExecutionOutcome:
        staged = (
            self._data_dir
            / "tasks"
            / request.task_id
            / "work"
            / request.turn_id
            / request.job_id
            / f"attempt-{request.attempt_no}"
            / "staged"
        )
        staged.mkdir(parents=True, exist_ok=True)
        staged_inputs = self._stage_inputs(inputs, staged)
        invocation_id = self._begin_tool(request, tool_name)
        started = time.perf_counter()
        context = ToolContext(
            request=request,
            tool_name=tool_name,
            inputs=staged_inputs,
            data_dir=self._data_dir,
            workspace_root=self._data_dir,
            staged_dir=staged,
            gateway=self._gateway,
            office_gate=self._office_gate,
        )
        result: ToolResult | None = None
        publish_started = False
        model_calls_before = _model_call_count(self._gateway)
        try:
            result = await handler.execute(context)
            if result.status == "failed":
                outcome = JobExecutionOutcome.failed(
                    result.error_code or "TOOL_FAILED",
                    result.error_message or result.summary,
                )
            elif request.job_type == "read":
                published = self._publisher.persist_read(context, result)
                outcome = (
                    JobExecutionOutcome.warning(
                        result.summary,
                        *result.warnings,
                    )
                    if result.status == "warning"
                    or published.validation_status == "warning"
                    else JobExecutionOutcome.succeeded(result.summary)
                )
            else:
                publish_started = True
                if result.outputs:
                    published_multi = self._publisher.publish_outputs(
                        context,
                        result,
                    )
                    validation_status = published_multi.validation_status
                else:
                    published_edit = self._publisher.publish_edit(
                        context,
                        result,
                    )
                    validation_status = published_edit.validation_status
                if validation_status == "failed":
                    # Validation failures are the only repair-loop entry point:
                    # the Job stays schedulable for another attempt until the
                    # repair round budget is spent.
                    outcome = JobExecutionOutcome.failed(
                        "VALIDATION_FAILED",
                        "编辑产物未通过验证",
                        repairable=True,
                    )
                elif (
                    result.status == "warning"
                    or validation_status == "warning"
                ):
                    outcome = JobExecutionOutcome.warning(
                        result.summary,
                        *result.warnings,
                    )
                else:
                    outcome = JobExecutionOutcome.succeeded(result.summary)
        except Exception:
            outcome = JobExecutionOutcome.failed(
                "ARTIFACT_PUBLISH_FAILED"
                if request.job_type != "read" and publish_started
                else "TOOL_FAILED",
                "编辑产物发布失败"
                if request.job_type != "read" and publish_started
                else "工具执行失败",
            )
        duration_ms = int((time.perf_counter() - started) * 1000)
        self._finish_tool(
            request,
            invocation_id,
            outcome,
            duration_ms,
            model_calls=max(
                0,
                _model_call_count(self._gateway) - model_calls_before,
            ),
            result_json={
                "summary": outcome.summary,
                "warning_codes": list(outcome.warning_codes),
            },
            plan_json=result.plan_json if result is not None else None,
        )
        for item in staged_inputs:
            item.path.unlink(missing_ok=True)
        return outcome

    @staticmethod
    def _stage_inputs(
        inputs: tuple[ResolvedInput, ...],
        staged_dir: Path,
    ) -> tuple[ResolvedInput, ...]:
        staged_inputs: list[ResolvedInput] = []
        for item in inputs:
            staged_path = (
                staged_dir
                / f"input-{item.ordinal}.{item.format.value}"
            )
            shutil.copyfile(item.path, staged_path)
            staged_inputs.append(
                replace(item, path=staged_path),
            )
        return tuple(staged_inputs)

    def _begin_tool(
        self,
        request: JobExecutionRequest,
        tool_name: str,
    ) -> str:
        now = self._clock.now()
        with self._session_factory() as session:
            previous_attempt = session.scalar(
                select(func.max(ToolInvocation.attempt)).where(
                    ToolInvocation.job_attempt_id == request.attempt_id,
                ),
            )
            invocation = ToolInvocation(
                task_id=request.task_id,
                turn_id=request.turn_id,
                job_id=request.job_id,
                job_attempt_id=request.attempt_id,
                tool_name=tool_name,
                tool_version=1,
                attempt=(previous_attempt or 0) + 1,
                request_json={
                    "plan_job_id": request.plan_job_id,
                    "tool": tool_name,
                },
                result_json={},
                status="running",
                duration_ms=0,
                created_at=now,
            )
            session.add(invocation)
            job = session.get(Job, request.job_id)
            attempt = session.get(JobAttempt, request.attempt_id)
            if job is not None:
                job.tool_call_count += 1
            if attempt is not None:
                attempt.tool_call_count += 1
            append_event(
                session,
                task_id=request.task_id,
                turn_id=request.turn_id,
                job_id=request.job_id,
                event_type="tool.started",
                severity="info",
                message=f"开始执行 {tool_name}",
                data=ToolStartedEventData(tool_name=tool_name),
                created_at=now,
            )
            session.commit()
            return invocation.id

    def _finish_tool(
        self,
        request: JobExecutionRequest,
        invocation_id: str,
        outcome: JobExecutionOutcome,
        duration_ms: int,
        *,
        result_json: dict[str, object],
        plan_json: dict[str, object] | None,
        model_calls: int = 0,
    ) -> None:
        now = self._clock.now()
        audit = edit_plan_audit(plan_json)
        with self._session_factory() as session:
            invocation = session.get(ToolInvocation, invocation_id)
            if invocation is not None:
                invocation.status = outcome.status
                invocation.duration_ms = duration_ms
                invocation.request_json = {
                    **invocation.request_json,
                    **audit,
                }
                invocation.result_json = {
                    **result_json,
                    **audit,
                }
            if model_calls > 0:
                # The per-Job model budget (Design 5.5) is enforced by the
                # runner, so every model request made on behalf of this job must
                # land on the job and attempt counters.
                job = session.get(Job, request.job_id)
                attempt = session.get(JobAttempt, request.attempt_id)
                if job is not None:
                    job.model_call_count += model_calls
                if attempt is not None:
                    attempt.model_call_count += model_calls
            append_event(
                session,
                task_id=request.task_id,
                turn_id=request.turn_id,
                job_id=request.job_id,
                event_type="tool.finished",
                severity={
                    "succeeded": "success",
                    "warning": "warning",
                    "failed": "error",
                }[outcome.status],
                message=outcome.summary,
                data=ToolFinishedEventData(
                    tool_name=str(request.execution_spec.get("tool", "")),
                    status=outcome.status,
                    duration_ms=duration_ms,
                ),
                created_at=now,
            )
            session.commit()
