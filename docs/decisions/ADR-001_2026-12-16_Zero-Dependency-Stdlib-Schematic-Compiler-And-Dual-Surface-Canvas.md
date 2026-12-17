# ADR-001: Zero-Dependency Python Standard-Library Schematic Compiler and Dual-Surface Canvas Architecture

* **Status:** Implemented
* **Date:** 2026-12-16
* **Author:** Elijah N. Dean, BSME (`endean-eng` / Dean Innovative Design LLC)
* **Target Specification:** Declarative Technical Schematic Compiler (`v0.1.0` Foundation)
* **Supersedes / Refines:** `None (Foundational)`
* **Touchpoints:** `src/schem/`, `tools/grid-editor.html`, `--check`, `--json`, `--sync-svg`, `--theme`, `--stencil-dir`

---

## 1. Context & Problem Statement

Technical manuals for electromechanical, hydraulic, and plumbing assemblies require vector `.svg` schematics that simultaneously satisfy three constraints:

1. **Physical Spatial Fidelity:** Component positions on the page must reflect the real 2D physical arrangement of hardware (enclosures, manifolds, tanks, bulkheads, and toolbars) so field technicians can trace connections intuitively.
2. **Domain-Rich Line & Port Semantics:** Schematics require distinct multi-pin component ports (`85`, `86`, `30`, `87`, `87a`, `inlet`, `outlet`, `pilot`, `drain`), rich line styles (heavy supply pipes, dashed pilot/sense lines, double-wall hoses, twisted-pair/shielded electrical runs, inline wire-gauge and pipe-thread callouts), and unambiguous crossing semantics (degree-3+ junction dots versus non-connecting crossover bridges).
3. **Deterministic Agentic Authoring & Print Pipeline Compatibility:** Coding agents must be able to generate, lint, and self-remediate diagrams headlessly in clean text without hallucinating floating-point pixel coordinates, and the emitted `.svg` files must embed directly into downstream Markdown and print-PDF compilers without requiring headless Chromium or external C binaries.

Existing diagramming stacks fail at least one boundary of this triangle: topological directed-graph engines (`Mermaid` / `dagre`, `Graphviz` / `WireViz`, `ELK`) override physical hardware coordinates whenever return loops (hydraulic tank drains, common ground buses) introduce rank cycles, while raw LLM `<svg>` XML generation produces misaligned orthogonal corners and undetected text-over-wire collisions.

## 2. Decision & Governing Mechanics

We establish a standalone, zero-dependency **Python 3.11+ standard-library schematic compiler, router, and diagnostic linter** (`src/schem/`) paired with a **single-file vanilla HTML/SVG/JS browser layout canvas** (`tools/grid-editor.html`) and an **SVG transform round-trip importer** (`--sync-svg`).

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

    Start(["Invoke CLI or Browser Canvas"]):::primary
    SpecStore[("Canonical Spec<br/>(*.schematic.json)")]:::store
    CanvasUI["Single-File Browser Canvas<br/>(tools/grid-editor.html)"]:::primary
    Resolve["Topological Layout & Port Resolver<br/>(Zones + Stencils + Sub-Grid Stubs)"]:::primary
    Route["Stdlib heapq Manhattan Router<br/>(Portals + Steiner Buses + Bridges)"]:::primary
    LintGate{"--check Diagnostics<br/>Collision-Free?"}:::decision
    DiagJSON(["Emit Structured JSON Diagnostics<br/>(Exit Non-Zero for Agent Retry)"]):::reject
    EmitSVG[("Standalone Vector Artifact<br/>(*.svg)")]:::store
    SyncSVG["External Vector Nudge Importer<br/>(--sync-svg Transform Snapper)"]:::primary

    Start --> SpecStore
    SpecStore --> CanvasUI
    SpecStore --> Resolve
    Resolve --> Route --> LintGate
    LintGate -- "Pass" --> EmitSVG
    LintGate -- "Fail" --> DiagJSON
    EmitSVG --> SyncSVG

    SpecStore ~~~ Resolve ~~~ Route ~~~ EmitSVG
    CanvasUI -. "Ctrl+S Pin Coordinates" .-> SpecStore
    Resolve -. "--bake Resolved Coordinates" .-> SpecStore
    SyncSVG -. "Snap comp:* Offsets" .-> SpecStore
