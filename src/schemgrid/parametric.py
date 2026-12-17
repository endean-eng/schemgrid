"""Parametric 1..48-pin sub-grid-aligned stencil generators."""

from __future__ import annotations

from typing import Any

from schemgrid.errors import SchemgridError
from schemgrid.schema import CELL_PX, TRACK_PX
from schemgrid.stencils import PortDef, StencilDef

PARAMETRIC_KINDS: frozenset[str] = frozenset(
    (
        "terminal_strip",
        "fuse_block",
        "plug_connector",
        "receptacle_connector",
        "ecu_box",
        "manifold_bank",
    )
)

PARAMETRIC_DOMAINS: dict[str, str] = {
    "terminal_strip": "electrical",
    "fuse_block": "electrical",
    "plug_connector": "electrical",
    "receptacle_connector": "electrical",
    "ecu_box": "control",
    "manifold_bank": "plumbing",
}

_PARAMETRIC_DISPLAY_NAMES: dict[str, str] = {
    "terminal_strip": "Terminal Strip",
    "fuse_block": "Fuse Block",
    "plug_connector": "Plug Connector",
    "receptacle_connector": "Receptacle Connector",
    "ecu_box": "ECU / Controller Box",
    "manifold_bank": "Manifold Bank",
}

PIN_PITCH_PX: float = 20.0
END_MARGIN_PX: float = 10.0


def is_parametric_stencil(stencil_id: str) -> bool:
    """Return True if stencil_id belongs to a built-in parametric family."""
    return stencil_id in PARAMETRIC_KINDS


def _parse_pin_labels(raw_pins: Any) -> list[str]:
    if isinstance(raw_pins, bool):
        raise SchemgridError(
            "Parametric 'pins' cannot be a boolean.",
            code="INVALID_PARAMETRIC_PINS",
            exit_code=2,
        )
    if isinstance(raw_pins, int):
        if raw_pins < 1 or raw_pins > 48:
            raise SchemgridError(
                f"Parametric 'pins' count must be in 1..48; got {raw_pins}.",
                code="INVALID_PARAMETRIC_PINS",
                exit_code=2,
            )
        return [str(i) for i in range(1, raw_pins + 1)]
    if isinstance(raw_pins, list):
        if len(raw_pins) < 1 or len(raw_pins) > 48:
            raise SchemgridError(
                f"Parametric 'pins' list length must be in 1..48; got {len(raw_pins)}.",
                code="INVALID_PARAMETRIC_PINS",
                exit_code=2,
            )
        labels: list[str] = []
        seen: set[str] = set()
        for item in raw_pins:
            if not isinstance(item, str) or not item.strip():
                raise SchemgridError(
                    f"Parametric 'pins' list entries must be non-empty strings; got {item!r}.",
                    code="INVALID_PARAMETRIC_PINS",
                    exit_code=2,
                )
            stripped = item.strip()
            if stripped in seen:
                raise SchemgridError(
                    f"Duplicate pin label '{stripped}' in parametric 'pins' list.",
                    code="INVALID_PARAMETRIC_PINS",
                    exit_code=2,
                )
            seen.add(stripped)
            labels.append(stripped)
        return labels
    raise SchemgridError(
        f"Parametric 'pins' must be an integer 1..48 or a list of 1..48 strings; got {raw_pins!r}.",
        code="INVALID_PARAMETRIC_PINS",
        exit_code=2,
    )


def _prim_rect(
    x: float,
    y: float,
    width: float,
    height: float,
    *,
    fill: str = "paper",
    stroke_width: float = 1.75,
    dasharray: str | None = None,
) -> dict[str, Any]:
    return {
        "kind": "rect",
        "x": x,
        "y": y,
        "width": width,
        "height": height,
        "stroke": "ink",
        "fill": fill,
        "stroke_width": stroke_width,
        "dasharray": dasharray,
        "non_scaling_stroke": True,
    }


def _prim_line(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    *,
    stroke_width: float = 1.5,
    dasharray: str | None = None,
) -> dict[str, Any]:
    return {
        "kind": "line",
        "x1": x1,
        "y1": y1,
        "x2": x2,
        "y2": y2,
        "stroke": "ink",
        "fill": "none",
        "stroke_width": stroke_width,
        "dasharray": dasharray,
        "non_scaling_stroke": True,
    }


def _prim_circle(
    cx: float,
    cy: float,
    r: float,
    *,
    fill: str = "paper",
    stroke_width: float = 1.5,
) -> dict[str, Any]:
    return {
        "kind": "circle",
        "cx": cx,
        "cy": cy,
        "r": r,
        "stroke": "ink",
        "fill": fill,
        "stroke_width": stroke_width,
        "dasharray": None,
        "non_scaling_stroke": True,
    }


