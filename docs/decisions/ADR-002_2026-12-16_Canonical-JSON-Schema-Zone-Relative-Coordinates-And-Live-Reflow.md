# ADR-002: Canonical JSON Schema, Sparse Zone-Relative Coordinates, and Retained Relational Layout Directives

* **Status:** Implemented
* **Date:** 2026-12-16
* **Author:** Elijah N. Dean, BSME (`endean-eng` / Dean Innovative Design LLC)
* **Target Specification:** Declarative Technical Schematic Compiler (`v0.1.0` Schema & Layout Engine)
* **Supersedes / Refines:** Extends ADR-001 (Zero-Dependency Stdlib Schematic Compiler and Dual-Surface Canvas)
* **Touchpoints:** `src/schem/schema.py`, `src/schem/layout.py`, `zones`, `arrange`, `dock`, `pinned`, `--bake`, `--ascii`

---

## 1. Context & Problem Statement

A schematic specification file must serve two distinct authors without data loss or dependency bloat:
1. **Bidirectional Visual & Script Tooling:** Both the Python stdlib CLI (`--bake`, `--sync-svg`) and the zero-dependency browser canvas (`tools/grid-editor.html`) must parse and serialize the specification file natively while preserving human engineering annotations across saves.
2. **LLM Spatial Placement on Irregular Physical Hardware:** Real agricultural, industrial, and electromechanical assemblies rarely conform to dense rectangular grids. An inverted-T flame cultivator LP plumbing layout (a tall, narrow central tank-to-regulator mast feeding a wide, shallow rear toolbar manifold) spans large open quadrants. Storing sparse physical geometry in a dense 2D ASCII placeholder matrix (`". | . | REG_1 | . | ."`) forces LLMs to count placeholder tokens—inducing off-by-one column doglegs—and churns entire files in `git diff` whenever assembly width changes. Conversely, requiring LLMs to compute raw zone-relative `[x, y]` offsets across multiple enclosures in their heads causes cross-zone trunk misalignment.

## 2. Decision & Governing Mechanics

We standardize on **canonical `.schematic.json`** backed by **sparse zone-relative `[x, y]` coordinate truth**, augmented by a **retained relational layout directive layer (`arrange`, `place`, `dock`)** that bakes into coordinates while respecting `"pinned": true` manual overrides.

### 2.1 Canonical `.schematic.json` Serialization & Persistent `"note"` Fields
* **Format Selection:** All schematic specifications use strict UTF-8 without BOM `.schematic.json` files parsed natively via Python `json.loads()` / `json.dumps()` and browser `JSON.parse()` / `JSON.stringify()`.
* **Compact Deterministic Pretty-Printer:** Both the Python CLI and `grid-editor.html` serialize individual component definitions, zone arrange rules, and net objects onto single compact horizontal lines sorted deterministically, keeping a 30-component schematic readable in ~50-70 lines with minimal line-level Git merge contention.
* **Round-Trip Safe Annotations:** Because JSON omits `#` syntax comments, zones, components, and nets accept an optional `"note": "<string>"` property that survives every GUI and CLI write-back intact and renders as an inspector tooltip in `grid-editor.html`.

### 2.2 Sparse Zone-Relative Coordinate Truth & Fractional Sub-Grid Quantization
* Every enclosure or physical subsystem defines a `zone` with global canvas `"origin": [X, Y]` and optional `"bounds": [x0, y0, width, height]` (auto-computed with configurable padding when omitted).
* Components assigned to `"zone": "<ZONE_ID>"` store sparse **zone-relative** `"pos": [x, y]` coordinates; global canvas position resolves deterministically as:

$$\mathbf{P}_{\mathrm{global}}(c) = \mathbf{O}_{\mathrm{zone}}(z) + \mathbf{P}_{\mathrm{local}}(c)$$

* Dragging a zone's `"origin"` translates all enclosed components as a rigid assembly.
* **Sub-Grid Centering Quantization:** Each coarse grid unit (`1.0` cell, e.g., `40 px`) subdivides into $S = 4$ integer routing sub-tracks (`0.25` step increments). Coordinates may use `0.5` or `0.25` offsets (such as centering a central feed tee at `x = 6.5` above an even-numbered 4-row manifold at `x = 2, 5, 8, 11`) while resolving strictly to exact integer sub-grid vertices ($u = \mathrm{round}(S \cdot x)$).

### 2.3 Two-Layer Live-Reflow Placement Contract (`arrange`, `place`, `dock` + `pinned`)
To eliminate mental coordinate arithmetic for coding agents while preserving long-term editability as hardware evolves, relational layout directives remain persisted in `.schematic.json` alongside baked `"pos"` and `"origin"` coordinates:

| Directive | Scope | Relational Semantics | Precedence & Reflow Behavior |
| :--- | :--- | :--- | :--- |
| **`arrange`** | Inside `zones.<Z>` | Ordered `vstack`, `hstack`, or `grid_flow` list (`at`, `gap`, `items`) for inline runs, manifolds, and DIN rails | Reflows unpinned items in list order when components are inserted or removed; skips `"pinned": true` items |
| **`place`** | Inside `components.<C>` | Relative neighbor offset (`above`, `below`, `left_of`, `right_of` target component + `dx`/`dy`) | Tracks anchor component movement automatically unless `"pinned": true` is set on `<C>` |
| **`dock`** | Inside `zones.<Z>` | Anchors zone `<Z>` relative to `of_zone` (`dir`, `gap`) with cross-zone component alignment (`align_x: {"my": "REG_HI", "with": "TEE_CTR"}`) | Solves $\mathbf{O}_{\mathrm{zone}}(Z)$ topologically so cross-zone trunks stay collinear even after downstream row additions |
| **`pinned`** | Zone or Component | Boolean lock (`"pinned": true`) stamped automatically when dragged in `grid-editor.html` or `--sync-svg` | Freezes explicit `"pos"` or `"origin"` against directive recalculation until unpinned |

* **Topological Resolution & `--bake`:** On compile (and write-back when `--bake` is passed), `src/schem/layout.py` builds a directed acyclic dependency graph over zones and components, rejects cyclic `place`/`dock` anchors with `LAYOUT_CYCLE`, computes auto-sized zone `bounds`, solves cross-zone `dock` alignment equations, and writes resolved `"origin"` and `"pos"` arrays.
* **Per-Zone Cropped `--ascii` Inspection:** Passing `--ascii` prints tight, cropped ASCII grid thumbnails per populated `Zone` plus a cross-zone trunk alignment summary—giving terminal users and headless coding agents spatial verification without storing sparse empty-space padding on disk.

## 3. Rejected Alternatives & Technical Postmortems (DO NOT RE-IMPLEMENT)

* **Rejected Option 1 (TOML `.toml` as Canonical Read/Write Specification Format):**
  * *Postmortem:* Python's standard-library `tomllib` (Python 3.11-3.15) is strictly read-only with no `dumps()` serializer, and web browsers lack native TOML parsing/serialization. Adopting TOML under a zero-dependency constraint requires maintaining two custom TOML serializers (Python and browser JS), strips `#` comments on every `grid-editor.html` save unless a third-party style-preserving AST library (`tomlkit`) is bundled, and exposes LLM appends to silent `[components.ID]` table-header scope nesting errors.
* **Rejected Option 2 (Dense 2D ASCII String Matrix `"grid": [...]` as Canonical Storage):**
  * *Postmortem:* Sparse physical geometries (inverted-T, L-shaped, or multi-enclosure layouts) fill dense string arrays primarily with empty `. |` placeholder cells. LLMs frequently miscount long placeholder runs by `+/- 1` column, widening one zone requires padding every unrelated row in the file, and centering a component over an even-width bank forces doubling global matrix resolution.
* **Rejected Option 3 (One-Shot Destructive Directive Baking):**
  * *Postmortem:* Stripping `arrange`, `place`, and `dock` directives from JSON after the initial `--bake` pass turns every subsequent hardware revision (such as inserting an inline strainer into a vertical tank drop or adding two burner units to a toolbar) into manual coordinate cascading across all downstream components and docked zones.

## 4. Consequences & Engineering Trade-Offs

### Positive
* **Zero-Parser Bidirectional I/O:** Both stdlib Python and vanilla browser JS read and write `.schematic.json` natively with zero third-party serialization code and preserved `"note"` metadata.
* **Arithmetic-Free Agent Authoring + Effortless Hardware Revisions:** Agents declare inline component sequences and cross-zone component alignments symbolically (`align_x`), and later component insertions reflow unpinned downstream items automatically.
* **Productive Whitespace Utilization:** Sparse zone docking lets open page quadrants beside narrow mechanical masts hold adjacent electrical control-box zones and auto-generated line/orifice legend tables cleanly.

### Negative / Mitigated Risks
* **Dual State Surface (`arrange`/`dock` vs. Baked `pos`/`origin`) in JSON:** Hand-editing `"pos"` in a text editor without setting `"pinned": true` would allow an active `arrange` or `place` rule to overwrite the manual coordinate on the next `--bake`.
  * *Mitigation:* When a component carries an explicit `"pos"` that differs from its computed directive position and `"pinned"` is omitted, `--check` emits a `PIN_CONFLICT_WARNING` prompting explicit `"pinned": true` confirmation (while `grid-editor.html` and `--sync-svg` set `"pinned": true` automatically on drag).
