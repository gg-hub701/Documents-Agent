# pyright: basic

import hashlib
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import pytest
from app.api.schemas.uploads import SupportedFormat
from app.templates.models import TemplateMarkerKind
from app.templates.parser import inspect_template
from docx import Document
from openpyxl import Workbook
from pptx import Presentation
from pptx.util import Inches


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_docx_template_parses_split_runs_and_all_marker_kinds(tmp_path: Path) -> None:
    source = tmp_path / 'template.docx'
    document = Document()
    paragraph = document.add_paragraph()
    paragraph.add_run('Hello {{cus')
    paragraph.add_run('tomer}} {{image:logo}}')
    paragraph.add_run(' {{#if show_note}}note{{/if}} {{#each items}}item{{/each}}')
    document.save(str(source))
    before = _sha256(source)

    manifest = inspect_template(source, tmp_path)

    assert manifest.format is SupportedFormat.DOCX
    assert manifest.content_hash == before
    assert _sha256(source) == before
    assert set(manifest.marker_counts) == {
        TemplateMarkerKind.FIELD.value,
        TemplateMarkerKind.REPEAT.value,
        TemplateMarkerKind.OPTIONAL.value,
        TemplateMarkerKind.IMAGE.value,
    }
    field = next(marker for marker in manifest.markers if marker.name == 'customer')
    assert field.locator.paragraph_index == 0
    assert field.locator.run_start == 0
    assert field.locator.run_end == 1
    assert field.id in {marker.id for marker in manifest.markers}


def test_xlsx_template_uses_cell_and_full_row_locators(tmp_path: Path) -> None:
    source = tmp_path / 'template.xlsx'
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = 'Report'
    sheet['A1'] = '{{#each items}}'
    sheet['A2'] = '{{name}}'
    sheet['B2'] = '{{amount}}'
    sheet['A3'] = '{{/each}}'
    workbook.save(source)

    manifest = inspect_template(source, tmp_path)

    repeat = [marker for marker in manifest.markers if marker.kind is TemplateMarkerKind.REPEAT]
    assert [(marker.locator.row_number, marker.role) for marker in repeat] == [
        (1, 'start'),
        (3, 'end'),
    ]
    assert all(marker.locator.sheet_name == 'Report' for marker in repeat)
    assert all(marker.unit == 'worksheet_row' for marker in repeat)
    assert repeat[0].locator.unit_start_row == 1
    assert repeat[0].locator.unit_end_row == 3


def test_xlsx_template_uses_explicit_format_for_extensionless_storage(
    tmp_path: Path,
) -> None:
    source = tmp_path / 'template.bin'
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet['A1'] = '{{name}}'
    workbook.save(source)

    manifest = inspect_template(
        source,
        tmp_path,
        template_format=SupportedFormat.XLSX,
    )

    assert manifest.format is SupportedFormat.XLSX
    assert [marker.name for marker in manifest.markers] == ['name']


def test_pptx_template_records_slide_shape_and_external_relationship(
    tmp_path: Path,
) -> None:
    source = tmp_path / 'template.pptx'
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    shape = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))
    shape.text_frame.text = '{{title}} {{#if featured}}featured{{/if}}'
    presentation.save(str(source))
    _add_external_relationship(source, 'ppt/slides/_rels/slide1.xml.rels')

    manifest = inspect_template(source, tmp_path)

    field = next(marker for marker in manifest.markers if marker.name == 'title')
    assert field.locator.slide_index == 0
    assert field.locator.shape_id == shape.shape_id
    assert manifest.relationships[0].target_mode == 'External'
    assert manifest.relationships[0].target == 'https://example.invalid/template'


def test_inspect_template_rejects_paths_outside_workspace(tmp_path: Path) -> None:
    source = tmp_path / 'template.docx'
    Document().save(str(source))
    outside = tmp_path.parent / 'outside-workspace'

    with pytest.raises(ValueError, match='outside workspace'):
        inspect_template(source, outside)


def _add_external_relationship(path: Path, relationship_part: str) -> None:
    temporary = path.with_suffix('.rewrite.pptx')
    namespace = 'http://schemas.openxmlformats.org/package/2006/relationships'
    with zipfile.ZipFile(path, 'r') as source_zip, zipfile.ZipFile(
        temporary,
        'w',
        compression=zipfile.ZIP_DEFLATED,
    ) as target_zip:
        for item in source_zip.infolist():
            data = source_zip.read(item.filename)
            if item.filename == relationship_part:
                root = ElementTree.fromstring(data)
                ElementTree.SubElement(
                    root,
                    f'{{{namespace}}}Relationship',
                    {
                        'Id': 'rIdExternal',
                        'Type': (
                            'http://schemas.openxmlformats.org/officeDocument/2006/'
                            'relationships/hyperlink'
                        ),
                        'Target': 'https://example.invalid/template',
                        'TargetMode': 'External',
                    },
                )
                data = ElementTree.tostring(root, encoding='utf-8', xml_declaration=True)
            target_zip.writestr(item, data)
    temporary.replace(path)
