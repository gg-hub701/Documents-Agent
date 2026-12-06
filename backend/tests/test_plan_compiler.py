# pyright: basic
"""T18 tests: deterministic Plan Compiler output."""

from __future__ import annotations

from uuid import UUID

import pytest
from app.agent.intent import Intent
from app.agent.roles import FileProfile, detect_role_candidates
from app.api.errors import ErrorCode
from app.api.schemas.tasks import JobType
from app.api.schemas.uploads import FileRole, SupportedFormat
from app.scheduling.capabilities import StaticCapabilityDirectory
from app.scheduling.compiler import CompileInput, PlanCompiler
from app.scheduling.errors import ClarificationRequired, PlanValidationError

from backend.tests.support.agent_fixtures import (
    clarification_payload,
    generation_structure,
    intent_payload,
    profile,
)


def _compiler() -> PlanCompiler:
    return PlanCompiler(capabilities=StaticCapabilityDirectory.m1_default())


def _compile(
    payload: dict[str, object],
    roles: dict[UUID, FileRole],
    files: tuple[FileProfile, ...],
):
    intent = Intent.model_validate(payload)
    return _compiler().compile(CompileInput(intent=intent, files=files, roles=roles))


def _roles(*profiles: FileProfile) -> dict[UUID, FileRole]:
    return {item.file_id: detect_role_candidates(item)[0].role for item in profiles}


def test_read_intent_compiles_to_a_single_deliverable_free_job() -> None:
    notes = profile(name="notes.txt", file_format="txt")
    plan = _compile(
        intent_payload(file_ids=(notes.file_id,)),
        _roles(notes),
        (notes,),
    )

    assert plan.order == ("read-1",)
    job = plan.dag.by_id()["read-1"]
    assert job.job_type is JobType.READ
    assert job.output is None
    assert job.input_refs[0].id == str(notes.file_id)
    assert plan.depths["read-1"] == 0


def test_read_and_edit_compile_to_separate_jobs() -> None:
    deck = profile(name="deck.pptx", file_format="pptx")
    plan = _compile(
        intent_payload(
            file_ids=(deck.file_id,),
            task_kinds=("read", "edit"),
            outputs=[{"label": "edited.pptx", "format": "pptx"}],
        ),
        _roles(deck),
        (deck,),
    )

    assert plan.order == ("read-1", "edit-1")
    assert [job.job_type for job in plan.dag.jobs] == [
        JobType.READ,
        JobType.EDIT,
    ]


def test_read_edit_and_convert_compile_to_one_job_per_type() -> None:
    docx = profile(name="report.docx", file_format="docx")
    plan = _compile(
        intent_payload(
            file_ids=(docx.file_id,),
            task_kinds=("read", "edit", "convert"),
            outputs=[{"label": "edited-pdf", "format": "pdf"}],
            conversion_targets=[
                {"source_format": "docx", "target_format": "pdf"},
            ],
        ),
        _roles(docx),
        (docx,),
    )

    assert plan.order == ("read-1", "edit-1", "convert-1")
    assert [job.job_type for job in plan.dag.jobs] == [
        JobType.READ,
        JobType.EDIT,
        JobType.CONVERT,
    ]
    assert plan.dag.by_id()["convert-1"].depends_on == ["edit-1"]


def test_pdf_generation_splits_into_generate_then_convert() -> None:
    payload = intent_payload(
        task_kinds=("generate_from_scratch",),
        outputs=[{"label": "季度报告打印版", "format": "pdf"}],
        generation={
            "requested": True,
            "source_file_ids": [],
            "structure": generation_structure(target_format="pdf"),
        },
    )
    plan = _compile(payload, {}, ())

    assert plan.order == ("generate-1", "convert-1")
    generate = plan.dag.by_id()["generate-1"]
    convert = plan.dag.by_id()["convert-1"]
    assert generate.output is not None
    assert generate.output.format is SupportedFormat.DOCX
    assert convert.output is not None
    assert convert.output.format is SupportedFormat.PDF
    assert convert.depends_on == ["generate-1"]
    assert convert.input_refs[0].kind == "job_artifact"
    assert plan.depths["convert-1"] == 1


