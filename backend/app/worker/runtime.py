from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Never, cast

from pydantic import JsonValue
from sqlalchemy import Engine

from app.api.schemas.uploads import SupportedFormat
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
from app.infrastructure.office.gate import OfficeComGate
from app.scheduling.budget import BudgetLimits
from app.settings import AppSettings
from app.worker.artifact_publisher import ArtifactPublisher
from app.worker.composite_executor import (
    CompositeJobExecutor,
    LegacyReadToolHandler,
)
from app.worker.csv_edit import CsvEditHandler
from app.worker.csv_read import CsvReadHandler
from app.worker.document_convert import DocumentConversionHandler
from app.worker.lease import LeaseManager
from app.worker.office_edit import OfficeEditHandler
from app.worker.office_read import OfficeReadHandler
from app.worker.read_executor import ReadJobExecutor
from app.worker.runner import WorkerRunner
from app.worker.tool_registry import ToolRegistry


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

    async def report(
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
    gateway = build_model_gateway()
    legacy_read = ReadJobExecutor(
        session_factory=sessions,
        clock=clock,
        data_dir=settings.data_dir,
    )
    office_read = OfficeReadHandler()
    office_edit = OfficeEditHandler()
    csv_read = CsvReadHandler()
    csv_edit = CsvEditHandler()
    document_convert = DocumentConversionHandler()
    legacy_handler = LegacyReadToolHandler(legacy_read)
    registry = ToolRegistry()
    registry.register(
        "document.read",
        {SupportedFormat.TXT, SupportedFormat.MD},
        legacy_handler,
    )
    registry.register(
        "document.read",
        {SupportedFormat.CSV},
        csv_read,
    )
    registry.register(
        "document.read",
        {
            SupportedFormat.DOCX,
            SupportedFormat.XLSX,
            SupportedFormat.PPTX,
            SupportedFormat.PDF,
        },
        office_read,
    )
    registry.register(
        "document.edit",
        {SupportedFormat.DOCX, SupportedFormat.XLSX, SupportedFormat.PPTX},
        office_edit,
    )
    registry.register(
        "document.edit",
        {SupportedFormat.CSV},
        csv_edit,
    )
    registry.register("word.read", {SupportedFormat.DOCX}, office_read)
    registry.register("word.edit", {SupportedFormat.DOCX}, office_edit)
    registry.register("word.format", {SupportedFormat.DOCX}, office_edit)
    registry.register("excel.read", {SupportedFormat.XLSX}, office_read)
    registry.register("excel.transform", {SupportedFormat.XLSX}, office_edit)
    registry.register("ppt.read", {SupportedFormat.PPTX}, office_read)
    registry.register("ppt.edit", {SupportedFormat.PPTX}, office_edit)
    registry.register("ppt.layout", {SupportedFormat.PPTX}, office_edit)
    registry.register("csv.read", {SupportedFormat.CSV}, csv_read)
    registry.register("csv.transform", {SupportedFormat.CSV}, csv_edit)
    registry.register("pdf.read", {SupportedFormat.PDF}, office_read)
    registry.register(
        "document.convert",
        {
            SupportedFormat.DOCX,
            SupportedFormat.PPTX,
            SupportedFormat.CSV,
            SupportedFormat.XLSX,
            SupportedFormat.PNG,
            SupportedFormat.JPEG,
            SupportedFormat.WEBP,
        },
        document_convert,
    )
    registry.register("word.convert_pdf", {SupportedFormat.DOCX}, document_convert)
    registry.register("ppt.convert_pdf", {SupportedFormat.PPTX}, document_convert)
    office_gate = OfficeComGate(
        timeout_seconds=settings.office_render_timeout_seconds,
    )
    publisher = ArtifactPublisher(
        session_factory=sessions,
        clock=clock,
        data_dir=settings.data_dir,
        office_gate=office_gate,
        gateway=gateway,
    )
    executor = CompositeJobExecutor(
        session_factory=sessions,
        clock=clock,
        data_dir=settings.data_dir,
        gateway=gateway,
        office_gate=office_gate,
        registry=registry,
        publisher=publisher,
        legacy_read=legacy_read,
    )
    runner = WorkerRunner(
        session_factory=sessions,
        clock=clock,
        gateway=gateway,
        lease=LeaseManager(sessions, clock),
        # Without this the worker silently falls back to ``BudgetLimits()``
        # defaults and every DOC_AGENT_* budget setting is ignored.
        budget=BudgetLimits(
            max_model_calls=settings.max_model_calls_per_job,
            max_tool_calls=settings.max_tool_calls_per_job,
            max_repair_rounds=settings.max_repair_rounds,
            task_timeout_seconds=settings.task_timeout_seconds,
        ),
        executor=executor,
    )
    return engine, runner
