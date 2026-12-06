# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownArgumentType=false
from __future__ import annotations

import asyncio
import re
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal, cast

import pymupdf
from docx import Document
from openpyxl import load_workbook
from PIL import Image, ImageOps
from pptx import Presentation
from pydantic import BaseModel, ConfigDict, Field

from app.api.schemas.uploads import SupportedFormat
from app.documents.tables.csv_adapter import CsvDialectUncertainError, parse_csv_document
from app.documents.text.decoder import TextDecodingError, decode_text
from app.infrastructure.model_gateway import ModelGateway
from app.infrastructure.paths import PathForbiddenError, ensure_within
from app.validation.models import (
    ValidationAssertion,
    ValidationCheck,
    ValidationContext,
    ValidationSeverity,
    ValidationStatus,
    Validator,
)

_DANGEROUS_FORMULA_PREFIXES = ("=", "+", "-", "@")
_MARKDOWN_HEADING = re.compile(r"(?m)^#{1,6}\s+\S")
_MAX_VISUAL_SAMPLE_PAGES = 20


class OfficeVisualIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page_number: int = Field(ge=1)
    severity: Literal["warning", "error"]
    code: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1, max_length=1000)


class OfficeVisualReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issues: list[OfficeVisualIssue]


class FileReopenValidator:
    name = "file_reopen"

    def supports(self, file_format: SupportedFormat) -> bool:
        del file_format
        return True

    def validate(self, context: ValidationContext) -> tuple[ValidationCheck, ...]:
        try:
            path = _path(context)
            _reopen(path, context.file_format)
        except Exception as exc:
            return (
                _check(
                    validator=self.name,
                    code="FILE_REOPEN_FAILED",
                    status="failed",
                    summary=f"{context.file_format.value} output cannot be reopened",
                    evidence={"error_type": type(exc).__name__},
                    locator=f"file:{context.path.name}",
                    suggested_action="Regenerate the output before publication.",
                ),
            )
        return (
            _check(
                validator=self.name,
                code="FILE_REOPEN",
                status="passed",
                summary=f"{context.file_format.value} output reopened successfully",
                evidence={"format": context.file_format.value},
                locator=f"file:{context.path.name}",
            ),
        )


class TextValidator:
    name = "text_structure"

    def supports(self, file_format: SupportedFormat) -> bool:
        return file_format in {SupportedFormat.TXT, SupportedFormat.MD}

    def validate(self, context: ValidationContext) -> tuple[ValidationCheck, ...]:
        try:
            decoded = decode_text(_path(context).read_bytes())
        except (OSError, TextDecodingError):
            return (
                _check(
                    validator="text_encoding",
                    code="INVALID_TEXT_ENCODING",
                    status="failed",
                    summary="text cannot be decoded without replacement",
                    evidence={"candidates": ["utf-8", "gb18030"]},
                    locator="file:1",
                    suggested_action="Re-encode the source as UTF-8 and regenerate.",
                ),
            )
        checks = [
            _check(
                validator="text_encoding",
                code="TEXT_ENCODING",
                status="passed",
                summary=f"text decoded strictly as {decoded.encoding}",
                evidence={
                    "encoding": decoded.encoding,
                    "has_bom": decoded.has_bom,
                    "confidence": decoded.confidence,
                },
                locator="file:1",
            ),
        ]
        contains = _expected_strings(context.expected.get("contains"))
        missing = [value for value in contains if value not in decoded.text]
        if context.file_format is SupportedFormat.MD and not _MARKDOWN_HEADING.search(decoded.text):
            checks.append(
                _check(
                    validator=self.name,
                    code="MD_HEADING_MISSING",
                    status="warning",
                    summary="Markdown contains no heading",
                    evidence={"heading_count": 0},
                    locator="document:1",
                    suggested_action="Add a heading before publication.",
                ),
            )
        elif not decoded.text.strip():
            checks.append(
                _check(
                    validator=self.name,
                    code="TEXT_EMPTY",
                    status="failed",
                    summary="text output is empty",
                    evidence={"character_count": 0},
                    locator="document:1",
                    suggested_action="Regenerate the text with non-empty content.",
                ),
            )
        elif missing:
            checks.append(
                _check(
                    validator=self.name,
                    code="TEXT_CONTENT_MISSING",
                    status="failed",
                    summary="required generated text is missing",
                    evidence={"missing": missing},
                    locator="document:1",
                    suggested_action="Restore the required content from the generation spec.",
                ),
            )
        else:
            checks.append(
                _check(
                    validator=self.name,
                    code="TEXT_STRUCTURE",
                    status="passed",
                    summary="text structure and required content are present",
                    evidence={"character_count": len(decoded.text)},
                    locator="document:1",
                ),
            )
        return tuple(checks)


