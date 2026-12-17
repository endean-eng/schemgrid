from __future__ import annotations

import contextlib
import copy
import csv
import io
import json
import re
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = str(_REPO_ROOT / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from schemgrid.bom import build_bom
from schemgrid.cache import compute_compile_digest, is_svg_cache_fresh
from schemgrid.cli import main
from schemgrid.expand import expand_templates
from schemgrid.layout import resolve_layout
from schemgrid.linter import check_port_mating, place_labels_and_lint
from schemgrid.router import resolve_all_geometries, route_schematic
from schemgrid.schema import dumps_canonical_spec, load_spec, save_spec_atomic, validate_spec
from schemgrid.stencils import ResolvedPort, StencilRegistry, load_theme

_SVG_NS = "{http://www.w3.org/2000/svg}"
_EXAMPLE_NAMES = (
    "relay_can_box",
    "hydraulic_circuit",
    "flame_cult_2sec_plumbing",
)


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
        code = main(argv)
    return code, out_buf.getvalue(), err_buf.getvalue()


def _find_by_id(root: ET.Element, target_id: str) -> ET.Element | None:
    for elem in root.iter():
        if elem.attrib.get("id") == target_id:
            return elem
    return None


def _assert_ascii_lf_no_bom(test_case: unittest.TestCase, path: Path) -> str:
    raw = path.read_bytes()
    test_case.assertFalse(raw.startswith(b"\xef\xbb\xbf"), f"UTF-8 BOM found in {path}")
    test_case.assertNotIn(b"\r\n", raw, f"CRLF found in {path}")
    text = raw.decode("utf-8")
    for idx, ch in enumerate(text):
        code = ord(ch)
        test_case.assertTrue(
            code in (9, 10) or 32 <= code <= 126,
            f"Non-US-QWERTY ASCII char {ch!r} (U+{code:04X}) at index {idx} in {path}",
        )
    return text


def _extract_embedded_presets(html_text: str) -> dict:
    match = re.search(
        r'<script\s+id="schemgrid-presets"\s+type="application/json">\s*(\{.*?\})\s*</script>',
        html_text,
        re.DOTALL,
    )
    if match is None:
        raise AssertionError("Embedded schemgrid-presets JSON script block not found.")
    return json.loads(match.group(1))


class TestReferenceExamplesEndToEnd(unittest.TestCase):
    def test_all_three_reference_examples_check_compile_cache_and_bom(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            for name in _EXAMPLE_NAMES:
                spec_path = _REPO_ROOT / "examples" / f"{name}.schematic.json"
                self.assertTrue(spec_path.is_file(), f"Missing example {spec_path}")
                text = _assert_ascii_lf_no_bom(self, spec_path)
                spec = load_spec(spec_path)
                self.assertEqual(validate_spec(spec), [], f"Schema errors in {name}")
                self.assertEqual(dumps_canonical_spec(spec), text, f"Non-canonical JSON in {name}")

                code, stdout, stderr = _run_cli(["check", str(spec_path), "--json", "--ascii"])
                self.assertEqual(code, 0, f"check failed for {name}: {stdout} {stderr}")
                payload = json.loads(stdout)
                self.assertTrue(payload["ok"], f"ok=False for {name}: {payload}")
                self.assertEqual(payload["error_count"], 0, f"errors in {name}: {payload}")
                self.assertEqual(payload["diagnostics"], [], f"diagnostics in {name}: {payload}")
                self.assertTrue(payload.get("ascii_map"), f"empty ascii_map for {name}")

                out_print = tmp / f"{name}_print.svg"
                code1, _, err1 = _run_cli(
                    ["compile", str(spec_path), "-o", str(out_print), "--color-mode", "print", "--if-changed"]
                )
                self.assertEqual(code1, 0, f"compile print failed for {name}: {err1}")
                self.assertTrue(out_print.is_file())
                ET.fromstring(out_print.read_text(encoding="utf-8"))
                mtime_first = out_print.stat().st_mtime_ns

                code2, _, err2 = _run_cli(
                    ["compile", str(spec_path), "-o", str(out_print), "--color-mode", "print", "--if-changed"]
                )
                self.assertEqual(code2, 0, f"compile --if-changed cache hit failed for {name}: {err2}")
                self.assertEqual(out_print.stat().st_mtime_ns, mtime_first)

                out_dark = tmp / f"{name}_dark.svg"
                code_d, _, err_d = _run_cli(
                    ["compile", str(spec_path), "-o", str(out_dark), "--color-mode", "dark"]
                )
                self.assertEqual(code_d, 0, f"compile dark failed for {name}: {err_d}")
                ET.fromstring(out_dark.read_text(encoding="utf-8"))

                for fmt in ("md", "csv", "json"):
                    bcode, bout, berr = _run_cli(["bom", str(spec_path), "--format", fmt])
                    self.assertEqual(bcode, 0, f"bom {fmt} failed for {name}: {berr}")
                    self.assertTrue(bout.strip())
                    if fmt == "json":
                        bdata = json.loads(bout)
                        self.assertGreater(len(bdata["components"]), 0)
                        self.assertGreater(len(bdata["runs"]), 0)
                    elif fmt == "csv":
                        rows = list(csv.reader(io.StringIO(bout)))
                        self.assertGreater(len(rows), 2)

    def test_flame_cultivator_svg_features(self) -> None:
        spec_path = _REPO_ROOT / "examples" / "flame_cult_2sec_plumbing.schematic.json"
        spec = load_spec(spec_path)
        reg = StencilRegistry()
        theme = load_theme()
        expanded, _ = expand_templates(spec)
        resolved, layout_diags = resolve_layout(
            expanded,
            footprint_fn=reg.make_footprint_fn(),
            port_lookup_fn=reg.make_port_lookup_fn(expanded.get("components", {})),
        )
        geoms = resolve_all_geometries(resolved, reg)
        routing, route_diags = route_schematic(expanded, resolved, geoms, theme)
        report = place_labels_and_lint(
            expanded,
            resolved,
            geoms,
            routing,
            theme,
            route_diagnostics=[*layout_diags, *route_diags],
        )
        self.assertEqual(report.diagnostics, [])

        supply_segs = [s for s in routing.nets["HOSE_SUPPLY_MAIN"].segments if not s.is_stub]
        self.assertEqual(len(supply_segs), 1)
        self.assertEqual(supply_segs[0].orientation, "V")

        for jnet in ("HOSE_JUMPER_L", "HOSE_JUMPER_R"):
            jsegs = [s for s in routing.nets[jnet].segments if not s.is_stub]
            self.assertEqual(len(jsegs), 2)
            self.assertEqual({s.orientation for s in jsegs}, {"H", "V"})

        bom = build_bom(expanded, reg)
        nip_by_size = {r.size: r.qty for r in bom.components if r.stencil_id == "hex_nipple_npt"}
        self.assertEqual(nip_by_size, {'1/2"': 3, '3/8"': 6})
        self.assertEqual(sum(r.qty for r in bom.components if r.stencil_id == "tee_fitting"), 3)
        self.assertEqual(sum(r.qty for r in bom.components if r.stencil_id == "cross_fitting"), 1)

        with tempfile.TemporaryDirectory() as tmpdir:
            out_svg = Path(tmpdir) / "flame.svg"
            code, _, err = _run_cli(
                ["compile", str(spec_path), "-o", str(out_svg), "--color-mode", "print"]
            )
            self.assertEqual(code, 0, err)
            svg_text = out_svg.read_text(encoding="utf-8")
            root = ET.fromstring(svg_text)

            self.assertIsNotNone(_find_by_id(root, "layer-symbol-legend"))
            tb_group = _find_by_id(root, "layer-title-block")
            self.assertIsNotNone(tb_group)
            self.assertEqual(tb_group.attrib.get("data-style"), "minimal")
            for line in ("12 Row Flame Cult", "Plumbing Diagram", "Two Section Control"):
                self.assertIn(line, svg_text)

            glyph_texts = {
                (elem.text or "").strip()
                for elem in root.iter(f"{_SVG_NS}text")
                if "sg-upright-glyph" in elem.attrib.get("class", "")
            }
            for expected_glyph in ("R", "S", "G", '1/2"', '3/8"'):
                self.assertIn(expected_glyph, glyph_texts)

            for hidden_cid in ("CRS_MAIN", "TEE_CTR", "NIP_SUP1"):
                comp_grp = _find_by_id(root, f"comp:{hidden_cid}")
                self.assertIsNotNone(comp_grp)
                comp_label_elems = [
                    el
                    for el in comp_grp.iter(f"{_SVG_NS}text")
                    if "sg-comp-label" in el.attrib.get("class", "")
                ]
                self.assertEqual(comp_label_elems, [])

            self.assertIn("rotate(-35)", svg_text)

            nets_group = _find_by_id(root, "layer-nets")
            self.assertIsNotNone(nets_group)
            net_paths = [
                p.attrib.get("d", "")
                for p in nets_group.iter(f"{_SVG_NS}path")
            ]
            self.assertTrue(any(" A " in d for d in net_paths))

        flame_digest = compute_compile_digest(spec, theme, "print", reg)
        self.assertTrue(
            is_svg_cache_fresh(
                _REPO_ROOT / "docs" / "assets" / "flame_cult_2sec_plumbing.svg",
                flame_digest,
            )
        )
        relay_spec = load_spec(_REPO_ROOT / "examples" / "relay_can_box.schematic.json")
        relay_digest = compute_compile_digest(relay_spec, theme, "auto", reg)
        self.assertTrue(
            is_svg_cache_fresh(
                _REPO_ROOT / "docs" / "assets" / "relay_can_box.svg",
                relay_digest,
            )
        )

    def test_relay_can_box_rectilinear_no_arcs_portal_and_parametric(self) -> None:
        spec_path = _REPO_ROOT / "examples" / "relay_can_box.schematic.json"
        spec = load_spec(spec_path)
        reg = StencilRegistry()
        theme = load_theme()
        expanded, _ = expand_templates(spec)
        resolved, layout_diags = resolve_layout(
            expanded,
            footprint_fn=reg.make_footprint_fn(),
            port_lookup_fn=reg.make_port_lookup_fn(expanded.get("components", {})),
        )
        geoms = resolve_all_geometries(resolved, reg)
        routing, route_diags = route_schematic(expanded, resolved, geoms, theme)
        report = place_labels_and_lint(
            expanded,
            resolved,
            geoms,
            routing,
            theme,
            route_diagnostics=[*layout_diags, *route_diags],
        )
        self.assertEqual(report.diagnostics, [])
        self.assertEqual(len(geoms["J1"].ports), 6)
        self.assertIn("GROM1", routing.nets["WORK_FEED"].portal_slots)
        self.assertIn("GROM1", routing.nets["CAN_H"].portal_slots)
        self.assertIn("GROM1", routing.nets["CAN_L"].portal_slots)

        with tempfile.TemporaryDirectory() as tmpdir:
            out_svg = Path(tmpdir) / "relay.svg"
            code, _, err = _run_cli(
                ["compile", str(spec_path), "-o", str(out_svg), "--color-mode", "print"]
            )
            self.assertEqual(code, 0, err)
            root = ET.fromstring(out_svg.read_text(encoding="utf-8"))
            nets_group = _find_by_id(root, "layer-nets")
            self.assertIsNotNone(nets_group)
            net_paths = [
                p.attrib.get("d", "")
                for p in nets_group.iter(f"{_SVG_NS}path")
            ]
            self.assertGreater(len(net_paths), 0)
            for d_str in net_paths:
                self.assertNotIn(" A ", d_str)

    def test_hydraulic_port_mating_allowance_and_thread_gap_rejection(self) -> None:
        hyd_port = ResolvedPort(
            name="pressure",
            raw_px=(40.0, 40.0),
            stub_subgrid=(4, 3),
            stub_px=(40.0, 30.0),
            dir="N",
            mate_kind="HYD_PORT",
        )
        npt_m = ResolvedPort(
            name="inlet",
            raw_px=(80.0, 40.0),
            stub_subgrid=(8, 5),
            stub_px=(80.0, 50.0),
            dir="S",
            mate_kind="NPT_M",
        )
        npt_f = ResolvedPort(
            name="vent",
            raw_px=(100.0, 40.0),
            stub_subgrid=(11, 4),
            stub_px=(110.0, 40.0),
            dir="E",
            mate_kind="NPT_F",
        )

        for style in ("HYD_PRESSURE", "HYD_TANK_RET", "HOSE_ASSY_SOLID"):
            self.assertIsNone(
                check_port_mating(hyd_port, npt_m, "NET_M", net_style=style)
            )
            self.assertIsNone(
                check_port_mating(hyd_port, npt_f, "NET_F", net_style=style)
            )

        diag_m = check_port_mating(hyd_port, npt_m, "JOINT_M", net_style="THREAD_GAP")
        self.assertIsNotNone(diag_m)
        self.assertEqual(diag_m.code, "MATING_MISMATCH")

        diag_f = check_port_mating(hyd_port, npt_f, "JOINT_F", net_style="THREAD_GAP")
        self.assertIsNotNone(diag_f)
        self.assertEqual(diag_f.code, "MATING_MISMATCH")

    def test_private_svg_logo_and_custom_fitting_overlay(self) -> None:
        base_spec = load_spec(_REPO_ROOT / "examples" / "flame_cult_2sec_plumbing.schematic.json")
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            stencil_dir = tmp / "private"
            stencil_dir.mkdir()

            (stencil_dir / "brand_logo.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40" '
                'data-size-cells="1,1" data-preserve-styles="true">'
                '<rect x="4" y="4" width="32" height="32" fill="#D97706" stroke="#1E293B" stroke-width="2"/>'
                "</svg>\n",
                encoding="utf-8",
            )
            (stencil_dir / "custom_globe.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40" data-size-cells="1,1">'
                '<rect x="6" y="10" width="28" height="20" fill="#FFFFFF" stroke="#000000" stroke-width="1.75"/>'
                '<circle id="port:inlet" cx="0" cy="20" r="1" data-dir="W" data-mate-kind="NPT_F" data-mate-size="3/8"/>'
                '<circle id="port:outlet" cx="40" cy="20" r="1" data-dir="E" data-mate-kind="NPT_F" data-mate-size="3/8"/>'
                "</svg>\n",
                encoding="utf-8",
            )
            (stencil_dir / "custom_globe.ports.json").write_text(
                json.dumps(
                    {
                        "display_name": "Custom Globe Valve",
                        "domain": "plumbing",
                        "size_cells": [1.0, 1.0],
                        "ports": {
                            "inlet": {"pos": [-20.0, 0.0], "dir": "W", "mate_kind": "NPT_F", "mate_size": '3/8"'},
                            "outlet": {"pos": [20.0, 0.0], "dir": "E", "mate_kind": "NPT_F", "mate_size": '3/8"'},
                        },
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )

            cloned = copy.deepcopy(base_spec)
            cloned["title_block"]["logo_stencil"] = "brand_logo"
            cloned["components"]["GLB_L"]["stencil"] = "custom_globe"
            spec_file = tmp / "custom_flame.schematic.json"
            save_spec_atomic(spec_file, cloned)

            chk_code, chk_out, chk_err = _run_cli(
                ["check", str(spec_file), "--json", "--stencil-dir", str(stencil_dir)]
            )
            self.assertEqual(chk_code, 0, f"check failed: {chk_out} {chk_err}")
            chk_data = json.loads(chk_out)
            mating_diags = [d for d in chk_data["diagnostics"] if d["code"] == "MATING_MISMATCH"]
            self.assertEqual(mating_diags, [])

            out_svg = tmp / "custom_flame.svg"
            cmp_code, _, cmp_err = _run_cli(
                [
                    "compile",
                    str(spec_file),
                    "-o",
                    str(out_svg),
                    "--color-mode",
                    "print",
                    "--stencil-dir",
                    str(stencil_dir),
                ]
            )
            self.assertEqual(cmp_code, 0, cmp_err)
            svg_text = out_svg.read_text(encoding="utf-8")
            ET.fromstring(svg_text)
            self.assertIn("#D97706", svg_text)


class TestOfflineBrowserCanvasAndDocsHygiene(unittest.TestCase):
    def test_grid_editor_offline_airgap_controls_and_preset_parity(self) -> None:
        html_path = _REPO_ROOT / "tools" / "grid-editor.html"
        self.assertTrue(html_path.is_file())
        html_text = _assert_ascii_lf_no_bom(self, html_path)

        lower = html_text.lower()
        for forbidden in (
            "http://",
            "https://",
            "<script src",
            "<link href",
            "@import",
            "fetch(",
            "xmlhttprequest",
            "websocket",
            "_astar_manhattan",
            "c_zone_wall",
        ):
            self.assertNotIn(forbidden, lower, f"Forbidden token '{forbidden}' found in grid-editor.html")

        for required in (
            "DOMParser",
            'stroke-opacity="0.55"',
            "0.25",
            "0.5",
            "1.0",
            "ctrlKey",
            "metaKey",
            "overrides",
            "dumpsCanonicalSpec",
        ):
            self.assertIn(required, html_text, f"Missing required token '{required}' in grid-editor.html")

        for hotkey in ('k === "r"', 'k === "h"', 'k === "v"', 'k === "u"'):
            self.assertIn(hotkey, html_text)

        presets = _extract_embedded_presets(html_text)
        self.assertEqual(set(presets.keys()), set(_EXAMPLE_NAMES))

        reg = StencilRegistry()
        theme = load_theme()
        for name in _EXAMPLE_NAMES:
            disk_spec = load_spec(_REPO_ROOT / "examples" / f"{name}.schematic.json")
            self.assertEqual(presets[name], disk_spec, f"Preset parity mismatch for {name}")
            self.assertEqual(validate_spec(presets[name]), [])
            expanded, _ = expand_templates(presets[name])
            resolved, layout_diags = resolve_layout(
                expanded,
                footprint_fn=reg.make_footprint_fn(),
                port_lookup_fn=reg.make_port_lookup_fn(expanded.get("components", {})),
            )
            geoms = resolve_all_geometries(resolved, reg)
            routing, route_diags = route_schematic(expanded, resolved, geoms, theme)
            report = place_labels_and_lint(
                expanded,
                resolved,
                geoms,
                routing,
                theme,
                route_diagnostics=[*layout_diags, *route_diags],
            )
            self.assertEqual(report.error_count, 0, f"Preset {name} lint errors: {report.diagnostics}")

    def test_skill_and_readme_ascii_fence_and_control_plane_hygiene(self) -> None:
        skill_path = _REPO_ROOT / "agents" / "SKILL.md"
        readme_path = _REPO_ROOT / "README.md"
        self.assertTrue(skill_path.is_file())
        self.assertTrue(readme_path.is_file())

        forbidden_tokens = (
            ".agents",
            "code-strict",
            "architect-genesis",
            "docs-maintainer",
            "code-efficiency-auditor",
        )

        skill_text = _assert_ascii_lf_no_bom(self, skill_path)
        readme_text = _assert_ascii_lf_no_bom(self, readme_path)

        for label, doc_text in (("agents/SKILL.md", skill_text), ("README.md", readme_text)):
            fence_count = sum(1 for line in doc_text.splitlines() if line.strip().startswith("```"))
            self.assertEqual(fence_count % 2, 0, f"Unbalanced code fences in {label}")
            for tok in forbidden_tokens:
                self.assertNotIn(tok, doc_text, f"Forbidden token '{tok}' found in {label}")

        self.assertLessEqual(len(skill_text.splitlines()), 120)
        for req in (
            "catalog",
            "check --json --ascii",
            "compile",
            "--bake",
            "--if-changed",
            "bom",
            "THREAD_GAP",
            "flip_x",
            "flip_y",
            "MATING_MISMATCH",
            "corner_radius",
            "--stencil-dir",
        ):
            self.assertIn(req, skill_text, f"Missing '{req}' in agents/SKILL.md")

        for idx in range(1, 9):
            self.assertIn(f"ADR-00{idx}", readme_text)
        self.assertIn("```mermaid", readme_text)
        self.assertIn("~~~", readme_text)


if __name__ == "__main__":
    unittest.main()
