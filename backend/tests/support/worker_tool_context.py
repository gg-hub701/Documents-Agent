from __future__ import annotations

import hashlib
from pathlib import Path
from typing import cast
from uuid import uuid4

from app.api.schemas.uploads import SupportedFormat
from app.infrastructure.model_gateway import FakeModelGateway
from app.infrastructure.office.gate import OfficeComGate
from app.worker.executor import JobExecutionRequest
from app.worker.tool_registry import ResolvedInput, ToolContext


def make_read_context(source: Path, file_format: str) -> ToolContext:
    return _make_context(
        source,
        file_format,
        job_type="read",
        tool_name="document.read",
    )


def make_edit_context(
    source: Path,
    file_format: str,
    gateway: FakeModelGateway | None = None,
) -> ToolContext:
    return _make_context(
        source,
        file_format,
        job_type="edit",
        tool_name="document.edit",
        gateway=gateway,
    )


def make_convert_context(
    source: Path,
    source_format: str,
    target_format: str = "pdf",
    *,
    office_gate: object | None = None,
) -> ToolContext:
    return _make_context(
        source,
        source_format,
        job_type="convert",
        tool_name="document.convert",
        target_format=target_format,
        office_gate=office_gate,
    )


def _make_context(
    source: Path,
    file_format: str,
    *,
    job_type: str,
    tool_name: str,
    gateway: FakeModelGateway | None = None,
    target_format: str | None = None,
    office_gate: object | None = None,
) -> ToolContext:
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    request = JobExecutionRequest(
        task_id=str(uuid4()),
        turn_id=str(uuid4()),
        job_id=str(uuid4()),
        plan_job_id=f"{job_type}-1",
        job_type=job_type,
        goal="按用户要求处理文件",
        artifact_slot=None if job_type == "read" else f"{job_type}-1-output",
        target_format=(
            None
            if job_type == "read"
            else target_format or file_format
        ),
        execution_spec={
            "tool": tool_name,
            "arguments": {
                "output_label": f"result.{file_format}",
                "hard_constraints": [],
            },
        },
        attempt_id=str(uuid4()),
        frozen_inputs=(
            ("upload", str(uuid4()), "source_file", digest),
        ),
    )
    staged = source.parent / "staged"
    staged.mkdir(exist_ok=True)
    return ToolContext(
        request=request,
        tool_name=tool_name,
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
        gateway=gateway or FakeModelGateway(),
        office_gate=cast(
            "OfficeComGate",
            office_gate
            or OfficeComGate(timeout_seconds=1, platform="linux"),
        ),
    )
