# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
"""Registry-facing specifications for BE3 document tools."""

from __future__ import annotations

import copy
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.documents.excel.editor import ExcelTransformPlan
from app.documents.ppt.editor import PowerPointEditPlan
from app.documents.word.editor import WordEditPlan


class DocumentToolSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    description: str
    request_schema: dict[str, Any]


class ReadToolRequest(BaseModel):
    artifact_id: str


class EditToolRequest(BaseModel):
    source_artifact_id: str
    output_slot: str
    plan: dict[str, Any]


class ExcelTransformToolRequest(EditToolRequest):
    recalculate: bool = False


def _spec(
    name: str,
    description: str,
    schema: dict[str, Any],
) -> DocumentToolSpec:
    return DocumentToolSpec(
        name=name,
        description=description,
        request_schema=_sanitize_tool_schema(schema),
    )


def _sanitize_tool_schema(value: Any) -> Any:
    """Remove filesystem coordinates from model-visible registry schemas."""
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for key, child in value.items():
            if key.endswith("_path") or key in {
                "source_path",
                "output_path",
                "workspace_root",
            }:
                continue
            if key == "required" and isinstance(child, list):
                sanitized[key] = [
                    item
                    for item in child
                    if isinstance(item, str)
                    and not item.endswith("_path")
                    and item not in {"source_path", "output_path", "workspace_root"}
                ]
            elif key == "properties" and isinstance(child, dict):
                properties = {
                    name: _sanitize_tool_schema(property_schema)
                    for name, property_schema in child.items()
                    if not name.endswith("_path")
                }
                sanitized[key] = properties
            else:
                sanitized[key] = _sanitize_tool_schema(child)
        return sanitized
    if isinstance(value, list):
        return [_sanitize_tool_schema(item) for item in value]
    return copy.deepcopy(value)


_WORD_PLAN_SCHEMA = WordEditPlan.model_json_schema()
_EXCEL_PLAN_SCHEMA = ExcelTransformPlan.model_json_schema()
_PPT_PLAN_SCHEMA = PowerPointEditPlan.model_json_schema()

DOCUMENT_TOOL_SPECS: dict[str, DocumentToolSpec] = {
    "pdf.read": _spec(
        "pdf.read",
        (
            "Extract page-aware PDF text and coordinates, using vision OCR for "
            "pages without a text layer, without modifying the source."
        ),
        ReadToolRequest.model_json_schema(),
    ),
    "word.read": _spec(
        "word.read",
        "Read DOCX body, tables, styles, headers, footers, and TOC locators.",
        ReadToolRequest.model_json_schema(),
    ),
    "word.edit": _spec(
        "word.edit",
        (
            "Edit DOCX text, tables, headers, and footers, including controlled "
            "paragraph and table-row insertion or deletion."
        ),
        EditToolRequest.model_json_schema() | {"x-plan-schema": _WORD_PLAN_SCHEMA},
    ),
    "word.format": _spec(
        "word.format",
        (
            "Format DOCX run color/fonts, paragraph alignment, indentation, "
            "spacing, page breaks, and section margins."
        ),
        EditToolRequest.model_json_schema() | {"x-plan-schema": _WORD_PLAN_SCHEMA},
    ),
    "excel.read": _spec(
        "excel.read",
        "Read XLSX sheets, cells, formula caches, merged ranges, and chart relationships.",
        ReadToolRequest.model_json_schema(),
    ),
    "excel.transform": _spec(
        "excel.transform",
        (
            "Clean, convert column types, deduplicate, filter, sort, summarize, "
            "fill formulas, add basic charts, and verify a new XLSX workbook."
        ),
        ExcelTransformToolRequest.model_json_schema()
        | {"x-plan-schema": _EXCEL_PLAN_SCHEMA},
    ),
    "ppt.read": _spec(
        "ppt.read",
        "Read PPTX slides, shapes, tables, notes, and complex-object warnings.",
        ReadToolRequest.model_json_schema(),
    ),
    "ppt.edit": _spec(
        "ppt.edit",
        (
            "Edit PPTX text, table cells, notes, and shape positions in a new "
            "presentation."
        ),
        EditToolRequest.model_json_schema() | {"x-plan-schema": _PPT_PLAN_SCHEMA},
    ),
    "ppt.layout": _spec(
        "ppt.layout",
        (
            "Add, duplicate, delete, reorder, align, distribute, and theme PPTX "
            "slides in a new presentation."
        ),
        EditToolRequest.model_json_schema() | {"x-plan-schema": _PPT_PLAN_SCHEMA},
    ),
}
