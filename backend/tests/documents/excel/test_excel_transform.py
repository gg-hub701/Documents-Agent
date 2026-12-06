# pyright: reportMissingTypeStubs=false, reportAttributeAccessIssue=false, reportOptionalMemberAccess=false, reportGeneralTypeIssues=false, reportArgumentType=false, reportCallIssue=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
from __future__ import annotations

import hashlib
from pathlib import Path

import openpyxl
import pytest
import xlsxwriter
from openpyxl.chart import BarChart, Reference
from openpyxl.workbook.defined_name import DefinedName

from backend.app.documents.excel.editor import (
    ExcelOperation,
    ExcelTransformError,
    ExcelTransformPlan,
    transform_excel_document,
)


def _make_orders(path: Path) -> None:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Orders"
    sheet.append(["order_id", "department", "amount"])
    sheet.append([1, " Sales ", " 10 "])
    sheet.append([1, "Sales", "10"])
    sheet.append([2, "Ops", None])
    sheet.append([3, "Ops", 30])
    sheet.append([4, "Sales", 40])
    workbook.save(path)
    workbook.close()


def test_excel_transform_deduplicates_cleans_filters_sorts_summarizes_and_charts(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.xlsx"
    output = tmp_path / "transformed.xlsx"
    _make_orders(source)
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()

    result = transform_excel_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=ExcelTransformPlan(
            operations=[
                ExcelOperation(operation="clean_whitespace", sheet="Orders"),
                ExcelOperation(
                    operation="drop_duplicates",
                    sheet="Orders",
                    columns=["order_id"],
                ),
                ExcelOperation(
                    operation="fill_missing",
                    sheet="Orders",
                    column="amount",
                    value=0,
                ),
                ExcelOperation(
                    operation="filter_rows",
                    sheet="Orders",
                    column="amount",
                    operator="ge",
                    value=10,
                ),
                ExcelOperation(
                    operation="sort_rows",
                    sheet="Orders",
                    columns=["amount"],
                    ascending=[False],
                ),
                ExcelOperation(
                    operation="group_summary",
                    sheet="Orders",
                    group_by=["department"],
                    aggregations={"amount": ["sum", "count"]},
                    output_sheet="DepartmentSummary",
                ),
                ExcelOperation(
                    operation="add_bar_chart",
                    sheet="DepartmentSummary",
                    title="Department totals",
                    category_column="department",
                    value_columns=["amount_sum"],
                    anchor="D2",
                ),
            ],
            expected_cells={"DepartmentSummary!B2": 50},
        ),
    )

    assert output.is_file()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash
    assert result.change_count == 7
    assert result.formula_cache_verified is False

    workbook = openpyxl.load_workbook(output, data_only=False)
    orders = workbook["Orders"]
    assert [orders.cell(row=row, column=1).value for row in range(2, 5)] == [4, 3, 1]
    assert [orders.cell(row=row, column=3).value for row in range(2, 5)] == [
        40,
        30,
        "10",
    ]
    assert orders.cell(row=2, column=2).value == "Sales"

    summary = workbook["DepartmentSummary"]
    assert [summary.cell(row=1, column=column).value for column in range(1, 4)] == [
        "department",
        "amount_sum",
        "amount_count",
    ]
    assert [summary.cell(row=row, column=1).value for row in range(2, 4)] == [
        "Sales",
        "Ops",
    ]
    assert [summary.cell(row=row, column=2).value for row in range(2, 4)] == [50, 30]
    assert [summary.cell(row=row, column=3).value for row in range(2, 4)] == [2, 1]
    assert len(summary._charts) == 1
    assert summary._charts[0].title is not None
    workbook.close()


