# pyright: reportMissingTypeStubs=false, reportAttributeAccessIssue=false, reportOptionalMemberAccess=false, reportGeneralTypeIssues=false, reportArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.oxml import parse_xml
from pptx.oxml.ns import nsdecls

from backend.app.documents.ppt.editor import (
    PowerPointEditOperation,
    PowerPointEditPlan,
    edit_powerpoint_document,
)
from backend.app.documents.ppt.reader import read_powerpoint_snapshot


def _make_presentation(path: Path) -> None:
    presentation = Presentation()
    for index, label in enumerate(("A", "B", "C")):
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        box = slide.shapes.add_textbox(100, 100, 300, 80)
        box.name = f"Marker {label}"
        box.text_frame.text = f"Slide {label}"
        if index == 0:
            slide.notes_slide.notes_text_frame.text = "Old note"
    presentation.save(path)


def test_ppt_edit_changes_text_geometry_picture_notes_order_and_theme(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.pptx"
    output = tmp_path / "edited.pptx"
    image_path = tmp_path / "picture.png"
    _make_presentation(source)
    Image.new("RGB", (120, 80), "blue").save(image_path)
    source_presentation = Presentation(source)
    source_picture = source_presentation.slides[0].shapes.add_picture(
        str(image_path),
        100000,
        1500000,
        width=600000,
        height=400000,
    )
    source_presentation.save(source)
    picture_shape_id = int(source_picture.shape_id)
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    snapshot = read_powerpoint_snapshot(source)
    first_marker = next(block for block in snapshot.blocks if block.text == "Slide A")
    marker_shape_id = int(first_marker.locator["shape_id"])

    result = edit_powerpoint_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=PowerPointEditPlan(
            operations=[
                PowerPointEditOperation(
                    operation="replace_shape_text",
                    slide_index=0,
                    shape_id=marker_shape_id,
                    text="Updated A",
                ),
                PowerPointEditOperation(
                    operation="format_shape",
                    slide_index=0,
                    shape_id=marker_shape_id,
                    font_name="Arial",
                    font_size_pt=24,
                    bold=True,
                    alignment="center",
                    space_before_pt=8,
                    space_after_pt=12,
                    line_spacing=1.2,
                ),
                PowerPointEditOperation(
                    operation="move_shape",
                    slide_index=0,
                    shape_id=marker_shape_id,
                    left=500000,
                    top=600000,
                    width=2500000,
                    height=700000,
                ),
                PowerPointEditOperation(
                    operation="move_shape",
                    slide_index=0,
                    shape_id=picture_shape_id,
                    left=300000,
                    top=1700000,
                    width=800000,
                    height=500000,
                ),
                PowerPointEditOperation(
                    operation="set_notes",
                    slide_index=0,
                    text="Updated note",
                ),
                PowerPointEditOperation(
                    operation="add_slide",
                    layout_index=6,
                    text="Slide D",
                ),
                PowerPointEditOperation(operation="delete_slide", slide_index=2),
                PowerPointEditOperation(
                    operation="reorder_slides",
                    slide_order=[2, 0, 1],
                ),
                PowerPointEditOperation(
                    operation="set_theme_font",
                    font_name="Aptos",
                ),
            ],
        ),
    )

    assert output.is_file()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash
    assert result.change_count == 9
    assert result.warnings == []

    updated = Presentation(output)
    assert len(updated.slides) == 3
    first_texts = [
        shape.text_frame.text
        for shape in updated.slides[0].shapes
        if getattr(shape, "has_text_frame", False)
    ]
    assert "Slide D" in first_texts

    marker = next(
        shape
        for shape in updated.slides[1].shapes
        if getattr(shape, "has_text_frame", False) and shape.text_frame.text == "Updated A"
    )
    assert marker.left == 500000
    assert marker.top == 600000
    assert marker.text_frame.paragraphs[0].alignment is not None
    assert marker.text_frame.paragraphs[0].alignment.name == "CENTER"
    assert marker.text_frame.paragraphs[0].runs[0].font.name == "Aptos"
    assert marker.text_frame.paragraphs[0].runs[0].font.size.pt == 24
    assert marker.text_frame.paragraphs[0].space_before.pt == 8
    assert marker.text_frame.paragraphs[0].space_after.pt == 12
    assert marker.text_frame.paragraphs[0].line_spacing == 1.2
    assert updated.slides[1].has_notes_slide
    assert updated.slides[1].notes_slide.notes_text_frame.text == "Updated note"
    assert len([shape for shape in updated.slides[1].shapes if shape.shape_type == 13]) == 1
    with zipfile.ZipFile(output) as package:
        theme_xml = b"".join(
            package.read(name)
            for name in package.namelist()
            if name.startswith("ppt/theme/theme") and name.endswith(".xml")
        ).decode()
    assert 'typeface="Aptos"' in theme_xml


def test_ppt_edit_preserves_complex_objects_and_returns_warnings(
    tmp_path: Path,
) -> None:
    source = tmp_path / "complex.pptx"
    output = tmp_path / "complex-edited.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    box = slide.shapes.add_textbox(100, 100, 300, 80)
    box.text_frame.text = "Before"
    slide.element.append(parse_xml(f"<p:timing {nsdecls('p')}></p:timing>"))
    slide.element.append(
        parse_xml(
            "<dgm:relIds "
            'xmlns:dgm="http://schemas.openxmlformats.org/drawingml/2006/diagram" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'r:dm="rId1" r:lo="rId2" r:qs="rId3" r:cs="rId4"/>',
        ),
    )
    presentation.save(source)

    result = edit_powerpoint_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=PowerPointEditPlan(
            operations=[
                PowerPointEditOperation(
                    operation="replace_shape_text",
                    slide_index=0,
                    shape_id=int(box.shape_id),
                    text="After",
                ),
            ],
        ),
    )

    assert result.warnings == [
        "PPTX_ANIMATION_UNVERIFIED",
        "PPTX_SMARTART_UNVERIFIED",
    ]
    updated = Presentation(output)
    assert "<p:timing" in updated.slides[0].element.xml
    assert "dgm:" in updated.slides[0].element.xml


