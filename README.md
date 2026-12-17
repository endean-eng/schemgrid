# schemgrid

Declarative schematic compiler, Steiner Manhattan router, spatial and thread-mating linter, deterministic vector SVG and BOM generator, and offline browser layout canvas for hardware documentation and coding agents.

`schemgrid` (`v0.1.0`) compiles canonical UTF-8 `.schematic.json` specifications into publication-grade `.svg` diagrams and BOM schedules across electrical (`IEC 60617`), plumbing and LP gas assemblies (`ISO 10628` / NPT / SAE 45 flare), fluid-power hydraulics (`ISO 1219-1`), and SAE J1939 control harnesses. It runs on `Python >= 3.11` using the Python standard library exclusively (`dependencies = []`) and is distributed under the `Apache-2.0` license with a `Generated Diagram Output Clarification` so compiled `.svg` drawings carry zero attribution overhead in commercial manuals and client PDFs.

![12-row 2-section LP flame cultivator plumbing assembly sheet](docs/assets/flame_cult_2sec_plumbing.svg)

*Monochrome `print`-mode shop assembly sheet compiled from [`examples/flame_cult_2sec_plumbing.schematic.json`](examples/flame_cult_2sec_plumbing.schematic.json): `border: "none"` zones, exploded `THREAD_GAP` fitting stacks, `hex_nipple_npt_sae45` SAE 45 flare cones, near-tip `-35` deg angled callouts, `hide_label` implied hex nipples, upright `R`/`S`/`G`/`1/2"`/`3/8"` glyphs, top-left `SYMBOL KEY` (`symbol_legend`), `minimal` title block, and opt-in `corner_radius: 12` filleted `HOSE_ASSY_SOLID` and double-line `HOSE_FLEX_LP` hoses.*

![12V relay, Deutsch DT06-6S, bulkhead grommet, and J1939 CAN bulkhead schematic](docs/assets/relay_can_box.svg)

*Adaptive `auto`-mode (`print` root with `@media (prefers-color-scheme: dark)`) schematic compiled from [`examples/relay_can_box.schematic.json`](examples/relay_can_box.schematic.json): docked `solid` (`RELAY_BOX`) and `dashed` (`FIELD_HARNESS`) zones, 6-pin parametric `plug_connector` (`J1 DT06-6S`), `flip_x` parametric `ecu_box` (`ECU1`), 4-slot bulkhead `grommet` (`GROM1`), `gnd_chassis` virtual ground flags, 9 Steiner T-junction dots, double-line `CAN_TWISTED_PAIR` buses, `[1]`/`[2]` `WIRE / LINE SCHEDULE` badges, and `iso_frame` title block (`SG-EX-001`).*

---

## Why `schemgrid` Exists: The Missing Middle

Hardware documentation sits between general-purpose text diagramming tools and heavyweight desktop CAD suites. Each adjacent category breaks predictably when authoring physical schematics and shop assembly sheets through version control or coding agents:

| Workflow | Physical Schematic Failure Mode | `schemgrid` Invariant |
| :--- | :--- | :--- |
| Directed graphs (`Mermaid`, `Graphviz`, `WireViz`, `ELK`) | Feedback cycles invert ranks and scramble 2D layout. | Explicit `0.25`-cell zone coordinates. |
| Raw LLM `<svg>` XML | Coordinate drift, broken corners under rotation, silent collisions. | Manhattan A* router, 2D OBB SAT lint, thread mating. |
| Desktop ECAD (`KiCad`, `QElectroTech`) | GUI-bound; no JSON spatial specs or headless lint (`GPLv2+` symbols). | Stdlib CLI, JSON lint, Apache-2.0 output. |

In physical hardware diagrams, chassis ground buses, hydraulic tank returns, and pilot relief loops create cyclic feedback paths that cause directed-graph engines (`Mermaid`/`dagre`, `Graphviz`/`WireViz`, `ELK`) to invert tiers and rearrange components unexpectedly. `schemgrid` locks components to zone-relative `0.25`-cell coordinates (`40 px` coarse grid, `10 px` sub-tracks) and compiles specs through a zero-dependency Python stdlib CLI with machine-readable `--json --ascii` diagnostics and `< 2 ms` `--if-changed` SHA-256 cache hits.

---

## Two First-Class Diagram Modes: Logic Schematics & Shop Assembly Sheets

