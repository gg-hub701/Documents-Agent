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
import pytest
from app.api.schemas.uploads import SupportedFormat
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
