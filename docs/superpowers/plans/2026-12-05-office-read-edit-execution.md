# Office Read and Edit Worker Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Execute DOCX/XLSX/PPTX read and edit Jobs through the real Worker, persist Office snapshots, generate format-specific edit plans at execution time, and publish validated edit artifacts.

**Architecture:** Add an immutable format-aware tool registry, a composite Job executor, Office read/edit handlers, and a shared artifact publisher. Preserve `ReadJobExecutor` for TXT/MD/CSV, and route Office formats through the new handler path.

**Tech Stack:** Python 3.11, Pydantic 2, SQLAlchemy 2, python-docx, openpyxl, python-pptx, pytest, pytest-asyncio, ruff, pyright.

**Spec:** `docs/superpowers/specs/2026-12-05-office-read-edit-execution-design.md`

## Execution Progress (live)

Updated 2026-12-05 after Task 2 completed. Step checkboxes for Tasks 1 and 2 are
kept in sync with this section.

**Completed**

- Task 1: Tool Registry and Shared Contracts. Commits `bdd17fd`
  (`feat: add format-aware worker tool registry`) and `7279f8f`
  (`test: import worker tool registry from production namespace`). Full suite
  `609 passed`; ruff clean; touched-file pyright clean. Report:
  `.superpowers/sdd/office-read-edit-execution/task-1-report.md`.
- Task 2: Frozen Input Resolution. Commit `67442d2`
  (`feat: resolve frozen worker inputs`). New
  `backend/app/worker/composite_executor.py` plus
  `backend/tests/test_worker_input_resolution.py`; full suite `622 passed`,
  focused `13 passed`, ruff and touched-file pyright clean. Report:
  `.superpowers/sdd/office-read-edit-execution/task-2-report.md`.

**Next: Task 3: Read Snapshot Persistence** (not started)

Task 2 detail

- Files created: `backend/app/worker/composite_executor.py` and
  `backend/tests/test_worker_input_resolution.py`. The brief lists the executor as
  "Modify"; it is created, per the pre-flight ruling.
- Resolver follows Step 3 verbatim: `InputResolutionError(code, message)` and
  `resolve_job_inputs(session, data_dir, request) -> tuple[ResolvedInput, ...]`.
  It validates upload/artifact ownership against `request.task_id`, requires
  `state == "published"` for artifacts, confines paths through
  `resolve_relative_path` and `ensure_within`, requires the file to exist, and
  compares the recomputed SHA-256 against the frozen digest. Only a module
  docstring was added on top of the brief's code.
- Tests: Step 1's two cases are present as written, plus 11 more covering
  foreign-task upload, foreign-task artifact, missing file on disk, unpublished
  artifact, an escaping `stored_name`, unknown input kind, multi-input ordering
  and ordinals, the artifact `file_name` fallback, an empty frozen digest, and
  empty `frozen_inputs`. 13 tests total.
- Step 2 RED verified: collection failed with
  `ModuleNotFoundError: No module named 'app.worker.composite_executor'`.
- Step 4 GREEN verified: `uv run pytest backend/tests/test_worker_input_resolution.py -v`
  -> `13 passed`; together with `test_tool_registry.py` -> `15 passed`.
- `uv run ruff check` and `uv run ruff format --check` clean on both files (needed
  7 `SIM117` context merges and 1 `I001` import-block split). `uv run pyright` on
  both files: `0 errors, 0 warnings`. Step 3's `kind=kind` needed no `Literal`
  cast because pyright narrows a `str` on `== "upload"` comparisons.
- Task 2 Step 5 committed as `67442d2`; self-review and report done. Deferred
  minors recorded in the report: an empty frozen digest skips the hash check by
  design, an out-of-enum `format` raises a bare `ValueError`, and `size_bytes` is
  not re-checked.

**Remaining:** Tasks 3-10, none started.

## Global Constraints

- Scope is DOCX, XLSX, and PPTX only. Do not add PDF execution, document generation, conversion, template generation, or image composition.
- Do not expose absolute filesystem paths to the model.
- A delivery Job must not report success without a published `Artifact`.
- Read Jobs must not create downloadable Artifacts.
- Validate edit output before publishing it.
- PowerPoint `add_picture` and non-empty `image_path` are rejected in this batch.
- Keep TXT, MD, and CSV behavior delegated to `ReadJobExecutor`.
- Use `asyncio.to_thread` for synchronous reader/editor work.
- Every task follows RED, verify RED, GREEN, verify GREEN, then commit.

---

## File Structure

| File | Responsibility |
|---|---|
| `backend/app/worker/tool_registry.py` | Immutable registry, tool context, handler protocol, tool results |
| `backend/app/worker/composite_executor.py` | Frozen input resolution, format-aware dispatch, tool audit lifecycle |
| `backend/app/worker/artifact_publisher.py` | Snapshot persistence, validation, artifact file move, DB publication |
| `backend/app/worker/office_read.py` | DOCX/XLSX/PPTX snapshots, answers, citations |
| `backend/app/worker/office_edit.py` | Model-generated Word/Excel/PowerPoint plans and editor dispatch |
| `backend/app/worker/runtime.py` | Production composition and dependency injection |
| `backend/app/api/errors.py` | Stable new error codes |
| `backend/tests/test_tool_registry.py` | Registry behavior |
| `backend/tests/test_worker_input_resolution.py` | Upload/artifact resolution and hash guards |
| `backend/tests/test_artifact_publisher.py` | Snapshot and artifact persistence |
| `backend/tests/test_office_read_handler.py` | Office read behavior |
| `backend/tests/test_office_edit_handler.py` | Format-specific edit plans and editor dispatch |
| `backend/tests/test_composite_executor.py` | Dispatch, events, and failure behavior |
| `backend/tests/test_worker_runtime.py` | Production runtime composition |
| `backend/tests/integration/test_office_worker.py` | Worker-level Office read/edit integration |

## Task 1: Tool Registry and Shared Contracts

**Files:**
- Create: `backend/app/worker/tool_registry.py`
- Modify: `backend/app/api/errors.py`
- Test: `backend/tests/test_tool_registry.py`

**Interfaces:**
- Consumes: `JobExecutionRequest`, `ModelGateway`, `SupportedFormat`, `DocumentSnapshot`.
- Produces: `ResolvedInput`, `ToolContext`, `ToolResult`, `ToolHandler`, `ToolRegistry`, `ToolDispatchError`.

- [x] **Step 1: Write the failing registry tests**

```python
from pathlib import Path

import pytest
from app.api.schemas.uploads import SupportedFormat

from backend.app.worker.tool_registry import (
    ToolDispatchError,
    ToolRegistry,
    ToolResult,
)


class ReadHandler:
    async def execute(self, context):
        del context
        return ToolResult.succeeded("read")


class EditHandler:
    async def execute(self, context):
        del context
        return ToolResult.succeeded("edit")


def test_registry_resolves_same_tool_by_format(tmp_path: Path) -> None:
    registry = ToolRegistry()
    registry.register(
        "document.read",
        {SupportedFormat.DOCX, SupportedFormat.XLSX, SupportedFormat.PPTX},
        ReadHandler(),
    )
    registry.register(
        "document.edit",
        {SupportedFormat.DOCX},
        EditHandler(),
    )

    assert registry.resolve("document.read", SupportedFormat.XLSX).__class__ is ReadHandler
    assert registry.resolve("document.edit", SupportedFormat.DOCX).__class__ is EditHandler


def test_registry_rejects_unknown_tool_with_stable_code() -> None:
    registry = ToolRegistry()

    with pytest.raises(ToolDispatchError) as exc_info:
        registry.resolve("missing.tool", SupportedFormat.DOCX)

    assert exc_info.value.code == "TOOL_NOT_REGISTERED"
```

- [x] **Step 2: Run the registry tests and verify RED**

Run: `uv run pytest backend/tests/test_tool_registry.py -v`

Expected: FAIL because `app.worker.tool_registry` does not exist.

- [x] **Step 3: Implement the shared contracts**

Create `backend/app/worker/tool_registry.py`:

```python
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

from app.api.schemas.uploads import SupportedFormat
from app.documents.snapshot import DocumentSnapshot
from app.infrastructure.model_gateway import ModelGateway
from app.infrastructure.office.gate import OfficeComGate
from app.worker.executor import ExecutionStatus, JobExecutionRequest


class ToolDispatchError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class ResolvedInput:
    kind: Literal["upload", "artifact"]
    id: str
    format: SupportedFormat
    path: Path
    sha256: str
    role: str
    ordinal: int
    original_name: str


@dataclass(frozen=True, slots=True)
class ToolContext:
    request: JobExecutionRequest
    tool_name: str
    inputs: tuple[ResolvedInput, ...]
    data_dir: Path
    workspace_root: Path
    staged_dir: Path
    gateway: ModelGateway
    office_gate: OfficeComGate


@dataclass(frozen=True, slots=True)
class ToolResult:
    status: ExecutionStatus
    summary: str
    message: str | None = None
    snapshot: DocumentSnapshot | None = None
    output_path: Path | None = None
    output_format: SupportedFormat | None = None
    warnings: tuple[str, ...] = ()
    error_code: str | None = None
    error_message: str | None = None
    evidence: dict[str, object] = field(default_factory=dict[str, object])
    validation_expected: dict[str, object] = field(
        default_factory=dict[str, object],
    )
    plan_json: dict[str, object] | None = None

    @classmethod
    def succeeded(cls, summary: str) -> ToolResult:
        return cls(status="succeeded", summary=summary)

    @classmethod
    def warning(cls, summary: str, *codes: str) -> ToolResult:
        return cls(status="warning", summary=summary, warnings=tuple(codes))

    @classmethod
    def failed(cls, code: str, message: str) -> ToolResult:
        return cls(
            status="failed",
            summary=message,
            error_code=code,
            error_message=message,
        )


class ToolHandler(Protocol):
    async def execute(self, context: ToolContext) -> ToolResult: ...


@dataclass(frozen=True, slots=True)
class _Registration:
    name: str
    formats: frozenset[SupportedFormat]
    handler: ToolHandler | None


class ToolRegistry:
    def __init__(self) -> None:
        self._entries: list[_Registration] = []

    def register(
        self,
        name: str,
        formats: Iterable[SupportedFormat],
        handler: ToolHandler,
    ) -> None:
        self._entries.append(
            _Registration(name, frozenset(formats), handler),
        )

    def register_metadata(self, name: str) -> None:
        self._entries.append(_Registration(name, frozenset(), None))

    def resolve(
        self,
        name: str,
        file_format: SupportedFormat,
    ) -> ToolHandler:
        for entry in self._entries:
            if (
                entry.name == name
                and entry.handler is not None
                and file_format in entry.formats
            ):
                return entry.handler
        raise ToolDispatchError(
            "TOOL_NOT_REGISTERED",
            f"工具未注册或不支持 {file_format.value}: {name}",
        )

    def registered_names(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(entry.name for entry in self._entries))
```

