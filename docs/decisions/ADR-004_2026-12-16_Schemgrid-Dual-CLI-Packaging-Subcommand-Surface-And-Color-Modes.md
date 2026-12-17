# ADR-004: `schemgrid` Dual Zero-Install / Global CLI Packaging, Four-Subcommand Machine-Human Surface, and Dual Print/Dark SVG Color Modes

* **Status:** Implemented
* **Date:** 2026-12-16
* **Author:** Elijah N. Dean, BSME (`endean-eng` / Dean Innovative Design LLC)
* **Target Specification:** `schemgrid` Declarative Technical Schematic Compiler (`v0.1.0` CLI & Packaging Contract)
* **Supersedes / Refines:** Extends ADR-001 (Zero-Dependency Stdlib Compiler) and ADR-002 (Canonical JSON Schema)
* **Touchpoints:** `pyproject.toml`, `schemgrid.py`, `src/schemgrid/__main__.py`, `src/schemgrid/cli.py`, `compile`, `check`, `catalog`, `--color-mode`

---

## 1. Context & Problem Statement

`schemgrid` must operate smoothly across two distinct execution environments and two distinct visual consumption surfaces without duplicating entry-point logic or introducing third-party runtime dependencies:

1. **Zero-Install Script Execution Today vs. Global CLI Discovery Later:** Early local automation workflows and CI scripts often invoke a Python tool directly from a repository checkout (`python schemgrid.py ...` or `python -m schemgrid ...`) without activating a virtual environment or running `pip install`. As adoption grows, human operators and external build pipelines expect a first-class global `PATH` executable (`schemgrid ...`) installable via `pipx` or `uv tool`. Retrofitting `src/` packaging after writing flat root-level scripts typically breaks relative imports and existing automation scripts.
2. **Context-Window Bloat During Agentic Stencil Discovery:** Once `schemgrid` ships 40-60 electrical, plumbing, hydraulic, and control-bus stencils, instructing a coding agent to read raw `stencils/**/*.json` vector path files consumes thousands of context tokens on SVG bezier/line coordinates when the agent only needs valid stencil IDs, port identifiers (`85`, `86`, `inlet`, `pilot`), parametric options, and semantic line style tokens.
3. **Print-Shop Ink Efficiency vs. Dark-Mode Screen Legibility:** Dark blueprint backgrounds (`#0F172A`) provide strong contrast in dark-mode IDEs, GitHub views, and `tools/grid-editor.html`, whereas embedding dark-canvas SVGs into shop-floor PDF manuals wastes toner and degrades legibility on physical paper under workshop lighting.

## 2. Decision & Governing Mechanics

We standardize the package and repository namespace on **`schemgrid`** (to be verified unclaimed on PyPI and GitHub at registration time), structured as a zero-dependency `src/schemgrid/` package exposing **three identical invocation paths** over a **four-subcommand `argparse` dispatcher** with scoped CSS `--color-mode` theming.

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

    subgraph Tier1["1. Zero-Refactor Entry Surfaces"]
        Shim(["Root Script Shim<br/>(python schemgrid.py ...)"]):::primary
        ModEntry(["Stdlib Module Entry<br/>(python -m schemgrid ...)"]):::primary
        GlobalBin(["Installed PATH Binary<br/>(schemgrid ... via pipx / uv)"]):::primary
    end

    subgraph Tier2["2. Unified Dispatcher (src/schemgrid/cli.py)"]
        MainEntry["cli.main(argv)<br/>argparse Subcommand Router"]:::primary
        SubGate{"Selected<br/>Subcommand?"}:::decision
        CmdCatalog["catalog<br/>(Compact Port & Style Index)"]:::primary
        CmdCheck["check<br/>(Layout + Route + Occlusion Lint)"]:::primary
        CmdCompile["compile<br/>(Resolve + Route + SVG Emit)"]:::primary
        CmdSync["sync-svg<br/>(Snap Inkscape comp:* Transforms)"]:::primary
    end

    subgraph Tier3["3. Deterministic Outputs & Exit Codes"]
        CatOut(["Exit 0: JSON or GFM Table<br/>Stencil & Style Metadata"]):::primary
        PassGate{"Validation & Lint<br/>Clean?"}:::decision
        ErrExit(["Exit 1 (Spatial Lint) or<br/>Exit 2 (Schema / IO Fault)"]):::reject
        SvgStore[("Exit 0: Vector SVG +<br/>Optional --bake / Pinned JSON")]:::store
    end

    Shim --> MainEntry
    ModEntry --> MainEntry
    GlobalBin --> MainEntry
    MainEntry --> SubGate
    SubGate -- "catalog" --> CmdCatalog --> CatOut
    SubGate -- "check" --> CmdCheck --> PassGate
    SubGate -- "compile" --> CmdCompile --> PassGate
    SubGate -- "sync-svg" --> CmdSync --> PassGate
    PassGate -- "Clean" --> SvgStore
    PassGate -- "Defects" --> ErrExit
