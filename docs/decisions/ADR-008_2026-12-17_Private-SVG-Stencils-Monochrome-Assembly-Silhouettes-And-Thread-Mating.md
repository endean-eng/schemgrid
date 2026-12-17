# ADR-008: Private SVG Stencil Ingestion, Monochrome Assembly Silhouettes, Thread-Mating Validation, and Physical Assembly Primitives

* **Status:** Implemented
* **Date:** 2026-12-17
* **Author:** Elijah N. Dean, BSME (`endean-eng` / Dean Innovative Design LLC)
* **Target Specification:** `schemgrid` Declarative Technical Schematic Compiler (`v0.1.0` Private Stencils & Assembly Extensions)
* **Supersedes / Refines:** Extends ADR-002 (Canonical JSON Schema), ADR-003 (Stencils & Router), ADR-005 (Multi-Domain Scope), and ADR-006 (Title Blocks & BOM)
* **Touchpoints:** `src/schemgrid/svg_ingest.py`, `stencil_dirs`, `THREAD_GAP`, `MATING_MISMATCH`, `symbol_legend`, `label_angle`, `corner_radius_px`

---

## 1. Context & Problem Statement

Evaluating `schemgrid` against client-facing shop assembly drawings--specifically monochrome thread-and-hose plumbing build sheets alongside proprietary hardware documentation--exposes two architectural gaps in the baseline `ADR-001` through `ADR-007` specification:

1. **Friction and IP Exposure Risk on Custom User Stencils:** While `ADR-001` and `ADR-005` accept `--stencil-dir <dir>`, requiring operators to hand-code proprietary mechanical silhouettes or brand marks as declarative JSON coordinate arrays creates high authoring friction. Hardware teams typically export custom part outlines or company emblems as raw `.svg` files from Inkscape or mechanical CAD and need to load them from local, uncommitted or private directories without format manual transcription or open-source provenance coupling.
2. **Structural Divergence Between Logic Schematics and Physical Assembly Diagrams:** Client assembly sheets guide technicians in threading physical fittings and routing pre-cut hose assemblies rather than tracing abstract circuit logic:
   * **Monochrome Silhouette Reliance:** Shop-floor printouts and photocopies operate in pure black-and-white line art (`--color-mode print`), meaning fitting types and thread orientations (such as an `NPT x NPT` hex nipple versus an `NPT x SAE 45` flare adapter or a `1/2" x 3/8"` stepped reducer) must be distinguishable strictly through geometric silhouettes and interior body glyphs rather than chromatic fills.
   * **Exploded Direct Fitting-to-Fitting Stacks & Mating Errors:** Physical manifolds frequently chain 5 to 9 threaded fittings directly together (`Cross -> Reducing Bushing -> Globe Valve -> NPT-to-SAE-45-Flare Nipple`) separated only by tight exploded-view whitespace with no intervening pipe or hose stroke. Coding agents rotating asymmetric adapters by `180` degrees can accidentally mate an `SAE 45` flare cone directly into an `NPT` female tee or mate a `1/2"` nipple directly to a `3/8"` valve without a reducer.
   * **Tight Inline Callout Crowding, Swept Hose Visuals, and Self-Decoding Sheets:** Tight horizontal fitting trains crowd horizontal text labels unless tilted diagonally; flexible hose runs use curved bends to contrast visually with rigid rectilinear fitting stacks; open-frame assemblies require spatial `zones` without visible enclosure boxes; and standalone customer build sheets require an auto-generated visual symbol key alongside a borderless title-and-logo stack.

## 2. Decision & Governing Mechanics