One compiler serves both multi-domain logic schematics and monochrome physical shop assembly manuals from the same canonical `.schematic.json` schema.

### Multi-Domain Logic Schematics
* **60 Bundled Static Stencils Across 6 Packs:** `electrical` (`11`), `plumbing` (`25`), `hydraulics` (`10`), `control` (`4`), `portals` (`4`), and `rails` (`6`), all governed by `PROVENANCE.json` permissive-license checks (`clean-room`, `diagrams.net-apache-2.0`, `schemdraw-mit`).
* **6 Parametric Multi-Port Families:** `terminal_strip`, `fuse_block`, `plug_connector`, `receptacle_connector`, `ecu_box`, and `manifold_bank` synthesize `1..48` custom pin labels (`"sides": "single"` or `"dual"`) at `PIN_PITCH_PX = 20.0` (`0.5` cells) and `END_MARGIN_PX = 10.0`.
* **Zones, Portals, Virtual Rails & Sub-Assembly Templates:** Bordered (`solid`, `dashed`) or frameless (`none`) zones dock relationally (`above`, `below`, `left_of`, `right_of`) with edge or component alignment (`align_x`, `align_y`). Cross-wall nets route through 4-slot `via` portals (`grommet`, `bulkhead_pass`, `conduit_collar`, `manifold_port`). Rail flags (`gnd_chassis`, `hyd_tank_drop`, `pwr_rail_flag`, `offpage_in`, `offpage_out`) partition dense buses locally via `bind_net` while keeping BOM runs unified. Top-level `"templates"` expand pre-layout into `<INST_ID>_<CHILD_ID>` components with per-child `zones.<Z>.overrides`.

### Monochrome Physical Shop Assembly Sheets
* **Exploded Thread Stacks (`THREAD_GAP` / `THREAD_JOINT`):** `vstack` and `hstack` `arrange` rules accept `"connect_style": "THREAD_GAP"` (zero-stroke exploded spacing that still enforces mating and BOM continuity) or `"THREAD_JOINT"` (`1.0 px` dashed `"2,3"` centerline ticks).
* **Pure Silhouette Print Encoding:** `print` mode renders `#000000` ink on `#FFFFFF` paper across `16` named line styles without relying on color fills, keeping hardware manuals legible on monochrome shop printers.
* **Two-Axis `MATING_MISMATCH` Validation:** `linter.py` checks both `mate_kind` (`NPT_M <-> NPT_F/NPT`, `SAE45_M -> SAE45_SWIVEL/HOSE_END` or `HOSE_*` nets, `ELEC_PIN <-> ELEC_PIN`, and `HYD_PORT <-> NPT_*` on fluid styles while rejecting `HYD_PORT <-> NPT_*` on direct `THREAD_GAP`) and normalized nominal `mate_size` (including stepped reducers like `"1/2\"x3/8\""` and auxiliary `"port_sizes"` overrides).
* **Mirroring, Upright Interior Glyphs & Near-Tip Callouts:** Components support `"rot"` in `{0, 90, 180, 270}`, `"flip_x"`, `"flip_y"` (reflection applied before clockwise rotation), `"scale"` in `[0.40, 3.00]`, and `"hide_label": true` (suppressing exterior callouts on implied intermediate fittings while retaining `"size"` and `"part_no"` in mating lints and BOM rollups). Symbol geometry renders with `vector-effect="non-scaling-stroke"`, while intrinsic glyphs (`"R"`, `"S"`, `"G"`, `"M"`), `"body_text"` (`"1/2\""`, `"3/8\""`), and near-tip-anchored angled callouts (`"label_angle"` in `[-75, 75]`) emit as upright, unscaled sibling `<text>` elements.
* **Flare Stub Clearance, Opt-In Hose Fillets & Cut Schedules:** `SAE45_M`, `SAE45_SWIVEL`, and `HOSE_END` ports project outward lead-out stubs (`>= 20 px` at `scale >= 1.0`) so hose paths clear flare chevrons orthogonally. All `16` bundled line styles default to `corner_radius_px = 0.0` (rectilinear orthogonal corners); flexible hoses opt into circular SVG `A` arc fillets per net (`"corner_radius": 12`) or per theme, dynamically clamped at each turn:

$$r_{\mathrm{eff}} = \min(r_{\mathrm{target}},\; 0.45 \cdot L_{\mathrm{prev}},\; 0.45 \cdot L_{\mathrm{next}})$$

Circular `A` arcs emit whenever `r_eff >= 1.5 px` (bounded by crossing-bridge clearance), falling back cleanly to rectilinear `L` corners on short segments. `schemgrid bom` exports fitting counts alongside unified `bind_net` wire and hose cut schedules (`md`, `csv`, `json`).

---

## Compiler Architecture & Closed-Loop Agentic Workflow

Every global component position maps from zone origin plus local offset, quantized onto `0.25`-cell (`10 px`) integer routing sub-tracks (`CELL_PX = 40`, `SUBGRID_DIV = 4`, `TRACK_PX = 10`):

$$P_{\mathrm{global}}(c) = O_{\mathrm{zone}}(z) + P_{\mathrm{local}}(c)$$

```mermaid
%%{init: {
  'theme': 'base',
  'flowchart': {
    'wrappingWidth': 400,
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

    Start(["Author Spec: Coding Agent (agents/SKILL.md) or Engineer"]):::primary
    SpecStore[(".schematic.json + Bundled / Private Stencils")]:::store
    CacheGate{"SHA-256 --if-changed Gate<br/>(cache.py, 512 B header)"}:::decision
    CacheEnd(["Exit 0: Reuse Cached .svg (< 2 ms)"]):::store
    Expand["1. Schema Validation & Template Expansion<br/>(schema.py, expand.py)"]:::primary
    Layout["2. Two-Stage DAG Layout<br/>(arrange / place / dock + pinned, layout.py)"]:::primary
    Route["3. Corridor-First Steiner Manhattan A* Router<br/>(router.py)"]:::primary
    LintGate{"4. Spatial OBB & Mating Linter<br/>(check --json --ascii, linter.py)"}:::decision
    DiagEnd(["Exit 1: Lint Diagnostic / Exit 2: Schema or IO Fault"]):::reject
    EmitStore[("5. Deterministic .svg (schemgrid-spec-sha256)<br/>+ --bake JSON + BOM (svg_emit.py, bom.py)")]:::store
    Done(["Exit 0: Verified Hardware Sheet & BOM"]):::primary
    Canvas["Manual Pinning: tools/grid-editor.html<br/>(Offline file:// Canvas, R/H/V/U, Ctrl+S)"]:::store
    Sync["Inkscape Round-Trip: schemgrid sync-svg<br/>(Snap comp:* Transforms to pinned JSON)"]:::store

    Start --> SpecStore
    SpecStore --> CacheGate
    CacheGate -- "Cache Hit" --> CacheEnd
    CacheGate -- "Build" --> Expand
    Expand --> Layout
    Layout --> Route
    Route --> LintGate
    LintGate -- "Violation" --> DiagEnd
    LintGate -- "Clean" --> EmitStore
    EmitStore --> Done

    Start ~~~ SpecStore ~~~ CacheGate ~~~ Expand ~~~ Layout ~~~ Route ~~~ LintGate ~~~ EmitStore ~~~ Done

    Canvas -. "Save canonical JSON" .-> SpecStore
    EmitStore -. "Optional nudge in Inkscape" .-> Sync
    Sync -. "Write pinned coords" .-> SpecStore
```

### Core Compiler Modules (`src/schemgrid/`)

| Module | Stage | Key Responsibilities |
| :--- | :--- | :--- |
| `schema.py`, `expand.py` | Intake | UTF-8 No-BOM JSON validation, `0.25`-cell quantization, template expansion |
| `stencils.py`, `parametric.py`, `svg_ingest.py` | Library | 5-tier registry, 6 parametric `1..48`-pin families, XXE-gated private `.svg` ingest |
| `layout.py` | Layout | Two-stage DAG solver (`arrange`, `place`, `dock`, `pinned`), `THREAD_GAP`, `--ascii` maps |
| `router.py` | Routing | Corridor-first Steiner A* (`12`-track pad, `2..6`-track portal aprons, turn costs `10`/`25`/`140`/`75`), T-dots, bridges |
| `linter.py` | Verification | Two-axis `MATING_MISMATCH`, `_SpatialHashGrid` + near-tip 2D OBB SAT, `hide_label`, `[N]` badge fallback |
| `cache.py`, `svg_emit.py`, `bom.py`, `sync_svg.py` | Output | `0.01 px` SVG, `512 B` SHA-256 cache, `print`/`dark`/`auto`, BOM, Inkscape sync |

