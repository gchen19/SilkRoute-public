"""Issue-#3157 edge-coupled bandpass fixture — the coupled-line field anchor.

A 3rd-order 0.5 dB Chebyshev parallel-coupled bandpass at 2.4 GHz, 10 % ripple
bandwidth, on 1.53 mm of eps_r 4.5 (the 2-layer board), emitted by the
*product* code path (``synthesize_distributed_element`` →
``emit_microstrip_board``). Its gaps are 0.444 and 1.668 mm, so a λ/50 mesh
resolves them without a hand-tuned override.

The synthesis grades its own response with a quasi-TEM cascade of the same
sections; that cannot see the resonators' open ends. The FDTD gate
(``tests/test_openems_edge_coupled_bandpass.py``, ``-m openems``) reads the
passband centre, 3 dB bandwidth and in-band return loss off the solved
``|S21|`` / ``|S11|`` and compares them with the design.

No laminate loss is declared: the gate grades where the passband is, and a
lossless board keeps the in-band return loss a property of the copper alone.

Run:  ``python make_edge_coupled_bandpass.py`` — (re)writes
``edge_coupled_bandpass.kicad_pcb`` + ``expected_edge_coupled_bandpass.json``
next to this script.  Deterministic (UUIDv5-seeded emitter).
"""
from __future__ import annotations

import json
from pathlib import Path

from kicad_mcp.authoring.distributed_elements import (
    emit_microstrip_board, synthesize_distributed_element,
)

F0_HZ = 2.4e9
INPUTS = {
    "frequency_hz": F0_HZ, "order": 3, "fractional_bw": 0.10,
    "family": "chebyshev", "ripple_db": 0.5, "z0_ohm": 50.0,
    "stackup": {"height_mm": 1.53, "eps_r": 4.5, "copper_mm": 0.035},
}

# The rig the gate runs (``simulate_ports``). f_max 4 GHz puts the λ/50 cell at
# 0.71 mm; ``min_gap_mm`` stops two near-coincident strip edges from setting
# the timestep (the 35 um copper slab already bounds it at 0.09 ps). 1 MHz
# frequency grid. The window is the timestep cap, 14.4 ns: the engine's total
# energy never reaches the -40 dB end criterion on this board (it sits near
# -10 dB while the port signals fall by more than 40 dB), and the passband read
# off 160 000 steps is the one read off 200 000 (centre within 0.03 %).
RIG = {"f_max_hz": 4.0e9, "n_freq": 3961, "lambda_frac": 50,
       "min_gap_mm": 0.1, "nr_timesteps": 160000, "boundary": "MUR"}