Add error codes to `ErrorCode` in `backend/app/api/errors.py`:

```python
    TOOL_NOT_REGISTERED = "TOOL_NOT_REGISTERED"
    TOOL_INPUT_INVALID = "TOOL_INPUT_INVALID"
    EDIT_OPERATION_UNSUPPORTED = "EDIT_OPERATION_UNSUPPORTED"
    ARTIFACT_PUBLISH_FAILED = "ARTIFACT_PUBLISH_FAILED"
```

- [x] **Step 4: Run the registry tests and verify GREEN**

Run: `uv run pytest backend/tests/test_tool_registry.py -v`

Expected: PASS.

- [x] **Step 5: Commit**

```bash
git add backend/app/worker/tool_registry.py backend/app/api/errors.py backend/tests/test_tool_registry.py
git commit -m "feat: add format-aware worker tool registry"
```

## Task 2: Frozen Input Resolution

**Files:**
- Modify: `backend/app/worker/composite_executor.py`
- Test: `backend/tests/test_worker_input_resolution.py`

**Interfaces:**
- Consumes: `JobExecutionRequest.frozen_inputs`, `UploadedFile`, published `Artifact`.
- Produces: `InputResolutionError`, `resolve_job_inputs(session, data_dir, request) -> tuple[ResolvedInput, ...]`.

- [x] **Step 1: Write failing input-resolution tests**

```python
import hashlib
from pathlib import Path

import pytest
from app.worker.executor import JobExecutionRequest

from backend.app.worker.composite_executor import (
    InputResolutionError,
    resolve_job_inputs,
)
from backend.tests.support.agent_fixtures import create_task_with_turn, prepare_database


@pytest.mark.asyncio
async def test_resolver_returns_verified_upload(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[("report.docx", "docx", {})],
    )
    body = b"office bytes"
    digest = hashlib.sha256(body).hexdigest()
    with database.sessions() as session:
        from app.infrastructure.db.models.upload import UploadedFile

        uploaded = session.get(UploadedFile, str(file_ids["report.docx"]))
        assert uploaded is not None
        uploaded.sha256 = digest
        uploaded.size_bytes = len(body)
        stored_name = uploaded.stored_name
        session.commit()
    path = database.settings.data_dir / stored_name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    request = JobExecutionRequest(
        task_id=task_id,
        turn_id=turn_id,
        job_id="00000000-0000-0000-0000-000000000001",
        plan_job_id="read-1",
        job_type="read",
        goal="read",
        artifact_slot=None,
        target_format=None,
        execution_spec={"tool": "document.read", "arguments": {}},
        frozen_inputs=(("upload", str(file_ids["report.docx"]), "source_file", digest),),
    )

    with database.sessions() as session:
        resolved = resolve_job_inputs(
            session,
            database.settings.data_dir,
            request,
        )

    assert resolved[0].format.value == "docx"
    assert resolved[0].sha256 == digest
    assert resolved[0].path == path


def test_resolver_rejects_hash_mismatch(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[("report.docx", "docx", {})],
    )
    request = JobExecutionRequest(
        task_id=task_id,
        turn_id=turn_id,
        job_id="00000000-0000-0000-0000-000000000001",
        plan_job_id="read-1",
        job_type="read",
        goal="read",
        artifact_slot=None,
        target_format=None,
        execution_spec={"tool": "document.read", "arguments": {}},
        frozen_inputs=(("upload", str(file_ids["report.docx"]), "source_file", "0" * 64),),
    )

    with database.sessions() as session:
        with pytest.raises(InputResolutionError) as exc_info:
            resolve_job_inputs(session, database.settings.data_dir, request)

    assert exc_info.value.code == "TOOL_INPUT_INVALID"
```

- [x] **Step 2: Verify RED**

Run: `uv run pytest backend/tests/test_worker_input_resolution.py -v`

Expected: FAIL because `composite_executor.py` and `resolve_job_inputs` do not exist.

- [x] **Step 3: Implement resolver**

Create `backend/app/worker/composite_executor.py` with:

```python
from __future__ import annotations

import hashlib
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


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_job_inputs(
    session: Session,
    data_dir: Path,
    request: JobExecutionRequest,
) -> tuple[ResolvedInput, ...]:
    resolved: list[ResolvedInput] = []
    for kind, input_id, role, frozen_hash in request.frozen_inputs:
        if kind == "upload":
            uploaded = session.get(UploadedFile, input_id)
            if uploaded is None or uploaded.task_id != request.task_id:
                raise InputResolutionError(
                    "TOOL_INPUT_INVALID",
                    "输入文件不属于当前任务",
                )
            relative_path = uploaded.stored_name
            file_format = SupportedFormat(uploaded.format)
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
            file_format = SupportedFormat(artifact.format)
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
        if frozen_hash and actual_hash != frozen_hash:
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
```

- [x] **Step 4: Verify GREEN**

Run: `uv run pytest backend/tests/test_worker_input_resolution.py -v`

Expected: PASS.

- [x] **Step 5: Commit**

```bash
git add backend/app/worker/composite_executor.py backend/tests/test_worker_input_resolution.py
git commit -m "feat: resolve frozen worker inputs"
```

## Task 3: Read Snapshot Persistence

**Files:**
- Create: `backend/app/worker/artifact_publisher.py`
- Test: `backend/tests/test_artifact_publisher.py`

**Interfaces:**
- Consumes: `ToolContext`, `ToolResult`, `DocumentSnapshot`, `ValidationStore`, `Clock`.
- Produces: `ArtifactPublisher.persist_read(context, result) -> ReadPublishResult`.

- [ ] **Step 1: Write the failing snapshot-persistence test**

```python
import hashlib
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import pytest
from app.documents.snapshot import DocumentBlock, DocumentSnapshot
from app.api.schemas.uploads import SupportedFormat
from app.infrastructure.db.models.job import Job, JobAttempt
from app.infrastructure.db.models.task import Message
from app.infrastructure.db.models.upload import (
    ContentChunk,
    DocumentSnapshot as SnapshotRow,
    UploadedFile,
)
from app.infrastructure.model_gateway import FakeModelGateway
from app.infrastructure.office.gate import OfficeComGate
from app.worker.executor import JobExecutionRequest
from sqlalchemy import select

from backend.app.worker.artifact_publisher import ArtifactPublisher
from backend.app.worker.tool_registry import ResolvedInput, ToolContext, ToolResult
from backend.tests.support.agent_fixtures import (
    TestDatabase,
    create_task_with_turn,
    fixed_clock,
    prepare_database,
)


@dataclass
class ReadPublishFixture:
    database: TestDatabase
    request: JobExecutionRequest
    context: ToolContext
    publisher: ArtifactPublisher
    result: ToolResult

    def publish(self):
        return self.publisher.persist_read(self.context, self.result)


def make_read_publish_fixture(tmp_path: Path) -> ReadPublishFixture:
    database = prepare_database(tmp_path)
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[("report.docx", "docx", {})],
    )
    body = b"document bytes"
    digest = hashlib.sha256(body).hexdigest()
    with database.sessions() as session:
        uploaded = session.get(UploadedFile, str(file_ids["report.docx"]))
        assert uploaded is not None
        uploaded.sha256 = digest
        uploaded.size_bytes = len(body)
        source_path = database.settings.data_dir / uploaded.stored_name
        source_path.parent.mkdir(parents=True, exist_ok=True)
        source_path.write_bytes(body)
        job_id = str(uuid4())
        attempt_id = str(uuid4())
        session.add(
            Job(
                id=job_id,
                task_id=task_id,
                turn_id=turn_id,
                plan_index=0,
                job_type="read",
                goal="read report.docx",
                status="planned",
                dependency_state="ready",
                execution_spec_json={
                    "tool": "document.read",
                    "arguments": {},
                },
                created_at=fixed_clock().now(),
            ),
        )
        session.flush()
        session.add(
            JobAttempt(
                id=attempt_id,
                job_id=job_id,
                attempt_no=1,
                status="running",
                started_at=fixed_clock().now(),
            ),
        )
        session.commit()
    request = JobExecutionRequest(
        task_id=task_id,
        turn_id=turn_id,
        job_id=job_id,
        plan_job_id="read-1",
        job_type="read",
        goal="read report.docx",
        artifact_slot=None,
        target_format=None,
        execution_spec={"tool": "document.read", "arguments": {}},
        attempt_id=attempt_id,
        frozen_inputs=(
            ("upload", str(file_ids["report.docx"]), "source_file", digest),
        ),
    )
    snapshot = DocumentSnapshot(
        source_kind="uploaded_file",
        source_id=str(file_ids["report.docx"]),
        format="docx",
        content_hash=digest,
        blocks=[
            DocumentBlock(
                id="p1",
                kind="paragraph",
                text="Quarterly revenue grew.",
                locator={"part": "body", "paragraph_index": 1},
            ),
        ],
    )
    context = ToolContext(
        request=request,
        tool_name="document.read",
        inputs=(
            ResolvedInput(
                kind="upload",
                id=str(file_ids["report.docx"]),
                format=SupportedFormat.DOCX,
                path=source_path,
                sha256=digest,
                role="source_file",
                ordinal=0,
                original_name="report.docx",
            ),
        ),
        data_dir=database.settings.data_dir,
        workspace_root=database.settings.data_dir,
        staged_dir=database.settings.data_dir / "staged",
        gateway=FakeModelGateway(),
        office_gate=OfficeComGate(timeout_seconds=1, platform="linux"),
    )
    result = ToolResult(
        status="succeeded",
        summary="read",
        message="[report.docx paragraph:1]\nQuarterly revenue grew.",
        snapshot=snapshot,
        evidence={"citations": [{"locator": "paragraph:1"}]},
    )
    publisher = ArtifactPublisher(
        session_factory=database.sessions,
        clock=fixed_clock(),
        data_dir=database.settings.data_dir,
    )
    return ReadPublishFixture(database, request, context, publisher, result)


@pytest.mark.asyncio
async def test_persist_read_writes_snapshot_chunks_message_and_validation(
    tmp_path: Path,
) -> None:
    fixture = make_read_publish_fixture(tmp_path)

    published = fixture.publish()

    with fixture.database.sessions() as session:
        snapshot_row = session.scalar(select(SnapshotRow))
        chunks = session.scalars(select(ContentChunk)).all()
        messages = session.scalars(select(Message).where(Message.role == "assistant")).all()
    assert published.snapshot_id == snapshot_row.id
    assert snapshot_row.content_hash == fixture.context.inputs[0].sha256
    assert len(chunks) == 1
    assert len(messages) == 1
    assert Path(fixture.database.settings.data_dir / snapshot_row.snapshot_path).is_file()
```

- [ ] **Step 2: Verify RED**

Run: `uv run pytest backend/tests/test_artifact_publisher.py::test_persist_read_writes_snapshot_chunks_message_and_validation -v`

