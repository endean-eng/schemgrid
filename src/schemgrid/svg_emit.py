"""Deterministic dual-mode vector SVG emitter with opt-in clamped fillets and chrome."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
import math
from typing import Any
from xml.sax.saxutils import escape

from schemgrid.cache import VALID_COLOR_MODES, compute_compile_digest, fmt_num
from schemgrid.errors import SchemgridError
from schemgrid.layout import ResolvedLayout
from schemgrid.linter import LintReport, PlacedLabel
from schemgrid.router import CrossingBridge, RoutingResult
from schemgrid.schema import CELL_PX
from schemgrid.stencils import (
    LineStyleDef,
    ResolvedComponentGeometry,
    StencilDef,
    StencilRegistry,
    ThemeDef,
    load_theme,
)

_SEMANTIC_STROKE_CLASS: dict[str, str] = {
    "ink": "sg-stroke-ink",
    "ink_muted": "sg-stroke-ink-muted",
    "accent": "sg-stroke-accent",
    "paper": "sg-stroke-paper",
    "zone_border": "sg-stroke-zone-border",
}

_SEMANTIC_FILL_CLASS: dict[str, str] = {
    "ink": "sg-fill-ink",
    "ink_muted": "sg-fill-ink-muted",
    "accent": "sg-fill-accent",
    "paper": "sg-fill-paper",
    "surface": "sg-fill-surface",
    "label_bg": "sg-fill-label-bg",
    "background": "sg-fill-bg",
}


def _esc_text(val: str) -> str:
    return escape(val)


def _esc_attr(val: str) -> str:
    return escape(val, {'"': "&quot;"})


def _is_finite_num(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(val)


def _pal_color(palette: dict[str, str], token: str, fallback_token: str = "ink") -> str:
    if token in palette:
        return palette[token]
    if token == "surface":
        return palette.get("paper", "#FFFFFF")
    return palette.get(fallback_token, "#000000")


def _resolve_paint(
    token: Any,
    palette: dict[str, str],
    *,
    default_token: str,
    semantic_map: dict[str, str],
) -> tuple[str, str | None]:
    if token is None:
        raw = default_token
    else:
        raw = str(token).strip()
        if not raw:
            raw = default_token
    if raw.lower() == "none":
        return ("none", None)
    if raw in semantic_map:
        return (_pal_color(palette, raw), semantic_map[raw])
    return (raw, None)


def _bridge_param_on_segment(
    p0: tuple[float, float],
    p1: tuple[float, float],
    bridge: CrossingBridge,
) -> float | None:
    dx = p1[0] - p0[0]
    dy = p1[1] - p0[1]
    seg_len = math.hypot(dx, dy)
    if seg_len <= 1e-6:
        return None
    ux = dx / seg_len
    uy = dy / seg_len
    vx = bridge.center_px[0] - p0[0]
    vy = bridge.center_px[1] - p0[1]
    perp = abs(ux * vy - uy * vx)
    t = ux * vx + uy * vy
    if perp <= 1e-4 and -1e-6 <= t <= seg_len + 1e-6:
        return t
    return None


_BRIDGE_BUCKET_SCALE = 1000.0


def _index_crossing_bridges(
    bridges: list[CrossingBridge],
) -> tuple[
    dict[int, tuple[list[float], list[CrossingBridge]]],
    dict[int, tuple[list[float], list[CrossingBridge]]],
]:
    raw_by_y: dict[int, list[tuple[float, CrossingBridge]]] = {}
    raw_by_x: dict[int, list[tuple[float, CrossingBridge]]] = {}
    for bridge in bridges:
        bx = float(bridge.center_px[0])
        by = float(bridge.center_px[1])
        qy = round(by * _BRIDGE_BUCKET_SCALE)
        qx = round(bx * _BRIDGE_BUCKET_SCALE)
        raw_by_y.setdefault(qy, []).append((bx, bridge))
        raw_by_x.setdefault(qx, []).append((by, bridge))

    by_y: dict[int, tuple[list[float], list[CrossingBridge]]] = {}
    for qy, items in raw_by_y.items():
        items.sort(key=lambda item: item[0])
        by_y[qy] = ([item[0] for item in items], [item[1] for item in items])

    by_x: dict[int, tuple[list[float], list[CrossingBridge]]] = {}
    for qx, items in raw_by_x.items():
        items.sort(key=lambda item: item[0])
        by_x[qx] = ([item[0] for item in items], [item[1] for item in items])

    return (by_y, by_x)


def _match_segment_bridges(
    p0: tuple[float, float],
    p1: tuple[float, float],
    bridges: list[CrossingBridge],
    by_y: dict[int, tuple[list[float], list[CrossingBridge]]],
    by_x: dict[int, tuple[list[float], list[CrossingBridge]]],
) -> list[tuple[float, CrossingBridge]]:
    dx = p1[0] - p0[0]
    dy = p1[1] - p0[1]
    matched: list[tuple[float, CrossingBridge]] = []
    if abs(dy) <= 1e-6:
        x_lo = min(p0[0], p1[0]) - 1e-4
        x_hi = max(p0[0], p1[0]) + 1e-4
        qy = round(0.5 * (p0[1] + p1[1]) * _BRIDGE_BUCKET_SCALE)
        for bucket_key in (qy - 1, qy, qy + 1):
            bucket = by_y.get(bucket_key)
            if bucket is None:
                continue
            coords, b_list = bucket
            lo = bisect_left(coords, x_lo)
            hi = bisect_right(coords, x_hi)
            for idx in range(lo, hi):
                bridge = b_list[idx]
                t = _bridge_param_on_segment(p0, p1, bridge)
                if t is not None:
                    matched.append((t, bridge))
    elif abs(dx) <= 1e-6:
        y_lo = min(p0[1], p1[1]) - 1e-4
        y_hi = max(p0[1], p1[1]) + 1e-4
        qx = round(0.5 * (p0[0] + p1[0]) * _BRIDGE_BUCKET_SCALE)
        for bucket_key in (qx - 1, qx, qx + 1):
            bucket = by_x.get(bucket_key)
            if bucket is None:
                continue
            coords, b_list = bucket
            lo = bisect_left(coords, y_lo)
            hi = bisect_right(coords, y_hi)
            for idx in range(lo, hi):
                bridge = b_list[idx]
                t = _bridge_param_on_segment(p0, p1, bridge)
                if t is not None:
                    matched.append((t, bridge))
    else:
        for bridge in bridges:
            t = _bridge_param_on_segment(p0, p1, bridge)
            if t is not None:
                matched.append((t, bridge))
    if len(matched) > 1:
        matched.sort(key=lambda item: item[0])
    return matched


def build_routed_path_d(
    points: list[tuple[float, float]],
    bridges: list[CrossingBridge],
    corner_radius_px: float = 0.0,
) -> str:
    """Build an SVG path 'd' string with jump bridges and opt-in dynamically clamped fillets."""
    if not points:
        return ""

    dedup: list[tuple[float, float]] = [(float(points[0][0]), float(points[0][1]))]
    for raw_pt in points[1:]:
        px = float(raw_pt[0])
        py = float(raw_pt[1])
        if math.hypot(px - dedup[-1][0], py - dedup[-1][1]) > 1e-6:
            dedup.append((px, py))

    if len(dedup) < 2:
        return ""

    merged: list[tuple[float, float]] = [dedup[0]]
    for pt in dedup[1:]:
        while len(merged) >= 2:
            p0 = merged[-2]
            p1 = merged[-1]
            u1x = p1[0] - p0[0]
            u1y = p1[1] - p0[1]
            u2x = pt[0] - p1[0]
            u2y = pt[1] - p1[1]
            cross = u1x * u2y - u1y * u2x
            dot = u1x * u2x + u1y * u2y
            if abs(cross) <= 1e-6 and dot > 0.0:
                merged.pop()
            else:
                break
        merged.append(pt)

    if len(merged) < 2:
        return ""

    m = len(merged) - 1
    r_target = float(corner_radius_px) if _is_finite_num(corner_radius_px) else 0.0
    if r_target < 0.0:
        r_target = 0.0

    seg_matches: list[list[tuple[float, CrossingBridge]]] = [[] for _ in range(m)]
    if bridges:
        by_y, by_x = _index_crossing_bridges(bridges)
        for k in range(m):
            seg_matches[k] = _match_segment_bridges(
                merged[k],
                merged[k + 1],
                bridges,
                by_y,
                by_x,
            )

    r_effs: list[float] = [0.0] * (m + 1)
    entries: list[tuple[float, float] | None] = [None] * (m + 1)
    exits: list[tuple[float, float] | None] = [None] * (m + 1)
    sweeps: list[int] = [0] * (m + 1)

    if r_target > 0.0 and m >= 2:
        for k in range(1, m):
            p_prev = merged[k - 1]
            p_cur = merged[k]
            p_next = merged[k + 1]
            u_in_x = p_cur[0] - p_prev[0]
            u_in_y = p_cur[1] - p_prev[1]
            u_out_x = p_next[0] - p_cur[0]
            u_out_y = p_next[1] - p_cur[1]
            l_prev = math.hypot(u_in_x, u_in_y)
            l_next = math.hypot(u_out_x, u_out_y)
            if l_prev <= 1e-6 or l_next <= 1e-6:
                continue
            cross_k = u_in_x * u_out_y - u_in_y * u_out_x
            dot_k = u_in_x * u_out_x + u_in_y * u_out_y
            if abs(cross_k) > 1e-6 and abs(dot_k) <= 1e-4 * l_prev * l_next:
                r_eff = min(r_target, 0.45 * l_prev, 0.45 * l_next)
                if bridges:
                    for _, bridge in seg_matches[k - 1]:
                        d_b = math.hypot(
                            bridge.center_px[0] - p_cur[0],
                            bridge.center_px[1] - p_cur[1],
                        )
                        r_eff = min(r_eff, max(0.0, d_b - float(bridge.radius_px)))
                    for _, bridge in seg_matches[k]:
                        d_b = math.hypot(
                            bridge.center_px[0] - p_cur[0],
                            bridge.center_px[1] - p_cur[1],
                        )
                        r_eff = min(r_eff, max(0.0, d_b - float(bridge.radius_px)))
                if r_eff >= 1.5:
                    r_effs[k] = r_eff
                    entries[k] = (
                        p_cur[0] - r_eff * (u_in_x / l_prev),
                        p_cur[1] - r_eff * (u_in_y / l_prev),
                    )
                    exits[k] = (
                        p_cur[0] + r_eff * (u_out_x / l_next),
                        p_cur[1] + r_eff * (u_out_y / l_next),
                    )
                    sweeps[k] = 1 if cross_k > 0.0 else 0

    cmds: list[str] = [f"M {fmt_num(merged[0][0])} {fmt_num(merged[0][1])}"]
    cursor = merged[0]

    for k in range(m):
        if k == 0:
            s0 = merged[0]
            r_start = 0.0
        elif r_effs[k] > 0.0 and exits[k] is not None:
            s0 = exits[k]
            r_start = r_effs[k]
        else:
            s0 = merged[k]
            r_start = 0.0

        if k == m - 1:
            s1 = merged[m]
        else:
            s1 = (
                entries[k + 1]
                if r_effs[k + 1] > 0.0 and entries[k + 1] is not None
                else merged[k + 1]
            )

        dx = s1[0] - s0[0]
        dy = s1[1] - s0[1]
        seg_len = math.hypot(dx, dy)
        matched = seg_matches[k]
        if seg_len > 1e-6 and matched:
            ux = dx / seg_len
            uy = dy / seg_len

            if abs(ux) >= abs(uy):
                b_sweep = 1 if ux > 0.0 else 0
            else:
                b_sweep = 0 if uy > 0.0 else 1

            last_t_end = -1e9
            for t_full, bridge in matched:
                rad = float(bridge.radius_px)
                if rad <= 0.0:
                    continue
                t = t_full - r_start
                if not ((rad - 1e-6) <= t <= (seg_len - rad + 1e-6)):
                    continue
                if t - rad < last_t_end - 1e-6:
                    continue
                jx_in = s0[0] + ux * (t - rad)
                jy_in = s0[1] + uy * (t - rad)
                jx_out = s0[0] + ux * (t + rad)
                jy_out = s0[1] + uy * (t + rad)
                if math.hypot(jx_in - cursor[0], jy_in - cursor[1]) > 1e-6:
                    cmds.append(f"L {fmt_num(jx_in)} {fmt_num(jy_in)}")
                cmds.append(
                    f"A {fmt_num(rad)} {fmt_num(rad)} 0 0 {b_sweep} "
                    f"{fmt_num(jx_out)} {fmt_num(jy_out)}"
                )
                cursor = (jx_out, jy_out)
                last_t_end = t + rad

        if math.hypot(s1[0] - cursor[0], s1[1] - cursor[1]) > 1e-6:
            cmds.append(f"L {fmt_num(s1[0])} {fmt_num(s1[1])}")
            cursor = s1

        if k + 1 < m and r_effs[k + 1] > 0.0 and exits[k + 1] is not None:
            r_f = r_effs[k + 1]
            b_pt = exits[k + 1]
            cmds.append(
                f"A {fmt_num(r_f)} {fmt_num(r_f)} 0 0 {sweeps[k + 1]} "
                f"{fmt_num(b_pt[0])} {fmt_num(b_pt[1])}"
            )
            cursor = b_pt

    return " ".join(cmds)


def _format_points_attr(raw_points: Any) -> str:
    if isinstance(raw_points, str):
        return _esc_attr(raw_points.strip())
    if isinstance(raw_points, (list, tuple)):
        parts: list[str] = []
        for item in raw_points:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                parts.append(f"{fmt_num(float(item[0]))},{fmt_num(float(item[1]))}")
        return " ".join(parts)
    return ""


def _render_primitive(
    prim: dict[str, Any],
    preserve_svg_styles: bool,
    palette: dict[str, str],
) -> str:
    kind = str(prim.get("kind", ""))
    if preserve_svg_styles:
        raw_stroke = (
            prim["orig_stroke"]
            if prim.get("orig_stroke") is not None
            else prim.get("stroke", "ink")
        )
        raw_fill = (
            prim["orig_fill"]
            if prim.get("orig_fill") is not None
            else prim.get("fill", "none")
        )
    else:
        raw_stroke = prim.get("stroke", "ink")
        raw_fill = prim.get("fill", "none")

    stroke_val, stroke_cls = _resolve_paint(
        raw_stroke,
        palette,
        default_token="ink",
        semantic_map=_SEMANTIC_STROKE_CLASS,
    )
    fill_val, fill_cls = _resolve_paint(
        raw_fill,
        palette,
        default_token="none",
        semantic_map=_SEMANTIC_FILL_CLASS,
    )

    sw_raw = prim.get("stroke_width", 1.75)
    sw = float(sw_raw) if _is_finite_num(sw_raw) and float(sw_raw) >= 0.0 else 1.75
    dasharray = prim.get("dasharray")

    classes: list[str] = ["sg-prim"]
    if stroke_cls is not None:
        classes.append(stroke_cls)
    if fill_cls is not None:
        classes.append(fill_cls)

    attrs: list[str] = [f'class="{" ".join(classes)}"']
    if kind == "path":
        attrs.append(f'd="{_esc_attr(str(prim.get("d", "")))}"')
    elif kind == "rect":
        attrs.append(f'x="{fmt_num(float(prim.get("x", 0.0)))}"')
        attrs.append(f'y="{fmt_num(float(prim.get("y", 0.0)))}"')
        attrs.append(f'width="{fmt_num(float(prim.get("width", 0.0)))}"')
        attrs.append(f'height="{fmt_num(float(prim.get("height", 0.0)))}"')
        if _is_finite_num(prim.get("rx")) and float(prim["rx"]) > 0.0:
            attrs.append(f'rx="{fmt_num(float(prim["rx"]))}"')
        if _is_finite_num(prim.get("ry")) and float(prim["ry"]) > 0.0:
            attrs.append(f'ry="{fmt_num(float(prim["ry"]))}"')
    elif kind == "circle":
        attrs.append(f'cx="{fmt_num(float(prim.get("cx", 0.0)))}"')
        attrs.append(f'cy="{fmt_num(float(prim.get("cy", 0.0)))}"')
        attrs.append(f'r="{fmt_num(float(prim.get("r", 0.0)))}"')
    elif kind == "ellipse":
        attrs.append(f'cx="{fmt_num(float(prim.get("cx", 0.0)))}"')
        attrs.append(f'cy="{fmt_num(float(prim.get("cy", 0.0)))}"')
        attrs.append(f'rx="{fmt_num(float(prim.get("rx", 0.0)))}"')
        attrs.append(f'ry="{fmt_num(float(prim.get("ry", 0.0)))}"')
    elif kind == "line":
        attrs.append(f'x1="{fmt_num(float(prim.get("x1", 0.0)))}"')
        attrs.append(f'y1="{fmt_num(float(prim.get("y1", 0.0)))}"')
        attrs.append(f'x2="{fmt_num(float(prim.get("x2", 0.0)))}"')
        attrs.append(f'y2="{fmt_num(float(prim.get("y2", 0.0)))}"')
    elif kind in ("polyline", "polygon"):
        attrs.append(f'points="{_format_points_attr(prim.get("points", ()))}"')
    else:
        return ""

    attrs.append(f'stroke="{_esc_attr(stroke_val)}"')
    attrs.append(f'fill="{_esc_attr(fill_val)}"')
    attrs.append(f'stroke-width="{fmt_num(sw)}"')
    if isinstance(dasharray, str) and dasharray.strip():
        attrs.append(f'stroke-dasharray="{_esc_attr(dasharray.strip())}"')
    attrs.append('vector-effect="non-scaling-stroke"')
    return f"<{kind} {' '.join(attrs)}/>"


def _build_style_block(theme: ThemeDef, color_mode: str) -> str:
    print_pal = theme.palettes["print"]
    dark_pal = theme.palettes["dark"]
    base_pal = dark_pal if color_mode == "dark" else print_pal

    def _var_decls(pal: dict[str, str]) -> str:
        return (
            f"--sg-bg:{_pal_color(pal, 'background')};"
            f"--sg-paper:{_pal_color(pal, 'paper')};"
            f"--sg-surface:{_pal_color(pal, 'surface')};"
            f"--sg-ink:{_pal_color(pal, 'ink')};"
            f"--sg-ink-muted:{_pal_color(pal, 'ink_muted')};"
            f"--sg-accent:{_pal_color(pal, 'accent')};"
            f"--sg-zone-border:{_pal_color(pal, 'zone_border')};"
            f"--sg-label-bg:{_pal_color(pal, 'label_bg')};"
        )

    css_lines: list[str] = [
        f".schemgrid-root{{{_var_decls(base_pal)}}}",
    ]
    if color_mode == "auto":
        css_lines.append(
            f"@media (prefers-color-scheme: dark){{.schemgrid-root{{{_var_decls(dark_pal)}}}}}"
        )
    css_lines.extend(
        (
            ".sg-bg{fill:var(--sg-bg);}",
            ".sg-stroke-ink{stroke:var(--sg-ink);}",
            ".sg-stroke-ink-muted{stroke:var(--sg-ink-muted);}",
            ".sg-stroke-accent{stroke:var(--sg-accent);}",
            ".sg-stroke-paper{stroke:var(--sg-paper);}",
            ".sg-stroke-zone-border{stroke:var(--sg-zone-border);}",
            ".sg-fill-ink{fill:var(--sg-ink);}",
            ".sg-fill-ink-muted{fill:var(--sg-ink-muted);}",
            ".sg-fill-accent{fill:var(--sg-accent);}",
            ".sg-fill-paper{fill:var(--sg-paper);}",
            ".sg-fill-surface{fill:var(--sg-surface);}",
            ".sg-fill-label-bg{fill:var(--sg-label-bg);}",
            ".sg-fill-bg{fill:var(--sg-bg);}",
            f".sg-text{{font-family:{theme.font_family};}}",
        )
    )
    return "<style>" + "\n".join(css_lines) + "</style>"


def _expand_bbox(
    bbox: list[float],
    box: tuple[float, float, float, float],
) -> None:
    if box[0] < bbox[0]:
        bbox[0] = box[0]
    if box[1] < bbox[1]:
        bbox[1] = box[1]
    if box[2] > bbox[2]:
        bbox[2] = box[2]
    if box[3] > bbox[3]:
        bbox[3] = box[3]


def _point_in_aabb(pt: tuple[float, float], aabb: tuple[float, float, float, float]) -> bool:
    return (aabb[0] - 4.0) <= pt[0] <= (aabb[2] + 4.0) and (aabb[1] - 4.0) <= pt[1] <= (
        aabb[3] + 4.0
    )


def _render_flow_arrow(
    start_px: tuple[float, float],
    end_px: tuple[float, float],
    avoid_aabb: tuple[float, float, float, float] | None,
    base_ink: str,
) -> str:
    dx = end_px[0] - start_px[0]
    dy = end_px[1] - start_px[1]
    seg_len = math.hypot(dx, dy)
    if seg_len < 16.0:
        return ""
    ux = dx / seg_len
    uy = dy / seg_len
    chosen_pt = (start_px[0] + 0.5 * dx, start_px[1] + 0.5 * dy)
    if avoid_aabb is not None and _point_in_aabb(chosen_pt, avoid_aabb):
        for frac in (0.25, 0.75):
            cand = (start_px[0] + frac * dx, start_px[1] + frac * dy)
            if not _point_in_aabb(cand, avoid_aabb):
                chosen_pt = cand
                break
    ax, ay = chosen_pt
    tip = (ax + 4.0 * ux, ay + 4.0 * uy)
    left = (ax - 3.5 * ux - 3.0 * uy, ay - 3.5 * uy + 3.0 * ux)
    right = (ax - 3.5 * ux + 3.0 * uy, ay - 3.5 * uy - 3.0 * ux)
    pts_str = (
        f"{fmt_num(tip[0])},{fmt_num(tip[1])} "
        f"{fmt_num(left[0])},{fmt_num(left[1])} "
        f"{fmt_num(right[0])},{fmt_num(right[1])}"
    )
    return (
        f'<polygon class="sg-flow-arrow sg-fill-ink" points="{pts_str}" '
        f'fill="{_esc_attr(base_ink)}" stroke="none"/>'
    )


def _render_multiline_text(
    lines: tuple[str, ...],
    *,
    x: float,
    y: float,
    font_size_px: float,
    sub_font_size_px: float,
    line_height_ratio: float,
    css_class: str,
    fill_color: str,
    transform: str | None = None,
    text_anchor: str = "middle",
) -> str:
    attrs: list[str] = [f'class="sg-text {css_class}"']
    if transform:
        attrs.append(f'transform="{transform}"')
    else:
        attrs.append(f'x="{fmt_num(x)}"')
        attrs.append(f'y="{fmt_num(y)}"')
    attrs.append(f'fill="{_esc_attr(fill_color)}"')
    attrs.append(f'font-size="{fmt_num(font_size_px)}"')
    attrs.append(f'text-anchor="{text_anchor}"')
    attrs.append('dominant-baseline="central"')

    if len(lines) == 1:
        return f'<text {" ".join(attrs)}>{_esc_text(lines[0])}</text>'

    line_step = font_size_px * line_height_ratio
    total_h = line_step * float(len(lines) - 1)
    y_start = -0.5 * total_h if transform else y - 0.5 * total_h
    tx_attr = "0" if transform else fmt_num(x)
    tspans: list[str] = []
    for idx, line in enumerate(lines):
        fs = font_size_px if idx == 0 else sub_font_size_px
        ly = y_start + float(idx) * line_step
        tspans.append(
            f'<tspan x="{tx_attr}" y="{fmt_num(ly)}" font-size="{fmt_num(fs)}">'
            f"{_esc_text(line)}</tspan>"
        )
    return f'<text {" ".join(attrs)}>{"".join(tspans)}</text>'


def _render_scaled_stencil(
    stencil: StencilDef,
    cx: float,
    cy: float,
    max_w_px: float,
    max_h_px: float,
    palette: dict[str, str],
    *,
    group_class: str,
    icon_class: str,
    data_attr: str = "",
) -> list[str]:
    cell = float(CELL_PX)
    st_w = max(1.0, cell * stencil.size_cells[0])
    st_h = max(1.0, cell * stencil.size_cells[1])
    sc = min(max_w_px / st_w, max_h_px / st_h)
    base_ink = _pal_color(palette, "ink")
    extra = f" {data_attr}" if data_attr else ""
    out: list[str] = [
        f'<g class="{group_class}"{extra} transform="translate({fmt_num(cx)},{fmt_num(cy)})">',
        f'<g class="{icon_class}" transform="scale({fmt_num(sc)},{fmt_num(sc)})">',
    ]
    for prim in stencil.primitives:
        rendered = _render_primitive(prim, stencil.preserve_svg_styles, palette)
        if rendered:
            out.append(rendered)
    out.append("</g>")
    for glyph in stencil.upright_glyphs:
        gx = glyph.at_px[0] * sc
        gy = glyph.at_px[1] * sc
        gfs = max(6.0, glyph.font_size_px * sc)
        out.append(
            f'<text class="sg-text sg-upright-glyph sg-fill-ink" '
            f'x="{fmt_num(gx)}" y="{fmt_num(gy)}" '
            f'fill="{_esc_attr(base_ink)}" font-size="{fmt_num(gfs)}" '
            f'text-anchor="middle" dominant-baseline="central">'
            f"{_esc_text(glyph.text)}</text>"
        )
    out.append("</g>")
    return out


def emit_svg(
    spec: dict[str, Any],
    resolved_layout: ResolvedLayout,
    geometries: dict[str, ResolvedComponentGeometry],
    routing: RoutingResult,
    lint_report: LintReport,
    theme: ThemeDef | None = None,
    *,
    color_mode: str = "print",
    registry: StencilRegistry | None = None,
    spec_digest: str | None = None,
) -> str:
    """Emit a byte-deterministic dual-mode SVG with isolated flip/rot transforms and chrome.

    Why pre-index net_cfg_by_id from spec/resolved_layout.nets: RoutedNet does
    not carry corner_radius, so per-net fillet overrides must be indexed from the
    source net configs before iterating routing.net_order.
    """
    if color_mode not in VALID_COLOR_MODES:
        raise SchemgridError(
            f"Invalid color_mode '{color_mode}'.",
            code="INVALID_COLOR_MODE",
            exit_code=2,
        )

    active_theme = theme if theme is not None else load_theme()
    active_registry = registry if registry is not None else StencilRegistry()
    digest = (
        spec_digest
        if spec_digest is not None
        else compute_compile_digest(spec, active_theme, color_mode, active_registry)
    )

    base_pal = (
        active_theme.palettes["dark"]
        if color_mode == "dark"
        else active_theme.palettes["print"]
    )
    base_bg = _pal_color(base_pal, "background")
    base_paper = _pal_color(base_pal, "paper")
    base_ink = _pal_color(base_pal, "ink")
    base_zone_border = _pal_color(base_pal, "zone_border")
    base_label_bg = _pal_color(base_pal, "label_bg")
    cell = float(CELL_PX)

    net_cfg_by_id: dict[str, dict[str, Any]] = {}
    for source_nets in (spec.get("nets"), resolved_layout.nets):
        if isinstance(source_nets, list):
            for idx, net_item in enumerate(source_nets):
                if isinstance(net_item, dict):
                    nid = str(net_item.get("id") or f"net_{idx}")
                    net_cfg_by_id[nid] = net_item

    bridges_by_net: dict[str, list[CrossingBridge]] = {}
    for bridge in routing.crossing_bridges:
        bridges_by_net.setdefault(bridge.later_net_id, []).append(bridge)

    comp_labels: dict[str, PlacedLabel] = {}
    net_labels: list[PlacedLabel] = []
    net_label_by_id: dict[str, PlacedLabel] = {}
    for lbl in lint_report.placed_labels:
        if lbl.kind == "component":
            comp_labels[lbl.target_id] = lbl
        elif lbl.kind in ("net_pill", "net_badge"):
            net_labels.append(lbl)
            net_label_by_id[lbl.target_id] = lbl

    c_xmin, c_ymin, c_xmax, c_ymax = routing.canvas_bbox_px
    env: list[float] = [c_xmin, c_ymin, c_xmax, c_ymax]
    for zone in resolved_layout.zones.values():
        if zone.zone_id == "__ROOT__" or zone.border == "none":
            continue
        gx, gy, gw, gh = zone.global_bounds
        _expand_bbox(env, (gx * cell, gy * cell - 16.0, (gx + gw) * cell, (gy + gh) * cell))
    for geom in geometries.values():
        _expand_bbox(env, geom.bbox_px)
    for cbox in routing.chrome_boxes.values():
        _expand_bbox(env, cbox.bbox_px)
    for lbl in lint_report.placed_labels:
        _expand_bbox(env, lbl.aabb_px)
    if lint_report.schedule_box_px is not None:
        _expand_bbox(env, lint_report.schedule_box_px)
    for rnet in routing.nets.values():
        if not rnet.visible:
            continue
        for seg in rnet.segments:
            _expand_bbox(env, seg.bbox_px)

    margin = cell
    vx = env[0] - margin
    vy = env[1] - margin
    vw = max(cell, (env[2] - env[0]) + 2.0 * margin)
    vh = max(cell, (env[3] - env[1]) + 2.0 * margin)

    out: list[str] = [
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" class="schemgrid-root" '
            f'data-color-mode="{_esc_attr(color_mode)}" '
            f'viewBox="{fmt_num(vx)} {fmt_num(vy)} {fmt_num(vw)} {fmt_num(vh)}" '
            f'width="{fmt_num(vw)}" height="{fmt_num(vh)}">'
        ),
        f"<!-- schemgrid-spec-sha256: {digest} -->",
        _build_style_block(active_theme, color_mode),
        (
            f'<rect class="sg-bg" x="{fmt_num(vx)}" y="{fmt_num(vy)}" '
            f'width="{fmt_num(vw)}" height="{fmt_num(vh)}" fill="{_esc_attr(base_bg)}"/>'
        ),
    ]

    tb_spec = spec.get("title_block") if isinstance(spec.get("title_block"), dict) else None
    tb_style = str(tb_spec.get("style") or "iso_frame") if tb_spec else "iso_frame"
    if "title_block" in routing.chrome_boxes and tb_style == "iso_frame":
        inset = 12.0
        out.append(
            f'<rect class="sg-sheet-border sg-stroke-ink" '
            f'x="{fmt_num(vx + inset)}" y="{fmt_num(vy + inset)}" '
            f'width="{fmt_num(max(1.0, vw - 2.0 * inset))}" '
            f'height="{fmt_num(max(1.0, vh - 2.0 * inset))}" '
            f'fill="none" stroke="{_esc_attr(base_ink)}" stroke-width="1.5"/>'
        )

    out.append('<g id="layer-zones">')
    for zid, zone in resolved_layout.zones.items():
        if zid == "__ROOT__" or zone.border == "none":
            continue
        gx, gy, gw, gh = zone.global_bounds
        zx = gx * cell
        zy = gy * cell
        zw = gw * cell
        zh = gh * cell
        dash_attr = ' stroke-dasharray="6,4"' if zone.border == "dashed" else ""
        out.append(
            f'<g id="zone:{_esc_attr(zid)}" class="sg-zone" data-border="{_esc_attr(zone.border)}">'
        )
        out.append(
            f'<rect class="sg-zone-rect sg-stroke-zone-border" '
            f'x="{fmt_num(zx)}" y="{fmt_num(zy)}" width="{fmt_num(zw)}" height="{fmt_num(zh)}" '
            f'fill="none" stroke="{_esc_attr(base_zone_border)}" stroke-width="1.25"{dash_attr}/>'
        )
        if isinstance(zone.label, str) and zone.label.strip():
            out.append(
                f'<text class="sg-text sg-zone-label sg-fill-ink-muted" '
                f'x="{fmt_num(zx + 8.0)}" y="{fmt_num(zy - 6.0)}" '
                f'fill="{_esc_attr(_pal_color(base_pal, "ink_muted"))}" '
                f'font-size="{fmt_num(active_theme.sublabel_font_size_px)}" '
                f'text-anchor="start" dominant-baseline="auto">'
                f"{_esc_text(zone.label.strip())}</text>"
            )
        out.append("</g>")
    out.append("</g>")

    out.append('<g id="layer-nets">')
    for net_id in routing.net_order:
        rnet = routing.nets[net_id]
        line_style: LineStyleDef | None = active_theme.line_styles.get(rnet.style)
        if rnet.style == "THREAD_GAP" or not rnet.visible:
            continue
        if line_style is not None and (not line_style.visible or line_style.stroke_width_px <= 0.0):
            continue

        sw = float(line_style.stroke_width_px) if line_style is not None else 2.0
        dasharray = line_style.dasharray if line_style is not None else None
        double_line = bool(line_style.double_line) if line_style is not None else False
        show_arrows = bool(line_style.show_arrows) if line_style is not None else False

        net_cfg = net_cfg_by_id.get(net_id, {})
        raw_cr = net_cfg.get("corner_radius")
        if _is_finite_num(raw_cr):
            r_target = max(0.0, float(raw_cr))
        elif line_style is not None:
            r_target = max(0.0, float(line_style.corner_radius_px))
        else:
            r_target = 0.0

        net_bridges = bridges_by_net.get(net_id, [])
        d_parts: list[str] = []
        for seg in rnet.segments:
            if seg.is_stub and seg.start_subgrid is None:
                d_parts.append(
                    f"M {fmt_num(seg.start_px[0])} {fmt_num(seg.start_px[1])} "
                    f"L {fmt_num(seg.end_px[0])} {fmt_num(seg.end_px[1])}"
                )
        for poly in rnet.polylines_px:
            poly_d = build_routed_path_d(list(poly), net_bridges, r_target)
            if poly_d:
                d_parts.append(poly_d)

        if not d_parts and not rnet.junctions:
            continue

        combined_d = " ".join(d_parts)
        dash_attr = (
            f' stroke-dasharray="{_esc_attr(dasharray)}"'
            if isinstance(dasharray, str) and dasharray.strip()
            else ""
        )
        out.append(
            f'<g id="net:{_esc_attr(net_id)}" class="sg-net" data-style="{_esc_attr(rnet.style)}">'
        )
        if combined_d:
            if double_line:
                outer_sw = 2.2 * sw
                inner_sw = 0.75 * sw
                out.append(
                    f'<path class="sg-net-path sg-net-outer sg-stroke-ink" '
                    f'd="{combined_d}" fill="none" stroke="{_esc_attr(base_ink)}" '
                    f'stroke-width="{fmt_num(outer_sw)}" stroke-linecap="round" '
                    f'stroke-linejoin="round"{dash_attr}/>'
                )
                out.append(
                    f'<path class="sg-net-core sg-stroke-paper" '
                    f'd="{combined_d}" fill="none" stroke="{_esc_attr(base_paper)}" '
                    f'stroke-width="{fmt_num(inner_sw)}" stroke-linecap="round" '
                    f'stroke-linejoin="round"/>'
                )
            else:
                out.append(
                    f'<path class="sg-net-path sg-stroke-ink" '
                    f'd="{combined_d}" fill="none" stroke="{_esc_attr(base_ink)}" '
                    f'stroke-width="{fmt_num(sw)}" stroke-linecap="round" '
                    f'stroke-linejoin="round"{dash_attr}/>'
                )

        for jdot in rnet.junctions:
            out.append(
                f'<circle class="sg-junction-dot sg-fill-ink" '
                f'cx="{fmt_num(jdot.center_px[0])}" cy="{fmt_num(jdot.center_px[1])}" '
                f'r="{fmt_num(jdot.radius_px)}" fill="{_esc_attr(base_ink)}" stroke="none"/>'
            )

        if show_arrows:
            non_stub = [s for s in rnet.segments if not s.is_stub]
            if non_stub:
                best_seg = max(non_stub, key=lambda s: s.length_px)
                pill_lbl = net_label_by_id.get(net_id)
                avoid_box = pill_lbl.aabb_px if pill_lbl is not None else None
                arrow_svg = _render_flow_arrow(
                    best_seg.start_px,
                    best_seg.end_px,
                    avoid_box,
                    base_ink,
                )
                if arrow_svg:
                    out.append(arrow_svg)

        out.append("</g>")
    out.append("</g>")

    out.append('<g id="layer-components">')
    for cid, geom in geometries.items():
        cx, cy = geom.center_px
        out.append(
            f'<g id="comp:{_esc_attr(cid)}" class="sg-component" '
            f'data-stencil="{_esc_attr(geom.stencil.stencil_id)}" '
            f'transform="translate({fmt_num(cx)},{fmt_num(cy)})">'
        )

        sx = (-1.0 if geom.flip_x else 1.0) * geom.scale
        sy = (-1.0 if geom.flip_y else 1.0) * geom.scale
        sym_tokens: list[str] = []
        if geom.rot != 0:
            sym_tokens.append(f"rotate({geom.rot})")
        if abs(sx - 1.0) > 1e-6 or abs(sy - 1.0) > 1e-6:
            sym_tokens.append(f"scale({fmt_num(sx)},{fmt_num(sy)})")
        sym_t_attr = f' transform="{" ".join(sym_tokens)}"' if sym_tokens else ""

        out.append(f'<g class="sg-symbol"{sym_t_attr}>')
        for prim in geom.stencil.primitives:
            rendered = _render_primitive(prim, geom.preserve_svg_styles, base_pal)
            if rendered:
                out.append(rendered)
        out.append("</g>")

        for glyph in geom.upright_glyphs:
            gx = glyph.world_px[0] - cx
            gy = glyph.world_px[1] - cy
            out.append(
                f'<text class="sg-text sg-upright-glyph sg-fill-ink" '
                f'x="{fmt_num(gx)}" y="{fmt_num(gy)}" '
                f'fill="{_esc_attr(base_ink)}" font-size="{fmt_num(glyph.font_size_px)}" '
                f'text-anchor="middle" dominant-baseline="central">'
                f"{_esc_text(glyph.text)}</text>"
            )

        comp_lbl = comp_labels.get(cid)
        if comp_lbl is not None:
            lx = comp_lbl.center_px[0] - cx
            ly = comp_lbl.center_px[1] - cy
            if abs(comp_lbl.angle_deg) <= 1e-6:
                lbl_tf = f"translate({fmt_num(lx)},{fmt_num(ly)})"
            else:
                lbl_tf = (
                    f"translate({fmt_num(lx)},{fmt_num(ly)}) "
                    f"rotate({fmt_num(comp_lbl.angle_deg)})"
                )
            out.append(
                _render_multiline_text(
                    comp_lbl.lines,
                    x=lx,
                    y=ly,
                    font_size_px=comp_lbl.font_size_px,
                    sub_font_size_px=active_theme.sublabel_font_size_px,
                    line_height_ratio=active_theme.line_height_ratio,
                    css_class="sg-comp-label sg-fill-ink",
                    fill_color=base_ink,
                    transform=lbl_tf,
                    text_anchor="middle",
                )
            )

        out.append("</g>")
    out.append("</g>")

    out.append('<g id="layer-net-labels">')
    for lbl in net_labels:
        ax0, ay0, ax1, ay1 = lbl.aabb_px
        px, py = lbl.center_px
        cls_kind = "sg-net-badge" if lbl.kind == "net_badge" else "sg-net-pill"
        out.append(
            f'<g class="{cls_kind}" data-net-id="{_esc_attr(lbl.target_id)}">'
        )
        out.append(
            f'<rect class="sg-label-bg sg-fill-label-bg sg-stroke-ink" '
            f'x="{fmt_num(ax0)}" y="{fmt_num(ay0)}" '
            f'width="{fmt_num(max(1.0, ax1 - ax0))}" height="{fmt_num(max(1.0, ay1 - ay0))}" '
            f'rx="3" fill="{_esc_attr(base_label_bg)}" stroke="{_esc_attr(base_ink)}" '
            f'stroke-width="1"/>'
        )
        out.append(
            f'<text class="sg-text sg-net-label sg-fill-ink" '
            f'x="{fmt_num(px)}" y="{fmt_num(py)}" '
            f'fill="{_esc_attr(base_ink)}" font-size="{fmt_num(lbl.font_size_px)}" '
            f'text-anchor="middle" dominant-baseline="central">'
            f"{_esc_text(lbl.lines[0])}</text>"
        )
        out.append("</g>")
    out.append("</g>")

    out.append('<g id="layer-chrome">')
    sl_spec = spec.get("symbol_legend")
    if (
        "symbol_legend" in routing.chrome_boxes
        and isinstance(sl_spec, dict)
        and sl_spec.get("enabled") is True
    ):
        raw_excl = sl_spec.get("exclude")
        excl_set = set(raw_excl) if isinstance(raw_excl, (list, tuple, set)) else set()
        unique_st: dict[str, StencilDef] = {}
        for geom in geometries.values():
            st = geom.stencil
            if not st.is_rail_flag and not st.is_portal and st.stencil_id not in excl_set:
                unique_st[st.stencil_id] = st
        legend_stencils = sorted(
            unique_st.values(),
            key=lambda s: (s.domain, s.display_name, s.stencil_id),
        )
        if legend_stencils:
            leg_box = routing.chrome_boxes["symbol_legend"]
            lx0, ly0, lx1, ly1 = leg_box.bbox_px
            title_str = str(sl_spec.get("title") or leg_box.meta.get("title") or "SYMBOL KEY")
            out.append('<g id="layer-symbol-legend" class="sg-symbol-legend">')
            out.append(
                f'<rect class="sg-legend-frame sg-fill-paper sg-stroke-ink" '
                f'x="{fmt_num(lx0)}" y="{fmt_num(ly0)}" '
                f'width="{fmt_num(lx1 - lx0)}" height="{fmt_num(ly1 - ly0)}" '
                f'fill="{_esc_attr(base_paper)}" stroke="{_esc_attr(base_ink)}" stroke-width="1.25"/>'
            )
            out.append(
                f'<text class="sg-text sg-legend-title sg-fill-ink" '
                f'x="{fmt_num(lx0 + 10.0)}" y="{fmt_num(ly0 + 16.0)}" '
                f'fill="{_esc_attr(base_ink)}" font-size="{fmt_num(active_theme.font_size_px)}" '
                f'font-weight="bold" text-anchor="start" dominant-baseline="central">'
                f"{_esc_text(title_str)}</text>"
            )
            for r_idx, st in enumerate(legend_stencils):
                row_y = ly0 + 32.0 + (float(r_idx) + 0.5) * 28.0
                out.extend(
                    _render_scaled_stencil(
                        st,
                        lx0 + 22.0,
                        row_y,
                        22.0,
                        22.0,
                        base_pal,
                        group_class="sg-legend-item",
                        icon_class="sg-legend-icon",
                        data_attr=f'data-stencil-id="{_esc_attr(st.stencil_id)}"',
                    )
                )
                out.append(
                    f'<text class="sg-text sg-legend-label sg-fill-ink" '
                    f'x="{fmt_num(lx0 + 44.0)}" y="{fmt_num(row_y)}" '
                    f'fill="{_esc_attr(base_ink)}" font-size="{fmt_num(active_theme.sublabel_font_size_px)}" '
                    f'text-anchor="start" dominant-baseline="central">'
                    f"{_esc_text(st.display_name)}</text>"
                )
            out.append("</g>")

    if lint_report.legend_entries and lint_report.schedule_box_px is not None:
        sx0, sy0, sx1, sy1 = lint_report.schedule_box_px
        sched_fs = active_theme.sublabel_font_size_px
        step_y = sched_fs * active_theme.line_height_ratio
        out.append('<g id="layer-line-schedule" class="sg-line-schedule">')
        out.append(
            f'<rect class="sg-schedule-frame sg-fill-paper sg-stroke-ink" '
            f'x="{fmt_num(sx0)}" y="{fmt_num(sy0)}" '
            f'width="{fmt_num(sx1 - sx0)}" height="{fmt_num(sy1 - sy0)}" '
            f'fill="{_esc_attr(base_paper)}" stroke="{_esc_attr(base_ink)}" stroke-width="1.25"/>'
        )
        out.append(
            f'<text class="sg-text sg-schedule-title sg-fill-ink" '
            f'x="{fmt_num(sx0 + 8.0)}" y="{fmt_num(sy0 + 12.0)}" '
            f'fill="{_esc_attr(base_ink)}" font-size="{fmt_num(sched_fs)}" '
            f'font-weight="bold" text-anchor="start" dominant-baseline="central">'
            f"WIRE / LINE SCHEDULE</text>"
        )
        for e_idx, entry in enumerate(lint_report.legend_entries):
            ey = sy0 + 12.0 + float(e_idx + 1) * step_y
            row_txt = f"{entry.badge_text} {entry.net_id}: {entry.text}"
            out.append(
                f'<text class="sg-text sg-schedule-row sg-fill-ink" '
                f'x="{fmt_num(sx0 + 8.0)}" y="{fmt_num(ey)}" '
                f'fill="{_esc_attr(base_ink)}" font-size="{fmt_num(sched_fs)}" '
                f'text-anchor="start" dominant-baseline="central">'
                f"{_esc_text(row_txt)}</text>"
            )
        out.append("</g>")

    if "title_block" in routing.chrome_boxes and tb_spec is not None:
        tb_box = routing.chrome_boxes["title_block"]
        tx0, ty0, tx1, ty1 = tb_box.bbox_px
        tb_lines: list[str] = []
        raw_tb_lines = tb_spec.get("lines")
        if isinstance(raw_tb_lines, list):
            for item in raw_tb_lines:
                if isinstance(item, str) and item.strip():
                    tb_lines.append(item.strip())
        if not tb_lines:
            spec_title = spec.get("title")
            if isinstance(spec_title, str) and spec_title.strip():
                tb_lines.append(spec_title.strip())
            meta_row1 = [
                str(tb_spec[k]).strip()
                for k in ("drawing_no", "rev", "date")
                if isinstance(tb_spec.get(k), str) and str(tb_spec[k]).strip()
            ]
            if meta_row1:
                tb_lines.append(" | ".join(meta_row1))
            meta_row2 = [
                str(tb_spec[k]).strip()
                for k in ("units", "sheet", "author", "org")
                if isinstance(tb_spec.get(k), str) and str(tb_spec[k]).strip()
            ]
            if meta_row2:
                tb_lines.append(" | ".join(meta_row2))

        logo_id = tb_spec.get("logo_stencil")
        logo_stencil_def: StencilDef | None = None
        if isinstance(logo_id, str) and logo_id.strip():
            logo_stencil_def = active_registry.resolve(logo_id.strip())

        tb_fs = active_theme.sublabel_font_size_px
        tb_step = tb_fs * active_theme.line_height_ratio
        if tb_style == "minimal":
            out.append(
                '<g id="layer-title-block" class="sg-title-block sg-title-block-minimal" '
                'data-style="minimal">'
            )
            text_top = ty0 + 12.0
            if logo_stencil_def is not None:
                out.extend(
                    _render_scaled_stencil(
                        logo_stencil_def,
                        tx1 - 24.0,
                        ty0 + 20.0,
                        40.0,
                        32.0,
                        base_pal,
                        group_class="sg-title-logo",
                        icon_class="sg-title-logo-icon",
                        data_attr=f'data-stencil-id="{_esc_attr(logo_stencil_def.stencil_id)}"',
                    )
                )
                text_top = ty0 + 44.0
            for l_idx, line in enumerate(tb_lines):
                ly = text_top + float(l_idx) * tb_step
                out.append(
                    f'<text class="sg-text sg-title-line sg-fill-ink" '
                    f'x="{fmt_num(tx1 - 8.0)}" y="{fmt_num(ly)}" '
                    f'fill="{_esc_attr(base_ink)}" font-size="{fmt_num(tb_fs)}" '
                    f'text-anchor="end" dominant-baseline="central">'
                    f"{_esc_text(line)}</text>"
                )
            out.append("</g>")
        else:
            out.append(
                '<g id="layer-title-block" class="sg-title-block sg-title-block-iso" '
                'data-style="iso_frame">'
            )
            out.append(
                f'<rect class="sg-title-block-frame sg-fill-paper sg-stroke-ink" '
                f'x="{fmt_num(tx0)}" y="{fmt_num(ty0)}" '
                f'width="{fmt_num(tx1 - tx0)}" height="{fmt_num(ty1 - ty0)}" '
                f'fill="{_esc_attr(base_paper)}" stroke="{_esc_attr(base_ink)}" stroke-width="1.5"/>'
            )
            text_top = ty0 + 14.0
            if logo_stencil_def is not None:
                out.extend(
                    _render_scaled_stencil(
                        logo_stencil_def,
                        tx0 + 28.0,
                        ty0 + 22.0,
                        40.0,
                        32.0,
                        base_pal,
                        group_class="sg-title-logo",
                        icon_class="sg-title-logo-icon",
                        data_attr=f'data-stencil-id="{_esc_attr(logo_stencil_def.stencil_id)}"',
                    )
                )
                text_top = ty0 + 44.0
            for l_idx, line in enumerate(tb_lines):
                ly = text_top + float(l_idx) * tb_step
                fw = ' font-weight="bold"' if l_idx == 0 else ""
                out.append(
                    f'<text class="sg-text sg-title-line sg-fill-ink" '
                    f'x="{fmt_num(tx0 + 10.0)}" y="{fmt_num(ly)}" '
                    f'fill="{_esc_attr(base_ink)}" font-size="{fmt_num(tb_fs)}"{fw} '
                    f'text-anchor="start" dominant-baseline="central">'
                    f"{_esc_text(line)}</text>"
                )
            out.append("</g>")

    out.append("</g>")
    out.append("</svg>")
    return "\n".join(out) + "\n"
