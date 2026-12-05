# Office Requirement Parity Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development
> (recommended) or superpowers:executing-plans to implement this plan task-by-task.
> Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Close every identified gap between `Requirements.md` and the implemented
Word, PowerPoint, Excel, and PDF tools, including the prior-turn cursor baseline
fix, then verify and push the complete branch.

**Architecture:** Keep each format behind its existing typed plan model and deterministic
adapter. Extend plan schemas only with operations that can be implemented and verified.
Use Office COM plus the vision model for rendered Office validation, and use the vision
model as the OCR fallback for PDF pages without a text layer.

**Tech Stack:** Python 3.11, Pydantic 2, python-docx, python-pptx, openpyxl,
PyMuPDF, Pillow, pytest, SqlAlchemy, Microsoft Office COM on Windows.

**Spec:** `Requirements.md` sections 7.11 through 7.14.

## Global Constraints

- All modifications write a new artifact and never overwrite the source.
- Unsupported complex Word/PPT objects are preserved and surfaced as warnings.
- Existing PDFs remain read-only; no PDF edit, merge, rebuild, or page reorder operation.
- Every new operation must have a failing test first, a passing focused test, and a full-suite run.
- Model-visible schemas must remain path-free.
- Public API compatibility is preserved; new fields are additive.
- The branch is `zhai/fix-office-requirement-gaps` and must be pushed to `origin`.

---

### Task 1: Word Requirement Parity

**Files:**
- Modify: `backend/app/documents/word/editor.py`
- Modify: `backend/app/worker/office_edit.py`
- Test: `backend/tests/documents/word/test_word_editor.py`
- Test: `backend/tests/integration/test_office_worker.py`

**Interfaces:**
- Produces `WordEditOperation.font_color: str | None`.
- Produces `WordEditOperation.first_line_indent_pt: float | None`.
- Produces `WordEditOperation.left_indent_pt: float | None`.
- Produces `WordEditOperation.right_indent_pt: float | None`.
- Produces `WordEditOperation.page_break_before: bool | None`.
- Adds operation names `insert_paragraph`, `delete_paragraph`,
  `insert_table_row`, and `delete_table_row`.
- Adds `row_values: list[str]` for table-row insertion.

- [ ] **Step 1: Write failing tests**

```python
def test_word_format_applies_color_indentation_and_page_break(tmp_path: Path) -> None:
    # Build a DOCX, format paragraph 0 to #FF0000 with 18pt first-line indent
    # and page_break_before=True, then assert the saved run/paragraph properties.
    ...


def test_word_insert_and_delete_paragraph_preserve_other_text(tmp_path: Path) -> None:
    # Insert before paragraph 1 and delete paragraph 2; assert source text ordering.
    ...


def test_word_insert_and_delete_table_row(tmp_path: Path) -> None:
    # Insert a row with literal values and delete another row; assert coordinates.
    ...
```

- [ ] **Step 2: Run tests and verify failure**

Run:
`uv run pytest backend/tests/documents/word/test_word_editor.py -q`

- [ ] **Step 3: Implement minimal Word operations**

Use `docx.shared.RGBColor` for `font_color`, `Pt` for indents, and
`paragraph.paragraph_format.page_break_before`. Insert paragraphs with
`insert_paragraph_before` or the owning part's `add_paragraph`; delete by
removing the `<w:p>` element. Insert/delete table rows through python-docx's
row XML while preserving table width and cell count.

- [ ] **Step 4: Re-run focused tests**

Run:
`uv run pytest backend/tests/documents/word/test_word_editor.py backend/tests/integration/test_office_worker.py -q`

- [ ] **Step 5: Commit**

```text
feat(word): complete formatting and structural edit operations
```

### Task 2: PowerPoint Requirement Parity

**Files:**
- Modify: `backend/app/documents/ppt/editor.py`
- Modify: `backend/app/worker/office_edit.py`
- Test: `backend/tests/documents/ppt/test_ppt_editor.py`
- Test: `backend/tests/integration/test_office_worker.py`

**Interfaces:**
- Adds `replace_table_cell` with `table_row` and `table_column`.
- `format_shape` accepts tables and optionally formats one table cell.
- Adds `duplicate_slide`.
- Adds `distribute_shapes` with `shape_ids`, `distribution`, and optional alignment.
- Adds `set_theme_colors` with a validated hex-color map.

