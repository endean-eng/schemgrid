"""Canonical .schematic.json schema validation, quantization, and atomic I/O."""

from __future__ import annotations

import json
import math
import os
import tempfile
from pathlib import Path
from typing import Any

from schemgrid.errors import Diagnostic, SchemgridError

CELL_PX: int = 40
SUBGRID_DIV: int = 4
TRACK_PX: int = CELL_PX // SUBGRID_DIV
DEFAULT_SCHEMA_VERSION: str = "0.1"

ROOT_KEY_ORDER: tuple[str, ...] = (
    "schema_version",
    "title",
    "note",
    "stencil_dirs",
    "symbol_legend",
    "title_block",
    "templates",
    "zones",
    "components",
    "nets",
)
TEMPLATE_KEY_ORDER: tuple[str, ...] = (
    "params",
    "exports",
    "components",
    "nets",
    "note",
)
ZONE_KEY_ORDER: tuple[str, ...] = (
    "label",
    "origin",
    "bounds",
    "padding",
    "border",
    "pinned",
    "dock",
    "arrange",
    "instances",
    "overrides",
    "note",
)
ARRANGE_KEY_ORDER: tuple[str, ...] = (
    "kind",
    "type",
    "flow",
    "at",
    "cols",
    "gap",
    "col_gap",
    "row_gap",
    "connect_style",
    "items",
    "note",
)
INSTANCE_KEY_ORDER: tuple[str, ...] = (
    "template",
    "at",
    "params",
    "note",
)
DOCK_KEY_ORDER: tuple[str, ...] = (
    "dir",
    "of_zone",
    "gap",
    "align_x",
    "align_y",
)
COMPONENT_KEY_ORDER: tuple[str, ...] = (
    "stencil",
    "zone",
    "pos",
    "place",
    "rot",
    "flip_x",
    "flip_y",
    "scale",
    "pins",
    "sides",
    "bind_net",
    "zone_edge",
    "label",
    "sublabel",
    "body_text",
    "size",
    "port_sizes",
    "part_no",
    "label_angle",
    "hide_label",
    "preserve_svg_styles",
    "pinned",
    "nc_ports",
    "note",
)
NET_KEY_ORDER: tuple[str, ...] = (
    "id",
    "from",
    "to",
    "pins",
    "style",
    "via",
    "waypoints",
    "label",
    "size",
    "cut_length",
    "corner_radius",
    "note",
)

_ROOT_KEYS = frozenset(ROOT_KEY_ORDER)
_TEMPLATE_KEYS = frozenset(TEMPLATE_KEY_ORDER)
_ZONE_KEYS = frozenset(ZONE_KEY_ORDER)
_ARRANGE_KEYS = frozenset(ARRANGE_KEY_ORDER)
_INSTANCE_KEYS = frozenset(INSTANCE_KEY_ORDER)
_DOCK_KEYS = frozenset(DOCK_KEY_ORDER)
_COMPONENT_KEYS = frozenset(COMPONENT_KEY_ORDER)
_NET_KEYS = frozenset(NET_KEY_ORDER)
_LEGEND_KEYS = frozenset(("enabled", "pos", "title", "exclude"))
_TITLE_BLOCK_KEYS = frozenset(
    (
        "style",
        "logo_stencil",
        "lines",
        "drawing_no",
        "rev",
        "date",
        "units",
        "sheet",
        "author",
        "org",
    )
)
_DOCK_DIRS = frozenset(
    ("above", "below", "left_of", "right_of", "N", "S", "E", "W", "north", "south", "east", "west")
)
_PLACE_DIRS = frozenset(("above", "below", "left_of", "right_of", "N", "S", "E", "W"))
_PLACE_SHORTHAND = ("above", "below", "left_of", "right_of")
_PLACE_KEYS = frozenset(("dir", "of", "above", "below", "left_of", "right_of", "gap", "dx", "dy"))
_ZONE_EDGES = frozenset(("N", "S", "E", "W", "north", "south", "east", "west"))
_ARRANGE_MODES = frozenset(("vstack", "hstack", "grid_flow"))
_CONNECT_STYLES = frozenset(("THREAD_GAP", "THREAD_JOINT"))
_BORDERS = frozenset(("dashed", "solid", "none"))
_ROTS = frozenset((0, 90, 180, 270))
_SIDES = frozenset(("single", "dual"))
_LEGEND_POS = frozenset(("top_left", "top_right"))
_TITLE_BLOCK_STYLES = frozenset(("iso_frame", "minimal"))
_ALIGN_X_STRS = frozenset(("left", "center", "right"))
_ALIGN_Y_STRS = frozenset(("top", "center", "bottom"))


def _is_num(v: Any) -> bool:
    # Why not isinstance(v, (int, float)) alone: bool subclasses int in Python.
    return not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v)


def _is_int(v: Any) -> bool:
    # Exclude bool because True/False are ints and would pass rot/pins checks.
    return not isinstance(v, bool) and isinstance(v, int)


