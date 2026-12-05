"""CSV read handler for the Worker tool layer."""

from __future__ import annotations

import asyncio

from app.api.errors import ErrorCode
from app.documents.snapshot import DocumentBlock, DocumentSnapshot
from app.documents.tables.csv_adapter import (
    CsvDialectUncertainError,
    CsvDocument,
    parse_csv_document,
)
from app.documents.text.decoder import TextDecodingError
from app.worker.tool_registry import ToolContext, ToolResult

MAX_CSV_SNAPSHOT_ROWS = 5_000
CSV_SUMMARY_ROWS = 5


class CsvReadHandler:
    async def execute(self, context: ToolContext) -> ToolResult:
        if len(context.inputs) != 1:
            return ToolResult.failed(
                "TOOL_INPUT_INVALID",
                "CSV 读取 Job 必须恰好包含一个输入文件",
            )
        source = context.inputs[0]
        if source.format.value != "csv":
            return ToolResult.failed(
                "TOOL_NOT_REGISTERED",
                f"不支持的 CSV 读取格式: {source.format.value}",
            )
        try:
            document = await asyncio.to_thread(
                parse_csv_document,
                source.path.read_bytes(),
            )
        except (CsvDialectUncertainError, TextDecodingError) as exc:
            code = getattr(exc, "code", ErrorCode.TOOL_FAILED)
            return ToolResult.failed(
                code.value if hasattr(code, "value") else str(code),
                str(exc),
            )
        except OSError:
            return ToolResult.failed("TOOL_FAILED", "CSV 文件读取失败")

        snapshot, warnings = _snapshot_from_csv(document, source.sha256)
        display_name = _display_name(source.original_name)
        message, citations = _summarize_csv(display_name, document)
        if not document.records:
            warnings = (*warnings, "EMPTY_DATASET")
        status = "warning" if warnings else "succeeded"
        return ToolResult(
            status=status,
            summary=f"已读取 {display_name}，包含 {len(document.records)} 行记录",
            message=message,
            snapshot=snapshot,
            warnings=warnings,
            evidence={
                "source_format": "csv",
                "citations": citations,
                "row_count": len(document.records),
                "column_names": list(document.column_names),
            },
        )


def _snapshot_from_csv(
    document: CsvDocument,
    content_hash: str,
) -> tuple[DocumentSnapshot, tuple[str, ...]]:
    blocks: list[DocumentBlock] = []
    warnings: list[str] = []
    for index, record in enumerate(document.records):
        if index >= MAX_CSV_SNAPSHOT_ROWS:
            warnings.append("CSV_SNAPSHOT_TRUNCATED")
            break
        blocks.append(
            DocumentBlock(
                id=f"row-{record.line_start}",
                kind="row",
                text=_row_text(document, record.values),
                locator={
                    "row": record.line_start,
                    "line_start": record.line_start,
                    "line_end": record.line_end,
                },
            ),
        )
    return (
        DocumentSnapshot(
            format="csv",
            content_hash=content_hash,
            metadata={
                "column_names": list(document.column_names),
                "row_count": len(document.records),
                "delimiter": document.dialect.delimiter,
                "quotechar": document.dialect.quotechar,
                "has_header": document.dialect.has_header,
                "encoding": document.decoded.encoding,
            },
            blocks=blocks,
            warnings=warnings,
        ),
        tuple(warnings),
    )


def _summarize_csv(
    file_name: str,
    document: CsvDocument,
) -> tuple[str, list[dict[str, str]]]:
    lines = [
        f"《{file_name}》CSV：{len(document.records)} 行，"
        f"列 {', '.join(document.column_names)}",
    ]
    citations: list[dict[str, str]] = []
    for record in document.records[:CSV_SUMMARY_ROWS]:
        locator = f"row:{record.line_start}"
        lines.append(f"[{file_name} {locator}]\n{_row_text(document, record.values)}")
        citations.append(
            {
                "file_name": file_name,
                "locator": locator,
                "detail": "csv_row",
            },
        )
    return "\n\n".join(lines), citations


def _row_text(document: CsvDocument, values: tuple[str, ...]) -> str:
    return " | ".join(
        f"{column}: {value}"
        for column, value in zip(document.column_names, values, strict=True)
    )


def _display_name(value: str) -> str:
    name = value.replace("\\", "/").rsplit("/", 1)[-1].strip()
    return name or "document"
