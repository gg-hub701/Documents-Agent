from __future__ import annotations

from pathlib import Path

from app.api.schemas.uploads import SupportedFormat
from app.infrastructure.model_gateway import FakeModelGateway
from app.scheduling.capabilities import BE4CapabilityDirectory
from app.worker.__main__ import build_runtime

from tests.support.agent_fixtures import fixed_clock, prepare_database

# The planner used to validate against the provisional M1 conversion table, so
# conversions the real registry supports (for example Markdown to Word) were
# rejected before any job could run.
PROVISIONAL_ONLY = (SupportedFormat.MD, SupportedFormat.DOCX)


def test_worker_wires_the_conversion_registry_into_planning(tmp_path: Path) -> None:
    database = prepare_database(tmp_path)

    runtime = build_runtime(
        settings=database.settings,
        clock=fixed_clock(),
        worker_id="w-boot",
        gateway=FakeModelGateway(responses={}),
        executor=None,
    )

    assert isinstance(runtime.capabilities, BE4CapabilityDirectory)
    source, target = PROVISIONAL_ONLY
    assert runtime.capabilities.supports_conversion(source, target) is True
    assert BE4CapabilityDirectory.default().supports_conversion(source, target) is True
