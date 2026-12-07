# pyright: basic
"""Shared deterministic harness for the M3 (T71) integration matrix.

 Combines the DAG seed/executor pattern from ``test_dag_scheduler`` with the
 Worker env pattern from ``test_office_worker`` and the fixture loaders from
 ``test_fixture_workflow``. Everything runs offline with a fixed clock, a fake
 model gateway and committed fixtures.
"""

from __future__ import annotations

import csv
import hashlib
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict, cast
from uuid import uuid4

from app.api.schemas.tasks import DependencyState, JobStatus
from app.infrastructure.db.models.artifact import Artifact
from app.infrastructure.db.models.event import ExecutionEvent
from app.infrastructure.db.models.job import Job, JobDependency, JobInput
from app.infrastructure.db.models.task import Task, TaskTurn
from app.infrastructure.model_gateway import (
    FakeModelGateway,
    FaultInjectingModelGateway,
    ModelFault,
    ModelGateway,
)
from app.scheduling.capabilities import StaticCapabilityDirectory
from app.worker.executor import JobExecutionOutcome, JobExecutionRequest
from app.worker.lease import LeaseManager
from app.worker.runner import WorkerRunner
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.tests.support.agent_fixtures import (
    FIXED_NOW,
    TestDatabase,
    fixed_clock,
    intent_payload,
)

FIXTURE_ROOT = Path(__file__).resolve().parents[4] / "data" / "fixture"
TEMPLATES_ROOT = FIXTURE_ROOT / "templates"
TRANSFORM_CASES = FIXTURE_ROOT / "transform" / "transform-cases.csv"
GENERATION_ROOT = FIXTURE_ROOT / "cases"
GENERATION_CASES = GENERATION_ROOT / "generation-cases.csv"
SAMPLES_ROOT = FIXTURE_ROOT / "samples"

UTC_NOW = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)


class CaseRow(TypedDict):
    case_id: str
    source_fixture: str
    source_format: str
    target_format: str
    expected_fidelity: str
    verification: str
    expected_assertions: str
    notes: str


