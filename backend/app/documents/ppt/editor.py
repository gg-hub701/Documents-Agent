# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownParameterType=false, reportAttributeAccessIssue=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false, reportPrivateUsage=false
"""Controlled PowerPoint text, shape, slide, note, and theme operations."""

from __future__ import annotations

import hashlib
import os
import tempfile
from copy import deepcopy
from pathlib import Path
from typing import Any, Literal

from lxml import etree
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn
from pptx.shapes.base import BaseShape
from pptx.shapes.group import GroupShape
from pptx.util import Pt
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.documents.ppt.reader import read_powerpoint_snapshot
from app.documents.snapshot import DocumentToolError
from app.infrastructure.paths import PathForbiddenError, ensure_within

PowerPointOperationName = Literal[
    "replace_shape_text",
    "replace_table_cell",
    "format_shape",
    "move_shape",
    "align_shape",
    "distribute_shapes",
    "set_notes",
    "add_slide",
    "duplicate_slide",
    "delete_shape",
    "delete_slide",
    "reorder_slides",
    "set_theme_font",
    "set_theme_colors",
]
PowerPointAlignment = Literal["left", "center", "right"]
PowerPointDistribution = Literal["horizontal", "vertical"]
_ALIGNMENTS = {
    "left": PP_ALIGN.LEFT,
    "center": PP_ALIGN.CENTER,
    "right": PP_ALIGN.RIGHT,
}
_THEME_COLOR_KEYS = frozenset(
    {
        "dk1",
        "lt1",
        "dk2",
        "lt2",
        "accent1",
        "accent2",
        "accent3",
        "accent4",
        "accent5",
        "accent6",
        "hlink",
        "folHlink",
    },
)


class PowerPointEditError(DocumentToolError):
    """Raised when a PPTX operation cannot be completed safely."""


class PowerPointEditOperation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation: PowerPointOperationName
    slide_index: int | None = Field(default=None, ge=0)
    shape_id: int | None = Field(default=None, ge=1)
    text: str | None = None
    table_row: int | None = Field(default=None, ge=0)
    table_column: int | None = Field(default=None, ge=0)
    font_name: str | None = None
    font_color: str | None = Field(default=None, pattern=r"^[0-9A-Fa-f]{6}$")
    font_size_pt: float | None = Field(default=None, gt=0, le=400)
    bold: bool | None = None
    italic: bool | None = None
    alignment: PowerPointAlignment | None = None
    space_before_pt: float | None = Field(default=None, ge=0, le=500)
    space_after_pt: float | None = Field(default=None, ge=0, le=500)
    line_spacing: float | None = Field(default=None, gt=0, le=10)
    left: int | None = Field(default=None, ge=0)
    top: int | None = Field(default=None, ge=0)
    width: int | None = Field(default=None, gt=0)
    height: int | None = Field(default=None, gt=0)
    layout_index: int | None = Field(default=None, ge=0)
    slide_order: list[int] = Field(default_factory=list[int])
    shape_ids: list[int] = Field(default_factory=list[int])
    distribution: PowerPointDistribution | None = None
    theme_colors: dict[str, str] = Field(default_factory=dict[str, str])

    @field_validator("theme_colors")
    @classmethod
    def _theme_colors_are_supported(cls, value: dict[str, str]) -> dict[str, str]:
        invalid_keys = sorted(set(value) - _THEME_COLOR_KEYS)
        if invalid_keys:
            raise ValueError(f"unsupported theme color keys: {invalid_keys}")
        invalid_values = [
            name
            for name, color in value.items()
            if len(color) != 6
            or any(character not in "0123456789abcdefABCDEF" for character in color)
        ]
        if invalid_values:
            raise ValueError(f"invalid theme colors: {invalid_values}")
        return value


class PowerPointEditPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operations: list[PowerPointEditOperation] = Field(min_length=1, max_length=100)


