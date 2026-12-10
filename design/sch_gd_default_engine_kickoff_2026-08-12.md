# Making `engine="sch_gd"` the default — next-session kickoff (2026-08-12)

Epic **#710**. Supersedes `design/sch_gd_default_engine_kickoff_2026-08-04.md`.
That doc's Lanes 1–2 (criterion 2) are **DONE AND MERGED** — do not redo them:

    PR #911  #845 lmr33630 VIN split (label-provenance fix)   merged 08-13
    PR #921  #915 tps59124 TRIP1∪GND merge (sibling pitch)    merged 08-09

⚠ **Anchored at `main@c4d8dc94`.** Re-anchor before quoting any measurement.
⚠ **Out of scope:** #827–#832 (Layer-1 placement determinism) remains another
agent's lane (WIP PR #860). Do not pick those up.

## What moved since 08-04

* **Criterion 2's two recorded reds are FIXED on main.** Both fixes trade a
  wrong netlist for named visible defects: lmr33630 and tps59124 are now
  entries in `KNOWN_LETHAL_CARRIERS` (→ #877, #920). In BOTH cases the old
  "clean" floor score was riding on the electrical defect.
* The #815 ledger lane drove `ci_deselect` 38→6 and moved emit frames under
  everyone's feet (#877's crossing was diag-frame-only when PR #911 was cut;
  the serialize changes surfaced it in the SHIP frame mid-review — CI caught
  it). **Frame-location claims do not survive a rebase; re-measure them.**
* #862 fixed (pytest-xdist is a real `[dev]` dep) — worktree venvs can run the
  train's `main` group again.
* New debt filed against the criterion-2 merges: **#930** (registry combo
  locks broken by canon-only re-records), **#925** (lmr33630's recorded combo
  encodes a netlist-breaking `pin_anchor` pick the #905 netlist floor now
  refuses). Both are THIS epic's to clear.