```

### 2.1 Zero-Dependency Stdlib Python Core (`src/schem/`)
* **Allowed Runtime Modules:** The CLI compiler executes strictly within the Python 3.11+ standard library (`json`, `xml.etree.ElementTree`, `dataclasses`, `heapq`, `math`, `pathlib`, `argparse`), requiring zero `pip` packages, C extensions, Matplotlib/NumPy stacks, or headless browser runtimes.
* **Monospace Metric Determinism:** To compute text bounding boxes and detect wire-over-label occlusions without native font-shaping libraries (`HarfBuzz`, `Pillow`, `FreeType`), the default theme binds to a fixed-advance monospace engineering typeface (`char_width = k_adv * font_size`, where $k_{\mathrm{adv}} \approx 0.60$ is configurable per theme token manifest). For a label of $N_{\mathrm{char}}$ characters at font size $s_{\mathrm{font}}$ and padding $p$, the deterministic axis-aligned bounding box ($W_{\mathrm{box}}, H_{\mathrm{box}}$) is:

$$W_{\mathrm{box}} = (N_{\mathrm{char}} \times k_{\mathrm{adv}} \times s_{\mathrm{font}}) + 2p, \quad H_{\mathrm{box}} = (k_{\mathrm{line}} \times s_{\mathrm{font}}) + 2p$$

* **External Theme & Stencil Injection (`--theme`, `--stencil-dir`):** The public core ships with a standard CVD-safe dark/print engineering palette and open IEC/IEEE/ISO stencil packs, while accepting `--theme <tokens.json>` and `--stencil-dir <dir>` CLI flags so downstream organizations can overlay proprietary brand palettes, font metrics, and custom equipment blocks without forking the compiler.

### 2.2 Headless Agentic Diagnostic Contract (`--check --json`)
* Invoking `schem compile <spec.json> --check --json` runs layout resolution, port snapping, orthogonal routing, and bounding-box intersection checks (typically completing in `< 50 ms` for 20-50 component schematics) and emits machine-actionable JSON diagnostics with exact coordinate remedies:
  * `CELL_COLLISION`: Overlapping component or zone bounding boxes with conflicting `[x, y]` coordinates.
  * `LABEL_OCCLUSION`: Text pill intersecting an unrelated net segment or stencil body.
  * `EXCESS_CROSSINGS`: Net route exceeding a configurable crossover threshold, suggesting port swaps or row shifts.
  * `NEAR_MISS_ALIGNMENT`: Connected ports across adjacent zones missing collinear alignment by `1-2` grid units.
  * `DANGLING_PORT`: Unconnected mandatory stencil port lacking an explicit `"NC"` terminator.

### 2.3 Dual Manual-Layout Escape Hatches (`grid-editor.html` & `--sync-svg`)
* **Single-File Local Browser Canvas (`tools/grid-editor.html`):** A self-contained vanilla HTML/SVG/JS application (~300-450 LOC, zero build step or Node server) reading and writing `.schematic.json` files directly on local disk via the browser File System Access API (with standard download/upload fallback). Operators can drag components and zones across the grid, press `R` to rotate `0/90/180/270`, place routing waypoints, and save pinned coordinates directly back to JSON.
* **External Vector Editor Sync (`--sync-svg`):** Compiled SVGs wrap every component in `<g id="comp:<ID>" data-zone="<ZONE>" data-pos="<x>,<y>" transform="translate(X,Y)">`. If an operator adjusts component group positions visually in Inkscape, running `schem --sync-svg <diagram.svg> <spec.json>` reads the mutated `<g id="comp:*">` translation offsets, snaps them to the nearest valid grid increment, marks them `"pinned": true`, and re-runs clean orthogonal wire routing.

## 3. Rejected Alternatives & Technical Postmortems (DO NOT RE-IMPLEMENT)

* **Rejected Option 1 (Topological Graph Layout Engines -- `Mermaid/dagre`, `Graphviz/dot`, `WireViz`, `ELK`):**
  * *Postmortem:* Topological rank solvers assign node coordinates to minimize directed edge length across hierarchical tiers. Physical feedback paths common to electrical and fluid schematics (chassis ground buses, hydraulic tank returns, pilot relief loops) trigger cross-tier rank inversions, overriding physical 2D hardware arrangement even when artificial invisible rank-locking edges are injected.
* **Rejected Option 2 (Direct Raw `<svg>` XML Authoring by Coding Agents):**
  * *Postmortem:* Asking LLMs to emit raw pixel `<path d="M ... L ...">` coordinates directly causes cumulative arithmetic drift on 90-degree turns, misaligned port terminations under component rotation, and silent text-over-wire collisions that agents cannot detect without rendering the SVG to pixels and invoking vision passes.
* **Rejected Option 3 (Heavyweight Desktop EDA Suites or Non-Routing Code Libraries -- `QElectroTech`, `D2/TALA`, `Schemdraw`, `Pikchr`):**
  * *Postmortem:* `QElectroTech` requires a full Qt/C++ binary stack and mouse-centric pixel-coordinate `.qet` XML folios unsuited for compact LLM synthesis; `D2/TALA` targets software architecture boxes rather than multi-pin IEC/ISO component ports and crossover bridges; `Schemdraw` and `Pikchr` require manual procedural coordinate jogging around every obstacle rather than declarative netlist routing.
* **Rejected Option 4 (Hardcoding `http://www.w3.org/2000/svg` Namespace Literals in `tools/grid-editor.html`):**
  * *Postmortem:* Literal `http://` namespace strings inside inline `<svg>` attributes or `document.createElementNS("http://...", ...)` collide with strict zero-`http://`/`https://` offline air-gap scans. Instead, declare `<svg id="editor-svg">` without an `xmlns` URL string and read `document.getElementById("editor-svg").namespaceURI` dynamically from the HTML5-parsed element.

