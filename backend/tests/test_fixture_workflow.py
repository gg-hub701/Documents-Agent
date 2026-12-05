# pyright: basic
"""Offline checks for the template, conversion and generation fixtures (T70)."""

from __future__ import annotations

import csv
import hashlib
import json
import shutil
import zipfile
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import TypedDict, cast

import pymupdf
import pytest
from app.api.schemas.uploads import SupportedFormat
from app.conversion.engine import ConversionRequest, convert_document
from app.conversion.registry import default_conversion_registry
from app.generation.engine import GenerationBuildError, GenerationBuildRequest, build_generation
from app.scheduling.generation import GenerationSpec, parse_generation_spec, spec_is_buildable
from app.templates.generator import (
    TemplateFieldMapping,
    TemplateGenerationRequest,
    generate_from_template,
)
from app.templates.parser import inspect_template
from docx import Document
from openpyxl import load_workbook
from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pydantic import JsonValue

FIXTURE_ROOT = Path(__file__).resolve().parents[2] / "data" / "fixture"
TEMPLATES_ROOT = FIXTURE_ROOT / "templates"
TEMPLATE_MANIFEST = TEMPLATES_ROOT / "template-manifest.csv"
TEMPLATE_DATA = TEMPLATES_ROOT / "template-data.json"
TEMPLATE_EXPECTED = TEMPLATES_ROOT / "expected"
TRANSFORM_CASES = FIXTURE_ROOT / "transform" / "transform-cases.csv"
GENERATION_ROOT = FIXTURE_ROOT / "cases"
GENERATION_CASES = GENERATION_ROOT / "generation-cases.csv"

TEMPLATE_FORMATS = {"docx", "xlsx", "pptx"}
OFFICE_PDF_SOURCES = {"docx", "xlsx", "pptx"}


class RenderFixture(TypedDict):
    template: str
    sources: dict[str, dict[str, object]]
    mapping: list[list[str]]


