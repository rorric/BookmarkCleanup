"""CLI entrypoint wrapper for BookmarkCleanup."""
from __future__ import annotations

import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from bookmark_cleanup.cli import main, run  # noqa: E402, F401

if __name__ == "__main__":
    raise SystemExit(main())
