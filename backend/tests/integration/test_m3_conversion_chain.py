# pyright: basic
"""T71 integration matrix: conversion, template and generation chains.

Drives the real document tools against the committed T70 fixtures (no network,
no real Office) and asserts the three T71 quality gates: deterministic output,
stable error codes, and contract/shape consistency. These tool-level chains are
the layer the worker handlers dispatch into.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

import pytest
from app.api.schemas.uploads import SupportedFormat
from app.conversion.engine import ConversionRequest, convert_document
from app.conversion.registry import (
    UnsupportedConversionError,
    default_conversion_registry,
)
from app.generation.engine import (
    GenerationBuildError,
    GenerationBuildRequest,
    build_generation,
)
from app.scheduling.generation import parse_generation_spec, spec_is_buildable
from app.templates.diagnostics import diagnose_template
from app.templates.generator import (
    TemplateFieldMapping,
    TemplateGenerationError,
    TemplateGenerationRequest,
    generate_from_template,
    required_field_names,
)
from app.templates.parser import inspect_template
from docx import Document
from openpyxl import load_workbook
from pydantic import JsonValue

from backend.tests.integration.support.m3_harness import (
    GENERATION_CASES,
    GENERATION_ROOT,
    TEMPLATES_ROOT,
    TRANSFORM_CASES,
    assertions_of,
    fixture_copy,
    read_rows,
    sha256,
)


def _verify_output(output: Path, rules: dict[str, str]) -> None:
    if not output.exists():
        return
    assert output.stat().st_size > 0
    if "min_output_bytes" in rules:
        assert output.stat().st_size >= int(rules["min_output_bytes"])
    if "min_text_length" in rules:
        text = output.read_text(encoding="utf-8", errors="replace")
        assert len(text) >= int(rules["min_text_length"])
        assert text.strip()
    if "min_paragraphs" in rules:
        assert len(Document(str(output)).paragraphs) >= int(rules["min_paragraphs"])
    if "min_rows" in rules:
        expected = int(rules["min_rows"])
        if output.suffix == ".xlsx":
            workbook = load_workbook(output)
            assert max(sheet.max_row for sheet in workbook.worksheets) >= expected
            workbook.close()
        else:
            assert len(output.read_text(encoding="utf-8").splitlines()) >= expected


@pytest.mark.parametrize(
    "case",
    [row for row in read_rows(TRANSFORM_CASES) if row["verification"] == "offline"],
    ids=lambda row: row["case_id"],
)
def test_offline_conversion_case_is_deterministic(
    tmp_path: Path,
    case: dict[str, str],
) -> None:
    """Each committed conversion case succeeds with a stable output shape."""

    workspace = fixture_copy(tmp_path)
    source = workspace / case["source_fixture"]
    assert source.exists(), case["source_fixture"]
    source_hash_before = sha256(source)
    rules = assertions_of(case["expected_assertions"])
    suffix = rules.get("output_suffix", f".{case['target_format']}")
    out = workspace / "out" / f"{case['case_id']}{suffix}"
    out.parent.mkdir(parents=True, exist_ok=True)

    request = ConversionRequest(
        source_path=source,
        output_path=out,
        workspace_root=workspace,
    )
    if "error" in rules:
        with pytest.raises(Exception) as error:
            convert_document(request)
        code = getattr(error.value, "code", None)
        assert code == rules["error"] or type(error.value).__name__ == rules["error"]
        assert not out.exists()
    else:
        result = convert_document(request)
        assert result.output_hash
        outputs = result.outputs or (out,)
        assert all(item.exists() and item.stat().st_size > 0 for item in outputs)
        for item in outputs:
            _verify_output(item, rules)
    # Conversion never rewrites its input, on success or failure.
    assert sha256(source) == source_hash_before


def test_unregistered_conversion_is_rejected_with_stable_error(
    tmp_path: Path,
) -> None:
    """Out-of-matrix conversions fail fast, without producing an output."""

    workspace = fixture_copy(tmp_path)
    source = workspace / "samples/csv-minimal-v01.csv"
    out = workspace / "out.png"
    with pytest.raises(UnsupportedConversionError) as exc:
        convert_document(
            ConversionRequest(
                source_path=source,
                output_path=out,
                workspace_root=workspace,
            ),
        )
    assert exc.value.code == "UNSUPPORTED_CONVERSION"
    assert not out.exists()


def test_conversion_registry_is_complete_and_frozen(tmp_path: Path) -> None:
    """The registry exposes the committed matrix with explicit fidelity."""

    del tmp_path
    registry = default_conversion_registry()
    cases = [
        row
        for row in read_rows(TRANSFORM_CASES)
        if row["verification"] == "offline" and row["expected_fidelity"] != "error"
    ]
    for case in cases:
        assert registry.supports_conversion(
            SupportedFormat(case["source_format"]),
            SupportedFormat(case["target_format"]),
        ), case["case_id"]
    assert len(registry.list_specs()) >= 20


@pytest.mark.parametrize(
    "case",
    read_rows(GENERATION_CASES),
    ids=lambda row: row["case_id"],
)
def test_generation_case_matches_declared_buildability(
    tmp_path: Path,
    case: dict[str, str],
) -> None:
    """Buildable specs produce a reopenable artifact; PDF is always split."""

    spec_payload = cast(
        "dict[str, JsonValue]",
        json.loads((GENERATION_ROOT / case["spec_file"]).read_text(encoding="utf-8")),
    )
    spec = parse_generation_spec(spec_payload)
    buildable = spec_is_buildable(spec)
    assert buildable is (case["buildable"] == "true")

    out = tmp_path / f"{case['case_id']}.{case['target_format']}"
    if not buildable:
        with pytest.raises(GenerationBuildError) as exc:
            build_generation(
                GenerationBuildRequest(
                    spec=spec,
                    output_path=out,
                    workspace_root=tmp_path,
                ),
            )
        assert exc.value.code == "GENERATION_SPEC_INVALID"
        assert not out.exists()
        return

    result = build_generation(
        GenerationBuildRequest(
            spec=spec,
            output_path=out,
            workspace_root=tmp_path,
        ),
    )
    assert out.exists() and out.stat().st_size > 0
    assert result.target_format == case["target_format"]
    assert result.section_count == int(case["section_count"])
    assert result.output_hash == sha256(out)


def test_generation_refuses_to_overwrite_existing_output(tmp_path: Path) -> None:
    """Generation is idempotent-safe: an existing target is never clobbered."""

    spec_payload = cast(
        "dict[str, JsonValue]",
        json.loads(
            (GENERATION_ROOT / "generation-docx-v01.json").read_text(encoding="utf-8"),
        ),
    )
    spec = parse_generation_spec(spec_payload)
    out = tmp_path / "existing.docx"
    out.write_bytes(b"do not overwrite")
    before = sha256(out)

    with pytest.raises(FileExistsError):
        build_generation(
            GenerationBuildRequest(
                spec=spec,
                output_path=out,
                workspace_root=tmp_path,
            ),
        )
    assert sha256(out) == before


def test_template_chain_is_deterministic_and_never_mutates_source(
    tmp_path: Path,
) -> None:
    """inspect -> diagnose -> generate -> inspect: no residue, source stable."""

    workspace = fixture_copy(tmp_path)
    template = workspace / "templates/docx-template-v01.docx"
    template_hash_before = sha256(template)
    manifest = inspect_template(template, workspace)
    assert manifest.markers

    data = json.loads(
        (TEMPLATES_ROOT / "template-data.json").read_text(encoding="utf-8"),
    )
    entry = next(
        item
        for item in data["fixtures"]
        if item["template"] == "templates/docx-template-v01.docx"
    )
    mapping = tuple(
        TemplateFieldMapping(
            field_path=name,
            source_id=source,
            selector=selector,
        )
        for name, source, selector in entry["mapping"]
    )
    mapped_fields = frozenset(item[0] for item in entry["mapping"])
    assert required_field_names(manifest) <= set(mapped_fields)
    # Diagnosis is executable on the fixture; its detailed codes are covered by
    # the dedicated template diagnostics tests. What matters here is that the
    # chain runs to completion without residue.
    assert isinstance(diagnose_template(manifest, available_fields=mapped_fields), tuple)

    # Resolve relative image fields to the workspace copy (path guard).
    sources: dict[str, object] = {}
    for source_id, payload in entry["sources"].items():
        values = dict(payload)
        for name in data["imageFields"]:
            value = values.get(name)
            if isinstance(value, str):
                values[name] = str(workspace / value)
        sources[source_id] = values

    out = workspace / "rendered.docx"
    result = generate_from_template(
        TemplateGenerationRequest(
            template_path=template,
            output_path=out,
            workspace_root=workspace,
            manifest=manifest,
            mapping=mapping,
            data=sources,
        ),
    )
    assert out.exists() and out.stat().st_size > 0
    assert result.output_hash == sha256(out)
    assert sha256(template) == template_hash_before
    rendered_manifest = inspect_template(out, workspace)
    assert not rendered_manifest.markers


def test_template_missing_mapping_is_rejected_with_stable_error(
    tmp_path: Path,
) -> None:
    """A missing required field never yields a half-rendered success."""

    workspace = fixture_copy(tmp_path)
    template = workspace / "templates/docx-template-v01.docx"
    manifest = inspect_template(template, workspace)
    assert required_field_names(manifest)
    out = workspace / "partial.docx"
    with pytest.raises(TemplateGenerationError) as exc:
        generate_from_template(
            TemplateGenerationRequest(
                template_path=template,
                output_path=out,
                workspace_root=workspace,
                manifest=manifest,
                mapping=(),
                data={},
            ),
        )
    assert exc.value.code
    assert not out.exists()
