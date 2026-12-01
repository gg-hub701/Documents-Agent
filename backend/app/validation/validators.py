from __future__ import annotations

import re
import zipfile
from pathlib import Path
from typing import Any, cast

import pymupdf
from docx import Document
from openpyxl import load_workbook
from PIL import Image, ImageOps
from pptx import Presentation

from app.api.schemas.uploads import SupportedFormat
from app.documents.tables.csv_adapter import CsvDialectUncertainError, parse_csv_document
from app.documents.text.decoder import TextDecodingError, decode_text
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
_FENCED_BLOCK = re.compile(r"(?ms)^```[^\n]*\r?\n.*?^```[ \t]*\r?$")
_RAW_HTML_TAGS = re.compile(
    r"(?i)<\s*/?\s*(script|iframe|object|embed|form|link|meta|style|base)\b",
)
_EVENT_HANDLER = re.compile(r"(?i)\son[a-z]{3,}\s*=\s*[\"']")
_DANGEROUS_SCHEME = re.compile(r"(?i)\b(javascript|vbscript|data):")
_EXTERNAL_IMAGE = re.compile(r"(?i)!\[[^\]]*\]\(\s*(?:https?:)?//")
_RELATIONSHIP_ELEMENT = re.compile(r"<Relationship\b[^>]*>")
_TARGET_ATTRIBUTE = re.compile(r'Target="([^"]*)"')
_MACRO_PARTS = ("vbaproject.bin",)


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
        status: ValidationStatus = "failed" if mismatches else "passed"
        return (
            _check(
                validator=self.name,
                code="DOCX_STRUCTURE",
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
        return (
            _check(
                validator=self.name,
                code="PPTX_STRUCTURE",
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


class MarkdownSafetyValidator:
    name = "markdown_safety"

    def supports(self, file_format: SupportedFormat) -> bool:
        return file_format is SupportedFormat.MD

    def validate(self, context: ValidationContext) -> tuple[ValidationCheck, ...]:
        try:
            text = decode_text(_path(context).read_bytes()).text
        except (OSError, TextDecodingError):
            return ()
        body = _FENCED_BLOCK.sub("", text)
        findings: list[dict[str, object]] = []
        for kind, pattern in (
            ("raw_html", _RAW_HTML_TAGS),
            ("event_handler", _EVENT_HANDLER),
            ("dangerous_scheme", _DANGEROUS_SCHEME),
        ):
            for match in pattern.finditer(body):
                findings.append(
                    {
                        "kind": kind,
                        "line": body.count("\n", 0, match.start()) + 1,
                        "snippet": body[match.start() : match.end()][:80],
                    },
                )
        external_images = [
            {
                "line": body.count("\n", 0, match.start()) + 1,
                "snippet": body[match.start() : match.end()][:80],
            }
            for match in _EXTERNAL_IMAGE.finditer(body)
        ]
        checks: list[ValidationCheck] = []
        if findings:
            first_line = findings[0]["line"]
            checks.append(
                _check(
                    validator=self.name,
                    code="MARKDOWN_UNSAFE_CONTENT",
                    status="failed",
                    summary="Markdown contains raw HTML, event handlers, or script schemes",
                    evidence={"findings": tuple(findings)},
                    locator=f"line:{first_line}",
                    suggested_action=(
                        "Remove raw HTML, event handlers, and script schemes; "
                        "keep Markdown within the supported whitelist."
                    ),
                ),
            )
        else:
            checks.append(
                _check(
                    validator=self.name,
                    code="MARKDOWN_SAFE",
                    status="passed",
                    summary="Markdown contains no raw HTML, event handlers, or script schemes",
                    evidence={"finding_count": 0},
                ),
            )
        if external_images:
            checks.append(
                _check(
                    validator=self.name,
                    code="MARKDOWN_EXTERNAL_RESOURCE",
                    status="warning",
                    summary="Markdown references external images",
                    evidence={"images": tuple(external_images)},
                    locator=f"line:{external_images[0]['line']}",
                    suggested_action=(
                        "Replace external image references with workspace artifacts "
                        "before previewing."
                    ),
                ),
            )
        return tuple(checks)


class PackageSafetyValidator:
    name = "package_safety"

    def supports(self, file_format: SupportedFormat) -> bool:
        return file_format in {
            SupportedFormat.DOCX,
            SupportedFormat.XLSX,
            SupportedFormat.PPTX,
        }

    def validate(self, context: ValidationContext) -> tuple[ValidationCheck, ...]:
        path = _path(context)
        try:
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
                external: list[dict[str, object]] = []
                for name in names:
                    if not name.endswith(".rels"):
                        continue
                    part = archive.read(name).decode("utf-8", errors="ignore")
                    for element in _RELATIONSHIP_ELEMENT.findall(part):
                        if 'TargetMode="External"' not in element:
                            continue
                        target = _TARGET_ATTRIBUTE.search(element)
                        external.append(
                            {
                                "part": name,
                                "target": target.group(1) if target else "",
                            },
                        )
        except (OSError, zipfile.BadZipFile):
            return ()
        macros = [name for name in names if name.lower().endswith(_MACRO_PARTS)]
        checks: list[ValidationCheck] = []
        if macros:
            checks.append(
                _check(
                    validator=self.name,
                    code="PACKAGE_MACRO_PRESENT",
                    status="failed",
                    summary="output package contains macro parts",
                    evidence={"parts": tuple(macros)},
                    locator=f"part:{macros[0]}",
                    suggested_action="Regenerate the package without macros.",
                ),
            )
        else:
            checks.append(
                _check(
                    validator=self.name,
                    code="PACKAGE_NO_MACRO",
                    status="passed",
                    summary="output package contains no macro parts",
                    evidence={"part_count": len(names)},
                ),
            )
        if external:
            checks.append(
                _check(
                    validator=self.name,
                    code="PACKAGE_EXTERNAL_RELATION",
                    status="warning",
                    summary="output package contains external relationships",
                    evidence={"relations": tuple(external)},
                    locator=f"part:{external[0]['part']}",
                    suggested_action=(
                        "Replace external relationships with local package resources "
                        "before publication."
                    ),
                ),
            )
        return tuple(checks)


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
        MarkdownSafetyValidator(),
        PackageSafetyValidator(),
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
