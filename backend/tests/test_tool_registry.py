# pyright: basic
from pathlib import Path

import pytest
from app.api.schemas.uploads import SupportedFormat

from backend.app.worker.tool_registry import (
    ToolDispatchError,
    ToolRegistry,
    ToolResult,
)


class ReadHandler:
    async def execute(self, context):
        del context
        return ToolResult.succeeded("read")


class EditHandler:
    async def execute(self, context):
        del context
        return ToolResult.succeeded("edit")


def test_registry_resolves_same_tool_by_format(tmp_path: Path) -> None:
    registry = ToolRegistry()
    registry.register(
        "document.read",
        {SupportedFormat.DOCX, SupportedFormat.XLSX, SupportedFormat.PPTX},
        ReadHandler(),
    )
    registry.register(
        "document.edit",
        {SupportedFormat.DOCX},
        EditHandler(),
    )

    assert registry.resolve("document.read", SupportedFormat.XLSX).__class__ is ReadHandler
    assert registry.resolve("document.edit", SupportedFormat.DOCX).__class__ is EditHandler


def test_registry_rejects_unknown_tool_with_stable_code() -> None:
    registry = ToolRegistry()

    with pytest.raises(ToolDispatchError) as exc_info:
        registry.resolve("missing.tool", SupportedFormat.DOCX)

    assert exc_info.value.code == "TOOL_NOT_REGISTERED"