class TemplateData(TypedDict):
    imageFields: list[str]
    fixtures: list[RenderFixture]


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as source:
        return [dict(row) for row in csv.DictReader(source)]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _assertions(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in text.split(";"):
        if not item.strip():
            continue
        key, _, value = item.partition("=")
        result[key.strip()] = value.strip()
    return result


def _fixture_copy(tmp_path: Path) -> Path:
    copy = tmp_path / "fixture"
    shutil.copytree(FIXTURE_ROOT, copy)
    return copy


# --------------------------------------------------------------------------- #
# templates/
# --------------------------------------------------------------------------- #
def _load_template_data() -> TemplateData:
    return cast("TemplateData", json.loads(TEMPLATE_DATA.read_text(encoding="utf-8")))


def _render_data(
    fixture: RenderFixture,
    image_fields: set[str],
    workspace_root: Path,
) -> dict[str, dict[str, object]]:
    sources: dict[str, dict[str, object]] = {}
    for source_id, source in fixture["sources"].items():
        payload = dict(source)
        for name in image_fields:
            value = payload.get(name)
            if isinstance(value, str):
                payload[name] = str(workspace_root / value)
        sources[source_id] = payload
    return sources


def _dump_docx(path: Path) -> dict[str, object]:
    document = Document(str(path))
    return {
        "paragraph_texts": [paragraph.text for paragraph in document.paragraphs],
        "table_cells": [
            [cell.text for cell in row.cells] for row in document.tables[0].rows
        ],
        "inline_images": len(document.inline_shapes),
        "footer_texts": [paragraph.text for paragraph in document.sections[0].footer.paragraphs],
    }


def _dump_xlsx(path: Path) -> dict[str, object]:
    workbook = load_workbook(path)
    sheet = workbook["Report"]
    cells = {
        cell.coordinate: cell.value
        for row in sheet.iter_rows(min_row=1, max_row=sheet.max_row, max_col=3)
        for cell in row
        if cell.value is not None
    }
    result = {
        "sheet_names": workbook.sheetnames,
        "sheet": sheet.title,
        "max_row": sheet.max_row,
        "max_column": sheet.max_column,
        "cells": cells,
        "images": len(cast("list[object]", getattr(sheet, "_images", []))),
    }
    workbook.close()
    return result


def _dump_pptx(path: Path) -> dict[str, object]:
    presentation = Presentation(str(path))
    slides = []
    for slide in presentation.slides:
        texts = []
        for shape in slide.shapes:
            frame = getattr(shape, "text_frame", None)
            if frame is not None:
                texts.append(cast("str", frame.text))
        pictures = sum(
            1 for shape in slide.shapes if shape.shape_type == MSO_SHAPE_TYPE.PICTURE
        )
        slides.append({"texts": texts, "pictures": pictures})
    return {"slide_count": len(presentation.slides), "slides": slides}


_DUMPS = {"docx": _dump_docx, "xlsx": _dump_xlsx, "pptx": _dump_pptx}


def test_template_manifest_matches_template_bytes_and_markers() -> None:
    rows = _rows(TEMPLATE_MANIFEST)

    assert {row["template_file"] for row in rows} == {
        path.name for path in TEMPLATES_ROOT.iterdir() if path.suffix in {".docx", ".xlsx", ".pptx"}
    }
    for row in rows:
        path = TEMPLATES_ROOT / row["template_file"]
        manifest = inspect_template(path, FIXTURE_ROOT)

        assert row["format"] in TEMPLATE_FORMATS
        assert int(row["file_size"]) == path.stat().st_size
        assert row["sha256_hash"] == _sha256(path)
        assert int(row["marker_count"]) == len(manifest.markers)
        assert int(row["field_markers"]) == manifest.marker_counts.get("field", 0)
        assert int(row["repeat_markers"]) == manifest.marker_counts.get("repeat", 0)
        assert int(row["optional_markers"]) == manifest.marker_counts.get("optional", 0)
        assert int(row["image_markers"]) == manifest.marker_counts.get("image", 0)
        assert int(row["syntax_issues"]) == len(manifest.syntax_issues)
        assert not manifest.syntax_issues
        assert not manifest.warnings
        assert not manifest.relationships
        assert any(
            marker.name == row["repeat_unit"] and marker.role == "start"
            for marker in manifest.markers
        )


def test_template_packages_have_no_external_relationships() -> None:
    for path in sorted(TEMPLATES_ROOT.glob("*-template-v01.*")):
        with zipfile.ZipFile(path) as archive:
            assert archive.testzip() is None
            for name in archive.namelist():
                if name.endswith(".rels"):
                    assert b'TargetMode="External"' not in archive.read(name)


def test_templates_render_to_the_committed_expected_output(tmp_path: Path) -> None:
    workspace = _fixture_copy(tmp_path)
    data = _load_template_data()
    image_fields = set(data["imageFields"])
    rows = {row["template_file"]: row for row in _rows(TEMPLATE_MANIFEST)}

    for fixture in data["fixtures"]:
        template = workspace / fixture["template"]
        raw_manifest = inspect_template(template, workspace)
        output = workspace / "render" / template.name
        output.parent.mkdir(parents=True, exist_ok=True)

        generate_from_template(
            TemplateGenerationRequest(
                template_path=template,
                output_path=output,
                workspace_root=workspace,
                manifest=raw_manifest,
                mapping=tuple(
                    TemplateFieldMapping(*item) for item in fixture["mapping"]
                ),
                data=_render_data(fixture, image_fields, workspace),
            )
        )

        expected_path = TEMPLATE_EXPECTED / f"{template.stem}.expected.json"
        expected = json.loads(expected_path.read_text(encoding="utf-8"))
        assert expected["template"] == template.name
        assert expected["format"] == rows[template.name]["format"]

        dump = _DUMPS[template.suffix.lstrip(".")](output)
        assert dump == expected["assertions"]
        assert "{{" not in json.dumps(dump, ensure_ascii=False)


# --------------------------------------------------------------------------- #
# transform/
# --------------------------------------------------------------------------- #
def test_transform_cases_reference_registered_conversions() -> None:
    registry = default_conversion_registry()
    rows = _rows(TRANSFORM_CASES)

    assert rows
    assert len({row["case_id"] for row in rows}) == len(rows)
    for row in rows:
        source = SupportedFormat(row["source_format"])
        target = SupportedFormat(row["target_format"])
        source_path = FIXTURE_ROOT / row["source_fixture"]

        assert source_path.is_file(), row["source_fixture"]
        assert registry.supports_conversion(source, target), row["case_id"]
        assert registry.get(source, target).fidelity == row["expected_fidelity"]

        if row["verification"] == "office_gate":
            assert row["source_format"] in OFFICE_PDF_SOURCES
            assert row["target_format"] == "pdf"
        else:
            assert row["verification"] == "offline"


def _open_output(path: Path) -> None:
    suffix = path.suffix.lower()
    if suffix == ".docx":
        Document(str(path))
    elif suffix == ".xlsx":
        workbook = load_workbook(path)
        workbook.close()
    elif suffix == ".pptx":
        Presentation(str(path))
    elif suffix == ".pdf":
        document = pymupdf.open(path)
        document.close()
    elif suffix == ".png":
        with Image.open(path) as image:
            assert image.width > 0
    elif suffix in {".txt", ".md", ".csv"}:
        path.read_text(encoding="utf-8")
    else:
        raise AssertionError(f"unhandled output suffix: {suffix}")


def _verify_output(
    output: Path,
    outputs: tuple[Path, ...],
    rules: Mapping[str, str],
) -> None:
    target = outputs[0] if output.is_dir() else output
    if "output_suffix" in rules:
        assert target.suffix == rules["output_suffix"], target.name
    if "min_output_bytes" in rules:
        assert target.stat().st_size >= int(rules["min_output_bytes"])
    if "min_outputs" in rules:
        assert len(outputs) >= int(rules["min_outputs"])
    if "must_open" in rules:
        _open_output(target)
    if "min_text_length" in rules:
        text = target.read_text(encoding="utf-8", errors="replace")
        assert len(text) >= int(rules["min_text_length"])
        assert text.strip()
    if "min_paragraphs" in rules:
        assert len(Document(str(target)).paragraphs) >= int(rules["min_paragraphs"])
    if "inline_images" in rules:
        assert len(Document(str(target)).inline_shapes) == int(rules["inline_images"])
    if "min_rows" in rules:
        expected_rows = int(rules["min_rows"])
        if target.suffix == ".xlsx":
            workbook = load_workbook(target)
            sheet_name = "Report" if "Report" in workbook.sheetnames else workbook.sheetnames[0]
            assert workbook[sheet_name].max_row >= expected_rows
            workbook.close()
        else:
            assert len(target.read_text(encoding="utf-8").splitlines()) >= expected_rows
    if "min_pages" in rules:
        document = pymupdf.open(target)
        assert document.page_count >= int(rules["min_pages"])
        document.close()
    if "image_min_width" in rules:
        with Image.open(target) as image:
            assert image.width >= int(rules["image_min_width"])


@pytest.mark.parametrize(
    "row",
    [row for row in _rows(TRANSFORM_CASES) if row["verification"] == "offline"],
    ids=lambda row: row["case_id"],
)
def test_offline_transform_cases_convert(tmp_path: Path, row: dict[str, str]) -> None:
    workspace = _fixture_copy(tmp_path)
    rules = _assertions(row["expected_assertions"])
    suffix = rules.get("output_suffix", f".{row['target_format']}")
    output = workspace / "out" / f"{row['case_id']}{suffix}"
    output.parent.mkdir(parents=True, exist_ok=True)

    if "error" in rules:
        with pytest.raises(Exception) as error:
            convert_document(
                ConversionRequest(
                    source_path=workspace / row["source_fixture"],
                    output_path=output,
                    workspace_root=workspace,
                )
            )
        code = getattr(error.value, "code", None)
        assert code == rules["error"] or type(error.value).__name__ == rules["error"]
        assert not output.exists()
        return

    result = convert_document(
        ConversionRequest(
            source_path=workspace / row["source_fixture"],
            output_path=output,
            workspace_root=workspace,
        )
    )
    _verify_output(output, result.outputs or (output,), rules)


# --------------------------------------------------------------------------- #
# cases/ (generation)
# --------------------------------------------------------------------------- #
def _spec_payload(path: Path) -> dict[str, JsonValue]:
    return cast("dict[str, JsonValue]", json.loads(path.read_text(encoding="utf-8")))


def _generation_specs() -> Iterator[tuple[dict[str, str], GenerationSpec]]:
    for row in _rows(GENERATION_CASES):
        spec = parse_generation_spec(_spec_payload(GENERATION_ROOT / row["spec_file"]))
        yield row, spec


def test_generation_cases_match_specs() -> None:
    rows = _rows(GENERATION_CASES)
    seen = {row["case_id"] for row, _ in _generation_specs()}

    assert rows
    assert seen == {row["case_id"] for row in rows}
    for row, spec in _generation_specs():
        slides = spec.structure.slides or []

        assert spec.target_format.value == row["target_format"]
        assert spec_is_buildable(spec) is (row["buildable"] == "true")
        assert len(spec.sections) == int(row["section_count"])
        assert len(spec.structure.tables) + sum(
            1 for section in spec.sections if section.table is not None
        ) == int(row["table_count"])
        assert len(slides) == int(row["slide_count"])
        assert spec.title
        assert spec.verification_assertions
        assert not any("{{" in item for item in spec.verification_assertions)


@pytest.mark.parametrize(
    "row",
    [row for row in _rows(GENERATION_CASES) if row["buildable"] == "true"],
    ids=lambda row: row["case_id"],
)
def test_direct_generation_cases_build(tmp_path: Path, row: dict[str, str]) -> None:
    spec = parse_generation_spec(_spec_payload(GENERATION_ROOT / row["spec_file"]))
    output = tmp_path / f"{row['case_id']}.{row['target_format']}"

    result = build_generation(
        GenerationBuildRequest(
            spec=spec,
            output_path=output,
            workspace_root=tmp_path,
        )
    )

    assert output.is_file()
    assert result.target_format == row["target_format"]
    assert result.section_count == int(row["section_count"])
    assert result.output_hash == _sha256(output)
    _verify_output(
        output,
        (output,),
        {"output_suffix": f".{row['target_format']}", "must_open": "true"},
    )

    format_name = row["target_format"]
    headings = [section.heading for section in spec.sections]
    if format_name in {"md", "txt"}:
        text = output.read_text(encoding="utf-8")
        assert spec.title in text
        assert all(heading in text for heading in headings)
    elif format_name == "docx":
        document = Document(str(output))
        body = "\n".join(paragraph.text for paragraph in document.paragraphs)
        assert all(heading in body for heading in headings)
        assert len(document.tables) == 1
    elif format_name == "xlsx":
        workbook = load_workbook(output)
        assert len(workbook.sheetnames) == int(row["table_count"])
        workbook.close()
    elif format_name == "pptx":
        assert len(Presentation(str(output)).slides) == int(row["slide_count"])
    elif format_name == "csv":
        first_table = spec.structure.tables[0]
        lines = output.read_text(encoding="utf-8").splitlines()
        assert lines[0] == ",".join(first_table.columns)
        assert len(lines) == len(first_table.rows) + 1


def test_pdf_generation_case_requires_conversion(tmp_path: Path) -> None:
    spec = parse_generation_spec(
        _spec_payload(GENERATION_ROOT / "generation-pdf-v01.json")
    )

    assert not spec_is_buildable(spec)

    with pytest.raises(GenerationBuildError):
        build_generation(
            GenerationBuildRequest(
                spec=spec,
                output_path=tmp_path / "report.pdf",
                workspace_root=tmp_path,
            )
        )
    assert not (tmp_path / "report.pdf").exists()