class CsvValidator:
    name = "csv_structure"

    def supports(self, file_format: SupportedFormat) -> bool:
        return file_format is SupportedFormat.CSV

    def validate(self, context: ValidationContext) -> tuple[ValidationCheck, ...]:
        path = _path(context)
        try:
            document = parse_csv_document(path.read_bytes())
        except TextDecodingError:
            return (
                _check(
                    validator=self.name,
                    code="CSV_ENCODING_INVALID",
                    status="failed",
                    summary="CSV encoding is not strictly decodable",
                    locator="file:1",
                    suggested_action="Re-encode the CSV as UTF-8 and regenerate.",
                ),
            )
        except CsvDialectUncertainError as exc:
            return (
                _check(
                    validator=self.name,
                    code="CSV_STRUCTURE_INVALID",
                    status="failed",
                    summary="CSV rows or dialect are inconsistent",
                    evidence={"details": exc.details},
                    locator="csv:rows",
                    suggested_action="Regenerate a rectangular CSV with one shared header.",
                ),
            )

        checks: list[ValidationCheck] = [
            _check(
                validator="csv_encoding",
                code="CSV_ENCODING",
                status="passed",
                summary=f"CSV decoded strictly as {document.decoded.encoding}",
                evidence={"encoding": document.decoded.encoding},
                locator="file:1",
            ),
            _check(
                validator=self.name,
                code="CSV_STRUCTURE",
                status="passed",
                summary="CSV header and row widths are consistent",
                evidence={
                    "column_count": len(document.column_names),
                    "row_count": len(document.records),
                    "delimiter": document.dialect.delimiter,
                },
                locator="csv:rows",
            ),
        ]
        if not document.dialect.has_header:
            checks.append(
                _check(
                    validator=self.name,
                    code="CSV_HEADER_MISSING",
                    status="warning",
                    summary="CSV header could not be identified",
                    evidence={"column_names": list(document.column_names)},
                    locator="csv:1",
                    suggested_action="Include an explicit header row in generated CSV.",
                ),
            )
        dangerous: list[dict[str, object]] = []
        for row_index, record in enumerate(document.records, start=1):
            for column_index, value in enumerate(record.values, start=1):
                if value.startswith(_DANGEROUS_FORMULA_PREFIXES):
                    dangerous.append(
                        {
                            "row": row_index,
                            "column": column_index,
                            "value": value,
                        },
                    )
        if dangerous:
            checks.append(
                _check(
                    validator="csv_formula_safety",
                    code="CSV_FORMULA_UNESCAPED",
                    status="warning",
                    summary="CSV contains unescaped formula-like values",
                    evidence={"cells": dangerous},
                    locator=f"csv:row:{dangerous[0]['row']}",
                    suggested_action="Prefix untrusted formula values with an apostrophe.",
                ),
            )
        else:
            checks.append(
                _check(
                    validator="csv_formula_safety",
                    code="CSV_FORMULA_SAFE",
                    status="passed",
                    summary="CSV contains no unescaped formula prefixes",
                    locator="csv:rows",
                ),
            )
        return tuple(checks)


class DocxValidator:
    name = "docx_structure"

    def supports(self, file_format: SupportedFormat) -> bool:
        return file_format is SupportedFormat.DOCX

    def validate(self, context: ValidationContext) -> tuple[ValidationCheck, ...]:
        try:
            document = Document(str(_path(context)))
        except Exception as exc:
            return (_structure_failure(self.name, "DOCX", exc),)
        text = _docx_text(document)
        expected = context.expected
        table_count = len(document.tables)
        missing = [
            value
            for value in _expected_strings(expected.get("contains"))
            if value not in text
        ]
        expected_tables = _expected_int(expected.get("table_count"))
        mismatches: dict[str, object] = {}
        if expected_tables is not None and expected_tables != table_count:
            mismatches["table_count"] = {
                "expected": expected_tables,
                "observed": table_count,
            }
        if missing:
            mismatches["missing_text"] = missing
        formatting_mismatches = _docx_formatting_mismatches(
            document,
            expected.get("formatting"),
        )
        if formatting_mismatches:
            mismatches["formatting"] = formatting_mismatches
        margin_mismatches = _docx_margin_mismatches(
            document,
            expected.get("margins"),
        )
        if margin_mismatches:
            mismatches["margins"] = margin_mismatches
        status: ValidationStatus = "failed" if mismatches else "passed"
        code = (
            "DOCX_FORMAT_MISMATCH"
            if set(mismatches) == {"formatting"}
            else "DOCX_STRUCTURE"
        )
        return (
            _check(
                validator=self.name,
                code=code,
                status=status,
                summary=(
                    "DOCX structure and required content were verified"
                    if not mismatches
                    else "DOCX structure or required content is missing"
                ),
                evidence={
                    "paragraph_count": len(document.paragraphs),
                    "table_count": table_count,
                    "mismatches": mismatches,
                },
                locator="docx:body",
                suggested_action=(
                    None
                    if not mismatches
                    else "Regenerate the DOCX from the validated generation spec."
                ),
            ),
        )


