"""Two-stage DAG relational layout resolver, auto-chainer, and ASCII renderer."""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from typing import Any, Callable

from schemgrid.errors import Diagnostic
from schemgrid.expand import expand_templates
from schemgrid.schema import snap_coord

PortLookupFn = Callable[[str, str], str | None]
FootprintFn = Callable[[str, dict[str, Any]], tuple[float, float]]

_PLACE_SHORTHAND = ("above", "below", "left_of", "right_of")
_VERTICAL_DOCKS = frozenset(("above", "below", "N", "S", "north", "south"))
_ABOVE_DOCKS = frozenset(("above", "N", "north"))
_LEFT_DOCKS = frozenset(("left_of", "W", "west"))


@dataclass
class ResolvedZone:
    """Resolved zone geometry, origin, border, and member component IDs."""

    zone_id: str
    label: str | None
    origin: tuple[float, float]
    bounds: tuple[float, float, float, float]
    border: str
    padding: float
    pinned: bool
    components: list[str]
    note: str | None = None

    @property
    def global_bounds(self) -> tuple[float, float, float, float]:
        """Return zone bounds translated into global canvas coordinates."""
        return (
            snap_coord(self.origin[0] + self.bounds[0]),
            snap_coord(self.origin[1] + self.bounds[1]),
            self.bounds[2],
            self.bounds[3],
        )


@dataclass
class ResolvedLayout:
    """Complete resolved layout state across all zones, components, and nets."""

    zones: dict[str, ResolvedZone]
    local_positions: dict[str, tuple[float, float]]
    global_positions: dict[str, tuple[float, float]]
    footprints: dict[str, tuple[float, float]]
    component_zones: dict[str, str]
    components: dict[str, dict[str, Any]]
    nets: list[dict[str, Any]]
    expanded_spec: dict[str, Any]


def _has_pair(val: Any) -> bool:
    return (
        isinstance(val, (list, tuple))
        and len(val) == 2
        and not isinstance(val[0], bool)
        and not isinstance(val[1], bool)
        and isinstance(val[0], (int, float))
        and isinstance(val[1], (int, float))
    )


def _has_pos(comp: dict[str, Any]) -> bool:
    return _has_pair(comp.get("pos"))


def _parse_place(place: dict[str, Any]) -> tuple[str, str, float, float, float] | None:
    direction: str | None = None
    anchor: str | None = None
    if isinstance(place.get("dir"), str) and isinstance(place.get("of"), str):
        direction = place["dir"]
        anchor = place["of"]
    else:
        for key in _PLACE_SHORTHAND:
            if isinstance(place.get(key), str):
                direction = key
                anchor = place[key]
                break
    if direction is None or anchor is None:
        return None
    gap = float(place.get("gap", 2.0))
    dx = float(place.get("dx", 0.0))
    dy = float(place.get("dy", 0.0))
    return (direction, anchor, gap, dx, dy)


def _resolve_pinned_coord(
    target_id: str,
    entity: dict[str, Any],
    coord_key: str,
    computed: tuple[float, float],
    entity_label: str,
    computed_label: str,
    remedy: str,
    diags: list[Diagnostic],
) -> tuple[float, float]:
    # Preserve explicit unpinned coordinates while warning on directive drift.
    raw = entity.get(coord_key)
    if not _has_pair(raw):
        return computed
    if entity.get("pinned") is True:
        return (snap_coord(raw[0]), snap_coord(raw[1]))
    raw_x = float(raw[0])
    raw_y = float(raw[1])
    exp = (snap_coord(raw_x), snap_coord(raw_y))
    if abs(raw_x - computed[0]) > 1e-6 or abs(raw_y - computed[1]) > 1e-6:
        diags.append(
            Diagnostic(
                code="PIN_CONFLICT_WARNING",
                severity="WARNING",
                message=(
                    f"{entity_label} '{target_id}' has explicit unpinned {coord_key} {exp} "
                    f"diverging from computed {computed_label} {computed}."
                ),
                target_id=target_id,
                coords=exp,
                remedy=remedy,
            )
        )
        return exp
    return computed


def _assign_with_pin_check(
    cid: str,
    comp: dict[str, Any],
    slot_pos: tuple[float, float],
    local_positions: dict[str, tuple[float, float]],
    diags: list[Diagnostic],
) -> None:
    local_positions[cid] = _resolve_pinned_coord(
        cid,
        comp,
        "pos",
        slot_pos,
        "Component",
        "slot",
        "Set 'pinned': true to lock explicit coordinates or remove 'pos' to allow reflow.",
        diags,
    )


