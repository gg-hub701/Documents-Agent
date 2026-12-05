# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportAttributeAccessIssue=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false, reportPrivateUsage=false
"""Controlled DOCX editing and formatting operations."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Literal, Protocol, Self

from docx import Document
from docx.document import Document as DocumentObject
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor
from docx.text.paragraph import Paragraph
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.documents.snapshot import DocumentToolError
from app.documents.word.reader import _word_warnings
from app.infrastructure.office.gate import OfficeComGate
from app.infrastructure.paths import PathForbiddenError, ensure_within

WordOperationName = Literal[
    "replace_paragraph",
    "format_paragraph",
    "insert_paragraph",
    "delete_paragraph",
    "replace_cell",
    "insert_table_row",
    "delete_table_row",
    "set_margins",
]
WordAlignment = Literal["left", "center", "right", "justify", "distribute"]
_LOCATOR_INDEX_KEYS = (
    "paragraph_index",
    "section_index",
    "table_index",
    "row",
    "column",
)

_ALIGNMENTS: dict[WordAlignment, WD_ALIGN_PARAGRAPH] = {
    "left": WD_ALIGN_PARAGRAPH.LEFT,
    "center": WD_ALIGN_PARAGRAPH.CENTER,
    "right": WD_ALIGN_PARAGRAPH.RIGHT,
    "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
    "distribute": WD_ALIGN_PARAGRAPH.DISTRIBUTE,
}


class WordEditError(DocumentToolError):
    """Raised when a Word operation cannot be completed safely."""


class WordFieldUpdater(Protocol):
    def update_word_fields(
        self,
        source_path: str | Path,
        output_path: str | Path,
        workspace_root: str | Path,
    ) -> Path: ...


class WordEditOperation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation: WordOperationName
    locator: dict[str, str | int] = Field(default_factory=dict[str, str | int])
    text: str | None = None
    style_name: str | None = None
    font_name: str | None = None
    font_color: str | None = Field(default=None, pattern=r"^[0-9A-Fa-f]{6}$")
    font_size_pt: float | None = Field(default=None, gt=0, le=200)
    bold: bool | None = None
    italic: bool | None = None
    underline: bool | None = None
    alignment: WordAlignment | None = None
    line_spacing: float | None = Field(default=None, gt=0, le=10)
    space_before_pt: float | None = Field(default=None, ge=0, le=500)
    space_after_pt: float | None = Field(default=None, ge=0, le=500)
    first_line_indent_pt: float | None = Field(default=None, ge=0, le=500)
    left_indent_pt: float | None = Field(default=None, ge=0, le=500)
    right_indent_pt: float | None = Field(default=None, ge=0, le=500)
    page_break_before: bool | None = None
    section_index: int | None = Field(default=None, ge=0)
    margins_pt: dict[str, float] = Field(default_factory=dict[str, float])
    row_values: list[str] = Field(default_factory=list[str])

    @model_validator(mode="after")
    def _locator_indices_are_non_negative(self) -> Self:
        for name in _LOCATOR_INDEX_KEYS:
            value = self.locator.get(name)
            if value is not None and _is_negative_index(value):
                raise ValueError(f"{name} must be a non-negative integer")
        return self


class WordEditPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operations: list[WordEditOperation] = Field(min_length=1, max_length=100)
    refresh_fields: bool = False


class WordEditResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    output_hash: str
    change_count: int
    warnings: list[str] = Field(default_factory=list[str])


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_paths(
    source_path: str | Path,
    output_path: str | Path,
    workspace_root: str | Path,
) -> tuple[Path, Path]:
    root = Path(workspace_root).expanduser().resolve()
    try:
        source = ensure_within(root, Path(source_path))
        output = ensure_within(root, Path(output_path))
    except PathForbiddenError as exc:
        raise WordEditError("PATH_FORBIDDEN", str(exc)) from exc
    if source == output:
        raise WordEditError("OUTPUT_OVERWRITES_SOURCE", "Output must be a new file")
    if source.suffix.lower() != ".docx" or output.suffix.lower() != ".docx":
        raise WordEditError("UNSUPPORTED_FORMAT", "Word edits require .docx files")
    if not source.is_file():
        raise WordEditError("FILE_NOT_FOUND", "Source DOCX does not exist")
    if output.exists():
        raise WordEditError("OUTPUT_EXISTS", "Output already exists")
    return source, output


def _paragraph_from_locator(
    document: DocumentObject,
    locator: dict[str, str | int],
) -> Paragraph:
    part = str(locator.get("part", "body"))
    paragraph_index = _required_locator_index(locator, "paragraph_index")
    if part == "body":
        paragraphs = document.paragraphs
    else:
        section_index = _required_locator_index(locator, "section_index")
        try:
            section = document.sections[section_index]
        except IndexError as exc:
            raise WordEditError("INVALID_LOCATOR", "Section index is out of range") from exc
        if part == "header":
            paragraphs = section.header.paragraphs
        elif part == "footer":
            paragraphs = section.footer.paragraphs
        else:
            raise WordEditError("INVALID_LOCATOR", f"Unsupported Word part: {part}")
    try:
        return paragraphs[paragraph_index]
    except IndexError as exc:
        raise WordEditError(
            "INVALID_LOCATOR",
            "Paragraph index is out of range",
        ) from exc


def _replace_paragraph_text(paragraph: Paragraph, text: str) -> None:
    if paragraph.runs:
        paragraph.runs[0].text = text
        for run in paragraph.runs[1:]:
            run._r.getparent().remove(run._r)
    else:
        paragraph.add_run(text)


def _insert_paragraph(
    document: DocumentObject,
    operation: WordEditOperation,
) -> None:
    part = str(operation.locator.get("part", "body"))
    paragraph_index = _required_locator_index(operation.locator, "paragraph_index")
    if part == "body":
        paragraphs = document.paragraphs
        add_paragraph = document.add_paragraph
    else:
        section_index = _required_locator_index(operation.locator, "section_index")
        try:
            section = document.sections[section_index]
        except IndexError as exc:
            raise WordEditError(
                "INVALID_LOCATOR",
                "Section index is out of range",
            ) from exc
        if part == "header":
            container = section.header
        elif part == "footer":
            container = section.footer
        else:
            raise WordEditError("INVALID_LOCATOR", f"Unsupported Word part: {part}")
        paragraphs = container.paragraphs
        add_paragraph = container.add_paragraph
    if paragraph_index > len(paragraphs):
        raise WordEditError(
            "INVALID_LOCATOR",
            "Paragraph insertion index is out of range",
        )
    try:
        if paragraph_index == len(paragraphs):
            add_paragraph(operation.text or "", operation.style_name)
        else:
            paragraphs[paragraph_index].insert_paragraph_before(
                operation.text or "",
                operation.style_name,
            )
    except KeyError as exc:
        raise WordEditError(
            "STYLE_NOT_FOUND",
            f"Word style does not exist: {operation.style_name}",
        ) from exc


def _delete_paragraph(document: DocumentObject, operation: WordEditOperation) -> None:
    paragraph = _paragraph_from_locator(document, operation.locator)
    element = paragraph._p
    parent = element.getparent()
    if parent is None:
        raise WordEditError("INVALID_LOCATOR", "Paragraph cannot be removed")
    parent.remove(element)


def _apply_alignment(paragraph: Paragraph, alignment: WordAlignment) -> None:
    paragraph.alignment = _ALIGNMENTS[alignment]


def _apply_run_format(
    paragraph: Paragraph,
    operation: WordEditOperation,
) -> None:
    for run in paragraph.runs:
        if operation.font_name is not None:
            run.font.name = operation.font_name
            run_properties = run._element.get_or_add_rPr()
            fonts = run_properties.get_or_add_rFonts()
            fonts.set(qn("w:eastAsia"), operation.font_name)
        if operation.font_size_pt is not None:
            run.font.size = Pt(operation.font_size_pt)
        if operation.font_color is not None:
            run.font.color.rgb = RGBColor.from_string(operation.font_color.upper())
        if operation.bold is not None:
            run.bold = operation.bold
        if operation.italic is not None:
            run.italic = operation.italic
        if operation.underline is not None:
            run.underline = operation.underline


def _apply_paragraph_format(
    document: DocumentObject,
    operation: WordEditOperation,
) -> None:
    paragraph = _paragraph_from_locator(document, operation.locator)
    if operation.style_name is not None:
        try:
            paragraph.style = document.styles[operation.style_name]
        except KeyError as exc:
            raise WordEditError(
                "STYLE_NOT_FOUND",
                f"Word style does not exist: {operation.style_name}",
            ) from exc
    if operation.alignment is not None:
        _apply_alignment(paragraph, operation.alignment)
    if operation.line_spacing is not None:
        paragraph.paragraph_format.line_spacing = operation.line_spacing
    if operation.space_before_pt is not None:
        paragraph.paragraph_format.space_before = Pt(operation.space_before_pt)
    if operation.space_after_pt is not None:
        paragraph.paragraph_format.space_after = Pt(operation.space_after_pt)
    if operation.first_line_indent_pt is not None:
        paragraph.paragraph_format.first_line_indent = Pt(
            operation.first_line_indent_pt,
        )
    if operation.left_indent_pt is not None:
        paragraph.paragraph_format.left_indent = Pt(operation.left_indent_pt)
    if operation.right_indent_pt is not None:
        paragraph.paragraph_format.right_indent = Pt(operation.right_indent_pt)
    if operation.page_break_before is not None:
        paragraph.paragraph_format.page_break_before = operation.page_break_before
    _apply_run_format(paragraph, operation)


def _apply_cell_replacement(
    document: DocumentObject,
    operation: WordEditOperation,
) -> None:
    table_index = _required_locator_index(operation.locator, "table_index")
    row = _required_locator_index(operation.locator, "row")
    column = _required_locator_index(operation.locator, "column")
    if operation.text is None:
        raise WordEditError("INVALID_OPERATION", "Cell replacement requires text")
    try:
        document.tables[table_index].cell(row, column).text = operation.text
    except IndexError as exc:
        raise WordEditError("INVALID_LOCATOR", "Table cell is out of range") from exc


def _table_row_operation(
    document: DocumentObject,
    operation: WordEditOperation,
) -> None:
    table_index = _required_locator_index(operation.locator, "table_index")
    row_index = _required_locator_index(operation.locator, "row")
    try:
        table = document.tables[table_index]
    except IndexError as exc:
        raise WordEditError("INVALID_LOCATOR", "Table index is out of range") from exc
    if operation.operation == "delete_table_row":
        if row_index >= len(table.rows):
            raise WordEditError("INVALID_LOCATOR", "Table row is out of range")
        table._tbl.remove(table.rows[row_index]._tr)
        return
    if row_index > len(table.rows):
        raise WordEditError("INVALID_LOCATOR", "Table row insertion index is out of range")
    row = table.add_row()
    if row_index < len(table.rows) - 1:
        table.rows[row_index]._tr.addprevious(row._tr)
    for column, value in enumerate(operation.row_values):
        if column >= len(row.cells):
            raise WordEditError(
                "INVALID_OPERATION",
                "row_values exceeds the table column count",
            )
        row.cells[column].text = value


def _apply_margins(
    document: DocumentObject,
    operation: WordEditOperation,
) -> None:
    section_index = operation.section_index
    if section_index is None:
        raise WordEditError("INVALID_OPERATION", "set_margins requires section_index")
    section_index = _required_index(section_index, "section_index")
    try:
        section = document.sections[section_index]
    except IndexError as exc:
        raise WordEditError("INVALID_LOCATOR", "Section index is out of range") from exc
    attributes = {
        "top": "top_margin",
        "right": "right_margin",
        "bottom": "bottom_margin",
        "left": "left_margin",
    }
    for name, value in operation.margins_pt.items():
        attribute = attributes.get(name)
        if attribute is None or value < 0:
            raise WordEditError(
                "INVALID_OPERATION",
                f"Unsupported margin: {name}",
            )
        setattr(section, attribute, Pt(value))


def _is_negative_index(value: object) -> bool:
    return type(value) is not int or value < 0


def _required_index(value: object, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise WordEditError(
            "INVALID_LOCATOR",
            f"{name} must be a non-negative integer",
        )
    return value


def _required_locator_index(
    locator: dict[str, str | int],
    name: str,
) -> int:
    value = locator.get(name)
    if value is None:
        raise WordEditError(
            "INVALID_LOCATOR",
            f"Word operation requires {name}",
        )
    return _required_index(value, name)


def _validate_plan_indices(plan: WordEditPlan) -> None:
    for operation in plan.operations:
        for name in _LOCATOR_INDEX_KEYS:
            value = operation.locator.get(name)
            if value is not None:
                _required_index(value, name)
        if operation.section_index is not None:
            _required_index(operation.section_index, "section_index")


def edit_word_document(
    source_path: str | Path,
    output_path: str | Path,
    *,
    workspace_root: str | Path,
    plan: WordEditPlan,
    office_gate: WordFieldUpdater | None = None,
) -> WordEditResult:
    """Apply a validated Word operation plan to a new, verified DOCX file."""
    source, output = _resolve_paths(source_path, output_path, workspace_root)
    _validate_plan_indices(plan)
    source_hash = _sha256(source)

    try:
        document = Document(str(source))
        for operation in plan.operations:
            if operation.operation == "replace_paragraph":
                if operation.text is None:
                    raise WordEditError(
                        "INVALID_OPERATION",
                        "replace_paragraph requires text",
                    )
                _replace_paragraph_text(
                    _paragraph_from_locator(document, operation.locator),
                    operation.text,
                )
            elif operation.operation == "format_paragraph":
                _apply_paragraph_format(document, operation)
            elif operation.operation == "insert_paragraph":
                _insert_paragraph(document, operation)
            elif operation.operation == "delete_paragraph":
                _delete_paragraph(document, operation)
            elif operation.operation == "replace_cell":
                _apply_cell_replacement(document, operation)
            elif operation.operation in {"insert_table_row", "delete_table_row"}:
                _table_row_operation(document, operation)
            elif operation.operation == "set_margins":
                _apply_margins(document, operation)

        warnings = _word_warnings(document)
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                prefix=".word-edit-",
                suffix=".docx",
                dir=output.parent,
                delete=False,
            ) as handle:
                temporary = Path(handle.name)
            document.save(str(temporary))
            verification = Document(str(temporary))
            len(verification.paragraphs)
            if plan.refresh_fields:
                updater = office_gate or OfficeComGate(timeout_seconds=120)
                updater.update_word_fields(temporary, output, workspace_root)
                temporary.unlink()
                temporary = None
            else:
                os.replace(temporary, output)
                temporary = None
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()
    except WordEditError:
        raise
    except Exception as exc:
        raise WordEditError(
            "DOCX_EDIT_FAILED",
            f"DOCX editing failed: {exc}",
        ) from exc

    if _sha256(source) != source_hash:
        if output.exists():
            output.unlink()
        raise WordEditError("SOURCE_CHANGED", "Source DOCX changed during editing")

    return WordEditResult(
        output_hash=_sha256(output),
        change_count=len(plan.operations),
        warnings=warnings,
    )


def format_word_document(
    source_path: str | Path,
    output_path: str | Path,
    *,
    workspace_root: str | Path,
    plan: WordEditPlan,
    office_gate: WordFieldUpdater | None = None,
) -> WordEditResult:
    """Format Word content and refresh fields/TOC before publishing the file."""
    return edit_word_document(
        source_path,
        output_path,
        workspace_root=workspace_root,
        plan=plan.model_copy(update={"refresh_fields": True}),
        office_gate=office_gate,
    )
