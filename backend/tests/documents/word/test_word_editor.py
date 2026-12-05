# pyright: reportMissingTypeStubs=false, reportAttributeAccessIssue=false, reportOptionalMemberAccess=false, reportGeneralTypeIssues=false, reportArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

import pytest
from docx import Document
from docx.shared import Pt, RGBColor
from PIL import Image
from pydantic import ValidationError

from backend.app.documents.word.editor import (
    WordEditError,
    WordEditOperation,
    WordEditPlan,
    edit_word_document,
    format_word_document,
)
from backend.app.documents.word.reader import read_word_snapshot


def _make_docx(path: Path) -> None:
    image_path = path.parent / "source-image.png"
    Image.new("RGB", (60, 30), "white").save(image_path)
    document = Document()
    section = document.sections[0]
    section.header.paragraphs[0].text = "Old header"
    document.add_heading("Keep heading", level=1)
    paragraph = document.add_paragraph("Old body")
    paragraph.add_run(" second run")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "left"
    table.cell(0, 1).text = "right"
    document.add_paragraph().add_run().add_picture(str(image_path))
    document.save(path)


def test_word_edit_formats_text_and_table_cells_in_a_new_file(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.docx"
    output = tmp_path / "edited.docx"
    _make_docx(source)
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()

    result = edit_word_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=WordEditPlan(
            operations=[
                WordEditOperation(
                    operation="replace_paragraph",
                    locator={"part": "body", "paragraph_index": 1},
                    text="New body",
                ),
                WordEditOperation(
                    operation="format_paragraph",
                    locator={"part": "body", "paragraph_index": 1},
                    font_name="SimSun",
                    font_size_pt=12,
                    bold=True,
                    alignment="center",
                    line_spacing=1.5,
                    space_before_pt=6,
                    space_after_pt=8,
                ),
                WordEditOperation(
                    operation="replace_cell",
                    locator={
                        "part": "body",
                        "table_index": 0,
                        "row": 0,
                        "column": 1,
                    },
                    text="safe",
                ),
                WordEditOperation(
                    operation="set_margins",
                    section_index=0,
                    margins_pt={"top": 36, "right": 42, "bottom": 48, "left": 54},
                ),
                WordEditOperation(
                    operation="replace_paragraph",
                    locator={"part": "header", "section_index": 0, "paragraph_index": 0},
                    text="New header",
                ),
            ],
        ),
    )

    assert output.is_file()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash
    assert result.output_hash == hashlib.sha256(output.read_bytes()).hexdigest()
    assert result.change_count == 5
    assert result.warnings == ["DOCX_UNSUPPORTED_OBJECT"]

    edited = Document(output)
    body = edited.paragraphs[1]
    assert body.text == "New body"
    assert body.alignment is not None and body.alignment.name == "CENTER"
    assert body.paragraph_format.line_spacing == 1.5
    assert body.paragraph_format.space_before == Pt(6)
    assert body.paragraph_format.space_after == Pt(8)
    assert body.runs[0].bold is True
    assert body.runs[0].font.name == "SimSun"
    assert body.runs[0].font.size == Pt(12)
    assert edited.tables[0].cell(0, 1).text == "safe"
    assert edited.sections[0].top_margin == Pt(36)
    assert edited.sections[0].header.paragraphs[0].text == "New header"
    assert len(edited.inline_shapes) == 1

    snapshot = read_word_snapshot(output)
    assert snapshot.blocks[1].text == "New body"
    assert snapshot.tables[0].rows[0][1] == "safe"


