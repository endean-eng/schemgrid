"""Zero-install root CLI bootstrap shim prepending ./src onto sys.path."""

from __future__ import annotations

import sys
from pathlib import Path

_SRC_DIR = str(Path(__file__).resolve().parent / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from schemgrid.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
