"""Intake + understanding: instruction and files -> validated ``Intent``.

This is T17. The service never trusts the model: deterministic role candidates
are computed locally, the model may only choose among them, and every referenced
file id must already belong to the task.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from uuid import UUID

from pydantic import JsonValue

from app.agent.context import UntrustedDocument, build_context
from app.agent.intent import (
    FileRoleCandidate,
    Intent,
    IntentFile,
    ModelIntent,
    SuggestedAnswer,
    intake_errors,
)
from app.agent.roles import FileProfile, detect_role_candidates, selected_role_for
from app.api.errors import ErrorCode
from app.api.schemas.uploads import FileRole
from app.infrastructure.model_gateway import (
    ModelErrorCode,
    ModelGateway,
    ModelGatewayError,
)
from app.scheduling.errors import DomainError
from app.scheduling.plan import PlanLimits

LOW_CONFIDENCE_THRESHOLD = 0.5


@dataclass(frozen=True, slots=True)
class UnderstandRequest:
    instruction: str
    files: tuple[FileProfile, ...] = ()
    documents: tuple[UntrustedDocument, ...] = ()
    output_hints: tuple[dict[str, JsonValue], ...] = ()
    base_refs: tuple[dict[str, JsonValue], ...] = ()
    previous_goal: str | None = None
    clarification_answers: tuple[dict[str, JsonValue], ...] = ()


@dataclass(frozen=True, slots=True)
class UnderstandOutcome:
    intent: Intent
    files: tuple[FileProfile, ...]
    roles: Mapping[UUID, FileRole]
    assumptions: tuple[str, ...] = ()

    @property
    def clarification_options(self) -> tuple[SuggestedAnswer, ...]:
        return tuple(self.intent.clarification.suggested_answers)


class UnderstandService:
    def __init__(
        self,
        *,
        gateway: ModelGateway,
        limits: PlanLimits | None = None,
    ) -> None:
        self._gateway = gateway
        self._limits = limits or PlanLimits()

    async def understand(self, request: UnderstandRequest) -> UnderstandOutcome:
        problems = intake_errors(
            instruction=request.instruction,
            upload_count=len(request.files),
        )
        if problems:
            raise DomainError(
                ErrorCode.VALIDATION_FAILED,
                "任务请求不满足 intake 规则",
                details={"problems": list(problems)},
            )

        context = build_context(
            instruction=request.instruction,
            output_hints=request.output_hints,
            files=request.files,
            documents=request.documents,
            limits=self._limits,
            base_refs=request.base_refs,
            previous_goal=request.previous_goal,
            clarification_answers=request.clarification_answers,
        )
        try:
            model_intent = await self._gateway.understand(
                context.to_payload(),
                ModelIntent,
            )
        except ModelGatewayError as exc:
            raise DomainError(
                (
                    ErrorCode.MODEL_OUTPUT_INVALID
                    if exc.code is ModelErrorCode.MODEL_SCHEMA_INVALID
                    else ErrorCode.MODEL_UNAVAILABLE
                ),
                exc.message,
                details={
                    "model_error": exc.code.value,
                    "problems": list(exc.details),
                },
            ) from exc
        intent = Intent.model_validate(model_intent.model_dump(mode="json"))
        return reconcile_intent(intent, context.files)


def reconcile_intent(
    intent: Intent,
    files: tuple[FileProfile, ...],
) -> UnderstandOutcome:
    """Check the model result against facts the worker already knows.

    The model may only pick roles from the deterministic candidate list and may
    only reference files that belong to the current task. Files it forgot are
    filled in with their deterministic primary role and recorded as assumptions,
    so planning never silently drops a user input.
    """

    known_ids = {profile.file_id for profile in files}
    unknown = [
        str(item.file_id) for item in intent.files if item.file_id not in known_ids
    ]
    if unknown:
        raise DomainError(
            ErrorCode.MODEL_OUTPUT_INVALID,
            "模型引用了当前任务之外的文件",
            details={"unknown_file_ids": unknown},
        )

    declared = {item.file_id: item for item in intent.files}
    roles: dict[UUID, FileRole] = {}
    assumptions: list[str] = []
    for profile in files:
        candidates = detect_role_candidates(profile)
        selected = declared.get(profile.file_id)
        roles[profile.file_id] = _role_for(selected, profile, candidates)
        if selected is None:
            assumptions.append(
                f"文件 {profile.original_name} 未在理解结果中声明，按确定性候选角色处理",
            )
        elif selected.confidence < LOW_CONFIDENCE_THRESHOLD:
            assumptions.append(
                f"文件 {profile.original_name} 的角色置信度较低，按候选角色处理",
            )

    return UnderstandOutcome(
        intent=intent,
        files=files,
        roles=roles,
        assumptions=tuple(assumptions),
    )


def _role_for(
    selected: IntentFile | None,
    profile: FileProfile,
    candidates: tuple[FileRoleCandidate, ...],
) -> FileRole:
    if selected is None or selected.selected_role is None:
        return selected_role_for(candidates, None).role
    allowed = {candidate.role for candidate in candidates}
    if selected.selected_role not in allowed:
        raise DomainError(
            ErrorCode.MODEL_OUTPUT_INVALID,
            "模型选择的文件角色不在确定性候选中",
            details={
                "file_id": str(profile.file_id),
                "selected_role": selected.selected_role.value,
                "allowed_roles": sorted(role.value for role in allowed),
            },
        )
    return selected.selected_role
