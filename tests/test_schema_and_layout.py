from __future__ import annotations

import copy
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

_SRC_DIR = str(Path(__file__).resolve().parents[1] / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from schemgrid import __version__
from schemgrid.errors import Diagnostic, SchemgridError
from schemgrid.expand import expand_templates
from schemgrid.layout import (
    apply_baked_coords,
    render_cropped_ascii,
    resolve_layout,
)
from schemgrid.schema import (
    CELL_PX,
    DEFAULT_SCHEMA_VERSION,
    SUBGRID_DIV,
    TRACK_PX,
    coord_to_subgrid,
    dumps_canonical_spec,
    load_spec,
    save_spec_atomic,
    snap_coord,
    validate_spec,
)


class TestSchemaAndQuantization(unittest.TestCase):
    def test_package_constants_and_quantization(self) -> None:
        self.assertEqual(__version__, "0.1.0")
        self.assertEqual(CELL_PX, 40)
        self.assertEqual(SUBGRID_DIV, 4)
        self.assertEqual(TRACK_PX, 10)
        self.assertEqual(DEFAULT_SCHEMA_VERSION, "0.1")

        self.assertEqual(coord_to_subgrid(0.25), 1)
        self.assertEqual(coord_to_subgrid(6.5), 26)
        self.assertEqual(coord_to_subgrid(-0.0), 0)
        self.assertEqual(snap_coord(0.25), 0.25)
        self.assertEqual(snap_coord(6.5), 6.5)
        self.assertEqual(snap_coord(1.13), 1.25)

        neg_zero_snapped = snap_coord(-0.0)
        self.assertEqual(neg_zero_snapped, 0.0)
        self.assertEqual(math.copysign(1.0, neg_zero_snapped), 1.0)

        for bad in (True, False, float("nan"), float("inf"), float("-inf"), "1.0"):
            with self.assertRaises((ValueError, TypeError)):
                coord_to_subgrid(bad)

    def test_diagnostic_and_error_contract(self) -> None:
        d = Diagnostic(
            code="TEST_CODE",
            severity="WARNING",
            message="msg",
            target_id="C1",
            coords=(1, 2.5),
            remedy="fix it",
        )
        self.assertEqual(
            d.to_dict(),
            {
                "code": "TEST_CODE",
                "severity": "WARNING",
                "message": "msg",
                "target_id": "C1",
                "coords": [1.0, 2.5],
                "remedy": "fix it",
            },
        )
        err = SchemgridError("boom", code="BOOM", diagnostics=[d])
        self.assertEqual(err.exit_code, 2)
        self.assertEqual(err.code, "BOOM")
        self.assertEqual(err.message, "boom")
        self.assertEqual(len(err.diagnostics), 1)

    def test_schema_validation_bounds_and_physical_assembly_fields(self) -> None:
        valid_spec = {
            "schema_version": "0.1",
            "title": "Physical Assembly Spec",
            "note": "Top-level design note",
            "stencil_dirs": ["private-stencils", "custom/stencils"],
            "symbol_legend": {
                "enabled": True,
                "pos": "top_right",
                "title": "Legend",
                "exclude": ["rail_flag"],
            },
            "title_block": {
                "style": "iso_frame",
                "logo_stencil": "company_logo",
                "lines": ["LINE 1", "LINE 2"],
                "drawing_no": "DWG-001",
                "rev": "A",
                "date": "2026-12-17",
                "units": "in",
                "sheet": "1/1",
                "author": "Engineer",
                "org": "DID",
            },
            "zones": {
                "Z1": {
                    "label": "Manifold",
                    "origin": [0.0, 0.0],
                    "border": "solid",
                    "padding": 0.5,
                    "arrange": [
                        {
                            "kind": "hstack",
                            "at": [0.0, 0.0],
                            "gap": 0.5,
                            "connect_style": "THREAD_GAP",
                            "items": ["C1", "C2"],
                        }
                    ],
                }
            },
            "components": {
                "C1": {
                    "stencil": "tee_npt",
                    "zone": "Z1",
                    "rot": 90,
                    "flip_x": True,
                    "flip_y": False,
                    "scale": 1.0,
                    "label": "MAIN TEE",
                    "sublabel": "316SS",
                    "body_text": "1/2 NPT",
                    "size": "1/2\" NPT",
                    "port_sizes": {"inlet": "1/2 FNPT", "outlet": "1/2 MNPT"},
                    "part_no": "SS-8-T",
                    "label_angle": -75.0,
                    "preserve_svg_styles": True,
                    "nc_ports": ["aux"],
                    "note": "Left fitting",
                },
                "C2": {
                    "stencil": "valve_ball",
                    "zone": "Z1",
                    "label_angle": 75.0,
                    "pins": ["inlet", "outlet"],
                    "sides": "dual",
                },
            },
            "nets": [
                {
                    "id": "N1",
                    "from": "C1.outlet",
                    "to": "C2.inlet",
                    "style": "hose",
                    "size": "1/2\"",
                    "cut_length": "14.5 in",
                    "corner_radius": 0.25,
                    "note": "Jumper hose",
                }
            ],
        }
        self.assertEqual(validate_spec(valid_spec), [])

        invalid_spec = copy.deepcopy(valid_spec)
        invalid_spec["components"]["C1"]["label_angle"] = 80.0
        invalid_spec["components"]["C2"]["rot"] = True
        invalid_spec["zones"]["Z1"]["arrange"][0]["gap"] = 0.25
        invalid_spec["zones"]["Z1"]["arrange"].append(
            {
                "kind": "grid_flow",
                "cols": 2,
                "gap": 1.0,
                "connect_style": "THREAD_GAP",
                "items": ["C1", "C2"],
            }
        )
        invalid_spec["unexpected_root_key"] = 123
        diags = validate_spec(invalid_spec)
        codes = [d.code for d in diags]
        messages = "\n".join(d.message for d in diags)
        self.assertIn("SCHEMA_UNKNOWN_KEY", codes)
        self.assertIn("SCHEMA_INVALID", codes)
        self.assertIn("label_angle", messages)
        self.assertIn("rot", messages)
        self.assertIn("gap", messages)
        self.assertIn("connect_style", messages)

    def test_utf8_bom_rejected_on_load(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bom.schematic.json"
            p.write_bytes(b"\xef\xbb\xbf" + b'{"title": "BOM"}')
            with self.assertRaises(SchemgridError) as ctx:
                load_spec(p)
            self.assertEqual(ctx.exception.exit_code, 2)
            self.assertEqual(ctx.exception.code, "UTF8_BOM_ERROR")

    def test_hide_label_and_empty_label_validation_and_key_order(self) -> None:
        spec = {
            "schema_version": "0.1",
            "title": "Hide Label Contract",
            "components": {
                "NIP1": {
                    "preserve_svg_styles": False,
                    "hide_label": True,
                    "label_angle": -35,
                    "stencil": "hex_nipple_npt",
                    "pos": [0.0, 0.0],
                    "size": '1/2"',
                },
                "NIP2": {
                    "stencil": "hex_nipple_npt",
                    "pos": [2.0, 0.0],
                    "label": "",
                    "hide_label": False,
                },
            },
            "nets": [],
        }
        self.assertEqual(validate_spec(spec), [])

        text = dumps_canonical_spec(spec)
        nip1_lines = [ln for ln in text.splitlines() if '"NIP1": {' in ln]
        self.assertEqual(len(nip1_lines), 1)
        nip1_line = nip1_lines[0]
        idx_angle = nip1_line.index('"label_angle": -35')
        idx_hide = nip1_line.index('"hide_label": true')
        idx_preserve = nip1_line.index('"preserve_svg_styles": false')
        self.assertLess(idx_angle, idx_hide)
        self.assertLess(idx_hide, idx_preserve)

        nip2_lines = [ln for ln in text.splitlines() if '"NIP2": {' in ln]
        self.assertEqual(len(nip2_lines), 1)
        self.assertIn('"label": ""', nip2_lines[0])
        self.assertIn('"hide_label": false', nip2_lines[0])

        for bad_val in ("true", 1, None):
            bad_spec = copy.deepcopy(spec)
            bad_spec["components"]["NIP1"]["hide_label"] = bad_val
            diags = validate_spec(bad_spec)
            self.assertTrue(
                any(d.code == "SCHEMA_INVALID" and "hide_label" in d.message for d in diags)
            )


class TestPrettyPrinterAndAtomicSave(unittest.TestCase):
    def test_single_line_records_and_atomic_roundtrip(self) -> None:
        spec = {
            "nets": [
                {"to": "B.in", "id": "N1", "from": "A.out", "note": "main line"}
            ],
            "components": {
                "A": {"note": "comp A", "pos": [1.0, 2.0], "zone": "Z1", "stencil": "resistor"},
                "B": {"stencil": "resistor", "zone": "Z1", "pos": [4.0, 2.0]},
            },
            "zones": {
                "Z1": {
                    "note": "zone note",
                    "dock": {"gap": 2.0, "of_zone": "Z0", "dir": "right_of"},
                    "arrange": [
                        {"items": ["A", "B"], "gap": 2.0, "kind": "hstack", "at": [1.0, 2.0]}
                    ],
                    "overrides": {
                        "I1_X": {"pinned": True, "pos": [0.0, 0.0]}
                    },
                    "label": "Zone One",
                },
                "Z0": {"origin": [0.0, 0.0]},
            },
            "title": "Roundtrip Demo",
            "note": "Spec note",
        }
        text = dumps_canonical_spec(spec)
        self.assertEqual(json.loads(text), spec)
        self.assertNotIn("\r\n", text)
        self.assertTrue(text.endswith("\n"))
        self.assertFalse(text.endswith("\n\n"))

        lines = text.splitlines()
        comp_a_lines = [ln for ln in lines if '"A": {' in ln]
        self.assertEqual(len(comp_a_lines), 1)
        self.assertIn('"stencil": "resistor"', comp_a_lines[0])
        self.assertIn('"note": "comp A"', comp_a_lines[0])
        self.assertTrue(comp_a_lines[0].strip().endswith("},"))

        arrange_lines = [ln for ln in lines if '"kind": "hstack"' in ln]
        self.assertEqual(len(arrange_lines), 1)
        self.assertIn('"items": ["A", "B"]', arrange_lines[0])

        override_lines = [ln for ln in lines if '"I1_X": {' in ln]
        self.assertEqual(len(override_lines), 1)
        self.assertIn('"pinned": true', override_lines[0])

        dock_lines = [ln for ln in lines if '"dock": {' in ln]
        self.assertEqual(len(dock_lines), 1)
        self.assertIn('"of_zone": "Z0"', dock_lines[0])

        net_lines = [ln for ln in lines if '"id": "N1"' in ln]
        self.assertEqual(len(net_lines), 1)
        self.assertIn('"note": "main line"', net_lines[0])

        with tempfile.TemporaryDirectory() as td:
            out_path = Path(td) / "sub" / "demo.schematic.json"
            save_spec_atomic(out_path, spec)
            raw = out_path.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
            self.assertNotIn(b"\r\n", raw)
            reloaded = load_spec(out_path)
            self.assertEqual(reloaded["schema_version"], "0.1")
            expected = dict(spec)
            expected["schema_version"] = "0.1"
            self.assertEqual(reloaded, expected)


class TestTemplateExpansion(unittest.TestCase):
    def test_namespace_isolated_expansion_and_exports(self) -> None:
        spec = {
            "schema_version": "0.1",
            "title": "Template Expansion",
            "templates": {
                "ROW_VALVE": {
                    "params": {
                        "row": None,
                        "scale": 1.0,
                        "rot": 0,
                        "pins": ["inlet", "outlet"],
                        "fx": False,
                    },
                    "components": {
                        "IN": {
                            "stencil": "valve",
                            "label": "ROW {row} IN",
                            "scale": "{scale}",
                            "rot": "{rot}",
                            "pins": "{pins}",
                            "flip_x": "{fx}",
                        },
                        "OUT": {
                            "stencil": "nozzle",
                            "label": "ROW {row} OUT",
                            "place": {"below": "IN", "gap": 1.5},
                        },
                    },
                    "nets": [
                        {"id": "DROP", "from": "IN.outlet", "to": "OUT.inlet"}
                    ],
                    "exports": {
                        "supply": "IN.inlet",
                        "discharge": "OUT.outlet",
                    },
                }
            },
            "zones": {
                "Z_ROWS": {
                    "origin": [0.0, 0.0],
                    "instances": {
                        "R1": {
                            "template": "ROW_VALVE",
                            "params": {
                                "row": 1,
                                "scale": 1.25,
                                "rot": 90,
                                "pins": ["A", "B"],
                                "fx": True,
                            },
                        },
                        "R2": {
                            "template": "ROW_VALVE",
                            "params": {"row": 2},
                        },
                    },
                    "overrides": {
                        "R1_IN": {"pinned": True, "pos": [3.0, 4.0]}
                    },
                    "arrange": [
                        {"kind": "hstack", "at": [0.0, 0.0], "gap": 2.0, "items": ["R1", "R2"]}
                    ],
                }
            },
            "components": {
                "SRC": {"stencil": "manifold", "zone": "Z_ROWS", "pos": [0.0, -3.0]}
            },
            "nets": [
                {"id": "FEED_1", "from": "SRC.p1", "to": "R1.supply"},
                {"id": "FEED_BAD", "from": "SRC.p2", "to": "R1.missing_alias"},
            ],
        }
        snapshot = copy.deepcopy(spec)
        self.assertEqual(validate_spec(spec), [])

        expanded, diags = expand_templates(spec)
        self.assertEqual(spec, snapshot)
        self.assertEqual([d.code for d in diags], ["UNKNOWN_TEMPLATE_EXPORT"])

        r1_in = expanded["components"]["R1_IN"]
        self.assertEqual(r1_in["label"], "ROW 1 IN")
        self.assertEqual(r1_in["scale"], 1.25)
        self.assertIsInstance(r1_in["scale"], float)
        self.assertEqual(r1_in["rot"], 90)
        self.assertIsInstance(r1_in["rot"], int)
        self.assertEqual(r1_in["pins"], ["A", "B"])
        self.assertIs(r1_in["flip_x"], True)
        self.assertIs(r1_in["pinned"], True)
        self.assertEqual(r1_in["pos"], [3.0, 4.0])
        self.assertEqual(r1_in["zone"], "Z_ROWS")

        r1_out = expanded["components"]["R1_OUT"]
        self.assertEqual(r1_out["place"]["below"], "R1_IN")

        self.assertEqual(
            expanded["zones"]["Z_ROWS"]["arrange"][0]["items"],
            ["R1_IN", "R1_OUT", "R2_IN", "R2_OUT"],
        )
        self.assertNotIn("instances", expanded["zones"]["Z_ROWS"])
        self.assertNotIn("overrides", expanded["zones"]["Z_ROWS"])

        nets_by_id = {n["id"]: n for n in expanded["nets"]}
        self.assertEqual(nets_by_id["FEED_1"]["to"], "R1_IN.inlet")
        self.assertEqual(nets_by_id["R1_DROP"]["from"], "R1_IN.outlet")
        self.assertEqual(nets_by_id["R1_DROP"]["to"], "R1_OUT.inlet")
        self.assertEqual(nets_by_id["R2_DROP"]["from"], "R2_IN.outlet")

        expanded_again, diags_again = expand_templates(expanded)
        self.assertEqual(diags_again, [])
        self.assertEqual(expanded_again, expanded)


class TestLayoutDockingChainingAndBake(unittest.TestCase):
    def test_inverted_t_cross_zone_docking_and_border_none(self) -> None:
        spec = {
            "schema_version": "0.1",
            "title": "Inverted-T Sprayer Manifold",
            "zones": {
                "Z_TOOLBAR": {
                    "origin": [0.0, 10.0],
                    "border": "dashed",
                },
                "Z_MAST": {
                    "border": "none",
                    "dock": {
                        "dir": "above",
                        "of_zone": "Z_TOOLBAR",
                        "gap": 2.0,
                        "align_x": {"my": "CROSS_1", "with": "TEE_MAIN"},
                    },
                    "arrange": [
                        {"kind": "vstack", "at": [0.0, 0.0], "gap": 1.0, "items": ["GAUGE_TOP", "CROSS_1"]}
                    ],
                },
            },
            "components": {
                "ROW_1": {"stencil": "drop", "zone": "Z_TOOLBAR", "pos": [2.0, 2.0]},
                "ROW_2": {"stencil": "drop", "zone": "Z_TOOLBAR", "pos": [5.0, 2.0]},
                "ROW_3": {"stencil": "drop", "zone": "Z_TOOLBAR", "pos": [8.0, 2.0]},
                "ROW_4": {"stencil": "drop", "zone": "Z_TOOLBAR", "pos": [11.0, 2.0]},
                "TEE_MAIN": {"stencil": "tee", "zone": "Z_TOOLBAR", "pos": [6.5, 0.0]},
                "GAUGE_TOP": {"stencil": "gauge", "zone": "Z_MAST"},
                "CROSS_1": {"stencil": "cross", "zone": "Z_MAST"},
            },
            "nets": [],
        }
        self.assertEqual(validate_spec(spec), [])
        resolved, diags = resolve_layout(spec)
        self.assertEqual(diags, [])

        z_mast = resolved.zones["Z_MAST"]
        z_bar = resolved.zones["Z_TOOLBAR"]
        self.assertEqual(z_mast.border, "none")
        self.assertEqual(z_mast.padding, 0.5)
        self.assertEqual(z_bar.padding, 1.0)
        self.assertEqual(
            resolved.global_positions["CROSS_1"][0],
            resolved.global_positions["TEE_MAIN"][0],
        )
        self.assertEqual(resolved.global_positions["CROSS_1"][0], 6.5)

        mast_bottom = z_mast.global_bounds[1] + z_mast.global_bounds[3]
        bar_top = z_bar.global_bounds[1]
        self.assertAlmostEqual(bar_top - mast_bottom, 2.0, places=6)

        ascii_out = render_cropped_ascii(resolved)
        self.assertIn("=== Zone: Z_MAST", ascii_out)
        self.assertIn("=== Zone: Z_TOOLBAR", ascii_out)
        self.assertIn("[CROSS_1]", ascii_out)
        self.assertIn("[TEE_MAIN]", ascii_out)
        self.assertIn("=== Cross-Zone Alignment Summary ===", ascii_out)
        self.assertIn("ALIGN_X:", ascii_out)
        self.assertIn("CROSS_1", ascii_out)
        self.assertIn("TEE_MAIN", ascii_out)

    def test_thread_gap_auto_chaining_and_clean_bake(self) -> None:
        spec = {
            "schema_version": "0.1",
            "title": "Fitting Train",
            "note": "Keep this note",
            "templates": {
                "DUMMY": {"components": {"X": {"stencil": "cap"}}}
            },
            "zones": {
                "Z_TRAIN": {
                    "origin": [1.0, 2.0],
                    "arrange": [
                        {
                            "kind": "vstack",
                            "at": [0.0, 0.0],
                            "connect_style": "THREAD_GAP",
                            "items": ["F1", "F2", "F3"],
                        }
                    ],
                },
                "Z_HORIZ": {
                    "dock": {"dir": "right_of", "of_zone": "Z_TRAIN", "gap": 2.0},
                    "arrange": [
                        {
                            "kind": "hstack",
                            "at": [0.0, 0.0],
                            "connect_style": "THREAD_JOINT",
                            "items": ["H1", "H2"],
                        }
                    ],
                },
            },
            "components": {
                "F1": {"stencil": "elbow", "zone": "Z_TRAIN"},
                "F2": {"stencil": "nipple", "zone": "Z_TRAIN"},
                "F3": {"stencil": "valve", "zone": "Z_TRAIN"},
                "H1": {"stencil": "tee", "zone": "Z_HORIZ"},
                "H2": {"stencil": "cap", "zone": "Z_HORIZ"},
            },
            "nets": [
                {"id": "EXPLICIT_F2_F3", "from": "F2.bot", "to": "F3.top", "style": "custom"}
            ],
        }
        resolved_default, diags_default = resolve_layout(spec)
        self.assertEqual(diags_default, [])
        auto_default = [n for n in resolved_default.nets if n.get("auto_generated") is True]
        self.assertEqual(len(auto_default), 2)
        self.assertEqual(auto_default[0]["id"], "__chain_Z_TRAIN_0")
        self.assertEqual(auto_default[0]["from"], "F1.outlet")
        self.assertEqual(auto_default[0]["to"], "F2.inlet")
        self.assertEqual(auto_default[0]["style"], "THREAD_GAP")
        self.assertEqual(auto_default[1]["id"], "__chain_Z_HORIZ_0")
        self.assertEqual(auto_default[1]["from"], "H1.outlet")
        self.assertEqual(auto_default[1]["to"], "H2.inlet")
        self.assertEqual(auto_default[1]["style"], "THREAD_JOINT")

        port_calls: list[tuple[str, str]] = []

        def custom_ports(cid: str, direction: str) -> str | None:
            port_calls.append((cid, direction))
            return f"port_{direction.lower()}"

        resolved_custom, diags_custom = resolve_layout(spec, port_lookup_fn=custom_ports)
        self.assertEqual(diags_custom, [])
        auto_custom = [n for n in resolved_custom.nets if n.get("auto_generated") is True]
        self.assertEqual(auto_custom[0]["from"], "F1.port_s")
        self.assertEqual(auto_custom[0]["to"], "F2.port_n")
        self.assertEqual(auto_custom[1]["from"], "H1.port_e")
        self.assertEqual(auto_custom[1]["to"], "H2.port_w")
        self.assertEqual(
            port_calls,
            [("F1", "S"), ("F2", "N"), ("H1", "E"), ("H2", "W")],
        )

        spec_with_stray = copy.deepcopy(spec)
        spec_with_stray["nets"].append(
            {"id": "__stale", "from": "F1.outlet", "to": "F2.inlet", "auto_generated": True}
        )
        baked = apply_baked_coords(spec_with_stray, resolved_default)
        self.assertEqual(baked["note"], "Keep this note")
        self.assertIn("templates", baked)
        self.assertIn("arrange", baked["zones"]["Z_TRAIN"])
        self.assertIn("dock", baked["zones"]["Z_HORIZ"])
        self.assertEqual(baked["components"]["F1"]["pos"], [0.0, 0.0])
        self.assertEqual(baked["components"]["F2"]["pos"], [0.0, 2.0])
        self.assertEqual(baked["components"]["F3"]["pos"], [0.0, 4.0])
        self.assertEqual(
            baked["zones"]["Z_HORIZ"]["origin"],
            list(resolved_default.zones["Z_HORIZ"].origin),
        )
        self.assertEqual(len(baked["nets"]), 1)
        self.assertEqual(baked["nets"][0]["id"], "EXPLICIT_F2_F3")
        self.assertFalse(any(n.get("auto_generated") for n in baked["nets"]))

        re_resolved, re_diags = resolve_layout(baked)
        self.assertEqual(re_diags, [])
        self.assertEqual(re_resolved.global_positions, resolved_default.global_positions)

    def test_pinning_precedence_conflicts_cycles_and_grid_flow(self) -> None:
        spec_pin = {
            "schema_version": "0.1",
            "title": "Pin Precedence",
            "zones": {
                "Z1": {
                    "origin": [0.0, 0.0],
                    "arrange": [
                        {"kind": "hstack", "at": [0.0, 0.0], "gap": 2.0, "items": ["A", "B", "C"]}
                    ],
                },
                "Z2": {
                    "origin": [20.0, 20.0],
                    "pinned": True,
                    "dock": {"dir": "below", "of_zone": "Z1", "gap": 2.0},
                },
                "Z3": {
                    "origin": [50.0, 50.0],
                    "dock": {"dir": "below", "of_zone": "Z1", "gap": 2.0},
                },
            },
            "components": {
                "A": {"stencil": "box", "zone": "Z1"},
                "B": {"stencil": "box", "zone": "Z1", "pos": [10.0, 1.0], "pinned": True},
                "C": {"stencil": "box", "zone": "Z1", "pos": [9.0, 4.0]},
                "D": {"stencil": "box", "zone": "Z2", "pos": [0.0, 0.0]},
                "E": {"stencil": "box", "zone": "Z3", "pos": [0.0, 0.0]},
            },
            "nets": [],
        }
        resolved, diags = resolve_layout(spec_pin)
        self.assertEqual(resolved.local_positions["A"], (0.0, 0.0))
        self.assertEqual(resolved.local_positions["B"], (10.0, 1.0))
        self.assertEqual(resolved.local_positions["C"], (9.0, 4.0))
        self.assertEqual(resolved.zones["Z2"].origin, (20.0, 20.0))
        self.assertEqual(resolved.zones["Z3"].origin, (50.0, 50.0))

        warn_targets = {d.target_id for d in diags if d.code == "PIN_CONFLICT_WARNING"}
        self.assertEqual(warn_targets, {"C", "Z3"})
        self.assertNotIn("B", warn_targets)
        self.assertNotIn("Z2", warn_targets)

        spec_place_cycle = {
            "schema_version": "0.1",
            "title": "Place Cycle",
            "zones": {"Z1": {"origin": [0.0, 0.0]}},
            "components": {
                "P1": {"stencil": "box", "zone": "Z1", "place": {"right_of": "P2"}},
                "P2": {"stencil": "box", "zone": "Z1", "place": {"left_of": "P1"}},
            },
            "nets": [],
        }
        _, place_diags = resolve_layout(spec_place_cycle)
        self.assertIn("LAYOUT_CYCLE", [d.code for d in place_diags])

        spec_dock_cycle = {
            "schema_version": "0.1",
            "title": "Dock Cycle",
            "zones": {
                "ZA": {"dock": {"dir": "right_of", "of_zone": "ZB", "gap": 2.0}},
                "ZB": {"dock": {"dir": "left_of", "of_zone": "ZA", "gap": 2.0}},
            },
            "components": {
                "CA": {"stencil": "box", "zone": "ZA", "pos": [0.0, 0.0]},
                "CB": {"stencil": "box", "zone": "ZB", "pos": [0.0, 0.0]},
            },
            "nets": [],
        }
        _, dock_diags = resolve_layout(spec_dock_cycle)
        self.assertIn("LAYOUT_CYCLE", [d.code for d in dock_diags])

        spec_grid = {
            "schema_version": "0.1",
            "title": "Grid Flow And Portal",
            "zones": {
                "ZG": {
                    "origin": [0.0, 0.0],
                    "arrange": [
                        {
                            "kind": "grid_flow",
                            "at": [0.0, 0.0],
                            "cols": 2,
                            "col_gap": 1.0,
                            "row_gap": 1.5,
                            "items": ["G1", "G2", "G3", "G4"],
                        }
                    ],
                }
            },
            "components": {
                "G1": {"stencil": "wide", "zone": "ZG"},
                "G2": {"stencil": "std", "zone": "ZG"},
                "G3": {"stencil": "std", "zone": "ZG"},
                "G4": {"stencil": "tall", "zone": "ZG"},
                "PORT_N": {"stencil": "portal", "zone": "ZG", "zone_edge": "N"},
            },
            "nets": [],
        }

        def custom_fp(cid: str, comp: dict[str, object]) -> tuple[float, float]:
            if comp["stencil"] == "wide":
                return (2.0, 1.0)
            if comp["stencil"] == "tall":
                return (1.0, 3.0)
            return (1.0, 1.0)

        res_grid, diags_grid = resolve_layout(spec_grid, footprint_fn=custom_fp)
        self.assertEqual(diags_grid, [])
        self.assertEqual(res_grid.local_positions["G1"], (0.0, 0.0))
        self.assertEqual(res_grid.local_positions["G2"], (2.5, 0.0))
        self.assertEqual(res_grid.local_positions["G3"], (0.0, 3.5))
        self.assertEqual(res_grid.local_positions["G4"], (2.5, 3.5))
        bx, by, _, _ = res_grid.zones["ZG"].bounds
        self.assertEqual(res_grid.local_positions["PORT_N"][1], by)
        self.assertGreaterEqual(res_grid.local_positions["PORT_N"][0], bx)


if __name__ == "__main__":
    unittest.main()
