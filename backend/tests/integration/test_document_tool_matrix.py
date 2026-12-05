# pyright: basic
"""T46 integration matrix for the nine P0 document tools.

Every P0 tool is exercised through the same three contract assertions:

1. success on a fixed repository fixture,
2. a stable, path-free failure code on invalid input,
3. rejection of paths outside the task workspace.

The matrix drives the real BE3 adapters used by the Worker tool layer. Read
tools receive a path from the Worker's path guard; edit tools receive a
``workspace_root`` and must reject both source and output paths that escape it.
"""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from app.documents.excel.editor import (
    ExcelOperation,
    ExcelTransformPlan,
    transform_excel_document,
)
from app.documents.excel.reader import read_excel_snapshot
from app.documents.pdf.reader import read_pdf_snapshot
from app.documents.ppt.editor import (
    PowerPointEditOperation,
    PowerPointEditPlan,
    edit_powerpoint_document,
)
from app.documents.ppt.reader import read_powerpoint_snapshot
from app.documents.snapshot import DocumentSnapshot, DocumentToolError
from app.documents.tools import DOCUMENT_TOOL_SPECS
from app.documents.word.editor import (
    WordEditOperation,
    WordEditPlan,
    edit_word_document,
    format_word_document,
)
from app.documents.word.reader import read_word_snapshot
from app.infrastructure.paths import PathForbiddenError, resolve_relative_path

FIXTURE_ROOT = Path(__file__).resolve().parents[3] / "data" / "fixture"
SAMPLES = FIXTURE_ROOT / "samples"

_HEX_DIGEST = re.compile(r"\A[0-9a-f]{64}\Z")

_READ_TOOLS: tuple[tuple[str, str, Callable[[Path], DocumentSnapshot]], ...] = (
    ("pdf.read", "pdf-minimal-v01.pdf", read_pdf_snapshot),
    ("word.read", "docx-minimal-v01.docx", read_word_snapshot),
    ("excel.read", "xlsx-minimal-v01.xlsx", read_excel_snapshot),
    ("ppt.read", "pptx-minimal-v01.pptx", read_powerpoint_snapshot),
)

_EDIT_TOOLS = ("word.edit", "word.format", "excel.transform", "ppt.edit", "ppt.layout")

_P0_TOOLS = {
    "pdf.read",
    "word.read",
    "word.edit",
    "word.format",
    "excel.read",
    "excel.transform",
    "ppt.read",
    "ppt.edit",
    "ppt.layout",
}


@pytest.fixture()
def workspace(tmp_path: Path) -> Path:
    work = tmp_path / "workspace"
    work.mkdir()
    for name in (
        "docx-minimal-v01.docx",
        "xlsx-minimal-v01.xlsx",
        "pptx-minimal-v01.pptx",
        "pdf-minimal-v01.pdf",
    ):
        shutil.copy2(SAMPLES / name, work / name)
    return work


def _assert_path_free(error: DocumentToolError, workspace: Path) -> None:
    assert error.code
    assert str(workspace) not in error.message
    assert str(workspace).replace("\\", "/") not in error.message


class _RecordingWordFieldUpdater:
    """Deterministic stand-in for the Windows COM field/TOC update."""

    def __init__(self) -> None:
        self.calls = 0

    def update_word_fields(
        self,
        source_path: str | Path,
        output_path: str | Path,
        workspace_root: str | Path,
    ) -> Path:
        self.calls += 1
        shutil.copy2(source_path, output_path)
        return Path(output_path)


def test_registry_declares_exactly_the_nine_p0_tools() -> None:
    assert len(DOCUMENT_TOOL_SPECS) == 9
    assert set(DOCUMENT_TOOL_SPECS) == _P0_TOOLS


# --- read tools: success + stable failure + path rejection -------------------


@pytest.mark.parametrize(("tool", "fixture", "reader"), _READ_TOOLS)
def test_read_tool_success(
    tool: str,
    fixture: str,
    reader: Callable[[Path], DocumentSnapshot],
    workspace: Path,
) -> None:
    assert tool in DOCUMENT_TOOL_SPECS

    snapshot = reader(workspace / fixture)

    assert snapshot.format in fixture
    assert _HEX_DIGEST.match(snapshot.content_hash)
    assert snapshot.blocks or snapshot.tables


