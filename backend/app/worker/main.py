"""Entry point for ``python -m app.worker.main``.

The runtime lives in :mod:`app.worker.__main__` so ``python -m app.worker``
and ``python -m app.worker.main`` start the same worker.
"""

from __future__ import annotations

from app.worker.__main__ import build_runtime, main, run_once

__all__ = ["build_runtime", "main", "run_once"]

if __name__ == "__main__":
    raise SystemExit(main())
