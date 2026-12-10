# sch_gd ledger close-out kickoff — #815's last 6 entries, 4 undeclared selection reds, and the two guards that keep it at zero

Epic #815 went **50 → 6** `STATIC_DESELECT` entries and the first
`GATE_TRAIN_NO_DESELECT=1` run since the epic opened has been executed. What is
left is not "more of the same": every remaining entry is a **selector-affecting
product change**, and two of them cannot be worked in parallel. This kickoff
exists because getting that ordering wrong costs ~7 h per mistake.

## Where we are (measured — do not re-derive)

`main@ff2af710`. `STATIC_DESELECT` **6**, `FLAKY_DESELECT` **0**, dynamic **0**.

**First unscoped gate train** (`main@29fe2a9b`, ~4.5 h wall):

| group | result |
|---|---|
| `main` | 984 passed, **1 failed** — only the declared #692 entry |
| `floor` | **66 passed** (a file that was in NO tier before #786) |
| `scaffold` | 246 passed |
| `registry` | **8 failed** / 100 passed (3 h 44 m) |

All 8 registry reds attributed by controlled bisect: 4 caused by #919 (reverted
in #924), 1 is #905's netlist floor working (#925), 3 pre-existing (#927).

**🚨 The ledger does not cover the selection-golden gate.** Corpus-wide
`test_selection_golden_slow` on clean `main@2c7d05c9` (08-09, 3 h 28 m):
**4 failed / 96 passed** — `bjt_current_mirror`, `opamp_differentiator`,
`signal_chain_3block`, `tps59124`. **None of those four node ids is in
`ci_deselect.py`**: the six entries declare `test_registry_selects_recorded_combo`
(×5) and `test_emit_golden_fast[bjt_current_mirror]`, a different gate. So the
epic's "no live entries **and** a green unscoped run" is 6 declared **plus 4
undeclared**. ⚠ #306's July list (6 selection goldens) is **stale** — the
measurement above is current and authoritative.

## Lane ordering, and why it is not negotiable

**#692 and #897 both move the SELECTOR.** Each needs its own paired corpus
`test_selection_golden_slow` sweep (~3.5 h per arm, measured twice). Run them
concurrently and neither result is attributable. **Serialize them.**

## Lane A (do first, ~1 h) — declare the 4 selection-golden reds

Pure honesty work, unblocks trustworthy measurement for every other lane. Add the
four `test_selection_golden_slow[...]` node ids with the diagnosis already written
on #925/#927/#692. An undeclared red is strictly worse than a declared one — it is
the same failure mode as #786 (a file in no tier) and #876/#904 (selectors mapping
to zero tests).

⚠ Do **not** simply mirror the registry entries: a fixture can be red on the
registry lock and green on the selection golden, and vice versa. Declare what the
08-09 sweep measured.

## Lane B (primary product lane, ~8 h) — #692, and #927's `signal_chain_3block` with it

Root cause is settled and on #692; **do not re-derive it**. The guard in
`glue._run_once` scores with the default pin-text model, which posits a pin-name
label for every pin including symbols that draw none (`Device:R`, `Device:Q_NPN`),
so it reverts a strict improvement on evidence absent from the shipped sheet.
`bjt_current_mirror.canon.sch` **already holds the good sheet** — fixing the guard
makes the emit match it, needing no regen for that fixture.

The blocker is blast radius, measured both ways:

| patch | selection goldens |
|---|---|
| clean main | 4 failed |
| broad `faithful_pin_text=True` | 8 failed — bjt fixed, **5 broken** |
| narrow `drop_hidden_pin_names=True` | **3 broken** (`bus_with_third_consumer`, `i2c_bidir_ports`, `usb_front_end_c`) |

**Start from the narrow patch, preserved on #692** (`boundary_score.py` +15,
`glue.py` +21). The job is the three reviewed regens: `combo.json` **and**
`canon.sch`, via the **selection** path, with a render per fixture, judged on the
render and the partition — never the lex. `signal_chain_3block` moves under this
change too, so it belongs here rather than in a separate lane.

Exit: corpus `test_selection_golden_slow` ≤ the Lane-A baseline, no new registry
reds, renders attached.

## Lane C (after B lands, ~6 h) — #897's carrier census, then re-land #919

The rung is correct about `opamp_differentiator` (combo lock passes in 4.9 s, no
golden moves). It was reverted because its blast radius was never censused and it
broke four fixtures. **The census instrument is the train's `registry` group**, and
there is now a baseline to diff against. The lane found **27
`annotation_over_annotation` carriers in 85 fixtures** before being interrupted at
89/100 — finish that enumeration, get an accept/decline verdict per carrier, then
re-land with the movers regenerated or the rung narrowed.

## Lane D (coordinate first) — #925 `lmr33630`