Expected: FAIL because `ArtifactPublisher` does not exist.

- [ ] **Step 3: Implement snapshot persistence**

Create `backend/app/worker/artifact_publisher.py` with these public types and method:

```python
@dataclass(frozen=True, slots=True)
class ReadPublishResult:
    snapshot_id: str
    validation_status: str


class ArtifactPublisher:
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

    def persist_read(
        self,
        context: ToolContext,
        result: ToolResult,
    ) -> ReadPublishResult:
        snapshot = result.snapshot
        if snapshot is None or result.message is None:
            raise ValueError("read result requires snapshot and message")
        source = context.inputs[0]
        now = self._clock.now()
        with self._session_factory() as session:
            existing = self._existing_snapshot(session, source)
            if existing is None:
                snapshot_id = str(uuid4())
                snapshot_path = f"tasks/{context.request.task_id}/snapshots/{snapshot_id}.json"
                absolute = resolve_relative_path(self._data_dir, snapshot_path)
                absolute.parent.mkdir(parents=True, exist_ok=True)
                absolute.write_text(
                    json.dumps(
                        snapshot.model_dump(mode="json"),
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                row = SnapshotRow(
                    id=snapshot_id,
                    artifact_id=source.id if source.kind == "artifact" else None,
                    uploaded_file_id=source.id if source.kind == "upload" else None,
                    format=snapshot.format,
                    schema_version=snapshot.schema_version,
                    content_hash=snapshot.content_hash,
                    snapshot_path=snapshot_path,
                    metadata_json={
                        "metadata": snapshot.metadata,
                        "outline": [
                            block.model_dump(mode="json")
                            for block in snapshot.outline
                        ],
                        "warnings": snapshot.warnings,
                    },
                    created_at=now,
                )
                session.add(row)
                session.flush()
                for ordinal, block in enumerate(snapshot.blocks):
                    session.add(
                        ContentChunk(
                            snapshot_id=snapshot_id,
                            ordinal=ordinal,
                            block_id=block.id,
                            text=block.text,
                            search_text=block.text.casefold(),
                            locator_json=block.locator,
                            token_estimate=max(1, len(block.text) // 4),
                        ),
                    )
            else:
                snapshot_id = existing.id
            session.add(
                Message(
                    task_id=context.request.task_id,
                    turn_id=context.request.turn_id,
                    role="assistant",
                    content=result.message,
                    metadata_json={
                        "kind": "office_read_answer",
                        "snapshot_id": snapshot_id,
                        **result.evidence,
                    },
                    created_at=now,
                ),
            )
            report = ValidationReport(
                checks=(
                    ValidationCheck(
                        validator="office.snapshot",
                        status="warning" if result.status == "warning" else "passed",
                        severity="warning" if result.status == "warning" else "info",
                        summary=result.summary,
                        evidence=result.evidence,
                        code="OFFICE_SNAPSHOT",
                    ),
                ),
            )
            ValidationStore.persist(
                session,
                task_id=context.request.task_id,
                turn_id=context.request.turn_id,
                job_id=context.request.job_id,
                job_attempt_id=context.request.attempt_id,
                artifact_id=None,
                report=report,
            )
            append_event(
                session,
                task_id=context.request.task_id,
                turn_id=context.request.turn_id,
                job_id=context.request.job_id,
                event_type="validation.finished",
                severity="warning" if result.status == "warning" else "success",
                message=result.summary,
                data=ValidationFinishedEventData(
                    validator="office.snapshot",
                    status=report.status,
                ),
                created_at=now,
            )
            session.commit()
        return ReadPublishResult(snapshot_id, report.status)

    @staticmethod
    def _existing_snapshot(session: Session, source: ResolvedInput) -> SnapshotRow | None:
        if source.kind == "upload":
            return session.scalar(
                select(SnapshotRow).where(
                    SnapshotRow.uploaded_file_id == source.id,
                ),
            )
        return session.scalar(
            select(SnapshotRow).where(SnapshotRow.artifact_id == source.id),
        )
```

- [ ] **Step 4: Verify GREEN**

Run: `uv run pytest backend/tests/test_artifact_publisher.py::test_persist_read_writes_snapshot_chunks_message_and_validation -v`

Expected: PASS.

- [ ] **Step 5: Add idempotency test**

```python
def test_persist_read_reuses_snapshot_for_same_upload(
    tmp_path: Path,
) -> None:
    fixture = make_read_publish_fixture(tmp_path)
    first = fixture.publish()
    second = fixture.publish()

    assert first.snapshot_id == second.snapshot_id
```

- [ ] **Step 6: Verify GREEN**

Run: `uv run pytest backend/tests/test_artifact_publisher.py -v`

Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add backend/app/worker/artifact_publisher.py backend/tests/test_artifact_publisher.py
git commit -m "feat: persist office read snapshots"
```

## Task 4: Office Read Handler

**Files:**
- Create: `backend/app/worker/office_read.py`
- Modify: `backend/tests/test_office_read_handler.py`

**Interfaces:**
- Consumes: `ToolContext` with exactly one DOCX/XLSX/PPTX input.
- Produces: `OfficeReadHandler.execute(context) -> ToolResult`.

- [ ] **Step 1: Write failing DOCX read test**

```python
from pathlib import Path

import pytest
from docx import Document

from backend.app.worker.office_read import OfficeReadHandler
from backend.tests.test_office_read_handler import make_read_context


@pytest.mark.asyncio
async def test_office_read_handler_returns_docx_locators(tmp_path: Path) -> None:
    source = tmp_path / "report.docx"
    document = Document()
    document.add_heading("Overview", level=1)
    document.add_paragraph("Revenue grew 12%.")
    document.save(source)

    result = await OfficeReadHandler().execute(make_read_context(source, "docx"))

    assert result.status == "succeeded"
    assert result.snapshot is not None
    assert result.snapshot.format == "docx"
    assert "Revenue grew 12%" in result.message
    assert "paragraph:" in result.message
```

- [ ] **Step 2: Add XLSX and PPTX tests**

```python
@pytest.mark.asyncio
async def test_office_read_handler_returns_xlsx_sheet_locator(tmp_path: Path) -> None:
    source = tmp_path / "budget.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Budget"
    sheet.append(["Team", "Amount"])
    sheet.append(["Research", 300])
    workbook.save(source)

    result = await OfficeReadHandler().execute(make_read_context(source, "xlsx"))

    assert result.snapshot is not None
    assert "Budget!A1" in result.message
    assert "Team" in result.message


@pytest.mark.asyncio
async def test_office_read_handler_returns_pptx_slide_locator(tmp_path: Path) -> None:
    source = tmp_path / "deck.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[1])
    slide.shapes.title.text = "Roadmap"
    presentation.save(source)

    result = await OfficeReadHandler().execute(make_read_context(source, "pptx"))

    assert result.snapshot is not None
    assert "slide:1" in result.message
    assert "Roadmap" in result.message
```

- [ ] **Step 3: Add the real test helper and verify RED**

At the top of `backend/tests/test_office_read_handler.py`, add:

```python
import hashlib
from pathlib import Path
from uuid import uuid4

from app.api.schemas.uploads import SupportedFormat
from app.infrastructure.model_gateway import FakeModelGateway
from app.infrastructure.office.gate import OfficeComGate
from app.worker.executor import JobExecutionRequest

from backend.app.worker.tool_registry import ResolvedInput, ToolContext


def make_read_context(source: Path, file_format: str) -> ToolContext:
    task_id = str(uuid4())
    turn_id = str(uuid4())
    job_id = str(uuid4())
    attempt_id = str(uuid4())
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    request = JobExecutionRequest(
        task_id=task_id,
        turn_id=turn_id,
        job_id=job_id,
        plan_job_id="read-1",
        job_type="read",
        goal="读取并总结文件",
        artifact_slot=None,
        target_format=None,
        execution_spec={"tool": "document.read", "arguments": {}},
        attempt_id=attempt_id,
        frozen_inputs=(
            ("upload", str(uuid4()), "source_file", digest),
        ),
    )
    return ToolContext(
        request=request,
        tool_name="document.read",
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
        staged_dir=source.parent / "staged",
        gateway=FakeModelGateway(),
        office_gate=OfficeComGate(timeout_seconds=1, platform="linux"),
    )
```

Run: `uv run pytest backend/tests/test_office_read_handler.py -v`

Expected: FAIL because `OfficeReadHandler` does not exist.

- [ ] **Step 4: Implement OfficeReadHandler**

```python
class OfficeReadHandler:
    def __init__(self) -> None:
        self._readers = {
            SupportedFormat.DOCX: read_word_snapshot,
            SupportedFormat.XLSX: read_excel_snapshot,
            SupportedFormat.PPTX: read_powerpoint_snapshot,
        }

    async def execute(self, context: ToolContext) -> ToolResult:
        if len(context.inputs) != 1:
            return ToolResult.failed(
                "TOOL_INPUT_INVALID",
                "Office 读取 Job 必须恰好包含一个输入文件",
            )
        source = context.inputs[0]
        reader = self._readers.get(source.format)
        if reader is None:
            return ToolResult.failed(
                "TOOL_NOT_REGISTERED",
                f"不支持的 Office 读取格式: {source.format.value}",
            )
        try:
            snapshot = await asyncio.to_thread(reader, source.path)
        except DocumentToolError as exc:
            return ToolResult.failed(exc.code, exc.message)
        snapshot = snapshot.model_copy(
            update={"source_kind": "uploaded_file" if source.kind == "upload" else "artifact", "source_id": source.id},
        )
        message, citations = _summarize_snapshot(source.original_name, snapshot)
        warnings = tuple(snapshot.warnings)
        if not citations:
            warnings = (*warnings, "EMPTY_DOCUMENT")
        status = "warning" if warnings else "succeeded"
        summary = (
            f"已读取 {source.original_name}，包含 {len(snapshot.blocks)} 个可定位内容块"
        )
        return ToolResult(
            status=status,
            summary=summary,
            message=message,
            snapshot=snapshot,
            warnings=warnings,
            evidence={"citations": citations, "source_format": source.format.value},
        )
```

Add the deterministic summary helpers:

```python
def _summarize_snapshot(
    file_name: str,
    snapshot: DocumentSnapshot,
) -> tuple[str, list[dict[str, str]]]:
    selected = [
        block
        for block in snapshot.blocks
        if block.text.strip()
    ]
    if snapshot.format == "docx":
        selected = [*snapshot.outline[:2], *selected[:5]]
    elif snapshot.format == "xlsx":
        selected = selected[:8]
    elif snapshot.format == "pptx":
        selected = selected[:6]
    unique: list[DocumentBlock] = []
    seen: set[tuple[str, str]] = set()
    for block in selected:
        key = (block.id, block.text)
        if key not in seen:
            seen.add(key)
            unique.append(block)
    citations: list[dict[str, str]] = []
    lines = [f"《{file_name}》读取结果"]
    for block in unique:
        label = _locator_label(block)
        if label is None:
            continue
        lines.append(f"[{file_name} {label}]\n{block.text}")
        citations.append(
            {
                "file_name": file_name,
                "locator": label,
                "detail": block.kind,
            },
        )
    if snapshot.warnings:
        lines.append("警告：" + "、".join(snapshot.warnings))
    return "\n\n".join(lines), citations


