from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Never, cast

from pydantic import JsonValue
from sqlalchemy import Engine

from app.infrastructure.clock import SystemClock
from app.infrastructure.db.engine import create_engine_for_path
from app.infrastructure.db.session import create_session_factory
from app.infrastructure.model_gateway import (
    ModelGateway,
    OpenAICompatConfig,
    OpenAICompatGateway,
)
from app.infrastructure.model_gateway.errors import (
    ModelErrorCode,
    ModelGatewayError,
)
from app.infrastructure.model_gateway.gateway import SchemaT
from app.settings import AppSettings
from app.worker.lease import LeaseManager
from app.worker.read_executor import ReadJobExecutor
from app.worker.runner import WorkerRunner


class UnavailableModelGateway:
    def _raise(self) -> Never:
        raise ModelGatewayError(ModelErrorCode.MODEL_RESPONSE_UNAVAILABLE)

    async def understand(
        self,
        context: Mapping[str, JsonValue],
        schema: type[SchemaT],
    ) -> SchemaT:
        del context, schema
        self._raise()

    async def plan_dag(
        self,
        intent: Mapping[str, JsonValue],
        capabilities: Sequence[str],
        schema: type[SchemaT],
    ) -> SchemaT:
        del intent, capabilities, schema
        self._raise()

    async def map_template(
        self,
        manifest: Mapping[str, JsonValue],
        data_profiles: Sequence[Mapping[str, JsonValue]],
        schema: type[SchemaT],
    ) -> SchemaT:
        del manifest, data_profiles, schema
        self._raise()

    async def generate_spec(
        self,
        context: Mapping[str, JsonValue],
        output_schema: type[SchemaT],
    ) -> SchemaT:
        del context, output_schema
        self._raise()

    async def vision(
        self,
        images_or_regions: Sequence[bytes],
        prompt: str,
        output_schema: type[SchemaT],
    ) -> SchemaT:
        del images_or_regions, prompt, output_schema
        self._raise()


def build_model_gateway(
    env: Mapping[str, str] | None = None,
) -> ModelGateway:
    try:
        config = OpenAICompatConfig.from_env(env=env)
    except ValueError:
        return cast(ModelGateway, UnavailableModelGateway())
    return OpenAICompatGateway(config)


def build_worker_runner(
    settings: AppSettings,
) -> tuple[Engine, WorkerRunner]:
    clock = SystemClock()
    engine = create_engine_for_path(settings.database_path)
    sessions = create_session_factory(engine)
    runner = WorkerRunner(
        session_factory=sessions,
        clock=clock,
        gateway=build_model_gateway(),
        lease=LeaseManager(sessions, clock),
        executor=ReadJobExecutor(
            session_factory=sessions,
            clock=clock,
            data_dir=settings.data_dir,
        ),
    )
    return engine, runner