def _prim_path(
    d: str,
    *,
    fill: str = "none",
    stroke_width: float = 1.5,
    dasharray: str | None = None,
) -> dict[str, Any]:
    return {
        "kind": "path",
        "d": d,
        "stroke": "ink",
        "fill": fill,
        "stroke_width": stroke_width,
        "dasharray": dasharray,
        "non_scaling_stroke": True,
    }


def _build_primitives(
    stencil_id: str,
    w_px: float,
    h_px: float,
    n_rows: int,
    ports: dict[str, PortDef],
) -> list[dict[str, Any]]:
    half_w = 0.5 * w_px
    half_h = 0.5 * h_px
    prims: list[dict[str, Any]] = []

    if stencil_id == "terminal_strip":
        prims.append(_prim_rect(-half_w + 4.0, -half_h, w_px - 8.0, h_px, fill="paper", stroke_width=1.75))
        for r in range(1, n_rows):
            y_sep = -half_h + r * PIN_PITCH_PX
            prims.append(_prim_line(-half_w + 4.0, y_sep, half_w - 4.0, y_sep, stroke_width=1.25))
        for k in range(n_rows):
            yk = float(TRACK_PX) * (2 * k + 1 - n_rows)
            prims.append(_prim_circle(0.0, yk, 4.5, fill="paper", stroke_width=1.4))
            prims.append(_prim_line(-3.0, yk - 3.0, 3.0, yk + 3.0, stroke_width=1.2))
    elif stencil_id == "fuse_block":
        prims.append(_prim_rect(-half_w + 4.0, -half_h, w_px - 8.0, h_px, fill="paper", stroke_width=1.75))
        for r in range(1, n_rows):
            y_sep = -half_h + r * PIN_PITCH_PX
            prims.append(_prim_line(-half_w + 4.0, y_sep, half_w - 4.0, y_sep, stroke_width=1.25))
        for k in range(n_rows):
            yk = float(TRACK_PX) * (2 * k + 1 - n_rows)
            prims.append(
                _prim_path(
                    f"M -10 {yk:g} Q -5 {yk - 5:g} 0 {yk:g} Q 5 {yk + 5:g} 10 {yk:g}",
                    stroke_width=1.5,
                )
            )
    elif stencil_id == "plug_connector":
        prims.append(_prim_rect(-half_w + 4.0, -half_h, w_px - 10.0, h_px, fill="paper", stroke_width=1.75))
        for pdef in ports.values():
            px, py = pdef.pos_px
            if pdef.dir == "E":
                prims.append(_prim_line(half_w - 6.0, py, px, py, stroke_width=2.0))
            else:
                prims.append(_prim_line(px, py, -half_w + 4.0, py, stroke_width=2.0))
    elif stencil_id == "receptacle_connector":
        prims.append(_prim_rect(-half_w + 6.0, -half_h, w_px - 10.0, h_px, fill="paper", stroke_width=1.75))
        for pdef in ports.values():
            px, py = pdef.pos_px
            if pdef.dir == "W":
                prims.append(
                    _prim_path(
                        f"M {px + 10:g} {py - 4:g} A 4 4 0 1 0 {px + 10:g} {py + 4:g}",
                        stroke_width=1.6,
                    )
                )
                prims.append(_prim_line(px, py, px + 6.0, py, stroke_width=1.5))
            else:
                prims.append(
                    _prim_path(
                        f"M {px - 10:g} {py - 4:g} A 4 4 0 1 1 {px - 10:g} {py + 4:g}",
                        stroke_width=1.6,
                    )
                )
                prims.append(_prim_line(px - 6.0, py, px, py, stroke_width=1.5))
    elif stencil_id == "ecu_box":
        prims.append(_prim_rect(-half_w + 4.0, -half_h, w_px - 8.0, h_px, fill="paper", stroke_width=2.0))
        prims.append(
            _prim_rect(
                -half_w + 8.0,
                -half_h + 4.0,
                w_px - 16.0,
                max(2.0, h_px - 8.0),
                fill="none",
                stroke_width=1.2,
            )
        )
        for pdef in ports.values():
            px, py = pdef.pos_px
            if pdef.dir == "E":
                prims.append(_prim_line(half_w - 4.0, py, px, py, stroke_width=1.75))
            else:
                prims.append(_prim_line(px, py, -half_w + 4.0, py, stroke_width=1.75))
    else:
        prims.append(_prim_rect(-half_w + 4.0, -half_h, w_px - 8.0, h_px, fill="paper", stroke_width=2.0))
        prims.append(_prim_line(0.0, -half_h, 0.0, half_h - 6.0, stroke_width=1.5, dasharray="4,2"))
        for pdef in ports.values():
            px, py = pdef.pos_px
            if pdef.dir == "E":
                prims.append(_prim_line(0.0, py, px, py, stroke_width=1.75))
                prims.append(_prim_circle(0.0, py, 2.5, fill="ink", stroke_width=1.2))
            elif pdef.dir == "W":
                prims.append(_prim_line(px, py, 0.0, py, stroke_width=1.75))
                prims.append(_prim_circle(0.0, py, 2.5, fill="ink", stroke_width=1.2))
            elif pdef.dir == "N":
                prims.append(_prim_rect(-5.0, -half_h, 10.0, 4.0, fill="paper", stroke_width=1.5))

    return prims


