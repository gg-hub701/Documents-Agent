from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Literal, Protocol, cast
from urllib.parse import SplitResult, unquote, urlsplit

from alembic import command
from alembic.config import Config as AlembicConfig

from app.infrastructure.office.gate import LAUNCHER_MANAGED_ENV
from app.infrastructure.office.status import detect_office_status
from app.infrastructure.paths import PathForbiddenError, resolve_relative_path
from app.settings import AppSettings

HealthOutcome = Literal["healthy", "timeout", "shutdown", "child-exit"]


class _LauncherProcess(Protocol):
    pid: int | None

    def poll(self) -> int | None: ...

    def send_signal(self, signal_number: int) -> None: ...

    def terminate(self) -> None: ...

    def kill(self) -> None: ...

    def wait(self, timeout: float) -> int: ...


@dataclass(frozen=True, slots=True)
class LauncherConfig:
    root: Path
    frontend_dist: Path
    host: str = "127.0.0.1"
    port: int = 8000
    health_timeout_seconds: float = 30.0
    health_interval_seconds: float = 0.25
    stop_timeout_seconds: float = 10.0


@dataclass(frozen=True, slots=True)
class _HealthProbeResult:
    healthy: bool
    detail: str | None = None


class _FrontendReferenceParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.references: list[str] = []

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        attributes = dict(attrs)
        script_source = attributes.get("src")
        if tag == "script" and script_source:
            self.references.append(script_source)
        if tag != "link":
            return
        relationships = set((attributes.get("rel") or "").lower().split())
        href = attributes.get("href")
        if href and relationships.intersection({"stylesheet", "modulepreload"}):
            self.references.append(href)


