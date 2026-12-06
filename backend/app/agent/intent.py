"""Structured understanding result produced by the Agent before planning.

The objects in this module are validated with the same strict contract model used
for HTTP payloads, but they are not part of the OpenAPI document yet (see
``docs/superpowers/specs/2026-11-28-be2-m1-agent-scheduling-design.md`` 2.2).
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Self, cast
from uuid import UUID

from pydantic import Field, JsonValue, model_validator

from app.api.schemas.common import ContractModel
from app.api.schemas.tasks import TaskKind
from app.api.schemas.uploads import FileRole, SupportedFormat

MAX_INSTRUCTION_LENGTH = 8000
MAX_FILES_PER_TASK = 10


class IntentModel(ContractModel):
    """Base class for understanding payloads, keeping ``extra='forbid'``."""


class FileRoleCandidate(IntentModel):
    role: FileRole
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: list[str] = Field(default_factory=list[str])


class IntentFile(IntentModel):
    file_id: UUID
    candidate_roles: list[FileRoleCandidate] = Field(
        default_factory=list[FileRoleCandidate],
    )
    selected_role: FileRole | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    evidence: list[str] = Field(default_factory=list[str])

    @model_validator(mode="after")
    def _selected_role_must_be_candidate(self) -> Self:
        if self.selected_role is None:
            return self
        candidates = {candidate.role for candidate in self.candidate_roles}
        if self.selected_role not in candidates:
            raise ValueError(
                "selected_role 必须是 candidate_roles 中的一项",
            )
        return self


class IntentOutput(IntentModel):
    label: str = Field(min_length=1, max_length=200)
    format: SupportedFormat
    source_job_hint: str | None = Field(default=None, max_length=64)


class ConversionTarget(IntentModel):
    source_format: SupportedFormat
    target_format: SupportedFormat
    label: str | None = Field(default=None, max_length=200)


class GenerationIntent(IntentModel):
    requested: bool = False
    source_file_ids: list[UUID] = Field(default_factory=list[UUID])
    structure: dict[str, JsonValue] | None = None


class SuggestedAnswer(IntentModel):
    label: str = Field(min_length=1, max_length=200)
    value: str = Field(min_length=1, max_length=MAX_INSTRUCTION_LENGTH)
    rationale: str = Field(min_length=1, max_length=500)
    recommended: bool = False


class ClarificationIntent(IntentModel):
    required: bool = False
    question: str | None = Field(default=None, max_length=2000)
    suggested_answers: list[SuggestedAnswer] = Field(
        default_factory=list[SuggestedAnswer],
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_optional_payload(cls, value: object) -> object:
        if not isinstance(value, Mapping):
            return value
        payload = cast("Mapping[str, object]", value)
        required = payload.get("required")
        if required is False or "required" not in payload:
            normalized = dict(payload)
            normalized.update(
                {
                    "required": False,
                    "question": None,
                    "suggested_answers": [],
                },
            )
            return normalized
        return dict(payload)

    @model_validator(mode="after")
    def _clarification_shape(self) -> Self:
        if not self.required:
            if self.question is not None or self.suggested_answers:
                raise ValueError("未要求澄清时不得携带问题或选项")
            return self
        if self.question is None or not self.question.strip():
            raise ValueError("要求澄清时必须提供问题")
        if not 2 <= len(self.suggested_answers) <= 3:
            raise ValueError("澄清必须提供 2 至 3 个互斥选项")
        recommended = [
            answer for answer in self.suggested_answers if answer.recommended
        ]
        if len(recommended) != 1:
            raise ValueError("澄清选项必须恰有一个推荐项")
        values = {answer.value for answer in self.suggested_answers}
        labels = {answer.label for answer in self.suggested_answers}
        if len(values) != len(self.suggested_answers) or len(labels) != len(
            self.suggested_answers,
        ):
            raise ValueError("澄清选项必须互斥")
        return self


class IntentStep(IntentModel):
    task_kind: TaskKind
    goal: str = Field(min_length=1, max_length=1000)


class Intent(IntentModel):
    """Design 5.2 structured understanding object."""

    task_kinds: list[TaskKind] = Field(default_factory=list[TaskKind], max_length=6)
    steps: list[IntentStep] = Field(default_factory=list[IntentStep], max_length=20)
    goal: str = Field(min_length=1, max_length=1000)
    files: list[IntentFile] = Field(default_factory=list[IntentFile])
    outputs: list[IntentOutput] = Field(default_factory=list[IntentOutput])
    conversion_targets: list[ConversionTarget] = Field(
        default_factory=list[ConversionTarget],
    )
    generation: GenerationIntent = Field(default_factory=GenerationIntent)
    required_operations: list[str] = Field(default_factory=list[str])
    hard_constraints: list[str] = Field(default_factory=list[str])
    assumptions: list[str] = Field(default_factory=list[str])
    clarification: ClarificationIntent = Field(default_factory=ClarificationIntent)

    @model_validator(mode="after")
    def _intent_invariants(self) -> Self:
        if len(set(self.task_kinds)) != len(self.task_kinds):
            raise ValueError("task_kinds 不能重复")
        if self.steps:
            derived_kinds = list(
                dict.fromkeys(step.task_kind for step in self.steps),
            )
            if self.task_kinds and self.task_kinds != derived_kinds:
                raise ValueError("task_kinds 必须与 steps 的类型顺序一致")
            self.task_kinds = derived_kinds
        else:
            if not self.task_kinds:
                raise ValueError("任务必须包含至少一个步骤")
            self.steps = [
                IntentStep(task_kind=kind, goal=self.goal)
                for kind in self.task_kinds
            ]
        file_ids = [item.file_id for item in self.files]
        if len(set(file_ids)) != len(file_ids):
            raise ValueError("files 中的 file_id 不能重复")
        if self.generation.requested:
            if TaskKind.GENERATE_FROM_SCRATCH not in self.task_kinds:
                raise ValueError(
                    "generation.requested 需要 generate_from_scratch 任务类型",
                )
            unknown = [
                str(file_id)
                for file_id in self.generation.source_file_ids
                if file_id not in set(file_ids)
            ]
            if unknown:
                raise ValueError(
                    f"generation.source_file_ids 引用了未声明的文件: {unknown}",
                )
        return self


class ModelIntentTaskKind(StrEnum):
    READ = "read"
    EDIT = "edit"
    CONVERT = "convert"


class ModelIntentStep(IntentModel):
    task_kind: ModelIntentTaskKind
    goal: str = Field(min_length=1, max_length=1000)


class ModelIntent(IntentModel):
    """Intent schema exposed to the model.

    Historical task and job enums retain the removed generation kinds for
    database compatibility, but the model is never allowed to select them.
    """

    steps: list[ModelIntentStep] = Field(
        min_length=1,
        max_length=20,
    )
    goal: str = Field(min_length=1, max_length=1000)
    files: list[IntentFile] = Field(default_factory=list[IntentFile])
    outputs: list[IntentOutput] = Field(default_factory=list[IntentOutput])
    conversion_targets: list[ConversionTarget] = Field(
        default_factory=list[ConversionTarget],
    )
    generation: GenerationIntent = Field(default_factory=GenerationIntent)
    required_operations: list[str] = Field(default_factory=list[str])
    hard_constraints: list[str] = Field(default_factory=list[str])
    assumptions: list[str] = Field(default_factory=list[str])
    clarification: ClarificationIntent = Field(
        default_factory=ClarificationIntent,
    )

    @model_validator(mode="after")
    def _matches_intent_contract(self) -> Self:
        payload = self.model_dump(mode="json")
        payload["task_kinds"] = list(
            dict.fromkeys(step.task_kind for step in self.steps),
        )
        Intent.model_validate(payload)
        return self


def intake_errors(
    *,
    instruction: str,
    upload_count: int,
) -> tuple[str, ...]:
    """Return deterministic intake problems for a task or turn request.

    The HTTP layer already enforces these limits; the worker re-checks them
    because a turn can also be resumed without passing through the API again.
    """

    problems: list[str] = []
    stripped = instruction.strip()
    if not stripped:
        problems.append("指令不能为空")
    if len(instruction) > MAX_INSTRUCTION_LENGTH:
        problems.append(f"指令超过 {MAX_INSTRUCTION_LENGTH} 个字符")
    if upload_count > MAX_FILES_PER_TASK:
        problems.append(f"文件数超过 {MAX_FILES_PER_TASK} 个")
    return tuple(problems)
