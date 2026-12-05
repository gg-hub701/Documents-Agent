# pyright: basic

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from app.api.main import create_app
from app.api.schemas.common import OfficeHealth
from app.infrastructure.db.models.artifact import Artifact, ResultGroup
from app.infrastructure.db.models.job import Job, JobDependency, JobInput
from app.infrastructure.db.models.task import Clarification, Message, Task, TaskTurn
from app.infrastructure.db.models.upload import UploadedFile
from app.settings import AppSettings
from fastapi.testclient import TestClient
from sqlalchemy import select


def task_test_app(tmp_path: Path):
    settings = AppSettings.from_env(
        env={"DOC_AGENT_DATA_DIR": str(tmp_path)},
        cwd=tmp_path,
    )
    config = Config("alembic.ini")
    config.set_main_option("script_location", "backend/migrations")
    config.set_main_option(
        "sqlalchemy.url",
        f"sqlite+pysqlite:///{settings.database_path.as_posix()}",
    )
    command.upgrade(config, "head")
    return create_app(
        settings=settings,
        office_probe=lambda: OfficeHealth(status="unavailable", detail=None),
        enable_local_security=False,
    )


def mark_task_terminal(app, task: dict[str, object]) -> None:
    now = datetime.now(UTC)
    with app.state.session_factory() as session:
        task_row = session.get(Task, str(task["task_id"]))
        turn = session.get(TaskTurn, str(task["current_turn_id"]))
        assert task_row is not None
        assert turn is not None
        task_row.status = "succeeded"
        task_row.finished_at = now
        turn.status = "succeeded"
        turn.finished_at = now
        session.commit()


def test_create_task_returns_queued_empty_dag_and_persists(
    tmp_path: Path,
) -> None:
    with TestClient(task_test_app(tmp_path)) as client:
        response = client.post(
            "/api/v1/tasks",
            json={
                "upload_ids": [],
                "instruction": "从零生成一份季度经营报告",
                "output_hints": [{"format": "docx", "label": "季度报告"}],
            },
        )

    assert response.status_code == 202
    payload = response.json()
    assert payload["title"] == "从零生成一份季度经营报告"
    assert payload["status"] == "queued"
    assert payload["current_turn_id"] == payload["turns"][0]["turn_id"]
    assert payload["turns"][0]["sequence"] == 1
    assert payload["turns"][0]["status"] == "queued"
    assert payload["jobs"] == []

    task_id = payload["task_id"]
    with TestClient(task_test_app(tmp_path)) as client:
        get_response = client.get(f"/api/v1/tasks/{task_id}")

    assert get_response.status_code == 200
    assert get_response.json()["task_id"] == task_id
    assert get_response.json()["turns"][0]["instruction"] == payload["turns"][0][
        "instruction"
    ]


def test_task_detail_exposes_user_and_assistant_messages(
    tmp_path: Path,
) -> None:
    app = task_test_app(tmp_path)
    with TestClient(app) as client:
        task = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "读取 notes.txt"},
        ).json()
        with app.state.session_factory() as session:
            session.add(
                Message(
                    task_id=task["task_id"],
                    turn_id=task["current_turn_id"],
                    role="assistant",
                    content="读取结果：季度目标已达成。[notes.txt line:1-1]",
                    metadata_json={"kind": "read_answer"},
                    created_at=datetime.now(UTC),
                ),
            )
            session.commit()

        response = client.get(f"/api/v1/tasks/{task['task_id']}")

    assert response.status_code == 200
    messages = response.json()["messages"]
    assert [(message["role"], message["content"]) for message in messages] == [
        ("user", "读取 notes.txt"),
        ("assistant", "读取结果：季度目标已达成。[notes.txt line:1-1]"),
    ]
    assert all(message["turn_id"] == task["current_turn_id"] for message in messages)