def _index_explicit_net_comps(nets: list[dict[str, Any]]) -> dict[str, set[int]]:
    # Index explicit nets by component ID so THREAD_GAP chaining skips already-wired pairs.
    comp_to_nets: dict[str, set[int]] = {}
    for net_idx, net in enumerate(nets):
        if not isinstance(net, dict) or net.get("auto_generated") is True:
            continue
        from_ref = net.get("from")
        if isinstance(from_ref, str):
            comp_to_nets.setdefault(from_ref.split(".", 1)[0], set()).add(net_idx)
        to_ref = net.get("to")
        if isinstance(to_ref, str):
            comp_to_nets.setdefault(to_ref.split(".", 1)[0], set()).add(net_idx)
        pins = net.get("pins")
        if isinstance(pins, list):
            for pin in pins:
                if isinstance(pin, str):
                    comp_to_nets.setdefault(pin.split(".", 1)[0], set()).add(net_idx)
    return comp_to_nets


def _resolve_dock_axis_align(
    zid: str,
    dock: dict[str, Any],
    axis: int,
    align_key: str,
    end_keyword: str,
    target: ResolvedZone,
    my_bounds: tuple[float, float, float, float],
    local_positions: dict[str, tuple[float, float]],
    component_zones: dict[str, str],
    diags: list[Diagnostic],
) -> float:
    # Solve exact collinearity O_my = O_target + P_target - P_my for trunk alignment.
    target_origin_axis = target.origin[axis]
    target_start = target_origin_axis + target.bounds[axis]
    target_span = target.bounds[axis + 2]
    target_end = target_start + target_span
    my_bound_start = my_bounds[axis]
    my_bound_span = my_bounds[axis + 2]
    align_val = dock.get(align_key)
    if isinstance(align_val, dict):
        comp_a = align_val.get("my")
        comp_b = align_val.get("with")
        if (
            isinstance(comp_a, str)
            and isinstance(comp_b, str)
            and comp_a in local_positions
            and component_zones.get(comp_a) == zid
            and comp_b in local_positions
            and component_zones.get(comp_b) == target.zone_id
        ):
            return snap_coord(
                target_origin_axis + local_positions[comp_b][axis] - local_positions[comp_a][axis]
            )
        diags.append(
            Diagnostic(
                code="DOCK_ALIGN_ERROR",
                severity="ERROR",
                message=(
                    f"Zone '{zid}' dock.{align_key} requires '{comp_a}' in '{zid}' "
                    f"and '{comp_b}' in '{target.zone_id}'."
                ),
                target_id=zid,
            )
        )
        return snap_coord(target_start - my_bound_start)
    if align_val == "center":
        return snap_coord(target_start + 0.5 * target_span - (my_bound_start + 0.5 * my_bound_span))
    if align_val == end_keyword:
        return snap_coord(target_end - (my_bound_start + my_bound_span))
    return snap_coord(target_start - my_bound_start)


