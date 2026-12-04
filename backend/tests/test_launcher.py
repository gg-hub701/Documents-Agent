# pyright: basic

from __future__ import annotations

import os
import signal
import subprocess
import sys
import urllib.error
from email.message import Message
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
        wait_always_times_out: bool = False,
        stays_alive_after_kill: bool = False,
    ) -> None:
        self.name = name
        self.events = events
        self.exit_after = exit_after
        self.exits_on_signal = exits_on_signal
        self.wait_times_out = wait_times_out
        self.wait_always_times_out = wait_always_times_out
        self.stays_alive_after_kill = stays_alive_after_kill
        self.pid: int | None = None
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
        if not self.stays_alive_after_kill:
            self.exit_code = 1

    def wait(self, timeout: float) -> int:
        del timeout
        self.waits += 1
        if self.wait_always_times_out or (
            self.wait_times_out and self.waits == 1
        ):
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


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows process-group behavior",
)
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
    assert events[-2:] == [
        "stop:worker",
        "stop:api",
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
        assert kwargs["env"]["DOC_AGENT_LAUNCHER_MANAGED"] == "1"


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows process-group behavior",
)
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
    )

    assert code != 0
    assert "browser" not in events
    assert events[-2:] == [
        "stop:worker",
        "stop:api",
    ]


def test_launcher_rejects_health_observed_after_deadline(
    tmp_path: Path,
) -> None:
    events: list[str] = []
    frontend_dist = _frontend_dist(tmp_path)
    now = [0.0]
    probe_times: list[float] = []

    def health_probe(_url: str) -> bool:
        probe_times.append(now[0])
        return len(probe_times) > 1

    def sleep(_seconds: float) -> None:
        now[0] += 1.1

    code = run_launcher(
        LauncherConfig(
            root=tmp_path,
            frontend_dist=frontend_dist,
            health_timeout_seconds=1.0,
            health_interval_seconds=1.0,
        ),
        migrate=lambda: None,
        office_probe=lambda: "available",
        process_factory=lambda command, **_kwargs: FakeProcess(
            _process_name(command),
            events,
            exit_after=-1,
        ),
        health_probe=health_probe,
        browser_open=lambda _url: events.append("browser"),
        sleep=sleep,
        monotonic=lambda: now[0],
        shutdown_requested=lambda: "browser" in events,
    )

    assert code != 0
    assert probe_times == [0.0]
    assert "browser" not in events


def test_launcher_bounds_default_health_probe_to_remaining_deadline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    frontend_dist = _frontend_dist(tmp_path)
    now = [0.0]
    timeout_seconds = 0.25
    calls: list[tuple[float, float]] = []

    class Response:
        status = 503

        def __enter__(self) -> Response:
            return self

        def __exit__(
            self,
            _exc_type: object,
            _exc: object,
            _traceback: object,
        ) -> None:
            pass

    def fake_urlopen(_url: str, *, timeout: float) -> Response:
        calls.append((now[0], timeout))
        return Response()

    monkeypatch.setattr(
        launcher_module.urllib.request,
        "urlopen",
        fake_urlopen,
    )

    code = run_launcher(
        LauncherConfig(
            root=tmp_path,
            frontend_dist=frontend_dist,
            health_timeout_seconds=timeout_seconds,
            health_interval_seconds=0.1,
        ),
        migrate=lambda: None,
        office_probe=lambda: "available",
        process_factory=lambda command, **_kwargs: FakeProcess(
            _process_name(command),
            events,
            exit_after=-1,
        ),
        browser_open=lambda _url: events.append("browser"),
        sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
        monotonic=lambda: now[0],
        shutdown_requested=lambda: False,
    )

    assert code != 0
    assert calls
    for observed_at, probe_timeout in calls:
        assert observed_at < timeout_seconds
        assert probe_timeout <= timeout_seconds - observed_at


