# ADR-003: Non-Scaling Proportional Stencils, Portal Routing Checkpoints, and Sub-Grid Steiner Manhattan Routing

* **Status:** Implemented
* **Date:** 2026-12-16
* **Author:** Elijah N. Dean, BSME (`endean-eng` / Dean Innovative Design LLC)
* **Target Specification:** Declarative Technical Schematic Compiler (`v0.1.0` Stencil Geometry & Router Engine)
* **Supersedes / Refines:** Extends ADR-001 (Zero-Dependency Stdlib Compiler) and ADR-002 (Zone-Relative Sub-Grid Schema)
* **Touchpoints:** `src/schem/stencils.py`, `src/schem/router.py`, `stencils/`, `scale`, `via`, `waypoints`, `nets`

---

## 1. Context & Problem Statement

Translating a positioned component netlist into a technician-grade electrical and plumbing schematic introduces four geometric and graph-routing hazards:

1. **Proportional Fitting Scale Corruption:** Field schematics benefit visually from scaling physical fittings proportionally alongside text labels (e.g., rendering a `1/2" NPT` main tee at `scale = 1.25` versus a `3/8" NPT` row-unit nozzle at `scale = 0.80`). Naive SVG group scaling (`transform="scale(s)"`) distorts outline stroke weights—blurring semantic line-thickness distinctions between primary supply pipes and symbol bodies—scales label fonts unevenly, and lands ports on fractional pixel coordinates off the orthogonal routing grid.
2. **Enclosure Access-Port Bundling:** Physical harnesses and hoses frequently must pass through specific bulkhead glands, rubber grommets, or conduit collars when crossing between zones. Unconstrained shortest-path routers cut straight across arbitrary enclosure walls instead of bundling lines through the physical pass-through.
3. **Shared Multi-Pin Buses vs. Wire Crossings:** Independent point-to-point A* routing over multi-terminal nets (`GND`, `+12V_IGN`, `TANK_RETURN`) stacks overlapping collinear segments and creates ambiguous 4-way intersections rather than clean degree-3 T-junction dots and distinct crossover jump arcs.
4. **Parallel Bundle Corner Inversion & Label Crowding:** Multi-wire harnesses turning 90 degrees often cross over one another under naive sequential pathfinding, and inline gauge/thread labels collide along short closely spaced parallel tracks.

## 2. Decision & Governing Mechanics

We define a **stroke-invariant unit-cell stencil contract with sub-grid lead-in stubs**, **first-class portal checkpoint stencils (`via`)**, and a **sub-grid `heapq` Manhattan Steiner-tree router** with track-occupancy costs, crossover jump bridges, and two-tier label placement.

### 2.1 Unit-Cell Stencil Contract & Proportional Scaling Invariants (`scale`)
* **Permissive Geometry Normalization:** Base electrical (IEC 60617 / IEEE) and fluid/plumbing (ISO 1219 fluid power / ISO 10628 P&ID) stencils are normalized offline into declarative JSON unit definitions (`40x40` base coordinate frame, centered at `(0, 0)`) stored under `stencils/{electrical,plumbing,portals}/`.
* **Mandatory Cardinal Port Vectors:** Every stencil port defines local `(px, py)` coordinates and an outward cardinal exit unit vector $\hat{\mathbf{d}} \in \{\mathrm{N}, \mathrm{S}, \mathrm{E}, \mathrm{W}\}$ rotated cleanly under `rot` $\in \{0, 90, 180, 270\}$.
* **Three Invariants for Per-Instance `"scale": s` (typically $0.60 \le s \le 2.00$):**
  1. *Non-Scaling Stroke Weight:* All stencil vector primitives emit `vector-effect="non-scaling-stroke"` so symbol body stroke thickness remains invariant across `3/8"` and `1/2"` scaled fittings.
  2. *Unscaled External Typography:* Component `<text>` designators and size labels render in a sibling untransformed group anchored outside the scaled `<g transform="scale(s)">` element so font sizing stays uniform across the sheet.
  3. *Sub-Grid Orthogonal Lead-In Stubs:* For sub-grid pitch $\Delta = \text{cell\_px} / S$ (e.g., $40 / 4 = 10\text{ px}$), a scaled port at floating-point world coordinate $\mathbf{p}_{\mathrm{raw}} = \mathbf{P}_{\mathrm{center}} + s \cdot \mathbf{R}_{\theta}\mathbf{p}_{\mathrm{local}}$ emits a deterministic straight orthogonal lead-in stub along rotated exit vector $\hat{\mathbf{d}}_{\theta}$ out to the first integer sub-grid vertex $\mathbf{v}_{\mathrm{stub}}$ clearing the scaled symbol bounding box by at least one sub-track pitch $\Delta$:

$$\mathbf{v}_{\mathrm{stub}} = \mathrm{snap}_{\Delta}\!\left(\mathbf{p}_{\mathrm{raw}} + \lambda \hat{\mathbf{d}}_{\theta}\right), \quad \lambda \ge \Delta$$

### 2.2 Portal Checkpoints (`via`) & Semantic Line Registry
* **Portal Stencils (`grommet`, `bulkhead_pass`, `conduit_collar`, `manifold_port`):** Portals pin to zone boundary edges (or explicit coordinates) and expose $K$ ordered internal sub-track pass-through slots (`slot[0 .. K-1]`).
* **Segmented Checkpoint Decomposition:** Any net branch specifying `"via": ["BULK_1"]` assigns the next available slot $k$ inside `BULK_1` (sorted by source lateral coordinate to reduce bundle twisting prior to entry) and splits pathfinding into two bounded Manhattan A* searches (`source -> BULK_1.slot[k].in` and `BULK_1.slot[k].out -> target`).
* **Perpendicular-Only Portal Runway Aprons (`portal_lane_locks`):** Interior slots on $M \ge 2$ multi-slot portals are flanked by sibling `reserved_stubs` and `blocked_vertices`, leaving a single exterior entry/exit vertex per slot. Each active `slot_in`/`slot_out` projects an exterior runway apron of depth $D = \min(6, \max(2, M))$ sub-tracks along the portal axis (`in_dir_idx`/`out_dir_idx`) where foreign nets are restricted to straight perpendicular pass-throughs (no foreign 90-degree corners, collinear steps, or Steiner `is_goal` taps) during Pass 1 and Pass 2 A*, preserving orthogonal jump-bridge crossings with an unconstrained Pass 3 fallback only if no apron-respecting route exists.
* **Semantic Line Style Registry:** Nets reference named styles encoding domain, stroke width, dash array, CVD-safe color token, optional double-stroke pipe casing, SVG `<marker>` directional flow arrows, and inline spec text:
  * *Plumbing / LP / Hydraulic:* `PIPE_SUPPLY_PRI` (heavy solid + flow arrow), `PIPE_RETURN` (medium solid), `HOSE_FLEX_LP` (double-wall casing), `LINE_PILOT_SENSE` (short dash), `LINE_DRAIN` (long dash).
  * *Electrical:* `WIRE_PWR` (solid), `WIRE_GND` (solid/chassis termination), `TWISTED_PAIR` / `SHIELDED_CAN` (dashed outer shield envelope + drain termination).

### 2.3 Incremental Steiner-Tree Manhattan Router, Crossings & Label Fallback
* **Incremental Steiner Bus Routing:** Multi-terminal nets (`"pins": ["BAT.neg", "K1.85", "SOL_1.neg", "GND_CHASSIS"]`) route sequentially on the integer sub-grid using `heapq` A*. Once the initial trunk segment is placed, all vertices along existing segments of the *same* net become zero-cost goal states for subsequent pins on that net:
  * Tapping into an existing straight segment creates a **degree-3 T-junction** marked with a solid circular junction dot (`r = 3 px`).
  * Four-way collinear shared-net crossings are prohibited by cost rule (forcing a 1-sub-track staggered dual-T offset per IEC 60617 drafting practice so a junction is never confused with a jump bridge).
