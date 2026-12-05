"""Resolve the frozen inputs a Worker job may read.

A job plan freezes which upload or published artifact feeds each job, together
with the digest observed at planning time. Resolution is the single place that
turns those frozen ids into real files: it re-checks ownership, publication
state, path containment, existence, and the digest before handing a
``ResolvedInput`` to a handler, so handlers never re-derive trust and never
learn an absolute filesystem path from the model. A frozen entry is only usable
when its digest is a lowercase 64-character hex string, so an unfrozen or
corrupted plan entry fails closed instead of passing an unchecked file through.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from sqlalchemy.orm import Session

from app.api.schemas.uploads import SupportedFormat
from app.infrastructure.db.models.artifact import Artifact
from app.infrastructure.db.models.upload import UploadedFile
from app.infrastructure.paths import (
    PathForbiddenError,
    ensure_within,
    resolve_relative_path,
)
from app.worker.executor import JobExecutionRequest
from app.worker.tool_registry import ResolvedInput


class InputResolutionError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# Producers store digests via ``hexdigest()``, so the frozen form is lowercase hex.
_FROZEN_DIGEST = re.compile(r"\A[0-9a-f]{64}\Z")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _supported_format(raw_format: str) -> SupportedFormat:
    try:
        return SupportedFormat(raw_format)
    except ValueError as exc:
        raise InputResolutionError(
            "TOOL_INPUT_INVALID",
            "输入文件格式不受支持",
        ) from exc


def resolve_job_inputs(
    session: Session,
    data_dir: Path,
    request: JobExecutionRequest,
) -> tuple[ResolvedInput, ...]:
    resolved: list[ResolvedInput] = []
    for kind, input_id, role, frozen_hash in request.frozen_inputs:
        if not _FROZEN_DIGEST.match(frozen_hash):
            raise InputResolutionError(
                "TOOL_INPUT_INVALID",
                "输入冻结哈希无效",
            )
        if kind == "upload":
            uploaded = session.get(UploadedFile, input_id)
            if uploaded is None or uploaded.task_id != request.task_id:
                raise InputResolutionError(
                    "TOOL_INPUT_INVALID",
                    "输入文件不属于当前任务",
                )
            relative_path = uploaded.stored_name
            file_format = _supported_format(uploaded.format)
            original_name = uploaded.original_name
        elif kind == "artifact":
            artifact = session.get(Artifact, input_id)
            if (
                artifact is None
                or artifact.task_id != request.task_id
                or artifact.state != "published"
            ):
                raise InputResolutionError(
                    "TOOL_INPUT_INVALID",
                    "输入产物不存在或未发布",
                )
            relative_path = artifact.relative_path
            file_format = _supported_format(artifact.format)
            configured_name = artifact.metadata_json.get("file_name")
            original_name = (
                str(configured_name)
                if isinstance(configured_name, str) and configured_name
                else f"{artifact.id}.{artifact.format}"
            )
        else:
            raise InputResolutionError(
                "TOOL_INPUT_INVALID",
                f"不支持的输入类型: {kind}",
            )
        try:
            path = resolve_relative_path(data_dir, relative_path)
            path = ensure_within(data_dir, path)
        except PathForbiddenError as exc:
            raise InputResolutionError(
                "TOOL_INPUT_INVALID",
                "输入路径不可用",
            ) from exc
        if not path.is_file():
            raise InputResolutionError(
                "TOOL_INPUT_INVALID",
                "输入文件不存在",
            )
        actual_hash = _sha256(path)
        if actual_hash != frozen_hash:
            raise InputResolutionError(
                "TOOL_INPUT_INVALID",
                "输入文件哈希与冻结值不一致",
            )
        resolved.append(
            ResolvedInput(
                kind=kind,
                id=input_id,
                format=file_format,
                path=path,
                sha256=actual_hash,
                role=role,
                ordinal=len(resolved),
                original_name=original_name,
            ),
        )
    return tuple(resolved)
