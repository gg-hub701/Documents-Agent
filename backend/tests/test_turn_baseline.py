"""Regression coverage for multi-turn baseline selection."""

from __future__ import annotations

import hashlib
from pathlib import Path
from uuid import uuid4

import pytest
from app.agent.orchestrator import TurnOrchestrator
from app.infrastructure.db.models.artifact import Artifact
from app.infrastructure.db.models.job import JobInput
from app.infrastructure.db.models.task import Task, TaskTurn
from app.infrastructure.model_gateway import FakeModelGateway, ModelOperation
from sqlalchemy import select

from backend.tests.support.agent_fixtures import (
    FIXED_NOW,
    create_task_with_turn,
    fixed_clock,
    intent_payload,
    prepare_database,
)


@pytest.mark.asyncio
async def test_modifying_turn_plans_the_selected_published_artifact_as_its_input(
    tmp_path: Path,
) -> None:
    database = prepare_database(tmp_path)
    task_id, first_turn_id, file_ids = create_task_with_turn(
        database.sessions,
        instruction="删除第 9 页并交换第 12、13 页",
        files=[("deck.pptx", "pptx", {})],
    )
    uploaded_id = file_ids["deck.pptx"]
    second_turn_id = str(uuid4())
    artifact_id = str(uuid4())
    artifact_body = b"published deck"
    artifact_path = (
        database.settings.data_dir
        / "tasks"
        / task_id
        / "artifacts"
        / f"{artifact_id}.pptx"
    )
    artifact_path.parent.mkdir(parents=True)
    artifact_path.write_bytes(artifact_body)

    with database.sessions() as session:
        task = session.get(Task, task_id)
        first_turn = session.get(TaskTurn, first_turn_id)
        assert task is not None
        assert first_turn is not None
        task.status = "succeeded"
        task.current_turn_id = second_turn_id
        first_turn.status = "succeeded"
        session.add(
            Artifact(
                id=artifact_id,
                task_id=task_id,
                turn_id=first_turn_id,
                kind="result",
                format="pptx",
                relative_path=artifact_path.relative_to(
                    database.settings.data_dir,
                ).as_posix(),
                sha256=hashlib.sha256(artifact_body).hexdigest(),
                size_bytes=len(artifact_body),
                state="published",
                metadata_json={"file_name": "deck-edited.pptx"},
                created_at=FIXED_NOW,
                published_at=FIXED_NOW,
            ),
        )
        session.add(
            TaskTurn(
                id=second_turn_id,
                task_id=task_id,
                sequence=2,
                instruction="把每页标题改成微软雅黑 28pt 白色加粗",
                task_kinds=[],
                status="queued",
                constraints_json={
                    "base_refs": [{"kind": "artifact", "id": artifact_id}],
                },
                created_at=FIXED_NOW,
            ),
        )
        session.commit()

    gateway = FakeModelGateway(
        responses={
            ModelOperation.UNDERSTAND: intent_payload(
                file_ids=(uploaded_id,),
                task_kinds=("edit",),
                goal="把每页标题改成微软雅黑 28pt 白色加粗",
                outputs=[{"label": "deck-title-fixed.pptx", "format": "pptx"}],
            ),
        },
    )

    with database.sessions() as session:
        await TurnOrchestrator(
            session=session,
            gateway=gateway,
            clock=fixed_clock(),
        ).plan_turn(task_id=task_id, turn_id=second_turn_id)
        job_inputs = session.scalars(select(JobInput)).all()

    assert len(job_inputs) == 1
    assert job_inputs[0].input_kind == "artifact"
    assert job_inputs[0].input_id == artifact_id
