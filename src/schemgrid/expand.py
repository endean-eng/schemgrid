"""Pre-layout namespace-isolated sub-assembly template expander."""

from __future__ import annotations

import copy
import re
from typing import Any

from schemgrid.errors import Diagnostic

_PARAM_TOKEN_RE = re.compile(r"\{([^{}]+)\}")
_PLACE_SHORTHAND = ("above", "below", "left_of", "right_of")


def _substitute(
    val: Any,
    param_map: dict[str, Any],
    inst_id: str,
    diags: list[Diagnostic],
) -> Any:
    if isinstance(val, str):
        # Preserve exact scalar types (int/float/bool/list) for standalone "{param}" values.
        exact = _PARAM_TOKEN_RE.fullmatch(val)
        if exact is not None:
            key = exact.group(1)
            if key in param_map:
                if param_map[key] is None:
                    return val
                return copy.deepcopy(param_map[key])
            diags.append(
                Diagnostic(
                    code="UNRESOLVED_TEMPLATE_PARAM",
                    severity="ERROR",
                    message=f"Unresolved template parameter '{{{key}}}' in instance '{inst_id}'.",
                    target_id=inst_id,
                )
            )
            return val

        def _replace(match: re.Match[str]) -> str:
            key = match.group(1)
            if key in param_map:
                if param_map[key] is None:
                    return match.group(0)
                return str(param_map[key])
            diags.append(
                Diagnostic(
                    code="UNRESOLVED_TEMPLATE_PARAM",
                    severity="ERROR",
                    message=f"Unresolved template parameter '{{{key}}}' in instance '{inst_id}'.",
                    target_id=inst_id,
                )
            )
            return match.group(0)

        return _PARAM_TOKEN_RE.sub(_replace, val)
    if isinstance(val, list):
        return [_substitute(item, param_map, inst_id, diags) for item in val]
    if isinstance(val, dict):
        return {k: _substitute(v, param_map, inst_id, diags) for k, v in val.items()}
    return copy.deepcopy(val)


def _rewrite_tpl_ref(ref: str, inst_id: str, tpl_comp_ids: set[str]) -> str:
    if "." in ref:
        child, port = ref.split(".", 1)
        if child in tpl_comp_ids:
            return f"{inst_id}_{child}.{port}"
        return ref
    if ref in tpl_comp_ids:
        return f"{inst_id}_{ref}"
    return ref


def _rewrite_outer_endpoint(
    ref: Any,
    known_instances: set[str],
    export_lookup: dict[tuple[str, str], str],
    diags: list[Diagnostic],
) -> Any:
    if not isinstance(ref, str) or "." not in ref:
        return ref
    prefix, alias = ref.split(".", 1)
    if prefix not in known_instances:
        return ref
    mapped = export_lookup.get((prefix, alias))
    if mapped is not None:
        return mapped
    diags.append(
        Diagnostic(
            code="UNKNOWN_TEMPLATE_EXPORT",
            severity="ERROR",
            message=f"Instance '{prefix}' does not export alias '{alias}'.",
            target_id=f"{prefix}.{alias}",
        )
    )
    return ref


