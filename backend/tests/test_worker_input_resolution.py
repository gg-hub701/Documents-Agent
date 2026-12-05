# pyright: basic
"""Frozen input resolution shared by composite Worker jobs."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
from app.api.schemas.uploads import SupportedFormat
from app.infrastructure.db.models.artifact import Artifact
from app.infrastructure.db.models.upload import UploadedFile
from app.worker.composite_executor import (
    InputResolutionError,
    resolve_job_inputs,
)
from app.worker.executor import JobExecutionRequest

from backend.tests.support.agent_fixtures import (
    TestDatabase,
    create_task_with_turn,
    prepare_database,
)

JOB_ID = "00000000-0000-0000-0000-000000000001"


def _request(
    task_id: str,
    turn_id: str,
    frozen_inputs: Sequence[tuple[str, str, str, str]],
) -> JobExecutionRequest:
    return JobExecutionRequest(
        task_id=task_id,
        turn_id=turn_id,
        job_id=JOB_ID,
        plan_job_id="read-1",
        job_type="read",
        goal="read",
        artifact_slot=None,
        target_format=None,
        execution_spec={"tool": "document.read", "arguments": {}},
        frozen_inputs=tuple(frozen_inputs),
    )


def _freeze_upload(
    database: TestDatabase,
    upload_id: str,
    body: bytes,
) -> Path:
    """Store real bytes on disk and make the DB row agree with them."""

    digest = hashlib.sha256(body).hexdigest()
    with database.sessions() as session:
        uploaded = session.get(UploadedFile, upload_id)
        assert uploaded is not None
        uploaded.sha256 = digest
        uploaded.size_bytes = len(body)
        relative_path = uploaded.stored_name
        session.commit()
    path = database.settings.data_dir / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return path


def _published_artifact(
    database: TestDatabase,
    *,
    task_id: str,
    turn_id: str,
    artifact_id: str,
    body: bytes,
    state: str = "published",
    file_name: str | None = "outline.docx",
    file_format: str = "docx",
) -> Path:
    relative_path = f"tasks/{task_id}/artifacts/{artifact_id}.{file_format}"
    with database.sessions() as session:
        session.add(
            Artifact(
                id=artifact_id,
                task_id=task_id,
                turn_id=turn_id,
                kind="result",
                format=file_format,
                relative_path=relative_path,
                sha256=hashlib.sha256(body).hexdigest(),
                size_bytes=len(body),
                state=state,
                metadata_json={} if file_name is None else {"file_name": file_name},
                created_at=datetime.now(UTC),
                published_at=datetime.now(UTC) if state == "published" else None,
            ),
        )
        session.commit()
    path = database.settings.data_dir / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return path


@pytest.mark.asyncio
async def test_resolver_returns_verified_upload(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[("report.docx", "docx", {})],
    )
    body = b"office bytes"
    digest = hashlib.sha256(body).hexdigest()
    with database.sessions() as session:
        uploaded = session.get(UploadedFile, str(file_ids["report.docx"]))
        assert uploaded is not None
        uploaded.sha256 = digest
        uploaded.size_bytes = len(body)
        stored_name = uploaded.stored_name
        session.commit()
    path = database.settings.data_dir / stored_name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    request = _request(
        task_id,
        turn_id,
        (("upload", str(file_ids["report.docx"]), "source_file", digest),),
    )

    with database.sessions() as session:
        resolved = resolve_job_inputs(
            session,
            database.settings.data_dir,
            request,
        )

    assert resolved[0].format.value == "docx"
    assert resolved[0].sha256 == digest
    assert resolved[0].path == path
    assert resolved[0].kind == "upload"
    assert resolved[0].role == "source_file"
    assert resolved[0].ordinal == 0
    assert resolved[0].original_name == "report.docx"


def test_resolver_rejects_hash_mismatch(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[("report.docx", "docx", {})],
    )
    _freeze_upload(database, str(file_ids["report.docx"]), b"office bytes")
    request = _request(
        task_id,
        turn_id,
        (("upload", str(file_ids["report.docx"]), "source_file", "0" * 64),),
    )

    with database.sessions() as session, pytest.raises(InputResolutionError) as exc_info:
        resolve_job_inputs(session, database.settings.data_dir, request)

    assert exc_info.value.code == "TOOL_INPUT_INVALID"


def test_resolver_rejects_invalid_role(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[("report.docx", "docx", {})],
    )
    body = b"office bytes"
    _freeze_upload(database, str(file_ids["report.docx"]), body)
    request = _request(
        task_id,
        turn_id,
        (
            (
                "upload",
                str(file_ids["report.docx"]),
                "",
                hashlib.sha256(body).hexdigest(),
            ),
        ),
    )

    with database.sessions() as session, pytest.raises(InputResolutionError) as exc_info:
        resolve_job_inputs(session, database.settings.data_dir, request)

    assert exc_info.value.code == "TOOL_INPUT_INVALID"


def test_resolver_rejects_size_mismatch(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[("report.docx", "docx", {})],
    )
    body = b"office bytes"
    _freeze_upload(database, str(file_ids["report.docx"]), body)
    with database.sessions() as session:
        uploaded = session.get(UploadedFile, str(file_ids["report.docx"]))
        assert uploaded is not None
        uploaded.size_bytes = len(body) + 1
        session.commit()
    request = _request(
        task_id,
        turn_id,
        (
            (
                "upload",
                str(file_ids["report.docx"]),
                "source_file",
                hashlib.sha256(body).hexdigest(),
            ),
        ),
    )

    with database.sessions() as session, pytest.raises(InputResolutionError) as exc_info:
        resolve_job_inputs(session, database.settings.data_dir, request)

    assert exc_info.value.code == "TOOL_INPUT_INVALID"


def test_resolver_maps_unreadable_file_to_input_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = prepare_database(tmp_path)
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[("report.docx", "docx", {})],
    )
    body = b"office bytes"
    _freeze_upload(database, str(file_ids["report.docx"]), body)
    request = _request(
        task_id,
        turn_id,
        (
            (
                "upload",
                str(file_ids["report.docx"]),
                "source_file",
                hashlib.sha256(body).hexdigest(),
            ),
        ),
    )

    def fail_hash(path: Path) -> str:
        del path
        raise OSError("locked")

    monkeypatch.setattr("app.worker.composite_executor._sha256", fail_hash)

    with database.sessions() as session, pytest.raises(InputResolutionError) as exc_info:
        resolve_job_inputs(session, database.settings.data_dir, request)

    assert exc_info.value.code == "TOOL_INPUT_INVALID"


def test_resolver_rejects_upload_owned_by_another_task(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    _, _, other_file_ids = create_task_with_turn(
        database.sessions,
        files=[("report.docx", "docx", {})],
    )
    task_id, turn_id, _ = create_task_with_turn(database.sessions)
    other_upload = str(other_file_ids["report.docx"])
    _freeze_upload(database, other_upload, b"office bytes")
    request = _request(
        task_id,
        turn_id,
        (("upload", other_upload, "source_file", hashlib.sha256(b"office bytes").hexdigest()),),
    )

    with database.sessions() as session, pytest.raises(InputResolutionError) as exc_info:
        resolve_job_inputs(session, database.settings.data_dir, request)

    assert exc_info.value.code == "TOOL_INPUT_INVALID"


def test_resolver_rejects_missing_upload_file(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[("report.docx", "docx", {})],
    )
    upload_id = str(file_ids["report.docx"])
    digest = hashlib.sha256(b"office bytes").hexdigest()
    request = _request(
        task_id,
        turn_id,
        (("upload", upload_id, "source_file", digest),),
    )

    with database.sessions() as session, pytest.raises(InputResolutionError) as exc_info:
        resolve_job_inputs(session, database.settings.data_dir, request)

    assert exc_info.value.code == "TOOL_INPUT_INVALID"
    assert exc_info.value.message == "输入文件不存在"


def test_resolver_rejects_path_outside_data_dir(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[("report.docx", "docx", {})],
    )
    upload_id = str(file_ids["report.docx"])
    digest = hashlib.sha256(b"office bytes").hexdigest()
    with database.sessions() as session:
        uploaded = session.get(UploadedFile, upload_id)
        assert uploaded is not None
        uploaded.sha256 = digest
        uploaded.stored_name = "../escaped.docx"
        session.commit()
    request = _request(
        task_id,
        turn_id,
        (("upload", upload_id, "source_file", digest),),
    )

    with database.sessions() as session, pytest.raises(InputResolutionError) as exc_info:
        resolve_job_inputs(session, database.settings.data_dir, request)

    assert exc_info.value.code == "TOOL_INPUT_INVALID"
    assert exc_info.value.message == "输入路径不可用"


def test_resolver_rejects_unknown_input_kind(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    task_id, turn_id, _ = create_task_with_turn(database.sessions)
    request = _request(
        task_id,
        turn_id,
        (("snapshot", "0" * 36, "source_file", "0" * 64),),
    )

    with database.sessions() as session, pytest.raises(InputResolutionError) as exc_info:
        resolve_job_inputs(session, database.settings.data_dir, request)

    assert exc_info.value.code == "TOOL_INPUT_INVALID"
    assert "snapshot" in exc_info.value.message


def test_resolver_returns_published_artifact(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    task_id, turn_id, _ = create_task_with_turn(database.sessions)
    artifact_id = "33333333-3333-4333-8333-333333333333"
    body = b"published office bytes"
    path = _published_artifact(
        database,
        task_id=task_id,
        turn_id=turn_id,
        artifact_id=artifact_id,
        body=body,
    )
    request = _request(
        task_id,
        turn_id,
        (("artifact", artifact_id, "base_document", hashlib.sha256(body).hexdigest()),),
    )

    with database.sessions() as session:
        resolved = resolve_job_inputs(session, database.settings.data_dir, request)

    assert resolved[0].kind == "artifact"
    assert resolved[0].id == artifact_id
    assert resolved[0].format is SupportedFormat.DOCX
    assert resolved[0].path == path
    assert resolved[0].sha256 == hashlib.sha256(body).hexdigest()
    assert resolved[0].original_name == "outline.docx"


def test_resolver_falls_back_to_generated_artifact_name(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    task_id, turn_id, _ = create_task_with_turn(database.sessions)
    artifact_id = "44444444-4444-4444-8444-444444444444"
    body = b"published office bytes"
    _published_artifact(
        database,
        task_id=task_id,
        turn_id=turn_id,
        artifact_id=artifact_id,
        body=body,
        file_name=None,
    )
    request = _request(
        task_id,
        turn_id,
        (("artifact", artifact_id, "base_document", hashlib.sha256(body).hexdigest()),),
    )

    with database.sessions() as session:
        resolved = resolve_job_inputs(session, database.settings.data_dir, request)

    assert resolved[0].original_name == f"{artifact_id}.docx"


def test_resolver_rejects_unpublished_artifact(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    task_id, turn_id, _ = create_task_with_turn(database.sessions)
    artifact_id = "55555555-5555-4555-8555-555555555555"
    body = b"staged office bytes"
    _published_artifact(
        database,
        task_id=task_id,
        turn_id=turn_id,
        artifact_id=artifact_id,
        body=body,
        state="staged",
    )
    request = _request(
        task_id,
        turn_id,
        (("artifact", artifact_id, "base_document", hashlib.sha256(body).hexdigest()),),
    )

    with database.sessions() as session, pytest.raises(InputResolutionError) as exc_info:
        resolve_job_inputs(session, database.settings.data_dir, request)

    assert exc_info.value.code == "TOOL_INPUT_INVALID"
    assert exc_info.value.message == "输入产物不存在或未发布"


def test_resolver_rejects_artifact_owned_by_another_task(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    other_task_id, other_turn_id, _ = create_task_with_turn(database.sessions)
    task_id, turn_id, _ = create_task_with_turn(database.sessions)
    artifact_id = "66666666-6666-4666-8666-666666666666"
    body = b"published office bytes"
    _published_artifact(
        database,
        task_id=other_task_id,
        turn_id=other_turn_id,
        artifact_id=artifact_id,
        body=body,
    )
    request = _request(
        task_id,
        turn_id,
        (("artifact", artifact_id, "base_document", hashlib.sha256(body).hexdigest()),),
    )

    with database.sessions() as session, pytest.raises(InputResolutionError) as exc_info:
        resolve_job_inputs(session, database.settings.data_dir, request)

    assert exc_info.value.code == "TOOL_INPUT_INVALID"


def test_resolver_keeps_multiple_inputs_in_frozen_order(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[
            ("first.docx", "docx", {}),
            ("second.xlsx", "xlsx", {}),
        ],
    )
    first_id = str(file_ids["first.docx"])
    second_id = str(file_ids["second.xlsx"])
    first_body = b"first office bytes"
    second_body = b"second office bytes"
    first_path = _freeze_upload(database, first_id, first_body)
    second_path = _freeze_upload(database, second_id, second_body)
    request = _request(
        task_id,
        turn_id,
        (
            ("upload", first_id, "source_file", hashlib.sha256(first_body).hexdigest()),
            ("upload", second_id, "data_source", hashlib.sha256(second_body).hexdigest()),
        ),
    )

    with database.sessions() as session:
        resolved = resolve_job_inputs(session, database.settings.data_dir, request)

    assert [entry.id for entry in resolved] == [first_id, second_id]
    assert [entry.ordinal for entry in resolved] == [0, 1]
    assert [entry.role for entry in resolved] == ["source_file", "data_source"]
    assert [entry.path for entry in resolved] == [first_path, second_path]


@pytest.mark.parametrize("frozen_hash", ["", "0" * 63, "z" * 64, "A" * 64])
def test_resolver_rejects_unusable_frozen_hash(
    tmp_path: Path,
    frozen_hash: str,
) -> None:
    """A frozen entry without a verifiable digest must fail, not pass unchecked."""

    database = prepare_database(tmp_path)
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[("report.docx", "docx", {})],
    )
    upload_id = str(file_ids["report.docx"])
    _freeze_upload(database, upload_id, b"office bytes")
    request = _request(
        task_id,
        turn_id,
        (("upload", upload_id, "source_file", frozen_hash),),
    )

    with database.sessions() as session, pytest.raises(InputResolutionError) as exc_info:
        resolve_job_inputs(session, database.settings.data_dir, request)

    assert exc_info.value.code == "TOOL_INPUT_INVALID"
    assert exc_info.value.message == "输入冻结哈希无效"


def test_resolver_rejects_unsupported_upload_format(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    task_id, turn_id, file_ids = create_task_with_turn(
        database.sessions,
        files=[("payload.zip", "zip", {})],
    )
    upload_id = str(file_ids["payload.zip"])
    body = b"archive bytes"
    _freeze_upload(database, upload_id, body)
    request = _request(
        task_id,
        turn_id,
        (("upload", upload_id, "source_file", hashlib.sha256(body).hexdigest()),),
    )

    with database.sessions() as session, pytest.raises(InputResolutionError) as exc_info:
        resolve_job_inputs(session, database.settings.data_dir, request)

    assert exc_info.value.code == "TOOL_INPUT_INVALID"
    assert exc_info.value.message == "输入文件格式不受支持"


def test_resolver_rejects_unsupported_artifact_format(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    task_id, turn_id, _ = create_task_with_turn(database.sessions)
    artifact_id = "77777777-7777-4777-8777-777777777777"
    body = b"published archive bytes"
    _published_artifact(
        database,
        task_id=task_id,
        turn_id=turn_id,
        artifact_id=artifact_id,
        body=body,
        file_name=None,
        file_format="zip",
    )
    request = _request(
        task_id,
        turn_id,
        (("artifact", artifact_id, "base_document", hashlib.sha256(body).hexdigest()),),
    )

    with database.sessions() as session, pytest.raises(InputResolutionError) as exc_info:
        resolve_job_inputs(session, database.settings.data_dir, request)

    assert exc_info.value.code == "TOOL_INPUT_INVALID"
    assert exc_info.value.message == "输入文件格式不受支持"


def test_resolver_returns_empty_tuple_without_frozen_inputs(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)
    task_id, turn_id, _ = create_task_with_turn(database.sessions)
    request = _request(task_id, turn_id, ())

    with database.sessions() as session:
        resolved = resolve_job_inputs(session, database.settings.data_dir, request)

    assert resolved == ()
