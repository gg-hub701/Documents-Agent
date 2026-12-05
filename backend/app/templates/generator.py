# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportAttributeAccessIssue=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from copy import copy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from docx import Document
from openpyxl import load_workbook
from openpyxl.drawing.image import Image as ExcelImage
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from app.api.schemas.uploads import SupportedFormat
from app.infrastructure.paths import PathForbiddenError, ensure_within
from app.templates.diagnostics import diagnose_template
from app.templates.models import TemplateManifest, TemplateMarkerKind
from app.templates.parser import inspect_template

_TOKEN = re.compile(r'{{.*?}}')
_IMAGE_TOKEN = re.compile(r'^\s*{{image:([A-Za-z_][A-Za-z0-9_.-]*)}}\s*$')


class TemplateGenerationError(ValueError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details or {})


@dataclass(frozen=True, slots=True)
class TemplateFieldMapping:
    field_path: str
    source_id: str
    selector: str


@dataclass(frozen=True, slots=True)
class TemplateGenerationRequest:
    template_path: Path
    output_path: Path
    workspace_root: Path
    manifest: TemplateManifest
    mapping: tuple[TemplateFieldMapping, ...]
    data: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class TemplateGenerationResult:
    output_path: Path
    source_hash: str
    output_hash: str
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _ResolvedMappings:
    values: dict[str, object]
    sources: Mapping[str, object]


def generate_from_template(request: TemplateGenerationRequest) -> TemplateGenerationResult:
    template = _require_within(request.workspace_root, request.template_path, 'template')
    output = _require_within(request.workspace_root, request.output_path, 'output')
    if not template.is_file():
        raise FileNotFoundError(template)
    if output == template:
        raise FileExistsError('template output must not replace the template')
    if output.exists():
        raise FileExistsError(output)
    _validate_manifest_binding(template, request.manifest)
    mappings = _validate_mapping(request)
    resolved = _resolve_mappings(request, mappings)
    available = frozenset(mappings) | frozenset(_contextual_field_names(request.manifest))
    diagnostics = diagnose_template(request.manifest, available_fields=available)
    blocking = [item for item in diagnostics if item.blocks_generation]
    if blocking:
        raise TemplateGenerationError(
            'TEMPLATE_DIAGNOSTICS_BLOCKED',
            'template diagnostics block generation',
            details={'codes': sorted({item.code for item in blocking})},
        )

    source_hash = _sha256(template)
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        if request.manifest.format is SupportedFormat.DOCX:
            _render_docx(template, output, request.manifest, resolved, request.workspace_root)
        elif request.manifest.format is SupportedFormat.XLSX:
            _render_xlsx(template, output, request.manifest, resolved, request.workspace_root)
        elif request.manifest.format is SupportedFormat.PPTX:
            _render_pptx(template, output, request.manifest, resolved, request.workspace_root)
        else:
            raise TemplateGenerationError(
                'TEMPLATE_FORMAT_UNSUPPORTED',
                f'unsupported template format: {request.manifest.format.value}',
            )
        generated = inspect_template(output, request.workspace_root)
        if generated.markers or generated.syntax_issues:
            raise TemplateGenerationError(
                'TEMPLATE_MARKER_RESIDUE',
                'generated template output still contains markers',
            )
    except Exception:
        if output.is_file():
            output.unlink(missing_ok=True)
        raise
    if _sha256(template) != source_hash:
        output.unlink(missing_ok=True)
        raise RuntimeError('template changed during generation')
    return TemplateGenerationResult(
        output_path=output,
        source_hash=source_hash,
        output_hash=_sha256(output),
        warnings=tuple(
            sorted({item.code for item in diagnostics if not item.blocks_generation})
        ),
    )


def _validate_manifest_binding(template: Path, manifest: TemplateManifest) -> None:
    current_hash = _sha256(template)
    if manifest.content_hash != current_hash:
        raise TemplateGenerationError(
            'TEMPLATE_MANIFEST_STALE',
            'template manifest does not match the current template hash',
        )


