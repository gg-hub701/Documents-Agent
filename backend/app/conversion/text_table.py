from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from markdown_it import MarkdownIt
from openpyxl import Workbook, load_workbook

from app.api.schemas.uploads import SupportedFormat
from app.conversion.engine import ConversionRequest, ConversionResult, sha256_file
from app.conversion.registry import ConversionSpec
from app.documents.tables.csv_adapter import (
    CsvDialectInfo,
    CsvDocument,
    CsvRecord,
    parse_csv_document,
)
from app.documents.tables.csv_transform import write_csv_document
from app.documents.text.decoder import DecodedText, decode_text

_INVALID_FILE_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


@dataclass(frozen=True, slots=True)
class CsvSheetExport:
    path: Path
    label: str
    warnings: tuple[str, ...] = ()


def convert_text_table(
    request: ConversionRequest,
    *,
    spec: ConversionSpec,
) -> ConversionResult:
    source = request.source_path.resolve()
    output = request.output_path.resolve()
    source_format = request.resolved_source_format()
    target_format = request.resolved_target_format()
    if (source_format, target_format) == (SupportedFormat.CSV, SupportedFormat.XLSX):
        warnings = _csv_to_xlsx(source, output)
    elif (source_format, target_format) == (SupportedFormat.XLSX, SupportedFormat.CSV):
        warnings = _xlsx_to_csv(source, output)
    elif (source_format, target_format) == (SupportedFormat.TXT, SupportedFormat.MD):
        warnings = _txt_to_markdown(source, output)
    elif (source_format, target_format) == (SupportedFormat.MD, SupportedFormat.TXT):
        warnings = _markdown_to_txt(source, output)
    else:
        raise NotImplementedError(spec.key.label)
    return ConversionResult(
        output_path=output,
        source_hash=sha256_file(source),
        output_hash=sha256_file(output),
        fidelity=spec.fidelity,
        warnings=warnings,
        outputs=(output,),
    )


def export_xlsx_sheets_to_csv(
    source: Path,
    output_dir: Path,
) -> tuple[CsvSheetExport, ...]:
    """Export every worksheet in a workbook to its own CSV file."""

    source_hash = sha256_file(source)
    output_dir.mkdir(parents=True, exist_ok=True)
    workbook = load_workbook(source, data_only=False, read_only=True)
    outputs: list[CsvSheetExport] = []
    used_names: set[str] = set()
    try:
        for worksheet in workbook.worksheets:
            label = _unique_sheet_file_name(worksheet.title, used_names)
            output = output_dir / label
            rows = list(worksheet.iter_rows(values_only=True))
            nonempty = [
                row
                for row in rows
                if any(value is not None for value in row)
            ]
            warnings: tuple[str, ...] = ()
            if not nonempty:
                with output.open("xb") as destination:
                    destination.write(b'""\n')
                warnings = (f"EMPTY_SHEET:{worksheet.title}",)
            else:
                width = max(len(row) for row in nonempty)
                normalized = [
                    [*(_cell_text(value) for value in row), *([""] * (width - len(row)))]
                    for row in nonempty
                ]
                header = normalized[0]
                records = tuple(
                    CsvRecord(
                        values=tuple(row),
                        line_start=index + 2,
                        line_end=index + 2,
                    )
                    for index, row in enumerate(normalized[1:])
                )
                document = CsvDocument(
                    decoded=DecodedText(
                        text="",
                        encoding="utf-8",
                        confidence=1.0,
                        has_bom=False,
                        requires_confirmation=False,
                    ),
                    dialect=CsvDialectInfo(
                        delimiter=",",
                        quotechar=chr(34),
                        has_header=True,
                    ),
                    column_names=tuple(header),
                    records=records,
                )
                serialized = write_csv_document(
                    document,
                    output,
                    escape_formulas=True,
                )
                if any(
                    isinstance(value, str) and value.startswith("=")
                    for row in nonempty
                    for value in row
                ):
                    warnings = ("XLSX_FORMULAS_SERIALIZED_AS_TEXT",)
                warnings = (*warnings, *serialized.warnings)
            outputs.append(
                CsvSheetExport(
                    path=output,
                    label=label,
                    warnings=tuple(dict.fromkeys(warnings)),
                ),
            )
    finally:
        workbook.close()
    if sha256_file(source) != source_hash:
        for item in outputs:
            item.path.unlink(missing_ok=True)
        raise RuntimeError("XLSX source changed during conversion")
    return tuple(outputs)


