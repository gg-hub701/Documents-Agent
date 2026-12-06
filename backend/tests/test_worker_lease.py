# pyright: basic
"""T19 tests: atomic claim, heartbeat, release and expired-lease recovery."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

import pytest
from app.api.schemas.tasks import TaskStatus
from app.infrastructure.db.models.job import Job
from app.worker.lease import LeaseManager, default_worker_id
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError

from backend.tests.support.agent_fixtures import (
    FIXED_NOW,
    create_task_with_turn,
    fixed_clock,
    prepare_database,
)


def _manager(database, clock, worker_id: str, lease_seconds: int = 60):
    return LeaseManager(
        database.sessions,
        clock,
        worker_id=worker_id,
        lease_seconds=lease_seconds,
    )


def test_claim_only_succeeds_once_for_the_same_task(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    create_task_with_turn(database.sessions)
    first = _manager(database, clock, "worker-a")
    second = _manager(database, clock, "worker-b")

    claimed = first.claim_next()
    rival = second.claim_next()

    assert claimed is not None
    assert claimed.worker_id == "worker-a"
    assert claimed.lease_expires_at == FIXED_NOW + timedelta(seconds=60)
    assert rival is None


def test_claim_requires_the_lease_to_be_free(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, _, _ = create_task_with_turn(database.sessions)
    first = _manager(database, clock, "worker-a")
    second = _manager(database, clock, "worker-b")
    assert first.claim_next() is not None

    # Simulate the race window: the row is claimable by status but still leased.
    with database.sessions() as session:
        session.execute(
            update(type_from_session(session))
            .where(type_from_session(session).id == task_id)
            .values(status=TaskStatus.QUEUED.value),
        )
        session.commit()

    assert second.claim_next() is None


def type_from_session(session):  # pyright: ignore[reportUnknownParameterType]
    from app.infrastructure.db.models.task import Task

    del session
    return Task


def test_claim_takes_the_oldest_task_first(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    create_task_with_turn(database.sessions, instruction="第一个任务")
    clock.advance(5)
    second_id, _, _ = create_task_with_turn(
        database.sessions,
        instruction="第二个任务",
        now=FIXED_NOW + timedelta(seconds=5),
    )
    manager = _manager(database, clock, "worker-a")

    claimed = manager.claim_next()

    assert claimed is not None
    assert claimed.task_id != second_id


def test_heartbeat_extends_only_an_owned_lease(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    create_task_with_turn(database.sessions)
    owner = _manager(database, clock, "worker-a")
    stranger = _manager(database, clock, "worker-b")
    claimed = owner.claim_next()
    assert claimed is not None

    extended = owner.heartbeat(claimed.task_id)
    stolen = stranger.heartbeat(claimed.task_id)

    assert extended == FIXED_NOW + timedelta(seconds=60)
    assert stolen is None
    assert owner.holds_lease(claimed.task_id) is True


def test_heartbeat_propagates_non_lock_database_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    create_task_with_turn(database.sessions)
    manager = _manager(database, clock, "worker-a")
    claimed = manager.claim_next()
    assert claimed is not None

    @contextmanager
    def failing_session() -> Iterator[None]:
        raise OperationalError(
            "UPDATE tasks",
            {},
            sqlite3.OperationalError("disk I/O error"),
        )
        yield

    monkeypatch.setattr(manager, "_session_factory", failing_session)

    with pytest.raises(OperationalError):
        manager.heartbeat(claimed.task_id)


def test_heartbeat_reports_the_persisted_deadline_when_a_lock_is_transient(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    create_task_with_turn(database.sessions)
    manager = _manager(database, clock, "worker-a")
    claimed = manager.claim_next()
    assert claimed is not None
    calls = 0

    @contextmanager
    def locked_then_real() -> Iterator[object]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OperationalError(
                "UPDATE tasks",
                {},
                sqlite3.OperationalError("database is locked"),
            )
        with database.sessions() as session:
            yield session

    monkeypatch.setattr(manager, "_session_factory", locked_then_real)
    clock.advance(10)

    renewed = manager.heartbeat(claimed.task_id)

    assert renewed == claimed.lease_expires_at


def test_heartbeat_returns_none_when_a_lock_outlives_the_lease(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    create_task_with_turn(database.sessions)
    manager = _manager(database, clock, "worker-a")
    claimed = manager.claim_next()
    assert claimed is not None
    calls = 0

    @contextmanager
    def locked_then_real() -> Iterator[object]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OperationalError(
                "UPDATE tasks",
                {},
                sqlite3.OperationalError("database is locked"),
            )
        with database.sessions() as session:
            yield session

    monkeypatch.setattr(manager, "_session_factory", locked_then_real)
    clock.advance(61)

    assert manager.heartbeat(claimed.task_id) is None


def test_release_frees_the_lease_for_the_next_cycle(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    create_task_with_turn(database.sessions)
    first = _manager(database, clock, "worker-a")
    second = _manager(database, clock, "worker-b")
    claimed = first.claim_next()
    assert claimed is not None

    first.release(claimed.task_id)
    with database.sessions() as session:
        with_session_reset(session, claimed.task_id)

    reclaimed = second.claim_next()

    assert first.holds_lease(claimed.task_id) is False
    assert reclaimed is not None
    assert reclaimed.worker_id == "worker-b"


def with_session_reset(session, task_id: str) -> None:
    """Put the task back into a claimable status, as the Worker would."""

    task = session.get(type_from_session(session), task_id)
    assert task is not None
    task.status = TaskStatus.QUEUED.value
    session.commit()


def test_default_worker_id_is_unique() -> None:
    assert default_worker_id() != default_worker_id()


def test_expired_lease_is_recovered_as_interrupted(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, _ = create_task_with_turn(database.sessions)
    manager = _manager(database, clock, "worker-a")
    claimed = manager.claim_next()
    assert claimed is not None
    with database.sessions() as session:
        job = Job(
            task_id=task_id,
            turn_id=turn_id,
            plan_index=0,
            job_type="read",
            goal="读取文件",
            status="analyzing",
            dependency_state="ready",
        )
        session.add(job)
        session.commit()
        job_id = job.id

    clock.advance(120)
    recovered = manager.recover_expired_leases()

    assert [item.task_id for item in recovered] == [task_id]
    assert recovered[0].job_ids == (job_id,)
    with database.sessions() as session:
        task = session.get(type_from_session(session), task_id)
        assert task is not None
        assert task.status == TaskStatus.INTERRUPTED.value
        assert task.lease_owner is None
        assert task.finished_at is not None

        stored_job = session.get(Job, job_id)
        assert stored_job is not None
        assert stored_job.status == "interrupted"
        assert stored_job.error_json is not None
        assert stored_job.error_json["code"] == "TASK_INTERRUPTED"


def test_live_lease_is_not_recovered(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    create_task_with_turn(database.sessions)
    manager = _manager(database, clock, "worker-a")
    assert manager.claim_next() is not None

    clock.advance(10)
    recovered = manager.recover_expired_leases()

    assert recovered == ()


def test_released_task_is_not_recovered(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, _, _ = create_task_with_turn(database.sessions)
    manager = _manager(database, clock, "worker-a")
    claimed = manager.claim_next()
    assert claimed is not None
    manager.release(claimed.task_id)

    clock.advance(120)
    recovered = manager.recover_expired_leases()

    # A released task is resumable, not interrupted: no worker holds it.
    assert recovered == ()
    with database.sessions() as session:
        task = session.get(type_from_session(session), task_id)
        assert task is not None
        assert task.status == TaskStatus.RUNNING.value


def test_claimable_status_query_ignores_terminal_tasks(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, _, _ = create_task_with_turn(database.sessions)
    with database.sessions() as session:
        task = session.get(type_from_session(session), task_id)
        assert task is not None
        task.status = TaskStatus.SUCCEEDED.value
        session.commit()

    assert _manager(database, clock, "worker-a").claim_next() is None


def test_job_ids_are_recorded_in_recovery(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    clock = fixed_clock()
    task_id, turn_id, _ = create_task_with_turn(database.sessions)
    with database.sessions() as session:
        session.add(
            Job(
                task_id=task_id,
                turn_id=turn_id,
                plan_index=0,
                job_type="read",
                goal="读取文件",
                status="planned",
                dependency_state="ready",
            ),
        )
        session.commit()
    manager = _manager(database, clock, "worker-a")
    assert manager.claim_next() is not None
    clock.advance(120)

    recovered = manager.recover_expired_leases()

    assert recovered[0].turn_ids == (turn_id,)
    with database.sessions() as session:
        statuses = session.scalars(
            select(Job.status).where(Job.task_id == task_id),
        ).all()
    assert statuses == ["interrupted"]
