from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

_SRC_DIR = str(Path(__file__).resolve().parents[1] / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from schemgrid.bom import build_bom
from schemgrid.layout import resolve_layout
from schemgrid.linter import (
    check_port_mating,
    measure_rotated_text_box,
    place_labels_and_lint,
    placed_labels_overlap_obb,
)
from schemgrid.router import (
    BRIDGE_RADIUS_PX,
    JUNCTION_RADIUS_PX,
    LEGEND_ROW_HEIGHT_PX,
    compute_chrome_boxes,
    resolve_all_geometries,
    route_schematic,
)
from schemgrid.schema import CELL_PX, TRACK_PX
from schemgrid.stencils import ResolvedPort, StencilRegistry, load_theme


def _compile_pipeline(spec: dict, *, max_crossings: int = 3):
    reg = StencilRegistry()
    theme = load_theme()
    resolved, layout_diags = resolve_layout(
        spec,
        footprint_fn=reg.make_footprint_fn(),
        port_lookup_fn=reg.make_port_lookup_fn(spec.get("components", {})),
    )
    geoms = resolve_all_geometries(resolved, reg)
    routing, route_diags = route_schematic(spec, resolved, geoms, theme)
    report = place_labels_and_lint(
        spec,
        resolved,
        geoms,
        routing,
        theme,
        route_diagnostics=list(layout_diags) + list(route_diags),
        max_crossings=max_crossings,
    )
    return resolved, geoms, routing, route_diags, report


def _expand_unit_edges(routing) -> dict[tuple[tuple[int, int], tuple[int, int]], list[str]]:
    edges: dict[tuple[tuple[int, int], tuple[int, int]], list[str]] = {}
    for nid, rnet in routing.nets.items():
        for seg in rnet.segments:
            if seg.is_stub or seg.start_subgrid is None or seg.end_subgrid is None:
                continue
            u0, v0 = seg.start_subgrid
            u1, v1 = seg.end_subgrid
            if u0 == u1:
                step = 1 if v1 > v0 else -1
                cur = v0
                while cur != v1:
                    a = (u0, cur)
                    b = (u0, cur + step)
                    key = (a, b) if a < b else (b, a)
                    edges.setdefault(key, []).append(nid)
                    cur += step
            else:
                step = 1 if u1 > u0 else -1
                cur = u0
                while cur != u1:
                    a = (cur, v0)
                    b = (cur + step, v0)
                    key = (a, b) if a < b else (b, a)
                    edges.setdefault(key, []).append(nid)
                    cur += step
    return edges


def _segment_strictly_intersects_box(
    seg_bbox: tuple[float, float, float, float],
    box: tuple[float, float, float, float],
) -> bool:
    sx0, sy0, sx1, sy1 = seg_bbox
    bx0, by0, bx1, by1 = box
    if abs(sy0 - sy1) <= 1e-6:
        return (by0 + 1e-6 < sy0 < by1 - 1e-6) and (min(sx1, bx1) - max(sx0, bx0) > 1e-6)
    if abs(sx0 - sx1) <= 1e-6:
        return (bx0 + 1e-6 < sx0 < bx1 - 1e-6) and (min(sy1, by1) - max(sy0, by0) > 1e-6)
    return (min(sx1, bx1) - max(sx0, bx0) > 1e-6) and (min(sy1, by1) - max(sy0, by0) > 1e-6)


class TestSteinerJunctionsAndCrossings(unittest.TestCase):
    def test_steiner_t_dot_and_four_way_staggered_dual_t(self) -> None:
        spec_3pin = {
            "schema_version": "0.1",
            "components": {
                "P1": {"stencil": "spst_switch", "pos": [0.0, 0.0]},
                "P2": {"stencil": "indicator_lamp", "pos": [6.0, 0.0]},
                "P3": {"stencil": "dc_source", "pos": [3.0, -2.0]},
            },
            "nets": [
                {
                    "id": "GND_BUS",
                    "pins": ["P1.out", "P2.in", "P3.neg"],
                    "style": "WIRE_GND",
                }
            ],
        }
        _, _, routing3, route_diags3, _ = _compile_pipeline(spec_3pin)
        self.assertEqual(route_diags3, [])
        rnet3 = routing3.nets["GND_BUS"]
        self.assertEqual(len(rnet3.junctions), 1)
        self.assertEqual(rnet3.junctions[0].degree, 3)
        self.assertEqual(rnet3.junctions[0].radius_px, JUNCTION_RADIUS_PX)

        spec_4pin = {
            "schema_version": "0.1",
            "components": {
                "P1": {"stencil": "spst_switch", "pos": [0.0, 0.0]},
                "P2": {"stencil": "indicator_lamp", "pos": [6.0, 0.0]},
                "P3": {"stencil": "dc_source", "pos": [3.0, -2.0]},
                "P4": {"stencil": "dc_source", "pos": [3.0, 2.0]},
            },
            "nets": [
                {
                    "id": "GND_BUS",
                    "pins": ["P1.out", "P2.in", "P3.neg", "P4.pos"],
                    "style": "WIRE_GND",
                }
            ],
        }
        _, _, routing4, route_diags4, _ = _compile_pipeline(spec_4pin)
        self.assertEqual(route_diags4, [])
        rnet4 = routing4.nets["GND_BUS"]
        self.assertEqual(len(rnet4.junctions), 2)
        for jdot in rnet4.junctions:
            self.assertEqual(jdot.degree, 3)
            self.assertEqual(jdot.radius_px, JUNCTION_RADIUS_PX)
        j0, j1 = rnet4.junctions[0].center_px, rnet4.junctions[1].center_px
        dist_px = math.hypot(j1[0] - j0[0], j1[1] - j0[1])
        self.assertGreaterEqual(dist_px, float(TRACK_PX) - 1e-6)

    def test_distinct_net_perpendicular_crossing_bridge_and_zero_collinear_overlap(self) -> None:
        spec = {
            "schema_version": "0.1",
            "components": {
                "W_L": {"stencil": "spst_switch", "pos": [0.0, 2.0]},
                "W_R": {"stencil": "indicator_lamp", "pos": [8.0, 2.0]},
                "V_T": {"stencil": "dc_source", "pos": [4.0, 0.0]},
                "V_B": {"stencil": "dc_source", "pos": [4.0, 4.0]},
            },
            "nets": [
                {"id": "H_NET", "from": "W_L.out", "to": "W_R.in", "style": "WIRE_PWR"},
                {"id": "V_NET", "from": "V_T.neg", "to": "V_B.pos", "style": "WIRE_SIG"},
            ],
        }
        _, _, routing, route_diags, _ = _compile_pipeline(spec)
        self.assertEqual(route_diags, [])
        self.assertEqual(len(routing.crossing_bridges), 1)
        bridge = routing.crossing_bridges[0]
        self.assertEqual(bridge.horizontal_net_id, "H_NET")
        self.assertEqual(bridge.vertical_net_id, "V_NET")
        self.assertEqual(bridge.later_net_id, "V_NET")
        self.assertEqual(bridge.radius_px, BRIDGE_RADIUS_PX)
        self.assertEqual(routing.nets["H_NET"].crossings, 1)
        self.assertEqual(routing.nets["V_NET"].crossings, 1)

        unit_edges = _expand_unit_edges(routing)
        for owners in unit_edges.values():
            self.assertEqual(len(set(owners)), 1)

    def test_port_axis_turn_penalties_prefer_outer_l_sweep_and_preserve_t_taps(self) -> None:
        spec_sweeps = {
            "schema_version": "0.1",
            "components": {
                "FLR_L": {
                    "stencil": "hex_nipple_npt_sae45",
                    "pos": [4.0, 0.0],
                    "flip_x": True,
                    "size": '3/8"',
                    "nc_ports": ["inlet"],
                },
                "JMP_L": {
                    "stencil": "hex_nipple_npt_sae45",
                    "pos": [0.0, 4.0],
                    "rot": 270,
                    "size": '3/8"',
                    "nc_ports": ["inlet"],
                },
                "FLR_R": {
                    "stencil": "hex_nipple_npt_sae45",
                    "pos": [8.0, 0.0],
                    "size": '3/8"',
                    "nc_ports": ["inlet"],
                },
                "JMP_R": {
                    "stencil": "hex_nipple_npt_sae45",
                    "pos": [12.0, 4.0],
                    "rot": 270,
                    "size": '3/8"',
                    "nc_ports": ["inlet"],
                },
            },
            "nets": [
                {"id": "SWEEP_L", "from": "FLR_L.outlet", "to": "JMP_L.outlet", "style": "HOSE_FLEX_LP"},
                {"id": "SWEEP_R", "from": "FLR_R.outlet", "to": "JMP_R.outlet", "style": "HOSE_FLEX_LP"},
            ],
        }
        _, _, routing_s, route_diags_s, report_s = _compile_pipeline(spec_sweeps)
        self.assertEqual(route_diags_s, [])
        self.assertEqual(report_s.error_count, 0)

        segs_l = [s for s in routing_s.nets["SWEEP_L"].segments if not s.is_stub]
        segs_r = [s for s in routing_s.nets["SWEEP_R"].segments if not s.is_stub]
        self.assertEqual(len(segs_l), 2)
        self.assertEqual(len(segs_r), 2)
        self.assertEqual({s.orientation for s in segs_l}, {"H", "V"})
        self.assertEqual({s.orientation for s in segs_r}, {"H", "V"})
        self.assertEqual(segs_l[0].end_px, (0.0, 0.0))
        self.assertEqual(segs_r[0].end_px, (480.0, 0.0))

        spec_tap = {
            "schema_version": "0.1",
            "components": {
                "A": {"stencil": "spst_switch", "pos": [0.0, 0.0], "nc_ports": ["in"]},
                "B": {"stencil": "indicator_lamp", "pos": [6.0, 0.0], "nc_ports": ["out"]},
                "C": {"stencil": "dc_source", "pos": [3.0, -3.0], "nc_ports": ["pos"]},
            },
            "nets": [
                {"id": "TRUNK_T", "pins": ["A.out", "B.in", "C.neg"], "style": "WIRE_PWR"}
            ],
        }
        _, _, routing_t, route_diags_t, _ = _compile_pipeline(spec_tap)
        self.assertEqual(route_diags_t, [])
        rnet_t = routing_t.nets["TRUNK_T"]
        self.assertEqual(len(rnet_t.junctions), 1)
        self.assertEqual(rnet_t.junctions[0].degree, 3)
        tap_segs = [s for s in rnet_t.segments if not s.is_stub and s.branch_index == 1]
        self.assertEqual(len(tap_segs), 1)
        self.assertEqual(tap_segs[0].orientation, "V")


class TestPortalsZonesAndVirtualRails(unittest.TestCase):
    def test_via_portal_transverse_slot_ordering_and_zero_crossings(self) -> None:
        spec = {
            "schema_version": "0.1",
            "zones": {
                "Z_LEFT": {"origin": [0.0, 0.0], "border": "dashed"},
                "Z_RIGHT": {
                    "border": "dashed",
                    "dock": {"dir": "right_of", "of_zone": "Z_LEFT", "gap": 2.0, "align_y": "top"},
                },
            },
            "components": {
                "S1": {"stencil": "spst_switch", "zone": "Z_LEFT", "pos": [0.0, 0.0]},
                "S2": {"stencil": "spst_switch", "zone": "Z_LEFT", "pos": [0.0, 2.0]},
                "S3": {"stencil": "spst_switch", "zone": "Z_LEFT", "pos": [0.0, 4.0]},
                "BULK_1": {
                    "stencil": "bulkhead_pass",
                    "zone": "Z_LEFT",
                    "zone_edge": "E",
                    "pos": [0.0, 2.0],
                },
                "L1": {"stencil": "indicator_lamp", "zone": "Z_RIGHT", "pos": [0.0, 0.0]},
                "L2": {"stencil": "indicator_lamp", "zone": "Z_RIGHT", "pos": [0.0, 2.0]},
                "L3": {"stencil": "indicator_lamp", "zone": "Z_RIGHT", "pos": [0.0, 4.0]},
            },
            "nets": [
                {"id": "N_BOT", "from": "S3.out", "to": "L3.in", "style": "WIRE_SIG", "via": ["BULK_1"]},
                {"id": "N_TOP", "from": "S1.out", "to": "L1.in", "style": "WIRE_SIG", "via": ["BULK_1"]},
                {"id": "N_MID", "from": "S2.out", "to": "L2.in", "style": "WIRE_SIG", "via": ["BULK_1"]},
            ],
        }
        _, _, routing, route_diags, _ = _compile_pipeline(spec)
        self.assertEqual(route_diags, [])
        self.assertEqual(routing.nets["N_TOP"].portal_slots["BULK_1"], 0)
        self.assertEqual(routing.nets["N_MID"].portal_slots["BULK_1"], 1)
        self.assertEqual(routing.nets["N_BOT"].portal_slots["BULK_1"], 2)
        self.assertEqual(len(routing.crossing_bridges), 0)

    def test_portal_apron_prevents_middle_slot_corner_blockade_and_allows_perpendicular_cross(
        self,
    ) -> None:
        """Verify multi-slot portal aprons block foreign corners while allowing perpendicular bridges."""
        spec_h = {
            "schema_version": "0.1",
            "components": {
                "J_SRC": {
                    "stencil": "plug_connector",
                    "pos": [0.0, 4.0],
                    "pins": ["1", "2", "3", "4"],
                    "sides": "single",
                },
                "GROM": {"stencil": "grommet", "pos": [6.0, 3.25]},
                "J_DST": {
                    "stencil": "receptacle_connector",
                    "pos": [12.0, 4.0],
                    "pins": ["1", "2", "3", "4"],
                    "sides": "single",
                },
                "V_TOP": {"stencil": "dc_source", "pos": [5.0, 0.0], "nc_ports": ["pos"]},
                "V_BOT": {"stencil": "dc_source", "pos": [5.0, 8.0], "nc_ports": ["neg"]},
            },
            "nets": [
                {"id": "X_VERT", "from": "V_TOP.neg", "to": "V_BOT.pos", "style": "WIRE_GND"},
                *[
                    {
                        "id": f"N{i}",
                        "from": f"J_SRC.{i}",
                        "to": f"J_DST.{i}",
                        "style": "WIRE_SIG",
                        "via": ["GROM"],
                    }
                    for i in range(1, 5)
                ],
            ],
        }
        _, _, routing_h, route_diags_h, report_h = _compile_pipeline(spec_h, max_crossings=6)
        self.assertEqual(route_diags_h, [])
        self.assertEqual(report_h.error_count, 0)
        self.assertEqual(
            [routing_h.nets[f"N{i}"].portal_slots["GROM"] for i in range(1, 5)],
            [0, 1, 2, 3],
        )
        x_vert_bridges = [
            b for b in routing_h.crossing_bridges if b.vertical_net_id == "X_VERT"
        ]
        self.assertEqual(len(x_vert_bridges), 4)
        self.assertEqual(
            {b.horizontal_net_id for b in x_vert_bridges},
            {"N1", "N2", "N3", "N4"},
        )
        for bridge in x_vert_bridges:
            self.assertEqual(bridge.subgrid[0], 20)
        for owners in _expand_unit_edges(routing_h).values():
            self.assertEqual(len(set(owners)), 1)

        spec_v = {
            "schema_version": "0.1",
            "components": {
                "SRC_0": {"stencil": "dc_source", "pos": [3.0, 0.0], "nc_ports": ["pos"]},
                "SRC_1": {"stencil": "dc_source", "pos": [5.0, 0.0], "nc_ports": ["pos"]},
                "SRC_2": {"stencil": "dc_source", "pos": [7.0, 0.0], "nc_ports": ["pos"]},
                "BULK_V": {"stencil": "bulkhead_pass", "pos": [3.0, 5.0], "rot": 90},
                "DST_0": {"stencil": "dc_source", "pos": [2.0, 10.0], "nc_ports": ["neg"]},
                "DST_1": {"stencil": "dc_source", "pos": [4.0, 10.0], "nc_ports": ["neg"]},
                "DST_2": {"stencil": "dc_source", "pos": [6.0, 10.0], "nc_ports": ["neg"]},
            },
            "nets": [
                {
                    "id": f"V_NET_{i}",
                    "from": f"SRC_{i}.neg",
                    "to": f"DST_{i}.pos",
                    "style": "WIRE_SIG",
                    "via": ["BULK_V"],
                }
                for i in range(3)
            ],
        }
        _, _, routing_v, route_diags_v, report_v = _compile_pipeline(spec_v)
        self.assertEqual(route_diags_v, [])
        self.assertEqual(report_v.error_count, 0)
        self.assertEqual(
            [routing_v.nets[f"V_NET_{i}"].portal_slots["BULK_V"] for i in range(3)],
            [0, 1, 2],
        )
        for owners in _expand_unit_edges(routing_v).values():
            self.assertEqual(len(set(owners)), 1)

    def test_zone_wall_penalty_versus_border_none(self) -> None:
        def _build_wall_spec(border_mode: str) -> dict:
            return {
                "schema_version": "0.1",
                "zones": {
                    "Z_BARRIER": {
                        "origin": [0.0, 0.0],
                        "bounds": [0.0, 0.5, 3.0, 1.0],
                        "border": border_mode,
                    }
                },
                "components": {
                    "SW1": {"stencil": "spst_switch", "pos": [-2.0, 0.75]},
                    "L1": {"stencil": "indicator_lamp", "pos": [5.0, 0.75]},
                },
                "nets": [
                    {"id": "FEED", "from": "SW1.out", "to": "L1.in", "style": "WIRE_PWR"}
                ],
            }

        _, _, r_dashed, diags_d, _ = _compile_pipeline(_build_wall_spec("dashed"))
        _, _, r_solid, diags_s, _ = _compile_pipeline(_build_wall_spec("solid"))
        _, _, r_none, diags_n, _ = _compile_pipeline(_build_wall_spec("none"))
        self.assertEqual(diags_d, [])
        self.assertEqual(diags_s, [])
        self.assertEqual(diags_n, [])

        segs_dashed = [s for s in r_dashed.nets["FEED"].segments if not s.is_stub]
        segs_solid = [s for s in r_solid.nets["FEED"].segments if not s.is_stub]
        segs_none = [s for s in r_none.nets["FEED"].segments if not s.is_stub]

        self.assertGreater(len(segs_dashed), 1)
        self.assertGreater(len(segs_solid), 1)
        self.assertEqual(len(segs_none), 1)

    def test_virtual_rail_partitioning_bind_net_and_pins(self) -> None:
        spec = {
            "schema_version": "0.1",
            "zones": {
                "Z_A": {"origin": [0.0, 0.0], "border": "dashed"},
                "Z_B": {
                    "border": "dashed",
                    "dock": {"dir": "right_of", "of_zone": "Z_A", "gap": 4.0, "align_y": "top"},
                },
            },
            "components": {
                "L_A": {"stencil": "indicator_lamp", "zone": "Z_A", "pos": [0.0, 0.0]},
                "GND_1": {
                    "stencil": "gnd_chassis",
                    "zone": "Z_A",
                    "pos": [0.0, 2.0],
                    "bind_net": "GND_BUS",
                },
                "L_B": {"stencil": "indicator_lamp", "zone": "Z_B", "pos": [0.0, 0.0]},
                "GND_2": {
                    "stencil": "gnd_chassis",
                    "zone": "Z_B",
                    "pos": [0.0, 2.0],
                    "bind_net": "GND_BUS",
                },
            },
            "nets": [
                {
                    "id": "GND_BUS",
                    "pins": ["L_A.out", "L_B.out", "GND_1.pin"],
                    "style": "WIRE_GND",
                }
            ],
        }
        resolved, _, routing, route_diags, report = _compile_pipeline(spec)
        self.assertEqual(route_diags, [])
        rnet = routing.nets["GND_BUS"]
        self.assertEqual(rnet.partition_count, 2)

        za = resolved.zones["Z_A"].global_bounds
        zb = resolved.zones["Z_B"].global_bounds
        gap_mid_x = 0.5 * ((za[0] + za[2]) + zb[0]) * float(CELL_PX)
        for seg in rnet.segments:
            sx0, _, sx1, _ = seg.bbox_px
            self.assertFalse(sx0 < gap_mid_x < sx1)

        dangling_targets = {d.target_id for d in report.diagnostics if d.code == "DANGLING_PORT"}
        self.assertNotIn("GND_1.pin", dangling_targets)
        self.assertNotIn("GND_2.pin", dangling_targets)


class TestChromeReservationAndThreadGap(unittest.TestCase):
    def test_chrome_obstacle_reservation_and_detour(self) -> None:
        base_spec_2 = {
            "schema_version": "0.1",
            "symbol_legend": {"enabled": True, "pos": [3.0, -0.5], "title": "KEY"},
            "components": {
                "SW1": {"stencil": "spst_switch", "pos": [0.0, 0.0]},
                "L1": {"stencil": "indicator_lamp", "pos": [10.0, 0.0]},
            },
            "nets": [],
        }
        reg = StencilRegistry()
        theme = load_theme()
        res2, _ = resolve_layout(base_spec_2, footprint_fn=reg.make_footprint_fn())
        g2 = resolve_all_geometries(res2, reg)
        chrome2 = compute_chrome_boxes(base_spec_2, res2, g2, theme)
        self.assertIn("symbol_legend", chrome2)
        h2 = chrome2["symbol_legend"].bbox_px[3] - chrome2["symbol_legend"].bbox_px[1]
        self.assertEqual(chrome2["symbol_legend"].meta["row_count"], 2)
        self.assertEqual(h2, math.ceil((32.0 + 2.0 * LEGEND_ROW_HEIGHT_PX) / 10.0) * 10.0)

        spec_3 = {
            "schema_version": "0.1",
            "title": "TEST SCHEMATIC",
            "symbol_legend": {"enabled": True, "pos": [3.0, -0.5], "title": "KEY"},
            "title_block": {"style": "iso_frame", "drawing_no": "SG-100", "rev": "A"},
            "zones": {
                "Z1": {"origin": [0.0, 0.0], "bounds": [-1.0, -1.0, 14.0, 8.0], "border": "none"}
            },
            "components": {
                "SW1": {"stencil": "spst_switch", "zone": "Z1", "pos": [0.0, 0.0]},
                "L1": {"stencil": "indicator_lamp", "zone": "Z1", "pos": [10.0, 0.0]},
                "F1": {"stencil": "fuse", "zone": "Z1", "pos": [6.0, 6.0]},
                "DC1": {"stencil": "dc_source", "zone": "Z1", "pos": [10.5, 3.0]},
            },
            "nets": [
                {"id": "N_TOP", "from": "SW1.out", "to": "L1.in", "style": "WIRE_PWR"},
                {"id": "N_BOT", "from": "DC1.neg", "to": "F1.out", "style": "WIRE_SIG"},
            ],
        }
        _, _, routing, route_diags, report = _compile_pipeline(spec_3)
        self.assertEqual(route_diags, [])
        self.assertEqual(report.error_count, 0)
        self.assertIn("symbol_legend", routing.chrome_boxes)
        self.assertIn("title_block", routing.chrome_boxes)

        leg_box = routing.chrome_boxes["symbol_legend"]
        tb_box = routing.chrome_boxes["title_block"]
        self.assertEqual(leg_box.meta["row_count"], 4)
        self.assertEqual(
            leg_box.bbox_px[3] - leg_box.bbox_px[1],
            math.ceil((32.0 + 4.0 * LEGEND_ROW_HEIGHT_PX) / 10.0) * 10.0,
        )

        top_non_stub = [s for s in routing.nets["N_TOP"].segments if not s.is_stub]
        self.assertGreater(len(top_non_stub), 1)

        for rnet in routing.nets.values():
            for seg in rnet.segments:
                if seg.is_stub:
                    continue
                self.assertFalse(_segment_strictly_intersects_box(seg.bbox_px, leg_box.bbox_px))
                self.assertFalse(_segment_strictly_intersects_box(seg.bbox_px, tb_box.bbox_px))

    def test_thread_gap_zero_stroke_and_misaligned_warning(self) -> None:
        aligned_spec = {
            "schema_version": "0.1",
            "zones": {
                "STACK": {
                    "origin": [0.0, 0.0],
                    "border": "none",
                    "arrange": [
                        {
                            "kind": "hstack",
                            "at": [0.0, 0.0],
                            "gap": 0.0,
                            "connect_style": "THREAD_GAP",
                            "items": ["V1", "N1", "V2"],
                        }
                    ],
                }
            },
            "components": {
                "V1": {"stencil": "ball_valve", "zone": "STACK", "size": '1/2"'},
                "N1": {"stencil": "hex_nipple_npt", "zone": "STACK", "size": '1/2"'},
                "V2": {"stencil": "globe_valve", "zone": "STACK", "size": '1/2"'},
            },
            "nets": [],
        }
        _, _, routing, route_diags, report = _compile_pipeline(aligned_spec)
        self.assertEqual(route_diags, [])
        self.assertEqual(len(routing.nets), 2)
        for rnet in routing.nets.values():
            self.assertEqual(rnet.style, "THREAD_GAP")
            self.assertFalse(rnet.visible)
            self.assertEqual(rnet.segments, ())
            self.assertTrue(rnet.auto_generated)
        pill_or_badge = [
            lbl for lbl in report.placed_labels if lbl.kind in ("net_pill", "net_badge")
        ]
        self.assertEqual(pill_or_badge, [])
        self.assertEqual(report.error_count, 0)

        misaligned_spec = {
            "schema_version": "0.1",
            "components": {
                "N1": {"stencil": "hex_nipple_npt", "pos": [0.0, 0.0], "size": '1/2"'},
                "V1": {"stencil": "globe_valve", "pos": [2.0, 1.0], "size": '1/2"'},
            },
            "nets": [
                {"id": "BAD_GAP", "from": "N1.east", "to": "V1.inlet", "style": "THREAD_GAP"}
            ],
        }
        _, _, routing_m, route_diags_m, _ = _compile_pipeline(misaligned_spec)
        self.assertEqual(routing_m.nets["BAD_GAP"].segments, ())
        self.assertFalse(routing_m.nets["BAD_GAP"].visible)
        mis_diags = [d for d in route_diags_m if d.code == "THREAD_GAP_MISALIGNED"]
        self.assertEqual(len(mis_diags), 1)
        self.assertEqual(mis_diags[0].severity, "warning")


class TestTwoAxisPortMatingValidator(unittest.TestCase):
    def test_sae45_orientation_mismatch_flip_x_fix_and_hose_pass(self) -> None:
        p_sae = ResolvedPort(
            name="outlet",
            raw_px=(20.0, 0.0),
            stub_subgrid=(3, 0),
            stub_px=(30.0, 0.0),
            dir="E",
            mate_kind="SAE45_M",
            mate_size="3/8",
        )
        p_nptf = ResolvedPort(
            name="west",
            raw_px=(20.0, 0.0),
            stub_subgrid=(1, 0),
            stub_px=(10.0, 0.0),
            dir="W",
            mate_kind="NPT_F",
            mate_size="3/8",
        )
        direct_diag = check_port_mating(p_sae, p_nptf, "DIRECT_CHECK")
        self.assertIsNotNone(direct_diag)
        assert direct_diag is not None
        self.assertEqual(direct_diag.code, "MATING_MISMATCH")
        self.assertEqual(direct_diag.severity, "error")

        spec_bad = {
            "schema_version": "0.1",
            "components": {
                "NIP": {"stencil": "hex_nipple_npt_sae45", "pos": [0.0, 0.0], "size": '3/8"'},
                "TEE": {"stencil": "tee_fitting", "pos": [1.0, 0.0], "size": '3/8"'},
            },
            "nets": [
                {"id": "J1", "from": "NIP.outlet", "to": "TEE.west", "style": "THREAD_GAP"}
            ],
        }
        _, _, _, _, report_bad = _compile_pipeline(spec_bad)
        mismatches = [d for d in report_bad.diagnostics if d.code == "MATING_MISMATCH"]
        self.assertEqual(len(mismatches), 1)
        self.assertEqual(mismatches[0].severity, "error")
        self.assertIn("flip_x", mismatches[0].remedy or "")
        self.assertIn("rot", mismatches[0].remedy or "")

        spec_fixed = {
            "schema_version": "0.1",
            "components": {
                "VALVE": {"stencil": "ball_valve", "pos": [-3.0, 0.0], "size": '3/8"'},
                "NIP": {
                    "stencil": "hex_nipple_npt_sae45",
                    "pos": [0.0, 0.0],
                    "flip_x": True,
                    "size": '3/8"',
                },
                "TEE": {"stencil": "tee_fitting", "pos": [1.0, 0.0], "size": '3/8"'},
            },
            "nets": [
                {"id": "J1", "from": "NIP.inlet", "to": "TEE.west", "style": "THREAD_GAP"},
                {"id": "H1", "from": "VALVE.outlet", "to": "NIP.outlet", "style": "HOSE_FLEX_LP"},
            ],
        }
        _, _, _, _, report_fixed = _compile_pipeline(spec_fixed)
        mismatches_fixed = [d for d in report_fixed.diagnostics if d.code == "MATING_MISMATCH"]
        self.assertEqual(mismatches_fixed, [])
        self.assertEqual(report_fixed.error_count, 0)
        self.assertTrue(report_fixed.ok)

    def test_nominal_size_mismatch_and_reducer_remediation(self) -> None:
        spec_mismatch = {
            "schema_version": "0.1",
            "components": {
                "CRS": {"stencil": "cross_fitting", "pos": [0.0, 0.0], "size": '1/2"'},
                "VLV": {"stencil": "globe_valve", "pos": [3.0, 0.0], "size": '3/8"'},
            },
            "nets": [
                {"id": "P1", "from": "CRS.east", "to": "VLV.inlet", "style": "PIPE_SUPPLY_PRI"}
            ],
        }
        _, _, _, _, rep_bad = _compile_pipeline(spec_mismatch)
        mismatches = [d for d in rep_bad.diagnostics if d.code == "MATING_MISMATCH"]
        self.assertEqual(len(mismatches), 1)
        self.assertEqual(mismatches[0].severity, "error")
        self.assertIn("reducing_bushing_npt", mismatches[0].remedy or "")
        self.assertIn("reducing_hex_nipple_npt", mismatches[0].remedy or "")

        spec_bushing = {
            "schema_version": "0.1",
            "zones": {
                "LINE": {
                    "origin": [0.0, 0.0],
                    "border": "none",
                    "arrange": [
                        {
                            "kind": "hstack",
                            "at": [0.0, 0.0],
                            "gap": 0.0,
                            "connect_style": "THREAD_GAP",
                            "items": ["CRS", "BUSH", "NIP", "VLV"],
                        }
                    ],
                }
            },
            "components": {
                "CRS": {"stencil": "cross_fitting", "zone": "LINE", "size": '1/2"'},
                "BUSH": {"stencil": "reducing_bushing_npt", "zone": "LINE", "size": '1/2"x3/8"'},
                "NIP": {"stencil": "hex_nipple_npt", "zone": "LINE", "size": '3/8"'},
                "VLV": {"stencil": "globe_valve", "zone": "LINE", "size": '3/8"'},
            },
            "nets": [],
        }
        _, _, _, _, rep_bush = _compile_pipeline(spec_bushing)
        self.assertEqual([d for d in rep_bush.diagnostics if d.code == "MATING_MISMATCH"], [])
        self.assertEqual(rep_bush.error_count, 0)
        self.assertTrue(rep_bush.ok)

        spec_red_nip = {
            "schema_version": "0.1",
            "zones": {
                "LINE": {
                    "origin": [0.0, 0.0],
                    "border": "none",
                    "arrange": [
                        {
                            "kind": "hstack",
                            "at": [0.0, 0.0],
                            "gap": 0.0,
                            "connect_style": "THREAD_GAP",
                            "items": ["CRS", "RNIP", "VLV"],
                        }
                    ],
                }
            },
            "components": {
                "CRS": {"stencil": "cross_fitting", "zone": "LINE", "size": '1/2"'},
                "RNIP": {"stencil": "reducing_hex_nipple_npt", "zone": "LINE", "size": '1/2"x3/8"'},
                "VLV": {"stencil": "globe_valve", "zone": "LINE", "size": '3/8"'},
            },
            "nets": [],
        }
        _, _, _, _, rep_rnip = _compile_pipeline(spec_red_nip)
        self.assertEqual([d for d in rep_rnip.diagnostics if d.code == "MATING_MISMATCH"], [])
        self.assertEqual(rep_rnip.error_count, 0)
        self.assertTrue(rep_rnip.ok)

    def test_direct_npt_gender_and_elec_pin_rules(self) -> None:
        p_npt_f = ResolvedPort("inlet", (0.0, 0.0), (0, 0), (0.0, 0.0), "W", "NPT_F", "1/2")
        p_npt_m = ResolvedPort("west", (0.0, 0.0), (0, 0), (0.0, 0.0), "W", "NPT_M", "1/2")
        p_elec = ResolvedPort("in", (0.0, 0.0), (0, 0), (0.0, 0.0), "W", "ELEC_PIN", None)

        self.assertIsNotNone(check_port_mating(p_npt_f, p_npt_f, "FF", net_style="THREAD_GAP"))
        self.assertIsNone(check_port_mating(p_npt_f, p_npt_f, "FF_PIPE", net_style="PIPE_SUPPLY_PRI"))
        self.assertIsNone(check_port_mating(p_npt_f, p_npt_f, "FF_HOSE", net_style="HOSE_FLEX_LP"))
        self.assertIsNotNone(check_port_mating(p_npt_m, p_npt_m, "MM", net_style="THREAD_GAP"))
        self.assertIsNotNone(check_port_mating(p_elec, p_npt_f, "MIX", net_style="WIRE_PWR"))
        self.assertIsNotNone(
            check_port_mating(p_npt_m, p_npt_f, "SZ", net_style="THREAD_GAP", net_size='3/8"')
        )


class TestRotatedLabelsBodyTextAndLinter(unittest.TestCase):
    def test_measure_rotated_text_box_exact_trigonometry(self) -> None:
        theme = load_theme()
        lines = ("VLV-101", '1/2" NPT')
        fs = 12.0
        w0, h0 = measure_rotated_text_box(lines, fs, 0.0, theme)
        expected_w0 = 8 * theme.char_advance_ratio * fs + 2.0 * theme.label_pad_px
        expected_h0 = 2 * theme.line_height_ratio * fs + 2.0 * theme.label_pad_px
        self.assertAlmostEqual(w0, expected_w0, places=6)
        self.assertAlmostEqual(h0, expected_h0, places=6)

        for deg in (-35.0, 45.0):
            wr, hr = measure_rotated_text_box(lines, fs, deg, theme)
            phi = abs(deg) * math.pi / 180.0
            self.assertAlmostEqual(
                wr, w0 * abs(math.cos(phi)) + h0 * abs(math.sin(phi)), places=6
            )
            self.assertAlmostEqual(
                hr, w0 * abs(math.sin(phi)) + h0 * abs(math.cos(phi)), places=6
            )

    def test_tight_fitting_stack_label_angle_zero_occludes_and_minus_35_clears(self) -> None:
        def _build_stack_spec(angle: float) -> dict:
            return {
                "schema_version": "0.1",
                "zones": {
                    "MANIFOLD": {
                        "origin": [0.0, 0.0],
                        "border": "none",
                        "arrange": [
                            {
                                "kind": "hstack",
                                "at": [0.0, 0.0],
                                "gap": 0.0,
                                "connect_style": "THREAD_GAP",
                                "items": ["V1", "N1", "V2", "N2"],
                            }
                        ],
                    }
                },
                "components": {
                    "V1": {
                        "stencil": "ball_valve",
                        "zone": "MANIFOLD",
                        "size": '1/2"',
                        "label": "VLV-101 MAIN",
                        "sublabel": '1/2" BRASS',
                        "label_angle": angle,
                    },
                    "N1": {
                        "stencil": "hex_nipple_npt",
                        "zone": "MANIFOLD",
                        "size": '1/2"',
                        "label": "NIP-102 HEX",
                        "sublabel": '1/2" SCH80',
                        "label_angle": angle,
                    },
                    "V2": {
                        "stencil": "globe_valve",
                        "zone": "MANIFOLD",
                        "size": '1/2"',
                        "label": "VLV-103 CTRL",
                        "sublabel": '1/2" BRASS',
                        "label_angle": angle,
                    },
                    "N2": {
                        "stencil": "hex_nipple_npt",
                        "zone": "MANIFOLD",
                        "size": '1/2"',
                        "label": "NIP-104 HEX",
                        "sublabel": '1/2" SCH80',
                        "label_angle": angle,
                    },
                },
                "nets": [],
            }

        _, _, _, _, rep_zero = _compile_pipeline(_build_stack_spec(0.0))
        occ_zero = [d for d in rep_zero.diagnostics if d.code == "LABEL_OCCLUSION"]
        self.assertGreaterEqual(len(occ_zero), 1)
        self.assertEqual(occ_zero[0].severity, "error")

        _, geoms_rot, _, _, rep_rot = _compile_pipeline(_build_stack_spec(-35.0))
        occ_rot = [d for d in rep_rot.diagnostics if d.code == "LABEL_OCCLUSION"]
        self.assertEqual(occ_rot, [])
        self.assertEqual(rep_rot.error_count, 0)
        comp_labels = [lbl for lbl in rep_rot.placed_labels if lbl.kind == "component"]
        self.assertEqual(len(comp_labels), 4)
        for i in range(len(comp_labels)):
            for j in range(i + 1, len(comp_labels)):
                self.assertFalse(placed_labels_overlap_obb(comp_labels[i], comp_labels[j]))
        for lbl in comp_labels:
            x0, y0, x1, y1 = geoms_rot[lbl.target_id].bbox_px
            px, py = lbl.center_px
            dx = (x0 - px) if px < x0 else ((px - x1) if px > x1 else 0.0)
            dy = (y0 - py) if py < y0 else ((py - y1) if py > y1 else 0.0)
            self.assertLessEqual(math.hypot(dx, dy), 65.0)

        flare_spec = {
            "schema_version": "0.1",
            "components": {
                "FLR1": {
                    "stencil": "hex_nipple_npt_sae45",
                    "pos": [0.0, 0.0],
                    "size": '3/8"',
                    "nc_ports": ["inlet", "outlet"],
                }
            },
            "nets": [],
        }
        _, flare_geoms, _, _, _ = _compile_pipeline(flare_spec)
        flr_out = flare_geoms["FLR1"].ports["outlet"]
        self.assertAlmostEqual(
            math.hypot(
                flr_out.stub_px[0] - flr_out.raw_px[0],
                flr_out.stub_px[1] - flr_out.raw_px[1],
            ),
            2.0 * float(TRACK_PX),
            places=6,
        )

    def test_body_text_and_intrinsic_upright_glyphs_do_not_occlude_host(self) -> None:
        spec = {
            "schema_version": "0.1",
            "components": {
                "T1": {"stencil": "tee_fitting", "pos": [0.0, 0.0], "body_text": '1/2"'},
                "C1": {"stencil": "cross_fitting", "pos": [3.0, 0.0], "body_text": '1/2"'},
                "R1": {"stencil": "regulator_assy", "pos": [6.0, 0.0]},
                "G1": {"stencil": "stemmed_gauge", "pos": [9.0, 0.0]},
            },
            "nets": [],
        }
        _, _, _, _, report = _compile_pipeline(spec)
        occ = [d for d in report.diagnostics if d.code == "LABEL_OCCLUSION"]
        self.assertEqual(occ, [])
        self.assertEqual(report.error_count, 0)
        body_glyphs = [lbl for lbl in report.placed_labels if lbl.kind == "body_glyph"]
        hosts = {lbl.host_comp_id for lbl in body_glyphs}
        self.assertEqual(hosts, {"T1", "C1", "R1", "G1"})

    def test_short_wire_long_label_falls_back_to_numbered_badge(self) -> None:
        spec = {
            "schema_version": "0.1",
            "components": {
                "SW1": {"stencil": "spst_switch", "pos": [0.0, 0.0], "label": "SW1"},
                "L1": {"stencil": "indicator_lamp", "pos": [2.0, 0.0], "label": "L1"},
            },
            "nets": [
                {
                    "id": "HARNESS_1",
                    "from": "SW1.out",
                    "to": "L1.in",
                    "style": "WIRE_PWR",
                    "label": "14 AWG OR/BLK HARNESS",
                }
            ],
        }
        _, _, _, _, report = _compile_pipeline(spec)
        self.assertEqual(report.error_count, 0)
        badges = [lbl for lbl in report.placed_labels if lbl.kind == "net_badge"]
        self.assertEqual(len(badges), 1)
        self.assertEqual(badges[0].badge_index, 1)
        self.assertEqual(badges[0].lines, ("[1]",))
        self.assertEqual(len(report.legend_entries), 1)
        self.assertEqual(report.legend_entries[0].badge_text, "[1]")
        self.assertEqual(report.legend_entries[0].text, "14 AWG OR/BLK HARNESS")
        self.assertIsNotNone(report.schedule_box_px)

    def test_cell_collision_near_miss_and_excess_crossings_diagnostics(self) -> None:
        spec_col = {
            "schema_version": "0.1",
            "components": {
                "A": {"stencil": "spst_switch", "pos": [0.0, 0.0]},
                "B": {"stencil": "indicator_lamp", "pos": [0.5, 0.0]},
            },
            "nets": [],
        }
        _, _, _, _, rep_col = _compile_pipeline(spec_col)
        self.assertTrue(
            any(d.code == "CELL_COLLISION" and d.severity == "error" for d in rep_col.diagnostics)
        )

        spec_nm = {
            "schema_version": "0.1",
            "zones": {
                "ZA": {"origin": [0.0, 0.0], "bounds": [-1.5, -1.5, 3.0, 4.0], "border": "dashed"},
                "ZB": {
                    "bounds": [-1.5, -1.5, 3.0, 4.0],
                    "border": "dashed",
                    "dock": {"dir": "right_of", "of_zone": "ZA", "gap": 2.0, "align_y": "top"},
                },
            },
            "components": {
                "A": {"stencil": "spst_switch", "zone": "ZA", "pos": [0.0, 0.0]},
                "B": {"stencil": "indicator_lamp", "zone": "ZB", "pos": [0.0, 0.5]},
            },
            "nets": [
                {"id": "NM1", "from": "A.out", "to": "B.in", "style": "WIRE_SIG"}
            ],
        }
        _, _, _, _, rep_nm = _compile_pipeline(spec_nm)
        self.assertTrue(
            any(
                d.code == "NEAR_MISS_ALIGNMENT" and d.severity == "warning"
                for d in rep_nm.diagnostics
            )
        )

        spec_cross = {
            "schema_version": "0.1",
            "components": {
                "W_L": {"stencil": "spst_switch", "pos": [0.0, 2.0]},
                "W_R": {"stencil": "indicator_lamp", "pos": [8.0, 2.0]},
                "V_T": {"stencil": "dc_source", "pos": [4.0, 0.0]},
                "V_B": {"stencil": "dc_source", "pos": [4.0, 4.0]},
            },
            "nets": [
                {"id": "H_NET", "from": "W_L.out", "to": "W_R.in", "style": "WIRE_PWR"},
                {"id": "V_NET", "from": "V_T.neg", "to": "V_B.pos", "style": "WIRE_SIG"},
            ],
        }
        _, _, _, _, rep_cross = _compile_pipeline(spec_cross, max_crossings=0)
        self.assertTrue(
            any(
                d.code == "EXCESS_CROSSINGS" and d.severity == "warning"
                for d in rep_cross.diagnostics
            )
        )

    def test_bidirectional_near_tip_angled_callout_anchoring_and_long_proximity(self) -> None:
        theme = load_theme()
        safety = float(theme.occlusion_safety_px)

        for angle_deg in (-35.0, 35.0):
            spec = {
                "schema_version": "0.1",
                "components": {
                    "TOP_REF": {
                        "stencil": "dc_source",
                        "pos": [0.0, 0.0],
                        "nc_ports": ["pos"],
                        "hide_label": True,
                    },
                    "COMP_S": {
                        "stencil": "dc_source",
                        "pos": [0.0, 4.0],
                        "nc_ports": ["neg"],
                        "label": "S-FACE",
                        "label_angle": angle_deg,
                    },
                    "COMP_N": {
                        "stencil": "spst_switch",
                        "pos": [8.0, 4.0],
                        "nc_ports": ["in", "out"],
                        "label": "N-FACE",
                        "label_angle": angle_deg,
                    },
                },
                "nets": [
                    {"id": "FEED_S", "from": "TOP_REF.neg", "to": "COMP_S.pos", "style": "WIRE_PWR"}
                ],
            }
            _, geoms, _, _, report = _compile_pipeline(spec)
            self.assertEqual(report.error_count, 0)
            by_target = {lbl.target_id: lbl for lbl in report.placed_labels if lbl.kind == "component"}

            theta = angle_deg * math.pi / 180.0
            cos_t = math.cos(theta)
            sin_t = math.sin(theta)
            s = -1.0 if angle_deg < 0.0 else 1.0

            lbl_n = by_target["COMP_N"]
            geom_n = geoms["COMP_N"]
            hw_n = 0.5 * lbl_n.unrotated_size_px[0]
            hh_n = 0.5 * lbl_n.unrotated_size_px[1]
            u_n, v_n = s * hw_n, hh_n
            ax_n = lbl_n.center_px[0] + u_n * cos_t - v_n * sin_t
            ay_n = lbl_n.center_px[1] + u_n * sin_t + v_n * cos_t
            self.assertLessEqual(abs(ax_n - geom_n.center_px[0]), 10.0)
            self.assertAlmostEqual(ax_n, geom_n.center_px[0], places=5)
            self.assertLessEqual(abs((geom_n.bbox_px[1] - ay_n) - safety), 2.0)

            lbl_s = by_target["COMP_S"]
            geom_s = geoms["COMP_S"]
            hw_s = 0.5 * lbl_s.unrotated_size_px[0]
            hh_s = 0.5 * lbl_s.unrotated_size_px[1]
            u_s, v_s = -s * hw_s, -hh_s
            ax_s = lbl_s.center_px[0] + u_s * cos_t - v_s * sin_t
            ay_s = lbl_s.center_px[1] + u_s * sin_t + v_s * cos_t
            self.assertLessEqual(abs(ax_s - geom_s.center_px[0]), 10.0)
            self.assertAlmostEqual(ax_s, geom_s.center_px[0], places=5)
            self.assertLessEqual(abs((ay_s - geom_s.bbox_px[3]) - safety), 2.0)

        long_spec = {
            "schema_version": "0.1",
            "components": {
                "LONG_COMP": {
                    "stencil": "ball_valve",
                    "pos": [0.0, 0.0],
                    "nc_ports": ["inlet", "outlet"],
                    "label": "MAIN PRESSURE REGULATOR ASSY",
                    "label_angle": -35.0,
                }
            },
            "nets": [],
        }
        _, _, _, _, long_report = _compile_pipeline(long_spec)
        self.assertEqual(long_report.error_count, 0)
        self.assertEqual([d for d in long_report.diagnostics if d.code == "LABEL_OCCLUSION"], [])
        long_lbls = [lbl for lbl in long_report.placed_labels if lbl.target_id == "LONG_COMP"]
        self.assertEqual(len(long_lbls), 1)
        self.assertGreaterEqual(long_lbls[0].unrotated_size_px[0], 140.0)

    def test_hide_label_empty_label_and_body_text_deduplication_preserve_mating_and_bom(self) -> None:
        spec = {
            "schema_version": "0.1",
            "components": {
                "H1": {
                    "stencil": "hex_nipple_npt",
                    "pos": [0.0, 0.0],
                    "label": "Hidden Nipple",
                    "size": '1/2"',
                    "part_no": "NP-50",
                    "hide_label": True,
                    "nc_ports": ["west", "east"],
                },
                "E1": {
                    "stencil": "hex_nipple_npt",
                    "pos": [3.0, 0.0],
                    "label": "",
                    "size": '1/2"',
                    "part_no": "NP-50",
                    "nc_ports": ["west", "east"],
                },
                "T1": {
                    "stencil": "tee_fitting",
                    "pos": [6.0, 0.0],
                    "body_text": '1/2"',
                    "size": '1/2"',
                    "nc_ports": ["west", "east", "branch"],
                },
                "G1": {
                    "stencil": "globe_valve",
                    "pos": [9.0, 0.0],
                    "label": "Globe Valve",
                    "size": '3/8"',
                    "nc_ports": ["inlet", "outlet"],
                },
                "F1": {
                    "stencil": "fuse",
                    "pos": [12.0, 0.0],
                    "label": "F1 15A",
                    "part_no": "ATO-15A",
                    "nc_ports": ["in", "out"],
                },
            },
            "nets": [],
        }
        _, _, _, _, report = _compile_pipeline(spec)
        self.assertEqual(report.error_count, 0)
        comp_lines = {
            lbl.target_id: lbl.lines for lbl in report.placed_labels if lbl.kind == "component"
        }
        self.assertNotIn("H1", comp_lines)
        self.assertNotIn("E1", comp_lines)
        self.assertNotIn("T1", comp_lines)
        self.assertEqual(comp_lines["G1"], ("Globe Valve",))
        self.assertEqual(comp_lines["F1"], ("F1 15A", "ATO-15A"))

        bom = build_bom(spec, StencilRegistry())
        by_key = {(r.stencil_id, r.size, r.part_no): r for r in bom.components}
        self.assertEqual(by_key[("hex_nipple_npt", '1/2"', "NP-50")].qty, 2)
        self.assertEqual(by_key[("hex_nipple_npt", '1/2"', "NP-50")].designators, ("E1", "H1"))
        self.assertEqual(by_key[("tee_fitting", '1/2"', "")].qty, 1)
        self.assertEqual(by_key[("globe_valve", '3/8"', "")].qty, 1)
        self.assertEqual(by_key[("fuse", "", "ATO-15A")].qty, 1)

        mismatch_spec = {
            "schema_version": "0.1",
            "components": {
                "V_HIDE": {
                    "stencil": "ball_valve",
                    "pos": [0.0, 0.0],
                    "size": '1/2"',
                    "hide_label": True,
                    "nc_ports": ["inlet"],
                },
                "N_EMPTY": {
                    "stencil": "hex_nipple_npt",
                    "pos": [2.0, 0.0],
                    "label": "",
                    "size": '3/8"',
                    "nc_ports": ["east"],
                },
            },
            "nets": [
                {"id": "J_BAD", "from": "V_HIDE.outlet", "to": "N_EMPTY.west", "style": "THREAD_GAP"}
            ],
        }
        _, _, _, _, rep_mismatch = _compile_pipeline(mismatch_spec)
        mismatches = [d for d in rep_mismatch.diagnostics if d.code == "MATING_MISMATCH"]
        self.assertEqual(len(mismatches), 1)
        self.assertEqual(mismatches[0].severity, "error")


if __name__ == "__main__":
    unittest.main()