def test_task_detail_exposes_persisted_job_dag(tmp_path: Path) -> None:
    app = task_test_app(tmp_path)
    with TestClient(app) as client:
        upload = client.post(
            "/api/v1/uploads",
            files={"file": ("notes.txt", b"hello", "text/plain")},
        ).json()
        task = client.post(
            "/api/v1/tasks",
            json={
                "upload_ids": [upload["upload_id"]],
                "instruction": "读取 notes.txt 并转换为 PDF",
            },
        ).json()

        now = datetime.now(UTC)
        with app.state.session_factory() as session:
            uploaded = session.scalars(
                select(UploadedFile).where(
                    UploadedFile.task_id == task["task_id"],
                ),
            ).one()
            first = Job(
                task_id=task["task_id"],
                turn_id=task["current_turn_id"],
                plan_index=0,
                job_type="generate_from_scratch",
                goal="生成报告 DOCX",
                status="succeeded",
                dependency_state="ready",
                target_format="docx",
                warning_codes_json=["FONT_FALLBACK"],
                started_at=now,
                finished_at=now,
                created_at=now,
            )
            session.add(first)
            session.flush()
            artifact = Artifact(
                task_id=task["task_id"],
                turn_id=task["current_turn_id"],
                job_id=first.id,
                kind="result",
                format="docx",
                relative_path=f"tasks/{task['task_id']}/results/report.docx",
                sha256="a" * 64,
                size_bytes=128,
                state="published",
                published_at=now,
                created_at=now,
            )
            session.add(artifact)
            session.flush()
            first.result_artifact_id = artifact.id
            preview = Artifact(
                task_id=task["task_id"],
                turn_id=task["current_turn_id"],
                job_id=first.id,
                kind="preview",
                format="png",
                relative_path=f"tasks/{task['task_id']}/previews/report.png",
                sha256="b" * 64,
                size_bytes=64,
                state="published",
                published_at=now,
                created_at=now,
            )
            session.add(preview)
            staged = Artifact(
                task_id=task["task_id"],
                turn_id=task["current_turn_id"],
                job_id=first.id,
                kind="working",
                format="docx",
                relative_path=f"tasks/{task['task_id']}/working/report.docx",
                sha256="c" * 64,
                size_bytes=64,
                state="staged",
                created_at=now,
            )
            session.add(staged)
            second = Job(
                task_id=task["task_id"],
                turn_id=task["current_turn_id"],
                plan_index=1,
                job_type="convert",
                goal="转换为 PDF",
                status="blocked",
                dependency_state="blocked",
                target_format="pdf",
                error_json={
                    "code": "JOB_INPUT_UNAVAILABLE",
                    "message": "前驱产物哈希校验失败",
                },
                created_at=now,
            )
            session.add(second)
            session.flush()
            session.add_all(
                [
                    JobDependency(
                        job_id=second.id,
                        depends_on_job_id=first.id,
                        created_at=now,
                    ),
                    JobInput(
                        job_id=first.id,
                        input_kind="upload",
                        input_id=uploaded.id,
                        role="source_file",
                        ordinal=0,
                        frozen_sha256=uploaded.sha256,
                    ),
                ],
            )
            session.commit()

        response = client.get(f"/api/v1/tasks/{task['task_id']}")

    assert response.status_code == 200
    jobs = response.json()["jobs"]
    assert [job["goal"] for job in jobs] == [
        "生成报告 DOCX",
        "转换为 PDF",
    ]
    assert jobs[0]["input_refs"] == [
        {
            "kind": "upload",
            "id": uploaded.id,
            "role": "source_file",
            "ordinal": 0,
        },
    ]
    assert jobs[0]["result_artifact_id"] == artifact.id
    assert jobs[0]["result_artifact_ids"] == []
    assert jobs[0]["warnings"] == ["FONT_FALLBACK"]
    assert jobs[1]["depends_on"] == [first.id]
    assert jobs[1]["dependency_state"] == "blocked"
    assert jobs[1]["blocked_reason"] == "前驱产物哈希校验失败"