def _locator_label(block: DocumentBlock) -> str | None:
    locator = block.locator
    if isinstance(locator.get("paragraph_index"), int):
        part = str(locator.get("part", "body"))
        return f"{part}:{locator['paragraph_index']}"
    if isinstance(locator.get("sheet"), str) and isinstance(
        locator.get("cell"),
        str,
    ):
        return f"{locator['sheet']}!{locator['cell']}"
    if isinstance(locator.get("slide_number"), int):
        suffix = ""
        if isinstance(locator.get("shape_id"), int):
            suffix = f" shape:{locator['shape_id']}"
        return f"slide:{locator['slide_number']}{suffix}"
    return None
```

- [ ] **Step 5: Add no-content warning test**

```python
@pytest.mark.asyncio
async def test_empty_docx_read_is_warning(tmp_path: Path) -> None:
    source = tmp_path / "empty.docx"
    Document().save(source)

    result = await OfficeReadHandler().execute(make_read_context(source, "docx"))

    assert result.status == "warning"
    assert "EMPTY_DOCUMENT" in result.warnings
```

- [ ] **Step 6: Verify GREEN**

Run: `uv run pytest backend/tests/test_office_read_handler.py -v`

Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add backend/app/worker/office_read.py backend/tests/test_office_read_handler.py
git commit -m "feat: add office read handler"
```

## Task 5: Edit Artifact Validation and Publication

**Files:**
- Modify: `backend/app/worker/artifact_publisher.py`
- Modify: `backend/tests/test_artifact_publisher.py`

**Interfaces:**
- Consumes: `ToolContext`, `ToolResult.output_path`, validation expected assertions, plan JSON.
- Produces: `ArtifactPublisher.publish_edit(context, result) -> EditPublishResult`.

- [ ] **Step 1: Write failing publication test**

```python
import hashlib
import io
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from docx import Document
from app.api.schemas.uploads import SupportedFormat
from app.infrastructure.db.models.artifact import Artifact
from app.infrastructure.db.models.job import Job, JobAttempt
from app.infrastructure.db.models.upload import UploadedFile
from app.infrastructure.model_gateway import FakeModelGateway
from app.infrastructure.office.gate import OfficeComGate
from app.worker.executor import JobExecutionRequest

from backend.app.worker.tool_registry import ResolvedInput, ToolContext, ToolResult
from backend.tests.support.agent_fixtures import (
    TestDatabase,
    create_task_with_turn,
    fixed_clock,
    prepare_database,
)


@dataclass
class EditPublishFixture:
    database: TestDatabase
    request: JobExecutionRequest
    context: ToolContext
    publisher: ArtifactPublisher
    staged_output: Path
    valid_bytes: bytes

    def publish(self):
        result = ToolResult(
            status="succeeded",
            summary="edited.docx",
            output_path=self.staged_output,
            output_format=SupportedFormat.DOCX,
            validation_expected={"contains": ["Published content"]},
            plan_json={
                "operations": [
                    {
                        "operation": "format_paragraph",
                        "locator": {"part": "body", "paragraph_index": 0},
                        "bold": True,
                    },
                ],
            },
        )
        return self.publisher.publish_edit(self.context, result)

    def publish_same_attempt(self):
        self.staged_output.write_bytes(self.valid_bytes)
        return self.publish()


def make_edit_publish_fixture(tmp_path: Path) -> EditPublishFixture:
    database = prepare_database(tmp_path)
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[("source.docx", "docx", {})],
    )
    source_body = b"source bytes"
    source_digest = hashlib.sha256(source_body).hexdigest()
    document = Document()
    document.add_paragraph("Published content")
    buffer = io.BytesIO()
    document.save(buffer)
    valid_bytes = buffer.getvalue()
    with database.sessions() as session:
        uploaded = session.get(UploadedFile, str(file_ids["source.docx"]))
        assert uploaded is not None
        uploaded.sha256 = source_digest
        uploaded.size_bytes = len(source_body)
        source_path = database.settings.data_dir / uploaded.stored_name
        source_path.parent.mkdir(parents=True, exist_ok=True)
        source_path.write_bytes(source_body)
        job_id = str(uuid4())
        attempt_id = str(uuid4())
        session.add(
            Job(
                id=job_id,
                task_id=task_id,
                turn_id=turn_id,
                plan_index=0,
                job_type="edit",
                goal="edit source.docx",
                status="planned",
                dependency_state="ready",
                artifact_slot="edit-1-output",
                target_format="docx",
                execution_spec_json={"tool": "document.edit", "arguments": {}},
                created_at=fixed_clock().now(),
            ),
        )
        session.flush()
        session.add(
            JobAttempt(
                id=attempt_id,
                job_id=job_id,
                attempt_no=1,
                status="running",
                started_at=fixed_clock().now(),
            ),
        )
        session.commit()
    request = JobExecutionRequest(
        task_id=task_id,
        turn_id=turn_id,
        job_id=job_id,
        plan_job_id="edit-1",
        job_type="edit",
        goal="edit source.docx",
        artifact_slot="edit-1-output",
        target_format="docx",
        execution_spec={
            "tool": "document.edit",
            "arguments": {"output_label": "edited.docx", "hard_constraints": []},
        },
        attempt_id=attempt_id,
        frozen_inputs=(
            ("upload", str(file_ids["source.docx"]), "source_file", source_digest),
        ),
    )
    staged = database.settings.data_dir / "staged"
    staged.mkdir(parents=True, exist_ok=True)
    staged_output = staged / "result.docx"
    staged_output.write_bytes(valid_bytes)
    context = ToolContext(
        request=request,
        tool_name="document.edit",
        inputs=(
            ResolvedInput(
                kind="upload",
                id=str(file_ids["source.docx"]),
                format=SupportedFormat.DOCX,
                path=source_path,
                sha256=source_digest,
                role="source_file",
                ordinal=0,
                original_name="source.docx",
            ),
        ),
        data_dir=database.settings.data_dir,
        workspace_root=database.settings.data_dir,
        staged_dir=staged,
        gateway=FakeModelGateway(),
        office_gate=OfficeComGate(timeout_seconds=1, platform="linux"),
    )
    publisher = ArtifactPublisher(
        session_factory=database.sessions,
        clock=fixed_clock(),
        data_dir=database.settings.data_dir,
    )
    return EditPublishFixture(
        database,
        request,
        context,
        publisher,
        staged_output,
        valid_bytes,
    )


def test_publish_edit_creates_published_artifact(tmp_path: Path) -> None:
    fixture = make_edit_publish_fixture(tmp_path)
    published = fixture.publish()

    assert published.validation_status == "passed"
    assert published.artifact_id is not None
    with fixture.database.sessions() as session:
        artifact = session.get(Artifact, published.artifact_id)
        job = session.get(Job, fixture.request.job_id)
    assert artifact is not None
    assert artifact.state == "published"
    assert artifact.kind == "result"
    assert artifact.sha256 == hashlib.sha256(fixture.valid_bytes).hexdigest()
    assert job.result_artifact_id == artifact.id
    assert not fixture.staged_output.exists()
```

- [ ] **Step 2: Add failed-validation test**

```python
def test_publish_edit_does_not_publish_invalid_output(
    tmp_path: Path,
) -> None:
    fixture = make_edit_publish_fixture(tmp_path)
    fixture.staged_output.write_bytes(b"not a docx")

    published = fixture.publish()

    assert published.validation_status == "failed"
    assert published.artifact_id is None
    with fixture.database.sessions() as session:
        assert session.scalars(select(Artifact)).all() == []
```

- [ ] **Step 3: Verify RED**

Run: `uv run pytest backend/tests/test_artifact_publisher.py -v`

Expected: FAIL because `publish_edit` and `EditPublishResult` do not exist.

- [ ] **Step 4: Implement publish_edit**

```python
@dataclass(frozen=True, slots=True)
class EditPublishResult:
    validation_status: str
    artifact_id: str | None


def publish_edit(
    self,
    context: ToolContext,
    result: ToolResult,
) -> EditPublishResult:
    output = result.output_path
    output_format = result.output_format
    if output is None or output_format is None:
        raise ValueError("edit result requires output_path and output_format")
    report = ValidationPipeline(register_default_validators()).run(
        ValidationContext(
            path=output,
            file_format=output_format,
            workspace_root=context.workspace_root,
            expected=result.validation_expected,
        ),
    )
    with self._session_factory() as session:
        if report.status == "failed":
            self._persist_validation(session, context, None, report)
            self._append_validation_event(session, context, report)
            session.commit()
            output.unlink(missing_ok=True)
            return EditPublishResult("failed", None)
        existing = self._existing_attempt_artifact(session, context)
        if existing is not None:
            output.unlink(missing_ok=True)
            return EditPublishResult("warning" if report.status == "warning" else "passed", existing.id)
        artifact_id = str(uuid4())
        relative_path = (
            f"tasks/{context.request.task_id}/artifacts/"
            f"{artifact_id}.{output_format.value}"
        )
        destination = resolve_relative_path(self._data_dir, relative_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        os.replace(output, destination)
        try:
            content = destination.read_bytes()
            row = Artifact(
                id=artifact_id,
                task_id=context.request.task_id,
                turn_id=context.request.turn_id,
                job_id=context.request.job_id,
                kind="result",
                format=output_format.value,
                relative_path=relative_path,
                sha256=hashlib.sha256(content).hexdigest(),
                size_bytes=len(content),
                state="published",
                is_latest_working=False,
                metadata_json={
                    "file_name": _safe_file_name(
                        context.request.artifact_slot or f"result.{output_format.value}",
                    ),
                    "source_input_ids": [item.id for item in context.inputs],
                    "source_sha256": context.inputs[0].sha256,
                    "tool_name": context.tool_name,
                    "tool_version": 1,
                    "job_attempt_id": context.request.attempt_id,
                    "plan_sha256": _json_digest(result.plan_json or {}),
                    "output_label": result.summary,
                },
                created_at=self._clock.now(),
                published_at=self._clock.now(),
            )
            session.add(row)
            job = session.get(Job, context.request.job_id)
            if job is None:
                raise LookupError(context.request.job_id)
            job.current_artifact_id = artifact_id
            job.result_artifact_id = artifact_id
            self._persist_validation(session, context, artifact_id, report)
            self._append_validation_event(session, context, report)
            append_event(
                session,
                task_id=context.request.task_id,
                turn_id=context.request.turn_id,
                job_id=context.request.job_id,
                event_type="artifact.ready",
                severity="success",
                message="编辑产物已发布",
                data=ArtifactReadyEventData(artifact_id=UUID(artifact_id)),
                created_at=self._clock.now(),
            )
            session.commit()
        except Exception:
            session.rollback()
            destination.unlink(missing_ok=True)
            raise
    return EditPublishResult(
        "warning" if report.status == "warning" else "passed",
        artifact_id,
    )
```

