from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field
from typing import Any

from schemgrid.errors import Diagnostic
from schemgrid.layout import ResolvedLayout
from schemgrid.schema import CELL_PX, TRACK_PX, coord_to_subgrid, snap_coord
from schemgrid.stencils import (
    ResolvedComponentGeometry,
    ResolvedPort,
    StencilRegistry,
    ThemeDef,
    load_theme,
    resolve_component_geometry,
)

C_STEP: int = 10
C_TURN: int = 25
C_CROSS: int = 140
# Why not C_ZONE_WALL = 40: port-axis departure+arrival turns cost 4*25+2*10=120 on a 4-bend detour, so 2*75=150 > 120 preserves zone-wall avoidance.
C_ZONE_WALL: int = 75
CORRIDOR_PAD_TRACKS: int = 12
PORTAL_APRON_MIN_TRACKS: int = 2
PORTAL_APRON_MAX_TRACKS: int = 6
JUNCTION_RADIUS_PX: float = 3.0
BRIDGE_RADIUS_PX: float = 5.0
LEGEND_ROW_HEIGHT_PX: float = 28.0

_CANVAS_PAD_TRACKS: int = 16

_BIT_N: int = 1
_BIT_E: int = 2
_BIT_S: int = 4
_BIT_W: int = 8

_MASK_H: int = _BIT_E | _BIT_W
_MASK_V: int = _BIT_N | _BIT_S

_DIRS: tuple[tuple[int, int, int, int], ...] = (
    (0, -1, _BIT_N, _BIT_S),
    (1, 0, _BIT_E, _BIT_W),
    (0, 1, _BIT_S, _BIT_N),
    (-1, 0, _BIT_W, _BIT_E),
)

_PORT_INWARD_BIT: dict[str, int] = {
    "E": _BIT_W,
    "W": _BIT_E,
    "S": _BIT_N,
    "N": _BIT_S,
}

_PORT_OUTWARD_DIR_IDX: dict[str, int] = {
    "N": 0,
    "E": 1,
    "S": 2,
    "W": 3,
}

_PORT_ARRIVAL_DIR_IDX: dict[str, int] = {
    "N": 2,
    "E": 3,
    "S": 0,
    "W": 1,
}


@dataclass(frozen=True)
class ReservedBox:
    """Axis-aligned pixel and sub-grid obstacle footprint reserved before routing."""

    box_id: str
    kind: str
    bbox_px: tuple[float, float, float, float]
    subgrid_bounds: tuple[int, int, int, int]
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RoutedSegment:
    """Single orthogonal Manhattan segment (or lead-in/portal stub) on a routed net."""

    start_px: tuple[float, float]
    end_px: tuple[float, float]
    orientation: str
    start_subgrid: tuple[int, int] | None = None
    end_subgrid: tuple[int, int] | None = None
    is_stub: bool = False
    branch_index: int = 0

    @property
    def length_px(self) -> float:
        return math.hypot(
            self.end_px[0] - self.start_px[0],
            self.end_px[1] - self.start_px[1],
        )

    @property
    def bbox_px(self) -> tuple[float, float, float, float]:
        return (
            min(self.start_px[0], self.end_px[0]),
            min(self.start_px[1], self.end_px[1]),
            max(self.start_px[0], self.end_px[0]),
            max(self.start_px[1], self.end_px[1]),
        )


@dataclass(frozen=True)
class CrossingBridge:
    """Perpendicular distinct-net intersection where the later net renders a jump arc."""

    subgrid: tuple[int, int]
    center_px: tuple[float, float]
    horizontal_net_id: str
    vertical_net_id: str
    later_net_id: str
    radius_px: float = BRIDGE_RADIUS_PX


@dataclass(frozen=True)
class JunctionDot:
    """Degree-3 Steiner T-junction dot on a shared net (4-way crosses are forbidden)."""

    net_id: str
    subgrid: tuple[int, int]
    center_px: tuple[float, float]
    radius_px: float = JUNCTION_RADIUS_PX
    degree: int = 3


@dataclass(frozen=True)
class RoutedNet:
    """Complete routed geometry, portal slot assignments, and metadata for one net."""

    net_id: str
    style: str
    visible: bool
    pins: tuple[str, ...]
    segments: tuple[RoutedSegment, ...]
    polylines_px: tuple[tuple[tuple[float, float], ...], ...] = ()
    via: tuple[str, ...] = ()
    junctions: tuple[JunctionDot, ...] = ()
    crossings: int = 0
    partition_count: int = 1
    portal_slots: dict[str, int] = field(default_factory=dict)
    auto_generated: bool = False
    label: str | None = None
    size: str | None = None
    cut_length: str | None = None


@dataclass(frozen=True)
class RoutingResult:
    """Aggregated routing output, obstacle reservations, T-dots, and crossover bridges."""

    nets: dict[str, RoutedNet]
    net_order: tuple[str, ...]
    chrome_boxes: dict[str, ReservedBox]
    obstacle_boxes: dict[str, ReservedBox]
    junction_dots: tuple[JunctionDot, ...]
    crossing_bridges: tuple[CrossingBridge, ...]
    canvas_bbox_px: tuple[float, float, float, float]


@dataclass(frozen=True)
class _ResolvedPinEndpoint:
    comp_id: str
    port_name: str
    port: ResolvedPort
    canonical_ref: str


@dataclass(frozen=True)
class _PortalPassInfo:
    portal_id: str
    slot_idx: int
    slot_in: tuple[int, int]
    slot_out: tuple[int, int]
    orientation: str
    in_dir_idx: int
    out_dir_idx: int


