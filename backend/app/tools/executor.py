"""Dispatch a ready Job to the tool it names (``Design.md`` 5.5 / 7.5).

The Worker only knows ids and an execution spec. This executor is the single
place that turns those ids into files: it resolves frozen inputs, calls the
registered tool under a per-job workspace, records the ToolInvocation, and —
for tools that deliver something — publishes exactly one artifact. Reads stay
delegated to the read executor so citation building has one home.
"""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from sqlalchemy.orm import Session, sessionmaker

from app.api.errors import AppError, ErrorCode
from app.api.schemas.uploads import SupportedFormat
from app.conversion.engine import ConversionRequest, convert_document
from app.generation.engine import GenerationBuildRequest, build_generation
from app.infrastructure.clock import Clock
from app.infrastructure.db.models.artifact import Artifact
from app.infrastructure.db.models.job import ToolInvocation
from app.infrastructure.db.models.upload import UploadedFile
from app.infrastructure.paths import PathForbiddenError, resolve_relative_path
from app.scheduling.capabilities import (
    COMPOSE_TOOL,
    CONVERT_TOOL,
    GENERATE_TOOL,
    READ_TOOL,
)
from app.scheduling.errors import PlanValidationError
from app.scheduling.generation import parse_generation_spec
from app.tools.publishing import (
    PublishedArtifact,
    PublishError,
    WorkspacePaths,
    publish_artifact,
)
from app.tools.registry import ToolNotRegisteredError, ToolRegistry, ToolSpec, default_tool_registry
from app.worker.executor import JobExecutionOutcome, JobExecutionRequest
from app.worker.read_executor import ReadJobExecutor

_SCALAR_ARGUMENT_KEYS = frozenset(
    {
        "image_ordinals",
        "jpeg_background",
        "page_size",
        "orientation",
        "margins",
        "sheet_name",
        "include_header",
    },
)


@dataclass(frozen=True, slots=True)
class ResolvedInput:
    """One frozen job input, already checked against its recorded hash."""

    input_id: str
    role: str
    path: Path
    format: str
    sha256: str


