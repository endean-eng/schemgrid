"""Package module entrypoint for `python -m schemgrid`."""

from __future__ import annotations

from schemgrid.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