class XlsxValidator:
    name = "xlsx_structure"

    def supports(self, file_format: SupportedFormat) -> bool:
        return file_format is SupportedFormat.XLSX

    def validate(self, context: ValidationContext) -> tuple[ValidationCheck, ...]:
        try:
            workbook = load_workbook(_path(context), read_only=False, data_only=False)
        except Exception as exc:
            return (_structure_failure(self.name, "XLSX", exc),)
        try:
            formula_count = 0
            chart_count = 0
            text_values: list[str] = []
            for worksheet in workbook.worksheets:
                chart_count += len(cast("Any", worksheet)._charts)
                for row in worksheet.iter_rows():
                    for cell in row:
                        value = cell.value
                        if isinstance(value, str):
                            text_values.append(value)
                            if cell.data_type == "f" or value.startswith("="):
                                formula_count += 1
            observed = {
                "sheet_count": len(workbook.sheetnames),
                "formula_count": formula_count,
                "chart_count": chart_count,
            }
        finally:
            workbook.close()
        mismatches = _expected_count_mismatches(context.expected, observed)
        contains = _expected_strings(context.expected.get("contains"))
        missing = [value for value in contains if value not in text_values]
        if missing:
            mismatches["missing_text"] = missing
        return (
            _check(
                validator=self.name,
                code="XLSX_STRUCTURE",
                status="failed" if mismatches else "passed",
                summary=(
                    "XLSX sheets, formulas, charts, and required cells were verified"
                    if not mismatches
                    else "XLSX structure does not match the expected assertions"
                ),
                evidence={**observed, "mismatches": mismatches},
                locator="xlsx:workbook",
                suggested_action=(
                    None
                    if not mismatches
                    else "Regenerate the workbook and recheck formulas and chart references."
                ),
            ),
        )


class PptxValidator:
    name = "pptx_structure"

    def supports(self, file_format: SupportedFormat) -> bool:
        return file_format is SupportedFormat.PPTX

    def validate(self, context: ValidationContext) -> tuple[ValidationCheck, ...]:
        try:
            presentation = Presentation(str(_path(context)))
        except Exception as exc:
            return (_structure_failure(self.name, "PPTX", exc),)
        slide_count = len(presentation.slides)
        shape_count = sum(len(slide.shapes) for slide in presentation.slides)
        observed = {"slide_count": slide_count, "shape_count": shape_count}
        mismatches = _expected_count_mismatches(context.expected, observed)
        minimum_shapes = _expected_int(context.expected.get("minimum_shape_count"))
        if minimum_shapes is not None and shape_count < minimum_shapes:
            mismatches["minimum_shape_count"] = {
                "expected": minimum_shapes,
                "observed": shape_count,
            }
        formatting_mismatches = _pptx_formatting_mismatches(
            presentation,
            context.expected.get("formatting"),
        )
        if formatting_mismatches:
            mismatches["formatting"] = formatting_mismatches
        theme_mismatches = _pptx_theme_color_mismatches(
            _path(context),
            context.expected.get("theme_colors"),
        )
        if theme_mismatches:
            mismatches["theme_colors"] = theme_mismatches
        code = (
            "PPTX_FORMAT_MISMATCH"
            if set(mismatches) == {"formatting"}
            else "PPTX_STRUCTURE"
        )
        return (
            _check(
                validator=self.name,
                code=code,
                status="failed" if mismatches else "passed",
                summary=(
                    "PPTX slide and shape counts were verified"
                    if not mismatches
                    else "PPTX structure does not match the expected assertions"
                ),
                evidence={**observed, "mismatches": mismatches},
                locator="pptx:presentation",
                suggested_action=(
                    None
                    if not mismatches
                    else "Regenerate the presentation from the validated slide structure."
                ),
            ),
        )


