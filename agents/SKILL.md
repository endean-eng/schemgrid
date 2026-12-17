---
name: schemgrid
description: Author, lint, compile, and export multi-domain physical schematics (.schematic.json -> .svg + BOM) using the zero-dependency schemgrid CLI and offline browser canvas.
---
# schemgrid Operational Skill

Use `schemgrid` to author canonical UTF-8 `.schematic.json` specifications across electrical, plumbing/LP gas, ISO 1219 hydraulics, and SAE J1939 control harnesses, then verify and compile them deterministically without third-party dependencies.

## 1. Closed-Loop CLI Workflow

Always discover valid stencil IDs, port names, and line styles before writing JSON, then iterate against machine-readable lint diagnostics until exit code `0`:

```bash
python schemgrid.py catalog [--domain electrical|plumbing|hydraulics|control|portals|rails] [--styles] [--stencil-dir ./private-stencils]
python schemgrid.py check <spec.schematic.json> --json --ascii
python schemgrid.py compile <spec.schematic.json> --bake --if-changed --color-mode print -o <out.svg>
python schemgrid.py bom <spec.schematic.json> --format md
```

* **Exit Codes:** `0` = clean pass (or `--if-changed` SHA-256 cache hit); `1` = layout, routing, occlusion, or port-mating diagnostic (read `diagnostics[].remedy` from `check --json --ascii`); `2` = schema validation, unknown stencil, or I/O error.
* **Color Modes:** `--color-mode print` emits crisp monochrome ink-on-white; `--color-mode dark` emits blueprint light-on-slate. Pass `--theme <theme.json>` to override palettes or line presets.

## 2. Zones, Relational Layout & Live Reflow

Every coordinate sits on a `40 px` coarse cell grid quantized to `0.25`-cell (`10 px`) sub-tracks (`P_global = O_zone + P_local`). Preserve live-reflow directives alongside `--bake` coordinates:

* **Zones:** Declare `zones.<Z>` with `"border": "solid" | "dashed" | "none"`, optional `"padding"`, and cross-zone `"dock": {"dir": "above"|"below"|"left_of"|"right_of", "of_zone": "<Z2>", "gap": 2.5, "align_x"|"align_y": "left"|"center"|"right"|"top"|"bottom"|{"my": "<C1>", "with": "<C2>"}}`.
* **Arrange Chains:** Use `zones.<Z>.arrange` rules with `"kind": "vstack" | "hstack" | "grid_flow"`, `"at": [x, y]`, `"gap": >= 0.5`, `"items": [...]`, and optional `"connect_style": "THREAD_GAP" | "THREAD_JOINT"` (`vstack`/`hstack` only) to auto-chain adjacent facing ports.
* **Relative Place:** Position secondary parts (e.g. side pressure gauges) with `"place": {"above"|"below"|"left_of"|"right_of": "<ANCHOR>", "gap": 1.0, "dx": 0.0, "dy": 0.0}`.
* **Templates & Pinning:** Define reusable sub-assemblies in `templates.<T>` (`params`, `exports`, `components`, `nets`), instantiate them in `zones.<Z>.instances.<I>`, and tune individual children via `zones.<Z>.overrides.<I>_<CHILD>`. Set `"pinned": true` to lock explicit `pos` or `origin` coordinates against reflow.
* **Portals & Rail Flags:** Place `grommet`/`bulkhead_pass` portals on bordered walls (`"zone_edge": "E"`) and route cross-wall nets with `"via": ["<PORTAL>"]`. Bind `gnd_chassis`/`hyd_tank_drop` flags with `"bind_net": "<NET_ID>"` to partition rails locally while keeping BOM runs unified.

## 3. Orientation, Thread Mating & Label Hygiene

* **Transforms:** Orient symbols with `"rot": 0 | 90 | 180 | 270`, `"flip_x": true`, and `"flip_y": true` (reflection applies before clockwise rotation). Intrinsic glyphs (`R`, `S`, `G`) and `"body_text": "1/2\""` remain upright and unmirrored automatically.
* **Two-Axis `MATING_MISMATCH` Remediation:**
  * Direct `THREAD_GAP`/`THREAD_JOINT` joints require opposite NPT genders (`NPT_M <-> NPT_F`) and matching nominal sizes. Never mate two `NPT_F` ports directly (e.g. `reducing_bushing_npt.outlet` into `globe_valve` or `solenoid_assy`) -- insert a `hex_nipple_npt` (`NPT_M..NPT_M`).
  * Step nominal sizes explicitly with `reducing_bushing_npt` (`inlet` major `NPT_M`, `outlet` minor `NPT_F`) or `reducing_hex_nipple_npt` using `"size": "1/2\"x3/8\""`. Override individual auxiliary ports via `"port_sizes": {"gauge": "1/4\""}`.
  * Orient `hex_nipple_npt_sae45` so `inlet` (`NPT_M`) threads into female fittings and `outlet` (`SAE45_M`) faces `HOSE_*` nets. Fluid lines (`HYD_*`, `HOSE_*`, `PIPE_*`, `LINE_*`) permit `HYD_PORT <-> NPT_*` connections.
  * Silence intentional unused required pins with `"nc_ports": ["2", "5"]` to avoid `DANGLING_PORT` warnings.
* **Rotated Callouts & Alignment:** Set `"label_angle": -35` (valid range `[-75, 75]`) on dense horizontal fitting trains to eliminate `LABEL_OCCLUSION`. For 2-pin cross-zone nets, align facing ports collinearly (`delta == 0`) or separate by `> 2.0` cells (`> 80 px`) to avoid `NEAR_MISS_ALIGNMENT`.

## 4. Opt-In Hose Fillets, Private Stencils & Visual Refinement

* **Curved Hoses:** Bundled line presets keep `corner_radius_px = 0.0` (rectilinear default). Opt into smooth circular fillets per hose net with `"corner_radius": 12` (dynamically clamped to `min(r, 0.45 * L_prev, 0.45 * L_next)`).
* **Private `.svg` Stencils:** Pass `--stencil-dir <dir>` (or `"stencil_dirs": [...]`) to load external `.svg` files with `id="port:<name>"` markers (and optional `<id>.ports.json` sidecars) ahead of bundled packs. Set `data-preserve-styles="true"` on color brand logos referenced by `title_block.logo_stencil`.
* **Interactive Canvas & Inkscape Round-Trip:** Open `tools/grid-editor.html` locally for drag-and-drop pinning (`R`/`H`/`V`/`U`, `Ctrl+S`, in-memory `.svg`/`.json` preview) or run `python schemgrid.py sync-svg <edited.svg> <spec.schematic.json> --compile` to snap nudged positions back into `.schematic.json`.