def build_parametric_stencil(stencil_id: str, comp: dict[str, Any]) -> StencilDef:
    """Synthesize a sub-grid-aligned 1..48-pin StencilDef for a parametric family.

    Pins are spaced on a 20 px (0.5 cell) pitch with 10 px end margins so every
    port lands on an exact integer multiple of TRACK_PX (10 px) across all
    cardinal rotations, preserving at least one clear routing track between pins.
    """
    if stencil_id not in PARAMETRIC_KINDS:
        raise SchemgridError(
            f"Unknown parametric stencil '{stencil_id}'.",
            code="UNKNOWN_STENCIL",
            exit_code=2,
        )

    labels = _parse_pin_labels(comp.get("pins", 4))
    sides = comp.get("sides", "single")
    if sides not in ("single", "dual"):
        raise SchemgridError(
            f"Parametric 'sides' must be 'single' or 'dual'; got {sides!r}.",
            code="INVALID_PARAMETRIC_PINS",
            exit_code=2,
        )

    w_px = 80.0 if stencil_id == "ecu_box" else 40.0
    domain = PARAMETRIC_DOMAINS[stencil_id]
    mate_kind = "NPT_F" if stencil_id == "manifold_bank" else "ELEC_PIN"

    ports: dict[str, PortDef] = {}
    if sides == "single":
        n_rows = len(labels)
        h_px = 2.0 * END_MARGIN_PX + (n_rows - 1) * PIN_PITCH_PX
        pdir = "W" if stencil_id == "receptacle_connector" else "E"
        px = -0.5 * w_px if pdir == "W" else 0.5 * w_px
        for k, label in enumerate(labels):
            yk = float(TRACK_PX) * (2 * k + 1 - n_rows)
            ports[label] = PortDef(
                name=label,
                pos_px=(px, 0.0 if yk == 0.0 else yk),
                dir=pdir,
                mate_kind=mate_kind,
                mate_size=None,
                optional=False,
            )
    else:
        n_left = (len(labels) + 1) // 2
        n_rows = max(1, n_left)
        h_px = 2.0 * END_MARGIN_PX + (n_rows - 1) * PIN_PITCH_PX
        for k in range(n_left):
            label = labels[k]
            yk = float(TRACK_PX) * (2 * k + 1 - n_rows)
            ports[label] = PortDef(
                name=label,
                pos_px=(-0.5 * w_px, 0.0 if yk == 0.0 else yk),
                dir="W",
                mate_kind=mate_kind,
                mate_size=None,
                optional=False,
            )
        for k in range(len(labels) - n_left):
            label = labels[n_left + k]
            yk = float(TRACK_PX) * (2 * k + 1 - n_rows)
            ports[label] = PortDef(
                name=label,
                pos_px=(0.5 * w_px, 0.0 if yk == 0.0 else yk),
                dir="E",
                mate_kind=mate_kind,
                mate_size=None,
                optional=False,
            )

    if stencil_id == "manifold_bank" and "supply" not in ports:
        ports["supply"] = PortDef(
            name="supply",
            pos_px=(0.0, -0.5 * h_px),
            dir="N",
            mate_kind="NPT_F",
            mate_size=None,
            optional=True,
        )

    primitives = _build_primitives(stencil_id, w_px, h_px, n_rows, ports)

    return StencilDef(
        stencil_id=stencil_id,
        display_name=_PARAMETRIC_DISPLAY_NAMES[stencil_id],
        domain=domain,
        provenance="clean-room",
        size_cells=(w_px / float(CELL_PX), h_px / float(CELL_PX)),
        ports=ports,
        primitives=tuple(primitives),
        upright_glyphs=(),
        is_portal=False,
        slots=1,
        is_rail_flag=False,
        has_body_text=False,
        is_reducer=False,
        preserve_svg_styles=False,
    )