def _validate_mapping(request: TemplateGenerationRequest) -> frozenset[str]:
    names = [item.field_path for item in request.mapping]
    if len(set(names)) != len(names):
        raise TemplateGenerationError(
            'TEMPLATE_MAPPING_REQUIRED',
            'template field mappings must be unique',
            details={'mapping': names},
        )
    required = _required_mapping_names(request.manifest)
    missing = sorted(required - set(names))
    if missing:
        raise TemplateGenerationError(
            'TEMPLATE_MAPPING_REQUIRED',
            'template fields require explicit mappings',
            details={'missing_fields': missing},
        )
    unknown_sources = sorted(
        {item.source_id for item in request.mapping if item.source_id not in request.data}
    )
    if unknown_sources:
        raise TemplateGenerationError(
            'TEMPLATE_DATA_INVALID',
            'template mapping references unavailable data sources',
            details={'source_ids': unknown_sources},
        )
    return frozenset(names)


def _required_mapping_names(manifest: TemplateManifest) -> set[str]:
    required: set[str] = set()
    stack: list[TemplateMarkerKind] = []
    repeat_depth = 0
    for marker in manifest.markers:
        if marker.role == 'start':
            if repeat_depth == 0 and marker.name:
                required.add(marker.name)
            stack.append(marker.kind)
            if marker.kind is TemplateMarkerKind.REPEAT:
                repeat_depth += 1
            continue
        if marker.role == 'end':
            if stack:
                closed = stack.pop()
                if closed is TemplateMarkerKind.REPEAT:
                    repeat_depth = max(0, repeat_depth - 1)
            continue
        if marker.name and repeat_depth == 0:
            required.add(marker.name)
    return required


def required_field_names(manifest: TemplateManifest) -> set[str]:
    """Return template fields that require an explicit top-level mapping."""

    return _required_mapping_names(manifest)


def _contextual_field_names(manifest: TemplateManifest) -> set[str]:
    contextual: set[str] = set()
    stack: list[TemplateMarkerKind] = []
    repeat_depth = 0
    for marker in manifest.markers:
        if marker.role == 'start':
            if repeat_depth > 0 and marker.name:
                contextual.add(marker.name)
            stack.append(marker.kind)
            if marker.kind is TemplateMarkerKind.REPEAT:
                repeat_depth += 1
            continue
        if marker.role == 'end':
            if stack:
                closed = stack.pop()
                if closed is TemplateMarkerKind.REPEAT:
                    repeat_depth = max(0, repeat_depth - 1)
            continue
        if marker.name and repeat_depth > 0:
            contextual.add(marker.name)
    return contextual


def _resolve_mappings(
    request: TemplateGenerationRequest,
    mapped_names: frozenset[str],
) -> _ResolvedMappings:
    values: dict[str, object] = {}
    for item in request.mapping:
        if item.field_path not in mapped_names:
            continue
        source = request.data[item.source_id]
        values[item.field_path] = _select_value(source, item.selector)
    return _ResolvedMappings(values=values, sources=request.data)


def _select_value(source: object, selector: str) -> object:
    current = source
    if not selector:
        return current
    for part in selector.split('.'):
        if isinstance(current, Mapping):
            if part not in current:
                raise TemplateGenerationError(
                    'TEMPLATE_DATA_INVALID',
                    f'template selector path does not exist: {selector}',
                )
            current = current[part]
            continue
        if isinstance(current, Sequence) and not isinstance(current, (str, bytes, bytearray)):
            try:
                index = int(part)
                current = current[index]
            except (ValueError, IndexError) as exc:
                raise TemplateGenerationError(
                    'TEMPLATE_DATA_INVALID',
                    f'template selector path does not exist: {selector}',
                ) from exc
            continue
        raise TemplateGenerationError(
            'TEMPLATE_DATA_INVALID',
            f'template selector path does not exist: {selector}',
        )
    return current


