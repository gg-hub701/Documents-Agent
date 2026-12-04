# pyright: basic

import hashlib
import io
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from app.api.main import create_app
from app.api.schemas.common import OfficeHealth
from app.infrastructure.db.models.artifact import Artifact, ResultGroup
from app.infrastructure.db.models.job import Job
from app.infrastructure.db.models.task import TaskTurn
from app.settings import AppSettings
from fastapi.testclient import TestClient


def delivery_test_app(tmp_path: Path):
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


def create_task(client: TestClient, instruction: str = "交付测试") -> dict:
    return client.post(
        "/api/v1/tasks",
        json={"upload_ids": [], "instruction": instruction},
    ).json()


def seed_published_artifact(
    app,
    task: dict,
    data_dir: Path,
    *,
    name: str,
    content: bytes,
    kind: str = "result",
    result_group_id: str | None = None,
    page_number: int | None = None,
) -> tuple[Artifact, str]:
    artifact_id = str(uuid4())
    relative_path = (
        f"tasks/{task['task_id']}/artifacts/{artifact_id}-{name}"
    )
    file_path = data_dir / relative_path
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(content)
    artifact = Artifact(
        id=artifact_id,
        task_id=task["task_id"],
        turn_id=task["current_turn_id"],
        job_id=None,
        kind=kind,
        format=Path(name).suffix.lstrip(".").lower() or "txt",
        relative_path=relative_path,
        sha256=hashlib.sha256(content).hexdigest(),
        size_bytes=len(content),
        state="published",
        metadata_json={
            "file_name": name,
            "page_number": page_number,
        },
        created_at=datetime.now(UTC),
        published_at=datetime.now(UTC),
    )
    with app.state.session_factory() as session:
        artifact.job_id = None
        if result_group_id is not None:
            artifact.result_group_id = result_group_id
        session.add(artifact)
        session.commit()
    return artifact, relative_path


def seed_result_delivery(
    app,
    task: dict,
    data_dir: Path,
) -> tuple[str, list[Artifact]]:
    group_id = str(uuid4())
    job_id = str(uuid4())
    with app.state.session_factory() as session:
        turn = session.get(TaskTurn, task["current_turn_id"])
        assert turn is not None
        job = Job(
            id=job_id,
            task_id=task["task_id"],
            turn_id=turn.id,
            plan_index=1,
            job_type="convert",
            goal="生成页面图片",
            status="succeeded",
            dependency_state="ready",
            execution_spec_json={},
            created_at=datetime.now(UTC),
        )
        session.add(job)
        session.flush()
        group = ResultGroup(
            id=group_id,
            task_id=task["task_id"],
            turn_id=turn.id,
            job_id=job_id,
            target_format="png",
            label="页面图片",
            manifest_json={"files": []},
            state="published",
            created_at=datetime.now(UTC),
            published_at=datetime.now(UTC),
        )
        session.add(group)
        session.commit()

    artifacts: list[Artifact] = []
    for page, content in ((1, b"page-one"), (2, b"page-two")):
        artifact, _ = seed_published_artifact(
            app,
            task,
            data_dir,
            name=f"page-{page}.png",
            content=content,
            kind="page_image",
            result_group_id=group_id,
            page_number=page,
        )
        with app.state.session_factory() as session:
            stored = session.get(Artifact, artifact.id)
            assert stored is not None
            stored.job_id = job_id
            session.commit()
            artifacts.append(stored)

    with app.state.session_factory() as session:
        group = session.get(ResultGroup, group_id)
        assert group is not None
        group.manifest_json = {
            "files": [
                {
                    "artifact_id": artifact.id,
                    "page_number": index,
                    "name": f"page-{index}.png",
                }
                for index, artifact in enumerate(artifacts, start=1)
            ]
        }
        session.commit()
    return group_id, artifacts


def test_artifact_download_sets_headers_and_verifies_content(tmp_path: Path) -> None:
    app = delivery_test_app(tmp_path)
    content = b"deliverable"
    with TestClient(app) as client:
        task = create_task(client)
        artifact, _ = seed_published_artifact(
            app,
            task,
            tmp_path,
            name="result.txt",
            content=content,
        )
        response = client.get(f"/api/v1/artifacts/{artifact.id}/download")

    assert response.status_code == 200
    assert response.content == content
    assert response.headers["content-type"].startswith("text/plain")
    assert response.headers["content-length"] == str(len(content))
    assert response.headers["etag"] == f'"{artifact.sha256}"'
    assert "result.txt" in response.headers["content-disposition"]


def test_artifact_download_rejects_missing_file(tmp_path: Path) -> None:
    app = delivery_test_app(tmp_path)
    with TestClient(app) as client:
        task = create_task(client)
        artifact, relative_path = seed_published_artifact(
            app,
            task,
            tmp_path,
            name="result.txt",
            content=b"content",
        )
        (tmp_path / relative_path).unlink()
        response = client.get(f"/api/v1/artifacts/{artifact.id}/download")

    assert response.status_code == 404
    assert response.json()["code"] == "ARTIFACT_NOT_AVAILABLE"


def test_result_group_download_contains_ordered_manifest(tmp_path: Path) -> None:
    app = delivery_test_app(tmp_path)
    with TestClient(app) as client:
        task = create_task(client)
        group_id, _artifacts = seed_result_delivery(app, task, tmp_path)
        response = client.get(f"/api/v1/result-groups/{group_id}/download")

    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["result_group_id"] == group_id
        assert manifest["files"][0]["page_number"] == 1
        assert manifest["files"][1]["page_number"] == 2
        assert archive.read("page-1.png") == b"page-one"
        assert archive.read("page-2.png") == b"page-two"


