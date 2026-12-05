# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
from __future__ import annotations

import json

from backend.app.documents.tools import DOCUMENT_TOOL_SPECS


def test_be3_p0_tool_specs_are_exposed_for_registry_integration() -> None:
    expected = {
        "pdf.read",
        "word.read",
        "word.edit",
        "word.format",
        "excel.read",
        "excel.transform",
        "ppt.read",
        "ppt.edit",
        "ppt.layout",
    }

    assert expected == set(DOCUMENT_TOOL_SPECS)
    for name in expected:
        spec = DOCUMENT_TOOL_SPECS[name]
        assert spec.name == name
        assert spec.request_schema["type"] == "object"
        assert spec.description
        properties = spec.request_schema["properties"]
        assert "source_path" not in properties
        assert "workspace_root" not in properties
        assert "output_path" not in properties


def test_nested_tool_plan_schemas_do_not_expose_filesystem_paths() -> None:
    def collect_keys(value: object) -> set[str]:
        if isinstance(value, dict):
            keys = set(value)
            for child in value.values():
                keys.update(collect_keys(child))
            return keys
        if isinstance(value, list):
            keys: set[str] = set()
            for child in value:
                keys.update(collect_keys(child))
            return keys
        return set()

    for spec in DOCUMENT_TOOL_SPECS.values():
        keys = collect_keys(spec.request_schema)
        assert not {key for key in keys if key.endswith("_path")}

    ppt_schema = json.dumps(
        DOCUMENT_TOOL_SPECS["ppt.edit"].request_schema,
    )
    assert "image_artifact_id" not in ppt_schema


def test_office_tool_descriptions_match_supported_capabilities() -> None:
    assert "OCR" in DOCUMENT_TOOL_SPECS["pdf.read"].description
    assert "insertion" in DOCUMENT_TOOL_SPECS["word.edit"].description
    assert "color" in DOCUMENT_TOOL_SPECS["word.format"].description
    assert "formula" in DOCUMENT_TOOL_SPECS["excel.transform"].description
    assert "table cells" in DOCUMENT_TOOL_SPECS["ppt.edit"].description
    assert "duplicate" in DOCUMENT_TOOL_SPECS["ppt.layout"].description
    assert "picture" not in DOCUMENT_TOOL_SPECS["ppt.edit"].description
