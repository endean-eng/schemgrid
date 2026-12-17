from __future__ import annotations

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from schemgrid.errors import Diagnostic
from schemgrid.layout import ResolvedLayout
from schemgrid.router import RoutingResult, partition_net_pins
from schemgrid.schema import CELL_PX, TRACK_PX
from schemgrid.stencils import (
    ResolvedComponentGeometry,
    ResolvedPort,
    ThemeDef,
    load_theme,
    normalize_mate_size,
)

_HOSE_SAE45_COMPAT: frozenset[str] = frozenset(
    ("SAE45_M", "SAE45_SWIVEL", "HOSE_END", "NPT_M", "NPT_F", "NPT", "HYD_PORT")
)
_DIRECT_SAE45_COMPAT: frozenset[str] = frozenset(("SAE45_SWIVEL", "HOSE_END"))
_NPT_KINDS: frozenset[str] = frozenset(("NPT_M", "NPT_F", "NPT"))
_FACE_RANK: dict[str, int] = {"N": 0, "S": 1, "E": 2, "W": 3}

ObbRecord = tuple[float, float, float, float, float, float, bool]


@dataclass(frozen=True)
class PlacedLabel:
    """Resolved callout, inline pill, schedule badge, or body glyph placement record."""

    label_id: str
    kind: str
    target_id: str
    lines: tuple[str, ...]
    center_px: tuple[float, float]
    unrotated_size_px: tuple[float, float]
    aabb_px: tuple[float, float, float, float]
    angle_deg: float = 0.0
    font_size_px: float = 12.0
    host_comp_id: str | None = None
    badge_index: int | None = None


@dataclass(frozen=True)
class LegendEntry:
    """Numbered wire/line schedule entry emitted when an inline pill falls back to [N]."""

    badge_index: int
    net_id: str
    text: str
    style: str
    badge_text: str


@dataclass
class LintReport:
    """Aggregated spatial, mating, and label-placement lint report for a schematic."""

    diagnostics: list[Diagnostic]
    placed_labels: list[PlacedLabel]
    legend_entries: list[LegendEntry]
    schedule_box_px: tuple[float, float, float, float] | None = None

    @property
    def ok(self) -> bool:
        return not any(d.severity.lower() == "error" for d in self.diagnostics)

    @property
    def error_count(self) -> int:
        return sum(1 for d in self.diagnostics if d.severity.lower() == "error")


