# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
from __future__ import annotations

import hashlib
import io
import math
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, cast
from uuid import UUID, uuid4

import openpyxl
import pymupdf
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.errors import ErrorCode
from app.api.schemas.preview import (
    PreviewColumnStatistics,
    PreviewImageMeta,
    PreviewManifest,
    PreviewPageEntry,
    PreviewSheetSummary,
    PreviewTableColumn,
    PreviewTablePage,
    PreviewTableStatistics,
    PreviewTextBlock,
    PreviewWarning,
    TableCellType,
)
from app.documents.images.models import (
    DecodedImage,
    ImageInspectionError,
    ImageLimits,
)
from app.documents.images.worker import decode_image_in_process
from app.documents.tables.csv_adapter import (
    CsvDialectUncertainError,
    parse_csv_document,
)
from app.documents.text.decoder import TextDecodingError, decode_text
from app.documents.text.document import parse_text_document
from app.documents.text.markdown import parse_markdown_document
from app.infrastructure.db.models.artifact import Artifact
from app.infrastructure.db.models.upload import UploadedFile
from app.infrastructure.office.gate import OfficeComError
from app.infrastructure.paths import PathForbiddenError, resolve_relative_path
from app.settings import AppSettings

_PREVIEWABLE_KINDS = frozenset(
    {"result", "intermediate", "page_image", "preview", "export"},
)
_IMAGE_FORMATS = frozenset({"png", "jpeg", "jpg", "webp"})
_TABLE_PAGE_SIZE = 100
_BOOLEAN_VALUES = frozenset({"true", "false", "yes", "no", "是", "否"})
_PAGE_PREVIEW_SCALE = 2.0
_PREVIEW_CACHE_LOCK = threading.Lock()


class OfficePreviewRenderer(Protocol):
    def render_word_to_pdf(
        self,
        source_path: str | Path,
        output_path: str | Path,
        workspace_root: str | Path,
    ) -> Path: ...

    def render_powerpoint_to_pdf(
        self,
        source_path: str | Path,
        output_path: str | Path,
        workspace_root: str | Path,
    ) -> Path: ...


class PreviewArtifactNotFoundError(LookupError):
    pass


class PreviewArtifactDeletedError(LookupError):
    pass


class PreviewArtifactUnavailableError(LookupError):
    pass


class PreviewUnsupportedError(LookupError):
    pass


class PreviewPageNotFoundError(LookupError):
    pass


class PreviewContentError(ValueError):
    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass(frozen=True, slots=True)
class PreviewPageContent:
    content: bytes
    media_type: str
    sha256: str


@dataclass(frozen=True, slots=True)
class _ResolvedArtifact:
    artifact_id: UUID
    task_id: str
    artifact_format: str
    content_sha256: str
    path: Path


