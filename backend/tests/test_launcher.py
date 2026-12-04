# pyright: basic

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

import app.launcher as launcher_module
import pytest
from app.launcher import LauncherConfig, run_launcher


class FakeProcess:
    def __init__(
        self,
        name: str,
        events: list[str],
        exit_after: int,
        *,
        exits_on_signal: bool = True,
        wait_times_out: bool = False,
    ) -> None:
        self.name = name
        self.events = events
        self.exit_after = exit_after
        self.exits_on_signal = exits_on_signal
        self.wait_times_out = wait_times_out
        self.polls = 0
        self.exit_code: int | None = None
        self.waits = 0
        self.signals: list[object] = []

    def poll(self) -> int | None:
        self.polls += 1
        if self.exit_after >= 0 and self.polls >= self.exit_after:
            self.exit_code = 9
        return self.exit_code

    def send_signal(self, value: object) -> None:
        self.signals.append(value)
        self.events.append(f"stop:{self.name}")
        if self.exits_on_signal:
            self.exit_code = 0

    def terminate(self) -> None:
        self.events.append(f"terminate:{self.name}")
        self.exit_code = 0

    def kill(self) -> None:
        self.events.append(f"kill:{self.name}")
        self.exit_code = 1

    def wait(self, timeout: float) -> int:
        del timeout
        self.waits += 1
        if self.wait_times_out and self.waits == 1:
            raise subprocess.TimeoutExpired(cmd=self.name, timeout=0.1)
        return self.exit_code or 0


def _frontend_dist(root: Path) -> Path:
    frontend_dist = root / "frontend" / "dist"
    frontend_dist.mkdir(parents=True)
    (frontend_dist / "index.html").write_text(
        '<div id="root"></div>',
        encoding="utf-8",
    )
    return frontend_dist


def _process_name(command: list[str]) -> str:
    return "worker" if "app.worker.main" in command else "api"


def test_launcher_starts_and_stops_in_required_order(
    tmp_path: Path,
) -> None:
    events: list[str] = []
    commands: list[list[str]] = []
    process_kwargs: list[dict[str, Any]] = []
    frontend_dist = _frontend_dist(tmp_path)

    def factory(command: list[str], **kwargs: Any) -> FakeProcess:
        name = _process_name(command)
        events.append(f"start:{name}")
        commands.append(command)
        process_kwargs.append(kwargs)
        return FakeProcess(name, events, exit_after=-1)

    code = run_launcher(
        LauncherConfig(
            root=tmp_path,
            frontend_dist=frontend_dist,
            host="127.0.0.1",
            port=8000,
        ),
        migrate=lambda: events.append("migrate"),
        office_probe=lambda: events.append("office") or "available",
        process_factory=factory,
        health_probe=lambda _url: events.append("health") or True,
        browser_open=lambda _url: events.append("browser"),
        sleep=lambda _seconds: None,
        shutdown_requested=lambda: "browser" in events,
        cleanup_office=lambda: events.append("office-cleanup"),
    )

    assert code == 0
    assert events[:6] == [
        "office",
        "migrate",
        "start:worker",
        "start:api",
        "health",
        "browser",
    ]
    assert events[-3:] == [
        "stop:worker",
        "stop:api",
        "office-cleanup",
    ]
    assert commands == [
        [sys.executable, "-m", "app.worker.main"],
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.api.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            "8000",
            "--no-access-log",
        ],
    ]
    expected_paths = [str(tmp_path.resolve()), str((tmp_path / "backend").resolve())]
    for kwargs in process_kwargs:
        python_path = kwargs["env"]["PYTHONPATH"].split(os.pathsep)
        assert expected_paths[0] in python_path
        assert expected_paths[1] in python_path
        assert kwargs["cwd"] == tmp_path.resolve()