class OfficeVisualValidator:
    name = "office_visual"

    def __init__(
        self,
        office_gate: Any | None,
        gateway: ModelGateway,
    ) -> None:
        self._office_gate = office_gate
        self._gateway = gateway

    def supports(self, file_format: SupportedFormat) -> bool:
        return file_format in {SupportedFormat.DOCX, SupportedFormat.PPTX}

    def validate(self, context: ValidationContext) -> tuple[ValidationCheck, ...]:
        if self._office_gate is None:
            return (_visual_unavailable("Office rendering gate is unavailable"),)
        workspace_root = context.workspace_root or context.path.parent
        try:
            page_numbers, review = self._inspect(context.path, workspace_root)
        except Exception as exc:
            return (
                _visual_unavailable(
                    f"Office visual validation could not run: {type(exc).__name__}",
                ),
            )

        baseline_issues: list[OfficeVisualIssue] = []
        baseline_pages: list[int] = []
        baseline_unavailable = False
        if (
            context.source_path is not None
            and context.source_path.is_file()
            and context.source_path.resolve() != context.path.resolve()
        ):
            try:
                baseline_pages, baseline = self._inspect(
                    context.source_path,
                    workspace_root,
                )
                baseline_issues = baseline.issues
            except Exception:
                baseline_unavailable = True
        baseline_signatures = {
            _visual_issue_signature(issue) for issue in baseline_issues
        }
        new_issues = [
            issue
            for issue in review.issues
            if _visual_issue_signature(issue) not in baseline_signatures
        ]
        preexisting_issues = [
            issue
            for issue in review.issues
            if _visual_issue_signature(issue) in baseline_signatures
        ]
        if not new_issues:
            if preexisting_issues:
                return (
                    _check(
                        validator=self.name,
                        code="OFFICE_VISUAL_PREEXISTING_ISSUES",
                        status="warning",
                        summary=(
                            "rendered Office pages retain pre-existing visual issues"
                        ),
                        evidence={
                            "sampled_pages": page_numbers,
                            "baseline_pages": baseline_pages,
                            "issues": [
                                issue.model_dump(mode="json")
                                for issue in preexisting_issues
                            ],
                            "baseline_unavailable": baseline_unavailable,
                        },
                        locator="office:visual",
                        suggested_action=(
                            "Review the pre-existing layout issues separately; "
                            "they were not introduced by this edit."
                        ),
                    ),
                )
            return (
                _check(
                    validator=self.name,
                    code="OFFICE_VISUAL_CLEAN",
                    status="passed",
                    summary="rendered Office pages contain no detected visual issues",
                    evidence={"sampled_pages": page_numbers},
                    locator="office:visual",
                ),
            )
        issues = [issue.model_dump(mode="json") for issue in new_issues]
        has_error = any(issue.severity == "error" for issue in new_issues)
        return (
            _check(
                validator=self.name,
                code="OFFICE_VISUAL_ISSUES",
                status="failed" if has_error else "warning",
                summary=(
                    "rendered Office pages contain new blocking visual issues"
                    if has_error
                    else "rendered Office pages contain new visual warnings"
                ),
                evidence={
                    "sampled_pages": page_numbers,
                    "baseline_pages": baseline_pages,
                    "issues": issues,
                    "baseline_unavailable": baseline_unavailable,
                },
                locator="office:visual",
                suggested_action=(
                    "Adjust the affected shapes or paragraphs and regenerate the artifact."
                ),
            ),
        )

    def _inspect(
        self,
        source_path: Path,
        workspace_root: Path,
    ) -> tuple[list[int], OfficeVisualReview]:
        with tempfile.NamedTemporaryFile(
            prefix=".office-visual-",
            suffix=".pdf",
            dir=source_path.parent,
            delete=False,
        ) as handle:
            rendered = Path(handle.name)
        rendered.unlink(missing_ok=True)
        try:
            gate = cast("Any", self._office_gate)
            if source_path.suffix.lower() == ".docx":
                rendered = gate.render_word_to_pdf(
                    source_path,
                    rendered,
                    workspace_root,
                )
            else:
                rendered = gate.render_powerpoint_to_pdf(
                    source_path,
                    rendered,
                    workspace_root,
                )
            page_numbers, images = _sample_rendered_pages(rendered)
            return page_numbers, _run_awaitable(
                self._gateway.vision(
                    images,
                    (
                        "Inspect these rendered Office pages for visible text overflow, "
                        "clipped text, overlapping objects, and objects outside the page. "
                        f"The images are sampled pages {page_numbers}. Report only concrete "
                        "visible issues with the original page number."
                    ),
                    OfficeVisualReview,
                ),
            )
        finally:
            rendered.unlink(missing_ok=True)