#905's netlist floor **correctly refuses** the recorded `pin_anchor` pick: the
committed combo golden encodes a **netlist-breaking** pick, same class as
`tlv70033` (which shipped R1.1 disconnected while beating its golden in both
lenses, ERC silent — a one-pin labelled net is not an ERC error).

⚠ **`lmr33630` is #710 criterion 2's fixture and PRs #911/#921 landed there.**
Coordinate with `design/sch_gd_default_engine_kickoff_2026-08-12.md` before
regenerating. Decide on the **partition**, not the lex.

## Lane E (independent, small) — #863 `ltm4644`

Second train to catch it; production picks `{}` where the golden expects a combo.
No dependency on B/C/D.

## Not in this kickoff (owned elsewhere — do not duplicate)

- **#930** (canon regenerated without combo) — Lane B of
  `design/ci_nightly_lanes_kickoff_2026-08-12.md`.
- **#810 / #931 / #871** — same kickoff.
- **#710 criterion work** — `design/sch_gd_default_engine_kickoff_2026-08-12.md`.
- **openEMS** — `design/openems_*_kickoff_*.md`.

## The two guards worth building (prevention, not cleanup)

1. **`check_emit_golden` should refuse to write `canon.sch` when the fixture's
   auto-select pick differs from its recorded combo.** Both gates read the *same*
   `<fx>.canon.sch` — `check_emit_golden` compares `emit_fixed(recorded)`, and
   `check_selection_golden` compares `emit_auto()`. A fast-path regen therefore
   writes a file the slow gate rejects: green fast gate, red slow gate, from one
   regen. **This has now bitten twice** — me on #692 and another session on #930.
   A comment is not enough.
2. **A `test_selection_golden_slow` entry belongs in the ledger whenever its
   registry sibling is declared** — or at minimum a meta-test asserting the two
   gates' declared sets are reconciled. The 4 undeclared reds in Lane A exist
   because nothing enforces that.

## Reusable infra (validated this arc)

- **Attribution is cheap: bisect SELECTION, not the file.** Check the suspect at
  the commit *before* the change; seconds per fixture. Used to attribute all 8
  registry reds and both #692 patches.
- **Paired two-worktree A/B** — clean main in one worktree, patch in another, cold
  process per fixture. ⚠ **Never `git stash`/`pop` for the arms**: it silently left
  the patch stashed and nearly measured the wrong tree.
- **Verify a PR without the runner**: fetch `refs/pull/<N>/head`, `git worktree add
  --detach`, `git merge origin/main`, then run with *another tree's* venv (`python
  -m pytest` puts cwd on `sys.path[0]`, which beats the editable finder). Confirm
  `kicad_mcp.__file__` resolves into the checkout you meant.
- **Check a PR's merged ledger before merging**: `git merge-tree --write-tree
  origin/main pr/<N>` then `ast.parse` the resulting `ci_deselect.py`. A branch cut
  from old main reports a stale count.
- Corpus `test_selection_golden_slow` ≈ **3.5 h**; the `registry` group ≈ **3 h 44 m**.

## Traps (each cost real time this arc)

- 🚨 **`test_emit_golden_fast` is blind to selection drift.** It passed **102/102**
  with a patch that broke five selection goldens — it runs the *fixed-combo* path.
  #742's lesson restated. Any lever/guard change must use
  `test_selection_golden_slow`.
- 🚨 **Do not merge a lever change ahead of the train that measures it.** #919
  cleared one entry and cost four undeclared reds. When that happens, **revert
  rather than regenerate** — #742 established that a regenerated combo golden makes
  `canon.sch` self-consistent and hides the defect.
- 🚨 **#903: the macOS runner returns phantom failures** in four distinct shapes
  (dropped mid-job with `conclusion=null` + `BlobNotFound` on `/logs`; failed at
  `Set up job`; `Run affected tests => cancelled`; `busy=true` held 46 min). All
  report as an ordinary `failure`, and all three boxes share `silkroute-ci`, so it
  poisons the shared pool. `lint` (12 s) is what gets handed to whichever box is
  free, so **a red `lint` is less trustworthy than a red `test`**. Triage first:

      gh api repos/gchen19/SilkRoute/actions/jobs/<id> \
        --jq '"runner=\(.runner_name)", (.steps[]|"\(.name) => \(.conclusion)")'

- ⚠ **A lex win can be a Goodhart.** `tlv70033` scored better in *both* lenses
  while stranding R1 with no drawn wire. `bias_string` scored +1 cosmetic while the
  render showed `CMP_OUT` un-piled from U1's body — the render said *better*.
  Render before believing either direction.
- ⚠ **#896: `golden.emit_fixed` poisons the shared run cache** — a fixture reads
  one lex cold and another after any prior emit in the same process. Measure cold
  or on a deepcopy; it made one measurement pass mislabel two fixtures.
- ⚠ `#901` is **closed and green on main** (8 passed, 1 skipped at `f128770e`).
  If a PR's smoke is red today, suspect #903 before this.