def _is_nonempty_str(v: Any) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _is_tpl_placeholder(v: Any) -> bool:
    return isinstance(v, str) and len(v) >= 3 and v.startswith("{") and v.endswith("}")


def _is_num_pair(v: Any) -> bool:
    return isinstance(v, (list, tuple)) and len(v) == 2 and _is_num(v[0]) and _is_num(v[1])


def coord_to_subgrid(val: float) -> int:
    """Convert a coarse grid coordinate into an integer sub-grid track index.

    Rejects booleans and non-finite floats so invalid schema values fail fast.
    """
    # Why not isinstance(val, (int, float)) alone: bool subclasses int in Python.
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        raise ValueError(f"Expected finite numeric coordinate, got {val!r}")
    return int(round(float(val) * SUBGRID_DIV))


def snap_coord(val: float) -> float:
    """Snap a coordinate to the nearest 0.25-cell sub-grid increment.

    Normalizes -0.0 to +0.0 to keep canonical JSON serialization deterministic.
    """
    u = coord_to_subgrid(val)
    return 0.0 if u == 0 else u / SUBGRID_DIV


def load_spec(path: Path | str) -> dict[str, Any]:
    """Load and decode a UTF-8 No-BOM .schematic.json file into a dict."""
    p = Path(path)
    try:
        raw = p.read_bytes()
    except OSError as exc:
        raise SchemgridError(f"Failed to read {p}: {exc}", code="IO_ERROR", exit_code=2) from exc
    if raw.startswith(b"\xef\xbb\xbf"):
        raise SchemgridError(
            f"UTF-8 BOM is forbidden in {p}",
            code="UTF8_BOM_ERROR",
            exit_code=2,
        )
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SchemgridError(
            f"Failed to parse JSON in {p}: {exc}",
            code="JSON_PARSE_ERROR",
            exit_code=2,
        ) from exc
    if not isinstance(data, dict):
        raise SchemgridError(
            f"Root JSON value in {p} must be an object",
            code="SCHEMA_INVALID",
            exit_code=2,
        )
    if "schema_version" not in data:
        data["schema_version"] = DEFAULT_SCHEMA_VERSION
    return data


def _check_unknown_keys(
    obj: dict[str, Any],
    allowed: frozenset[str],
    target_id: str | None,
    context: str,
    diags: list[Diagnostic],
) -> None:
    for key in sorted(k for k in obj if k not in allowed):
        diags.append(
            Diagnostic(
                code="SCHEMA_UNKNOWN_KEY",
                severity="ERROR",
                message=f"Unknown key '{key}' in {context}.",
                target_id=target_id,
            )
        )


def _err(diags: list[Diagnostic], message: str, target_id: str | None = None) -> None:
    diags.append(
        Diagnostic(
            code="SCHEMA_INVALID",
            severity="ERROR",
            message=message,
            target_id=target_id,
        )
    )


