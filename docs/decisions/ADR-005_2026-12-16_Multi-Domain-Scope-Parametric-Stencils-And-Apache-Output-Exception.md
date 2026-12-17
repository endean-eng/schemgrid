# ADR-005: Multi-Domain `v0.1` Discipline Scope, Parametric $N$-Pin Stencils, and Apache-2.0 Stencil Provenance & Output Exception

* **Status:** Implemented
* **Date:** 2026-12-16
* **Author:** Elijah N. Dean, BSME (`endean-eng` / Dean Innovative Design LLC)
* **Target Specification:** `schemgrid` Declarative Technical Schematic Compiler (`v0.1.0` Stencil Library & Licensing Governance)
* **Supersedes / Refines:** Extends ADR-001 (Zero-Dependency Core) and ADR-003 (Non-Scaling Stencils & Manhattan Router)
* **Touchpoints:** `LICENSE`, `NOTICE`, `stencils/`, `src/schemgrid/parametric.py`, `pins`, `electrical`, `plumbing`, `hydraulics`

---

## 1. Context & Problem Statement

Before authoring the baseline stencil library and publishing `schemgrid` as an open-source repository, three domain, geometric, and legal boundaries must be locked:

1. **Initial Engineering Discipline Boundary:** Mobile equipment, agricultural machinery, and industrial control panels routinely combine 12V/24V/120V power relays, plumbing/LP gas fittings, fluid-power hydraulics, and twisted-pair CAN/sensor harnesses on the same schematic sheet. Restricting `v0.1` narrowly to relays and pipe tees strands mixed-domain machine schematics, whereas expanding into PCB transistor/op-amp schematics or chemical-refinery P&IDs bloats symbol complexity unnecessarily.
2. **Combinatorial Explosion of Fixed Pin-Count Stencils:** Terminal strips (`2..24` poles), fuse blocks, sealed automotive/implement connectors (Deutsch DT `2/3/4/6/8/12`-pin, Weather Pack, M12), ECU pin headers, and $N$-row fluid distribution manifolds vary continuously in port count. Authoring separate static `40x40` JSON stencils for every pin count causes maintenance sprawl and breaks uniform `1.0` sub-grid pin spacing.
3. **Upstream Copyleft Contamination & Compiled `.svg` Redistribution Friction:** Unlike pure source-code linters, `schemgrid` embeds stencil `<path>` vector data directly into compiled `.svg` outputs that users subsequently publish inside commercial equipment manuals and proprietary client PDFs. Copying symbol XML from GPL-licensed desktop tools (`QElectroTech` is `GPLv2+`) risks infecting the stencil library with copyleft terms, while standard `Apache-2.0` licensing without an explicit output exception can leave corporate adopters uncertain whether every printed PDF diagram requires an Apache `NOTICE` block.

## 2. Decision & Governing Mechanics

We bound `v0.1` around **four complementary electromechanical and fluid disciplines**, introduce a **deterministic parametric $N$-pin stencil generator** (`src/schemgrid/parametric.py`), and license `schemgrid` under **`Apache-2.0` with a Generated SVG Diagram Output Exception** backed by an upstream stencil provenance gate.

### 2.1 Four-Discipline `v0.1` Stencil & Line-Style Scope
`schemgrid` `v0.1` ships bundled stencils and semantic line presets across four namespaces (plus `portals` from ADR-003):