def test_task_archive_excludes_preview_artifacts(tmp_path: Path) -> None:
    app = delivery_test_app(tmp_path)
    with TestClient(app) as client:
        task = create_task(client)
        seed_published_artifact(
            app,
            task,
            tmp_path,
            name="report.txt",
            content=b"report",
        )
        seed_published_artifact(
            app,
            task,
            tmp_path,
            name="preview.png",
            content=b"preview",
            kind="preview",
        )
        response = client.get(f"/api/v1/tasks/{task['task_id']}/archive")

    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert [item["name"] for item in manifest["artifacts"]] == ["report.txt"]
        assert "report.txt" in archive.namelist()
        assert "preview.png" not in archive.namelist()


def test_delete_task_removes_database_and_task_directory(tmp_path: Path) -> None:
    app = delivery_test_app(tmp_path)
    with TestClient(app) as client:
        task = create_task(client)
        task_dir = tmp_path / "tasks" / task["task_id"]
        (task_dir / "input").mkdir(parents=True, exist_ok=True)
        response = client.delete(f"/api/v1/tasks/{task['task_id']}")
        missing = client.get(f"/api/v1/tasks/{task['task_id']}")

    assert response.status_code == 202
    assert response.json()["status"] == "completed"
    assert response.json()["deleted_task_count"] == 1
    assert missing.status_code == 404
    assert not task_dir.exists()


def test_delete_all_tasks_returns_count_and_removes_directories(tmp_path: Path) -> None:
    app = delivery_test_app(tmp_path)
    with TestClient(app) as client:
        first = create_task(client, "任务一")
        second = create_task(client, "任务二")
        response = client.delete("/api/v1/tasks")
        remaining = client.get("/api/v1/tasks")

    assert response.status_code == 202
    assert response.json()["deleted_task_count"] == 2
    assert remaining.json()["items"] == []
    assert not (tmp_path / "tasks" / first["task_id"]).exists()
    assert not (tmp_path / "tasks" / second["task_id"]).exists()


def test_task_detail_includes_published_artifacts_and_result_groups(
    tmp_path: Path,
) -> None:
    app = delivery_test_app(tmp_path)
    with TestClient(app) as client:
        task = create_task(client)
        group_id, group_artifacts = seed_result_delivery(app, task, tmp_path)
        standalone, _ = seed_published_artifact(
            app,
            task,
            tmp_path,
            name="report.txt",
            content=b"report",
        )
        detail = client.get(f"/api/v1/tasks/{task['task_id']}").json()

    assert len(detail["artifacts"]) == 3
    assert {item["artifact_id"] for item in detail["artifacts"]} == {
        artifact.id for artifact in group_artifacts
    } | {standalone.id}
    assert len(detail["result_groups"]) == 1
    assert detail["result_groups"][0]["result_group_id"] == group_id
    assert detail["result_groups"][0]["artifact_ids"] == [
        artifact.id for artifact in group_artifacts
    ]


def test_artifact_hash_mismatch_is_rejected(tmp_path: Path) -> None:
    app = delivery_test_app(tmp_path)
    with TestClient(app) as client:
        task = create_task(client)
        artifact, relative_path = seed_published_artifact(
            app,
            task,
            tmp_path,
            name="result.txt",
            content=b"original",
        )
        (tmp_path / relative_path).write_bytes(b"tampered")
        response = client.get(f"/api/v1/artifacts/{artifact.id}/download")

    assert response.status_code == 404
    assert response.json()["code"] == "ARTIFACT_NOT_AVAILABLE"


def test_missing_result_group_is_rejected(tmp_path: Path) -> None:
    app = delivery_test_app(tmp_path)
    with TestClient(app) as client:
        response = client.get(
            "/api/v1/result-groups/9f2a3dc2-4b76-4f5f-b8ee-5b04e79573ee/download"
        )

    assert response.status_code == 404
    assert response.json()["code"] == "RESULT_GROUP_UNAVAILABLE"


def test_delete_missing_task_returns_task_not_found(tmp_path: Path) -> None:
    app = delivery_test_app(tmp_path)
    with TestClient(app) as client:
        response = client.delete(
            "/api/v1/tasks/9f2a3dc2-4b76-4f5f-b8ee-5b04e79573ee"
        )

    assert response.status_code == 404
    assert response.json()["code"] == "TASK_NOT_FOUND"


def test_archive_manifest_matches_renamed_duplicate_entries(tmp_path: Path) -> None:
    app = delivery_test_app(tmp_path)
    with TestClient(app) as client:
        task = create_task(client)
        seed_published_artifact(
            app,
            task,
            tmp_path,
            name="report.txt",
            content=b"first",
        )
        seed_published_artifact(
            app,
            task,
            tmp_path,
            name="report.txt",
            content=b"second",
        )
        response = client.get(f"/api/v1/tasks/{task['task_id']}/archive")

    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        archive_names = [item["archive_name"] for item in manifest["artifacts"]]
        assert archive_names == ["report.txt", "report-2.txt"]
        assert set(archive_names).issubset(archive.namelist())


def test_missing_task_archive_returns_task_not_found(tmp_path: Path) -> None:
    app = delivery_test_app(tmp_path)
    with TestClient(app) as client:
        response = client.get(
            "/api/v1/tasks/9f2a3dc2-4b76-4f5f-b8ee-5b04e79573ee/archive"
        )

    assert response.status_code == 404
    assert response.json()["code"] == "TASK_NOT_FOUND"
