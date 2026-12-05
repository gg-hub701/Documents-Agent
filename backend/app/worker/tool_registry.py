"""Format-aware registry shared by the Worker tool layer.

The registry is the only place that maps a tool name plus an input format to a
handler, so later tasks never re-derive that relationship inside executors.
Contracts here are top-level immutable: handlers receive a ``ToolContext`` and
return a ``ToolResult`` that the runner can project onto job outcomes without
touching absolute filesystem paths.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

from app.api.schemas.uploads import SupportedFormat
from app.documents.snapshot import DocumentSnapshot
from app.infrastructure.model_gateway import ModelGateway
from app.infrastructure.office.gate import OfficeComGate
from app.worker.executor import ExecutionStatus, JobExecutionRequest


class ToolDispatchError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class ResolvedInput:
    kind: Literal["upload", "artifact"]
    id: str
    format: SupportedFormat
    path: Path
    sha256: str
    role: str
    ordinal: int
    original_name: str


@dataclass(frozen=True, slots=True)
class ToolOutput:
    path: Path
    label: str


@dataclass(frozen=True, slots=True)
class ToolContext:
    request: JobExecutionRequest
    tool_name: str
    inputs: tuple[ResolvedInput, ...]
    data_dir: Path
    workspace_root: Path
    staged_dir: Path
    gateway: ModelGateway
    office_gate: OfficeComGate


@dataclass(frozen=True, slots=True)
class ToolResult:
    status: ExecutionStatus
    summary: str
    message: str | None = None
    snapshot: DocumentSnapshot | None = None
    output_path: Path | None = None
    output_format: SupportedFormat | None = None
    outputs: tuple[ToolOutput, ...] = ()
    warnings: tuple[str, ...] = ()
    error_code: str | None = None
    error_message: str | None = None
    evidence: dict[str, object] = field(default_factory=dict[str, object])
    validation_expected: dict[str, object] = field(
        default_factory=dict[str, object],
    )
    plan_json: dict[str, object] | None = None

    @classmethod
    def succeeded(cls, summary: str) -> ToolResult:
        return cls(status="succeeded", summary=summary)

    @classmethod
    def warning(cls, summary: str, *codes: str) -> ToolResult:
        return cls(status="warning", summary=summary, warnings=tuple(codes))

    @classmethod
    def failed(cls, code: str, message: str) -> ToolResult:
        return cls(
            status="failed",
            summary=message,
            error_code=code,
            error_message=message,
        )


class ToolHandler(Protocol):
    async def execute(self, context: ToolContext) -> ToolResult: ...


@dataclass(frozen=True, slots=True)
class _Registration:
    name: str
    formats: frozenset[SupportedFormat]
    handler: ToolHandler | None


class ToolRegistry:
    def __init__(self) -> None:
        self._entries: list[_Registration] = []

    def register(
        self,
        name: str,
        formats: Iterable[SupportedFormat],
        handler: ToolHandler,
    ) -> None:
        resolved_formats = frozenset(formats)
        for entry in self._entries:
            if entry.name == name and entry.formats & resolved_formats:
                raise ValueError("duplicate tool registration")
        self._entries.append(_Registration(name, resolved_formats, handler))

    def register_metadata(self, name: str) -> None:
        if any(
            entry.name == name and not entry.formats
            for entry in self._entries
        ):
            raise ValueError("duplicate tool registration")
        self._entries.append(_Registration(name, frozenset(), None))

    def resolve(
        self,
        name: str,
        file_format: SupportedFormat,
    ) -> ToolHandler:
        for entry in self._entries:
            if (
                entry.name == name
                and entry.handler is not None
                and file_format in entry.formats
            ):
                return entry.handler
        raise ToolDispatchError(
            "TOOL_NOT_REGISTERED",
            f"工具未注册或不支持 {file_format.value}: {name}",
        )

    def registered_names(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(entry.name for entry in self._entries))