def test_excel_single_summary_column_can_be_charted_and_verified(
    tmp_path: Path,
) -> None:
    source = tmp_path / "summary-source.xlsx"
    output = tmp_path / "summary-output.xlsx"
    _make_orders(source)

    transform_excel_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=ExcelTransformPlan(
            operations=[
                ExcelOperation(
                    operation="clean_whitespace",
                    sheet="Orders",
                ),
                ExcelOperation(
                    operation="group_summary",
                    sheet="Orders",
                    group_by=["department"],
                    aggregations={"amount": ["sum"]},
                    output_sheet="Summary",
                ),
                ExcelOperation(
                    operation="add_bar_chart",
                    sheet="Summary",
                    title="Department totals",
                    category_column="department",
                    value_columns=["amount"],
                    anchor="D2",
                ),
            ],
            expected_cells={
                "Summary!A1": "department",
                "Summary!B1": "amount",
                "Summary!B2": 60,
            },
        ),
    )

    workbook = openpyxl.load_workbook(output, data_only=False)
    summary = workbook["Summary"]
    assert [summary.cell(1, column).value for column in range(1, 3)] == [
        "department",
        "amount",
    ]
    assert [summary.cell(row, 2).value for row in range(2, 4)] == [60, 30]
    assert len(summary._charts) == 1
    workbook.close()


def test_excel_dedup_output_sheet_can_feed_summary_chart_and_legacy_header_alias(
    tmp_path: Path,
) -> None:
    source = tmp_path / "dedup-summary-source.xlsx"
    output = tmp_path / "dedup-summary-output.xlsx"
    _make_orders(source)

    transform_excel_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=ExcelTransformPlan(
            operations=[
                ExcelOperation(
                    operation="clean_whitespace",
                    sheet="Orders",
                ),
                ExcelOperation(
                    operation="drop_duplicates",
                    sheet="Orders",
                    columns=["order_id"],
                    output_sheet="Deduped",
                ),
                ExcelOperation(
                    operation="group_summary",
                    sheet="Deduped",
                    group_by=["department"],
                    aggregations={"amount": ["sum"]},
                    output_sheet="Summary",
                ),
                ExcelOperation(
                    operation="add_bar_chart",
                    sheet="Summary",
                    title="Department totals",
                    category_column="department",
                    value_columns=["amount_sum"],
                    anchor="D2",
                ),
            ],
            expected_cells={
                "Deduped!A1": "order_id",
                "Deduped!A2": 1,
                "Summary!B1": "amount_sum",
                "Summary!B2": 50,
            },
        ),
    )

    workbook = openpyxl.load_workbook(output, data_only=False)
    assert workbook["Orders"].max_row == 6
    assert workbook["Deduped"].max_row == 5
    assert workbook.sheetnames[0] == "Summary"
    assert workbook.active.title == "Summary"
    summary = workbook["Summary"]
    assert [summary.cell(1, column).value for column in (1, 2)] == [
        "department",
        "amount",
    ]
    assert [summary.cell(row, 2).value for row in range(2, 4)] == [50, 30]
    assert len(summary._charts) == 1
    workbook.close()


def test_excel_fill_missing_accepts_multiple_columns(
    tmp_path: Path,
) -> None:
    source = tmp_path / "fill-columns-source.xlsx"
    output = tmp_path / "fill-columns-output.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(["amount", "count", "name"])
    sheet.append([None, None, "A"])
    sheet.append([10, 2, "B"])
    workbook.save(source)
    workbook.close()

    transform_excel_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=ExcelTransformPlan(
            operations=[
                ExcelOperation(
                    operation="fill_missing",
                    sheet="Sheet",
                    columns=["amount", "count"],
                    value=0,
                ),
            ],
        ),
    )

    result = openpyxl.load_workbook(output, data_only=True)
    sheet = result["Sheet"]
    assert [sheet.cell(2, column).value for column in (1, 2)] == [0, 0]
    result.close()


