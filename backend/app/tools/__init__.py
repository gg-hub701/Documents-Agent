"""Tool layer: the only place the Agent's plans turn into real document work.

The scheduler compiles a Job DAG from plan operations that name a *registered
tool* (``Design.md`` 7.5). This package owns that registry and the executor that
dispatches a ready job to the tool it names, so the Worker loop never learns
about file formats, office engines or paths.
"""

from app.tools.executor import ToolJobExecutor
from app.tools.registry import (
    ToolNotRegisteredError,
    ToolRegistry,
    ToolSpec,
    default_tool_registry,
)

__all__ = [
    "ToolJobExecutor",
    "ToolNotRegisteredError",
    "ToolRegistry",
    "ToolSpec",
    "default_tool_registry",
]