def _validate_component(
    comp_id: str,
    comp: Any,
    diags: list[Diagnostic],
    *,
    require_stencil: bool = True,
    allow_placeholders: bool = False,
    known_zones: set[str] | None = None,
    context: str = "components",
) -> None:
    if not isinstance(comp, dict):
        _err(diags, f"{context}.{comp_id} must be an object.", target_id=comp_id)
        return
    _check_unknown_keys(comp, _COMPONENT_KEYS, comp_id, f"{context}.{comp_id}", diags)

    if require_stencil:
        if not _is_nonempty_str(comp.get("stencil")):
            _err(diags, f"{context}.{comp_id}.stencil must be a non-empty string.", target_id=comp_id)
    elif "stencil" in comp and not _is_nonempty_str(comp["stencil"]):
        _err(diags, f"{context}.{comp_id}.stencil must be a non-empty string.", target_id=comp_id)

    if "zone" in comp:
        z = comp["zone"]
        if not _is_nonempty_str(z):
            _err(diags, f"{context}.{comp_id}.zone must be a non-empty string.", target_id=comp_id)
        elif known_zones is not None and z != "__ROOT__" and z not in known_zones:
            _err(
                diags,
                f"{context}.{comp_id}.zone references unknown zone '{z}'.",
                target_id=comp_id,
            )

    if "pos" in comp and not _is_num_pair(comp["pos"]):
        _err(diags, f"{context}.{comp_id}.pos must be a 2-number sequence [x, y].", target_id=comp_id)

    if "place" in comp:
        place = comp["place"]
        if not isinstance(place, dict):
            _err(diags, f"{context}.{comp_id}.place must be an object.", target_id=comp_id)
        else:
            _check_unknown_keys(place, _PLACE_KEYS, comp_id, f"{context}.{comp_id}.place", diags)
            short_keys = [k for k in _PLACE_SHORTHAND if k in place]
            has_dir_of = "dir" in place or "of" in place
            if has_dir_of and short_keys:
                _err(
                    diags,
                    f"{context}.{comp_id}.place cannot mix 'dir'/'of' with shorthand direction keys.",
                    target_id=comp_id,
                )
            elif has_dir_of:
                if place.get("dir") not in _PLACE_DIRS:
                    _err(
                        diags,
                        f"{context}.{comp_id}.place.dir must be one of {sorted(_PLACE_DIRS)}.",
                        target_id=comp_id,
                    )
                if not _is_nonempty_str(place.get("of")):
                    _err(
                        diags,
                        f"{context}.{comp_id}.place.of must be a non-empty string.",
                        target_id=comp_id,
                    )
            else:
                if len(short_keys) != 1:
                    _err(
                        diags,
                        f"{context}.{comp_id}.place must specify 'dir'+'of' or exactly one shorthand direction key.",
                        target_id=comp_id,
                    )
                elif not _is_nonempty_str(place[short_keys[0]]):
                    _err(
                        diags,
                        f"{context}.{comp_id}.place.{short_keys[0]} must be a non-empty string.",
                        target_id=comp_id,
                    )
            for num_k in ("gap", "dx", "dy"):
                if num_k in place and not _is_num(place[num_k]):
                    _err(
                        diags,
                        f"{context}.{comp_id}.place.{num_k} must be a finite number.",
                        target_id=comp_id,
                    )

    if "rot" in comp:
        rot = comp["rot"]
        if not ((allow_placeholders and _is_tpl_placeholder(rot)) or (_is_int(rot) and rot in _ROTS)):
            _err(
                diags,
                f"{context}.{comp_id}.rot must be one of 0, 90, 180, 270.",
                target_id=comp_id,
            )

    for bk in ("flip_x", "flip_y", "hide_label", "preserve_svg_styles", "pinned"):
        if bk in comp:
            bv = comp[bk]
            allow_ph = allow_placeholders and bk in ("flip_x", "flip_y", "hide_label")
            if not (isinstance(bv, bool) or (allow_ph and _is_tpl_placeholder(bv))):
                _err(diags, f"{context}.{comp_id}.{bk} must be a boolean.", target_id=comp_id)

    if "scale" in comp:
        sc = comp["scale"]
        if not ((allow_placeholders and _is_tpl_placeholder(sc)) or (_is_num(sc) and float(sc) > 0.0)):
            _err(diags, f"{context}.{comp_id}.scale must be a finite number > 0.", target_id=comp_id)

    if "pins" in comp:
        pins = comp["pins"]
        valid_pins = (
            (allow_placeholders and _is_tpl_placeholder(pins))
            or (_is_int(pins) and 1 <= pins <= 48)
            or (isinstance(pins, list) and len(pins) > 0 and all(_is_nonempty_str(p) for p in pins))
        )
        if not valid_pins:
            _err(
                diags,
                f"{context}.{comp_id}.pins must be an int in [1, 48] or a non-empty list of strings.",
                target_id=comp_id,
            )

    if "sides" in comp and comp["sides"] not in _SIDES:
        _err(diags, f"{context}.{comp_id}.sides must be 'single' or 'dual'.", target_id=comp_id)

    for sk in ("bind_net", "label", "sublabel", "body_text", "size", "part_no", "note"):
        if sk in comp and not isinstance(comp[sk], str):
            _err(diags, f"{context}.{comp_id}.{sk} must be a string.", target_id=comp_id)

    if "zone_edge" in comp and comp["zone_edge"] not in _ZONE_EDGES:
        _err(
            diags,
            f"{context}.{comp_id}.zone_edge must be a cardinal direction.",
            target_id=comp_id,
        )

    if "port_sizes" in comp:
        ps = comp["port_sizes"]
        if not isinstance(ps, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in ps.items()
        ):
            _err(
                diags,
                f"{context}.{comp_id}.port_sizes must be a mapping of string keys to string values.",
                target_id=comp_id,
            )

    if "label_angle" in comp:
        la = comp["label_angle"]
        valid_la = (allow_placeholders and _is_tpl_placeholder(la)) or (
            _is_num(la) and -75.0 <= float(la) <= 75.0
        )
        if not valid_la:
            _err(
                diags,
                f"{context}.{comp_id}.label_angle must be a finite number in [-75.0, 75.0].",
                target_id=comp_id,
            )

    if "nc_ports" in comp:
        ncp = comp["nc_ports"]
        if not isinstance(ncp, list) or not all(isinstance(p, str) for p in ncp):
            _err(
                diags,
                f"{context}.{comp_id}.nc_ports must be a list of strings.",
                target_id=comp_id,
            )


