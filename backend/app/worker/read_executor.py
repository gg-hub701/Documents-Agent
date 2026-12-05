"""T21: the read Job executor for TXT, MD and CSV inputs.

A read Job is the only job type that may finish without publishing an artifact
(``Design.md`` 10.10): it answers from the input, cites the snapshot locators it
used, and records exactly one ``validation_results`` row with no ``artifact_id``.

The extractor is deterministic — no model call — so M1 stays reproducible under
the Fake Model Gateway and costs nothing per run.
"""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.api.errors import ErrorCode
from app.api.schemas.events import (
    ToolFinishedEventData,
    ToolStartedEventData,
    ValidationFinishedEventData,
)
from app.api.schemas.tasks import MessageRole
from app.application.events import append_event
from app.documents.tables.csv_adapter import (
    CsvDialectUncertainError,
    CsvDocument,
    parse_csv_document,
)
from app.documents.text.decoder import TextDecodingError, decode_text
from app.documents.text.document import parse_text_document
from app.infrastructure.clock import Clock
from app.infrastructure.db.models.job import (
    Job,
    JobAttempt,
    ToolInvocation,
    ValidationResult,
)
from app.infrastructure.db.models.task import Message
from app.infrastructure.db.models.upload import UploadedFile
from app.infrastructure.paths import PathForbiddenError, resolve_relative_path
from app.worker.executor import JobExecutionOutcome, JobExecutionRequest

READ_JOB_TYPE = "read"
READ_TOOL_NAME = "document.read"
READ_VALIDATOR = "read.extraction"
EXCERPT_LINES = 5
EXCERPT_RECORDS = 5

SUPPORTED_READ_FORMATS = frozenset({"txt", "md", "csv"})


@dataclass(frozen=True, slots=True)
class SourceCitation:
    """One user-visible source locator, expressed without any file path."""

    file_name: str
    locator: str
    detail: str


@dataclass(frozen=True, slots=True)
class ReadExtraction:
    """One file's answer fragment plus the warnings it earned.

    A degenerate but readable file (empty text, header-only table) is reported as
    a warning rather than a silent success: an answer must never cite a locator
    that does not exist.
    """

    summary: str
    citations: tuple[SourceCitation, ...]
    warnings: tuple[str, ...] = ()


