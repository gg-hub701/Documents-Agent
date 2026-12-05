# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportAttributeAccessIssue=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false

from __future__ import annotations

import hashlib
import re
import zipfile
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
from openpyxl import load_workbook
from pptx import Presentation
from pptx.shapes.base import BaseShape
from pptx.shapes.group import GroupShape

from app.api.schemas.uploads import SupportedFormat
from app.infrastructure.paths import PathForbiddenError, ensure_within
from app.templates.models import (
    MarkerRole,
    TemplateLocator,
    TemplateManifest,
    TemplateMarker,
    TemplateMarkerKind,
    TemplateRelationship,
    TemplateSyntaxIssue,
)

_TEMPLATE_FORMATS = {SupportedFormat.DOCX, SupportedFormat.XLSX, SupportedFormat.PPTX}
_FIELD_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_.-]*')
_MAX_XLSX_CELLS = 50_000
_RELATIONSHIP_NS = 'http://schemas.openxmlformats.org/package/2006/relationships'


def inspect_template(
    path: str | Path,
    workspace_root: str | Path,
    *,
    template_format: SupportedFormat | None = None,
) -> TemplateManifest:
    root = Path(workspace_root)
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        source = ensure_within(root, candidate)
    except PathForbiddenError as exc:
        raise ValueError('template path is outside workspace') from exc
    if not source.is_file():
        raise FileNotFoundError(source)
    resolved_format = template_format or _format_from_path(source)
    if resolved_format not in _TEMPLATE_FORMATS:
        raise ValueError(f'unsupported template format: {resolved_format.value}')

    hash_before = _sha256(source)
    if resolved_format is SupportedFormat.DOCX:
        markers, issues = _scan_docx(source)
    elif resolved_format is SupportedFormat.XLSX:
        markers, issues = _scan_xlsx(source)
    else:
        markers, issues = _scan_pptx(source)
    relationships = _read_external_relationships(source)
    if _sha256(source) != hash_before:
        raise RuntimeError('template changed during inspection')
    return _finalize_manifest(resolved_format, hash_before, markers, issues, relationships)


def _scan_text_markers(
    text: str,
    *,
    base_locator: TemplateLocator,
    unit: str,
    run_ends: tuple[int, ...] = (),
) -> tuple[list[TemplateMarker], list[TemplateSyntaxIssue]]:
    markers: list[TemplateMarker] = []
    issues: list[TemplateSyntaxIssue] = []
    cursor = 0
    while True:
        start = text.find('{{', cursor)
        if start < 0:
            break
        end = text.find('}}', start + 2)
        if end < 0:
            issues.append(
                TemplateSyntaxIssue(
                    code='TEMPLATE_MARKER_UNCLOSED',
                    raw=text[start : start + 80],
                    locator=_span_locator(base_locator, start, len(text), run_ends),
                )
            )
            break
        raw = text[start : end + 2]
        parsed = _parse_marker(raw)
        if parsed is None:
            issues.append(
                TemplateSyntaxIssue(
                    code='TEMPLATE_EXPRESSION_UNSUPPORTED',
                    raw=raw,
                    locator=_span_locator(base_locator, start, end + 2, run_ends),
                )
            )
        else:
            kind, name, role = parsed
            markers.append(
                TemplateMarker(
                    id='',
                    kind=kind,
                    name=name,
                    raw=raw,
                    role=role,
                    locator=_span_locator(base_locator, start, end + 2, run_ends),
                    unit=unit,
                )
            )
        cursor = end + 2
    return markers, issues


def _parse_marker(raw: str) -> tuple[TemplateMarkerKind, str, MarkerRole] | None:
    if not (raw.startswith('{{') and raw.endswith('}}')):
        return None
    body = raw[2:-2].strip()
    if body == '/each':
        return TemplateMarkerKind.REPEAT, '', 'end'
    if body == '/if':
        return TemplateMarkerKind.OPTIONAL, '', 'end'
    if body.startswith('#each '):
        name = body[6:].strip()
        if _FIELD_NAME.fullmatch(name):
            return TemplateMarkerKind.REPEAT, name, 'start'
        return None
    if body.startswith('#if '):
        name = body[4:].strip()
        if _FIELD_NAME.fullmatch(name):
            return TemplateMarkerKind.OPTIONAL, name, 'start'
        return None
    if body.startswith('image:'):
        name = body[6:].strip()
        if _FIELD_NAME.fullmatch(name):
            return TemplateMarkerKind.IMAGE, name, 'value'
        return None
    if _FIELD_NAME.fullmatch(body):
        return TemplateMarkerKind.FIELD, body, 'value'
    return None


def _span_locator(
    base: TemplateLocator,
    start: int,
    end: int,
    run_ends: tuple[int, ...],
) -> TemplateLocator:
    run_start, run_end = _run_span(start, end, run_ends)
    return replace(
        base,
        char_start=start,
        char_end=end,
        run_start=run_start,
        run_end=run_end,
    )