def run_launcher(
    config: LauncherConfig,
    *,
    migrate: Callable[[], None] | None = None,
    office_probe: Callable[[], str] | None = None,
    process_factory: Callable[..., object] | None = None,
    health_probe: Callable[[str], bool] | None = None,
    browser_open: Callable[[str], object] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    shutdown_requested: Callable[[], bool] | None = None,
) -> int:
    root = config.root.expanduser().resolve()
    frontend_dist = _resolve_path(root, config.frontend_dist)
    worker: _LauncherProcess | None = None
    api: _LauncherProcess | None = None
    launched = False
    should_shutdown = shutdown_requested or (lambda: False)
    base_url = _http_url(config.host, config.port)
    health_url = f"{base_url}/health"
    exit_code = 1

    try:
        if sys.version_info[:2] != (3, 11):
            major, minor = sys.version_info[:2]
            print(
                f"Python 3.11.x is required; current version is {major}.{minor}.",
            )
            return 1
        if not (frontend_dist / "index.html").is_file():
            print(
                f"Frontend build is missing: {frontend_dist / 'index.html'}. "
                "Run the frontend build before starting.",
            )
            return 1
        asset_error = _validate_frontend_references(
            frontend_dist,
            host=config.host,
            port=config.port,
        )
        if asset_error is not None:
            print(
                f"Frontend build is incomplete: {asset_error}. "
                "Run the frontend build before starting.",
            )
            return 1

        probe_office = office_probe or _default_office_probe
        try:
            office_status = probe_office()
        except Exception as exc:  # noqa: BLE001 - Office is an optional dependency
            office_status = "unknown"
            print(f"Warning: Office preflight failed: {exc}")
        else:
            if office_status == "available":
                print("Office preflight: available.")
            else:
                print(f"Warning: Office preflight: {office_status}.")

        migration = migrate or (lambda: _run_migrations(root))
        try:
            migration()
        except Exception as exc:  # noqa: BLE001 - report migration failure visibly
            print(f"Database migration failed: {exc}")
            return 1

        factory = process_factory or subprocess.Popen
        child_environment = _child_environment(root)
        creation_flags = _creation_flags()
        try:
            worker = _spawn(
                factory,
                [sys.executable, "-m", "app.worker.main"],
                root=root,
                environment=child_environment,
                creation_flags=creation_flags,
            )
            launched = True
            api = _spawn(
                factory,
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "app.api.main:app",
                    "--host",
                    config.host,
                    "--port",
                    str(config.port),
                    "--no-access-log",
                ],
                root=root,
                environment=child_environment,
                creation_flags=creation_flags,
            )
        except Exception as exc:  # noqa: BLE001 - child startup failure is visible
            print(f"Failed to start application process: {exc}")
            return 1

        assert worker is not None
        assert api is not None
        health_outcome, detail, health_diagnostic = _wait_for_health(
            worker,
            api,
            health_url=health_url,
            timeout_seconds=config.health_timeout_seconds,
            interval_seconds=config.health_interval_seconds,
            health_probe=health_probe,
            sleep=sleep,
            monotonic=monotonic,
            shutdown_requested=should_shutdown,
        )
        if health_outcome == "shutdown":
            exit_code = 0
        elif health_outcome == "child-exit":
            print(detail or "An application process exited during startup.")
            return 1
        elif health_outcome == "timeout":
            message = (
                f"Health check timed out after "
                f"{config.health_timeout_seconds:g} seconds: {health_url}"
            )
            if health_diagnostic:
                message += f" Last health result: {health_diagnostic}."
            print(message)
            return 1
        else:
            opener = browser_open or webbrowser.open
            try:
                opener(base_url)
            except Exception as exc:  # noqa: BLE001 - the server remains usable
                print(f"Warning: could not open the browser: {exc}")
            print(f"Doc Agent is running at {base_url}")

            while True:
                if should_shutdown():
                    exit_code = 0
                    break
                detail = _child_exit(worker, api)
                if detail is not None:
                    print(detail)
                    return 1
                sleep(max(0.01, config.health_interval_seconds))
    except KeyboardInterrupt:
        print("Shutdown requested.")
        exit_code = 0
    finally:
        if launched:
            cleanup_started = monotonic()
            cleanup_deadline = cleanup_started + max(
                0.0,
                config.stop_timeout_seconds,
            )
            worker_deadline = cleanup_started + (
                max(0.0, cleanup_deadline - cleanup_started) / 2
            )
            worker_stopped = _stop_process(
                "Worker",
                worker,
                deadline=worker_deadline,
                monotonic=monotonic,
            )
            api_stopped = _stop_process(
                "API",
                api,
                deadline=cleanup_deadline,
                monotonic=monotonic,
            )
            if not (worker_stopped and api_stopped):
                exit_code = 1
    return exit_code


def main() -> int:
    settings = AppSettings.from_env()
    return run_launcher(
        LauncherConfig(
            root=Path.cwd(),
            frontend_dist=settings.frontend_dist,
            host=settings.api_host,
            port=settings.api_port,
        ),
    )


def _resolve_path(root: Path, path: Path) -> Path:
    candidate = path.expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    return candidate.resolve()


def _run_migrations(root: Path) -> None:
    settings = AppSettings.from_env(cwd=root)
    config = AlembicConfig(str(root / "alembic.ini"))
    config.set_main_option(
        "script_location",
        str(root / "backend" / "migrations"),
    )
    config.set_main_option(
        "sqlalchemy.url",
        f"sqlite+pysqlite:///{settings.database_path.as_posix()}",
    )
    command.upgrade(config, "head")


def _default_office_probe() -> str:
    return detect_office_status().status