def expand_templates(spec: dict[str, Any]) -> tuple[dict[str, Any], list[Diagnostic]]:
    """Expand zone template instances into namespace-isolated components and nets.

    Consumes ``instances`` and ``overrides`` on a deep copy of ``spec`` so
    repeated layout passes remain idempotent and never double-expand.
    """
    expanded = copy.deepcopy(spec)
    diags: list[Diagnostic] = []

    if not isinstance(expanded.get("components"), dict):
        expanded["components"] = {}
    if not isinstance(expanded.get("nets"), list):
        expanded["nets"] = []

    outer_nets: list[dict[str, Any]] = [n for n in expanded["nets"] if isinstance(n, dict)]
    templates: dict[str, Any] = expanded.get("templates") if isinstance(expanded.get("templates"), dict) else {}
    zones: dict[str, Any] = expanded.get("zones") if isinstance(expanded.get("zones"), dict) else {}

    export_lookup: dict[tuple[str, str], str] = {}
    known_instances: set[str] = set()

    for zone_id, zone_cfg in zones.items():
        if not isinstance(zone_cfg, dict):
            continue
        instances = zone_cfg.get("instances") if isinstance(zone_cfg.get("instances"), dict) else {}
        overrides = zone_cfg.get("overrides") if isinstance(zone_cfg.get("overrides"), dict) else {}
        arrange_rules = zone_cfg.get("arrange") if isinstance(zone_cfg.get("arrange"), list) else []

        arrange_items: set[str] = set()
        for rule in arrange_rules:
            if isinstance(rule, dict) and isinstance(rule.get("items"), list):
                for item in rule["items"]:
                    if isinstance(item, str):
                        arrange_items.add(item)

        inst_child_order: dict[str, list[str]] = {}

        for inst_id, inst_cfg in instances.items():
            if not isinstance(inst_cfg, dict):
                continue
            tpl_id = inst_cfg.get("template")
            if not isinstance(tpl_id, str) or tpl_id not in templates or not isinstance(templates[tpl_id], dict):
                diags.append(
                    Diagnostic(
                        code="UNKNOWN_TEMPLATE",
                        severity="ERROR",
                        message=f"Instance '{inst_id}' references unknown template '{tpl_id}'.",
                        target_id=inst_id,
                    )
                )
                continue

            tpl = templates[tpl_id]
            param_map: dict[str, Any] = {}
            if isinstance(tpl.get("params"), dict):
                param_map.update(copy.deepcopy(tpl["params"]))
            if isinstance(inst_cfg.get("params"), dict):
                param_map.update(copy.deepcopy(inst_cfg["params"]))

            for pk, pv in param_map.items():
                if pv is None:
                    diags.append(
                        Diagnostic(
                            code="MISSING_TEMPLATE_PARAM",
                            severity="ERROR",
                            message=f"Instance '{inst_id}' is missing required parameter '{pk}'.",
                            target_id=inst_id,
                        )
                    )

            tpl_components = tpl.get("components") if isinstance(tpl.get("components"), dict) else {}
            tpl_comp_ids = set(tpl_components.keys())
            at_offset = inst_cfg.get("at") if isinstance(inst_cfg.get("at"), (list, tuple)) and len(inst_cfg["at"]) == 2 else None
            in_arrange = inst_id in arrange_items
            child_list: list[str] = []

            for idx, (child_id, raw_child) in enumerate(tpl_components.items()):
                full_cid = f"{inst_id}_{child_id}"
                child_copy = _substitute(raw_child, param_map, inst_id, diags)
                if not isinstance(child_copy, dict):
                    continue
                child_copy["zone"] = zone_id

                if (
                    "pos" in child_copy
                    and isinstance(child_copy["pos"], (list, tuple))
                    and len(child_copy["pos"]) == 2
                    and at_offset is not None
                ):
                    child_copy["pos"] = [
                        child_copy["pos"][0] + at_offset[0],
                        child_copy["pos"][1] + at_offset[1],
                    ]
                elif (
                    at_offset is not None
                    and idx == 0
                    and "pos" not in child_copy
                    and "place" not in child_copy
                    and not in_arrange
                ):
                    child_copy["pos"] = [at_offset[0], at_offset[1]]

                if isinstance(child_copy.get("place"), dict):
                    place_obj = child_copy["place"]
                    if isinstance(place_obj.get("of"), str) and place_obj["of"] in tpl_comp_ids:
                        place_obj["of"] = f"{inst_id}_{place_obj['of']}"
                    for sk in _PLACE_SHORTHAND:
                        if isinstance(place_obj.get(sk), str) and place_obj[sk] in tpl_comp_ids:
                            place_obj[sk] = f"{inst_id}_{place_obj[sk]}"

                if full_cid in overrides and isinstance(overrides[full_cid], dict):
                    child_copy.update(copy.deepcopy(overrides[full_cid]))

                expanded["components"][full_cid] = child_copy
                child_list.append(full_cid)

            inst_child_order[inst_id] = child_list

            tpl_nets = tpl.get("nets") if isinstance(tpl.get("nets"), list) else []
            for n_idx, raw_net in enumerate(tpl_nets):
                net_copy = _substitute(raw_net, param_map, inst_id, diags)
                if not isinstance(net_copy, dict):
                    continue
                base_nid = net_copy.get("id") or f"net{n_idx}"
                net_copy["id"] = f"{inst_id}_{base_nid}"
                if isinstance(net_copy.get("from"), str):
                    net_copy["from"] = _rewrite_tpl_ref(net_copy["from"], inst_id, tpl_comp_ids)
                if isinstance(net_copy.get("to"), str):
                    net_copy["to"] = _rewrite_tpl_ref(net_copy["to"], inst_id, tpl_comp_ids)
                if isinstance(net_copy.get("pins"), list):
                    net_copy["pins"] = [
                        _rewrite_tpl_ref(p, inst_id, tpl_comp_ids) if isinstance(p, str) else p
                        for p in net_copy["pins"]
                    ]
                if isinstance(net_copy.get("via"), list):
                    net_copy["via"] = [
                        _rewrite_tpl_ref(v, inst_id, tpl_comp_ids) if isinstance(v, str) else v
                        for v in net_copy["via"]
                    ]
                expanded["nets"].append(net_copy)

            known_instances.add(inst_id)
            tpl_exports = tpl.get("exports") if isinstance(tpl.get("exports"), dict) else {}
            for alias, target_ref in tpl_exports.items():
                if isinstance(alias, str) and isinstance(target_ref, str) and "." in target_ref:
                    child_id, port = target_ref.split(".", 1)
                    export_lookup[(inst_id, alias)] = f"{inst_id}_{child_id}.{port}"

        for rule in arrange_rules:
            if isinstance(rule, dict) and isinstance(rule.get("items"), list):
                new_items: list[str] = []
                for item in rule["items"]:
                    if isinstance(item, str) and item in inst_child_order:
                        new_items.extend(inst_child_order[item])
                    else:
                        new_items.append(item)
                rule["items"] = new_items

        zone_cfg.pop("instances", None)
        zone_cfg.pop("overrides", None)

    for net in outer_nets:
        if "from" in net:
            net["from"] = _rewrite_outer_endpoint(net["from"], known_instances, export_lookup, diags)
        if "to" in net:
            net["to"] = _rewrite_outer_endpoint(net["to"], known_instances, export_lookup, diags)
        if isinstance(net.get("pins"), list):
            net["pins"] = [
                _rewrite_outer_endpoint(p, known_instances, export_lookup, diags)
                for p in net["pins"]
            ]

    return expanded, diags
