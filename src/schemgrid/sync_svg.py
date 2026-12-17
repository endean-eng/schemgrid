"""Import nudged <g id="comp:*"> SVG positions back into pinned .schematic.json specs."""

from __future__ import annotations

import copy
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from schemgrid.errors import Diagnostic, SchemgridError
from schemgrid.expand import expand_templates
from schemgrid.layout import ResolvedLayout, resolve_layout
from schemgrid.schema import CELL_PX, load_spec, save_spec_atomic, snap_coord, validate_spec
from schemgrid.stencils import StencilRegistry
from schemgrid.svg_ingest import (
    IDENTITY_MATRIX,
    Matrix2D,
    mat_mul,
    parse_svg_transform,
    parse_svg_xml,
)


def _sync_svg_impl(
    svg_path: Path | str,
    spec_path: Path | str,
    *,
    cli_stencil_dirs: Sequence[Path | str] = (),
    registry: StencilRegistry | None = None,
) -> tuple[
    dict[str, Any],
    list[str],
    dict[str, Any],
    ResolvedLayout,
    list[Diagnostic],
    StencilRegistry,
]:
    svg_file = Path(svg_path)
    spec_file = Path(spec_path)
    root = parse_svg_xml(svg_file, reject_bom=True, error_code="SVG_PARSE_ERROR")

    raw_spec = load_spec(spec_file)
    schema_diags = validate_spec(raw_spec)
    if any(d.severity.lower() == "error" for d in schema_diags):
        raise SchemgridError(
            "Invalid schematic spec.",
            code="SCHEMA_INVALID",
            exit_code=2,
            diagnostics=schema_diags,
        )

    reg = (
        registry
        if registry is not None
        else StencilRegistry(
            cli_stencil_dirs=cli_stencil_dirs,
            spec_stencil_dirs=raw_spec.get("stencil_dirs", ()),
            spec_dir=spec_file.parent,
        )
    )
    expanded_spec, exp_diags = expand_templates(raw_spec)
    if any(d.severity.lower() == "error" for d in exp_diags):
        raise SchemgridError(
            "Failed to expand schematic templates.",
            code="TEMPLATE_ERROR",
            exit_code=2,
            diagnostics=exp_diags,
        )

    resolved, layout_diags = resolve_layout(
        expanded_spec,
        footprint_fn=reg.make_footprint_fn(),
        port_lookup_fn=reg.make_port_lookup_fn(expanded_spec.get("components", {})),
    )

    updated_spec = copy.deepcopy(raw_spec)
    updated_ids: list[str] = []
    seen_updated: set[str] = set()
    cell = float(CELL_PX)

    stack: list[tuple[ET.Element, Matrix2D]] = [(root, IDENTITY_MATRIX)]
    while stack:
        elem, parent_m = stack.pop()
        raw_tf = elem.attrib.get("transform")
        child_m = mat_mul(parent_m, parse_svg_transform(raw_tf)) if raw_tf else parent_m
        elem_id = elem.attrib.get("id", "")
        if elem_id.startswith("comp:"):
            cid = elem_id[5:]
            if cid in resolved.local_positions and cid not in seen_updated:
                wx = child_m[4]
                wy = child_m[5]
                gx = snap_coord(wx / cell)
                gy = snap_coord(wy / cell)
                zid = resolved.component_zones[cid]
                ox, oy = resolved.zones[zid].origin
                new_lx = snap_coord(gx - ox)
                new_ly = snap_coord(gy - oy)
                old_lx, old_ly = resolved.local_positions[cid]
                if abs(new_lx - old_lx) > 1e-6 or abs(new_ly - old_ly) > 1e-6:
                    top_comps = updated_spec.get("components")
                    if isinstance(top_comps, dict) and cid in top_comps and isinstance(top_comps[cid], dict):
                        top_comps[cid]["pos"] = [new_lx, new_ly]
                        top_comps[cid]["pinned"] = True
                        updated_ids.append(cid)
                        seen_updated.add(cid)
                    else:
                        zones = updated_spec.get("zones")
                        if isinstance(zones, dict) and zid in zones and isinstance(zones[zid], dict):
                            overrides = zones[zid].setdefault("overrides", {})
                            if isinstance(overrides, dict):
                                ov_entry = overrides.setdefault(cid, {})
                                if isinstance(ov_entry, dict):
                                    ov_entry["pos"] = [new_lx, new_ly]
                                    ov_entry["pinned"] = True
                                    updated_ids.append(cid)
                                    seen_updated.add(cid)
            continue

        children = list(elem)
        for child in reversed(children):
            stack.append((child, child_m))

    if updated_ids:
        save_spec_atomic(spec_file, updated_spec)

    return (updated_spec, updated_ids, expanded_spec, resolved, layout_diags, reg)


def sync_svg_to_spec(
    svg_path: Path | str,
    spec_path: Path | str,
    *,
    cli_stencil_dirs: Sequence[Path | str] = (),
    registry: StencilRegistry | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Sync nudged SVG component transforms back into sub-grid-snapped pinned spec coordinates."""
    updated_spec, updated_ids, _, _, _, _ = _sync_svg_impl(
        svg_path,
        spec_path,
        cli_stencil_dirs=cli_stencil_dirs,
        registry=registry,
    )
    return (updated_spec, updated_ids)
