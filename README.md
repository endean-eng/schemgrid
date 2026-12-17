# schemgrid

Zero-dependency Python 3.11+ declarative technical schematic compiler, Steiner Manhattan router, spatial collision and thread-mating linter, and dual-mode (`print` / `dark`) vector SVG + BOM generator.

`schemgrid` compiles canonical UTF-8 `.schematic.json` specifications into publication-grade schematics and monochrome physical shop-assembly sheets across electrical (IEC 60617), plumbing/LP gas (ISO 10628), fluid-power hydraulics (ISO 1219-1), and SAE J1939 / ISOBUS control harnesses using the Python standard library exclusively (`dependencies = []`).

---

## Compiler Architecture & Pipeline Topology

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

    SpecIn --> HashGate
    HashGate -- "Cache Hit" --> CachedOut
    HashGate -- "Dirty / Forced" --> Schema --> Expand --> Layout --> Route --> LintGate
    LintGate -- "Clean" --> Artifacts
    LintGate -- "Violation" --> DiagOut

    SpecIn ~~~ HashGate ~~~ Schema ~~~ Expand ~~~ Layout ~~~ Route ~~~ LintGate ~~~ Artifacts
```

---

## Core Design Invariants

* **Zero Runtime Dependencies (`Python >= 3.11`):** Runs strictly on Python standard-library modules (`json`, `argparse`, `dataclasses`, `heapq`, `math`, `pathlib`, `tempfile`, `xml.etree.ElementTree`, `importlib.resources`).
* **Sparse Zone-Relative Coordinate Truth:** Each coarse grid cell (`CELL_PX = 40`) subdivides into `SUBGRID_DIV = 4` integer routing sub-tracks (`TRACK_PX = 10`, `0.25`-cell increments). Component global coordinates satisfy $\mathbf{P}_{\mathrm{global}}(c) = \mathbf{O}_{\mathrm{zone}}(z) + \mathbf{P}_{\mathrm{local}}(c)$.
* **Retained Live-Reflow Directives & Manual Pinning:** Relational placement directives (`templates`, `arrange` `vstack`/`hstack`/`grid_flow` with optional `connect_style: "THREAD_GAP" | "THREAD_JOINT"`, `place`, and cross-zone `dock` with `align_x`/`align_y` trunk collinearity) persist alongside `--bake` coordinates while respecting `"pinned": true` locks and `"note"` annotations.
* **Compact Deterministic JSON Pretty-Printing:** `dumps_canonical_spec` emits `\n`-normalized UTF-8 (No-BOM) JSON with one compact horizontal line per component, `arrange` directive, `overrides` record, and net entry for minimal `git diff` churn.
* **Air-Gapped Private Stencils:** External `.svg` and `.json` symbols placed in gitignored `private-stencils/` or `--stencil-dir` paths load locally without modifying bundled open-source stencil assets.

---

## Repository Structure

```text
schemgrid/
├── pyproject.toml                  # Zero-dependency PEP 621 package & CLI script entry
├── schemgrid.py                    # Zero-install root CLI bootstrap shim
├── LICENSE                         # Apache-2.0 + Generated Diagram Output Clarification
├── NOTICE                          # Attribution & output exception summary
├── docs/
│   └── decisions/                  # Architecture Decision Records (ADR-001 .. ADR-008)
├── src/
│   └── schemgrid/
│       ├── __init__.py             # Package version (__version__ = "0.1.0")
│       ├── __main__.py             # python -m schemgrid module entrypoint
│       ├── cli.py                  # Five-subcommand argparse CLI dispatcher (0/1/2 exits)
│       ├── errors.py               # Structured Diagnostic records & SchemgridError
│       ├── schema.py               # .schematic.json validation, quantization & atomic I/O
│       ├── expand.py               # Pre-layout sub-assembly template expansion
│       ├── layout.py               # Two-stage DAG layout, THREAD_GAP chaining & ASCII maps
│       ├── stencils.py             # StencilRegistry, theme loader, mirroring & catalog
│       ├── parametric.py           # Sub-grid 1..48-pin parametric stencil generators
│       ├── svg_ingest.py           # Private .svg & .ports.json ingestion with XXE gate
│       ├── router.py               # Corridor-first Steiner Manhattan A*, portals & rails
│       ├── linter.py               # Two-axis MATING_MISMATCH & rotated label AABB linter
│       ├── cache.py                # SHA-256 input digest & 512 B --if-changed header check
│       ├── svg_emit.py             # Dual-mode SVG emitter, opt-in fillets & chrome blocks
│       ├── sync_svg.py             # Inkscape comp:* translate/matrix snap-back importer
│       ├── bom.py                  # Assembly fitting BOM & wire/hose cut-list exporter
│       └── data/
│           ├── themes/default.json # Print/dark palettes & 0.0-default line presets
│           └── stencils/           # Bundled 6-pack JSON stencils + PROVENANCE.json
└── tests/
    ├── test_schema_and_layout.py               # Schema, template & layout unittest suite
    ├── test_stencils_ingest_and_provenance.py  # Provenance, mirroring, parametric & SVG tests
    ├── test_router_mating_and_linter.py        # Router, portal, mating & rotated-label tests
    └── test_svg_cli_and_bom.py                 # SVG emit, opt-in fillets, cache, BOM & CLI tests
```

---

## Quickstart & Verification

### Prerequisites
* Python `>= 3.11` (standard library only; no third-party runtime packages).

### Installation & Local Execution

```bash
# Zero-install execution directly from a repository checkout
python schemgrid.py catalog

# Editable development install (or pipx install . / uv tool install .)
python -m pip install -e .

# Run the standard-library test suite without external test runners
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

## License & Generated Diagram Output Exception

`schemgrid` is distributed under the **Apache License, Version 2.0** (`LICENSE` and `NOTICE`), augmented by the **Generated Diagram Output Clarification** (`ADR-005`): standalone `.svg` diagram files produced by running `schemgrid` on a user's `.schematic.json` specification—including bundled stencil vector paths and CSS styling stamped into those `.svg` outputs—do not by themselves constitute derivative works of the `schemgrid` compiler requiring Apache-2.0 `NOTICE` or license-text reproduction in downstream technical manuals, PDFs, websites, or commercial hardware documentation.
