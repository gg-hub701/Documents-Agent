# pyright: reportMissingTypeStubs=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest
from app.worker.document_convert import DocumentConversionHandler
from docx import Document
from openpyxl import Workbook, load_workbook
from PIL import Image
from pptx import Presentation

from backend.tests.support.worker_tool_context import make_convert_context


class PdfWritingGate:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Path, Path]] = []

    def render_word_to_pdf(
        self,
        source_path: str | Path,
        output_path: str | Path,
        workspace_root: str | Path,
    ) -> Path:
        del workspace_root
        source = Path(source_path)
        output = Path(output_path)
        self.calls.append(("word", source, output))
        _write_pdf(output)
        return output

    def render_powerpoint_to_pdf(
        self,
        source_path: str | Path,
        output_path: str | Path,
        workspace_root: str | Path,
    ) -> Path:
        del workspace_root
        source = Path(source_path)
        output = Path(output_path)
        self.calls.append(("powerpoint", source, output))
        _write_pdf(output)
        return output

    def render_excel_to_pdf(
        self,
        source_path: str | Path,
        output_path: str | Path,
        workspace_root: str | Path,
    ) -> Path:
        del source_path, output_path, workspace_root
        raise AssertionError("Excel PDF conversion is outside this task")


class FailingWordGate(PdfWritingGate):
    def render_word_to_pdf(
        self,
        source_path: str | Path,
        output_path: str | Path,
        workspace_root: str | Path,
    ) -> Path:
        del source_path, output_path, workspace_root
        raise RuntimeError("synthetic COM HRESULT E_FAIL")


def _write_pdf(path: Path) -> None:
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "Converted document")
    path.parent.mkdir(parents=True, exist_ok=True)
    document.save(path)
    document.close()


@pytest.mark.asyncio
async def test_word_to_pdf_conversion_publishes_staged_pdf(
    tmp_path: Path,
) -> None:
    source = tmp_path / "report.docx"
    document = Document()
    document.add_paragraph("Word source")
    document.save(source)
    gate = PdfWritingGate()
    context = make_convert_context(source, "docx", office_gate=gate)

    result = await DocumentConversionHandler().execute(context)

    assert result.status == "succeeded"
    assert result.output_path is not None
    assert result.output_format is not None
    assert result.output_format.value == "pdf"
    assert result.output_path.is_file()
    with pymupdf.open(result.output_path) as converted:
        assert len(converted) == 1
    assert gate.calls[0][0] == "word"


@pytest.mark.asyncio
async def test_word_to_pdf_conversion_preserves_low_level_failure_detail(
    tmp_path: Path,
) -> None:
    source = tmp_path / "report.docx"
    Document().save(source)
    context = make_convert_context(
        source,
        "docx",
        office_gate=FailingWordGate(),
    )

    result = await DocumentConversionHandler().execute(context)

    assert result.status == "failed"
    assert result.error_code == "TOOL_FAILED"
    assert result.error_message is not None
    assert "RuntimeError" in result.error_message
    assert "HRESULT E_FAIL" in result.error_message


@pytest.mark.asyncio
async def test_powerpoint_to_pdf_conversion_uses_powerpoint_gate(
    tmp_path: Path,
) -> None:
    source = tmp_path / "deck.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    box = slide.shapes.add_textbox(100, 100, 500, 100)
    box.text_frame.text = "Slide source"
    presentation.save(source)
    gate = PdfWritingGate()
    context = make_convert_context(source, "pptx", office_gate=gate)

    result = await DocumentConversionHandler().execute(context)

    assert result.status == "succeeded"
    assert result.output_path is not None
    assert gate.calls[0][0] == "powerpoint"


@pytest.mark.asyncio
async def test_conversion_handler_rejects_non_pdf_target(
    tmp_path: Path,
) -> None:
    source = tmp_path / "report.docx"
    Document().save(source)

    result = await DocumentConversionHandler().execute(
        make_convert_context(source, "docx", "markdown"),
    )

    assert result.status == "failed"
    assert result.error_code == "TOOL_NOT_REGISTERED"


