# stickhub_root_blk1 — arm E notes

## Final parity and ERC

- Netlist parity: **matched 3 / total 3, extra 0** (exact).
- ERC errors: **none** (`erc_errors: {}`), including no `pin_not_driven` — the
  engine put a `PWR_FLAG` on the first member of each of the three rails.
- `layer2`: all nine `user_pose` entries **engaged**, `fell_back_to_generic: []`.
- Build time ~1.6 s.

## The circuit

Nine identical 0.1 uF `RobotProtos:Csmall` decoupling capacitors and nothing
else: C5–C10 on `+3.3V`, C11–C13 on `+1V8`, every pin 2 on `GND`. The symbol is
body-centred with pin 1 up / pin 2 down at rotation 0, so no `drop_mm` /
`mirror` games were needed.

## How the layout was expressed

The whole layout is nine `place` entries; there are no chains, because a chain
needs a horizontal anchor pin and every pin on this sheet is vertical (and
there is no host part to hang a chain off anyway).

- `C5` — `relative_to: "sheet"`, `side: "left"`, `rotation: 0` (the row's origin).
- `C6..C10` — each `right` of its predecessor, `gap_mm: 8.89` (ink-box gap →
  12.7 mm pitch), `align: "pin:<prev>.1=<this>.1"` so every rail pin sits on
  one row.
- `C11` — `right` of `C10` with `gap_mm: 20.32`, same alignment: a visible
  break separating the +1V8 bank from the +3.3V bank.
- `C12, C13` — `right` of their predecessor at the 8.89 gap.
- Every entry carries `override: true`: the stock `decoupler` recognizer fires
  on every cap (one template per part), and without `override` each `place`
  would have been declined by the #1205 gate.
- Every part also carries `"role": "filter"` (hidden property, parity
  unaffected) to keep the decoupling-cap clean-up pass from re-spacing the row.

Result: one row, rails up (per-pin `+3V3` / `+1V8` glyphs), ground down
(per-pin GND glyphs), signal flow is not applicable, the two supply banks are
recognisable blocks, no overlapping text, no misleading connectivity.

## Where the tools did NOT do what the spec said

- Nothing declined and nothing drifted: all nine poses engaged, positions in
  the file are exactly the 12.7 mm / 22.86 mm pitches requested, rotation 0.
- Things the engine decided that the vocabulary cannot express:
  - the rails are drawn as per-pin power glyphs rather than a shared bus wire
    (a chain could have drawn a bus, but chains cannot anchor on a vertical
    pin, so a wired rail is not expressible for a cap-only sheet);
  - the `PWR_FLAG` for each rail is attached with a 5.08 mm horizontal stub
    wire to C10 (+3.3V and GND) and C11 (+1V8) — the first node of each net in
    the spec. That is ERC-required and not controllable from the spec;
  - the serializer moved C10's captions (`0.1uF` to the upper-left of the
    body, `C10` to the right) to clear the flag stubs. Still legible.
- The automatic placer with no `draw` (kept in `baseline/` for comparison)
  scattered the nine caps over the sheet in no order; the `place` list is
  what produced the row.

## Build iterations

3 builds in total:

1. `baseline/` — the spec with no `draw`, to see what the engine does on its own
   (scattered caps, one `decoupler` template per part).
2. Nine `place` entries at 7.62 mm gap + `override` + `role: filter` — all
   engaged, parity exact, ERC clean; the C9/C10 power glyph text and the
   PWR_FLAG stub were touching.
3. Same with 8.89 mm gap (12.7 mm pitch) — final.

## Honest assessment

This fixture is the easy end of the experiment: a bank of identical decoupling
capacitors with no signal flow, so "layout" reduces to choosing a row pitch and
a group break. The `place` vocabulary expressed that directly and the engine
honoured it to the millimetre, parity-exact and ERC-clean, in under two
seconds per build. The output looks like what an engineer draws for a
decoupling bank. Its weaknesses are the tool's, not the pose's: the three
`PWR_FLAG` stubs are visual noise on C10/C11 that a human would have hidden on
a power sheet, and the rails are glyph-per-pin rather than a drawn bus, which
the grammar cannot ask for on a sheet with only vertical pins. The one real
lesson for the arm is that `place` without `override: true` silently loses to
the per-cap `decoupler` recognizer, so every placed decoupler needs both
`override` and `role: filter` to survive the pipeline.
