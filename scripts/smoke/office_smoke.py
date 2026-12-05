"""Windows Office COM smoke test (manual / dedicated CI job only).

This script is deliberately NOT part of the default pytest suite. It requires a
Windows host with Microsoft Office installed and drives the real COM gate
through a DOCX -> PDF render that also updates fields and the table of contents.

Run it with:

    python scripts/smoke/office_smoke.py

Exit code 0 means the COM gate rendered the fixture successfully (or the host
is not Windows, where the smoke test is a documented skip). Any other code
indicates a real Office integration regression that Linux CI cannot catch.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

from app.infrastructure.office.gate import (  # noqa: E402
    OfficeComError,
    OfficeComTimeoutError,
    PowerShellComRunner,
)
from app.infrastructure.office.status import detect_office_status  # noqa: E402

FIXTURE = ROOT / "data" / "fixture" / "samples" / "docx-minimal-v01.docx"


def main() -> int:
    if sys.platform != "win32":
        print("[smoke] SKIP: real Office smoke requires Windows.")
        return 0

    status = detect_office_status()
    print(f"[smoke] Office status: {status.status} ({status.detail})")
    if status.status != "available":
        print("[smoke] FAIL: Microsoft Office is not available on this host.")
        return 1

    if not FIXTURE.is_file():
        print(f"[smoke] FAIL: missing fixture {FIXTURE.name}.")
        return 1

    with tempfile.TemporaryDirectory(prefix="office-smoke-") as directory:
        workspace = Path(directory)
        source = workspace / "source.docx"
        source.write_bytes(FIXTURE.read_bytes())
        output = workspace / "rendered.pdf"

        runner = PowerShellComRunner()
        try:
            runner.run("word", source, output, "pdf", 60)
        except OfficeComTimeoutError as error:
            print(f"[smoke] FAIL: COM render timed out: {error}")
            return 1
        except OfficeComError as error:
            print(f"[smoke] FAIL: COM render failed: {error.code} {error.message}")
            return 1

        if not output.is_file() or output.stat().st_size == 0:
            print("[smoke] FAIL: COM render produced no PDF.")
            return 1

        print(f"[smoke] PASS: rendered PDF bytes={output.stat().st_size}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
