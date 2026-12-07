"""Serialized, budgeted Microsoft Office COM subprocess gate."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Literal, Protocol
from uuid import uuid4

from app.documents.snapshot import DocumentToolError
from app.infrastructure.paths import PathForbiddenError, ensure_within

OfficeApplication = Literal["word", "excel", "powerpoint"]
OfficeOperation = Literal["pdf", "recalculate", "fields"]

_COM_SEMAPHORE = threading.BoundedSemaphore(1)
_MAX_CAPTURE_CHARS = 4096
OFFICE_CLEANUP_TIMEOUT_SECONDS = 5.0
LAUNCHER_MANAGED_ENV = "DOC_AGENT_LAUNCHER_MANAGED"


class OfficeComError(DocumentToolError):
    """Base error for Office COM execution."""


class OfficeUnavailableError(OfficeComError):
    """Office COM cannot run on this host."""


class OfficeCleanupError(RuntimeError):
    """Office cleanup could not complete within its bounded operations."""


class OfficeComTimeoutError(OfficeComError):
    """The Office subprocess exceeded its hard timeout."""


class OfficeComRunner(Protocol):
    def run(
        self,
        application: OfficeApplication,
        source: Path,
        output: Path,
        operation: OfficeOperation,
        timeout_seconds: int,
    ) -> None: ...


_POWERSHELL_SCRIPT = r"""
$ErrorActionPreference = "Stop"
$source = $env:DOC_AGENT_COM_SOURCE
$output = $env:DOC_AGENT_COM_OUTPUT
$application = $env:DOC_AGENT_COM_APPLICATION
$operation = $env:DOC_AGENT_COM_OPERATION

