# pyright: reportMissingTypeStubs=false, reportAttributeAccessIssue=false, reportOptionalMemberAccess=false, reportGeneralTypeIssues=false, reportArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportPrivateUsage=false
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import cast
from uuid import uuid4

import openpyxl
import pytest
import xlsxwriter
from app.api.schemas.uploads import SupportedFormat
from app.documents.ppt.editor import PowerPointEditOperation, PowerPointEditPlan
from app.documents.snapshot import DocumentSnapshot
from app.infrastructure.model_gateway.errors import ModelErrorCode, ModelGatewayError
from app.infrastructure.model_gateway.fake import FakeModelGateway
from app.infrastructure.model_gateway.gateway import ModelOperation
from app.infrastructure.office.gate import OfficeComGate
from app.worker.executor import JobExecutionRequest
from app.worker.office_edit import OfficeEditHandler, _ppt_expected
from app.worker.tool_registry import ResolvedInput, ToolContext
from docx import Document
from pptx import Presentation


def make_edit_context(
    source: Path,
    file_format: str,
    gateway: FakeModelGateway,
    *,
    execution_arguments: dict[str, object] | None = None,
    office_gate: OfficeComGate | None = None,
) -> ToolContext:
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    arguments: dict[str, object] = {
        "output_label": f"edited.{file_format}",
        "hard_constraints": [],
    }
    if execution_arguments is not None:
        arguments.update(execution_arguments)
    request = JobExecutionRequest(
        task_id=str(uuid4()),
        turn_id=str(uuid4()),
        job_id=str(uuid4()),
        plan_job_id="edit-1",
        job_type="edit",
        goal="按用户要求编辑文档",
        artifact_slot="edit-1-output",
        target_format=file_format,
        execution_spec={
            "tool": "document.edit",
            "arguments": arguments,
        },
        attempt_id=str(uuid4()),
        frozen_inputs=(("upload", str(uuid4()), "source_file", digest),),
    )
    staged = source.parent / "staged"
    staged.mkdir(exist_ok=True)
    return ToolContext(
        request=request,
        tool_name="document.edit",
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
        staged_dir=staged,
        gateway=gateway,
        office_gate=office_gate
        or OfficeComGate(timeout_seconds=1, platform="linux"),
    )


def test_ppt_expected_remaps_formatting_after_reorder_and_delete() -> None:
    snapshot = DocumentSnapshot(
        format="pptx",
        content_hash="a" * 64,
        metadata={"slide_count": 13},
    )
    plan = PowerPointEditPlan(
        operations=[
            PowerPointEditOperation(
                operation="format_shape",
                slide_index=9,
                shape_id=17,
                font_color="FFFFFF",
            ),
            PowerPointEditOperation(
                operation="format_shape",
                slide_index=12,
                shape_id=19,
                font_color="FFFFFF",
            ),
            PowerPointEditOperation(
                operation="reorder_slides",
                slide_order=[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 11],
            ),
            PowerPointEditOperation(operation="delete_slide", slide_index=8),
        ],
    )

    expected = _ppt_expected(plan, snapshot)

    formatting = cast("list[dict[str, object]]", expected["formatting"])
    assert [item["slide_index"] for item in formatting] == [8, 10]


@pytest.mark.asyncio
async def test_word_edit_plan_is_generated_and_applied(tmp_path: Path) -> None:
    source = tmp_path / "source.docx"
    document = Document()
    document.add_paragraph("Old text")
    document.save(source)
    gateway = FakeModelGateway(
        responses={
            ModelOperation.GENERATE_SPEC: {
                "operations": [
                    {
                        "operation": "replace_paragraph",
                        "locator": {"part": "body", "paragraph_index": 0},
                        "text": "New text",
                    },
                ],
                "refresh_fields": False,
            },
        },
    )

    result = await OfficeEditHandler().execute(make_edit_context(source, "docx", gateway))

    assert result.status == "succeeded"
    assert result.output_path is not None
    assert result.output_path.is_file()
    assert result.plan_json is not None
    assert "New text" in "\n".join(
        paragraph.text for paragraph in Document(str(result.output_path)).paragraphs
    )