def test_excel_demo_clean_dedup_fill_summarize_and_chart(
    tmp_path: Path,
) -> None:
    source = tmp_path / "demo-orders.xlsx"
    output = tmp_path / "demo-orders-output.xlsx"
    _make_orders(source)

    transform_excel_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=ExcelTransformPlan(
            operations=[
                ExcelOperation(
                    operation="clean_whitespace",
                    sheet="Orders",
                ),
                ExcelOperation(
                    operation="drop_duplicates",
                    sheet="Orders",
                    columns=["order_id"],
                    output_sheet="Deduped",
                ),
                ExcelOperation(
                    operation="fill_missing",
                    sheet="Deduped",
                    columns=["amount"],
                    value=0,
                ),
                ExcelOperation(
                    operation="group_summary",
                    sheet="Deduped",
                    group_by=["department"],
                    aggregations={"amount": ["sum"]},
                    output_sheet="Summary",
                ),
                ExcelOperation(
                    operation="add_bar_chart",
                    sheet="Summary",
                    title="Department totals",
                    category_column="department",
                    value_columns=["amount"],
                    anchor="D2",
                ),
            ],
            expected_cells={
                "Summary!B1": "amount",
                "Summary!B2": 50,
                "Summary!B3": 30,
            },
        ),
    )

    workbook = openpyxl.load_workbook(output, data_only=True)
    assert workbook["Deduped"].max_row == 5
    assert workbook.sheetnames[0] == "Summary"
    assert workbook.active.title == "Summary"
    assert len(workbook["Summary"]._charts) == 1
    workbook.close()


def test_excel_bare_expected_cells_use_the_final_operation_sheet(
    tmp_path: Path,
) -> None:
    source = tmp_path / "bare-expected-source.xlsx"
    output = tmp_path / "bare-expected-output.xlsx"
    _make_orders(source)

    transform_excel_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=ExcelTransformPlan(
            operations=[
                ExcelOperation(
                    operation="drop_duplicates",
                    sheet="Orders",
                    columns=["order_id"],
                    output_sheet="Deduped",
                ),
            ],
            expected_cells={
                "A1": "order_id",
                "A2": 1,
                "A3": 2,
            },
        ),
    )

    workbook = openpyxl.load_workbook(output, data_only=False)
    assert workbook["Deduped"].max_row == 5
    assert workbook.sheetnames[0] == "Deduped"
    assert workbook.active.title == "Deduped"
    workbook.close()


def test_excel_recalculation_verifies_formula_cache_and_expected_cells(
    tmp_path: Path,
) -> None:
    source = tmp_path / "formula.xlsx"
    output = tmp_path / "recalculated.xlsx"
    edited_inputs: list[Path] = []

    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Calc"
    sheet["A1"] = 1
    sheet["B1"] = "=A1+1"
    workbook.save(source)
    workbook.close()

    def recalculate(edited: Path, destination: Path) -> None:
        edited_inputs.append(edited)
        recalculated = xlsxwriter.Workbook(destination)
        worksheet = recalculated.add_worksheet("Calc")
        worksheet.write_number("A1", 1)
        worksheet.write_formula("B1", "=A1+1", None, 2)
        recalculated.close()

    result = transform_excel_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=ExcelTransformPlan(
            operations=[
                ExcelOperation(
                    operation="clean_whitespace",
                    sheet="Calc",
                ),
            ],
            expected_cells={"Calc!B1": 2},
        ),
        recalculate=True,
        recalculator=recalculate,
    )

    assert result.formula_cache_verified is True
    assert result.warnings == []
    assert len(edited_inputs) == 1
    assert output.is_file()


def test_excel_dedup_keeps_only_one_row_from_repeated_keys(
    tmp_path: Path,
) -> None:
    source = tmp_path / "duplicates.xlsx"
    output = tmp_path / "deduplicated.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(["id", "value"])
    for value in (1, 1, 1, 2, 2):
        sheet.append([value, f"v{value}"])
    workbook.save(source)
    workbook.close()

    transform_excel_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=ExcelTransformPlan(
            operations=[
                ExcelOperation(
                    operation="drop_duplicates",
                    sheet="Sheet",
                    columns=["id"],
                ),
            ],
        ),
    )

    result = openpyxl.load_workbook(output, data_only=False)
    sheet = result.active
    assert sheet is not None
    assert [sheet.cell(row=row, column=1).value for row in range(2, 4)] == [1, 2]
    assert sheet.max_row == 3
    result.close()


def test_excel_sort_rejects_formula_rows_instead_of_corrupting_references(
    tmp_path: Path,
) -> None:
    source = tmp_path / "formula-sort.xlsx"
    output = tmp_path / "sorted.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(["value", "double"])
    sheet.append([1, "=A2*2"])
    sheet.append([2, "=A3*2"])
    workbook.save(source)
    workbook.close()

    with pytest.raises(ExcelTransformError) as error:
        transform_excel_document(
            source,
            output,
            workspace_root=tmp_path,
            plan=ExcelTransformPlan(
                operations=[
                    ExcelOperation(
                        operation="sort_rows",
                        sheet="Sheet",
                        columns=["value"],
                        ascending=[False],
                    ),
                ],
            ),
        )

    assert error.value.code == "EXCEL_FORMULA_ROW_TRANSFORM_UNSAFE"
    assert not output.exists()


