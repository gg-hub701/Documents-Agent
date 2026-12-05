"""Document read handler for the Worker tool layer (DOCX, XLSX, PPTX, PDF).

The handler turns exactly one frozen Office input into a path-free
``DocumentSnapshot`` plus a model-visible summary that carries stable content
locators. It reads through the existing document adapters off the event loop,
so a read Job publishes no downloadable artifact and never surfaces absolute
filesystem paths in the message, citations, errors, or snapshot.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Mapping
from pathlib import Path

from app.api.schemas.uploads import SupportedFormat
from app.documents.excel.reader import read_excel_snapshot
from app.documents.pdf.ocr import enrich_pdf_snapshot_with_ocr
from app.documents.pdf.reader import read_pdf_snapshot
from app.documents.ppt.reader import read_powerpoint_snapshot
from app.documents.snapshot import (
    DocumentBlock,
    DocumentSnapshot,
    DocumentToolError,
)
from app.documents.word.reader import read_word_snapshot
from app.worker.tool_registry import ToolContext, ToolResult

_READ_FAILURE_FALLBACK = "Office 文件读取失败"
MAX_SUMMARY_CHARS = 1_500
MAX_BLOCK_TEXT_CHARS = 1_200

_WINDOWS_PATH = re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|]*")
_POSIX_PATH = re.compile(r"(?<![A-Za-z0-9])/(?:[A-Za-z0-9_.\-]+/)+[A-Za-z0-9_.\-]+")

_DEFAULT_READERS: dict[SupportedFormat, Callable[[str], DocumentSnapshot]] = {
    SupportedFormat.DOCX: read_word_snapshot,
    SupportedFormat.XLSX: read_excel_snapshot,
    SupportedFormat.PPTX: read_powerpoint_snapshot,
    SupportedFormat.PDF: read_pdf_snapshot,
}


class OfficeReadHandler:
    """Read a single document into a snapshot with locatable content."""

    def __init__(
        self,
        readers: Mapping[SupportedFormat, Callable[[str], DocumentSnapshot]]
        | None = None,
    ) -> None:
        self._readers: dict[SupportedFormat, Callable[[str], DocumentSnapshot]] = (
            dict(readers) if readers is not None else dict(_DEFAULT_READERS)
        )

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
        secrets = _path_secrets(context, source.path)
        try:
            snapshot = await asyncio.to_thread(reader, str(source.path))
        except DocumentToolError as exc:
            detail = _safe_failure_detail(exc.message, secrets)
            return ToolResult.failed(exc.code, detail or _READ_FAILURE_FALLBACK)
        except (OSError, ValueError):
            # OSError and any unexpected reader failure may embed the absolute
            # path, so they never reach the Job record or events verbatim.
            return ToolResult.failed("TOOL_FAILED", _READ_FAILURE_FALLBACK)
        if source.format is SupportedFormat.PDF:
            snapshot = await enrich_pdf_snapshot_with_ocr(
                source.path,
                snapshot,
                context.gateway,
            )
        snapshot = snapshot.model_copy(
            update={
                "source_kind": "uploaded_file" if source.kind == "upload" else "artifact",
                "source_id": source.id,
            },
        )
        display_name = _display_name(source.original_name)
        message, citations, truncated = _summarize_snapshot(
            display_name,
            snapshot,
        )
        warnings = tuple(snapshot.warnings)
        if not citations:
            warnings = (*warnings, "EMPTY_DOCUMENT")
        if truncated:
            warnings = (*warnings, "SUMMARY_TRUNCATED")
        status = "warning" if warnings else "succeeded"
        summary = f"已读取 {display_name}，包含 {len(snapshot.blocks)} 个可定位内容块"
        return ToolResult(
            status=status,
            summary=summary,
            message=message,
            snapshot=snapshot,
            warnings=warnings,
            evidence={"citations": citations, "source_format": source.format.value},
        )


def _path_secrets(context: ToolContext, source_path: Path) -> set[str]:
    roots = (
        source_path,
        source_path.parent,
        context.workspace_root,
        context.data_dir,
        context.staged_dir,
    )
    secrets: set[str] = set()
    for root in roots:
        text = str(root)
        secrets.add(text)
        secrets.add(text.replace("\\", "/"))
    return {secret for secret in secrets if secret and secret != "."}


def _safe_failure_detail(message: str, secrets: set[str]) -> str | None:
    cleaned = message
    for secret in sorted(secrets, key=len, reverse=True):
        cleaned = cleaned.replace(secret, " ")
    cleaned = _WINDOWS_PATH.sub(" ", cleaned)
    cleaned = _POSIX_PATH.sub(" ", cleaned)
    if _WINDOWS_PATH.search(cleaned) or _POSIX_PATH.search(cleaned):
        return None
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    cleaned = cleaned.strip(" :;,()[]{}'\"")
    if (
        not cleaned
        or any(secret in cleaned for secret in secrets)
        or "\\" in cleaned
        or "/" in cleaned
    ):
        return None
    return cleaned


def _display_name(value: str) -> str:
    name = value.replace("\\", "/").rsplit("/", 1)[-1].strip()
    return name or "document"


def _summarize_snapshot(
    file_name: str,
    snapshot: DocumentSnapshot,
) -> tuple[str, list[dict[str, str]], bool]:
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
    elif snapshot.format == "pdf":
        selected = selected[:8]
    citations: list[dict[str, str]] = []
    seen_labels: set[str] = set()
    seen_text: set[tuple[str, str]] = set()
    truncated = False
    lines = [f"《{file_name}》读取结果"]
    for block in selected:
        label = _locator_label(block)
        key = (block.id, block.text)
        if label is None or key in seen_text or label in seen_labels:
            continue
        seen_text.add(key)
        seen_labels.add(label)
        text = block.text
        if len(text) > MAX_BLOCK_TEXT_CHARS:
            text = text[:MAX_BLOCK_TEXT_CHARS] + "\n[内容已截断]"
            truncated = True
        lines.append(f"[{file_name} {label}]\n{text}")
        citations.append(
            {
                "file_name": file_name,
                "locator": label,
                "detail": block.kind,
            },
        )
    if snapshot.warnings:
        lines.append("提示：" + "、".join(snapshot.warnings))
    message = "\n\n".join(lines)
    if len(message) > MAX_SUMMARY_CHARS:
        message = message[:MAX_SUMMARY_CHARS] + "\n\n[内容已截断]"
        truncated = True
    return message, citations, truncated


def _locator_label(block: DocumentBlock) -> str | None:
    locator = block.locator
    if isinstance(locator.get("paragraph_index"), int):
        part = str(locator.get("part", "body"))
        if part == "body":
            return f"{block.kind}:{locator['paragraph_index']}"
        section = locator.get("section_index")
        prefix = f"{section}:" if isinstance(section, int) else ""
        return f"{part}:{prefix}{locator['paragraph_index']}"
    if isinstance(locator.get("table_index"), int):
        return f"table:{locator['table_index']}"
    if isinstance(locator.get("sheet"), str) and isinstance(
        locator.get("cell"),
        str,
    ):
        return f"{locator['sheet']}!{locator['cell']}"
    if isinstance(locator.get("slide_number"), int):
        if isinstance(locator.get("shape_id"), int):
            return f"slide:{locator['slide_number']} shape:{locator['shape_id']}"
        if block.kind == "notes":
            return f"slide:{locator['slide_number']}:notes"
        return f"slide:{locator['slide_number']}:summary"
    if isinstance(locator.get("page_number"), int):
        suffix = (
            f":block:{locator['reading_order']}"
            if isinstance(locator.get("reading_order"), int)
            else ""
        )
        return f"page:{locator['page_number']}{suffix}"
    return None
