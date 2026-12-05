from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.dependencies import get_session
from app.api.errors import AppError, ErrorCode
from app.api.schemas.templates import TemplateInspectionDetail
from app.application.template_inspections import (
    TemplateInspectionNotFoundError,
    TemplateInspectionService,
)

router = APIRouter(prefix="/api/v1/tasks", tags=["templates"])


@router.get(
    "/{task_id}/template-inspections/{inspection_id}",
    response_model=TemplateInspectionDetail,
)
def get_template_inspection(
    task_id: UUID,
    inspection_id: UUID,
    session: Annotated[Session, Depends(get_session)],
) -> TemplateInspectionDetail:
    try:
        return TemplateInspectionService(session).get(
            task_id=task_id,
            inspection_id=inspection_id,
        )
    except TemplateInspectionNotFoundError as exc:
        raise AppError(
            code=ErrorCode.TEMPLATE_INSPECTION_NOT_FOUND,
            message="模板检查记录不存在",
            status_code=404,
        ) from exc