def _validate_frontend_references(
    frontend_dist: Path,
    *,
    host: str,
    port: int,
) -> str | None:
    index = frontend_dist / "index.html"
    try:
        content = index.read_text(encoding="utf-8")
    except OSError as exc:
        return f"could not read {index}: {exc}"
    parser = _FrontendReferenceParser()
    try:
        parser.feed(content)
        parser.close()
    except Exception as exc:  # noqa: BLE001 - malformed HTML must fail preflight
        return f"could not parse {index}: {exc}"

    configured_origin = urlsplit(_http_url(host, port))
    for raw_reference in parser.references:
        reference = urlsplit(raw_reference)
        if reference.scheme or reference.netloc:
            try:
                reference_scheme = (
                    reference.scheme or configured_origin.scheme
                )
                same_origin = (
                    reference_scheme == configured_origin.scheme
                    and reference.hostname == configured_origin.hostname
                    and _effective_url_port(reference)
                    == _effective_url_port(configured_origin)
                )
            except ValueError:
                return f"invalid asset URL {raw_reference!r}"
            if not same_origin:
                continue
        relative_path = unquote(reference.path).lstrip("/")
        if not relative_path:
            return f"asset URL {raw_reference!r} has no file path"
        try:
            candidate = resolve_relative_path(frontend_dist, relative_path)
        except PathForbiddenError:
            return f"asset URL {raw_reference!r} leaves the frontend build"
        if not candidate.is_file():
            return (
                f"referenced asset {raw_reference!r} does not exist at "
                f"{candidate}"
            )
    return None


def _effective_url_port(parsed: SplitResult) -> int:
    port = parsed.port
    if port is not None:
        return port
    return 443 if parsed.scheme == "https" else 80


def _http_url(host: str, port: int) -> str:
    normalized_host = host
    if ":" in host and not host.startswith("["):
        normalized_host = f"[{host}]"
    return f"http://{normalized_host}:{port}"


def _default_health_probe(
    url: str,
    timeout_seconds: float,
) -> _HealthProbeResult:
    try:
        with urllib.request.urlopen(
            url,
            timeout=min(2.0, timeout_seconds),
        ) as response:
            status = response.status
            return _HealthProbeResult(
                healthy=status == 200,
                detail=f"HTTP {status}",
            )
    except urllib.error.HTTPError as exc:
        return _HealthProbeResult(
            healthy=False,
            detail=f"HTTP {exc.code}",
        )
    except (OSError, TimeoutError, urllib.error.URLError) as exc:
        return _HealthProbeResult(
            healthy=False,
            detail=f"{type(exc).__name__}: {exc}",
        )