def test_launcher_reports_last_http_status_on_health_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    events: list[str] = []
    frontend_dist = _frontend_dist(tmp_path)
    now = [0.0]

    def fake_urlopen(
        url: str,
        *,
        timeout: float,
    ) -> object:
        del timeout
        raise urllib.error.HTTPError(
            url,
            503,
            "Service Unavailable",
            hdrs=Message(),
            fp=None,
        )

    monkeypatch.setattr(
        launcher_module.urllib.request,
        "urlopen",
        fake_urlopen,
    )

    code = run_launcher(
        LauncherConfig(
            root=tmp_path,
            frontend_dist=frontend_dist,
            health_timeout_seconds=0.3,
            health_interval_seconds=0.1,
        ),
        migrate=lambda: None,
        office_probe=lambda: "available",
        process_factory=lambda command, **_kwargs: FakeProcess(
            _process_name(command),
            events,
            exit_after=-1,
        ),
        browser_open=lambda _url: events.append("browser"),
        sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
        monotonic=lambda: now[0],
        shutdown_requested=lambda: False,
    )

    assert code != 0
    assert "HTTP 503" in capsys.readouterr().out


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
    )

    assert code != 0
    assert "browser" not in events
    assert "health" not in events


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
    )

    assert code != 0
    assert events == []


@pytest.mark.parametrize(
    "reference",
    [
        '<script type="module" src="/assets/missing.js"></script>',
        '<script type="module" src="//127.0.0.1:8000/assets/missing.js"></script>',
        '<link rel="stylesheet" href="/assets/missing.css">',
        '<link rel="modulepreload" href="/assets/missing.js">',
    ],
)
def test_launcher_rejects_missing_referenced_frontend_asset(
    tmp_path: Path,
    reference: str,
) -> None:
    events: list[str] = []
    frontend_dist = tmp_path / "frontend" / "dist"
    frontend_dist.mkdir(parents=True)
    (frontend_dist / "index.html").write_text(
        f'<div id="root"></div>{reference}',
        encoding="utf-8",
    )

    code = run_launcher(
        LauncherConfig(root=tmp_path, frontend_dist=frontend_dist),
        migrate=lambda: events.append("migrate"),
        office_probe=lambda: events.append("office") or "available",
        process_factory=lambda command, **_kwargs: FakeProcess(
            _process_name(command),
            events,
            exit_after=1,
        ),
        health_probe=lambda _url: False,
        sleep=lambda _seconds: None,
        shutdown_requested=lambda: False,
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
    )

    assert code == 0
    assert "unavailable" in capsys.readouterr().out.lower()
    assert "start:worker" in events


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows process-group behavior",
)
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
    )

    assert code == 0
    assert "kill:worker" in events
    assert "kill:api" in events
    assert events.index("kill:worker") < events.index("kill:api")