```

### 2.1 Triple-Surface Entry Architecture (Zero-Refactor Global CLI Pivot)
All CLI argument parsing resides in a single function `src/schemgrid/cli.py::main(argv: list[str] | None = None) -> int`:
1. **Day-1 Zero-Install Script Shim (`./schemgrid.py`):** A 12-line root bootstrap file prepends `Path(__file__).resolve().parent / "src"` to `sys.path` and calls `raise SystemExit(main())`. Automation scripts can invoke `python path/to/schemgrid.py ...` directly from a fresh Git clone with zero installation steps.
2. **Module Invocation (`src/schemgrid/__main__.py`):** Calls `raise SystemExit(main())` so `python -m schemgrid ...` behaves identically when `PYTHONPATH=src` or an editable install is active.
3. **Global CLI Binary (`pyproject.toml` `[project.scripts]`):** Declares `dependencies = []`, `requires-python = ">=3.11"`, `[tool.setuptools.package-data]` bundling `schemgrid/data/stencils/**/*.json` and `schemgrid/data/themes/*.json` (loaded via stdlib `importlib.resources`), and:
   ```toml
   [project.scripts]
   schemgrid = "schemgrid.cli:main"
   ```
   Running `pipx install .`, `uv tool install .`, or `pipx install schemgrid` promotes `schemgrid` onto the global OS `PATH` with zero changes to subcommands, flags, or exit codes.

### 2.2 Four-Subcommand Human + Machine Contract & Exit Codes

Behavior across the four subcommands follows fixed exit-code invariants (`0` = success, `1` = spatial/routing/port lint violation, `2` = JSON syntax, schema, missing stencil, or filesystem I/O error):

| Subcommand | Primary Signature & Flags | Machine & Human Purpose |
| :--- | :--- | :--- |
| **`compile`** | `schemgrid compile <spec.json> [-o <out.svg>] [--bake] [--color-mode print\|dark\|auto] [--theme <path>] [--stencil-dir <dir>]` | Resolves layout directives, routes orthogonal nets, runs lint gates, emits `.svg`, and writes baked coordinates back to `<spec.json>` only when `--bake` is passed |
| **`check`** | `schemgrid check <spec.json> [--json] [--ascii] [--max-crossings <N>] [--theme <path>] [--stencil-dir <dir>]` | Executes full layout, routing, and bounding-box collision verification without writing `.svg`; emits actionable JSON remedies (`--json`) and cropped per-zone ASCII maps (`--ascii`) |
| **`catalog`** | `schemgrid catalog [--domain <name>] [--stencil <id>] [--styles] [--json]` | Emits a token-compact directory of available stencil IDs, parametric attributes, valid port names/directions, and line style tokens without exposing raw SVG vector path strings |
| **`sync-svg`** | `schemgrid sync-svg <edited.svg> <spec.json> [--re-compile]` | Extracts `<g id="comp:*">` translation deltas from an externally nudged SVG, snaps coordinates to the sub-grid, stamps `"pinned": true` into `<spec.json>`, and optionally re-emits routed SVG |

### 2.3 Scoped Dual Color-Mode SVG Styling (`--color-mode print|dark|auto`)
* Rather than hardcoding hex literals onto every `<path>` and `<text>` node, the SVG emitter scopes semantic CSS custom properties to the root `<svg class="schemgrid-root" ...>` element (`--sg-bg`, `--sg-surface`, `--sg-ink`, `--sg-zone-border`, `--sg-accent-pri`, `--sg-accent-warn`, `--sg-accent-fault`, plus CVD-safe wire/fluid domain tokens):
  * **`--color-mode print` (CLI Default for Documentation & PDF Pipelines):** High-contrast dark slate/black strokes (`#0F172A`) and CVD-safe darker chromatic tokens (`#036FA9`, `#B45309`, `#B91C1C`) over an ink-saving white/transparent paper background (`#FFFFFF`).
  * **`--color-mode dark`:** Blueprint dark slate canvas (`#0F172A` / `#1E293B`) with high-luminance strokes (`#F8FAFC`, `#38BDF8`, `#F59E0B`, `#EF4444`) matching `tools/grid-editor.html` and dark-mode developer previews.
  * **`--color-mode auto`:** Defaults to `print` tokens at root scope and embeds a `@media (prefers-color-scheme: dark)` override block for adaptive browser/GitHub `<img>` rendering.
  * **Renderer Fallback:** For strict print/PDF rasterizers that strip `<style>` blocks, `compile --color-mode print` also stamps resolved presentation attributes (`stroke`, `fill`, `stroke-width`) inline on SVG primitives while retaining CSS classes for interactive web surfaces.

## 3. Rejected Alternatives & Technical Postmortems (DO NOT RE-IMPLEMENT)

* **Rejected Option 1 (Flat Single-File Script Repo Deferred for Later Packaging Refactor):**
  * *Postmortem:* Building `v0.1` as loose top-level Python files (`router.py`, `layout.py`, `stencils.py`) reading `./stencils/` via `Path.cwd()` breaks as soon as the tool is invoked from outside its own working directory or packaged into a `pipx` wheel, forcing a disruptive import and asset-path rewrite later. Using `src/schemgrid/` + `importlib.resources` + a 12-line `./schemgrid.py` shim delivers zero-install execution on Day 1 and zero-refactor `pipx` packaging later.
* **Rejected Option 2 (Third-Party CLI Frameworks -- `Click`, `Typer`, `Rich`):**
  * *Postmortem:* Pulling `Typer`, `Click`, or `Rich` violates ADR-001's zero-dependency stdlib constraint, requires virtual-environment provisioning before an agent or build script can run `python schemgrid.py`, and adds ANSI terminal formatting noise that complicates machine JSON parsing. Stdlib `argparse` covers all four subcommands cleanly.
* **Rejected Option 3 (Requiring Agents to Inspect Raw `stencils/*.json` Files Instead of `schemgrid catalog`):**
  * *Postmortem:* Raw stencil files contain multi-segment SVG `<path d="...">` strings that inflate LLM prompt token usage by an order of magnitude while increasing the chance an agent misreads local symbol coordinates as port IDs. `schemgrid catalog --json` surfaces strictly the contract surface (`id`, `domain`, `parametric`, `ports`, `default_scale`).

## 4. Consequences & Engineering Trade-Offs

### Positive
* **Seamless Local-to-Global CLI Lifecycle:** Scripts invoking `python schemgrid.py check ...` today migrate to global `schemgrid check ...` by changing only the executable prefix.
* **Low-Token Agent Stencil Grounding:** Coding agents query `schemgrid catalog --domain plumbing --json` (or consume its output in repository documentation) to obtain exact port names in a few hundred tokens.
* **Single-Source Print & Dark Blueprint Fidelity:** One `.schematic.json` file compiles cleanly for both physical white-paper shop binders and dark-mode engineering dashboards.

### Negative / Mitigated Risks
* **Dual CSS + Inline Presentation Attributes Slightly Increase `.svg` Byte Size:** Stamping both semantic CSS classes and fallback presentation attributes adds minor XML verbosity (~8-12% larger `.svg` files).
  * *Mitigation:* Schematic SVGs typically remain well under `25-80 KB`, and dual attribute/class emission prevents blank or invisible strokes across strict PDF/Skia SVG importers that ignore `@media` queries.