def _validate_net(net: Any, idx: int, diags: list[Diagnostic], context: str = "nets") -> None:
    target = net.get("id") if isinstance(net, dict) and isinstance(net.get("id"), str) else f"{context}[{idx}]"
    if not isinstance(net, dict):
        _err(diags, f"{context}[{idx}] must be an object.", target_id=target)
        return
    _check_unknown_keys(net, _NET_KEYS, target, f"{context}[{idx}]", diags)

    has_from_to = "from" in net or "to" in net
    has_pins = "pins" in net
    if has_from_to and has_pins:
        _err(diags, f"{context}[{idx}] cannot specify both 'from'/'to' and 'pins'.", target_id=target)
    elif has_from_to:
        if not _is_nonempty_str(net.get("from")):
            _err(diags, f"{context}[{idx}].from must be a non-empty string.", target_id=target)
        if not _is_nonempty_str(net.get("to")):
            _err(diags, f"{context}[{idx}].to must be a non-empty string.", target_id=target)
    elif has_pins:
        pins = net["pins"]
        if not isinstance(pins, list) or len(pins) < 2 or not all(_is_nonempty_str(p) for p in pins):
            _err(
                diags,
                f"{context}[{idx}].pins must be a list of at least 2 non-empty pin strings.",
                target_id=target,
            )
    else:
        _err(diags, f"{context}[{idx}] must specify 'from'+'to' or 'pins'.", target_id=target)

    if "via" in net:
        via = net["via"]
        if not isinstance(via, list) or not all(_is_nonempty_str(v) for v in via):
            _err(diags, f"{context}[{idx}].via must be a list of non-empty strings.", target_id=target)

    if "waypoints" in net:
        wps = net["waypoints"]
        if not isinstance(wps, list) or not all(_is_num_pair(wp) for wp in wps):
            _err(
                diags,
                f"{context}[{idx}].waypoints must be a list of [x, y] number pairs.",
                target_id=target,
            )

    if "corner_radius" in net:
        cr = net["corner_radius"]
        if not _is_num(cr) or float(cr) < 0.0:
            _err(
                diags,
                f"{context}[{idx}].corner_radius must be a finite number >= 0.0.",
                target_id=target,
            )

    for sk in ("id", "style", "label", "size", "cut_length", "note"):
        if sk in net and not isinstance(net[sk], str):
            _err(diags, f"{context}[{idx}].{sk} must be a string.", target_id=target)


def _validate_align(val: Any, allowed_strs: frozenset[str], field: str, target_id: str, diags: list[Diagnostic]) -> None:
    if isinstance(val, str):
        if val not in allowed_strs:
            _err(diags, f"{field} must be one of {sorted(allowed_strs)} or {{'my', 'with'}}.", target_id=target_id)
    elif isinstance(val, dict):
        if set(val.keys()) != {"my", "with"} or not _is_nonempty_str(val.get("my")) or not _is_nonempty_str(val.get("with")):
            _err(
                diags,
                f"{field} object must contain non-empty string keys 'my' and 'with'.",
                target_id=target_id,
            )
    else:
        _err(diags, f"{field} must be a string or {{'my', 'with'}} object.", target_id=target_id)