| Domain Namespace | Standard Reference | Core `v0.1` Stencils (~10-12 per Domain) | Domain Line Presets |
| :--- | :--- | :--- | :--- |
| **`electrical`** | IEC 60617 / IEEE 315 | Battery/DC source, SPST/SPDT/DPDT switches, fuse/breaker, SPST/SPDT relay (`85/86/30/87/87a`), solenoid coil, lamp/indicator, motor, chassis/earth ground | `WIRE_PWR`, `WIRE_GND`, `WIRE_SIG` + inline gauge/color pills (`14 AWG RD`) |
| **`plumbing`** | ISO 10628 / ASME Y32.11 | Tank/LP vessel, ball/needle/check/excess-flow/relief valves, pressure regulator, NC/NO solenoid valve, tee/elbow/cross/reducer/NPT union fittings, dial/transducer gauge, strainer/filter, burner/spray nozzle | `PIPE_SUPPLY_PRI`, `PIPE_RETURN`, `HOSE_FLEX_LP` (double-wall), `LINE_DRAIN` |
| **`hydraulics`** | ISO 1219-1 | Fixed/variable pump, vented reservoir, double-acting cylinder, bidirectional hydraulic motor, `4/3` & `4/2` directional spool valves, orifice restrictor, accumulator, quick-disconnect coupler | `HYD_PRESSURE`, `HYD_TANK_RET`, `LINE_PILOT_SENSE` (short dash), `LINE_CASE_DRAIN` (long dash) |
| **`control`** | SAE J1939 / ISO 11783 (ISOBUS) | Parametric ECU/controller pin-box, `120 Ohm` bus termination resistor, 3-way CAN tee/backbone tap, shielded cable ground clamp, 3-wire sensor transducer (`V+/SIG/GND`) | `CAN_TWISTED_PAIR` (paired/dashed twist marker), `SHIELDED_HARNESS` (envelope + drain) |

* **Explicit `v0.1` Non-Goals (Deferred):** Board-level discrete semiconductor/analog schematics (transistors, op-amps, logic gates, already well served by `schemdraw` and KiCad) and heavy process-engineering vessels (distillation columns, shell-and-tube heat exchangers).

### 2.2 Parametric Multi-Pin Stencil Expansion (`src/schemgrid/parametric.py`)
* Six high-frequency multi-port families are implemented as **parametric generators** (`terminal_strip`, `fuse_block`, `plug_connector`, `receptacle_connector`, `ecu_box`, `manifold_bank`) accepting either an integer `"pins": N` ($1 \le N \le 48$) or an explicit ordered label array `"pins": ["CAN_H", "CAN_L", "SHLD", "PWR", "GND"]` (plus `"sides": "single" | "dual"`).
* **Sub-Grid Pitch Alignment Math:** Given pitch step $\Delta_{\mathrm{pin}}$ quantized to an integer multiple of sub-grid track spacing $\Delta = \text{cell\_px} / S$ (defaulting to $\Delta_{\mathrm{pin}} = 2\Delta$, i.e., `0.5` grid cells per pin so adjacent routed wires maintain one clear separation track) and end-cap margin $m = \Delta$:

$$H_{\mathrm{body}}(N_{\mathrm{pins}}) = 2m + (N_{\mathrm{pins}} - 1)\Delta_{\mathrm{pin}}, \quad y_{\mathrm{pin}}(k) = -\frac{H_{\mathrm{body}}(N_{\mathrm{pins}})}{2} + m + k \cdot \Delta_{\mathrm{pin}} \quad \text{for } k \in \{0, \dots, N_{\mathrm{pins}} - 1\}$$

* Under `rot` $\in \{0, 90, 180, 270\}$, every generated pin port lands on an exact integer sub-grid coordinate without fractional lead-in drift, and the parametric body rectangle automatically registers its expanded $W \times H_{\mathrm{body}}$ obstacle footprint in both the collision checker and Manhattan router.

### 2.3 `Apache-2.0` License, Generated SVG Output Clarification & Stencil Provenance Firewall
* **Repository License (`LICENSE`):** `schemgrid` source code, `tools/grid-editor.html`, and bundled stencil packs are licensed under the **Apache License, Version 2.0**, providing uniform compatibility with Apache-2.0 upstream vector assets alongside explicit contributor patent grants, defensive patent termination, and trademark exclusion. *(Note: open-source licensing scope can vary by jurisdiction and specific redistribution structure; verify any unusual OEM bundling scenarios with counsel as needed.)*
* **Generated SVG Diagram Output Exception (`LICENSE` Appendix & `NOTICE`):** To keep user-generated schematics encumbrance-free in commercial deliverables, the repository includes an explicit output clarification modeled on compiler/font/EDA output exceptions:
  > *Generated Diagram Output Clarification:* Standalone `.svg` diagram files produced by running `schemgrid` on a user's `.schematic.json` specification--including standard bundled stencil vector paths and CSS styling stamped into those `.svg` outputs--do not by themselves constitute derivative works of the `schemgrid` compiler requiring Apache-2.0 `NOTICE` or license-text reproduction inside downstream technical manuals, PDFs, websites, or commercial hardware documentation.