class PowerPointEditResult(BaseModel):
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
        raise PowerPointEditError("PATH_FORBIDDEN", str(exc)) from exc
    if source == output:
        raise PowerPointEditError(
            "OUTPUT_OVERWRITES_SOURCE",
            "PowerPoint output must be a new file",
        )
    if source.suffix.lower() != ".pptx" or output.suffix.lower() != ".pptx":
        raise PowerPointEditError(
            "UNSUPPORTED_FORMAT",
            "PowerPoint edits require .pptx files",
        )
    if not source.is_file():
        raise PowerPointEditError("FILE_NOT_FOUND", "Source PPTX does not exist")
    if output.exists():
        raise PowerPointEditError("OUTPUT_EXISTS", "Output already exists")
    return source, output


def _slide(presentation: Presentation, index: int | None) -> Any:
    if index is None:
        raise PowerPointEditError(
            "INVALID_OPERATION",
            "Operation requires slide_index",
        )
    try:
        return presentation.slides[index]
    except IndexError as exc:
        raise PowerPointEditError(
            "SLIDE_NOT_FOUND",
            f"Slide index is out of range: {index}",
        ) from exc


def _find_shape(shapes: Any, shape_id: int) -> BaseShape | None:
    for shape in shapes:
        if int(shape.shape_id) == shape_id:
            return shape
        if isinstance(shape, GroupShape):
            found = _find_shape(shape.shapes, shape_id)
            if found is not None:
                return found
    return None


def _shape(
    slide: Any,
    shape_id: int | None,
) -> BaseShape:
    if shape_id is None:
        raise PowerPointEditError(
            "INVALID_OPERATION",
            "Operation requires shape_id",
        )
    found = _find_shape(slide.shapes, shape_id)
    if found is None:
        raise PowerPointEditError(
            "SHAPE_NOT_FOUND",
            f"Shape does not exist on slide: {shape_id}",
        )
    return found


def _replace_shape_text(operation: PowerPointEditOperation, slide: Any) -> None:
    if operation.text is None:
        raise PowerPointEditError(
            "INVALID_OPERATION",
            "replace_shape_text requires text",
        )
    shape = _shape(slide, operation.shape_id)
    if not getattr(shape, "has_text_frame", False):
        raise PowerPointEditError(
            "SHAPE_NOT_TEXT",
            "The selected shape has no text frame",
        )
    shape.text_frame.text = operation.text


def _table_cell(shape: BaseShape, operation: PowerPointEditOperation) -> Any:
    if not getattr(shape, "has_table", False):
        raise PowerPointEditError(
            "SHAPE_NOT_TABLE",
            "The selected shape has no table",
        )
    if operation.table_row is None or operation.table_column is None:
        raise PowerPointEditError(
            "INVALID_OPERATION",
            "Table operations require table_row and table_column",
        )
    try:
        return shape.table.cell(operation.table_row, operation.table_column)
    except IndexError as exc:
        raise PowerPointEditError(
            "INVALID_LOCATOR",
            "Table cell is out of range",
        ) from exc


def _replace_table_cell(operation: PowerPointEditOperation, slide: Any) -> None:
    if operation.text is None:
        raise PowerPointEditError(
            "INVALID_OPERATION",
            "replace_table_cell requires text",
        )
    cell = _table_cell(_shape(slide, operation.shape_id), operation)
    cell.text = operation.text


def _text_containers(
    shape: BaseShape,
    operation: PowerPointEditOperation | None = None,
) -> list[Any]:
    if getattr(shape, "has_text_frame", False):
        return [shape.text_frame]
    if getattr(shape, "has_table", False):
        if (
            operation is not None
            and operation.table_row is not None
            and operation.table_column is not None
        ):
            cell = _table_cell(shape, operation)
            return [cell.text_frame]
        return [
            cell.text_frame
            for row in shape.table.rows
            for cell in row.cells
        ]
    return []


def _run_fonts(
    shape: BaseShape,
    operation: PowerPointEditOperation | None = None,
) -> list[Any]:
    text_frames = _text_containers(shape, operation)
    if text_frames:
        return [
            run
            for text_frame in text_frames
            for paragraph in text_frame.paragraphs
            for run in paragraph.runs
        ]
    return []


