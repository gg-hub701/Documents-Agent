"""Office read handler for the Worker tool layer (DOCX, XLSX, PPTX).

The handler turns exactly one frozen Office input into a path-free
``DocumentSnapshot`` plus a model-visible summary that carries stable content
locators. It reads through the existing document adapters off the event loop,
so a read Job publishes no downloadable artifact and never surfaces absolute
filesystem paths in the message, citations, or snapshot.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from app.api.schemas.uploads import SupportedFormat
from app.documents.excel.reader import read_excel_snapshot
from app.documents.ppt.reader import read_powerpoint_snapshot
from app.documents.snapshot import (
    DocumentBlock,
    DocumentSnapshot,
    DocumentToolError,
)
from app.documents.word.reader import read_word_snapshot
from app.worker.tool_registry import ToolContext, ToolResult


class OfficeReadHandler:
    """Read a single Office file into a snapshot with locatable content."""

    def __init__(self) -> None:
        self._readers: dict[SupportedFormat, Callable[[str], DocumentSnapshot]] = {
            SupportedFormat.DOCX: read_word_snapshot,
            SupportedFormat.XLSX: read_excel_snapshot,
            SupportedFormat.PPTX: read_powerpoint_snapshot,
        }

    async def execute(self, context: ToolContext) -> ToolResult:
        if len(context.inputs) != 1:
            return ToolResult.failed(
                "TOOL_INPUT_INVALID",
                "Office 读取 Job 必须恰好包含一个输入文件",
            )
        source = context.inputs[0]
        reader = self._readers.get(source.format)
        if reader is None:
            return ToolResult.failed(
                "TOOL_NOT_REGISTERED",
                f"不支持的 Office 读取格式: {source.format.value}",
            )
        try:
            snapshot = await asyncio.to_thread(reader, str(source.path))
        except DocumentToolError as exc:
            return ToolResult.failed(exc.code, exc.message)
        snapshot = snapshot.model_copy(
            update={
                "source_kind": "uploaded_file" if source.kind == "upload" else "artifact",
                "source_id": source.id,
            },
        )
        message, citations = _summarize_snapshot(source.original_name, snapshot)
        warnings = tuple(snapshot.warnings)
        if not citations:
            warnings = (*warnings, "EMPTY_DOCUMENT")
        status = "warning" if warnings else "succeeded"
        summary = f"已读取 {source.original_name}，包含 {len(snapshot.blocks)} 个可定位内容块"
        return ToolResult(
            status=status,
            summary=summary,
            message=message,
            snapshot=snapshot,
            warnings=warnings,
            evidence={"citations": citations, "source_format": source.format.value},
        )


def _summarize_snapshot(
    file_name: str,
    snapshot: DocumentSnapshot,
) -> tuple[str, list[dict[str, str]]]:
    selected = [
        block
        for block in snapshot.blocks
        if block.text.strip()
    ]
    if snapshot.format == "docx":
        selected = [*snapshot.outline[:2], *selected[:5]]
    elif snapshot.format == "xlsx":
        selected = selected[:8]
    elif snapshot.format == "pptx":
        selected = selected[:6]
    unique: list[DocumentBlock] = []
    seen: set[tuple[str, str]] = set()
    for block in selected:
        key = (block.id, block.text)
        if key not in seen:
            seen.add(key)
            unique.append(block)
    citations: list[dict[str, str]] = []
    lines = [f"《{file_name}》读取结果"]
    for block in unique:
        label = _locator_label(block)
        if label is None:
            continue
        lines.append(f"[{file_name} {label}]\n{block.text}")
        citations.append(
            {
                "file_name": file_name,
                "locator": label,
                "detail": block.kind,
            },
        )
    if snapshot.warnings:
        lines.append("警告：" + "、".join(snapshot.warnings))
    return "\n\n".join(lines), citations


def _locator_label(block: DocumentBlock) -> str | None:
    locator = block.locator
    if isinstance(locator.get("paragraph_index"), int):
        return f"{block.kind}:{locator['paragraph_index']}"
    if isinstance(locator.get("sheet"), str) and isinstance(
        locator.get("cell"),
        str,
    ):
        return f"{locator['sheet']}!{locator['cell']}"
    if isinstance(locator.get("slide_number"), int):
        suffix = ""
        if isinstance(locator.get("shape_id"), int):
            suffix = f" shape:{locator['shape_id']}"
        return f"slide:{locator['slide_number']}{suffix}"
    return None