* **Distinct-Net Crossings & Semicircular Bridges:** Traversing a vertex occupied perpendicularly by a *different* net incurs a high crossing penalty ($C_{\mathrm{cross}} \gg C_{\mathrm{step}}$) plus a turn penalty ($C_{\mathrm{turn}}$). Where an orthogonal crossing is unavoidable, the SVG emitter interrupts the later horizontal segment with a `5 px` radius semicircular **jump-bridge arc** (`A 5 5 0 0 1 ...`).
* **Port-Axis Departure & Arrival Turn Costs (`C_TURN` / `C_ZONE_WALL`):** A* seeds initial travel direction from `start_port.dir` at source `stub_subgrid` origins and charges `C_TURN` (`25`) when arriving at a terminal target port `stub_subgrid` from any direction other than `-target_port.dir` (leaving interior Steiner trunk taps penalty-free), eliminating unnecessary multi-bend S-jogs on orthogonal port pairs. `C_ZONE_WALL` is calibrated to `75` (`2 * 75 = 150 > 4 * 25 + 2 * 10 = 120`) so 4-bend detours around bordered zones remain cheaper than double wall crossings.
* **Parallel Bundle Ordering & Explicit `"waypoints"` Override:** Nets sharing a portal or adjacent source pins sort by transverse exit coordinate before A* runs, locking occupied sub-tracks against parallel overlap. Dense custom harnesses can supply `"waypoints": [[x1, y1], [x2, y2]]` to steer trunks through preferred wire ducts.
* **Two-Tier Wire/Pipe Label Placement:** Inline pill-boxed callouts (`14 AWG OR`, `3/8 NPT`) center on the longest unobstructed straight segment of each net branch, staggering positions along parallel bundles. When no straight segment exceeds $W_{\mathrm{box}} + 2\Delta$ without triggering `LABEL_OCCLUSION`, the emitter falls back automatically to a compact numbered callout pill (`[1]`, `[2]`) and appends a matching Net/Pipe Schedule legend block in an open canvas quadrant.

## 3. Rejected Alternatives & Technical Postmortems (DO NOT RE-IMPLEMENT)

* **Rejected Option 1 (Uniform SVG `<g transform="scale(s)">` Wrapping Without Stroke/Text Isolation and Sub-Grid Stubs):**
  * *Postmortem:* Uniform group scaling multiplies stroke width by $s$, making an upsized `1/2"` fitting body thicker than primary supply lines, renders adjacent text labels at inconsistent font heights, and places port coordinates on irrational sub-pixel boundaries that break integer sub-grid orthogonal routing.
* **Rejected Option 2 (Independent Pairwise Point-to-Point Routing on Multi-Terminal Nets):**
  * *Postmortem:* Routing a 5-pin ground or return bus as four independent `(root -> pin_i)` A* paths draws overlapping collinear strokes (causing SVG stroke-opacity and print-weight artifacts), wastes parallel sub-tracks, and fails to distinguish intentional shared-bus T-taps from unrelated wire crossovers.
* **Rejected Option 3 (Continuous Floating-Point Free-Space Visibility-Graph Routing & Global Constraint Label Solvers):**
  * *Postmortem:* Continuous computational-geometry routers and simulated-annealing label solvers expand implementation complexity from `~400` LOC to `>5,000` LOC, introduce floating-point epsilon bugs at collinear corners, and degrade headless `--check` lint latency without improving clarity over a `4x` quantized engineering sub-grid with `[N]` legend badge fallback.

## 4. Consequences & Engineering Trade-Offs

### Positive
* **Intuitive Physical Scale Cues Without Drafting Artifacts:** Customers and technicians immediately see relative fitting proportions (`1/2"` vs. `3/8"`) while line weights, typography, and 90-degree wire corners remain crisp and uniform.
* **Authentic Harness & Bulkhead Topology:** Grommet/bulkhead portals both reflect real enclosure pass-through constraints and partition A* search spaces into fast, localized sub-problems.
* **IEC/ISO Crossing Clarity:** Enforcing staggered degree-3 T-dots for shared nets and semicircular jump arcs for distinct nets prevents misreading crossed wires as shorted connections on monochrome shop printouts.

### Negative / Mitigated Risks
* **Sequential Routing Order Sensitivity on Dense Parallel Harnesses:** Greedy net-by-net Steiner A* can occasionally block an inner sub-track on tightly packed `>8`-wire parallel turns.
  * *Mitigation:* Sort nets deterministically by portal/pin spatial order and net degree prior to routing, flag high-crossing routes via `EXCESS_CROSSINGS` in `--check --json`, and provide first-class `"waypoints"` overrides editable by mouse in `grid-editor.html` or by agents in JSON.