def validate_spec(spec: dict[str, Any]) -> list[Diagnostic]:
    """Validate a schematic spec dict and return all schema diagnostics."""
    diags: list[Diagnostic] = []
    if not isinstance(spec, dict):
        _err(diags, "Spec root must be a JSON object.")
        return diags

    _check_unknown_keys(spec, _ROOT_KEYS, None, "root", diags)

    if "schema_version" in spec and not _is_nonempty_str(spec["schema_version"]):
        _err(diags, "schema_version must be a non-empty string.", target_id="schema_version")

    if not _is_nonempty_str(spec.get("title")):
        _err(diags, "title is required and must be a non-empty string.", target_id="title")

    if "note" in spec and not isinstance(spec["note"], str):
        _err(diags, "note must be a string.", target_id="note")

    if "stencil_dirs" in spec:
        sd = spec["stencil_dirs"]
        if not isinstance(sd, list) or not all(_is_nonempty_str(p) for p in sd):
            _err(diags, "stencil_dirs must be a list of non-empty strings.", target_id="stencil_dirs")

    if "symbol_legend" in spec:
        sl = spec["symbol_legend"]
        if not isinstance(sl, dict):
            _err(diags, "symbol_legend must be an object.", target_id="symbol_legend")
        else:
            _check_unknown_keys(sl, _LEGEND_KEYS, "symbol_legend", "symbol_legend", diags)
            if "enabled" in sl and not isinstance(sl["enabled"], bool):
                _err(diags, "symbol_legend.enabled must be a boolean.", target_id="symbol_legend")
            if "pos" in sl:
                pos = sl["pos"]
                if not ((isinstance(pos, str) and pos in _LEGEND_POS) or _is_num_pair(pos)):
                    _err(
                        diags,
                        "symbol_legend.pos must be 'top_left', 'top_right', or [X, Y].",
                        target_id="symbol_legend",
                    )
            if "title" in sl and not isinstance(sl["title"], str):
                _err(diags, "symbol_legend.title must be a string.", target_id="symbol_legend")
            if "exclude" in sl:
                ex = sl["exclude"]
                if not isinstance(ex, list) or not all(isinstance(s, str) for s in ex):
                    _err(diags, "symbol_legend.exclude must be a list of strings.", target_id="symbol_legend")

    if "title_block" in spec:
        tb = spec["title_block"]
        if not isinstance(tb, dict):
            _err(diags, "title_block must be an object.", target_id="title_block")
        else:
            _check_unknown_keys(tb, _TITLE_BLOCK_KEYS, "title_block", "title_block", diags)
            if "style" in tb and tb["style"] not in _TITLE_BLOCK_STYLES:
                _err(diags, "title_block.style must be 'iso_frame' or 'minimal'.", target_id="title_block")
            if "lines" in tb:
                lines = tb["lines"]
                if not isinstance(lines, list) or not all(isinstance(s, str) for s in lines):
                    _err(diags, "title_block.lines must be a list of strings.", target_id="title_block")
            for sk in ("logo_stencil", "drawing_no", "rev", "date", "units", "sheet", "author", "org"):
                if sk in tb and not isinstance(tb[sk], str):
                    _err(diags, f"title_block.{sk} must be a string.", target_id="title_block")

    template_ids: set[str] = set()
    if "templates" in spec:
        templates = spec["templates"]
        if not isinstance(templates, dict):
            _err(diags, "templates must be an object.", target_id="templates")
        else:
            template_ids = set(templates.keys())
            for tpl_id, tpl in templates.items():
                if not isinstance(tpl, dict):
                    _err(diags, f"templates.{tpl_id} must be an object.", target_id=tpl_id)
                    continue
                _check_unknown_keys(tpl, _TEMPLATE_KEYS, tpl_id, f"templates.{tpl_id}", diags)
                if "params" in tpl and not isinstance(tpl["params"], dict):
                    _err(diags, f"templates.{tpl_id}.params must be an object.", target_id=tpl_id)
                if "note" in tpl and not isinstance(tpl["note"], str):
                    _err(diags, f"templates.{tpl_id}.note must be a string.", target_id=tpl_id)
                tpl_comp_ids: set[str] = set()
                if "components" in tpl:
                    tcomps = tpl["components"]
                    if not isinstance(tcomps, dict):
                        _err(diags, f"templates.{tpl_id}.components must be an object.", target_id=tpl_id)
                    else:
                        tpl_comp_ids = set(tcomps.keys())
                        for cid, cval in tcomps.items():
                            _validate_component(
                                cid,
                                cval,
                                diags,
                                require_stencil=True,
                                allow_placeholders=True,
                                known_zones=None,
                                context=f"templates.{tpl_id}.components",
                            )
                if "nets" in tpl:
                    tnets = tpl["nets"]
                    if not isinstance(tnets, list):
                        _err(diags, f"templates.{tpl_id}.nets must be a list.", target_id=tpl_id)
                    else:
                        for nidx, nval in enumerate(tnets):
                            _validate_net(nval, nidx, diags, context=f"templates.{tpl_id}.nets")
                if "exports" in tpl:
                    texp = tpl["exports"]
                    if not isinstance(texp, dict):
                        _err(diags, f"templates.{tpl_id}.exports must be an object.", target_id=tpl_id)
                    else:
                        for alias, target_ref in texp.items():
                            if not _is_nonempty_str(alias) or not _is_nonempty_str(target_ref) or "." not in target_ref:
                                _err(
                                    diags,
                                    f"templates.{tpl_id}.exports.{alias} must map to '<CHILD_ID>.<PORT>'.",
                                    target_id=tpl_id,
                                )
                                continue
                            child_ref, port_ref = target_ref.split(".", 1)
                            if not child_ref or not port_ref or child_ref not in tpl_comp_ids:
                                _err(
                                    diags,
                                    f"templates.{tpl_id}.exports.{alias} references unknown template child '{child_ref}'.",
                                    target_id=tpl_id,
                                )

    zone_ids: set[str] = set()
    if "zones" in spec:
        zones = spec["zones"]
        if not isinstance(zones, dict):
            _err(diags, "zones must be an object.", target_id="zones")
        else:
            zone_ids = set(zones.keys())
            for zid, zcfg in zones.items():
                if not isinstance(zcfg, dict):
                    _err(diags, f"zones.{zid} must be an object.", target_id=zid)
                    continue
                _check_unknown_keys(zcfg, _ZONE_KEYS, zid, f"zones.{zid}", diags)
                for sk in ("label", "note"):
                    if sk in zcfg and not isinstance(zcfg[sk], str):
                        _err(diags, f"zones.{zid}.{sk} must be a string.", target_id=zid)
                if "origin" in zcfg and not _is_num_pair(zcfg["origin"]):
                    _err(diags, f"zones.{zid}.origin must be a 2-number sequence [X, Y].", target_id=zid)
                if "bounds" in zcfg:
                    b = zcfg["bounds"]
                    valid_b = (
                        isinstance(b, (list, tuple))
                        and len(b) == 4
                        and all(_is_num(x) for x in b)
                        and float(b[2]) > 0.0
                        and float(b[3]) > 0.0
                    )
                    if not valid_b:
                        _err(
                            diags,
                            f"zones.{zid}.bounds must be [x0, y0, w, h] with w > 0 and h > 0.",
                            target_id=zid,
                        )
                if "padding" in zcfg:
                    pad = zcfg["padding"]
                    if not _is_num(pad) or float(pad) < 0.0:
                        _err(diags, f"zones.{zid}.padding must be a finite number >= 0.0.", target_id=zid)
                if "border" in zcfg and zcfg["border"] not in _BORDERS:
                    _err(diags, f"zones.{zid}.border must be 'dashed', 'solid', or 'none'.", target_id=zid)
                if "pinned" in zcfg and not isinstance(zcfg["pinned"], bool):
                    _err(diags, f"zones.{zid}.pinned must be a boolean.", target_id=zid)
                if "dock" in zcfg:
                    dock = zcfg["dock"]
                    if not isinstance(dock, dict):
                        _err(diags, f"zones.{zid}.dock must be an object.", target_id=zid)
                    else:
                        _check_unknown_keys(dock, _DOCK_KEYS, zid, f"zones.{zid}.dock", diags)
                        if dock.get("dir") not in _DOCK_DIRS:
                            _err(
                                diags,
                                f"zones.{zid}.dock.dir must be a valid dock direction.",
                                target_id=zid,
                            )
                        if not _is_nonempty_str(dock.get("of_zone")):
                            _err(
                                diags,
                                f"zones.{zid}.dock.of_zone must be a non-empty string.",
                                target_id=zid,
                            )
                        if "gap" in dock and (not _is_num(dock["gap"]) or float(dock["gap"]) < 0.0):
                            _err(diags, f"zones.{zid}.dock.gap must be a finite number >= 0.0.", target_id=zid)
                        if "align_x" in dock:
                            _validate_align(dock["align_x"], _ALIGN_X_STRS, f"zones.{zid}.dock.align_x", zid, diags)
                        if "align_y" in dock:
                            _validate_align(dock["align_y"], _ALIGN_Y_STRS, f"zones.{zid}.dock.align_y", zid, diags)
                if "arrange" in zcfg:
                    arr = zcfg["arrange"]
                    if not isinstance(arr, list):
                        _err(diags, f"zones.{zid}.arrange must be a list.", target_id=zid)
                    else:
                        for aidx, rule in enumerate(arr):
                            if not isinstance(rule, dict):
                                _err(diags, f"zones.{zid}.arrange[{aidx}] must be an object.", target_id=zid)
                                continue
                            _check_unknown_keys(rule, _ARRANGE_KEYS, zid, f"zones.{zid}.arrange[{aidx}]", diags)
                            mode = (
                                rule["kind"]
                                if "kind" in rule
                                else (rule["type"] if "type" in rule else rule.get("flow"))
                            )
                            if mode not in _ARRANGE_MODES:
                                _err(
                                    diags,
                                    f"zones.{zid}.arrange[{aidx}] must declare kind/type/flow in {{'vstack', 'hstack', 'grid_flow'}}.",
                                    target_id=zid,
                                )
                            items = rule.get("items")
                            if not isinstance(items, list) or len(items) == 0 or not all(_is_nonempty_str(i) for i in items):
                                _err(
                                    diags,
                                    f"zones.{zid}.arrange[{aidx}].items must be a non-empty list of strings.",
                                    target_id=zid,
                                )
                            if "at" in rule and not _is_num_pair(rule["at"]):
                                _err(
                                    diags,
                                    f"zones.{zid}.arrange[{aidx}].at must be a 2-number sequence [x, y].",
                                    target_id=zid,
                                )
                            if "cols" in rule and (not _is_int(rule["cols"]) or rule["cols"] < 1):
                                _err(
                                    diags,
                                    f"zones.{zid}.arrange[{aidx}].cols must be an integer >= 1.",
                                    target_id=zid,
                                )
                            # Why not < 0.5 here: validate_spec enforces >= 0.5 while layout.py::resolve_layout relaxes THREAD_GAP/THREAD_JOINT to 0.0.
                            for gk in ("gap", "col_gap", "row_gap"):
                                if gk in rule and (not _is_num(rule[gk]) or float(rule[gk]) < 0.5):
                                    _err(
                                        diags,
                                        f"zones.{zid}.arrange[{aidx}].{gk} must be a finite number >= 0.5.",
                                        target_id=zid,
                                    )
                            if "connect_style" in rule:
                                cs = rule["connect_style"]
                                if cs not in _CONNECT_STYLES:
                                    _err(
                                        diags,
                                        f"zones.{zid}.arrange[{aidx}].connect_style must be 'THREAD_GAP' or 'THREAD_JOINT'.",
                                        target_id=zid,
                                    )
                                elif mode == "grid_flow":
                                    _err(
                                        diags,
                                        f"zones.{zid}.arrange[{aidx}].connect_style is not allowed on 'grid_flow'.",
                                        target_id=zid,
                                    )
                            if "note" in rule and not isinstance(rule["note"], str):
                                _err(diags, f"zones.{zid}.arrange[{aidx}].note must be a string.", target_id=zid)
                if "instances" in zcfg:
                    insts = zcfg["instances"]
                    if not isinstance(insts, dict):
                        _err(diags, f"zones.{zid}.instances must be an object.", target_id=zid)
                    else:
                        for iid, icfg in insts.items():
                            if not isinstance(icfg, dict):
                                _err(diags, f"zones.{zid}.instances.{iid} must be an object.", target_id=iid)
                                continue
                            _check_unknown_keys(icfg, _INSTANCE_KEYS, iid, f"zones.{zid}.instances.{iid}", diags)
                            tname = icfg.get("template")
                            if not _is_nonempty_str(tname) or tname not in template_ids:
                                _err(
                                    diags,
                                    f"zones.{zid}.instances.{iid}.template must reference a declared template.",
                                    target_id=iid,
                                )
                            if "params" in icfg and not isinstance(icfg["params"], dict):
                                _err(diags, f"zones.{zid}.instances.{iid}.params must be an object.", target_id=iid)
                            if "at" in icfg and not _is_num_pair(icfg["at"]):
                                _err(
                                    diags,
                                    f"zones.{zid}.instances.{iid}.at must be a 2-number sequence [x, y].",
                                    target_id=iid,
                                )
                            if "note" in icfg and not isinstance(icfg["note"], str):
                                _err(diags, f"zones.{zid}.instances.{iid}.note must be a string.", target_id=iid)
                if "overrides" in zcfg:
                    ovrs = zcfg["overrides"]
                    if not isinstance(ovrs, dict):
                        _err(diags, f"zones.{zid}.overrides must be an object.", target_id=zid)
                    else:
                        for oid, ocfg in ovrs.items():
                            _validate_component(
                                oid,
                                ocfg,
                                diags,
                                require_stencil=False,
                                allow_placeholders=False,
                                known_zones=zone_ids,
                                context=f"zones.{zid}.overrides",
                            )

    if "components" in spec:
        comps = spec["components"]
        if not isinstance(comps, dict):
            _err(diags, "components must be an object.", target_id="components")
        else:
            for cid, cval in comps.items():
                _validate_component(
                    cid,
                    cval,
                    diags,
                    require_stencil=True,
                    allow_placeholders=False,
                    known_zones=zone_ids,
                    context="components",
                )

    if "nets" in spec:
        nets = spec["nets"]
        if not isinstance(nets, list):
            _err(diags, "nets must be a list.", target_id="nets")
        else:
            for nidx, nval in enumerate(nets):
                _validate_net(nval, nidx, diags, context="nets")

    return diags