def _run_span(start: int, end: int, run_ends: tuple[int, ...]) -> tuple[int | None, int | None]:
    if not run_ends:
        return None, None
    start_run = next((index for index, limit in enumerate(run_ends) if start < limit), None)
    end_run = next(
        (index for index, limit in enumerate(run_ends) if end <= limit),
        len(run_ends) - 1,
    )
    return start_run, end_run


def _scan_docx(path: Path) -> tuple[list[TemplateMarker], list[TemplateSyntaxIssue]]:
    document = Document(str(path))
    markers: list[TemplateMarker] = []
    issues: list[TemplateSyntaxIssue] = []
    for paragraph_index, paragraph in enumerate(document.paragraphs):
        found, problems = _scan_docx_paragraph(
            paragraph,
            TemplateLocator(part='body', paragraph_index=paragraph_index),
            unit='docx_paragraph',
        )
        markers.extend(found)
        issues.extend(problems)

    table_cursor = [0]
    for table in document.tables:
        _scan_docx_table(table, table_cursor, markers, issues)

    for section_index, section in enumerate(document.sections):
        for part_name, part in (('header', section.header), ('footer', section.footer)):
            for paragraph_index, paragraph in enumerate(part.paragraphs):
                found, problems = _scan_docx_paragraph(
                    paragraph,
                    TemplateLocator(
                        part=part_name,
                        paragraph_index=paragraph_index,
                        table_index=section_index,
                    ),
                    unit=f'docx_{part_name}_paragraph',
                )
                markers.extend(found)
                issues.extend(problems)
    return markers, issues


def _scan_docx_table(
    table: Table,
    table_cursor: list[int],
    markers: list[TemplateMarker],
    issues: list[TemplateSyntaxIssue],
) -> None:
    table_index = table_cursor[0]
    table_cursor[0] += 1
    for row_index, row in enumerate(table.rows):
        for cell_index, cell in enumerate(row.cells):
            for paragraph_index, paragraph in enumerate(cell.paragraphs):
                found, problems = _scan_docx_paragraph(
                    paragraph,
                    TemplateLocator(
                        part='table',
                        paragraph_index=paragraph_index,
                        table_index=table_index,
                        row_index=row_index,
                        cell_index=cell_index,
                    ),
                    unit='docx_table_cell',
                )
                markers.extend(found)
                issues.extend(problems)
            for nested in cell.tables:
                _scan_docx_table(nested, table_cursor, markers, issues)


def _scan_docx_paragraph(
    paragraph: Paragraph,
    locator: TemplateLocator,
    *,
    unit: str,
) -> tuple[list[TemplateMarker], list[TemplateSyntaxIssue]]:
    text = paragraph.text
    run_ends: list[int] = []
    cursor = 0
    for run in paragraph.runs:
        cursor += len(run.text)
        run_ends.append(cursor)
    return _scan_text_markers(
        text,
        base_locator=locator,
        unit=unit,
        run_ends=tuple(run_ends),
    )


def _scan_xlsx(path: Path) -> tuple[list[TemplateMarker], list[TemplateSyntaxIssue]]:
    markers: list[TemplateMarker] = []
    issues: list[TemplateSyntaxIssue] = []
    cell_count = 0
    with path.open('rb') as source:
        workbook = load_workbook(source, data_only=False, read_only=True)
        try:
            for worksheet in workbook.worksheets:
                for row in worksheet.iter_rows():
                    for cell in row:
                        cell_count += 1
                        if cell_count > _MAX_XLSX_CELLS:
                            raise ValueError('XLSX template exceeds the inspection cell limit')
                        value = cell.value
                        if not isinstance(value, str) or '{{' not in value:
                            continue
                        found, problems = _scan_text_markers(
                            value,
                            base_locator=TemplateLocator(
                                part='worksheet',
                                sheet_name=worksheet.title,
                                row_number=cell.row,
                                column_number=cell.column,
                            ),
                            unit='worksheet_row',
                        )
                        markers.extend(found)
                        issues.extend(problems)
        finally:
            workbook.close()
    _apply_row_unit_bounds(markers)
    return markers, issues


def _apply_row_unit_bounds(markers: list[TemplateMarker]) -> None:
    stacks: dict[tuple[str, TemplateMarkerKind], list[int]] = {}
    for index, marker in enumerate(markers):
        if marker.kind not in {TemplateMarkerKind.REPEAT, TemplateMarkerKind.OPTIONAL}:
            continue
        sheet = marker.locator.sheet_name or ''
        key = (sheet, marker.kind)
        if marker.role == 'start':
            stacks.setdefault(key, []).append(index)
        elif marker.role == 'end' and stacks.get(key):
            start_index = stacks[key].pop()
            start_row = markers[start_index].locator.row_number
            end_row = marker.locator.row_number
            if start_row is None or end_row is None:
                continue
            markers[start_index] = replace(
                markers[start_index],
                locator=replace(
                    markers[start_index].locator,
                    unit_start_row=start_row,
                    unit_end_row=end_row,
                ),
            )
            markers[index] = replace(
                marker,
                locator=replace(
                    marker.locator,
                    unit_start_row=start_row,
                    unit_end_row=end_row,
                ),
            )