def _is_finite_num(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(val)


def _snap_up_track(val: float) -> float:
    return float(math.ceil((val - 1e-9) / float(TRACK_PX)) * TRACK_PX)


def _bbox_to_subgrid(bbox_px: tuple[float, float, float, float]) -> tuple[int, int, int, int]:
    xmin, ymin, xmax, ymax = bbox_px
    track = float(TRACK_PX)
    u_min = math.ceil((xmin - 1e-9) / track)
    u_max = math.floor((xmax + 1e-9) / track)
    v_min = math.ceil((ymin - 1e-9) / track)
    v_max = math.floor((ymax + 1e-9) / track)
    if u_max < u_min:
        u_max = u_min
    if v_max < v_min:
        v_max = v_min
    return (u_min, v_min, u_max, v_max)


def _boxes_overlap_strict(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> bool:
    return (min(a[2], b[2]) - max(a[0], b[0]) > 1e-6) and (
        min(a[3], b[3]) - max(a[1], b[1]) > 1e-6
    )


def _subgrid_to_px(pt: tuple[int, int]) -> tuple[float, float]:
    track = float(TRACK_PX)
    return (float(pt[0]) * track, float(pt[1]) * track)


def _extract_raw_pins(net: dict[str, Any]) -> list[str]:
    raw_pins = net.get("pins")
    if isinstance(raw_pins, list) and raw_pins:
        return [str(p) for p in raw_pins]
    src = net.get("from")
    dst = net.get("to")
    result: list[str] = []
    if isinstance(src, str) and src.strip():
        result.append(src)
    if isinstance(dst, str) and dst.strip():
        result.append(dst)
    return result


def resolve_pin_ref(
    pin_ref: str,
    geometries: dict[str, ResolvedComponentGeometry],
) -> _ResolvedPinEndpoint | None:
    """Resolve a 'COMP.PORT' reference or single-port 'COMP' shorthand to a port endpoint."""
    if "." in pin_ref:
        comp_id, port_name = pin_ref.split(".", 1)
        geom = geometries.get(comp_id)
        if geom is None:
            return None
        port = geom.ports.get(port_name)
        if port is None:
            return None
        return _ResolvedPinEndpoint(
            comp_id=comp_id,
            port_name=port_name,
            port=port,
            canonical_ref=f"{comp_id}.{port_name}",
        )
    geom = geometries.get(pin_ref)
    if geom is not None and len(geom.ports) == 1:
        port_name, port = next(iter(geom.ports.items()))
        return _ResolvedPinEndpoint(
            comp_id=pin_ref,
            port_name=port_name,
            port=port,
            canonical_ref=f"{pin_ref}.{port_name}",
        )
    return None


def partition_net_pins(
    net_id: str,
    net: dict[str, Any],
    resolved_layout: ResolvedLayout,
    geometries: dict[str, ResolvedComponentGeometry],
    *,
    bound_rails_by_net: dict[str, list[str]] | None = None,
) -> tuple[list[_ResolvedPinEndpoint], list[list[_ResolvedPinEndpoint]], list[str]]:
    """Partition net pins into local Steiner groups anchored to nearest rail flags."""
    raw_pins = _extract_raw_pins(net)
    resolved_pins: list[_ResolvedPinEndpoint] = []
    invalid_refs: list[str] = []
    seen_pairs: set[tuple[str, str]] = set()

    for pref in raw_pins:
        ep = resolve_pin_ref(pref, geometries)
        if ep is None:
            invalid_refs.append(pref)
            continue
        key = (ep.comp_id, ep.port_name)
        if key not in seen_pairs:
            seen_pairs.add(key)
            resolved_pins.append(ep)

    if bound_rails_by_net is not None:
        bound_cids = bound_rails_by_net.get(net_id, ())
    else:
        bound_cids = [
            cid
            for cid, comp in resolved_layout.components.items()
            if comp.get("bind_net") == net_id
            and cid in geometries
            and geometries[cid].stencil.is_rail_flag
        ]

    for cid in bound_cids:
        geom = geometries.get(cid)
        if geom is None or not geom.stencil.is_rail_flag or not geom.ports:
            continue
        pname = "pin" if "pin" in geom.ports else next(iter(geom.ports.keys()))
        key = (cid, pname)
        if key not in seen_pairs:
            seen_pairs.add(key)
            resolved_pins.append(
                _ResolvedPinEndpoint(
                    comp_id=cid,
                    port_name=pname,
                    port=geom.ports[pname],
                    canonical_ref=f"{cid}.{pname}",
                )
            )

    rail_pins = [ep for ep in resolved_pins if geometries[ep.comp_id].stencil.is_rail_flag]
    rail_keys = {(ep.comp_id, ep.port_name) for ep in rail_pins}
    functional_pins = [
        ep for ep in resolved_pins if (ep.comp_id, ep.port_name) not in rail_keys
    ]

    groups: list[list[_ResolvedPinEndpoint]] = []
    if len(rail_pins) >= 2:
        assigned: dict[int, list[_ResolvedPinEndpoint]] = {i: [] for i in range(len(rail_pins))}
        for fp in functional_pins:
            fp_zone = resolved_layout.component_zones.get(fp.comp_id)
            same_zone = [
                i
                for i, rp in enumerate(rail_pins)
                if resolved_layout.component_zones.get(rp.comp_id) == fp_zone
            ]
            cands = same_zone if same_zone else list(range(len(rail_pins)))
            fu, fv = fp.port.stub_subgrid
            best_i = min(
                cands,
                key=lambda i: (
                    abs(fu - rail_pins[i].port.stub_subgrid[0])
                    + abs(fv - rail_pins[i].port.stub_subgrid[1]),
                    rail_pins[i].canonical_ref,
                ),
            )
            assigned[best_i].append(fp)
        for i, rp in enumerate(rail_pins):
            if assigned[i]:
                groups.append([rp] + assigned[i])
    elif len(rail_pins) == 1:
        groups.append([rail_pins[0]] + functional_pins)
    elif functional_pins:
        groups.append(functional_pins)

    return (resolved_pins, groups, invalid_refs)


def resolve_all_geometries(
    resolved_layout: ResolvedLayout,
    registry: StencilRegistry | None = None,
) -> dict[str, ResolvedComponentGeometry]:
    """Resolve transformed stencil geometry and port stubs for all layout components."""
    reg = registry if registry is not None else StencilRegistry()
    return {
        cid: resolve_component_geometry(cid, comp, resolved_layout.global_positions[cid], reg)
        for cid, comp in resolved_layout.components.items()
    }


def _compute_base_scene_bbox(
    resolved_layout: ResolvedLayout,
    geometries: dict[str, ResolvedComponentGeometry],
) -> tuple[float, float, float, float]:
    xmin = float("inf")
    ymin = float("inf")
    xmax = float("-inf")
    ymax = float("-inf")
    cell = float(CELL_PX)

    for zone in resolved_layout.zones.values():
        gx, gy, gw, gh = zone.global_bounds
        zx0 = gx * cell
        zy0 = gy * cell
        zx1 = (gx + gw) * cell
        zy1 = (gy + gh) * cell
        if zx0 < xmin:
            xmin = zx0
        if zy0 < ymin:
            ymin = zy0
        if zx1 > xmax:
            xmax = zx1
        if zy1 > ymax:
            ymax = zy1

    for geom in geometries.values():
        bx0, by0, bx1, by1 = geom.bbox_px
        if bx0 < xmin:
            xmin = bx0
        if by0 < ymin:
            ymin = by0
        if bx1 > xmax:
            xmax = bx1
        if by1 > ymax:
            ymax = by1

    if not math.isfinite(xmin):
        return (0.0, 0.0, 160.0, 160.0)
    return (xmin, ymin, xmax, ymax)


def compute_chrome_boxes(
    spec: dict[str, Any],
    resolved_layout: ResolvedLayout,
    geometries: dict[str, ResolvedComponentGeometry],
    theme: ThemeDef,
) -> dict[str, ReservedBox]:
    """Reserve pixel and sub-grid obstacle boxes for symbol_legend and title_block."""
    scene_xmin, scene_ymin, scene_xmax, scene_ymax = _compute_base_scene_bbox(
        resolved_layout, geometries
    )
    comp_bboxes = [geom.bbox_px for geom in geometries.values()]
    chrome_boxes: dict[str, ReservedBox] = {}
    cell = float(CELL_PX)

    sl = spec.get("symbol_legend")
    if isinstance(sl, dict) and sl.get("enabled") is True:
        raw_exclude = sl.get("exclude")
        exclude_set = set(raw_exclude) if isinstance(raw_exclude, (list, tuple, set)) else set()
        unique_stencils = {}
        for geom in geometries.values():
            st = geom.stencil
            if not st.is_rail_flag and st.stencil_id not in exclude_set:
                unique_stencils[st.stencil_id] = st
        active_stencils = sorted(
            unique_stencils.values(), key=lambda s: (s.domain, s.stencil_id)
        )
        if active_stencils:
            title_str = str(sl.get("title") or "SYMBOL KEY")
            row_count = len(active_stencils)
            raw_h = 32.0 + LEGEND_ROW_HEIGHT_PX * float(row_count)
            h_leg = _snap_up_track(raw_h)
            max_chars = max([len(title_str)] + [len(s.display_name) for s in active_stencils])
            raw_w = max(
                160.0,
                48.0 + float(max_chars) * theme.char_advance_ratio * theme.font_size_px + 24.0,
            )
            w_leg = _snap_up_track(raw_w)

            pos = sl.get("pos", "top_left")
            if (
                isinstance(pos, (list, tuple))
                and len(pos) == 2
                and _is_finite_num(pos[0])
                and _is_finite_num(pos[1])
            ):
                x0 = snap_coord(float(pos[0])) * cell
                y0 = snap_coord(float(pos[1])) * cell
            elif pos == "top_right":
                cand = (scene_xmax - w_leg, scene_ymin, scene_xmax, scene_ymin + h_leg)
                if any(_boxes_overlap_strict(cand, cb) for cb in comp_bboxes):
                    x0 = scene_xmax - w_leg
                    y0 = scene_ymin - h_leg - cell
                else:
                    x0 = scene_xmax - w_leg
                    y0 = scene_ymin
            else:
                cand = (scene_xmin, scene_ymin, scene_xmin + w_leg, scene_ymin + h_leg)
                if any(_boxes_overlap_strict(cand, cb) for cb in comp_bboxes):
                    x0 = scene_xmin
                    y0 = scene_ymin - h_leg - cell
                else:
                    x0 = scene_xmin
                    y0 = scene_ymin

            bbox_leg = (x0, y0, x0 + w_leg, y0 + h_leg)
            chrome_boxes["symbol_legend"] = ReservedBox(
                box_id="symbol_legend",
                kind="symbol_legend",
                bbox_px=bbox_leg,
                subgrid_bounds=_bbox_to_subgrid(bbox_leg),
                meta={
                    "title": title_str,
                    "stencil_ids": [s.stencil_id for s in active_stencils],
                    "row_count": row_count,
                },
            )

    tb = spec.get("title_block")
    if isinstance(tb, dict) and len(tb) > 0:
        style = str(tb.get("style") or "iso_frame")
        lines: list[str] = []
        raw_lines = tb.get("lines")
        if isinstance(raw_lines, list):
            for item in raw_lines:
                if isinstance(item, str) and item.strip():
                    lines.append(item.strip())
        for key in ("drawing_no", "rev", "date", "units", "sheet", "author", "org"):
            val = tb.get(key)
            if isinstance(val, str) and val.strip():
                lines.append(val.strip())
        spec_title = spec.get("title")
        if isinstance(spec_title, str) and spec_title.strip():
            lines.append(spec_title.strip())

        min_w = 160.0 if style == "minimal" else 200.0
        min_h = 60.0 if style == "minimal" else 80.0
        max_chars = max((len(line) for line in lines), default=12)
        raw_w = max(
            min_w,
            float(max_chars) * theme.char_advance_ratio * theme.font_size_px + 32.0,
        )
        w_tb = _snap_up_track(raw_w)
        line_h = theme.line_height_ratio * theme.font_size_px
        logo_stencil = tb.get("logo_stencil")
        logo_extra = 40.0 if isinstance(logo_stencil, str) and logo_stencil.strip() else 0.0
        raw_h = max(min_h, float(len(lines)) * line_h + 24.0) + logo_extra
        h_tb = _snap_up_track(raw_h)

        cand = (scene_xmax - w_tb, scene_ymax - h_tb, scene_xmax, scene_ymax)
        avoid_boxes = list(comp_bboxes)
        if "symbol_legend" in chrome_boxes:
            avoid_boxes.append(chrome_boxes["symbol_legend"].bbox_px)
        if any(_boxes_overlap_strict(cand, ab) for ab in avoid_boxes):
            x0 = max(scene_xmin, scene_xmax - w_tb)
            y0 = scene_ymax + cell
        else:
            x0 = scene_xmax - w_tb
            y0 = scene_ymax - h_tb

        bbox_tb = (x0, y0, x0 + w_tb, y0 + h_tb)
        chrome_boxes["title_block"] = ReservedBox(
            box_id="title_block",
            kind="title_block",
            bbox_px=bbox_tb,
            subgrid_bounds=_bbox_to_subgrid(bbox_tb),
            meta={
                "style": style,
                "lines": lines,
                "logo_stencil": logo_stencil if isinstance(logo_stencil, str) else None,
            },
        )

    return chrome_boxes


def _portal_axis(geom: ResolvedComponentGeometry) -> str:
    for port in geom.ports.values():
        if not port.optional:
            if port.dir in ("W", "E"):
                return "H"
            if port.dir in ("N", "S"):
                return "V"
    bw = geom.bbox_px[2] - geom.bbox_px[0]
    bh = geom.bbox_px[3] - geom.bbox_px[1]
    return "H" if bw <= bh else "V"


def _thread_gap_facing_collinear(port_a: ResolvedPort, port_b: ResolvedPort) -> bool:
    ax, ay = port_a.raw_px
    bx, by = port_b.raw_px
    max_span = 3.0 * float(CELL_PX) + 1e-6
    horiz = (
        (
            (port_a.dir == "E" and port_b.dir == "W" and ax <= bx + 1e-6)
            or (port_a.dir == "W" and port_b.dir == "E" and bx <= ax + 1e-6)
        )
        and abs(ay - by) <= 1e-6
        and abs(bx - ax) <= max_span
    )
    vert = (
        (
            (port_a.dir == "S" and port_b.dir == "N" and ay <= by + 1e-6)
            or (port_a.dir == "N" and port_b.dir == "S" and by <= ay + 1e-6)
        )
        and abs(ax - bx) <= 1e-6
        and abs(by - ay) <= max_span
    )
    return horiz or vert


def _heuristic_to_boxes(
    u: int,
    v: int,
    goal_boxes: list[tuple[int, int, int, int]],
) -> int:
    """Compute admissible Manhattan lower-bound cost to axis-aligned Steiner trunk boxes.

    Using segment bounding boxes rather than scanning every vertex in goal_set keeps
    the A* heuristic O(segments) instead of O(grid_vertices) on long trunks.
    """
    if len(goal_boxes) == 1:
        u0, v0, u1, v1 = goal_boxes[0]
        du = (u0 - u) if u < u0 else ((u - u1) if u > u1 else 0)
        dv = (v0 - v) if v < v0 else ((v - v1) if v > v1 else 0)
        return C_STEP * (du + dv)
    best = 1_000_000_000
    for u0, v0, u1, v1 in goal_boxes:
        du = (u0 - u) if u < u0 else ((u - u1) if u > u1 else 0)
        dv = (v0 - v) if v < v0 else ((v - v1) if v > v1 else 0)
        d = du + dv
        if d < best:
            best = d
            if best == 0:
                return 0
    return C_STEP * best


def _build_wall_edge_penalty(
    bordered_zones: list[tuple[int, int, int, int]],
    canvas_bounds: tuple[int, int, int, int],
) -> dict[tuple[tuple[int, int], tuple[int, int]], int]:
    """Pre-index bordered zone perimeter crossings for O(1) A* edge penalty lookup."""
    penalties: dict[tuple[tuple[int, int], tuple[int, int]], int] = {}
    cu_lo, cv_lo, cu_hi, cv_hi = canvas_bounds
    for zu0, zv0, zu1, zv1 in bordered_zones:
        if zu1 - zu0 < 2 or zv1 - zv0 < 2:
            continue
        v_start = max(zv0 + 1, cv_lo)
        v_end = min(zv1 - 1, cv_hi)
        if v_start <= v_end:
            if cu_lo <= zu0 and zu0 + 1 <= cu_hi:
                for v in range(v_start, v_end + 1):
                    ek = ((zu0, v), (zu0 + 1, v))
                    penalties[ek] = penalties.get(ek, 0) + C_ZONE_WALL
            if cu_lo <= zu1 - 1 and zu1 <= cu_hi:
                for v in range(v_start, v_end + 1):
                    ek = ((zu1 - 1, v), (zu1, v))
                    penalties[ek] = penalties.get(ek, 0) + C_ZONE_WALL
        u_start = max(zu0 + 1, cu_lo)
        u_end = min(zu1 - 1, cu_hi)
        if u_start <= u_end:
            if cv_lo <= zv0 and zv0 + 1 <= cv_hi:
                for u in range(u_start, u_end + 1):
                    ek = ((u, zv0), (u, zv0 + 1))
                    penalties[ek] = penalties.get(ek, 0) + C_ZONE_WALL
            if cv_lo <= zv1 - 1 and zv1 <= cv_hi:
                for u in range(u_start, u_end + 1):
                    ek = ((u, zv1 - 1), (u, zv1))
                    penalties[ek] = penalties.get(ek, 0) + C_ZONE_WALL
    return penalties


def _astar_manhattan(
    src: tuple[int, int],
    goal_set: set[tuple[int, int]],
    goal_boxes: list[tuple[int, int, int, int]],
    bounds: tuple[int, int, int, int],
    nid: str,
    blocked_vertices: set[tuple[int, int]],
    reserved_stubs: dict[tuple[int, int], set[str]],
    edge_owner: dict[tuple[tuple[int, int], tuple[int, int]], str],
    vertex_nets: dict[tuple[int, int], set[str]],
    net_mask: dict[str, dict[tuple[int, int], int]],
    wall_edge_penalty: dict[tuple[tuple[int, int], tuple[int, int]], int],
    *,
    start_dir_idx: int = -1,
    target_port_entry_dirs: dict[tuple[int, int], int] | None = None,
    portal_lane_locks: dict[tuple[int, int], tuple[tuple[str, str], ...]] | None = None,
) -> list[tuple[int, int]] | None:
    """Run heapq Manhattan A* on the 10 px sub-grid within bounded search limits.

    Prohibits collinear distinct-net overlap, enforces straight-through traversal
    at perpendicular crossings and foreign portal_lane_locks aprons, and rejects
    degree-4 shared-net goal taps to force staggered dual-T junctions.
    """
    if src in goal_set:
        return [src]

    u_lo, v_lo, u_hi, v_hi = bounds
    own_masks = net_mask[nid]
    src_mask = own_masks.get(src, 0)

    init_dir = start_dir_idx if start_dir_idx in (0, 1, 2, 3) else -1
    start_h = _heuristic_to_boxes(src[0], src[1], goal_boxes)
    heap: list[tuple[int, int, int, int, int, int]] = [
        (start_h, 0, 0, src[0], src[1], init_dir)
    ]
    best_g: dict[tuple[int, int, int], int] = {(src[0], src[1], init_dir): 0}
    parent: dict[tuple[int, int, int], tuple[int, int, int] | None] = {
        (src[0], src[1], init_dir): None
    }
    tie = 1

    while heap:
        _, g, _, u1, v1, prev_dir = heapq.heappop(heap)
        state = (u1, v1, prev_dir)
        if g > best_g.get(state, 1_000_000_000):
            continue

        p1 = (u1, v1)
        if p1 in goal_set:
            path: list[tuple[int, int]] = []
            cur: tuple[int, int, int] | None = state
            while cur is not None:
                path.append((cur[0], cur[1]))
                cur = parent[cur]
            path.reverse()
            return path

        p1_foreign = False
        if p1 != src and prev_dir != -1:
            p1_owners = vertex_nets.get(p1)
            if p1_owners:
                for o in p1_owners:
                    if o != nid:
                        p1_foreign = True
                        break
            if not p1_foreign and portal_lane_locks:
                locks1 = portal_lane_locks.get(p1)
                if locks1:
                    for owner_nid, _ in locks1:
                        if owner_nid != nid:
                            p1_foreign = True
                            break

        for d_idx, (du, dv, out_bit, in_bit) in enumerate(_DIRS):
            if p1_foreign and d_idx != prev_dir:
                continue

            if p1 == src:
                if (src_mask & out_bit) != 0 or (src_mask | out_bit).bit_count() > 3:
                    continue

            u2 = u1 + du
            v2 = v1 + dv
            if u2 < u_lo or u2 > u_hi or v2 < v_lo or v2 > v_hi:
                continue

            p2 = (u2, v2)
            is_goal = p2 in goal_set

            if not is_goal and p2 in blocked_vertices:
                continue

            stub_owners = reserved_stubs.get(p2)
            if stub_owners:
                has_foreign_stub = False
                for owner in stub_owners:
                    if owner != nid:
                        has_foreign_stub = True
                        break
                if has_foreign_stub:
                    continue

            if portal_lane_locks:
                locks2 = portal_lane_locks.get(p2)
                if locks2:
                    step_orient = "V" if d_idx in (0, 2) else "H"
                    blocked_by_apron = False
                    # Why not exempt is_goal from portal_lane_locks: foreign Steiner T-junction taps mutate net_mask away from orthogonal and block owner straight entry.
                    for owner_nid, req_orient in locks2:
                        if owner_nid != nid and (is_goal or step_orient != req_orient):
                            blocked_by_apron = True
                            break
                    if blocked_by_apron:
                        continue

            ekey = (p1, p2) if p1 < p2 else (p2, p1)
            if ekey in edge_owner:
                continue

            p2_owners = vertex_nets.get(p2)
            step_cross = 0
            if is_goal:
                if p2_owners:
                    has_foreign = False
                    for o in p2_owners:
                        if o != nid:
                            has_foreign = True
                            break
                    if has_foreign:
                        continue
                existing = own_masks.get(p2, 0)
                if (existing & in_bit) != 0 or (existing | in_bit).bit_count() >= 4:
                    continue
            else:
                if own_masks.get(p2, 0) != 0:
                    continue
                if p2_owners:
                    req_mask = _MASK_V if d_idx in (1, 3) else _MASK_H
                    valid_cross = True
                    for o in p2_owners:
                        if o != nid and net_mask[o].get(p2, 0) != req_mask:
                            valid_cross = False
                            break
                    if not valid_cross:
                        continue
                    step_cross = C_CROSS

            step_wall = wall_edge_penalty.get(ekey, 0) if wall_edge_penalty else 0

            step_turn = C_TURN if (prev_dir != -1 and d_idx != prev_dir) else 0
            req_entry = (
                target_port_entry_dirs.get(p2)
                if (is_goal and target_port_entry_dirs)
                else None
            )
            step_arrival = C_TURN if (req_entry is not None and d_idx != req_entry) else 0
            ng = g + C_STEP + step_turn + step_arrival + step_cross + step_wall
            nstate = (u2, v2, d_idx)
            if ng < best_g.get(nstate, 1_000_000_000):
                best_g[nstate] = ng
                parent[nstate] = state
                h = 0 if is_goal else _heuristic_to_boxes(u2, v2, goal_boxes)
                heapq.heappush(heap, (ng + h, ng, tie, u2, v2, d_idx))
                tie += 1

    return None


def _compress_path_to_segments(
    path: list[tuple[int, int]],
    branch_index: int,
) -> tuple[list[RoutedSegment], tuple[tuple[float, float], ...]]:
    if len(path) < 2:
        return ([], ())
    segments: list[RoutedSegment] = []
    poly_pts: list[tuple[float, float]] = [_subgrid_to_px(path[0])]
    seg_start = path[0]
    cur_orient = "H" if path[1][1] == path[0][1] else "V"

    for i in range(1, len(path)):
        prev_pt = path[i - 1]
        cur_pt = path[i]
        orient = "H" if cur_pt[1] == prev_pt[1] else "V"
        if orient != cur_orient:
            segments.append(
                RoutedSegment(
                    start_px=_subgrid_to_px(seg_start),
                    end_px=_subgrid_to_px(prev_pt),
                    orientation=cur_orient,
                    start_subgrid=seg_start,
                    end_subgrid=prev_pt,
                    is_stub=False,
                    branch_index=branch_index,
                )
            )
            poly_pts.append(_subgrid_to_px(prev_pt))
            seg_start = prev_pt
            cur_orient = orient

    end_pt = path[-1]
    segments.append(
        RoutedSegment(
            start_px=_subgrid_to_px(seg_start),
            end_px=_subgrid_to_px(end_pt),
            orientation=cur_orient,
            start_subgrid=seg_start,
            end_subgrid=end_pt,
            is_stub=False,
            branch_index=branch_index,
        )
    )
    poly_pts.append(_subgrid_to_px(end_pt))
    return (segments, tuple(poly_pts))


def _record_path_occupancy(
    path: list[tuple[int, int]],
    nid: str,
    net_mask: dict[str, dict[tuple[int, int], int]],
    vertex_nets: dict[tuple[int, int], set[str]],
    edge_owner: dict[tuple[tuple[int, int], tuple[int, int]], str],
) -> None:
    own_masks = net_mask[nid]
    for i in range(len(path) - 1):
        a = path[i]
        b = path[i + 1]
        dx = b[0] - a[0]
        dy = b[1] - a[1]
        if dx == 1 and dy == 0:
            out_bit, in_bit = _BIT_E, _BIT_W
        elif dx == -1 and dy == 0:
            out_bit, in_bit = _BIT_W, _BIT_E
        elif dx == 0 and dy == 1:
            out_bit, in_bit = _BIT_S, _BIT_N
        else:
            out_bit, in_bit = _BIT_N, _BIT_S
        own_masks[a] = own_masks.get(a, 0) | out_bit
        own_masks[b] = own_masks.get(b, 0) | in_bit
        vertex_nets.setdefault(a, set()).add(nid)
        vertex_nets.setdefault(b, set()).add(nid)
        ekey = (a, b) if a < b else (b, a)
        edge_owner[ekey] = nid


def _record_portal_passthrough_occupancy(
    slot_in: tuple[int, int],
    slot_out: tuple[int, int],
    nid: str,
    net_mask: dict[str, dict[tuple[int, int], int]],
    vertex_nets: dict[tuple[int, int], set[str]],
    edge_owner: dict[tuple[tuple[int, int], tuple[int, int]], str],
) -> None:
    own_masks = net_mask[nid]
    u0, v0 = slot_in
    u1, v1 = slot_out
    if u0 == u1:
        step = 1 if v1 > v0 else -1
        in_arm = _BIT_S if step == 1 else _BIT_N
        out_arm = _BIT_N if step == 1 else _BIT_S
        own_masks[slot_in] = own_masks.get(slot_in, 0) | in_arm
        own_masks[slot_out] = own_masks.get(slot_out, 0) | out_arm
        cur_v = v0
        while cur_v != v1:
            a = (u0, cur_v)
            b = (u0, cur_v + step)
            ekey = (a, b) if a < b else (b, a)
            edge_owner[ekey] = nid
            cur_v += step
    else:
        step = 1 if u1 > u0 else -1
        in_arm = _BIT_E if step == 1 else _BIT_W
        out_arm = _BIT_W if step == 1 else _BIT_E
        own_masks[slot_in] = own_masks.get(slot_in, 0) | in_arm
        own_masks[slot_out] = own_masks.get(slot_out, 0) | out_arm
        cur_u = u0
        while cur_u != u1:
            a = (cur_u, v0)
            b = (cur_u + step, v0)
            ekey = (a, b) if a < b else (b, a)
            edge_owner[ekey] = nid
            cur_u += step
    vertex_nets.setdefault(slot_in, set()).add(nid)
    vertex_nets.setdefault(slot_out, set()).add(nid)


def route_schematic(
    spec: dict[str, Any],
    resolved_layout: ResolvedLayout,
    geometries: dict[str, ResolvedComponentGeometry],
    theme: ThemeDef | None = None,
) -> tuple[RoutingResult, list[Diagnostic]]:
    """Route all schematic nets on the 10 px sub-grid with portals, rails, and Steiner A*.

    Handles THREAD_GAP as zero-stroke exploded joints (emitting THREAD_GAP_MISALIGNED
    when not collinearly facing), partitions bind_net rail flags locally, sorts via
    portal slots by transverse coordinate, protects portal approaches with
    perpendicular-only runway aprons and axis-aligned turn guidance, and runs
    two-phase corridor-first A* with an unconstrained Pass 3 fallback.
    """
    active_theme = theme if theme is not None else load_theme()
    diagnostics: list[Diagnostic] = []

    chrome_boxes = compute_chrome_boxes(spec, resolved_layout, geometries, active_theme)
    obstacle_boxes: dict[str, ReservedBox] = {}
    blocked_vertices: set[tuple[int, int]] = set()

    for cid, geom in geometries.items():
        sg = _bbox_to_subgrid(geom.bbox_px)
        obstacle_boxes[cid] = ReservedBox(
            box_id=cid,
            kind="component",
            bbox_px=geom.bbox_px,
            subgrid_bounds=sg,
        )
        for u in range(sg[0], sg[2] + 1):
            for v in range(sg[1], sg[3] + 1):
                blocked_vertices.add((u, v))

    for cbox_id, cbox in chrome_boxes.items():
        obstacle_boxes[cbox_id] = cbox
        sg = cbox.subgrid_bounds
        for u in range(sg[0], sg[2] + 1):
            for v in range(sg[1], sg[3] + 1):
                blocked_vertices.add((u, v))

    bordered_zones: list[tuple[int, int, int, int]] = []
    for zone in resolved_layout.zones.values():
        if zone.border in ("dashed", "solid"):
            gx, gy, gw, gh = zone.global_bounds
            bordered_zones.append(
                (
                    coord_to_subgrid(gx),
                    coord_to_subgrid(gy),
                    coord_to_subgrid(gx + gw),
                    coord_to_subgrid(gy + gh),
                )
            )

    bound_rails_by_net: dict[str, list[str]] = {}
    for cid, comp in resolved_layout.components.items():
        bnet = comp.get("bind_net")
        if (
            isinstance(bnet, str)
            and bnet.strip()
            and cid in geometries
            and geometries[cid].stencil.is_rail_flag
        ):
            bound_rails_by_net.setdefault(bnet, []).append(cid)

    routed_nets: dict[str, RoutedNet] = {}
    net_order_list: list[str] = []
    prepared_routable: list[
        tuple[
            int,
            str,
            dict[str, Any],
            str,
            list[_ResolvedPinEndpoint],
            list[list[_ResolvedPinEndpoint]],
            list[str],
        ]
    ] = []

    for net_idx, net in enumerate(resolved_layout.nets):
        net_id = str(net.get("id") or f"net_{net_idx}")
        net_order_list.append(net_id)
        style = str(net.get("style") or "")
        label = net.get("label") if isinstance(net.get("label"), str) else None
        size = net.get("size") if isinstance(net.get("size"), str) else None
        cut_length = net.get("cut_length") if isinstance(net.get("cut_length"), str) else None
        auto_gen = bool(net.get("auto_generated"))

        resolved_pins, groups, invalid_refs = partition_net_pins(
            net_id,
            net,
            resolved_layout,
            geometries,
            bound_rails_by_net=bound_rails_by_net,
        )
        for bad_ref in invalid_refs:
            diagnostics.append(
                Diagnostic(
                    code="UNROUTABLE_NET",
                    severity="error",
                    message=f"Net '{net_id}' references unknown component or port '{bad_ref}'.",
                    target_id=net_id,
                    remedy="Verify component ID and port name exist in the resolved stencil.",
                )
            )

        if style == "THREAD_GAP":
            for i in range(len(resolved_pins) - 1):
                pa = resolved_pins[i].port
                pb = resolved_pins[i + 1].port
                if not _thread_gap_facing_collinear(pa, pb):
                    diagnostics.append(
                        Diagnostic(
                            code="THREAD_GAP_MISALIGNED",
                            severity="warning",
                            message=(
                                f"THREAD_GAP net '{net_id}' connects non-collinear or distant ports "
                                f"'{resolved_pins[i].canonical_ref}' and '{resolved_pins[i + 1].canonical_ref}'."
                            ),
                            target_id=net_id,
                            coords=(
                                pa.raw_px[0] / float(CELL_PX),
                                pa.raw_px[1] / float(CELL_PX),
                            ),
                            remedy="Align facing ports collinearly within <= 3.0 cells or use a routed pipe/hose style.",
                        )
                    )
            routed_nets[net_id] = RoutedNet(
                net_id=net_id,
                style="THREAD_GAP",
                visible=False,
                pins=tuple(ep.canonical_ref for ep in resolved_pins),
                segments=(),
                polylines_px=(),
                auto_generated=auto_gen,
                label=label,
                size=size,
                cut_length=cut_length,
            )
            continue

        raw_via = net.get("via")
        valid_vias: list[str] = []
        if isinstance(raw_via, list):
            for raw_pid in raw_via:
                pid = str(raw_pid)
                pgeom = geometries.get(pid)
                if pgeom is None or not pgeom.stencil.is_portal:
                    diagnostics.append(
                        Diagnostic(
                            code="UNROUTABLE_NET",
                            severity="error",
                            message=f"Net '{net_id}' references invalid or non-portal 'via' target '{pid}'.",
                            target_id=net_id,
                            remedy="Reference a placed portal stencil (e.g. 'bulkhead_pass', 'grommet').",
                        )
                    )
                else:
                    valid_vias.append(pid)

        prepared_routable.append(
            (net_idx, net_id, net, style, resolved_pins, groups, valid_vias)
        )

    portal_requests: dict[
        str, list[tuple[int, int, int, int, str, int, int]]
    ] = {}
    for net_idx, net_id, _, _, _, groups, valid_vias in prepared_routable:
        if not valid_vias:
            continue
        for g_idx, group in enumerate(groups):
            if len(group) < 2:
                continue
            src_u, src_v = group[0].port.stub_subgrid
            for pid in valid_vias:
                axis = _portal_axis(geometries[pid])
                trans = src_v if axis == "H" else src_u
                longi = src_u if axis == "H" else src_v
                portal_requests.setdefault(pid, []).append(
                    (trans, longi, net_idx, g_idx, net_id, src_u, src_v)
                )

    portal_assignments: dict[tuple[str, int, str], _PortalPassInfo] = {}
    track = float(TRACK_PX)

    for pid, reqs in portal_requests.items():
        reqs.sort(key=lambda item: (item[0], item[1], item[2], item[3], item[4]))
        pgeom = geometries[pid]
        axis = _portal_axis(pgeom)
        n_tracks = max(pgeom.stencil.slots, len(reqs))
        xmin, ymin, xmax, ymax = pgeom.bbox_px
        if axis == "H":
            t_center = int(round(pgeom.center_px[1] / track))
            t_base = t_center - (n_tracks // 2) + (1 if n_tracks % 2 == 0 else 0)
            u_west = math.floor((xmin - track + 1e-9) / track)
            u_east = math.ceil((xmax + track - 1e-9) / track)
            for slot_idx, (_, _, _, g_idx, net_id, src_u, _) in enumerate(reqs):
                v_slot = t_base + slot_idx
                if abs(src_u - u_west) <= abs(src_u - u_east):
                    s_in, s_out = (u_west, v_slot), (u_east, v_slot)
                    in_dir_idx, out_dir_idx = 1, 1
                else:
                    s_in, s_out = (u_east, v_slot), (u_west, v_slot)
                    in_dir_idx, out_dir_idx = 3, 3
                portal_assignments[(net_id, g_idx, pid)] = _PortalPassInfo(
                    portal_id=pid,
                    slot_idx=slot_idx,
                    slot_in=s_in,
                    slot_out=s_out,
                    orientation="H",
                    in_dir_idx=in_dir_idx,
                    out_dir_idx=out_dir_idx,
                )
        else:
            t_center = int(round(pgeom.center_px[0] / track))
            t_base = t_center - (n_tracks // 2) + (1 if n_tracks % 2 == 0 else 0)
            v_north = math.floor((ymin - track + 1e-9) / track)
            v_south = math.ceil((ymax + track - 1e-9) / track)
            for slot_idx, (_, _, _, g_idx, net_id, _, src_v) in enumerate(reqs):
                u_slot = t_base + slot_idx
                if abs(src_v - v_north) <= abs(src_v - v_south):
                    s_in, s_out = (u_slot, v_north), (u_slot, v_south)
                    in_dir_idx, out_dir_idx = 2, 2
                else:
                    s_in, s_out = (u_slot, v_south), (u_slot, v_north)
                    in_dir_idx, out_dir_idx = 0, 0
                portal_assignments[(net_id, g_idx, pid)] = _PortalPassInfo(
                    portal_id=pid,
                    slot_idx=slot_idx,
                    slot_in=s_in,
                    slot_out=s_out,
                    orientation="V",
                    in_dir_idx=in_dir_idx,
                    out_dir_idx=out_dir_idx,
                )

    reserved_stubs: dict[tuple[int, int], set[str]] = {}
    vertex_nets: dict[tuple[int, int], set[str]] = {}
    edge_owner: dict[tuple[tuple[int, int], tuple[int, int]], str] = {}
    net_mask: dict[str, dict[tuple[int, int], int]] = {}

    base_xmin, base_ymin, base_xmax, base_ymax = _compute_base_scene_bbox(
        resolved_layout, geometries
    )
    scene_u_min = math.floor(base_xmin / track)
    scene_v_min = math.floor(base_ymin / track)
    scene_u_max = math.ceil(base_xmax / track)
    scene_v_max = math.ceil(base_ymax / track)

    for cbox in chrome_boxes.values():
        cu0, cv0, cu1, cv1 = cbox.subgrid_bounds
        if cu0 < scene_u_min:
            scene_u_min = cu0
        if cv0 < scene_v_min:
            scene_v_min = cv0
        if cu1 > scene_u_max:
            scene_u_max = cu1
        if cv1 > scene_v_max:
            scene_v_max = cv1

    for _, net_id, net, _, resolved_pins, groups, valid_vias in prepared_routable:
        own_masks = net_mask.setdefault(net_id, {})
        for ep in resolved_pins:
            sg = ep.port.stub_subgrid
            reserved_stubs.setdefault(sg, set()).add(net_id)
            inward = _PORT_INWARD_BIT.get(ep.port.dir, 0)
            own_masks[sg] = own_masks.get(sg, 0) | inward
            vertex_nets.setdefault(sg, set()).add(net_id)
            if sg[0] < scene_u_min:
                scene_u_min = sg[0]
            if sg[1] < scene_v_min:
                scene_v_min = sg[1]
            if sg[0] > scene_u_max:
                scene_u_max = sg[0]
            if sg[1] > scene_v_max:
                scene_v_max = sg[1]

        for g_idx, group in enumerate(groups):
            if len(group) < 2:
                continue
            for pid in valid_vias:
                pinfo = portal_assignments.get((net_id, g_idx, pid))
                if pinfo is None:
                    continue
                reserved_stubs.setdefault(pinfo.slot_in, set()).add(net_id)
                reserved_stubs.setdefault(pinfo.slot_out, set()).add(net_id)
                _record_portal_passthrough_occupancy(
                    pinfo.slot_in,
                    pinfo.slot_out,
                    net_id,
                    net_mask,
                    vertex_nets,
                    edge_owner,
                )
                for pt in (pinfo.slot_in, pinfo.slot_out):
                    if pt[0] < scene_u_min:
                        scene_u_min = pt[0]
                    if pt[1] < scene_v_min:
                        scene_v_min = pt[1]
                    if pt[0] > scene_u_max:
                        scene_u_max = pt[0]
                    if pt[1] > scene_v_max:
                        scene_v_max = pt[1]

        raw_wps = net.get("waypoints")
        if isinstance(raw_wps, list):
            for wp in raw_wps:
                if (
                    isinstance(wp, (list, tuple))
                    and len(wp) == 2
                    and _is_finite_num(wp[0])
                    and _is_finite_num(wp[1])
                ):
                    wu = coord_to_subgrid(float(wp[0]))
                    wv = coord_to_subgrid(float(wp[1]))
                    if wu < scene_u_min:
                        scene_u_min = wu
                    if wv < scene_v_min:
                        scene_v_min = wv
                    if wu > scene_u_max:
                        scene_u_max = wu
                    if wv > scene_v_max:
                        scene_v_max = wv

    # Why not extend reserved_stubs outward: hard-blocking approach vertices shifts the corner bottleneck outward and blocks perpendicular CrossingBridge intersections.
    raw_portal_lane_locks: dict[tuple[int, int], list[tuple[str, str]]] = {}
    for (net_id, _, pid), pinfo in portal_assignments.items():
        depth = min(
            PORTAL_APRON_MAX_TRACKS,
            max(PORTAL_APRON_MIN_TRACKS, len(portal_requests.get(pid, ()))),
        )
        req_foreign_orient = "V" if pinfo.orientation == "H" else "H"
        du_in, dv_in = -_DIRS[pinfo.in_dir_idx][0], -_DIRS[pinfo.in_dir_idx][1]
        du_out, dv_out = _DIRS[pinfo.out_dir_idx][0], _DIRS[pinfo.out_dir_idx][1]
        lock_entry = (net_id, req_foreign_orient)
        for base_pt, du, dv in (
            (pinfo.slot_in, du_in, dv_in),
            (pinfo.slot_out, du_out, dv_out),
        ):
            for k in range(1, depth + 1):
                ap_pt = (base_pt[0] + k * du, base_pt[1] + k * dv)
                if ap_pt in blocked_vertices or ap_pt in reserved_stubs:
                    break
                bucket = raw_portal_lane_locks.setdefault(ap_pt, [])
                if lock_entry not in bucket:
                    bucket.append(lock_entry)
    portal_lane_locks: dict[tuple[int, int], tuple[tuple[str, str], ...]] | None = (
        {pt: tuple(entries) for pt, entries in raw_portal_lane_locks.items()}
        if raw_portal_lane_locks
        else None
    )

    canvas_bounds = (
        scene_u_min - _CANVAS_PAD_TRACKS,
        scene_v_min - _CANVAS_PAD_TRACKS,
        scene_u_max + _CANVAS_PAD_TRACKS,
        scene_v_max + _CANVAS_PAD_TRACKS,
    )
    wall_edge_penalty = _build_wall_edge_penalty(bordered_zones, canvas_bounds)

    def _route_two_phase(
        src_pt: tuple[int, int],
        goal_set: set[tuple[int, int]],
        goal_boxes: list[tuple[int, int, int, int]],
        nid: str,
        *,
        start_dir_idx: int = -1,
        target_port_entry_dirs: dict[tuple[int, int], int] | None = None,
    ) -> list[tuple[int, int]] | None:
        if src_pt in goal_set:
            return [src_pt]
        su, sv = src_pt
        if goal_boxes:
            best_key: tuple[int, int, int] | None = None
            near_u, near_v = su, sv
            for u0, v0, u1, v1 in goal_boxes:
                cu = u0 if su < u0 else (u1 if su > u1 else su)
                cv = v0 if sv < v0 else (v1 if sv > v1 else sv)
                cand_key = (abs(su - cu) + abs(sv - cv), cu, cv)
                if best_key is None or cand_key < best_key:
                    best_key = cand_key
                    near_u, near_v = cu, cv
            near_pt = (near_u, near_v)
        else:
            near_pt = min(
                goal_set,
                key=lambda gp: (abs(su - gp[0]) + abs(sv - gp[1]), gp[0], gp[1]),
            )
        corridor = (
            max(canvas_bounds[0], min(su, near_pt[0]) - CORRIDOR_PAD_TRACKS),
            max(canvas_bounds[1], min(sv, near_pt[1]) - CORRIDOR_PAD_TRACKS),
            min(canvas_bounds[2], max(su, near_pt[0]) + CORRIDOR_PAD_TRACKS),
            min(canvas_bounds[3], max(sv, near_pt[1]) + CORRIDOR_PAD_TRACKS),
        )
        found = _astar_manhattan(
            src_pt,
            goal_set,
            goal_boxes,
            corridor,
            nid,
            blocked_vertices,
            reserved_stubs,
            edge_owner,
            vertex_nets,
            net_mask,
            wall_edge_penalty,
            start_dir_idx=start_dir_idx,
            target_port_entry_dirs=target_port_entry_dirs,
            portal_lane_locks=portal_lane_locks,
        )
        if found is not None:
            return found
        found = _astar_manhattan(
            src_pt,
            goal_set,
            goal_boxes,
            canvas_bounds,
            nid,
            blocked_vertices,
            reserved_stubs,
            edge_owner,
            vertex_nets,
            net_mask,
            wall_edge_penalty,
            start_dir_idx=start_dir_idx,
            target_port_entry_dirs=target_port_entry_dirs,
            portal_lane_locks=portal_lane_locks,
        )
        if found is not None or portal_lane_locks is None:
            return found
        return _astar_manhattan(
            src_pt,
            goal_set,
            goal_boxes,
            canvas_bounds,
            nid,
            blocked_vertices,
            reserved_stubs,
            edge_owner,
            vertex_nets,
            net_mask,
            wall_edge_penalty,
            start_dir_idx=start_dir_idx,
            target_port_entry_dirs=target_port_entry_dirs,
            portal_lane_locks=None,
        )

    pending_routed_meta: dict[str, dict[str, Any]] = {}

    for _, net_id, net, style, resolved_pins, groups, valid_vias in prepared_routable:
        segments: list[RoutedSegment] = []
        polylines: list[tuple[tuple[float, float], ...]] = []
        portal_slots: dict[str, int] = {}
        branch_idx = 0

        raw_wps = net.get("waypoints")
        waypoints_sg: list[tuple[int, int]] = []
        if isinstance(raw_wps, list):
            for wp in raw_wps:
                if (
                    isinstance(wp, (list, tuple))
                    and len(wp) == 2
                    and _is_finite_num(wp[0])
                    and _is_finite_num(wp[1])
                ):
                    waypoints_sg.append(
                        (coord_to_subgrid(float(wp[0])), coord_to_subgrid(float(wp[1])))
                    )

        for g_idx, group in enumerate(groups):
            if not group:
                continue
            for ep in group:
                if ep.port.raw_px != ep.port.stub_px:
                    stub_orient = "H" if ep.port.dir in ("E", "W") else "V"
                    segments.append(
                        RoutedSegment(
                            start_px=ep.port.raw_px,
                            end_px=ep.port.stub_px,
                            orientation=stub_orient,
                            start_subgrid=None,
                            end_subgrid=ep.port.stub_subgrid,
                            is_stub=True,
                            branch_index=branch_idx,
                        )
                    )

            if len(group) < 2:
                continue

            cur_pt = group[0].port.stub_subgrid
            cur_dir_idx = _PORT_OUTWARD_DIR_IDX.get(group[0].port.dir, -1)
            tree_verts: set[tuple[int, int]] = {cur_pt}
            tree_boxes: list[tuple[int, int, int, int]] = [
                (cur_pt[0], cur_pt[1], cur_pt[0], cur_pt[1])
            ]

            def _commit_hop(hop_path: list[tuple[int, int]], b_idx: int) -> None:
                if len(hop_path) < 2:
                    return
                _record_path_occupancy(hop_path, net_id, net_mask, vertex_nets, edge_owner)
                segs, poly = _compress_path_to_segments(hop_path, b_idx)
                segments.extend(segs)
                if poly:
                    polylines.append(poly)
                for pt in hop_path:
                    tree_verts.add(pt)
                for seg in segs:
                    if seg.start_subgrid is not None and seg.end_subgrid is not None:
                        su0, sv0 = seg.start_subgrid
                        su1, sv1 = seg.end_subgrid
                        tree_boxes.append(
                            (min(su0, su1), min(sv0, sv1), max(su0, su1), max(sv0, sv1))
                        )

            for pid in valid_vias:
                pinfo = portal_assignments.get((net_id, g_idx, pid))
                if pinfo is None:
                    continue
                portal_slots[pid] = pinfo.slot_idx
                hop = _route_two_phase(
                    cur_pt,
                    {pinfo.slot_in},
                    [(pinfo.slot_in[0], pinfo.slot_in[1], pinfo.slot_in[0], pinfo.slot_in[1])],
                    net_id,
                    start_dir_idx=cur_dir_idx,
                    target_port_entry_dirs={pinfo.slot_in: pinfo.in_dir_idx},
                )
                if hop is None:
                    diagnostics.append(
                        Diagnostic(
                            code="UNROUTABLE_NET",
                            severity="error",
                            message=f"Net '{net_id}' could not route to portal '{pid}'.",
                            target_id=net_id,
                            remedy="Clear obstacles around the portal or increase zone spacing.",
                        )
                    )
                else:
                    _commit_hop(hop, branch_idx)
                    branch_idx += 1

                p_start_px = _subgrid_to_px(pinfo.slot_in)
                p_end_px = _subgrid_to_px(pinfo.slot_out)
                segments.append(
                    RoutedSegment(
                        start_px=p_start_px,
                        end_px=p_end_px,
                        orientation=pinfo.orientation,
                        start_subgrid=pinfo.slot_in,
                        end_subgrid=pinfo.slot_out,
                        is_stub=True,
                        branch_index=branch_idx,
                    )
                )
                polylines.append((p_start_px, p_end_px))
                if pinfo.slot_in not in tree_verts:
                    tree_verts.add(pinfo.slot_in)
                    tree_boxes.append(
                        (pinfo.slot_in[0], pinfo.slot_in[1], pinfo.slot_in[0], pinfo.slot_in[1])
                    )
                if pinfo.slot_out not in tree_verts:
                    tree_verts.add(pinfo.slot_out)
                    tree_boxes.append(
                        (pinfo.slot_out[0], pinfo.slot_out[1], pinfo.slot_out[0], pinfo.slot_out[1])
                    )
                cur_pt = pinfo.slot_out
                cur_dir_idx = pinfo.out_dir_idx
                branch_idx += 1

            for wp_pt in waypoints_sg:
                hop = _route_two_phase(
                    cur_pt,
                    {wp_pt},
                    [(wp_pt[0], wp_pt[1], wp_pt[0], wp_pt[1])],
                    net_id,
                    start_dir_idx=cur_dir_idx,
                    target_port_entry_dirs=None,
                )
                if hop is None:
                    diagnostics.append(
                        Diagnostic(
                            code="UNROUTABLE_NET",
                            severity="error",
                            message=f"Net '{net_id}' could not reach waypoint {wp_pt}.",
                            target_id=net_id,
                            remedy="Move waypoint outside component or chrome obstacle bounds.",
                        )
                    )
                else:
                    _commit_hop(hop, branch_idx)
                    cur_pt = wp_pt
                    cur_dir_idx = -1
                    branch_idx += 1

            p1_sg = group[1].port.stub_subgrid
            p1_entry = (
                {p1_sg: _PORT_ARRIVAL_DIR_IDX[group[1].port.dir]}
                if group[1].port.dir in _PORT_ARRIVAL_DIR_IDX
                else None
            )
            hop_p1 = _route_two_phase(
                cur_pt,
                {p1_sg},
                [(p1_sg[0], p1_sg[1], p1_sg[0], p1_sg[1])],
                net_id,
                start_dir_idx=cur_dir_idx,
                target_port_entry_dirs=p1_entry,
            )
            if hop_p1 is None:
                diagnostics.append(
                    Diagnostic(
                        code="UNROUTABLE_NET",
                        severity="error",
                        message=(
                            f"Net '{net_id}' could not route between "
                            f"'{group[0].canonical_ref}' and '{group[1].canonical_ref}'."
                        ),
                        target_id=net_id,
                        remedy="Increase component spacing or adjust placement to open a routing channel.",
                    )
                )
            else:
                _commit_hop(hop_p1, branch_idx)
                if p1_sg not in tree_verts:
                    tree_verts.add(p1_sg)
                    tree_boxes.append((p1_sg[0], p1_sg[1], p1_sg[0], p1_sg[1]))
                branch_idx += 1

            for extra_ep in group[2:]:
                src_extra = extra_ep.port.stub_subgrid
                hop_extra = _route_two_phase(
                    src_extra,
                    tree_verts,
                    tree_boxes,
                    net_id,
                    start_dir_idx=_PORT_OUTWARD_DIR_IDX.get(extra_ep.port.dir, -1),
                    # Why not target_port_entry_dirs on tree_verts: interior Steiner trunk taps must remain penalty-free for perpendicular degree-3 T-junctions.
                    target_port_entry_dirs=None,
                )
                if hop_extra is None:
                    diagnostics.append(
                        Diagnostic(
                            code="UNROUTABLE_NET",
                            severity="error",
                            message=(
                                f"Net '{net_id}' could not tap pin '{extra_ep.canonical_ref}' into Steiner tree."
                            ),
                            target_id=net_id,
                            remedy="Increase component spacing or add a routing channel near the pin.",
                        )
                    )
                else:
                    _commit_hop(hop_extra, branch_idx)
                    branch_idx += 1

        ls = active_theme.line_styles.get(style)
        visible = ls.visible if ls is not None else True
        pending_routed_meta[net_id] = {
            "style": style,
            "visible": visible,
            "pins": tuple(ep.canonical_ref for ep in resolved_pins),
            "segments": tuple(segments),
            "polylines_px": tuple(polylines),
            "via": tuple(valid_vias),
            "partition_count": len(groups),
            "portal_slots": portal_slots,
            "auto_generated": bool(net.get("auto_generated")),
            "label": net.get("label") if isinstance(net.get("label"), str) else None,
            "size": net.get("size") if isinstance(net.get("size"), str) else None,
            "cut_length": net.get("cut_length") if isinstance(net.get("cut_length"), str) else None,
        }

    net_order_tuple = tuple(net_order_list)
    net_order_idx = {nid: idx for idx, nid in enumerate(net_order_tuple)}

    crossing_bridges_list: list[CrossingBridge] = []
    crossings_by_net: dict[str, int] = {nid: 0 for nid in net_order_tuple}

    for pt in sorted(vertex_nets.keys()):
        owners = vertex_nets[pt]
        if len(owners) < 2:
            continue
        h_nid: str | None = None
        v_nid: str | None = None
        for nid in sorted(owners, key=lambda x: net_order_idx.get(x, 0)):
            mask = net_mask.get(nid, {}).get(pt, 0)
            if mask == _MASK_H and h_nid is None:
                h_nid = nid
            elif mask == _MASK_V and v_nid is None:
                v_nid = nid
        if h_nid is not None and v_nid is not None and h_nid != v_nid:
            later_nid = h_nid if net_order_idx[h_nid] > net_order_idx[v_nid] else v_nid
            crossing_bridges_list.append(
                CrossingBridge(
                    subgrid=pt,
                    center_px=_subgrid_to_px(pt),
                    horizontal_net_id=h_nid,
                    vertical_net_id=v_nid,
                    later_net_id=later_nid,
                    radius_px=BRIDGE_RADIUS_PX,
                )
            )
            crossings_by_net[h_nid] = crossings_by_net.get(h_nid, 0) + 1
            crossings_by_net[v_nid] = crossings_by_net.get(v_nid, 0) + 1

    all_junctions: list[JunctionDot] = []
    for net_id in net_order_tuple:
        if net_id in routed_nets:
            continue
        meta = pending_routed_meta[net_id]
        net_juncs: list[JunctionDot] = []
        own_masks = net_mask.get(net_id, {})
        for pt in sorted(own_masks.keys()):
            deg = own_masks[pt].bit_count()
            if deg == 3:
                jdot = JunctionDot(
                    net_id=net_id,
                    subgrid=pt,
                    center_px=_subgrid_to_px(pt),
                    radius_px=JUNCTION_RADIUS_PX,
                    degree=3,
                )
                net_juncs.append(jdot)
                all_junctions.append(jdot)
        routed_nets[net_id] = RoutedNet(
            net_id=net_id,
            style=meta["style"],
            visible=meta["visible"],
            pins=meta["pins"],
            segments=meta["segments"],
            polylines_px=meta["polylines_px"],
            via=meta["via"],
            junctions=tuple(net_juncs),
            crossings=crossings_by_net.get(net_id, 0),
            partition_count=meta["partition_count"],
            portal_slots=meta["portal_slots"],
            auto_generated=meta["auto_generated"],
            label=meta["label"],
            size=meta["size"],
            cut_length=meta["cut_length"],
        )

    c_xmin, c_ymin, c_xmax, c_ymax = base_xmin, base_ymin, base_xmax, base_ymax
    for cbox in chrome_boxes.values():
        bx0, by0, bx1, by1 = cbox.bbox_px
        if bx0 < c_xmin:
            c_xmin = bx0
        if by0 < c_ymin:
            c_ymin = by0
        if bx1 > c_xmax:
            c_xmax = bx1
        if by1 > c_ymax:
            c_ymax = by1
    for rnet in routed_nets.values():
        for seg in rnet.segments:
            sx0, sy0, sx1, sy1 = seg.bbox_px
            if sx0 < c_xmin:
                c_xmin = sx0
            if sy0 < c_ymin:
                c_ymin = sy0
            if sx1 > c_xmax:
                c_xmax = sx1
            if sy1 > c_ymax:
                c_ymax = sy1

    result = RoutingResult(
        nets=routed_nets,
        net_order=net_order_tuple,
        chrome_boxes=chrome_boxes,
        obstacle_boxes=obstacle_boxes,
        junction_dots=tuple(all_junctions),
        crossing_bridges=tuple(crossing_bridges_list),
        canvas_bbox_px=(c_xmin, c_ymin, c_xmax, c_ymax),
    )
    return (result, diagnostics)