def _boxes_overlap_strict(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> bool:
    return (min(a[2], b[2]) - max(a[0], b[0]) > 1e-6) and (
        min(a[3], b[3]) - max(a[1], b[1]) > 1e-6
    )


def _center_aabb(cx: float, cy: float, w: float, h: float) -> tuple[float, float, float, float]:
    hw = 0.5 * w
    hh = 0.5 * h
    return (cx - hw, cy - hh, cx + hw, cy + hh)


def _is_finite_num(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(val)


def _make_obb(
    cx: float,
    cy: float,
    w: float,
    h: float,
    angle_deg: float = 0.0,
) -> ObbRecord:
    if abs(angle_deg) < 1e-6:
        return (cx, cy, 0.5 * w, 0.5 * h, 1.0, 0.0, False)
    theta = float(angle_deg) * math.pi / 180.0
    return (cx, cy, 0.5 * w, 0.5 * h, math.cos(theta), math.sin(theta), True)


def _aabb_to_obb(bbox: tuple[float, float, float, float]) -> ObbRecord:
    x0, y0, x1, y1 = bbox
    return (
        0.5 * (x0 + x1),
        0.5 * (y0 + y1),
        0.5 * (x1 - x0),
        0.5 * (y1 - y0),
        1.0,
        0.0,
        False,
    )


def _obb_overlaps_strict(a: ObbRecord, b: ObbRecord) -> bool:
    """Evaluate 4-axis 2D Separating Axis Theorem intersection between two OBBs."""
    acx, acy, aw, ah, acos, asin, _ = a
    bcx, bcy, bw, bh, bcos, bsin, _ = b
    dx = bcx - acx
    dy = bcy - acy
    ac = abs(acos * bcos + asin * bsin)
    as_ = abs(acos * bsin - asin * bcos)
    if abs(dx * acos + dy * asin) >= aw + bw * ac + bh * as_ - 1e-6:
        return False
    if abs(-dx * asin + dy * acos) >= ah + bw * as_ + bh * ac - 1e-6:
        return False
    if abs(dx * bcos + dy * bsin) >= bw + aw * ac + ah * as_ - 1e-6:
        return False
    if abs(-dx * bsin + dy * bcos) >= bh + aw * as_ + ah * ac - 1e-6:
        return False
    return True


def _point_to_bbox_dist(
    px: float,
    py: float,
    bbox: tuple[float, float, float, float],
) -> float:
    x0, y0, x1, y1 = bbox
    dx = (x0 - px) if px < x0 else ((px - x1) if px > x1 else 0.0)
    dy = (y0 - py) if py < y0 else ((py - y1) if py > y1 else 0.0)
    return math.hypot(dx, dy)


def placed_labels_overlap_obb(a: PlacedLabel, b: PlacedLabel) -> bool:
    """Return True if two placed labels intersect under narrow-phase 2D OBB SAT."""
    if not _boxes_overlap_strict(a.aabb_px, b.aabb_px):
        return False
    return _obb_overlaps_strict(
        _make_obb(
            a.center_px[0],
            a.center_px[1],
            a.unrotated_size_px[0],
            a.unrotated_size_px[1],
            a.angle_deg,
        ),
        _make_obb(
            b.center_px[0],
            b.center_px[1],
            b.unrotated_size_px[0],
            b.unrotated_size_px[1],
            b.angle_deg,
        ),
    )


def _pair_collides(
    bbox: tuple[float, float, float, float],
    cand_obb: ObbRecord | None,
    cand_rotated: bool,
    item_bbox: tuple[float, float, float, float],
    item_obb: ObbRecord | None,
) -> bool:
    if not _boxes_overlap_strict(bbox, item_bbox):
        return False
    if cand_rotated or (item_obb is not None and item_obb[6]):
        return _obb_overlaps_strict(
            cand_obb if cand_obb is not None else _aabb_to_obb(bbox),
            item_obb if item_obb is not None else _aabb_to_obb(item_bbox),
        )
    return True


class _SpatialHashGrid:
    """2D uniform spatial hash grid avoiding O(N^2) pairwise AABB scans in lint loops."""

    def __init__(self, cell_size: float, max_buckets_per_item: int = 256) -> None:
        self._cell_size = cell_size
        self._max_buckets = max_buckets_per_item
        self._buckets: dict[
            tuple[int, int],
            list[tuple[int, tuple[float, float, float, float], Any, ObbRecord | None]],
        ] = {}
        self._overflow: list[
            tuple[int, tuple[float, float, float, float], Any, ObbRecord | None]
        ] = []
        self._all_items: list[
            tuple[int, tuple[float, float, float, float], Any, ObbRecord | None]
        ] = []

    def add(
        self,
        bbox: tuple[float, float, float, float],
        payload: Any,
        obb: ObbRecord | None = None,
    ) -> None:
        x0, y0, x1, y1 = bbox
        if x1 - x0 <= 1e-6 or y1 - y0 <= 1e-6:
            return
        item_id = len(self._all_items)
        entry = (item_id, bbox, payload, obb)
        self._all_items.append(entry)
        s = self._cell_size
        ix0 = math.floor(x0 / s)
        iy0 = math.floor(y0 / s)
        ix1 = math.floor(x1 / s)
        iy1 = math.floor(y1 / s)
        if (ix1 - ix0 + 1) * (iy1 - iy0 + 1) > self._max_buckets:
            self._overflow.append(entry)
            return
        buckets = self._buckets
        for ix in range(ix0, ix1 + 1):
            for iy in range(iy0, iy1 + 1):
                key = (ix, iy)
                bucket = buckets.get(key)
                if bucket is None:
                    buckets[key] = [entry]
                else:
                    bucket.append(entry)

    def query_overlaps(self, bbox: tuple[float, float, float, float]) -> list[Any]:
        x0, y0, x1, y1 = bbox
        if x1 - x0 <= 1e-6 or y1 - y0 <= 1e-6:
            return []
        s = self._cell_size
        ix0 = math.floor(x0 / s)
        iy0 = math.floor(y0 / s)
        ix1 = math.floor(x1 / s)
        iy1 = math.floor(y1 / s)
        n_cells = (ix1 - ix0 + 1) * (iy1 - iy0 + 1)
        hits: list[Any] = []
        if n_cells > len(self._buckets) and n_cells > 64:
            for _, item_bbox, payload, _ in self._all_items:
                if _boxes_overlap_strict(bbox, item_bbox):
                    hits.append(payload)
            return hits
        seen: set[int] = set()
        buckets = self._buckets
        for ix in range(ix0, ix1 + 1):
            for iy in range(iy0, iy1 + 1):
                bucket = buckets.get((ix, iy))
                if bucket is None:
                    continue
                for item_id, item_bbox, payload, _ in bucket:
                    if item_id in seen:
                        continue
                    seen.add(item_id)
                    if _boxes_overlap_strict(bbox, item_bbox):
                        hits.append(payload)
        for item_id, item_bbox, payload, _ in self._overflow:
            if item_id in seen:
                continue
            if _boxes_overlap_strict(bbox, item_bbox):
                hits.append(payload)
        return hits

    def has_collision(
        self,
        bbox: tuple[float, float, float, float],
        exempt_tag: str | None = None,
        cand_obb: ObbRecord | None = None,
    ) -> bool:
        x0, y0, x1, y1 = bbox
        if x1 - x0 <= 1e-6 or y1 - y0 <= 1e-6:
            return False
        cand_rotated = cand_obb is not None and cand_obb[6]
        s = self._cell_size
        ix0 = math.floor(x0 / s)
        iy0 = math.floor(y0 / s)
        ix1 = math.floor(x1 / s)
        iy1 = math.floor(y1 / s)
        n_cells = (ix1 - ix0 + 1) * (iy1 - iy0 + 1)
        if n_cells > len(self._buckets) and n_cells > 64:
            for _, item_bbox, item_tag, item_obb in self._all_items:
                if exempt_tag is not None and item_tag == exempt_tag:
                    continue
                if _pair_collides(bbox, cand_obb, cand_rotated, item_bbox, item_obb):
                    return True
            return False
        buckets = self._buckets
        for ix in range(ix0, ix1 + 1):
            for iy in range(iy0, iy1 + 1):
                bucket = buckets.get((ix, iy))
                if bucket is None:
                    continue
                for _, item_bbox, item_tag, item_obb in bucket:
                    if exempt_tag is not None and item_tag == exempt_tag:
                        continue
                    if _pair_collides(bbox, cand_obb, cand_rotated, item_bbox, item_obb):
                        return True
        for _, item_bbox, item_tag, item_obb in self._overflow:
            if exempt_tag is not None and item_tag == exempt_tag:
                continue
            if _pair_collides(bbox, cand_obb, cand_rotated, item_bbox, item_obb):
                return True
        return False


def _iter_badge_candidates(
    cand_segs: Sequence[Any],
    fracs: Sequence[float],
    w_badge: float,
    h_badge: float,
    safety: float,
) -> Iterator[tuple[float, float]]:
    for seg in cand_segs:
        x0, y0 = seg.start_px
        dx = seg.end_px[0] - x0
        dy = seg.end_px[1] - y0
        for frac in fracs:
            yield (x0 + frac * dx, y0 + frac * dy)
    for seg in cand_segs:
        px = 0.5 * (seg.start_px[0] + seg.end_px[0])
        py = 0.5 * (seg.start_px[1] + seg.end_px[1])
        if seg.orientation == "H":
            for mult in (1.0, 2.0):
                off = mult * (0.5 * h_badge + safety)
                yield (px, py - off)
                yield (px, py + off)
        else:
            for mult in (1.0, 2.0):
                off = mult * (0.5 * w_badge + safety)
                yield (px + off, py)
                yield (px - off, py)


def measure_rotated_text_box(
    lines: Sequence[str],
    font_size: float,
    angle_deg: float,
    theme: ThemeDef,
    pad_px: float | None = None,
) -> tuple[float, float]:
    """Return the axis-aligned bounding-box (width, height) of rotated monospace text."""
    if not lines:
        return (0.0, 0.0)
    pad = float(theme.label_pad_px) if pad_px is None else float(pad_px)
    max_chars = max(len(line) for line in lines)
    w_box = (float(max_chars) * theme.char_advance_ratio * float(font_size)) + 2.0 * pad
    h_box = (float(len(lines)) * theme.line_height_ratio * float(font_size)) + 2.0 * pad
    phi = abs(float(angle_deg)) * math.pi / 180.0
    cos_phi = abs(math.cos(phi))
    sin_phi = abs(math.sin(phi))
    w_rot = w_box * cos_phi + h_box * sin_phi
    h_rot = w_box * sin_phi + h_box * cos_phi
    return (w_rot, h_rot)


def check_port_mating(
    port_a: ResolvedPort,
    port_b: ResolvedPort,
    net_id: str,
    *,
    net_style: str | None = None,
    comp_a_id: str | None = None,
    comp_b_id: str | None = None,
    net_size: str | None = None,
) -> Diagnostic | None:
    """Validate two-axis thread/flare kind and nominal size compatibility between ports.

    HOSE_* net styles implicitly supply crimped swivel ends so SAE45_M and NPT_F
    ports mate validly without explicit hose-end stencils, whereas direct THREAD_GAP
    and THREAD_JOINT connections enforce strict gender and flare compatibility.
    Fluid line styles (HYD_*, HOSE_*, PIPE_*, LINE_*) also permit HYD_PORT <-> NPT_*
    connections so bundled NPT relief valves mate cleanly on hydraulic circuits.

    Why not add a separate hyd_relief_valve to hydraulics.json: the bundled 6-pack
    stencil inventories are provenance-locked by unit tests; permitting HYD_PORT <-> NPT_*
    across fluid lines preserves pack immutability while still rejecting direct THREAD_GAP
    mismatches.
    """
    if port_a.mate_kind is None or port_b.mate_kind is None:
        return None

    ka = port_a.mate_kind
    kb = port_b.mate_kind
    is_hose = isinstance(net_style, str) and net_style.startswith("HOSE_")
    is_pipe = isinstance(net_style, str) and (
        net_style.startswith("PIPE_") or net_style.startswith("LINE_")
    )
    is_hyd = isinstance(net_style, str) and net_style.startswith("HYD_")
    coords = (
        0.5 * (port_a.raw_px[0] + port_b.raw_px[0]) / float(CELL_PX),
        0.5 * (port_a.raw_px[1] + port_b.raw_px[1]) / float(CELL_PX),
    )
    label_a = f"{comp_a_id}.{port_a.name}" if comp_a_id else port_a.name
    label_b = f"{comp_b_id}.{port_b.name}" if comp_b_id else port_b.name

    if ka == "ELEC_PIN" or kb == "ELEC_PIN":
        if ka != kb:
            return Diagnostic(
                code="MATING_MISMATCH",
                severity="error",
                message=(
                    f"Net '{net_id}' connects electrical port '{label_a}' ({ka}) "
                    f"to incompatible port '{label_b}' ({kb})."
                ),
                target_id=net_id,
                coords=coords,
                remedy="Connect ELEC_PIN ports exclusively to other ELEC_PIN ports.",
            )
    elif ka == "SAE45_M" or kb == "SAE45_M":
        other = kb if ka == "SAE45_M" else ka
        if is_hose:
            if other not in _HOSE_SAE45_COMPAT:
                return Diagnostic(
                    code="MATING_MISMATCH",
                    severity="error",
                    message=(
                        f"Net '{net_id}' pairs incompatible ports '{label_a}' ({ka}) "
                        f"and '{label_b}' ({kb}) across hose style '{net_style}'."
                    ),
                    target_id=net_id,
                    coords=coords,
                    remedy=(
                        "Adjust component 'rot' or 'flip_x'/'flip_y' so NPT threads face the fitting "
                        "and SAE45_M flare cone faces a HOSE_* net or SAE45_SWIVEL port."
                    ),
                )
        else:
            if other not in _DIRECT_SAE45_COMPAT:
                return Diagnostic(
                    code="MATING_MISMATCH",
                    severity="error",
                    message=(
                        f"Net '{net_id}' directly mates '{label_a}' ({ka}) with incompatible "
                        f"port '{label_b}' ({kb}) under style '{net_style}'."
                    ),
                    target_id=net_id,
                    coords=coords,
                    remedy=(
                        "Adjust component 'rot' or 'flip_x'/'flip_y' so NPT threads face the fitting "
                        "and SAE45_M flare cone faces a HOSE_* net or SAE45_SWIVEL port."
                    ),
                )
    elif ka == "SAE45_SWIVEL" or kb == "SAE45_SWIVEL":
        other = kb if ka == "SAE45_SWIVEL" else ka
        allowed = {"SAE45_M", "HOSE_END"}
        if is_hose:
            allowed.add("HYD_PORT")
        if other not in allowed:
            return Diagnostic(
                code="MATING_MISMATCH",
                severity="error",
                message=(
                    f"Net '{net_id}' pairs '{label_a}' ({ka}) with incompatible port '{label_b}' ({kb})."
                ),
                target_id=net_id,
                coords=coords,
                remedy=(
                    "Adjust component 'rot' or 'flip_x'/'flip_y' so SAE45_SWIVEL mates with "
                    "SAE45_M or HOSE_END."
                ),
            )
    elif ka == "HOSE_END" or kb == "HOSE_END":
        pass
    elif ka == "HYD_PORT" or kb == "HYD_PORT":
        other = kb if ka == "HYD_PORT" else ka
        allowed_hyd = (
            ("HYD_PORT", "HOSE_END", "NPT_M", "NPT_F", "NPT")
            if (is_hose or is_pipe or is_hyd)
            else ("HYD_PORT", "HOSE_END")
        )
        if other not in allowed_hyd:
            return Diagnostic(
                code="MATING_MISMATCH",
                severity="error",
                message=(
                    f"Net '{net_id}' pairs hydraulic port '{label_a}' ({ka}) "
                    f"with incompatible port '{label_b}' ({kb})."
                ),
                target_id=net_id,
                coords=coords,
                remedy="Use a hydraulic-compatible adapter or HOSE_* line between HYD_PORT endpoints.",
            )
    elif ka in _NPT_KINDS and kb in _NPT_KINDS:
        if not is_hose and not is_pipe:
            if ka == "NPT_M" and kb == "NPT_M":
                return Diagnostic(
                    code="MATING_MISMATCH",
                    severity="error",
                    message=(
                        f"Net '{net_id}' directly mates male NPT ports '{label_a}' (NPT_M) "
                        f"and '{label_b}' (NPT_M)."
                    ),
                    target_id=net_id,
                    coords=coords,
                    remedy=(
                        "Insert a female coupler / 'npt_union' or adjust component 'rot' or "
                        "'flip_x'/'flip_y' orientation."
                    ),
                )
            if ka == "NPT_F" and kb == "NPT_F":
                return Diagnostic(
                    code="MATING_MISMATCH",
                    severity="error",
                    message=(
                        f"Net '{net_id}' directly mates female NPT ports '{label_a}' (NPT_F) "
                        f"and '{label_b}' (NPT_F)."
                    ),
                    target_id=net_id,
                    coords=coords,
                    remedy="Insert an intervening 'hex_nipple_npt' or 'reducing_hex_nipple_npt' between female NPT ports.",
                )
    elif ka != kb:
        return Diagnostic(
            code="MATING_MISMATCH",
            severity="error",
            message=(
                f"Net '{net_id}' connects incompatible port kinds '{label_a}' ({ka}) "
                f"and '{label_b}' ({kb})."
            ),
            target_id=net_id,
            coords=coords,
            remedy="Use a compatible fitting or adapter between mismatched port kinds.",
        )

    sa = normalize_mate_size(port_a.mate_size) if port_a.mate_size else ""
    sb = normalize_mate_size(port_b.mate_size) if port_b.mate_size else ""
    sn = (
        normalize_mate_size(net_size)
        if isinstance(net_size, str) and net_size.strip()
        else ""
    )

    if sa and sb and sa != sb:
        return Diagnostic(
            code="MATING_MISMATCH",
            severity="error",
            message=(
                f"Net '{net_id}' connects mismatched nominal sizes '{label_a}' ({sa}) "
                f"and '{label_b}' ({sb})."
            ),
            target_id=net_id,
            coords=coords,
            remedy=(
                "Insert an explicit 'reducing_bushing_npt' or 'reducing_hex_nipple_npt' "
                "to step between nominal thread/flare sizes."
            ),
        )

    if sn and ((sa and sa != sn) or (sb and sb != sn)):
        return Diagnostic(
            code="MATING_MISMATCH",
            severity="error",
            message=(
                f"Net '{net_id}' size '{sn}' mismatches port sizes '{label_a}' "
                f"({sa or 'unspecified'}) / '{label_b}' ({sb or 'unspecified'})."
            ),
            target_id=net_id,
            coords=coords,
            remedy=(
                "Align net 'size' with port nominal sizes or insert an explicit "
                "'reducing_bushing_npt' or 'reducing_hex_nipple_npt'."
            ),
        )

    return None


def _build_component_callout_lines(comp: dict[str, Any]) -> tuple[str, ...]:
    """Build deduplicated exterior callout lines for a component, honoring hide_label and empty labels."""
    if comp.get("hide_label") is True:
        return ()
    raw_label = comp.get("label")
    raw_sub = comp.get("sublabel")
    has_sub = isinstance(raw_sub, str) and bool(raw_sub.strip())
    if isinstance(raw_label, str) and not raw_label.strip() and not has_sub:
        return ()

    lines: list[str] = []
    has_explicit_label = isinstance(raw_label, str) and bool(raw_label.strip())
    if has_explicit_label:
        lines.append(raw_label.strip())
    if has_sub:
        lines.append(raw_sub.strip())

    raw_body = comp.get("body_text")
    body_str = raw_body.strip() if isinstance(raw_body, str) else ""
    already_shown = " ".join([*lines, body_str]).strip()

    extras: list[str] = []
    raw_size = comp.get("size")
    # Why not suppress part_no when label is set: only auto-appended size is omitted so labeled parts (e.g. fuses) keep their 2-line part_no callout.
    if not has_explicit_label and isinstance(raw_size, str) and raw_size.strip():
        s_val = raw_size.strip()
        if s_val not in already_shown:
            extras.append(s_val)
    raw_pn = comp.get("part_no")
    if isinstance(raw_pn, str) and raw_pn.strip():
        p_val = raw_pn.strip()
        if p_val not in already_shown:
            extras.append(p_val)
    if extras:
        lines.append(" ".join(extras))
    return tuple(lines)


def place_labels_and_lint(
    spec: dict[str, Any],
    resolved_layout: ResolvedLayout,
    geometries: dict[str, ResolvedComponentGeometry],
    routing: RoutingResult,
    theme: ThemeDef | None = None,
    *,
    route_diagnostics: Sequence[Diagnostic] = (),
    max_crossings: int = 3,
) -> LintReport:
    """Place component callouts and net pills/badges while enforcing spatial and mating lints.

    Uses a 2D spatial hash grid for component/obstacle/segment occlusion checks and an
    axis-sorted sweep-line for bordered zone overlap detection; exempts intrinsic
    body_glyph labels from colliding with their own host component footprint.
    """
    active_theme = theme if theme is not None else load_theme()
    diagnostics: list[Diagnostic] = list(route_diagnostics)
    cell = float(CELL_PX)

    grid_cell_px = 4.0 * cell
    comp_grid = _SpatialHashGrid(grid_cell_px)
    comp_collisions: list[tuple[int, int, str, str, ResolvedComponentGeometry]] = []
    for idx, (cid, geom) in enumerate(geometries.items()):
        for other_idx, other_cid, other_geom in comp_grid.query_overlaps(geom.bbox_px):
            comp_collisions.append((other_idx, idx, other_cid, cid, other_geom))
        comp_grid.add(geom.bbox_px, (idx, cid, geom))
    comp_collisions.sort(key=lambda item: (item[0], item[1]))
    for _, _, c1, c2, g1 in comp_collisions:
        diagnostics.append(
            Diagnostic(
                code="CELL_COLLISION",
                severity="error",
                message=f"Components '{c1}' and '{c2}' overlap spatially.",
                target_id=c1,
                coords=(g1.center_px[0] / cell, g1.center_px[1] / cell),
                remedy="Increase component spacing 'gap' or adjust component 'pos'.",
            )
        )

    bordered_zone_list = [
        z
        for z in resolved_layout.zones.values()
        if z.zone_id != "__ROOT__" and z.border != "none"
    ]
    zone_bboxes = [
        (
            idx,
            z.zone_id,
            z.global_bounds,
            (
                z.global_bounds[0] * cell,
                z.global_bounds[1] * cell,
                (z.global_bounds[0] + z.global_bounds[2]) * cell,
                (z.global_bounds[1] + z.global_bounds[3]) * cell,
            ),
        )
        for idx, z in enumerate(bordered_zone_list)
    ]
    if len(zone_bboxes) >= 2:
        min_x = min(item[3][0] for item in zone_bboxes)
        max_x = max(item[3][2] for item in zone_bboxes)
        min_y = min(item[3][1] for item in zone_bboxes)
        max_y = max(item[3][3] for item in zone_bboxes)
        sweep_axis = 0 if (max_x - min_x) >= (max_y - min_y) else 1
        sweep_axis_max = sweep_axis + 2
        zone_sweep = sorted(zone_bboxes, key=lambda item: (item[3][sweep_axis], item[0]))
        zone_collisions: list[
            tuple[int, int, str, str, tuple[float, float, float, float]]
        ] = []
        for i in range(len(zone_sweep)):
            idx1, z1_id, z1_gb, z1_px = zone_sweep[i]
            z1_hi = z1_px[sweep_axis_max]
            for j in range(i + 1, len(zone_sweep)):
                idx2, z2_id, z2_gb, z2_px = zone_sweep[j]
                if z2_px[sweep_axis] >= z1_hi - 1e-6:
                    break
                if _boxes_overlap_strict(z1_px, z2_px):
                    if idx1 < idx2:
                        zone_collisions.append((idx1, idx2, z1_id, z2_id, z1_gb))
                    else:
                        zone_collisions.append((idx2, idx1, z2_id, z1_id, z2_gb))
        zone_collisions.sort(key=lambda item: (item[0], item[1]))
        for _, _, z1_id, z2_id, z1_gb in zone_collisions:
            diagnostics.append(
                Diagnostic(
                    code="CELL_COLLISION",
                    severity="error",
                    message=f"Zones '{z1_id}' and '{z2_id}' overlap spatially.",
                    target_id=z1_id,
                    coords=(z1_gb[0], z1_gb[1]),
                    remedy="Increase zone 'dock.gap' or adjust zone 'origin'.",
                )
            )

    for cid, geom in geometries.items():
        for cbox in routing.chrome_boxes.values():
            if _boxes_overlap_strict(geom.bbox_px, cbox.bbox_px):
                diagnostics.append(
                    Diagnostic(
                        code="CELL_COLLISION",
                        severity="error",
                        message=f"Component '{cid}' overlaps reserved chrome box '{cbox.box_id}'.",
                        target_id=cid,
                        coords=(geom.center_px[0] / cell, geom.center_px[1] / cell),
                        remedy=f"Reposition '{cid}' or move '{cbox.box_id}' to an open area.",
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

    connected_ports: set[tuple[str, str]] = set()
    net_ids_present: set[str] = set()

    for net_idx, net in enumerate(resolved_layout.nets):
        net_id = str(net.get("id") or f"net_{net_idx}")
        net_ids_present.add(net_id)
        raw_style = net.get("style")
        net_style = raw_style if isinstance(raw_style, str) and raw_style.strip() else None
        net_size = net.get("size") if isinstance(net.get("size"), str) else None

        resolved_pins, groups, _ = partition_net_pins(
            net_id,
            net,
            resolved_layout,
            geometries,
            bound_rails_by_net=bound_rails_by_net,
        )
        for ep in resolved_pins:
            connected_ports.add((ep.comp_id, ep.port_name))

        for group in groups:
            for i in range(len(group) - 1):
                pa = group[i]
                pb = group[i + 1]
                diag = check_port_mating(
                    pa.port,
                    pb.port,
                    net_id,
                    net_style=net_style,
                    comp_a_id=pa.comp_id,
                    comp_b_id=pb.comp_id,
                    net_size=net_size,
                )
                if diag is not None:
                    diagnostics.append(diag)

        if net_style != "THREAD_GAP" and len(resolved_pins) == 2:
            pa = resolved_pins[0]
            pb = resolved_pins[1]
            za = resolved_layout.component_zones.get(pa.comp_id)
            zb = resolved_layout.component_zones.get(pb.comp_id)
            if za != zb:
                dx = abs(pa.port.raw_px[0] - pb.port.raw_px[0])
                dy = abs(pa.port.raw_px[1] - pb.port.raw_px[1])
                if pa.port.dir in ("E", "W") and pb.port.dir in ("E", "W"):
                    delta = dy
                elif pa.port.dir in ("N", "S") and pb.port.dir in ("N", "S"):
                    delta = dx
                else:
                    delta = min(dx, dy)
                if 1e-6 < delta <= 2.0 * cell + 1e-6:
                    diagnostics.append(
                        Diagnostic(
                            code="NEAR_MISS_ALIGNMENT",
                            severity="warning",
                            message=(
                                f"Cross-zone net '{net_id}' misses collinear port alignment "
                                f"by {delta:.1f} px."
                            ),
                            target_id=net_id,
                            coords=(
                                0.5 * (pa.port.raw_px[0] + pb.port.raw_px[0]) / cell,
                                0.5 * (pa.port.raw_px[1] + pb.port.raw_px[1]) / cell,
                            ),
                            remedy="Use zone 'dock.align_y' or 'dock.align_x' to align facing ports.",
                        )
                    )

    for cid, geom in geometries.items():
        if geom.stencil.is_portal:
            continue
        comp = resolved_layout.components.get(cid, {})
        raw_bind = comp.get("bind_net")
        rail_bound = (
            geom.stencil.is_rail_flag
            and isinstance(raw_bind, str)
            and raw_bind in net_ids_present
        )
        raw_nc = comp.get("nc_ports")
        nc_ports = set(raw_nc) if isinstance(raw_nc, (list, tuple, set)) else set()
        for pname, port in geom.ports.items():
            if port.optional or rail_bound:
                continue
            if (cid, pname) in connected_ports or pname in nc_ports:
                continue
            diagnostics.append(
                Diagnostic(
                    code="DANGLING_PORT",
                    severity="warning",
                    message=f"Required port '{cid}.{pname}' is not connected to any net.",
                    target_id=f"{cid}.{pname}",
                    coords=(port.raw_px[0] / cell, port.raw_px[1] / cell),
                    remedy=f"Connect '{cid}.{pname}' to a net or list '{pname}' in 'nc_ports'.",
                )
            )

    for rnet in routing.nets.values():
        if rnet.crossings > max_crossings:
            diagnostics.append(
                Diagnostic(
                    code="EXCESS_CROSSINGS",
                    severity="warning",
                    message=(
                        f"Net '{rnet.net_id}' has {rnet.crossings} crossings "
                        f"(limit {max_crossings})."
                    ),
                    target_id=rnet.net_id,
                    remedy="Reorder components, add waypoints, or route through a portal to reduce crossings.",
                )
            )

    collision_grid = _SpatialHashGrid(grid_cell_px)
    placed_labels: list[PlacedLabel] = []
    for cid, geom in geometries.items():
        for g_idx, glyph in enumerate(geom.upright_glyphs):
            g_lines = (glyph.text,)
            w_g, h_g = measure_rotated_text_box(
                g_lines, glyph.font_size_px, 0.0, active_theme, pad_px=0.0
            )
            gx, gy = glyph.world_px
            glyph_aabb = _center_aabb(gx, gy, w_g, h_g)
            placed_labels.append(
                PlacedLabel(
                    label_id=f"glyph:{cid}:{g_idx}",
                    kind="body_glyph",
                    target_id=cid,
                    lines=g_lines,
                    center_px=(gx, gy),
                    unrotated_size_px=(w_g, h_g),
                    aabb_px=glyph_aabb,
                    angle_deg=0.0,
                    font_size_px=glyph.font_size_px,
                    host_comp_id=cid,
                )
            )
            collision_grid.add(glyph_aabb, None, obb=_make_obb(gx, gy, w_g, h_g, 0.0))

    for box in routing.obstacle_boxes.values():
        collision_grid.add(box.bbox_px, None)
    for rnet in routing.nets.values():
        ls = active_theme.line_styles.get(rnet.style)
        if not rnet.visible or (ls is not None and not ls.visible):
            continue
        half_sw = 0.5 * (ls.stroke_width_px if ls is not None else 2.0)
        for seg in rnet.segments:
            if seg.is_stub:
                continue
            sx0, sy0, sx1, sy1 = seg.bbox_px
            collision_grid.add(
                (sx0 - half_sw, sy0 - half_sw, sx1 + half_sw, sy1 + half_sw),
                rnet.net_id,
            )

    def _collides(
        cand_aabb: tuple[float, float, float, float],
        *,
        exempt_net_id: str | None = None,
        cand_obb: ObbRecord | None = None,
    ) -> bool:
        return collision_grid.has_collision(
            cand_aabb, exempt_tag=exempt_net_id, cand_obb=cand_obb
        )

    safety = float(active_theme.occlusion_safety_px)
    comp_fs = float(active_theme.font_size_px)

    for cid, geom in geometries.items():
        comp = resolved_layout.components.get(cid, {})
        lines = _build_component_callout_lines(comp)
        if not lines:
            continue
        raw_angle = comp.get("label_angle", 0.0)
        angle_deg = float(raw_angle) if _is_finite_num(raw_angle) else 0.0
        w_unrot, h_unrot = measure_rotated_text_box(lines, comp_fs, 0.0, active_theme)
        w_rot, h_rot = measure_rotated_text_box(lines, comp_fs, angle_deg, active_theme)
        xmin, ymin, xmax, ymax = geom.bbox_px
        cx, cy = geom.center_px
        face_ports = {"N": 0, "S": 0, "E": 0, "W": 0}
        for pname, port in geom.ports.items():
            if (cid, pname) in connected_ports and port.dir in face_ports:
                face_ports[port.dir] += 1

        candidates: list[tuple[float, float]] = []
        if abs(angle_deg) < 10.0:
            ordered_faces = sorted(
                ("N", "S", "E", "W"), key=lambda f: (face_ports[f], _FACE_RANK[f])
            )
            track_f = float(TRACK_PX)
            # Why not >= 15 px lateral shifts on angle==0: larger X nudges let 40 px-pitched horizontal labels escape occlusion checks.
            for step in (0.0, track_f + 4.0, 2.0 * track_f + 4.0):
                for lat_group in ((0.0,), (-track_f, track_f)):
                    for face in ordered_faces:
                        for lat in lat_group:
                            if face == "N":
                                candidates.append((cx + lat, ymin - safety - step - 0.5 * h_rot))
                            elif face == "S":
                                candidates.append((cx + lat, ymax + safety + step + 0.5 * h_rot))
                            elif face == "E":
                                candidates.append((xmax + safety + step + 0.5 * w_rot, cy + lat))
                            else:
                                candidates.append((xmin - safety - step - 0.5 * w_rot, cy + lat))
        else:
            theta = angle_deg * math.pi / 180.0
            cos_t = math.cos(theta)
            sin_t = math.sin(theta)
            abs_sin = abs(sin_t)
            s = -1.0 if angle_deg < 0.0 else 1.0
            hw = 0.5 * w_unrot
            hh = 0.5 * h_unrot
            max_tip_dist_px = 36.0
            raw_scored: list[tuple[int, int, int, int, float, float, float]] = []

            def _anchor_center(face: str, tx: float, ty: float) -> tuple[float, float]:
                if face == "N":
                    return (tx - s * hw * cos_t + hh * sin_t, ty - (hw * abs_sin + hh * cos_t))
                if face == "S":
                    return (tx + s * hw * cos_t - hh * sin_t, ty + (hw * abs_sin + hh * cos_t))
                if face == "E":
                    return (tx + (hw * cos_t + hh * abs_sin), ty + hw * sin_t - s * hh * cos_t)
                return (tx - (hw * cos_t + hh * abs_sin), ty - hw * sin_t + s * hh * cos_t)

            def _push_rot(
                tier_rank: int,
                port_penalty: int,
                lat_rank: int,
                face: str,
                tx: float,
                ty: float,
            ) -> None:
                # Why not measure proximity from center_px: long angled labels have midpoints 0.5*W from their 4 px-anchored near tip.
                tip_dist = _point_to_bbox_dist(tx, ty, geom.bbox_px)
                if tip_dist <= max_tip_dist_px + 1e-6:
                    cand_cx, cand_cy = _anchor_center(face, tx, ty)
                    raw_scored.append(
                        (
                            tier_rank,
                            port_penalty,
                            lat_rank,
                            _FACE_RANK[face],
                            tip_dist,
                            cand_cx,
                            cand_cy,
                        )
                    )

            for tier_rank, extra_step in ((0, 0.0), (1, 10.0)):
                for lat_rank, lat in ((0, 0.0), (1, -10.0), (1, 10.0)):
                    _push_rot(
                        tier_rank,
                        face_ports["N"],
                        lat_rank,
                        "N",
                        cx + lat,
                        ymin - safety - extra_step,
                    )
                    _push_rot(
                        tier_rank,
                        face_ports["S"],
                        lat_rank,
                        "S",
                        cx + lat,
                        ymax + safety + extra_step,
                    )
                    _push_rot(
                        tier_rank,
                        face_ports["E"],
                        lat_rank,
                        "E",
                        xmax + safety + extra_step,
                        cy + lat,
                    )
                    _push_rot(
                        tier_rank,
                        face_ports["W"],
                        lat_rank,
                        "W",
                        xmin - safety - extra_step,
                        cy + lat,
                    )

            for tx, ty, face_a, face_b in (
                (xmax + safety, ymin - safety, "N", "E"),
                (xmin - safety, ymin - safety, "N", "W"),
                (xmax + safety, ymax + safety, "S", "E"),
                (xmin - safety, ymax + safety, "S", "W"),
            ):
                corner_pen = face_ports[face_a] + face_ports[face_b]
                _push_rot(2, corner_pen, 2, face_a, tx, ty)
                _push_rot(2, corner_pen, 2, face_b, tx, ty)

            raw_scored.sort(key=lambda item: (item[0], item[1], item[2], item[3], item[4]))
            seen_pts: set[tuple[int, int]] = set()
            for _, _, _, _, _, cand_cx, cand_cy in raw_scored:
                pt_key = (int(round(cand_cx * 100.0)), int(round(cand_cy * 100.0)))
                if pt_key in seen_pts:
                    continue
                seen_pts.add(pt_key)
                candidates.append((cand_cx, cand_cy))
            if not candidates:
                candidates.append(_anchor_center("N", cx, ymin - safety))

        chosen_center: tuple[float, float] | None = None
        chosen_aabb: tuple[float, float, float, float] | None = None
        chosen_obb: ObbRecord | None = None
        for cand_cx, cand_cy in candidates:
            aabb = _center_aabb(cand_cx, cand_cy, w_rot, h_rot)
            cand_obb = _make_obb(cand_cx, cand_cy, w_unrot, h_unrot, angle_deg)
            if not _collides(aabb, cand_obb=cand_obb):
                chosen_center = (cand_cx, cand_cy)
                chosen_aabb = aabb
                chosen_obb = cand_obb
                break

        if chosen_center is None or chosen_aabb is None or chosen_obb is None:
            fallback_cx, fallback_cy = candidates[0]
            chosen_center = (fallback_cx, fallback_cy)
            chosen_aabb = _center_aabb(fallback_cx, fallback_cy, w_rot, h_rot)
            chosen_obb = _make_obb(fallback_cx, fallback_cy, w_unrot, h_unrot, angle_deg)
            diagnostics.append(
                Diagnostic(
                    code="LABEL_OCCLUSION",
                    severity="error",
                    message=f"Component '{cid}' callout label could not be placed without occlusion.",
                    target_id=cid,
                    coords=(cx / cell, cy / cell),
                    remedy="Set 'label_angle' (e.g. -35) or increase component spacing 'gap'.",
                )
            )

        placed_labels.append(
            PlacedLabel(
                label_id=f"comp:{cid}",
                kind="component",
                target_id=cid,
                lines=lines,
                center_px=chosen_center,
                unrotated_size_px=(w_unrot, h_unrot),
                aabb_px=chosen_aabb,
                angle_deg=angle_deg,
                font_size_px=comp_fs,
            )
        )
        collision_grid.add(chosen_aabb, None, obb=chosen_obb)

    legend_entries: list[LegendEntry] = []
    pill_fs = float(active_theme.sublabel_font_size_px)
    base_fracs = (0.50, 0.35, 0.65, 0.25, 0.75)
    pill_net_ordinal = 0

    for net_id in routing.net_order:
        rnet = routing.nets[net_id]
        style = rnet.style
        if style in ("THREAD_GAP", "THREAD_JOINT"):
            continue
        ls = active_theme.line_styles.get(style)
        if not rnet.visible or (ls is not None and (not ls.visible or not ls.show_pills)):
            continue

        if isinstance(rnet.label, str) and rnet.label.strip():
            pill_text = rnet.label.strip()
        else:
            parts = [
                p.strip()
                for p in (rnet.size, rnet.cut_length)
                if isinstance(p, str) and p.strip()
            ]
            pill_text = " ".join(parts)
        if not pill_text:
            continue

        w_pill, h_pill = measure_rotated_text_box((pill_text,), pill_fs, 0.0, active_theme)
        non_stub_segs = sorted(
            [s for s in rnet.segments if not s.is_stub],
            key=lambda s: s.length_px,
            reverse=True,
        )
        is_hose_net = style.startswith("HOSE_")
        single_end_margin = 14.0 if is_hose_net else float(TRACK_PX)
        if is_hose_net:
            fracs = (0.50, 0.40, 0.60, 0.35, 0.65)
        else:
            rot_offset = pill_net_ordinal % 3
            fracs = base_fracs[rot_offset:] + base_fracs[:rot_offset]
        pill_net_ordinal += 1

        placed_pill = False
        for seg in non_stub_segs:
            along_dim = w_pill if seg.orientation == "H" else h_pill
            min_len = along_dim + 2.0 * single_end_margin
            if seg.length_px + 1e-6 < min_len:
                continue
            min_along = 0.5 * along_dim + single_end_margin
            max_along = seg.length_px - min_along
            for frac in fracs:
                along_pos = frac * seg.length_px
                if along_pos < min_along - 1e-6 or along_pos > max_along + 1e-6:
                    continue
                px = seg.start_px[0] + frac * (seg.end_px[0] - seg.start_px[0])
                py = seg.start_px[1] + frac * (seg.end_px[1] - seg.start_px[1])
                cand_aabb = _center_aabb(px, py, w_pill, h_pill)
                if not _collides(cand_aabb, exempt_net_id=net_id):
                    placed_labels.append(
                        PlacedLabel(
                            label_id=f"pill:{net_id}",
                            kind="net_pill",
                            target_id=net_id,
                            lines=(pill_text,),
                            center_px=(px, py),
                            unrotated_size_px=(w_pill, h_pill),
                            aabb_px=cand_aabb,
                            angle_deg=0.0,
                            font_size_px=pill_fs,
                        )
                    )
                    collision_grid.add(
                        cand_aabb,
                        None,
                        obb=_make_obb(px, py, w_pill, h_pill, 0.0),
                    )
                    placed_pill = True
                    break
            if placed_pill:
                break

        if not placed_pill:
            badge_idx = len(legend_entries) + 1
            badge_text = f"[{badge_idx}]"
            legend_entries.append(
                LegendEntry(
                    badge_index=badge_idx,
                    net_id=net_id,
                    text=pill_text,
                    style=style,
                    badge_text=badge_text,
                )
            )
            w_badge, h_badge = measure_rotated_text_box((badge_text,), pill_fs, 0.0, active_theme)
            cand_segs = (
                non_stub_segs
                if non_stub_segs
                else sorted(rnet.segments, key=lambda s: s.length_px, reverse=True)
            )
            chosen_b_center: tuple[float, float] | None = None
            chosen_b_aabb: tuple[float, float, float, float] | None = None
            first_b_cand: tuple[float, float] | None = None
            for bx, by in _iter_badge_candidates(cand_segs, fracs, w_badge, h_badge, safety):
                if first_b_cand is None:
                    first_b_cand = (bx, by)
                baabb = _center_aabb(bx, by, w_badge, h_badge)
                if not _collides(baabb, exempt_net_id=net_id):
                    chosen_b_center = (bx, by)
                    chosen_b_aabb = baabb
                    break

            if chosen_b_center is None or chosen_b_aabb is None:
                fb_x, fb_y = first_b_cand if first_b_cand is not None else (0.0, 0.0)
                chosen_b_center = (fb_x, fb_y)
                chosen_b_aabb = _center_aabb(fb_x, fb_y, w_badge, h_badge)
                diagnostics.append(
                    Diagnostic(
                        code="LABEL_OCCLUSION",
                        severity="error",
                        message=f"Net '{net_id}' schedule badge '{badge_text}' could not be placed without occlusion.",
                        target_id=net_id,
                        coords=(fb_x / cell, fb_y / cell),
                        remedy="Increase wire span or component spacing to open space for net badges.",
                    )
                )

            placed_labels.append(
                PlacedLabel(
                    label_id=f"badge:{net_id}",
                    kind="net_badge",
                    target_id=net_id,
                    lines=(badge_text,),
                    center_px=chosen_b_center,
                    unrotated_size_px=(w_badge, h_badge),
                    aabb_px=chosen_b_aabb,
                    angle_deg=0.0,
                    font_size_px=pill_fs,
                    badge_index=badge_idx,
                )
            )
            collision_grid.add(
                chosen_b_aabb,
                None,
                obb=_make_obb(chosen_b_center[0], chosen_b_center[1], w_badge, h_badge, 0.0),
            )

    schedule_box_px: tuple[float, float, float, float] | None = None
    if legend_entries:
        sched_lines = ["WIRE / LINE SCHEDULE"] + [
            f"{entry.badge_text} {entry.net_id}: {entry.text}" for entry in legend_entries
        ]
        raw_sw, raw_sh = measure_rotated_text_box(sched_lines, pill_fs, 0.0, active_theme)
        track = float(TRACK_PX)
        w_sched = max(160.0, float(math.ceil((raw_sw - 1e-9) / track) * TRACK_PX))
        h_sched = max(40.0, float(math.ceil((raw_sh - 1e-9) / track) * TRACK_PX))
        cxmin, cymin, cxmax, cymax = routing.canvas_bbox_px
        quad_cands = (
            (cxmin, cymax + cell, cxmin + w_sched, cymax + cell + h_sched),
            (cxmax - w_sched, cymin - cell - h_sched, cxmax, cymin - cell),
            (cxmax + cell, cymin, cxmax + cell + w_sched, cymin + h_sched),
            (cxmax - w_sched, cymax + cell, cxmax, cymax + cell + h_sched),
        )
        schedule_box_px = quad_cands[0]
        for qc in quad_cands:
            if not _collides(qc):
                schedule_box_px = qc
                break

    return LintReport(
        diagnostics=diagnostics,
        placed_labels=placed_labels,
        legend_entries=legend_entries,
        schedule_box_px=schedule_box_px,
    )
