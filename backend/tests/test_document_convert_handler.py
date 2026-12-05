# pyright: reportMissingTypeStubs=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest
from app.worker.document_convert import DocumentConversionHandler
from docx import Document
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
