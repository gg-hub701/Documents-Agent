# pyright: basic

from __future__ import annotations

import hashlib
import io
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from app.api.main import create_app
from app.api.schemas.common import OfficeHealth
from app.infrastructure.db.models.artifact import Artifact
from app.settings import AppSettings
from fastapi.testclient import TestClient
from PIL import Image


def preview_test_app(tmp_path: Path):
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


def create_task(client: TestClient) -> dict:
    response = client.post(
        "/api/v1/tasks",
        json={"upload_ids": [], "instruction": "预览测试"},
    )
    assert response.status_code == 202
    return response.json()


def seed_artifact(
    app,
    task: dict,
    data_dir: Path,
    *,
    name: str,
    content: bytes,
    state: str = "published",
) -> Artifact:
    artifact_id = str(uuid4())
    relative_path = f"tasks/{task['task_id']}/artifacts/{artifact_id}-{name}"
    path = data_dir / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    artifact = Artifact(
        id=artifact_id,
        task_id=task["task_id"],
        turn_id=task["current_turn_id"],
        job_id=None,
        kind="result",
        format=Path(name).suffix.lstrip(".").lower(),
        relative_path=relative_path,
        sha256=hashlib.sha256(content).hexdigest(),
        size_bytes=len(content),
        state=state,
        metadata_json={"file_name": name},
        created_at=datetime.now(UTC),
        published_at=datetime.now(UTC) if state == "published" else None,
    )
    with app.state.session_factory() as session:
        session.add(artifact)
        session.commit()
        session.refresh(artifact)
        session.expunge(artifact)
    return artifact


