# pyright: basic

import logging
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from app.api.main import create_app
from app.api.schemas.common import OfficeHealth
from app.api.security import SESSION_COOKIE, LocalSecurityPolicy
from app.infrastructure.observability import JsonFormatter
from app.settings import AppSettings
from fastapi.testclient import TestClient
from starlette.requests import Request

LOCAL_ORIGIN = "http://127.0.0.1:8000"
DEV_ORIGIN = "http://127.0.0.1:5173"


def secure_app(tmp_path: Path):
    settings = AppSettings.from_env(
        env={
            "DOC_AGENT_DATA_DIR": str(tmp_path),
            "DOC_AGENT_ALLOWED_ORIGINS": DEV_ORIGIN,
        },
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


def test_secure_get_bootstraps_strict_http_only_cookie(tmp_path: Path) -> None:
    with TestClient(secure_app(tmp_path), base_url=LOCAL_ORIGIN) as client:
        response = client.get("/health")

    assert response.status_code == 200
    cookie = response.headers["set-cookie"]
    assert "doc_agent_session=" in cookie
    assert "HttpOnly" in cookie
    assert "samesite=strict" in cookie.lower()
    assert "Secure" not in cookie


def test_security_rejects_non_local_host(tmp_path: Path) -> None:
    with TestClient(secure_app(tmp_path), base_url=LOCAL_ORIGIN) as client:
        response = client.get("/health", headers={"Host": "evil.example"})

    assert response.status_code == 403
    assert response.json()["code"] == "LOCAL_ACCESS_FORBIDDEN"
    assert response.headers["X-Request-ID"]
    assert response.headers["Content-Security-Policy"]


def test_security_rejects_wrong_port_and_malformed_host(tmp_path: Path) -> None:
    with TestClient(secure_app(tmp_path), base_url=LOCAL_ORIGIN) as client:
        wrong_port = client.get(
            "/health",
            headers={"Host": "127.0.0.1:8001"},
        )
        malformed = client.get("/health", headers={"Host": "["})

    assert wrong_port.status_code == 403
    assert malformed.status_code == 403
    assert malformed.json()["code"] == "LOCAL_ACCESS_FORBIDDEN"


def test_denied_health_and_api_responses_are_no_store(tmp_path: Path) -> None:
    with TestClient(secure_app(tmp_path), base_url=LOCAL_ORIGIN) as client:
        health = client.get("/health", headers={"Host": "evil.example"})
        static_path = client.get(
            "/missing.txt",
            headers={"Host": "evil.example"},
        )
        api = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "拒绝缓存测试"},
            headers={
                "Origin": LOCAL_ORIGIN,
                "X-Doc-Agent-Request": "1",
            },
        )

    assert health.status_code == 403
    assert static_path.status_code == 403
    assert api.status_code == 403
    assert health.headers["Cache-Control"] == "no-store"
    assert static_path.headers["Cache-Control"] == "no-store"
    assert api.headers["Cache-Control"] == "no-store"


def test_unhandled_error_is_finalized_with_security_headers_and_request_id(
    tmp_path: Path,
) -> None:
    app = secure_app(tmp_path)

    @app.get("/__test_unhandled_error")
    def raise_unhandled_error() -> None:
        raise RuntimeError("synthetic failure")

    with TestClient(
        app,
        base_url=LOCAL_ORIGIN,
        raise_server_exceptions=False,
    ) as client:
        response = client.get("/__test_unhandled_error")

    assert response.status_code == 500
    assert response.json()["code"] == "INTERNAL_ERROR"
    assert response.json()["request_id"] == response.headers["X-Request-ID"]
    assert response.headers["Content-Security-Policy"]
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Cache-Control"] == "no-store"