class PreviewService:
    def __init__(
        self,
        session: Session,
        settings: AppSettings,
        *,
        office_gate: OfficePreviewRenderer,
    ) -> None:
        self._session = session
        self._settings = settings
        self._office_gate = office_gate

    def manifest(self, artifact_id: UUID) -> PreviewManifest:
        resolved = self._resolve_artifact(artifact_id)
        return self._manifest_for(
            resolved,
            page_url=lambda page: self._page_url(resolved.artifact_id, page),
        )

    def original_manifest(
        self,
        *,
        task_id: UUID,
        upload_id: UUID,
    ) -> PreviewManifest:
        resolved = self._resolve_uploaded_file(task_id, upload_id)
        return self._manifest_for(
            resolved,
            page_url=lambda page: self._original_page_url(
                task_id,
                upload_id,
                page,
            ),
        )

    def _manifest_for(
        self,
        resolved: _ResolvedArtifact,
        *,
        page_url: Callable[[int], str],
    ) -> PreviewManifest:
        artifact_format = resolved.artifact_format

        if artifact_format == "pdf":
            return self._pages_manifest(
                resolved,
                self._resolve_pdf(resolved),
                page_url=page_url,
            )

        if artifact_format in {"docx", "pptx"}:
            pdf_path = self._office_pdf(resolved)
            return self._pages_manifest(
                resolved,
                pdf_path,
                page_url=page_url,
            )

        if artifact_format == "xlsx":
            return self._xlsx_manifest(resolved)

        if artifact_format == "csv":
            table = self._table_page(resolved, page=1)
            page_count = max(1, math.ceil(table.total_rows / table.page_size))
            return PreviewManifest(
                artifact_id=resolved.artifact_id,
                kind="table",
                content_sha256=resolved.content_sha256,
                page_count=page_count,
                table=table,
            )

        if artifact_format in _IMAGE_FORMATS:
            decoded = self._decode_image(resolved)
            image_url = page_url(1)
            return PreviewManifest(
                artifact_id=resolved.artifact_id,
                kind="image",
                content_sha256=resolved.content_sha256,
                page_count=1,
                pages=[
                    PreviewPageEntry(
                        page=1,
                        label="原图",
                        thumbnail_url=image_url,
                        width=decoded.thumbnail_width,
                        height=decoded.thumbnail_height,
                    ),
                ],
                image=PreviewImageMeta(
                    thumbnail_url=image_url,
                    large_url=None,
                    logical_width=decoded.probe.logical_width,
                    logical_height=decoded.probe.logical_height,
                    source_width=decoded.probe.source_width,
                    source_height=decoded.probe.source_height,
                    orientation=decoded.probe.orientation,
                    color_mode=decoded.probe.color_mode,
                    has_alpha=decoded.probe.has_alpha,
                ),
            )

        if artifact_format in {"md", "txt"}:
            return self._text_manifest(resolved)

        raise PreviewUnsupportedError(artifact_format)

    def page(
        self,
        artifact_id: UUID,
        page: int,
        *,
        sheet: str | None = None,
    ) -> PreviewTablePage | PreviewPageContent:
        resolved = self._resolve_artifact(artifact_id)
        return self._page_for(resolved, page, sheet=sheet)

    def original_page(
        self,
        *,
        task_id: UUID,
        upload_id: UUID,
        page: int,
        sheet: str | None = None,
    ) -> PreviewTablePage | PreviewPageContent:
        resolved = self._resolve_uploaded_file(task_id, upload_id)
        return self._page_for(resolved, page, sheet=sheet)

    def _page_for(
        self,
        resolved: _ResolvedArtifact,
        page: int,
        *,
        sheet: str | None,
    ) -> PreviewTablePage | PreviewPageContent:
        if resolved.artifact_format == "pdf":
            return self._pdf_page_content(
                resolved,
                self._resolve_pdf(resolved),
                page,
            )
        if resolved.artifact_format in {"docx", "pptx"}:
            return self._pdf_page_content(
                resolved,
                self._office_pdf(resolved),
                page,
            )
        if resolved.artifact_format == "xlsx":
            return self._xlsx_table_page(resolved, page=page, sheet=sheet)
        if resolved.artifact_format == "csv":
            return self._table_page(resolved, page=page)
        if resolved.artifact_format in _IMAGE_FORMATS:
            if page != 1:
                raise PreviewPageNotFoundError(str(page))
            decoded = self._decode_image(resolved)
            return PreviewPageContent(
                content=decoded.thumbnail,
                media_type="image/png",
                sha256=resolved.content_sha256,
            )
        raise PreviewUnsupportedError(resolved.artifact_format)

    def _resolve_artifact(self, artifact_id: UUID) -> _ResolvedArtifact:
        artifact = self._session.get(Artifact, str(artifact_id))
        if artifact is None:
            raise PreviewArtifactNotFoundError(str(artifact_id))
        if artifact.state == "deleted":
            raise PreviewArtifactDeletedError(str(artifact_id))
        if artifact.state != "published" or artifact.kind not in _PREVIEWABLE_KINDS:
            raise PreviewArtifactUnavailableError(str(artifact_id))
        try:
            path = resolve_relative_path(
                self._settings.data_dir,
                artifact.relative_path,
            )
        except PathForbiddenError as exc:
            raise PreviewArtifactUnavailableError(str(artifact_id)) from exc
        self._verify_file(path, artifact.sha256, artifact.size_bytes)
        return _ResolvedArtifact(
            artifact_id=UUID(artifact.id),
            task_id=artifact.task_id,
            artifact_format=artifact.format.lower(),
            content_sha256=artifact.sha256,
            path=path,
        )

    def _resolve_uploaded_file(
        self,
        task_id: UUID,
        upload_id: UUID,
    ) -> _ResolvedArtifact:
        uploaded = self._session.scalar(
            select(UploadedFile).where(
                UploadedFile.task_id == str(task_id),
                UploadedFile.upload_id == str(upload_id),
            ),
        )
        if uploaded is None:
            raise PreviewArtifactNotFoundError(str(upload_id))
        try:
            path = resolve_relative_path(
                self._settings.data_dir,
                uploaded.stored_name,
            )
        except PathForbiddenError as exc:
            raise PreviewArtifactUnavailableError(str(upload_id)) from exc
        self._verify_file(path, uploaded.sha256, uploaded.size_bytes)
        return _ResolvedArtifact(
            artifact_id=UUID(uploaded.upload_id),
            task_id=uploaded.task_id,
            artifact_format=uploaded.format.lower(),
            content_sha256=uploaded.sha256,
            path=path,
        )

    @staticmethod
    def _verify_file(path: Path, expected_sha256: str, expected_size: int) -> None:
        try:
            digest = hashlib.sha256()
            size = 0
            with path.open("rb") as source:
                while chunk := source.read(1024 * 1024):
                    size += len(chunk)
                    digest.update(chunk)
        except OSError as exc:
            raise PreviewArtifactUnavailableError(str(path)) from exc
        if size != expected_size or digest.hexdigest() != expected_sha256:
            raise PreviewArtifactUnavailableError(str(path))

    def _table_page(
        self,
        resolved: _ResolvedArtifact,
        *,
        page: int,
    ) -> PreviewTablePage:
        if page < 1:
            raise PreviewPageNotFoundError(str(page))
        try:
            document = parse_csv_document(resolved.path.read_bytes())
        except (OSError, CsvDialectUncertainError) as exc:
            raise PreviewContentError(
                ErrorCode.MALFORMED_FILE,
                "CSV 无法安全解析",
                details=getattr(exc, "details", {}),
            ) from exc

        return self._table_page_from_rows(
            list(document.column_names),
            [list(record.values) for record in document.records],
            page=page,
        )

    def _table_page_from_rows(
        self,
        column_names: list[str],
        all_rows: list[list[str]],
        *,
        page: int,
        sheet_name: str | None = None,
    ) -> PreviewTablePage:
        if page < 1:
            raise PreviewPageNotFoundError(str(page))
        start = (page - 1) * _TABLE_PAGE_SIZE
        stop = start + _TABLE_PAGE_SIZE
        rows = all_rows[start:stop]
        columns, statistics = self._table_statistics_from_rows(
            column_names,
            all_rows,
        )
        return PreviewTablePage(
            columns=columns,
            rows=rows,
            page=page,
            page_size=_TABLE_PAGE_SIZE,
            total_rows=len(all_rows),
            next_cursor=str(page + 1) if stop < len(all_rows) else None,
            sheet_name=sheet_name,
            header_truncated=False,
            statistics=statistics,
        )

    @staticmethod
    def _table_statistics_from_rows(
        column_names: list[str],
        rows: list[list[str]],
    ) -> tuple[list[PreviewTableColumn], PreviewTableStatistics]:
        column_stats: list[PreviewColumnStatistics] = []
        for index, title in enumerate(column_names):
            values = [
                row[index] if index < len(row) else ""
                for row in rows
            ]
            non_empty = [value for value in values if value.strip() != ""]
            numbers = [
                number
                for value in non_empty
                if (number := _number_value(value)) is not None
            ]
            key = f"column_{index + 1}"
            column_stats.append(
                PreviewColumnStatistics(
                    key=key,
                    title=title,
                    type=_column_type(non_empty, numbers),
                    non_empty_count=len(non_empty),
                    missing_count=len(values) - len(non_empty),
                    numeric_count=len(numbers),
                    min=min(numbers) if numbers else None,
                    max=max(numbers) if numbers else None,
                    sum=sum(numbers) if numbers else None,
                    average=sum(numbers) / len(numbers) if numbers else None,
                ),
            )

        return (
            [
                PreviewTableColumn(key=item.key, title=item.title, type=item.type)
                for item in column_stats
            ],
            PreviewTableStatistics(
                row_count=len(rows),
                column_count=len(column_names),
                filled_cell_count=sum(item.non_empty_count for item in column_stats),
                empty_cell_count=sum(item.missing_count for item in column_stats),
                numeric_cell_count=sum(item.numeric_count for item in column_stats),
                columns=column_stats,
            ),
        )

    def _resolve_pdf(self, resolved: _ResolvedArtifact) -> Path:
        return resolved.path

    def _page_cache_dir(self, resolved: _ResolvedArtifact) -> Path:
        return (
            self._settings.data_dir
            / "tasks"
            / resolved.task_id
            / "previews"
            / resolved.content_sha256
        )

    def _office_pdf(self, resolved: _ResolvedArtifact) -> Path:
        with _PREVIEW_CACHE_LOCK:
            cache_path = self._page_cache_dir(resolved) / "rendered.pdf"
            if cache_path.is_file():
                try:
                    with pymupdf.open(cache_path) as document:
                        if len(document) > 0:
                            return cache_path
                except Exception:
                    pass
                cache_path.unlink(missing_ok=True)
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                if resolved.artifact_format == "docx":
                    self._office_gate.render_word_to_pdf(
                        resolved.path,
                        cache_path,
                        self._settings.data_dir,
                    )
                elif resolved.artifact_format == "pptx":
                    self._office_gate.render_powerpoint_to_pdf(
                        resolved.path,
                        cache_path,
                        self._settings.data_dir,
                    )
                else:
                    raise PreviewUnsupportedError(resolved.artifact_format)
            except OfficeComError as exc:
                raise PreviewContentError(
                    ErrorCode.TOOL_FAILED,
                    "Office 页面预览不可用",
                    details={"reason": exc.code},
                ) from exc
            if not cache_path.is_file():
                raise PreviewContentError(
                    ErrorCode.TOOL_FAILED,
                    "Office 页面预览未生成",
                )
            return cache_path

    def _pages_manifest(
        self,
        resolved: _ResolvedArtifact,
        pdf_path: Path,
        *,
        page_url: Callable[[int], str],
    ) -> PreviewManifest:
        try:
            with pymupdf.open(pdf_path) as document:
                page_count = len(document)
                pages = [
                    PreviewPageEntry(
                        page=index + 1,
                        label=f"第 {index + 1} 页",
                        thumbnail_url=page_url(index + 1),
                        width=max(
                            1,
                            round(
                                document.load_page(index).rect.width
                                * _PAGE_PREVIEW_SCALE,
                            ),
                        ),
                        height=max(
                            1,
                            round(
                                document.load_page(index).rect.height
                                * _PAGE_PREVIEW_SCALE,
                            ),
                        ),
                    )
                    for index in range(page_count)
                ]
        except Exception as exc:
            raise PreviewContentError(
                ErrorCode.MALFORMED_FILE,
                "PDF 页面预览无法解析",
            ) from exc
        return PreviewManifest(
            artifact_id=resolved.artifact_id,
            kind="pages",
            content_sha256=resolved.content_sha256,
            page_count=page_count,
            pages=pages,
        )

    def _pdf_page_content(
        self,
        resolved: _ResolvedArtifact,
        pdf_path: Path,
        page: int,
    ) -> PreviewPageContent:
        if page < 1:
            raise PreviewPageNotFoundError(str(page))
        cache_path = self._page_cache_dir(resolved) / "pages" / f"{page}.png"
        with _PREVIEW_CACHE_LOCK:
            if not cache_path.is_file():
                try:
                    with pymupdf.open(pdf_path) as document:
                        if page > len(document):
                            raise PreviewPageNotFoundError(str(page))
                        pixmap = document.load_page(page - 1).get_pixmap(
                            matrix=pymupdf.Matrix(
                                _PAGE_PREVIEW_SCALE,
                                _PAGE_PREVIEW_SCALE,
                            ),
                            alpha=False,
                        )
                        content = pixmap.tobytes("png")
                except PreviewPageNotFoundError:
                    raise
                except Exception as exc:
                    raise PreviewContentError(
                        ErrorCode.MALFORMED_FILE,
                        "PDF 页面无法渲染",
                    ) from exc
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = cache_path.with_suffix(
                    f".{uuid4().hex}.partial.png",
                )
                temporary.write_bytes(content)
                os.replace(temporary, cache_path)
        return PreviewPageContent(
            content=cache_path.read_bytes(),
            media_type="image/png",
            sha256=resolved.content_sha256,
        )

    def _xlsx_manifest(self, resolved: _ResolvedArtifact) -> PreviewManifest:
        workbook, values = self._load_xlsx(resolved)
        try:
            sheets = [
                PreviewSheetSummary(
                    name=worksheet.title,
                    index=index,
                    row_count=max(0, int(worksheet.max_row or 0) - 1),
                    column_count=int(worksheet.max_column or 0),
                )
                for index, worksheet in enumerate(workbook.worksheets)
            ]
            first_sheet = workbook.worksheets[0].title
        finally:
            workbook.close()
            values.close()
        table = self._xlsx_table_page(
            resolved,
            page=1,
            sheet=first_sheet,
        )
        return PreviewManifest(
            artifact_id=resolved.artifact_id,
            kind="table",
            content_sha256=resolved.content_sha256,
            page_count=max(1, math.ceil(table.total_rows / table.page_size)),
            sheets=sheets,
            table=table,
        )

    @staticmethod
    def _load_xlsx(
        resolved: _ResolvedArtifact,
    ) -> tuple[openpyxl.Workbook, openpyxl.Workbook]:
        try:
            # 存盘的上传件没有扩展名，openpyxl 会按文件名猜格式；这里改用字节流，格式由内容决定。
            content = resolved.path.read_bytes()
            workbook = openpyxl.load_workbook(io.BytesIO(content), data_only=False)
            values = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
        except Exception as exc:
            raise PreviewContentError(
                ErrorCode.MALFORMED_FILE,
                "XLSX 无法安全解析",
            ) from exc
        return workbook, values

    def _xlsx_table_page(
        self,
        resolved: _ResolvedArtifact,
        *,
        page: int,
        sheet: str | None,
    ) -> PreviewTablePage:
        if page < 1:
            raise PreviewPageNotFoundError(str(page))
        workbook, values = self._load_xlsx(resolved)
        try:
            sheet_name = sheet or workbook.worksheets[0].title
            if sheet_name not in workbook.sheetnames:
                raise PreviewPageNotFoundError(sheet_name)
            worksheet = workbook[sheet_name]
            value_worksheet = values[sheet_name]
            max_row = int(worksheet.max_row or 0)
            max_column = int(worksheet.max_column or 0)
            column_names = [
                str(worksheet.cell(1, column).value or f"列 {column}")
                for column in range(1, max_column + 1)
            ]
            rows: list[list[str]] = []
            for row_index in range(2, max_row + 1):
                row: list[str] = []
                for column_index in range(1, max_column + 1):
                    formula = worksheet.cell(row_index, column_index).value
                    cached = value_worksheet.cell(row_index, column_index).value
                    value = cached if cached is not None else formula
                    row.append(_preview_cell_text(value))
                rows.append(row)
        finally:
            workbook.close()
            values.close()
        return self._table_page_from_rows(
            column_names,
            rows,
            page=page,
            sheet_name=sheet_name,
        )

    def _text_manifest(self, resolved: _ResolvedArtifact) -> PreviewManifest:
        try:
            decoded = decode_text(resolved.path.read_bytes())
        except (OSError, TextDecodingError) as exc:
            raise PreviewContentError(
                getattr(exc, "code", ErrorCode.MALFORMED_FILE),
                "文本无法安全解码",
                details=getattr(exc, "details", {}),
            ) from exc

        warnings = [
            PreviewWarning(
                code="TEXT_ENCODING_FALLBACK",
                message=f"文本使用 {decoded.encoding} 解码，请核对特殊字符。",
                severity="warning",
            )
            for warning in decoded.warnings
            if warning == "gb18030_fallback"
        ]
        blocks = (
            _markdown_blocks(decoded.text)
            if resolved.artifact_format == "md"
            else _text_blocks(decoded.text)
        )
        return PreviewManifest(
            artifact_id=resolved.artifact_id,
            kind="text",
            content_sha256=resolved.content_sha256,
            text_blocks=blocks,
            warnings=warnings,
        )

    @staticmethod
    def _decode_image(resolved: _ResolvedArtifact) -> DecodedImage:
        try:
            return decode_image_in_process(resolved.path, ImageLimits())
        except ImageInspectionError as exc:
            raise PreviewContentError(
                exc.code,
                exc.message,
                details=exc.details,
            ) from exc

    @staticmethod
    def _page_url(artifact_id: UUID, page: int) -> str:
        return f"/api/v1/artifacts/{artifact_id}/preview/pages/{page}"

    @staticmethod
    def _original_page_url(task_id: UUID, upload_id: UUID, page: int) -> str:
        return (
            f"/api/v1/tasks/{task_id}/uploads/{upload_id}"
            f"/preview/pages/{page}"
        )