def test_edit_intent_produces_one_delivery_job_with_a_slot() -> None:
    docx = profile(name="report.docx", file_format="docx")
    plan = _compile(
        intent_payload(
            file_ids=(docx.file_id,),
            task_kinds=("edit",),
            outputs=[{"label": "改好行距的报告", "format": "docx"}],
        ),
        _roles(docx),
        (docx,),
    )

    job = plan.dag.by_id()["edit-1"]
    assert job.job_type is JobType.EDIT
    assert job.output is not None
    assert job.output.artifact_slot == "edit-1-output"
    assert job.operation.tool == "document.edit"


def test_xlsx_edit_recalculation_operation_compiles_recalculate_argument() -> None:
    workbook = profile(name="budget.xlsx", file_format="xlsx")
    payload = intent_payload(
        file_ids=(workbook.file_id,),
        task_kinds=("edit",),
        goal="清理表格",
        outputs=[{"label": "recalculated.xlsx", "format": "xlsx"}],
    )
    payload["required_operations"] = ["excel.recalculate"]
    plan = _compile(
        payload,
        _roles(workbook),
        (workbook,),
    )

    job = plan.dag.by_id()["edit-1"]
    assert job.operation.arguments["recalculate"] is True


def test_xlsx_edit_does_not_infer_recalculation_from_negated_goal() -> None:
    workbook = profile(name="budget.xlsx", file_format="xlsx")
    plan = _compile(
        intent_payload(
            file_ids=(workbook.file_id,),
            task_kinds=("edit",),
            goal="不要重算公式，只清理空白",
            outputs=[{"label": "cleaned.xlsx", "format": "xlsx"}],
        ),
        _roles(workbook),
        (workbook,),
    )

    job = plan.dag.by_id()["edit-1"]
    assert "recalculate" not in job.operation.arguments


def test_conversion_targets_from_upload_need_no_predecessor() -> None:
    notes = profile(name="notes.txt", file_format="txt")
    plan = _compile(
        intent_payload(
            file_ids=(notes.file_id,),
            conversion_targets=[{"source_format": "txt", "target_format": "md"}],
        ),
        _roles(notes),
        (notes,),
    )

    job = plan.dag.by_id()["convert-1"]
    assert job.job_type is JobType.CONVERT
    assert job.depends_on == []
    assert job.input_refs[0].kind == "uploaded_file"
    assert job.operation.arguments["source_format"] == "txt"


def test_image_conversion_is_available_to_plan_compiler() -> None:
    image = profile(name="cover.png", file_format="png")
    plan = _compile(
        intent_payload(
            file_ids=(image.file_id,),
            task_kinds=("convert",),
            conversion_targets=[
                {"source_format": "png", "target_format": "jpeg"},
            ],
        ),
        {image.file_id: FileRole.CONVERSION_INPUT},
        (image,),
    )

    job = plan.dag.by_id()["convert-1"]
    assert job.job_type is JobType.CONVERT
    assert job.operation.arguments["target_format"] == "jpeg"


def test_two_upload_conversions_create_one_job_per_file() -> None:
    first = profile(name="a.txt", file_format="txt")
    second = profile(name="b.txt", file_format="txt")
    plan = _compile(
        intent_payload(
            file_ids=(first.file_id, second.file_id),
            task_kinds=("convert",),
            conversion_targets=[{"source_format": "txt", "target_format": "md"}],
        ),
        _roles(first, second),
        (first, second),
    )

    jobs = [job for job in plan.dag.jobs if job.job_type is JobType.CONVERT]
    assert len(jobs) == 2
    assert [len(job.input_refs) for job in jobs] == [1, 1]
    assert len({job.output.artifact_slot for job in jobs if job.output}) == 2


