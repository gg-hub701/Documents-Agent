# pyright: basic
"""Deterministic fixtures shared by Agent, Scheduler and Worker tests."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from app.agent.roles import FileProfile
from app.api.schemas.uploads import SupportedFormat, UploadPreflight
from app.infrastructure.clock import FixedClock
from app.infrastructure.db.engine import create_engine_for_path
from app.infrastructure.db.models.task import Task, TaskTurn
from app.infrastructure.db.models.upload import Upload, UploadedFile
from app.infrastructure.db.session import create_session_factory
from app.settings import AppSettings
from pydantic import JsonValue
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

FIXED_NOW = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)
SHA_A = "a" * 64
SHA_B = "b" * 64


def migrate(settings: AppSettings) -> None:
    config = Config("alembic.ini")
    config.set_main_option("script_location", "backend/migrations")
    config.set_main_option(
        "sqlalchemy.url",
        f"sqlite+pysqlite:///{settings.database_path.as_posix()}",
    )
    command.upgrade(config, "head")


@dataclass(frozen=True, slots=True)
class TestDatabase:
    settings: AppSettings
    engine: Engine
    sessions: sessionmaker[Session]


def prepare_database(tmp_path: Path) -> TestDatabase:
    settings = AppSettings.from_env(
        env={"DOC_AGENT_DATA_DIR": str(tmp_path)},
        cwd=tmp_path,
    )
    migrate(settings)
    engine = create_engine_for_path(settings.database_path)
    return TestDatabase(
        settings=settings,
        engine=engine,
        sessions=create_session_factory(engine),
    )


def fixed_clock(now: datetime = FIXED_NOW) -> FixedClock:
    return FixedClock(now=now)


def profile(
    *,
    name: str = "notes.txt",
    file_format: str = "txt",
    template_candidate: bool = False,
    with_image_facts: bool = False,
    file_id: UUID | None = None,
) -> FileProfile:
    preflight: dict[str, Any] = {"template_candidate": template_candidate}
    if with_image_facts:
        preflight["image"] = {
            "format": file_format,
            "logical_width": 1200,
            "logical_height": 800,
            "source_width": 1200,
            "source_height": 800,
            "orientation": 1,
            "color_mode": "RGB",
            "has_alpha": False,
        }
    return FileProfile(
        file_id=file_id or uuid4(),
        original_name=name,
        format=SupportedFormat(file_format),
        sha256=SHA_A,
        size_bytes=1024,
        preflight=UploadPreflight.model_validate(preflight),
    )


def create_task_with_turn(
    sessions: sessionmaker[Session],
    *,
    instruction: str = "读取 notes.txt 并总结要点",
    files: Sequence[tuple[str, str, dict[str, Any]]] = (),
    now: datetime = FIXED_NOW,
) -> tuple[str, str, dict[str, UUID]]:
    """Insert a queued task, its first turn and optional uploaded files."""

    task_id = uuid4()
    turn_id = uuid4()
    file_ids: dict[str, UUID] = {}
    with sessions() as session:
        session.add(
            Task(
                id=str(task_id),
                title=instruction[:40],
                status="queued",
                current_turn_id=str(turn_id),
                aggregate_json={
                    "succeeded": 0,
                    "warning": 0,
                    "failed": 0,
                    "blocked": 0,
                },
                created_at=now,
                updated_at=now,
            ),
        )
        session.flush()
        session.add(
            TaskTurn(
                id=str(turn_id),
                task_id=str(task_id),
                sequence=1,
                instruction=instruction,
                task_kinds=[],
                status="queued",
                constraints_json={},
                created_at=now,
            ),
        )
        session.flush()
        for name, file_format, preflight in files:
            file_id = uuid4()
            upload_id = uuid4()
            file_ids[name] = file_id
            session.add(
                Upload(
                    id=str(upload_id),
                    original_name=name,
                    stored_name=f"staging/{upload_id}.bin",
                    sha256=SHA_B,
                    format=file_format,
                    size_bytes=2048,
                    status="consumed",
                    preflight_json=preflight,
                    expires_at=None,
                    created_at=now,
                ),
            )
            session.flush()
            session.add(
                UploadedFile(
                    id=str(file_id),
                    task_id=str(task_id),
                    upload_id=str(upload_id),
                    original_name=name,
                    stored_name=f"tasks/{task_id}/input/{file_id}.bin",
                    sha256=SHA_B,
                    format=file_format,
                    size_bytes=2048,
                    preflight_json=preflight,
                    created_at=now,
                ),
            )
        session.commit()
    return str(task_id), str(turn_id), file_ids


class CapturingGateway:
    """Model gateway wrapper that records the payload it was handed."""

    def __init__(self, delegate: Any) -> None:
        self._delegate = delegate
        self.payloads: list[dict[str, JsonValue]] = []

    async def understand(
        self,
        context: Mapping[str, JsonValue],
        schema: type[Any],
    ) -> Any:
        self.payloads.append(dict(context))
        return await self._delegate.understand(context, schema)

    async def plan_dag(
        self,
        intent: Mapping[str, JsonValue],
        capabilities: Sequence[str],
        schema: type[Any],
    ) -> Any:
        return await self._delegate.plan_dag(intent, capabilities, schema)

    async def map_template(
        self,
        manifest: Mapping[str, JsonValue],
        data_profiles: Sequence[Mapping[str, JsonValue]],
        schema: type[Any],
    ) -> Any:
        return await self._delegate.map_template(manifest, data_profiles, schema)

    async def generate_spec(
        self,
        context: Mapping[str, JsonValue],
        output_schema: type[Any],
    ) -> Any:
        return await self._delegate.generate_spec(context, output_schema)

    async def vision(
        self,
        images_or_regions: Sequence[bytes],
        prompt: str,
        output_schema: type[Any],
    ) -> Any:
        return await self._delegate.vision(images_or_regions, prompt, output_schema)

    async def report(
        self,
        context: Mapping[str, JsonValue],
        output_schema: type[Any],
    ) -> Any:
        return await self._delegate.report(context, output_schema)


def intent_payload(
    *,
    file_ids: Sequence[UUID] = (),
    task_kinds: Sequence[str] = ("read",),
    steps: Sequence[dict[str, Any]] | None = None,
    goal: str = "读取文件并总结要点",
    selected_role: str = "source_file",
    outputs: Sequence[dict[str, Any]] = (),
    conversion_targets: Sequence[dict[str, Any]] = (),
    generation: dict[str, Any] | None = None,
    clarification: dict[str, Any] | None = None,
) -> dict[str, Any]:
    unique_kinds = list(dict.fromkeys(task_kinds))
    step_payloads = (
        list(steps)
        if steps is not None
        else [
            {
                "task_kind": kind,
                "goal": goal if len(unique_kinds) == 1 else f"{goal}（{kind}）",
            }
            for kind in unique_kinds
        ]
    )
    return {
        "steps": step_payloads,
        "goal": goal,
        "files": [
            {
                "file_id": str(file_id),
                "candidate_roles": [
                    {"role": selected_role, "confidence": 0.9, "evidence": ["测试"]},
                ],
                "selected_role": selected_role,
                "confidence": 0.9,
                "evidence": ["测试"],
            }
            for file_id in file_ids
        ],
        "outputs": list(outputs),
        "conversion_targets": list(conversion_targets),
        "generation": generation
        or {"requested": False, "source_file_ids": [], "structure": None},
        "required_operations": [],
        "hard_constraints": [],
        "assumptions": [],
        **({"clarification": clarification} if clarification else {}),
    }


def generation_structure(
    *,
    target_format: str = "docx",
    title: str = "季度经营报告",
) -> dict[str, Any]:
    """A GenerationSpec payload that passes the T57 contract."""

    return {
        "title": title,
        "target_format": target_format,
        "sections": [
            {
                "heading": "执行摘要",
                "paragraphs": ["本季度收入同比增长 12%。"],
            },
            {
                "heading": "指标表",
                "table": {
                    "columns": ["部门", "金额"],
                    "rows": [["销售部", "1000"], ["市场部", "800"]],
                },
            },
        ],
    }


def clarification_payload(question: str = "要修改哪个工作表？") -> dict[str, Any]:
    return {
        "required": True,
        "question": question,
        "suggested_answers": [
            {
                "label": "第 1 个工作表",
                "value": "修改第 1 个工作表",
                "rationale": "第一个工作表通常是被汇总的明细表",
                "recommended": True,
            },
            {
                "label": "第 2 个工作表",
                "value": "修改第 2 个工作表",
                "rationale": "若第 2 个工作表包含统计口径",
                "recommended": False,
            },
        ],
    }
