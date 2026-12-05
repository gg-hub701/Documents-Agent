"""Deterministic file-role candidates derived from preflight facts.

File roles must never depend on model judgement alone (``Design.md`` 5.2): the
deterministic candidates produced here are the only roles the model is allowed
to select from, and every candidate carries the evidence that produced it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from app.agent.intent import FileRoleCandidate
from app.api.schemas.uploads import FileRole, SupportedFormat, UploadPreflight

OFFICE_FORMATS = frozenset(
    {SupportedFormat.DOCX, SupportedFormat.XLSX, SupportedFormat.PPTX},
)
TABULAR_FORMATS = frozenset({SupportedFormat.CSV, SupportedFormat.XLSX})
TEXT_FORMATS = frozenset({SupportedFormat.MD, SupportedFormat.TXT})
IMAGE_FORMATS = frozenset(
    {SupportedFormat.PNG, SupportedFormat.JPEG, SupportedFormat.WEBP},
)

_ROLE_PRIORITY = (
    FileRole.TEMPLATE,
    FileRole.REFERENCE_IMAGE,
    FileRole.DATA_SOURCE,
    FileRole.CONVERSION_INPUT,
    FileRole.SOURCE_FILE,
)


@dataclass(frozen=True, slots=True)
class FileProfile:
    """Immutable, path-free view of one task input."""

    file_id: UUID
    original_name: str
    format: SupportedFormat
    sha256: str
    size_bytes: int
    preflight: UploadPreflight
    source_kind: Literal["uploaded_file", "artifact"] = "uploaded_file"


def profile_from_uploaded_file(
    *,
    file_id: str,
    original_name: str,
    file_format: str,
    sha256: str,
    size_bytes: int,
    preflight_json: dict[str, object],
) -> FileProfile:
    """Build a profile from stored uploaded-file columns.

    Only display metadata, format facts and the preflight summary are carried
    over; the stored relative path never leaves the repository layer.
    """

    return FileProfile(
        file_id=UUID(file_id),
        original_name=original_name,
        format=SupportedFormat(file_format),
        sha256=sha256,
        size_bytes=size_bytes,
        preflight=UploadPreflight.model_validate(preflight_json),
    )


def profile_from_artifact(
    *,
    artifact_id: str,
    file_name: str | None,
    file_format: str,
    sha256: str,
    size_bytes: int,
) -> FileProfile:
    """Build the same path-free profile for a selected published artifact."""

    return FileProfile(
        file_id=UUID(artifact_id),
        original_name=file_name or f"{artifact_id}.{file_format}",
        format=SupportedFormat(file_format),
        sha256=sha256,
        size_bytes=size_bytes,
        preflight=UploadPreflight(),
        source_kind="artifact",
    )


def detect_role_candidates(profile: FileProfile) -> tuple[FileRoleCandidate, ...]:
    """Return every defensible role for a file, highest confidence first.

    The result is a pure function of format and preflight facts, so the same
    upload always produces the same candidates in the same order.
    """

    candidates: dict[FileRole, FileRoleCandidate] = {}

    def add(role: FileRole, confidence: float, evidence: str) -> None:
        existing = candidates.get(role)
        if existing is None:
            candidates[role] = FileRoleCandidate(
                role=role,
                confidence=confidence,
                evidence=[evidence],
            )
            return
        candidates[role] = FileRoleCandidate(
            role=role,
            confidence=max(existing.confidence, confidence),
            evidence=[*existing.evidence, evidence],
        )

    if profile.format in OFFICE_FORMATS:
        if profile.preflight.template_candidate:
            add(FileRole.TEMPLATE, 0.92, "预检发现模板标记候选")
        add(FileRole.CONVERSION_INPUT, 0.55, "Office 格式可作为转换输入")
        add(FileRole.SOURCE_FILE, 0.7, "Office 格式可作为读取源文件")

    if profile.format in TABULAR_FORMATS:
        add(FileRole.DATA_SOURCE, 0.6, "表格式文件可作为数据源")
        add(FileRole.CONVERSION_INPUT, 0.5, "表格式文件可作为转换输入")

    if profile.format in TEXT_FORMATS:
        add(FileRole.SOURCE_FILE, 0.75, "文本格式可直接读取")
        add(FileRole.CONVERSION_INPUT, 0.45, "文本格式可作为转换输入")

    if profile.format is SupportedFormat.PDF:
        add(FileRole.SOURCE_FILE, 0.85, "PDF 只能作为只读源文件")
        add(FileRole.CONVERSION_INPUT, 0.4, "PDF 可作为只读转换源")

    if profile.format in IMAGE_FORMATS:
        add(FileRole.REFERENCE_IMAGE, 0.8, "图片格式可作为参考图或合成素材")
        add(FileRole.CONVERSION_INPUT, 0.5, "图片格式可作为格式转换输入")
        image = profile.preflight.image
        if image is not None:
            add(
                FileRole.REFERENCE_IMAGE,
                0.85,
                f"预检像素 {image.logical_width}x{image.logical_height}",
            )

    if not candidates:
        add(FileRole.SOURCE_FILE, 0.5, "未识别的格式按源文件处理")

    ordered = sorted(
        candidates.values(),
        key=lambda candidate: (
            -candidate.confidence,
            _ROLE_PRIORITY.index(candidate.role),
        ),
    )
    return tuple(ordered)


def primary_role(candidates: tuple[FileRoleCandidate, ...]) -> FileRoleCandidate:
    if not candidates:
        raise ValueError("文件角色候选不能为空")
    return candidates[0]


def selected_role_for(
    candidates: tuple[FileRoleCandidate, ...],
    role: FileRole | None,
) -> FileRoleCandidate:
    """Return the candidate matching ``role``, falling back to the primary one."""

    if role is None:
        return primary_role(candidates)
    for candidate in candidates:
        if candidate.role is role:
            return candidate
    raise ValueError(f"角色 {role.value} 不在候选角色中")


def files_with_role(
    profiles: tuple[FileProfile, ...],
    roles: dict[UUID, FileRoleCandidate],
    role: FileRole,
) -> tuple[FileProfile, ...]:
    """Files whose selected role matches ``role``, in stable upload order."""

    return tuple(
        profile for profile in profiles if roles[profile.file_id].role is role
    )
