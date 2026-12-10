# Arm E — stickhub_root_blk4 (7 × USB port connector + 2 TVS each)

## Final result
- **Parity:** exact — 16/16 partitions matched, 0 extra.
- **ERC:** 0 errors (`erc_errors: {}`).
- **layer2:** 21/21 draw entries engaged (7 `place` + 14 chains), 0 declined, 0 fell back to generic.
- Build time is about 11 s per build.

## The circuit
There are seven identical downstream-port blocks, J2–J8 (values USB1–USB7). Each is a 4-pin JST-SH with a mounting pin:
- pin 1 is +5V;
- pin 2 is D−, with a TVS to GND (odd D);
- pin 3 is D+, with a TVS to GND (even D);
- pin 4 and MP are GND.

## How the layout is expressed
Everything lives in the spec's `draw` list. The only per-part change is `"role": "filter"` on the 14 TVS diodes, a hidden property that keeps the decoupler clean-up away from them.
- **Connectors (7 `place` entries):**
  - Two columns: USB1–4 on the left and USB5–7 on the right, reading top-to-bottom and then left-to-right.
  - J2 is placed `relative_to: sheet, side: left`. J3/J4/J5 are each `below` the previous one, with gap 12.7 and `align pin:Jn.1=Jn+1.1`, so the pin columns line up.
  - J6 is `right` of J2 (gap 38.1, pin-1 rows aligned), and J7/J8 are stacked under J6 the same way.
  - The connectors keep their native orientation, pins facing left. The downstream ports sit on the right edge of each block, and the D+/D− lines come in from the left, where the hub lives on another sheet. That gives left-to-right flow toward the external ports.
- **TVS diodes (14 chains, all with `captions: true`):**
  - The D+ chain is `anchor Jn.3 → gap 7.62 → shunt_down D(even)`.
  - The D− chain is `anchor Jn.2 → gap 20.32 → shunt_down D(odd)`.
  - The D− diode sits further out than the D+ one, so its drop never crosses the D+ wire (pin 2 is the upper row). Every diode hangs down to a GND glyph.
  - `captions` puts each diode's ref and value on its outward (left) side, so the two TVS captions no longer interleave.
- +5V glyphs point up at pin 1. GND glyphs point down at pin 4, at MP and under every diode.

## Where the tools did not do what the spec said, or could not express it
1. **Net names cannot be shown on a fully wired net.** Both D+/D− nets have two members, and a chain that wires the TVS claims the whole net. `label` steps were silently dropped, both as a trailing `label` and inside a `branch`. The result was a dangling wire stub with no name on it (v1, v2). As a result, the final sheet shows no `UnD+`/`UnD−` names. The only way to get a name is to leave the diode unwired, which turns the block into label soup. I chose the wires.
2. **Reference field ignores `mirror`.** My first layout mirrored the connectors (`mirror: y`) so the pins faced right. The serializer's Reference/Value offsets (`property_offsets(rotation, body_bbox)`) do not account for the mirror, so `J2` landed on the pin side, over the pin-3 number, on all 7 connectors. `rotation: 180` + `mirror: x` gave byte-identical output. I fixed it by not mirroring and flipping the flow direction instead, which also turned out to be the better drawing.
3. **Tighter row spacing made the router re-draw the diode GNDs.** With 10.16 between rows, several diode GND pins were no longer given a glyph each. They were wired sideways to a shared GND glyph that carries a PWR_FLAG, which looks worse. I went back to a 12.7 gap.
4. With `captions` off, the serializer put D(even)'s value between the two diodes, next to the other diode's caption, and it read ambiguously. `captions: true` fixed it.
5. The tool added PWR_FLAGs to +5V and GND on J2 only. That is ERC-driven, not my choice, but it is harmless.

## Iterations
9 builds: v1 mirrored, then + branch labels, then no stubs, then rot180/mirror-x, then unmirrored, then column order, then + captions (final), then tight rows (rejected), then a final rebuild of v7.

## Honest assessment
For this sheet the grammar was enough, and the mechanics were reliable. Nothing declined, parity was exact on every build, and ERC was clean on every build. This circuit is a best case: seven copies of one tiny block with no ICs, which a two-column grid of `place` entries plus one pair of `shunt_down` chains per block expresses completely. The resulting sheet is regular and readable:
- supplies up, grounds down;
- no crossings, no overlapping text;
- each TVS sits right on the line it protects.

The two real weaknesses are both tool-side:
- There is no way to name a net the pose fully wires. The D+/D− lines, which lead to the hub on another sheet, go unnamed, and a reviewer would want those names.
- The Reference/Value placement is mirror-blind, which forced the orientation choice.

The cost was low: about 9 builds of about 11 s each. Most of the time went into diagnosing those two tool behaviours rather than into the layout itself.