def test_excel_chart_verification_checks_columns_and_rows(
    tmp_path: Path,
) -> None:
    source = tmp_path / "invalid-chart.xlsx"
    output = tmp_path / "invalid-chart-output.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(["category", "value"])
    sheet.append(["A", 1])
    chart = BarChart()
    chart.add_data(Reference(sheet, min_col=26, min_row=1, max_row=2))
    chart.set_categories(Reference(sheet, min_col=1, min_row=2, max_row=2))
    sheet.add_chart(chart, "E2")
    workbook.save(source)
    workbook.close()

    result = transform_excel_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=ExcelTransformPlan(
            operations=[
                ExcelOperation(operation="clean_whitespace", sheet="Sheet"),
            ],
        ),
    )

    assert "EXCEL_CHART_REFERENCE_INVALID" in result.warnings


def test_excel_recalculation_rejects_error_cached_values(
    tmp_path: Path,
) -> None:
    source = tmp_path / "error-formula.xlsx"
    output = tmp_path / "error-output.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet["A1"] = 1
    sheet["B1"] = "=1/0"
    workbook.save(source)
    workbook.close()

    def recalculate(edited: Path, destination: Path) -> None:
        del edited
        recalculated = xlsxwriter.Workbook(destination)
        worksheet = recalculated.add_worksheet("Sheet")
        worksheet.write_number("A1", 1)
        worksheet.write_formula("B1", "=1/0", None, "#DIV/0!")
        recalculated.close()

    with pytest.raises(ExcelTransformError) as error:
        transform_excel_document(
            source,
            output,
            workspace_root=tmp_path,
            plan=ExcelTransformPlan(
                operations=[
                    ExcelOperation(operation="clean_whitespace", sheet="Sheet"),
                ],
            ),
            recalculate=True,
            recalculator=recalculate,
        )

    assert error.value.code == "EXCEL_RECALC_UNVERIFIED"
    assert not output.exists()


def test_excel_row_transforms_reject_cross_sheet_dependencies(
    tmp_path: Path,
) -> None:
    source = tmp_path / "cross-sheet.xlsx"
    output = tmp_path / "cross-sheet-output.xlsx"
    workbook = openpyxl.Workbook()
    data = workbook.active
    assert data is not None
    data.title = "Data"
    data.append(["id", "amount"])
    data.append([1, 10])
    data.append([2, 20])
    summary = workbook.create_sheet("Summary")
    summary["A1"] = "=Data!B3"
    workbook.save(source)
    workbook.close()

    with pytest.raises(ExcelTransformError) as error:
        transform_excel_document(
            source,
            output,
            workspace_root=tmp_path,
            plan=ExcelTransformPlan(
                operations=[
                    ExcelOperation(
                        operation="filter_rows",
                        sheet="Data",
                        column="amount",
                        operator="ge",
                        value=10,
                    ),
                ],
            ),
        )

    assert error.value.code == "EXCEL_FORMULA_ROW_TRANSFORM_UNSAFE"


def test_excel_row_transforms_reject_chartsheets(tmp_path: Path) -> None:
    source = tmp_path / "chartsheet.xlsx"
    output = tmp_path / "chartsheet-output.xlsx"
    workbook = openpyxl.Workbook()
    data = workbook.active
    assert data is not None
    data.title = "Data"
    data.append(["id", "amount"])
    data.append([1, 10])
    chart = BarChart()
    chart.add_data(Reference(data, min_col=2, min_row=1, max_row=2))
    chartsheet = workbook.create_chartsheet("Chart")
    chartsheet.add_chart(chart)
    workbook.save(source)
    workbook.close()

    with pytest.raises(ExcelTransformError) as error:
        transform_excel_document(
            source,
            output,
            workspace_root=tmp_path,
            plan=ExcelTransformPlan(
                operations=[
                    ExcelOperation(
                        operation="filter_rows",
                        sheet="Data",
                        column="amount",
                        operator="ge",
                        value=10,
                    ),
                ],
            ),
        )

    assert error.value.code == "EXCEL_FORMULA_ROW_TRANSFORM_UNSAFE"


