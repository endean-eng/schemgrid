"""Five-subcommand argparse CLI dispatcher enforcing 0/1/2 exit codes."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from schemgrid.bom import build_bom, format_bom
from schemgrid.cache import (
    compute_compile_digest,
    is_svg_cache_fresh,
    write_text_atomic,
)
from schemgrid.errors import Diagnostic, SchemgridError
from schemgrid.expand import expand_templates
from schemgrid.layout import ResolvedLayout, apply_baked_coords, render_cropped_ascii, resolve_layout
from schemgrid.linter import LintReport, place_labels_and_lint
from schemgrid.router import RoutingResult, resolve_all_geometries, route_schematic
from schemgrid.schema import load_spec, save_spec_atomic, validate_spec
from schemgrid.stencils import (
    ResolvedComponentGeometry,
    StencilRegistry,
    ThemeDef,
    load_theme,
    render_catalog,
)
from schemgrid.svg_emit import emit_svg
from schemgrid.sync_svg import _sync_svg_impl


def _default_svg_path(spec_path: Path) -> Path:
    name = spec_path.name
    if name.endswith(".schematic.json"):
        return spec_path.with_name(name[: -len(".schematic.json")] + ".svg")
    return spec_path.with_suffix(".svg")


def _has_errors(diags: Sequence[Diagnostic]) -> bool:
    return any(d.severity.lower() == "error" for d in diags)


def _format_diag_line(diag: Diagnostic) -> str:
    target = f" [{diag.target_id}]" if diag.target_id else ""
    coords = ""
    if diag.coords is not None:
        coords = f" @ ({diag.coords[0]:g}, {diag.coords[1]:g})"
    remedy = f" | Remedy: {diag.remedy}" if diag.remedy else ""
    return f"{diag.severity.upper()} {diag.code}{target}{coords}: {diag.message}{remedy}"


def _write_diags_stderr(diags: Sequence[Diagnostic]) -> None:
    for diag in diags:
        sys.stderr.write(_format_diag_line(diag) + "\n")


def _run_post_layout_pipeline(
    expanded_spec: dict[str, Any],
    resolved: ResolvedLayout,
    layout_diags: Sequence[Diagnostic],
    registry: StencilRegistry,
    theme: ThemeDef,
    *,
    max_crossings: int,
) -> tuple[dict[str, ResolvedComponentGeometry], RoutingResult, LintReport]:
    geoms = resolve_all_geometries(resolved, registry)
    routing, route_diags = route_schematic(expanded_spec, resolved, geoms, theme)
    report = place_labels_and_lint(
        expanded_spec,
        resolved,
        geoms,
        routing,
        theme,
        route_diagnostics=[*layout_diags, *route_diags],
        max_crossings=max_crossings,
    )
    return (geoms, routing, report)


def _run_schematic_pipeline(
    raw_spec: dict[str, Any],
    registry: StencilRegistry,
    theme: ThemeDef,
    *,
    max_crossings: int,
) -> tuple[
    dict[str, Any],
    ResolvedLayout | None,
    dict[str, ResolvedComponentGeometry] | None,
    RoutingResult | None,
    LintReport | None,
    list[Diagnostic],
]:
    expanded_spec, exp_diags = expand_templates(raw_spec)
    if _has_errors(exp_diags):
        return (expanded_spec, None, None, None, None, exp_diags)

    resolved, layout_diags = resolve_layout(
        expanded_spec,
        footprint_fn=registry.make_footprint_fn(),
        port_lookup_fn=registry.make_port_lookup_fn(expanded_spec.get("components", {})),
    )
    geoms, routing, report = _run_post_layout_pipeline(
        expanded_spec,
        resolved,
        layout_diags,
        registry,
        theme,
        max_crossings=max_crossings,
    )
    return (expanded_spec, resolved, geoms, routing, report, exp_diags)


def build_parser() -> argparse.ArgumentParser:
    """Build the 5-subcommand schemgrid CLI parser (compile, check, catalog, bom, sync-svg)."""
    parser = argparse.ArgumentParser(
        prog="schemgrid",
        description="Declarative technical schematic compiler, Manhattan router, and SVG linter.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_compile = subparsers.add_parser("compile", help="Compile a .schematic.json file to SVG.")
    p_compile.add_argument("spec", help="Path to input .schematic.json file.")
    p_compile.add_argument("-o", "--output", default=None, help="Output SVG file path.")
    p_compile.add_argument("--bake", action="store_true", help="Write resolved coordinates back to spec.")
    p_compile.add_argument("--if-changed", action="store_true", help="Skip compile when SVG digest matches.")
    p_compile.add_argument(
        "--color-mode",
        choices=("print", "dark", "auto"),
        default="print",
        help="Output SVG color mode.",
    )
    p_compile.add_argument("--theme", default=None, help="Path to custom theme override JSON.")
    p_compile.add_argument(
        "--stencil-dir",
        action="append",
        default=[],
        help="Additional custom stencil directory (repeatable).",
    )
    p_compile.add_argument(
        "--max-crossings",
        type=int,
        default=3,
        help="Maximum net crossings before warning.",
    )

    p_check = subparsers.add_parser("check", help="Validate, route, and lint a schematic spec.")
    p_check.add_argument("spec", help="Path to input .schematic.json file.")
    p_check.add_argument("--json", action="store_true", dest="as_json", help="Emit structured JSON report.")
    p_check.add_argument("--ascii", action="store_true", dest="show_ascii", help="Include cropped ASCII layout map.")
    p_check.add_argument(
        "--max-crossings",
        type=int,
        default=3,
        help="Maximum net crossings before warning.",
    )
    p_check.add_argument("--theme", default=None, help="Path to custom theme override JSON.")
    p_check.add_argument(
        "--stencil-dir",
        action="append",
        default=[],
        help="Additional custom stencil directory (repeatable).",
    )

    p_catalog = subparsers.add_parser("catalog", help="List available stencils and line styles.")
    p_catalog.add_argument("--domain", default=None, help="Filter by domain.")
    p_catalog.add_argument("--stencil", default=None, help="Inspect a single stencil by ID.")
    p_catalog.add_argument("--styles", action="store_true", help="Show line styles only.")
    p_catalog.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    p_catalog.add_argument("--theme", default=None, help="Path to custom theme override JSON.")
    p_catalog.add_argument(
        "--stencil-dir",
        action="append",
        default=[],
        help="Additional custom stencil directory (repeatable).",
    )

    p_bom = subparsers.add_parser("bom", help="Generate component BOM and wire/hose cut schedule.")
    p_bom.add_argument("spec", help="Path to input .schematic.json file.")
    p_bom.add_argument("-o", "--output", default=None, help="Output file path.")
    p_bom.add_argument(
        "--format",
        choices=("md", "csv", "json"),
        default="md",
        dest="fmt",
        help="Output format.",
    )
    p_bom.add_argument(
        "--group-by",
        choices=("stencil", "zone"),
        default="stencil",
        dest="group_by",
        help="Component BOM grouping mode.",
    )
    p_bom.add_argument(
        "--stencil-dir",
        action="append",
        default=[],
        help="Additional custom stencil directory (repeatable).",
    )

    p_sync = subparsers.add_parser("sync-svg", help="Sync nudged SVG component positions back to spec.")
    p_sync.add_argument("svg", help="Path to edited SVG file.")
    p_sync.add_argument("spec", help="Path to target .schematic.json file.")
    p_sync.add_argument(
        "--compile",
        "--re-compile",
        dest="recompile",
        action="store_true",
        help="Re-emit clean SVG after syncing.",
    )
    p_sync.add_argument("-o", "--output", default=None, help="Output SVG path when --compile is set.")
    p_sync.add_argument(
        "--color-mode",
        choices=("print", "dark", "auto"),
        default="print",
        help="Output SVG color mode when --compile is set.",
    )
    p_sync.add_argument("--theme", default=None, help="Path to custom theme override JSON.")
    p_sync.add_argument(
        "--stencil-dir",
        action="append",
        default=[],
        help="Additional custom stencil directory (repeatable).",
    )
    p_sync.add_argument(
        "--max-crossings",
        type=int,
        default=3,
        help="Maximum net crossings before warning.",
    )

    return parser


def _cmd_compile(args: argparse.Namespace) -> int:
    spec_path = Path(args.spec)
    out_path = Path(args.output) if args.output else _default_svg_path(spec_path)

    raw_spec = load_spec(spec_path)
    schema_diags = validate_spec(raw_spec)
    if _has_errors(schema_diags):
        _write_diags_stderr(schema_diags)
        return 2

    theme = load_theme(args.theme)
    registry = StencilRegistry(
        cli_stencil_dirs=args.stencil_dir,
        spec_stencil_dirs=raw_spec.get("stencil_dirs", ()),
        spec_dir=spec_path.parent,
    )
    pre_digest: str | None = None
    if args.if_changed:
        pre_digest = compute_compile_digest(raw_spec, theme, args.color_mode, registry)
        if is_svg_cache_fresh(out_path, pre_digest):
            return 0

    expanded_spec, resolved, geoms, routing, report, exp_diags = _run_schematic_pipeline(
        raw_spec,
        registry,
        theme,
        max_crossings=args.max_crossings,
    )
    if resolved is None or geoms is None or routing is None or report is None:
        _write_diags_stderr(exp_diags)
        return 2
    if not report.ok:
        _write_diags_stderr(report.diagnostics)
        return 1

    if args.bake:
        baked_spec = apply_baked_coords(raw_spec, resolved)
        save_spec_atomic(spec_path, baked_spec)
        # Recompute digest on baked_spec so subsequent --if-changed runs hit the cache.
        final_digest = compute_compile_digest(baked_spec, theme, args.color_mode, registry)
    elif pre_digest is not None:
        final_digest = pre_digest
    else:
        final_digest = compute_compile_digest(raw_spec, theme, args.color_mode, registry)

    svg_text = emit_svg(
        expanded_spec,
        resolved,
        geoms,
        routing,
        report,
        theme,
        color_mode=args.color_mode,
        registry=registry,
        spec_digest=final_digest,
    )
    write_text_atomic(out_path, svg_text)
    return 0


def _emit_check_json(
    *,
    ok: bool,
    exit_code: int,
    diagnostics: Sequence[Diagnostic],
    ascii_map: str | None = None,
    error_code: str | None = None,
    message: str | None = None,
) -> None:
    err_count = sum(1 for d in diagnostics if d.severity.lower() == "error")
    warn_count = sum(1 for d in diagnostics if d.severity.lower() == "warning")
    if not ok and err_count == 0:
        err_count = 1
    payload: dict[str, Any] = {
        "ok": ok,
        "exit_code": exit_code,
        "error_count": err_count,
        "warning_count": warn_count,
        "diagnostics": [d.to_dict() for d in diagnostics],
    }
    if error_code is not None:
        payload["error_code"] = error_code
    if message is not None:
        payload["message"] = message
    if ascii_map is not None:
        payload["ascii_map"] = ascii_map
    sys.stdout.write(json.dumps(payload, indent=2) + "\n")


def _cmd_check(args: argparse.Namespace) -> int:
    spec_path = Path(args.spec)
    raw_spec = load_spec(spec_path)
    schema_diags = validate_spec(raw_spec)
    if _has_errors(schema_diags):
        if args.as_json:
            _emit_check_json(ok=False, exit_code=2, diagnostics=schema_diags)
        else:
            _write_diags_stderr(schema_diags)
        return 2

    theme = load_theme(args.theme)
    registry = StencilRegistry(
        cli_stencil_dirs=args.stencil_dir,
        spec_stencil_dirs=raw_spec.get("stencil_dirs", ()),
        spec_dir=spec_path.parent,
    )
    _, resolved, _, _, report, exp_diags = _run_schematic_pipeline(
        raw_spec,
        registry,
        theme,
        max_crossings=args.max_crossings,
    )
    if resolved is None or report is None:
        all_err = [*schema_diags, *exp_diags]
        if args.as_json:
            _emit_check_json(ok=False, exit_code=2, diagnostics=all_err)
        else:
            _write_diags_stderr(all_err)
        return 2

    all_diags = [*schema_diags, *exp_diags, *report.diagnostics]
    code = 0 if report.ok else 1

    if args.as_json:
        ascii_map = render_cropped_ascii(resolved) if args.show_ascii else None
        _emit_check_json(
            ok=report.ok,
            exit_code=code,
            diagnostics=all_diags,
            ascii_map=ascii_map,
        )
    else:
        if all_diags:
            _write_diags_stderr(all_diags)
        if args.show_ascii:
            sys.stdout.write(render_cropped_ascii(resolved) + "\n")
    return code


def _cmd_catalog(args: argparse.Namespace) -> int:
    registry = (
        None
        if (args.styles and not args.stencil)
        else StencilRegistry(cli_stencil_dirs=args.stencil_dir)
    )
    theme = None if args.stencil else load_theme(args.theme)
    rendered = render_catalog(
        registry,
        theme,
        domain=args.domain,
        as_json=args.as_json,
        stencil_id=args.stencil,
        styles_only=bool(args.styles),
    )
    sys.stdout.write(rendered + "\n")
    return 0


def _cmd_bom(args: argparse.Namespace) -> int:
    spec_path = Path(args.spec)
    raw_spec = load_spec(spec_path)
    schema_diags = validate_spec(raw_spec)
    if _has_errors(schema_diags):
        _write_diags_stderr(schema_diags)
        return 2

    expanded_spec, exp_diags = expand_templates(raw_spec)
    if _has_errors(exp_diags):
        _write_diags_stderr(exp_diags)
        return 2

    registry = StencilRegistry(
        cli_stencil_dirs=args.stencil_dir,
        spec_stencil_dirs=raw_spec.get("stencil_dirs", ()),
        spec_dir=spec_path.parent,
    )
    report = build_bom(expanded_spec, registry, group_by=args.group_by)
    rendered = format_bom(report, fmt=args.fmt)
    if args.output:
        write_text_atomic(Path(args.output), rendered)
    else:
        sys.stdout.write(rendered)
    return 0


def _cmd_sync_svg(args: argparse.Namespace) -> int:
    svg_path = Path(args.svg)
    spec_path = Path(args.spec)
    updated_spec, updated_ids, expanded_spec, resolved, layout_diags, registry = _sync_svg_impl(
        svg_path,
        spec_path,
        cli_stencil_dirs=args.stencil_dir,
    )
    theme = load_theme(args.theme)
    if updated_ids:
        expanded_spec, resolved, geoms, routing, report, exp_diags = _run_schematic_pipeline(
            updated_spec,
            registry,
            theme,
            max_crossings=args.max_crossings,
        )
        if resolved is None or geoms is None or routing is None or report is None:
            _write_diags_stderr(exp_diags)
            return 2
    else:
        geoms, routing, report = _run_post_layout_pipeline(
            expanded_spec,
            resolved,
            layout_diags,
            registry,
            theme,
            max_crossings=args.max_crossings,
        )

    if not report.ok:
        _write_diags_stderr(report.diagnostics)
        return 1

    if args.recompile:
        digest = compute_compile_digest(updated_spec, theme, args.color_mode, registry)
        svg_text = emit_svg(
            expanded_spec,
            resolved,
            geoms,
            routing,
            report,
            theme,
            color_mode=args.color_mode,
            registry=registry,
            spec_digest=digest,
        )
        out_path = Path(args.output) if args.output else svg_path
        write_text_atomic(out_path, svg_text)

    return 0


def main(argv: list[str] | None = None) -> int:
    """Execute the schemgrid CLI and return exit code 0 (clean), 1 (lint), or 2 (fault)."""
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        if isinstance(code, int):
            return code
        return 2

    try:
        if args.command == "compile":
            return _cmd_compile(args)
        if args.command == "check":
            return _cmd_check(args)
        if args.command == "catalog":
            return _cmd_catalog(args)
        if args.command == "bom":
            return _cmd_bom(args)
        if args.command == "sync-svg":
            return _cmd_sync_svg(args)
        return 2
    except SchemgridError as exc:
        if args.command == "check" and getattr(args, "as_json", False):
            _emit_check_json(
                ok=False,
                exit_code=exc.exit_code,
                diagnostics=exc.diagnostics,
                error_code=exc.code,
                message=exc.message,
            )
        else:
            sys.stderr.write(f"ERROR {exc.code}: {exc.message}\n")
            if exc.diagnostics:
                _write_diags_stderr(exc.diagnostics)
        return exc.exit_code