def _render_inline(
    text: str,
    values: Mapping[str, object],
    context: Mapping[str, object] | None = None,
    images: list[str] | None = None,
) -> str:
    rendered: list[str] = []
    cursor = 0
    while match := _TOKEN.search(text, cursor):
        rendered.append(text[cursor : match.start()])
        body = match.group()[2:-2].strip()
        if body.startswith('#if '):
            name = body[4:].strip()
            block_start, block_end = _find_block(text, match.end(), 'if')
            if _truthy(_lookup(name, values, context)):
                rendered.append(
                    _render_inline(text[match.end() : block_start], values, context, images)
                )
            cursor = block_end
            continue
        if body.startswith('#each '):
            name = body[6:].strip()
            block_start, block_end = _find_block(text, match.end(), 'each')
            items = _lookup(name, values, context)
            if not isinstance(items, Sequence) or isinstance(items, (str, bytes, bytearray)):
                raise TemplateGenerationError(
                    'TEMPLATE_DATA_INVALID',
                    f'repeat field is not a list: {name}',
                )
            for item in items:
                if not isinstance(item, Mapping):
                    raise TemplateGenerationError(
                        'TEMPLATE_DATA_INVALID',
                        f'repeat item is not an object: {name}',
                    )
                rendered.append(
                    _render_inline(text[match.end() : block_start], values, item, images)
                )
            cursor = block_end
            continue
        if body in {'/if', '/each'}:
            rendered.append(match.group())
            cursor = match.end()
            continue
        if body.startswith('image:'):
            name = body[6:].strip()
            if images is not None:
                images.append(name)
            cursor = match.end()
            continue
        rendered.append(_stringify(_lookup(body, values, context)))
        cursor = match.end()
    rendered.append(text[cursor:])
    return ''.join(rendered)


def _find_block(text: str, start: int, kind: str) -> tuple[int, int]:
    depth = 1
    cursor = start
    open_prefix = f'#{kind} '
    close_token = f'{{{{/{kind}}}}}'
    while match := _TOKEN.search(text, cursor):
        raw = match.group()
        body = raw[2:-2].strip()
        if body.startswith(open_prefix):
            depth += 1
        elif raw == close_token:
            depth -= 1
            if depth == 0:
                return match.start(), match.end()
        cursor = match.end()
    raise TemplateGenerationError(
        'TEMPLATE_MARKER_UNCLOSED',
        f'template control block is not closed: {kind}',
    )


def _lookup(
    name: str,
    values: Mapping[str, object],
    context: Mapping[str, object] | None,
) -> object:
    if context is not None:
        selected = _select_optional(context, name)
        if selected is not _MISSING:
            return selected
    selected = _select_optional(values, name)
    if selected is not _MISSING:
        return selected
    raise TemplateGenerationError(
        'TEMPLATE_DATA_INVALID',
        f'template field has no value: {name}',
        details={'field': name},
    )


_MISSING = object()


def _select_optional(source: Mapping[str, object], name: str) -> object:
    current: object = source
    for part in name.split('.'):
        if not isinstance(current, Mapping) or part not in current:
            return _MISSING
        current = current[part]
    return current


def _truthy(value: object) -> bool:
    return bool(value)


def _stringify(value: object) -> str:
    if value is None:
        return ''
    if value is True:
        return 'TRUE'
    if value is False:
        return 'FALSE'
    return str(value)


def _render_docx(
    template: Path,
    output: Path,
    manifest: TemplateManifest,
    resolved: _ResolvedMappings,
    workspace_root: Path,
) -> None:
    del manifest
    document = Document(str(template))
    for paragraph in document.paragraphs:
        _render_docx_paragraph(paragraph, resolved, workspace_root)
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    _render_docx_paragraph(paragraph, resolved, workspace_root)
    for section in document.sections:
        for part in (section.header, section.footer):
            for paragraph in part.paragraphs:
                _render_docx_paragraph(paragraph, resolved, workspace_root)
    document.save(str(output))