class ToolInputError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class ToolJobExecutor:
    """The Worker's real executor: registry lookup, then one tool call."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        clock: Clock,
        data_dir: Path,
        registry: ToolRegistry | None = None,
        read_executor: ReadJobExecutor | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock
        self._data_dir = data_dir
        self._registry = registry or default_tool_registry()
        self._read_executor = read_executor or ReadJobExecutor(
            session_factory=session_factory,
            clock=clock,
            data_dir=data_dir,
        )

    @property
    def registry(self) -> ToolRegistry:
        return self._registry

    async def execute(self, request: JobExecutionRequest) -> JobExecutionOutcome:
        tool_name = str(request.execution_spec.get("tool") or "")
        try:
            spec = self._registry.get(tool_name)
        except ToolNotRegisteredError as exc:
            return JobExecutionOutcome.failed(
                ErrorCode.TOOL_FAILED.value,
                str(exc),
            )
        if spec.job_type != request.job_type:
            return JobExecutionOutcome.failed(
                ErrorCode.TOOL_FAILED.value,
                f"工具 {spec.name} 不服务于 {request.job_type} 类型",
            )

        if spec.name == READ_TOOL:
            # The read executor records its own tool invocation; delegating
            # before bookkeeping keeps the (job_attempt_id, attempt) unique
            # constraint intact.
            return await self._read_executor.execute(request)

        started = self._clock.now()
        invocation_id = self._begin_invocation(request, spec)
        try:
            outcome = await self._dispatch(request, spec)
        except ToolInputError as exc:
            outcome = JobExecutionOutcome.failed(exc.code, str(exc))
        except PublishError as exc:
            outcome = JobExecutionOutcome.failed(exc.code, str(exc))
        except AppError as exc:
            outcome = JobExecutionOutcome.failed(exc.code.value, str(exc))
        except PlanValidationError as exc:
            outcome = JobExecutionOutcome.failed(exc.code.value, str(exc))
        except Exception as exc:  # noqa: BLE001 - a tool must not kill the loop
            outcome = JobExecutionOutcome.failed(ErrorCode.TOOL_FAILED.value, str(exc))
        self._finish_invocation(invocation_id, outcome, started)
        return outcome

    async def _dispatch(
        self,
        request: JobExecutionRequest,
        spec: ToolSpec,
    ) -> JobExecutionOutcome:
        if spec.name == READ_TOOL:
            return await self._read_executor.execute(request)
        if spec.name == CONVERT_TOOL:
            return self._convert(request, spec)
        if spec.name == GENERATE_TOOL:
            return self._generate(request, spec)
        if spec.name == COMPOSE_TOOL:
            return self._compose(request, spec)
        return JobExecutionOutcome.failed(
            ErrorCode.TOOL_FAILED.value,
            f"工具 {spec.name} 还没有执行器：本版本只接入读取、转换、生成与图片合成",
        )

    # ------------------------------------------------------------------ tools

    def _convert(self, request: JobExecutionRequest, spec: ToolSpec) -> JobExecutionOutcome:
        arguments = _arguments(request)
        target = _target_format(request, arguments)
        inputs = self._resolve_inputs(request)
        if not inputs:
            raise ToolInputError(
                ErrorCode.JOB_INPUT_UNAVAILABLE.value,
                "转换任务没有可用输入",
            )
        source = inputs[0]
        if not spec.supports(source.format, target):
            raise ToolInputError(
                ErrorCode.UNSUPPORTED_CONVERSION.value,
                f"不支持 {source.format} → {target}",
            )
        workspace = self._workspace(request)
        staged = self._stage_inputs(inputs, workspace)
        result = convert_document(
            ConversionRequest(
                source_path=staged[0],
                output_path=workspace.output_dir / f"converted.{target}",
                workspace_root=self._data_dir,
                source_paths=tuple(staged[1:]),
                arguments=_conversion_arguments(arguments),
                source_format=SupportedFormat(source.format),
                target_format=SupportedFormat(target),
            ),
        )
        published = self._publish(
            data_dir=self._data_dir,
            task_id=request.task_id,
            turn_id=request.turn_id,
            job_id=request.job_id,
            source_path=result.output_path,
            target_format=target,
            label=_label(request, arguments, fallback=f"转换结果.{target}"),
            published_at=self._clock.now(),
            metadata={
                "tool": spec.name,
                "tool_version": spec.version,
                "source_hash": result.source_hash,
                "output_hash": result.output_hash,
                "fidelity": result.fidelity,
            },
        )
        return _outcome_for(
            published.label,
            published.target_format,
            result.warnings,
            artifact_id=published.artifact_id,
        )

    def _generate(self, request: JobExecutionRequest, spec: ToolSpec) -> JobExecutionOutcome:
        arguments = _arguments(request)
        raw_spec = arguments.get("generation_spec")
        if not isinstance(raw_spec, dict):
            raise ToolInputError(
                ErrorCode.GENERATION_SPEC_INVALID.value,
                "生成任务缺少结构化生成规格",
            )
        generation_spec = parse_generation_spec(cast(dict[str, Any], raw_spec))
        target = generation_spec.target_format.value
        workspace = self._workspace(request)
        result = build_generation(
            GenerationBuildRequest(
                spec=generation_spec,
                output_path=workspace.output_dir / f"generated.{target}",
                workspace_root=self._data_dir,
            ),
        )
        published = self._publish(
            data_dir=self._data_dir,
            task_id=request.task_id,
            turn_id=request.turn_id,
            job_id=request.job_id,
            source_path=result.output_path,
            target_format=result.target_format,
            label=_label(request, arguments, fallback=generation_spec.title),
            published_at=self._clock.now(),
            metadata={
                "tool": spec.name,
                "tool_version": spec.version,
                "output_hash": result.output_hash,
                "section_count": result.section_count,
                "table_count": result.table_count,
                "slide_count": result.slide_count,
            },
        )
        return _outcome_for(
            published.label,
            published.target_format,
            result.warning_codes,
            artifact_id=published.artifact_id,
        )

    def _compose(self, request: JobExecutionRequest, spec: ToolSpec) -> JobExecutionOutcome:
        arguments = _arguments(request)
        target = _target_format(request, arguments)
        inputs = self._resolve_inputs(request)
        if not inputs:
            raise ToolInputError(
                ErrorCode.JOB_INPUT_UNAVAILABLE.value,
                "图片合成任务没有可用输入",
            )
        if not spec.supports(inputs[0].format, target):
            raise ToolInputError(
                ErrorCode.UNSUPPORTED_CONVERSION.value,
                f"不支持 {inputs[0].format} → {target}",
            )
        workspace = self._workspace(request)
        staged = self._stage_inputs(inputs, workspace)
        result = convert_document(
            ConversionRequest(
                source_path=staged[0],
                output_path=workspace.output_dir / f"composed.{target}",
                workspace_root=self._data_dir,
                source_paths=tuple(staged[1:]),
                arguments={
                    "image_ordinals": list(range(len(inputs))),
                    **_conversion_arguments(arguments),
                },
                source_format=SupportedFormat(inputs[0].format),
                target_format=SupportedFormat(target),
            ),
        )
        published = self._publish(
            data_dir=self._data_dir,
            task_id=request.task_id,
            turn_id=request.turn_id,
            job_id=request.job_id,
            source_path=result.output_path,
            target_format=target,
            label=_label(request, arguments, fallback=f"图片合集.{target}"),
            published_at=self._clock.now(),
            metadata={
                "tool": spec.name,
                "tool_version": spec.version,
                "source_hash": result.source_hash,
                "output_hash": result.output_hash,
            },
        )
        return _outcome_for(
            published.label,
            published.target_format,
            result.warnings,
            artifact_id=published.artifact_id,
        )

    # ------------------------------------------------------------------ inputs

    def _resolve_inputs(self, request: JobExecutionRequest) -> tuple[ResolvedInput, ...]:
        resolved: list[ResolvedInput] = []
        with self._session() as session:
            for kind, input_id, role, frozen in request.frozen_inputs:
                path, fmt, recorded = _locate_input(
                    session,
                    data_dir=self._data_dir,
                    kind=kind,
                    input_id=input_id,
                )
                if path is None:
                    raise ToolInputError(
                        ErrorCode.JOB_INPUT_UNAVAILABLE.value,
                        f"输入不可用：{role or input_id}",
                    )
                expected = frozen or recorded
                if expected and _file_sha256(path) != expected:
                    raise ToolInputError(
                        ErrorCode.JOB_INPUT_UNAVAILABLE.value,
                        f"输入文件哈希与冻结值不一致：{role or input_id}",
                    )
                resolved.append(
                    ResolvedInput(
                        input_id=input_id,
                        role=role,
                        path=path,
                        format=fmt,
                        sha256=expected or recorded,
                    ),
                )
        return tuple(resolved)

    def _stage_inputs(
        self,
        inputs: tuple[ResolvedInput, ...],
        workspace: WorkspacePaths,
    ) -> tuple[Path, ...]:
        """Copy inputs into the job workspace under their real extension.

        Uploads are stored under an id name without a suffix, and the conversion
        engine decides formats from the path; staging keeps the source bytes
        untouched while giving every tool a correctly named file.
        """

        staged: list[Path] = []
        for index, item in enumerate(inputs):
            target = workspace.work_dir / f"input-{index}.{item.format.lower()}"
            if not target.exists():
                try:
                    shutil.copyfile(item.path, target)
                except OSError as exc:
                    raise ToolInputError(
                        ErrorCode.JOB_INPUT_UNAVAILABLE.value,
                        f"输入文件不可读：{item.role or item.input_id}",
                    ) from exc
            staged.append(target)
        return tuple(staged)

    def _workspace(self, request: JobExecutionRequest) -> WorkspacePaths:
        return WorkspacePaths.for_job(
            self._data_dir,
            task_id=request.task_id,
            job_id=request.job_id,
        )

    # ------------------------------------------------------------- bookkeeping

    def _publish(self, **kwargs: Any) -> PublishedArtifact:
        """Publish inside a short-lived session so no write lock leaks."""

        with self._session() as session:
            return publish_artifact(session, **kwargs)

    def _session(self) -> Session:
        return self._session_factory()

    def _begin_invocation(self, request: JobExecutionRequest, spec: ToolSpec) -> str:
        with self._session() as session:
            invocation = ToolInvocation(
                task_id=request.task_id,
                turn_id=request.turn_id,
                job_id=request.job_id,
                job_attempt_id=request.attempt_id,
                tool_name=spec.name,
                tool_version=spec.version,
                attempt=request.attempt_no,
                request_json={
                    "plan_job_id": request.plan_job_id,
                    "job_type": request.job_type,
                    "target_format": request.target_format,
                    "goal_sha256": hashlib.sha256(request.goal.encode("utf-8")).hexdigest(),
                    "input_count": len(request.frozen_inputs),
                },
                result_json={},
                status="running",
                duration_ms=0,
            )
            session.add(invocation)
            session.commit()
            return invocation.id

    def _finish_invocation(
        self,
        invocation_id: str,
        outcome: JobExecutionOutcome,
        started: datetime,
    ) -> None:
        elapsed_ms = max(0, int((self._clock.now() - started).total_seconds() * 1000))
        with self._session() as session:
            invocation = session.get(ToolInvocation, invocation_id)
            if invocation is None:
                return
            invocation.status = outcome.status
            invocation.duration_ms = elapsed_ms
            invocation.result_json = {
                "summary": outcome.summary,
                "warning_codes": list(outcome.warning_codes),
                "error_code": outcome.error_code,
                **{key: value for key, value in outcome.metadata.items()},
            }
            session.commit()


# ----------------------------------------------------------------- helpers


def _arguments(request: JobExecutionRequest) -> dict[str, object]:
    raw = request.execution_spec.get("arguments")
    if not isinstance(raw, Mapping):
        return {}
    mapping = cast(Mapping[object, object], raw)
    return {str(key): value for key, value in mapping.items()}


def _target_format(request: JobExecutionRequest, arguments: Mapping[str, object]) -> str:
    for candidate in (request.target_format, arguments.get("target_format")):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip().lower()
    raise ToolInputError(
        ErrorCode.UNSUPPORTED_CONVERSION.value,
        "任务没有声明目标格式",
    )


def _conversion_arguments(arguments: Mapping[str, object]) -> dict[str, object]:
    return {
        key: value
        for key, value in arguments.items()
        if key in _SCALAR_ARGUMENT_KEYS and isinstance(value, (str, int, float, bool, list, tuple))
    }


def _label(
    request: JobExecutionRequest,
    arguments: Mapping[str, object],
    *,
    fallback: str,
) -> str:
    for candidate in (arguments.get("output_label"), request.artifact_slot):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return fallback


def _locate_input(
    session: Session,
    *,
    data_dir: Path,
    kind: str,
    input_id: str,
) -> tuple[Path | None, str, str]:
    if kind == "upload":
        upload = session.get(UploadedFile, input_id)
        if upload is None:
            return None, "", ""
        return _safe_path(data_dir, upload.stored_name), upload.format, upload.sha256
    artifact = session.get(Artifact, input_id)
    if artifact is None:
        return None, "", ""
    return _safe_path(data_dir, artifact.relative_path), artifact.format, artifact.sha256


def _safe_path(data_dir: Path, relative: str) -> Path | None:
    try:
        return resolve_relative_path(data_dir, relative)
    except PathForbiddenError:
        return None


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _outcome_for(
    label: str,
    target_format: str,
    warnings: tuple[str, ...],
    *,
    artifact_id: str,
) -> JobExecutionOutcome:
    summary = f"已发布 {label}（{target_format.upper()}）"
    if warnings:
        return JobExecutionOutcome(
            status="warning",
            summary=summary,
            warning_codes=warnings,
            metadata={"artifact_id": artifact_id},
        )
    return JobExecutionOutcome(
        status="succeeded",
        summary=summary,
        metadata={"artifact_id": artifact_id},
    )