def test_task_detail_orders_result_group_members_from_manifest(
    tmp_path: Path,
) -> None:
    app = task_test_app(tmp_path)
    with TestClient(app) as client:
        task = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "生成页面图片"},
        ).json()
        now = datetime.now(UTC)
        with app.state.session_factory() as session:
            job = Job(
                task_id=task["task_id"],
                turn_id=task["current_turn_id"],
                plan_index=0,
                job_type="generate_from_scratch",
                goal="生成页面图片",
                status="succeeded",
                dependency_state="ready",
                target_format="png",
                created_at=now,
            )
            session.add(job)
            session.flush()
            group = ResultGroup(
                task_id=task["task_id"],
                turn_id=task["current_turn_id"],
                job_id=job.id,
                target_format="png",
                label="页面图片",
                manifest_json={"files": []},
                state="published",
                published_at=now,
                created_at=now,
            )
            session.add(group)
            session.flush()
            first = Artifact(
                task_id=task["task_id"],
                turn_id=task["current_turn_id"],
                job_id=job.id,
                kind="page_image",
                format="png",
                relative_path=f"tasks/{task['task_id']}/results/1.png",
                sha256="d" * 64,
                size_bytes=32,
                state="published",
                result_group_id=group.id,
                published_at=now,
                created_at=now,
            )
            second = Artifact(
                task_id=task["task_id"],
                turn_id=task["current_turn_id"],
                job_id=job.id,
                kind="page_image",
                format="png",
                relative_path=f"tasks/{task['task_id']}/results/2.png",
                sha256="e" * 64,
                size_bytes=32,
                state="published",
                result_group_id=group.id,
                published_at=now,
                created_at=now,
            )
            session.add_all([first, second])
            session.flush()
            job.result_group_id = group.id
            group.manifest_json = {
                "files": [
                    {"artifact_id": second.id},
                    {"artifact_id": first.id},
                ],
            }
            session.commit()

        response = client.get(f"/api/v1/tasks/{task['task_id']}")

    assert response.status_code == 200
    payload = response.json()
    assert payload["jobs"][0]["result_group_id"] == group.id
    assert payload["jobs"][0]["result_artifact_ids"] == [
        second.id,
        first.id,
    ]
    assert payload["result_groups"][0]["artifact_ids"] == [
        second.id,
        first.id,
    ]


def test_task_detail_projects_only_the_current_turn_jobs(
    tmp_path: Path,
) -> None:
    app = task_test_app(tmp_path)
    with TestClient(app) as client:
        task = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "第一轮"},
        ).json()
        now = datetime.now(UTC)
        with app.state.session_factory() as session:
            session.add(
                Job(
                    task_id=task["task_id"],
                    turn_id=task["current_turn_id"],
                    plan_index=0,
                    job_type="read",
                    goal="第一轮旧 Job",
                    status="interrupted",
                    dependency_state="ready",
                    created_at=now,
                ),
            )
            session.commit()
        mark_task_terminal(app, task)
        second_turn = client.post(
            f"/api/v1/tasks/{task['task_id']}/turns",
            json={"instruction": "第二轮", "base_refs": []},
        ).json()
        with app.state.session_factory() as session:
            session.add(
                Job(
                    task_id=task["task_id"],
                    turn_id=second_turn["current_turn_id"],
                    plan_index=0,
                    job_type="read",
                    goal="第二轮当前 Job",
                    status="planned",
                    dependency_state="ready",
                    created_at=now,
                ),
            )
            session.commit()

        response = client.get(f"/api/v1/tasks/{task['task_id']}")

    assert response.status_code == 200
    assert [job["goal"] for job in response.json()["jobs"]] == [
        "第二轮当前 Job",
    ]


def test_task_creation_consumes_upload_and_moves_file(tmp_path: Path) -> None:
    app = task_test_app(tmp_path)
    with TestClient(app) as client:
        upload = client.post(
            "/api/v1/uploads",
            files={"file": ("notes.txt", b"hello task", "text/plain")},
        ).json()
        response = client.post(
            "/api/v1/tasks",
            json={
                "upload_ids": [upload["upload_id"]],
                "instruction": "总结 notes.txt",
            },
        )

    assert response.status_code == 202
    payload = response.json()
    assert len(payload["uploaded_files"]) == 1
    assert payload["uploaded_files"][0]["original_name"] == "notes.txt"
    task_input_dir = tmp_path / "tasks" / payload["task_id"] / "input"
    assert len(list(task_input_dir.iterdir())) == 1
    assert not list((tmp_path / "staging").glob("*.bin"))

    with TestClient(task_test_app(tmp_path)) as client:
        upload_response = client.get(
            f"/api/v1/uploads/{upload['upload_id']}"
        )
    assert upload_response.json()["status"] == "consumed"