def _scan_pptx(path: Path) -> tuple[list[TemplateMarker], list[TemplateSyntaxIssue]]:
    presentation = Presentation(str(path))
    markers: list[TemplateMarker] = []
    issues: list[TemplateSyntaxIssue] = []
    for slide_index, slide in enumerate(presentation.slides):
        for shape, shape_path in _iter_shapes(slide.shapes):
            if not bool(getattr(shape, 'has_text_frame', False)):
                continue
            for paragraph_index, paragraph in enumerate(shape.text_frame.paragraphs):
                text = paragraph.text
                if '{{' not in text:
                    continue
                found, problems = _scan_text_markers(
                    text,
                    base_locator=TemplateLocator(
                        part='slide',
                        paragraph_index=paragraph_index,
                        slide_index=slide_index,
                        slide_number=slide_index + 1,
                        shape_id=int(shape.shape_id),
                        shape_name=shape.name,
                        shape_path=shape_path,
                    ),
                    unit='slide_shape',
                )
                markers.extend(found)
                issues.extend(problems)
    return markers, issues


def _iter_shapes(
    shapes: Any,
    path: tuple[int, ...] = (),
) -> Iterator[tuple[BaseShape, tuple[int, ...]]]:
    for index, shape in enumerate(shapes):
        current_path = (*path, index)
        yield shape, current_path
        if isinstance(shape, GroupShape):
            yield from _iter_shapes(shape.shapes, current_path)


def _read_external_relationships(path: Path) -> tuple[TemplateRelationship, ...]:
    relationships: list[TemplateRelationship] = []
    relationship_tag = f'{{{_RELATIONSHIP_NS}}}Relationship'
    with zipfile.ZipFile(path, 'r') as archive:
        for part in sorted(archive.namelist()):
            if not part.endswith('.rels'):
                continue
            root = ElementTree.fromstring(archive.read(part))
            for element in root.findall(relationship_tag):
                target_mode = element.attrib.get('TargetMode', '')
                if target_mode != 'External':
                    continue
                relationships.append(
                    TemplateRelationship(
                        part=part,
                        relationship_id=element.attrib.get('Id', ''),
                        relationship_type=element.attrib.get('Type', ''),
                        target=element.attrib.get('Target', ''),
                        target_mode=target_mode,
                    )
                )
    return tuple(sorted(relationships, key=lambda item: (item.part, item.relationship_id)))


def _finalize_manifest(
    template_format: SupportedFormat,
    content_hash: str,
    markers: list[TemplateMarker],
    issues: list[TemplateSyntaxIssue],
    relationships: tuple[TemplateRelationship, ...],
) -> TemplateManifest:
    ordered = sorted(markers, key=lambda marker: _marker_sort_key(marker))
    occurrence: dict[tuple[TemplateMarkerKind, str], int] = {}
    finalized: list[TemplateMarker] = []
    for marker in ordered:
        key = (marker.kind, marker.name)
        occurrence[key] = occurrence.get(key, 0) + 1
        finalized.append(
            replace(
                marker,
                id=(
                    f'{template_format.value}:{marker.kind.value}:'
                    f'{marker.name or marker.role}:{occurrence[key]}'
                ),
            )
        )
    counts: dict[str, int] = {}
    for marker in finalized:
        counts[marker.kind.value] = counts.get(marker.kind.value, 0) + 1
    ordered_issues = tuple(sorted(issues, key=lambda issue: _locator_sort_key(issue.locator)))
    warnings = tuple(sorted({issue.code for issue in ordered_issues}))
    return TemplateManifest(
        format=template_format,
        content_hash=content_hash,
        markers=tuple(finalized),
        marker_counts=dict(sorted(counts.items())),
        warnings=warnings,
        relationships=relationships,
        syntax_issues=ordered_issues,
    )


def _marker_sort_key(marker: TemplateMarker) -> tuple[object, ...]:
    return (
        *_locator_sort_key(marker.locator),
        marker.kind.value,
        marker.name,
        marker.role,
    )


def _locator_sort_key(locator: TemplateLocator) -> tuple[object, ...]:
    return (
        locator.part,
        locator.paragraph_index if locator.paragraph_index is not None else -1,
        locator.table_index if locator.table_index is not None else -1,
        locator.row_index if locator.row_index is not None else -1,
        locator.cell_index if locator.cell_index is not None else -1,
        locator.sheet_name or '',
        locator.row_number if locator.row_number is not None else -1,
        locator.column_number if locator.column_number is not None else -1,
        locator.slide_index if locator.slide_index is not None else -1,
        locator.shape_path,
        locator.char_start if locator.char_start is not None else -1,
    )


def _format_from_path(path: Path) -> SupportedFormat:
    suffix = path.suffix.lower().lstrip('.')
    if suffix == 'jpg':
        suffix = 'jpeg'
    try:
        return SupportedFormat(suffix)
    except ValueError as exc:
        raise ValueError(f'unsupported template format: {suffix or path.name}') from exc


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()
