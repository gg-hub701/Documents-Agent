# pyright: basic

from __future__ import annotations

from pathlib import Path
from typing import cast

import pymupdf
from app.api.schemas.uploads import SupportedFormat
from app.infrastructure.model_gateway import FakeModelGateway, ModelOperation
from app.validation import ValidationContext
from app.validation.validators import OfficeVisualValidator
from docx import Document
from pptx import Presentation


class RenderingGate:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def _render(self, output_path: str | Path, kind: str) -> Path:
        self.calls.append(kind)
        output = Path(output_path)
        document = pymupdf.open()
        page = document.new_page()
        page.insert_text((72, 72), f"{kind} page")
        document.save(output)
        document.close()
        return output

    def render_word_to_pdf(
        self,
        source_path: str | Path,
        output_path: str | Path,
        workspace_root: str | Path,
    ) -> Path:
        del source_path, workspace_root
        return self._render(output_path, "word")

    def render_powerpoint_to_pdf(
        self,
        source_path: str | Path,
        output_path: str | Path,
        workspace_root: str | Path,
    ) -> Path:
        del source_path, workspace_root
        return self._render(output_path, "powerpoint")


def test_visual_validator_flags_a_rendered_overlap(tmp_path: Path) -> None:
    source = tmp_path / "report.docx"
    document = Document()
    document.add_paragraph("Rendered report")
    document.save(str(source))
    gate = RenderingGate()
    gateway = FakeModelGateway(
        responses={
            ModelOperation.VISION: {
                "issues": [
                    {
                        "page_number": 1,
                        "severity": "error",
                        "code": "TEXT_OVERLAP",
                        "description": "The heading overlaps the paragraph below it.",
                    },
                ],
            },
        },
    )

    checks = OfficeVisualValidator(gate, gateway).validate(
        ValidationContext(
            path=source,
            file_format=SupportedFormat.DOCX,
            workspace_root=tmp_path,
        ),
    )

    assert gate.calls == ["word"]
    assert len(checks) == 1
    assert checks[0].status == "failed"
    assert checks[0].code == "OFFICE_VISUAL_ISSUES"
    issues = cast("list[dict[str, object]]", checks[0].evidence["issues"])
    assert issues[0]["code"] == "TEXT_OVERLAP"


def test_visual_validator_passes_a_clean_rendered_slide(tmp_path: Path) -> None:
    source = tmp_path / "deck.pptx"
    presentation = Presentation()
    presentation.slides.add_slide(presentation.slide_layouts[6])
    presentation.save(str(source))
    gate = RenderingGate()
    gateway = FakeModelGateway(
        responses={ModelOperation.VISION: {"issues": []}},
    )

    checks = OfficeVisualValidator(gate, gateway).validate(
        ValidationContext(
            path=source,
            file_format=SupportedFormat.PPTX,
            workspace_root=tmp_path,
        ),
    )

    assert gate.calls == ["powerpoint"]
    assert checks[0].status == "passed"
    assert checks[0].code == "OFFICE_VISUAL_CLEAN"


def test_visual_validator_warns_when_rendering_is_unavailable(
    tmp_path: Path,
) -> None:
    source = tmp_path / "report.docx"
    document = Document()
    document.add_paragraph("Rendered report")
    document.save(str(source))
    gateway = FakeModelGateway()

    checks = OfficeVisualValidator(None, gateway).validate(
        ValidationContext(
            path=source,
            file_format=SupportedFormat.DOCX,
            workspace_root=tmp_path,
        ),
    )

    assert checks[0].status == "warning"
    assert checks[0].code == "OFFICE_VISUAL_VALIDATION_UNAVAILABLE"


def test_visual_validator_does_not_fail_for_a_preexisting_issue(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.docx"
    output = tmp_path / "output.docx"
    for path in (source, output):
        document = Document()
        document.add_paragraph("Long existing heading")
        document.save(str(path))
    issue = {
        "page_number": 1,
        "severity": "error",
        "code": "HEADING_OVERFLOW",
        "description": 'The heading "Long existing heading" overflows its card.',
    }
    gateway = FakeModelGateway(
        responses={
            ModelOperation.VISION: [
                {"issues": [issue]},
                {"issues": [issue]},
            ],
        },
    )

    checks = OfficeVisualValidator(RenderingGate(), gateway).validate(
        ValidationContext(
            path=output,
            source_path=source,
            file_format=SupportedFormat.DOCX,
            workspace_root=tmp_path,
        ),
    )

    assert checks[0].status == "warning"
    assert checks[0].code == "OFFICE_VISUAL_PREEXISTING_ISSUES"
    assert len(gateway.calls) == 2
