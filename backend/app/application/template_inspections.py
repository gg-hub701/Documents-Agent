from __future__ import annotations

from typing import Any, cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.schemas.templates import (
    TemplateDataSourceView,
    TemplateDiagnosticView,
    TemplateFieldMappingView,
    TemplateInspectionDetail,
)
from app.infrastructure.db.models.upload import TemplateInspection, UploadedFile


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
