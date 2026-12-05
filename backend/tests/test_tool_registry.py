# pyright: basic
"""Tool Registry tests: the catalog the compiler and the executor share."""

from __future__ import annotations

import pytest
from app.scheduling.capabilities import (
    COMPOSE_TOOL,
    CONVERT_TOOL,
    EDIT_TOOL,
    GENERATE_TOOL,
    READ_TOOL,
    TEMPLATE_TOOL,
)
from app.tools.registry import (
    ToolNotRegisteredError,
    ToolRegistry,
    ToolSpec,
    default_tool_registry,
)


def test_default_registry_exposes_every_capability_tool() -> None:
    registry = default_tool_registry()

    assert registry.names() == tuple(
        sorted(
            (
                READ_TOOL,
                EDIT_TOOL,
                CONVERT_TOOL,
                GENERATE_TOOL,
                TEMPLATE_TOOL,
                COMPOSE_TOOL,
            ),
        ),
    )
    assert len(registry) == 6


def test_registry_gives_each_job_type_exactly_one_tool() -> None:
    registry = default_tool_registry()
    job_types = {spec.job_type for spec in registry.specs()}

    assert job_types == {
        "read",
        "edit",
        "convert",
        "template_generate",
        "generate_from_scratch",
        "image_compose",
    }
    for job_type in job_types:
        assert registry.by_job_type(job_type).job_type == job_type


def test_specs_are_path_free_and_declare_deliverables() -> None:
    for spec in default_tool_registry().specs():
        assert "/" not in spec.name and "\\" not in spec.name
        assert "path" not in str(spec.request_schema).lower()
        assert spec.deliverable is (spec.name != READ_TOOL)


def test_read_tool_only_supports_text_formats() -> None:
    read = default_tool_registry().get(READ_TOOL)

    assert read.supports("md")
    assert read.supports("csv")
    assert not read.supports("docx")


def test_conversion_tool_checks_both_ends_of_the_pair() -> None:
    convert = default_tool_registry().get(CONVERT_TOOL)

    assert convert.supports("md", "docx")
    assert convert.supports("png", "pdf")
    assert not convert.supports("md", "mp4")
    assert not convert.supports("md", "mp4")


def test_unknown_tool_is_rejected_by_name() -> None:
    registry = default_tool_registry()

    with pytest.raises(ToolNotRegisteredError):
        registry.get("document.teleport")
    with pytest.raises(ToolNotRegisteredError):
        registry.by_job_type("teleport")
    assert "document.teleport" not in registry


def test_duplicate_registration_is_rejected() -> None:
    registry = ToolRegistry()
    spec = ToolSpec(
        name="document.read",
        version=1,
        job_type="read",
        description="读取",
        deliverable=False,
    )
    registry.register(spec)

    with pytest.raises(ValueError):
        registry.register(spec)
    with pytest.raises(ValueError):
        registry.register(
            ToolSpec(
                name="document.read.v2",
                version=2,
                job_type="read",
                description="重复的 Job 类型",
                deliverable=False,
            ),
        )
