# pyright: basic
"""T82 tests for text, CSV, Markdown, template, and generation safety."""

from __future__ import annotations

import shutil
import zipfile
from pathlib import Path
from typing import Any

from app.api.schemas.uploads import SupportedFormat
from app.validation import (
    ValidationContext,
    ValidationPipeline,
    ValidationReport,
    register_default_validators,
)
from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE as RT


def _run(
    path: Path,
    file_format: SupportedFormat,
    *,
    expected: dict[str, Any] | None = None,
) -> ValidationReport:
    return ValidationPipeline(register_default_validators()).run(
        ValidationContext(
            path=path,
            file_format=file_format,
            workspace_root=path.parent,
            expected=expected or {},
        ),
    )


def _codes(report: ValidationReport) -> set[str]:
    return {check.code for check in report.checks if check.code}


def _check_of(report: ValidationReport, code: str) -> Any:
    for check in report.checks:
        if check.code == code:
            return check
    raise AssertionError(f"missing check {code}")


def _append_zip_entry(path: Path, name: str, data: bytes) -> None:
    staged = path.with_suffix(".staged")
    with zipfile.ZipFile(path) as source, zipfile.ZipFile(staged, "w") as target:
        for item in source.infolist():
            target.writestr(item, source.read(item.filename))
        target.writestr(name, data)
    shutil.move(staged, path)


def test_markdown_rejects_raw_html_event_handlers_and_script_schemes(
    tmp_path: Path,
) -> None:
    source = tmp_path / "unsafe.md"
    source.write_text(
        "# 标题\n\n<script>alert(1)</script>\n\n<a onclick=\"steal()\">点我</a>\n"
        "[链接](javascript:alert(1))\n",
        encoding="utf-8",
    )

    report = _run(source, SupportedFormat.MD)

    assert report.status == "failed"
    assert "MARKDOWN_UNSAFE_CONTENT" in _codes(report)
    evidence = _check_of(report, "MARKDOWN_UNSAFE_CONTENT").evidence
    kinds = {finding["kind"] for finding in evidence["findings"]}
    assert kinds == {"raw_html", "event_handler", "dangerous_scheme"}


def test_markdown_ignores_raw_html_inside_fenced_code(tmp_path: Path) -> None:
    source = tmp_path / "code.md"
    source.write_text(
        "# 标题\n\n示例：\n\n```html\n<script>alert(1)</script>\n```\n",
        encoding="utf-8",
    )

    report = _run(source, SupportedFormat.MD)

    assert "MARKDOWN_UNSAFE_CONTENT" not in _codes(report)
    assert "MARKDOWN_SAFE" in _codes(report)


def test_markdown_warns_on_external_image_references(tmp_path: Path) -> None:
    source = tmp_path / "images.md"
    source.write_text("# 标题\n\n![封面](https://example.com/a.png)\n", encoding="utf-8")

    report = _run(source, SupportedFormat.MD)

    assert report.status == "warning"
    assert "MARKDOWN_EXTERNAL_RESOURCE" in _codes(report)
    assert "MARKDOWN_UNSAFE_CONTENT" not in _codes(report)


def test_clean_markdown_passes_content_security(tmp_path: Path) -> None:
    source = tmp_path / "clean.md"
    source.write_text("# 标题\n\n- 第一项\n- 第二项\n", encoding="utf-8")

    report = _run(source, SupportedFormat.MD)

    assert report.status == "passed"
    assert "MARKDOWN_SAFE" in _codes(report)


def test_package_validator_warns_on_external_relationships(tmp_path: Path) -> None:
    path = tmp_path / "external.docx"
    document = Document()
    document.add_paragraph("参考链接")
    document.part.relate_to("https://example.com/report", RT.HYPERLINK, is_external=True)
    document.save(str(path))

    report = _run(path, SupportedFormat.DOCX)

    assert report.status == "warning"
    assert "PACKAGE_EXTERNAL_RELATION" in _codes(report)


def test_package_validator_rejects_macro_parts(tmp_path: Path) -> None:
    path = tmp_path / "macro.docx"
    document = Document()
    document.add_paragraph("内容")
    document.save(str(path))
    _append_zip_entry(path, "word/vbaProject.bin", b"macro-bytes")

    report = _run(path, SupportedFormat.DOCX)

    assert report.status == "failed"
    assert "PACKAGE_MACRO_PRESENT" in _codes(report)


def test_package_validator_passes_clean_office_output(tmp_path: Path) -> None:
    path = tmp_path / "clean.docx"
    document = Document()
    document.add_paragraph("内容")
    document.save(str(path))

    report = _run(path, SupportedFormat.DOCX)

    assert report.status == "passed"
    assert "PACKAGE_NO_MACRO" in _codes(report)
    assert "PACKAGE_EXTERNAL_RELATION" not in _codes(report)
