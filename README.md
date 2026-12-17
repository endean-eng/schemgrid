# schemgrid

Declarative physical schematics and shop-assembly diagrams for hardware documentation and coding agents.

`schemgrid` is a zero-dependency Python 3.11+ schematic compiler, Steiner Manhattan router, spatial collision and thread-mating linter, dual-mode (`print` / `dark`) vector SVG + BOM generator, and offline single-file browser layout canvas (`tools/grid-editor.html`). It compiles canonical UTF-8 `.schematic.json` specifications into publication-grade schematics across electrical (IEC 60617), plumbing and LP gas assemblies (ISO 10628 / NPT / SAE 45 flare), fluid-power hydraulics (ISO 1219-1), and SAE J1939 / ISOBUS control harnesses using the Python standard library exclusively (`dependencies = []`).

---

## Compiler Architecture & Dual-Surface Topology

```mermaid
%%{init: {
  'theme': 'base',
  'flowchart': {
    'wrappingWidth': 380,
    'nodeSpacing': 35,
    'rankSpacing': 50,
    'curve': 'basis'
  },
  'themeVariables': {
    'background': '#0F172A',
    'primaryColor': '#1E293B',
    'primaryTextColor': '#F8FAFC',
    'primaryBorderColor': '#38BDF8',
    'lineColor': '#38BDF8',
    'secondaryColor': '#0F172A',
    'tertiaryColor': '#1E293B',
    'edgeLabelBackground': '#0F172A',
    'clusterBkg': '#0F172A',
    'clusterBorder': '#38BDF8',
    'titleColor': '#F8FAFC'
  }
}}%%
flowchart TD
    classDef primary fill:#1E293B,stroke:#38BDF8,stroke-width:2px,color:#F8FAFC;
    classDef decision fill:#1E293B,stroke:#F59E0B,stroke-width:2px,color:#F8FAFC;
    classDef reject fill:#1E293B,stroke:#EF4444,stroke-width:2px,color:#F8FAFC;
    classDef store fill:#0F172A,stroke:#38BDF8,stroke-width:2px,color:#F8FAFC;

    Author(["Coding Agent (agents/SKILL.md) or Offline Canvas (tools/grid-editor.html)"]):::primary
    SpecIn[(".schematic.json Spec + Bundled / Private Stencils")]:::store
    HashGate{"0. SHA-256 --if-changed Header Gate (cache.py)"}:::decision
    CachedOut(["Exit 0: Reuse Fresh Cached .svg (< 2 ms)"]):::store
    Schema["1. Schema & Sub-Grid Quantizer (schema.py)"]:::primary
    Expand["2. Namespace-Isolated Template Expander (expand.py)"]:::primary
    Layout["3. Two-Stage DAG Layout & THREAD_GAP Chainer (layout.py)"]:::primary
    Route["4. Single-Canvas Steiner Manhattan A* Router (router.py)"]:::primary
    LintGate{"5. Spatial, Occlusion & Port-Mating Gate (linter.py)"}:::decision
    DiagOut(["Exit 1 (Lint Diagnostic) or Exit 2 (Schema / IO Fault)"]):::reject
    Artifacts[("Exit 0: Vector .svg (svg_emit.py) + --bake JSON + BOM (bom.py)")]:::store

    Author --> SpecIn
    SpecIn --> HashGate
    HashGate -- "Cache Hit" --> CachedOut
    HashGate -- "Dirty / Forced" --> Schema --> Expand --> Layout --> Route --> LintGate
    LintGate -- "Clean" --> Artifacts
    LintGate -- "Violation" --> DiagOut

    Author ~~~ SpecIn ~~~ HashGate ~~~ Schema ~~~ Expand ~~~ Layout ~~~ Route ~~~ LintGate ~~~ Artifacts
```

---

## Core Design Invariants

