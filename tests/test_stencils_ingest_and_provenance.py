from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

_SRC_DIR = str(Path(__file__).resolve().parents[1] / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from schemgrid.errors import SchemgridError
from schemgrid.layout import resolve_layout
from schemgrid.parametric import PARAMETRIC_KINDS, build_parametric_stencil, is_parametric_stencil
from schemgrid.schema import TRACK_PX
from schemgrid.stencils import (
    StencilRegistry,
    load_provenance_policy,
    load_theme,
    normalize_mate_size,
    render_catalog,
    resolve_component_geometry,
    validate_bundled_provenance,
)
from schemgrid.svg_ingest import ingest_custom_svg


class TestThemesAndProvenance(unittest.TestCase):
    def test_bundled_theme_palettes_metrics_and_opt_in_radii(self) -> None:
        theme = load_theme()
        self.assertEqual(theme.theme_id, "default")
        self.assertEqual(theme.palettes["print"]["background"], "#FFFFFF")
        self.assertEqual(theme.palettes["print"]["ink"], "#000000")
        self.assertEqual(theme.palettes["print"]["ink_muted"], "#0F172A")
        self.assertEqual(theme.palettes["dark"]["background"], "#0F172A")
        self.assertEqual(theme.palettes["dark"]["ink"], "#F8FAFC")
        self.assertEqual(theme.palettes["dark"]["accent"], "#38BDF8")
        self.assertEqual(theme.char_advance_ratio, 0.60)
        self.assertEqual(theme.line_height_ratio, 1.25)
        self.assertEqual(theme.label_pad_px, 4.0)
        self.assertEqual(theme.occlusion_safety_px, 4.0)

        expected_styles = {
            "WIRE_PWR",
            "WIRE_GND",
            "WIRE_SIG",
            "PIPE_SUPPLY_PRI",
            "PIPE_RETURN",
            "HOSE_FLEX_LP",
            "HOSE_ASSY_SOLID",
            "LINE_DRAIN",
            "THREAD_GAP",
            "THREAD_JOINT",
            "HYD_PRESSURE",
            "HYD_TANK_RET",
            "LINE_PILOT_SENSE",
            "LINE_CASE_DRAIN",
            "CAN_TWISTED_PAIR",
            "SHIELDED_HARNESS",
        }
        self.assertEqual(set(theme.line_styles.keys()), expected_styles)
        for sid, ls in theme.line_styles.items():
            self.assertEqual(ls.corner_radius_px, 0.0, f"{sid} must default corner_radius_px to 0.0")
        self.assertEqual(theme.line_styles["THREAD_GAP"].stroke_width_px, 0.0)
        self.assertFalse(theme.line_styles["THREAD_GAP"].visible)
        self.assertTrue(theme.line_styles["HOSE_FLEX_LP"].double_line)
        self.assertTrue(theme.line_styles["CAN_TWISTED_PAIR"].double_line)

    def test_partial_theme_override_and_bom_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ov_path = Path(td) / "custom_theme.json"
            ov_path.write_text(
                json.dumps(
                    {
                        "theme_id": "shop_hose_curved",
                        "palettes": {"print": {"ink": "#111111"}},
                        "line_styles": {"HOSE_FLEX_LP": {"corner_radius_px": 12.0}},
                    }
                ),
                encoding="utf-8",
            )
            merged = load_theme(ov_path)
            self.assertEqual(merged.theme_id, "shop_hose_curved")
            self.assertEqual(merged.palettes["print"]["ink"], "#111111")
            self.assertEqual(merged.palettes["print"]["background"], "#FFFFFF")
            self.assertEqual(merged.line_styles["HOSE_FLEX_LP"].corner_radius_px, 12.0)
            self.assertEqual(merged.line_styles["HOSE_ASSY_SOLID"].corner_radius_px, 0.0)

            bom_path = Path(td) / "bom_theme.json"
            bom_path.write_bytes(b"\xef\xbb\xbf" + b'{"theme_id": "bad"}')
            with self.assertRaises(SchemgridError) as ctx:
                load_theme(bom_path)
            self.assertEqual(ctx.exception.code, "THEME_LOAD_ERROR")
            self.assertEqual(ctx.exception.exit_code, 2)

    def test_six_pack_inventory_and_provenance_firewall(self) -> None:
        reg = StencilRegistry(env_stencil_dir="")
        policy = load_provenance_policy()
        allowed = set(policy["allowed_provenance"])
        banned = [s.lower() for s in policy["banned_substrings"]]

        expected_by_domain = {
            "electrical": {
                "dc_source",
                "spst_switch",
                "spdt_switch",
                "dpdt_switch",
                "fuse",
                "breaker",
                "spst_relay",
                "spdt_relay",
                "solenoid_coil",
                "indicator_lamp",
                "dc_motor",
            },
            "plumbing": {
                "tank_vessel",
                "ball_valve",
                "needle_valve",
                "globe_valve",
                "check_valve",
                "excess_flow_valve",
                "relief_valve",
                "pressure_regulator",
                "regulator_assy",
                "solenoid_valve_nc",
                "solenoid_valve_no",
                "solenoid_assy",
                "hex_nipple_npt",
                "hex_nipple_npt_sae45",
                "reducing_hex_nipple_npt",
                "reducing_bushing_npt",
                "filter_wye",
                "tee_fitting",
                "elbow_fitting",
                "cross_fitting",
                "npt_union",
                "dial_gauge",
                "stemmed_gauge",
                "strainer_filter",
                "spray_burner_nozzle",
            },
            "hydraulics": {
                "hyd_pump_fixed",
                "hyd_pump_var",
                "hyd_reservoir",
                "double_acting_cylinder",
                "hyd_motor_bidir",
                "spool_valve_4_3",
                "spool_valve_4_2",
                "orifice_restrictor",
                "hyd_accumulator",
                "qd_coupler",
            },
            "control": {
                "term_resistor_120",
                "can_tee_tap",
                "shield_ground_clamp",
                "sensor_3wire",
            },
            "portals": {
                "grommet",
                "bulkhead_pass",
                "conduit_collar",
                "manifold_port",
            },
            "rails": {
                "gnd_chassis",
                "gnd_earth",
                "pwr_rail_flag",
                "hyd_tank_drop",
                "offpage_in",
                "offpage_out",
            },
        }

        for domain, expected_ids in expected_by_domain.items():
            actual = {s.stencil_id for s in reg.list_stencils(domain=domain)}
            self.assertEqual(actual, expected_ids, f"Mismatch in domain {domain}")

        for s in reg.list_stencils():
            self.assertIn(s.provenance, allowed)
            self.assertGreater(len(s.primitives), 0)
            for prim in s.primitives:
                self.assertTrue(prim.get("non_scaling_stroke"))
            for pdef in s.ports.values():
                self.assertEqual(pdef.pos_px[0] % TRACK_PX, 0.0)
                self.assertEqual(pdef.pos_px[1] % TRACK_PX, 0.0)

        for pid in expected_by_domain["portals"]:
            ps = reg.resolve(pid)
            self.assertTrue(ps.is_portal)
            self.assertEqual(ps.slots, 4)

        for rid in expected_by_domain["rails"]:
            rs = reg.resolve(rid)
            self.assertTrue(rs.is_rail_flag)

        flare = reg.resolve("hex_nipple_npt_sae45")
        self.assertTrue(flare.is_reducer)
        self.assertEqual(flare.ports["inlet"].mate_kind, "NPT_M")
        self.assertEqual(flare.ports["outlet"].mate_kind, "SAE45_M")
        path_prims = [p for p in flare.primitives if p["kind"] == "path"]
        self.assertGreaterEqual(len(path_prims), 3)

        self.assertTrue(reg.resolve("tee_fitting").has_body_text)
        self.assertTrue(reg.resolve("cross_fitting").has_body_text)
        self.assertTrue(reg.resolve("reducing_hex_nipple_npt").is_reducer)
        self.assertTrue(reg.resolve("reducing_bushing_npt").is_reducer)

        for bad_word in banned:
            bad_pack = {
                "domain": "electrical",
                "provenance": "clean-room",
                "stencils": {
                    "bad_item": {
                        "display_name": f"Imported from {bad_word.upper()}",
                        "domain": "electrical",
                        "provenance": "clean-room",
                        "size_cells": [1.0, 1.0],
                        "ports": {},
                        "primitives": [{"kind": "rect", "x": -10, "y": -10, "width": 20, "height": 20, "non_scaling_stroke": True}],
                    }
                },
            }
            with self.assertRaises(SchemgridError) as ctx:
                validate_bundled_provenance(bad_pack, policy=policy, source_name="bad.json")
            self.assertEqual(ctx.exception.code, "PROVENANCE_VIOLATION")
            self.assertEqual(ctx.exception.exit_code, 2)


class TestGeometryMirroringAndMateSize(unittest.TestCase):
    def setUp(self) -> None:
        self.reg = StencilRegistry(env_stencil_dir="")

    def test_mirror_rotate_scale_and_stub_subgrid(self) -> None:
        g_fx = resolve_component_geometry(
            "WYE1",
            {"stencil": "filter_wye", "flip_x": True},
            (0.0, 0.0),
            self.reg,
        )
        self.assertEqual(g_fx.ports["inlet"].raw_px, (20.0, 0.0))
        self.assertEqual(g_fx.ports["inlet"].dir, "E")
        self.assertEqual(g_fx.ports["inlet"].stub_subgrid, (3, 0))
        self.assertEqual(g_fx.ports["outlet"].raw_px, (-20.0, 0.0))
        self.assertEqual(g_fx.ports["outlet"].dir, "W")
        self.assertEqual(g_fx.ports["outlet"].stub_subgrid, (-3, 0))
        self.assertEqual(g_fx.ports["blowdown"].raw_px, (-10.0, 20.0))
        self.assertEqual(g_fx.ports["blowdown"].dir, "S")
        self.assertEqual(g_fx.ports["blowdown"].stub_subgrid, (-1, 3))

        g_fy = resolve_component_geometry(
            "WYE2",
            {"stencil": "filter_wye", "flip_y": True},
            (0.0, 0.0),
            self.reg,
        )
        self.assertEqual(g_fy.ports["blowdown"].raw_px, (10.0, -20.0))
        self.assertEqual(g_fy.ports["blowdown"].dir, "N")
        self.assertEqual(g_fy.ports["blowdown"].stub_subgrid, (1, -3))

        g_combo = resolve_component_geometry(
            "WYE3",
            {"stencil": "filter_wye", "flip_x": True, "flip_y": True, "rot": 90},
            (0.0, 0.0),
            self.reg,
        )
        self.assertEqual(g_combo.ports["inlet"].raw_px, (0.0, 20.0))
        self.assertEqual(g_combo.ports["inlet"].dir, "S")
        self.assertEqual(g_combo.ports["inlet"].stub_subgrid, (0, 3))
        self.assertEqual(g_combo.ports["outlet"].raw_px, (0.0, -20.0))
        self.assertEqual(g_combo.ports["outlet"].dir, "N")
        self.assertEqual(g_combo.ports["outlet"].stub_subgrid, (0, -3))
        self.assertEqual(g_combo.ports["blowdown"].raw_px, (20.0, -10.0))
        self.assertEqual(g_combo.ports["blowdown"].dir, "E")
        self.assertEqual(g_combo.ports["blowdown"].stub_subgrid, (3, -1))

        g_s15 = resolve_component_geometry(
            "WYE4",
            {"stencil": "filter_wye", "flip_x": True, "scale": 1.5},
            (0.0, 0.0),
            self.reg,
        )
        self.assertEqual(g_s15.bbox_px, (-30.0, -30.0, 30.0, 30.0))
        self.assertEqual(g_s15.ports["inlet"].stub_subgrid, (4, 0))
        self.assertEqual(g_s15.ports["inlet"].stub_px, (40.0, 0.0))
        self.assertEqual(g_s15.ports["blowdown"].stub_subgrid, (-2, 4))

        g_s05 = resolve_component_geometry(
            "FLARE1",
            {"stencil": "hex_nipple_npt_sae45", "scale": 0.5},
            (2.0, 1.0),
            self.reg,
        )
        self.assertEqual(g_s05.bbox_px, (70.0, 30.0, 90.0, 50.0))
        self.assertEqual(g_s05.ports["inlet"].stub_subgrid, (6, 4))
        self.assertEqual(g_s05.ports["outlet"].stub_subgrid, (10, 4))

    def test_upright_glyphs_and_body_text_stay_unmirrored(self) -> None:
        cases = (
            ("regulator_assy", "R", {"flip_x": True, "flip_y": False, "rot": 270, "scale": 1.25}, (0.0, 0.0), (0.0, 0.0)),
            ("solenoid_assy", "S", {"flip_x": True, "flip_y": True, "rot": 180, "scale": 1.0}, (0.0, 0.0), (0.0, 2.0)),
            ("stemmed_gauge", "G", {"flip_x": False, "flip_y": True, "rot": 90, "scale": 1.5}, (1.0, 2.0), (35.5, 80.0)),
            ("cross_fitting", '1/2"', {"body_text": '1/2"', "flip_x": True, "flip_y": True, "rot": 90, "scale": 1.0}, (1.0, 1.0), (40.0, 40.0)),
        )
        for sid, expected_text, extra, gpos, expected_xy in cases:
            comp = {"stencil": sid, **extra}
            geom = resolve_component_geometry("C1", comp, gpos, self.reg)
            self.assertEqual(len(geom.upright_glyphs), 1)
            glyph = geom.upright_glyphs[0]
            self.assertEqual(glyph.text, expected_text)
            self.assertEqual(glyph.world_px, expected_xy)
            self.assertFalse(glyph.mirrored)
            self.assertEqual(glyph.rot_deg, 0)

    def test_mate_size_propagation_reducers_and_overrides(self) -> None:
        self.assertEqual(normalize_mate_size(' 1/2" '), "1/2")
        self.assertEqual(normalize_mate_size("3/8 inch"), "3/8")
        self.assertEqual(normalize_mate_size(" 1/4  in "), "1/4")

        bush = resolve_component_geometry(
            "B1",
            {"stencil": "reducing_bushing_npt", "size": '1/2"x3/8"'},
            (0.0, 0.0),
            self.reg,
        )
        self.assertEqual(bush.ports["inlet"].mate_size, "1/2")
        self.assertEqual(bush.ports["outlet"].mate_size, "3/8")

        flare = resolve_component_geometry(
            "F1",
            {"stencil": "hex_nipple_npt_sae45", "size": '1/2" × 3/8"'},
            (0.0, 0.0),
            self.reg,
        )
        self.assertEqual(flare.ports["inlet"].mate_size, "1/2")
        self.assertEqual(flare.ports["outlet"].mate_size, "3/8")

        cross = resolve_component_geometry(
            "X1",
            {"stencil": "cross_fitting", "size": '1/2"', "port_sizes": {"north": "1/4 in"}},
            (0.0, 0.0),
            self.reg,
        )
        self.assertEqual(cross.ports["north"].mate_size, "1/4")
        self.assertEqual(cross.ports["south"].mate_size, "1/2")
        self.assertEqual(cross.ports["west"].mate_size, "1/2")
        self.assertEqual(cross.ports["east"].mate_size, "1/2")

        sol = resolve_component_geometry(
            "SV1",
            {"stencil": "solenoid_valve_nc", "size": '1/2"'},
            (0.0, 0.0),
            self.reg,
        )
        self.assertEqual(sol.ports["inlet"].mate_size, "1/2")
        self.assertEqual(sol.ports["outlet"].mate_size, "1/2")
        self.assertIsNone(sol.ports["coil"].mate_size)

    def test_invalid_transform_raises_exit_2(self) -> None:
        for bad_comp in (
            {"stencil": "ball_valve", "rot": 45},
            {"stencil": "ball_valve", "rot": True},
            {"stencil": "ball_valve", "scale": 0.39},
            {"stencil": "ball_valve", "scale": 3.01},
            {"stencil": "ball_valve", "scale": True},
            {"stencil": "ball_valve", "flip_x": "yes"},
        ):
            with self.assertRaises(SchemgridError) as ctx:
                resolve_component_geometry("BAD", bad_comp, (0.0, 0.0), self.reg)
            self.assertEqual(ctx.exception.code, "INVALID_TRANSFORM")
            self.assertEqual(ctx.exception.exit_code, 2)


class TestParametricSynthesis(unittest.TestCase):
    def setUp(self) -> None:
        self.reg = StencilRegistry(env_stencil_dir="")

    def test_all_six_parametric_kinds_subgrid_alignment(self) -> None:
        for kind in sorted(PARAMETRIC_KINDS):
            self.assertTrue(is_parametric_stencil(kind))
            for pins in (1, 12, 48, ["CAN_H", "CAN_L", "SHLD", "PWR"]):
                for sides in ("single", "dual"):
                    comp = {"stencil": kind, "pins": pins, "sides": sides}
                    sdef = build_parametric_stencil(kind, comp)
                    self.assertEqual(sdef.provenance, "clean-room")
                    for prim in sdef.primitives:
                        self.assertTrue(prim.get("non_scaling_stroke"))
                    for rot in (0, 90, 180, 270):
                        geom = resolve_component_geometry(
                            "P1",
                            {**comp, "rot": rot},
                            (1.25, 2.5),
                            self.reg,
                        )
                        for rp in geom.ports.values():
                            self.assertEqual(rp.raw_px[0] % TRACK_PX, 0.0)
                            self.assertEqual(rp.raw_px[1] % TRACK_PX, 0.0)
                            self.assertEqual(rp.stub_px[0] % TRACK_PX, 0.0)
                            self.assertEqual(rp.stub_px[1] % TRACK_PX, 0.0)

        mb = build_parametric_stencil("manifold_bank", {"pins": 3, "sides": "single"})
        self.assertIn("supply", mb.ports)
        self.assertTrue(mb.ports["supply"].optional)
        self.assertEqual(mb.ports["supply"].dir, "N")
        self.assertEqual(mb.ports["supply"].mate_kind, "NPT_F")

        rc = build_parametric_stencil("receptacle_connector", {"pins": 2, "sides": "single"})
        self.assertEqual(rc.ports["1"].dir, "W")

    def test_parametric_invalid_pins_rejected(self) -> None:
        for bad_comp in (
            {"pins": 0},
            {"pins": 49},
            {"pins": True},
            {"pins": []},
            {"pins": ["A", "A"]},
            {"pins": [" "]},
            {"pins": 4, "sides": "triple"},
        ):
            with self.assertRaises(SchemgridError) as ctx:
                build_parametric_stencil("terminal_strip", bad_comp)
            self.assertEqual(ctx.exception.code, "INVALID_PARAMETRIC_PINS")
            self.assertEqual(ctx.exception.exit_code, 2)


class TestSvgIngestRegistryAndLayoutIntegration(unittest.TestCase):
    def test_inkscape_svg_ingest_and_monochrome_normalization(self) -> None:
        mock_svg = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<svg xmlns="http://www.w3.org/2000/svg"\n'
            '     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"\n'
            '     xmlns:sodipodi="http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd"\n'
            '     xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"\n'
            '     viewBox="0 0 40 40" width="40" height="40">\n'
            '  <sodipodi:namedview id="nv1" inkscape:zoom="2.0" />\n'
            '  <metadata><rdf:RDF /></metadata>\n'
            '  <g inkscape:label="Layer 1" transform="translate(2, 0)">\n'
            '    <rect x="4" y="8" width="28" height="24" stroke="#ff0000" fill="#00ff00" inkscape:connector-curvature="0"/>\n'
            '    <path d="M 6 20 h 24" stroke="#0000ff" fill="#ffffff"/>\n'
            '  </g>\n'
            '  <circle id="port:inlet" cx="0" cy="20" r="2" data-mate-kind="NPT_F" data-mate-size="1/2"/>\n'
            '</svg>\n'
        )
        with tempfile.TemporaryDirectory() as td:
            svg_path = Path(td) / "custom_mixer.svg"
            svg_path.write_text(mock_svg, encoding="utf-8")
            sdef = ingest_custom_svg(svg_path)
            self.assertEqual(sdef.stencil_id, "custom_mixer")
            self.assertEqual(sdef.provenance, "private")
            self.assertFalse(sdef.preserve_svg_styles)
            self.assertEqual(len(sdef.primitives), 2)
            self.assertIn("inlet", sdef.ports)
            inlet = sdef.ports["inlet"]
            self.assertEqual(inlet.pos_px, (-20.0, 0.0))
            self.assertEqual(inlet.dir, "W")
            self.assertEqual(inlet.mate_kind, "NPT_F")
            self.assertEqual(inlet.mate_size, "1/2")

            rect_prim = sdef.primitives[0]
            self.assertEqual(rect_prim["kind"], "rect")
            self.assertEqual(rect_prim["x"], -14.0)
            self.assertEqual(rect_prim["y"], -12.0)
            self.assertEqual(rect_prim["stroke"], "ink")
            self.assertEqual(rect_prim["fill"], "none")
            self.assertEqual(rect_prim["orig_stroke"], "#ff0000")
            self.assertEqual(rect_prim["orig_fill"], "#00ff00")
            self.assertTrue(rect_prim["non_scaling_stroke"])

            path_prim = sdef.primitives[1]
            self.assertEqual(path_prim["kind"], "path")
            self.assertEqual(path_prim["d"], "M -12 0 L 12 0")
            self.assertEqual(path_prim["fill"], "paper")

    def test_svg_sidecar_zero_port_synthesis_and_preserve_styles(self) -> None:
        plain_svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 80 40" '
            'data-size-cells="2,1" data-preserve-styles="true">'
            '<rect x="10" y="10" width="60" height="20" stroke="#CC0000" fill="#EEEEEE"/>'
            "</svg>"
        )
        with tempfile.TemporaryDirectory() as td:
            p1 = Path(td) / "logo_badge.svg"
            p1.write_text(plain_svg, encoding="utf-8")
            s1 = ingest_custom_svg(p1)
            self.assertTrue(s1.preserve_svg_styles)
            self.assertEqual(s1.size_cells, (2.0, 1.0))
            self.assertEqual(set(s1.ports.keys()), {"north", "south", "east", "west"})
            for pdef in s1.ports.values():
                self.assertTrue(pdef.optional)
            self.assertEqual(s1.primitives[0]["stroke"], "#CC0000")
            self.assertEqual(s1.primitives[0]["fill"], "#EEEEEE")

            sidecar = Path(td) / "logo_badge.ports.json"
            sidecar.write_text(
                json.dumps(
                    {
                        "domain": "plumbing",
                        "ports": {
                            "in": {"pos": [-40.0, 0.0], "dir": "W", "mate_kind": "NPT_F", "mate_size": '3/4"'}
                        },
                    }
                ),
                encoding="utf-8",
            )
            s2 = ingest_custom_svg(p1)
            self.assertEqual(s2.domain, "plumbing")
            self.assertEqual(set(s2.ports.keys()), {"in"})
            self.assertEqual(s2.ports["in"].mate_size, "3/4")

    def test_svg_security_gates_reject_xxe_script_and_foreignobject(self) -> None:
        bad_svgs = (
            '<!DOCTYPE svg [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><svg xmlns="http://www.w3.org/2000/svg"/>',
            '<!ENTITY boom "abc"><svg xmlns="http://www.w3.org/2000/svg"/>',
            '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg"><foreignObject><div/></foreignObject></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg" onload="evil()"><rect x="0" y="0" width="10" height="10"/></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg"><a href="javascript:alert(1)"><rect x="0" y="0" width="10" height="10"/></a></svg>',
        )
        with tempfile.TemporaryDirectory() as td:
            for idx, payload in enumerate(bad_svgs):
                p = Path(td) / f"bad_{idx}.svg"
                p.write_text(payload, encoding="utf-8")
                with self.assertRaises(SchemgridError) as ctx:
                    ingest_custom_svg(p)
                self.assertEqual(ctx.exception.code, "INVALID_CUSTOM_SVG")
                self.assertEqual(ctx.exception.exit_code, 2)

    def test_registry_precedence_layout_callbacks_and_catalog(self) -> None:
        def _write_svg(directory: Path, stem: str, label_x: int) -> None:
            (directory / f"{stem}.svg").write_text(
                f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40">'
                f'<rect x="{label_x}" y="10" width="10" height="10" stroke="#000"/>'
                f'<circle id="port:inlet" cx="0" cy="20" r="1"/>'
                f'<circle id="port:outlet" cx="40" cy="20" r="1"/>'
                f"</svg>",
                encoding="utf-8",
            )
            (directory / f"{stem}.ports.json").write_text(
                json.dumps({"display_name": f"from_{label_x}"}),
                encoding="utf-8",
            )

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cli_dir = root / "cli_dir"
            spec_dir = root / "spec_dir"
            env_dir = root / "env_dir"
            for d in (cli_dir, spec_dir, env_dir):
                d.mkdir()

            _write_svg(cli_dir, "ball_valve", 1)
            _write_svg(spec_dir, "ball_valve", 2)
            _write_svg(env_dir, "ball_valve", 3)
            _write_svg(spec_dir, "spec_only", 4)
            _write_svg(env_dir, "spec_only", 5)
            _write_svg(env_dir, "env_only", 6)

            reg = StencilRegistry(
                cli_stencil_dirs=[cli_dir],
                spec_stencil_dirs=["spec_dir"],
                spec_dir=root,
                env_stencil_dir=str(env_dir),
            )
            self.assertEqual(reg.resolve("ball_valve").display_name, "from_1")
            self.assertEqual(reg.resolve("ball_valve").provenance, "private")
            self.assertEqual(reg.resolve("spec_only").display_name, "from_4")
            self.assertEqual(reg.resolve("env_only").display_name, "from_6")
            self.assertEqual(reg.resolve("fuse").provenance, "clean-room")

            with self.assertRaises(SchemgridError) as ctx:
                StencilRegistry(cli_stencil_dirs=[root / "missing_dir"], env_stencil_dir="")
            self.assertEqual(ctx.exception.code, "STENCIL_DIR_NOT_FOUND")
            self.assertEqual(ctx.exception.exit_code, 2)

        clean_reg = StencilRegistry(env_stencil_dir="")
        spec = {
            "zones": {
                "train": {
                    "origin": [0.0, 0.0],
                    "arrange": [
                        {
                            "kind": "hstack",
                            "at": [0.0, 0.0],
                            "connect_style": "THREAD_GAP",
                            "items": ["V1", "WYE1", "N1"],
                        }
                    ],
                }
            },
            "components": {
                "V1": {"stencil": "ball_valve", "zone": "train"},
                "WYE1": {"stencil": "filter_wye", "zone": "train", "flip_x": True},
                "N1": {"stencil": "hex_nipple_npt_sae45", "zone": "train"},
            },
            "nets": [],
        }
        resolved, diags = resolve_layout(
            spec,
            footprint_fn=clean_reg.make_footprint_fn(),
            port_lookup_fn=clean_reg.make_port_lookup_fn(spec["components"]),
        )
        self.assertEqual(diags, [])
        self.assertEqual(len(resolved.nets), 2)
        self.assertEqual(resolved.nets[0]["from"], "V1.outlet")
        self.assertEqual(resolved.nets[0]["to"], "WYE1.outlet")
        self.assertEqual(resolved.nets[1]["from"], "WYE1.inlet")
        self.assertEqual(resolved.nets[1]["to"], "N1.inlet")

        cat_text = render_catalog(clean_reg)
        self.assertIn("hex_nipple_npt_sae45", cat_text)
        self.assertIn("terminal_strip", cat_text)
        self.assertIn("HOSE_FLEX_LP", cat_text)

        cat_json = json.loads(render_catalog(clean_reg, domain="plumbing", as_json=True))
        self.assertEqual(len(cat_json["stencils"]), 25)
        self.assertEqual([p["stencil_id"] for p in cat_json["parametric_families"]], ["manifold_bank"])


if __name__ == "__main__":
    unittest.main()
