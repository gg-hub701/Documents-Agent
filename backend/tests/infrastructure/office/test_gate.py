# pyright: reportPrivateUsage=false
from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from backend.app.infrastructure.office import gate as gate_module
from backend.app.infrastructure.office.gate import (
    OfficeComGate,
    OfficeComTimeoutError,
    OfficeUnavailableError,
)
from backend.app.infrastructure.office.status import detect_office_status


class RecordingRunner:
    def __init__(self, delay: float = 0.03) -> None:
        self.delay = delay
        self.active = 0
        self.max_active = 0
        self.calls: list[tuple[str, Path, Path, str]] = []
        self._lock = threading.Lock()

    def run(
        self,
        application: str,
        source: Path,
        output: Path,
        operation: str,
        timeout_seconds: int,
    ) -> None:
        del timeout_seconds
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.calls.append((application, source, output, operation))
        try:
            time.sleep(self.delay)
            output.write_bytes(b"%PDF-1.7\n% fake office output\n")
        finally:
            with self._lock:
                self.active -= 1


def test_gate_serializes_com_and_renders_word_to_new_pdf(
    tmp_path: Path,
) -> None:
    runner = RecordingRunner()
    gate = OfficeComGate(
        timeout_seconds=10,
        runner=runner,
        platform="win32",
    )
    sources = [tmp_path / f"source-{index}.docx" for index in range(2)]
    outputs = [tmp_path / f"result-{index}.pdf" for index in range(2)]
    for source in sources:
        source.write_bytes(b"fake docx")

    threads = [
        threading.Thread(
            target=gate.render_word_to_pdf,
            args=(source, output, tmp_path),
        )
        for source, output in zip(sources, outputs, strict=True)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert runner.max_active == 1
    assert len(runner.calls) == 2
    assert all(call[0] == "word" for call in runner.calls)
    assert all(call[3] == "pdf" for call in runner.calls)
    assert all(output.read_bytes().startswith(b"%PDF") for output in outputs)
    assert all(source.read_bytes() == b"fake docx" for source in sources)


def test_gate_keeps_office_temporary_output_below_legacy_windows_path_limit(
    tmp_path: Path,
) -> None:
    class PathLimitedRunner(RecordingRunner):
        def run(
            self,
            application: str,
            source: Path,
            output: Path,
            operation: str,
            timeout_seconds: int,
        ) -> None:
            if len(str(output)) >= 260:
                raise RuntimeError("synthetic Windows relative path limit failure")
            super().run(
                application,
                source,
                output,
                operation,
                timeout_seconds,
            )

    deep = tmp_path
    while len(str(deep / "result.pdf")) < 235:
        deep = deep / ("nested-" + "x" * 32)
    deep.mkdir(parents=True)
    source = deep / "input-0.docx"
    output = deep / "result.pdf"
    source.write_bytes(b"fake docx")
    runner = PathLimitedRunner(delay=0)
    gate = OfficeComGate(
        timeout_seconds=10,
        runner=runner,
        platform="win32",
    )

    gate.render_word_to_pdf(source, output, tmp_path)

    assert output.read_bytes().startswith(b"%PDF")
    assert len(runner.calls) == 1


def test_gate_reports_timeout_and_rejects_overwrite(tmp_path: Path) -> None:
    class TimeoutRunner(RecordingRunner):
        def run(
            self,
            application: str,
            source: Path,
            output: Path,
            operation: str,
            timeout_seconds: int,
        ) -> None:
            del application, output, operation
            del timeout_seconds
            raise OfficeComTimeoutError(
                "OFFICE_TIMEOUT",
                f"COM timed out for {source.name}",
            )

    source = tmp_path / "source.docx"
    output = tmp_path / "result.pdf"
    source.write_bytes(b"fake docx")
    gate = OfficeComGate(
        timeout_seconds=1,
        runner=TimeoutRunner(),
        platform="win32",
    )

    with pytest.raises(OfficeComTimeoutError):
        gate.render_word_to_pdf(source, output, tmp_path)

    output.write_bytes(b"existing")
    with pytest.raises(ValueError, match="already exists"):
        gate.render_word_to_pdf(source, output, tmp_path)


def test_gate_rejects_non_windows_execution(tmp_path: Path) -> None:
    source = tmp_path / "source.docx"
    source.write_bytes(b"fake docx")
    gate = OfficeComGate(
        timeout_seconds=1,
        runner=RecordingRunner(),
        platform="linux",
    )

    with pytest.raises(OfficeUnavailableError):
        gate.render_word_to_pdf(source, tmp_path / "result.pdf", tmp_path)


def test_gate_supports_word_field_updates_and_excel_recalculation(
    tmp_path: Path,
) -> None:
    runner = RecordingRunner(delay=0)
    gate = OfficeComGate(
        timeout_seconds=10,
        runner=runner,
        platform="win32",
    )
    word_source = tmp_path / "source.docx"
    excel_source = tmp_path / "source.xlsx"
    word_source.write_bytes(b"fake docx")
    excel_source.write_bytes(b"fake xlsx")

    gate.update_word_fields(word_source, tmp_path / "fields.docx", tmp_path)
    gate.recalculate_excel(
        excel_source,
        tmp_path / "recalculated.xlsx",
        tmp_path,
    )

    assert [(call[0], call[3]) for call in runner.calls] == [
        ("word", "fields"),
        ("excel", "recalculate"),
    ]
    assert runner.calls[1][1] != excel_source
    assert excel_source.read_bytes() == b"fake xlsx"


def test_windows_timeout_cleanup_terminates_the_full_process_tree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    call_options: list[dict[str, object]] = []

    def record(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        call_options.append(kwargs)
        return subprocess.CompletedProcess(command, 0)

    class Process:
        pid = 4321

        def kill(self) -> None:
            pass

    monkeypatch.setattr(gate_module.sys, "platform", "win32")
    monkeypatch.setattr(gate_module.subprocess, "run", record)
    gate_module._terminate_process_tree(Process())  # type: ignore[arg-type]

    assert calls == [["taskkill", "/PID", "4321", "/T", "/F"]]
    assert call_options[0]["timeout"] == gate_module.OFFICE_CLEANUP_TIMEOUT_SECONDS


def test_windows_timeout_cleanup_rejects_nonzero_taskkill_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kills: list[str] = []

    def failed_taskkill(
        command: list[str],
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            command,
            5,
            stdout="",
            stderr="Access is denied.",
        )

    class Process:
        pid = 4321

        def kill(self) -> None:
            kills.append("killed")

    monkeypatch.setattr(gate_module.sys, "platform", "win32")
    monkeypatch.setattr(gate_module.subprocess, "run", failed_taskkill)

    with pytest.raises(gate_module.OfficeCleanupError, match="exit code 5"):
        gate_module._terminate_process_tree(Process())  # type: ignore[arg-type]

    assert kills == ["killed"]


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows Office process ownership behavior",
)
def test_managed_timeout_terminates_only_new_office_pid_outside_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    snapshot_scripts: list[str] = []
    taskkill_calls: list[list[str]] = []
    snapshots = iter(("100|50\n", "100|50\n200|1264\n"))

    class Process:
        pid = 4322
        returncode: int | None = None
        calls = 0

        def communicate(self, timeout: float) -> tuple[str, str]:
            del timeout
            self.calls += 1
            if self.calls == 1:
                raise subprocess.TimeoutExpired(cmd="powershell", timeout=1)
            self.returncode = 0
            return "", ""

        def kill(self) -> None:
            events.append("kill-root")

    process = Process()

    def fake_which(_name: str) -> str:
        return "pwsh.exe"

    def fake_run(
        command: list[str],
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        if command[0] == "taskkill":
            taskkill_calls.append(command)
            return subprocess.CompletedProcess(command, 0)
        snapshot_scripts.append(command[-1])
        return subprocess.CompletedProcess(
            command,
            0,
            stdout=next(snapshots),
            stderr="",
        )

    def fake_popen(
        *_args: object,
        **_kwargs: object,
    ) -> Process:
        return process

    def record_blanket_sweep(_application: str) -> None:
        events.append("blanket-office-sweep")

    def fail_tree_termination(_process: object) -> None:
        raise gate_module.OfficeCleanupError("synthetic tree termination failure")

    monkeypatch.setenv("DOC_AGENT_LAUNCHER_MANAGED", "1")
    monkeypatch.setattr(gate_module.shutil, "which", fake_which)
    monkeypatch.setattr(gate_module.subprocess, "run", fake_run)
    monkeypatch.setattr(
        gate_module.subprocess,
        "Popen",
        fake_popen,
    )
    monkeypatch.setattr(
        gate_module,
        "_terminate_office_automation_processes",
        record_blanket_sweep,
    )
    monkeypatch.setattr(
        gate_module,
        "_terminate_process_tree",
        fail_tree_termination,
    )

    source = tmp_path / "source.docx"
    source.write_bytes(b"source")
    runner = gate_module.PowerShellComRunner()

    with pytest.raises(OfficeComTimeoutError) as exc_info:
        runner.run(
            "word",
            source,
            tmp_path / "output.pdf",
            "pdf",
            1,
        )

    assert len(snapshot_scripts) == 2
    assert "WPS.EXE" in snapshot_scripts[0]
    assert "EXCEL.EXE" in snapshot_scripts[0]
    assert taskkill_calls == [["taskkill", "/PID", "200", "/T", "/F"]]
    assert "synthetic tree termination failure" in str(exc_info.value)
    assert "blanket-office-sweep" not in events


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows Office process ownership behavior",
)
def test_managed_success_exit_reconciles_new_office_pid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot_scripts: list[str] = []
    taskkill_calls: list[list[str]] = []
    snapshots = iter(("100|50\n", "100|50\n200|1264\n"))

    class Process:
        pid = 4323
        returncode = 0

        def communicate(self, timeout: float) -> tuple[str, str]:
            del timeout
            return "", ""

        def kill(self) -> None:
            pass

    process = Process()

    def fake_which(_name: str) -> str:
        return "pwsh.exe"

    def fake_run(
        command: list[str],
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        if command[0] == "taskkill":
            taskkill_calls.append(command)
            return subprocess.CompletedProcess(command, 0)
        snapshot_scripts.append(command[-1])
        return subprocess.CompletedProcess(
            command,
            0,
            stdout=next(snapshots),
            stderr="",
        )

    def fake_popen(
        *_args: object,
        **_kwargs: object,
    ) -> Process:
        return process

    monkeypatch.setenv("DOC_AGENT_LAUNCHER_MANAGED", "1")
    monkeypatch.setattr(gate_module.shutil, "which", fake_which)
    monkeypatch.setattr(gate_module.subprocess, "run", fake_run)
    monkeypatch.setattr(gate_module.subprocess, "Popen", fake_popen)

    source = tmp_path / "source.docx"
    source.write_bytes(b"source")
    runner = gate_module.PowerShellComRunner()

    runner.run(
        "word",
        source,
        tmp_path / "output.pdf",
        "pdf",
        1,
    )

    assert len(snapshot_scripts) == 2
    assert taskkill_calls == [["taskkill", "/PID", "200", "/T", "/F"]]
    assert ["taskkill", "/PID", "100", "/T", "/F"] not in taskkill_calls


def test_office_reconciliation_preserves_preexisting_automation_pid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    taskkill_calls: list[list[str]] = []

    def snapshot() -> dict[int, int | None]:
        return {100: 50, 200: 1264}

    def fake_run(
        command: list[str],
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        taskkill_calls.append(command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(gate_module, "_automation_process_snapshot", snapshot)
    monkeypatch.setattr(gate_module.subprocess, "run", fake_run)

    gate_module._terminate_new_automation_processes({100: 50})

    assert taskkill_calls == [["taskkill", "/PID", "200", "/T", "/F"]]


def test_office_reconciliation_treats_already_exited_pid_as_clean(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    taskkill_calls: list[list[str]] = []

    def snapshot() -> dict[int, int | None]:
        return {100: 50, 200: 1264}

    def stale_taskkill(
        command: list[str],
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[bytes]:
        taskkill_calls.append(command)
        return subprocess.CompletedProcess(
            command,
            128,
            stdout=b"",
            stderr=b"ERROR: The process \"200\" not found.",
        )

    monkeypatch.setattr(gate_module, "_automation_process_snapshot", snapshot)
    monkeypatch.setattr(gate_module.subprocess, "run", stale_taskkill)

    gate_module._terminate_new_automation_processes({100: 50})

    assert taskkill_calls == [["taskkill", "/PID", "200", "/T", "/F"]]


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell process test")
def test_powershell_runner_kills_real_timed_out_process(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gate_module, "_POWERSHELL_SCRIPT", "Start-Sleep -Seconds 30")
    runner = gate_module.PowerShellComRunner()
    source = tmp_path / "source.docx"
    source.write_bytes(b"source")
    started = time.monotonic()

    with pytest.raises(OfficeComTimeoutError):
        runner.run(
            "word",
            source,
            tmp_path / "output.pdf",
            "pdf",
            1,
        )

    assert time.monotonic() - started < 10


def test_office_process_snapshot_only_tracks_automation_instances(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[list[str]] = []
    call_options: list[dict[str, object]] = []

    def fake_run(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        call_options.append(kwargs)
        return subprocess.CompletedProcess(
            command,
            0,
            stdout="123\n456\n",
            stderr="",
        )

    def fake_which(_: str) -> str:
        return "powershell.exe"

    monkeypatch.setattr(gate_module.sys, "platform", "win32")
    monkeypatch.setattr(gate_module.subprocess, "run", fake_run)
    monkeypatch.setattr(gate_module.shutil, "which", fake_which)

    assert gate_module._office_process_ids("excel") == {123, 456}
    script = commands[0][-1]
    assert "Win32_Process" in script
    assert "/automation" in script
    assert "-Embedding" in script
    assert "EXCEL.EXE" in script
    assert call_options[0]["timeout"] == gate_module.OFFICE_CLEANUP_TIMEOUT_SECONDS


def test_office_process_discovery_requires_powershell(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_powershell(_name: str) -> None:
        return None

    monkeypatch.setattr(gate_module.sys, "platform", "win32")
    monkeypatch.setattr(gate_module.shutil, "which", no_powershell)

    with pytest.raises(gate_module.OfficeCleanupError, match="PowerShell"):
        gate_module._office_process_ids("word")


def test_office_taskkill_cleanup_is_bounded_and_reports_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    def process_ids(_application: str) -> set[int]:
        return {123}

    def timed_out(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[bytes]:
        calls.append(kwargs)
        timeout = kwargs.get("timeout")
        assert isinstance(timeout, float)
        raise subprocess.TimeoutExpired(command, timeout)

    monkeypatch.setattr(gate_module, "_office_process_ids", process_ids)
    monkeypatch.setattr(gate_module.subprocess, "run", timed_out)

    with pytest.raises(RuntimeError, match="word"):
        gate_module._terminate_office_automation_processes("word")

    assert calls[0]["timeout"] == gate_module.OFFICE_CLEANUP_TIMEOUT_SECONDS


def test_cleanup_continues_after_failure_and_raises_aggregate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def terminate(application: str) -> None:
        calls.append(application)
        if application == "excel":
            raise RuntimeError("excel cleanup failed")

    monkeypatch.setattr(
        gate_module,
        "_terminate_office_automation_processes",
        terminate,
    )

    with pytest.raises(RuntimeError, match="excel cleanup failed"):
        gate_module.cleanup_office_automation_processes()

    assert calls == ["word", "excel", "powerpoint"]


def test_cleanup_covers_all_office_automation_applications(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        gate_module,
        "_terminate_office_automation_processes",
        calls.append,
    )

    gate_module.cleanup_office_automation_processes()

    assert calls == ["word", "excel", "powerpoint"]


@pytest.mark.skipif(
    sys.platform != "win32" or detect_office_status().status != "available",
    reason="requires Windows with Microsoft Excel",
)
def test_real_hung_excel_automation_is_terminated_on_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        gate_module,
        "_POWERSHELL_SCRIPT",
        (
            "$app = New-Object -ComObject Excel.Application; "
            "$app.Visible = $false; "
            "Start-Sleep -Seconds 30"
        ),
    )
    source = tmp_path / "source.xlsx"
    source.write_bytes(b"source")
    runner = gate_module.PowerShellComRunner()

    try:
        with pytest.raises(OfficeComTimeoutError):
            runner.run(
                "excel",
                source,
                tmp_path / "output.pdf",
                "pdf",
                2,
            )
        deadline = time.monotonic() + 5
        while gate_module._office_process_ids("excel") and time.monotonic() < deadline:
            time.sleep(0.1)
        assert gate_module._office_process_ids("excel") == set()
    finally:
        gate_module._terminate_office_automation_processes("excel")