def test_forced_shutdown_terminates_each_owned_process_tree_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    processes: list[FakeProcess] = []
    taskkill_calls: list[list[str]] = []
    frontend_dist = _frontend_dist(tmp_path)
    monkeypatch.setattr(launcher_module.sys, "platform", "win32")

    def factory(command: list[str], **_kwargs: Any) -> FakeProcess:
        process = FakeProcess(
            _process_name(command),
            events,
            exit_after=-1,
            exits_on_signal=False,
            wait_times_out=True,
        )
        process.pid = 4300 + len(processes)
        processes.append(process)
        return process

    def fake_run(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[bytes]:
        del kwargs
        taskkill_calls.append(command)
        target_pid = int(command[2])
        next(
            process
            for process in processes
            if process.pid == target_pid  # type: ignore[attr-defined]
        ).exit_code = 1
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(launcher_module.subprocess, "run", fake_run)

    code = run_launcher(
        LauncherConfig(
            root=tmp_path,
            frontend_dist=frontend_dist,
            stop_timeout_seconds=1.0,
        ),
        migrate=lambda: None,
        office_probe=lambda: "available",
        process_factory=factory,
        health_probe=lambda _url: True,
        browser_open=lambda _url: events.append("browser"),
        sleep=lambda _seconds: None,
        shutdown_requested=lambda: "browser" in events,
    )

    assert code == 0
    assert taskkill_calls == [
        ["taskkill", "/PID", "4300", "/T", "/F"],
        ["taskkill", "/PID", "4301", "/T", "/F"],
    ]


def test_launcher_uses_one_overall_stop_deadline_for_both_children(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    processes: list[FakeProcess] = []
    waits: list[tuple[str, float]] = []
    now = [0.0]
    frontend_dist = _frontend_dist(tmp_path)
    monkeypatch.setattr(launcher_module.sys, "platform", "win32")

    class TimedProcess(FakeProcess):
        def __init__(self, name: str) -> None:
            super().__init__(
                name,
                events,
                exit_after=-1,
                exits_on_signal=False,
            )
            self.pid = 4310 if name == "worker" else 4311

        def wait(self, timeout: float) -> int:
            waits.append((self.name, timeout))
            now[0] += timeout
            if self.exit_code is None:
                raise subprocess.TimeoutExpired(cmd=self.name, timeout=timeout)
            return self.exit_code

    def factory(command: list[str], **_kwargs: Any) -> TimedProcess:
        process = TimedProcess(_process_name(command))
        processes.append(process)
        return process

    def fake_run(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[bytes]:
        del kwargs
        if command[:1] == ["taskkill"]:
            target_pid = int(command[2])
            next(
                process
                for process in processes
                if process.pid == target_pid
            ).exit_code = 1
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(launcher_module.subprocess, "run", fake_run)

    code = run_launcher(
        LauncherConfig(
            root=tmp_path,
            frontend_dist=frontend_dist,
            stop_timeout_seconds=2.0,
        ),
        migrate=lambda: None,
        office_probe=lambda: "available",
        process_factory=factory,
        health_probe=lambda _url: True,
        browser_open=lambda _url: events.append("browser"),
        sleep=lambda _seconds: None,
        shutdown_requested=lambda: "browser" in events,
        monotonic=lambda: now[0],
    )

    assert code == 0
    assert now[0] <= 2.0
    assert sum(timeout for _name, timeout in waits) <= 2.0
    assert waits[0][0] == "worker"
    assert waits[-1][0] == "api"


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows process-tree termination behavior",
)
def test_launcher_returns_nonzero_when_child_survives_kill(
    tmp_path: Path,
) -> None:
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
            wait_always_times_out=True,
            stays_alive_after_kill=True,
        ),
        health_probe=lambda _url: True,
        browser_open=lambda _url: events.append("browser"),
        sleep=lambda _seconds: None,
        shutdown_requested=lambda: "browser" in events,
    )

    assert code != 0
    assert "kill:worker" in events
    assert "kill:api" in events


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows process-tree cleanup behavior",
)
def test_launcher_returns_nonzero_when_owned_tree_cleanup_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    processes: list[FakeProcess] = []
    frontend_dist = _frontend_dist(tmp_path)
    monkeypatch.setattr(launcher_module.sys, "platform", "win32")

    def factory(command: list[str], **_kwargs: Any) -> FakeProcess:
        process = FakeProcess(
            _process_name(command),
            events,
            exit_after=-1,
            exits_on_signal=False,
            wait_times_out=True,
            stays_alive_after_kill=True,
        )
        process.pid = 4320 + len(processes)
        processes.append(process)
        return process

    monkeypatch.setattr(
        launcher_module.subprocess,
        "run",
        lambda command, **_kwargs: subprocess.CompletedProcess(command, 5),
    )

    code = run_launcher(
        LauncherConfig(root=tmp_path, frontend_dist=frontend_dist),
        migrate=lambda: None,
        office_probe=lambda: "available",
        process_factory=factory,
        health_probe=lambda _url: True,
        browser_open=lambda _url: events.append("browser"),
        sleep=lambda _seconds: None,
        shutdown_requested=lambda: "browser" in events,
    )

    assert code != 0
    assert "kill:worker" in events
    assert "kill:api" in events


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows process-group behavior",
)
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
    )

    assert code == 0
    assert events[-2:] == [
        "stop:worker",
        "stop:api",
    ]
