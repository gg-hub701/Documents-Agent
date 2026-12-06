# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportAttributeAccessIssue=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false
"""Deterministic XLSX transforms with formula and chart verification."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from collections import defaultdict
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

import openpyxl
from openpyxl.chart import BarChart, LineChart, PieChart, Reference
from openpyxl.utils import column_index_from_string
from openpyxl.worksheet.worksheet import Worksheet
from pydantic import BaseModel, ConfigDict, Field

from app.documents.excel.reader import read_excel_snapshot
from app.documents.snapshot import DocumentToolError
from app.infrastructure.office.gate import OfficeComGate
from app.infrastructure.paths import PathForbiddenError, ensure_within

ExcelOperationName = Literal[
    "clean_whitespace",
    "drop_duplicates",
    "fill_missing",
    "filter_rows",
    "sort_rows",
    "group_summary",
    "add_bar_chart",
    "add_line_chart",
    "add_pie_chart",
    "convert_column_type",
    "fill_formula",
]
ExcelFilterOperator = Literal["eq", "ne", "contains", "gt", "ge", "lt", "le"]
ExcelAggregation = Literal["sum", "count", "mean", "min", "max"]
ExcelTargetType = Literal["text", "integer", "number", "date", "boolean"]
ExcelRecalculator = Callable[[Path, Path], None]

_CELL_REFERENCE = re.compile(
    r"^'?(?P<sheet>[^'!]+)'?!\$?(?P<start_col>[A-Z]+)\$?(?P<start_row>\d+)"
    r"(?::\$?(?P<end_col>[A-Z]+)\$?(?P<end_row>\d+))?$",
)
_AGGREGATION_SUFFIXES = frozenset({"sum", "count", "mean", "min", "max"})


class ExcelTransformError(DocumentToolError):
    """Raised when an Excel operation cannot be completed safely."""


class ExcelOperation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation: ExcelOperationName
    sheet: str
    columns: list[str] = Field(default_factory=list[str])
    column: str | None = None
    value: Any = None
    operator: ExcelFilterOperator | None = None
    ascending: list[bool] = Field(default_factory=list[bool])
    group_by: list[str] = Field(default_factory=list[str])
    aggregations: dict[str, list[ExcelAggregation]] = Field(
        default_factory=dict[str, list[ExcelAggregation]],
    )
    output_sheet: str | None = None
    title: str | None = None
    category_column: str | None = None
    value_columns: list[str] = Field(default_factory=list[str])
    anchor: str = "A1"
    target_type: ExcelTargetType | None = None
    formula: str | None = None
    start_row: int = Field(default=2, ge=2)


class ExcelTransformPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operations: list[ExcelOperation] = Field(min_length=1, max_length=100)
    expected_cells: dict[str, Any] = Field(default_factory=dict[str, Any])


class ExcelTransformResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    output_hash: str
    change_count: int
    formula_cache_verified: bool
    warnings: list[str] = Field(default_factory=list[str])


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_paths(
    source_path: str | Path,
    output_path: str | Path,
    workspace_root: str | Path,
) -> tuple[Path, Path]:
    root = Path(workspace_root).expanduser().resolve()
    try:
        source = ensure_within(root, Path(source_path))
        output = ensure_within(root, Path(output_path))
    except PathForbiddenError as exc:
        raise ExcelTransformError("PATH_FORBIDDEN", str(exc)) from exc
    if source == output:
        raise ExcelTransformError(
            "OUTPUT_OVERWRITES_SOURCE",
            "Excel output must be a new file",
        )
    if source.suffix.lower() != ".xlsx" or output.suffix.lower() != ".xlsx":
        raise ExcelTransformError(
            "UNSUPPORTED_FORMAT",
            "Excel transforms require .xlsx files",
        )
    if not source.is_file():
        raise ExcelTransformError("FILE_NOT_FOUND", "Source XLSX does not exist")
    if output.exists():
        raise ExcelTransformError("OUTPUT_EXISTS", "Output already exists")
    return source, output


def _worksheet(workbook: openpyxl.Workbook, name: str) -> Worksheet:
    try:
        return workbook[name]
    except KeyError as exc:
        raise ExcelTransformError(
            "SHEET_NOT_FOUND",
            f"Worksheet does not exist: {name}",
        ) from exc


def _row_transform_target(
    workbook: openpyxl.Workbook,
    operation: ExcelOperation,
) -> Worksheet:
    source = _worksheet(workbook, operation.sheet)
    if operation.output_sheet is None:
        return source
    if operation.output_sheet == operation.sheet:
        raise ExcelTransformError(
            "INVALID_OPERATION",
            f"{operation.operation} output_sheet must differ from sheet",
        )
    if operation.output_sheet in workbook.sheetnames:
        raise ExcelTransformError(
            "SHEET_EXISTS",
            f"Output worksheet already exists: {operation.output_sheet}",
        )
    target = workbook.copy_worksheet(source)
    target.title = operation.output_sheet
    return target


def _header_map(worksheet: Worksheet) -> dict[str, int]:
    headers: dict[str, int] = {}
    for cell in worksheet[1]:
        if cell.value is None or str(cell.value).strip() == "":
            continue
        name = str(cell.value).strip()
        if name in headers:
            raise ExcelTransformError(
                "DUPLICATE_HEADER",
                f"Duplicate worksheet header: {name}",
            )
        headers[name] = cell.column
    return headers


def _required_column(headers: dict[str, int], name: str) -> int:
    try:
        return headers[name]
    except KeyError as exc:
        raise ExcelTransformError(
            "COLUMN_NOT_FOUND",
            f"Worksheet column does not exist: {name}",
        ) from exc


def _chart_column(headers: dict[str, int], name: str) -> int:
    try:
        return headers[name]
    except KeyError:
        base, separator, suffix = name.rpartition("_")
        if separator and suffix in _AGGREGATION_SUFFIXES and base in headers:
            return headers[base]
        candidates = [
            header
            for header in headers
            if header.rpartition("_")[0] == name
            and header.rpartition("_")[2] in _AGGREGATION_SUFFIXES
        ]
        if len(candidates) == 1:
            return headers[candidates[0]]
        raise ExcelTransformError(
            "COLUMN_NOT_FOUND",
            f"Worksheet column does not exist: {name}",
        ) from None


def _reject_formula_rows(operation: ExcelOperation, worksheet: Worksheet) -> None:
    workbook = worksheet.parent
    has_formulas = any(
        cell.data_type == "f"
        for candidate in workbook.worksheets
        for row in candidate.iter_rows()
        for cell in row
    )
    has_charts = any(
        bool(getattr(candidate, "_charts", []))
        for candidate in workbook.worksheets
    ) or bool(workbook.chartsheets)
    has_defined_names = bool(workbook.defined_names) or any(
        bool(candidate.defined_names)
        for candidate in workbook.worksheets
    )
    if has_formulas or has_charts or has_defined_names:
        raise ExcelTransformError(
            "EXCEL_FORMULA_ROW_TRANSFORM_UNSAFE",
            (
                f"{operation.operation} cannot safely move rows while the workbook "
                "contains formulas, charts, or defined names"
            ),
        )


def _clean_whitespace(worksheet: Worksheet) -> None:
    for row in worksheet.iter_rows():
        for cell in row:
            if isinstance(cell.value, str):
                cell.value = cell.value.strip()


def _drop_duplicates(worksheet: Worksheet, columns: list[str]) -> None:
    if not columns:
        raise ExcelTransformError(
            "INVALID_OPERATION",
            "drop_duplicates requires columns",
        )
    headers = _header_map(worksheet)
    indices = [_required_column(headers, column) for column in columns]
    seen: set[tuple[Any, ...]] = set()
    delete_rows: list[int] = []
    for row_index in range(2, worksheet.max_row + 1):
        key = tuple(worksheet.cell(row_index, index).value for index in indices)
        if key in seen:
            delete_rows.append(row_index)
            continue
        seen.add(key)
    for row_index in reversed(delete_rows):
        worksheet.delete_rows(row_index, 1)


def _fill_missing(
    worksheet: Worksheet,
    columns: list[str],
    column: str | None,
    value: Any,
) -> None:
    names = [column] if column is not None else columns
    if not names:
        raise ExcelTransformError(
            "INVALID_OPERATION",
            "fill_missing requires column or columns",
        )
    headers = _header_map(worksheet)
    for name in dict.fromkeys(names):
        index = _required_column(headers, name)
        for row_index in range(2, worksheet.max_row + 1):
            cell = worksheet.cell(row_index, index)
            if cell.value is None or (
                isinstance(cell.value, str) and cell.value.strip() == ""
            ):
                cell.value = value


def _matches(actual: Any, operator: ExcelFilterOperator, expected: Any) -> bool:
    if operator == "eq":
        return actual == expected
    if operator == "ne":
        return actual != expected
    if operator == "contains":
        return str(expected) in str(actual)
    try:
        left = float(actual)
        right = float(expected)
    except (TypeError, ValueError):
        return False
    if operator == "gt":
        return left > right
    if operator == "ge":
        return left >= right
    if operator == "lt":
        return left < right
    if operator == "le":
        return left <= right
    return False


def _filter_rows(operation: ExcelOperation, worksheet: Worksheet) -> None:
    if operation.column is None or operation.operator is None:
        raise ExcelTransformError(
            "INVALID_OPERATION",
            "filter_rows requires column and operator",
        )
    index = _required_column(_header_map(worksheet), operation.column)
    row_index = 2
    while row_index <= worksheet.max_row:
        actual = worksheet.cell(row_index, index).value
        if not _matches(actual, operation.operator, operation.value):
            worksheet.delete_rows(row_index, 1)
            continue
        row_index += 1


def _sort_rows(operation: ExcelOperation, worksheet: Worksheet) -> None:
    if not operation.columns:
        raise ExcelTransformError("INVALID_OPERATION", "sort_rows requires columns")
    headers = _header_map(worksheet)
    indices = [_required_column(headers, column) for column in operation.columns]
    directions = operation.ascending or [True] * len(indices)
    if len(directions) != len(indices):
        raise ExcelTransformError(
            "INVALID_OPERATION",
            "sort_rows ascending must match columns",
        )

    rows = [
        [worksheet.cell(row, column).value for column in range(1, worksheet.max_column + 1)]
        for row in range(2, worksheet.max_row + 1)
    ]

    def sort_value(value: Any) -> tuple[int, float, str]:
        if value is None:
            return (3, 0.0, "")
        if isinstance(value, bool):
            return (0, float(value), "")
        if isinstance(value, (int, float)):
            return (0, float(value), "")
        try:
            return (0, float(str(value).strip()), "")
        except (TypeError, ValueError):
            return (1, 0.0, str(value).casefold())

    def sort_key(row: list[Any]) -> tuple[tuple[int, float, str], ...]:
        values: list[tuple[int, float, str]] = []
        for index in indices:
            values.append(sort_value(row[index - 1]))
        return tuple(values)

    # Apply stable passes in reverse priority so multiple directions are honoured.
    for position in reversed(range(len(indices))):
        rows.sort(
            key=lambda row, p=position: sort_key(row)[p],
            reverse=not directions[position],
        )
    for offset, row in enumerate(rows, start=2):
        for column, value in enumerate(row, start=1):
            worksheet.cell(offset, column).value = value


def _numeric(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _group_summary(operation: ExcelOperation, worksheet: Worksheet) -> None:
    if not operation.group_by or not operation.aggregations:
        raise ExcelTransformError(
            "INVALID_OPERATION",
            "group_summary requires group_by and aggregations",
        )
    if not operation.output_sheet:
        raise ExcelTransformError(
            "INVALID_OPERATION",
            "group_summary requires output_sheet",
        )
    headers = _header_map(worksheet)
    group_indices = [_required_column(headers, name) for name in operation.group_by]
    aggregation_indices = {
        name: _required_column(headers, name)
        for name in operation.aggregations
    }

    grouped: dict[tuple[Any, ...], list[tuple[int, Any]]] = defaultdict(list)
    for row_index in range(2, worksheet.max_row + 1):
        key = tuple(
            worksheet.cell(row_index, index).value for index in group_indices
        )
        grouped[key].append((row_index, worksheet.cell(row_index, 1).value))

    summary_workbook = worksheet.parent
    if operation.output_sheet in summary_workbook.sheetnames:
        raise ExcelTransformError(
            "SHEET_EXISTS",
            f"Output worksheet already exists: {operation.output_sheet}",
        )
    summary = summary_workbook.create_sheet(operation.output_sheet)
    summary.append(
        [
            *operation.group_by,
            *[
                (
                    column
                    if len(aggregations) == 1
                    and column not in operation.group_by
                    else f"{column}_{aggregation}"
                )
                for column, aggregations in operation.aggregations.items()
                for aggregation in aggregations
            ],
        ],
    )

    for key, rows in grouped.items():
        output_row: list[Any] = list(key)
        for column, aggregations in operation.aggregations.items():
            index = aggregation_indices[column]
            raw_values = [worksheet.cell(row_index, index).value for row_index, _ in rows]
            numbers = [
                number
                for value in raw_values
                if (number := _numeric(value)) is not None
            ]
            for aggregation in aggregations:
                if aggregation == "count":
                    output_row.append(
                        len(
                            [
                                value
                                for value in raw_values
                                if value not in (None, "")
                            ],
                        ),
                    )
                elif aggregation == "sum":
                    output_row.append(sum(numbers))
                elif aggregation == "mean":
                    output_row.append(sum(numbers) / len(numbers) if numbers else None)
                elif aggregation == "min":
                    output_row.append(min(numbers) if numbers else None)
                elif aggregation == "max":
                    output_row.append(max(numbers) if numbers else None)
        summary.append(output_row)


def _add_bar_chart(operation: ExcelOperation, worksheet: Worksheet) -> None:
    _add_chart(operation, worksheet, BarChart())


def _add_chart(
    operation: ExcelOperation,
    worksheet: Worksheet,
    chart: Any,
) -> None:
    if not operation.title:
        raise ExcelTransformError(
            "INVALID_OPERATION",
            "chart operation requires title",
        )
    if not operation.category_column or not operation.value_columns:
        raise ExcelTransformError(
            "INVALID_OPERATION",
            "add_bar_chart requires category_column and value_columns",
        )
    headers = _header_map(worksheet)
    category_index = _required_column(headers, operation.category_column)
    value_indices = [
        _chart_column(headers, name) for name in operation.value_columns
    ]
    if worksheet.max_row < 2:
        raise ExcelTransformError(
            "INVALID_OPERATION",
            "Chart worksheet has no data rows",
        )
    chart.title = operation.title
    chart.add_data(
        Reference(
            worksheet,
            min_col=min(value_indices),
            max_col=max(value_indices),
            min_row=1,
            max_row=worksheet.max_row,
        ),
        titles_from_data=True,
    )
    chart.set_categories(
        Reference(
            worksheet,
            min_col=category_index,
            min_row=2,
            max_row=worksheet.max_row,
        ),
    )
    worksheet.add_chart(chart, operation.anchor)


def _convert_column_type(
    operation: ExcelOperation,
    worksheet: Worksheet,
) -> list[str]:
    if operation.column is None or operation.target_type is None:
        raise ExcelTransformError(
            "INVALID_OPERATION",
            "convert_column_type requires column and target_type",
        )
    column_index = _required_column(_header_map(worksheet), operation.column)
    fallback = False
    for row_index in range(2, worksheet.max_row + 1):
        cell = worksheet.cell(row_index, column_index)
        original = cell.value
        if original is None or original == "":
            continue
        try:
            converted = _convert_value(original, operation.target_type)
        except (TypeError, ValueError):
            fallback = True
            continue
        cell.value = converted
        if operation.target_type == "date":
            cell.number_format = "yyyy-mm-dd"
    return ["EXCEL_TYPE_CONVERSION_FALLBACK"] if fallback else []


def _convert_value(value: Any, target_type: ExcelTargetType) -> Any:
    if target_type == "text":
        if isinstance(value, (date, datetime)):
            return value.isoformat()
        return str(value)
    if target_type in {"integer", "number"}:
        number = float(str(value).strip())
        if target_type == "integer":
            if not number.is_integer():
                raise ValueError("not an integer")
            return int(number)
        return int(number) if number.is_integer() else number
    if target_type == "date":
        if isinstance(value, datetime):
            return value
        if isinstance(value, date):
            return datetime.combine(value, datetime.min.time())
        return datetime.fromisoformat(str(value).strip())
    normalized = str(value).strip().casefold()
    if normalized in {"true", "1", "yes", "y"}:
        return True
    if normalized in {"false", "0", "no", "n"}:
        return False
    raise ValueError("not a boolean")


def _fill_formula(operation: ExcelOperation, worksheet: Worksheet) -> None:
    if operation.column is None or not operation.formula:
        raise ExcelTransformError(
            "INVALID_OPERATION",
            "fill_formula requires column and formula",
        )
    if not operation.formula.startswith("="):
        raise ExcelTransformError(
            "INVALID_OPERATION",
            "fill_formula formula must start with '='",
        )
    column_index = _required_column(_header_map(worksheet), operation.column)
    for row_index in range(operation.start_row, worksheet.max_row + 1):
        worksheet.cell(row_index, column_index).value = operation.formula.replace(
            "{row}",
            str(row_index),
        )


def _verify_chart_references(path: Path) -> list[str]:
    snapshot = read_excel_snapshot(path)
    sheet_sizes = {
        str(sheet["name"]): (
            int(sheet["max_row"]),
            int(sheet["max_column"]),
        )
        for sheet in snapshot.metadata["sheets"]
    }
    warnings: list[str] = []
    for sheet in snapshot.metadata["sheets"]:
        for chart in sheet["charts"]:
            for series in chart["series"]:
                for key in ("name_ref", "category_ref", "value_ref"):
                    reference = series.get(key)
                    if not isinstance(reference, str):
                        continue
                    match = _CELL_REFERENCE.match(reference)
                    if match is None:
                        warnings.append("EXCEL_CHART_REFERENCE_INVALID")
                        continue
                    sheet_name = match.group("sheet")
                    end_row = int(match.group("end_row") or match.group("start_row"))
                    start_row = int(match.group("start_row"))
                    start_col = column_index_from_string(match.group("start_col"))
                    end_col = column_index_from_string(
                        match.group("end_col") or match.group("start_col"),
                    )
                    if sheet_name not in sheet_sizes:
                        warnings.append("EXCEL_CHART_REFERENCE_INVALID")
                        continue
                    max_row, max_column = sheet_sizes[sheet_name]
                    if (
                        start_row < 1
                        or end_row > max_row
                        or start_col < 1
                        or end_col > max_column
                    ):
                        warnings.append("EXCEL_CHART_REFERENCE_INVALID")
    return sorted(set(warnings))


def _verify_expected_cells(
    path: Path,
    expected_cells: dict[str, Any],
) -> None:
    formula_book = openpyxl.load_workbook(path, data_only=False)
    value_book = openpyxl.load_workbook(path, data_only=True)
    try:
        for reference, expected in expected_cells.items():
            if "!" not in reference:
                raise ExcelTransformError(
                    "INVALID_VERIFICATION_SPEC",
                    f"Expected cell must use Sheet!Cell syntax: {reference}",
                )
            sheet_name, coordinate = reference.split("!", 1)
            sheet_name = sheet_name.strip("'")
            if sheet_name not in formula_book.sheetnames:
                raise ExcelTransformError(
                    "EXPECTED_CELL_MISMATCH",
                    f"Expected sheet does not exist: {sheet_name}",
                )
            formula_value = formula_book[sheet_name][coordinate].value
            actual = (
                value_book[sheet_name][coordinate].value
                if isinstance(formula_value, str) and formula_value.startswith("=")
                else formula_value
            )
            header_match = (
                re.fullmatch(r"[A-Z]+1", coordinate.replace("$", "").upper())
                is not None
                and _aggregation_header_equivalent(actual, expected)
            )
            if actual != expected and not header_match:
                raise ExcelTransformError(
                    "EXPECTED_CELL_MISMATCH",
                    f"Expected {reference}={expected}, observed {actual}",
                )
    finally:
        formula_book.close()
        value_book.close()


def _qualify_expected_cells(
    plan: ExcelTransformPlan,
) -> dict[str, Any]:
    final_operation = plan.operations[-1]
    default_sheet = final_operation.output_sheet or final_operation.sheet
    return {
        reference if "!" in reference else f"{default_sheet}!{reference}": expected
        for reference, expected in plan.expected_cells.items()
    }


def _aggregation_header_equivalent(actual: object, expected: object) -> bool:
    if not isinstance(actual, str) or not isinstance(expected, str):
        return False
    actual_base, actual_separator, actual_suffix = actual.rpartition("_")
    expected_base, expected_separator, expected_suffix = expected.rpartition("_")
    actual_plain = not actual_separator or actual_suffix not in _AGGREGATION_SUFFIXES
    expected_plain = not expected_separator or expected_suffix not in _AGGREGATION_SUFFIXES
    if actual_plain and expected_plain:
        return actual == expected
    actual_name = actual if actual_plain else actual_base
    expected_name = expected if expected_plain else expected_base
    return (
        actual_name == expected_name
        and (actual_plain or expected_plain)
    )


def _formula_caches_complete(path: Path) -> bool:
    formula_book = openpyxl.load_workbook(path, data_only=False)
    value_book = openpyxl.load_workbook(path, data_only=True)
    try:
        for worksheet in formula_book.worksheets:
            for row in worksheet.iter_rows():
                for cell in row:
                    if (
                        cell.data_type == "f"
                    ):
                        cached = value_book[worksheet.title][cell.coordinate].value
                        if cached is None or (
                            isinstance(cached, str) and cached.startswith("#")
                        ):
                            return False
        return True
    finally:
        formula_book.close()
        value_book.close()


def transform_excel_document(
    source_path: str | Path,
    output_path: str | Path,
    *,
    workspace_root: str | Path,
    plan: ExcelTransformPlan,
    recalculate: bool = False,
    recalculator: ExcelRecalculator | None = None,
) -> ExcelTransformResult:
    """Apply validated Excel operations and verify chart/formula expectations."""
    source, output = _resolve_paths(source_path, output_path, workspace_root)
    source_hash = _sha256(source)
    edited_path: Path | None = None
    workbook: openpyxl.Workbook | None = None
    try:
        workbook = openpyxl.load_workbook(source, data_only=False)
        operation_warnings: list[str] = []
        for operation in plan.operations:
            worksheet = _worksheet(workbook, operation.sheet)
            if operation.operation == "clean_whitespace":
                _clean_whitespace(worksheet)
            elif operation.operation == "drop_duplicates":
                target = _row_transform_target(workbook, operation)
                _reject_formula_rows(operation, target)
                _drop_duplicates(target, operation.columns)
            elif operation.operation == "fill_missing":
                _fill_missing(
                    worksheet,
                    operation.columns,
                    operation.column,
                    operation.value,
                )
            elif operation.operation == "filter_rows":
                target = _row_transform_target(workbook, operation)
                _reject_formula_rows(operation, target)
                _filter_rows(operation, target)
            elif operation.operation == "sort_rows":
                target = _row_transform_target(workbook, operation)
                _reject_formula_rows(operation, target)
                _sort_rows(operation, target)
            elif operation.operation == "group_summary":
                _group_summary(operation, worksheet)
            elif operation.operation == "add_bar_chart":
                _add_bar_chart(operation, worksheet)
            elif operation.operation == "add_line_chart":
                _add_chart(operation, worksheet, LineChart())
            elif operation.operation == "add_pie_chart":
                _add_chart(operation, worksheet, PieChart())
            elif operation.operation == "convert_column_type":
                operation_warnings.extend(_convert_column_type(operation, worksheet))
            elif operation.operation == "fill_formula":
                _fill_formula(operation, worksheet)

        final_operation = plan.operations[-1]
        final_sheet = _worksheet(
            workbook,
            final_operation.output_sheet or final_operation.sheet,
        )
        final_index = workbook.sheetnames.index(final_sheet.title)
        if final_index != 0:
            workbook.move_sheet(final_sheet, offset=-final_index)
        workbook.active = 0

        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            prefix=".excel-edit-",
            suffix=".xlsx",
            dir=output.parent,
            delete=False,
        ) as handle:
            edited_path = Path(handle.name)
        workbook.save(edited_path)
        workbook.close()
        workbook = None

        if recalculate:
            if recalculator is not None:
                recalculator(edited_path, output)
            else:
                gate = OfficeComGate(timeout_seconds=120)
                gate.recalculate_excel(edited_path, output, workspace_root)
        else:
            os.replace(edited_path, output)
            edited_path = None

        _verify_expected_cells(output, _qualify_expected_cells(plan))
        warnings = sorted(
            {
                *_verify_chart_references(output),
                *operation_warnings,
            },
        )
        formula_cache_verified = _formula_caches_complete(output) if recalculate else False
        if recalculate and not formula_cache_verified:
            raise ExcelTransformError(
                "EXCEL_RECALC_UNVERIFIED",
                "Recalculated workbook still has formulas without cached values",
            )
    except ExcelTransformError:
        if output.exists():
            output.unlink()
        raise
    except Exception as exc:
        if output.exists():
            output.unlink()
        raise ExcelTransformError(
            "EXCEL_TRANSFORM_FAILED",
            f"Excel transform failed: {exc}",
        ) from exc
    finally:
        if workbook is not None:
            workbook.close()
        if edited_path is not None and edited_path.exists():
            edited_path.unlink()

    if _sha256(source) != source_hash:
        if output.exists():
            output.unlink()
        raise ExcelTransformError(
            "SOURCE_CHANGED",
            "Source XLSX changed during transformation",
        )

    return ExcelTransformResult(
        output_hash=_sha256(output),
        change_count=len(plan.operations),
        formula_cache_verified=formula_cache_verified,
        warnings=warnings,
    )