@pytest.mark.parametrize(("tool", "fixture", "reader"), _READ_TOOLS)
def test_read_tool_failure_is_stable_and_path_free(
    tool: str,
    fixture: str,
    reader: Callable[[Path], DocumentSnapshot],
    workspace: Path,
) -> None:
    assert tool in DOCUMENT_TOOL_SPECS

    with pytest.raises(DocumentToolError) as error:
        reader(workspace / "does-not-exist.bin")

    assert error.value.code == "FILE_NOT_FOUND"
    _assert_path_free(error.value, workspace)


@pytest.mark.parametrize(("tool", "fixture", "reader"), _READ_TOOLS)
def test_read_tool_rejects_paths_outside_the_workspace(
    tool: str,
    fixture: str,
    reader: Callable[[Path], DocumentSnapshot],
    workspace: Path,
) -> None:
    assert tool in DOCUMENT_TOOL_SPECS

    # The Worker resolves uploads/artifacts through the same guard; absolute
    # paths and parent escapes never reach the reader.
    with pytest.raises(PathForbiddenError):
        resolve_relative_path(workspace, "../outside-artifact")
    with pytest.raises(PathForbiddenError):
        resolve_relative_path(workspace, str(workspace / fixture))


# --- edit tools: success + stable failure + path rejection ------------------


def _word_edit_plan() -> WordEditPlan:
    return WordEditPlan(
        operations=[
            WordEditOperation(
                operation="replace_paragraph",
                locator={"part": "body", "paragraph_index": 0},
                text="T46 matrix edit",
            ),
        ],
    )


def _word_format_plan() -> WordEditPlan:
    return WordEditPlan(
        operations=[
            WordEditOperation(
                operation="format_paragraph",
                locator={"part": "body", "paragraph_index": 0},
                alignment="center",
                bold=True,
            ),
        ],
    )


def _word_format_bad_plan() -> WordEditPlan:
    return WordEditPlan(
        operations=[
            WordEditOperation(
                operation="format_paragraph",
                locator={"part": "body", "paragraph_index": 999},
                alignment="center",
            ),
        ],
    )


def _word_edit_bad_plan() -> WordEditPlan:
    return WordEditPlan(
        operations=[
            WordEditOperation(
                operation="replace_cell",
                locator={"part": "body", "table_index": 0, "row": 0, "column": 0},
                text="missing table",
            ),
        ],
    )


def _excel_plan() -> ExcelTransformPlan:
    return ExcelTransformPlan(
        operations=[ExcelOperation(operation="clean_whitespace", sheet="Sheet1")],
    )


def _excel_bad_plan() -> ExcelTransformPlan:
    return ExcelTransformPlan(
        operations=[
            ExcelOperation(
                operation="filter_rows",
                sheet="Sheet1",
                column="missing",
                operator="eq",
                value=1,
            ),
        ],
    )


def _ppt_edit_plan() -> PowerPointEditPlan:
    return PowerPointEditPlan(
        operations=[
            PowerPointEditOperation(
                operation="replace_shape_text",
                slide_index=0,
                shape_id=2,
                text="T46 matrix edit",
            ),
        ],
    )


def _ppt_edit_bad_plan() -> PowerPointEditPlan:
    return PowerPointEditPlan(
        operations=[
            PowerPointEditOperation(
                operation="replace_shape_text",
                slide_index=99,
                shape_id=2,
                text="missing slide",
            ),
        ],
    )


def _ppt_layout_plan() -> PowerPointEditPlan:
    return PowerPointEditPlan(
        operations=[
            PowerPointEditOperation(operation="reorder_slides", slide_order=[0]),
        ],
    )


def _ppt_layout_bad_plan() -> PowerPointEditPlan:
    return PowerPointEditPlan(
        operations=[
            PowerPointEditOperation(operation="reorder_slides", slide_order=[5]),
        ],
    )


class _EditCase:
    def __init__(
        self,
        tool: str,
        fixture: str,
        invoke: Callable[..., object],
        good_plan: Callable[[], object],
        bad_plan: Callable[[], object],
        expected_failure: str,
    ) -> None:
        self.tool = tool
        self.fixture = fixture
        self.invoke = invoke
        self.good_plan = good_plan
        self.bad_plan = bad_plan
        self.expected_failure = expected_failure