## 4. Consequences & Engineering Trade-Offs

### Positive
* **Zero Supply-Chain or Install Friction:** Runs anywhere Python 3.11+ exists without virtual-environment compilation, binary Graphviz dependencies, or Node bundlers.
* **Closed-Loop Agent Self-Verification:** Coding agents receive deterministic spatial lint diagnostics in milliseconds rather than guessing visual layout quality blindly.
* **Single-Artifact Print & Web Parity:** Emits standalone standards-compliant `.svg` vector assets directly consumable by GitHub Markdown, web browsers, Inkscape, and print-PDF document compilers.

### Negative / Mitigated Risks
* **Proportional Font Metric Approximation:** Stdlib-only text measurement relies on monospace advance ratios rather than per-glyph proportional kerning tables.
  * *Mitigation:* Default to fixed-width engineering typography (`Intel One Mono`, `Consolas`, `JetBrains Mono`) where constant character advance holds closely, and apply a configurable conservative horizontal safety margin (`+4 px`) when evaluating `LABEL_OCCLUSION` bounding boxes.
* **Custom Router & Stencil Maintenance Surface:** Maintaining an in-repo router and stencil normalizer adds ~800-1,200 LOC of stdlib Python plus ~350 LOC of vanilla browser JS.
  * *Mitigation:* Isolate stencil definitions strictly as declarative JSON geometry data files mined from permissively licensed IEC/ISO vector sets so adding new components requires zero engine code modifications.
