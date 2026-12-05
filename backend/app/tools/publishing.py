"""Publish a finished tool output as a first-class artifact (``Design.md`` 6.9).

Tools write into a per-task work directory; nothing they produce is visible to
the UI until it is copied under ``tasks/<task>/artifacts``, hashed, and recorded
together with its result group. Publishing is therefore one transaction: the
ResultGroup, the Artifact row, the Job back-reference and the ``artifact.ready``
event either all exist or none do.
"""

from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from app.api.schemas.events import ArtifactReadyEventData
from app.application.events import append_event
from app.infrastructure.db.models.artifact import Artifact, ResultGroup
from app.infrastructure.db.models.job import Job
from app.infrastructure.paths import PathForbiddenError, ensure_within


@dataclass(frozen=True, slots=True)
class PublishedArtifact:
    artifact_id: str
    result_group_id: str
    relative_path: str
    sha256: str
    size_bytes: int
    label: str
    target_format: str


class PublishError(RuntimeError):
    """The tool output could not be turned into a published artifact."""

    def __init__(self, message: str, *, code: str = "TOOL_FAILED") -> None:
        super().__init__(message)
        self.code = code


def artifact_directory(data_dir: Path, task_id: str) -> Path:
    """``data/tasks/<task>/artifacts`` — the only place published files may live."""

    return data_dir / "tasks" / task_id / "artifacts"


def publish_artifact(
    session: Session,
    *,
    data_dir: Path,
    task_id: str,
    turn_id: str,
    job_id: str,
    source_path: Path,
    target_format: str,
    label: str,
    published_at: datetime,
    metadata: dict[str, Any] | None = None,
) -> PublishedArtifact:
    """Move a tool output into the artifact store and record it."""

    fmt = target_format.lower()
    artifact_id = str(uuid4())
    directory = artifact_directory(data_dir, task_id)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        destination = ensure_within(
            data_dir,
            directory / f"{artifact_id}.{fmt}",
        )
    except (OSError, PathForbiddenError) as exc:
        raise PublishError("产物目录不可写") from exc

    if not source_path.is_file():
        raise PublishError("工具没有生成输出文件")
    try:
        shutil.move(str(source_path), destination)
    except OSError as exc:
        raise PublishError("产物写入失败") from exc

    digest = _sha256(destination)
    size_bytes = destination.stat().st_size
    relative_path = destination.relative_to(data_dir).as_posix()
    payload: dict[str, Any] = {
        "artifact_id": artifact_id,
        "job_id": job_id,
        "format": fmt,
        **(metadata or {}),
    }

    group = ResultGroup(
        task_id=task_id,
        turn_id=turn_id,
        job_id=job_id,
        target_format=fmt,
        label=label,
        manifest_json=payload,
        state="published",
        created_at=published_at,
        published_at=published_at,
    )
    session.add(group)
    session.flush()

    artifact = Artifact(
        id=artifact_id,
        task_id=task_id,
        turn_id=turn_id,
        job_id=job_id,
        kind="result",
        format=fmt,
        relative_path=relative_path,
        sha256=digest,
        size_bytes=size_bytes,
        state="published",
        is_latest_working=False,
        result_group_id=group.id,
        metadata_json=payload,
        created_at=published_at,
        published_at=published_at,
    )
    session.add(artifact)

    job = session.get(Job, job_id)
    if job is not None:
        job.result_artifact_id = artifact_id

    append_event(
        session,
        task_id=task_id,
        turn_id=turn_id,
        job_id=job_id,
        event_type="artifact.ready",
        severity="info",
        message=f"产物已发布：{label}",
        data=ArtifactReadyEventData(artifact_id=UUID(artifact_id)),
        created_at=published_at,
    )
    session.commit()

    return PublishedArtifact(
        artifact_id=artifact_id,
        result_group_id=group.id,
        relative_path=relative_path,
        sha256=digest,
        size_bytes=size_bytes,
        label=label,
        target_format=fmt,
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True, slots=True)
class WorkspacePaths:
    """Where one job may read and write while the tool runs."""

    root: Path
    work_dir: Path
    output_dir: Path
    scratch: dict[str, str] = field(default_factory=dict[str, str])

    @classmethod
    def for_job(cls, data_dir: Path, *, task_id: str, job_id: str) -> WorkspacePaths:
        root = data_dir / "tasks" / task_id
        work_dir = root / "work" / job_id
        output_dir = root / "out" / job_id
        work_dir.mkdir(parents=True, exist_ok=True)
        output_dir.mkdir(parents=True, exist_ok=True)
        return cls(root=root, work_dir=work_dir, output_dir=output_dir)
