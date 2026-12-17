"""Private custom SVG stencil ingestion with XXE/script sanitization and port extraction."""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from schemgrid.errors import SchemgridError
from schemgrid.schema import CELL_PX
from schemgrid.stencils import (
    PortDef,
    StencilDef,
    UprightGlyph,
    normalize_mate_size,
    parse_upright_glyphs,
    read_json_no_bom,
)

_DTD_ENTITY_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_TRANSFORM_FUNC_RE = re.compile(r"([A-Za-z]+)\s*\(([^)]*)\)")
_NUM_RE = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_WS_COMMA_RE = re.compile(r"[\s,]+")

_STRIPPED_NS_MARKERS: tuple[str, ...] = (
    "inkscape",
    "sodipodi",
    "rdf-syntax-ns",
    "creativecommons.org",
    "web.resource.org/cc",
    "purl.org/dc",
)
_STRIPPED_LOCAL_TAGS: frozenset[str] = frozenset(("metadata", "namedview"))
_SKIP_SUBTREE_TAGS: frozenset[str] = frozenset(
    (
        "defs",
        "title",
        "desc",
        "clippath",
        "mask",
        "marker",
        "pattern",
        "lineargradient",
        "radialgradient",
        "style",
    )
)
_CONTAINER_TAGS: frozenset[str] = frozenset(("svg", "g", "a", "switch"))
_SHAPE_TAGS: frozenset[str] = frozenset(
    ("path", "rect", "circle", "ellipse", "line", "polyline", "polygon")
)
_VALID_DIRS: frozenset[str] = frozenset(("N", "S", "E", "W"))
_WHITE_VALUES: frozenset[str] = frozenset(
    ("#fff", "#ffffff", "white", "rgb(255,255,255)", "paper")
)

Matrix2D = tuple[float, float, float, float, float, float]
IDENTITY_MATRIX: Matrix2D = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _clean_coord(val: float) -> float:
    rounded = round(float(val), 4)
    return 0.0 if rounded == 0.0 else rounded


def _fmt_num(val: float) -> str:
    c = _clean_coord(val)
    if c == int(c):
        return str(int(c))
    return f"{c:.4f}".rstrip("0").rstrip(".")


def _ns_and_local(tag: str) -> tuple[str, str]:
    if tag.startswith("{") and "}" in tag:
        ns, local = tag[1:].split("}", 1)
        return (ns, local)
    return ("", tag)


def _is_stripped_ns(ns: str) -> bool:
    low = ns.lower()
    return any(marker in low for marker in _STRIPPED_NS_MARKERS)


