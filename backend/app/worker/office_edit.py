"""Model-planned Office edits that keep planning input path-free."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import cast

from pydantic import BaseModel, JsonValue

from app.api.schemas.uploads import SupportedFormat
from app.documents.excel.editor import ExcelTransformPlan, transform_excel_document
from app.documents.excel.reader import read_excel_snapshot
from app.documents.ppt.editor import PowerPointEditPlan, edit_powerpoint_document
from app.documents.ppt.reader import read_powerpoint_snapshot
from app.documents.snapshot import DocumentSnapshot, DocumentToolError
from app.documents.word.editor import WordEditPlan, edit_word_document
from app.documents.word.reader import read_word_snapshot
from app.infrastructure.model_gateway.errors import ModelGatewayError
from app.worker.edit_plan_audit import edit_plan_audit
from app.worker.tool_registry import ResolvedInput, ToolContext, ToolResult

_MODEL_OUTPUT_INVALID_MESSAGE = "模型未能生成有效的编辑计划"
_DOCUMENT_EDIT_FAILED_MESSAGE = "Office 文档编辑失败"

_PLAN_TYPES: dict[SupportedFormat, type[BaseModel]] = {
    SupportedFormat.DOCX: WordEditPlan,
    SupportedFormat.XLSX: ExcelTransformPlan,
    SupportedFormat.PPTX: PowerPointEditPlan,
}


def _read_snapshot(source: ResolvedInput) -> DocumentSnapshot:
    readers = {
        SupportedFormat.DOCX: read_word_snapshot,
        SupportedFormat.XLSX: read_excel_snapshot,
        SupportedFormat.PPTX: read_powerpoint_snapshot,
    }
    return readers[source.format](source.path)


def _edit_context(
    context: ToolContext,
    source: ResolvedInput,
    snapshot: DocumentSnapshot,
) -> dict[str, JsonValue]:
    arguments = _arguments(context)
    constraints: list[JsonValue] = []
    if isinstance(arguments, dict):
        raw_constraints: object = arguments.get("hard_constraints")
        if isinstance(raw_constraints, list):
            constraint_values = cast("list[object]", raw_constraints)
            constraints = [
                str(value) for value in constraint_values if isinstance(value, str)
            ]
    return {
        "goal": context.request.goal,
        "format": source.format.value,
        "original_name": source.original_name,
        "output_label": _execution_output_label(context),
        "constraints": constraints,
        "snapshot": snapshot.model_dump(mode="json"),
    }


def _execution_output_label(context: ToolContext) -> str | None:
    arguments = context.request.execution_spec.get("arguments")
    if not isinstance(arguments, dict):
        return None
    value = cast("dict[str, object]", arguments).get("output_label")
    return value if isinstance(value, str) and value.strip() else None


def _apply_plan(
    context: ToolContext,
    source: ResolvedInput,
    snapshot: DocumentSnapshot,
    plan: BaseModel,
    output: Path,
) -> tuple[list[str], dict[str, object]]:
    if isinstance(plan, WordEditPlan):
        result = edit_word_document(
            source.path,
            output,
            workspace_root=context.workspace_root,
            plan=plan,
            office_gate=context.office_gate,
        )
        expected = _word_expected(plan)
        return list(result.warnings), expected
    if isinstance(plan, ExcelTransformPlan):
        arguments = _arguments(context)
        raw_recalculate: object = arguments.get("recalculate") if arguments else None
        recalculate = raw_recalculate is True
        recalculator: Callable[[Path, Path], None] | None = None
        if recalculate:
            def recalculate_excel(
                edited: Path,
                destination: Path,
            ) -> None:
                context.office_gate.recalculate_excel(
                    edited,
                    destination,
                    context.workspace_root,
                )

            recalculator = recalculate_excel
        result = transform_excel_document(
            source.path,
            output,
            workspace_root=context.workspace_root,
            plan=plan,
            recalculate=recalculate,
            recalculator=recalculator,
        )
        return list(result.warnings), dict(plan.expected_cells)
    if isinstance(plan, PowerPointEditPlan):
        result = edit_powerpoint_document(
            source.path,
            output,
            workspace_root=context.workspace_root,
            plan=plan,
        )
        return list(result.warnings), _ppt_expected(plan, snapshot)
    raise TypeError(f"unsupported edit plan: {type(plan).__name__}")


def _arguments(context: ToolContext) -> dict[str, object] | None:
    value = context.request.execution_spec.get("arguments")
    if not isinstance(value, dict):
        return None
    return cast("dict[str, object]", value)


def _word_expected(plan: WordEditPlan) -> dict[str, object]:
    values = [
        operation.text
        for operation in plan.operations
        if operation.text is not None and operation.text.strip()
    ]
    formatting = [
        {
            "locator": operation.locator,
            **{
                name: value
                for name, value in (
                    ("style_name", operation.style_name),
                    ("font_name", operation.font_name),
                    ("font_color", operation.font_color),
                    ("font_size_pt", operation.font_size_pt),
                    ("bold", operation.bold),
                    ("italic", operation.italic),
                    ("underline", operation.underline),
                    ("alignment", operation.alignment),
                    ("line_spacing", operation.line_spacing),
                    ("space_before_pt", operation.space_before_pt),
                    ("space_after_pt", operation.space_after_pt),
                    ("first_line_indent_pt", operation.first_line_indent_pt),
                    ("left_indent_pt", operation.left_indent_pt),
                    ("right_indent_pt", operation.right_indent_pt),
                    ("page_break_before", operation.page_break_before),
                )
                if value is not None
            },
        }
        for operation in plan.operations
        if operation.operation == "format_paragraph"
    ]
    expected: dict[str, object] = {}
    if values:
        expected["contains"] = values
    if formatting:
        expected["formatting"] = formatting
    margins = [
        {
            "section_index": operation.section_index,
            "margins_pt": operation.margins_pt,
        }
        for operation in plan.operations
        if operation.operation == "set_margins"
    ]
    if margins:
        expected["margins"] = margins
    return expected


def _ppt_expected(
    plan: PowerPointEditPlan,
    snapshot: DocumentSnapshot,
) -> dict[str, object]:
    slide_count = int(snapshot.metadata.get("slide_count", 0))
    slide_order = list(range(slide_count))
    formatting: list[dict[str, object]] = []
    theme_colors: dict[str, str] = {}
    next_added_identity = -1
    for operation in plan.operations:
        if operation.operation == "format_shape" and operation.slide_index is not None:
            if 0 <= operation.slide_index < len(slide_order):
                formatting.append(
                    {
                        "_slide_identity": slide_order[operation.slide_index],
                        "shape_id": operation.shape_id,
                        **{
                            name: value
                            for name, value in (
                                ("table_row", operation.table_row),
                                ("table_column", operation.table_column),
                                ("font_name", operation.font_name),
                                ("font_color", operation.font_color),
                                ("font_size_pt", operation.font_size_pt),
                                ("bold", operation.bold),
                                ("italic", operation.italic),
                            )
                            if value is not None
                        },
                    },
                )
        elif operation.operation in {"add_slide", "duplicate_slide"}:
            slide_order.append(next_added_identity)
            next_added_identity -= 1
        elif operation.operation == "delete_slide":
            if (
                operation.slide_index is not None
                and 0 <= operation.slide_index < len(slide_order)
            ):
                slide_order.pop(operation.slide_index)
        elif operation.operation == "reorder_slides" and operation.slide_order:
            if sorted(operation.slide_order) == list(range(len(slide_order))):
                slide_order = [slide_order[index] for index in operation.slide_order]
        elif operation.operation == "set_theme_colors":
            theme_colors.update(operation.theme_colors)
    final_positions = {
        identity: index for index, identity in enumerate(slide_order)
    }
    resolved_formatting: list[dict[str, object]] = []
    for item in formatting:
        identity = cast("int", item.pop("_slide_identity"))
        final_index = final_positions.get(identity)
        if final_index is not None:
            resolved_formatting.append(
                {
                    "slide_index": final_index,
                    **item,
                },
            )
    expected: dict[str, object] = {"slide_count": len(slide_order)}
    if resolved_formatting:
        expected["formatting"] = resolved_formatting
    if theme_colors:
        expected["theme_colors"] = theme_colors
    return expected


class OfficeEditHandler:
    async def execute(self, context: ToolContext) -> ToolResult:
        if len(context.inputs) != 1:
            return ToolResult.failed(
                "TOOL_INPUT_INVALID",
                "Office 编辑 Job 必须恰好包含一个输入文件",
            )
        source = context.inputs[0]
        if source.format not in {
            SupportedFormat.DOCX,
            SupportedFormat.XLSX,
            SupportedFormat.PPTX,
        }:
            return ToolResult.failed(
                "TOOL_NOT_REGISTERED",
                f"不支持的 Office 编辑格式: {source.format.value}",
            )
        try:
            snapshot = await asyncio.to_thread(_read_snapshot, source)
            plan = await context.gateway.generate_spec(
                _edit_context(context, source, snapshot),
                _PLAN_TYPES[source.format],
            )
        except ModelGatewayError:
            return ToolResult.failed(
                "MODEL_OUTPUT_INVALID",
                _MODEL_OUTPUT_INVALID_MESSAGE,
            )
        except DocumentToolError as exc:
            return ToolResult.failed(
                exc.code,
                _DOCUMENT_EDIT_FAILED_MESSAGE,
            )
        plan_json = plan.model_dump(mode="json")
        audit = edit_plan_audit(plan_json)
        output = context.staged_dir / f"result.{source.format.value}"
        try:
            warnings, expected = await asyncio.to_thread(
                _apply_plan,
                context,
                source,
                snapshot,
                plan,
                output,
            )
        except DocumentToolError as exc:
            return ToolResult(
                status="failed",
                summary=_DOCUMENT_EDIT_FAILED_MESSAGE,
                error_code=exc.code,
                error_message=_DOCUMENT_EDIT_FAILED_MESSAGE,
                plan_json=plan_json,
                evidence={"plan_sha256": audit["plan_sha256"]},
            )
        return ToolResult(
            status="warning" if warnings or snapshot.warnings else "succeeded",
            summary=f"已生成 {source.original_name} 的编辑副本",
            output_path=output,
            output_format=source.format,
            warnings=tuple(sorted({*warnings, *snapshot.warnings})),
            evidence={"plan_sha256": audit["plan_sha256"]},
            validation_expected=expected,
            plan_json=plan_json,
        )
