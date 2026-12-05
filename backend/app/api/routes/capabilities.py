from __future__ import annotations

from fastapi import APIRouter

from app.api.schemas.capabilities import (
    ConversionCapabilities,
    ConversionCapabilityItem,
    ToolCapabilities,
    ToolCapabilityItem,
)
from app.api.schemas.tasks import JobType
from app.api.schemas.uploads import SupportedFormat
from app.conversion.registry import default_conversion_registry
from app.tools.registry import default_tool_registry

router = APIRouter(prefix="/api/v1/capabilities", tags=["capabilities"])


@router.get("/conversions", response_model=ConversionCapabilities)
async def list_conversions() -> ConversionCapabilities:
    registry = default_conversion_registry()
    return ConversionCapabilities(
        version=registry.version,
        items=[
            ConversionCapabilityItem(
                source=spec.key.source,
                target=spec.key.target,
                fidelity=spec.fidelity,
                input_rules=list(spec.input_rules),
                output_rules=list(spec.output_rules),
                validators=list(spec.validators),
                version=spec.version,
            )
            for spec in registry.list_specs()
        ],
    )


@router.get("/tools", response_model=ToolCapabilities)
async def list_tools() -> ToolCapabilities:
    registry = default_tool_registry()
    return ToolCapabilities(
        version=1,
        items=[
            ToolCapabilityItem(
                name=spec.name,
                version=spec.version,
                job_type=JobType(spec.job_type),
                description=spec.description,
                deliverable=spec.deliverable,
                input_formats=[
                    SupportedFormat(item) for item in spec.input_formats
                ],
                output_formats=[
                    SupportedFormat(item) for item in spec.output_formats
                ],
            )
            for spec in registry.specs()
        ],
    )
