from __future__ import annotations

import contextlib
import csv
import io
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = str(_REPO_ROOT / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from schemgrid.bom import build_bom, format_bom
from schemgrid.cache import (
    compute_compile_digest,
    fmt_num,
    is_svg_cache_fresh,
    write_text_atomic,
)
from schemgrid.cli import main
from schemgrid.errors import SchemgridError
from schemgrid.expand import expand_templates
from schemgrid.layout import resolve_layout
from schemgrid.linter import place_labels_and_lint
from schemgrid.router import CrossingBridge, resolve_all_geometries, route_schematic
from schemgrid.schema import save_spec_atomic
from schemgrid.stencils import StencilRegistry, load_theme
from schemgrid.svg_emit import build_routed_path_d, emit_svg
from schemgrid.sync_svg import sync_svg_to_spec

_SVG_NS = "{http://www.w3.org/2000/svg}"


def _run_pipeline(
    spec: dict,
    *,
    theme=None,
    registry: StencilRegistry | None = None,
    color_mode: str = "print",
):
    reg = registry if registry is not None else StencilRegistry()
    thm = theme if theme is not None else load_theme()
    expanded, exp_diags = expand_templates(spec)
    resolved, layout_diags = resolve_layout(
        expanded,
        footprint_fn=reg.make_footprint_fn(),
        port_lookup_fn=reg.make_port_lookup_fn(expanded.get("components", {})),
    )
    geoms = resolve_all_geometries(resolved, reg)
    routing, route_diags = route_schematic(expanded, resolved, geoms, thm)
    report = place_labels_and_lint(
        expanded,
        resolved,
        geoms,
        routing,
        thm,
        route_diagnostics=[*layout_diags, *route_diags],
    )
    svg_text = emit_svg(
        expanded,
        resolved,
        geoms,
        routing,
        report,
        thm,
        color_mode=color_mode,
        registry=reg,
    )
    return expanded, resolved, geoms, routing, report, svg_text


def _find_by_id(root: ET.Element, target_id: str) -> ET.Element | None:
    for elem in root.iter():
        if elem.attrib.get("id") == target_id:
            return elem
    return None


def _has_class(elem: ET.Element, cls_name: str) -> bool:
    return cls_name in elem.attrib.get("class", "").split()


def _make_hose_cbend_spec(*, corner_radius: float | None = None) -> dict:
    net_cfg: dict = {
        "id": "H1",
        "from": "V1.outlet",
        "to": "V2.inlet",
        "style": "HOSE_FLEX_LP",
        "size": '3/8"',
        "cut_length": '18"',
    }
    if corner_radius is not None:
        net_cfg["corner_radius"] = corner_radius
    return {
        "schema_version": "0.1",
        "title": "Hose C-Bend Test",
        "components": {
            "V1": {
                "stencil": "ball_valve",
                "pos": [0.0, 0.0],
                "size": '3/8"',
                "nc_ports": ["inlet"],
                "label": "V1",
            },
            "V2": {
                "stencil": "ball_valve",
                "pos": [3.0, 2.0],
                "size": '3/8"',
                "nc_ports": ["outlet"],
                "label": "V2",
            },
        },
        "nets": [net_cfg],
    }


def _make_clean_elec_spec() -> dict:
    return {
        "schema_version": "0.1",
        "title": "Clean Electrical Circuit",
        "zones": {
            "Z1": {"label": "Panel", "border": "dashed", "origin": [0.0, 0.0]},
        },
        "components": {
            "F1": {
                "stencil": "fuse",
                "zone": "Z1",
                "pos": [0.0, 0.0],
                "nc_ports": ["in"],
                "label": "F1",
            },
            "S1": {
                "stencil": "spst_switch",
                "zone": "Z1",
                "pos": [4.0, 0.0],
                "nc_ports": ["out"],
                "label": "S1",
            },
        },
        "nets": [
            {
                "id": "W1",
                "from": "F1.out",
                "to": "S1.in",
                "style": "WIRE_PWR",
                "label": "24V",
            }
        ],
    }


def _subproc_env() -> dict[str, str]:
    env = dict(os.environ)
    prev = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = _SRC_DIR if not prev else f"{_SRC_DIR}{os.pathsep}{prev}"
    return env


class TestClampedCornerFilletsAndSvgEmit(unittest.TestCase):
    def test_fmt_num_edge_cases(self) -> None:
        self.assertEqual(fmt_num(0.0), "0")
        self.assertEqual(fmt_num(-0.0), "0")
        self.assertEqual(fmt_num(-0.001), "0")
        self.assertEqual(fmt_num(10.0), "10")
        self.assertEqual(fmt_num(10.50), "10.5")
        self.assertEqual(fmt_num(10.256), "10.26")
        self.assertEqual(fmt_num(1000000.0), "1000000")
        with self.assertRaises(ValueError):
            fmt_num(True)
        with self.assertRaises(ValueError):
            fmt_num(math.nan)
        with self.assertRaises(ValueError):
            fmt_num(math.inf)

    def test_default_hose_flex_rectilinear_no_fillets(self) -> None:
        spec = _make_hose_cbend_spec()
        _, _, _, _, report, svg_text = _run_pipeline(spec)
        self.assertTrue(report.ok, [d.to_dict() for d in report.diagnostics])
        root = ET.fromstring(svg_text)
        net_g = _find_by_id(root, "net:H1")
        self.assertIsNotNone(net_g)
        paths = [e for e in net_g if e.tag == f"{_SVG_NS}path"]
        self.assertEqual(len(paths), 2)
        outer_d = paths[0].attrib["d"]
        self.assertNotIn(" A ", f" {outer_d} ")
        arrows = [e for e in net_g if _has_class(e, "sg-flow-arrow")]
        self.assertGreaterEqual(len(arrows), 1)

    def test_opt_in_corner_radius_dynamic_clamping_and_sweeps(self) -> None:
        d_20 = build_routed_path_d(
            [(0.0, 0.0), (40.0, 0.0), (40.0, 20.0), (0.0, 20.0)],
            [],
            corner_radius_px=12.0,
        )
        self.assertEqual(
            d_20,
            "M 0 0 L 31 0 A 9 9 0 0 1 40 9 L 40 11 A 9 9 0 0 1 31 20 L 0 20",
        )

        d_ccw = build_routed_path_d(
            [(0.0, 40.0), (40.0, 40.0), (40.0, 0.0)],
            [],
            corner_radius_px=12.0,
        )
        self.assertEqual(d_ccw, "M 0 40 L 28 40 A 12 12 0 0 0 40 28 L 40 0")

        d_collinear = build_routed_path_d(
            [(0.0, 0.0), (20.0, 0.0), (40.0, 0.0), (40.0, 40.0)],
            [],
            corner_radius_px=12.0,
        )
        self.assertEqual(d_collinear, "M 0 0 L 28 0 A 12 12 0 0 1 40 12 L 40 40")

        d_10 = build_routed_path_d(
            [(0.0, 0.0), (40.0, 0.0), (40.0, 10.0), (0.0, 10.0)],
            [],
            corner_radius_px=12.0,
        )
        self.assertIn("A 4.5 4.5 0 0 1", d_10)

        d_tiny = build_routed_path_d(
            [(0.0, 0.0), (40.0, 0.0), (40.0, 3.0), (0.0, 3.0)],
            [],
            corner_radius_px=12.0,
        )
        self.assertNotIn("A ", d_tiny)

        d_zero = build_routed_path_d(
            [(0.0, 0.0), (40.0, 0.0), (40.0, 40.0)],
            [],
            corner_radius_px=0.0,
        )
        self.assertEqual(d_zero, "M 0 0 L 40 0 L 40 40")

    def test_opt_in_per_net_and_theme_fillets_plus_crossing_bridge(self) -> None:
        spec = _make_hose_cbend_spec(corner_radius=12.0)
        _, _, _, _, report, svg_text = _run_pipeline(spec)
        self.assertTrue(report.ok, [d.to_dict() for d in report.diagnostics])
        root = ET.fromstring(svg_text)
        net_g = _find_by_id(root, "net:H1")
        self.assertIsNotNone(net_g)
        paths = [e for e in net_g if e.tag == f"{_SVG_NS}path"]
        self.assertIn("A ", paths[0].attrib["d"])

        with tempfile.TemporaryDirectory() as tmp:
            theme_path = Path(tmp) / "rounded_hose.json"
            theme_path.write_text(
                json.dumps({"line_styles": {"HOSE_FLEX_LP": {"corner_radius_px": 12.0}}}),
                encoding="utf-8",
            )
            custom_theme = load_theme(theme_path)
            _, _, _, _, report2, svg_text2 = _run_pipeline(
                _make_hose_cbend_spec(),
                theme=custom_theme,
            )
            self.assertTrue(report2.ok)
            root2 = ET.fromstring(svg_text2)
            net_g2 = _find_by_id(root2, "net:H1")
            paths2 = [e for e in net_g2 if e.tag == f"{_SVG_NS}path"]
            self.assertIn("A ", paths2[0].attrib["d"])

        bridge = CrossingBridge(
            subgrid=(4, 0),
            center_px=(40.0, 0.0),
            horizontal_net_id="N2",
            vertical_net_id="N1",
            later_net_id="N2",
            radius_px=5.0,
        )
        d_bridge = build_routed_path_d([(0.0, 0.0), (80.0, 0.0)], [bridge], corner_radius_px=0.0)
        self.assertEqual(d_bridge, "M 0 0 L 35 0 A 5 5 0 0 1 45 0 L 80 0")


class TestTransformIsolationChromeAndColorModes(unittest.TestCase):
    def test_mirror_rotation_scale_isolation_and_upright_siblings(self) -> None:
        spec = {
            "schema_version": "0.1",
            "title": "Transform Isolation",
            "components": {
                "REG1": {
                    "stencil": "regulator_assy",
                    "pos": [2.0, 2.0],
                    "flip_x": True,
                    "flip_y": True,
                    "rot": 90,
                    "scale": 1.25,
                    "body_text": '1/2"',
                    "label": "REG-1",
                    "label_angle": -35,
                    "nc_ports": ["inlet", "outlet"],
                }
            },
            "nets": [],
        }
        _, _, _, _, report, svg_text = _run_pipeline(spec)
        self.assertTrue(report.ok, [d.to_dict() for d in report.diagnostics])
        root = ET.fromstring(svg_text)
        comp_g = _find_by_id(root, "comp:REG1")
        self.assertIsNotNone(comp_g)
        self.assertEqual(comp_g.attrib.get("transform"), "translate(80,80)")

        direct_children = list(comp_g)
        sym_groups = [c for c in direct_children if _has_class(c, "sg-symbol")]
        self.assertEqual(len(sym_groups), 1)
        sym_g = sym_groups[0]
        self.assertEqual(sym_g.attrib.get("transform"), "rotate(90) scale(-1.25,-1.25)")
        self.assertGreater(len(list(sym_g)), 0)
        for prim in sym_g:
            self.assertEqual(prim.attrib.get("vector-effect"), "non-scaling-stroke")
        self.assertEqual([e for e in sym_g.iter() if e.tag == f"{_SVG_NS}text"], [])

        upright_texts = [
            c.text for c in direct_children if c.tag == f"{_SVG_NS}text" and _has_class(c, "sg-upright-glyph")
        ]
        self.assertIn("R", upright_texts)
        self.assertIn('1/2"', upright_texts)

        callout_elems = [
            c for c in direct_children if c.tag == f"{_SVG_NS}text" and _has_class(c, "sg-comp-label")
        ]
        self.assertEqual(len(callout_elems), 1)
        self.assertIn("rotate(-35)", callout_elems[0].attrib.get("transform", ""))

    def test_border_none_thread_gap_symbol_legend_and_title_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sdir = Path(tmp) / "stencils"
            sdir.mkdir()
            (sdir / "acme_logo.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40">'
                '<rect x="4" y="4" width="32" height="32" stroke="#1D4ED8" fill="none" stroke-width="2"/>'
                "</svg>\n",
                encoding="utf-8",
            )
            reg = StencilRegistry(cli_stencil_dirs=[sdir])

            base_spec = {
                "schema_version": "0.1",
                "title": "Assembly Chrome Test",
                "symbol_legend": {
                    "enabled": True,
                    "pos": "top_left",
                    "title": "KEY",
                    "exclude": ["hex_nipple_npt"],
                },
                "title_block": {
                    "style": "iso_frame",
                    "drawing_no": "DWG-100",
                    "rev": "A",
                    "logo_stencil": "acme_logo",
                },
                "zones": {
                    "Z_NONE": {"label": "Hidden Zone", "border": "none", "origin": [0.0, 0.0]},
                    "Z_DASH": {"label": "Visible Zone", "border": "dashed", "origin": [0.0, 5.0]},
                },
                "components": {
                    "V1": {
                        "stencil": "ball_valve",
                        "zone": "Z_NONE",
                        "pos": [0.0, 0.0],
                        "size": '1/2"',
                        "nc_ports": ["inlet"],
                        "label": "V1",
                    },
                    "N1": {
                        "stencil": "hex_nipple_npt",
                        "zone": "Z_NONE",
                        "pos": [2.0, 0.0],
                        "size": '1/2"',
                        "nc_ports": ["east"],
                        "label": "N1",
                    },
                    "P1": {
                        "stencil": "bulkhead_pass",
                        "zone": "Z_DASH",
                        "pos": [0.0, 0.0],
                        "nc_ports": ["west", "east"],
                    },
                    "G1": {
                        "stencil": "gnd_chassis",
                        "zone": "Z_DASH",
                        "pos": [3.0, 0.0],
                        "nc_ports": ["pin"],
                    },
                },
                "nets": [
                    {
                        "id": "TG1",
                        "from": "V1.outlet",
                        "to": "N1.west",
                        "style": "THREAD_GAP",
                    }
                ],
            }

            _, _, _, _, report_iso, svg_iso = _run_pipeline(base_spec, registry=reg)
            self.assertTrue(report_iso.ok, [d.to_dict() for d in report_iso.diagnostics])
            root_iso = ET.fromstring(svg_iso)
            self.assertIsNone(_find_by_id(root_iso, "zone:Z_NONE"))
            self.assertIsNotNone(_find_by_id(root_iso, "zone:Z_DASH"))
            self.assertIsNone(_find_by_id(root_iso, "net:TG1"))

            legend_g = _find_by_id(root_iso, "layer-symbol-legend")
            self.assertIsNotNone(legend_g)
            legend_ids = [
                e.attrib.get("data-stencil-id")
                for e in legend_g.iter()
                if _has_class(e, "sg-legend-item")
            ]
            self.assertEqual(legend_ids, ["ball_valve"])

            sheet_borders_iso = [e for e in root_iso.iter() if _has_class(e, "sg-sheet-border")]
            tb_frames_iso = [e for e in root_iso.iter() if _has_class(e, "sg-title-block-frame")]
            self.assertEqual(len(sheet_borders_iso), 1)
            self.assertEqual(len(tb_frames_iso), 1)

            minimal_spec = json.loads(json.dumps(base_spec))
            minimal_spec["title_block"] = {
                "style": "minimal",
                "lines": ["LINE ONE", "LINE TWO"],
                "logo_stencil": "acme_logo",
            }
            _, _, _, _, report_min, svg_min = _run_pipeline(minimal_spec, registry=reg)
            self.assertTrue(report_min.ok, [d.to_dict() for d in report_min.diagnostics])
            root_min = ET.fromstring(svg_min)
            self.assertEqual([e for e in root_min.iter() if _has_class(e, "sg-sheet-border")], [])
            self.assertEqual([e for e in root_min.iter() if _has_class(e, "sg-title-block-frame")], [])
            tb_g = _find_by_id(root_min, "layer-title-block")
            self.assertIsNotNone(tb_g)
            title_lines = [e for e in tb_g.iter() if _has_class(e, "sg-title-line")]
            self.assertEqual(len(title_lines), 2)
            for tl in title_lines:
                self.assertEqual(tl.attrib.get("text-anchor"), "end")
            logos = [e for e in tb_g.iter() if _has_class(e, "sg-title-logo")]
            self.assertEqual(len(logos), 1)

    def test_color_modes_print_dark_auto_and_lf_no_bom(self) -> None:
        spec = _make_clean_elec_spec()
        for mode in ("print", "dark", "auto"):
            _, _, _, _, report, svg_a = _run_pipeline(spec, color_mode=mode)
            _, _, _, _, _, svg_b = _run_pipeline(spec, color_mode=mode)
            self.assertTrue(report.ok)
            self.assertEqual(svg_a, svg_b)
            self.assertNotIn("\r\n", svg_a)
            raw = svg_a.encode("utf-8")
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
            root = ET.fromstring(svg_a)
            self.assertEqual(root.attrib.get("data-color-mode"), mode)
            if mode == "auto":
                self.assertIn("@media (prefers-color-scheme: dark)", svg_a)
            else:
                self.assertNotIn("@media (prefers-color-scheme: dark)", svg_a)


class TestSha256DigestAndCacheInvalidation(unittest.TestCase):
    def test_if_changed_skips_unchanged_and_invalidates_on_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            sdir = tmp_dir / "stencils"
            sdir.mkdir()
            custom_svg = sdir / "custom_box.svg"
            custom_svg.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40">'
                '<rect x="5" y="5" width="30" height="30" stroke="#000" fill="#fff"/>'
                '<circle id="port:out" cx="40" cy="20" r="2"/>'
                "</svg>\n",
                encoding="utf-8",
            )
            spec = {
                "schema_version": "0.1",
                "title": "Cache Test",
                "components": {
                    "X1": {
                        "stencil": "custom_box",
                        "pos": [0.0, 0.0],
                        "nc_ports": ["out"],
                        "label": "X1",
                    },
                    "F1": {
                        "stencil": "fuse",
                        "place": {"right_of": "X1", "gap": 2.0},
                        "nc_ports": ["in", "out"],
                        "label": "F1",
                    },
                },
                "nets": [],
            }
            spec_path = tmp_dir / "cache_test.schematic.json"
            out_svg = tmp_dir / "cache_test.svg"
            save_spec_atomic(spec_path, spec)

            rc = main(["compile", str(spec_path), "--stencil-dir", str(sdir)])
            self.assertEqual(rc, 0)
            self.assertTrue(out_svg.is_file())

            head = out_svg.read_bytes()[:512].decode("utf-8")
            self.assertIn("schemgrid-spec-sha256:", head)
            reg = StencilRegistry(cli_stencil_dirs=[sdir])
            expected_digest = compute_compile_digest(spec, load_theme(), "print", reg)
            self.assertTrue(is_svg_cache_fresh(out_svg, expected_digest))
            self.assertFalse(is_svg_cache_fresh(out_svg, "not-a-digest"))

            sentinel = "<!-- cache-hit-sentinel -->"
            original_svg = out_svg.read_text(encoding="utf-8")
            write_text_atomic(out_svg, original_svg + sentinel + "\n")

            rc_hit = main(["compile", str(spec_path), "--if-changed", "--stencil-dir", str(sdir)])
            self.assertEqual(rc_hit, 0)
            self.assertIn(sentinel, out_svg.read_text(encoding="utf-8"))

            rc_dark = main(
                ["compile", str(spec_path), "--if-changed", "--color-mode", "dark", "--stencil-dir", str(sdir)]
            )
            self.assertEqual(rc_dark, 0)
            self.assertNotIn(sentinel, out_svg.read_text(encoding="utf-8"))

            write_text_atomic(out_svg, out_svg.read_text(encoding="utf-8") + sentinel + "\n")
            theme_path = tmp_dir / "alt_theme.json"
            theme_path.write_text(
                json.dumps({"palettes": {"dark": {"ink": "#E2E8F0"}}}),
                encoding="utf-8",
            )
            rc_theme = main(
                [
                    "compile",
                    str(spec_path),
                    "--if-changed",
                    "--color-mode",
                    "dark",
                    "--theme",
                    str(theme_path),
                    "--stencil-dir",
                    str(sdir),
                ]
            )
            self.assertEqual(rc_theme, 0)
            self.assertNotIn(sentinel, out_svg.read_text(encoding="utf-8"))

            write_text_atomic(out_svg, out_svg.read_text(encoding="utf-8") + sentinel + "\n")
            custom_svg.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40">'
                '<rect x="2" y="2" width="36" height="36" stroke="#000" fill="#fff"/>'
                '<circle id="port:out" cx="40" cy="20" r="2"/>'
                "</svg>\n",
                encoding="utf-8",
            )
            rc_stencil = main(
                [
                    "compile",
                    str(spec_path),
                    "--if-changed",
                    "--color-mode",
                    "dark",
                    "--theme",
                    str(theme_path),
                    "--stencil-dir",
                    str(sdir),
                ]
            )
            self.assertEqual(rc_stencil, 0)
            self.assertNotIn(sentinel, out_svg.read_text(encoding="utf-8"))

            rc_bake1 = main(["compile", str(spec_path), "--bake", "--stencil-dir", str(sdir)])
            self.assertEqual(rc_bake1, 0)
            write_text_atomic(out_svg, out_svg.read_text(encoding="utf-8") + sentinel + "\n")
            rc_bake2 = main(
                ["compile", str(spec_path), "--bake", "--if-changed", "--stencil-dir", str(sdir)]
            )
            self.assertEqual(rc_bake2, 0)
            self.assertIn(sentinel, out_svg.read_text(encoding="utf-8"))