We introduce **direct `.svg` private symbol ingestion** (`src/schemgrid/svg_ingest.py`) with offline browser-canvas folder loading, and extend the `v0.1.0` compiler, linter, and BOM engine with **seven monochrome physical-assembly primitives**.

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
flowchart TB
    classDef primary fill:#1E293B,stroke:#38BDF8,stroke-width:2px,color:#F8FAFC;
    classDef decision fill:#1E293B,stroke:#F59E0B,stroke-width:2px,color:#F8FAFC;
    classDef reject fill:#1E293B,stroke:#EF4444,stroke-width:2px,color:#F8FAFC;
    classDef store fill:#0F172A,stroke:#38BDF8,stroke-width:2px,color:#F8FAFC;

    Start(["Load .schematic.json + Stencil Search Paths"]):::primary
    PrivStore[("Bundled JSON + Private<br/>*.svg / *.ports.json Directories")]:::store
    Ingest["SVG & JSON Stencil Normalizer<br/>(Strip id=port:* + Monochrome Stroke Norm)"]:::primary
    Chain["Stack Auto-Chainer & Obstacle Seeder<br/>(THREAD_GAP + symbol_legend + border=none)"]:::primary
    MateGate{"Port mate_kind & mate_size<br/>Compatible?"}:::decision
    MateDiag(["Emit MATING_MISMATCH<br/>Orientation / Reducer Remedy"]):::reject
    Route["Steiner Manhattan Router & Angled AABB Linter<br/>(label_angle Projection + Occlusion Check)"]:::primary
    EmitSVG[("Monochrome / Themed Vector SVG<br/>(Filleted Hose Arcs + Minimal Logo Title)")]:::store

    Start --> PrivStore --> Ingest --> Chain --> MateGate
    MateGate -- "Mismatch" --> MateDiag
    MateGate -- "Compatible" --> Route --> EmitSVG

    Start ~~~ Ingest ~~~ Chain ~~~ Route
