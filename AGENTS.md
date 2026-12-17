# AGENTS.md — Agentic Governance & Epistemic Routing Laws

### Epistemic State & Declarative Sync (`TOKENME` v2.2)
- Read `./TOKENME.txt` (and any mounted child shards relevant to your scope) BEFORE executing broad directory searches (`grep`, `find`) or full-file reads. Use `[Lstart-Lend]` coordinates for surgical L3 reads.
- Run `python tokenme-sync.py --triage` to locate `[BOOTSTRAP_REQUIRED]`, `[STALE_EDGE]`, `[SIG_DRIFT]` (including inline `[SIG_DRIFT: s0->s1]` in `[FILES]` Column 5), or `STALE_HASH` items across shards without reading clean manifests.
- Resolve `[SIG_DRIFT: s0->s1]` in `[FILES]` Column 5 by updating or verifying the declarative summary and deleting the `[SIG_DRIFT: ...]` prefix (or run `python tokenme-sync.py --ack <path>` when shell execution is permitted and the contract is unchanged).
- For non-Python files referenced by `[TOPOLOGY]` anchors, replace `[AGENT_POPULATE_SYMBOLS]` in `[FILES]` Column 4 with `syms=[fnA, Class.method]` or `keys=[k1, k2]`; unreferenced `[AGENT_POPULATE_SYMBOLS]` stubs are non-blocking advisories.
- Never write freeform prose in `[PURPOSE]` or `[TOPOLOGY]`; strictly obey the inline `SYSTEM:`/`BOUNDARY:`/`RUNTIME:` and `<File::Anchor> -> <File::Anchor> : <Mechanism>` grammars. Never manually write `[#sig:xxxxxx]` tags; let `python tokenme-sync.py` auto-stamp cryptographic locks.

### Architectural & Continuity Invariants
- `[CRITICAL]`: Keep `corner_radius_px = 0.0` by default in `src/schemgrid/data/themes/default.json`; curved hose fillets are strictly opt-in per theme or per net, clamped dynamically to `min(r, 0.45 * L_prev, 0.45 * L_next)`.
- `[CRITICAL]`: Promote and import shared atomic-I/O (`write_text_atomic`), SVG transform/XML-parse (`IDENTITY_MATRIX`, `mat_mul`, `parse_svg_transform`, `parse_svg_xml`), and catalog-formatting primitives from lower-layer modules (`schema.py`, `svg_ingest.py`, `stencils.py`) instead of duplicating them in upper-layer modules, and pass a single `StencilRegistry` instance across multi-step CLI flows.