def test_word_edit_rejects_source_overwrite_and_paths_outside_workspace(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.docx"
    _make_docx(source)
    plan = WordEditPlan(
        operations=[
            WordEditOperation(
                operation="replace_paragraph",
                locator={"part": "body", "paragraph_index": 1},
                text="changed",
            ),
        ],
    )

    with pytest.raises(WordEditError):
        edit_word_document(source, source, workspace_root=tmp_path, plan=plan)
    with pytest.raises(WordEditError):
        edit_word_document(
            source,
            tmp_path.parent / "outside.docx",
            workspace_root=tmp_path,
            plan=plan,
        )


@pytest.mark.parametrize(
    "operation",
    [
        {
            "operation": "replace_paragraph",
            "locator": {"part": "body", "paragraph_index": -1},
            "text": "changed",
        },
        {
            "operation": "replace_paragraph",
            "locator": {
                "part": "header",
                "section_index": -1,
                "paragraph_index": 0,
            },
            "text": "changed",
        },
        {
            "operation": "replace_cell",
            "locator": {
                "part": "body",
                "table_index": -1,
                "row": 0,
                "column": 0,
            },
            "text": "changed",
        },
        {
            "operation": "replace_cell",
            "locator": {
                "part": "body",
                "table_index": 0,
                "row": -1,
                "column": 0,
            },
            "text": "changed",
        },
        {
            "operation": "replace_cell",
            "locator": {
                "part": "body",
                "table_index": 0,
                "row": 0,
                "column": -1,
            },
            "text": "changed",
        },
        {
            "operation": "set_margins",
            "section_index": -1,
            "margins_pt": {"top": 36},
        },
    ],
)
def test_word_edit_rejects_negative_locator_indices(
    operation: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        WordEditOperation.model_validate(operation)


@pytest.mark.parametrize(
    "plan",
    [
        WordEditPlan(
            operations=[
                WordEditOperation(
                    operation="replace_paragraph",
                    locator={"part": "body", "paragraph_index": 99},
                    text="changed",
                ),
            ],
        ),
        WordEditPlan(
            operations=[
                WordEditOperation(
                    operation="replace_paragraph",
                    locator={
                        "part": "header",
                        "section_index": 99,
                        "paragraph_index": 0,
                    },
                    text="changed",
                ),
            ],
        ),
        WordEditPlan(
            operations=[
                WordEditOperation(
                    operation="replace_cell",
                    locator={
                        "part": "body",
                        "table_index": 99,
                        "row": 0,
                        "column": 0,
                    },
                    text="changed",
                ),
            ],
        ),
        WordEditPlan(
            operations=[
                WordEditOperation(
                    operation="replace_cell",
                    locator={
                        "part": "body",
                        "table_index": 0,
                        "row": 99,
                        "column": 0,
                    },
                    text="changed",
                ),
            ],
        ),
        WordEditPlan(
            operations=[
                WordEditOperation(
                    operation="replace_cell",
                    locator={
                        "part": "body",
                        "table_index": 0,
                        "row": 0,
                        "column": 99,
                    },
                    text="changed",
                ),
            ],
        ),
        WordEditPlan(
            operations=[
                WordEditOperation(
                    operation="set_margins",
                    section_index=99,
                    margins_pt={"top": 36},
                ),
            ],
        ),
    ],
)
def test_word_edit_out_of_range_locator_fails_without_output(
    tmp_path: Path,
    plan: WordEditPlan,
) -> None:
    source = tmp_path / "source.docx"
    output = tmp_path / "edited.docx"
    _make_docx(source)

    with pytest.raises(WordEditError) as excinfo:
        edit_word_document(
            source,
            output,
            workspace_root=tmp_path,
            plan=plan,
        )

    assert excinfo.value.code == "INVALID_LOCATOR"
    assert not output.exists()


def test_word_format_refreshes_fields_and_toc_through_injected_com_gate(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.docx"
    output = tmp_path / "formatted.docx"
    _make_docx(source)
    calls: list[tuple[Path, Path, Path]] = []

    class FakeGate:
        def update_word_fields(
            self,
            source_path: str | Path,
            output_path: str | Path,
            workspace_root: str | Path,
        ) -> Path:
            source = Path(source_path)
            destination = Path(output_path)
            root = Path(workspace_root)
            calls.append((source, destination, root))
            shutil.copy2(source, destination)
            return destination

    result = format_word_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=WordEditPlan(
            operations=[
                WordEditOperation(
                    operation="format_paragraph",
                    locator={"part": "body", "paragraph_index": 1},
                    font_name="SimSun",
                    font_size_pt=12,
                ),
            ],
        ),
        office_gate=FakeGate(),
    )

    assert result.change_count == 1
    assert len(calls) == 1
    assert calls[0][1] == output
    assert output.is_file()


def test_word_format_applies_color_indentation_and_page_break(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.docx"
    output = tmp_path / "formatted.docx"
    _make_docx(source)

    edit_word_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=WordEditPlan(
            operations=[
                WordEditOperation(
                    operation="format_paragraph",
                    locator={"part": "body", "paragraph_index": 1},
                    font_color="FF0000",
                    first_line_indent_pt=18,
                    left_indent_pt=24,
                    right_indent_pt=12,
                    page_break_before=True,
                ),
            ],
        ),
    )

    edited = Document(output)
    paragraph = edited.paragraphs[1]
    assert paragraph.paragraph_format.first_line_indent == Pt(18)
    assert paragraph.paragraph_format.left_indent == Pt(24)
    assert paragraph.paragraph_format.right_indent == Pt(12)
    assert paragraph.paragraph_format.page_break_before is True
    assert all(
        run.font.color.rgb == RGBColor(0xFF, 0x00, 0x00)
        for run in paragraph.runs
    )


def test_word_inserts_and_deletes_paragraphs_without_touching_other_text(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.docx"
    output = tmp_path / "paragraphs.docx"
    _make_docx(source)

    edit_word_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=WordEditPlan(
            operations=[
                WordEditOperation(
                    operation="insert_paragraph",
                    locator={"part": "body", "paragraph_index": 1},
                    text="Inserted paragraph",
                ),
                WordEditOperation(
                    operation="delete_paragraph",
                    locator={"part": "body", "paragraph_index": 2},
                ),
            ],
        ),
    )

    edited = Document(output)
    assert [paragraph.text for paragraph in edited.paragraphs[:3]] == [
        "Keep heading",
        "Inserted paragraph",
        "",
    ]
    assert "Old body second run" not in "\n".join(
        paragraph.text for paragraph in edited.paragraphs
    )


def test_word_inserts_and_deletes_table_rows(tmp_path: Path) -> None:
    source = tmp_path / "source.docx"
    output = tmp_path / "table-rows.docx"
    _make_docx(source)

    edit_word_document(
        source,
        output,
        workspace_root=tmp_path,
        plan=WordEditPlan(
            operations=[
                WordEditOperation(
                    operation="insert_table_row",
                    locator={
                        "part": "body",
                        "table_index": 0,
                        "row": 0,
                    },
                    row_values=["new left", "new right"],
                ),
                WordEditOperation(
                    operation="delete_table_row",
                    locator={
                        "part": "body",
                        "table_index": 0,
                        "row": 1,
                    },
                ),
            ],
        ),
    )

    edited = Document(output)
    table = edited.tables[0]
    assert len(table.rows) == 1
    assert [cell.text for cell in table.rows[0].cells] == [
        "new left",
        "new right",
    ]