class TestSyncSvgRoundTrip(unittest.TestCase):
    def test_sync_svg_translate_matrix_pinning_and_template_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            spec = {
                "schema_version": "0.1",
                "title": "Sync Roundtrip",
                "templates": {
                    "branch": {
                        "params": {"sz": '1/2"'},
                        "components": {
                            "V": {
                                "stencil": "ball_valve",
                                "pos": [0.0, 0.0],
                                "size": "{sz}",
                                "nc_ports": ["inlet", "outlet"],
                                "label": "BV",
                            }
                        },
                        "nets": [],
                    }
                },
                "zones": {
                    "Z1": {
                        "label": "Zone 1",
                        "border": "dashed",
                        "origin": [0.0, 0.0],
                        "instances": {
                            "B1": {"template": "branch", "at": [0.0, 4.0], "params": {"sz": '1/2"'}}
                        },
                    }
                },
                "components": {
                    "C1": {
                        "stencil": "fuse",
                        "zone": "Z1",
                        "pos": [0.0, 0.0],
                        "nc_ports": ["in", "out"],
                        "label": "C1",
                    },
                    "C2": {
                        "stencil": "spst_switch",
                        "zone": "Z1",
                        "pos": [4.0, 0.0],
                        "nc_ports": ["in", "out"],
                        "label": "C2",
                    },
                },
                "nets": [],
            }
            spec_path = tmp_dir / "sync.schematic.json"
            svg_path = tmp_dir / "sync.svg"
            save_spec_atomic(spec_path, spec)
            self.assertEqual(main(["compile", str(spec_path), "-o", str(svg_path)]), 0)

            svg_text = svg_path.read_text(encoding="utf-8")
            svg_text = re.sub(
                r'(<g id="comp:C1"[^>]*?)transform="translate\([^"]*\)"',
                r'\1transform="translate(51, 9)"',
                svg_text,
            )
            svg_text = re.sub(
                r'(<g id="comp:B1_V"[^>]*?)transform="translate\([^"]*\)"',
                r'\1transform="matrix(1, 0, 0, 1, 79, 201)"',
                svg_text,
            )
            write_text_atomic(svg_path, svg_text)

            updated_spec, updated_ids = sync_svg_to_spec(svg_path, spec_path)
            self.assertIn("C1", updated_ids)
            self.assertIn("B1_V", updated_ids)
            self.assertNotIn("C2", updated_ids)
            self.assertEqual(updated_spec["components"]["C1"]["pos"], [1.25, 0.25])
            self.assertTrue(updated_spec["components"]["C1"]["pinned"])
            self.assertNotIn("pinned", updated_spec["components"]["C2"])
            self.assertEqual(updated_spec["zones"]["Z1"]["overrides"]["B1_V"]["pos"], [2.0, 5.0])
            self.assertTrue(updated_spec["zones"]["Z1"]["overrides"]["B1_V"]["pinned"])

            rc_recomp = main(["sync-svg", str(svg_path), str(spec_path), "--compile"])
            self.assertEqual(rc_recomp, 0)
            re_root = ET.fromstring(svg_path.read_text(encoding="utf-8"))
            c1_g = _find_by_id(re_root, "comp:C1")
            self.assertEqual(c1_g.attrib.get("transform"), "translate(50,10)")

            bom_svg = tmp_dir / "bom.svg"
            bom_svg.write_bytes(b"\xef\xbb\xbf<svg xmlns='http://www.w3.org/2000/svg'/>")
            with self.assertRaises(SchemgridError) as ctx_bom:
                sync_svg_to_spec(bom_svg, spec_path)
            self.assertEqual(ctx_bom.exception.exit_code, 2)

            dtd_svg = tmp_dir / "dtd.svg"
            dtd_svg.write_text(
                '<!DOCTYPE svg><svg xmlns="http://www.w3.org/2000/svg"/>\n',
                encoding="utf-8",
            )
            with self.assertRaises(SchemgridError) as ctx_dtd:
                sync_svg_to_spec(dtd_svg, spec_path)
            self.assertEqual(ctx_dtd.exception.exit_code, 2)


