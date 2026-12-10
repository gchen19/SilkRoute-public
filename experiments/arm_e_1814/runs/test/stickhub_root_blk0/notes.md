# Arm E — stickhub_root_blk0 (17 parts, XR22417 USB hub)

## Final result
- Build: `build/stickhub_root_blk0.kicad_sch`; render: `build/stickhub_root_blk0.png`; spec: `stickhub_root_blk0.spec.json`
  (the draw list lives in the spec; `draw_final.json` is the same list as a sidecar).
- **Netlist parity: exact, 14/14 matched, 0 extra.**
- **ERC: 0 errors** (not even the expected `pin_not_driven`).
- All 14 draw entries engaged (layer2 `engaged` shows 14 `user_pose` entries, `fell_back_to_generic` is empty). Build time about 7 s, single deterministic pass.

## How the layout is expressed (14 draw entries, plus `role: filter` on C1-C4)
U1 is the fixed reference. Every other part is posed relative to it.
- **USB upstream block (top-left, flow left to right into UP_D-/UP_D+):**
  - `place J1` left of U1 (gap 60.96), `align pin:U1.29=J1.2`, so both data lines run straight across.
  - `place JP1` above J1, rotated 90, aligned on J1.1's column: VBUS goes straight up through the EXTPWR jumper to a VIN label.
  - `place J9` (EXTGND) below J1, rotated 90, pin down to GND.
  - D+: chain `J1.3 → gap 7.62 → shunt_down D23 → to U1.30`. D23 sits near the connector.
  - D-: chain `U1.29 → gap 35.56 → shunt_down D22 (drop_mm 8.89) → to J1.2`. The larger drop sends D22's lead as a wire over the D+ line instead of laying the diode body across it.
- **+5V / VBUS_SENSE:**
  - C1 is a shunt off U1.8, gap 25.4.
  - Chain `U1.41 → C2 (filter cap next to the pin) → gap 10.16 → R2 down to GND + R1 up to +5V` forms the classic divider.
- **+3.3V:**
  - C3 is a shunt off U1.9 (3V3_OUT), gap 20.32.
  - The three pull-ups R5/R4/R3 on TEST1#/TEST3#/EXT_RST# are vertical `shunt_up` legs in a staircase (gaps 12.7/25.4/38.1). Each +3.3V glyph sits on top, and no leg crosses another row's wire.
- **+1V8:** C4 is a shunt off U1.25 (1V8_OUT), gap 20.32.
- **Clock:** `place Y1` left of U1, unrotated, `align pin:U1.23=Y1.3`. XO runs straight, XI loops over the top, and both GND pins point down.
- **REXT:** `U1.27 → shunt_down R6` to GND.
- The downstream ports and LEDs on U1's right side are single-pin nets, so the tool labels them. I did not pose them.

## Where the tools did NOT do what the spec said
1. **Rail nets are never wired.** Every decoupler shunt (C1, C3, C4) and every pull-up far pad came out as a free-standing part with its own +V/GND glyphs. The shunt's wire from the IC pin was replaced by power glyphs. So "decoupling next to the pin" can only be expressed as proximity, not as a drawn connection.
2. **Power-glyph pile-up on U1's VCC33 and VCC18 pins.** Six VCC33 pins sit at a 2.54 mm pitch, and each gets its own +3.3V glyph with rotated text. The texts overlap, and the 3V3_OUT/VCC33(15) pair renders as "+3.3V+3.3V". This happens in every variant, including the no-draw baseline. The pin 9/15 overlap was absent in one intermediate build (v4), but I could not isolate the cause by bisecting four suspects (Y1, divider gap, C3 anchor, C4 gap), so it looks like a side effect of global state in the glyph pass. Nothing in the draw grammar lets me say "bus these rail pins together".
3. **A `label` step on a single-member net drops the label, leaving the pin unconnected (ERC error).** v1 used `J1.1 → series JP1 → label` for VIN. VIN has JP1.2 as its only member, so the chain "wired it completely", the label was dropped, and ERC reported `pin_not_connected`. The fix was to `place` JP1 instead and let the router add the VIN label.
4. **A chain ending in `label` turns the whole net into labels.** In v3 the `U1.30 → D23 → label` chain drew no wire at all. D23, U1.30 and J1.3 each got a "D+" label, one of them on top of pin number 30. So a partly-drawn net is not something I can express.
5. **`captions: true` had no visible effect.** Captions are still placed by the serializer's occupancy search. Values drift to the nearest free space: R2's "100k" lands under its GND lead, and C1's "1uF 10V" sits beside its GND lead. Keeping them next to their parts only worked by spacing the parts about 10-12 mm apart.
6. **Glyph orientation is not controllable.** J1.4 and U1's GND pins (10/24) get sideways GND glyphs, a PWR_FLAG diamond appears on U1.8 and U1.10, and a vertically rotated Y1 (v4) got an upside-down GND glyph on its top ground pin. That last one I fixed by choosing a different Y1 orientation.
7. **The two-parallel-lines topology forces a trade-off.** The TVS on the upper line (D-) cannot reach GND downward without crossing D+. I chose one clean wire crossing (no junction, lead only, via `drop_mm`) over an upside-down GND glyph (v1) or label-breaking a 40 mm run (v3).
8. **No declines.** Every pose engaged, and nothing moved parts I had placed, once C1-C4 had `role: filter` and the decoupler chains had `override: true`.

## Iterations
17 builds in total:
- the no-draw baseline;
- v1-v10;
- four bisect probes (t1-t4) chasing the +3.3V glyph overlap;
- one v4 re-run;
- the final build.

Each build took 4-8 s. None hung.

## Honest assessment
The sheet reads correctly and is far cleaner than the no-draw baseline:
- the USB input sits on the left, flowing into the hub;
- VBUS/jumper goes up and GND goes down;
- the divider and the pull-ups read as textbook shapes;
- the crystal sits right at XTALIN/XTALOUT;
- parity is exact and ERC has 0 errors.

The grammar was enough to put every part where I wanted it, and each iteration was fast.

The weak spots all come from tool mechanics I could not reach through the spec:
- the stacked, overlapping +3.3V/+1V8 glyph texts on U1's supply pins, which is the ugliest thing on the sheet;
- caption placement that drifts values away from their parts;
- decoupling caps that end up as floating parts with glyphs rather than being wired to their pins;
- one deliberate D-/D+ crossing.

About half of my effort went into working around caption and glyph placement rather than layout. A reviewer would find it legible but not polished.