The router runs two-phase corridor-first Steiner Manhattan A* (`CORRIDOR_PAD_TRACKS = 12` sub-tracks = `3` coarse cells, with full-canvas fallback), protects multi-slot portal approach/exit runways via perpendicular-only aprons (`2..6` sub-tracks, with unconstrained Pass-3 fallback), enforces degree-3 T-junction dots (`JUNCTION_RADIUS_PX = 3.0`), prohibits 4-way shared-net crossings via staggered dual-T geometry, and draws crossing jump bridges (`BRIDGE_RADIUS_PX = 5.0`) on perpendicular distinct-net crossings.

### Compact `.schematic.json` Example

Relational placement directives (`dock`, `arrange`, `place`) persist alongside `--bake` coordinates and `"note"` fields while honoring `"pinned": true` locks:

```json
{
  "schema_version": "0.1",
  "title": "LP Supply Drop Segment",
  "symbol_legend": {"enabled": true, "pos": "top_left"},
  "zones": {
    "SUPPLY_DROP": {
      "origin": [14.0, 3.25],
      "border": "none",
      "arrange": [
        {"kind": "vstack", "at": [0.0, 0.0], "gap": 0.75, "connect_style": "THREAD_GAP",
         "items": ["FILT1", "NIP_SUP1", "SOL_M", "FLR_SUP1"]},
        {"kind": "vstack", "at": [0.0, 9.25], "gap": 0.75, "connect_style": "THREAD_GAP",
         "items": ["FLR_REG_IN", "REG1", "NIP_REG_CRS"]}
      ]
    }
  },
  "components": {
    "FILT1": {"stencil": "filter_wye", "zone": "SUPPLY_DROP", "rot": 90, "label": "Filter Wye, 1/2\"", "size": "1/2\""},
    "NIP_SUP1": {"stencil": "hex_nipple_npt", "zone": "SUPPLY_DROP", "rot": 90, "size": "1/2\"", "hide_label": true},
    "SOL_M": {"stencil": "solenoid_assy", "zone": "SUPPLY_DROP", "rot": 90, "label": "SH4U49", "size": "1/2\""},
    "FLR_SUP1": {"stencil": "hex_nipple_npt_sae45", "zone": "SUPPLY_DROP", "rot": 90, "label": "1/2\"", "size": "1/2\""},
    "FLR_REG_IN": {"stencil": "hex_nipple_npt_sae45", "zone": "SUPPLY_DROP", "rot": 270, "label": "1/2\"", "size": "1/2\""},
    "REG1": {"stencil": "regulator_assy", "zone": "SUPPLY_DROP", "rot": 90, "label": "1584VL", "size": "1/2\"", "port_sizes": {"gauge": "1/4\""}},
    "GAUGE1": {"stencil": "stemmed_gauge", "zone": "SUPPLY_DROP", "place": {"right_of": "REG1", "gap": 0.75}, "rot": 90, "label": "1/4\" x 60psi", "size": "1/4\""},
    "NIP_REG_CRS": {"stencil": "hex_nipple_npt", "zone": "SUPPLY_DROP", "rot": 90, "size": "1/2\"", "hide_label": true}
  },
  "nets": [
    {"id": "HOSE_SUPPLY_MAIN", "from": "FLR_SUP1.outlet", "to": "FLR_REG_IN.outlet",
     "style": "HOSE_ASSY_SOLID", "label": "1/2\"x54\"", "size": "1/2\"", "cut_length": "54\"", "corner_radius": 12},
    {"id": "REG_GAUGE_JOINT", "from": "REG1.gauge", "to": "GAUGE1.stem", "style": "THREAD_GAP"}
  ]
}
```

### 4-Step AI Coding-Agent Loop (`agents/SKILL.md`)

Point any coding agent at [`agents/SKILL.md`](agents/SKILL.md) (a compact `47`-line portable contract) to run a deterministic edit-verify loop without visual guesswork:

1. **Discover Vocabulary:** Run `python schemgrid.py catalog --json` (plus `--stencil-dir` if private parts exist) to inspect valid stencil IDs, port names, parametric families, and line styles.
2. **Author Relational Spec:** Write `.schematic.json` using `zones`, `dock`, `arrange` (`THREAD_GAP` / `THREAD_JOINT`), `place`, and `templates`.
3. **Lint Against Structured Remedies:** Run `python schemgrid.py check <spec.schematic.json> --json --ascii` and iterate on `diagnostics[].remedy` to clear exit-`1` lint errors (`MATING_MISMATCH`, `CELL_COLLISION`, `LABEL_OCCLUSION`, plus layout/routing errors) and inspect any exit-`0` warnings (`NEAR_MISS_ALIGNMENT`, `DANGLING_PORT`, `EXCESS_CROSSINGS`) until clean.
4. **Compile & Export Schedules:** Run `python schemgrid.py compile <spec.schematic.json> --bake --if-changed --color-mode print -o <out.svg>` and `python schemgrid.py bom <spec.schematic.json> --format md`.

---

## Interactive Offline Canvas & Air-Gapped Private `.svg` Stencils

### Offline Browser Canvas (`tools/grid-editor.html`)

Open [`tools/grid-editor.html`](tools/grid-editor.html) directly over `file://` in any desktop browser with zero internet access, zero CDN scripts, and zero local server (self-contained vanilla HTML/SVG/JS):

* **Single-Router Boundary:** Renders translucent orthogonal midpoint guide lines (`stroke-opacity="0.55"`) during interactive drags without duplicating Steiner A* routing, keeping `src/schemgrid/router.py` as the sole authoritative router.
* **3 Preloaded Presets & Snap Controls:** Switch instantaneously between `relay_can_box`, `hydraulic_circuit`, and `flame_cult_2sec_plumbing` (verified identical to `examples/*.schematic.json`), toggle `Print Monochrome` or `Blueprint Dark`, and drag components or zones on `0.25`, `0.5`, or `1.0` cell snap steps.
* **Transform Hotkeys & Canonical Save:** Press `R` (`rot` `+90` deg), `H` (`flip_x`), `V` (`flip_y`), `U` (unpin for next CLI `--bake`), and `Ctrl+S` to export deterministic one-line-per-record JSON matching `schema.dumps_canonical_spec`.
* **In-Memory Private Stencil Preview:** Click `Load Custom Stencils (.svg/.json)` to preview proprietary `.svg` silhouettes and `.ports.json` sidecars strictly inside local browser memory.
* **Inkscape Round-Trip (`sync-svg`):** When fine-tuning an emitted `.svg` in Inkscape, run `python schemgrid.py sync-svg <edited.svg> <spec.schematic.json> --compile` to snap nudged `<g id="comp:*">` transforms back into `0.25`-cell `"pinned": true` spec coordinates (or `zones.<Z>.overrides` for template children).

### Air-Gapped Private `.svg` Stencils & Port Tagging

Teams can keep proprietary valve silhouettes, custom enclosures, and brand logos out of public repositories using gitignored `private-stencils/` directories. `StencilRegistry` resolves stencil IDs in strict precedence order:

1. Repeatable CLI `--stencil-dir <path>` flags (missing paths fail fast with exit `2` and `STENCIL_DIR_NOT_FOUND`).
2. Spec-relative `"stencil_dirs"` paths inside `.schematic.json`.
3. `SCHEMGRID_STENCIL_DIR` OS environment variable (`os.pathsep`-delimited).
4. Built-in parametric families (`1..48` pins).
5. Bundled 6-pack JSON stencils.

External `.svg` files receive `"private"` provenance in memory and bypass bundled `PROVENANCE.json` checks. `svg_ingest.py` parses XML with stdlib `xml.etree.ElementTree`, rejects `<!DOCTYPE`/`<!ENTITY` (XXE protection), `<script>`, `<foreignObject>`, and `on*` event attributes (`INVALID_CUSTOM_SVG`, exit `2`), strips Inkscape/Sodipodi/RDF/CC/DC metadata, maps `viewBox` onto centered `40*W x 40*H` cell frames (`data-size-cells="W,H"`, sidecar, or `[1.0, 1.0]` default), and recolors monochrome strokes to theme `ink` unless `data-preserve-styles="true"` (or `preserve_svg_styles: true`) is set for multi-color logos referenced by `title_block.logo_stencil`. If no `port:*` elements or sidecar ports are declared, optional cardinal ports (`north`, `south`, `east`, `west`) are synthesized automatically.