def _order_dict(d: dict[str, Any], key_order: tuple[str, ...]) -> dict[str, Any]:
    ordered: dict[str, Any] = {}
    for k in key_order:
        if k in d:
            ordered[k] = d[k]
    for k in sorted(k for k in d if k not in ordered):
        ordered[k] = d[k]
    return ordered


def _dumps_inline(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(", ", ": "))


def _dumps_key(key: str) -> str:
    return json.dumps(key, ensure_ascii=False)


def _format_single_line_dict_map(
    mapping: dict[str, Any],
    item_key_order: tuple[str, ...],
    indent: int,
) -> str:
    if not mapping:
        return "{}"
    pad = " " * (indent + 2)
    close_pad = " " * indent
    lines = ["{"]
    items = list(mapping.items())
    for idx, (k, v) in enumerate(items):
        comma = "," if idx < len(items) - 1 else ""
        val_obj = _order_dict(v, item_key_order) if isinstance(v, dict) else v
        lines.append(f"{pad}{_dumps_key(k)}: {_dumps_inline(val_obj)}{comma}")
    lines.append(f"{close_pad}}}")
    return "\n".join(lines)


def _format_single_line_list(
    seq: list[Any],
    item_key_order: tuple[str, ...],
    indent: int,
) -> str:
    if not seq:
        return "[]"
    pad = " " * (indent + 2)
    close_pad = " " * indent
    lines = ["["]
    for idx, item in enumerate(seq):
        comma = "," if idx < len(seq) - 1 else ""
        val_obj = _order_dict(item, item_key_order) if isinstance(item, dict) else item
        lines.append(f"{pad}{_dumps_inline(val_obj)}{comma}")
    lines.append(f"{close_pad}]")
    return "\n".join(lines)