# FDTD grading, set AFTER the solves (#3157) from what this rig read
# (2026-12-07, 349 398 cells):
#
#                                centre            3 dB bw   in-band RL  min IL
#   sections at the full λ/4     2.2569 GHz -5.96 %  0.1135   8.45 dB    0.40 dB
#   sections less ΔL (emitted)   2.3325 GHz -2.81 %  0.1172   8.35 dB    0.40 dB
#   the module's own cascade     2.3890 GHz -0.46 %  0.1147   7.85 dB    0.00 dB
#
# #3315 re-emitted the board with every strip end squared (a pulled-back
# segment plus a copper rectangle; the rig's copper is the same rectangles as
# before, drawn in two pieces, so 14 more mesh lines and 384 930 cells). It
# reads 2.3324 GHz -2.82 %, 0.1172, 8.28 dB, 0.41 dB: nothing moved.
#
# #3330 re-emitted the board again: the outline is 0.5 mm OUTSIDE the ground
# pour on every side (it was flush on it), the whole plan is shifted by that
# 0.5 mm so the outline starts at the origin, and the five pieces are five
# nets. Every strip, the pour and both ports keep their places relative to
# each other; the substrate, and with it the simulation box, is 0.5 mm larger
# each side (384 930 cells, as before). Re-solved 2026-12-08: 2.3321 GHz
# -2.83 %, 0.1174, 8.25 dB, 0.40 dB, energy tail +0.05 dB —
# the #3330 row below. (Pulling the pour IN by 0.5 mm instead read
# 2.3327 GHz -2.80 %, 0.1169, 8.28 dB, 0.42 dB.)
#
# #3343 re-emitted it once more: each of the four width steps (feed to first
# strip, the two stepped resonators, last strip to feed) is set back from the
# junction by the 0.444 mm gap beside it, so no piece's corner is closer to
# its neighbour than that gap (the feed's was 0.1452 mm away, under the
# 0.15 mm floor). Centrelines, widths, gaps, lengths, board and ports are
# unchanged; 0.975 mm2 of 390 mm2 of copper is gone. Solved 2026-12-08 on
# this rig and, as a diagnostic, at lambda_frac 60 (not this rig):
#
#                                   cells    centre   3 dB bw  in-band RL  min IL  tail
#   #3330 board (steps at the x)    384 930  -2.83 %  0.1174   8.25 dB    0.40 dB  +0.05
#   #3343 board, set back (emitted) 400 722  -2.82 %  0.1174   8.32 dB    0.39 dB  +0.10
#   #3330 board, lambda_frac 60     681 036  -2.80 %  0.1157   7.77 dB    0.32 dB  +0.14
#   #3343 board, lambda_frac 60     695 971  -2.81 %  0.1158   7.41 dB    0.30 dB  +0.09
#
# MEASURED["emitted"] is the second row. The other way to clear the corner —
# every strip moved SIDEWAYS so the step is on the far edge (the strips of a
# piece no longer on one centreline, board 1.1 mm wider) — was solved too and
# rejected: -3.15 %, 0.1173, 6.81 dB, 0.68 dB on this rig (348 075 cells) and
# -3.67 %, 0.1234, 2.89 dB, 1.48 dB at lambda_frac 60 (588 468 cells), which
# fails this gate.
#
# #3414 (2026-12-08): the rows above were read on a mesh that did not draw
# the board. The mesher's sliver merge had averaged 16 of this board's 47
# metal-edge lines with a thirds-rule line of a neighbouring edge (10 y edges
# up to 0.056 mm off, 6 strip-end x edges 0.0135 mm off), and openEMS takes a
# strip only as far as the last mesh line inside it: the 0.444 mm gaps were
# solved 0.4995 mm wide and the two strips of an end section 1.988 and
# 2.196 mm instead of 2.237. Since #3414 a metal edge keeps its line. Same
# RIG, same 400 722 cells, same timestep, every edge on a line:
#
#                                   cells    centre   3 dB bw  in-band RL  min IL  tail
#   emitted, before #3414           400 722  -2.82 %  0.1174   8.32 dB    0.39 dB  +0.10
#   emitted, #3414 mesher           400 722  -2.52 %  0.1174   8.99 dB    0.25 dB  -0.28
#   no open-end ΔL, #3414 mesher    408 618  -5.68 %  0.1136   9.16 dB    0.24 dB  +0.19
#
# MEASURED is the last two rows (the third is this script's synthesis with
# the open-end correction switched off, emitted and solved the same way; it
# fails PASS on its centre alone). RIG and PASS are unchanged. #3392's "AK"
# point — this rig with a ``mesh_keep`` line on the 18 strip side edges — read
# -4.04 %. It is not this mesh: its y lines are these to 0.1 um, but its six
# strip-end x lines stayed 0.0135 mm off their edges and four of its keep
# lines were rounded 0.05 um off theirs. Which of those carries the 1.5
# points was not solved for (a line just outside a strip costs it a whole
# cell: 0.25 mm of a 17 mm resonator in x). #3392 also found this rig's three
# cells across the gap too few for a converged return loss (five read 9.96 dB
# there, on meshes with the same x lines); that is a question for the rig,
# not changed here.
#
# The correction moved the centre by +3.35 %; ΔL / length predicted +3.4 %
# (+3.16 % between the two #3414 rows).
# The 2.81 % left is not the open ends. The same board at 0.5 mm cells reads
# 0.5 % higher, so part of it is this mesh (two points extrapolate to 1.4-2.2 %);
# the rest is unattributed (#3317). ``centre_within_pct`` is that reading plus
# 1.2 points, and is 2 points short of passing the uncorrected board. The
# bandwidth window is the reading -10 % / +11 %; the return-loss floor is the
# reading less 2.3 dB (an ideal 0.5 dB Chebyshev is 9.6 dB); a lossless filter
# that passes at all has ``min_il`` well under 1 dB.
PASS = {
    "centre_within_pct": 4.0,
    "bw3_frac_range": [0.105, 0.13],
    "core_min_return_loss_db": 6.0,
    "max_min_il_db": 1.0,
    "core_fraction": 0.8,
}