Add the idempotency, filename, plan hash, and validation helpers:

```python
def _existing_attempt_artifact(
    self,
    session: Session,
    context: ToolContext,
) -> Artifact | None:
    artifacts = session.scalars(
        select(Artifact).where(Artifact.job_id == context.request.job_id),
    ).all()
    for artifact in artifacts:
        if (
            artifact.state == "published"
            and artifact.metadata_json.get("job_attempt_id")
            == context.request.attempt_id
        ):
            return artifact
    return None


def _persist_validation(
    self,
    session: Session,
    context: ToolContext,
    artifact_id: str | None,
    report: ValidationReport,
) -> None:
    ValidationStore.persist(
        session,
        task_id=context.request.task_id,
        turn_id=context.request.turn_id,
        job_id=context.request.job_id,
        job_attempt_id=context.request.attempt_id,
        artifact_id=artifact_id,
        report=report,
    )


def _append_validation_event(
    self,
    session: Session,
    context: ToolContext,
    report: ValidationReport,
) -> None:
    append_event(
        session,
        task_id=context.request.task_id,
        turn_id=context.request.turn_id,
        job_id=context.request.job_id,
        event_type="validation.finished",
        severity=(
            "error"
            if report.status == "failed"
            else "warning"
            if report.status == "warning"
            else "success"
        ),
        message=f"编辑验证状态：{report.status}",
        data=ValidationFinishedEventData(
            validator="office.edit",
            status=report.status,
        ),
        created_at=self._clock.now(),
    )


def _safe_file_name(value: str) -> str:
    name = Path(value).name.strip()
    return name or "result"


def _json_digest(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
```

- [ ] **Step 5: Add idempotency and cleanup tests**

```python
def test_publish_edit_reuses_same_attempt_artifact(tmp_path: Path) -> None:
    fixture = make_edit_publish_fixture(tmp_path)
    first = fixture.publish()
    second = fixture.publish_same_attempt()

    assert first.artifact_id == second.artifact_id


def test_publish_edit_cleans_destination_on_db_failure(
    tmp_path: Path,
    monkeypatch,
) -> None:
    fixture = make_edit_publish_fixture(tmp_path)

    def raise_error(*args, **kwargs):
        del args, kwargs
        raise RuntimeError("db failed")

    monkeypatch.setattr(fixture.publisher, "_persist_validation", raise_error)
    with pytest.raises(RuntimeError):
        fixture.publish()
    assert list((fixture.database.settings.data_dir / "tasks").rglob("*.docx")) == []
```

- [ ] **Step 6: Verify GREEN**

Run: `uv run pytest backend/tests/test_artifact_publisher.py -v`

Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add backend/app/worker/artifact_publisher.py backend/tests/test_artifact_publisher.py
git commit -m "feat: publish validated office edit artifacts"
```

## Task 6: Office Edit Handler

**Files:**
- Create: `backend/app/worker/office_edit.py`
- Test: `backend/tests/test_office_edit_handler.py`

**Interfaces:**
- Consumes: exactly one ResolvedInput, `ModelGateway.generate_spec`, format-specific Plan classes, `OfficeComGate`.
- Produces: `OfficeEditHandler.execute(context) -> ToolResult`.

- [ ] **Step 1: Write failing Word edit test**

```python
import hashlib
from pathlib import Path
from uuid import uuid4

from app.api.schemas.uploads import SupportedFormat
from app.infrastructure.office.gate import OfficeComGate
from app.worker.executor import JobExecutionRequest

from backend.app.worker.tool_registry import ResolvedInput, ToolContext