* **Zero Runtime Dependencies (`Python >= 3.11`):** Runs strictly on Python standard-library modules (`json`, `argparse`, `dataclasses`, `heapq`, `math`, `pathlib`, `tempfile`, `xml.etree.ElementTree`, `importlib.resources`).
* **Sparse Zone-Relative Coordinate Truth:** Each coarse grid cell (`CELL_PX = 40`) subdivides into `SUBGRID_DIV = 4` integer routing sub-tracks (`TRACK_PX = 10`, `0.25`-cell increments). Component global coordinates satisfy `P_global(c) = O_zone(z) + P_local(c)`.
* **Retained Live-Reflow Directives & Manual Pinning:** Relational placement directives (`templates`, `arrange` `vstack`/`hstack`/`grid_flow` with optional `connect_style: "THREAD_GAP" | "THREAD_JOINT"`, `place`, and cross-zone `dock` with `align_x`/`align_y` trunk collinearity) persist alongside `--bake` coordinates while respecting `"pinned": true` locks and `"note"` annotations.
* **Two-Axis Port Mating & Rotated Callouts:** `linter.py` validates thread/flare kind compatibility (`NPT_M <-> NPT_F`, `SAE45_M -> HOSE_*`, `ELEC_PIN`, `HYD_PORT`) and nominal pipe/flare sizes (`"1/2\""`, `"3/8\""`, stepped reducers `"1/2\"x3/8\""`), while supporting rotated callouts (`label_angle` in `[-75, 75]`) via 2D oriented bounding-box (SAT) occlusion checks and upright body glyphs (`"R"`, `"S"`, `"G"`, `"1/2\""`).
* **Rectilinear Default with Opt-In Hose Fillets:** All bundled line presets default to `corner_radius_px = 0.0` for crisp orthogonal wires; flexible hoses opt into smooth circular SVG `A` arc fillets per net (`"corner_radius": 12`) or per theme, dynamically clamped to `min(r, 0.45 * L_prev, 0.45 * L_next)`.
* **Single-Router Offline Browser Canvas (`tools/grid-editor.html`):** Self-contained vanilla HTML/SVG/JS drag-and-drop canvas with zero external CDN URLs and zero duplicated Steiner router code, rendering translucent orthogonal net guides, `R`/`H`/`V`/`U` hotkeys, local in-memory `.svg`/`.json` stencil previews, and compact one-line-per-record JSON output matching `schema.dumps_canonical_spec`.

---

## Repository Structure

```text
schemgrid/
+-- pyproject.toml                  # Zero-dependency PEP 621 package & CLI script entry
+-- schemgrid.py                    # Zero-install root CLI bootstrap shim
+-- LICENSE                         # Apache-2.0 + Generated Diagram Output Clarification
+-- NOTICE                          # Attribution & output exception summary
+-- agents/
|   `-- SKILL.md                    # Portable <= 120-line coding-agent operational skill
+-- tools/
|   `-- grid-editor.html            # Single-file offline browser layout canvas & playground
+-- examples/
|   +-- relay_can_box.schematic.json           # 12V relay + Deutsch DT + J1939 CAN harness
|   +-- hydraulic_circuit.schematic.json       # ISO 1219 pump, relief, 4/3 spool & cylinder
|   `-- flame_cult_2sec_plumbing.schematic.json # Monochrome 2-section cultivator plumbing sheet
+-- docs/
|   `-- decisions/                  # Architecture Decision Records (ADR-001 .. ADR-008)
+-- src/
|   `-- schemgrid/
|       +-- __init__.py             # Package version (__version__ = "0.1.0")
|       +-- __main__.py             # python -m schemgrid module entrypoint
|       +-- cli.py                  # Five-subcommand argparse CLI dispatcher (0/1/2 exits)
|       +-- errors.py               # Structured Diagnostic records & SchemgridError
|       +-- schema.py               # .schematic.json validation, quantization & atomic I/O
|       +-- expand.py               # Pre-layout sub-assembly template expansion
|       +-- layout.py               # Two-stage DAG layout, THREAD_GAP chaining & ASCII maps
|       +-- stencils.py             # StencilRegistry, theme loader, mirroring & catalog
|       +-- parametric.py           # Sub-grid 1..48-pin parametric stencil generators
|       +-- svg_ingest.py           # Private .svg & .ports.json ingestion with XXE gate
|       +-- router.py               # Corridor-first Steiner Manhattan A*, portals & rails
|       +-- linter.py               # Two-axis MATING_MISMATCH & 2D OBB SAT label linter
|       +-- cache.py                # SHA-256 input digest & 512 B --if-changed header check
|       +-- svg_emit.py             # Dual-mode SVG emitter, opt-in fillets & chrome blocks
|       +-- sync_svg.py             # Inkscape comp:* translate/matrix snap-back importer
|       +-- bom.py                  # Assembly fitting BOM & wire/hose cut-list exporter
|       `-- data/
|           +-- themes/default.json # Print/dark palettes & 0.0-default line presets
|           `-- stencils/           # Bundled 6-pack JSON stencils + PROVENANCE.json
`-- tests/
    +-- test_schema_and_layout.py               # Schema, template & layout unittest suite
    +-- test_stencils_ingest_and_provenance.py  # Provenance, mirroring, parametric & SVG tests
    +-- test_router_mating_and_linter.py        # Router, portal, mating & rotated-label tests
    +-- test_svg_cli_and_bom.py                 # SVG emit, opt-in fillets, cache, BOM & CLI tests
    `-- test_end_to_end_canvas_and_examples.py  # End-to-end examples, offline canvas & skill gates