_EDIT_CASES = (
    _EditCase(
        "word.edit",
        "docx-minimal-v01.docx",
        edit_word_document,
        _word_edit_plan,
        _word_edit_bad_plan,
        "INVALID_LOCATOR",
    ),
    _EditCase(
        "word.format",
        "docx-minimal-v01.docx",
        format_word_document,
        _word_format_plan,
        _word_format_bad_plan,
        "INVALID_LOCATOR",
    ),
    _EditCase(
        "excel.transform",
        "xlsx-minimal-v01.xlsx",
        transform_excel_document,
        _excel_plan,
        _excel_bad_plan,
        "COLUMN_NOT_FOUND",
    ),
    _EditCase(
        "ppt.edit",
        "pptx-minimal-v01.pptx",
        edit_powerpoint_document,
        _ppt_edit_plan,
        _ppt_edit_bad_plan,
        "SLIDE_NOT_FOUND",
    ),
    _EditCase(
        "ppt.layout",
        "pptx-minimal-v01.pptx",
        edit_powerpoint_document,
        _ppt_layout_plan,
        _ppt_layout_bad_plan,
        "INVALID_OPERATION",
    ),
)


def _invoke_edit(
    case: _EditCase,
    source: Path,
    output: Path,
    workspace: Path,
    plan: object,
    updater: _RecordingWordFieldUpdater | None = None,
) -> object:
    if updater is None:
        return case.invoke(source, output, workspace_root=workspace, plan=plan)
    return case.invoke(
        source,
        output,
        workspace_root=workspace,
        plan=plan,
        office_gate=updater,
    )


@pytest.mark.parametrize("case", _EDIT_CASES, ids=[case.tool for case in _EDIT_CASES])
def test_edit_tool_success(case: _EditCase, workspace: Path) -> None:
    assert case.tool in DOCUMENT_TOOL_SPECS
    source = workspace / case.fixture
    output = workspace / f"{case.tool.replace('.', '-')}-out{source.suffix}"
    updater = _RecordingWordFieldUpdater() if case.tool == "word.format" else None

    result = _invoke_edit(case, source, output, workspace, case.good_plan(), updater)

    assert output.is_file()
    assert _HEX_DIGEST.match(result.output_hash)  # type: ignore[attr-defined]
    if updater is not None:
        assert updater.calls == 1


@pytest.mark.parametrize("case", _EDIT_CASES, ids=[case.tool for case in _EDIT_CASES])
def test_edit_tool_failure_is_stable_and_path_free(
    case: _EditCase,
    workspace: Path,
) -> None:
    source = workspace / case.fixture
    output = workspace / f"{case.tool.replace('.', '-')}-bad{source.suffix}"

    updater = _RecordingWordFieldUpdater() if case.tool == "word.format" else None
    with pytest.raises(DocumentToolError) as error:
        _invoke_edit(case, source, output, workspace, case.bad_plan(), updater)

    assert error.value.code == case.expected_failure
    _assert_path_free(error.value, workspace)
    assert not output.exists()


@pytest.mark.parametrize("case", _EDIT_CASES, ids=[case.tool for case in _EDIT_CASES])
def test_edit_tool_rejects_paths_outside_the_workspace(
    case: _EditCase,
    workspace: Path,
    tmp_path: Path,
) -> None:
    source = workspace / case.fixture

    outside_source = tmp_path / f"outside{source.suffix}"
    outside_source.write_bytes(source.read_bytes())
    with pytest.raises(DocumentToolError) as source_error:
        case.invoke(
            outside_source,
            workspace / f"rejected-source{source.suffix}",
            workspace_root=workspace,
            plan=case.good_plan(),
        )
    assert source_error.value.code == "PATH_FORBIDDEN"

    with pytest.raises(DocumentToolError) as output_error:
        case.invoke(
            source,
            outside_source.with_name(f"outside-output{source.suffix}"),
            workspace_root=workspace,
            plan=case.good_plan(),
        )
    assert output_error.value.code == "PATH_FORBIDDEN"


def test_matrix_covers_every_p0_tool() -> None:
    covered = {tool for tool, _fixture, _reader in _READ_TOOLS} | {
        case.tool for case in _EDIT_CASES
    }

    assert covered == _P0_TOOLS