@pytest.mark.parametrize(
    ("source_format", "source_pil_format", "target_format", "target_pil_format"),
    [
        ("png", "PNG", "jpeg", "JPEG"),
        ("png", "PNG", "webp", "WEBP"),
        ("jpeg", "JPEG", "png", "PNG"),
        ("jpeg", "JPEG", "webp", "WEBP"),
        ("webp", "WEBP", "png", "PNG"),
        ("webp", "WEBP", "jpeg", "JPEG"),
    ],
)
@pytest.mark.asyncio
async def test_image_formats_convert_in_every_direction(
    tmp_path: Path,
    source_format: str,
    source_pil_format: str,
    target_format: str,
    target_pil_format: str,
) -> None:
    source = tmp_path / f"source.{source_format}"
    Image.new("RGB", (32, 24), (20, 60, 120)).save(
        source,
        format=source_pil_format,
    )
    original_bytes = source.read_bytes()

    result = await DocumentConversionHandler().execute(
        make_convert_context(source, source_format, target_format),
    )

    assert result.status == "succeeded"
    assert result.output_path is not None
    assert result.output_format is not None
    assert result.output_format.value == target_format
    assert source.read_bytes() == original_bytes
    with Image.open(result.output_path) as converted:
        assert converted.format == target_pil_format
        assert converted.size == (32, 24)


@pytest.mark.asyncio
async def test_image_conversion_rejects_same_format(tmp_path: Path) -> None:
    source = tmp_path / "source.png"
    Image.new("RGB", (8, 8), "red").save(source)

    result = await DocumentConversionHandler().execute(
        make_convert_context(source, "png", "png"),
    )

    assert result.status == "failed"
    assert result.error_code == "TOOL_NOT_REGISTERED"


@pytest.mark.asyncio
async def test_csv_to_xlsx_conversion_creates_workbook(tmp_path: Path) -> None:
    source = tmp_path / "orders.csv"
    source.write_text("name,amount\nAlice,10\nBob,20\n", encoding="utf-8")

    result = await DocumentConversionHandler().execute(
        make_convert_context(source, "csv", "xlsx"),
    )

    assert result.status == "warning"
    assert "CSV_TYPES_INFERRED_AS_TEXT" in result.warnings
    assert result.output_path is not None
    assert result.output_format is not None
    assert result.output_format.value == "xlsx"
    workbook = load_workbook(result.output_path, data_only=False)
    assert workbook.sheetnames == ["Data"]
    assert workbook["Data"]["A2"].value == "Alice"


@pytest.mark.asyncio
async def test_xlsx_to_csv_exports_every_sheet_in_order(tmp_path: Path) -> None:
    source = tmp_path / "book.xlsx"
    workbook = Workbook()
    sales = workbook.active
    assert sales is not None
    sales.title = "Sales"
    sales.append(["name", "amount"])
    sales.append(["Alice", 10])
    ops = workbook.create_sheet("Ops")
    ops.append(["name", "amount"])
    ops.append(["Bob", 20])
    empty = workbook.create_sheet("Empty")
    empty.cell(row=1, column=1, value=None)
    workbook.save(source)

    result = await DocumentConversionHandler().execute(
        make_convert_context(source, "xlsx", "csv"),
    )

    assert result.status == "warning"
    assert result.output_format is not None
    assert result.output_format.value == "csv"
    assert [item.label for item in result.outputs] == [
        "Sales.csv",
        "Ops.csv",
        "Empty.csv",
    ]
    assert [item.path.name for item in result.outputs] == [
        "Sales.csv",
        "Ops.csv",
        "Empty.csv",
    ]
    assert result.outputs[0].path.read_text(encoding="utf-8") == (
        "name,amount\nAlice,10\n"
    )
    assert "EMPTY_SHEET:Empty" in result.warnings