def test_excel_row_transforms_reject_sheet_local_defined_names(
    tmp_path: Path,
) -> None:
    source = tmp_path / "local-name.xlsx"
    output = tmp_path / "local-name-output.xlsx"
    workbook = openpyxl.Workbook()
    data = workbook.active
    assert data is not None
    data.title = "Data"
    data.append(["id", "amount"])
    data.append([1, 10])
    data.defined_names.add(
        DefinedName("local_amount", attr_text="Data!$B$2"),
    )
    workbook.save(source)
    workbook.close()

    with pytest.raises(ExcelTransformError) as error:
        transform_excel_document(
            source,
            output,
            workspace_root=tmp_path,
            plan=ExcelTransformPlan(
                operations=[
                    ExcelOperation(
                        operation="filter_rows",
                        sheet="Data",
                        column="amount",
                        operator="ge",
                        value=10,
                    ),
                ],
            ),
        )

    assert error.value.code == "EXCEL_FORMULA_ROW_TRANSFORM_UNSAFE"


def test_excel_converts_column_types_and_reports_fallbacks(
    tmp_path: Path,
) -> None:
    source = tmp_path / "types-source.xlsx"
    output = tmp_path / "types-output.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(["value"])
    sheet.append(["1"])
    sheet.append(["2.5"])
    sheet.append(["not-a-number"])
    workbook.save(source)
    workbook.close()

    result = transform_excel_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=ExcelTransformPlan(
            operations=[
                ExcelOperation(
                    operation="convert_column_type",
                    sheet="Sheet",
                    column="value",
                    target_type="number",
                ),
            ],
        ),
    )

    converted = openpyxl.load_workbook(output, data_only=False)
    converted_sheet = converted["Sheet"]
    assert [converted_sheet.cell(row, 1).value for row in range(2, 5)] == [
        1,
        2.5,
        "not-a-number",
    ]
    converted.close()
    assert "EXCEL_TYPE_CONVERSION_FALLBACK" in result.warnings


def test_excel_fills_a_formula_down_from_the_start_row(
    tmp_path: Path,
) -> None:
    source = tmp_path / "formula-fill-source.xlsx"
    output = tmp_path / "formula-fill-output.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(["value", "double"])
    sheet.append([1, None])
    sheet.append([2, None])
    sheet.append([3, None])
    workbook.save(source)
    workbook.close()

    transform_excel_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=ExcelTransformPlan(
            operations=[
                ExcelOperation(
                    operation="fill_formula",
                    sheet="Sheet",
                    column="double",
                    formula="=A{row}*2",
                    start_row=2,
                ),
            ],
        ),
    )

    filled = openpyxl.load_workbook(output, data_only=False)
    sheet = filled["Sheet"]
    assert [sheet.cell(row, 2).value for row in range(2, 5)] == [
        "=A2*2",
        "=A3*2",
        "=A4*2",
    ]
    filled.close()


@pytest.mark.parametrize(
    ("operation", "chart_type"),
    [
        ("add_line_chart", "LineChart"),
        ("add_pie_chart", "PieChart"),
    ],
)
def test_excel_adds_additional_basic_chart_types(
    tmp_path: Path,
    operation: str,
    chart_type: str,
) -> None:
    source = tmp_path / f"{operation}-source.xlsx"
    output = tmp_path / f"{operation}-output.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(["category", "value"])
    sheet.append(["A", 1])
    sheet.append(["B", 2])
    workbook.save(source)
    workbook.close()

    transform_excel_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=ExcelTransformPlan(
            operations=[
                ExcelOperation(
                    operation=operation,
                    sheet="Sheet",
                    title=operation,
                    category_column="category",
                    value_columns=["value"],
                ),
            ],
        ),
    )

    charted = openpyxl.load_workbook(output, data_only=False)
    assert type(charted["Sheet"]._charts[0]).__name__ == chart_type
    charted.close()