def _apply_fonts(operation: PowerPointEditOperation, shape: BaseShape) -> None:
    for run in _run_fonts(shape, operation):
        if operation.font_name is not None:
            run.font.name = operation.font_name
        if operation.font_size_pt is not None:
            run.font.size = Pt(operation.font_size_pt)
        if operation.font_color is not None:
            run.font.color.rgb = RGBColor.from_string(operation.font_color.upper())
        if operation.bold is not None:
            run.font.bold = operation.bold
        if operation.italic is not None:
            run.font.italic = operation.italic


def _format_shape(operation: PowerPointEditOperation, slide: Any) -> None:
    shape = _shape(slide, operation.shape_id)
    text_frames = _text_containers(shape, operation)
    if not text_frames:
        raise PowerPointEditError(
            "SHAPE_NOT_TEXT",
            "The selected shape has no editable text",
        )
    _apply_fonts(operation, shape)
    if operation.alignment is not None:
        for text_frame in text_frames:
            for paragraph in text_frame.paragraphs:
                paragraph.alignment = _ALIGNMENTS[operation.alignment]
    for text_frame in text_frames:
        for paragraph in text_frame.paragraphs:
            if operation.space_before_pt is not None:
                paragraph.space_before = Pt(operation.space_before_pt)
            if operation.space_after_pt is not None:
                paragraph.space_after = Pt(operation.space_after_pt)
            if operation.line_spacing is not None:
                paragraph.line_spacing = operation.line_spacing


def _geometry(operation: PowerPointEditOperation) -> dict[str, int]:
    values: dict[str, int] = {}
    for name in ("left", "top", "width", "height"):
        value = getattr(operation, name)
        if value is not None:
            values[name] = int(value)
    if not values:
        raise PowerPointEditError(
            "INVALID_OPERATION",
            "Geometry operation requires at least one dimension",
        )
    return values


def _align_shape(
    operation: PowerPointEditOperation,
    slide: Any,
    presentation: Presentation,
) -> None:
    if operation.alignment is None:
        raise PowerPointEditError(
            "INVALID_OPERATION",
            "align_shape requires alignment",
        )
    shape = _shape(slide, operation.shape_id)
    if operation.alignment == "left":
        shape.left = 0
    elif operation.alignment == "center":
        shape.left = int((presentation.slide_width - shape.width) / 2)
    else:
        shape.left = int(presentation.slide_width - shape.width)


def _distribute_shapes(
    operation: PowerPointEditOperation,
    slide: Any,
) -> None:
    if operation.distribution is None:
        raise PowerPointEditError(
            "INVALID_OPERATION",
            "distribute_shapes requires distribution",
        )
    if len(operation.shape_ids) < 3:
        raise PowerPointEditError(
            "INVALID_OPERATION",
            "distribute_shapes requires at least three shapes",
        )
    shapes = [_shape(slide, shape_id) for shape_id in operation.shape_ids]
    horizontal = operation.distribution == "horizontal"
    ordered = sorted(
        shapes,
        key=lambda shape: (shape.left if horizontal else shape.top),
    )
    start = ordered[0].left if horizontal else ordered[0].top
    end_shape = ordered[-1]
    end = (
        end_shape.left + end_shape.width
        if horizontal
        else end_shape.top + end_shape.height
    )
    total_size = sum(shape.width if horizontal else shape.height for shape in ordered)
    gap = (end - start - total_size) / (len(ordered) - 1)
    cursor = start
    for shape in ordered:
        if horizontal:
            shape.left = int(round(cursor))
            cursor += shape.width + gap
        else:
            shape.top = int(round(cursor))
            cursor += shape.height + gap


def _delete_shape(operation: PowerPointEditOperation, slide: Any) -> None:
    shape = _shape(slide, operation.shape_id)
    element = shape._element
    element.getparent().remove(element)


def _add_slide(
    operation: PowerPointEditOperation,
    presentation: Presentation,
) -> None:
    layout_index = operation.layout_index
    if layout_index is None:
        raise PowerPointEditError(
            "INVALID_OPERATION",
            "add_slide requires layout_index",
        )
    try:
        layout = presentation.slide_layouts[layout_index]
    except IndexError as exc:
        raise PowerPointEditError(
            "LAYOUT_NOT_FOUND",
            "Slide layout index is out of range",
        ) from exc
    added = presentation.slides.add_slide(layout)
    if operation.text:
        if added.shapes.title is not None:
            added.shapes.title.text = operation.text
        else:
            box = added.shapes.add_textbox(500000, 400000, 6000000, 900000)
            box.text_frame.text = operation.text


