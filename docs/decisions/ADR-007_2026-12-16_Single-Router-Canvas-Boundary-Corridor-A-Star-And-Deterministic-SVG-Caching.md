# ADR-007: Single-Router Canvas Boundary, Corridor-First Manhattan A*, Deterministic SVG Hashing, and Bundled Agent Skill Contract

* **Status:** Implemented
* **Date:** 2026-12-16
* **Author:** Elijah N. Dean, BSME (`endean-eng` / Dean Innovative Design LLC)
* **Target Specification:** `schemgrid` Declarative Technical Schematic Compiler (`v0.1.0` Performance, Determinism & Agent Ergonomics)
* **Supersedes / Refines:** Extends ADR-001 (Dual-Surface Architecture), ADR-003 (Steiner Manhattan Router), and ADR-004 (CLI Packaging)
* **Touchpoints:** `tools/grid-editor.html`, `src/schemgrid/cache.py`, `src/schemgrid/router.py`, `agents/SKILL.md`, `schemgrid-spec-sha256`

---

## 1. Context & Problem Statement

Operationalizing `schemgrid` across interactive browser editing, automated multi-document CI pipelines, and third-party coding agents introduces four implementation and maintenance hazards:

1. **Dual-Engine Router Drift Between Python and Browser JS:** Implementing the full sub-grid Steiner-tree Manhattan router, portal slot sorter, and jump-bridge arc generator twice—once in `src/schemgrid/router.py` and a second time in vanilla JavaScript inside `tools/grid-editor.html`—roughly doubles router maintenance surface and risks subtle path divergences where wires look clean in the browser canvas yet route differently in CLI `.svg` outputs.
2. **Unbounded A* Expansion on Sparse Wide Layouts:** While small schematics route in a few milliseconds, wide multi-zone assemblies (such as a 12-row toolbar schematic spanning `60 x 30` coarse cells, or `240 x 120 = 28,800` sub-grid vertices) can incur avoidable heap expansions if short local `2-cell` connections search the entire global sub-grid whenever a target port is temporarily blocked during agent iteration.
3. **Redundant Recompiles & Non-Deterministic SVG Git Churn:** Recompiling dozens of unchanged `.schematic.json` files on every documentation build wastes pipeline wall-clock time, while floating-point formatting jitter or hash-order iteration variance produces spurious `.svg` diffs across OS platforms.
4. **Onboarding Friction for External Coding Agents:** External users adopting `schemgrid` with AI coding assistants need a concise, token-efficient instruction artifact teaching the agent `catalog` discovery, relational layout primitives, and `check --json` remediation without reading the Python compiler source tree.

## 2. Decision & Governing Mechanics

We enforce a **single-router authority boundary** (`grid-editor.html` uses lightweight orthogonal rubber-band guides while Python owns authoritative routing), implement **two-phase corridor-bounded Manhattan A***, enforce **byte-deterministic `.svg` emission with embedded SHA-256 input digests** (`--if-changed`), and bundle a **portable `agents/SKILL.md` specification**.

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
    classDef store fill:#0F172A,stroke:#38BDF8,stroke-width:2px,color:#F8FAFC;

    subgraph SurfaceA["1. Interactive Browser Surface (tools/grid-editor.html)"]
        LoadEx(["Open Local JSON or<br/>Preloaded Playground Example"]):::primary
        RubberBand["Render Zones + Scaled Stencils +<br/>Orthogonal Midpoint Guide Lines"]:::primary
        LoadEx --> RubberBand
    end

    subgraph SurfaceB["2. Authoritative Python Engine (src/schemgrid/)"]
        SpecFile[("Canonical Spec<br/>(*.schematic.json)")]:::store
        HashGate{"--if-changed Digest<br/>Matches Existing SVG?"}:::decision
        SkipOut(["Exit 0: Reuse Cached SVG<br/>(< 2 ms Fast Path)"]):::primary
        CorridorRoute["Two-Phase Corridor-First<br/>Steiner Manhattan A* Router"]:::primary
        CanonEmit[("Byte-Deterministic SVG<br/>+ schemgrid-spec-sha256 Header")]:::store
        SpecFile --> HashGate
        HashGate -- "Match" --> SkipOut
        HashGate -- "Dirty / Forced" --> CorridorRoute --> CanonEmit
    end

    RubberBand --> SpecFile
    LoadEx ~~~ SpecFile ~~~ CorridorRoute
```

### 2.1 Single-Router Authority & Zero-Backend Playground Mode (`tools/grid-editor.html`)
* **Rubber-Band Orthogonal Guides in Browser JS:** `tools/grid-editor.html` renders exact zone bounds, rotated/scaled stencil geometry, port pins, manual `waypoints`, and lightweight 3-segment orthogonal midpoint polylines (`port_A -> mid -> waypoint -> port_B`) at `60 fps` during mouse dragging—intentionally omitting Steiner bus merging, track-inversion sorting, and jump-bridge clipping from JavaScript. Authoritative wire/pipe routing lives exclusively in `src/schemgrid/router.py`.
* **Standalone Static Playground Compatibility:** `tools/grid-editor.html` embeds core stencil previews and 3 self-contained example payloads (a 12V relay + CAN control box, an ISO 1219 hydraulic circuit, and a proportional NPT plumbing manifold) so the single HTML file functions both offline from `file://` disk checkouts and when hosted directly as a zero-backend static web demo (such as GitHub Pages).

