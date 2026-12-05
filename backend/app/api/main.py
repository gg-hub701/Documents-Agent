import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.errors import install_exception_handlers
from app.api.frontend import (
    install_api_namespace_middleware,
    install_frontend_hosting,
)
from app.api.routes.capabilities import router as capabilities_router
from app.api.routes.contracts import install_contract_components
from app.api.routes.delivery import router as delivery_router
from app.api.routes.health import router as health_router
from app.api.routes.preview import router as preview_router
from app.api.routes.task_events import router as task_events_router
from app.api.routes.tasks import router as tasks_router
from app.api.routes.template_inspections import router as template_inspections_router
from app.api.routes.uploads import router as uploads_router
from app.api.schemas.common import OfficeHealth
from app.api.security import (
    LocalSecurityMiddleware,
    LocalSecurityPolicy,
    create_session_token,
)
from app.application.preview import OfficePreviewRenderer
from app.infrastructure.clock import SystemClock
from app.infrastructure.db.engine import create_engine_for_path
from app.infrastructure.db.migrations import check_database_migrations
from app.infrastructure.db.session import create_session_factory
from app.infrastructure.events.broker import EventBroker
from app.infrastructure.observability import configure_logging
from app.infrastructure.office.gate import OfficeComGate
from app.infrastructure.office.status import detect_office_status
from app.settings import AppSettings
from app.worker.startup import StartupCoordinator


def _default_office_probe() -> OfficeHealth:
    status = detect_office_status()
    return OfficeHealth(status=status.status, detail=status.detail)


def create_app(
    *,
    settings: AppSettings | None = None,
    office_probe: Callable[[], OfficeHealth] | None = None,
    office_gate: OfficePreviewRenderer | None = None,
    enable_local_security: bool = True,
) -> FastAPI:
    resolved_settings = settings or AppSettings.from_env()
    configure_logging(resolved_settings.log_level)
    engine = create_engine_for_path(resolved_settings.database_path)
    session_factory = create_session_factory(engine)
    event_broker = EventBroker(
        session_factory,
        poll_interval_seconds=0.25,
    )
    startup_coordinator = StartupCoordinator(
        session_factory,
        resolved_settings,
        SystemClock(),
    )
    probe = office_probe or _default_office_probe
    preview_gate = office_gate or OfficeComGate(
        timeout_seconds=resolved_settings.office_render_timeout_seconds,
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        check_database_migrations(engine)
        application.state.startup_report = await asyncio.to_thread(
            startup_coordinator.run
        )
        application.state.migration_status = "ok"
        application.state.config_status = "ok"
        await event_broker.start()
        try:
            application.state.office_status = probe()
        except Exception:
            application.state.office_status = OfficeHealth(
                status="unknown",
                detail="probe_failed",
            )
        try:
            yield
        finally:
            await event_broker.stop()
            engine.dispose()

    application = FastAPI(
        title="文档处理办公 Agent API",
        version="0.1.0",
        docs_url="/docs" if not enable_local_security else None,
        redoc_url="/redoc" if not enable_local_security else None,
        openapi_url="/api/v1/openapi.json",
        lifespan=lifespan,
    )
    application.state.settings = resolved_settings
    application.state.database_engine = engine
    application.state.session_factory = session_factory
    application.state.event_broker = event_broker
    application.state.office_gate = preview_gate
    install_api_namespace_middleware(application)
    install_exception_handlers(application)
    if enable_local_security:
        application.add_middleware(
            LocalSecurityMiddleware,
            policy=LocalSecurityPolicy(
                api_port=resolved_settings.api_port,
                allowed_origins=frozenset(
                    {
                        *resolved_settings.allowed_origins,
                        f"http://127.0.0.1:{resolved_settings.api_port}",
                        f"http://localhost:{resolved_settings.api_port}",
                    }
                ),
                session_token=create_session_token(),
            ),
        )
    application.include_router(health_router)
    application.include_router(capabilities_router)
    application.include_router(tasks_router)
    application.include_router(delivery_router)
    application.include_router(preview_router)
    application.include_router(task_events_router)
    application.include_router(template_inspections_router)
    application.include_router(uploads_router)
    install_contract_components(application)
    install_frontend_hosting(application, resolved_settings.frontend_dist)
    return application


app = create_app()
