# grade_against_ground_truth.py — runner scaffold

Grades an emitted/routed `.kicad_pcb` against a per-part rubric JSON and prints a
PASS/FAIL/SKIP/TODO/REQUIRES_PIPELINE table (+ a results JSON; exits non-zero if any
**gate** check fails). Self-contained S-expr parser — runs today, no build pipeline.

```
python3 grade_against_ground_truth.py tps61235p.json <board>.kicad_pcb
```

## Demo run (real routed fixture)

Against `kicad_mcp/tests/datasets/phase17_tps61235/recipe.routed.kicad_pcb`
(4-layer, 40 vias):

```
[SKIP]              connectivity            kicad-cli not on PATH (sandbox)
[TODO]              hot_loop_output_side    new oracle (grader + topology lint)
[PASS]              pgnd_plane_stitch       stitch_via_count=38, all layer-spanning (>=4)
[PARTIAL]           under_ic_via_field      no exposed thermal pad on RWL package -> via field N/A
[REQUIRES_PIPELINE] vout_island_over_plane  -> pour_grader.grade(bound, circuit)
[TODO]              sw_wide_inner_drop      via-tie + ampacity
[REQUIRES_PIPELINE] agnd_pgnd_split         -> coupling_grader.grade_ground_coupling
[REQUIRES_PIPELINE] control_nets_away_from_sw -> route_grader keepout
[TODO]              thermal_copper          ampacity + copper-area
```

`pgnd_plane_stitch` PASSes (38 layer-spanning ground vias) — plane stitching is
present. The `under_ic_via_field` result shows the value of the **pad-polygon**
upgrade: the first cut (a 3 mm radius around the IC) reported a hard FAIL; the
polygon version finds the package's **largest GND pad is only 0.55 mm²** — the RWL
has *no exposed thermal pad* — so it reports **PARTIAL ("via field N/A")** rather
than failing a board for missing copper its package can't host. On a part *with* an
exposed pad (e.g. BQ's WQFN), the same handler does the real test: count GND vias
whose centre lies inside the grown thermal-pad polygon.

## Pad-polygon test — how it works (`pad_world_poly` + `point_in_poly`)

Parse each `(pad)` record (number, shape, local `(at px py [rot])`, `(size)`, net).
Build the pad's 4-corner outline in the footprint-local frame, then transform to
world: rotate by the pad's own rot, offset to the pad centre, **x-mirror if the
footprint is on B.Cu**, rotate by the footprint rot, translate to the placement.
Rotation uses the **y-down R(−deg)** convention (KiCad's frame) — the `+deg` form
y-mirrors 90°/270° parts (~6.6 mm on a SOIC-8). The exposed pad is selected as the
largest-area ground pad; if it's below ~1.5 mm² the part has no EP and the check
degrades to PARTIAL (courtyard diagnostic) instead of FAIL.

Geometry verified (synthetic self-test, all OK): axis-aligned point-in-polygon with
the grow margin; a 90° rotation landing local (1,0) at world (100,99); a B.Cu pad
mirroring (1,0) to (99,100).

## End-to-end on a freshly emitted BQ25622 board

`run_bq_end_to_end.py` emits the **genuine** BQ25622 board (real WQFN-HR-18, recipe
+ unconstrained baseline) via `build_project`, renders it
(`bq_board/bq25622_recipe_board.png`), and grades it **with build context** so the
pipeline handlers call the real graders. (PCB-only path: `build_sch` is stubbed —
it only supplies a sheet UUID — so no KiCad stock symbol libs are needed.)

Graded against the **datasheet-faithful `bq25622_golden`** board (the driver was
re-pointed to it — the default `bq25622` is the non-faithful In2+B stack):

```
[FAIL]              connectivity          21 unconnected / 3 errors — DEMO BOARD IS UNROUTED (placement+vias only)
[PASS]              hot_loop_input        Σ mounting-loop L 7.04 nH vs 26.39 nH baseline = -73.3%  (grade_recipe_compliance + compare_grades)
[PASS]              plane_stack           PGND on In1.Cu + B.Cu, SW on In2.Cu — datasheet-faithful stack (E1)
[PASS]              plane_stitch_pgnd     7 layer-spanning GND vias
[PASS]              layer_count           4
[FAIL]              under_ic_via_field    0 GND vias under U1 courtyard (no exposed pad; needs >=9) — the E2 gap
[FAIL]              per_cap_return_vias   1 GND via/cap on C1..C7 (needs >=2) — the E4 gap
[PARTIAL]           i2c_away_from_sw      unrouted — needs a routed board
[PARTIAL]           ref_continuity        unrouted — needs a routed board
[TODO]              sw_inner_drop         via-tie + top-island area
[REQUIRES_PIPELINE] btst_backside         (board-only check; promote to a board-only handler)
```

> **Correction applied (review fix 1):** the earlier table read `plane_stack PGND
> In2+B` against the *default* recipe — an off-by-one layer mapping (In3 doesn't
> exist on a 4-layer KiCad stack). The rubric + runner now use the datasheet's
> actual stack — **PGND on In1.Cu** ("Internal Layer 2") + B.Cu, SW on In2.Cu, no
> SYS flood — matching `evm_measured_findings` and phase17 E1. `connectivity` now
> runs (kicad-cli is present) and correctly FAILs because the demo board is
> placement+vias, not routed.

This is the whole thesis on one board: the recipe **passes** the placement/loop
metrics (73% loop-inductance cut is real, from the actual grader) while the
**strategic via copper is measurably absent** — no under-IC field, one via per cap
instead of several. Exactly the E2/E4 work, now a red test on a board the pipeline
just emitted. The render shows it directly: one red GND via per cap, none under U1.

A format note surfaced here too: the emitter writes the **numeric** net form
(`(net 11)` + a `(net 11 "GND")` table); the routed fixtures use the **name** form
(`(net "GND")`). The parser now resolves both (`_net_resolver`) — without it, GND
vias read as net `"11"` and every via-stitch check silently saw zero.

## What's implemented vs delegated

- **Implemented (board-only):** connectivity (shells `kicad-cli pcb drc` when present),
  `layer_count`, pour/plane presence, `under_ic_via_field` / `thermal_pad_stitch`
  (ground vias within R of the IC), `per_cap_return_vias` (ground vias per C*),
  `pgnd_plane_stitch` (layer-spanning ground-via count).
- **REQUIRES_PIPELINE:** checks whose oracle is an existing grader needing a
  `BoundRecipe` + circuit (`pour_grader`, `coupling_grader`, `route_grader`,
  `grade_recipe_compliance`). The runner names the exact call. Wiring these is the
  next step: pass the build context in and replace the stub.
- **TODO:** the genuinely new oracles (ampacity width, SW via-tie, hot-loop topology
  lint) — the schema-gap work from the concrete addendum.

## Notes / honest limits

- Parser handles the **name-based** net form `(net "GND")` (KiCad 9/10 routed
  fixtures), which the in-tree `_parse_vias_by_net` regex (expecting `(net N "name")`)
  does **not** — see the CLAUDE.md format-version gotcha.
- `under_ic_via_field` uses IC-center + 3 mm radius (approximate; a pad-polygon
  point-in-shape test is the precise version). Gate is meant to be DC return R —
  pending Gerber/anchor — with count as the diagnostic shown here.
- To wire into the package, this moves to
  `kicad_mcp/authoring/recipes/ground_truth_runner.py` and the REQUIRES_PIPELINE
  handlers take the same `(bound, circuit, pcb_text)` the other graders already use.