def _number_value(value: str) -> float | None:
    candidate = value.strip().replace(",", "")
    if candidate == "":
        return None
    try:
        parsed = float(candidate)
    except ValueError:
        return None
    return parsed if math.isfinite(parsed) else None


def _preview_cell_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    return str(value)


def _column_type(values: list[str], numbers: list[float]) -> TableCellType:
    if not values:
        return "empty"
    if len(numbers) == len(values):
        return "number"
    normalized = [value.strip().lower() for value in values]
    if all(value in _BOOLEAN_VALUES for value in normalized):
        return "boolean"
    if all(_is_date(value) for value in normalized):
        return "date"
    return "text"


def _is_date(value: str) -> bool:
    candidate = value.replace("/", "-").split("T", 1)[0].split(" ", 1)[0]
    parts = candidate.split("-")
    if len(parts) != 3:
        return False
    try:
        year, month, day = (int(part) for part in parts)
    except ValueError:
        return False
    return 1900 <= year <= 9999 and 1 <= month <= 12 and 1 <= day <= 31


def _text_blocks(source: str) -> list[PreviewTextBlock]:
    document = parse_text_document(source)
    lines = {line.number: line.text for line in document.lines}
    blocks: list[PreviewTextBlock] = []
    for paragraph in document.paragraphs:
        text = "\n".join(
            lines.get(line_number, "")
            for line_number in range(paragraph.start_line, paragraph.end_line + 1)
        )
        blocks.append(
            PreviewTextBlock(
                block_id=f"block-{len(blocks) + 1}-paragraph",
                kind="paragraph",
                text=text,
                source_line=paragraph.start_line,
            ),
        )
    return blocks


def _markdown_blocks(source: str) -> list[PreviewTextBlock]:
    document = parse_markdown_document(source)
    blocks: list[PreviewTextBlock] = []
    for block in document.blocks:
        raw_level = block.attributes.get("level")
        level = raw_level if isinstance(raw_level, int) and 1 <= raw_level <= 6 else None
        blocks.append(
            PreviewTextBlock(
                block_id=block.id,
                kind=_markdown_kind(block.kind),
                level=level,
                text=block.text,
                source_line=block.start_line,
            ),
        )
    return blocks


def _markdown_kind(kind: str) -> Literal[
    "heading",
    "paragraph",
    "list_item",
    "code",
    "quote",
    "divider",
]:
    mapped = {
        "heading": "heading",
        "paragraph": "paragraph",
        "list": "list_item",
        "blockquote": "quote",
        "fence": "code",
        "code_block": "code",
        "thematic_break": "divider",
        "table": "paragraph",
    }.get(kind, "paragraph")
    return cast(
        Literal[
            "heading",
            "paragraph",
            "list_item",
            "code",
            "quote",
            "divider",
        ],
        mapped,
    )
