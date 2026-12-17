"""Assembly component/fitting BOM and wire/hose cut-schedule builder and formatter."""

from __future__ import annotations

import csv
import functools
import io
import json
import re
from dataclasses import dataclass
from typing import Any

from schemgrid.errors import SchemgridError
from schemgrid.expand import expand_templates
from schemgrid.stencils import StencilRegistry, load_theme

_VALID_GROUP_BY: frozenset[str] = frozenset(("stencil", "zone"))
_VALID_FORMATS: frozenset[str] = frozenset(("md", "csv", "json"))

_HOSE_X_RE = re.compile(
    r'([0-9]+(?:\s*[/-]\s*[0-9]+|\.[0-9]+)?\s*(?:"|in\.?|mm)?)\s*'
    r'[xX\u00d7]\s*'
    r'([0-9]+(?:\.[0-9]+)?\s*(?:"|in\.?|ft\.?|mm|cm|m)?)',
    re.IGNORECASE,
)
_HOSE_WORD_RE = re.compile(
    r'([0-9]+(?:\s*[/-]\s*[0-9]+|\.[0-9]+)?\s*(?:"|in\.?|mm)?)\s+'
    r'.*?\bhose\b[^0-9]*'
    r'([0-9]+(?:\.[0-9]+)?\s*(?:"|in\.?|ft\.?|mm|cm|m)?)',
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ComponentBomRow:
    """Aggregated component or fitting callout row in a generated BOM."""

    designators: tuple[str, ...]
    zones: tuple[str, ...]
    stencil_id: str
    display_name: str
    domain: str
    size: str
    part_no: str
    qty: int
    note: str = ""


@dataclass(frozen=True)
class RunScheduleRow:
    """From-to wire or hose cut-schedule row with unified bind_net endpoints."""

    net_id: str
    style: str
    domain: str
    label: str
    size: str
    cut_length: str
    from_ref: str
    via: tuple[str, ...]
    to_ref: str
    pins: tuple[str, ...]
    note: str = ""


@dataclass(frozen=True)
class BomReport:
    """Complete component BOM and wire/hose run schedule report."""

    title: str
    group_by: str
    components: tuple[ComponentBomRow, ...]
    runs: tuple[RunScheduleRow, ...]


@functools.lru_cache(maxsize=1)
def _default_style_domains() -> dict[str, str]:
    theme = load_theme()
    return {sid: ls.domain for sid, ls in theme.line_styles.items()}


def _infer_style_domain(style: str) -> str:
    domains = _default_style_domains()
    if style in domains:
        return domains[style]
    upper = style.upper()
    if upper.startswith("WIRE_"):
        return "electrical"
    if upper.startswith(("PIPE_", "HOSE_", "THREAD_")) or upper == "LINE_DRAIN":
        return "plumbing"
    if upper.startswith(("HYD_", "LINE_PILOT", "LINE_CASE")):
        return "hydraulics"
    if upper.startswith(("CAN_", "SHIELDED_")):
        return "control"
    return "general"


def _parse_hose_shorthand(label: str) -> tuple[str, str]:
    if not label:
        return ("", "")
    match = _HOSE_X_RE.search(label)
    if match is None:
        match = _HOSE_WORD_RE.search(label)
    if match is None:
        return ("", "")
    return (match.group(1).strip(), match.group(2).strip())


def _extract_raw_pins(net: dict[str, Any]) -> list[str]:
    raw_pins = net.get("pins")
    if isinstance(raw_pins, list) and raw_pins:
        return [str(p).strip() for p in raw_pins if isinstance(p, str) and p.strip()]
    out: list[str] = []
    for key in ("from", "to"):
        val = net.get(key)
        if isinstance(val, str) and val.strip():
            out.append(val.strip())
    return out


def build_bom(
    expanded_spec: dict[str, Any],
    registry: StencilRegistry,
    group_by: str = "stencil",
) -> BomReport:
    """Build deterministic component BOM and wire/hose run schedules, excluding rail flags."""
    if group_by not in _VALID_GROUP_BY:
        raise SchemgridError(
            f"Invalid BOM group_by '{group_by}'.",
            code="INVALID_BOM_GROUP_BY",
            exit_code=2,
        )

    spec = expanded_spec
    zones_raw = spec.get("zones")
    if isinstance(zones_raw, dict) and any(
        isinstance(zcfg, dict) and bool(zcfg.get("instances"))
        for zcfg in zones_raw.values()
    ):
        spec, exp_diags = expand_templates(spec)
        if any(d.severity.lower() == "error" for d in exp_diags):
            raise SchemgridError(
                "Failed to expand templates before BOM generation.",
                code="TEMPLATE_ERROR",
                exit_code=2,
                diagnostics=exp_diags,
            )

    comps_raw = spec.get("components")
    components: dict[str, dict[str, Any]] = comps_raw if isinstance(comps_raw, dict) else {}

    rail_bind_map: dict[str, str] = {}
    single_port_map: dict[str, str] = {}
    comp_groups: dict[tuple[str, ...], dict[str, Any]] = {}

    for cid, comp in components.items():
        if not isinstance(comp, dict):
            continue
        sid = str(comp.get("stencil") or "").strip()
        if not sid:
            continue
        sdef = registry.resolve(sid, comp)
        if len(sdef.ports) == 1:
            single_port_map[cid] = next(iter(sdef.ports.keys()))
        if sdef.is_rail_flag:
            rail_bind_map[cid] = str(comp.get("bind_net") or "").strip()
            continue

        zone_id = str(comp.get("zone") or "").strip()
        size = str(comp.get("size") or "").strip()
        part_no = str(comp.get("part_no") or "").strip()
        note = str(comp.get("note") or "").strip()

        if group_by == "zone":
            key: tuple[str, ...] = (zone_id, sdef.stencil_id, size, part_no)
        else:
            key = (sdef.stencil_id, size, part_no)

        bucket = comp_groups.get(key)
        if bucket is None:
            bucket = {
                "designators": [],
                "zones": set(),
                "stencil_id": sdef.stencil_id,
                "display_name": sdef.display_name,
                "domain": sdef.domain,
                "size": size,
                "part_no": part_no,
                "notes": {},
            }
            comp_groups[key] = bucket

        bucket["designators"].append(cid)
        if zone_id:
            bucket["zones"].add(zone_id)
        if note:
            bucket["notes"][note] = None

    comp_rows: list[ComponentBomRow] = []
    for bucket in comp_groups.values():
        designators = tuple(sorted(bucket["designators"]))
        zones_tuple = tuple(sorted(bucket["zones"]))
        comp_rows.append(
            ComponentBomRow(
                designators=designators,
                zones=zones_tuple,
                stencil_id=bucket["stencil_id"],
                display_name=bucket["display_name"],
                domain=bucket["domain"],
                size=bucket["size"],
                part_no=bucket["part_no"],
                qty=len(designators),
                note="; ".join(bucket["notes"]),
            )
        )

    if group_by == "zone":
        comp_rows.sort(
            key=lambda r: (r.zones, r.domain, r.stencil_id, r.size, r.part_no, r.designators)
        )
    else:
        comp_rows.sort(
            key=lambda r: (r.domain, r.stencil_id, r.size, r.part_no, r.designators)
        )

    def _canonical_pin(raw_ref: str) -> tuple[str, str]:
        if "." in raw_ref:
            c_id, p_name = raw_ref.split(".", 1)
            return (c_id, f"{c_id}.{p_name}")
        if raw_ref in single_port_map:
            return (raw_ref, f"{raw_ref}.{single_port_map[raw_ref]}")
        return (raw_ref, raw_ref)

    bound_targets: set[str] = {bn for bn in rail_bind_map.values() if bn}
    nets_raw = spec.get("nets")
    nets_list: list[dict[str, Any]] = [n for n in nets_raw if isinstance(n, dict)] if isinstance(nets_raw, list) else []

    run_buckets: dict[tuple[bool, str], dict[str, Any]] = {}
    run_order: list[tuple[bool, str]] = []

    for idx, net in enumerate(nets_list):
        if net.get("auto_generated") is True:
            continue
        style = str(net.get("style") or "WIRE_SIG").strip()
        if style in ("THREAD_GAP", "THREAD_JOINT"):
            continue

        net_id = str(net.get("id") or f"net_{idx}").strip()
        raw_pins = _extract_raw_pins(net)
        canon_pairs = [_canonical_pin(p) for p in raw_pins]

        bound_rail_name: str | None = None
        for cid, _ in canon_pairs:
            bn = rail_bind_map.get(cid, "")
            if bn:
                bound_rail_name = bn
                break
        if bound_rail_name is None and net_id in bound_targets:
            bound_rail_name = net_id

        if bound_rail_name is not None:
            lkey = (True, bound_rail_name)
            display_net_id = bound_rail_name
        else:
            lkey = (False, f"__net_{idx}_{net_id}")
            display_net_id = net_id

        label = str(net.get("label") or "").strip()
        size = str(net.get("size") or "").strip()
        cut_length = str(net.get("cut_length") or "").strip()
        note = str(net.get("note") or "").strip()

        if (not size or not cut_length) and ("HOSE" in style.upper() or "hose" in label.lower()):
            parsed_size, parsed_cut = _parse_hose_shorthand(label)
            if not size and parsed_size:
                size = parsed_size
            if not cut_length and parsed_cut:
                cut_length = parsed_cut

        raw_via = net.get("via")
        vias = [str(v).strip() for v in raw_via if isinstance(v, str) and v.strip()] if isinstance(raw_via, list) else []

        bucket = run_buckets.get(lkey)
        if bucket is None:
            bucket = {
                "is_unified": lkey[0],
                "net_id": display_net_id,
                "style": style,
                "label": label,
                "size": size,
                "cut_length": cut_length,
                "func_pins": {},
                "rail_pins": {},
                "all_pins": {},
                "vias": {},
                "notes": {},
            }
            run_buckets[lkey] = bucket
            run_order.append(lkey)
        else:
            if not bucket["label"] and label:
                bucket["label"] = label
            if not bucket["size"] and size:
                bucket["size"] = size
            if not bucket["cut_length"] and cut_length:
                bucket["cut_length"] = cut_length

        for cid, cref in canon_pairs:
            if cref:
                bucket["all_pins"][cref] = None
                if cid in rail_bind_map:
                    bucket["rail_pins"][cref] = None
                else:
                    bucket["func_pins"][cref] = None

        for v in vias:
            if v:
                bucket["vias"][v] = None
        if note:
            bucket["notes"][note] = None

    run_rows: list[RunScheduleRow] = []
    for lkey in run_order:
        bucket = run_buckets[lkey]
        if bucket["is_unified"]:
            if len(bucket["func_pins"]) >= 2:
                final_pins: list[str] = list(bucket["func_pins"])
            else:
                final_pins = list(bucket["func_pins"]) + list(bucket["rail_pins"])
        else:
            final_pins = list(bucket["all_pins"])

        from_ref = final_pins[0] if final_pins else ""
        to_ref = ", ".join(final_pins[1:]) if len(final_pins) > 1 else ""
        run_rows.append(
            RunScheduleRow(
                net_id=bucket["net_id"],
                style=bucket["style"],
                domain=_infer_style_domain(bucket["style"]),
                label=bucket["label"],
                size=bucket["size"],
                cut_length=bucket["cut_length"],
                from_ref=from_ref,
                via=tuple(bucket["vias"]),
                to_ref=to_ref,
                pins=tuple(final_pins),
                note="; ".join(bucket["notes"]),
            )
        )

    title = str(spec.get("title") or "").strip()
    return BomReport(
        title=title,
        group_by=group_by,
        components=tuple(comp_rows),
        runs=tuple(run_rows),
    )


def _md_cell(val: Any) -> str:
    return (
        str(val)
        .replace("\r\n", " ")
        .replace("\n", " ")
        .replace("\r", " ")
        .replace("|", r"\|")
    )


def format_bom(report: BomReport, fmt: str = "md") -> str:
    """Serialize a BomReport to GFM Markdown (escaping pipes), RFC-4180 CSV, or JSON."""
    if fmt not in _VALID_FORMATS:
        raise SchemgridError(
            f"Invalid BOM format '{fmt}'.",
            code="INVALID_BOM_FORMAT",
            exit_code=2,
        )

    if fmt == "md":
        lines: list[str] = []
        if report.title:
            lines.append(f"# {_md_cell(report.title)}")
            lines.append("")
        lines.append("## Component & Fitting BOM")
        lines.append("")
        lines.append(
            "| Designator(s) | Zone | Component | Stencil | Size | Part No | Qty | Note |"
        )
        lines.append("| :--- | :--- | :--- | :--- | :--- | :--- | ---: | :--- |")
        for row in report.components:
            cells = (
                _md_cell(", ".join(row.designators)),
                _md_cell(", ".join(row.zones)),
                _md_cell(row.display_name),
                _md_cell(row.stencil_id),
                _md_cell(row.size),
                _md_cell(row.part_no),
                _md_cell(row.qty),
                _md_cell(row.note),
            )
            lines.append("| " + " | ".join(cells) + " |")
        lines.append("")
        lines.append("## Wire & Hose Run Schedule")
        lines.append("")
        lines.append("| Net ID | Style | Label | Size | Cut Length | From | Via | To |")
        lines.append("| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |")
        for rrow in report.runs:
            rcells = (
                _md_cell(rrow.net_id),
                _md_cell(rrow.style),
                _md_cell(rrow.label),
                _md_cell(rrow.size),
                _md_cell(rrow.cut_length),
                _md_cell(rrow.from_ref),
                _md_cell(", ".join(rrow.via)),
                _md_cell(rrow.to_ref),
            )
            lines.append("| " + " | ".join(rcells) + " |")
        return "\n".join(lines) + "\n"

    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(
            ("Designator(s)", "Zone", "Component", "Stencil", "Size", "Part No", "Qty", "Note")
        )
        for row in report.components:
            writer.writerow(
                (
                    ", ".join(row.designators),
                    ", ".join(row.zones),
                    row.display_name,
                    row.stencil_id,
                    row.size,
                    row.part_no,
                    row.qty,
                    row.note,
                )
            )
        writer.writerow(())
        writer.writerow(
            ("Net ID", "Style", "Label", "Size", "Cut Length", "From", "Via", "To", "Note")
        )
        for rrow in report.runs:
            writer.writerow(
                (
                    rrow.net_id,
                    rrow.style,
                    rrow.label,
                    rrow.size,
                    rrow.cut_length,
                    rrow.from_ref,
                    ", ".join(rrow.via),
                    rrow.to_ref,
                    rrow.note,
                )
            )
        return buf.getvalue()

    payload = {
        "title": report.title,
        "group_by": report.group_by,
        "components": [
            {
                "designators": list(row.designators),
                "zones": list(row.zones),
                "stencil_id": row.stencil_id,
                "display_name": row.display_name,
                "domain": row.domain,
                "size": row.size,
                "part_no": row.part_no,
                "qty": row.qty,
                "note": row.note,
            }
            for row in report.components
        ],
        "runs": [
            {
                "net_id": rrow.net_id,
                "style": rrow.style,
                "domain": rrow.domain,
                "label": rrow.label,
                "size": rrow.size,
                "cut_length": rrow.cut_length,
                "from_ref": rrow.from_ref,
                "via": list(rrow.via),
                "to_ref": rrow.to_ref,
                "pins": list(rrow.pins),
                "note": rrow.note,
            }
            for rrow in report.runs
        ],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