def _format_generic_dict(mapping: dict[str, Any], indent: int) -> str:
    if not mapping:
        return "{}"
    pad = " " * (indent + 2)
    close_pad = " " * indent
    lines = ["{"]
    items = list(mapping.items())
    for idx, (k, v) in enumerate(items):
        comma = "," if idx < len(items) - 1 else ""
        lines.append(f"{pad}{_dumps_key(k)}: {_dumps_inline(v)}{comma}")
    lines.append(f"{close_pad}}}")
    return "\n".join(lines)


def _format_template(tpl: dict[str, Any], indent: int) -> str:
    ordered = _order_dict(tpl, TEMPLATE_KEY_ORDER)
    if not ordered:
        return "{}"
    pad = " " * (indent + 2)
    close_pad = " " * indent
    lines = ["{"]
    items = list(ordered.items())
    for idx, (k, v) in enumerate(items):
        comma = "," if idx < len(items) - 1 else ""
        if k == "components" and isinstance(v, dict):
            rendered = _format_single_line_dict_map(v, COMPONENT_KEY_ORDER, indent + 2)
        elif k == "nets" and isinstance(v, list):
            rendered = _format_single_line_list(v, NET_KEY_ORDER, indent + 2)
        elif k in ("params", "exports") and isinstance(v, dict):
            rendered = _format_generic_dict(v, indent + 2)
        else:
            rendered = _dumps_inline(v)
        lines.append(f"{pad}{_dumps_key(k)}: {rendered}{comma}")
    lines.append(f"{close_pad}}}")
    return "\n".join(lines)