```

### 2.1 Direct Private `.svg` Symbol Ingestion & Provenance Isolation (`src/schemgrid/svg_ingest.py`)
* **Multi-Source Search Precedence:** `StencilRegistry` resolves stencil definitions in deterministic priority order: (1) CLI `--stencil-dir <path>` flags, (2) spec-relative `"stencil_dirs": ["./private-stencils", ...]` paths inside `.schematic.json`, (3) the `SCHEMGRID_STENCIL_DIR` OS environment variable (`os.pathsep`-delimited), and (4) bundled open-source `schemgrid/data/stencils/*.json`.
* **Zero-Boilerplate Inkscape / CAD `.svg` Normalization:** Any `<stencil_id>.svg` discovered in an external stencil directory is parsed via stdlib `xml.etree.ElementTree` (rejecting external XML entities and `<script>` / `<foreignObject>` tags):
  1. Map the source `viewBox="x_vb y_vb W_vb H_vb"` (or `width`/`height` attributes) onto the centered `40x40`-per-cell local frame (`size_cells` read from `data-size-cells="W,H"` on `<svg>`, optional `<stencil_id>.ports.json`, or `[1.0, 1.0]` default):

$$x_{\mathrm{norm}} = \left(\frac{x_{\mathrm{svg}} - x_{\mathrm{vb}}}{W_{\mathrm{vb}}} - 0.5\right) \times 40 W_{\mathrm{cells}}, \quad y_{\mathrm{norm}} = \left(\frac{y_{\mathrm{svg}} - y_{\mathrm{vb}}}{H_{\mathrm{vb}}} - 0.5\right) \times 40 H_{\mathrm{cells}}$$

  2. **Embedded `port:*` Marker Extraction:** Any `<circle id="port:<name>" .../>` or `<g id="port:<name>" ...>` element is stripped from rendered symbol artwork and registered as port `<name>`, reading optional `data-dir="N|S|E|W"`, `data-mate-kind`, `data-mate-size`, and `data-optional="true"` attributes (inferring `dir` automatically from the closest `viewBox` edge when `data-dir` is omitted).
  3. **Sidecar & Perimeter Fallback:** When a raw CAD `.svg` contains no `id="port:*"` markers, `svg_ingest.py` loads `<stencil_id>.ports.json` if present, or synthesizes four optional perimeter ports (`north`, `south`, `east`, `west`).
  4. **Monochrome Default vs. Brand-Mark Style Preservation:** By default (`"preserve_svg_styles": false`), ingested primitives normalize strokes to semantic `--sg-ink` with `vector-effect="non-scaling-stroke"` so custom symbols match monochrome print weights; setting `"preserve_svg_styles": true` (on `<svg data-preserve-styles="true">`, sidecar metadata, or component overrides) retains intrinsic fills and strokes for company logos.
* **Private Provenance Exemption & Offline Canvas Support:** External stencils tag `provenance = "private"` in memory, remaining exempt from bundled `PROVENANCE.json` open-source CI checks. `tools/grid-editor.html` includes a local `Load Custom Stencils (.svg/.json)` multi-file/directory picker rendering private icons strictly inside local browser memory with zero network transmission.

### 2.2 Monochrome Assembly Fitting Silhouettes & Two-Axis Mating Checks (`MATING_MISMATCH`)
* **Monochrome Silhouette Vocabulary (`plumbing.json`):** Bundled physical-assembly stencils encode fitting identity and directionality purely through black-and-white vector contours and interior body glyphs (`--color-mode print` default: `#0F172A` / `#000000` ink on `#FFFFFF` paper, zero chromatic fill dependency):
  * `hex_nipple_npt`: Rectangular threaded barrel bisected by a wider central hex-flat collar band (`west` and `east` ports tagged `mate_kind = "NPT_M"`).
  * `hex_nipple_npt_sae45`: Asymmetric hex-collared barrel with a straight `NPT_M` barrel on one end and a nested double-chevron SAE 45-degree flare cone and seat (`<<`) on the opposite `SAE45_M` end where hose strokes terminate cleanly at the outer chevron apex.
  * `reducing_hex_nipple_npt` & `reducing_bushing_npt`: Asymmetric stepped barrel or U-cup shoulder stepping visually from major port (`inlet`) to minor port (`outlet`) so reducer polarity is readable at a glance in monochrome ink.
  * `filter_wye`, `globe_valve`, `regulator_assy`, `solenoid_assy`, `stemmed_gauge`: Distinct angled-wye strainer contour, bow-tie globe valve with central stem circle, circle-in-square `R` regulator body, rectangular `S` solenoid block, and stemmed concentric `G` pressure dial, plus optional `"body_text"` (`"1/2\""`, `"3/8\""`) centered inside `tee_fitting` and `cross_fitting` outlines.
* **Bidirectional Mirroring (`flip_x` / `flip_y`) with Upright Text Isolation:** Components support independent boolean `"flip_x"` and `"flip_y"` flags alongside `"rot"` and `"scale"`. `svg_emit.py` isolates symbol mirroring and scaling inside `<g class="sg-symbol" transform="rotate(rot) scale(fx*s, fy*s)">` with `vector-effect="non-scaling-stroke"` on every graphic primitive, while rendering `upright_glyphs`, `body_text`, and exterior `label_angle` `<text>` elements as siblings outside `.sg-symbol` so text is never mirrored, inverted, or thickness-scaled.
* **Two-Axis Port Mating Linter (`mate_kind` + `mate_size`):**
  * Ports carry optional `"mate_kind"` and nominal `"mate_size"` (populated from stencil defaults or component `"size": "1/2"` / `"port_sizes": {"inlet": "1/2", "outlet": "3/8"}` for reducers).
  * Compatibility rules evaluated across every connected port pair in `linter.py` follow the pairing rules below (diagnostics vary when optional mating attributes are omitted on generic schematic symbols):

| Port A `mate_kind` | Compatible Port B `mate_kind` | Size Rule (`mate_size`) | Defect Flagged on Violation |
| :--- | :--- | :--- | :--- |
| **`NPT_M`** | `NPT_F`, `NPT` | Must match when both ports declare `mate_size` | `MATING_MISMATCH` (e.g., `SAE45_M` flare cone threaded into `NPT_F` tee, or `1/2` mated to `3/8` without reducer) |
| **`NPT_F`** | `NPT_M`, `NPT` | Must match when both ports declare `mate_size` | `MATING_MISMATCH` (female-to-female without nipple or size mismatch) |
| **`SAE45_M`** | `SAE45_SWIVEL`, `HOSE_END` | Hose/swivel flare size must match flare cone | `MATING_MISMATCH` (reversed flare adapter facing away from hose) |
| **`ELEC_PIN`** | `ELEC_PIN` | N/A | `MATING_MISMATCH` if cross-wired to fluid/plumbing port |

### 2.3 Exploded Thread Stacks (`THREAD_GAP`, `THREAD_JOINT`), Angled Labels & Assembly Presentation
* **Stroke-Free Exploded Thread Alignment (`THREAD_GAP`) & Stack Auto-Chaining:**
  * Add line presets `THREAD_GAP` (`stroke_width = 0`, emitting zero visible stroke, zero flow arrows, and zero `[N]` callout pills while participating fully in `MATING_MISMATCH` checks, collinearity linting, and BOM net continuity) and `THREAD_JOINT` (`1.0 px` fine dashed `2,3` centerline tick without arrows or pills).
  * `arrange` blocks (`vstack`, `hstack`) accept `"gap"` down to `0.5` coarse cells (and `0.0` in `layout.py::resolve_layout` when `connect_style` is `THREAD_GAP` or `THREAD_JOINT`, while `schema.py::validate_spec` keeps the `>= 0.5` schema floor) and optional `"connect_style": "THREAD_GAP" | "THREAD_JOINT"`, automatically generating sequential mating net edges between facing cardinal ports (`S -> N` in `vstack`, `E -> W` in `hstack`) without verbose per-fitting netlist repetition.
* **Angled Inline Callouts (`label_angle`), Bidirectional Near-Tip Anchoring & Implied-Fitting Suppression:**
  * Components accept `"sublabel"` (secondary spec line), `"size"` (`"1/2\""`, `"1/2\"x3/8\""`), `"part_no"` (`"SH4U49"`, `"1584VL"`), `"label_angle"` $\in [-75, 75]$ degrees (such as `-35` degrees along tight horizontal fitting trains), and `"hide_label": bool` (suppressing exterior `<text>` callouts on implied intermediate fittings, as does explicit `"label": ""` without `sublabel`, while retaining `"size"` and `"part_no"` for `MATING_MISMATCH` checks and `schemgrid bom` rollups). `_build_component_callout_lines` also deduplicates `size`/`part_no` against `body_text` and omits auto-appended `size` when an explicit non-empty `label` is provided.
  * For angled callouts (`|label_angle| >= 10`), `linter.py` anchors the nearest OBB corner to `(cx, ymin - safety)` (`N`), `(cx, ymax + safety)` (`S`), or `(xmax/xmin +- safety, cy)` (`E`/`W`) across both negative and positive angles, and filters candidate proximity (`<= 36.0 px`) from the anchored near-tip `(tx, ty)` rather than `center_px` so long angled labels are not falsely rejected.
  * For a label block of width $W_{\mathrm{box}}$ and height $H_{\mathrm{box}}$ rotated by $\phi$ radians, `linter.py` uses the projected axis-aligned bounding envelope as its broad-phase `_SpatialHashGrid` filter and pairs it with narrow-phase **2D Oriented Bounding Box (Separating Axis Theorem)** intersection checks (`_obb_overlaps_strict`, `placed_labels_overlap_obb`) plus bounded port-aware callout slots so parallel `-35` deg labels pack tightly beside their host fittings without false AABB collisions; meanwhile `stencils.py::resolve_component_geometry` projects `SAE45_M`, `SAE45_SWIVEL`, and `HOSE_END` ports outward by `>= 20 px` (`2 * TRACK_PX` at `scale >= 1.0`) so hose strokes exit straight before bending or placing inline pills (`>= 14 px` end-cap margin):

$$W_{\mathrm{rot}} = W_{\mathrm{box}}|\cos\phi| + H_{\mathrm{box}}|\sin\phi|, \quad H_{\mathrm{rot}} = W_{\mathrm{box}}|\sin\phi| + H_{\mathrm{box}}|\cos\phi|$$

  * `schemgrid bom` aggregates `(stencil, size, part_no)` into an assembly-ready Fitting & Valve BOM alongside a Hose Cut Schedule parsing `"size"` / `"cut_length"` on hose nets (`"3/8\" Hose 108\""`, `"1/4\"x18\""`).
* **Borderless Spatial Zones (`"border": "none"`):** `zones.<Z>` accepts `"border": "dashed" | "solid" | "none"` (default `"dashed"`). Setting `"border": "none"` suppresses the zone perimeter rectangle, zone header text, and `C_ZONE_WALL` routing penalty while preserving `origin`, `dock`, and `align_x`/`align_y` coordinate resolution for open-air equipment assemblies.
* **Opt-In Dynamically Clamped Filleted Hose Corners (`corner_radius_px` / `corner_radius`):** All bundled line styles in `default.json` (including `HOSE_FLEX_LP` and `HOSE_ASSY_SOLID`) default to `"corner_radius_px": 0.0` so rectilinear `L` corners render by default. Curved hose fillets are strictly opt-in via theme `corner_radius_px > 0` or per-net `"corner_radius" > 0`. When `r_target > 0.0` at an orthogonal turn between collinear-merged segments of lengths $L_{\mathrm{prev}}$ and $L_{\mathrm{next}}$, `svg_emit.py` applies dynamic short-leg clamping $r_{\mathrm{eff}} = \min(r_{\mathrm{target}},\; 0.45 L_{\mathrm{prev}},\; 0.45 L_{\mathrm{next}})$ (also bounded by nearby crossing-bridge clearance), trimming $r_{\mathrm{eff}}$ when $r_{\mathrm{eff}} \ge 1.5\text{ px}$ and inserting a circular SVG arc fillet (`A r_eff r_eff 0 0 <sweep> <x2> <y2>`), or falling back to rectilinear `L` when $r_{\mathrm{eff}} < 1.5\text{ px}$.
* **Auto-Generated Visual Symbol Key (`symbol_legend`) & Minimal Logo Title Stack:**
  * Top-level `"symbol_legend": { "enabled": true, "pos": "top_left" | "top_right" | [X, Y], "title": str, "exclude": [...] }` scans unique non-rail stencils present in the diagram, renders each stencil's monochrome mini-icon beside its `"display_name"` inside a clean key table, and registers that key box as a solid obstacle prior to wire/hose routing.
  * `"title_block"` supports `"style": "iso_frame" | "minimal"` plus optional `"logo_stencil": "<id>"` and `"lines": [...]`, rendering an unframed lower-right multi-line title stack paired with a custom private brand mark when full-sheet CAD borders are omitted.

## 3. Rejected Alternatives & Technical Postmortems (DO NOT RE-IMPLEMENT)

* **Rejected Option 1 (Chromatic Fill Color-Coding as Primary Fitting Differentiation):**
  * *Postmortem:* Relying on distinct RGB fill colors (green nipples, pink bushings, cyan tees, yellow regulators) collapses into indistinguishable gray blobs on monochrome shop laser printers, photocopiers, and field e-ink tablets. Encoding fitting class and adapter polarity directly in high-contrast black-and-white vector silhouettes (central hex collars, double-chevron SAE 45 flare seats, stepped reducer shoulders, and interior body letters) preserves legibility across both monochrome print and screen views.
* **Rejected Option 2 (Free-Form Bezier Spline Pathfinding for Flexible Hose Runs):**
  * *Postmortem:* Replacing Manhattan A* with continuous cubic-Bezier obstacle-avoidance solvers introduces non-deterministic curve-to-icon intersections, complicates jump-bridge intersection math, and expands router complexity by an order of magnitude. Post-processing integer Manhattan 90-degree corners with bounded circular SVG arc fillets (`corner_radius_px`) achieves smooth hose bends while retaining exact grid obstacle guarantees.
* **Rejected Option 3 (Requiring Manual JSON Coordinate Conversion for Private User Symbols):**
  * *Postmortem:* Forcing users to manually transcribe proprietary Inkscape or CAD `.svg` outlines into `schemgrid`'s internal JSON primitive arrays creates prohibitive onboarding friction and discourages keeping proprietary mechanical profiles isolated in local gitignored folders. Direct stdlib `xml.etree` `.svg` ingestion with `id="port:*"` extraction eliminates manual path conversion.

## 4. Consequences & Engineering Trade-Offs

### Positive
* **Distinct Market Positioning Beyond Flowchart Tools:** Elevates `schemgrid` from an abstract box-and-wire diagrammer to a physical assembly and schematic compiler capable of catching backwards flare/NPT adapters (`MATING_MISMATCH`) and generating shop-ready monochrome build instructions and hose cut lists.
* **Zero-Leakage Proprietary Symbol Workflow:** Users and enterprises can drop private `.svg` parts and company logos into local or gitignored folders without modifying `schemgrid` source code or exposing proprietary geometry publicly.
* **Compact Single-Sheet Legibility:** Diagonal `label_angle` callouts, `THREAD_GAP` auto-chained stacks, `"border": "none"` zones, and auto-generated `symbol_legend` keys reproduce dense physical manifold layouts cleanly without `[1]` footnote clutter.

### Negative / Mitigated Risks
* **Arbitrary User `.svg` Subset Limitations (`<style>` Classes & External Entities):** Stdlib `xml.etree.ElementTree` does not evaluate full cascading CSS stylesheets or Inkscape-specific external linked bitmaps inside user `.svg` files.
  * *Mitigation:* Document a clear, portable SVG profile for custom stencils (standard `<path>`, `<rect>`, `<circle>`, `<ellipse>`, `<line>`, `<polyline>`, `<polygon>`, and `<g>` transforms with presentation attributes or inline `style="..."`), reject unsafe `<script>` / external entity constructs cleanly with `INVALID_CUSTOM_SVG` (`exit_code = 2`), and strip non-rendering `inkscape:*` / `sodipodi:*` metadata namespaces automatically at load time.