def _unique_sheet_file_name(title: str, used_names: set[str]) -> str:
    stem = _INVALID_FILE_CHARS.sub("_", title).strip(" .")
    if not stem:
        stem = "sheet"
    candidate = f"{stem}.csv"
    index = 2
    while candidate.casefold() in used_names:
        candidate = f"{stem}-{index}.csv"
        index += 1
    used_names.add(candidate.casefold())
    return candidate


def _csv_to_xlsx(source: Path, output: Path) -> tuple[str, ...]:
    document = parse_csv_document(source.read_bytes())
    workbook = Workbook()
    sheet = workbook.active
    if sheet is None:
        raise RuntimeError("XLSX workbook has no active sheet")
    sheet.title = "Data"
    sheet.append(list(document.column_names))
    for record in document.records:
        sheet.append(list(record.values))
    workbook.save(output)
    return ("CSV_TYPES_INFERRED_AS_TEXT",)


def _xlsx_to_csv(source: Path, output: Path) -> tuple[str, ...]:
    workbook = load_workbook(source, data_only=False, read_only=True)
    sheet = workbook.active
    if sheet is None:
        raise RuntimeError("XLSX workbook has no active sheet")
    rows = [list(row) for row in sheet.iter_rows(values_only=True)]
    workbook.close()
    nonempty = [row for row in rows if any(value is not None for value in row)]
    if not nonempty:
        raise ValueError("XLSX workbook has no data")
    header = [_cell_text(value) for value in nonempty[0]]
    records = tuple(
        CsvRecord(
            values=tuple(_cell_text(value) for value in row),
            line_start=index + 2,
            line_end=index + 2,
        )
        for index, row in enumerate(nonempty[1:])
    )
    document = CsvDocument(
        decoded=DecodedText(
            text="",
            encoding="utf-8",
            confidence=1.0,
            has_bom=False,
            requires_confirmation=False,
        ),
        dialect=CsvDialectInfo(delimiter=",", quotechar=chr(34), has_header=True),
        column_names=tuple(header),
        records=records,
    )
    write_csv_document(document, output, escape_formulas=True)
    has_formula = any(
        isinstance(value, str) and value.startswith("=") for row in nonempty for value in row
    )
    return ("XLSX_FORMULAS_SERIALIZED_AS_TEXT",) if has_formula else ()


def _txt_to_markdown(source: Path, output: Path) -> tuple[str, ...]:
    decoded = decode_text(source.read_bytes())
    _write_text(output, decoded.text)
    return ("MARKDOWN_STRUCTURE_NOT_INFERRED",)


def _markdown_to_txt(source: Path, output: Path) -> tuple[str, ...]:
    decoded = decode_text(source.read_bytes())
    parser = MarkdownIt("commonmark")
    tokens = parser.parse(decoded.text)
    lines: list[str] = []
    for token in tokens:
        if token.type == "inline" and token.children is not None:
            text = "".join(
                child.content
                if child.type in {"text", "code_inline"}
                else "\n"
                if child.type == "softbreak"
                else ""
                for child in token.children
            )
            if text.strip():
                lines.append(text)
        elif token.type in {"fence", "code_block", "html_block"} and token.content.strip():
            lines.append(token.content.rstrip())
    _write_text(output, "\n".join(lines).rstrip() + "\n")
    return ("MARKDOWN_FORMATTING_LOST",)


def _write_text(path: Path, text: str) -> None:
    with path.open("xb") as destination:
        destination.write(text.encode("utf-8"))


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)
