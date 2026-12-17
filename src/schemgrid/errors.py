"""Structured diagnostic records and fatal compiler error types."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class Diagnostic:
    """Structured lint or schema diagnostic emitted during compilation."""

    code: str
    severity: str
    message: str
    target_id: str | None = None
    coords: tuple[float, float] | list[float] | None = None
    remedy: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize diagnostic fields into a JSON-compatible dictionary."""
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "target_id": self.target_id,
            "coords": (
                [float(self.coords[0]), float(self.coords[1])]
                if self.coords is not None
                else None
            ),
            "remedy": self.remedy,
        }


class SchemgridError(Exception):
    """Fatal schema or I/O error carrying a deterministic CLI exit code."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "SCHEMGRID_ERROR",
        exit_code: int = 2,
        diagnostics: list[Diagnostic] | None = None,
    ) -> None:
        super().__init__(message)
        self.message: str = message
        self.code: str = code
        self.exit_code: int = exit_code
        self.diagnostics: list[Diagnostic] = list(diagnostics) if diagnostics else []