class ImageValidator:
    name = "image_properties"

    def supports(self, file_format: SupportedFormat) -> bool:
        return file_format in {
            SupportedFormat.PNG,
            SupportedFormat.JPEG,
            SupportedFormat.WEBP,
        }

    def validate(self, context: ValidationContext) -> tuple[ValidationCheck, ...]:
        try:
            with Image.open(_path(context)) as opened:
                mime_type = Image.MIME.get(opened.format or "")
                frame_count = getattr(opened, "n_frames", 1)
                image = ImageOps.exif_transpose(opened)
                image.load()
                width, height = image.size
                has_alpha = _has_alpha(image)
                image.close()
        except Exception as exc:
            return (_structure_failure(self.name, "image", exc),)
        observed = {
            "mime_type": mime_type,
            "width": width,
            "height": height,
            "has_alpha": has_alpha,
            "frame_count": frame_count,
        }
        mismatches = {
            key: {"expected": value, "observed": observed[key]}
            for key, value in context.expected.items()
            if key in observed and observed[key] != value
        }
        return (
            _check(
                validator=self.name,
                code="IMAGE_PROPERTIES",
                status="failed" if mismatches else "passed",
                summary=(
                    "image MIME, dimensions, frames, and alpha were verified"
                    if not mismatches
                    else "image properties do not match the expected assertions"
                ),
                evidence={**observed, "mismatches": mismatches},
                locator="image:1",
                suggested_action=(
                    None
                    if not mismatches
                    else "Regenerate the image with the expected dimensions and transparency."
                ),
            ),
        )


class TemplateMarkerValidator:
    name = "template_marker_residue"

    def supports(self, file_format: SupportedFormat) -> bool:
        return file_format in {
            SupportedFormat.DOCX,
            SupportedFormat.XLSX,
            SupportedFormat.PPTX,
            SupportedFormat.MD,
            SupportedFormat.TXT,
            SupportedFormat.CSV,
        }

    def validate(self, context: ValidationContext) -> tuple[ValidationCheck, ...]:
        path = _path(context)
        try:
            text = _document_text(path, context.file_format)
        except Exception:
            return ()
        found = [marker for marker in context.template_markers if marker in text]
        if found:
            return (
                _check(
                    validator=self.name,
                    code="TEMPLATE_MARKER_RESIDUE",
                    status="failed",
                    summary="unresolved template markers remain in the output",
                    evidence={"markers": found},
                    locator="document:markers",
                    suggested_action="Resolve every template field before publication.",
                ),
            )
        return (
            _check(
                validator=self.name,
                code="TEMPLATE_MARKERS_CLEAR",
                status="passed",
                summary="no unresolved template markers were found",
                locator="document:markers",
            ),
        )


def register_default_validators() -> tuple[Validator, ...]:
    return (
        FileReopenValidator(),
        TextValidator(),
        CsvValidator(),
        DocxValidator(),
        XlsxValidator(),
        PptxValidator(),
        ImageValidator(),
        TemplateMarkerValidator(),
    )


def _sample_rendered_pages(path: Path) -> tuple[list[int], list[bytes]]:
    page_numbers: list[int] = []
    images: list[bytes] = []
    with pymupdf.open(path) as document:
        count = len(document)
        if count < 1:
            raise ValueError("rendered Office output has no pages")
        if count <= _MAX_VISUAL_SAMPLE_PAGES:
            page_numbers = list(range(1, count + 1))
        else:
            page_numbers = sorted(
                {
                    1 + round(index * (count - 1) / (_MAX_VISUAL_SAMPLE_PAGES - 1))
                    for index in range(_MAX_VISUAL_SAMPLE_PAGES)
                },
            )
        for page_number in page_numbers:
            page = document.load_page(page_number - 1)
            pixmap = page.get_pixmap(
                matrix=pymupdf.Matrix(1.5, 1.5),
                alpha=False,
            )
            images.append(pixmap.tobytes("png"))
    return page_numbers, images


def _visual_issue_signature(issue: OfficeVisualIssue) -> tuple[str, tuple[str, ...]]:
    quoted = tuple(
        match.strip().casefold()
        for pattern in (
            re.findall(r'"([^"]{2,200})"', issue.description),
            re.findall(r"“([^”]{2,200})”", issue.description),
        )
        for match in pattern
    )
    return issue.code.casefold(), quoted


