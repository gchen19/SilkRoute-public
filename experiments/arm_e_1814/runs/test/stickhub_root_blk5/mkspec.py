"""Write the draw list into the spec copy (layout decisions live here)."""
import json, sys, argparse
ap = argparse.ArgumentParser()
ap.add_argument("--pitch", type=float, default=7.62)   # gap between LED ink boxes (rows)
ap.add_argument("--rgap", type=float, default=6.35)    # gap between Rn and Dn ink boxes
ap.add_argument("--rrot", type=int, default=270)       # resistor rotation (pin 1 must face the LED)
ap.add_argument("--rmirror", default=None)             # optional mirror on the resistor
ap.add_argument("--lc", choices=["labels", "bus"], default="labels")
ap.add_argument("--busgap", type=float, default=5.08)
a = ap.parse_args()
src = "stickhub_root_blk5.spec.json"
s = json.load(open(src))
leds = ["D15","D16","D17","D18","D19","D20","D21"]
res  = ["R7","R8","R9","R10","R11","R12","R13"]
draw = []
# 7 identical channels stacked as rows, D15 on top:  LEDn --[Rn]-- Dn.RK ; LC common on the right.
for i, d in enumerate(leds):
    if i > 0:
        draw.append({"place": d, "relative_to": leds[i-1], "side": "below",
                     "gap_mm": a.pitch, "align": f"pin:{leds[i-1]}.RK={d}.RK"})
for d, r in zip(leds, res):
    # resistor lies on the RK row, pin 1 toward the LED; its pin 2 is the LEDn label (router-named)
    draw.append({"place": r, "relative_to": d, "side": "left", "gap_mm": a.rgap,
                 "align": f"pin:{d}.RK={r}.1", "rotation": a.rrot, **({"mirror": a.rmirror} if a.rmirror else {})})
if a.lc == "bus":
    # LC as a vertical bus down the right-hand side, RA to RA
    for i in range(len(leds) - 1):
        draw.append({"anchor": f"{leds[i]}.RA", "override": True,
                     "chain": [{"gap_mm": a.busgap}, {"to": f"{leds[i+1]}.RA"}]})
s["draw"] = draw
for p in s["parts"]:
    if p["ref"] in res:
        p["role"] = "filter"   # keep the decap clean-up from re-spacing the resistors
json.dump(s, open(src, "w"), indent=1)
print(json.dumps(draw))
