"""Worker handler for registered document and image conversions."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from app.api.schemas.uploads import SupportedFormat
from app.conversion.engine import ConversionRequest, convert_document
from app.conversion.text_table import export_xlsx_sheets_to_csv
from app.infrastructure.observability import log_event
from app.worker.tool_registry import ToolContext, ToolOutput, ToolResult

_CONVERSION_FAILURE = "文件转换失败"
_MAX_ERROR_DETAIL = 1000
_IMAGE_FORMATS = frozenset(
    {
        SupportedFormat.PNG,
        SupportedFormat.JPEG,
        SupportedFormat.WEBP,
    },
)
_ALLOWED_PAIRS = frozenset(
    {
        (SupportedFormat.DOCX, SupportedFormat.PDF),
        (SupportedFormat.PPTX, SupportedFormat.PDF),
        (SupportedFormat.CSV, SupportedFormat.XLSX),
        (SupportedFormat.XLSX, SupportedFormat.CSV),
    },
) | frozenset(
    (source, target)
    for source in _IMAGE_FORMATS
    for target in _IMAGE_FORMATS
    if source is not target
)


class DocumentConversionHandler:
    async def execute(self, context: ToolContext) -> ToolResult:
        if len(context.inputs) != 1:
            return ToolResult.failed(
                "TOOL_INPUT_INVALID",
                "转换 Job 必须恰好包含一个输入文件",
            )
        source = context.inputs[0]
        try:
            target_format = SupportedFormat(context.request.target_format or "")
        except ValueError:
            return ToolResult.failed(
                "TOOL_NOT_REGISTERED",
                "转换目标格式不受支持",
            )
        if (source.format, target_format) not in _ALLOWED_PAIRS:
            return ToolResult.failed(
                "TOOL_NOT_REGISTERED",
                "不支持的转换组合",
            )

        if (
            source.format is SupportedFormat.XLSX
            and target_format is SupportedFormat.CSV
        ):
            return await _convert_xlsx_to_csv(context)

        output = context.staged_dir / f"result.{target_format.value}"
        request = ConversionRequest(
            source_path=source.path,
            output_path=output,
            workspace_root=context.workspace_root,
            source_format=source.format,
            target_format=target_format,
        )
        try:
            result = await asyncio.to_thread(
                convert_document,
                request,
                office_gate=context.office_gate,
            )
        except Exception as exc:
            detail = _failure_detail(exc)
            log_event(
                "document.conversion_failed",
                level=logging.ERROR,
                exc_info=True,
                source_format=source.format.value,
                target_format=target_format.value,
                error=detail,
            )
            return ToolResult(
                status="failed",
                summary=_CONVERSION_FAILURE,
                error_code="TOOL_FAILED",
                error_message=f"{_CONVERSION_FAILURE}: {detail}",
                evidence={
                    "error_type": type(exc).__name__,
                    "error_detail": detail,
                },
            )

        output_path = _staged_output(result.output_path, context.staged_dir)
        if output_path is None or not output_path.is_file():
            return ToolResult.failed("TOOL_FAILED", _CONVERSION_FAILURE)
        warnings = tuple(result.warnings)
        return ToolResult(
            status="warning" if warnings else "succeeded",
            summary=(
                f"已将 {_display_name(source.original_name)} "
                f"转换为 {target_format.value.upper()}"
            ),
            output_path=output_path,
            output_format=target_format,
            warnings=warnings,
            evidence={
                "source_sha256": result.source_hash,
                "output_sha256": result.output_hash,
                "fidelity": result.fidelity,
                "manifest": result.manifest,
            },
        )


async def _convert_xlsx_to_csv(context: ToolContext) -> ToolResult:
    source = context.inputs[0]
    try:
        exports = await asyncio.to_thread(
            export_xlsx_sheets_to_csv,
            source.path,
            context.staged_dir,
        )
    except Exception:
        return ToolResult.failed("TOOL_FAILED", _CONVERSION_FAILURE)
    if not exports:
        return ToolResult.failed("TOOL_FAILED", _CONVERSION_FAILURE)
    warnings = tuple(
        dict.fromkeys(
            warning
            for export in exports
            for warning in export.warnings
        ),
    )
    return ToolResult(
        status="warning" if warnings else "succeeded",
        summary=(
            f"已将 {_display_name(source.original_name)} 的 "
            f"{len(exports)} 个工作表导出为 CSV"
        ),
        output_format=SupportedFormat.CSV,
        outputs=tuple(
            ToolOutput(path=export.path, label=export.label)
            for export in exports
        ),
        warnings=warnings,
        evidence={
            "source_sha256": source.sha256,
            "sheet_count": len(exports),
            "sheet_names": [Path(export.label).stem for export in exports],
        },
    )


def _staged_output(output: Path, staged_dir: Path) -> Path | None:
    try:
        resolved = output.expanduser().resolve()
        root = staged_dir.expanduser().resolve()
        if resolved.parent != root:
            return None
        return resolved
    except OSError:
        return None


def _display_name(value: str) -> str:
    name = value.replace("\\", "/").rsplit("/", 1)[-1].strip()
    return name or "document"


def _failure_detail(error: Exception) -> str:
    detail = str(error).strip() or "no error detail"
    labeled = f"{type(error).__name__}: {detail}"
    return labeled[-_MAX_ERROR_DETAIL:]