function Release-ComObject($value) {
    try {
        if ($null -ne $value -and [System.Runtime.InteropServices.Marshal]::IsComObject($value)) {
            [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($value)
        }
    } catch {
        # Best-effort cleanup must not mask the operation result.
    }
}

if ($application -eq "word") {
    $app = $null
    $doc = $null
    try {
        $app = New-Object -ComObject Word.Application
        $app.Visible = $false
        $app.DisplayAlerts = 0
        $doc = $app.Documents.Open($source, $false, $true)
        if ($operation -eq "pdf") {
            $doc.Fields.Update()
            foreach ($toc in $doc.TablesOfContents) { $toc.Update() }
            $doc.ExportAsFixedFormat($output, 17)
        } elseif ($operation -eq "fields") {
            $doc.Fields.Update()
            foreach ($toc in $doc.TablesOfContents) { $toc.Update() }
            $doc.SaveAs2($output, 12)
        } else {
            throw "Unsupported Word operation"
        }
    } finally {
        if ($null -ne $doc) {
            try { $doc.Close(0) } catch { }
        }
        if ($null -ne $app) {
            try { $app.Quit() } catch { }
        }
        Release-ComObject $doc
        Release-ComObject $app
        [GC]::Collect()
        [GC]::WaitForPendingFinalizers()
    }
} elseif ($application -eq "excel") {
    $app = $null
    $workbook = $null
    try {
        $app = New-Object -ComObject Excel.Application
        $app.Visible = $false
        $app.DisplayAlerts = $false
        $app.EnableEvents = $false
        $app.AskToUpdateLinks = $false
        $app.ScreenUpdating = $false
        $workbook = $app.Workbooks.Open($source, 0, $false)
        if ($operation -eq "pdf") {
            $workbook.ExportAsFixedFormat(0, $output)
        } elseif ($operation -eq "recalculate") {
            $app.CalculateFullRebuild()
            $workbook.SaveAs($output, 51)
        } else {
            throw "Unsupported Excel operation"
        }
    } finally {
        if ($null -ne $workbook) {
            try { $workbook.Close($false) } catch { }
        }
        if ($null -ne $app) {
            try { $app.Quit() } catch { }
        }
        Release-ComObject $workbook
        Release-ComObject $app
        [GC]::Collect()
        [GC]::WaitForPendingFinalizers()
    }
} elseif ($application -eq "powerpoint") {
    $app = $null
    $presentation = $null
    try {
        $app = New-Object -ComObject PowerPoint.Application
        $presentation = $app.Presentations.Open($source, $true, $false, $false)
        if ($operation -eq "pdf") {
            $presentation.SaveAs($output, 32)
        } else {
            throw "Unsupported PowerPoint operation"
        }
    } finally {
        if ($null -ne $presentation) {
            try { $presentation.Close() } catch { }
        }
        if ($null -ne $app) {
            try { $app.Quit() } catch { }
        }
        Release-ComObject $presentation
        Release-ComObject $app
        [GC]::Collect()
        [GC]::WaitForPendingFinalizers()
    }
} else {
    throw "Unsupported Office application"
}
"""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _terminate_process_tree(process: subprocess.Popen[str]) -> None:
    if sys.platform == "win32":
        failure: OSError | subprocess.TimeoutExpired | None = None
        result: subprocess.CompletedProcess[bytes] | None = None
        try:
            result = subprocess.run(
                [
                    "taskkill",
                    "/PID",
                    str(process.pid),
                    "/T",
                    "/F",
                ],
                capture_output=True,
                check=False,
                timeout=OFFICE_CLEANUP_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            failure = exc
        with contextlib.suppress(OSError):
            process.kill()
        if failure is not None:
            raise OfficeCleanupError(
                f"process tree termination failed for PID {process.pid}: "
                f"{failure}",
            ) from failure
        if result is None or result.returncode != 0:
            returncode = "unknown" if result is None else str(result.returncode)
            raise OfficeCleanupError(
                f"process tree termination failed for PID {process.pid} "
                f"with exit code {returncode}",
            )
        return
    with contextlib.suppress(OSError):
        process.kill()


_OFFICE_IMAGES: dict[OfficeApplication, str] = {
    "word": "WINWORD.EXE",
    "excel": "EXCEL.EXE",
    "powerpoint": "POWERPNT.EXE",
}

_AUTOMATION_PROCESS_SCRIPT = r"""
$names = @(
    'WINWORD.EXE',
    'EXCEL.EXE',
    'POWERPNT.EXE',
    'WPS.EXE',
    'ET.EXE',
    'WPP.EXE'
)
Get-CimInstance Win32_Process | Where-Object {
    $names -contains $_.Name -and
    $_.CommandLine -and (
        $_.CommandLine -like '*/automation*' -or
        $_.CommandLine -like '*-Embedding*'
    )
} | ForEach-Object {
    "$($_.ProcessId)|$($_.ParentProcessId)"
}
"""

_TASKKILL_PROCESS_NOT_FOUND = 128


def _automation_process_snapshot() -> dict[int, int | None]:
    if sys.platform != "win32":
        return {}
    executable = (
        shutil.which("pwsh")
        or shutil.which("powershell.exe")
        or shutil.which("powershell")
    )
    if executable is None:
        raise OfficeCleanupError(
            "PowerShell is required for Office ownership discovery",
        )
    try:
        result = subprocess.run(
            [
                executable,
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                _AUTOMATION_PROCESS_SCRIPT,
            ],
            capture_output=True,
            check=False,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=OFFICE_CLEANUP_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise OfficeCleanupError(
            "Office ownership discovery timed out",
        ) from exc
    except OSError as exc:
        raise OfficeCleanupError(
            f"Office ownership discovery failed: {exc}",
        ) from exc
    if result.returncode != 0:
        raise OfficeCleanupError(
            "Office ownership discovery exited with code "
            f"{result.returncode}",
        )
    snapshot: dict[int, int | None] = {}
    for row in result.stdout.splitlines():
        process_id_text, separator, parent_id_text = row.strip().partition("|")
        if not separator:
            continue
        try:
            process_id = int(process_id_text)
            parent_id = int(parent_id_text) if parent_id_text else None
        except ValueError:
            continue
        snapshot[process_id] = parent_id
    return snapshot


def _terminate_new_automation_processes(
    baseline: dict[int, int | None],
) -> None:
    current = _automation_process_snapshot()
    owned = {
        process_id: parent_id
        for process_id, parent_id in current.items()
        if process_id not in baseline
    }
    roots = sorted(
        process_id
        for process_id, parent_id in owned.items()
        if parent_id not in owned
    )
    failures: list[str] = []
    for process_id in roots:
        try:
            result = subprocess.run(
                ["taskkill", "/PID", str(process_id), "/T", "/F"],
                capture_output=True,
                check=False,
                timeout=OFFICE_CLEANUP_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            failures.append(f"PID {process_id} termination timed out")
        except OSError as exc:
            failures.append(f"PID {process_id} termination failed: {exc}")
        else:
            if result.returncode == _TASKKILL_PROCESS_NOT_FOUND:
                # The Office process exited after the ownership snapshot and
                # before taskkill ran. There is nothing left to clean up.
                continue
            if result.returncode != 0:
                failures.append(
                    f"PID {process_id} termination exited with code "
                    f"{result.returncode}",
                )
    if failures:
        raise OfficeCleanupError(
            "Owned Office process cleanup failed: " + "; ".join(failures),
        )


def _office_process_ids(application: OfficeApplication) -> set[int]:
    if sys.platform != "win32":
        return set()
    executable = shutil.which("powershell.exe") or shutil.which("powershell")
    if executable is None:
        raise OfficeCleanupError(
            f"{application}: PowerShell is required for Office cleanup",
        )
    script = (
        "$target = '"
        + _OFFICE_IMAGES[application]
        + "'; "
        "Get-CimInstance Win32_Process -Filter \"Name='$target'\" | "
        "Where-Object { "
        "$_.CommandLine -like '*/automation*' -or "
        "$_.CommandLine -like '*-Embedding*' "
        "} | "
        "Select-Object -ExpandProperty ProcessId"
    )
    try:
        result = subprocess.run(
            [
                executable,
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                script,
            ],
            capture_output=True,
            check=False,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=OFFICE_CLEANUP_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise OfficeCleanupError(
            f"{application}: process discovery timed out",
        ) from exc
    except OSError as exc:
        raise OfficeCleanupError(
            f"{application}: process discovery failed: {exc}",
        ) from exc
    if result.returncode != 0:
        raise OfficeCleanupError(
            f"{application}: process discovery exited with code "
            f"{result.returncode}",
        )
    ids: set[int] = set()
    for row in result.stdout.splitlines():
        with contextlib.suppress(ValueError):
            ids.add(int(row.strip()))
    return ids


def _terminate_office_automation_processes(
    application: OfficeApplication,
) -> None:
    failures: list[str] = []
    for process_id in _office_process_ids(application):
        try:
            result = subprocess.run(
                ["taskkill", "/PID", str(process_id), "/F"],
                capture_output=True,
                check=False,
                timeout=OFFICE_CLEANUP_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            failures.append(f"PID {process_id} termination timed out")
        except OSError as exc:
            failures.append(f"PID {process_id} termination failed: {exc}")
        else:
            if result.returncode != 0:
                failures.append(
                    f"PID {process_id} termination exited with code "
                    f"{result.returncode}",
                )
    if failures:
        raise OfficeCleanupError(
            f"{application}: " + "; ".join(failures),
        )


def cleanup_office_automation_processes() -> None:
    failures: list[str] = []
    for application in _OFFICE_IMAGES:
        try:
            _terminate_office_automation_processes(application)
        except Exception as exc:  # noqa: BLE001 - report all application failures
            failures.append(f"{application}: {exc}")
    if failures:
        raise OfficeCleanupError(
            "Office cleanup failed: " + "; ".join(failures),
        )


class PowerShellComRunner:
    """Execute a bounded PowerShell COM script in a dedicated process."""

    def run(
        self,
        application: OfficeApplication,
        source: Path,
        output: Path,
        operation: OfficeOperation,
        timeout_seconds: int,
    ) -> None:
        executable = shutil.which("powershell.exe") or shutil.which("powershell")
        if executable is None:
            raise OfficeUnavailableError(
                "OFFICE_POWERSHELL_UNAVAILABLE",
                "PowerShell is required for Office COM execution",
            )
        encoded = base64.b64encode(
            _POWERSHELL_SCRIPT.encode("utf-16le"),
        ).decode("ascii")
        environment = os.environ.copy()
        environment.update(
            {
                "DOC_AGENT_COM_SOURCE": str(source),
                "DOC_AGENT_COM_OUTPUT": str(output),
                "DOC_AGENT_COM_APPLICATION": application,
                "DOC_AGENT_COM_OPERATION": operation,
            },
        )
        launcher_managed = os.environ.get(LAUNCHER_MANAGED_ENV) == "1"
        ownership_baseline: dict[int, int | None] | None = None
        if launcher_managed:
            try:
                ownership_baseline = _automation_process_snapshot()
            except OfficeCleanupError as exc:
                raise OfficeUnavailableError(
                    "OFFICE_OWNERSHIP_UNAVAILABLE",
                    "Managed Office process ownership could not be established",
                ) from exc
        creation_flags = (
            subprocess.CREATE_NEW_PROCESS_GROUP
            if sys.platform == "win32"
            else 0
        )
        process = subprocess.Popen(
            [
                executable,
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-EncodedCommand",
                encoded,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=environment,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creation_flags,
        )
        stdout = ""
        stderr = ""
        timeout_error: subprocess.TimeoutExpired | None = None
        cleanup_failures: list[str] = []
        try:
            try:
                stdout, stderr = process.communicate(timeout=timeout_seconds)
            except subprocess.TimeoutExpired as exc:
                timeout_error = exc
                try:
                    _terminate_process_tree(process)
                except Exception as cleanup_exc:  # noqa: BLE001 - keep primary error
                    cleanup_failures.append(
                        f"PowerShell process tree: {cleanup_exc}",
                    )
                try:
                    process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(OSError):
                        process.kill()
                    try:
                        process.communicate(timeout=1)
                    except subprocess.TimeoutExpired as cleanup_exc:
                        cleanup_failures.append(
                            f"PowerShell process: {cleanup_exc}",
                        )
                except Exception as cleanup_exc:  # noqa: BLE001 - keep primary error
                    cleanup_failures.append(
                        f"PowerShell process: {cleanup_exc}",
                    )
        finally:
            if ownership_baseline is not None:
                try:
                    _terminate_new_automation_processes(ownership_baseline)
                except Exception as cleanup_exc:  # noqa: BLE001 - aggregate cleanup
                    cleanup_failures.append(
                        f"Office process reconciliation: {cleanup_exc}",
                    )
            elif timeout_error is not None:
                try:
                    _terminate_office_automation_processes(application)
                except Exception as cleanup_exc:  # noqa: BLE001 - aggregate cleanup
                    cleanup_failures.append(
                        f"Office automation cleanup: {cleanup_exc}",
                    )

        cleanup_context = (
            " Cleanup failures: " + "; ".join(cleanup_failures)
            if cleanup_failures
            else ""
        )
        if timeout_error is not None:
            raise OfficeComTimeoutError(
                "OFFICE_TIMEOUT",
                f"Office {application} operation exceeded "
                f"{timeout_seconds} seconds.{cleanup_context}",
            ) from timeout_error
        if process.returncode != 0:
            del stdout
            detail = (stderr or "")[-_MAX_CAPTURE_CHARS:].strip()
            raise OfficeComError(
                "OFFICE_COM_FAILED",
                f"Office {application} operation failed"
                + (f": {detail}" if detail else "")
                + cleanup_context,
            )
        if cleanup_failures:
            raise OfficeCleanupError(
                "Managed Office cleanup failed after a successful operation: "
                + "; ".join(cleanup_failures),
            )


class OfficeComGate:
    """Only one Office COM operation may run at a time."""

    def __init__(
        self,
        *,
        timeout_seconds: int,
        runner: OfficeComRunner | None = None,
        platform: str | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self._timeout_seconds = timeout_seconds
        self._runner = runner or PowerShellComRunner()
        self._platform = platform or sys.platform

    def render_word_to_pdf(
        self,
        source_path: str | Path,
        output_path: str | Path,
        workspace_root: str | Path,
    ) -> Path:
        return self._execute(
            "word",
            "pdf",
            source_path,
            output_path,
            workspace_root,
            ".docx",
            ".pdf",
        )

    def update_word_fields(
        self,
        source_path: str | Path,
        output_path: str | Path,
        workspace_root: str | Path,
    ) -> Path:
        return self._execute(
            "word",
            "fields",
            source_path,
            output_path,
            workspace_root,
            ".docx",
            ".docx",
        )

    def render_excel_to_pdf(
        self,
        source_path: str | Path,
        output_path: str | Path,
        workspace_root: str | Path,
    ) -> Path:
        return self._execute(
            "excel",
            "pdf",
            source_path,
            output_path,
            workspace_root,
            ".xlsx",
            ".pdf",
        )

    def recalculate_excel(
        self,
        source_path: str | Path,
        output_path: str | Path,
        workspace_root: str | Path,
    ) -> Path:
        return self._execute(
            "excel",
            "recalculate",
            source_path,
            output_path,
            workspace_root,
            ".xlsx",
            ".xlsx",
        )

    def render_powerpoint_to_pdf(
        self,
        source_path: str | Path,
        output_path: str | Path,
        workspace_root: str | Path,
    ) -> Path:
        return self._execute(
            "powerpoint",
            "pdf",
            source_path,
            output_path,
            workspace_root,
            ".pptx",
            ".pdf",
        )

    def _execute(
        self,
        application: OfficeApplication,
        operation: OfficeOperation,
        source_path: str | Path,
        output_path: str | Path,
        workspace_root: str | Path,
        source_suffix: str,
        output_suffix: str,
    ) -> Path:
        if self._platform != "win32":
            raise OfficeUnavailableError(
                "OFFICE_UNSUPPORTED_PLATFORM",
                "Office COM is only supported on Windows",
            )
        root = Path(workspace_root).expanduser().resolve()
        try:
            source = ensure_within(root, Path(source_path))
            output = ensure_within(root, Path(output_path))
        except PathForbiddenError as exc:
            raise OfficeComError("PATH_FORBIDDEN", str(exc)) from exc
        if source == output:
            raise OfficeComError(
                "OUTPUT_OVERWRITES_SOURCE",
                "Office output must be a new file",
            )
        if not source.is_file():
            raise OfficeComError("FILE_NOT_FOUND", "Office source file does not exist")
        if source.suffix.lower() != source_suffix:
            raise OfficeComError(
                "UNSUPPORTED_FORMAT",
                f"Expected a {source_suffix} source file",
            )
        if output.suffix.lower() != output_suffix:
            raise OfficeComError(
                "UNSUPPORTED_FORMAT",
                f"Expected a {output_suffix} output file",
            )
        if output.exists():
            raise ValueError("Office output already exists")

        source_hash = _sha256(source)
        output.parent.mkdir(parents=True, exist_ok=True)
        com_source = source
        working_copy: Path | None = None
        if application == "excel":
            working_copy = source.with_name(
                f".{source.name}.{uuid4().hex}.working{source.suffix}",
            )
            shutil.copy2(source, working_copy)
            com_source = working_copy
        temporary_dir = root / ".office-tmp"
        temporary_dir.mkdir(parents=True, exist_ok=True)
        # Word's COM exporter still uses legacy MAX_PATH handling. Keep the
        # temporary output near the workspace root instead of the deeply
        # nested task staging directory represented by ``output.parent``.
        temporary = temporary_dir / f"{uuid4().hex}{output.suffix}"
        try:
            with _COM_SEMAPHORE:
                self._runner.run(
                    application,
                    com_source,
                    temporary,
                    operation,
                    self._timeout_seconds,
                )
            if not temporary.is_file() or temporary.stat().st_size == 0:
                raise OfficeComError(
                    "OFFICE_OUTPUT_MISSING",
                    "Office did not produce a usable output file",
                )
            if _sha256(source) != source_hash:
                raise OfficeComError(
                    "SOURCE_CHANGED",
                    "Office source changed during processing",
                )
            os.replace(temporary, output)
        except (OfficeComError, ValueError):
            raise
        except Exception as exc:
            raise OfficeComError(
                "OFFICE_COM_FAILED",
                f"Office {application} operation failed: {exc}",
            ) from exc
        finally:
            if temporary.exists():
                temporary.unlink()
            if working_copy is not None and working_copy.exists():
                working_copy.unlink()
        return output
