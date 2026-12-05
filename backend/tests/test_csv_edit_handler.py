from __future__ import annotations

from pathlib import Path

import pytest
from app.infrastructure.model_gateway import FakeModelGateway, ModelOperation
from app.worker.csv_edit import CsvEditHandler

from backend.tests.support.worker_tool_context import make_edit_context


@pytest.mark.asyncio
async def test_csv_edit_applies_transform_plan_and_writes_new_csv(
    tmp_path: Path,
) -> None:
    source = tmp_path / "orders.csv"
    source.write_text(
        "name,amount\n Alice ,10\nAlice,10\nBob,20\n",
        encoding="utf-8",
    )
    gateway = FakeModelGateway(
        responses={
            ModelOperation.GENERATE_SPEC: {
                "trim_whitespace": True,
                "fill_missing": [],
                "drop_missing_columns": [],
                "deduplicate_columns": ["name", "amount"],
                "filters": [],
                "sort": None,
                "group_summary": None,
            },
        },
    )

    result = await CsvEditHandler().execute(
        make_edit_context(source, "csv", gateway),
    )

    assert result.status == "succeeded"
    assert result.output_path is not None
    assert result.output_path.is_file()
    assert result.output_path.read_text(encoding="utf-8") == (
        "name,amount\nAlice,10\nBob,20\n"
    )
    assert result.plan_json is not None


@pytest.mark.asyncio
async def test_csv_edit_filters_and_sorts_rows(tmp_path: Path) -> None:
    source = tmp_path / "orders.csv"
    source.write_text(
        "name,amount\nAlice,10\nBob,30\nCarol,20\n",
        encoding="utf-8",
    )
    gateway = FakeModelGateway(
        responses={
            ModelOperation.GENERATE_SPEC: {
                "trim_whitespace": True,
                "filters": [
                    {"column": "amount", "operator": "gte", "value": "20"},
                ],
                "sort": {"column": "amount", "descending": True, "numeric": True},
            },
        },
    )

    result = await CsvEditHandler().execute(
        make_edit_context(source, "csv", gateway),
    )

    assert result.output_path is not None
    assert result.output_path.read_text(encoding="utf-8") == (
        "name,amount\nBob,30\nCarol,20\n"
    )


@pytest.mark.asyncio
async def test_csv_edit_rejects_unknown_column_without_output(
    tmp_path: Path,
) -> None:
    source = tmp_path / "orders.csv"
    source.write_text("name,amount\nAlice,10\n", encoding="utf-8")
    gateway = FakeModelGateway(
        responses={
            ModelOperation.GENERATE_SPEC: {
                "filters": [
                    {"column": "missing", "operator": "eq", "value": "x"},
                ],
            },
        },
    )

    result = await CsvEditHandler().execute(
        make_edit_context(source, "csv", gateway),
    )

    assert result.status == "failed"
    assert result.output_path is None
    assert result.plan_json is not None


@pytest.mark.asyncio
async def test_csv_edit_group_summary_writes_grouped_result(
    tmp_path: Path,
) -> None:
    source = tmp_path / "orders.csv"
    source.write_text(
        "department,amount\nSales,10\nSales,20\nOps,30\n",
        encoding="utf-8",
    )
    gateway = FakeModelGateway(
        responses={
            ModelOperation.GENERATE_SPEC: {
                "group_summary": {
                    "group_by": "department",
                    "value_column": "amount",
                    "operation": "sum",
                },
            },
        },
    )

    result = await CsvEditHandler().execute(
        make_edit_context(source, "csv", gateway),
    )

    assert result.output_path is not None
    assert result.output_path.read_text(encoding="utf-8") == (
        "department,amount_sum\nOps,30.0\nSales,30.0\n"
    )