class TestAssemblyBomAndRunSchedule(unittest.TestCase):
    def test_bom_aggregation_rail_unification_hose_parsing_and_formats(self) -> None:
        spec = {
            "schema_version": "0.1",
            "title": "System BOM",
            "templates": {
                "valve_drop": {
                    "params": {"sz": '1/2"', "pn": "BV-500"},
                    "components": {
                        "VALVE": {
                            "stencil": "ball_valve",
                            "pos": [0.0, 0.0],
                            "size": "{sz}",
                            "part_no": "{pn}",
                            "note": "Brass | 600 WOG",
                            "nc_ports": ["inlet", "outlet"],
                        }
                    },
                    "nets": [],
                }
            },
            "zones": {
                "Z_A": {
                    "label": "Zone A",
                    "origin": [0.0, 0.0],
                    "instances": {
                        "D1": {"template": "valve_drop", "at": [0.0, 0.0]},
                        "D2": {"template": "valve_drop", "at": [4.0, 0.0]},
                    },
                },
                "Z_B": {"label": "Zone B", "origin": [0.0, 6.0]},
            },
            "components": {
                "U1": {
                    "stencil": "dc_source",
                    "zone": "Z_B",
                    "pos": [0.0, 0.0],
                    "label": "U1",
                },
                "F1": {
                    "stencil": "fuse",
                    "zone": "Z_B",
                    "pos": [3.0, 0.0],
                    "label": "F1",
                },
                "G1": {
                    "stencil": "gnd_chassis",
                    "zone": "Z_B",
                    "pos": [0.0, 2.0],
                    "bind_net": "GND_BUS",
                },
                "G2": {
                    "stencil": "gnd_chassis",
                    "zone": "Z_B",
                    "pos": [3.0, 2.0],
                    "bind_net": "GND_BUS",
                },
                "G_SOLO": {
                    "stencil": "gnd_chassis",
                    "zone": "Z_B",
                    "pos": [6.0, 2.0],
                    "bind_net": "CHASSIS_ISO",
                },
                "S1": {
                    "stencil": "spst_switch",
                    "zone": "Z_B",
                    "pos": [6.0, 0.0],
                    "nc_ports": ["in"],
                },
                "V_H1": {
                    "stencil": "ball_valve",
                    "zone": "Z_B",
                    "pos": [0.0, 4.0],
                    "size": '3/8"',
                    "nc_ports": ["inlet"],
                },
                "V_H2": {
                    "stencil": "ball_valve",
                    "zone": "Z_B",
                    "pos": [4.0, 4.0],
                    "size": '3/8"',
                    "nc_ports": ["outlet"],
                },
            },
            "nets": [
                {"id": "GND_DROP_1", "from": "U1.neg", "to": "G1", "style": "WIRE_GND"},
                {"id": "GND_DROP_2", "from": "F1.out", "to": "G2.pin", "style": "WIRE_GND"},
                {"id": "SOLO_DROP", "from": "S1.out", "to": "G_SOLO", "style": "WIRE_GND"},
                {
                    "id": "H_MAIN",
                    "from": "V_H1.outlet",
                    "to": "V_H2.inlet",
                    "style": "HOSE_FLEX_LP",
                    "label": '3/8" Hose 108" | LP',
                },
                {
                    "id": "H_SHORT",
                    "from": "V_H1.inlet",
                    "to": "V_H2.outlet",
                    "style": "HOSE_ASSY_SOLID",
                    "label": '1/4"x18"',
                },
            ],
        }
        reg = StencilRegistry()
        report_st = build_bom(spec, reg, group_by="stencil")
        stencil_ids = {r.stencil_id for r in report_st.components}
        self.assertNotIn("gnd_chassis", stencil_ids)
        valve_half = [
            r for r in report_st.components if r.stencil_id == "ball_valve" and r.size == '1/2"'
        ]
        self.assertEqual(len(valve_half), 1)
        self.assertEqual(valve_half[0].qty, 2)
        self.assertEqual(valve_half[0].designators, ("D1_VALVE", "D2_VALVE"))

        report_zn = build_bom(spec, reg, group_by="zone")
        self.assertEqual(report_zn.group_by, "zone")

        runs_by_id = {r.net_id: r for r in report_st.runs}
        self.assertIn("GND_BUS", runs_by_id)
        self.assertEqual(runs_by_id["GND_BUS"].from_ref, "U1.neg")
        self.assertEqual(runs_by_id["GND_BUS"].to_ref, "F1.out")
        self.assertEqual(runs_by_id["GND_BUS"].pins, ("U1.neg", "F1.out"))

        self.assertIn("CHASSIS_ISO", runs_by_id)
        self.assertEqual(runs_by_id["CHASSIS_ISO"].from_ref, "S1.out")
        self.assertEqual(runs_by_id["CHASSIS_ISO"].to_ref, "G_SOLO.pin")

        self.assertEqual(runs_by_id["H_MAIN"].size, '3/8"')
        self.assertEqual(runs_by_id["H_MAIN"].cut_length, '108"')
        self.assertEqual(runs_by_id["H_SHORT"].size, '1/4"')
        self.assertEqual(runs_by_id["H_SHORT"].cut_length, '18"')

        md_text = format_bom(report_st, "md")
        self.assertIn("## Component & Fitting BOM", md_text)
        self.assertIn("## Wire & Hose Run Schedule", md_text)
        self.assertIn(r"Brass \| 600 WOG", md_text)
        self.assertIn(r'3/8" Hose 108" \| LP', md_text)
        self.assertTrue(md_text.endswith("\n"))

        csv_text = format_bom(report_st, "csv")
        self.assertNotIn("\r\n", csv_text)
        csv_rows = list(csv.reader(io.StringIO(csv_text)))
        self.assertEqual(csv_rows[0][0], "Designator(s)")
        self.assertIn([], csv_rows)

        json_text = format_bom(report_st, "json")
        parsed = json.loads(json_text)
        self.assertEqual(parsed["group_by"], "stencil")
        self.assertIsInstance(parsed["components"], list)
        self.assertIsInstance(parsed["runs"], list)