def _format_zone(zone: dict[str, Any], indent: int) -> str:
    ordered = _order_dict(zone, ZONE_KEY_ORDER)
    if not ordered:
        return "{}"
    pad = " " * (indent + 2)
    close_pad = " " * indent
    lines = ["{"]
    items = list(ordered.items())
    for idx, (k, v) in enumerate(items):
        comma = "," if idx < len(items) - 1 else ""
        if k == "dock" and isinstance(v, dict):
            rendered = _dumps_inline(_order_dict(v, DOCK_KEY_ORDER))
        elif k == "arrange" and isinstance(v, list):
            rendered = _format_single_line_list(v, ARRANGE_KEY_ORDER, indent + 2)
        elif k == "instances" and isinstance(v, dict):
            rendered = _format_single_line_dict_map(v, INSTANCE_KEY_ORDER, indent + 2)
        elif k == "overrides" and isinstance(v, dict):
            rendered = _format_single_line_dict_map(v, COMPONENT_KEY_ORDER, indent + 2)
        else:
            rendered = _dumps_inline(v)
        lines.append(f"{pad}{_dumps_key(k)}: {rendered}{comma}")
    lines.append(f"{close_pad}}}")
    return "\n".join(lines)


def dumps_canonical_spec(spec: dict[str, Any]) -> str:
    """Serialize a schematic spec into deterministic single-line-record JSON.

    Normalizes line endings to LF so git diffs stay minimal across platforms.
    """
    ordered = _order_dict(spec, ROOT_KEY_ORDER)
    if not ordered:
        return "{}\n"
    lines = ["{"]
    items = list(ordered.items())
    for idx, (k, v) in enumerate(items):
        comma = "," if idx < len(items) - 1 else ""
        if k == "templates" and isinstance(v, dict):
            if not v:
                rendered = "{}"
            else:
                tlines = ["{"]
                titems = list(v.items())
                for tidx, (tk, tv) in enumerate(titems):
                    tcomma = "," if tidx < len(titems) - 1 else ""
                    tr = _format_template(tv, 4) if isinstance(tv, dict) else _dumps_inline(tv)
                    tlines.append(f"    {_dumps_key(tk)}: {tr}{tcomma}")
                tlines.append("  }")
                rendered = "\n".join(tlines)
        elif k == "zones" and isinstance(v, dict):
            if not v:
                rendered = "{}"
            else:
                zlines = ["{"]
                zitems = list(v.items())
                for zidx, (zk, zv) in enumerate(zitems):
                    zcomma = "," if zidx < len(zitems) - 1 else ""
                    zr = _format_zone(zv, 4) if isinstance(zv, dict) else _dumps_inline(zv)
                    zlines.append(f"    {_dumps_key(zk)}: {zr}{zcomma}")
                zlines.append("  }")
                rendered = "\n".join(zlines)
        elif k == "components" and isinstance(v, dict):
            rendered = _format_single_line_dict_map(v, COMPONENT_KEY_ORDER, 2)
        elif k == "nets" and isinstance(v, list):
            rendered = _format_single_line_list(v, NET_KEY_ORDER, 2)
        elif k in ("symbol_legend", "title_block") and isinstance(v, dict):
            rendered = _format_generic_dict(v, 2)
        else:
            rendered = _dumps_inline(v)
        lines.append(f"  {_dumps_key(k)}: {rendered}{comma}")
    lines.append("}")
    return ("\n".join(lines) + "\n").replace("\r\n", "\n")


def write_text_atomic(path: Path | str, content: str) -> None:
    """Atomically write LF-normalized UTF-8 No-BOM text using binary temp file + fsync."""
    target = Path(path)
    payload = content.replace("\r\n", "\n").encode("utf-8")
    tmp_name: str | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_name = handle.name
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
        tmp_name = None
    except OSError as exc:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise SchemgridError(
            f"Failed to write {target}: {exc}",
            code="IO_ERROR",
            exit_code=2,
        ) from exc


def save_spec_atomic(path: Path | str, spec: dict[str, Any]) -> None:
    """Atomically write a canonical UTF-8 No-BOM schematic spec to disk.

    Why not Path.write_text(): text mode emits CRLF on Windows by default,
    violating the LF-normalized canonical JSON contract; binary wb + fsync +
    os.replace guarantees atomic LF persistence.
    """
    write_text_atomic(path, dumps_canonical_spec(spec))