def _child_environment(root: Path) -> Mapping[str, str]:
    environment = os.environ.copy()
    entries = [str(root), str(root / "backend")]
    existing = environment.get("PYTHONPATH")
    if existing:
        entries.extend(existing.split(os.pathsep))
    environment["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(entries))
    environment[LAUNCHER_MANAGED_ENV] = "1"
    return environment


def _creation_flags() -> int:
    if sys.platform == "win32":
        return int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    return 0


def _spawn(
    factory: Callable[..., object],
    command: list[str],
    *,
    root: Path,
    environment: Mapping[str, str],
    creation_flags: int,
) -> _LauncherProcess:
    process = factory(
        command,
        cwd=root,
        env=dict(environment),
        creationflags=creation_flags,
    )
    return cast(_LauncherProcess, process)


def _child_exit(
    worker: _LauncherProcess,
    api: _LauncherProcess,
) -> str | None:
    for name, process in (("Worker", worker), ("API", api)):
        try:
            exit_code = process.poll()
        except OSError as exc:
            return f"{name} process status is unavailable: {exc}"
        if exit_code is not None:
            return f"{name} process exited unexpectedly with code {exit_code}."
    return None


def _wait_for_health(
    worker: _LauncherProcess,
    api: _LauncherProcess,
    *,
    health_url: str,
    timeout_seconds: float,
    interval_seconds: float,
    health_probe: Callable[[str], bool] | None,
    sleep: Callable[[float], None],
    monotonic: Callable[[], float],
    shutdown_requested: Callable[[], bool],
) -> tuple[HealthOutcome, str | None, str | None]:
    deadline = monotonic() + max(0.0, timeout_seconds)
    interval = max(0.01, interval_seconds)
    last_diagnostic: str | None = None
    while True:
        if shutdown_requested():
            return "shutdown", None, last_diagnostic
        detail = _child_exit(worker, api)
        if detail is not None:
            return "child-exit", detail, last_diagnostic
        remaining = deadline - monotonic()
        if remaining <= 0:
            return "timeout", None, last_diagnostic
        if health_probe is None:
            probe_result = _default_health_probe(health_url, remaining)
        else:
            try:
                probe_result = _HealthProbeResult(
                    healthy=health_probe(health_url),
                )
            except Exception as exc:  # noqa: BLE001 - retry until deadline
                probe_result = _HealthProbeResult(
                    healthy=False,
                    detail=f"{type(exc).__name__}: {exc}",
                )
        if probe_result.detail:
            last_diagnostic = probe_result.detail

        remaining = deadline - monotonic()
        if remaining <= 0:
            return "timeout", None, last_diagnostic
        if probe_result.healthy:
            detail = _child_exit(worker, api)
            if detail is not None:
                return "child-exit", detail, last_diagnostic
            return "healthy", None, last_diagnostic
        sleep(min(interval, remaining))


def _stop_process(
    name: str,
    process: _LauncherProcess | None,
    *,
    deadline: float,
    monotonic: Callable[[], float],
) -> bool:
    if process is None:
        return True
    try:
        if process.poll() is not None:
            return True
    except OSError:
        pass

    print(f"Stopping {name}...")
    remaining = max(0.0, deadline - monotonic())
    signal_sent = False
    if sys.platform == "win32":
        ctrl_break = getattr(signal, "CTRL_BREAK_EVENT", None)
        if ctrl_break is not None:
            try:
                process.send_signal(ctrl_break)
                signal_sent = True
            except (OSError, ValueError) as exc:
                print(f"Warning: could not signal {name}: {exc}")
    if not signal_sent:
        try:
            process.terminate()
            signal_sent = True
        except (OSError, ValueError) as exc:
            print(f"Warning: could not terminate {name}: {exc}")

    if signal_sent and remaining > 0:
        graceful_budget = remaining / 2
        try:
            process.wait(timeout=graceful_budget)
            if _process_has_exited(name, process):
                return True
        except subprocess.TimeoutExpired:
            print(
                f"{name} did not stop within {graceful_budget:g} seconds.",
            )
        except (OSError, ValueError) as exc:
            print(f"Warning: while waiting for {name}: {exc}")

    remaining = max(0.0, deadline - monotonic())
    _terminate_owned_process_tree(
        name,
        process,
        timeout_seconds=remaining,
    )
    return _process_has_exited(name, process)


def _terminate_owned_process_tree(
    name: str,
    process: _LauncherProcess,
    *,
    timeout_seconds: float,
) -> None:
    pid = process.pid
    if isinstance(pid, int) and sys.platform == "win32":
        bounded_timeout = max(0.0, timeout_seconds)
        command_timeout = bounded_timeout / 2
        try:
            result = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                check=False,
                timeout=command_timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            print(f"Warning: could not terminate {name} process tree: {exc}")
        else:
            if result.returncode == 0:
                try:
                    process.wait(timeout=bounded_timeout - command_timeout)
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    with contextlib.suppress(OSError, ValueError):
                        process.kill()
                return
            print(
                f"Warning: taskkill for {name} exited with code "
                f"{result.returncode}.",
            )
    try:
        process.kill()
    except (OSError, ValueError) as exc:
        print(f"Warning: could not kill {name}: {exc}")


def _process_has_exited(
    name: str,
    process: _LauncherProcess,
) -> bool:
    try:
        if process.poll() is not None:
            return True
    except OSError as exc:
        print(f"Warning: could not verify {name} process state: {exc}")
        return False
    print(f"Error: {name} process is still running.")
    return False


if __name__ == "__main__":
    raise SystemExit(main())