def test_task_creation_replays_idempotent_request(tmp_path: Path) -> None:
    body = {
        "upload_ids": [],
        "instruction": "生成一份项目周报",
    }

    with TestClient(task_test_app(tmp_path)) as client:
        first = client.post(
            "/api/v1/tasks",
            json=body,
            headers={"Idempotency-Key": "task-create-1"},
        )
        replay = client.post(
            "/api/v1/tasks",
            json=body,
            headers={"Idempotency-Key": "task-create-1"},
        )

    assert first.status_code == 202
    assert replay.status_code == 202
    assert first.json()["task_id"] == replay.json()["task_id"]


def test_changed_request_with_same_idempotency_key_conflicts(
    tmp_path: Path,
) -> None:
    with TestClient(task_test_app(tmp_path)) as client:
        client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "生成周报"},
            headers={"Idempotency-Key": "task-create-conflict"},
        )
        response = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "生成月报"},
            headers={"Idempotency-Key": "task-create-conflict"},
        )

    assert response.status_code == 409
    assert response.json()["code"] == "IDEMPOTENCY_CONFLICT"


def test_task_list_uses_cursor_pagination(tmp_path: Path) -> None:
    with TestClient(task_test_app(tmp_path)) as client:
        task_ids = [
            client.post(
                "/api/v1/tasks",
                json={"upload_ids": [], "instruction": f"任务 {index}"},
            ).json()["task_id"]
            for index in range(3)
        ]
        first_page = client.get("/api/v1/tasks?limit=2")
        second_page = client.get(
            f"/api/v1/tasks?limit=2&cursor={first_page.json()['next_cursor']}"
        )

    assert first_page.status_code == 200
    assert len(first_page.json()["items"]) == 2
    assert first_page.json()["has_more"] is True
    assert second_page.status_code == 200
    assert len(second_page.json()["items"]) == 1
    assert second_page.json()["has_more"] is False
    returned_ids = {
        item["task_id"]
        for item in first_page.json()["items"] + second_page.json()["items"]
    }
    assert returned_ids == set(task_ids)


def test_invalid_task_cursor_is_rejected(tmp_path: Path) -> None:
    with TestClient(task_test_app(tmp_path)) as client:
        response = client.get("/api/v1/tasks?cursor=not-a-cursor")

    assert response.status_code == 400
    assert response.json()["code"] == "CURSOR_INVALID"


def test_missing_task_returns_stable_error(tmp_path: Path) -> None:
    with TestClient(task_test_app(tmp_path)) as client:
        response = client.get(
            "/api/v1/tasks/9f2a3dc2-4b76-4f5f-b8ee-5b04e79573ee"
        )

    assert response.status_code == 404
    assert response.json()["code"] == "TASK_NOT_FOUND"


def test_new_turn_is_appended_to_existing_task(tmp_path: Path) -> None:
    app = task_test_app(tmp_path)
    with TestClient(app) as client:
        task = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "生成周报"},
        ).json()
        mark_task_terminal(app, task)
        response = client.post(
            f"/api/v1/tasks/{task['task_id']}/turns",
            json={"instruction": "补充风险章节", "base_refs": []},
        )

    assert response.status_code == 202
    payload = response.json()
    assert len(payload["turns"]) == 2
    assert payload["turns"][1]["sequence"] == 2
    assert payload["current_turn_id"] == payload["turns"][1]["turn_id"]


def test_new_turn_rejects_active_current_turn(tmp_path: Path) -> None:
    app = task_test_app(tmp_path)
    with TestClient(app) as client:
        task = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "生成周报"},
        ).json()
        response = client.post(
            f"/api/v1/tasks/{task['task_id']}/turns",
            json={"instruction": "补充风险章节", "base_refs": []},
        )

    assert response.status_code == 409
    assert response.json()["code"] == "TASK_NOT_READY"