- [ ] **Step 1: Write failing tests**

```python
def test_ppt_replaces_and_formats_table_cell(tmp_path: Path) -> None:
    ...


def test_ppt_duplicates_slide_with_image_relationship(tmp_path: Path) -> None:
    ...


def test_ppt_distributes_three_shapes_evenly(tmp_path: Path) -> None:
    ...


def test_ppt_updates_theme_accent_colors(tmp_path: Path) -> None:
    ...
```

- [ ] **Step 2: Run tests and verify failure**

Run:
`uv run pytest backend/tests/documents/ppt/test_ppt_editor.py -q`

- [ ] **Step 3: Implement**

Copy slide XML and remap relationship IDs for embedded media. Distribute by
sorting shapes and preserving outer shapes while equalizing the gaps. Theme
colors edit `a:clrScheme/a:accentN/a:srgbClr`. Table text uses
`shape.table.cell(row, column)`.

- [ ] **Step 4: Re-run focused tests**

Run:
`uv run pytest backend/tests/documents/ppt/test_ppt_editor.py backend/tests/integration/test_office_worker.py -q`

- [ ] **Step 5: Commit**

```text
feat(ppt): add table, duplication, distribution, and theme color parity
```

### Task 3: Excel Requirement Parity

**Files:**
- Modify: `backend/app/documents/excel/editor.py`
- Test: `backend/tests/documents/excel/test_excel_transform.py`
- Test: `backend/tests/integration/test_office_worker.py`

**Interfaces:**
- Adds `convert_column_type` with `target_type` values
  `text`, `integer`, `number`, `date`, and `boolean`.
- Adds `fill_formula` with `column`, `formula`, and optional `start_row`.
- Adds `add_line_chart` and `add_pie_chart`.

- [ ] **Step 1: Write failing tests**

```python
def test_excel_converts_column_types_and_reports_invalid_values(tmp_path: Path) -> None:
    ...


def test_excel_fills_formula_down_rows(tmp_path: Path) -> None:
    ...


@pytest.mark.parametrize("operation", ["add_line_chart", "add_pie_chart"])
def test_excel_adds_additional_basic_chart_types(tmp_path: Path, operation: str) -> None:
    ...
```

- [ ] **Step 2: Run tests and verify failure**

Run:
`uv run pytest backend/tests/documents/excel/test_excel_transform.py -q`

- [ ] **Step 3: Implement**

Convert values deterministically and retain original values when conversion
fails while adding a warning code. Formula fill replaces `{row}` and writes
through the worksheet until `max_row`. Reuse chart verification.

- [ ] **Step 4: Re-run focused tests**

Run:
`uv run pytest backend/tests/documents/excel/test_excel_transform.py backend/tests/integration/test_office_worker.py -q`

- [ ] **Step 5: Commit**

```text
feat(excel): add type conversion, formula fill, and basic chart parity
```

### Task 4: Scanned PDF OCR

**Files:**
- Create: `backend/app/documents/pdf/ocr.py`
- Modify: `backend/app/worker/office_read.py`
- Test: `backend/tests/documents/pdf/test_pdf_reader.py`
- Test: `backend/tests/integration/test_office_worker.py`

**Interfaces:**
- Produces async `enrich_pdf_snapshot_with_ocr(path, snapshot, gateway)`.
- OCR output schema contains page number and text.
- OCR blocks use page-aware locators and carry `ocr=True` attributes.

- [ ] **Step 1: Write failing tests**

```python
@pytest.mark.asyncio
async def test_pdf_ocr_enriches_pages_without_a_text_layer(tmp_path: Path) -> None:
    ...


@pytest.mark.asyncio
async def test_pdf_ocr_keeps_text_layer_pages_unchanged(tmp_path: Path) -> None:
    ...
```

- [ ] **Step 2: Run tests and verify failure**

Run:
`uv run pytest backend/tests/documents/pdf/test_pdf_reader.py -q`

- [ ] **Step 3: Implement**