* **Upstream Stencil Provenance Firewall (`stencils/PROVENANCE.json`):**
  * **Permitted Upstream Sources:** Clean-room geometric primitives authored directly from standard IEC 60617 / ISO 1219 / ISO 10628 graphical conventions (primary path for simple geometric icons and parametric generators), **MIT**-licensed vector geometry (`schemdraw`, preserving MIT copyright attribution in `NOTICE`), and **Apache-2.0**-licensed stencil geometry (`diagrams.net` / `jgraph`, preserving upstream copyright/`NOTICE` entries in repo `NOTICE`).
  * **Strictly Prohibited Upstream Sources:** Zero copying, automated XML conversion, or derivative tracing from **`GPLv2+` / `GPLv3` / `LGPL` / `CC-BY-SA`** symbol libraries (specifically banning `QElectroTech` `.elmt` symbol files and copyleft KiCad library forks). Every stencil file carries a `"provenance": "clean-room" | "diagrams.net-apache-2.0" | "schemdraw-mit"` metadata key validated by CI tests.

## 3. Rejected Alternatives & Technical Postmortems (DO NOT RE-IMPLEMENT)

* **Rejected Option 1 (Static Per-Pin-Count JSON Stencil Files -- `dt_2pin.json` .. `dt_12pin.json`, `tb_2.json` .. `tb_24.json`):**
  * *Postmortem:* Maintaining dozens of near-identical static JSON files inflates the `schemgrid catalog` payload, fails whenever a user needs a 14-pole terminal block or custom-labeled 18-pin ECU header, and risks inconsistent pin-to-pin spacing that misaligns parallel sub-grid wire entries.
* **Rejected Option 2 (Ingesting `QElectroTech` `.elmt` XML Symbols Under `Apache-2.0` or `MIT`):**
  * *Postmortem:* `QElectroTech`'s symbol collection is distributed under `GPLv2+`. Translating `.elmt` XML geometry into JSON stencils inside an `Apache-2.0` repository creates an incompatible copyleft licensing conflict (`Apache-2.0` and `GPLv2`-only are mutually incompatible) and exposes downstream commercial PDF/SVG documentation to copyleft uncertainty.
* **Rejected Option 3 (Copyleft Repo Licensing (`GPLv3` / `MPL-2.0`) or Bare `MIT` Without `NOTICE` Structure):**
  * *Postmortem:* Strong copyleft (`GPLv3`) deters corporate R&D teams from integrating `schemgrid` into internal documentation pipelines; file-level weak copyleft (`MPL-2.0`) adds multi-license header friction when mixing `Apache-2.0` `diagrams.net` stencils; and bare `MIT` alone still requires carrying a separate `Apache-2.0` license and `NOTICE` mechanism as soon as any `diagrams.net` P&ID/hydraulic path geometry is incorporated.

## 4. Consequences & Engineering Trade-Offs

### Positive
* **Single-Sheet Mechatronic Coverage:** Engineers and coding agents can document electrical power, CAN/ISOBUS harnesses, hydraulic circuits, and LP/plumbing runs on a single unified diagram using one consistent netlist grammar.
* **Arbitrary Connector & Manifold Sizing:** Any $N$-pin terminal block, Deutsch plug, or row-crop distribution manifold renders with exact sub-grid pin alignment from a one-line `"pins"` array.
* **Encumbrance-Free Commercial Documentation Output:** Operators and enterprise adopters can embed `schemgrid`-compiled `.svg` schematics into proprietary client manuals and commercial PDFs without printing open-source attribution footers on engineering drawings.

### Negative / Mitigated Risks
* **Clean-Room / Apache-Only Stencil Curation Requires Upfront Geometry Verification:** Prohibiting `QElectroTech` `.elmt` imports means any specialized fluid-power symbol absent from `diagrams.net` or `schemdraw` must be authored clean-room from ISO 1219 / ISO 10628 geometric primitives.
  * *Mitigation:* Standard fluid-power and plumbing symbols consist almost entirely of elementary unit-grid primitives (squares, circles, equilateral flow triangles, check-ball arcs, spring zigzags) requiring ~10-15 lines of declarative path coordinates per stencil, enforced by a `tests/test_provenance.py` CI gate checking every stencil's `"provenance"` tag and `vector-effect="non-scaling-stroke"` compliance.