def test_launcher_does_not_open_browser_when_health_times_out(
    tmp_path: Path,
) -> None:
    events: list[str] = []
    frontend_dist = _frontend_dist(tmp_path)
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    code = run_launcher(
        LauncherConfig(
            root=tmp_path,
            frontend_dist=frontend_dist,
            host="127.0.0.1",
            port=8000,
            health_timeout_seconds=1.0,
            health_interval_seconds=0.1,
        ),
        migrate=lambda: events.append("migrate"),
        office_probe=lambda: "available",
        process_factory=lambda command, **_kwargs: FakeProcess(
            _process_name(command),
            events,
            exit_after=-1,
        ),
        health_probe=lambda _url: False,
        browser_open=lambda _url: events.append("browser"),
        sleep=sleep,
        monotonic=lambda: now[0],
        shutdown_requested=lambda: False,
        cleanup_office=lambda: events.append("office-cleanup"),
    )

    assert code != 0
    assert "browser" not in events
    assert events[-3:] == [
        "stop:worker",
        "stop:api",
        "office-cleanup",
    ]


@pytest.mark.parametrize("failing_name", ["worker", "api"])
def test_launcher_stops_when_a_child_exits_early(
    tmp_path: Path,
    failing_name: str,
) -> None:
    events: list[str] = []
    frontend_dist = _frontend_dist(tmp_path)

    def factory(command: list[str], **_kwargs: Any) -> FakeProcess:
        name = _process_name(command)
        events.append(f"start:{name}")
        return FakeProcess(
            name,
            events,
            exit_after=1 if name == failing_name else -1,
        )

    code = run_launcher(
        LauncherConfig(
            root=tmp_path,
            frontend_dist=frontend_dist,
            host="127.0.0.1",
            port=8000,
        ),
        migrate=lambda: events.append("migrate"),
        office_probe=lambda: "available",
        process_factory=factory,
        health_probe=lambda _url: events.append("health") or True,
        browser_open=lambda _url: events.append("browser"),
        sleep=lambda _seconds: None,
        shutdown_requested=lambda: False,
        cleanup_office=lambda: events.append("office-cleanup"),
    )

    assert code != 0
    assert "browser" not in events
    assert "health" not in events
    assert "office-cleanup" in events


def test_launcher_rejects_missing_frontend_build(tmp_path: Path) -> None:
    events: list[str] = []

    code = run_launcher(
        LauncherConfig(
            root=tmp_path,
            frontend_dist=tmp_path / "missing",
            host="127.0.0.1",
            port=8000,
        ),
        migrate=lambda: events.append("migrate"),
        office_probe=lambda: events.append("office") or "available",
        cleanup_office=lambda: events.append("office-cleanup"),
    )

    assert code != 0
    assert events == []