def _is_finite_num(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(val)


def _parse_float(raw: str | None, default: float = 0.0) -> float:
    if raw is None:
        return default
    s = raw.strip()
    if s.endswith("px"):
        s = s[:-2].strip()
    try:
        val = float(s)
    except ValueError:
        return default
    return val if math.isfinite(val) else default


def mat_mul(m1: Matrix2D, m2: Matrix2D) -> Matrix2D:
    """Compose two 2D affine matrices (a, b, c, d, e, f) as m1 * m2."""
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def _apply_mat(m: Matrix2D, x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return (_clean_coord(a * x + c * y + e), _clean_coord(b * x + d * y + f))


def parse_svg_transform(attr: str | None) -> Matrix2D:
    """Parse an SVG transform attribute into a cumulative 2D affine matrix."""
    if not attr or not attr.strip():
        return IDENTITY_MATRIX
    mat = IDENTITY_MATRIX
    for match in _TRANSFORM_FUNC_RE.finditer(attr):
        fname = match.group(1).strip().lower()
        nums = [float(x) for x in _NUM_RE.findall(match.group(2))]
        if fname == "translate" and len(nums) >= 1:
            tx = nums[0]
            ty = nums[1] if len(nums) >= 2 else 0.0
            op = (1.0, 0.0, 0.0, 1.0, tx, ty)
        elif fname == "scale" and len(nums) >= 1:
            sx = nums[0]
            sy = nums[1] if len(nums) >= 2 else sx
            op = (sx, 0.0, 0.0, sy, 0.0, 0.0)
        elif fname == "rotate" and len(nums) >= 1:
            rad = math.radians(nums[0])
            cs = math.cos(rad)
            sn = math.sin(rad)
            rot_m = (cs, sn, -sn, cs, 0.0, 0.0)
            if len(nums) >= 3:
                cx, cy = nums[1], nums[2]
                op = mat_mul(mat_mul((1.0, 0.0, 0.0, 1.0, cx, cy), rot_m), (1.0, 0.0, 0.0, 1.0, -cx, -cy))
            else:
                op = rot_m
        elif fname == "matrix" and len(nums) >= 6:
            op = (nums[0], nums[1], nums[2], nums[3], nums[4], nums[5])
        elif fname == "skewx" and len(nums) >= 1:
            op = (1.0, 0.0, math.tan(math.radians(nums[0])), 1.0, 0.0, 0.0)
        elif fname == "skewy" and len(nums) >= 1:
            op = (1.0, math.tan(math.radians(nums[0])), 0.0, 1.0, 0.0, 0.0)
        else:
            continue
        mat = mat_mul(mat, op)
    return mat


def parse_svg_xml(
    svg_path: Path | str,
    *,
    reject_bom: bool = False,
    error_code: str = "INVALID_CUSTOM_SVG",
    msg_prefix: str = "",
) -> ET.Element:
    """Read and parse an SVG file with UTF-8, optional BOM, and DTD/entity rejection."""
    path = Path(svg_path)
    try:
        raw_bytes = path.read_bytes()
    except OSError as exc:
        raise SchemgridError(
            f"Failed to read SVG {path}: {exc}",
            code="IO_ERROR",
            exit_code=2,
        ) from exc

    if reject_bom and raw_bytes.startswith(b"\xef\xbb\xbf"):
        raise SchemgridError(
            f"{msg_prefix}UTF-8 BOM is forbidden in SVG {path}.",
            code=error_code,
            exit_code=2,
        )

    try:
        xml_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SchemgridError(
            f"{msg_prefix}invalid UTF-8 in {path}: {exc}",
            code=error_code,
            exit_code=2,
        ) from exc

    if _DTD_ENTITY_RE.search(xml_text):
        raise SchemgridError(
            f"{msg_prefix}DTD/entity forbidden in {path}",
            code=error_code,
            exit_code=2,
        )

    try:
        return ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise SchemgridError(
            f"{msg_prefix}XML parse error in {path}: {exc}",
            code=error_code,
            exit_code=2,
        ) from exc


def _validate_safe_tree(root: ET.Element, svg_path: Path) -> None:
    _, root_local = _ns_and_local(root.tag)
    if root_local.lower() != "svg":
        raise SchemgridError(
            f"INVALID_CUSTOM_SVG: root element in {svg_path} must be <svg>, got <{root_local}>.",
            code="INVALID_CUSTOM_SVG",
            exit_code=2,
        )
    for elem in root.iter():
        _, local = _ns_and_local(elem.tag)
        if local.lower() in ("script", "foreignobject"):
            raise SchemgridError(
                f"INVALID_CUSTOM_SVG: forbidden element <{local}> in {svg_path}.",
                code="INVALID_CUSTOM_SVG",
                exit_code=2,
            )
        for attr_name, attr_val in elem.attrib.items():
            _, attr_local = _ns_and_local(attr_name)
            if attr_local.lower().startswith("on"):
                raise SchemgridError(
                    f"INVALID_CUSTOM_SVG: forbidden event attribute '{attr_local}' in {svg_path}.",
                    code="INVALID_CUSTOM_SVG",
                    exit_code=2,
                )
            compact_val = re.sub(r"\s+", "", attr_val).lower()
            if "javascript:" in compact_val:
                raise SchemgridError(
                    f"INVALID_CUSTOM_SVG: forbidden javascript: URI in {svg_path}.",
                    code="INVALID_CUSTOM_SVG",
                    exit_code=2,
                )


def _strip_editor_metadata(elem: ET.Element) -> None:
    drop_attrs = []
    for attr_name in elem.attrib:
        ns, local = _ns_and_local(attr_name)
        low_name = attr_name.lower()
        if _is_stripped_ns(ns) or low_name.startswith("inkscape:") or low_name.startswith("sodipodi:"):
            drop_attrs.append(attr_name)
    for attr_name in drop_attrs:
        del elem.attrib[attr_name]

    kept: list[ET.Element] = []
    for child in list(elem):
        ns, local = _ns_and_local(child.tag)
        if _is_stripped_ns(ns) or local.lower() in _STRIPPED_LOCAL_TAGS:
            continue
        _strip_editor_metadata(child)
        kept.append(child)
    elem[:] = kept


def _parse_style_map(elem: ET.Element, parent_style: dict[str, str]) -> dict[str, str]:
    style = dict(parent_style)
    for key in ("stroke", "fill", "stroke-width", "stroke-dasharray"):
        if key in elem.attrib:
            style[key] = elem.attrib[key].strip()
    inline = elem.attrib.get("style", "")
    if inline:
        for decl in inline.split(";"):
            if ":" in decl:
                k, v = decl.split(":", 1)
                ks = k.strip().lower()
                if ks in ("stroke", "fill", "stroke-width", "stroke-dasharray"):
                    style[ks] = v.strip()
    return style


def _is_white_fill(val: str | None) -> bool:
    if val is None:
        return False
    compact = re.sub(r"\s+", "", val).lower()
    return compact in _WHITE_VALUES


def _skip_ws_comma(d: str, pos: int) -> int:
    n = len(d)
    while pos < n and d[pos] in " \t\r\n,":
        pos += 1
    return pos


def _read_path_num(d: str, pos: int) -> tuple[float, int] | None:
    pos = _skip_ws_comma(d, pos)
    m = _NUM_RE.match(d, pos)
    if m is None:
        return None
    return (float(m.group(0)), m.end())


def _read_path_flag(d: str, pos: int) -> tuple[int, int] | None:
    pos = _skip_ws_comma(d, pos)
    if pos < len(d) and d[pos] in ("0", "1"):
        return (int(d[pos]), pos + 1)
    return None


def _path_initial_point(d: str) -> tuple[float, float]:
    pos = _skip_ws_comma(d, 0)
    if pos < len(d) and d[pos] in ("M", "m"):
        pos += 1
    rx = _read_path_num(d, pos)
    if rx is None:
        return (0.0, 0.0)
    ry = _read_path_num(d, rx[1])
    if ry is None:
        return (rx[0], 0.0)
    return (rx[0], ry[0])


def _transform_path_d(d: str, m: Matrix2D) -> str:
    n = len(d)
    pos = 0
    cmd = ""
    cx, cy = 0.0, 0.0
    sx_sub, sy_sub = 0.0, 0.0
    out: list[str] = []

    a, b, c, d_mat, _, _ = m
    det = a * d_mat - b * c
    scale_x = math.hypot(a, b)
    scale_y = math.hypot(c, d_mat)
    rot_deg_offset = math.degrees(math.atan2(b, a))

    while True:
        pos = _skip_ws_comma(d, pos)
        if pos >= n:
            break
        ch = d[pos]
        if ch in "MmLlHhVvCcSsQqTtAaZz":
            cmd = ch
            pos += 1
        elif not cmd:
            break

        if cmd in ("Z", "z"):
            out.append("Z")
            cx, cy = sx_sub, sy_sub
            cmd = ""
        elif cmd in ("M", "m"):
            rx = _read_path_num(d, pos)
            if rx is None:
                break
            ry = _read_path_num(d, rx[1])
            if ry is None:
                break
            pos = ry[1]
            if cmd == "m":
                cx += rx[0]
                cy += ry[0]
            else:
                cx, cy = rx[0], ry[0]
            sx_sub, sy_sub = cx, cy
            tx, ty = _apply_mat(m, cx, cy)
            out.append(f"M {_fmt_num(tx)} {_fmt_num(ty)}")
            cmd = "l" if cmd == "m" else "L"
        elif cmd in ("L", "l"):
            rx = _read_path_num(d, pos)
            if rx is None:
                break
            ry = _read_path_num(d, rx[1])
            if ry is None:
                break
            pos = ry[1]
            if cmd == "l":
                cx += rx[0]
                cy += ry[0]
            else:
                cx, cy = rx[0], ry[0]
            tx, ty = _apply_mat(m, cx, cy)
            out.append(f"L {_fmt_num(tx)} {_fmt_num(ty)}")
        elif cmd in ("H", "h"):
            rx = _read_path_num(d, pos)
            if rx is None:
                break
            pos = rx[1]
            cx = cx + rx[0] if cmd == "h" else rx[0]
            tx, ty = _apply_mat(m, cx, cy)
            out.append(f"L {_fmt_num(tx)} {_fmt_num(ty)}")
        elif cmd in ("V", "v"):
            ry = _read_path_num(d, pos)
            if ry is None:
                break
            pos = ry[1]
            cy = cy + ry[0] if cmd == "v" else ry[0]
            tx, ty = _apply_mat(m, cx, cy)
            out.append(f"L {_fmt_num(tx)} {_fmt_num(ty)}")
        elif cmd in ("C", "c"):
            vals: list[float] = []
            for _ in range(6):
                rv = _read_path_num(d, pos)
                if rv is None:
                    break
                vals.append(rv[0])
                pos = rv[1]
            if len(vals) < 6:
                break
            if cmd == "c":
                x1, y1 = cx + vals[0], cy + vals[1]
                x2, y2 = cx + vals[2], cy + vals[3]
                x3, y3 = cx + vals[4], cy + vals[5]
            else:
                x1, y1, x2, y2, x3, y3 = vals
            cx, cy = x3, y3
            p1 = _apply_mat(m, x1, y1)
            p2 = _apply_mat(m, x2, y2)
            p3 = _apply_mat(m, x3, y3)
            out.append(
                f"C {_fmt_num(p1[0])} {_fmt_num(p1[1])} "
                f"{_fmt_num(p2[0])} {_fmt_num(p2[1])} "
                f"{_fmt_num(p3[0])} {_fmt_num(p3[1])}"
            )
        elif cmd in ("S", "s", "Q", "q"):
            vals = []
            for _ in range(4):
                rv = _read_path_num(d, pos)
                if rv is None:
                    break
                vals.append(rv[0])
                pos = rv[1]
            if len(vals) < 4:
                break
            if cmd in ("s", "q"):
                x1, y1 = cx + vals[0], cy + vals[1]
                x2, y2 = cx + vals[2], cy + vals[3]
            else:
                x1, y1, x2, y2 = vals
            cx, cy = x2, y2
            p1 = _apply_mat(m, x1, y1)
            p2 = _apply_mat(m, x2, y2)
            out_cmd = "S" if cmd in ("S", "s") else "Q"
            out.append(
                f"{out_cmd} {_fmt_num(p1[0])} {_fmt_num(p1[1])} "
                f"{_fmt_num(p2[0])} {_fmt_num(p2[1])}"
            )
        elif cmd in ("T", "t"):
            rx = _read_path_num(d, pos)
            if rx is None:
                break
            ry = _read_path_num(d, rx[1])
            if ry is None:
                break
            pos = ry[1]
            if cmd == "t":
                cx += rx[0]
                cy += ry[0]
            else:
                cx, cy = rx[0], ry[0]
            pt = _apply_mat(m, cx, cy)
            out.append(f"T {_fmt_num(pt[0])} {_fmt_num(pt[1])}")
        elif cmd in ("A", "a"):
            r1 = _read_path_num(d, pos)
            if r1 is None:
                break
            r2 = _read_path_num(d, r1[1])
            if r2 is None:
                break
            r3 = _read_path_num(d, r2[1])
            if r3 is None:
                break
            f1 = _read_path_flag(d, r3[1])
            if f1 is None:
                break
            f2 = _read_path_flag(d, f1[1])
            if f2 is None:
                break
            rx_end = _read_path_num(d, f2[1])
            if rx_end is None:
                break
            ry_end = _read_path_num(d, rx_end[1])
            if ry_end is None:
                break
            pos = ry_end[1]
            if cmd == "a":
                cx += rx_end[0]
                cy += ry_end[0]
            else:
                cx, cy = rx_end[0], ry_end[0]
            pt = _apply_mat(m, cx, cy)
            arx = abs(r1[0]) * scale_x
            ary = abs(r2[0]) * scale_y
            x_rot = r3[0] + rot_deg_offset
            sweep = (1 - f2[0]) if det < 0.0 else f2[0]
            out.append(
                f"A {_fmt_num(arx)} {_fmt_num(ary)} {_fmt_num(x_rot)} "
                f"{f1[0]} {sweep} {_fmt_num(pt[0])} {_fmt_num(pt[1])}"
            )
        else:
            break

    return " ".join(out)


def _parse_points(raw: str | None) -> list[tuple[float, float]]:
    if not raw:
        return []
    nums = [float(x) for x in _NUM_RE.findall(raw)]
    pts: list[tuple[float, float]] = []
    for i in range(0, len(nums) - 1, 2):
        pts.append((nums[i], nums[i + 1]))
    return pts


def _local_element_center(elem: ET.Element, local_tag: str) -> tuple[float, float]:
    if local_tag in ("circle", "ellipse"):
        return (_parse_float(elem.attrib.get("cx")), _parse_float(elem.attrib.get("cy")))
    if local_tag == "rect":
        x = _parse_float(elem.attrib.get("x"))
        y = _parse_float(elem.attrib.get("y"))
        w = _parse_float(elem.attrib.get("width"))
        h = _parse_float(elem.attrib.get("height"))
        return (x + 0.5 * w, y + 0.5 * h)
    if local_tag == "line":
        x1 = _parse_float(elem.attrib.get("x1"))
        y1 = _parse_float(elem.attrib.get("y1"))
        x2 = _parse_float(elem.attrib.get("x2"))
        y2 = _parse_float(elem.attrib.get("y2"))
        return (0.5 * (x1 + x2), 0.5 * (y1 + y2))
    if local_tag in ("polyline", "polygon"):
        pts = _parse_points(elem.attrib.get("points"))
        if not pts:
            return (0.0, 0.0)
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return (0.5 * (min(xs) + max(xs)), 0.5 * (min(ys) + max(ys)))
    if local_tag == "path":
        return _path_initial_point(elem.attrib.get("d", ""))
    return (0.0, 0.0)


def _infer_port_dir(px: float, py: float, w_cells: float, h_cells: float) -> str:
    half_w = 0.5 * float(CELL_PX) * w_cells
    half_h = 0.5 * float(CELL_PX) * h_cells
    candidates = (
        (abs(px - (-half_w)), "W"),
        (abs(px - half_w), "E"),
        (abs(py - (-half_h)), "N"),
        (abs(py - half_h), "S"),
    )
    return min(candidates, key=lambda item: item[0])[1]


def _ellipse_to_transformed_path(cx: float, cy: float, rx: float, ry: float, m: Matrix2D) -> str:
    k = 0.5522847498307936
    kx = rx * k
    ky = ry * k
    p0 = _apply_mat(m, cx + rx, cy)
    segments = (
        ((cx + rx, cy + ky), (cx + kx, cy + ry), (cx, cy + ry)),
        ((cx - kx, cy + ry), (cx - rx, cy + ky), (cx - rx, cy)),
        ((cx - rx, cy - ky), (cx - kx, cy - ry), (cx, cy - ry)),
        ((cx + kx, cy - ry), (cx + rx, cy - ky), (cx + rx, cy)),
    )
    parts = [f"M {_fmt_num(p0[0])} {_fmt_num(p0[1])}"]
    for c1, c2, end in segments:
        tc1 = _apply_mat(m, c1[0], c1[1])
        tc2 = _apply_mat(m, c2[0], c2[1])
        tend = _apply_mat(m, end[0], end[1])
        parts.append(
            f"C {_fmt_num(tc1[0])} {_fmt_num(tc1[1])} "
            f"{_fmt_num(tc2[0])} {_fmt_num(tc2[1])} "
            f"{_fmt_num(tend[0])} {_fmt_num(tend[1])}"
        )
    parts.append("Z")
    return " ".join(parts)


def _build_shape_primitive(
    elem: ET.Element,
    local_tag: str,
    m_total: Matrix2D,
    style: dict[str, str],
    preserve_svg_styles: bool,
) -> dict[str, Any] | None:
    orig_stroke = style.get("stroke")
    orig_fill = style.get("fill")
    stroke_width = _parse_float(style.get("stroke-width"), default=1.75)
    if stroke_width <= 0.0:
        stroke_width = 1.75
    raw_dash = style.get("stroke-dasharray")
    dasharray = None if not raw_dash or raw_dash.lower() == "none" else raw_dash

    if preserve_svg_styles:
        stroke = orig_stroke if orig_stroke is not None else "ink"
        fill = orig_fill if orig_fill is not None else "none"
    else:
        stroke = "ink"
        fill = "paper" if _is_white_fill(orig_fill) else "none"

    common: dict[str, Any] = {
        "stroke": stroke,
        "fill": fill,
        "stroke_width": stroke_width,
        "dasharray": dasharray,
        "non_scaling_stroke": True,
        "orig_stroke": orig_stroke,
        "orig_fill": orig_fill,
    }

    a, b, c, d_mat, _, _ = m_total
    axis_aligned = abs(b) < 1e-9 and abs(c) < 1e-9

    if local_tag == "line":
        p1 = _apply_mat(m_total, _parse_float(elem.attrib.get("x1")), _parse_float(elem.attrib.get("y1")))
        p2 = _apply_mat(m_total, _parse_float(elem.attrib.get("x2")), _parse_float(elem.attrib.get("y2")))
        return {"kind": "line", "x1": p1[0], "y1": p1[1], "x2": p2[0], "y2": p2[1], **common}

    if local_tag in ("polyline", "polygon"):
        pts = _parse_points(elem.attrib.get("points"))
        if not pts:
            return None
        tpts = [list(_apply_mat(m_total, px, py)) for px, py in pts]
        return {"kind": local_tag, "points": tpts, **common}

    if local_tag == "rect":
        x = _parse_float(elem.attrib.get("x"))
        y = _parse_float(elem.attrib.get("y"))
        w = _parse_float(elem.attrib.get("width"))
        h = _parse_float(elem.attrib.get("height"))
        if w <= 0.0 or h <= 0.0:
            return None
        if axis_aligned:
            p1 = _apply_mat(m_total, x, y)
            p2 = _apply_mat(m_total, x + w, y + h)
            rx0, rx1 = min(p1[0], p2[0]), max(p1[0], p2[0])
            ry0, ry1 = min(p1[1], p2[1]), max(p1[1], p2[1])
            return {
                "kind": "rect",
                "x": rx0,
                "y": ry0,
                "width": _clean_coord(rx1 - rx0),
                "height": _clean_coord(ry1 - ry0),
                **common,
            }
        corners = [
            list(_apply_mat(m_total, x, y)),
            list(_apply_mat(m_total, x + w, y)),
            list(_apply_mat(m_total, x + w, y + h)),
            list(_apply_mat(m_total, x, y + h)),
        ]
        return {"kind": "polygon", "points": corners, **common}

    if local_tag in ("circle", "ellipse"):
        cx = _parse_float(elem.attrib.get("cx"))
        cy = _parse_float(elem.attrib.get("cy"))
        if local_tag == "circle":
            rx = _parse_float(elem.attrib.get("r"))
            ry = rx
        else:
            rx = _parse_float(elem.attrib.get("rx"))
            ry = _parse_float(elem.attrib.get("ry"))
        if rx <= 0.0 or ry <= 0.0:
            return None
        if axis_aligned:
            tcx, tcy = _apply_mat(m_total, cx, cy)
            trx = _clean_coord(abs(a) * rx)
            try_ = _clean_coord(abs(d_mat) * ry)
            if local_tag == "circle" and abs(trx - try_) < 1e-6:
                return {"kind": "circle", "cx": tcx, "cy": tcy, "r": trx, **common}
            return {"kind": "ellipse", "cx": tcx, "cy": tcy, "rx": trx, "ry": try_, **common}
        return {"kind": "path", "d": _ellipse_to_transformed_path(cx, cy, rx, ry, m_total), **common}

    if local_tag == "path":
        raw_d = elem.attrib.get("d", "").strip()
        if not raw_d:
            return None
        td = _transform_path_d(raw_d, m_total)
        if not td:
            return None
        return {"kind": "path", "d": td, **common}

    return None


def _resolve_size_cells(root: ET.Element, sidecar: dict[str, Any], svg_path: Path) -> tuple[float, float]:
    if "size_cells" in sidecar:
        sc = sidecar["size_cells"]
        if (
            not isinstance(sc, (list, tuple))
            or len(sc) != 2
            or not _is_finite_num(sc[0])
            or not _is_finite_num(sc[1])
            or float(sc[0]) <= 0.0
            or float(sc[1]) <= 0.0
        ):
            raise SchemgridError(
                f"INVALID_CUSTOM_SVG: invalid sidecar size_cells for {svg_path}.",
                code="INVALID_CUSTOM_SVG",
                exit_code=2,
            )
        return (float(sc[0]), float(sc[1]))
    attr = root.attrib.get("data-size-cells")
    if attr:
        parts = [p for p in _WS_COMMA_RE.split(attr.strip()) if p]
        if len(parts) != 2:
            raise SchemgridError(
                f"INVALID_CUSTOM_SVG: invalid data-size-cells '{attr}' in {svg_path}.",
                code="INVALID_CUSTOM_SVG",
                exit_code=2,
            )
        try:
            w = float(parts[0])
            h = float(parts[1])
        except ValueError as exc:
            raise SchemgridError(
                f"INVALID_CUSTOM_SVG: non-numeric data-size-cells '{attr}' in {svg_path}.",
                code="INVALID_CUSTOM_SVG",
                exit_code=2,
            ) from exc
        if not math.isfinite(w) or not math.isfinite(h) or w <= 0.0 or h <= 0.0:
            raise SchemgridError(
                f"INVALID_CUSTOM_SVG: non-positive data-size-cells '{attr}' in {svg_path}.",
                code="INVALID_CUSTOM_SVG",
                exit_code=2,
            )
        return (w, h)
    return (1.0, 1.0)


def _resolve_viewbox(
    root: ET.Element,
    w_cells: float,
    h_cells: float,
    svg_path: Path,
) -> tuple[float, float, float, float]:
    vb_attr = root.attrib.get("viewBox")
    if vb_attr is not None:
        parts = [p for p in _WS_COMMA_RE.split(vb_attr.strip()) if p]
        if len(parts) != 4:
            raise SchemgridError(
                f"INVALID_CUSTOM_SVG: invalid viewBox '{vb_attr}' in {svg_path}.",
                code="INVALID_CUSTOM_SVG",
                exit_code=2,
            )
        try:
            vx, vy, vw, vh = (float(parts[0]), float(parts[1]), float(parts[2]), float(parts[3]))
        except ValueError as exc:
            raise SchemgridError(
                f"INVALID_CUSTOM_SVG: non-numeric viewBox '{vb_attr}' in {svg_path}.",
                code="INVALID_CUSTOM_SVG",
                exit_code=2,
            ) from exc
        if not all(math.isfinite(x) for x in (vx, vy, vw, vh)) or vw <= 0.0 or vh <= 0.0:
            raise SchemgridError(
                f"INVALID_CUSTOM_SVG: viewBox width and height must be > 0 in {svg_path}.",
                code="INVALID_CUSTOM_SVG",
                exit_code=2,
            )
        return (vx, vy, vw, vh)

    w_attr = _parse_float(root.attrib.get("width"), default=-1.0)
    h_attr = _parse_float(root.attrib.get("height"), default=-1.0)
    if w_attr > 0.0 and h_attr > 0.0:
        return (0.0, 0.0, w_attr, h_attr)

    return (0.0, 0.0, float(CELL_PX) * w_cells, float(CELL_PX) * h_cells)


def ingest_custom_svg(svg_path: Path | str, sidecar_path: Path | str | None = None) -> StencilDef:
    """Load and normalize a private user .svg stencil and optional .ports.json sidecar.

    Why not check <!DOCTYPE / <!ENTITY after ET.fromstring: Python's stdlib
    xml.etree.ElementTree expands internal XML entities during parsing, so
    raw-text regex screening must execute before ET.fromstring to block XXE
    and entity-expansion payloads.
    """
    path = Path(svg_path)
    root = parse_svg_xml(
        path,
        reject_bom=False,
        error_code="INVALID_CUSTOM_SVG",
        msg_prefix="INVALID_CUSTOM_SVG: ",
    )

    _validate_safe_tree(root, path)
    _strip_editor_metadata(root)

    sidecar: dict[str, Any] = {}
    resolved_sidecar = Path(sidecar_path) if sidecar_path is not None else path.with_suffix(".ports.json")
    if sidecar_path is not None or resolved_sidecar.is_file():
        sidecar = read_json_no_bom(
            resolved_sidecar,
            error_code="INVALID_CUSTOM_SVG",
            msg_prefix="INVALID_CUSTOM_SVG: ",
        )

    w_cells, h_cells = _resolve_size_cells(root, sidecar, path)
    vx, vy, vw, vh = _resolve_viewbox(root, w_cells, h_cells, path)

    sx = (float(CELL_PX) * w_cells) / vw
    tx = -vx * sx - 0.5 * float(CELL_PX) * w_cells
    sy = (float(CELL_PX) * h_cells) / vh
    ty = -vy * sy - 0.5 * float(CELL_PX) * h_cells
    m_norm: Matrix2D = (sx, 0.0, 0.0, sy, tx, ty)

    svg_preserve = root.attrib.get("data-preserve-styles", "").strip().lower() == "true"
    sidecar_preserve = bool(sidecar.get("preserve_svg_styles", False))
    preserve_svg_styles = svg_preserve or sidecar_preserve

    ports: dict[str, PortDef] = {}
    primitives: list[dict[str, Any]] = []

    def _walk(elem: ET.Element, parent_mat: Matrix2D, parent_style: dict[str, str]) -> None:
        _, local_raw = _ns_and_local(elem.tag)
        local = local_raw.lower()
        if local in _SKIP_SUBTREE_TAGS:
            return
        local_mat = mat_mul(parent_mat, parse_svg_transform(elem.attrib.get("transform")))
        m_total = mat_mul(m_norm, local_mat)
        style = _parse_style_map(elem, parent_style)

        elem_id = elem.attrib.get("id", "")
        if elem_id.startswith("port:"):
            pname = elem_id[5:].strip()
            if not pname:
                raise SchemgridError(
                    f"INVALID_CUSTOM_SVG: empty port name in id='port:' in {path}.",
                    code="INVALID_CUSTOM_SVG",
                    exit_code=2,
                )
            lx, ly = _local_element_center(elem, local)
            px, py = _apply_mat(m_total, lx, ly)
            raw_dir = elem.attrib.get("data-dir", "").strip().upper()
            pdir = raw_dir if raw_dir in _VALID_DIRS else _infer_port_dir(px, py, w_cells, h_cells)
            mk_raw = elem.attrib.get("data-mate-kind", "").strip()
            ms_raw = elem.attrib.get("data-mate-size", "").strip()
            opt_raw = elem.attrib.get("data-optional", "").strip().lower()
            ports[pname] = PortDef(
                name=pname,
                pos_px=(px, py),
                dir=pdir,
                mate_kind=mk_raw or None,
                mate_size=normalize_mate_size(ms_raw) if ms_raw else None,
                optional=(opt_raw == "true"),
            )
            return

        if local in _CONTAINER_TAGS:
            for child in elem:
                _walk(child, local_mat, style)
            return

        if local in _SHAPE_TAGS:
            prim = _build_shape_primitive(elem, local, m_total, style, preserve_svg_styles)
            if prim is not None:
                primitives.append(prim)

    _walk(root, IDENTITY_MATRIX, {})

    if "ports" in sidecar:
        sc_ports = sidecar["ports"]
        if not isinstance(sc_ports, dict):
            raise SchemgridError(
                f"INVALID_CUSTOM_SVG: sidecar 'ports' must be an object for {path}.",
                code="INVALID_CUSTOM_SVG",
                exit_code=2,
            )
        for pname, pcfg in sc_ports.items():
            if not isinstance(pname, str) or not pname.strip() or not isinstance(pcfg, dict):
                raise SchemgridError(
                    f"INVALID_CUSTOM_SVG: invalid sidecar port '{pname}' for {path}.",
                    code="INVALID_CUSTOM_SVG",
                    exit_code=2,
                )
            existing = ports.get(pname)
            if "pos" in pcfg:
                raw_pos = pcfg["pos"]
                if (
                    not isinstance(raw_pos, (list, tuple))
                    or len(raw_pos) != 2
                    or not _is_finite_num(raw_pos[0])
                    or not _is_finite_num(raw_pos[1])
                ):
                    raise SchemgridError(
                        f"INVALID_CUSTOM_SVG: invalid pos on sidecar port '{pname}' for {path}.",
                        code="INVALID_CUSTOM_SVG",
                        exit_code=2,
                    )
                pos_px = (_clean_coord(float(raw_pos[0])), _clean_coord(float(raw_pos[1])))
            elif existing is not None:
                pos_px = existing.pos_px
            else:
                raise SchemgridError(
                    f"INVALID_CUSTOM_SVG: sidecar port '{pname}' missing pos for {path}.",
                    code="INVALID_CUSTOM_SVG",
                    exit_code=2,
                )
            if "dir" in pcfg:
                pdir = pcfg["dir"]
                if pdir not in _VALID_DIRS:
                    raise SchemgridError(
                        f"INVALID_CUSTOM_SVG: invalid dir '{pdir}' on sidecar port '{pname}' for {path}.",
                        code="INVALID_CUSTOM_SVG",
                        exit_code=2,
                    )
            elif existing is not None:
                pdir = existing.dir
            else:
                pdir = _infer_port_dir(pos_px[0], pos_px[1], w_cells, h_cells)

            if "mate_kind" in pcfg:
                mk_val = pcfg["mate_kind"]
                mate_kind = mk_val if isinstance(mk_val, str) and mk_val.strip() else None
            else:
                mate_kind = existing.mate_kind if existing is not None else None

            if "mate_size" in pcfg:
                ms_val = pcfg["mate_size"]
                mate_size = (
                    normalize_mate_size(ms_val) if isinstance(ms_val, str) and ms_val.strip() else None
                )
            else:
                mate_size = existing.mate_size if existing is not None else None

            optional = (
                bool(pcfg["optional"])
                if "optional" in pcfg
                else (existing.optional if existing is not None else False)
            )
            ports[pname] = PortDef(
                name=pname,
                pos_px=pos_px,
                dir=pdir,
                mate_kind=mate_kind,
                mate_size=mate_size,
                optional=optional,
            )

    if not ports:
        half_w = _clean_coord(0.5 * float(CELL_PX) * w_cells)
        half_h = _clean_coord(0.5 * float(CELL_PX) * h_cells)
        ports = {
            "north": PortDef(name="north", pos_px=(0.0, -half_h), dir="N", optional=True),
            "south": PortDef(name="south", pos_px=(0.0, half_h), dir="S", optional=True),
            "east": PortDef(name="east", pos_px=(half_w, 0.0), dir="E", optional=True),
            "west": PortDef(name="west", pos_px=(-half_w, 0.0), dir="W", optional=True),
        }

    upright_glyphs: tuple[UprightGlyph, ...] = (
        parse_upright_glyphs(
            sidecar["upright_glyphs"],
            error_code="INVALID_CUSTOM_SVG",
            source_name=f"sidecar for {path}",
            coord_fn=_clean_coord,
            msg_prefix="INVALID_CUSTOM_SVG: ",
        )
        if "upright_glyphs" in sidecar
        else ()
    )

    stencil_id = str(sidecar.get("stencil_id") or path.stem)
    display_name = str(sidecar.get("display_name") or stencil_id.replace("_", " ").title())
    domain = str(sidecar.get("domain") or "custom")
    is_portal = bool(sidecar.get("is_portal", False))
    raw_slots = sidecar.get("slots", 4 if is_portal else 1)
    if isinstance(raw_slots, bool) or not isinstance(raw_slots, int) or raw_slots < 1:
        raise SchemgridError(
            f"INVALID_CUSTOM_SVG: invalid sidecar slots {raw_slots!r} for {path}.",
            code="INVALID_CUSTOM_SVG",
            exit_code=2,
        )
    slots = raw_slots

    return StencilDef(
        stencil_id=stencil_id,
        display_name=display_name,
        domain=domain,
        provenance="private",
        size_cells=(w_cells, h_cells),
        ports=ports,
        primitives=tuple(primitives),
        upright_glyphs=upright_glyphs,
        is_portal=is_portal,
        slots=slots,
        is_rail_flag=bool(sidecar.get("is_rail_flag", False)),
        has_body_text=bool(sidecar.get("has_body_text", False)),
        is_reducer=bool(sidecar.get("is_reducer", False)),
        preserve_svg_styles=preserve_svg_styles,
    )