def test_conversion_source_must_match_the_available_producer() -> None:
    docx = profile(name="report.docx", file_format="docx")

    with pytest.raises(PlanValidationError) as excinfo:
        _compile(
            intent_payload(
                file_ids=(docx.file_id,),
                task_kinds=("edit", "convert"),
                outputs=[{"label": "edited", "format": "docx"}],
                conversion_targets=[
                    {"source_format": "txt", "target_format": "md"},
                ],
            ),
            _roles(docx),
            (docx,),
        )

    assert excinfo.value.code is ErrorCode.JOB_INPUT_UNAVAILABLE


def test_edit_conversion_attaches_to_the_edited_intermediate() -> None:
    docx = profile(name="report.docx", file_format="docx")
    plan = _compile(
        intent_payload(
            file_ids=(docx.file_id,),
            task_kinds=("edit", "convert"),
            outputs=[{"label": "edited-pdf", "format": "pdf"}],
            conversion_targets=[
                {"source_format": "docx", "target_format": "pdf"},
            ],
        ),
        _roles(docx),
        (docx,),
    )

    edit = plan.dag.by_id()["edit-1"]
    convert = plan.dag.by_id()["convert-1"]
    assert edit.output is not None
    assert edit.output.format is SupportedFormat.DOCX
    assert convert.depends_on == ["edit-1"]
    assert convert.input_refs[0].kind == "job_artifact"
    assert convert.input_refs[0].id == "edit-1"
    assert convert.operation.arguments["source_format"] == "docx"


def test_conversion_before_edit_edits_the_converted_artifact() -> None:
    orders = profile(name="orders.csv", file_format="csv")
    plan = _compile(
        intent_payload(
            file_ids=(orders.file_id,),
            task_kinds=("convert", "edit"),
            steps=[
                {
                    "task_kind": "convert",
                    "goal": "将订单 CSV 转换为 Excel",
                },
                {
                    "task_kind": "edit",
                    "goal": "在 Excel 中清理、去重、汇总并绘制柱状图",
                },
            ],
            outputs=[{"label": "订单汇总.xlsx", "format": "xlsx"}],
            conversion_targets=[
                {"source_format": "csv", "target_format": "xlsx"},
            ],
        ),
        _roles(orders),
        (orders,),
    )

    assert plan.order == ("convert-1", "edit-1")
    convert = plan.dag.by_id()["convert-1"]
    edit = plan.dag.by_id()["edit-1"]
    assert convert.input_refs[0].kind == "uploaded_file"
    assert convert.output is not None
    assert convert.output.format is SupportedFormat.XLSX
    assert edit.depends_on == ["convert-1"]
    assert edit.input_refs[0].kind == "job_artifact"
    assert edit.input_refs[0].id == "convert-1"
    assert edit.output is not None
    assert edit.output.format is SupportedFormat.XLSX


def test_two_docx_edits_create_one_job_per_file() -> None:
    first = profile(name="a.docx", file_format="docx")
    second = profile(name="b.docx", file_format="docx")
    plan = _compile(
        intent_payload(
            file_ids=(first.file_id, second.file_id),
            task_kinds=("edit",),
            outputs=[{"label": "edited", "format": "docx"}],
        ),
        _roles(first, second),
        (first, second),
    )

    jobs = [job for job in plan.dag.jobs if job.job_type is JobType.EDIT]
    assert len(jobs) == 2
    assert [len(job.input_refs) for job in jobs] == [1, 1]
    assert len({job.output.artifact_slot for job in jobs if job.output}) == 2


