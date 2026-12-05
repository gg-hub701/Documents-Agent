"""CSV transform handler with model-generated, validated rules."""

from __future__ import annotations

import asyncio
import csv
import io
from pathlib import Path
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from app.api.schemas.uploads import SupportedFormat
from app.documents.tables.csv_adapter import CsvDocument, parse_csv_document
from app.documents.tables.csv_transform import (
    CsvFilter,
    CsvGroupSummary,
    CsvSort,
    CsvTransformResult,
    CsvTransformRules,
    serialize_csv_result,
    transform_csv_document,
)
from app.infrastructure.model_gateway import ModelGatewayError
from app.worker.edit_plan_audit import edit_plan_audit
from app.worker.tool_registry import ToolContext, ToolResult

_MODEL_FAILURE = "CSV 修改计划生成失败"
_EDIT_FAILURE = "CSV 文件修改失败"


class CsvFilterPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    column: str = Field(min_length=1)
    operator: Literal["eq", "ne", "contains", "gt", "gte", "lt", "lte"]
    value: str


class CsvSortPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    column: str = Field(min_length=1)
    descending: bool = False
    numeric: bool = False


class CsvGroupSummaryPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    group_by: str = Field(min_length=1)
    value_column: str | None = None
    operation: Literal["count", "sum", "mean", "min", "max"] = "count"


class CsvTransformPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trim_whitespace: bool = True
    fill_missing: list[tuple[str, str]] = Field(
        default_factory=list[tuple[str, str]],
    )
    drop_missing_columns: list[str] = Field(default_factory=list[str])
    deduplicate_columns: list[str] | None = None
    filters: list[CsvFilterPlan] = Field(default_factory=list[CsvFilterPlan])
    sort: CsvSortPlan | None = None
    group_summary: CsvGroupSummaryPlan | None = None


class CsvEditHandler:
    async def execute(self, context: ToolContext) -> ToolResult:
        if len(context.inputs) != 1:
            return ToolResult.failed(
                "TOOL_INPUT_INVALID",
                "CSV 修改 Job 必须恰好包含一个输入文件",
            )
        source = context.inputs[0]
        if source.format is not SupportedFormat.CSV:
            return ToolResult.failed(
                "TOOL_NOT_REGISTERED",
                f"不支持的 CSV 修改格式: {source.format.value}",
            )
        try:
            document = await asyncio.to_thread(
                parse_csv_document,
                source.path.read_bytes(),
            )
            plan = await context.gateway.generate_spec(
                _plan_context(context, document),
                CsvTransformPlan,
            )
        except ModelGatewayError:
            return ToolResult.failed("MODEL_OUTPUT_INVALID", _MODEL_FAILURE)
        except Exception:
            return ToolResult.failed("TOOL_FAILED", _EDIT_FAILURE)

        plan_json = plan.model_dump(mode="json")
        try:
            result = await asyncio.to_thread(
                transform_csv_document,
                document,
                _to_rules(plan),
            )
            output = context.staged_dir / "result.csv"
            await asyncio.to_thread(_write_result, output, result, plan)
        except (ValueError, OSError):
            return ToolResult(
                status="failed",
                summary=_EDIT_FAILURE,
                error_code="TOOL_FAILED",
                error_message=_EDIT_FAILURE,
                plan_json=plan_json,
            )
        warnings = tuple(result.stats.warnings)
        audit = edit_plan_audit(plan_json)
        return ToolResult(
            status="warning" if warnings else "succeeded",
            summary=f"已修改 {_display_name(source.original_name)}",
            output_path=output,
            output_format=SupportedFormat.CSV,
            warnings=warnings,
            evidence={
                "plan_sha256": audit["plan_sha256"],
                "input_rows": result.stats.input_rows,
                "output_rows": result.stats.output_rows,
            },
            plan_json=plan_json,
        )


def _to_rules(plan: CsvTransformPlan) -> CsvTransformRules:
    return CsvTransformRules(
        trim_whitespace=plan.trim_whitespace,
        fill_missing=tuple(plan.fill_missing),
        drop_missing_columns=tuple(plan.drop_missing_columns),
        deduplicate_columns=(
            tuple(plan.deduplicate_columns)
            if plan.deduplicate_columns is not None
            else None
        ),
        filters=tuple(
            CsvFilter(
                column=item.column,
                operator=item.operator,
                value=item.value,
            )
            for item in plan.filters
        ),
        sort=(
            CsvSort(
                column=plan.sort.column,
                descending=plan.sort.descending,
                numeric=plan.sort.numeric,
            )
            if plan.sort is not None
            else None
        ),
        group_summary=(
            CsvGroupSummary(
                group_by=plan.group_summary.group_by,
                value_column=plan.group_summary.value_column,
                operation=plan.group_summary.operation,
            )
            if plan.group_summary is not None
            else None
        ),
    )


def _write_result(
    output: Path,
    result: CsvTransformResult,
    plan: CsvTransformPlan,
) -> None:
    if plan.group_summary is None:
        serialized = serialize_csv_result(result)
        content = serialized.text
    else:
        content = _serialize_group_summary(result, plan)
    with output.open("xb") as destination:
        destination.write(content.encode("utf-8"))
    parse_csv_document(output.read_bytes())


def _serialize_group_summary(
    result: CsvTransformResult,
    plan: CsvTransformPlan,
) -> str:
    summary = plan.group_summary
    assert summary is not None
    value_name = (
        f"{summary.value_column}_{summary.operation}"
        if summary.value_column is not None
        else "count"
    )
    rows = [[summary.group_by, value_name]]
    rows.extend(
        [item.group_value, str(item.count if summary.operation == "count" else item.value)]
        for item in result.group_summary
    )
    with io.StringIO(newline="") as stream:
        csv_writer = csv.writer(stream, lineterminator="\n")
        csv_writer.writerows(rows)
        return stream.getvalue()


def _plan_context(
    context: ToolContext,
    document: CsvDocument,
) -> dict[str, JsonValue]:
    arguments = context.request.execution_spec.get("arguments")
    constraints: list[str] = []
    if isinstance(arguments, dict):
        raw_constraints = cast("dict[str, object]", arguments).get(
            "hard_constraints",
        )
        if isinstance(raw_constraints, list):
            constraints = [
                str(value)
                for value in cast("list[object]", raw_constraints)
                if isinstance(value, str)
            ]
    return cast("dict[str, JsonValue]", {
        "goal": context.request.goal,
        "format": "csv",
        "original_name": context.inputs[0].original_name,
        "output_label": _execution_output_label(context),
        "constraints": constraints,
        "columns": list(document.column_names),
        "sample_rows": [
            list(record.values)
            for record in document.records[:10]
        ],
        "row_count": len(document.records),
        "has_header": document.dialect.has_header,
    })


def _execution_output_label(context: ToolContext) -> str | None:
    arguments = context.request.execution_spec.get("arguments")
    if not isinstance(arguments, dict):
        return None
    value = cast("dict[str, object]", arguments).get("output_label")
    return value if isinstance(value, str) and value.strip() else None


def _display_name(value: str) -> str:
    name = value.replace("\\", "/").rsplit("/", 1)[-1].strip()
    return name or "document"
