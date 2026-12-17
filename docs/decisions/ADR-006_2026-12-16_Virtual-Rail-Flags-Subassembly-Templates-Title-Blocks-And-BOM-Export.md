# ADR-006: Virtual Rail Flags, Sub-Assembly Template Expansion, Engineering Title Blocks, and Deterministic BOM Export

* **Status:** Implemented
* **Date:** 2026-12-16
* **Author:** Elijah N. Dean, BSME (`endean-eng` / Dean Innovative Design LLC)
* **Target Specification:** `schemgrid` Declarative Technical Schematic Compiler (`v0.1.0` Drafting & Schedule Extensions)
* **Supersedes / Refines:** Extends ADR-002 (Canonical JSON Schema), ADR-003 (Steiner Manhattan Router), and ADR-004 (CLI Subcommand Surface)
* **Touchpoints:** `src/schemgrid/expand.py`, `src/schemgrid/bom.py`, `templates`, `title_block`, `rail_flags`, `bom`

---

## 1. Context & Problem Statement

Initial specification of real multi-channel electromechanical and fluid-power assemblies exposed four drafting and documentation gaps that are substantially cleaner to include in the `v0.1.0` baseline schema than to retrofit later:

1. **Cross-Sheet Return & Ground Spiderwebs:** Even with incremental Steiner bus routing (ADR-003), forcing physical strokes from fifteen distributed relays, sensors, or valve case drains all the way back to a single `BAT_NEG`, `+12V_IGN`, or hydraulic `TANK` icon introduces unnecessary perimeter clutter and avoidable line crossings across dense schematics.
2. **Repetitive Multi-Row Channel Boilerplate:** Equipment such as 6-row to 12-row implement manifolds, multi-zone valve banks, and multi-channel relay driver boards repeat identical 3-to-5 component sub-circuits across parallel channels. Requiring authors or coding agents to duplicate identical component and net blocks manually per channel inflates `.schematic.json` length and invites copy-paste port-wiring mismatches.
3. **Standalone Shop-Print Identification vs. Inline Figure Compactness:** Inline documentation figures benefit from tight bounding boxes with no border chrome, whereas full-page shop binders and field troubleshooting sheets typically require an engineering border frame with revision, unit-system, date, and author metadata.
4. **Manual Drift Between Diagrams and Prose Callout / Harness Tables:** Technical manuals frequently pair a schematic with a component callout list and a from-to wire/hose run table. Maintaining those Markdown or CSV schedules separately by hand leads to part-designator and wire-gauge drift whenever a schematic is revised.

## 2. Decision & Governing Mechanics

We extend the `v0.1.0` specification and CLI contract with **logical rail/continuation flag stencils**, **pre-layout sub-assembly `templates` expansion** (`src/schemgrid/expand.py`), an **optional lower-right `title_block` sheet frame**, and a fifth CLI subcommand **`schemgrid bom`** (`src/schemgrid/bom.py`).

### 2.1 Virtual Rail & Net-Continuation Flags (`rail_flags`)
* **Bundled Continuation Stencils:** The `portals` / `rails` stencil namespace provides compact single-port termination symbols (`gnd_chassis`, `gnd_earth`, `pwr_rail_flag`, `hyd_tank_drop`, `offpage_in`, `offpage_out`).
* **Partitioned Local Routing with Logical Net Unity:** Components connecting to a shared logical net (for example, `"net": "GND_CHASSIS"` or `"net": "TANK_RET"`) may terminate locally onto an adjacent rail flag instance (`"GND_1"`, `"GND_2"`, `"RET_A"`) carrying `"bind_net": "GND_CHASSIS"`.
* **Router vs. Netlist Behavior:** `src/schemgrid/router.py` routes each local connected group only to its assigned local rail flag (preventing cross-sheet trunk lines between `GND_1` and `GND_2`), while `src/schemgrid/bom.py` and `schemgrid check` treat all segments sharing `"bind_net"` as a single unified electrical or fluid node during netlist continuity and BOM auditing.

### 2.2 Deterministic Pre-Layout Sub-Assembly Expansion (`templates`)
* **Declarative Channel Macros (`src/schemgrid/expand.py`):** `.schematic.json` accepts an optional top-level `"templates"` object defining reusable sub-circuits with local components, internal nets, exposed boundary ports (`"exports": {"in": "CHK.inlet"}`), and parameter placeholders (`"{label}"`, `"{scale}"`).
* **Namespace-Isolated Instantiation:** Instantiating a template $M$ times inside a zone (via `"instances"` or an `arrange` `hstack`/`vstack` generator) expands deterministically *before* `layout.py` and `router.py` execute, prefixing child component IDs as `<INST_ID>_<CHILD_ID>` (for example, `ROW1_CHK`, `ROW1_ORF`, `ROW1_NOZ`). If a template defines $C_{\mathrm{tpl}}$ components and $E_{\mathrm{tpl}}$ internal edges instantiated across $M$ channels, source JSON authoring complexity stays $O(C_{\mathrm{tpl}} + E_{\mathrm{tpl}} + M)$ while producing an explicit $M \times C_{\mathrm{tpl}}$ flattened graph for collision linting and BOM rollups.
* **Pinning Compatibility:** Individual expanded child instances may still carry `"pinned": true`coordinate overrides inside `"overrides": { "ROW3_NOZ": { "pos": [7, 11], "pinned": true } }` without forfeiting template expansion on sibling rows.

