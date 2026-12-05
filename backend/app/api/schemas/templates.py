from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import Field

from app.api.schemas.common import ContractModel
from app.api.schemas.uploads import FileRole


class TemplateLocatorView(ContractModel):
    part: str
    paragraph_index: int | None = None
    run_start: int | None = None
    run_end: int | None = None
    char_start: int | None = None
    char_end: int | None = None
    table_index: int | None = None
    row_index: int | None = None
    cell_index: int | None = None
    sheet_name: str | None = None
    row_number: int | None = None
    column_number: int | None = None
    unit_start_row: int | None = None
    unit_end_row: int | None = None
    slide_index: int | None = None
    slide_number: int | None = None
    shape_id: int | None = None
    shape_name: str | None = None
    shape_path: list[int] = Field(default_factory=list[int])


class TemplateDiagnosticView(ContractModel):
    code: str
    severity: Literal["warning", "error"]
    message: str
    locator: TemplateLocatorView
    suggestion: str
    blocks_generation: bool


class TemplateFieldMappingView(ContractModel):
    field_path: str
    source_id: str
    selector: str


class TemplateDataSourceView(ContractModel):
    source_id: str
    label: str
    role: FileRole


class TemplateInspectionDetail(ContractModel):
    inspection_id: UUID
    task_id: UUID
    status: Literal["queued", "succeeded", "warning", "blocked", "failed"]
    diagnostics: list[TemplateDiagnosticView] = Field(
        default_factory=list[TemplateDiagnosticView]
    )
    required_fields: list[str] = Field(default_factory=list[str])
    mappings: list[TemplateFieldMappingView] = Field(
        default_factory=list[TemplateFieldMappingView]
    )
    data_sources: list[TemplateDataSourceView] = Field(
        default_factory=list[TemplateDataSourceView]
    )
