# pyright: basic

import hashlib
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.api.main import create_app
from app.api.schemas.common import OfficeHealth
from app.application.events import record_to_execution_event
from app.infrastructure.db.models.artifact import Artifact
from app.infrastructure.db.models.event import ExecutionEvent as ExecutionEventRecord
from app.infrastructure.db.models.job import Job
from app.infrastructure.db.models.task import Task
from app.infrastructure.db.models.upload import Upload
from app.worker.lease import LeaseManager
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.tests.support.agent_fixtures import (
    create_task_with_turn,
    fixed_clock,
    prepare_database,
)


def _app(settings):
    return create_app(
        settings=settings,
        office_probe=lambda: OfficeHealth(status="unavailable", detail=None),
        enable_local_security=False,
    )


def test_startup_recovers_expired_lease_and_emits_parseable_events(
    tmp_path: Path,
) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, _ = create_task_with_turn(database.sessions)
    manager = LeaseManager(database.sessions, clock, worker_id="worker-old")
    assert manager.claim_next() is not None
    with database.sessions() as session:
        session.add(
            Job(
                task_id=task_id,
                turn_id=turn_id,
                plan_index=0,
                job_type="read",
                goal="读取文件",
                status="analyzing",
                dependency_state="ready",
            )
        )
        session.commit()
    clock.advance(120)

    with TestClient(_app(database.settings)):
        pass

    with database.sessions() as session:
        task = session.get(Task, task_id)
        events = session.scalars(
            select(ExecutionEventRecord)
            .where(ExecutionEventRecord.task_id == task_id)
            .order_by(ExecutionEventRecord.id.asc())
        ).all()
    assert task is not None
    assert task.status == "interrupted"
    assert [event.type for event in events] == [
        "job.status",
        "turn.finished",
        "task.finished",
    ]
    parsed = [record_to_execution_event(event) for event in events]
    assert [event.type for event in parsed] == [
        "job.status",
        "turn.finished",
        "task.finished",
    ]


def test_startup_does_not_recover_live_lease(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    task_id, _, _ = create_task_with_turn(database.sessions)
    live_work = tmp_path / "tasks" / task_id / "work" / "turn" / "job" / "staged"
    live_work.mkdir(parents=True)
    live_file = live_work / "active.tmp"
    live_file.write_bytes(b"active")
    with database.sessions() as session:
        task = session.get(Task, task_id)
        assert task is not None
        task.status = "running"
        task.lease_owner = "worker-live"
        task.lease_expires_at = datetime.now(UTC) + timedelta(hours=1)
        session.commit()

    with TestClient(_app(database.settings)):
        pass

    with database.sessions() as session:
        task = session.get(Task, task_id)
    assert task is not None
    assert task.status == "running"
    assert live_file.exists()


def test_startup_cleans_orphans_and_preserves_published_artifacts(
    tmp_path: Path,
) -> None:
    database = prepare_database(tmp_path)
    task_id, turn_id, _ = create_task_with_turn(database.sessions)
    staging = tmp_path / "staging"
    keep_upload = staging / "keep.bin"
    orphan = staging / "orphan.bin"
    partial = staging / "orphan.part"
    archive = staging / "archive-old.zip"
    for path in (keep_upload, orphan, partial, archive):
        path.write_bytes(b"x")

    with database.sessions() as session:
        session.add(
            Upload(
                id="11111111-1111-4111-8111-111111111111",
                original_name="keep.txt",
                stored_name="keep.bin",
                sha256="a" * 64,
                format="txt",
                size_bytes=1,
                status="validated",
                preflight_json={},
                expires_at=datetime.now(UTC) + timedelta(hours=1),
                created_at=datetime.now(UTC),
            )
        )
        session.commit()

    artifact_path = tmp_path / "tasks" / task_id / "artifacts" / "result.txt"
    artifact_path.parent.mkdir(parents=True, exist_ok=True)
    artifact_path.write_bytes(b"published")
    staged = tmp_path / "tasks" / task_id / "work" / "turn" / "job" / "staged"
    staged.mkdir(parents=True)
    staged_file = staged / "orphan.tmp"
    staged_file.write_bytes(b"staged")
    orphan_task = tmp_path / "tasks" / "orphan-task"
    orphan_task.mkdir(parents=True)
    (orphan_task / "file").write_bytes(b"orphan")
    with database.sessions() as session:
        session.add(
            Artifact(
                id="22222222-2222-4222-8222-222222222222",
                task_id=task_id,
                turn_id=turn_id,
                kind="result",
                format="txt",
                relative_path=f"tasks/{task_id}/artifacts/result.txt",
                sha256=hashlib.sha256(b"published").hexdigest(),
                size_bytes=9,
                state="published",
                metadata_json={"file_name": "result.txt"},
                created_at=datetime.now(UTC),
                published_at=datetime.now(UTC),
            )
        )
        session.commit()

    with TestClient(_app(database.settings)):
        pass

    assert keep_upload.exists()
    assert not orphan.exists()
    assert not partial.exists()
    assert not archive.exists()
    assert artifact_path.exists()
    assert not staged_file.exists()
    assert not orphan_task.exists()


def test_startup_reconciles_deleting_tasks(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    task_id, _, _ = create_task_with_turn(database.sessions)
    task_dir = tmp_path / "tasks" / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    with database.sessions() as session:
        task = session.get(Task, task_id)
        assert task is not None
        task.status = "deleting"
        session.commit()

    with TestClient(_app(database.settings)):
        pass

    with database.sessions() as session:
        assert session.get(Task, task_id) is None
    assert not task_dir.exists()


def test_delete_retry_after_file_failure(tmp_path: Path, monkeypatch) -> None:
    database = prepare_database(tmp_path)
    app = _app(database.settings)
    with TestClient(app) as client:
        task = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "删除重试"},
        ).json()
        task_dir = tmp_path / "tasks" / task["task_id"]
        task_dir.mkdir(parents=True, exist_ok=True)
        original_rmtree = shutil.rmtree
        failed = False

        def flaky_rmtree(path, *args, **kwargs):
            nonlocal failed
            if not failed:
                failed = True
                raise OSError("locked")
            return original_rmtree(path, *args, **kwargs)

        monkeypatch.setattr("app.application.delivery.shutil.rmtree", flaky_rmtree)
        first = client.delete(f"/api/v1/tasks/{task['task_id']}")
        second = client.delete(f"/api/v1/tasks/{task['task_id']}")

    assert first.status_code == 409
    assert first.json()["code"] == "TASK_NOT_READY"
    assert second.status_code == 202
    assert not task_dir.exists()
