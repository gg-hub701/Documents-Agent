"""Tool and conversion capabilities the Plan Compiler is allowed to rely on.

``Design.md`` 4.2 makes the Conversion Registry its own component (T50, BE4).
Until it exists, the Plan Compiler depends on this narrow protocol so the
registry can replace the static M1 table without touching compiler code.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from app.api.schemas.uploads import SupportedFormat
from app.conversion.registry import ConversionRegistry, default_conversion_registry

READ_TOOL = "document.read"
EDIT_TOOL = "document.edit"
CONVERT_TOOL = "document.convert"
GENERATE_TOOL = "document.generate"
TEMPLATE_TOOL = "template.generate"
COMPOSE_TOOL = "image.compose"

_M1_TOOLS = frozenset(
    {
        READ_TOOL,
        EDIT_TOOL,
        CONVERT_TOOL,
        GENERATE_TOOL,
        TEMPLATE_TOOL,
        COMPOSE_TOOL,
    },
)
_IMAGE_FORMATS = (
    SupportedFormat.PNG,
    SupportedFormat.JPEG,
    SupportedFormat.WEBP,
)

# Provisional M1 subset of the P0 conversion matrix. The versioned registry
# added by T50 becomes the single source of truth and replaces this table.
_M1_CONVERSIONS = frozenset(
    {
        (SupportedFormat.CSV, SupportedFormat.XLSX),
        (SupportedFormat.XLSX, SupportedFormat.CSV),
        (SupportedFormat.TXT, SupportedFormat.MD),
        (SupportedFormat.MD, SupportedFormat.TXT),
        (SupportedFormat.DOCX, SupportedFormat.TXT),
        (SupportedFormat.DOCX, SupportedFormat.MD),
        (SupportedFormat.PPTX, SupportedFormat.TXT),
        (SupportedFormat.PPTX, SupportedFormat.MD),
        (SupportedFormat.DOCX, SupportedFormat.PDF),
        (SupportedFormat.XLSX, SupportedFormat.PDF),
        (SupportedFormat.PPTX, SupportedFormat.PDF),
    },
) | frozenset(
    (source, target)
    for source in _IMAGE_FORMATS
    for target in _IMAGE_FORMATS
    if source is not target
)


class CapabilityDirectory(Protocol):
    """Read-only capability view used while validating a plan."""

    def supports_tool(self, tool: str) -> bool: ...

    def supports_conversion(
        self,
        source: SupportedFormat,
        target: SupportedFormat,
    ) -> bool: ...


@dataclass(frozen=True, slots=True)
class StaticCapabilityDirectory:
    tools: frozenset[str]
    conversions: frozenset[tuple[SupportedFormat, SupportedFormat]]

    @classmethod
    def m1_default(cls) -> StaticCapabilityDirectory:
        return cls(tools=_M1_TOOLS, conversions=_M1_CONVERSIONS)

    def supports_tool(self, tool: str) -> bool:
        return tool in self.tools

    def supports_conversion(
        self,
        source: SupportedFormat,
        target: SupportedFormat,
    ) -> bool:
        return (source, target) in self.conversions


@dataclass(frozen=True, slots=True)
class BE4CapabilityDirectory:
    registry: ConversionRegistry
    tools: frozenset[str] = _M1_TOOLS

    @classmethod
    def default(cls) -> BE4CapabilityDirectory:
        return cls(registry=default_conversion_registry())

    def supports_tool(self, tool: str) -> bool:
        return tool in self.tools

    def supports_conversion(
        self,
        source: SupportedFormat,
        target: SupportedFormat,
    ) -> bool:
        return self.registry.supports_conversion(source, target)