# What RIG read on the #3414 mesher (the last table above, 2026-12-08: the
# #3343 board, and the same synthesis without the open-end ΔL), recorded so
# the fast tier can hold the criteria to it: the emitted board passes, and the
# same filter drawn without the open-end ΔL does not. Re-measure and update
# both when RIG, the mesher or the synthesis changes; the solver-tier test is
# what reads the live board.
MEASURED = {
    "emitted": {
        "centre_err_pct": -2.52, "bw3_frac": 0.1174,
        "core_min_return_loss_db": 8.99, "min_il_db": 0.25},
    "without_open_end_correction": {
        "centre_err_pct": -5.68, "bw3_frac": 0.1136,
        "core_min_return_loss_db": 9.16, "min_il_db": 0.24},
}


def main() -> None:
    here = Path(__file__).resolve().parent
    result = synthesize_distributed_element(
        {"kind": "edge_coupled_bandpass", **INPUTS})
    emitted = emit_microstrip_board(
        result, here / "edge_coupled_bandpass.kicad_pcb")

    keep = ("width_mm", "gap_mm", "length_mm", "electrical_length_mm",
            "open_end_correction_mm", "achieved_z0e_ohm", "achieved_z0o_ohm",
            "eps_eff_even", "eps_eff_odd")
    expected = {
        "structure": "3rd-order 0.5 dB Chebyshev edge-coupled bandpass, "
                     "2.4 GHz, 10 % ripple bandwidth, 50 Ω",
        "model": "authoring.distributed_elements synthesis (coupled sections "
                 "on the coupled-microstrip pair model, Hammerstad open-end "
                 "ΔL on each section)",
        "inputs": INPUTS,
        "synthesized": {
            "sections": [{k: s[k] for k in keep} for s in result["sections"]],
            "feed_width_mm": result["geometry"]["traces"][0]["width"],
        },
        "analytic_verification": result["verification"],
        "fdtd_ports": emitted["ports"],
        "board": {"l_mm": emitted["board_l_mm"], "w_mm": emitted["board_w_mm"]},
        "rig": RIG,
        "pass_criteria": PASS,
        "measured": MEASURED,
    }
    (here / "expected_edge_coupled_bandpass.json").write_text(
        json.dumps(expected, indent=2) + "\n")

    v = result["verification"]
    print(f"bandpass @ {F0_HZ / 1e9} GHz: sections "
          f"{[(s['width_mm'], s['gap_mm'], s['length_mm']) for s in result['sections']]}"
          f", cascade centre {v['passband_centre_err_pct']} %, "
          f"3 dB bw {v['achieved_fractional_bw_3db']}")
    print(f"board {emitted['board_l_mm']}×{emitted['board_w_mm']} mm, "
          f"ports {[p['at'] for p in emitted['ports']]}")
    print(f"wrote edge_coupled_bandpass.kicad_pcb + "
          f"expected_edge_coupled_bandpass.json to {here}")


if __name__ == "__main__":
    main()