def resolve_layout(
    spec: dict[str, Any],
    footprint_fn: FootprintFn | None = None,
    port_lookup_fn: PortLookupFn | None = None,
) -> tuple[ResolvedLayout, list[Diagnostic]]:
    """Resolve intra-zone local coordinates and inter-zone dock origins."""
    raw_zones = spec.get("zones") if isinstance(spec.get("zones"), dict) else {}
    needs_expand = any(isinstance(z, dict) and "instances" in z for z in raw_zones.values())
    if needs_expand:
        working_spec, diags = expand_templates(spec)
    else:
        working_spec = copy.deepcopy(spec)
        diags = []

    if not isinstance(working_spec.get("zones"), dict):
        working_spec["zones"] = {}
    if not isinstance(working_spec.get("components"), dict):
        working_spec["components"] = {}
    if not isinstance(working_spec.get("nets"), list):
        working_spec["nets"] = []

    zones_raw: dict[str, dict[str, Any]] = working_spec["zones"]
    components: dict[str, dict[str, Any]] = working_spec["components"]
    nets: list[dict[str, Any]] = list(working_spec["nets"])

    footprints: dict[str, tuple[float, float]] = {}
    for cid, comp in components.items():
        if footprint_fn is not None:
            fw, fh = footprint_fn(cid, comp)
            footprints[cid] = (float(fw), float(fh))
        else:
            footprints[cid] = (1.0, 1.0)

    component_zones: dict[str, str] = {}
    zone_comp_lists: dict[str, list[str]] = {zid: [] for zid in zones_raw}
    uses_root = False
    for cid, comp in components.items():
        zid = comp.get("zone") or "__ROOT__"
        if zid == "__ROOT__":
            uses_root = True
        component_zones[cid] = zid
        if zid not in zone_comp_lists:
            zone_comp_lists[zid] = []
        zone_comp_lists[zid].append(cid)

    if uses_root and "__ROOT__" not in zones_raw:
        zones_raw["__ROOT__"] = {"origin": [0.0, 0.0], "border": "none"}
    for zid in list(zone_comp_lists.keys()):
        if zid not in zones_raw:
            zones_raw[zid] = {"origin": [0.0, 0.0], "border": "none"}

    comp_to_nets: dict[str, set[int]] | None = None
    local_positions: dict[str, tuple[float, float]] = {}
    zone_bounds: dict[str, tuple[float, float, float, float]] = {}
    zone_border: dict[str, str] = {}
    zone_padding: dict[str, float] = {}

    for zone_id, zone_cfg in zones_raw.items():
        if not isinstance(zone_cfg, dict):
            zone_cfg = {}
        z_cids = zone_comp_lists.get(zone_id, [])
        z_cid_set = set(z_cids)

        for cid in z_cids:
            comp = components[cid]
            if comp.get("pinned") is True and _has_pos(comp):
                local_positions[cid] = (snap_coord(comp["pos"][0]), snap_coord(comp["pos"][1]))

        arranged_cids: set[str] = set()
        chain_idx = 0
        for rule in zone_cfg.get("arrange") or []:
            if not isinstance(rule, dict):
                continue
            mode = (
                rule["kind"]
                if "kind" in rule
                else (rule["type"] if "type" in rule else rule.get("flow"))
            )
            raw_items = rule.get("items") if isinstance(rule.get("items"), list) else []
            items: list[str] = []
            for item in raw_items:
                if item in components:
                    items.append(item)
                else:
                    diags.append(
                        Diagnostic(
                            code="UNKNOWN_COMPONENT",
                            severity="ERROR",
                            message=f"Zone '{zone_id}' arrange references unknown component '{item}'.",
                            target_id=str(item),
                        )
                    )
            if not items:
                continue

            connect_style = rule.get("connect_style")
            min_gap = 0.0 if connect_style in ("THREAD_GAP", "THREAD_JOINT") else 0.5
            gap = float(rule["gap"]) if "gap" in rule else (1.0 if connect_style else 2.0)
            if gap < min_gap:
                diags.append(
                    Diagnostic(
                        code="SCHEMA_INVALID",
                        severity="ERROR",
                        message=f"Zone '{zone_id}' arrange gap {gap} is < {min_gap}; clamped to {min_gap}.",
                        target_id=zone_id,
                    )
                )
                gap = min_gap

            if _has_pair(rule.get("at")):
                ax, ay = snap_coord(rule["at"][0]), snap_coord(rule["at"][1])
            elif _has_pos(components[items[0]]):
                p0 = components[items[0]]["pos"]
                ax, ay = snap_coord(p0[0]), snap_coord(p0[1])
            else:
                ax, ay = 0.0, 0.0

            slots: list[tuple[float, float]] = []
            if mode == "vstack":
                slots.append((ax, ay))
                for i in range(1, len(items)):
                    h_prev = footprints[items[i - 1]][1]
                    h_curr = footprints[items[i]][1]
                    slots.append((ax, snap_coord(slots[i - 1][1] + 0.5 * h_prev + gap + 0.5 * h_curr)))
            elif mode == "hstack":
                slots.append((ax, ay))
                for i in range(1, len(items)):
                    w_prev = footprints[items[i - 1]][0]
                    w_curr = footprints[items[i]][0]
                    slots.append((snap_coord(slots[i - 1][0] + 0.5 * w_prev + gap + 0.5 * w_curr), ay))
            elif mode == "grid_flow":
                cols = max(1, int(rule.get("cols", 2)))
                col_gap = float(rule.get("col_gap", gap))
                if col_gap < 0.5:
                    diags.append(
                        Diagnostic(
                            code="SCHEMA_INVALID",
                            severity="ERROR",
                            message=f"Zone '{zone_id}' arrange col_gap {col_gap} is < 0.5; clamped to 0.5.",
                            target_id=zone_id,
                        )
                    )
                    col_gap = 0.5
                row_gap = float(rule.get("row_gap", gap))
                if row_gap < 0.5:
                    diags.append(
                        Diagnostic(
                            code="SCHEMA_INVALID",
                            severity="ERROR",
                            message=f"Zone '{zone_id}' arrange row_gap {row_gap} is < 0.5; clamped to 0.5.",
                            target_id=zone_id,
                        )
                    )
                    row_gap = 0.5
                actual_cols = min(cols, len(items))
                num_rows = (len(items) + cols - 1) // cols
                w_col = [0.0] * actual_cols
                h_row = [0.0] * num_rows
                for i, cid in enumerate(items):
                    c = i % cols
                    r = i // cols
                    fw, fh = footprints[cid]
                    if fw > w_col[c]:
                        w_col[c] = fw
                    if fh > h_row[r]:
                        h_row[r] = fh
                x_coords = [ax]
                for c in range(1, actual_cols):
                    x_coords.append(
                        snap_coord(x_coords[c - 1] + 0.5 * w_col[c - 1] + col_gap + 0.5 * w_col[c])
                    )
                y_coords = [ay]
                for r in range(1, num_rows):
                    y_coords.append(
                        snap_coord(y_coords[r - 1] + 0.5 * h_row[r - 1] + row_gap + 0.5 * h_row[r])
                    )
                for i in range(len(items)):
                    slots.append((x_coords[i % cols], y_coords[i // cols]))
            else:
                continue

            for cid, slot_pos in zip(items, slots):
                arranged_cids.add(cid)
                _assign_with_pin_check(cid, components[cid], slot_pos, local_positions, diags)

            if mode in ("vstack", "hstack") and connect_style in ("THREAD_GAP", "THREAD_JOINT"):
                if comp_to_nets is None:
                    comp_to_nets = _index_explicit_net_comps(working_spec["nets"])
                src_dir, dst_dir = ("S", "N") if mode == "vstack" else ("E", "W")
                for i in range(len(items) - 1):
                    comp_i = items[i]
                    comp_next = items[i + 1]
                    if comp_i != comp_next:
                        nets_i = comp_to_nets.get(comp_i)
                        nets_next = comp_to_nets.get(comp_next)
                        if nets_i and nets_next and not nets_i.isdisjoint(nets_next):
                            continue
                    src_port = (
                        port_lookup_fn(comp_i, src_dir) if port_lookup_fn is not None else None
                    ) or "outlet"
                    dst_port = (
                        port_lookup_fn(comp_next, dst_dir) if port_lookup_fn is not None else None
                    ) or "inlet"
                    nets.append(
                        {
                            "id": f"__chain_{zone_id}_{chain_idx}",
                            "from": f"{comp_i}.{src_port}",
                            "to": f"{comp_next}.{dst_port}",
                            "style": connect_style,
                            "auto_generated": True,
                        }
                    )
                    chain_idx += 1

        place_map: dict[str, tuple[str, str, float, float, float]] = {}
        for cid in z_cids:
            comp = components[cid]
            if isinstance(comp.get("place"), dict):
                parsed = _parse_place(comp["place"])
                if parsed is not None:
                    place_map[cid] = parsed
            elif cid not in arranged_cids and cid not in local_positions and _has_pos(comp):
                local_positions[cid] = (snap_coord(comp["pos"][0]), snap_coord(comp["pos"][1]))

        p_state: dict[str, int] = {}
        p_topo: list[str] = []
        p_cyclic: set[str] = set()

        def _dfs_place(node: str) -> None:
            p_state[node] = 1
            anchor = place_map[node][1]
            if anchor in place_map:
                st = p_state.get(anchor, 0)
                if st == 1:
                    diags.append(
                        Diagnostic(
                            code="LAYOUT_CYCLE",
                            severity="ERROR",
                            message=(
                                f"Cyclic 'place' dependency detected involving '{node}' "
                                f"and '{anchor}' in zone '{zone_id}'."
                            ),
                            target_id=node,
                            remedy="Anchor one component with an explicit 'pos' or 'arrange' directive.",
                        )
                    )
                    p_cyclic.add(node)
                elif st == 0:
                    _dfs_place(anchor)
            p_state[node] = 2
            p_topo.append(node)

        for cid in place_map:
            if p_state.get(cid, 0) == 0:
                _dfs_place(cid)

        for cid in p_topo:
            direction, anchor_id, gap, dx, dy = place_map[cid]
            if anchor_id in local_positions and anchor_id in z_cid_set:
                ax, ay = local_positions[anchor_id]
                w_a, h_a = footprints[anchor_id]
                w_c, h_c = footprints[cid]
                if direction in ("above", "N"):
                    slot_pos = (
                        snap_coord(ax + dx),
                        snap_coord(ay - (0.5 * h_a + gap + 0.5 * h_c) + dy),
                    )
                elif direction in ("below", "S"):
                    slot_pos = (
                        snap_coord(ax + dx),
                        snap_coord(ay + (0.5 * h_a + gap + 0.5 * h_c) + dy),
                    )
                elif direction in ("left_of", "W"):
                    slot_pos = (
                        snap_coord(ax - (0.5 * w_a + gap + 0.5 * w_c) + dx),
                        snap_coord(ay + dy),
                    )
                else:
                    slot_pos = (
                        snap_coord(ax + (0.5 * w_a + gap + 0.5 * w_c) + dx),
                        snap_coord(ay + dy),
                    )
                _assign_with_pin_check(cid, components[cid], slot_pos, local_positions, diags)
            else:
                if cid not in p_cyclic and anchor_id not in z_cid_set:
                    diags.append(
                        Diagnostic(
                            code="UNPLACED_COMPONENT",
                            severity="ERROR",
                            message=f"Component '{cid}' references anchor '{anchor_id}' not in zone '{zone_id}'.",
                            target_id=cid,
                        )
                    )
                if _has_pos(components[cid]):
                    p = components[cid]["pos"]
                    local_positions[cid] = (snap_coord(p[0]), snap_coord(p[1]))
                else:
                    local_positions[cid] = (0.0, 0.0)

        for cid in z_cids:
            if cid not in local_positions:
                comp = components[cid]
                if _has_pos(comp):
                    local_positions[cid] = (snap_coord(comp["pos"][0]), snap_coord(comp["pos"][1]))
                elif "zone_edge" not in comp:
                    diags.append(
                        Diagnostic(
                            code="UNPLACED_COMPONENT",
                            severity="ERROR",
                            message=f"Component '{cid}' in zone '{zone_id}' has no pos, arrange, or place directive.",
                            target_id=cid,
                        )
                    )
                    local_positions[cid] = (0.0, 0.0)

        border = str(zone_cfg.get("border", "dashed"))
        padding = float(zone_cfg["padding"]) if "padding" in zone_cfg else (0.5 if border == "none" else 1.0)
        zone_border[zone_id] = border
        zone_padding[zone_id] = padding

        raw_bounds = zone_cfg.get("bounds")
        if isinstance(raw_bounds, (list, tuple)) and len(raw_bounds) == 4:
            bounds = (
                snap_coord(raw_bounds[0]),
                snap_coord(raw_bounds[1]),
                snap_coord(raw_bounds[2]),
                snap_coord(raw_bounds[3]),
            )
        else:
            non_edge = [c for c in z_cids if "zone_edge" not in components[c] and c in local_positions]
            box_cids = non_edge if non_edge else [c for c in z_cids if c in local_positions]
            if box_cids:
                min_x = float("inf")
                min_y = float("inf")
                max_x = float("-inf")
                max_y = float("-inf")
                for c in box_cids:
                    lx, ly = local_positions[c]
                    half_w = 0.5 * footprints[c][0]
                    half_h = 0.5 * footprints[c][1]
                    if lx - half_w < min_x:
                        min_x = lx - half_w
                    if lx + half_w > max_x:
                        max_x = lx + half_w
                    if ly - half_h < min_y:
                        min_y = ly - half_h
                    if ly + half_h > max_y:
                        max_y = ly + half_h
                x0 = snap_coord(min_x - padding)
                y0 = snap_coord(min_y - padding)
                x1 = snap_coord(max_x + padding)
                y1 = snap_coord(max_y + padding)
                bounds = (x0, y0, snap_coord(x1 - x0), snap_coord(y1 - y0))
            else:
                bounds = (0.0, 0.0, 2.0, 2.0)
        zone_bounds[zone_id] = bounds

        bx0, by0, bw, bh = bounds
        bx1 = snap_coord(bx0 + bw)
        by1 = snap_coord(by0 + bh)
        for cid in z_cids:
            comp = components[cid]
            if "zone_edge" not in comp:
                continue
            if comp.get("pinned") is True and cid in local_positions:
                continue
            if cid in local_positions:
                cx, cy = local_positions[cid]
            else:
                cx, cy = (snap_coord(bx0 + 0.5 * bw), snap_coord(by0 + 0.5 * bh))
            edge = comp["zone_edge"]
            if edge in ("N", "north"):
                local_positions[cid] = (snap_coord(min(max(cx, bx0), bx1)), by0)
            elif edge in ("S", "south"):
                local_positions[cid] = (snap_coord(min(max(cx, bx0), bx1)), by1)
            elif edge in ("W", "west"):
                local_positions[cid] = (bx0, snap_coord(min(max(cy, by0), by1)))
            elif edge in ("E", "east"):
                local_positions[cid] = (bx1, snap_coord(min(max(cy, by0), by1)))

    z_state: dict[str, int] = {}
    z_topo: list[str] = []
    z_cyclic: set[str] = set()

    def _dfs_zone(zid: str) -> None:
        z_state[zid] = 1
        zcfg = zones_raw.get(zid)
        dock = zcfg.get("dock") if isinstance(zcfg, dict) and isinstance(zcfg.get("dock"), dict) else None
        if dock is not None:
            target_z = dock.get("of_zone")
            if isinstance(target_z, str) and target_z in zones_raw:
                st = z_state.get(target_z, 0)
                if st == 1:
                    diags.append(
                        Diagnostic(
                            code="LAYOUT_CYCLE",
                            severity="ERROR",
                            message=f"Cyclic zone 'dock' dependency detected involving '{zid}' and '{target_z}'.",
                            target_id=zid,
                            remedy="Set an explicit 'origin' on one zone to break the circular dock chain.",
                        )
                    )
                    z_cyclic.add(zid)
                elif st == 0:
                    _dfs_zone(target_z)
        z_state[zid] = 2
        z_topo.append(zid)

    for zid in zones_raw:
        if z_state.get(zid, 0) == 0:
            _dfs_zone(zid)

    resolved_zones_unordered: dict[str, ResolvedZone] = {}
    for zid in z_topo:
        zcfg = zones_raw[zid] if isinstance(zones_raw[zid], dict) else {}
        bx_m, by_m, bw_m, bh_m = zone_bounds[zid]
        z_pinned = bool(zcfg.get("pinned") is True)
        dock = zcfg.get("dock") if isinstance(zcfg.get("dock"), dict) else None

        if dock is None or zid in z_cyclic:
            if _has_pair(zcfg.get("origin")):
                origin = (snap_coord(zcfg["origin"][0]), snap_coord(zcfg["origin"][1]))
            else:
                origin = (0.0, 0.0)
        else:
            target_z = dock.get("of_zone")
            if not isinstance(target_z, str) or target_z not in resolved_zones_unordered:
                diags.append(
                    Diagnostic(
                        code="DOCK_ALIGN_ERROR",
                        severity="ERROR",
                        message=f"Zone '{zid}' docks relative to unknown zone '{target_z}'.",
                        target_id=zid,
                    )
                )
                origin = (
                    (snap_coord(zcfg["origin"][0]), snap_coord(zcfg["origin"][1]))
                    if _has_pair(zcfg.get("origin"))
                    else (0.0, 0.0)
                )
            else:
                target = resolved_zones_unordered[target_z]
                o_tx, o_ty = target.origin
                bx_t, by_t, bw_t, bh_t = target.bounds
                t_left = o_tx + bx_t
                t_right = t_left + bw_t
                t_top = o_ty + by_t
                t_bottom = t_top + bh_t
                gap = float(dock.get("gap", 2.0))
                d_dir = dock.get("dir")
                my_bounds = zone_bounds[zid]

                if d_dir in _VERTICAL_DOCKS:
                    if d_dir in _ABOVE_DOCKS:
                        calc_y = snap_coord(t_top - gap - (by_m + bh_m))
                    else:
                        calc_y = snap_coord(t_bottom + gap - by_m)
                    calc_x = _resolve_dock_axis_align(
                        zid,
                        dock,
                        0,
                        "align_x",
                        "right",
                        target,
                        my_bounds,
                        local_positions,
                        component_zones,
                        diags,
                    )
                else:
                    if d_dir in _LEFT_DOCKS:
                        calc_x = snap_coord(t_left - gap - (bx_m + bw_m))
                    else:
                        calc_x = snap_coord(t_right + gap - bx_m)
                    calc_y = _resolve_dock_axis_align(
                        zid,
                        dock,
                        1,
                        "align_y",
                        "bottom",
                        target,
                        my_bounds,
                        local_positions,
                        component_zones,
                        diags,
                    )

                origin = _resolve_pinned_coord(
                    zid,
                    zcfg,
                    "origin",
                    (calc_x, calc_y),
                    "Zone",
                    "dock origin",
                    "Set 'pinned': true to lock explicit origin or remove 'origin' to allow dock reflow.",
                    diags,
                )

        resolved_zones_unordered[zid] = ResolvedZone(
            zone_id=zid,
            label=zcfg.get("label") if isinstance(zcfg.get("label"), str) else None,
            origin=origin,
            bounds=zone_bounds[zid],
            border=zone_border[zid],
            padding=zone_padding[zid],
            pinned=z_pinned,
            components=list(zone_comp_lists.get(zid, [])),
            note=zcfg.get("note") if isinstance(zcfg.get("note"), str) else None,
        )

    resolved_zones = {zid: resolved_zones_unordered[zid] for zid in zones_raw}
    global_positions: dict[str, tuple[float, float]] = {}
    for cid in components:
        zid = component_zones[cid]
        ox, oy = resolved_zones[zid].origin
        lx, ly = local_positions[cid]
        global_positions[cid] = (snap_coord(ox + lx), snap_coord(oy + ly))

    resolved = ResolvedLayout(
        zones=resolved_zones,
        local_positions=local_positions,
        global_positions=global_positions,
        footprints=footprints,
        component_zones=component_zones,
        components=components,
        nets=nets,
        expanded_spec=working_spec,
    )
    return resolved, diags


def apply_baked_coords(raw_spec: dict[str, Any], resolved: ResolvedLayout) -> dict[str, Any]:
    """Write resolved origins and local positions onto a copy of raw_spec.

    Why not serialize resolved.expanded_spec or resolved.nets: baking onto
    raw_spec preserves templates/arrange/dock/note directives and strips
    ephemeral auto_generated THREAD_GAP/THREAD_JOINT nets.
    """
    baked = copy.deepcopy(raw_spec)
    zones = baked.get("zones")
    if isinstance(zones, dict):
        for zid, zdict in zones.items():
            if isinstance(zdict, dict) and zid in resolved.zones:
                ox, oy = resolved.zones[zid].origin
                zdict["origin"] = [ox, oy]
    comps = baked.get("components")
    if isinstance(comps, dict):
        for cid, cdict in comps.items():
            if isinstance(cdict, dict) and cid in resolved.local_positions:
                lx, ly = resolved.local_positions[cid]
                cdict["pos"] = [lx, ly]
    nets = baked.get("nets")
    if isinstance(nets, list):
        baked["nets"] = [
            n for n in nets if not (isinstance(n, dict) and n.get("auto_generated") is True)
        ]
    return baked


def _collect_cross_zone_alignments(
    ordered_cids: list[str],
    resolved: ResolvedLayout,
    axis: int,
    tag: str,
    coord_label: str,
) -> list[tuple[int, int, int, str]]:
    # Why not round(val, 6) or 1e6 scaling: 524288.0 (2**19) is an exact power of
    # two so sub-grid floats scale without binary rounding drift across bucket edges.
    buckets: dict[int, dict[str, list[tuple[int, str, float]]]] = {}
    for idx, cid in enumerate(ordered_cids):
        val = resolved.global_positions[cid][axis]
        zid = resolved.component_zones[cid]
        b_id = math.floor(val * 524288.0)
        buckets.setdefault(b_id, {}).setdefault(zid, []).append((idx, cid, val))

    matches: list[tuple[int, int, int, str]] = []

    def _emit_zone_pair(
        z1: str,
        list1: list[tuple[int, str, float]],
        z2: str,
        list2: list[tuple[int, str, float]],
    ) -> None:
        for idx1, c1, v1 in list1:
            for idx2, c2, v2 in list2:
                if abs(v1 - v2) <= 1e-6:
                    if idx1 < idx2:
                        matches.append(
                            (idx1, idx2, axis, f"  {tag}: {c1} ({z1}) <-> {c2} ({z2}) at {coord_label}={v1}")
                        )
                    else:
                        matches.append(
                            (idx2, idx1, axis, f"  {tag}: {c2} ({z2}) <-> {c1} ({z1}) at {coord_label}={v2}")
                        )

    for b_id, zone_groups in buckets.items():
        if len(zone_groups) >= 2:
            z_items = list(zone_groups.items())
            for zi in range(len(z_items)):
                z1, list1 = z_items[zi]
                for zj in range(zi + 1, len(z_items)):
                    z2, list2 = z_items[zj]
                    _emit_zone_pair(z1, list1, z2, list2)
        next_groups = buckets.get(b_id + 1)
        if next_groups is not None:
            for z1, list1 in zone_groups.items():
                for z2, list2 in next_groups.items():
                    if z1 != z2:
                        _emit_zone_pair(z1, list1, z2, list2)

    return matches


def render_cropped_ascii(resolved: ResolvedLayout) -> str:
    """Render per-zone cropped ASCII coordinate maps and cross-zone alignments."""
    sections: list[str] = []
    for zid, zone in resolved.zones.items():
        if zid == "__ROOT__" and not zone.components:
            continue
        ox, oy = zone.origin
        bx, by, bw, bh = zone.bounds
        header = (
            f"=== Zone: {zid} "
            f"(origin=[{ox}, {oy}], bounds=[{bx}, {by}, {bw}, {bh}], border={zone.border}) ==="
        )
        lines = [header]
        if not zone.components:
            lines.append("(empty)")
            sections.append("\n".join(lines))
            continue

        cell_map: dict[tuple[float, float], list[str]] = {}
        xs_set: set[float] = set()
        ys_set: set[float] = set()
        for cid in zone.components:
            lx, ly = resolved.local_positions[cid]
            xs_set.add(lx)
            ys_set.add(ly)
            cell_map.setdefault((lx, ly), []).append(cid)

        xs = sorted(xs_set)
        ys = sorted(ys_set)
        x_headers = [f"x={x}" for x in xs]
        y_labels = [f"y={y}" for y in ys]
        row_label_w = max(len(lbl) for lbl in y_labels)

        x_to_col = {x: ci for ci, x in enumerate(xs)}
        cell_texts: dict[tuple[float, float], str] = {}
        col_widths = [len(h) for h in x_headers]
        for (x, y), cids in cell_map.items():
            text = f"[{'/'.join(cids)}]"
            cell_texts[(x, y)] = text
            ci = x_to_col[x]
            if len(text) > col_widths[ci]:
                col_widths[ci] = len(text)

        header_cells = "  ".join(x_headers[ci].ljust(col_widths[ci]) for ci in range(len(xs)))
        lines.append(f"{' ' * row_label_w}  {header_cells}")
        for ri, y in enumerate(ys):
            row_cells = "  ".join(
                cell_texts.get((x, y), ".").ljust(col_widths[ci]) for ci, x in enumerate(xs)
            )
            lines.append(f"{y_labels[ri].rjust(row_label_w)}  {row_cells}")
        sections.append("\n".join(lines))

    summary_lines = ["=== Cross-Zone Alignment Summary ==="]
    ordered_cids = list(resolved.global_positions.keys())
    for cid in ordered_cids:
        gx, gy = resolved.global_positions[cid]
        zid = resolved.component_zones[cid]
        summary_lines.append(f"  {cid} ({zid}): global=[{gx}, {gy}]")

    alignments = _collect_cross_zone_alignments(ordered_cids, resolved, 0, "ALIGN_X", "X")
    alignments.extend(_collect_cross_zone_alignments(ordered_cids, resolved, 1, "ALIGN_Y", "Y"))
    alignments.sort(key=lambda item: (item[0], item[1], item[2]))
    for _, _, _, line in alignments:
        summary_lines.append(line)

    sections.append("\n".join(summary_lines))
    return "\n\n".join(sections) + "\n"
