"""Worker handler for DOCX/PPTX to PDF conversion."""

from __future__ import annotations

import asyncio
from pathlib import Path

from app.api.schemas.uploads import SupportedFormat
from app.conversion.engine import ConversionRequest, convert_document
from app.worker.tool_registry import ToolContext, ToolResult

_CONVERSION_FAILURE = "文档转 PDF 失败"


class DocumentConversionHandler:
    async def execute(self, context: ToolContext) -> ToolResult:
        if len(context.inputs) != 1:
            return ToolResult.failed(
                "TOOL_INPUT_INVALID",
                "PDF 转换 Job 必须恰好包含一个输入文件",
            )
        source = context.inputs[0]
        if source.format not in {
            SupportedFormat.DOCX,
            SupportedFormat.PPTX,
        }:
            return ToolResult.failed(
                "TOOL_NOT_REGISTERED",
                f"不支持的 PDF 转换来源格式: {source.format.value}",
            )
        try:
            target_format = SupportedFormat(context.request.target_format or "")
        except ValueError:
            return ToolResult.failed(
                "TOOL_NOT_REGISTERED",
                "PDF 转换目标格式不受支持",
            )
        if target_format is not SupportedFormat.PDF:
            return ToolResult.failed(
                "TOOL_NOT_REGISTERED",
                "本批只支持转换为 PDF",
            )

        output = context.staged_dir / "result.pdf"
        request = ConversionRequest(
            source_path=source.path,
            output_path=output,
            workspace_root=context.workspace_root,
            source_format=source.format,
            target_format=SupportedFormat.PDF,
        )
        try:
            result = await asyncio.to_thread(
                convert_document,
                request,
                office_gate=context.office_gate,
            )
        except Exception:
            return ToolResult.failed("TOOL_FAILED", _CONVERSION_FAILURE)

        output_path = _staged_output(result.output_path, context.staged_dir)
        if output_path is None or not output_path.is_file():
            return ToolResult.failed("TOOL_FAILED", _CONVERSION_FAILURE)
        warnings = tuple(result.warnings)
        return ToolResult(
            status="warning" if warnings else "succeeded",
            summary=f"已将 {_display_name(source.original_name)} 转换为 PDF",
            output_path=output_path,
            output_format=SupportedFormat.PDF,
            warnings=warnings,
            evidence={
                "source_sha256": result.source_hash,
                "output_sha256": result.output_hash,
                "fidelity": result.fidelity,
                "manifest": result.manifest,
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