def test_consumed_upload_cannot_create_second_task(tmp_path: Path) -> None:
    with TestClient(task_test_app(tmp_path)) as client:
        upload = client.post(
            "/api/v1/uploads",
            files={"file": ("notes.txt", b"hello", "text/plain")},
        ).json()
        first = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [upload["upload_id"]], "instruction": "任务一"},
        )
        second = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [upload["upload_id"]], "instruction": "任务二"},
        )
        tasks = client.get("/api/v1/tasks").json()

    assert first.status_code == 202
    assert second.status_code == 400
    assert second.json()["code"] == "JOB_INPUT_UNAVAILABLE"
    assert len(tasks["items"]) == 1


def test_new_turn_replays_idempotent_request(tmp_path: Path) -> None:
    app = task_test_app(tmp_path)
    with TestClient(app) as client:
        task = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "生成周报"},
        ).json()
        mark_task_terminal(app, task)
        body = {"instruction": "补充风险章节", "base_refs": []}
        headers = {"Idempotency-Key": "turn-create-1"}
        first = client.post(
            f"/api/v1/tasks/{task['task_id']}/turns",
            json=body,
            headers=headers,
        )
        replay = client.post(
            f"/api/v1/tasks/{task['task_id']}/turns",
            json=body,
            headers=headers,
        )

    assert first.status_code == 202
    assert replay.status_code == 202
    assert len(replay.json()["turns"]) == 2
    assert first.json()["current_turn_id"] == replay.json()["current_turn_id"]


def test_turn_rejects_uploaded_file_from_other_task(tmp_path: Path) -> None:
    app = task_test_app(tmp_path)
    with TestClient(app) as client:
        upload = client.post(
            "/api/v1/uploads",
            files={"file": ("notes.txt", b"hello", "text/plain")},
        ).json()
        task_with_file = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [upload["upload_id"]], "instruction": "任务一"},
        ).json()
        other_task = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "任务二"},
        ).json()
        mark_task_terminal(app, other_task)
        response = client.post(
            f"/api/v1/tasks/{other_task['task_id']}/turns",
            json={
                "instruction": "基于其他任务文件继续",
                "base_refs": [
                    {
                        "kind": "uploaded_file",
                        "id": task_with_file["uploaded_files"][0]["file_id"],
                    }
                ],
            },
        )

    assert response.status_code == 400
    assert response.json()["code"] == "JOB_INPUT_UNAVAILABLE"


def _seed_awaiting_clarification(
    app,
    *,
    instruction: str = "改一下销售额",
) -> tuple[str, str, str]:
    now = datetime.now(UTC)
    task_id = str(uuid4())
    turn_id = str(uuid4())
    clarification_id = str(uuid4())
    with app.state.session_factory() as session:
        session.add(
            Task(
                id=task_id,
                title=instruction[:40],
                status="awaiting_clarification",
                current_turn_id=turn_id,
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
                id=turn_id,
                task_id=task_id,
                sequence=1,
                instruction=instruction,
                task_kinds=[],
                status="awaiting_clarification",
                constraints_json={
                    "output_hints": [],
                    "intent": {"clarification": {"required": True}},
                },
                created_at=now,
            ),
        )
        session.flush()
        session.add(
            Clarification(
                id=clarification_id,
                task_id=task_id,
                turn_id=turn_id,
                question="修改哪个工作表？",
                suggested_answers_json=[
                    {
                        "label": "第 1 个工作表",
                        "value": "第 1 个",
                        "rationale": "明细表通常在第 1 个",
                        "recommended": True,
                    },
                    {
                        "label": "第 2 个工作表",
                        "value": "第 2 个",
                        "rationale": "统计口径可能在第 2 个",
                        "recommended": False,
                    },
                ],
                status="pending",
                created_at=now,
            ),
        )
        session.commit()
    return task_id, turn_id, clarification_id


def test_detail_exposes_pending_clarification(tmp_path: Path) -> None:
    app = task_test_app(tmp_path)
    task_id, _, clarification_id = _seed_awaiting_clarification(app)

    with TestClient(app) as client:
        response = client.get(f"/api/v1/tasks/{task_id}")

    assert response.status_code == 200
    pending = response.json()["pending_clarification"]
    assert pending["clarification_id"] == clarification_id
    assert pending["question"] == "修改哪个工作表？"
    assert [option["label"] for option in pending["options"]] == [
        "第 1 个工作表",
        "第 2 个工作表",
    ]
    assert pending["options"][0]["recommended"] is True
    assert pending["status"] == "pending"