def _render_docx_paragraph(
    paragraph: Any,
    resolved: _ResolvedMappings,
    workspace_root: Path,
) -> None:
    original = paragraph.text
    if '{{' not in original:
        return
    images: list[str] = []
    text = _render_inline(original, resolved.values, images=images)
    image_only = _IMAGE_TOKEN.fullmatch(original) is not None and len(images) == 1
    paragraph.clear()
    if text or image_only:
        run = paragraph.add_run(text)
        if image_only:
            image_path = _image_path(_lookup(images[0], resolved.values, None), workspace_root)
            run.add_picture(str(image_path), width=Inches(2))
        elif images:
            for name in images:
                image_path = _image_path(_lookup(name, resolved.values, None), workspace_root)
                paragraph.add_run().add_picture(str(image_path), width=Inches(2))


def _render_xlsx(
    template: Path,
    output: Path,
    manifest: TemplateManifest,
    resolved: _ResolvedMappings,
    workspace_root: Path,
) -> None:
    del manifest
    workbook = load_workbook(template, data_only=False)
    for worksheet in workbook.worksheets:
        _expand_xlsx_repeat_rows(worksheet, resolved)
        for row in worksheet.iter_rows():
            for cell in row:
                value = cell.value
                if not isinstance(value, str) or '{{' not in value:
                    continue
                image_match = _IMAGE_TOKEN.fullmatch(value)
                if image_match is not None:
                    image_path = _image_path(
                        _lookup(image_match.group(1), resolved.values, None),
                        workspace_root,
                    )
                    cell.value = None
                    image = ExcelImage(str(image_path))
                    image.width = 160
                    image.height = 100
                    worksheet.add_image(image, cell.coordinate)
                    continue
                cell.value = _render_cell_value(value, resolved, None)
    workbook.save(str(output))


def _expand_xlsx_repeat_rows(worksheet: Any, resolved: _ResolvedMappings) -> None:
    pairs = _xlsx_repeat_pairs(worksheet)
    for start_row, end_row, name in reversed(pairs):
        _expand_xlsx_repeat(worksheet, start_row, end_row, name, resolved)


def _xlsx_repeat_pairs(worksheet: Any) -> list[tuple[int, int, str]]:
    starts: list[tuple[int, str]] = []
    pairs: list[tuple[int, int, str]] = []
    for row_number in range(1, int(worksheet.max_row or 0) + 1):
        for cell in worksheet[row_number]:
            value = cell.value
            if not isinstance(value, str):
                continue
            if value.strip() == '{{/each}}':
                if not starts:
                    raise TemplateGenerationError(
                        'TEMPLATE_REPEAT_UNIT_INVALID',
                        'XLSX repeat close has no matching start',
                    )
                start_row, name = starts.pop()
                pairs.append((start_row, row_number, name))
                break
            if value.strip().startswith('{{#each '):
                name = value.strip()[8:-2].strip()
                starts.append((row_number, name))
                break
    if starts:
        raise TemplateGenerationError(
            'TEMPLATE_REPEAT_UNIT_INVALID',
            'XLSX repeat start has no matching close',
        )
    return sorted(pairs)


