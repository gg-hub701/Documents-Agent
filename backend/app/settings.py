from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from app.infrastructure.paths import PathForbiddenError, ensure_within


class ConfigurationError(ValueError):
    pass


_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}


def _positive_int(
    env: Mapping[str, str],
    name: str,
    default: int,
) -> int:
    raw = env.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} 必须是正整数") from exc
    if value <= 0:
        raise ConfigurationError(f"{name} 必须是正整数")
    return value


def _port(source: Mapping[str, str], name: str, default: int) -> int:
    value = _positive_int(source, name, default)
    if value > 65535:
        raise ConfigurationError(f"{name} 必须小于等于 65535")
    return value


def _loopback_host(raw: str) -> str:
    host = raw.strip().lower()
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ConfigurationError("DOC_AGENT_API_HOST 只允许回环地址")
    return host


def _allowed_origins(raw: str) -> tuple[str, ...]:
    if not raw.strip():
        return ()
    origins: list[str] = []
    for item in raw.split(","):
        candidate = item.strip()
        try:
            parsed = urlsplit(candidate)
            port = parsed.port
        except ValueError as exc:
            raise ConfigurationError(
                "DOC_AGENT_ALLOWED_ORIGINS 包含无效 Origin"
            ) from exc
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.hostname is None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or parsed.username is not None
            or parsed.password is not None
            or (port is None and parsed.netloc.endswith(":"))
        ):
            raise ConfigurationError("DOC_AGENT_ALLOWED_ORIGINS 包含无效 Origin")
        if parsed.scheme == "http" and parsed.hostname not in {
            "127.0.0.1",
            "localhost",
            "::1",
        }:
            raise ConfigurationError("明文 HTTP Origin 只允许回环地址")
        origins.append(candidate.removesuffix("/"))
    return tuple(dict.fromkeys(origins))


@dataclass(frozen=True, slots=True)
class AppSettings:
    data_dir: Path
    database_path: Path
    api_host: str
    api_port: int
    frontend_dist: Path
    allowed_origins: tuple[str, ...]
    log_level: str
    office_render_timeout_seconds: int
    task_timeout_seconds: int
    model_request_timeout_seconds: int
    max_model_calls_per_job: int
    max_tool_calls_per_job: int
    max_repair_rounds: int
    upload_staging_ttl_hours: int
    sse_heartbeat_seconds: int

    @classmethod
    def from_env(
        cls,
        *,
        env: Mapping[str, str] | None = None,
        cwd: Path | None = None,
    ) -> AppSettings:
        source = os.environ if env is None else env
        working_directory = (cwd or Path.cwd()).resolve()

        data_dir = Path(source.get("DOC_AGENT_DATA_DIR", "./data")).expanduser()
        if not data_dir.is_absolute():
            data_dir = working_directory / data_dir
        data_dir = data_dir.resolve()

        database_config = source.get("DOC_AGENT_DB_PATH", "app.db")
        configured_database_path = Path(database_config).expanduser()
        if configured_database_path.is_absolute():
            database_path = configured_database_path
        else:
            if configured_database_path.drive or ".." in configured_database_path.parts:
                raise PathForbiddenError("数据库路径必须是数据根目录内的相对路径")
            database_path = data_dir / configured_database_path
        database_path = ensure_within(data_dir, database_path)

        frontend_value = Path(source.get("DOC_AGENT_FRONTEND_DIST", "frontend/dist"))
        if not frontend_value.is_absolute():
            frontend_value = working_directory / frontend_value
        frontend_dist = ensure_within(working_directory, frontend_value.resolve())

        log_level = source.get("LOG_LEVEL", "INFO").upper()
        if log_level not in _LOG_LEVELS:
            raise ConfigurationError("LOG_LEVEL 不是受支持的日志级别")

        settings = cls(
            data_dir=data_dir,
            database_path=database_path,
            api_host=_loopback_host(source.get("DOC_AGENT_API_HOST", "127.0.0.1")),
            api_port=_port(source, "DOC_AGENT_API_PORT", 8000),
            frontend_dist=frontend_dist,
            allowed_origins=_allowed_origins(
                source.get("DOC_AGENT_ALLOWED_ORIGINS", "")
            ),
            log_level=log_level,
            office_render_timeout_seconds=_positive_int(
                source,
                "OFFICE_RENDER_TIMEOUT_SECONDS",
                120,
            ),
            task_timeout_seconds=_positive_int(
                source,
                "DOC_AGENT_TASK_TIMEOUT_SECONDS",
                900,
            ),
            model_request_timeout_seconds=_positive_int(
                source,
                "MODEL_REQUEST_TIMEOUT_SECONDS",
                60,
            ),
            max_model_calls_per_job=_positive_int(
                source,
                "DOC_AGENT_MAX_MODEL_CALLS_PER_JOB",
                12,
            ),
            max_tool_calls_per_job=_positive_int(
                source,
                "DOC_AGENT_MAX_TOOL_CALLS_PER_JOB",
                30,
            ),
            max_repair_rounds=_positive_int(
                source,
                "DOC_AGENT_MAX_REPAIR_ROUNDS",
                2,
            ),
            upload_staging_ttl_hours=_positive_int(
                source,
                "UPLOAD_STAGING_TTL_HOURS",
                24,
            ),
            sse_heartbeat_seconds=_positive_int(
                source,
                "SSE_HEARTBEAT_SECONDS",
                15,
            ),
        )
        settings.ensure_directories()
        return settings

    def ensure_directories(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        for name in ("tasks", "staging", "logs"):
            (self.data_dir / name).mkdir(parents=True, exist_ok=True)
