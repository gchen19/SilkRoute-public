# Third-Party Notices

This file lists upstream open-source projects whose ideas or code were
ported into kicad_mcp. Per-helper attribution is also kept inline in
the ported source files.

## tscircuit/schematic-trace-solver

- Project: https://github.com/tscircuit/schematic-trace-solver
- License: MIT
- Used in: `kicad_mcp/kicad_mcp/authoring/trace_solver/`

The Phase 4d trace-solver pipeline (MST connection-pair grouping,
elbow-variant trace generation, parallel-shift, smart label
placement, cleanup) is a Python port of the staged-solver
architecture from `schematic-trace-solver`. The MIT statement at
the project level (per https://tscircuit.com/ FAQ — "tscircuit is
under the same permissive MIT license as Node.js, React, and
thousands of other popular projects") is treated as authoritative.
The repo's own `LICENSE` file is MIT.

Specific algorithms ported:

- `lib/solvers/MspConnectionPairSolver/getMspConnectionPairsFromPins.ts`
  → `mst_pair_solver.solve_mst_pairs` (Phase 4d-trace-1)
- `lib/solvers/SchematicTraceLinesSolver/SchematicTraceSingleLineSolver/generateElbowVariants.ts`
  → `trace_lines_emitter._generate_elbow_variants` (Phase 4d-trace-2)

The Python ports re-implement the algorithms idiomatically rather
than line-by-line transliterating the TypeScript — graph structures
use NetworkX, geometry helpers reuse our existing
`_segment_crosses_bbox` / pin-anchor types. Attribution is kept in
the docstring of each ported function plus this file.

## pybis2spice test corpus (public IBIS sample files)

- Project: https://github.com/kamratia1/pybis2spice (directory `test/ibis/`)
- License: MIT (Copyright (c) 2021 Kishan Amratia)
- Used in: `kicad_mcp/tests/data/ibis/public/` (test data only, #2636)

Ten IBIS sample files redistributed byte-for-byte; each states in its own
`[Copyright]` keyword that no copyright is claimed ("None - public sample",
"Public Sample", "None"). The file list, the upstream commit, and the MIT
text are in `kicad_mcp/tests/data/ibis/public/PROVENANCE.txt`.