Render only `NO_TEXT_PAGE` pages with PyMuPDF to PNG bytes, call
`gateway.vision`, validate the structured OCR schema, replace the no-text
warning with `PDF_OCR_APPLIED`, and append OCR blocks. If the vision call
fails, retain the text snapshot and add `PDF_OCR_UNAVAILABLE`.

- [ ] **Step 4: Re-run focused tests**

Run:
`uv run pytest backend/tests/documents/pdf/test_pdf_reader.py backend/tests/integration/test_office_worker.py -q`

- [ ] **Step 5: Commit**

```text
feat(pdf): add vision-backed OCR fallback for scanned pages
```

### Task 5: Word and PowerPoint Rendered Validation

**Files:**
- Modify: `backend/app/validation/models.py`
- Modify: `backend/app/validation/validators.py`
- Modify: `backend/app/worker/artifact_publisher.py`
- Modify: `backend/app/worker/composite_executor.py`
- Modify: `backend/app/worker/runtime.py`
- Test: `backend/tests/validation/test_validators.py`
- Test: `backend/tests/test_artifact_publisher.py`

**Interfaces:**
- Adds `OfficeVisualValidator(office_gate, gateway)`.
- Renders DOCX/PPTX to PDF, rasterizes sampled pages, and asks the vision
  model for structured overflow/overlap/out-of-bounds findings.
- Validator status is failed for error issues, warning for warning issues,
  and passed when no issues are returned.

- [ ] **Step 1: Write failing tests**

```python
@pytest.mark.asyncio
async def test_visual_validator_flags_overlap(...):
    ...


@pytest.mark.asyncio
async def test_visual_validator_passes_clean_pages(...):
    ...


async def test_artifact_publisher_uses_visual_validator_when_gate_is_available(...):
    ...
```

- [ ] **Step 2: Run tests and verify failure**

Run:
`uv run pytest backend/tests/validation/test_validators.py backend/tests/test_artifact_publisher.py -q`

- [ ] **Step 3: Implement**

Use `render_word_to_pdf` or `render_powerpoint_to_pdf`, rasterize up to 20
evenly sampled pages, and call `gateway.vision` once with all sampled images.
Pass optional `office_gate` and `gateway` dependencies into the publisher
from runtime; keep existing test constructors compatible through optional
defaults.

- [ ] **Step 4: Re-run focused tests**

Run:
`uv run pytest backend/tests/validation/test_validators.py backend/tests/test_artifact_publisher.py -q`

- [ ] **Step 5: Commit**

```text
feat(validation): render-check Word and PowerPoint outputs
```

### Task 6: Capability Metadata and Final Verification

**Files:**
- Modify: `backend/app/documents/tools.py`
- Modify: `README.md` if the current capability matrix names unsupported operations
- Modify: `docs/superpowers/specs/2026-12-05-office-read-edit-execution-design.md`
- Test: `backend/tests/documents/test_document_tools.py`

**Interfaces:**
- Tool descriptions match executable operations.
- `ppt.edit` no longer claims unsupported picture editing.

- [ ] **Step 1: Write failing metadata tests**

```python
def test_document_tool_metadata_matches_executable_operations() -> None:
    ...
```

- [ ] **Step 2: Run and verify failure**

Run:
`uv run pytest backend/tests/documents/test_document_tools.py -q`

- [ ] **Step 3: Update metadata and docs**

Describe Word color/indent/insert/delete, PPT table/copy/distribution/theme
color, and Excel type/formula/chart capabilities.

- [ ] **Step 4: Run focused tests**

Run:
`uv run pytest backend/tests/documents/test_document_tools.py backend/tests/test_turn_baseline.py -q`

- [ ] **Step 5: Commit**

```text
docs(office): align tool metadata with implemented capabilities
```

### Final Verification and Push

- [ ] Run `uv run pytest backend/tests -q`
- [ ] Run `uv run ruff check backend app scripts`
- [ ] Run `uv run pyright backend app scripts`
- [ ] Run `uv run python -m scripts.contracts.generate_frontend_contracts --check`
- [ ] Run `git diff --check`
- [ ] Commit any verification fixes
- [ ] Push `zhai/fix-office-requirement-gaps` to `origin`
- [ ] Report the branch, commit range, test totals, and remote URL
