"""Worker task lease: atomic claim, heartbeat, release, expired-lease recovery.

This is T19. Correctness rests on the database, never on process memory
(``Design.md`` 8.2, 8.3 and 13.4):

* claiming is a compare-and-swap ``UPDATE`` so two concurrent attempts cannot
  both win;
* a heartbeat only extends a lease the caller still owns;
* recovery turns every expired active task, turn and job into ``interrupted``
  without touching published artifacts or unpublished staging files.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import ColumnElement, CursorResult, func, or_, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.api.schemas.tasks import JobStatus, TaskStatus, TurnStatus
from app.infrastructure.clock import Clock
from app.infrastructure.db.models.job import Job
from app.infrastructure.db.models.task import Task, TaskTurn

CLAIMABLE_TASK_STATUSES = frozenset(
    {TaskStatus.QUEUED.value, TaskStatus.WAITING_DEPENDENCY.value},
)
ACTIVE_TASK_STATUSES = frozenset(
    {
        TaskStatus.RUNNING.value,
        TaskStatus.WAITING_DEPENDENCY.value,
        TaskStatus.VALIDATING.value,
        TaskStatus.REPAIRING.value,
    },
)
# A turn is interruptible while it has not reached a terminal state. A turn that
# is merely waiting for the user (``awaiting_clarification``) is not touched.
INTERRUPTIBLE_TURN_STATUSES = frozenset(
    {
        TurnStatus.QUEUED.value,
        TurnStatus.PLANNING.value,
        TurnStatus.RUNNING.value,
        TurnStatus.WAITING_DEPENDENCY.value,
        TurnStatus.VALIDATING.value,
        TurnStatus.REPAIRING.value,
    },
)
ACTIVE_JOB_STATUSES = frozenset(
    {
        JobStatus.PLANNED.value,
        JobStatus.WAITING_DEPENDENCY.value,
        JobStatus.ANALYZING.value,
        JobStatus.PROFILING_TEMPLATE.value,
        JobStatus.CONVERTING.value,
        JobStatus.GENERATING.value,
        JobStatus.MODIFYING.value,
        JobStatus.VALIDATING.value,
        JobStatus.REPAIRING.value,
    },
)

DEFAULT_LEASE_SECONDS = 60
_CLAIM_ATTEMPTS = 8


@dataclass(frozen=True, slots=True)
class ClaimedTask:
    task_id: str
    turn_id: str | None
    worker_id: str
    lease_expires_at: datetime


@dataclass(frozen=True, slots=True)
class RecoveredTask:
    task_id: str
    turn_ids: tuple[str, ...]
    job_ids: tuple[str, ...]
    recovered_at: datetime


def default_worker_id() -> str:
    return f"worker-{uuid4()}"


class LeaseManager:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        clock: Clock,
        *,
        worker_id: str | None = None,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
    ) -> None:
        if lease_seconds <= 0:
            raise ValueError("lease_seconds 必须为正数")
        self._session_factory = session_factory
        self._clock = clock
        self._worker_id = worker_id or default_worker_id()
        self._lease_seconds = lease_seconds

    @property
    def worker_id(self) -> str:
        return self._worker_id

    @property
    def lease_seconds(self) -> int:
        return self._lease_seconds

    def claim_next(self) -> ClaimedTask | None:
        """Atomically claim the oldest claimable task, or return ``None``."""

        now = self._clock.now()
        with self._session_factory() as session:
            candidates = session.scalars(
                select(Task.id)
                .where(
                    Task.status.in_(CLAIMABLE_TASK_STATUSES),
                    _lease_free(now),
                )
                .order_by(Task.created_at.asc(), Task.id.asc())
                .limit(_CLAIM_ATTEMPTS),
            ).all()
        for task_id in candidates:
            claimed = self._claim(task_id)
            if claimed is not None:
                return claimed
        return None

    def _claim(self, task_id: str) -> ClaimedTask | None:
        now = self._clock.now()
        expires_at = now + timedelta(seconds=self._lease_seconds)
        with self._session_factory() as session:
            statement = (
                update(Task)
                .where(
                    Task.id == task_id,
                    Task.status.in_(CLAIMABLE_TASK_STATUSES),
                    _lease_free(now),
                )
                .values(
                    status=TaskStatus.RUNNING.value,
                    lease_owner=self._worker_id,
                    lease_expires_at=expires_at,
                    started_at=func.coalesce(Task.started_at, now),
                    updated_at=now,
                )
            )
            result = cast("CursorResult[Any]", session.execute(statement))
            if result.rowcount != 1:
                session.rollback()
                return None
            task = session.get(Task, task_id)
            session.commit()
            if task is None:
                return None
            return ClaimedTask(
                task_id=task.id,
                turn_id=task.current_turn_id,
                worker_id=self._worker_id,
                lease_expires_at=expires_at,
            )

    def heartbeat(self, task_id: str) -> datetime | None:
        """Extend a lease this worker still owns; ``None`` means ownership lost."""

        now = self._clock.now()
        expires_at = now + timedelta(seconds=self._lease_seconds)
        try:
            with self._session_factory() as session:
                statement = (
                    update(Task)
                    .where(
                        Task.id == task_id,
                        Task.lease_owner == self._worker_id,
                        Task.status.in_(ACTIVE_TASK_STATUSES),
                    )
                    .values(lease_expires_at=expires_at, updated_at=now)
                )
                result = cast("CursorResult[Any]", session.execute(statement))
                if result.rowcount != 1:
                    session.rollback()
                    return None
                session.commit()
                return expires_at
        except OperationalError as exc:
            if not _is_sqlite_lock_error(exc):
                raise
            # A lock can be transient while the local worker owns the write
            # transaction. Do not report an extension that was never persisted:
            # only continue when the database still confirms an unexpired lease.
            deadline = self._owned_lease_deadline(task_id)
            if deadline is not None and deadline.tzinfo is None:
                deadline = deadline.replace(tzinfo=UTC)
            return deadline if deadline is not None and deadline > now else None

    def _owned_lease_deadline(self, task_id: str) -> datetime | None:
        with self._session_factory() as session:
            return session.scalar(
                select(Task.lease_expires_at).where(
                    Task.id == task_id,
                    Task.lease_owner == self._worker_id,
                    Task.status.in_(ACTIVE_TASK_STATUSES),
                ),
            )

    def holds_lease(self, task_id: str) -> bool:
        with self._session_factory() as session:
            owner = session.scalar(
                select(Task.lease_owner).where(Task.id == task_id),
            )
            return owner == self._worker_id

    def release(self, task_id: str) -> None:
        """Drop the lease without changing the task outcome."""

        now = self._clock.now()
        with self._session_factory() as session:
            session.execute(
                update(Task)
                .where(Task.id == task_id, Task.lease_owner == self._worker_id)
                .values(lease_owner=None, lease_expires_at=None, updated_at=now),
            )
            session.commit()

    def recover_expired_leases(
        self,
        *,
        on_recovered: Callable[[Session, RecoveredTask], None] | None = None,
    ) -> tuple[RecoveredTask, ...]:
        """Turn every expired active task into ``interrupted``.

        Published artifacts, uploaded files and validation evidence are left
        untouched; unpublished staging files are never adopted as inputs.
        """

        now = self._clock.now()
        with self._session_factory() as session:
            expired = session.scalars(
                select(Task)
                .where(
                    Task.status.in_(ACTIVE_TASK_STATUSES),
                    or_(
                        Task.lease_expires_at.is_(None),
                        Task.lease_expires_at <= now,
                    ),
                    Task.lease_owner.is_not(None),
                )
                .order_by(Task.created_at.asc(), Task.id.asc()),
            ).all()
            recovered: list[RecoveredTask] = []
            for task in expired:
                result = _interrupt_task(session, task, now)
                if on_recovered is not None:
                    on_recovered(session, result)
                recovered.append(result)
            if recovered:
                session.commit()
            return tuple(recovered)


def _lease_free(now: datetime) -> ColumnElement[bool]:
    return or_(
        Task.lease_owner.is_(None),
        Task.lease_expires_at.is_(None),
        Task.lease_expires_at <= now,
    )


def _is_sqlite_lock_error(error: OperationalError) -> bool:
    original = error.orig
    code = getattr(original, "sqlite_errorcode", None)
    if code in {5, 6}:
        return True
    message = str(original or error).lower()
    return "database is locked" in message or "database table is locked" in message


def _interrupt_task(session: Session, task: Task, now: datetime) -> RecoveredTask:
    turns = session.scalars(
        select(TaskTurn).where(
            TaskTurn.task_id == task.id,
            TaskTurn.status.in_(INTERRUPTIBLE_TURN_STATUSES),
        ),
    ).all()
    jobs = session.scalars(
        select(Job).where(
            Job.task_id == task.id,
            Job.status.in_(ACTIVE_JOB_STATUSES),
        ),
    ).all()

    for job in jobs:
        job.status = JobStatus.INTERRUPTED.value
        job.finished_at = now
        job.error_json = {
            "code": "TASK_INTERRUPTED",
            "message": "Worker 租约过期，执行被中断",
            "details": {"recovered_at": now.isoformat()},
        }
    for turn in turns:
        turn.status = TurnStatus.INTERRUPTED.value
        turn.finished_at = now
        turn.error_json = {
            "code": "TASK_INTERRUPTED",
            "message": "Worker 租约过期，轮次被中断",
            "details": {"recovered_at": now.isoformat()},
        }
    task.status = TaskStatus.INTERRUPTED.value
    task.lease_owner = None
    task.lease_expires_at = None
    task.updated_at = now
    task.finished_at = now
    session.flush()
    return RecoveredTask(
        task_id=task.id,
        turn_ids=tuple(turn.id for turn in turns),
        job_ids=tuple(job.id for job in jobs),
        recovered_at=now,
    )
