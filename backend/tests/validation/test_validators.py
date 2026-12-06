# pyright: basic
"""T60 validator tests for the P0 document formats."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from app.api.schemas.uploads import SupportedFormat
from app.validation import (
    ValidationContext,
    ValidationPipeline,
    ValidationReport,
    register_default_validators,
)
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt, RGBColor
from openpyxl import Workbook
from openpyxl.chart import PieChart, Reference
from PIL import Image
from pptx import Presentation
from pptx.util import Inches


def _run(
    path: Path,
    file_format: SupportedFormat,
    *,
    expected: dict[str, Any] | None = None,
) -> ValidationReport:
    return ValidationPipeline(register_default_validators()).run(
        ValidationContext(
            path=path,
            file_format=file_format,
            workspace_root=path.parent,
            expected=expected or {},
        ),
    )


def _codes(report: ValidationReport) -> set[str]:
    return {check.code for check in report.checks if check.code}


def test_text_encoding_is_strict_and_reports_invalid_bytes(tmp_path: Path) -> None:
    valid = tmp_path / "valid.txt"
    valid.write_text("plain UTF-8 text\n", encoding="utf-8")
    invalid = tmp_path / "invalid.txt"
    invalid.write_bytes(b"bad\xfftext")

    assert _run(valid, SupportedFormat.TXT).status == "passed"
    report = _run(invalid, SupportedFormat.TXT)

    assert report.status == "failed"
    assert "INVALID_TEXT_ENCODING" in _codes(report)


def test_markdown_structure_reports_missing_heading_as_warning(tmp_path: Path) -> None:
    source = tmp_path / "notes.md"
    source.write_text("A paragraph without a Markdown heading.\n", encoding="utf-8")

    report = _run(source, SupportedFormat.MD)

    assert report.status == "warning"
    assert "MD_HEADING_MISSING" in _codes(report)


def test_csv_validation_checks_header_widths_and_formula_safety(tmp_path: Path) -> None:
    valid = tmp_path / "valid.csv"
    valid.write_text("name,value\nNorth,12\nSouth,8\n", encoding="utf-8")
    unsafe = tmp_path / "unsafe.csv"
    unsafe.write_text("name,value\nNorth,=2+2\n", encoding="utf-8")
    malformed = tmp_path / "malformed.csv"
    malformed.write_text("name,value\nNorth,12,extra\n", encoding="utf-8")

    assert _run(valid, SupportedFormat.CSV).status == "passed"
    unsafe_report = _run(unsafe, SupportedFormat.CSV)
    malformed_report = _run(malformed, SupportedFormat.CSV)

    assert unsafe_report.status == "warning"
    assert "CSV_FORMULA_UNESCAPED" in _codes(unsafe_report)
    assert malformed_report.status == "failed"
    assert "CSV_STRUCTURE_INVALID" in _codes(malformed_report)


def test_docx_validation_reopens_content_and_detects_marker_residue(tmp_path: Path) -> None:
    source = tmp_path / "generated.docx"
    document = Document()
    document.add_heading("Quarterly Report", level=1)
    document.add_paragraph("Revenue grew 12%.")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Region"
    table.cell(0, 1).text = "Revenue"
    table.cell(1, 0).text = "North"
    table.cell(1, 1).text = "1200"
    document.save(str(source))

    report = _run(
        source,
        SupportedFormat.DOCX,
        expected={"contains": ["Revenue grew 12%"], "table_count": 1},
    )
    assert report.status == "passed"

    residue = tmp_path / "residue.docx"
    second = Document()
    second.add_paragraph("Hello {{customer_name}}")
    second.save(str(residue))
    residue_report = _run(residue, SupportedFormat.DOCX)
    assert residue_report.status == "failed"
    assert "TEMPLATE_MARKER_RESIDUE" in _codes(residue_report)


def test_xlsx_validation_reports_formulas_charts_and_sheets(tmp_path: Path) -> None:
    source = tmp_path / "model.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    if sheet is None:
        raise AssertionError("new workbook has no active sheet")
    sheet.title = "Revenue"
    sheet.append(["Month", "Value"])
    sheet.append(["Jan", 10])
    sheet.append(["Feb", 20])
    sheet["B4"] = "=SUM(B2:B3)"
    chart = PieChart()
    chart.add_data(Reference(sheet, min_col=2, min_row=1, max_row=3), titles_from_data=True)
    cast("Any", sheet).add_chart(chart, "D2")
    workbook.save(source)

    report = _run(
        source,
        SupportedFormat.XLSX,
        expected={"sheet_count": 1, "formula_count": 1, "chart_count": 1},
    )

    assert report.status == "passed"
    assert any(check.code == "XLSX_STRUCTURE" for check in report.checks)


def test_pptx_validation_checks_slide_and_shape_counts(tmp_path: Path) -> None:
    source = tmp_path / "deck.pptx"
    presentation = Presentation()
    for index in range(2):
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        shape = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))
        shape.text = f"Slide {index + 1}"
    presentation.save(str(source))

    report = _run(
        source,
        SupportedFormat.PPTX,
        expected={"slide_count": 2, "minimum_shape_count": 2},
    )

    assert report.status == "passed"
    assert any(check.code == "PPTX_STRUCTURE" for check in report.checks)


def test_image_validation_checks_mime_dimensions_and_alpha(tmp_path: Path) -> None:
    source = tmp_path / "transparent.png"
    with Image.new("RGBA", (64, 32), (20, 40, 60, 128)) as image:
        image.save(source, format="PNG")

    report = _run(
        source,
        SupportedFormat.PNG,
        expected={"mime_type": "image/png", "width": 64, "height": 32, "has_alpha": True},
    )

    assert report.status == "passed"
    assert any(check.code == "IMAGE_PROPERTIES" for check in report.checks)


def test_file_reopen_failure_prevents_false_success(tmp_path: Path) -> None:
    source = tmp_path / "broken.docx"
    source.write_bytes(b"not a zip package")

    report = _run(source, SupportedFormat.DOCX)

    assert report.status == "failed"
    assert "FILE_REOPEN_FAILED" in _codes(report)


def test_docx_validation_rejects_mismatched_run_and_paragraph_formatting(
    tmp_path: Path,
) -> None:
    source = tmp_path / "formatted.docx"
    document = Document()
    paragraph = document.add_paragraph("Formatted")
    run = paragraph.runs[0]
    run.font.color.rgb = RGBColor(0xFF, 0x00, 0x00)
    run.font.bold = True
    paragraph.paragraph_format.left_indent = Pt(12)
    document.save(str(source))

    report = _run(
        source,
        SupportedFormat.DOCX,
        expected={
            "formatting": [
                {
                    "locator": {"part": "body", "paragraph_index": 0},
                    "font_color": "0000FF",
                    "bold": False,
                    "left_indent_pt": 24,
                },
            ],
        },
    )

    assert report.status == "failed"
    assert "DOCX_FORMAT_MISMATCH" in _codes(report)


def test_docx_alignment_comparison_ignores_enum_case(tmp_path: Path) -> None:
    source = tmp_path / "centered.docx"
    document = Document()
    paragraph = document.add_paragraph("Centered title")
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    document.save(str(source))

    report = _run(
        source,
        SupportedFormat.DOCX,
        expected={
            "formatting": [
                {
                    "locator": {"part": "body", "paragraph_index": 0},
                    "alignment": "center",
                },
            ],
        },
    )

    assert report.status == "passed"


def test_pptx_validation_rejects_mismatched_shape_text_formatting(
    tmp_path: Path,
) -> None:
    source = tmp_path / "formatted.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    shape = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))
    shape.text_frame.text = "Formatted"
    run = shape.text_frame.paragraphs[0].runs[0]
    run.font.size = Pt(18)  # type: ignore[assignment]
    presentation.save(str(source))

    report = _run(
        source,
        SupportedFormat.PPTX,
        expected={
            "formatting": [
                {
                    "slide_index": 0,
                    "shape_id": int(shape.shape_id),
                    "font_size_pt": 28,
                },
            ],
        },
    )

    assert report.status == "failed"
    assert "PPTX_FORMAT_MISMATCH" in _codes(report)