class ReadJobExecutor:
    """Executes ``read`` jobs from uploaded TXT/MD/CSV files."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        clock: Clock,
        data_dir: Path,
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock
        self._data_dir = data_dir

    async def execute(self, request: JobExecutionRequest) -> JobExecutionOutcome:
        if request.job_type != READ_JOB_TYPE:
            return JobExecutionOutcome.failed(
                ErrorCode.TOOL_FAILED.value,
                f"read executor cannot run {request.job_type} jobs",
            )
        started = time.perf_counter()
        invocation_id = self._begin_tool(request)
        try:
            outcome = await self._execute_content(request)
        except Exception as exc:  # noqa: BLE001 - close the audit chain on any failure
            outcome = JobExecutionOutcome.failed(
                ErrorCode.TOOL_FAILED.value,
                str(exc),
            )
        duration_ms = int((time.perf_counter() - started) * 1000)
        if outcome.status == "failed":
            self._persist_failure(
                request,
                invocation_id,
                outcome,
                duration_ms,
            )
        else:
            self._finish_tool_invocation(
                invocation_id,
                outcome.status,
                duration_ms,
                {
                    "status": outcome.status,
                    "warning_codes": list(outcome.warning_codes),
                    "summary": outcome.summary,
                },
            )
        return outcome

    async def _execute_content(
        self,
        request: JobExecutionRequest,
    ) -> JobExecutionOutcome:
        if request.job_type != READ_JOB_TYPE:
            return JobExecutionOutcome.failed(
                ErrorCode.TOOL_FAILED.value,
                f"读取执行器不处理 {request.job_type} 类型的 Job",
            )
        uploads = self._load_inputs(request)
        if uploads is None:
            return JobExecutionOutcome.failed(
                ErrorCode.JOB_INPUT_UNAVAILABLE.value,
                "读取 Job 缺少可用输入",
            )

        started = time.perf_counter()
        citations: list[SourceCitation] = []
        blocks: list[str] = []
        warnings: list[str] = []
        for upload, frozen_digest in uploads:
            extracted = self._extract(upload, frozen_digest, request.goal)
            if isinstance(extracted, JobExecutionOutcome):
                return extracted
            blocks.append(extracted.summary)
            citations.extend(extracted.citations)
            warnings.extend(extracted.warnings)

        answer = "\n\n".join(blocks)
        duration_ms = int((time.perf_counter() - started) * 1000)
        evidence: dict[str, object] = {
            "warnings": sorted(set(warnings)),
            "citations": [
                {
                    "file_name": citation.file_name,
                    "locator": citation.locator,
                    "detail": citation.detail,
                }
                for citation in citations
            ],
            "source_count": len(uploads),
            "answer_length": len(answer),
        }
        status = "warning" if warnings else "succeeded"
        self._persist_answer_and_validation(
            request,
            answer,
            evidence,
            duration_ms,
            status=status,
        )
        summary = (
            f"已读取 {len(uploads)} 个文件，带 {len(set(warnings))} 条提示"
            if warnings
            else f"已读取 {len(uploads)} 个文件并给出带来源定位的回答"
        )
        if warnings:
            return JobExecutionOutcome.warning(summary, *sorted(set(warnings)))
        return JobExecutionOutcome.succeeded(summary)

    # ------------------------------------------------------------- inputs

    def _load_inputs(
        self,
        request: JobExecutionRequest,
    ) -> list[tuple[UploadedFile, str]] | None:
        frozen = {
            input_id: digest
            for kind, input_id, _role, digest in request.frozen_inputs
            if kind == "upload"
        }
        if not frozen:
            return None
        with self._session_factory() as session:
            rows = {
                row.id: row
                for row in session.scalars(
                    select(UploadedFile)
                    .where(UploadedFile.id.in_(frozen))
                    .order_by(UploadedFile.created_at.asc(), UploadedFile.id.asc()),
                ).all()
            }
        ordered: list[tuple[UploadedFile, str]] = []
        for input_id, digest in frozen.items():
            row = rows.get(input_id)
            if row is None:
                return None
            ordered.append((row, digest))
        return ordered

    def _read_bytes(self, upload: UploadedFile) -> bytes | JobExecutionOutcome:
        try:
            path = resolve_relative_path(self._data_dir, upload.stored_name)
        except PathForbiddenError:
            return JobExecutionOutcome.failed(
                ErrorCode.PATH_FORBIDDEN.value,
                "输入文件路径不可用",
            )
        try:
            data = path.read_bytes()
        except OSError:
            return JobExecutionOutcome.failed(
                ErrorCode.JOB_INPUT_UNAVAILABLE.value,
                f"输入文件已不可读：{upload.original_name}",
            )
        return data

    @staticmethod
    def _hash_matches(data: bytes, frozen: str, recorded: str) -> bool:
        """The bytes must still match what the plan froze, and so must the record."""

        if not frozen:
            return True
        digest = hashlib.sha256(data).hexdigest()
        return digest == frozen and recorded == frozen

    # -------------------------------------------------------------- extract

    def _extract(
        self,
        upload: UploadedFile,
        frozen_digest: str,
        goal: str,
    ) -> ReadExtraction | JobExecutionOutcome:
        if upload.format not in SUPPORTED_READ_FORMATS:
            return JobExecutionOutcome.failed(
                ErrorCode.UNSUPPORTED_FILE_TYPE.value,
                f"读取 Job 暂不支持 {upload.format} 格式",
            )
        data = self._read_bytes(upload)
        if isinstance(data, JobExecutionOutcome):
            return data
        if not self._hash_matches(data, frozen_digest, upload.sha256):
            return JobExecutionOutcome.failed(
                ErrorCode.JOB_INPUT_UNAVAILABLE.value,
                f"输入文件哈希与计划期冻结值不一致：{upload.original_name}",
            )
        try:
            if upload.format == "csv":
                return _describe_csv(
                    upload.original_name,
                    parse_csv_document(data),
                    goal,
                )
            return _describe_text(upload.original_name, data, goal)
        except TextDecodingError as exc:
            return JobExecutionOutcome.failed(exc.code.value, str(exc))
        except CsvDialectUncertainError as exc:
            return JobExecutionOutcome.failed(exc.code.value, str(exc))

    # ------------------------------------------------------------ side effects

    def _begin_tool(self, request: JobExecutionRequest) -> str:
        now = self._clock.now()
        with self._session_factory() as session:
            invocation = ToolInvocation(
                task_id=request.task_id,
                turn_id=request.turn_id,
                job_id=request.job_id,
                job_attempt_id=request.attempt_id,
                tool_name=READ_TOOL_NAME,
                tool_version=1,
                attempt=1,
                request_json={
                    "plan_job_id": request.plan_job_id,
                    "goal_sha256": hashlib.sha256(
                        request.goal.encode("utf-8"),
                    ).hexdigest(),
                    "input_count": len(request.frozen_inputs),
                },
                result_json={},
                status="running",
                duration_ms=0,
                created_at=now,
            )
            session.add(invocation)
            job = session.get(Job, request.job_id)
            attempt = session.get(JobAttempt, request.attempt_id)
            if job is not None:
                job.tool_call_count += 1
            if attempt is not None:
                attempt.tool_call_count += 1
            append_event(
                session,
                task_id=request.task_id,
                turn_id=request.turn_id,
                job_id=request.job_id,
                event_type="tool.started",
                severity="info",
                message="开始读取文档",
                data=ToolStartedEventData(tool_name=READ_TOOL_NAME),
                created_at=now,
            )
            session.commit()
            return invocation.id

    def _finish_tool_invocation(
        self,
        invocation_id: str,
        status: str,
        duration_ms: int,
        result_json: dict[str, object],
    ) -> None:
        with self._session_factory() as session:
            invocation = session.get(ToolInvocation, invocation_id)
            if invocation is None:
                return
            invocation.status = status
            invocation.duration_ms = duration_ms
            invocation.result_json = result_json
            session.commit()

    def _persist_failure(
        self,
        request: JobExecutionRequest,
        invocation_id: str,
        outcome: JobExecutionOutcome,
        duration_ms: int,
    ) -> None:
        now = self._clock.now()
        error_code = outcome.error_code or ErrorCode.TOOL_FAILED.value
        error_message = outcome.error_message or outcome.summary
        result_json: dict[str, object] = {
            "status": "failed",
            "error_code": error_code,
            "error_message": error_message,
            "duration_ms": duration_ms,
        }
        with self._session_factory() as session:
            invocation = session.get(ToolInvocation, invocation_id)
            if invocation is not None:
                invocation.status = "failed"
                invocation.duration_ms = duration_ms
                invocation.result_json = result_json
            session.add(
                ValidationResult(
                    task_id=request.task_id,
                    turn_id=request.turn_id,
                    job_id=request.job_id,
                    job_attempt_id=request.attempt_id,
                    artifact_id=None,
                    validator=READ_VALIDATOR,
                    status="failed",
                    severity="error",
                    summary=error_message,
                    evidence_json={
                        "error_code": error_code,
                        "duration_ms": duration_ms,
                    },
                    created_at=now,
                ),
            )
            append_event(
                session,
                task_id=request.task_id,
                turn_id=request.turn_id,
                job_id=request.job_id,
                event_type="tool.finished",
                severity="error",
                message="document read failed",
                data=ToolFinishedEventData(
                    tool_name=READ_TOOL_NAME,
                    status="failed",
                    duration_ms=duration_ms,
                ),
                created_at=now,
            )
            append_event(
                session,
                task_id=request.task_id,
                turn_id=request.turn_id,
                job_id=request.job_id,
                event_type="validation.finished",
                severity="error",
                message="read validation failed",
                data=ValidationFinishedEventData(
                    validator=READ_VALIDATOR,
                    status="failed",
                ),
                created_at=now,
            )
            session.commit()

    def _persist_answer_and_validation(
        self,
        request: JobExecutionRequest,
        answer: str,
        evidence: dict[str, object],
        duration_ms: int,
        *,
        status: str,
    ) -> None:
        now = self._clock.now()
        with self._session_factory() as session:
            session.add(
                Message(
                    task_id=request.task_id,
                    turn_id=request.turn_id,
                    role=MessageRole.ASSISTANT.value,
                    content=answer,
                    metadata_json={
                        "job_id": request.job_id,
                        "kind": "read_answer",
                        "evidence": evidence,
                    },
                    created_at=now,
                ),
            )
            session.add(
                ValidationResult(
                    task_id=request.task_id,
                    turn_id=request.turn_id,
                    job_id=request.job_id,
                    job_attempt_id=request.attempt_id,
                    artifact_id=None,
                    validator=READ_VALIDATOR,
                    status="warning" if status == "warning" else "passed",
                    severity="warning" if status == "warning" else "info",
                    summary=(
                        "读取结果包含来源定位，但存在需要复核的空内容"
                        if status == "warning"
                        else "读取结果包含来源定位，未生成任何产物"
                    ),
                    evidence_json=evidence,
                    created_at=now,
                ),
            )
            append_event(
                session,
                task_id=request.task_id,
                turn_id=request.turn_id,
                job_id=request.job_id,
                event_type="tool.finished",
                severity="warning" if status == "warning" else "success",
                message="文档读取完成" if status != "warning" else "文档读取完成（含提示）",
                data=ToolFinishedEventData(
                    tool_name=READ_TOOL_NAME,
                    status="warning" if status == "warning" else "succeeded",
                    duration_ms=duration_ms,
                ),
                created_at=now,
            )
            append_event(
                session,
                task_id=request.task_id,
                turn_id=request.turn_id,
                job_id=request.job_id,
                event_type="validation.finished",
                severity="warning" if status == "warning" else "success",
                message="读取验证通过" if status != "warning" else "读取验证通过（含提示）",
                data=ValidationFinishedEventData(
                    validator=READ_VALIDATOR,
                    status="warning" if status == "warning" else "passed",
                ),
                created_at=now,
            )
            session.commit()


EMPTY_DOCUMENT = "EMPTY_DOCUMENT"
EMPTY_DATASET = "EMPTY_DATASET"
REQUESTED_LINE_NOT_FOUND = "REQUESTED_LINE_NOT_FOUND"

_REQUESTED_LINE_PATTERNS = (
    re.compile(r"\bline\s*#?\s*(\d+)\b", re.IGNORECASE),
    re.compile(r"\b(\d+)\s*(?:st|nd|rd|th)?\s*line\b", re.IGNORECASE),
    re.compile(r"\u7b2c\s*(\d+)\s*\u884c"),
    re.compile(r"\u884c\s*(\d+)"),
)


def _requested_line(goal: str) -> int | None:
    for pattern in _REQUESTED_LINE_PATTERNS:
        match = pattern.search(goal)
        if match is None:
            continue
        number = int(match.group(1))
        if number > 0:
            return number
    return None


def _describe_text(file_name: str, data: bytes, goal: str) -> ReadExtraction:
    decoded = decode_text(data)
    document = parse_text_document(decoded.text)
    if not document.lines or not document.text.strip():
        return ReadExtraction(
            summary=(
                f"《{file_name}》是空文本文件"
                f"（0 行、0 字符，编码 {decoded.encoding}），没有可引用的内容。"
            ),
            citations=(),
            warnings=(EMPTY_DOCUMENT,),
        )
    requested_line = _requested_line(goal)
    if requested_line is not None:
        if requested_line > len(document.lines):
            return ReadExtraction(
                summary=(
                    f"{file_name} has {len(document.lines)} lines; "
                    f"line {requested_line} does not exist."
                ),
                citations=(),
                warnings=(REQUESTED_LINE_NOT_FOUND,),
            )
        line = document.lines[requested_line - 1]
        citation = SourceCitation(
            file_name=file_name,
            locator=f"line:{requested_line}",
            detail=f"line {requested_line} of {len(document.lines)}",
        )
        return ReadExtraction(
            summary=(
                f"[{file_name} {citation.locator}]\n{line.text}"
            ),
            citations=(citation,),
        )
    excerpt = document.lines[:EXCERPT_LINES]
    last_line = excerpt[-1].number if excerpt else 1
    body = "\n".join(line.text for line in excerpt)
    citation = SourceCitation(
        file_name=file_name,
        locator=f"line:1-{last_line}",
        detail=f"共 {len(document.lines)} 行、{document.character_count} 字符",
    )
    summary = (
        f"《{file_name}》{citation.detail}（编码 {decoded.encoding}）。\n"
        f"[{file_name} {citation.locator}]\n{body}"
    )
    return ReadExtraction(summary=summary, citations=(citation,))


def _describe_csv(
    file_name: str,
    document: CsvDocument,
    goal: str,
) -> ReadExtraction:
    header = "、".join(document.column_names) or "（无表头）"
    if not document.records:
        return ReadExtraction(
            summary=(
                f"《{file_name}》只有表头（列 {header}），没有数据记录，"
                "无法给出统计或结论。"
            ),
            citations=(),
            warnings=(EMPTY_DATASET,),
        )
    requested_line = _requested_line(goal)
    if requested_line is not None:
        for record in document.records:
            if record.line_start <= requested_line <= record.line_end:
                locator = (
                    f"line:{record.line_start}"
                    if record.line_start == record.line_end
                    else f"line:{record.line_start}-{record.line_end}"
                )
                citation = SourceCitation(
                    file_name=file_name,
                    locator=locator,
                    detail=(
                        f"CSV record at physical line {requested_line}; "
                        f"columns {header}"
                    ),
                )
                row = " | ".join(
                    f"{column}: {value}"
                    for column, value in zip(
                        document.column_names,
                        record.values,
                        strict=True,
                    )
                )
                return ReadExtraction(
                    summary=f"[{file_name} {locator}]\n{row}",
                    citations=(citation,),
                )
        return ReadExtraction(
            summary=(
                f"{file_name} has no data record at physical line "
                f"{requested_line}."
            ),
            citations=(),
            warnings=(REQUESTED_LINE_NOT_FOUND,),
        )
    records = document.records[:EXCERPT_RECORDS]
    rows = [" | ".join(record.values) for record in records]
    last_line = records[-1].line_end if records else 1
    citation = SourceCitation(
        file_name=file_name,
        locator=f"line:1-{last_line}",
        detail=(
            f"分隔符 {document.dialect.delimiter!r}、"
            f"{len(document.records)} 行记录、列 {header}"
        ),
    )
    summary = (
        f"《{file_name}》{citation.detail}。\n"
        f"[{file_name} {citation.locator}]\n" + "\n".join(rows)
    )
    return ReadExtraction(summary=summary, citations=(citation,))