def test_ppt_format_applies_an_explicit_font_color(tmp_path: Path) -> None:
    source = tmp_path / "source.pptx"
    output = tmp_path / "colored.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    title = slide.shapes.add_textbox(100, 100, 300, 80)
    title.text_frame.text = "Quarterly report"
    presentation.save(source)

    edit_powerpoint_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=PowerPointEditPlan(
            operations=[
                PowerPointEditOperation(
                    operation="format_shape",
                    slide_index=0,
                    shape_id=int(title.shape_id),
                    font_color="FFFFFF",
                ),
            ],
        ),
    )

    updated = Presentation(output)
    run = updated.slides[0].shapes[0].text_frame.paragraphs[0].runs[0]
    assert run.font.color.rgb == RGBColor(0xFF, 0xFF, 0xFF)


def test_ppt_replaces_and_formats_a_table_cell(tmp_path: Path) -> None:
    source = tmp_path / "table.pptx"
    output = tmp_path / "table-edited.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    table_shape = slide.shapes.add_table(2, 2, 100, 100, 600, 300)
    table_shape.table.cell(0, 0).text = "Before"
    presentation.save(source)

    edit_powerpoint_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=PowerPointEditPlan(
            operations=[
                PowerPointEditOperation(
                    operation="replace_table_cell",
                    slide_index=0,
                    shape_id=int(table_shape.shape_id),
                    table_row=0,
                    table_column=0,
                    text="After",
                ),
                PowerPointEditOperation(
                    operation="format_shape",
                    slide_index=0,
                    shape_id=int(table_shape.shape_id),
                    table_row=0,
                    table_column=0,
                    font_name="Arial",
                    font_size_pt=20,
                    font_color="00FF00",
                    bold=True,
                ),
            ],
        ),
    )

    updated = Presentation(output)
    cell = updated.slides[0].shapes[0].table.cell(0, 0)
    run = cell.text_frame.paragraphs[0].runs[0]
    assert cell.text == "After"
    assert run.font.name == "Arial"
    assert run.font.size.pt == 20
    assert run.font.bold is True
    assert run.font.color.rgb == RGBColor(0x00, 0xFF, 0x00)


def test_ppt_duplicates_a_slide_and_copies_picture_relationships(
    tmp_path: Path,
) -> None:
    source = tmp_path / "duplicate-source.pptx"
    output = tmp_path / "duplicate-output.pptx"
    image = tmp_path / "picture.png"
    Image.new("RGB", (40, 40), "red").save(image)
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    box = slide.shapes.add_textbox(100, 100, 500, 100)
    box.text_frame.text = "Original"
    slide.shapes.add_picture(str(image), 100, 300, width=400, height=400)
    presentation.save(source)

    edit_powerpoint_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=PowerPointEditPlan(
            operations=[
                PowerPointEditOperation(
                    operation="duplicate_slide",
                    slide_index=0,
                ),
            ],
        ),
    )

    updated = Presentation(output)
    assert len(updated.slides) == 2
    copied = updated.slides[1]
    assert any(
        getattr(shape, "has_text_frame", False)
        and shape.text_frame.text == "Original"
        for shape in copied.shapes
    )
    assert sum(shape.shape_type == 13 for shape in copied.shapes) == 1


def test_ppt_distributes_three_shapes_with_equal_horizontal_gaps(
    tmp_path: Path,
) -> None:
    source = tmp_path / "distribute-source.pptx"
    output = tmp_path / "distribute-output.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    shapes = [
        slide.shapes.add_textbox(left, 100, 100, 100)
        for left in (0, 300_000, 2_000_000)
    ]
    for index, shape in enumerate(shapes):
        shape.text_frame.text = f"Shape {index}"
    presentation.save(source)

    edit_powerpoint_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=PowerPointEditPlan(
            operations=[
                PowerPointEditOperation(
                    operation="distribute_shapes",
                    slide_index=0,
                    shape_ids=[int(shape.shape_id) for shape in shapes],
                    distribution="horizontal",
                ),
            ],
        ),
    )

    updated = Presentation(output)
    ordered = sorted(updated.slides[0].shapes, key=lambda shape: shape.left)
    first_gap = ordered[1].left - ordered[0].left - ordered[0].width
    second_gap = ordered[2].left - ordered[1].left - ordered[1].width
    assert abs(first_gap - second_gap) <= 1


def test_ppt_updates_theme_accent_colors(tmp_path: Path) -> None:
    source = tmp_path / "theme-source.pptx"
    output = tmp_path / "theme-output.pptx"
    presentation = Presentation()
    presentation.slides.add_slide(presentation.slide_layouts[6])
    presentation.save(source)

    edit_powerpoint_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=PowerPointEditPlan(
            operations=[
                PowerPointEditOperation(
                    operation="set_theme_colors",
                    theme_colors={"accent1": "112233", "accent2": "ABCDEF"},
                ),
            ],
        ),
    )

    with zipfile.ZipFile(output) as package:
        theme_xml = b"".join(
            package.read(name)
            for name in package.namelist()
            if name.startswith("ppt/theme/theme") and name.endswith(".xml")
        ).decode()
    assert 'val="112233"' in theme_xml
    assert 'val="ABCDEF"' in theme_xml
