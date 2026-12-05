"""Registered document tools (``Design.md`` 7.5: Tool Registry).

A tool is registered by the backend, never chosen by the model directly. Every
spec is path-free: it declares the Job type it serves, the formats it reads and
writes, and whether it publishes a deliverable artifact. The compiler looks the
tool up by name when it builds a plan, and the executor looks it up again when a
job becomes ready, so an unknown or mismatched tool fails fast instead of
reaching a half-wired code path.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from app.api.schemas.tasks import JobType
from app.scheduling.capabilities import (
    COMPOSE_TOOL,
    CONVERT_TOOL,
    EDIT_TOOL,
    GENERATE_TOOL,
    READ_TOOL,
    TEMPLATE_TOOL,
)

DOCUMENT_FORMATS: tuple[str, ...] = (
    "pdf",
    "docx",
    "xlsx",
    "pptx",
    "md",
    "txt",
    "csv",
)
IMAGE_FORMATS: tuple[str, ...] = ("png", "jpeg", "webp")
READABLE_FORMATS: tuple[str, ...] = ("txt", "md", "csv")

_FORMAT_ALIASES: dict[str, str] = {"jpg": "jpeg"}


def _canonical_format(value: str | None) -> str | None:
    if value is None:
        return None
    return _FORMAT_ALIASES.get(value, value)


_EMPTY_SCHEMA: Mapping[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {},
}


class ToolNotRegisteredError(LookupError):
    """The plan named a tool the backend does not expose."""

    def __init__(self, name: str) -> None:
        super().__init__(f"未注册的工具：{name or '<empty>'}")
        self.name = name


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """Path-free description of one executable tool."""

    name: str
    version: int
    job_type: str
    description: str
    deliverable: bool
    input_formats: tuple[str, ...] = ()
    output_formats: tuple[str, ...] = ()
    request_schema: Mapping[str, object] = field(default_factory=lambda: _EMPTY_SCHEMA)

    def supports(self, source_format: str, target_format: str | None = None) -> bool:
        source = _canonical_format(source_format) or source_format
        target = _canonical_format(target_format)
        if source not in self.input_formats:
            return False
        if target is None:
            return True
        return target in self.output_formats


def _document_tools() -> tuple[ToolSpec, ...]:
    return (
        ToolSpec(
            name=READ_TOOL,
            version=1,
            job_type=JobType.READ.value,
            description="读取 TXT/MD/CSV，返回带定位符的要点，不产生产物。",
            deliverable=False,
            input_formats=READABLE_FORMATS,
        ),
        ToolSpec(
            name=EDIT_TOOL,
            version=1,
            job_type=JobType.EDIT.value,
            description="按结构化编辑计划修改原稿并另存新副本。",
            deliverable=True,
            input_formats=DOCUMENT_FORMATS,
            output_formats=DOCUMENT_FORMATS,
        ),
        ToolSpec(
            name=CONVERT_TOOL,
            version=1,
            job_type=JobType.CONVERT.value,
            description="在已注册的转换矩阵内把一个文件转换成另一种格式。",
            deliverable=True,
            input_formats=(*DOCUMENT_FORMATS, *IMAGE_FORMATS),
            output_formats=DOCUMENT_FORMATS,
        ),
        ToolSpec(
            name=GENERATE_TOOL,
            version=1,
            job_type=JobType.GENERATE_FROM_SCRATCH.value,
            description="按结构化生成规格从零构建 DOCX/XLSX/PPTX/MD。",
            deliverable=True,
            output_formats=("docx", "xlsx", "pptx", "md"),
        ),
        ToolSpec(
            name=TEMPLATE_TOOL,
            version=1,
            job_type=JobType.TEMPLATE_GENERATE.value,
            description="套用上传模板与字段映射批量生成副本。",
            deliverable=True,
            input_formats=DOCUMENT_FORMATS,
            output_formats=DOCUMENT_FORMATS,
        ),
        ToolSpec(
            name=COMPOSE_TOOL,
            version=1,
            job_type=JobType.IMAGE_COMPOSE.value,
            description="按顺序把多张图片合成 PDF/DOCX/PPTX。",
            deliverable=True,
            input_formats=IMAGE_FORMATS,
            output_formats=("pdf", "docx", "pptx"),
        ),
    )


class ToolRegistry:
    """Name-indexed tool catalog with a Job-type index for the compiler."""

    def __init__(self, specs: Iterable[ToolSpec] = ()) -> None:
        self._by_name: dict[str, ToolSpec] = {}
        self._by_job_type: dict[str, ToolSpec] = {}
        for spec in specs:
            self.register(spec)

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._by_name:
            raise ValueError(f"工具重复注册：{spec.name}")
        if spec.job_type in self._by_job_type:
            raise ValueError(f"Job 类型重复注册：{spec.job_type}")
        self._by_name[spec.name] = spec
        self._by_job_type[spec.job_type] = spec

    def get(self, name: str) -> ToolSpec:
        spec = self._by_name.get(name)
        if spec is None:
            raise ToolNotRegisteredError(name)
        return spec

    def by_job_type(self, job_type: str) -> ToolSpec:
        spec = self._by_job_type.get(job_type)
        if spec is None:
            raise ToolNotRegisteredError(job_type)
        return spec

    def specs(self) -> tuple[ToolSpec, ...]:
        return tuple(self._by_name[name] for name in sorted(self._by_name))

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._by_name))

    def __contains__(self, name: object) -> bool:
        return name in self._by_name

    def __len__(self) -> int:
        return len(self._by_name)


def default_tool_registry() -> ToolRegistry:
    """The backend-owned catalog the compiler and executor share."""

    return ToolRegistry(_document_tools())