def _duplicate_slide(
    operation: PowerPointEditOperation,
    presentation: Presentation,
) -> None:
    source = _slide(presentation, operation.slide_index)
    copied = presentation.slides.add_slide(source.slide_layout)
    for shape in list(copied.shapes):
        shape._element.getparent().remove(shape._element)
    source_bg = source.element.cSld.bg
    if source_bg is not None:
        copied.element.cSld.insert(0, deepcopy(source_bg))
    for element in source.shapes._spTree.iterchildren():
        if element.tag in {qn("p:nvGrpSpPr"), qn("p:grpSpPr")}:
            continue
        cloned = deepcopy(element)
        for descendant in cloned.iter():
            for attribute in (qn("r:embed"), qn("r:link"), qn("r:id")):
                relationship_id = descendant.get(attribute)
                if relationship_id is None:
                    continue
                relationship = source.part.rels.get(relationship_id)
                if relationship is None:
                    continue
                if relationship.is_external:
                    new_id = copied.part.relate_to(
                        relationship.target_ref,
                        relationship.reltype,
                        is_external=True,
                    )
                else:
                    new_id = copied.part.relate_to(
                        relationship.target_part,
                        relationship.reltype,
                    )
                descendant.set(attribute, new_id)
        copied.shapes._spTree.append(cloned)
    if source.has_notes_slide and source.notes_slide.notes_text_frame is not None:
        copied.notes_slide.notes_text_frame.text = (
            source.notes_slide.notes_text_frame.text
        )


def _delete_slide(operation: PowerPointEditOperation, presentation: Presentation) -> None:
    slide = _slide(presentation, operation.slide_index)
    slide_id_list = presentation.slides._sldIdLst
    slide_id_element = next(
        element for element in slide_id_list if int(element.id) == int(slide.slide_id)
    )
    presentation.part.drop_rel(slide_id_element.rId)
    slide_id_list.remove(slide_id_element)


def _reorder_slides(
    operation: PowerPointEditOperation,
    presentation: Presentation,
) -> None:
    order = operation.slide_order
    slides = presentation.slides
    if sorted(order) != list(range(len(slides))):
        raise PowerPointEditError(
            "INVALID_OPERATION",
            "slide_order must contain every slide index exactly once",
        )
    slide_id_list = slides._sldIdLst
    elements = list(slide_id_list)
    for element in elements:
        slide_id_list.remove(element)
    for index in order:
        slide_id_list.append(elements[index])


def _set_theme_font(
    operation: PowerPointEditOperation,
    presentation: Presentation,
) -> None:
    if operation.font_name is None:
        raise PowerPointEditError(
            "INVALID_OPERATION",
            "set_theme_font requires font_name",
        )
    theme_parts = set()
    for slide_master in presentation.slide_masters:
        for relationship in slide_master.part.rels.values():
            if relationship.reltype != RT.THEME:
                continue
            part = relationship.target_part
            if str(part.partname) in theme_parts:
                continue
            theme_parts.add(str(part.partname))
            root = etree.fromstring(part.blob)
            namespaces = {
                "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
            }
            for font_group in ("majorFont", "minorFont"):
                for typeface in ("latin", "ea", "cs"):
                    element = root.find(
                        f".//a:{font_group}/a:{typeface}",
                        namespaces,
                    )
                    if element is not None:
                        element.set("typeface", operation.font_name)
            part._blob = etree.tostring(
                root,
                xml_declaration=True,
                encoding="UTF-8",
                standalone=True,
            )
    for slide in presentation.slides:
        for shape in slide.shapes:
            for run in _run_fonts(shape):
                run.font.name = operation.font_name