def make_edit_context(source: Path, file_format: str, gateway) -> ToolContext:
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    request = JobExecutionRequest(
        task_id=str(uuid4()),
        turn_id=str(uuid4()),
        job_id=str(uuid4()),
        plan_job_id="edit-1",
        job_type="edit",
        goal="按用户要求编辑文档",
        artifact_slot="edit-1-output",
        target_format=file_format,
        execution_spec={
            "tool": "document.edit",
            "arguments": {
                "output_label": f"edited.{file_format}",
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
        tool_name="document.edit",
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
        gateway=gateway,
        office_gate=OfficeComGate(timeout_seconds=1, platform="linux"),
    )


@pytest.mark.asyncio
async def test_word_edit_plan_is_generated_and_applied(tmp_path: Path) -> None:
    source = tmp_path / "source.docx"
    document = Document()
    paragraph = document.add_paragraph("Old text")
    document.save(source)
    gateway = FakeModelGateway(
        responses={
            ModelOperation.GENERATE_SPEC: {
                "operations": [
                    {
                        "operation": "replace_paragraph",
                        "locator": {"part": "body", "paragraph_index": 0},
                        "text": "New text",
                    },
                ],
                "refresh_fields": False,
            },
        },
    )
    context = make_edit_context(source, "docx", gateway)

    result = await OfficeEditHandler().execute(context)

    assert result.status == "succeeded"
    assert result.output_path is not None
    assert result.output_path.is_file()
    assert result.plan_json is not None
    assert "New text" in "\n".join(
        p.text for p in Document(str(result.output_path)).paragraphs
    )
```

- [ ] **Step 2: Add Excel and PowerPoint tests**

```python
@pytest.mark.asyncio
async def test_excel_edit_plan_is_generated_and_applied(tmp_path: Path) -> None:
    source = tmp_path / "source.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Data"
    sheet.append([" Name ", "Amount"])
    sheet.append([" Alice ", 10])
    workbook.save(source)
    gateway = FakeModelGateway(
        responses={
            ModelOperation.GENERATE_SPEC: {
                "operations": [
                    {"operation": "clean_whitespace", "sheet": "Data"},
                ],
                "expected_cells": {"Data!A1": "Name", "Data!A2": "Alice"},
            },
        },
    )

    result = await OfficeEditHandler().execute(make_edit_context(source, "xlsx", gateway))

    assert result.output_path is not None
    output = openpyxl.load_workbook(result.output_path, data_only=True)
    assert output["Data"]["A1"].value == "Name"
    assert output["Data"]["A2"].value == "Alice"


@pytest.mark.asyncio
async def test_powerpoint_edit_plan_is_generated_and_applied(tmp_path: Path) -> None:
    source = tmp_path / "source.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[1])
    slide.shapes.title.text = "Old title"
    shape_id = slide.shapes.title.shape_id
    presentation.save(source)
    gateway = FakeModelGateway(
        responses={
            ModelOperation.GENERATE_SPEC: {
                "operations": [
                    {
                        "operation": "replace_shape_text",
                        "slide_index": 0,
                        "shape_id": shape_id,
                        "text": "New title",
                    },
                ],
            },
        },
    )

    result = await OfficeEditHandler().execute(make_edit_context(source, "pptx", gateway))

    assert result.output_path is not None
    output = Presentation(str(result.output_path))
    assert output.slides[0].shapes.title.text == "New title"
```

- [ ] **Step 3: Add rejection and invalid-schema tests**

```python
@pytest.mark.asyncio
async def test_powerpoint_add_picture_is_rejected(tmp_path: Path) -> None:
    source = tmp_path / "source.pptx"
    Presentation().save(source)
    gateway = FakeModelGateway(
        responses={
            ModelOperation.GENERATE_SPEC: {
                "operations": [
                    {
                        "operation": "add_picture",
                        "slide_index": 0,
                        "image_path": "/tmp/secret.png",
                    },
                ],
            },
        },
    )

    result = await OfficeEditHandler().execute(make_edit_context(source, "pptx", gateway))

    assert result.status == "failed"
    assert result.error_code == "EDIT_OPERATION_UNSUPPORTED"
    assert result.output_path is None


@pytest.mark.asyncio
async def test_invalid_edit_plan_does_not_create_output(tmp_path: Path) -> None:
    source = tmp_path / "source.docx"
    Document().save(source)
    gateway = FakeModelGateway(responses={ModelOperation.GENERATE_SPEC: {"bad": True}})

    result = await OfficeEditHandler().execute(make_edit_context(source, "docx", gateway))

    assert result.status == "failed"
    assert result.error_code == "MODEL_OUTPUT_INVALID"
    assert result.output_path is None
```

- [ ] **Step 4: Verify RED**

Run: `uv run pytest backend/tests/test_office_edit_handler.py -v`

Expected: FAIL because `OfficeEditHandler` does not exist.

- [ ] **Step 5: Implement OfficeEditHandler**

```python
class OfficeEditHandler:
    async def execute(self, context: ToolContext) -> ToolResult:
        if len(context.inputs) != 1:
            return ToolResult.failed(
                "TOOL_INPUT_INVALID",
                "Office 编辑 Job 必须恰好包含一个输入文件",
            )
        source = context.inputs[0]
        if source.format not in {
            SupportedFormat.DOCX,
            SupportedFormat.XLSX,
            SupportedFormat.PPTX,
        }:
            return ToolResult.failed(
                "TOOL_NOT_REGISTERED",
                f"不支持的 Office 编辑格式: {source.format.value}",
            )
        try:
            snapshot = await asyncio.to_thread(_read_snapshot, source)
            plan = await context.gateway.generate_spec(
                _edit_context(context, source, snapshot),
                _PLAN_TYPES[source.format],
            )
        except ModelGatewayError as exc:
            return ToolResult.failed("MODEL_OUTPUT_INVALID", exc.message)
        if isinstance(plan, PowerPointEditPlan) and any(
            operation.operation == "add_picture" or operation.image_path
            for operation in plan.operations
        ):
            return ToolResult.failed(
                "EDIT_OPERATION_UNSUPPORTED",
                "本批不支持 PowerPoint 图片编辑",
            )
        output = context.staged_dir / f"result.{source.format.value}"
        try:
            warnings, expected = await asyncio.to_thread(
                _apply_plan,
                context,
                source,
                plan,
                output,
            )
        except DocumentToolError as exc:
            return ToolResult.failed(exc.code, exc.message)
        return ToolResult(
            status="warning" if warnings or snapshot.warnings else "succeeded",
            summary=f"已生成 {source.original_name} 的编辑副本",
            output_path=output,
            output_format=source.format,
            warnings=tuple(sorted({*warnings, *snapshot.warnings})),
            evidence={"plan_sha256": _json_digest(plan.model_dump(mode="json"))},
            validation_expected=expected,
            plan_json=plan.model_dump(mode="json"),
        )
```

Add the exact helper implementations:

```python
_PLAN_TYPES = {
    SupportedFormat.DOCX: WordEditPlan,
    SupportedFormat.XLSX: ExcelTransformPlan,
    SupportedFormat.PPTX: PowerPointEditPlan,
}


def _read_snapshot(source: ResolvedInput) -> DocumentSnapshot:
    readers = {
        SupportedFormat.DOCX: read_word_snapshot,
        SupportedFormat.XLSX: read_excel_snapshot,
        SupportedFormat.PPTX: read_powerpoint_snapshot,
    }
    return readers[source.format](source.path)


def _edit_context(
    context: ToolContext,
    source: ResolvedInput,
    snapshot: DocumentSnapshot,
) -> dict[str, JsonValue]:
    arguments = context.request.execution_spec.get("arguments")
    constraints: list[JsonValue] = []
    if isinstance(arguments, dict):
        raw_constraints = arguments.get("hard_constraints")
        if isinstance(raw_constraints, list):
            constraints = [
                str(value)
                for value in raw_constraints
                if isinstance(value, str)
            ]
    return {
        "goal": context.request.goal,
        "format": source.format.value,
        "original_name": source.original_name,
        "constraints": constraints,
        "snapshot": snapshot.model_dump(mode="json"),
    }


def _apply_plan(
    context: ToolContext,
    source: ResolvedInput,
    plan: BaseModel,
    output: Path,
) -> tuple[list[str], dict[str, object]]:
    if isinstance(plan, WordEditPlan):
        result = edit_word_document(
            source.path,
            output,
            workspace_root=context.workspace_root,
            plan=plan,
            office_gate=context.office_gate,
        )
        expected = _word_expected(plan)
        return list(result.warnings), expected
    if isinstance(plan, ExcelTransformPlan):
        arguments = context.request.execution_spec.get("arguments")
        recalculate = (
            isinstance(arguments, dict)
            and arguments.get("recalculate") is True
        )
        result = transform_excel_document(
            source.path,
            output,
            workspace_root=context.workspace_root,
            plan=plan,
            recalculate=recalculate,
            recalculator=(
                lambda edited, destination: context.office_gate.recalculate_excel(
                    edited,
                    destination,
                    context.workspace_root,
                )
            )
            if recalculate
            else None,
        )
        return list(result.warnings), dict(plan.expected_cells)
    if isinstance(plan, PowerPointEditPlan):
        result = edit_powerpoint_document(
            source.path,
            output,
            workspace_root=context.workspace_root,
            plan=plan,
        )
        return list(result.warnings), {}
    raise TypeError(f"unsupported edit plan: {type(plan).__name__}")


def _word_expected(plan: WordEditPlan) -> dict[str, object]:
    values = [
        operation.text
        for operation in plan.operations
        if operation.text is not None and operation.text.strip()
    ]
    return {"contains": values} if values else {}
```

- [ ] **Step 6: Verify GREEN**

Run: `uv run pytest backend/tests/test_office_edit_handler.py -v`

Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add backend/app/worker/office_edit.py backend/tests/test_office_edit_handler.py
git commit -m "feat: add model-planned office edit handler"
```

## Task 7: Composite Job Executor

**Files:**
- Modify: `backend/app/worker/composite_executor.py`
- Test: `backend/tests/test_composite_executor.py`

**Interfaces:**
- Consumes: `ToolRegistry`, `ArtifactPublisher`, `ReadJobExecutor`, `ModelGateway`, `OfficeComGate`.
- Produces: `CompositeJobExecutor.execute(request) -> JobExecutionOutcome`.

- [ ] **Step 1: Write failing Office read dispatch test**

```python
import hashlib
import io
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import openpyxl
import pytest
from docx import Document
from app.api.schemas.uploads import SupportedFormat
from app.infrastructure.db.models.artifact import Artifact
from app.infrastructure.db.models.job import Job, JobAttempt
from app.infrastructure.db.models.upload import ContentChunk, UploadedFile
from app.infrastructure.model_gateway import FakeModelGateway, ModelOperation
from app.infrastructure.office.gate import OfficeComGate
from app.worker.executor import JobExecutionOutcome, JobExecutionRequest
from sqlalchemy import func, select

from backend.app.worker.artifact_publisher import ArtifactPublisher
from backend.app.worker.composite_executor import CompositeJobExecutor
from backend.app.worker.office_edit import OfficeEditHandler
from backend.app.worker.office_read import OfficeReadHandler
from backend.app.worker.tool_registry import ToolRegistry
from backend.tests.support.agent_fixtures import (
    TestDatabase,
    create_task_with_turn,
    fixed_clock,
    prepare_database,
)


class RecordingLegacyRead:
    def __init__(self) -> None:
        self.requests: list[JobExecutionRequest] = []

    async def execute(self, request: JobExecutionRequest) -> JobExecutionOutcome:
        self.requests.append(request)
        return JobExecutionOutcome.succeeded("legacy read")


@dataclass
class CompositeFixture:
    database: TestDatabase
    executor: CompositeJobExecutor
    request: JobExecutionRequest
    legacy: RecordingLegacyRead


def make_composite_fixture(
    tmp_path: Path,
    *,
    file_format: str = "docx",
    job_type: str = "read",
    tool_name: str = "document.read",
    edit_plan: dict | None = None,
) -> CompositeFixture:
    database = prepare_database(tmp_path)
    file_name = f"source.{file_format}"
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[(file_name, file_format, {})],
    )
    if file_format == "docx":
        document = Document()
        document.add_paragraph("Quarterly revenue grew.")
        buffer = io.BytesIO()
        document.save(buffer)
        body = buffer.getvalue()
    elif file_format == "xlsx":
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.title = "Data"
        sheet.append(["Name", "Amount"])
        sheet.append(["Alice", 10])
        buffer = io.BytesIO()
        workbook.save(buffer)
        body = buffer.getvalue()
    elif file_format == "pptx":
        from pptx import Presentation

        presentation = Presentation()
        slide = presentation.slides.add_slide(presentation.slide_layouts[1])
        slide.shapes.title.text = "Roadmap"
        buffer = io.BytesIO()
        presentation.save(buffer)
        body = buffer.getvalue()
    else:
        body = b"plain text"
    digest = hashlib.sha256(body).hexdigest()
    with database.sessions() as session:
        uploaded = session.get(UploadedFile, str(file_ids[file_name]))
        assert uploaded is not None
        uploaded.sha256 = digest
        uploaded.size_bytes = len(body)
        source_path = database.settings.data_dir / uploaded.stored_name
        source_path.parent.mkdir(parents=True, exist_ok=True)
        source_path.write_bytes(body)
        job_id = str(uuid4())
        attempt_id = str(uuid4())
        session.add(
            Job(
                id=job_id,
                task_id=task_id,
                turn_id=turn_id,
                plan_index=0,
                job_type=job_type,
                goal="office job",
                status="planned",
                dependency_state="ready",
                artifact_slot=(
                    f"{job_type}-1-output" if job_type != "read" else None
                ),
                target_format=file_format if job_type != "read" else None,
                execution_spec_json={"tool": tool_name, "arguments": {}},
                created_at=fixed_clock().now(),
            ),
        )
        session.flush()
        session.add(
            JobAttempt(
                id=attempt_id,
                job_id=job_id,
                attempt_no=1,
                status="running",
                started_at=fixed_clock().now(),
            ),
        )
        session.commit()
    gateway = FakeModelGateway(
        responses=(
            {ModelOperation.GENERATE_SPEC: edit_plan}
            if edit_plan is not None
            else {}
        ),
    )
    registry = ToolRegistry()
    office_read = OfficeReadHandler()
    office_edit = OfficeEditHandler()
    legacy = RecordingLegacyRead()
    registry.register(
        "document.read",
        {SupportedFormat.TXT, SupportedFormat.MD, SupportedFormat.CSV},
        legacy,
    )
    registry.register(
        "document.read",
        {SupportedFormat.DOCX, SupportedFormat.XLSX, SupportedFormat.PPTX},
        office_read,
    )
    registry.register(
        "document.edit",
        {SupportedFormat.DOCX, SupportedFormat.XLSX, SupportedFormat.PPTX},
        office_edit,
    )
    publisher = ArtifactPublisher(
        session_factory=database.sessions,
        clock=fixed_clock(),
        data_dir=database.settings.data_dir,
    )
    executor = CompositeJobExecutor(
        session_factory=database.sessions,
        clock=fixed_clock(),
        data_dir=database.settings.data_dir,
        gateway=gateway,
        office_gate=OfficeComGate(timeout_seconds=1, platform="linux"),
        registry=registry,
        publisher=publisher,
        legacy_read=legacy,
    )
    request = JobExecutionRequest(
        task_id=task_id,
        turn_id=turn_id,
        job_id=job_id,
        plan_job_id=f"{job_type}-1",
        job_type=job_type,
        goal="office job",
        artifact_slot=(
            f"{job_type}-1-output" if job_type != "read" else None
        ),
        target_format=file_format if job_type != "read" else None,
        execution_spec={"tool": tool_name, "arguments": {}},
        attempt_id=attempt_id,
        frozen_inputs=(
            ("upload", str(file_ids[file_name]), "source_file", digest),
        ),
    )
    return CompositeFixture(database, executor, request, legacy)


@pytest.mark.asyncio
async def test_composite_executor_runs_office_read_and_persists_snapshot(
    tmp_path: Path,
) -> None:
    fixture = make_composite_fixture(tmp_path)

    outcome = await fixture.executor.execute(fixture.request)

    assert outcome.status == "succeeded"
    with fixture.database.sessions() as session:
        assert session.scalar(select(func.count(ContentChunk.id))) == 1
        assert session.scalar(select(func.count(Artifact.id))) == 0
```

- [ ] **Step 2: Add edit dispatch test**

```python
@pytest.mark.asyncio
async def test_composite_executor_runs_office_edit_and_publishes(
    tmp_path: Path,
) -> None:
    fixture = make_composite_fixture(
        tmp_path,
        job_type="edit",
        tool_name="document.edit",
        edit_plan={
            "operations": [
                {
                    "operation": "replace_paragraph",
                    "locator": {"part": "body", "paragraph_index": 0},
                    "text": "Updated content",
                },
            ],
            "refresh_fields": False,
        },
    )
    outcome = await fixture.executor.execute(
        fixture.request,
    )

    assert outcome.status == "succeeded"
    with fixture.database.sessions() as session:
        artifact = session.scalar(select(Artifact))
        job = session.get(Job, fixture.request.job_id)
    assert artifact is not None
    assert artifact.state == "published"
    assert job.result_artifact_id == artifact.id
```

- [ ] **Step 3: Add legacy delegation and error tests**

```python
@pytest.mark.asyncio
async def test_composite_executor_delegates_txt_read(tmp_path: Path) -> None:
    fixture = make_composite_fixture(tmp_path, file_format="txt")
    outcome = await fixture.executor.execute(fixture.request)

    assert outcome.status == "succeeded"
    assert fixture.legacy.requests == [fixture.request]


@pytest.mark.asyncio
async def test_composite_executor_reports_unregistered_tool(
    tmp_path: Path,
) -> None:
    fixture = make_composite_fixture(tmp_path, tool_name="missing.tool")
    outcome = await fixture.executor.execute(fixture.request)

    assert outcome.status == "failed"
    assert outcome.error_code == "TOOL_NOT_REGISTERED"
```

- [ ] **Step 4: Verify RED**

Run: `uv run pytest backend/tests/test_composite_executor.py -v`

Expected: FAIL because `CompositeJobExecutor` does not exist.

- [ ] **Step 5: Implement CompositeJobExecutor**

```python
class CompositeJobExecutor:
    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        clock: Clock,
        data_dir: Path,
        gateway: ModelGateway,
        office_gate: OfficeComGate,
        registry: ToolRegistry,
        publisher: ArtifactPublisher,
        legacy_read: ReadJobExecutor,
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock
        self._data_dir = data_dir
        self._gateway = gateway
        self._office_gate = office_gate
        self._registry = registry
        self._publisher = publisher
        self._legacy_read = legacy_read

    async def execute(self, request: JobExecutionRequest) -> JobExecutionOutcome:
        try:
            with self._session_factory() as session:
                inputs = resolve_job_inputs(session, self._data_dir, request)
            if not inputs:
                return JobExecutionOutcome.failed(
                    "TOOL_INPUT_INVALID",
                    "Job 缺少输入文件",
                )
            file_format = inputs[0].format
            tool_name = str(request.execution_spec.get("tool", ""))
            handler = self._registry.resolve(tool_name, file_format)
            if handler is self._legacy_read:
                return await self._legacy_read.execute(request)
            return await self._execute_tool(
                request,
                tool_name,
                inputs,
                handler,
            )
        except (InputResolutionError, ToolDispatchError) as exc:
            return JobExecutionOutcome.failed(exc.code, exc.message)
        except Exception as exc:
            return JobExecutionOutcome.failed("TOOL_FAILED", str(exc))
```

Implement `_execute_tool` and its audit helpers:

```python
async def _execute_tool(
    self,
    request: JobExecutionRequest,
    tool_name: str,
    inputs: tuple[ResolvedInput, ...],
    handler: ToolHandler,
) -> JobExecutionOutcome:
    staged = (
        self._data_dir
        / "tasks"
        / request.task_id
        / "work"
        / request.turn_id
        / request.job_id
        / f"attempt-{request.attempt_no}"
        / "staged"
    )
    staged.mkdir(parents=True, exist_ok=True)
    invocation_id = self._begin_tool(request, tool_name)
    started = time.perf_counter()
    context = ToolContext(
        request=request,
        tool_name=tool_name,
        inputs=inputs,
        data_dir=self._data_dir,
        workspace_root=self._data_dir,
        staged_dir=staged,
        gateway=self._gateway,
        office_gate=self._office_gate,
    )
    try:
        result = await handler.execute(context)
        if result.status == "failed":
            outcome = JobExecutionOutcome.failed(
                result.error_code or "TOOL_FAILED",
                result.error_message or result.summary,
            )
        elif request.job_type == "read":
            published = self._publisher.persist_read(context, result)
            outcome = (
                JobExecutionOutcome.warning(result.summary, *result.warnings)
                if result.status == "warning"
                or published.validation_status == "warning"
                else JobExecutionOutcome.succeeded(result.summary)
            )
        else:
            published_edit = self._publisher.publish_edit(context, result)
            if published_edit.validation_status == "failed":
                outcome = JobExecutionOutcome.failed(
                    "VALIDATION_FAILED",
                    "编辑产物未通过验证",
                )
            elif result.status == "warning" or published_edit.validation_status == "warning":
                outcome = JobExecutionOutcome.warning(
                    result.summary,
                    *result.warnings,
                )
            else:
                outcome = JobExecutionOutcome.succeeded(result.summary)
    except Exception as exc:
        outcome = JobExecutionOutcome.failed(
            "ARTIFACT_PUBLISH_FAILED"
            if request.job_type != "read"
            else "TOOL_FAILED",
            str(exc),
        )
    duration_ms = int((time.perf_counter() - started) * 1000)
    self._finish_tool(
        request,
        invocation_id,
        outcome,
        duration_ms,
        result_json={
            "summary": outcome.summary,
            "warning_codes": list(outcome.warning_codes),
        },
    )
    return outcome


def _begin_tool(
    self,
    request: JobExecutionRequest,
    tool_name: str,
) -> str:
    now = self._clock.now()
    with self._session_factory() as session:
        invocation = ToolInvocation(
            task_id=request.task_id,
            turn_id=request.turn_id,
            job_id=request.job_id,
            job_attempt_id=request.attempt_id,
            tool_name=tool_name,
            tool_version=1,
            attempt=1,
            request_json={
                "plan_job_id": request.plan_job_id,
                "tool": tool_name,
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
            message=f"开始执行 {tool_name}",
            data=ToolStartedEventData(tool_name=tool_name),
            created_at=now,
        )
        session.commit()
        return invocation.id


def _finish_tool(
    self,
    request: JobExecutionRequest,
    invocation_id: str,
    outcome: JobExecutionOutcome,
    duration_ms: int,
    *,
    result_json: dict[str, object],
) -> None:
    now = self._clock.now()
    with self._session_factory() as session:
        invocation = session.get(ToolInvocation, invocation_id)
        if invocation is not None:
            invocation.status = outcome.status
            invocation.duration_ms = duration_ms
            invocation.result_json = result_json
        append_event(
            session,
            task_id=request.task_id,
            turn_id=request.turn_id,
            job_id=request.job_id,
            event_type="tool.finished",
            severity={
                "succeeded": "success",
                "warning": "warning",
                "failed": "error",
            }[outcome.status],
            message=outcome.summary,
            data=ToolFinishedEventData(
                tool_name=str(request.execution_spec.get("tool", "")),
                status=outcome.status,
                duration_ms=duration_ms,
            ),
            created_at=now,
        )
        session.commit()
```

Add `registered_tool_names` as a read-only property delegating to the registry.

- [ ] **Step 6: Verify GREEN**

Run: `uv run pytest backend/tests/test_composite_executor.py -v`

Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add backend/app/worker/composite_executor.py backend/tests/test_composite_executor.py
git commit -m "feat: dispatch office jobs through composite executor"
```

## Task 8: Production Runtime Wiring

**Files:**
- Modify: `backend/app/worker/runtime.py`
- Modify: `backend/tests/test_worker_runtime.py`

**Interfaces:**
- Consumes: all prior production types.
- Produces: `build_worker_runner()` with `CompositeJobExecutor`.

- [ ] **Step 1: Write failing runtime composition test**

```python
def test_build_worker_runner_uses_composite_executor(tmp_path: Path) -> None:
    settings = AppSettings.from_env(env={}, cwd=tmp_path)
    engine, runner = build_worker_runner(settings)
    try:
        assert isinstance(runner.executor, CompositeJobExecutor)
    finally:
        engine.dispose()
```

- [ ] **Step 2: Add registry contents test**

```python
def test_composite_registry_contains_office_tools(tmp_path: Path) -> None:
    settings = AppSettings.from_env(env={}, cwd=tmp_path)
    engine, runner = build_worker_runner(settings)
    try:
        executor = runner.executor
        assert isinstance(executor, CompositeJobExecutor)
        assert {
            "document.read",
            "document.edit",
            "word.read",
            "word.edit",
            "word.format",
            "excel.read",
            "excel.transform",
            "ppt.read",
            "ppt.edit",
            "ppt.layout",
            "pdf.read",
        }.issubset(set(executor.registered_tool_names))
    finally:
        engine.dispose()
```

- [ ] **Step 3: Verify RED**

Run: `uv run pytest backend/tests/test_worker_runtime.py -v`

Expected: FAIL because runtime still constructs `ReadJobExecutor` and `WorkerRunner` has no `executor` property.

- [ ] **Step 4: Wire runtime**

In `runtime.py`:

```python
registry = ToolRegistry()
legacy_read = ReadJobExecutor(
    session_factory=sessions,
    clock=clock,
    data_dir=settings.data_dir,
)
office_read = OfficeReadHandler()
office_edit = OfficeEditHandler()
registry.register(
    "document.read",
    {SupportedFormat.TXT, SupportedFormat.MD, SupportedFormat.CSV},
    legacy_read,
)
registry.register(
    "document.read",
    {SupportedFormat.DOCX, SupportedFormat.XLSX, SupportedFormat.PPTX},
    office_read,
)
registry.register(
    "document.edit",
    {SupportedFormat.DOCX, SupportedFormat.XLSX, SupportedFormat.PPTX},
    office_edit,
)
registry.register("word.read", {SupportedFormat.DOCX}, office_read)
registry.register("word.edit", {SupportedFormat.DOCX}, office_edit)
registry.register("word.format", {SupportedFormat.DOCX}, office_edit)
registry.register("excel.read", {SupportedFormat.XLSX}, office_read)
registry.register("excel.transform", {SupportedFormat.XLSX}, office_edit)
registry.register("ppt.read", {SupportedFormat.PPTX}, office_read)
registry.register("ppt.edit", {SupportedFormat.PPTX}, office_edit)
registry.register("ppt.layout", {SupportedFormat.PPTX}, office_edit)
registry.register_metadata("pdf.read")
publisher = ArtifactPublisher(
    session_factory=sessions,
    clock=clock,
    data_dir=settings.data_dir,
)
executor = CompositeJobExecutor(
    session_factory=sessions,
    clock=clock,
    data_dir=settings.data_dir,
    gateway=gateway,
    office_gate=OfficeComGate(
        timeout_seconds=settings.office_render_timeout_seconds,
    ),
    registry=registry,
    publisher=publisher,
    legacy_read=legacy_read,
)
```

Add a read-only `executor` property to `WorkerRunner`.

- [ ] **Step 5: Verify GREEN**

Run: `uv run pytest backend/tests/test_worker_runtime.py -v`

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add backend/app/worker/runtime.py backend/app/worker/runner.py backend/tests/test_worker_runtime.py
git commit -m "feat: wire office tools into worker runtime"
```

## Task 9: Worker-Level Integration and Regression

**Files:**
- Create: `backend/tests/integration/test_office_worker.py`
- Modify: no production files unless integration exposes a defect.

**Interfaces:**
- Consumes: production `build_worker_runner()`, `FakeModelGateway`, real uploaded Office files.
- Produces: end-to-end evidence for read and edit.

- [ ] **Step 1: Write failing DOCX read integration test**

```python
import hashlib
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import pytest
from app.api.schemas.tasks import TurnStatus
from app.api.schemas.uploads import SupportedFormat
from app.infrastructure.db.models.artifact import Artifact
from app.infrastructure.db.models.job import Job
from app.infrastructure.db.models.task import Message
from app.infrastructure.db.models.upload import DocumentSnapshot as SnapshotRow, UploadedFile
from app.infrastructure.model_gateway import FakeModelGateway, ModelOperation
from app.infrastructure.office.gate import OfficeComGate
from app.scheduling.capabilities import StaticCapabilityDirectory
from app.worker.composite_executor import CompositeJobExecutor
from app.worker.lease import LeaseManager
from app.worker.read_executor import ReadJobExecutor
from app.worker.runner import WorkerRunner
from app.worker.tool_registry import ToolRegistry
from docx import Document
import openpyxl
from pptx import Presentation
from sqlalchemy import select

from backend.app.worker.artifact_publisher import ArtifactPublisher
from backend.app.worker.office_edit import OfficeEditHandler
from backend.app.worker.office_read import OfficeReadHandler
from backend.tests.support.agent_fixtures import (
    TestDatabase,
    create_task_with_turn,
    fixed_clock,
    intent_payload,
    prepare_database,
)


@dataclass
class WorkerOfficeFixture:
    database: TestDatabase
    runner: WorkerRunner
    gateway: FakeModelGateway
    source_path: Path
    file_id: UUID

    def sync_upload_hash(self) -> None:
        content = self.source_path.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        with self.database.sessions() as session:
            uploaded = session.get(UploadedFile, str(self.file_id))
            assert uploaded is not None
            uploaded.sha256 = digest
            uploaded.size_bytes = len(content)
            session.commit()


def make_worker_env(
    tmp_path: Path,
    *,
    file_name: str,
    file_format: str,
    instruction: str = "读取文档并总结",
) -> WorkerOfficeFixture:
    database = prepare_database(tmp_path)
    task_id, _, file_ids = create_task_with_turn(
        database.sessions,
        instruction=instruction,
        files=[(file_name, file_format, {})],
    )
    file_id = file_ids[file_name]
    with database.sessions() as session:
        uploaded = session.get(UploadedFile, str(file_id))
        assert uploaded is not None
        source_path = database.settings.data_dir / uploaded.stored_name
        source_path.parent.mkdir(parents=True, exist_ok=True)
        source_path.write_bytes(b"")
        session.commit()
    clock = fixed_clock()
    gateway = FakeModelGateway()
    legacy = ReadJobExecutor(
        session_factory=database.sessions,
        clock=clock,
        data_dir=database.settings.data_dir,
    )
    registry = ToolRegistry()
    office_read = OfficeReadHandler()
    office_edit = OfficeEditHandler()
    registry.register(
        "document.read",
        {SupportedFormat.TXT, SupportedFormat.MD, SupportedFormat.CSV},
        legacy,
    )
    registry.register(
        "document.read",
        {SupportedFormat.DOCX, SupportedFormat.XLSX, SupportedFormat.PPTX},
        office_read,
    )
    registry.register(
        "document.edit",
        {SupportedFormat.DOCX, SupportedFormat.XLSX, SupportedFormat.PPTX},
        office_edit,
    )
    publisher = ArtifactPublisher(
        session_factory=database.sessions,
        clock=clock,
        data_dir=database.settings.data_dir,
    )
    executor = CompositeJobExecutor(
        session_factory=database.sessions,
        clock=clock,
        data_dir=database.settings.data_dir,
        gateway=gateway,
        office_gate=OfficeComGate(timeout_seconds=1, platform="linux"),
        registry=registry,
        publisher=publisher,
        legacy_read=legacy,
    )
    runner = WorkerRunner(
        session_factory=database.sessions,
        clock=clock,
        gateway=gateway,
        lease=LeaseManager(
            database.sessions,
            clock,
            worker_id="office-worker-test",
        ),
        capabilities=StaticCapabilityDirectory.m1_default(),
        executor=executor,
        idle_sleep_seconds=0.0,
    )
    return WorkerOfficeFixture(database, runner, gateway, source_path, file_id)


@pytest.mark.asyncio
async def test_worker_reads_docx_end_to_end(tmp_path: Path) -> None:
    fixture = make_worker_env(tmp_path, file_name="report.docx", file_format="docx")
    document = Document()
    document.add_paragraph("Quarterly revenue grew.")
    document.save(fixture.source_path)
    fixture.sync_upload_hash()
    fixture.gateway.set_response(
        ModelOperation.UNDERSTAND,
        intent_payload(file_ids=(fixture.file_id,)),
    )

    result = await fixture.runner.run_once()

    assert result.turn_status is TurnStatus.SUCCEEDED
    with fixture.database.sessions() as session:
        answer = session.scalar(
            select(Message).where(Message.role == "assistant"),
        )
        snapshot = session.scalar(select(SnapshotRow))
    assert answer is not None
    assert "Quarterly revenue grew" in answer.content
    assert snapshot is not None
```

- [ ] **Step 2: Write failing DOCX edit integration test**

```python
@pytest.mark.asyncio
async def test_worker_edits_docx_and_publishes_artifact(tmp_path: Path) -> None:
    fixture = make_worker_env(
        tmp_path,
        file_name="report.docx",
        file_format="docx",
        instruction="把第一段改成更新后的内容",
    )
    document = Document()
    document.add_paragraph("Old content")
    document.save(fixture.source_path)
    fixture.sync_upload_hash()
    fixture.gateway.set_response(
        ModelOperation.UNDERSTAND,
        intent_payload(
            file_ids=(fixture.file_id,),
            task_kinds=("edit",),
            outputs=[{"label": "updated.docx", "format": "docx"}],
        ),
    )
    fixture.gateway.set_response(
        ModelOperation.GENERATE_SPEC,
        {
            "operations": [
                {
                    "operation": "replace_paragraph",
                    "locator": {"part": "body", "paragraph_index": 0},
                    "text": "Updated content",
                },
            ],
            "refresh_fields": False,
        },
    )

    result = await fixture.runner.run_once()

    assert result.turn_status is TurnStatus.SUCCEEDED
    with fixture.database.sessions() as session:
        artifact = session.scalar(select(Artifact))
        job = session.scalar(select(Job))
    assert artifact is not None
    assert artifact.state == "published"
    assert job.result_artifact_id == artifact.id
    output_path = fixture.database.settings.data_dir / artifact.relative_path
    assert "Updated content" in "\n".join(
        paragraph.text for paragraph in Document(str(output_path)).paragraphs
    )
```

- [ ] **Step 3: Add XLSX edit and PPTX read integration tests**

```python
@pytest.mark.asyncio
async def test_worker_edits_xlsx_end_to_end(tmp_path: Path) -> None:
    fixture = make_worker_env(
        tmp_path,
        file_name="budget.xlsx",
        file_format="xlsx",
        instruction="清理表格空白",
    )
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Data"
    sheet.append([" Name "])
    workbook.save(fixture.source_path)
    fixture.sync_upload_hash()
    fixture.gateway.set_response(
        ModelOperation.UNDERSTAND,
        intent_payload(
            file_ids=(fixture.file_id,),
            task_kinds=("edit",),
            outputs=[{"label": "cleaned.xlsx", "format": "xlsx"}],
        ),
    )
    fixture.gateway.set_response(
        ModelOperation.GENERATE_SPEC,
        {
            "operations": [
                {"operation": "clean_whitespace", "sheet": "Data"},
            ],
            "expected_cells": {"Data!A1": "Name"},
        },
    )

    result = await fixture.runner.run_once()

    assert result.turn_status is TurnStatus.SUCCEEDED
    with fixture.database.sessions() as session:
        artifact = session.scalar(select(Artifact))
    assert artifact is not None
    output = openpyxl.load_workbook(
        fixture.database.settings.data_dir / artifact.relative_path,
        data_only=True,
    )
    assert output["Data"]["A1"].value == "Name"


@pytest.mark.asyncio
async def test_worker_reads_pptx_end_to_end(tmp_path: Path) -> None:
    fixture = make_worker_env(
        tmp_path,
        file_name="deck.pptx",
        file_format="pptx",
    )
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[1])
    slide.shapes.title.text = "Roadmap"
    presentation.save(fixture.source_path)
    fixture.sync_upload_hash()
    fixture.gateway.set_response(
        ModelOperation.UNDERSTAND,
        intent_payload(file_ids=(fixture.file_id,)),
    )

    result = await fixture.runner.run_once()

    assert result.turn_status is TurnStatus.SUCCEEDED
    with fixture.database.sessions() as session:
        answer = session.scalar(
            select(Message).where(Message.role == "assistant"),
        )
        snapshot = session.scalar(select(SnapshotRow))
    assert answer is not None
    assert "slide:1" in answer.content
    assert snapshot is not None
```

- [ ] **Step 4: Verify RED**

Run: `uv run pytest backend/tests/integration/test_office_worker.py -v`

Expected: FAIL until the test helper writes frozen hashes and the production runtime is correctly wired.

- [ ] **Step 5: Confirm the integration helper is complete**

The helper from Step 1 already creates the queued task with
`create_task_with_turn`, writes the real source file to
`uploaded.stored_name`, updates the frozen upload hash, builds
`FakeModelGateway`, and constructs `WorkerRunner` with the production
`CompositeJobExecutor`.

- [ ] **Step 6: Verify GREEN**

Run: `uv run pytest backend/tests/integration/test_office_worker.py -v`

Expected: PASS.

- [ ] **Step 7: Run all affected regressions**

```bash
uv run pytest backend/tests/test_read_executor.py backend/tests/test_worker_runner.py backend/tests/test_worker_runtime.py backend/tests/test_office_read_handler.py backend/tests/test_office_edit_handler.py backend/tests/test_composite_executor.py backend/tests/test_artifact_publisher.py backend/tests/integration/test_office_worker.py -q
uv run ruff check backend/app backend/tests
uv run pyright backend/app backend/tests
```

Expected: all tests pass, ruff reports no errors, pyright reports zero errors.

- [ ] **Step 8: Commit**

```bash
git add backend/tests/integration/test_office_worker.py
git commit -m "test: cover office worker read and edit flows"
```

## Task 10: Final Verification and Tracking

**Files:**
- Modify: `docs/task-tracking.md`
- Verify: all changed production and test files.

- [ ] **Step 1: Run the full required checks**

```bash
uv run pytest backend/tests -q
uv run ruff check .
uv run pyright backend app scripts
```

Expected: all tests pass, ruff reports no errors, pyright reports zero errors.

- [ ] **Step 2: Run migration drift check**

```bash
uv run alembic check
```

Expected: no new migration required.

- [ ] **Step 3: Update task tracking**

Add a completion note to the relevant BE2/BE3/BE4 rows stating:

```text
DOCX/XLSX/PPTX Worker 读取与编辑已接入 CompositeJobExecutor；读取持久化 DocumentSnapshot，编辑经模型 Plan 校验后发布 validated Artifact。
```

Do not mark T61, T82, T83, or broader Office integration tasks complete.

- [ ] **Step 4: Commit tracking update**

```bash
git add docs/task-tracking.md
git commit -m "docs: track office read and edit worker integration"
```