* A key detector blind spot is now on record (#920): **coincident cross-part
  pin tips score (0,0) in every visual frame** — only the netlist gates see
  them.

## Flip criteria — measured state

**1. Full gate train, `GATE_TRAIN_NO_DESELECT=1` — NOT run** across
#911/#921/the #815-lane merges. Last full train: 2026-08-04 (1278/35). The
single biggest missing gate. See Lane 3.

**2. Netlist equivalence, production frame — the two RECORDED reds are fixed;
the corpus-wide claim is still unmeasured.** The epic's text says "all 99
fixtures, BOTH emit frames"; the slow autoselect tier over the full fixture
list has never completed in one accounted run. See Lane 4.

**3. solar_charger under sch_gd — CLEAR (PR #805), unchanged.** Standing
caveats: #791 (`build_project` KeyError 'RVC0020A'), #796 (regression suite
itself never run under sch_gd).

**4. Legacy-vs-sch_gd lex per fixture — NOT DONE.** See Lane 5.

**5. Render + eyeball — per-fix samples exist** (renders/schematic/2026-08-05
lmr33630, 2026-08-06 tps59124); the corpus-wide sample is owed at flip time.

**6. Legacy stays selectable — no work needed.**

## Ranked lanes

### Lane 0 — #901: the mis-anchored control red poisoning every PR ⭐ QUICK WIN

`test_rescue_body_overlap::test_lever_a_clears_power_glyph_on_body` fails on
main (#855 left its control mis-anchored: "lever did not clear
power_glyph_on_body: 3->1") and is in NO deselect list, so **every innocent
PR's smoke lane reds on it** — it accounts for failures on open PRs #917,
#913, #912 (see the PR triage below). Fix or declare it FIRST; it is cheap and
unblocks PR hygiene box-wide.

### Lane 1 — #930: re-record the combo locks #915 left behind ⭐ START HERE

PR #921 re-recorded three `.canon.sch` goldens but **zero** `.combo.json`
locks. The pitch change altered SELECTION on two fixtures, so the registry
shard went 5→7 failed, both new reds undeclared:

    test_registry_selects_recorded_combo[bus_with_third_consumer]
    test_registry_selects_recorded_combo[i2c_bidir_ports]

Re-record the combos **from the registry gate** (`check_selection_golden` /
`select_combo`), never from a sweep's rows, and re-record canon+combo
**TOGETHER** — the lesson of this bug is that they are one artifact recorded
in two files. ⚠ `<fx>.combo.json` is the POST-rescue combo. ⚠ The registry
selector sweep is the expensive path — budget minutes-to-hours per fixture,
run cold, one process per measurement ([[measure_cold_process_per_budget_level]]).
⚠ `-m slow` / the slow-marker override: `pytest test_sch_gd_registry.py`
silently deselects the real locks — read the deselect count.

### Lane 2 — #925: lmr33630's combo golden is a netlist-breaking pick

The #905 netlist floor in `Lever.accept` now REFUSES `pin_anchor` on lmr33630
(adopting it measurably changes the partition), so production selects
`{connection_aware_orient}` while the committed combo records
`{connection_aware_orient, pin_anchor}` — an undeclared registry red, and the
emit golden may be recorded at a combo production can no longer reach (the
#826/#863 frame class). Repair coherently:

1. Re-record lmr33630's combo from the registry gate (expect the floor-pruned
   pick), then its canon at THAT combo, in the same change.
2. Re-measure the #877 carrier at the new combo — the ship-frame
   inter_net_wire_crossing was measured at the OLD combo; the entry's lex and
   even its presence may change. Update `KNOWN_LETHAL_CARRIERS` text with the
   re-measurement, keep the netlist gates green in BOTH frames.
3. If the floor-refused pick means the golden emit differs from production's,
   confirm `test_emit_golden_fast[lmr33630]` still tests the SHIPPED artifact
   (never score `canon.sch`; the gate must run production's frame).

### Lane 3 — criterion 1: the full gate train over everything that merged

`kicad_mcp/scripts/sch_gd_gate_train.sh` full tier, `GATE_TRAIN_NO_DESELECT=1`,
from a DEDICATED worktree ([[gate_train_run_in_own_worktree]]). Since #874,
`pip install -e ".[dev]"` gives a working xdist — still verify
`python -c "import xdist"` before launch, pin `PYTEST=` (#788; PR #875 is
open to make that failure fatal). Reconcile the result against
`.github/ci_deselect.py` computed on origin/main; with the ledger at 6, the
undeclared-red bar is near zero. Registry sets the wall clock (~11 h+); the
Windows/WSL2 lane exists if this box is contended (`gate-train-windows`
skill, `GATE_TRAIN_BASE` mandatory).

⚠ Lanes 1–2 change goldens/combos — land them BEFORE the train or INTO it,
never measure the train across an unmerged half ([[815_ledger_to_zero_20260806]]:
a lever change lands INTO the train, never ahead).

### Lane 4 — criterion 2's corpus-wide tail

One accounted run of the slow production gate over the FULL fixture list,
both frames: `pytest tests/test_netlist_equivalence.py -m slow` (+ the large
fixtures' own file behind `slow`). Read the "N deselected" line; tps65263
alone is ~28 min; the 115-part fixture's autoselect is ~5 h (#801) — decide
explicitly whether the large tier is in-scope for the flip claim or deferred
with a named note in the epic. The nightly slow tier (#810/#813 sharding) may
already cover part of this — check its last green night before paying for a
manual run.

### Lane 5 — criterion 4: the legacy-vs-sch_gd lex table

Script: for each corpus fixture, emit under `engine="legacy"` and
`engine="sch_gd"` (production defaults each), score BOTH with the same
ship-frame `score_schematic`, and emit one table row
(fixture, legacy lex, sch_gd lex, verdict). Publish in the flip PR; the bar
is "no fixture regresses lethal/HARD vs legacy", not gold-parity. This is
embarrassingly parallel and cache-friendly — but only the COLD rows are
honest timings. Deliverable: a committed script + the table, so the flip PR
can regenerate it.

### Lane 6 — carrier + frame debt (each shrinks the floor's named list)

* **#920** — tps59124's stub-through-body: `_place_power_keepout` hard-checks
  the glyph FOOTPRINT against bodies but not the STUB segment; add the
  segment check (blast radius: any fixture whose glyph stub crosses a body —
  measure via the floor + harness).
* **#877** — lmr33630's crossing (re-measure under Lane 2 first).
* **#878** — the legibility floor scores an UNSHIPPED frame on 20 of 33
  fixtures (the third emit frame, again). Fixing the floor's frame may
  reshape several ledger entries at once.
* **#896** — `golden.emit_fixed` poisons the shared run cache
  (read-only-consumers contract violation) — a correctness hazard for every
  same-process measurement above.
* #838 (bypass banks), #806, #770 — quality, not flip-gating.

### Lane 7 — flip mechanics (start only after Lanes 0–4 are green)

* **#707** — per-engine strictness defaults (refuse-by-default on sch_gd's
  lethal families). Ride-along per the epic.
* **#705** — edit-preservation lock contract (still open; #720 native pinning
  is its placement half). ⚠ TWO FRAMES: lock = placer coords, file =
  page-centred ([[705_lock_contract_20260730]]).
* **#709** — legacy experimental flags: **PR #884 is open and green-pending**
  (chore: keep all ten, documented, behind a gate-train group) — merge it
  when green and tick the epic box.
* The flip itself: one default change, byte-identical for explicit-engine
  callers; legacy selectable for ≥1 release.

## Open sch_gd PR triage (as of 2026-08-12, re-anchored runs where noted)

| PR | subject | CI | verdict |
|---|---|---|---|
| **#922** | #734 mcr lever judged on final frame | green, CLEAN; branch refreshed onto current main 08-12 | **MERGE when the refreshed run is green.** Lever-decision change — prefer landing it before/into Lane 3's train, not after the train is cut. |
| **#884** | #709 legacy flags (chore) | re-validating on current main (refreshed 08-12) | **MERGE when green**; ticks an epic ride-along box. |
| **#913** | #217 refine-guard default-ON | smoke red = #901 victim; test job was CANCELED at 98% (infra) | Code may be fine, but its default-ON enrollment was **measured before #911 changed refine on the same paths** — rebase and re-measure the enrollment table, then merge on green. |
| **#917** | #656 ship-frame annotation repair | #901 victim + its own `test_pierce_cleared…[i2c_bidir_ports-2-1]` (assert 1 == 2) | Rebase mandatory: **#921 moved i2c_bidir_ports' layout after this CI ran**, so the pierce-count param is stale either way. Re-justify the count on current main, then merge on green — it directly shrinks the #656 carrier list. |
| **#912** | #806 flip-perturbed pierce de-stub | own PERF401 ratchet regression (+1) + #901 victim + two outage-zombie jobs (4–5 h "fails" from the 08-06 runner outage — rerun, don't debug) | Owner must fix the ratchet finding and rebase; then merge on green. |
| **#860** | #830 consensus snapping | WIP by its own title (+ own I001 ratchet regressions ×2) | **Do NOT merge** — the determinism lane's WIP; needs its verify guard first. |

Cross-cutting: **#901 explains most of the red** on innocent PRs — Lane 0.
The two 4–5 h "failed" jobs on #912 are runner-outage artifacts (the
`silkroute-local` listener held a dead session for 13 days until restarted
2026-08-06; if CI sits queued >30 min, check
`gh api repos/gchen19/SilkRoute/actions/runners` before debugging).

## Traps this arc has paid for (do not re-buy)

- **A kickoff's "landed" is not landed.** #845's fix sat UNCOMMITTED in a
  /tmp scratchpad worktree while the kickoff said "FIXED, landed". Git-verify:
  a branch pointing at the anchor sha has no commits.
- **canon + combo are ONE artifact in two files** — re-recording one without
  the other is how #930 happened.
- **Frames move under rebase.** #877's crossing was diag-only at PR cut,
  ship-frame red by merge time. Re-measure any frame claim after main moves.
- **Coincident pin tips are invisible to every visual detector** — netlist
  gates are the only oracle for the #915 class; (0,0) floors can be RIDING ON
  an electrical defect (#920 proposes the cheap detector).
- **`gh auth` is box-shared state.** Another session switched the active
  account to one that cannot see this repo, twice, mid-operation.
  `gh auth switch --user gchen19` before any gh mutation.
- **Blast-radius scans must run in the tree you ship from** — a combo grep in
  an older checkout missed i2c_bidir_ports because #891 had changed its combo
  on the newer base.
- A `timeout`-backgrounded heredoc loses its output silently — write probe
  scripts to files and background the file invocation.