def test_unhandled_error_logs_one_redacted_traceback(
    tmp_path: Path,
) -> None:
    app = secure_app(tmp_path)

    @app.get("/__test_traceback_logging")
    def raise_traceback_error() -> None:
        raise RuntimeError("Bearer top-secret-token")

    records: list[logging.LogRecord] = []

    class CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    request_logger = logging.getLogger("doc_agent.request")
    handler = CaptureHandler()
    request_logger.addHandler(handler)
    previous_level = request_logger.level
    previous_disabled = request_logger.disabled
    previous_disable = logging.root.manager.disable
    request_logger.setLevel(logging.ERROR)
    request_logger.disabled = False
    logging.disable(logging.NOTSET)
    try:
        with TestClient(
            app,
            base_url=LOCAL_ORIGIN,
            raise_server_exceptions=False,
        ) as client:
            response = client.get("/__test_traceback_logging")
    finally:
        request_logger.setLevel(previous_level)
        request_logger.disabled = previous_disabled
        logging.disable(previous_disable)
        request_logger.removeHandler(handler)

    assert response.status_code == 500
    failure_records = [
        record
        for record in records
        if getattr(record, "event", None) == "http.request.failed"
    ]
    assert len(failure_records) == 1
    payload = JsonFormatter().format(failure_records[0])
    assert '"traceback":' in payload
    traceback = payload.split('"traceback":', 1)[1]
    assert "Traceback (most recent call last)" in traceback
    assert "RuntimeError" in traceback
    assert "top-secret-token" not in traceback
    assert "<redacted>" in traceback


def test_non_ascii_cookie_value_fails_closed() -> None:
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/",
            "headers": [(b"cookie", b"doc_agent_session=\xff")],
        }
    )
    policy = LocalSecurityPolicy(
        api_port=8000,
        allowed_origins=frozenset(),
        session_token="ascii-session-token",
    )

    assert policy.cookie_is_valid(request) is False


def test_mutating_request_rejects_mismatched_cookie(tmp_path: Path) -> None:
    with TestClient(secure_app(tmp_path), base_url=LOCAL_ORIGIN) as client:
        client.cookies.set(SESSION_COOKIE, "wrong-session-token")
        response = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "错误 Cookie 测试"},
            headers={
                "Origin": LOCAL_ORIGIN,
                "X-Doc-Agent-Request": "1",
            },
        )

    assert response.status_code == 403
    assert response.json()["code"] == "LOCAL_ACCESS_FORBIDDEN"


def test_all_state_changing_methods_require_credentials(tmp_path: Path) -> None:
    with TestClient(secure_app(tmp_path), base_url=LOCAL_ORIGIN) as client:
        responses = [
            client.request(
                method,
                "/api/v1/tasks",
                json={"upload_ids": [], "instruction": "受保护方法测试"},
                headers={
                    "Origin": LOCAL_ORIGIN,
                    "X-Doc-Agent-Request": "1",
                },
            )
            for method in ("POST", "PUT", "PATCH", "DELETE")
        ]

    assert [response.status_code for response in responses] == [403, 403, 403, 403]


def test_loopback_host_variants_are_allowed(tmp_path: Path) -> None:
    with TestClient(secure_app(tmp_path), base_url=LOCAL_ORIGIN) as client:
        responses = [
            client.get("/health", headers={"Host": host})
            for host in ("localhost:8000", "[::1]:8000")
        ]

    assert [response.status_code for response in responses] == [200, 200]


def test_bare_loopback_host_canonicalizes_to_default_port_80() -> None:
    policy = LocalSecurityPolicy(
        api_port=80,
        allowed_origins=frozenset(),
        session_token="session-token",
    )

    assert policy.host_is_allowed("127.0.0.1") is True
    assert policy.host_is_allowed("localhost") is True
    assert policy.host_is_allowed("[::1]") is True


def test_bare_loopback_host_is_rejected_for_non_default_port() -> None:
    policy = LocalSecurityPolicy(
        api_port=8000,
        allowed_origins=frozenset(),
        session_token="session-token",
    )

    assert policy.host_is_allowed("localhost") is False