@pytest.mark.asyncio
async def test_excel_edit_plan_is_generated_and_applied(tmp_path: Path) -> None:
    source = tmp_path / "source.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Data"
    sheet.append([" Name ", "Amount"])
    sheet.append([" Alice ", 10])
    workbook.save(source)
    gateway = FakeModelGateway(
        responses={
            ModelOperation.GENERATE_SPEC: {
                "operations": [
                    {"operation": "clean_whitespace", "sheet": "Data"},
                ],
                "expected_cells": {"Data!A1": "Name", "Data!A2": "Alice"},
            },
        },
    )

    result = await OfficeEditHandler().execute(make_edit_context(source, "xlsx", gateway))

    assert result.output_path is not None
    output = openpyxl.load_workbook(result.output_path, data_only=True)
    assert output["Data"]["A1"].value == "Name"
    assert output["Data"]["A2"].value == "Alice"


@pytest.mark.asyncio
async def test_excel_edit_recalculate_argument_invokes_injected_recalculator(
    tmp_path: Path,
) -> None:
    source = tmp_path / "formula.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Calc"
    sheet["A1"] = 1
    sheet["B1"] = "=A1+1"
    workbook.save(source)
    workbook.close()
    gateway = FakeModelGateway(
        responses={
            ModelOperation.GENERATE_SPEC: {
                "operations": [
                    {"operation": "clean_whitespace", "sheet": "Calc"},
                ],
                "expected_cells": {"Calc!B1": 2},
            },
        },
    )

    class RecordingRecalculator:
        def __init__(self) -> None:
            self.calls: list[tuple[Path, Path]] = []

        def recalculate_excel(
            self,
            edited: str | Path,
            destination: str | Path,
            workspace_root: str | Path,
        ) -> Path:
            del workspace_root
            source_path = Path(edited)
            output_path = Path(destination)
            self.calls.append((source_path, output_path))
            recalculated = xlsxwriter.Workbook(output_path)
            worksheet = recalculated.add_worksheet("Calc")
            worksheet.write_number("A1", 1)
            worksheet.write_formula("B1", "=A1+1", None, 2)
            recalculated.close()
            return output_path

    recalculator = RecordingRecalculator()
    context = make_edit_context(
        source,
        "xlsx",
        gateway,
        execution_arguments={"recalculate": True},
        office_gate=cast(OfficeComGate, recalculator),
    )

    result = await OfficeEditHandler().execute(context)

    assert result.status == "succeeded"
    assert len(recalculator.calls) == 1
    assert result.output_path is not None
    recalculated = openpyxl.load_workbook(result.output_path, data_only=True)
    try:
        assert recalculated["Calc"]["B1"].value == 2
    finally:
        recalculated.close()


@pytest.mark.asyncio
async def test_powerpoint_edit_plan_is_generated_and_applied(tmp_path: Path) -> None:
    source = tmp_path / "source.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[1])
    slide.shapes.title.text = "Old title"
    shape_id = slide.shapes.title.shape_id
    presentation.save(source)
    gateway = FakeModelGateway(
        responses={
            ModelOperation.GENERATE_SPEC: {
                "operations": [
                    {
                        "operation": "replace_shape_text",
                        "slide_index": 0,
                        "shape_id": shape_id,
                        "text": "New title",
                    },
                ],
            },
        },
    )

    result = await OfficeEditHandler().execute(make_edit_context(source, "pptx", gateway))

    assert result.output_path is not None
    output = Presentation(str(result.output_path))
    assert output.slides[0].shapes.title.text == "New title"


