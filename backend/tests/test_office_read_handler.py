# pyright: reportMissingTypeStubs=false, reportAttributeAccessIssue=false, reportOptionalMemberAccess=false, reportGeneralTypeIssues=false, reportArgumentType=false, reportOperatorIssue=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
"""Task 4 tests: the Office read tool handler for DOCX, XLSX and PPTX.

The handler turns exactly one frozen Office input into a path-free
``DocumentSnapshot`` plus a model-visible summary carrying stable locators.
A read Job must never publish a downloadable artifact and must never leak
absolute filesystem paths into the message or citations.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from uuid import uuid4

import openpyxl
import pymupdf
import pytest
from app.api.schemas.uploads import SupportedFormat
from app.documents.snapshot import DocumentSnapshot, DocumentToolError
from app.infrastructure.model_gateway import FakeModelGateway
from app.infrastructure.office.gate import OfficeComGate
from app.worker.executor import JobExecutionRequest
from app.worker.office_read import OfficeReadHandler
from app.worker.tool_registry import ResolvedInput, ToolContext
from docx import Document
from pptx import Presentation


def make_read_context(source: Path, file_format: str) -> ToolContext:
    task_id = str(uuid4())
    turn_id = str(uuid4())
    job_id = str(uuid4())
    attempt_id = str(uuid4())
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    request = JobExecutionRequest(
        task_id=task_id,
        turn_id=turn_id,
        job_id=job_id,
        plan_job_id="read-1",
        job_type="read",
        goal="读取并总结文件",
        artifact_slot=None,
        target_format=None,
        execution_spec={"tool": "document.read", "arguments": {}},
        attempt_id=attempt_id,
        frozen_inputs=(
            ("upload", str(uuid4()), "source_file", digest),
        ),
    )
    return ToolContext(
        request=request,
        tool_name="document.read",
        inputs=(
            ResolvedInput(
                kind="upload",
                id=str(uuid4()),
                format=SupportedFormat(file_format),
                path=source,
                sha256=digest,
                role="source_file",
                ordinal=0,
                original_name=source.name,
            ),
        ),
        data_dir=source.parent,
        workspace_root=source.parent,
        staged_dir=source.parent / "staged",
        gateway=FakeModelGateway(),
        office_gate=OfficeComGate(timeout_seconds=1, platform="linux"),
    )


@pytest.mark.asyncio
async def test_office_read_handler_returns_docx_locators(tmp_path: Path) -> None:
    source = tmp_path / "report.docx"
    document = Document()
    document.add_heading("Overview", level=1)
    document.add_paragraph("Revenue grew 12%.")
    document.save(source)

    result = await OfficeReadHandler().execute(make_read_context(source, "docx"))

    assert result.status == "succeeded"
    assert result.snapshot is not None
    assert result.snapshot.format == "docx"
    assert "Revenue grew 12%" in result.message
    assert "paragraph:" in result.message


@pytest.mark.asyncio
async def test_office_read_handler_returns_xlsx_sheet_locator(tmp_path: Path) -> None:
    source = tmp_path / "budget.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Budget"
    sheet.append(["Team", "Amount"])
    sheet.append(["Research", 300])
    workbook.save(source)

    result = await OfficeReadHandler().execute(make_read_context(source, "xlsx"))

    assert result.snapshot is not None
    assert "Budget!A1" in result.message
    assert "Team" in result.message


@pytest.mark.asyncio
async def test_office_read_handler_returns_pptx_slide_locator(tmp_path: Path) -> None:
    source = tmp_path / "deck.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[1])
    slide.shapes.title.text = "Roadmap"
    presentation.save(source)

    result = await OfficeReadHandler().execute(make_read_context(source, "pptx"))

    assert result.snapshot is not None
    assert "slide:1" in result.message
    assert "Roadmap" in result.message


@pytest.mark.asyncio
async def test_empty_docx_read_is_warning(tmp_path: Path) -> None:
    source = tmp_path / "empty.docx"
    Document().save(source)

    result = await OfficeReadHandler().execute(make_read_context(source, "docx"))

    assert result.status == "warning"
    assert "EMPTY_DOCUMENT" in result.warnings


@pytest.mark.asyncio
async def test_read_handler_rejects_multiple_inputs(tmp_path: Path) -> None:
    source = tmp_path / "report.docx"
    document = Document()
    document.add_paragraph("Only one input allowed.")
    document.save(source)

    context = make_read_context(source, "docx")
    doubled = ToolContext(
        request=context.request,
        tool_name=context.tool_name,
        inputs=(*context.inputs, *context.inputs),
        data_dir=context.data_dir,
        workspace_root=context.workspace_root,
        staged_dir=context.staged_dir,
        gateway=context.gateway,
        office_gate=context.office_gate,
    )

    result = await OfficeReadHandler().execute(doubled)

    assert result.status == "failed"
    assert result.error_code == "TOOL_INPUT_INVALID"


@pytest.mark.asyncio
async def test_read_handler_never_leaks_absolute_path(tmp_path: Path) -> None:
    source = tmp_path / "report.docx"
    document = Document()
    document.add_paragraph("Private content stays private.")
    document.save(source)

    result = await OfficeReadHandler().execute(make_read_context(source, "docx"))

    assert result.output_path is None
    assert str(source) not in (result.message or "")
    for citation in result.evidence["citations"]:
        assert str(source) not in str(citation)


@pytest.mark.asyncio
async def test_reader_document_error_message_is_path_free(tmp_path: Path) -> None:
    source = tmp_path / "report.docx"
    Document().save(source)
    leaked = f"DOCX extraction failed: {source}"

    def _fail(path: str) -> DocumentSnapshot:
        raise DocumentToolError("DOCX_READ_FAILED", leaked)

    result = await OfficeReadHandler(
        readers={SupportedFormat.DOCX: _fail},
    ).execute(make_read_context(source, "docx"))

    assert result.status == "failed"
    assert result.error_code == "DOCX_READ_FAILED"
    assert str(source) not in (result.error_message or "")
    assert str(tmp_path) not in (result.error_message or "")


@pytest.mark.asyncio
async def test_reader_oserror_is_path_free_failure(tmp_path: Path) -> None:
    source = tmp_path / "report.docx"
    Document().save(source)

    def _fail(path: str) -> DocumentSnapshot:
        raise OSError(f"cannot open {source}")

    result = await OfficeReadHandler(
        readers={SupportedFormat.DOCX: _fail},
    ).execute(make_read_context(source, "docx"))

    assert result.status == "failed"
    assert result.error_code == "TOOL_FAILED"
    assert str(source) not in (result.error_message or "")
    assert result.error_message == "Office 文件读取失败"


@pytest.mark.asyncio
async def test_pptx_slide_and_notes_have_unique_labels(tmp_path: Path) -> None:
    source = tmp_path / "deck.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[1])
    slide.shapes.title.text = "Roadmap"
    slide.notes_slide.notes_text_frame.text = "Speaker guidance"
    presentation.save(source)

    result = await OfficeReadHandler().execute(make_read_context(source, "pptx"))

    assert result.snapshot is not None
    citations = result.evidence["citations"]
    labels = [citation["locator"] for citation in citations]
    assert len(labels) == len(set(labels))
    assert "slide:1:summary" in labels
    assert "slide:1:notes" in labels
    assert any(label.startswith("slide:1 shape:") for label in labels)
    assert "Speaker guidance" in result.message


@pytest.mark.asyncio
async def test_docx_header_label_preserves_section_index(tmp_path: Path) -> None:
    source = tmp_path / "report.docx"
    document = Document()
    document.add_paragraph("Body content here.")
    header = document.sections[0].header
    header.paragraphs[0].text = "Quarterly Report"
    document.save(source)

    result = await OfficeReadHandler().execute(make_read_context(source, "docx"))

    assert result.snapshot is not None
    citations = result.evidence["citations"]
    labels = [citation["locator"] for citation in citations]
    assert "header:0:0" in labels
    assert any(label.startswith("paragraph:") for label in labels)
    assert "Quarterly Report" in result.message


@pytest.mark.asyncio
async def test_table_only_docx_is_not_empty(tmp_path: Path) -> None:
    source = tmp_path / "grid.docx"
    document = Document()
    table = document.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Metric"
    table.rows[0].cells[1].text = "Revenue grew 12%"
    document.save(source)

    result = await OfficeReadHandler().execute(make_read_context(source, "docx"))

    assert result.status == "succeeded"
    assert "EMPTY_DOCUMENT" not in result.warnings
    citations = result.evidence["citations"]
    assert any(citation["locator"].startswith("table:") for citation in citations)
    assert "Revenue grew 12%" in result.message


@pytest.mark.asyncio
async def test_pdf_read_returns_page_locator_and_text(tmp_path: Path) -> None:
    source = tmp_path / "invoice.pdf"
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "Invoice total 42")
    document.save(source)
    document.close()

    result = await OfficeReadHandler().execute(
        make_read_context(source, "pdf"),
    )

    assert result.status == "succeeded"
    assert result.snapshot is not None
    assert result.snapshot.format == "pdf"
    assert result.message is not None
    assert "page:1" in result.message
    assert "Invoice total 42" in result.message
    assert result.output_path is None


@pytest.mark.asyncio
async def test_unsupported_read_format_returns_stable_error(
    tmp_path: Path,
) -> None:
    source = tmp_path / "image.png"
    source.write_bytes(b"\x89PNG\r\n\x1a\n")

    result = await OfficeReadHandler().execute(
        make_read_context(source, "png"),
    )

    assert result.status == "failed"
    assert result.error_code == "TOOL_NOT_REGISTERED"


@pytest.mark.asyncio
async def test_oversized_read_summary_is_capped_and_warned(
    tmp_path: Path,
) -> None:
    source = tmp_path / "long.docx"
    document = Document()
    document.add_paragraph("x" * 5_000)
    document.save(source)

    result = await OfficeReadHandler().execute(
        make_read_context(source, "docx"),
    )

    assert result.message is not None
    assert "SUMMARY_TRUNCATED" in result.warnings
    assert len(result.message) < 2_000