def _expand_xlsx_repeat(
    worksheet: Any,
    start_row: int,
    end_row: int,
    name: str,
    resolved: _ResolvedMappings,
) -> None:
    if end_row <= start_row + 1:
        raise TemplateGenerationError(
            'TEMPLATE_REPEAT_UNIT_INVALID',
            'XLSX repeat must contain at least one full row',
        )
    items = _lookup(name, resolved.values, None)
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes, bytearray)):
        raise TemplateGenerationError(
            'TEMPLATE_DATA_INVALID',
            f'repeat field is not a list: {name}',
        )
    unit_count = end_row - start_row - 1
    unit_cells: list[list[tuple[object, object]]] = []
    for row_offset in range(unit_count):
        source_row = worksheet[start_row + 1 + row_offset]
        unit_cells.append([(cell.value, copy(cell._style)) for cell in source_row])

    worksheet.delete_rows(end_row)
    worksheet.delete_rows(start_row)
    if not items:
        worksheet.delete_rows(start_row, unit_count)
        return

    extra_rows = unit_count * (len(items) - 1)
    if extra_rows:
        worksheet.insert_rows(start_row + unit_count, extra_rows)
    for item_index, item in enumerate(items):
        if not isinstance(item, Mapping):
            raise TemplateGenerationError(
                'TEMPLATE_DATA_INVALID',
                f'repeat item is not an object: {name}',
            )
        block_start = start_row + item_index * unit_count
        for row_offset, cells in enumerate(unit_cells):
            target_row = worksheet[block_start + row_offset]
            for column_index, (value, style) in enumerate(cells):
                target = target_row[column_index]
                target._style = copy(style)
                target.value = (
                    _render_cell_value(value, resolved, item)
                    if isinstance(value, str)
                    else value
                )


def _render_cell_value(
    value: str,
    resolved: _ResolvedMappings,
    context: Mapping[str, object] | None,
) -> object:
    match = _TOKEN.fullmatch(value.strip())
    if match is not None:
        body = match.group()[2:-2].strip()
        if body and not body.startswith(('#', '/', 'image:')):
            return _lookup(body, resolved.values, context)
    return _render_inline(value, resolved.values, context)


def _render_pptx(
    template: Path,
    output: Path,
    manifest: TemplateManifest,
    resolved: _ResolvedMappings,
    workspace_root: Path,
) -> None:
    del manifest
    presentation = Presentation(str(template))
    for slide in presentation.slides:
        for shape in slide.shapes:
            if not bool(getattr(shape, 'has_text_frame', False)):
                continue
            for paragraph in shape.text_frame.paragraphs:
                original = paragraph.text
                if '{{' not in original:
                    continue
                images: list[str] = []
                paragraph.text = _render_inline(
                    original,
                    resolved.values,
                    images=images,
                ).rstrip()
                for name in images:
                    image_path = _image_path(
                        _lookup(name, resolved.values, None),
                        workspace_root,
                    )
                    _add_pptx_picture(slide, shape, image_path)
    presentation.save(str(output))


def _add_pptx_picture(slide: Any, shape: Any, image_path: Path) -> None:
    width = int(Inches(2))
    height = int(Inches(1.4))
    try:
        with Image.open(image_path) as image:
            if image.width > 0:
                height = int(width * image.height / image.width)
    except Exception as exc:
        raise TemplateGenerationError(
            'TEMPLATE_IMAGE_INVALID',
            f'cannot read template image: {image_path.name}',
        ) from exc
    left = int(getattr(shape, 'left', Inches(1)))
    top = int(getattr(shape, 'top', Inches(1)))
    slide.shapes.add_picture(str(image_path), left, top, width=width, height=height)


def _image_path(value: object, workspace_root: Path) -> Path:
    if not isinstance(value, (str, Path)):
        raise TemplateGenerationError(
            'TEMPLATE_IMAGE_INVALID',
            'image template field must resolve to a file path',
        )
    try:
        path = ensure_within(workspace_root, Path(value))
    except PathForbiddenError as exc:
        raise TemplateGenerationError(
            'TEMPLATE_IMAGE_INVALID',
            'image path is outside workspace',
        ) from exc
    if not path.is_file():
        raise TemplateGenerationError(
            'TEMPLATE_IMAGE_INVALID',
            f'image does not exist: {path.name}',
        )
    try:
        with Image.open(path) as image:
            image.verify()
    except Exception as exc:
        raise TemplateGenerationError(
            'TEMPLATE_IMAGE_INVALID',
            f'image cannot be decoded: {path.name}',
        ) from exc
    return path


def _require_within(root: Path, candidate: Path, label: str) -> Path:
    try:
        return ensure_within(root, candidate)
    except PathForbiddenError as exc:
        raise ValueError(f'{label} is outside workspace') from exc


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()