def _run_awaitable(value: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(value)
    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(asyncio.run, value).result()


def _visual_unavailable(summary: str) -> ValidationCheck:
    return _check(
        validator="office_visual",
        code="OFFICE_VISUAL_VALIDATION_UNAVAILABLE",
        status="warning",
        summary=summary,
        evidence={},
        locator="office:visual",
        suggested_action=(
            "Run the task on a host with Microsoft Office and the vision model configured."
        ),
    )


def _check(
    *,
    validator: str,
    code: str,
    status: ValidationStatus,
    summary: str,
    evidence: dict[str, object] | None = None,
    locator: str | None = None,
    suggested_action: str | None = None,
    assertions: tuple[ValidationAssertion, ...] = (),
) -> ValidationCheck:
    severity: ValidationSeverity = (
        "error" if status == "failed" else "warning" if status == "warning" else "info"
    )
    return ValidationCheck(
        validator=validator,
        status=status,
        severity=severity,
        summary=summary,
        code=code,
        evidence=evidence or {},
        locator=locator,
        suggested_action=suggested_action,
        assertions=assertions,
    )


def _structure_failure(
    validator: str,
    label: str,
    error: Exception,
) -> ValidationCheck:
    return _check(
        validator=validator,
        code=f"{label.upper()}_STRUCTURE_INVALID",
        status="failed",
        summary=f"{label} structure cannot be parsed",
        evidence={"error_type": type(error).__name__},
        locator=f"{label.lower()}:1",
        suggested_action="Regenerate the artifact and verify its package structure.",
    )


def _path(context: ValidationContext) -> Path:
    path = context.path.expanduser().resolve()
    if context.workspace_root is not None:
        try:
            path = ensure_within(context.workspace_root, path)
        except PathForbiddenError as exc:
            raise ValueError("validation path is outside the workspace") from exc
    if not path.is_file():
        raise FileNotFoundError(path)
    return path


def _reopen(path: Path, file_format: SupportedFormat) -> None:
    if file_format is SupportedFormat.DOCX:
        document = Document(str(path))
        if not document.paragraphs and not document.tables:
            raise ValueError("empty DOCX")
    elif file_format is SupportedFormat.XLSX:
        workbook = load_workbook(path, read_only=True, data_only=False)
        try:
            if not workbook.sheetnames:
                raise ValueError("empty workbook")
        finally:
            workbook.close()
    elif file_format is SupportedFormat.PPTX:
        presentation = Presentation(str(path))
        if not presentation.slides:
            raise ValueError("empty presentation")
    elif file_format is SupportedFormat.PDF:
        with pymupdf.open(path) as document:
            if int(cast("Any", document).page_count) < 1:
                raise ValueError("empty PDF")
    elif file_format in {SupportedFormat.TXT, SupportedFormat.MD}:
        decode_text(path.read_bytes())
    elif file_format is SupportedFormat.CSV:
        parse_csv_document(path.read_bytes())
    else:
        with Image.open(path) as image:
            image.verify()


def _docx_text(document: Any) -> str:
    values = [paragraph.text for paragraph in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            values.extend(cell.text for cell in row.cells)
    return "\n".join(values)


def _docx_formatting_mismatches(
    document: Any,
    raw_expected: object,
) -> list[dict[str, object]]:
    if not isinstance(raw_expected, list):
        return []
    mismatches: list[dict[str, object]] = []
    for raw_item in cast("list[object]", raw_expected):
        if not isinstance(raw_item, dict):
            continue
        item = cast("dict[str, object]", raw_item)
        locator = item.get("locator")
        if not isinstance(locator, dict):
            continue
        paragraph = _docx_paragraph(
            document,
            cast("dict[str, object]", locator),
        )
        if paragraph is None:
            mismatches.append(
                {
                    "locator": locator,
                    "field": "paragraph",
                    "expected": "existing",
                    "observed": "missing",
                },
            )
            continue
        paragraph_format = paragraph.paragraph_format
        paragraph_values = {
            "style_name": (
                paragraph.style.name if paragraph.style is not None else None
            ),
            "alignment": (
                paragraph.alignment.name if paragraph.alignment is not None else None
            ),
            "line_spacing": paragraph_format.line_spacing,
            "space_before_pt": _pt_value(paragraph_format.space_before),
            "space_after_pt": _pt_value(paragraph_format.space_after),
            "first_line_indent_pt": _pt_value(paragraph_format.first_line_indent),
            "left_indent_pt": _pt_value(paragraph_format.left_indent),
            "right_indent_pt": _pt_value(paragraph_format.right_indent),
            "page_break_before": paragraph_format.page_break_before,
        }
        for name, expected_value in item.items():
            if name == "locator":
                continue
            expected_compare = _format_comparison_value(name, expected_value)
            if name in paragraph_values:
                observed = paragraph_values[name]
            else:
                observed_values = [
                    _word_run_value(run, name, expected_value)
                    for run in paragraph.runs
                ]
                if not observed_values:
                    observed = None
                elif all(
                    _format_comparison_value(name, value) == expected_compare
                    for value in observed_values
                ):
                    continue
                else:
                    observed = observed_values
            if _format_comparison_value(name, observed) != expected_compare:
                mismatches.append(
                    {
                        "locator": locator,
                        "field": name,
                        "expected": expected_value,
                        "observed": observed,
                    },
                )
    return mismatches


def _docx_paragraph(
    document: Any,
    locator: dict[str, object],
) -> Any | None:
    part = str(locator.get("part", "body"))
    paragraph_index = locator.get("paragraph_index")
    if not isinstance(paragraph_index, int):
        return None
    if part == "body":
        paragraphs = document.paragraphs
    else:
        section_index = locator.get("section_index")
        if not isinstance(section_index, int):
            return None
        try:
            section = document.sections[section_index]
        except IndexError:
            return None
        if part == "header":
            paragraphs = section.header.paragraphs
        elif part == "footer":
            paragraphs = section.footer.paragraphs
        else:
            return None
    try:
        return paragraphs[paragraph_index]
    except IndexError:
        return None


def _docx_margin_mismatches(
    document: Any,
    raw_expected: object,
) -> list[dict[str, object]]:
    if not isinstance(raw_expected, list):
        return []
    mismatches: list[dict[str, object]] = []
    attributes = {
        "top": "top_margin",
        "right": "right_margin",
        "bottom": "bottom_margin",
        "left": "left_margin",
    }
    for raw_item in cast("list[object]", raw_expected):
        if not isinstance(raw_item, dict):
            continue
        item = cast("dict[str, object]", raw_item)
        section_index = item.get("section_index")
        margins = item.get("margins_pt")
        if not isinstance(section_index, int) or not isinstance(margins, dict):
            continue
        try:
            section = document.sections[section_index]
        except IndexError:
            mismatches.append(
                {
                    "section_index": section_index,
                    "field": "section",
                    "expected": "existing",
                    "observed": "missing",
                },
            )
            continue
        for name, expected_value in cast("dict[object, object]", margins).items():
            attribute = attributes.get(str(name))
            if attribute is None:
                continue
            observed = _pt_value(getattr(section, attribute))
            if observed != expected_value:
                mismatches.append(
                    {
                        "section_index": section_index,
                        "field": str(name),
                        "expected": expected_value,
                        "observed": observed,
                    },
                )
    return mismatches


def _word_run_value(run: Any, name: str, expected_value: object) -> object:
    if name == "font_name":
        return run.font.name
    if name == "font_size_pt":
        return _pt_value(run.font.size)
    if name == "font_color":
        color = run.font.color
        return str(color.rgb) if color is not None and color.rgb is not None else None
    if name == "bold":
        return run.bold
    if name == "italic":
        return run.italic
    if name == "underline":
        return run.underline
    del expected_value
    return None


def _format_comparison_value(name: str, value: object) -> object:
    if name == "alignment" and isinstance(value, str):
        return value.casefold()
    if name == "font_color" and isinstance(value, str):
        return value.upper()
    return value


def _pptx_formatting_mismatches(
    presentation: Any,
    raw_expected: object,
) -> list[dict[str, object]]:
    if not isinstance(raw_expected, list):
        return []
    mismatches: list[dict[str, object]] = []
    for raw_item in cast("list[object]", raw_expected):
        if not isinstance(raw_item, dict):
            continue
        item = cast("dict[str, object]", raw_item)
        slide_index = item.get("slide_index")
        shape_id = item.get("shape_id")
        if not isinstance(slide_index, int) or not isinstance(shape_id, int):
            continue
        try:
            slide = presentation.slides[slide_index]
        except IndexError:
            mismatches.append(
                {
                    "slide_index": slide_index,
                    "shape_id": shape_id,
                    "field": "slide",
                    "expected": "existing",
                    "observed": "missing",
                },
            )
            continue
        shape = _find_ppt_shape(slide.shapes, shape_id)
        if shape is None:
            mismatches.append(
                {
                    "slide_index": slide_index,
                    "shape_id": shape_id,
                    "field": "shape",
                    "expected": "existing",
                    "observed": "missing",
                },
            )
            continue
        text_frames = _ppt_text_frames(shape, item)
        paragraphs = [
            paragraph
            for text_frame in text_frames
            for paragraph in text_frame.paragraphs
        ]
        runs = [
            run
            for paragraph in paragraphs
            for run in paragraph.runs
        ]
        for name, expected_value in item.items():
            if name in {
                "slide_index",
                "shape_id",
                "table_row",
                "table_column",
            }:
                continue
            expected_compare = _format_comparison_value(name, expected_value)
            if name in {
                "alignment",
                "space_before_pt",
                "space_after_pt",
                "line_spacing",
            }:
                observed_values = [
                    _ppt_paragraph_value(paragraph, name)
                    for paragraph in paragraphs
                ]
            else:
                observed_values = [
                    _ppt_run_value(run, name)
                    for run in runs
                ]
            if observed_values and all(
                _format_comparison_value(name, value) == expected_compare
                for value in observed_values
            ):
                continue
            mismatches.append(
                {
                    "slide_index": slide_index,
                    "shape_id": shape_id,
                    "field": name,
                    "expected": expected_value,
                    "observed": observed_values,
                },
            )
    return mismatches


def _find_ppt_shape(shapes: Any, shape_id: int) -> Any | None:
    for shape in shapes:
        if int(shape.shape_id) == shape_id:
            return shape
        nested = getattr(shape, "shapes", None)
        if nested is not None:
            found = _find_ppt_shape(nested, shape_id)
            if found is not None:
                return found
    return None


def _ppt_text_frames(shape: Any, expected: dict[str, object]) -> list[Any]:
    if getattr(shape, "has_text_frame", False):
        return [shape.text_frame]
    if not getattr(shape, "has_table", False):
        return []
    row = expected.get("table_row")
    column = expected.get("table_column")
    if isinstance(row, int) and isinstance(column, int):
        try:
            return [shape.table.cell(row, column).text_frame]
        except IndexError:
            return []
    return [
        cell.text_frame
        for table_row in shape.table.rows
        for cell in table_row.cells
    ]


def _ppt_run_value(run: Any, name: str) -> object:
    if name == "font_name":
        return run.font.name
    if name == "font_size_pt":
        return _pt_value(run.font.size)
    if name == "font_color":
        color = run.font.color
        return str(color.rgb) if color is not None and color.rgb is not None else None
    if name == "bold":
        return run.font.bold
    if name == "italic":
        return run.font.italic
    return None


def _ppt_paragraph_value(paragraph: Any, name: str) -> object:
    if name == "alignment":
        return paragraph.alignment.name if paragraph.alignment is not None else None
    if name == "space_before_pt":
        return _pt_value(paragraph.space_before)
    if name == "space_after_pt":
        return _pt_value(paragraph.space_after)
    if name == "line_spacing":
        return paragraph.line_spacing
    return None


def _pptx_theme_color_mismatches(
    path: Path,
    raw_expected: object,
) -> dict[str, dict[str, object]]:
    if not isinstance(raw_expected, dict):
        return {}
    expected = {
        str(name): str(value).upper()
        for name, value in cast("dict[object, object]", raw_expected).items()
    }
    observed: dict[str, str] = {}
    with zipfile.ZipFile(path) as archive:
        theme_names = sorted(
            name
            for name in archive.namelist()
            if name.startswith("ppt/theme/theme") and name.endswith(".xml")
        )
        if theme_names:
            source = archive.read(theme_names[0]).decode("utf-8", errors="ignore")
            for name in expected:
                match = re.search(
                    rf"<a:{re.escape(name)}>.*?<a:srgbClr val=\"([0-9A-Fa-f]{{6}})\"",
                    source,
                    flags=re.DOTALL,
                )
                if match is not None:
                    observed[name] = match.group(1).upper()
    return {
        name: {"expected": value, "observed": observed.get(name)}
        for name, value in expected.items()
        if observed.get(name) != value
    }


def _pt_value(value: object) -> float | None:
    points = getattr(value, "pt", None)
    return float(points) if isinstance(points, (int, float)) else None


def _document_text(path: Path, file_format: SupportedFormat) -> str:
    if file_format in {SupportedFormat.DOCX, SupportedFormat.XLSX, SupportedFormat.PPTX}:
        chunks: list[str] = []
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                if name.endswith(".xml") and name.startswith(("word/", "xl/", "ppt/")):
                    chunks.append(archive.read(name).decode("utf-8", errors="ignore"))
        return "\n".join(chunks)
    return decode_text(path.read_bytes()).text


def _has_alpha(image: Image.Image) -> bool:
    if image.mode in {"RGBA", "LA"} or "transparency" in image.info:
        rgba = image.convert("RGBA")
        try:
            minimum = rgba.getchannel("A").getextrema()[0]
            return isinstance(minimum, int) and minimum < 255
        finally:
            rgba.close()
    return False


def _expected_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _expected_strings(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    items = cast("list[object]", value)
    return [item for item in items if isinstance(item, str)]


def _expected_count_mismatches(
    expected: dict[str, object],
    observed: dict[str, int],
) -> dict[str, object]:
    mismatches: dict[str, object] = {}
    for key in ("sheet_count", "formula_count", "chart_count", "slide_count"):
        expected_value = _expected_int(expected.get(key))
        if expected_value is not None and expected_value != observed.get(key):
            mismatches[key] = {
                "expected": expected_value,
                "observed": observed.get(key),
            }
    return mismatches