@pytest.mark.asyncio
async def test_powerpoint_add_picture_is_rejected_by_the_plan_schema(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.pptx"
    Presentation().save(source)
    gateway = FakeModelGateway(
        responses={
            ModelOperation.GENERATE_SPEC: {
                "operations": [
                    {
                        "operation": "add_picture",
                        "slide_index": 0,
                        "image_path": "/tmp/secret.png",
                    },
                ],
            },
        },
    )

    result = await OfficeEditHandler().execute(make_edit_context(source, "pptx", gateway))

    assert result.status == "failed"
    assert result.error_code == "MODEL_OUTPUT_INVALID"
    assert result.output_path is None


@pytest.mark.asyncio
async def test_invalid_edit_plan_does_not_create_output(tmp_path: Path) -> None:
    source = tmp_path / "source.docx"
    Document().save(source)
    gateway = FakeModelGateway(responses={ModelOperation.GENERATE_SPEC: {"bad": True}})

    result = await OfficeEditHandler().execute(make_edit_context(source, "docx", gateway))

    assert result.status == "failed"
    assert result.error_code == "MODEL_OUTPUT_INVALID"
    assert result.output_path is None


@pytest.mark.asyncio
async def test_validated_plan_is_retained_when_edit_execution_fails(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.docx"
    document = Document()
    document.add_paragraph("Only paragraph")
    document.save(source)
    gateway = FakeModelGateway(
        responses={
            ModelOperation.GENERATE_SPEC: {
                "operations": [
                    {
                        "operation": "replace_paragraph",
                        "locator": {"part": "body", "paragraph_index": 99},
                        "text": "Updated",
                    },
                ],
                "refresh_fields": False,
            },
        },
    )

    result = await OfficeEditHandler().execute(
        make_edit_context(source, "docx", gateway),
    )

    assert result.status == "failed"
    assert result.plan_json is not None
    plan = result.plan_json
    operations = cast("list[dict[str, object]]", plan["operations"])
    locator = cast("dict[str, object]", operations[0]["locator"])
    assert locator["paragraph_index"] == 99


@pytest.mark.asyncio
async def test_reader_failure_does_not_expose_absolute_path(tmp_path: Path) -> None:
    source = tmp_path / "broken.docx"
    source.write_bytes(b"not a zip")
    gateway = FakeModelGateway()

    result = await OfficeEditHandler().execute(make_edit_context(source, "docx", gateway))

    assert result.status == "failed"
    assert result.error_code == "DOCX_READ_FAILED"
    assert result.error_message == "Office 文档编辑失败"
    assert str(tmp_path) not in result.summary
    assert result.output_path is None


@pytest.mark.asyncio
async def test_model_failure_does_not_expose_absolute_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.docx"
    Document().save(source)
    gateway = FakeModelGateway()

    async def fail_generate_spec(context: object, output_schema: object) -> None:
        del context, output_schema
        raise ModelGatewayError(
            ModelErrorCode.MODEL_REQUEST_FAILED,
            f"model failed at {source}",
        )

    monkeypatch.setattr(gateway, "generate_spec", fail_generate_spec)

    result = await OfficeEditHandler().execute(make_edit_context(source, "docx", gateway))

    assert result.status == "failed"
    assert result.error_code == "MODEL_OUTPUT_INVALID"
    assert result.error_message == "模型未能生成有效的编辑计划"
    assert str(tmp_path) not in result.summary
    assert result.output_path is None


@pytest.mark.asyncio
async def test_powerpoint_plan_rejects_any_image_path_field(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.pptx"
    Presentation().save(source)
    gateway = FakeModelGateway(
        responses={
            ModelOperation.GENERATE_SPEC: {
                "operations": [
                    {
                        "operation": "replace_shape_text",
                        "slide_index": 0,
                        "shape_id": 1,
                        "text": "New title",
                        "image_path": "/tmp/secret.png",
                    },
                ],
            },
        },
    )

    result = await OfficeEditHandler().execute(make_edit_context(source, "pptx", gateway))

    assert result.status == "failed"
    assert result.error_code == "MODEL_OUTPUT_INVALID"
    assert result.output_path is None