**Inline `id="port:<name>"` SVG Markers:**

```xml
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40" data-size-cells="1,1">
  <rect x="6" y="10" width="28" height="20" fill="#FFFFFF" stroke="#000000" stroke-width="1.75"/>
  <circle id="port:inlet" cx="0" cy="20" r="1" data-dir="W" data-mate-kind="NPT_F" data-mate-size="3/8"/>
  <circle id="port:outlet" cx="40" cy="20" r="1" data-dir="E" data-mate-kind="SAE45_M" data-mate-size="3/8"/>
</svg>
```

**Optional `<stencil_id>.ports.json` Sidecar (Leaves Raw CAD/Inkscape `.svg` Untouched):**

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

## Installation, CLI Reference & Exit-Code Contract

### Prerequisites & Quick Start

Requires `Python >= 3.11` with zero third-party packages (`dependencies = []`). Run directly from a checkout via `python schemgrid.py` (which evicts the repo root from `sys.path` and promotes `./src` to prevent self-shadowing) or `python -m schemgrid`, or install `schemgrid` globally on `PATH`:

```bash
# Zero-install execution from repository checkout
python schemgrid.py catalog --styles
python schemgrid.py check examples/flame_cult_2sec_plumbing.schematic.json --json --ascii
python schemgrid.py compile examples/flame_cult_2sec_plumbing.schematic.json --color-mode print -o flame_cult.svg
python schemgrid.py compile examples/relay_can_box.schematic.json --color-mode auto -o relay_can_box.svg
python schemgrid.py compile examples/hydraulic_circuit.schematic.json --color-mode print -o hydraulic_circuit.svg
python schemgrid.py bom examples/flame_cult_2sec_plumbing.schematic.json --format md

# Global PATH install (pick one) or editable developer install
pipx install .
# uv tool install .
# python -m pip install -e .

# Run the 5-module stdlib unittest suite (62+ tests)
python -m unittest discover -s tests -v
```

### CLI Subcommand Reference

| Subcommand | Key Flags (Defaults) | Purpose | Exits |
| :--- | :--- | :--- | :--- |
| `compile <spec>` | `-o`, `--bake`, `--if-changed`, `--color-mode` (`print`), `--theme`, `--stencil-dir`, `--max-crossings` (`3`) | Emit .svg | `0, 1, 2` |
| `check <spec>` | `--json`, `--ascii`, `--max-crossings` (`3`), `--theme`, `--stencil-dir` | Layout, route, OBB & mating lint | `0, 1, 2` |
| `catalog` | `--domain`, `--stencil`, `--styles`, `--json`, `--theme`, `--stencil-dir` | List stencils, ports, styles | `0, 2` |
| `bom <spec>` | `-o`, `--format` (`md`), `--group-by` (`stencil`), `--stencil-dir` | Export fitting BOM & cut schedules | `0, 2` |
| `sync-svg <svg> <spec>` | `--compile`, `-o`, `--color-mode` (`print`), `--theme`, `--stencil-dir`, `--max-crossings` (`3`) | Snap `comp:*` pins | `0, 1, 2` |

Key flag details: `--color-mode` accepts `print` (default), `dark`, or `auto` (`print` root with `@media (prefers-color-scheme: dark)` overrides); `--max-crossings` defaults to `3` on `compile`, `check`, and `sync-svg`; `--format` accepts `md` (default), `csv`, or `json`; `--group-by` accepts `stencil` (default) or `zone`; `--re-compile` is an alias for `--compile` on `sync-svg`; and `--output` (`-o`) sets the target file path. Every compiled `.svg` embeds `<!-- schemgrid-spec-sha256: <64-hex> -->` on Line 2 and quantizes geometry to `0.01 px` via `fmt_num`.

### Deterministic Exit-Code Contract

