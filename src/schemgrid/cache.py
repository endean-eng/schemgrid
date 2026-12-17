"""Deterministic SVG float formatting, SHA-256 compile digests, and 512 B cache checks."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any

from schemgrid import __version__
from schemgrid.errors import SchemgridError
from schemgrid.schema import dumps_canonical_spec, write_text_atomic
from schemgrid.stencils import StencilDef, StencilRegistry, ThemeDef

_DIGEST_HEADER_RE = re.compile(r"<!--\s*schemgrid-spec-sha256:\s*([0-9a-f]{64})\s*-->")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

VALID_COLOR_MODES: frozenset[str] = frozenset(("print", "dark", "auto"))


def fmt_num(val: float) -> str:
    """Format a finite coordinate to 0.01 px precision without scientific notation.

    Why not f"{val:g}": Python :g switches to scientific notation (e.g. 1e+06)
    on large coordinates and emits "-0", breaking byte-deterministic SVG diffs.
    """
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        raise ValueError(f"Expected finite numeric coordinate, got {val!r}")
    r = round(float(val), 2)
    if abs(r) < 1e-9:
        return "0"
    return f"{r:.2f}".rstrip("0").rstrip(".")


def _collect_referenced_stencils(spec: dict[str, Any]) -> set[str]:
    refs: set[str] = set()
    comps = spec.get("components")
    if isinstance(comps, dict):
        for comp in comps.values():
            if isinstance(comp, dict):
                sid = comp.get("stencil")
                if isinstance(sid, str) and sid.strip():
                    refs.add(sid.strip())

    templates = spec.get("templates")
    if isinstance(templates, dict):
        for tpl in templates.values():
            if not isinstance(tpl, dict):
                continue
            tcomps = tpl.get("components")
            if isinstance(tcomps, dict):
                for comp in tcomps.values():
                    if isinstance(comp, dict):
                        sid = comp.get("stencil")
                        if isinstance(sid, str) and sid.strip():
                            refs.add(sid.strip())

    zones = spec.get("zones")
    if isinstance(zones, dict):
        for zcfg in zones.values():
            if not isinstance(zcfg, dict):
                continue
            overrides = zcfg.get("overrides")
            if isinstance(overrides, dict):
                for ov in overrides.values():
                    if isinstance(ov, dict):
                        sid = ov.get("stencil")
                        if isinstance(sid, str) and sid.strip():
                            refs.add(sid.strip())
            instances = zcfg.get("instances")
            if isinstance(instances, dict):
                for inst in instances.values():
                    if not isinstance(inst, dict):
                        continue
                    params = inst.get("params")
                    if isinstance(params, dict):
                        for pval in params.values():
                            if isinstance(pval, str) and pval.strip():
                                refs.add(pval.strip())

    tb = spec.get("title_block")
    if isinstance(tb, dict):
        logo = tb.get("logo_stencil")
        if isinstance(logo, str) and logo.strip():
            refs.add(logo.strip())

    return refs


def compute_compile_digest(
    spec: dict[str, Any],
    theme: ThemeDef,
    color_mode: str,
    registry: StencilRegistry,
) -> str:
    """Compute a 64-hex SHA-256 digest over version, mode, spec, theme, and external stencils."""
    if color_mode not in VALID_COLOR_MODES:
        raise SchemgridError(
            f"Invalid color_mode '{color_mode}'.",
            code="INVALID_COLOR_MODE",
            exit_code=2,
        )

    referenced = _collect_referenced_stencils(spec)
    external_map: dict[str, StencilDef] = {}
    for sdef in registry.list_stencils():
        if sdef.provenance == "private":
            external_map[sdef.stencil_id] = sdef
    raw_ext = getattr(registry, "_external", None)
    if isinstance(raw_ext, dict):
        for sid, sdef in raw_ext.items():
            if isinstance(sdef, StencilDef):
                external_map[str(sid)] = sdef

    external_stencils: dict[str, Any] = {
        sid: dataclasses.asdict(external_map[sid])
        for sid in sorted(referenced)
        if sid in external_map
    }

    hasher = hashlib.sha256()
    hasher.update(__version__.encode("utf-8"))
    hasher.update(b"\x00")
    hasher.update(color_mode.encode("utf-8"))
    hasher.update(b"\x00")
    hasher.update(dumps_canonical_spec(spec).encode("utf-8"))
    hasher.update(b"\x00")
    hasher.update(
        json.dumps(
            dataclasses.asdict(theme),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
    )
    hasher.update(b"\x00")
    hasher.update(
        json.dumps(
            external_stencils,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
    )
    return hasher.hexdigest()


def is_svg_cache_fresh(svg_path: Path | str, expected_digest: str) -> bool:
    """Check whether Line 2 of an existing SVG matches expected_digest within the first 512 bytes."""
    if not isinstance(expected_digest, str):
        return False
    norm_expected = expected_digest.strip().lower()
    if _HEX64_RE.match(norm_expected) is None:
        return False
    p = Path(svg_path)
    if not p.is_file():
        return False
    try:
        with p.open("rb") as fh:
            head = fh.read(512)
    except OSError:
        return False
    text = head.decode("utf-8", errors="ignore")
    lines = text.splitlines()
    if len(lines) < 2:
        return False
    match = _DIGEST_HEADER_RE.fullmatch(lines[1].strip())
    return bool(match and match.group(1) == norm_expected)
