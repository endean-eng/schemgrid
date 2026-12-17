"""Zero-install root CLI bootstrap shim prepending ./src onto sys.path."""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT_DIR = Path(__file__).resolve().parent
_SRC_DIR = str(_ROOT_DIR / "src")
sys.path[:] = [
    p
    for p in sys.path
    if Path(p or ".").resolve() not in (_ROOT_DIR, _ROOT_DIR / "src")
]
sys.path.insert(0, _SRC_DIR)
if "schemgrid" in sys.modules and not hasattr(sys.modules["schemgrid"], "__path__"):
    del sys.modules["schemgrid"]

from schemgrid.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