### 2.2 Two-Phase Corridor-First Manhattan A* (`src/schemgrid/router.py`)
* **Windowed Pass 1 (`r_pad = 3` Coarse Grid Cells):** For any point-to-point or pin-to-Steiner-trunk search between source sub-grid vertex $(u_1, v_1)$ and target set $T$, Pass 1 restricts A* neighbor expansion to the padded axis-aligned bounding box surrounding $(u_1, v_1)$ and the nearest candidate target $(u_2, v_2) \in T$ (with padding $P = 3S$ sub-tracks):

$$u \in [\min(u_1, u_2) - P,\; \max(u_1, u_2) + P], \quad v \in [\min(v_1, v_2) - P,\; \max(v_1, v_2) + P]$$

* **Full-Canvas Fallback Pass 2:** Only when an enclosure obstacle or dense bus blocks all valid paths inside the local corridor does `router.py` widen search bounds to the full canvas `[0 .. W_sub, 0 .. H_sub]`. Typical short-hop connections evaluate a few dozen heap states regardless of total sheet dimensions.

### 2.3 Canonical SVG Serialization & Input-Digest Caching (`src/schemgrid/cache.py`)
* **Composite SHA-256 Digest Comment:** Every compiled `.svg` embeds a deterministic digest comment on Line 2 immediately below the `<svg ...>` root opening tag:
  `<!-- schemgrid-spec-sha256: <64-hex-digest> -->`
  computed over the canonicalized JSON bytes of `<spec.json>`, the active theme token payload, the `--color-mode` value, the `schemgrid` version string, and any referenced external `--stencil-dir` definitions.
* **Fast Incremental Skip (`compile --if-changed`):** When `--if-changed` is passed and the target `.svg` exists on disk, `cache.py` reads only the first `512 B` of the existing `.svg`. If the stamped `schemgrid-spec-sha256` matches the current composite digest, `compile` exits `0` immediately (typically in `< 2 ms`) without re-running layout or routing.
* **Byte-Identical Cross-Platform XML Output:** All SVG floating-point coordinates format via fixed decimal quantization (`g` / `0.01 px` snap with `-0.0` normalization), JSON/XML dictionary keys serialize in deterministic sorted order, and line endings normalize strictly to `\n` UTF-8 without BOM.

### 2.4 Portable Coding-Agent Skill Bundle (`agents/SKILL.md`)
* The repository ships a concise (`<= 120` lines), tool-agnostic `agents/SKILL.md` instruction file documenting the 4-step agentic workflow:
  1. Query `schemgrid catalog [--domain ...] --json` for valid stencils, parametric options, port vectors, and line presets.
  2. Author `.schematic.json` using relational `zones` (`arrange`, `dock`), `templates`, `via` portals, and `rail_flags` rather than manual pixel math.
  3. Run `schemgrid check <spec.json> --json --ascii` and resolve any `CELL_COLLISION`, `LABEL_OCCLUSION`, `NEAR_MISS_ALIGNMENT`, or `DANGLING_PORT` diagnostics.
  4. Run `schemgrid compile <spec.json> --bake --if-changed` (and optional `schemgrid bom <spec.json> --format md`).

## 3. Rejected Alternatives & Technical Postmortems (DO NOT RE-IMPLEMENT)

* **Rejected Option 1 (Porting or Transpiling the Python Steiner Router into `tools/grid-editor.html`):**
  * *Postmortem:* Maintaining dual Python and JavaScript Steiner A* implementations risks silent routing discrepancies between interactive drag previews and CLI PDF/SVG builds, or requires introducing a Pyodide/WebAssembly build chain (~10+ MB runtime download) that breaks zero-build single-file `file://` simplicity.
* **Rejected Option 2 (File `mtime` Timestamp Comparison Alone for Incremental SVG Builds):**
  * *Postmortem:* Git branch checkouts, worktree creations, and CI clone operations rewrite file modification timestamps (`mtime`) independently of content changes, causing either false cache misses across fresh checkouts or stale `.svg` retention when `--theme` or `--color-mode` flags change without touching `<spec.json>`. Content-addressed SHA-256 header inspection handles both cases reliably.
* **Rejected Option 3 (Unrounded IEEE-754 Float Formatting in SVG `<path>` Attributes):**
  * *Postmortem:* Raw `str(float)` interpolation emits platform-dependent `120.00000000000001` artifacts that bloat `.svg` byte size and create spurious Git diffs across Python minor versions and architectures.

## 4. Consequences & Engineering Trade-Offs

### Positive
* **Single Authoritative Routing Engine:** All net routing, Steiner T-dot placement, and crossover jump bridges are governed by one pure-Python implementation with zero JS divergence.
* **Sub-Millisecond Incremental Documentation Pipelines:** `--if-changed` skips unchanged diagrams by reading `512 B` of the target `.svg` header, keeping multi-diagram manual builds responsive.
* **Immediate Agent & Browser Adoption:** Visitors can test-drive spatial placement in a static browser demo with zero installation, and coding agents gain a drop-in `SKILL.md` operational contract out of the box.

### Negative / Mitigated Risks
* **Approximate Wire Preview While Dragging in `grid-editor.html`:** Because `grid-editor.html` renders midpoint rubber-band polylines rather than obstacle-avoiding Steiner paths, wires in the editor may visually pass across adjacent icons until `schemgrid compile` runs.
  * *Mitigation:* Render editor rubber-band wires as translucent dashed guide strokes (`stroke-opacity="0.55"`) so operators recognize them visually as logical connectivity previews, and support an optional local drag-and-drop reload of the compiled `.svg` overlay for side-by-side verification.