def test_csv_preview_manifest_table_and_statistics(tmp_path: Path) -> None:
    app = preview_test_app(tmp_path)
    with TestClient(app) as client:
        task = create_task(client)
        rows = ["name,amount", *(f"R{index},{index}" for index in range(1, 102))]
        artifact = seed_artifact(
            app,
            task,
            tmp_path,
            name="sales.csv",
            content=("\n".join(rows) + "\n").encode(),
        )

        response = client.get(f"/api/v1/artifacts/{artifact.id}/preview")
        page_two = client.get(
            f"/api/v1/artifacts/{artifact.id}/preview/pages/2"
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["kind"] == "table"
    assert payload["artifact_id"] == artifact.id
    assert payload["content_sha256"] == artifact.sha256
    assert payload["table"]["page"] == 1
    assert payload["table"]["total_rows"] == 101
    assert payload["table"]["page_size"] == 100
    assert payload["table"]["statistics"]["row_count"] == 101
    assert payload["table"]["statistics"]["column_count"] == 2
    numeric = payload["table"]["statistics"]["columns"][1]
    assert numeric["numeric_count"] == 101
    assert numeric["sum"] == 5151
    assert numeric["average"] == 51

    assert page_two.status_code == 200
    page_payload = page_two.json()
    assert page_payload["page"] == 2
    assert page_payload["rows"] == [["R101", "101"]]
    assert page_payload["statistics"]["numeric_cell_count"] == 101


def test_image_preview_uses_content_hash_etag_and_thumbnail(tmp_path: Path) -> None:
    app = preview_test_app(tmp_path)
    source = io.BytesIO()
    Image.new("RGBA", (640, 320), (36, 87, 214, 128)).save(source, format="PNG")
    with TestClient(app) as client:
        task = create_task(client)
        artifact = seed_artifact(
            app,
            task,
            tmp_path,
            name="sample.png",
            content=source.getvalue(),
        )

        manifest = client.get(f"/api/v1/artifacts/{artifact.id}/preview")
        thumbnail = client.get(
            f"/api/v1/artifacts/{artifact.id}/preview/pages/1"
        )

    assert manifest.status_code == 200
    image = manifest.json()["image"]
    assert image["thumbnail_url"].endswith(f"/{artifact.id}/preview/pages/1")
    assert image["logical_width"] == 640
    assert image["logical_height"] == 320
    assert thumbnail.status_code == 200
    assert thumbnail.headers["content-type"].startswith("image/png")
    assert thumbnail.headers["etag"] == f'"{artifact.sha256}"'
    assert thumbnail.headers["cache-control"] == "private, max-age=0, must-revalidate"
    assert thumbnail.headers["x-content-type-options"] == "nosniff"
    assert thumbnail.content.startswith(b"\x89PNG")


def test_deleted_or_missing_preview_is_not_served_from_cache(tmp_path: Path) -> None:
    app = preview_test_app(tmp_path)
    with TestClient(app) as client:
        task = create_task(client)
        deleted = seed_artifact(
            app,
            task,
            tmp_path,
            name="deleted.txt",
            content=b"deleted",
            state="deleted",
        )
        deleted_response = client.get(
            f"/api/v1/artifacts/{deleted.id}/preview"
        )
        deleted_page_response = client.get(
            f"/api/v1/artifacts/{deleted.id}/preview/pages/1"
        )
        missing_response = client.get(
            "/api/v1/artifacts/9f2a3dc2-4b76-4f5f-b8ee-5b04e79573ee/preview"
        )

    assert deleted_response.status_code == 410
    assert deleted_response.json()["code"] == "ARTIFACT_NOT_AVAILABLE"
    assert deleted_page_response.status_code == 410
    assert deleted_page_response.json()["code"] == "ARTIFACT_NOT_AVAILABLE"
    assert missing_response.status_code == 404
    assert missing_response.json()["code"] == "ARTIFACT_NOT_AVAILABLE"


def test_preview_page_openapi_documents_json_and_image_responses(tmp_path: Path) -> None:
    app = preview_test_app(tmp_path)
    content = app.openapi()["paths"][
        "/api/v1/artifacts/{artifact_id}/preview/pages/{page}"
    ]["get"]["responses"]["200"]["content"]

    assert content["application/json"]["schema"] == {
        "$ref": "#/components/schemas/PreviewTablePage"
    }
    for media_type in ("image/png", "image/jpeg", "image/webp"):
        assert content[media_type]["schema"] == {
            "type": "string",
            "format": "binary",
        }


def test_uploaded_text_and_csv_originals_have_preview_manifests(
    tmp_path: Path,
) -> None:
    app = preview_test_app(tmp_path)
    with TestClient(app) as client:
        text_upload = client.post(
            "/api/v1/uploads",
            files={"file": ("notes.txt", b"First line\nSecond line\n", "text/plain")},
        ).json()
        csv_upload = client.post(
            "/api/v1/uploads",
            files={
                "file": (
                    "sales.csv",
                    b"name,amount\nEast,10\nWest,20\n",
                    "text/csv",
                )
            },
        ).json()
        task = client.post(
            "/api/v1/tasks",
            json={
                "upload_ids": [text_upload["upload_id"], csv_upload["upload_id"]],
                "instruction": "读取原稿并给出预览",
            },
        ).json()
        files = {
            item["original_name"]: item["upload_id"]
            for item in client.get(
                f"/api/v1/tasks/{task['task_id']}",
            ).json()["uploaded_files"]
        }

        text_manifest = client.get(
            f"/api/v1/tasks/{task['task_id']}/uploads/"
            f"{files['notes.txt']}/preview",
        )
        csv_manifest = client.get(
            f"/api/v1/tasks/{task['task_id']}/uploads/"
            f"{files['sales.csv']}/preview",
        )
        csv_page = client.get(
            f"/api/v1/tasks/{task['task_id']}/uploads/"
            f"{files['sales.csv']}/preview/pages/1",
        )

    assert text_manifest.status_code == 200
    text_payload = text_manifest.json()
    assert text_payload["kind"] == "text"
    assert text_payload["artifact_id"] == files["notes.txt"]
    assert "First line" in text_payload["text_blocks"][0]["text"]

    assert csv_manifest.status_code == 200
    csv_payload = csv_manifest.json()
    assert csv_payload["kind"] == "table"
    assert csv_payload["artifact_id"] == files["sales.csv"]
    assert csv_payload["table"]["rows"] == [["East", "10"], ["West", "20"]]

    assert csv_page.status_code == 200
    assert csv_page.json()["rows"] == [["East", "10"], ["West", "20"]]
