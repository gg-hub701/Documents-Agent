# pyright: basic
"""Tool executor tests: a ready Job becomes a recorded tool call and artifact."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import pytest
from app.api.schemas.tasks import JobStatus
from app.infrastructure.db.models.artifact import Artifact, ResultGroup
from app.infrastructure.db.models.job import Job, JobAttempt, JobInput, ToolInvocation
from app.infrastructure.db.models.task import Message
from app.infrastructure.db.models.upload import UploadedFile
from app.tools import ToolJobExecutor
from app.tools.publishing import artifact_directory
from app.worker.executor import JobExecutionRequest
from sqlalchemy import select

from backend.tests.support.agent_fixtures import (
    create_task_with_turn,
    fixed_clock,
    prepare_database,
)

MD_BODY = """# 季度经营分析

## 执行摘要

营业收入 12,480 万元，同比增长 18.6%。

## 风险清单

1. 回款周期拉长。
"""

GENERATION_SPEC = {
    "title": "季度经营分析报告",
    "target_format": "docx",
    "structure": {
        "sections": [
            {
                "heading": "执行摘要",
                "level": 1,
                "paragraphs": ["营业收入 12,480 万元，同比增长 18.6%。"],
            },
            {
                "heading": "风险清单",
                "level": 1,
                "bullets": ["回款周期拉长，需要关注现金流。"],
            },
        ],
    },
}


@dataclass(frozen=True, slots=True)
class SeededJob:
    task_id: str
    turn_id: str
    job_id: str
    attempt_id: str
    file_id: str
    content_hash: str


def _seed(
    database,
    *,
    job_type: str,
    tool: str,
    arguments: dict[str, object] | None = None,
    target_format: str | None = None,
    upload: tuple[str, str, bytes] | None = ("notes.md", "md", MD_BODY.encode()),
) -> SeededJob:
    data_dir = database.settings.data_dir
    files = [(upload[0], upload[1], {})] if upload is not None else []
    task_id, turn_id, file_ids = create_task_with_turn(database.sessions, files=files)
    file_id = ""
    digest = ""
    if upload is not None:
        file_id = str(file_ids[upload[0]])
        digest = hashlib.sha256(upload[2]).hexdigest()
        with database.sessions() as session:
            uploaded = session.get(UploadedFile, file_id)
            assert uploaded is not None
            uploaded.sha256 = digest
            stored_name = uploaded.stored_name
            session.commit()
        target = data_dir / stored_name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(upload[2])

    with database.sessions() as session:
        job = Job(
            task_id=task_id,
            turn_id=turn_id,
            plan_index=0,
            job_type=job_type,
            goal="生成可直接发送的交付件",
            status="planned",
            dependency_state="ready",
            execution_spec_json={
                "plan_job_id": "job-1",
                "tool": tool,
                "arguments": arguments or {},
            },
        )
        session.add(job)
        session.flush()
        if upload is not None:
            session.add(
                JobInput(
                    job_id=job.id,
                    input_kind="upload",
                    input_id=file_id,
                    role="source_file",
                    ordinal=0,
                    frozen_sha256=digest,
                ),
            )
        attempt = JobAttempt(job_id=job.id, attempt_no=1, status="running")
        session.add(attempt)
        session.commit()
        return SeededJob(
            task_id=task_id,
            turn_id=turn_id,
            job_id=job.id,
            attempt_id=attempt.id,
            file_id=file_id,
            content_hash=digest,
        )


def _request(
    seeded: SeededJob,
    *,
    job_type: str,
    tool: str,
    arguments: dict[str, object] | None = None,
    target_format: str | None = None,
) -> JobExecutionRequest:
    return JobExecutionRequest(
        task_id=seeded.task_id,
        turn_id=seeded.turn_id,
        job_id=seeded.job_id,
        plan_job_id="job-1",
        job_type=job_type,
        goal="生成可直接发送的交付件",
        artifact_slot="报告.docx",
        target_format=target_format,
        execution_spec={"tool": tool, "arguments": arguments or {}},
        attempt_id=seeded.attempt_id,
        attempt_no=1,
        frozen_inputs=(
            (("upload", seeded.file_id, "source_file", seeded.content_hash),)
            if seeded.file_id
            else ()
        ),
    )


def _executor(database) -> ToolJobExecutor:
    return ToolJobExecutor(
        session_factory=database.sessions,
        clock=fixed_clock(),
        data_dir=database.settings.data_dir,
    )


@pytest.mark.asyncio
async def test_convert_publishes_one_artifact_and_records_the_call(
    tmp_path: Path,
) -> None:
    database = prepare_database(tmp_path)
    seeded = _seed(
        database,
        job_type="convert",
        tool="document.convert",
        arguments={"target_format": "docx"},
        target_format="docx",
    )

    outcome = await _executor(database).execute(
        _request(
            seeded,
            job_type="convert",
            tool="document.convert",
            arguments={"target_format": "docx"},
            target_format="docx",
        ),
    )

    assert outcome.status in {"succeeded", "warning"}
    assert outcome.metadata["artifact_id"]

    with database.sessions() as session:
        artifacts = session.scalars(select(Artifact)).all()
        groups = session.scalars(select(ResultGroup)).all()
        invocations = session.scalars(select(ToolInvocation)).all()
        job = session.get(Job, seeded.job_id)

    assert len(artifacts) == 1
    artifact = artifacts[0]
    assert artifact.state == "published"
    assert artifact.kind == "result"
    assert artifact.format == "docx"
    assert artifact.id == outcome.metadata["artifact_id"]
    assert artifact.sha256
    assert artifact.size_bytes > 0
    assert job is not None and job.result_artifact_id == artifact.id

    assert len(groups) == 1
    assert artifact.result_group_id == groups[0].id

    assert len(invocations) == 1
    invocation = invocations[0]
    assert invocation.tool_name == "document.convert"
    assert invocation.status == "succeeded"
    assert invocation.duration_ms >= 0

    published = database.settings.data_dir / artifact.relative_path
    assert published.is_file()
    assert published.parent == artifact_directory(database.settings.data_dir, seeded.task_id)
    assert hashlib.sha256(published.read_bytes()).hexdigest() == artifact.sha256


@pytest.mark.asyncio
async def test_generate_builds_a_docx_from_the_spec(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    seeded = _seed(
        database,
        job_type="generate_from_scratch",
        tool="document.generate",
        arguments={"generation_spec": GENERATION_SPEC, "output_label": "季度经营分析报告.docx"},
        target_format="docx",
        upload=None,
    )

    outcome = await _executor(database).execute(
        _request(
            seeded,
            job_type="generate_from_scratch",
            tool="document.generate",
            arguments={
                "generation_spec": GENERATION_SPEC,
                "output_label": "季度经营分析报告.docx",
            },
            target_format="docx",
        ),
    )

    assert outcome.status in {"succeeded", "warning"}, outcome.summary
    with database.sessions() as session:
        artifacts = session.scalars(select(Artifact)).all()
    assert len(artifacts) == 1
    assert artifacts[0].format == "docx"
    assert artifacts[0].state == "published"


@pytest.mark.asyncio
async def test_read_jobs_still_delegate_to_the_read_executor(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    seeded = _seed(database, job_type="read", tool="document.read")

    outcome = await _executor(database).execute(
        _request(seeded, job_type="read", tool="document.read"),
    )

    assert outcome.status == "succeeded"
    with database.sessions() as session:
        messages = session.scalars(select(Message)).all()
        artifacts = session.scalars(select(Artifact)).all()
    assert len(messages) == 1
    assert "季度经营分析" in messages[0].content
    assert artifacts == []


@pytest.mark.asyncio
async def test_unknown_tool_fails_without_side_effects(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    seeded = _seed(database, job_type="convert", tool="document.teleport")

    outcome = await _executor(database).execute(
        _request(seeded, job_type="convert", tool="document.teleport"),
    )

    assert outcome.status == "failed"
    assert outcome.error_code == "TOOL_FAILED"
    with database.sessions() as session:
        assert session.scalars(select(Artifact)).all() == []
        assert session.scalars(select(ToolInvocation)).all() == []


@pytest.mark.asyncio
async def test_edit_and_template_tools_fail_explicitly(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    executor = _executor(database)

    edit = _seed(database, job_type="edit", tool="document.edit")
    edit_outcome = await executor.execute(
        _request(edit, job_type="edit", tool="document.edit"),
    )
    assert edit_outcome.status == "failed"
    assert "执行器" in edit_outcome.summary

    template = _seed(database, job_type="template_generate", tool="template.generate")
    template_outcome = await executor.execute(
        _request(template, job_type="template_generate", tool="template.generate"),
    )
    assert template_outcome.status == "failed"


@pytest.mark.asyncio
async def test_mismatched_job_type_is_rejected(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    seeded = _seed(database, job_type="convert", tool="document.read")

    outcome = await _executor(database).execute(
        _request(seeded, job_type="convert", tool="document.read"),
    )

    assert outcome.status == "failed"
    assert "不服务于" in (outcome.error_message or "")