* **`0` (Clean / Cache Hit):** Spec passed all error-severity validation and lint gates (non-blocking warnings still return exit `0`), or `compile --if-changed` matched the `64`-hex SHA-256 digest in the first `512 B` of the existing `.svg` (`< 2 ms` fast path).
* **`1` (Lint Error):** One or more error-severity lint diagnostics fired (`CELL_COLLISION`, `LABEL_OCCLUSION`, two-axis `MATING_MISMATCH`, or layout/routing errors). Run `check <spec> --json --ascii` to read `diagnostics[].remedy`. Non-blocking warning diagnostics (`NEAR_MISS_ALIGNMENT`, `DANGLING_PORT`, `EXCESS_CROSSINGS`) emit exit `0` and are inspectable via `check <spec> --json --ascii`.
* **`2` (Schema, Template, SVG, or I/O Fault):** Invalid JSON schema, unknown stencil or missing `--stencil-dir` (`STENCIL_DIR_NOT_FOUND`), blocked external SVG payload (`INVALID_CUSTOM_SVG`), template expansion error, or filesystem I/O failure.

---

## Architecture Decision Ledger & License

### Architecture Decision Records (`docs/decisions/`)

| Record | Status | Governed Subsystems | Artifact |
| :--- | :--- | :--- | :--- |
| `ADR-001` | Implemented | Zero-dependency stdlib compiler and dual-surface canvas | [`ADR-001`][adr-001] |
| `ADR-002` | Implemented | Canonical `.schematic.json` schema, zone coordinates, and live reflow | [`ADR-002`][adr-002] |
| `ADR-003` | Implemented | Non-scaling stencils, 4-slot portals, and Steiner Manhattan routing | [`ADR-003`][adr-003] |
| `ADR-004` | Implemented | Dual CLI packaging (`schemgrid.py` / `pipx`), subcommands, and color modes | [`ADR-004`][adr-004] |
| `ADR-005` | Implemented | Multi-domain scope, `1..48`-pin parametric stencils, and output exception | [`ADR-005`][adr-005] |
| `ADR-006` | Implemented | Virtual `bind_net` rail flags, templates, title blocks, and BOM export | [`ADR-006`][adr-006] |
| `ADR-007` | Implemented | Single-router canvas boundary, corridor A*, and `512 B` SHA-256 caching | [`ADR-007`][adr-007] |
| `ADR-008` | Implemented | Private `.svg` ingestion, monochrome silhouettes, `THREAD_GAP`, and mating | [`ADR-008`][adr-008] |

[adr-001]: docs/decisions/ADR-001_2026-12-16_Zero-Dependency-Stdlib-Schematic-Compiler-And-Dual-Surface-Canvas.md
[adr-002]: docs/decisions/ADR-002_2026-12-16_Canonical-JSON-Schema-Zone-Relative-Coordinates-And-Live-Reflow.md
[adr-003]: docs/decisions/ADR-003_2026-12-16_Non-Scaling-Stencils-Portal-Checkpoints-And-Steiner-Manhattan-Routing.md
[adr-004]: docs/decisions/ADR-004_2026-12-16_Schemgrid-Dual-CLI-Packaging-Subcommand-Surface-And-Color-Modes.md
[adr-005]: docs/decisions/ADR-005_2026-12-16_Multi-Domain-Scope-Parametric-Stencils-And-Apache-Output-Exception.md
[adr-006]: docs/decisions/ADR-006_2026-12-16_Virtual-Rail-Flags-Subassembly-Templates-Title-Blocks-And-BOM-Export.md
[adr-007]: docs/decisions/ADR-007_2026-12-16_Single-Router-Canvas-Boundary-Corridor-A-Star-And-Deterministic-SVG-Caching.md
[adr-008]: docs/decisions/ADR-008_2026-12-17_Private-SVG-Stencils-Monochrome-Assembly-Silhouettes-And-Thread-Mating.md

### License & Generated Diagram Output Clarification

`schemgrid` is licensed under the **Apache License, Version 2.0** (`Copyright 2026 Elijah N. Dean (Dean Innovative Design LLC)`). See [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE) for full legal text and permissive upstream stencil attributions (`diagrams.net` / `jgraph` under Apache-2.0 and `schemdraw` under MIT).

Under the **Generated Diagram Output Clarification** in [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE), standalone `.svg` diagram files produced by running `schemgrid` on a user's `.schematic.json` specification -- including standard bundled stencil vector paths and CSS styling stamped into those `.svg` outputs -- do not by themselves constitute derivative works of the `schemgrid` compiler requiring Apache-2.0 `NOTICE` or license-text reproduction in downstream technical manuals, client PDFs, websites, or commercial hardware documentation.
