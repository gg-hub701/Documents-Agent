# pyright: basic
"""T17 contract tests for the structured understanding result."""

from __future__ import annotations

from uuid import uuid4

import pytest
from app.agent.intent import (
    MAX_FILES_PER_TASK,
    ClarificationIntent,
    Intent,
    SuggestedAnswer,
    intake_errors,
)
from app.agent.roles import detect_role_candidates, primary_role, selected_role_for
from app.api.schemas.uploads import FileRole
from pydantic import ValidationError

from backend.tests.support.agent_fixtures import intent_payload, profile


def test_minimal_read_intent_is_valid() -> None:
    intent = Intent.model_validate(intent_payload())

    assert intent.task_kinds == ["read"]
    assert intent.clarification.required is False
    assert intent.files == []


def test_duplicate_task_kinds_are_rejected() -> None:
    payload = intent_payload(task_kinds=("read", "read"))

    with pytest.raises(ValidationError):
        Intent.model_validate(payload)


def test_selected_role_must_be_a_candidate() -> None:
    payload = intent_payload(file_ids=(uuid4(),))
    payload["files"][0]["candidate_roles"] = [
        {"role": "source_file", "confidence": 0.5, "evidence": ["txt"]},
    ]
    payload["files"][0]["selected_role"] = "template"

    with pytest.raises(ValidationError):
        Intent.model_validate(payload)


def test_clarification_requires_two_or_three_exclusive_options() -> None:
    with pytest.raises(ValidationError):
        ClarificationIntent.model_validate(
            {
                "required": True,
                "question": "改哪个工作表？",
                "suggested_answers": [
                    {
                        "label": "表 1",
                        "value": "表 1",
                        "rationale": "只有一个选项",
                        "recommended": True,
                    },
                ],
            },
        )


def test_clarification_requires_exactly_one_recommendation() -> None:
    with pytest.raises(ValidationError):
        ClarificationIntent.model_validate(
            {
                "required": True,
                "question": "改哪个工作表？",
                "suggested_answers": [
                    {
                        "label": "表 1",
                        "value": "表 1",
                        "rationale": "a",
                        "recommended": True,
                    },
                    {
                        "label": "表 2",
                        "value": "表 2",
                        "rationale": "b",
                        "recommended": True,
                    },
                ],
            },
        )


def test_clarification_options_must_be_mutually_exclusive() -> None:
    with pytest.raises(ValidationError):
        ClarificationIntent.model_validate(
            {
                "required": True,
                "question": "改哪个工作表？",
                "suggested_answers": [
                    {
                        "label": "表 1",
                        "value": "同一个值",
                        "rationale": "a",
                        "recommended": True,
                    },
                    {
                        "label": "表 2",
                        "value": "同一个值",
                        "rationale": "b",
                        "recommended": False,
                    },
                ],
            },
        )


def test_question_without_required_flag_is_rejected() -> None:
    with pytest.raises(ValidationError):
        ClarificationIntent.model_validate(
            {
                "required": False,
                "question": "还需要问吗？",
                "suggested_answers": [],
            },
        )


def test_generation_requires_generate_task_kind() -> None:
    payload = intent_payload(task_kinds=("read",))
    payload["generation"] = {
        "requested": True,
        "source_file_ids": [],
        "structure": {"sections": ["执行摘要"]},
    }

    with pytest.raises(ValidationError):
        Intent.model_validate(payload)


def test_generation_source_files_must_be_declared() -> None:
    payload = intent_payload(task_kinds=("generate_from_scratch",))
    payload["generation"] = {
        "requested": True,
        "source_file_ids": [str(uuid4())],
        "structure": {"sections": ["执行摘要"]},
    }

    with pytest.raises(ValidationError):
        Intent.model_validate(payload)


def test_clarification_accepts_a_well_formed_card() -> None:
    intent = Intent.model_validate(
        intent_payload(
            task_kinds=("edit",),
            clarification={
                "required": True,
                "question": "修改哪个工作表？",
                "suggested_answers": [
                    {
                        "label": "第 1 个工作表",
                        "value": "修改第 1 个工作表",
                        "rationale": "明细表通常在第 1 个",
                        "recommended": True,
                    },
                    {
                        "label": "第 2 个工作表",
                        "value": "修改第 2 个工作表",
                        "rationale": "统计口径可能在第 2 个",
                        "recommended": False,
                    },
                ],
            },
        ),
    )

    assert intent.clarification.required is True
    recommended = [
        answer for answer in intent.clarification.suggested_answers if answer.recommended
    ]
    assert len(recommended) == 1


def test_suggested_answer_rejects_empty_value() -> None:
    with pytest.raises(ValidationError):
        SuggestedAnswer.model_validate(
            {"label": "a", "value": "", "rationale": "b", "recommended": False},
        )


def test_intake_rules_are_deterministic() -> None:
    assert intake_errors(instruction="   ", upload_count=0) != ()
    assert intake_errors(instruction="x" * 8001, upload_count=0) != ()
    assert (
        intake_errors(instruction="ok", upload_count=MAX_FILES_PER_TASK + 1) != ()
    )
    assert intake_errors(instruction="读取文件", upload_count=1) == ()


def test_role_candidates_are_deterministic_and_ordered() -> None:
    txt = profile(name="notes.txt", file_format="txt")
    first = detect_role_candidates(txt)
    second = detect_role_candidates(txt)

    assert first == second
    assert primary_role(first).role is FileRole.SOURCE_FILE


def test_template_candidate_is_detected_from_preflight() -> None:
    docx = profile(
        name="report.docx",
        file_format="docx",
        template_candidate=True,
    )

    candidates = detect_role_candidates(docx)

    assert candidates[0].role is FileRole.TEMPLATE
    assert any("模板标记" in item for item in candidates[0].evidence)


def test_image_is_a_reference_image_candidate() -> None:
    png = profile(
        name="cover.png",
        file_format="png",
        with_image_facts=True,
    )

    candidates = detect_role_candidates(png)

    assert candidates[0].role is FileRole.REFERENCE_IMAGE
    assert any("预检像素" in item for item in candidates[0].evidence)


def test_image_is_a_conversion_input_candidate() -> None:
    png = profile(name="cover.png", file_format="png")

    candidates = detect_role_candidates(png)

    assert any(
        candidate.role is FileRole.CONVERSION_INPUT
        for candidate in candidates
    )


def test_pdf_is_read_only_source() -> None:
    pdf = profile(name="manual.pdf", file_format="pdf")

    candidates = detect_role_candidates(pdf)

    assert primary_role(candidates).role is FileRole.SOURCE_FILE


def test_selected_role_for_rejects_unknown_role() -> None:
    txt = profile(name="notes.txt", file_format="txt")
    candidates = detect_role_candidates(txt)

    with pytest.raises(ValueError):
        selected_role_for(candidates, FileRole.TEMPLATE)

    assert selected_role_for(candidates, None).role is candidates[0].role