def _set_theme_colors(
    operation: PowerPointEditOperation,
    presentation: Presentation,
) -> None:
    if not operation.theme_colors:
        raise PowerPointEditError(
            "INVALID_OPERATION",
            "set_theme_colors requires theme_colors",
        )
    theme_parts = set()
    namespace = "http://schemas.openxmlformats.org/drawingml/2006/main"
    namespaces = {"a": namespace}
    for slide_master in presentation.slide_masters:
        for relationship in slide_master.part.rels.values():
            if relationship.reltype != RT.THEME:
                continue
            part = relationship.target_part
            if str(part.partname) in theme_parts:
                continue
            theme_parts.add(str(part.partname))
            root = etree.fromstring(part.blob)
            scheme = root.find(".//a:clrScheme", namespaces)
            if scheme is None:
                continue
            for name, color in operation.theme_colors.items():
                slot = scheme.find(f"a:{name}", namespaces)
                if slot is None:
                    continue
                for child in list(slot):
                    slot.remove(child)
                rgb = etree.SubElement(slot, f"{{{namespace}}}srgbClr")
                rgb.set("val", color.upper())
            part._blob = etree.tostring(
                root,
                xml_declaration=True,
                encoding="UTF-8",
                standalone=True,
            )


def edit_powerpoint_document(
    source_path: str | Path,
    output_path: str | Path,
    *,
    workspace_root: str | Path,
    plan: PowerPointEditPlan,
) -> PowerPointEditResult:
    """Apply validated PPTX operations to a new, re-openable presentation."""
    source, output = _resolve_paths(source_path, output_path, workspace_root)
    source_hash = _sha256(source)
    temporary: Path | None = None
    try:
        presentation = Presentation(str(source))
        for operation in plan.operations:
            if operation.operation == "replace_shape_text":
                _replace_shape_text(
                    operation,
                    _slide(presentation, operation.slide_index),
                )
            elif operation.operation == "replace_table_cell":
                _replace_table_cell(
                    operation,
                    _slide(presentation, operation.slide_index),
                )
            elif operation.operation == "format_shape":
                _format_shape(
                    operation,
                    _slide(presentation, operation.slide_index),
                )
            elif operation.operation == "move_shape":
                shape = _shape(
                    _slide(presentation, operation.slide_index),
                    operation.shape_id,
                )
                for name, value in _geometry(operation).items():
                    setattr(shape, name, value)
            elif operation.operation == "align_shape":
                _align_shape(
                    operation,
                    _slide(presentation, operation.slide_index),
                    presentation,
                )
            elif operation.operation == "distribute_shapes":
                _distribute_shapes(
                    operation,
                    _slide(presentation, operation.slide_index),
                )
            elif operation.operation == "set_notes":
                if operation.text is None:
                    raise PowerPointEditError(
                        "INVALID_OPERATION",
                        "set_notes requires text",
                    )
                _slide(presentation, operation.slide_index).notes_slide.notes_text_frame.text = (
                    operation.text
                )
            elif operation.operation == "add_slide":
                _add_slide(operation, presentation)
            elif operation.operation == "duplicate_slide":
                _duplicate_slide(operation, presentation)
            elif operation.operation == "delete_shape":
                _delete_shape(
                    operation,
                    _slide(presentation, operation.slide_index),
                )
            elif operation.operation == "delete_slide":
                _delete_slide(operation, presentation)
            elif operation.operation == "reorder_slides":
                _reorder_slides(operation, presentation)
            elif operation.operation == "set_theme_font":
                _set_theme_font(operation, presentation)
            elif operation.operation == "set_theme_colors":
                _set_theme_colors(operation, presentation)

        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            prefix=".ppt-edit-",
            suffix=".pptx",
            dir=output.parent,
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
        presentation.save(str(temporary))
        verification = Presentation(str(temporary))
        len(verification.slides)
        os.replace(temporary, output)
        temporary = None
    except PowerPointEditError:
        raise
    except Exception as exc:
        raise PowerPointEditError(
            "PPTX_EDIT_FAILED",
            f"PPTX editing failed: {exc}",
        ) from exc
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()

    if _sha256(source) != source_hash:
        if output.exists():
            output.unlink()
        raise PowerPointEditError(
            "SOURCE_CHANGED",
            "Source PPTX changed during editing",
        )

    snapshot = read_powerpoint_snapshot(output)
    return PowerPointEditResult(
        output_hash=_sha256(output),
        change_count=len(plan.operations),
        warnings=snapshot.warnings,
    )