@pytest.mark.parametrize("host", ["localhost:", "127.0.0.1:", "[::1]:"])
def test_loopback_host_with_explicit_empty_port_is_rejected(
    host: str,
) -> None:
    policy = LocalSecurityPolicy(
        api_port=80,
        allowed_origins=frozenset(),
        session_token="session-token",
    )

    assert policy.host_is_allowed(host) is False


def test_mutating_request_requires_origin_cookie_and_header(tmp_path: Path) -> None:
    with TestClient(secure_app(tmp_path), base_url=LOCAL_ORIGIN) as client:
        assert client.get("/health").status_code == 200
        client.cookies.clear()
        missing_cookie = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "安全测试"},
            headers={
                "Origin": LOCAL_ORIGIN,
                "X-Doc-Agent-Request": "1",
            },
        )
        assert client.get("/health").status_code == 200
        missing_header = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "安全测试"},
            headers={"Origin": LOCAL_ORIGIN},
        )
        missing_origin = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "安全测试"},
            headers={
                "Origin": "",
                "X-Doc-Agent-Request": "1",
            },
        )
        bad_origin = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "安全测试"},
            headers={
                "Origin": "https://evil.example",
                "X-Doc-Agent-Request": "1",
            },
        )

    assert missing_cookie.status_code == 403
    assert missing_header.status_code == 403
    assert missing_origin.status_code == 403
    assert bad_origin.status_code == 403


def test_mutating_request_accepts_exact_allowed_origin(tmp_path: Path) -> None:
    with TestClient(secure_app(tmp_path), base_url=LOCAL_ORIGIN) as client:
        assert client.get("/health").status_code == 200
        response = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "创建安全任务"},
            headers={
                "Origin": DEV_ORIGIN,
                "X-Doc-Agent-Request": "1",
            },
        )

    assert response.status_code == 202


def test_mutating_request_accepts_one_trailing_origin_slash(
    tmp_path: Path,
) -> None:
    with TestClient(secure_app(tmp_path), base_url=LOCAL_ORIGIN) as client:
        assert client.get("/health").status_code == 200
        response = client.post(
            "/api/v1/tasks",
            json={"upload_ids": [], "instruction": "单斜杠测试"},
            headers={
                "Origin": f"{DEV_ORIGIN}/",
                "X-Doc-Agent-Request": "1",
            },
        )

    assert response.status_code == 202


def test_near_match_origins_are_rejected(tmp_path: Path) -> None:
    with TestClient(secure_app(tmp_path), base_url=LOCAL_ORIGIN) as client:
        assert client.get("/health").status_code == 200
        responses = [
            client.post(
                "/api/v1/tasks",
                json={"upload_ids": [], "instruction": "近似 Origin 测试"},
                headers={
                    "Origin": origin,
                    "X-Doc-Agent-Request": "1",
                },
            )
            for origin in (
                f"{DEV_ORIGIN}///",
                f"{DEV_ORIGIN}/tasks",
                "https://127.0.0.1:5173",
                "http://127.0.0.1:5174",
            )
        ]

    assert [response.status_code for response in responses] == [403, 403, 403, 403]


def test_security_headers_and_no_wildcard_cors(tmp_path: Path) -> None:
    with TestClient(secure_app(tmp_path), base_url=LOCAL_ORIGIN) as client:
        response = client.get("/health")

    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in response.headers[
        "Content-Security-Policy"
    ]
    assert "access-control-allow-origin" not in response.headers
    assert response.headers["Cache-Control"] == "no-store"


def test_interactive_docs_are_disabled_but_openapi_json_remains(
    tmp_path: Path,
) -> None:
    with TestClient(secure_app(tmp_path), base_url=LOCAL_ORIGIN) as client:
        swagger = client.get("/docs")
        redoc = client.get("/redoc")
        openapi = client.get("/api/v1/openapi.json")

    assert swagger.status_code == 404
    assert redoc.status_code == 404
    assert openapi.status_code == 200
    assert openapi.json()["info"]["title"] == "文档处理办公 Agent API"