class TestSubprocessCliEntryAndExitCodes(unittest.TestCase):
    def test_triple_entry_subprocess_commands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            sdir1 = tmp_dir / "sd1"
            sdir2 = tmp_dir / "sd2"
            sdir1.mkdir()
            sdir2.mkdir()
            (sdir1 / "custom_a.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40">'
                '<rect x="4" y="4" width="32" height="32" stroke="#000" fill="#fff"/>'
                '<circle id="port:out" cx="40" cy="20" r="2"/>'
                "</svg>\n",
                encoding="utf-8",
            )
            (sdir2 / "custom_b.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40">'
                '<rect x="4" y="4" width="32" height="32" stroke="#000" fill="#fff"/>'
                '<circle id="port:in" cx="0" cy="20" r="2"/>'
                "</svg>\n",
                encoding="utf-8",
            )

            spec = {
                "schema_version": "0.1",
                "title": "CLI Integration",
                "components": {
                    "A1": {"stencil": "custom_a", "pos": [0.0, 0.0], "label": "A1"},
                    "B1": {"stencil": "custom_b", "pos": [4.0, 0.0], "label": "B1"},
                },
                "nets": [
                    {"id": "N1", "from": "A1.out", "to": "B1.in", "style": "WIRE_SIG"}
                ],
            }
            spec_path = tmp_dir / "cli_int.schematic.json"
            svg_path = tmp_dir / "cli_int.svg"
            save_spec_atomic(spec_path, spec)
            env = _subproc_env()

            for entry_cmd in (
                [sys.executable, str(_REPO_ROOT / "schemgrid.py")],
                [sys.executable, "-m", "schemgrid"],
            ):
                p_comp = subprocess.run(
                    [
                        *entry_cmd,
                        "compile",
                        str(spec_path),
                        "-o",
                        str(svg_path),
                        "--stencil-dir",
                        str(sdir1),
                        "--stencil-dir",
                        str(sdir2),
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env=env,
                    check=False,
                )
                self.assertEqual(p_comp.returncode, 0, p_comp.stderr)
                self.assertTrue(svg_path.is_file())

                p_check = subprocess.run(
                    [
                        *entry_cmd,
                        "check",
                        str(spec_path),
                        "--json",
                        "--ascii",
                        "--stencil-dir",
                        str(sdir1),
                        "--stencil-dir",
                        str(sdir2),
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env=env,
                    check=False,
                )
                self.assertEqual(p_check.returncode, 0, p_check.stderr)
                chk_data = json.loads(p_check.stdout)
                self.assertTrue(chk_data["ok"])
                self.assertEqual(chk_data["exit_code"], 0)
                self.assertIn("ascii_map", chk_data)

                p_cat = subprocess.run(
                    [*entry_cmd, "catalog", "--json"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env=env,
                    check=False,
                )
                self.assertEqual(p_cat.returncode, 0, p_cat.stderr)
                cat_data = json.loads(p_cat.stdout)
                self.assertIn("stencils", cat_data)
                self.assertIn("line_styles", cat_data)

                p_bom = subprocess.run(
                    [
                        *entry_cmd,
                        "bom",
                        str(spec_path),
                        "--format",
                        "md",
                        "--stencil-dir",
                        str(sdir1),
                        "--stencil-dir",
                        str(sdir2),
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env=env,
                    check=False,
                )
                self.assertEqual(p_bom.returncode, 0, p_bom.stderr)
                self.assertIn("## Component & Fitting BOM", p_bom.stdout)

                p_sync = subprocess.run(
                    [
                        *entry_cmd,
                        "sync-svg",
                        str(svg_path),
                        str(spec_path),
                        "--compile",
                        "--stencil-dir",
                        str(sdir1),
                        "--stencil-dir",
                        str(sdir2),
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env=env,
                    check=False,
                )
                self.assertEqual(p_sync.returncode, 0, p_sync.stderr)

    def test_exit_codes_0_1_2(self) -> None:
        def _run_main(argv: list[str]) -> tuple[int, str, str]:
            out_buf = io.StringIO()
            err_buf = io.StringIO()
            with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                code = main(argv)
            return code, out_buf.getvalue(), err_buf.getvalue()

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            clean_path = tmp_dir / "clean.schematic.json"
            save_spec_atomic(clean_path, _make_clean_elec_spec())
            self.assertEqual(_run_main(["check", str(clean_path)])[0], 0)
            self.assertEqual(_run_main(["catalog", "--stencil", "ball_valve"])[0], 0)
            self.assertEqual(_run_main(["catalog", "--styles", "--domain", "plumbing"])[0], 0)

            coll_spec = {
                "schema_version": "0.1",
                "title": "Collision Lint Test",
                "components": {
                    "A": {"stencil": "fuse", "pos": [0.0, 0.0], "nc_ports": ["in", "out"]},
                    "B": {"stencil": "fuse", "pos": [0.0, 0.0], "nc_ports": ["in", "out"]},
                },
                "nets": [],
            }
            coll_path = tmp_dir / "coll.schematic.json"
            coll_svg = tmp_dir / "coll.svg"
            save_spec_atomic(coll_path, coll_spec)
            code, _, err = _run_main(["compile", str(coll_path), "-o", str(coll_svg)])
            self.assertEqual(code, 1)
            self.assertTrue(err.strip())
            self.assertFalse(coll_svg.exists())
            code, _, err = _run_main(["check", str(coll_path)])
            self.assertEqual(code, 1)
            self.assertTrue(err.strip())

            mate_spec = {
                "schema_version": "0.1",
                "title": "Mating Lint Test",
                "components": {
                    "V1": {
                        "stencil": "ball_valve",
                        "pos": [0.0, 0.0],
                        "size": '1/2"',
                        "nc_ports": ["inlet"],
                    },
                    "V2": {
                        "stencil": "ball_valve",
                        "pos": [2.0, 0.0],
                        "size": '3/8"',
                        "nc_ports": ["outlet"],
                    },
                },
                "nets": [
                    {"id": "BAD_MATE", "from": "V1.outlet", "to": "V2.inlet", "style": "THREAD_GAP"}
                ],
            }
            mate_path = tmp_dir / "mate.schematic.json"
            save_spec_atomic(mate_path, mate_spec)
            code, _, err = _run_main(["check", str(mate_path)])
            self.assertEqual(code, 1)
            self.assertTrue(err.strip())

            bad_json = tmp_dir / "bad.schematic.json"
            bad_json.write_text("{not-json", encoding="utf-8")
            code, _, err = _run_main(["check", str(bad_json)])
            self.assertEqual(code, 2)
            self.assertTrue(err.strip())

            bom_json = tmp_dir / "bom.schematic.json"
            bom_json.write_bytes(b"\xef\xbb\xbf{}")
            code, _, err = _run_main(["check", str(bom_json)])
            self.assertEqual(code, 2)
            self.assertTrue(err.strip())

            invalid_schema = tmp_dir / "invalid_schema.schematic.json"
            invalid_schema.write_text(json.dumps({"unknown_root_key": 123}), encoding="utf-8")
            code, _, err = _run_main(["check", str(invalid_schema)])
            self.assertEqual(code, 2)
            self.assertTrue(err.strip())

            p_err_json = subprocess.run(
                [sys.executable, str(_REPO_ROOT / "schemgrid.py"), "check", str(invalid_schema), "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=_subproc_env(),
                check=False,
            )
            self.assertEqual(p_err_json.returncode, 2)
            err_payload = json.loads(p_err_json.stdout)
            self.assertFalse(err_payload["ok"])
            self.assertEqual(err_payload["exit_code"], 2)

            unknown_st = tmp_dir / "unknown_st.schematic.json"
            save_spec_atomic(
                unknown_st,
                {
                    "schema_version": "0.1",
                    "components": {"X": {"stencil": "does_not_exist", "pos": [0.0, 0.0]}},
                    "nets": [],
                },
            )
            code, _, err = _run_main(["check", str(unknown_st)])
            self.assertEqual(code, 2)
            self.assertTrue(err.strip())
            code, _, err = _run_main(["catalog", "--stencil", "does_not_exist"])
            self.assertEqual(code, 2)
            self.assertTrue(err.strip())
            code, _, err = _run_main(
                ["compile", str(clean_path), "--stencil-dir", str(tmp_dir / "missing_dir")]
            )
            self.assertEqual(code, 2)
            self.assertTrue(err.strip())

    def test_root_shim_ignores_repo_root_pythonpath_shadowing(self) -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = f"{_REPO_ROOT}{os.pathsep}{_SRC_DIR}"
        proc = subprocess.run(
            [sys.executable, str(_REPO_ROOT / "schemgrid.py"), "catalog", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertIn("stencils", payload)


if __name__ == "__main__":
    unittest.main()