```

---

## Quickstart & Verification

### Prerequisites
* Python `>= 3.11` (standard library only; no third-party runtime packages).

### Installation & Reference Examples

```bash
# Zero-install execution directly from a repository checkout
python schemgrid.py catalog

# Lint and compile the reference multi-domain examples
python schemgrid.py check examples/flame_cult_2sec_plumbing.schematic.json --json --ascii
python schemgrid.py compile examples/flame_cult_2sec_plumbing.schematic.json --color-mode print -o flame_cult.svg
python schemgrid.py compile examples/relay_can_box.schematic.json --color-mode dark -o relay_can_box.svg
python schemgrid.py compile examples/hydraulic_circuit.schematic.json --color-mode print -o hydraulic_circuit.svg

# Export fitting BOM and unified wire/hose cut schedule
python schemgrid.py bom examples/flame_cult_2sec_plumbing.schematic.json --format md

# Editable install (or pipx install . / uv tool install .) and full stdlib test suite
python -m pip install -e .
python -m unittest discover -s tests -v
```

### CLI Surface (`v0.1.0`)

| Subcommand | Purpose | Exit Codes |
| :--- | :--- | :--- |
| `schemgrid compile <spec.json>` | Resolve layout, route orthogonal nets, lint, emit `.svg` (`--if-changed`), and optionally `--bake` coordinates | `0` clean, `1` lint, `2` schema/IO |
| `schemgrid check <spec.json>` | Run layout, routing, collision, and mating gates with `--json` remedies and `--ascii` zone maps | `0` clean, `1` lint, `2` schema/IO |
| `schemgrid catalog` | List bundled/custom stencil IDs, parametric options, valid port names, and line styles (`--stencil-dir`) | `0` clean, `2` IO |
| `schemgrid sync-svg <svg> <spec.json>` | Snap nudged `<g id="comp:*">` transforms back to `.schematic.json` with `"pinned": true` (`--compile`) | `0` clean, `1` lint, `2` schema/IO |
| `schemgrid bom <spec.json>` | Export deterministic Markdown (`md`), CSV, or JSON component callout and hose/wire run schedules | `0` clean, `2` schema/IO |

---

## Offline Browser Canvas & Coding-Agent Workflow

### Visual Drag-and-Drop Canvas (`tools/grid-editor.html`)
Open `tools/grid-editor.html` directly in any local desktop browser (`file://`, zero server or internet connection required):
* **3 Instant Presets & Local Open/Save:** Switch between the electrical/CAN, ISO 1219 hydraulic, and monochrome 2-section flame cultivator presets, open any `.schematic.json` from disk, and press `Ctrl+S` to save deterministic one-line-per-record JSON.
* **Transform & Pinning Hotkeys:** Drag components or zones on `0.25 | 0.5 | 1.0` cell snap steps (`"pinned": true`, or `zones.<Z>.overrides.<INST>_<CHILD>` for expanded template instances). Select a component and press `R` (`rot` `+90`), `H` (`flip_x`), `V` (`flip_y`), or `U` (unpin for next CLI `--bake`).
* **Local Private Stencil Loader:** Click `Load Custom Stencils (.svg/.json)` to preview proprietary `.svg` symbols and `.ports.json` sidecars strictly inside local browser memory, then run `python schemgrid.py compile <spec.json> --stencil-dir ./private-stencils --bake` for final Steiner Manhattan routing and lint verification.

### Coding-Agent Skill (`agents/SKILL.md`)
Point any coding agent at [`agents/SKILL.md`](agents/SKILL.md) for a self-contained `<= 120`-line operational contract covering the `catalog -> JSON -> check --json --ascii -> compile --bake --if-changed -> bom` loop, `THREAD_GAP` fitting trains, `MATING_MISMATCH` fixes, opt-in `corner_radius`, and `--stencil-dir` usage.

---

## Private `.svg` Stencils & Port-Tagging Guide

Place custom `.svg` symbols (and optional `<stencil_id>.ports.json` sidecars) in gitignored `private-stencils/` or pass `--stencil-dir <dir>` (or `"stencil_dirs": ["./private-stencils"]` in `.schematic.json`). External stencils take precedence over parametric and bundled packs without touching open-source stencil assets.

### Inline SVG `id="port:<name>"` Markers
`svg_ingest.py` normalizes `<svg viewBox="...">` artwork onto `size_cells` (`CELL_PX = 40` per cell; `data-size-cells="W,H"` or `width`/`height` multiple of `40`), rejects DTD/XXE/script/external-href payloads, recolors monochrome strokes to theme `ink` unless `data-preserve-styles="true"` is set (e.g. brand logos in `title_block.logo_stencil`), and extracts any element with `id="port:<name>"` as a logical connection port:

```xml
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40" data-size-cells="1,1">
  <rect x="6" y="10" width="28" height="20" fill="#FFFFFF" stroke="#000000" stroke-width="1.75"/>
  <circle id="port:inlet" cx="0" cy="20" r="1" data-dir="W" data-mate-kind="NPT_F" data-mate-size="3/8"/>
  <circle id="port:outlet" cx="40" cy="20" r="1" data-dir="E" data-mate-kind="SAE45_M" data-mate-size="3/8"/>
</svg>
```

### Optional `<stencil_id>.ports.json` Sidecar
When keeping raw CAD/Illustrator `.svg` exports untouched, place `<stencil_id>.ports.json` beside `<stencil_id>.svg` to declare cell footprint, port coordinates (in centered pixel space `[-20*W..20*W, -20*H..20*H]`), and upright glyphs:

```json
{
  "display_name": "Custom Burner Valve",
  "domain": "plumbing",
  "size_cells": [1.0, 1.0],
  "upright_glyphs": [{"text": "B", "at": [0.0, 0.0], "font_size_px": 11.0}],
  "ports": {
    "inlet": {"pos": [-20.0, 0.0], "dir": "W", "mate_kind": "NPT_F", "mate_size": "3/8"},
    "outlet": {"pos": [20.0, 0.0], "dir": "E", "mate_kind": "SAE45_M", "mate_size": "3/8"}
  }
}
```

---

## Architecture Decision Records

| Record | Decision Scope | Artifact |
| :--- | :--- | :--- |
| `ADR-001` | Zero-Dependency Stdlib Schematic Compiler and Dual-Surface Canvas | [`ADR-001`](docs/decisions/ADR-001_2026-12-16_Zero-Dependency-Stdlib-Schematic-Compiler-And-Dual-Surface-Canvas.md) |
| `ADR-002` | Canonical JSON Schema, Zone-Relative Coordinates, and Live Reflow | [`ADR-002`](docs/decisions/ADR-002_2026-12-16_Canonical-JSON-Schema-Zone-Relative-Coordinates-And-Live-Reflow.md) |
| `ADR-003` | Non-Scaling Stencils, Portal Checkpoints, and Steiner Manhattan Routing | [`ADR-003`](docs/decisions/ADR-003_2026-12-16_Non-Scaling-Stencils-Portal-Checkpoints-And-Steiner-Manhattan-Routing.md) |
| `ADR-004` | Schemgrid Dual-CLI Packaging, Subcommand Surface, and Color Modes | [`ADR-004`](docs/decisions/ADR-004_2026-12-16_Schemgrid-Dual-CLI-Packaging-Subcommand-Surface-And-Color-Modes.md) |
| `ADR-005` | Multi-Domain Scope, Parametric Stencils, and Apache Output Exception | [`ADR-005`](docs/decisions/ADR-005_2026-12-16_Multi-Domain-Scope-Parametric-Stencils-And-Apache-Output-Exception.md) |
| `ADR-006` | Virtual Rail Flags, Subassembly Templates, Title Blocks, and BOM Export | [`ADR-006`](docs/decisions/ADR-006_2026-12-16_Virtual-Rail-Flags-Subassembly-Templates-Title-Blocks-And-BOM-Export.md) |
| `ADR-007` | Single-Router Canvas Boundary, Corridor A*, and Deterministic SVG Caching | [`ADR-007`](docs/decisions/ADR-007_2026-12-16_Single-Router-Canvas-Boundary-Corridor-A-Star-And-Deterministic-SVG-Caching.md) |
| `ADR-008` | Private SVG Stencils, Monochrome Assembly Silhouettes, and Thread Mating | [`ADR-008`](docs/decisions/ADR-008_2026-12-17_Private-SVG-Stencils-Monochrome-Assembly-Silhouettes-And-Thread-Mating.md) |

---

## License & Generated Diagram Output Exception

`schemgrid` is distributed under the **Apache License, Version 2.0** (`LICENSE` and `NOTICE`), augmented by the **Generated Diagram Output Clarification** (`ADR-005`): standalone `.svg` diagram files produced by running `schemgrid` on a user's `.schematic.json` specification -- including bundled stencil vector paths and CSS styling stamped into those `.svg` outputs -- do not by themselves constitute derivative works of the `schemgrid` compiler requiring Apache-2.0 `NOTICE` or license-text reproduction in downstream technical manuals, PDFs, websites, or commercial hardware documentation.
