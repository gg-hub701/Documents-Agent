from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.schemas.events import TemplateDiagnosedEventData
from app.api.schemas.templates import (
    TemplateDataSourceView,
    TemplateDiagnosticView,
    TemplateFieldMappingView,
    TemplateInspectionDetail,
)
from app.api.schemas.uploads import SupportedFormat, UploadPreflight
from app.application.events import append_event
from app.infrastructure.db.models.upload import (
    TemplateInspection,
    UploadedFile,
)
from app.templates.diagnostics import diagnose_template
from app.templates.generator import required_field_names
from app.templates.parser import inspect_template

_OFFICE_TEMPLATE_FORMATS = {
    SupportedFormat.DOCX,
    SupportedFormat.XLSX,
    SupportedFormat.PPTX,
}
_DATA_SOURCE_FORMATS = {
    SupportedFormat.CSV,
    SupportedFormat.XLSX,
}


class TemplateInspectionNotFoundError(LookupError):
    pass


class TemplateInspectionService:
    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, *, task_id: UUID, inspection_id: UUID) -> TemplateInspectionDetail:
        statement = (
            select(TemplateInspection)
            .join(
                UploadedFile,
                UploadedFile.id == TemplateInspection.uploaded_file_id,
            )
            .where(
                TemplateInspection.id == str(inspection_id),
                UploadedFile.task_id == str(task_id),
            )
        )
        inspection = self._session.scalar(statement)
        if inspection is None:
            raise TemplateInspectionNotFoundError

        manifest = inspection.manifest_json or {}
        mapping_payload = inspection.mapping_json or {}
        raw_mappings = mapping_payload.get("mappings", [])
        raw_sources = mapping_payload.get("data_sources", [])
        return TemplateInspectionDetail(
            inspection_id=UUID(inspection.id),
            task_id=task_id,
            status=cast(Any, inspection.status),
            diagnostics=[
                TemplateDiagnosticView.model_validate(item)
                for item in inspection.diagnostics_json
            ],
            required_fields=[
                str(field) for field in cast(list[Any], manifest.get("required_fields", []))
            ],
            mappings=[
                TemplateFieldMappingView.model_validate(item)
                for item in cast(list[Any], raw_mappings)
            ],
            data_sources=[
                TemplateDataSourceView.model_validate(item)
                for item in cast(list[Any], raw_sources)
            ],
        )


def create_template_inspections(
    session: Session,
    *,
    task_id: str,
    turn_id: str,
    workspace_root: Path,
    uploaded_files: list[UploadedFile],
    created_at: datetime | None = None,
) -> list[TemplateInspection]:
    """Inspect likely Office templates and persist their diagnostics."""

    now = created_at or datetime.now(UTC)
    template_files = [
        uploaded
        for uploaded in uploaded_files
        if _is_template_candidate(uploaded)
    ]
    if not template_files:
        return []

    session.flush()
    data_sources = [
        {
            "source_id": uploaded.id,
            "label": uploaded.original_name,
            "role": "data_source",
        }
        for uploaded in uploaded_files
        if uploaded.format in {item.value for item in _DATA_SOURCE_FORMATS}
        and uploaded not in template_files
    ]
    inspections: list[TemplateInspection] = []
    for uploaded in template_files:
        template_path = workspace_root / uploaded.stored_name
        try:
            manifest = inspect_template(
                template_path,
                workspace_root,
                template_format=SupportedFormat(uploaded.format),
            )
            if not _has_template_content(manifest):
                continue
            diagnostics = diagnose_template(manifest)
            status = _diagnosis_status(diagnostics)
            required_fields = sorted(required_field_names(manifest))
            diagnostic_payload = [asdict(diagnostic) for diagnostic in diagnostics]
        except Exception:
            status = "failed"
            required_fields = []
            diagnostic_payload = [
                {
                    "code": "TEMPLATE_INSPECTION_FAILED",
                    "severity": "error",
                    "message": "Template could not be inspected safely.",
                    "locator": {"part": "template"},
                    "suggestion": "Replace the file with a valid Office template.",
                    "blocks_generation": True,
                }
            ]
        inspection = TemplateInspection(
            uploaded_file_id=uploaded.id,
            format=uploaded.format,
            engine_version=1,
            status=status,
            manifest_json={
                "required_fields": required_fields,
            },
            diagnostics_json=diagnostic_payload,
            mapping_json={
                "mappings": [],
                "data_sources": data_sources,
            },
            created_at=now,
            finished_at=now,
        )
        session.add(inspection)
        session.flush()
        append_event(
            session,
            task_id=task_id,
            turn_id=turn_id,
            job_id=None,
            event_type="template.diagnosed",
            severity=_diagnosis_severity(status),
            message=f"模板诊断{_status_label(status)}",
            data=TemplateDiagnosedEventData(
                inspection_id=UUID(inspection.id),
                status=status,
            ),
            created_at=now,
        )
        inspections.append(inspection)
    return inspections


def _is_template_candidate(uploaded: UploadedFile) -> bool:
    try:
        file_format = SupportedFormat(uploaded.format)
        preflight = UploadPreflight.model_validate(uploaded.preflight_json)
    except ValueError:
        return False
    return file_format in _OFFICE_TEMPLATE_FORMATS and preflight.template_candidate


def _diagnosis_status(
    diagnostics: tuple[Any, ...],
) -> Literal["succeeded", "warning", "blocked"]:
    if any(item.blocks_generation for item in diagnostics):
        return "blocked"
    if any(item.severity == "warning" for item in diagnostics):
        return "warning"
    return "succeeded"


def _has_template_content(manifest: Any) -> bool:
    return bool(
        manifest.markers
        or manifest.syntax_issues
        or any(
            relationship.target_mode == "External"
            for relationship in manifest.relationships
        )
    )


def _diagnosis_severity(status: str) -> str:
    if status == "blocked":
        return "error"
    if status == "warning":
        return "warning"
    return "info"


def _status_label(status: str) -> str:
    if status == "blocked":
        return "未通过"
    if status == "warning":
        return "有警告"
    return "通过"
