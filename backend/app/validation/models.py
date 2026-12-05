from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

from app.api.schemas.uploads import SupportedFormat

ValidationStatus = Literal["passed", "warning", "failed"]
ValidationSeverity = Literal["info", "warning", "error"]


@dataclass(frozen=True, slots=True)
class ValidationAssertion:
    code: str
    status: ValidationStatus
    expected: object = None
    observed: object = None
    locator: str | None = None
    suggested_action: str | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "status": self.status,
            "expected": self.expected,
            "observed": self.observed,
            "locator": self.locator,
            "suggested_action": self.suggested_action,
        }


@dataclass(frozen=True, slots=True)
class ValidationCheck:
    validator: str
    status: ValidationStatus
    severity: ValidationSeverity
    summary: str
    evidence: dict[str, object] = field(default_factory=dict[str, object])
    locator: str | None = None
    suggested_action: str | None = None
    assertions: tuple[ValidationAssertion, ...] = ()
    code: str = ""


@dataclass(frozen=True, slots=True)
class ValidationContext:
    path: Path
    file_format: SupportedFormat
    source_path: Path | None = None
    workspace_root: Path | None = None
    expected: dict[str, object] = field(default_factory=dict[str, object])
    template_markers: tuple[str, ...] = ("{{", "}}")


@dataclass(frozen=True, slots=True)
class ValidationReport:
    checks: tuple[ValidationCheck, ...]

    @property
    def status(self) -> ValidationStatus:
        if not self.checks or any(check.status == "failed" for check in self.checks):
            return "failed"
        if any(check.status == "warning" for check in self.checks):
            return "warning"
        return "passed"

    @property
    def counts(self) -> dict[str, int]:
        counts = {"passed": 0, "warning": 0, "failed": 0}
        for check in self.checks:
            counts[check.status] += 1
        return counts


class Validator(Protocol):
    @property
    def name(self) -> str: ...

    def supports(self, file_format: SupportedFormat) -> bool: ...

    def validate(
        self,
        context: ValidationContext,
    ) -> tuple[ValidationCheck, ...]: ...