def test_template_intent_uses_the_template_role() -> None:
    template = profile(
        name="report.docx",
        file_format="docx",
        template_candidate=True,
    )
    data = profile(name="sales.xlsx", file_format="xlsx")
    roles = {
        template.file_id: FileRole.TEMPLATE,
        data.file_id: FileRole.DATA_SOURCE,
    }
    plan = _compile(
        intent_payload(
            file_ids=(template.file_id, data.file_id),
            task_kinds=("template_generate",),
            outputs=[{"label": "月度报告", "format": "docx"}],
        ),
        roles,
        (template, data),
    )

    job = plan.dag.by_id()["template-1"]
    assert job.operation.arguments["template_file_id"] == str(template.file_id)
    assert job.operation.arguments["data_source_count"] == 1
    assert {ref.role for ref in job.input_refs} == {
        FileRole.TEMPLATE,
        FileRole.DATA_SOURCE,
    }


def test_image_compose_keeps_input_order() -> None:
    first = profile(name="a.png", file_format="png", with_image_facts=True)
    second = profile(name="b.png", file_format="png", with_image_facts=True)
    roles = {
        first.file_id: FileRole.REFERENCE_IMAGE,
        second.file_id: FileRole.REFERENCE_IMAGE,
    }
    plan = _compile(
        intent_payload(
            file_ids=(first.file_id, second.file_id),
            task_kinds=("image_compose",),
            outputs=[{"label": "合成图", "format": "pdf"}],
        ),
        roles,
        (first, second),
    )

    job = plan.dag.by_id()["compose-1"]
    assert [ref.id for ref in job.input_refs] == [
        str(first.file_id),
        str(second.file_id),
    ]
    assert job.operation.arguments["image_count"] == 2


def test_compiler_is_deterministic_for_the_same_intent() -> None:
    notes = profile(name="notes.txt", file_format="txt")
    payload = intent_payload(
        file_ids=(notes.file_id,),
        task_kinds=("read",),
        conversion_targets=[{"source_format": "txt", "target_format": "md"}],
    )
    first = _compile(payload, _roles(notes), (notes,))
    second = _compile(payload, _roles(notes), (notes,))

    assert [job.model_dump() for job in first.dag.jobs] == [
        job.model_dump() for job in second.dag.jobs
    ]


def test_clarification_blocks_compilation() -> None:
    payload = intent_payload(
        task_kinds=("edit",),
        clarification=clarification_payload(),
    )

    with pytest.raises(ClarificationRequired) as excinfo:
        _compile(payload, {}, ())

    assert excinfo.value.details["options"]


def test_edit_without_files_is_rejected() -> None:
    payload = intent_payload(task_kinds=("edit",))

    with pytest.raises(PlanValidationError) as excinfo:
        _compile(payload, {}, ())

    assert excinfo.value.code is ErrorCode.JOB_INPUT_UNAVAILABLE


def test_generation_without_structure_is_rejected() -> None:
    payload = intent_payload(task_kinds=("generate_from_scratch",))

    with pytest.raises(PlanValidationError) as excinfo:
        _compile(payload, {}, ())

    assert excinfo.value.code is ErrorCode.GENERATION_SPEC_INVALID


def test_template_generation_requires_exactly_one_template() -> None:
    first = profile(name="a.docx", file_format="docx", template_candidate=True)
    second = profile(name="b.docx", file_format="docx", template_candidate=True)
    roles = {
        first.file_id: FileRole.TEMPLATE,
        second.file_id: FileRole.TEMPLATE,
    }

    with pytest.raises(PlanValidationError) as excinfo:
        _compile(
            intent_payload(
                file_ids=(first.file_id, second.file_id),
                task_kinds=("template_generate",),
                outputs=[{"label": "报告", "format": "docx"}],
            ),
            roles,
            (first, second),
        )

    assert excinfo.value.code is ErrorCode.TEMPLATE_MAPPING_REQUIRED
    assert excinfo.value.details["template_count"] == 2


def test_read_without_files_is_rejected() -> None:
    with pytest.raises(PlanValidationError) as excinfo:
        _compile(intent_payload(), {}, ())

    assert excinfo.value.code is ErrorCode.JOB_INPUT_UNAVAILABLE