def read_rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as source:
        return [dict(row) for row in csv.DictReader(source)]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def assertions_of(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in text.split(";"):
        if not item.strip():
            continue
        key, _, value = item.partition("=")
        result[key.strip()] = value.strip()
    return result


def fixture_copy(tmp_path: Path) -> Path:
    target = tmp_path / "fixture"
    shutil.copytree(FIXTURE_ROOT, target)
    return target


# --------------------------------------------------------------------------- #
# DAG seeding and scripted execution (mirrors test_dag_scheduler patterns)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class JobSpec:
    plan_job_id: str
    job_type: str = "convert"
    depends_on: tuple[str, ...] = ()
    artifact_inputs: tuple[str, ...] = ()
    artifact_slot: str | None = None


def seed_dag_turn(
    database: TestDatabase,
    raw_specs: list[JobSpec | dict[str, object]],
    *,
    instruction: str = "M3 集成测试任务",
) -> tuple[str, str, dict[str, str]]:
    """Persist a turn whose jobs and dependency edges match ``specs``."""

    specs: list[JobSpec] = [
        spec
        if isinstance(spec, JobSpec)
        else JobSpec(
            plan_job_id=str(spec["plan_job_id"]),
            job_type=str(spec.get("job_type", "convert")),
            depends_on=tuple(str(item) for item in spec.get("depends_on", ())),  # type: ignore[union-attr]
            artifact_inputs=tuple(
                str(item) for item in spec.get("artifact_inputs", ())  # type: ignore[union-attr]
            ),
            artifact_slot=(
                str(spec["artifact_slot"]) if spec.get("artifact_slot") else None
            ),
        )
        for spec in raw_specs
    ]
    task_id = str(uuid4())
    turn_id = str(uuid4())
    now = FIXED_NOW
    row_ids: dict[str, str] = {}
    with database.sessions() as session:
        session.add(
            Task(
                id=task_id,
                title="M3 DAG 集成测试",
                status="queued",
                current_turn_id=turn_id,
                aggregate_json={},
                created_at=now,
                updated_at=now,
            ),
        )
        session.flush()
        session.add(
            TaskTurn(
                id=turn_id,
                task_id=task_id,
                sequence=1,
                instruction=instruction,
                task_kinds=[],
                status="running",
                constraints_json={
                    "intent": intent_payload(
                        task_kinds=("convert",),
                        outputs=[{"label": "集成结果", "format": "pdf"}],
                    ),
                },
                created_at=now,
            ),
        )
        session.flush()
        for index, spec in enumerate(specs):
            job = Job(
                task_id=task_id,
                turn_id=turn_id,
                plan_index=index,
                job_type=spec.job_type,
                goal=spec.plan_job_id,
                status=JobStatus.PLANNED.value,
                dependency_state=(
                    DependencyState.READY.value
                    if not spec.depends_on
                    else DependencyState.WAITING.value
                ),
                artifact_slot=spec.artifact_slot,
                target_format="pdf",
                execution_spec_json={
                    "plan_job_id": spec.plan_job_id,
                    "job_artifact_inputs": [
                        {"job_id": plan_id, "role": "conversion_input", "ordinal": 0}
                        for plan_id in spec.artifact_inputs
                    ],
                },
            )
            session.add(job)
            session.flush()
            row_ids[spec.plan_job_id] = job.id
        for spec in specs:
            for parent in spec.depends_on:
                session.add(
                    JobDependency(
                        job_id=row_ids[spec.plan_job_id],
                        depends_on_job_id=row_ids[parent],
                        required_status="published_success_or_warning",
                        created_at=now,
                    ),
                )
        turn = session.get(TaskTurn, turn_id)
        assert turn is not None
        turn.plan_json = {
            "schema_version": 1,
            "job_row_ids": dict(row_ids),
            "jobs": [
                {
                    "job_id": spec.plan_job_id,
                    "job_type": spec.job_type,
                    "goal": spec.plan_job_id,
                    "input_refs": [
                        {
                            "kind": "job_artifact",
                            "id": plan_id,
                            "role": "conversion_input",
                            "ordinal": 0,
                        }
                        for plan_id in spec.artifact_inputs
                    ],
                    "depends_on": list(spec.depends_on),
                    "output": (
                        {"format": "pdf", "artifact_slot": spec.artifact_slot}
                        if spec.artifact_slot
                        else None
                    ),
                    "operation": {
                        "tool": "document.convert",
                        "arguments": {},
                        "expected_effect": "产出文件",
                    },
                    "verification_checks": [],
                }
                for spec in specs
            ],
        }
        session.commit()
    return task_id, turn_id, row_ids


class ScriptedExecutor:
    """Publishes artifacts for successful jobs and returns scripted outcomes."""

    def __init__(
        self,
        database: TestDatabase,
        script: dict[str, JobExecutionOutcome],
        *,
        publish: bool = True,
    ) -> None:
        self._database = database
        self._script = script
        self._publish_enabled = publish
        self.requests: list[JobExecutionRequest] = []
        self.published: dict[str, str] = {}

    def publish(self, request: JobExecutionRequest, sha: str) -> str:
        now = FIXED_NOW
        with self._database.sessions() as session:
            artifact = Artifact(
                task_id=request.task_id,
                turn_id=request.turn_id,
                job_id=request.job_id,
                kind="result",
                format=request.target_format or "docx",
                relative_path=f"tasks/{request.task_id}/artifacts/{uuid4()}.bin",
                sha256=sha,
                size_bytes=10,
                state="published",
                is_latest_working=False,
                metadata_json={},
                created_at=now,
                published_at=now,
            )
            session.add(artifact)
            session.flush()
            job = session.get(Job, request.job_id)
            assert job is not None
            job.result_artifact_id = artifact.id
            session.commit()
            self.published[request.plan_job_id] = artifact.id
            return artifact.id

    async def execute(self, request: JobExecutionRequest) -> JobExecutionOutcome:
        self.requests.append(request)
        outcome = self._script.get(
            request.plan_job_id,
            JobExecutionOutcome.succeeded(f"{request.plan_job_id} 完成"),
        )
        if outcome.warning_codes:
            with self._database.sessions() as session:
                job = session.get(Job, request.job_id)
                if job is not None:
                    job.warning_codes_json = sorted(
                        {*job.warning_codes_json, *outcome.warning_codes},
                    )
                    session.commit()
        if self._publish_enabled and outcome.status != "failed":
            self.publish(request, "d" * 64)
        return outcome


def dag_runner(
    database: TestDatabase,
    executor: ScriptedExecutor,
    gateway: ModelGateway | None = None,
) -> WorkerRunner:
    return WorkerRunner(
        session_factory=database.sessions,
        clock=fixed_clock(),
        gateway=gateway or FakeModelGateway(responses={}),
        lease=LeaseManager(database.sessions, fixed_clock(), worker_id="w-m3"),
        capabilities=StaticCapabilityDirectory.m1_default(),
        executor=executor,
        idle_sleep_seconds=0.0,
    )


# --------------------------------------------------------------------------- #
# Observability helpers
# --------------------------------------------------------------------------- #
def event_types(
    sessions: sessionmaker[Session], task_id: str
) -> list[str]:
    with sessions() as session:
        return list(
            session.scalars(
                select(ExecutionEvent.type)
                .where(ExecutionEvent.task_id == task_id)
                .order_by(ExecutionEvent.id.asc()),
            ).all(),
        )


def event_ids(sessions: sessionmaker[Session], task_id: str) -> Iterator[int]:
    with sessions() as session:
        rows = session.scalars(
            select(ExecutionEvent.id)
            .where(ExecutionEvent.task_id == task_id)
            .order_by(ExecutionEvent.id.asc()),
        ).all()
    return iter(rows)


def job_inputs_of(
    sessions: sessionmaker[Session], job_id: str
) -> list[JobInput]:
    with sessions() as session:
        return list(
            session.scalars(
                select(JobInput).where(JobInput.job_id == job_id),
            ).all(),
        )


def artifacts_of(
    sessions: sessionmaker[Session], task_id: str
) -> list[Artifact]:
    with sessions() as session:
        return list(
            session.scalars(
                select(Artifact).where(Artifact.task_id == task_id),
            ).all(),
        )


def fault_gateway(
    faults: tuple[ModelFault, ...],
    *,
    responses: dict[object, object] | None = None,
) -> FaultInjectingModelGateway:
    return FaultInjectingModelGateway(
        FakeModelGateway(responses=cast("dict", responses or {})),
        list(faults),
    )