def test_launcher_rejects_unsupported_python_before_other_work(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    frontend_dist = _frontend_dist(tmp_path)
    monkeypatch.setattr(launcher_module.sys, "version_info", (3, 10, 0))

    code = run_launcher(
        LauncherConfig(root=tmp_path, frontend_dist=frontend_dist),
        migrate=lambda: events.append("migrate"),
        office_probe=lambda: events.append("office") or "available",
        process_factory=lambda *_args, **_kwargs: events.append("process"),
        cleanup_office=lambda: events.append("office-cleanup"),
    )

    assert code != 0
    assert events == []


def test_launcher_warns_but_continues_when_office_is_unavailable(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    events: list[str] = []
    frontend_dist = _frontend_dist(tmp_path)

    code = run_launcher(
        LauncherConfig(root=tmp_path, frontend_dist=frontend_dist),
        migrate=lambda: events.append("migrate"),
        office_probe=lambda: "unavailable",
        process_factory=lambda command, **_kwargs: (
            events.append(f"start:{_process_name(command)}")
            or FakeProcess(
                _process_name(command),
                events,
                exit_after=-1,
            )
        ),
        health_probe=lambda _url: True,
        browser_open=lambda _url: events.append("browser"),
        sleep=lambda _seconds: None,
        shutdown_requested=lambda: "browser" in events,
        cleanup_office=lambda: events.append("office-cleanup"),
    )

    assert code == 0
    assert "unavailable" in capsys.readouterr().out.lower()
    assert "start:worker" in events


def test_launcher_uses_windows_process_groups_and_ctrl_break(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    creation_flags: list[object] = []
    processes: list[FakeProcess] = []
    frontend_dist = _frontend_dist(tmp_path)
    ctrl_break = getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM)
    monkeypatch.setattr(launcher_module.sys, "platform", "win32")
    monkeypatch.setattr(
        launcher_module.subprocess,
        "CREATE_NEW_PROCESS_GROUP",
        512,
        raising=False,
    )

    def factory(command: list[str], **kwargs: Any) -> FakeProcess:
        name = _process_name(command)
        events.append(f"start:{name}")
        creation_flags.append(kwargs.get("creationflags"))
        process = FakeProcess(name, events, exit_after=-1)
        processes.append(process)
        return process

    code = run_launcher(
        LauncherConfig(root=tmp_path, frontend_dist=frontend_dist),
        migrate=lambda: None,
        office_probe=lambda: "available",
        process_factory=factory,
        health_probe=lambda _url: True,
        browser_open=lambda _url: events.append("browser"),
        sleep=lambda _seconds: None,
        shutdown_requested=lambda: "browser" in events,
        cleanup_office=lambda: None,
    )

    assert code == 0
    assert creation_flags == [512, 512]
    assert [process.name for process in processes] == ["worker", "api"]
    assert [process.signals for process in processes] == [
        [ctrl_break],
        [ctrl_break],
    ]


def test_launcher_terminates_children_off_windows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    frontend_dist = _frontend_dist(tmp_path)
    monkeypatch.setattr(launcher_module.sys, "platform", "linux")

    code = run_launcher(
        LauncherConfig(root=tmp_path, frontend_dist=frontend_dist),
        migrate=lambda: None,
        office_probe=lambda: "available",
        process_factory=lambda command, **_kwargs: FakeProcess(
            _process_name(command),
            events,
            exit_after=-1,
        ),
        health_probe=lambda _url: True,
        browser_open=lambda _url: events.append("browser"),
        sleep=lambda _seconds: None,
        shutdown_requested=lambda: "browser" in events,
        cleanup_office=lambda: None,
    )

    assert code == 0
    assert events[-2:] == ["terminate:worker", "terminate:api"]


def test_launcher_kills_a_child_after_stop_timeout(tmp_path: Path) -> None:
    events: list[str] = []
    frontend_dist = _frontend_dist(tmp_path)

    code = run_launcher(
        LauncherConfig(root=tmp_path, frontend_dist=frontend_dist),
        migrate=lambda: None,
        office_probe=lambda: "available",
        process_factory=lambda command, **_kwargs: FakeProcess(
            _process_name(command),
            events,
            exit_after=-1,
            exits_on_signal=False,
            wait_times_out=True,
        ),
        health_probe=lambda _url: True,
        browser_open=lambda _url: events.append("browser"),
        sleep=lambda _seconds: None,
        shutdown_requested=lambda: "browser" in events,
        cleanup_office=lambda: None,
    )

    assert code == 0
    assert "kill:worker" in events
    assert "kill:api" in events
    assert events.index("kill:worker") < events.index("kill:api")


def test_launcher_treats_keyboard_interrupt_as_clean_shutdown(
    tmp_path: Path,
) -> None:
    events: list[str] = []
    frontend_dist = _frontend_dist(tmp_path)

    def shutdown_requested() -> bool:
        if "browser" in events:
            raise KeyboardInterrupt
        return False

    code = run_launcher(
        LauncherConfig(root=tmp_path, frontend_dist=frontend_dist),
        migrate=lambda: None,
        office_probe=lambda: "available",
        process_factory=lambda command, **_kwargs: FakeProcess(
            _process_name(command),
            events,
            exit_after=-1,
        ),
        health_probe=lambda _url: True,
        browser_open=lambda _url: events.append("browser"),
        sleep=lambda _seconds: None,
        shutdown_requested=shutdown_requested,
        cleanup_office=lambda: events.append("office-cleanup"),
    )

    assert code == 0
    assert events[-3:] == [
        "stop:worker",
        "stop:api",
        "office-cleanup",
    ]
