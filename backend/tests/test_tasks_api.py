# pyright: basic

from datetime import UTC, datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from app.api.main import create_app
from app.api.schemas.common import OfficeHealth
from app.infrastructure.db.models.job import Job, JobDependency, JobInput
from app.infrastructure.db.models.task import Message, Task, TaskTurn
from app.settings import AppSettings
from fastapi.testclient import TestClient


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
    assert get_response.json()["turns"][0]["instruction"] == payload["turns"][0]["instruction"]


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


def test_task_detail_lists_the_planned_jobs(tmp_path: Path) -> None:
    app = task_test_app(tmp_path)
    with TestClient(app) as client:
        task = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "把总结导出成 PDF"},
        ).json()
        now = datetime.now(UTC)
        with app.state.session_factory() as session:
            session.add(
                Job(
                    id="a1b2c3d4-0000-4000-8000-000000000001",
                    task_id=task["task_id"],
                    turn_id=task["current_turn_id"],
                    plan_index=0,
                    job_type="read",
                    goal="读取原始数据",
                    status="succeeded",
                    dependency_state="ready",
                    created_at=now,
                ),
            )
            session.add(
                Job(
                    id="a1b2c3d4-0000-4000-8000-000000000002",
                    task_id=task["task_id"],
                    turn_id=task["current_turn_id"],
                    plan_index=1,
                    job_type="convert",
                    goal="把总结导出成 PDF",
                    status="succeeded",
                    dependency_state="ready",
                    target_format="pdf",
                    warning_codes_json=["PAGE_FOOTNOTE_MISSING"],
                    created_at=now,
                ),
            )
            session.add(
                JobInput(
                    job_id="a1b2c3d4-0000-4000-8000-000000000002",
                    input_kind="upload",
                    input_id="0b6f9a3e-4a8c-4f43-9a2e-1d8b4a0f1c11",
                    role="conversion_input",
                    frozen_sha256="0" * 64,
                    ordinal=0,
                ),
            )
            session.add(
                JobDependency(
                    job_id="a1b2c3d4-0000-4000-8000-000000000002",
                    depends_on_job_id="a1b2c3d4-0000-4000-8000-000000000001",
                ),
            )
            session.commit()

        response = client.get(f"/api/v1/tasks/{task['task_id']}")

    assert response.status_code == 200
    jobs = response.json()["jobs"]
    assert [job["job_id"] for job in jobs] == [
        "a1b2c3d4-0000-4000-8000-000000000001",
        "a1b2c3d4-0000-4000-8000-000000000002",
    ]
    convert = jobs[1]
    assert convert["job_type"] == "convert"
    assert convert["status"] == "succeeded"
    assert convert["target_format"] == "pdf"
    assert convert["depends_on"] == ["a1b2c3d4-0000-4000-8000-000000000001"]
    assert convert["warnings"] == ["PAGE_FOOTNOTE_MISSING"]
    assert convert["input_refs"] == [
        {
            "kind": "upload",
            "id": "0b6f9a3e-4a8c-4f43-9a2e-1d8b4a0f1c11",
            "role": "conversion_input",
            "ordinal": 0,
        },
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
        upload_response = client.get(f"/api/v1/uploads/{upload['upload_id']}")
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
        second_page = client.get(f"/api/v1/tasks?limit=2&cursor={first_page.json()['next_cursor']}")

    assert first_page.status_code == 200
    assert len(first_page.json()["items"]) == 2
    assert first_page.json()["has_more"] is True
    assert second_page.status_code == 200
    assert len(second_page.json()["items"]) == 1
    assert second_page.json()["has_more"] is False
    returned_ids = {
        item["task_id"] for item in first_page.json()["items"] + second_page.json()["items"]
    }
    assert returned_ids == set(task_ids)


def test_invalid_task_cursor_is_rejected(tmp_path: Path) -> None:
    with TestClient(task_test_app(tmp_path)) as client:
        response = client.get("/api/v1/tasks?cursor=not-a-cursor")

    assert response.status_code == 400
    assert response.json()["code"] == "CURSOR_INVALID"


def test_missing_task_returns_stable_error(tmp_path: Path) -> None:
    with TestClient(task_test_app(tmp_path)) as client:
        response = client.get("/api/v1/tasks/9f2a3dc2-4b76-4f5f-b8ee-5b04e79573ee")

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