### 2.3 Optional Engineering Border & Title Block (`title_block`)
* When `"title_block"` is omitted from `.schematic.json`, the SVG `viewBox` crops tightly around populated zones and routed tracks (`+1.0` grid cell outer margin) for clean inline Markdown embedding.
* When `"title_block"` is provided (`{"drawing_no": "LP-6R-01", "rev": "A", "date": "2026-12-16", "units": "INCH / NPT", "sheet": "1 OF 1", "org": "..."}`), the SVG emitter expands the canvas boundary to enclose an ISO/ASME-style perimeter border rule and renders a structured monospace metadata table docked in the lower-right corner, participating in obstacle registration so wire tracks avoid clipping the title frame.

### 2.4 Fifth CLI Subcommand: `schemgrid bom` (`src/schemgrid/bom.py`)
Expanding ADR-004's CLI dispatcher, `schemgrid bom <spec.json> [--format md|csv|json] [--group-by stencil|zone]` emits two deterministic schedules derived directly from the post-expansion specification (output columns and aggregation depth vary slightly by selected `--format` and `--group-by` flags):

| Schedule Output | Primary Columns Emitted | Downstream Documentation Purpose |
| :--- | :--- | :--- |
| **1. Component & Fitting Callout Table** | `Designator(s)`, `Zone`, `Component / Stencil`, `Size / Scale Label`, `Qty`, `Note` | Eliminates manual part-count and NPT/gauge transcription errors below embedded schematics |
| **2. From-To Wire & Fluid Run Schedule** | `Net ID`, `Domain / Style`, `Spec Label`, `From (Comp.Port)`, `Via Portal(s)`, `To (Comp.Port)` | Gives shop technicians and automated document auditors a verifiable point-to-point build checklist |

## 3. Rejected Alternatives & Technical Postmortems (DO NOT RE-IMPLEMENT)

* **Rejected Option 1 (Implicit Global Net Merging Without Explicit Rail Flag Stencils):**
  * *Postmortem:* Allowing two disconnected wire stubs to share a net ID silently without rendering a visible `pwr_rail_flag`, `gnd_chassis`, or `hyd_tank_drop` symbol makes broken or unrouted branches indistinguishable from intentional rail drops on printed drawings. Requiring an explicit rail-flag stencil preserves visual drafting clarity while still unifying the logical net.
* **Rejected Option 2 (Turing-Complete Embedded Jinja / Python Expressions Inside `.schematic.json`):**
  * *Postmortem:* Embedding arbitrary template-language syntax inside JSON breaks standard `JSON.parse()` in `tools/grid-editor.html`, prevents deterministic round-trip saving, and opens code-injection vectors when compiling untrusted specifications. Data-only `"templates"` + `"instances"` dictionaries remain valid strict JSON across both Python and browser surfaces.
* **Rejected Option 3 (Maintaining Separate Hand-Authored Markdown BOM Tables Alongside `.schematic.json`):**
  * *Postmortem:* Manual companion tables routinely drift out of sync when a fitting is upsized from `3/8 NPT` to `1/2 NPT` or a relay pin swaps from `87` to `87a`, forcing manual line-by-line cross-checking on every document revision.

## 4. Consequences & Engineering Trade-Offs

### Positive
* **Clean High-Density Schematics:** Distributed ground, power, and tank-return drops stay visually localized without sacrificing complete netlist continuity in `check` and `bom`.
* **Compact Multi-Channel Specs:** Multi-row manifolds and valve banks shrink from hundreds of repetitive JSON lines to a single template definition plus an instance list.
* **Single-Source Diagram + Schedule Consistency:** `schemgrid bom --format md` produces GFM-compliant callout and harness tables guaranteed to match the rendered `.svg` ports and labels.

### Negative / Mitigated Risks
* **Template Instance Dragging Complexity in `grid-editor.html`:** Dragging an expanded template child (`ROW3_NOZ`) in the visual canvas must not corrupt the parent `"templates"` definition.
  * *Mitigation:* `grid-editor.html` renders template-expanded children with a subtle badge indicator and writes manual drag offsets strictly into the parent zone's `"overrides"` map (`"pinned": true`) rather than mutating the shared template prototype.
