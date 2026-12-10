"""#2108 — blind pairs from two trees of rendered drawings (the per-PR judge pass).

usage: compose_pairs.py <out_dir> --modality schematic|pcb [--controls K] [--seed N] [--batch 22]
                        NAME_A=<dir> NAME_B=<dir>

Each dir holds <fixture>.png. Every fixture present in both becomes one pair with a seeded random side
(so a judge cannot learn "left is the new one"), plus K pixel-identical controls (#2108: the round-4
jittered controls were counted as judge errors when a judge noticed the 2.5 % shrink; identical sides
make any preference a position bias or a confabulation, nothing else). Writes batchN/<pid>.png, the
side-swapped <pid>_m.png and manifest.json in judge_api.py's layout, and <out>/key.json — the sealed
side assignment, which no judge (and no runner) reads; unseal it with judge_report.py.

--modality pcb (#2540): every side image must be a pcb_stimulus.py panel stack (evaluate.py's
_eval/pcb_stack.png). Anything else — the bare composite rounds 5-7 sent — is refused, because
judge_pcb.md describes the stack. Each pair PNG records both sides' panel lists.

--controls K is capped at the fixture count (one control per fixture, one arm each). With
--controls-both-arms the shortfall is drawn from the (fixture, arm) sides not used yet, so a
two-fixture set can carry four controls; off by default so earlier seeds reproduce their keys.
"""
import argparse
import json
import os
import random
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from compose import pair_image  # noqa: E402
import pcb_stimulus  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("out")
    ap.add_argument("--modality", required=True, choices=("schematic", "pcb"))
    ap.add_argument("--controls", type=int, default=4)
    ap.add_argument("--controls-both-arms", action="store_true",
                    help="when K exceeds the fixture count, also use each fixture's other arm as a control")
    ap.add_argument("--seed", type=int, default=2108)
    ap.add_argument("--batch", type=int, default=22, help="pairs per batch dir")
    ap.add_argument("arms", nargs=2, metavar="NAME=DIR")
    a = ap.parse_args(argv)
    from PIL import Image

    arms = dict(s.split("=", 1) for s in a.arms)
    (na, da), (nb, db) = arms.items()
    sa, sb = set(p.stem for p in Path(da).glob("*.png")), set(p.stem for p in Path(db).glob("*.png"))
    common = sorted(sa & sb)
    # #2436: a stem on one side only is not an error, it is a finding — for a hierarchical set it
    # means the partition changed (a page the planner no longer emits, or a new one), which is not a
    # legibility pair (RESULTS_MULTISHEET_2389.md, protocol step 2). Say so rather than drop it silently.
    for name, only in ((na, sorted(sa - sb)), (nb, sorted(sb - sa))):
        if only:
            print(f"unpaired, only in {name}: {' '.join(only)}")
    if not common:
        raise SystemExit(f"no fixture rendered in both {da} and {db}")
    rng = random.Random(a.seed)
    items = [(f, na, nb) for f in common]
    for f in rng.sample(common, min(a.controls, len(common))):
        arm = rng.choice((na, nb))
        items.append((f, arm, arm))
    n_controls = min(a.controls, len(common))
    if a.controls_both_arms and a.controls > len(common):   # the (fixture, arm) sides not used yet, seeded
        used = {(f, x) for f, x, y in items if x == y}
        spare = [(f, arm) for f in common for arm in (na, nb) if (f, arm) not in used]
        for f, arm in rng.sample(spare, min(a.controls - len(common), len(spare))):
            items.append((f, arm, arm))
            n_controls += 1
    rng.shuffle(items)

    key, n = {}, 0
    for i in range(0, len(items), a.batch):
        bi = i // a.batch + 1
        bdir = Path(a.out, f"batch{bi}")
        bdir.mkdir(parents=True, exist_ok=True)
        manifest = {}
        for f, x, y in items[i:i + a.batch]:
            n += 1
            pid = f"b{bi}_pair_{n:02d}"
            left, right = (x, y) if rng.random() < 0.5 else (y, x)
            L = Image.open(Path(arms[left], f"{f}.png")).convert("RGB")
            R = L.copy() if left == right else Image.open(Path(arms[right], f"{f}.png")).convert("RGB")
            if a.modality == "pcb":
                ml, mr = (pcb_stimulus.require_stack(Path(arms[s], f"{f}.png")) for s in (left, right))
                pcb_stimulus.save_png(pair_image(L, R, True), bdir / f"{pid}.png", pcb_stimulus.pair_meta(ml, mr))
                pcb_stimulus.save_png(pair_image(R, L, True), bdir / f"{pid}_m.png", pcb_stimulus.pair_meta(mr, ml))
            else:
                pair_image(L, R, False).save(bdir / f"{pid}.png")
                pair_image(R, L, False).save(bdir / f"{pid}_m.png")
            manifest[pid] = a.modality
            key[pid] = {"batch": bi, "fixture": f, "modality": a.modality, "left": left, "right": right,
                        "control": left == right}
        (bdir / "manifest.json").write_text(json.dumps(manifest, indent=1))
    Path(a.out, "key.json").write_text(json.dumps(key, indent=1))
    print(f"{len(common)} fixtures -> {len(items)} pairs ({n_controls} identical controls) in "
          f"{(len(items) + a.batch - 1) // a.batch} batches -> {a.out}")


if __name__ == "__main__":
    main()