def test_answer_clarification_resumes_same_turn(tmp_path: Path) -> None:
    app = task_test_app(tmp_path)
    task_id, turn_id, clarification_id = _seed_awaiting_clarification(app)

    with TestClient(app) as client:
        response = client.post(
            f"/api/v1/tasks/{task_id}/clarifications/{clarification_id}/answer",
            json={"answer": "按第 1 个工作表修改"},
        )

    assert response.status_code == 202
    payload = response.json()
    assert payload["status"] == "queued"
    assert payload["current_turn_id"] == turn_id
    assert len(payload["turns"]) == 1
    assert payload["pending_clarification"] is None
    assert payload["messages"][-1]["role"] == "user"
    assert payload["messages"][-1]["content"] == "按第 1 个工作表修改"

    with app.state.session_factory() as session:
        clarification = session.get(Clarification, clarification_id)
        turn = session.get(TaskTurn, turn_id)
    assert clarification is not None
    assert clarification.status == "answered"
    assert clarification.answer == "按第 1 个工作表修改"
    assert turn is not None
    assert turn.status == "queued"
    constraints = turn.constraints_json
    assert "intent" not in constraints
    assert constraints["clarification_answers"][-1]["answer"] == "按第 1 个工作表修改"


def test_cancel_clarification_ends_turn_without_files(tmp_path: Path) -> None:
    app = task_test_app(tmp_path)
    task_id, turn_id, clarification_id = _seed_awaiting_clarification(app)

    with TestClient(app) as client:
        response = client.post(
            f"/api/v1/tasks/{task_id}/clarifications/{clarification_id}/cancel",
        )

    assert response.status_code == 202
    payload = response.json()
    assert payload["status"] == "failed"
    assert payload["artifacts"] == []
    assert payload["turns"][0]["turn_id"] == turn_id
    assert payload["turns"][0]["status"] == "cancelled"
    assert payload["messages"][-1]["role"] == "system_notice"

    with app.state.session_factory() as session:
        clarification = session.get(Clarification, clarification_id)
        turn = session.get(TaskTurn, turn_id)
    assert clarification is not None and clarification.status == "cancelled"
    assert turn is not None and turn.status == "cancelled"


def test_answered_clarification_cannot_be_answered_again(tmp_path: Path) -> None:
    app = task_test_app(tmp_path)
    task_id, _, clarification_id = _seed_awaiting_clarification(app)
    with TestClient(app) as client:
        client.post(
            f"/api/v1/tasks/{task_id}/clarifications/{clarification_id}/answer",
            json={"answer": "第 1 个"},
        )
        replay = client.post(
            f"/api/v1/tasks/{task_id}/clarifications/{clarification_id}/answer",
            json={"answer": "第 2 个"},
        )

    assert replay.status_code == 409
    assert replay.json()["code"] == "TASK_NOT_READY"

    # The rejected replay must not append a second answer message or overwrite
    # the stored answer, even though both requests targeted a pending row.
    with app.state.session_factory() as session:
        messages = session.scalars(
            select(Message).where(Message.task_id == task_id),
        ).all()
        clarification = session.get(Clarification, clarification_id)
    contents = [message.content for message in messages]
    assert contents.count("第 1 个") == 1
    assert "第 2 个" not in contents
    assert clarification is not None
    assert clarification.answer == "第 1 个"


def test_answer_unknown_clarification_returns_404(tmp_path: Path) -> None:
    app = task_test_app(tmp_path)
    task_id, _, _ = _seed_awaiting_clarification(app)
    missing = str(uuid4())

    with TestClient(app) as client:
        response = client.post(
            f"/api/v1/tasks/{task_id}/clarifications/{missing}/answer",
            json={"answer": "自由输入"},
        )

    assert response.status_code == 404
    assert response.json()["code"] == "TASK_NOT_FOUND"
