"""Issue-#95 open-stub notch fixture — the distributed-element field anchor.

The first structure out of ``authoring.distributed_elements`` with a crisp
closed-form frequency oracle: a shunt **open λ/4 stub** on a 50 Ω through
line shorts the line at the stub's resonant frequency (``Zin = −jZ0·cotθ →
0`` at θ = 90°), carving a deep ``|S21|`` notch whose frequency the synthesis
must predict.  Unlike the slot/fence studies (comparisons against a control),
the notch frequency is a **known answer** — the natural FDTD gate for the
distributed-element synthesis path.

The board is emitted by the *product* code path
(``synthesize_distributed_element`` → ``emit_microstrip_board``), not a
bespoke fixture emitter — the gate exercises exactly what a user gets.  The
stub length carries the Hammerstad open-end correction ΔL, so the FDTD notch
(which sees the real fringing) should land near f0, not below it.

Since #3330 the board outline is 0.5 mm outside the ground pour on every side
(it was flush on it) and the whole plan is shifted by that 0.5 mm, so the
outline starts at the origin: the copper and the ports keep their places
relative to each other, the substrate and the simulation box grew by 0.5 mm a
side.

Run:  ``python make_stub_notch.py`` — (re)writes ``stub_notch.kicad_pcb`` +
``expected_stub_notch.json`` next to this script.  Deterministic
(UUIDv5-seeded emitter).
"""
from __future__ import annotations

import json
from pathlib import Path

from kicad_mcp.authoring.distributed_elements import (
    emit_microstrip_board, synthesize_distributed_element,
)

F0_HZ = 2.5e9               # notch target — mid-band of a 5 GHz sweep
# #1286: the laminate is DECLARED, not assumed. The emitter used to write
# `(material "FR4") (loss_tangent 0.02)` into every board regardless; it now
# writes only what the request carries, so this fixture -- whose FDTD notch
# gate is graded on a lossy FR4 substrate -- has to say so itself.
STACKUP = {"height_mm": 0.20, "eps_r": 4.4, "copper_mm": 0.035,
           "material": "FR4", "loss_tangent": 0.02}
Z0_OHM = 50.0

# FDTD grading: the synthesis rides Hammerstad-Jensen Z0 / Hammerstad εeff plus the
# Hammerstad ΔL open-end model; ±6 % on the notch frequency is the honest bar
# (same spirit as the ±5 % cavity-mode bar, plus the open-end model residual).
NOTCH_FREQ_TOL_PCT = 6.0
NOTCH_MIN_DEPTH_DB = 15.0   # below the low-frequency passband |S21|

# The rig the gate solves (``run_two_port``), #3352. PML_8, not MUR: under MUR
# this board is one mesh line from diverging (the energy climbed 30-41 dB with
# the ground pour 0.5 mm in or the outline 0.5 mm out). The measured matrix is
# in the gate's docstring (``tests/test_openems_stub_notch.py``). The board is
# solved LOSSLESS, as it always was: ``run_two_port`` passes no loss on, so
# the Df this fixture declares is not in the notch depth (#3367).
RIG = {"f_max_hz": 10e9, "n_freq": 1001, "nr_timesteps": 30000,
       "boundary": "PML_8"}

# What RIG read on 2026-12-08 on the #3330 board, on the mesher of #3414
# (every metal edge on a mesh line): the fixture, and the same board with its
# pour pulled in or its outline pushed out (the gate's moved-box rows), one
# solve each. The energy tail is sampled on a wall-clock cadence off an energy
# that wobbles 2-3 dB, so it is not a property of the board: the same solve
# reads a different one each time (#3352).
#
# History of this reading, same board and rig unless said:
#   before #3352 (MUR)                     2.5156 GHz +0.62 %  54.2 dB
#   PML_8, outline flush on the pour       2.5255 GHz +1.02 %  48.30 dB
#   PML_8, #3330 board, before #3414       2.5255 GHz +1.02 %  46.65 dB
#       (moved boxes 47.17 / 46.97 / 47.06 dB)
#   PML_8, #3330 board, #3414 mesher       2.5354 GHz +1.42 %  43.00 dB  <- MEASURED
# Before #3414 the sliver merge had averaged three edge lines 7.1 um off
# their edges (y 5.6774, the through line's side; y 21.9061, the stub's open
# end; x 5.6763) with a thirds-rule line of a neighbouring edge; the cell
# count is the same (350 625). The notch moved one bin of the 9.9 MHz
# grid. Re-measure and update when RIG, the mesher or the synthesis changes;
# the solver-tier test is what reads the live board.
MEASURED = {
    "fixture": {"notch_hz": 2.5354e9, "notch_err_pct": 1.42, "depth_db": 43.00,
                "verdict": "ringing", "tail_slope_db": -1.31,
                "max_s21_db": -0.012, "max_s11_db": -0.002},
    "moved_boxes": {
        "pour_in_0p5": {"notch_hz": 2.5354e9, "depth_db": 43.44,
                        "verdict": "ringing", "tail_slope_db": -0.5},
        "outline_out_0p5": {"notch_hz": 2.5354e9, "depth_db": 43.06,
                            "verdict": "ringing", "tail_slope_db": -1.03},
        "outline_out_1p0": {"notch_hz": 2.5354e9, "depth_db": 43.08,
                            "verdict": "ringing", "tail_slope_db": -1.32},
    },
}


def main() -> None:
    here = Path(__file__).resolve().parent
    result = synthesize_distributed_element({
        "kind": "open_stub_notch", "frequency_hz": F0_HZ,
        "z0_ohm": Z0_OHM, "stackup": STACKUP,
    })
    emitted = emit_microstrip_board(result, here / "stub_notch.kicad_pcb")

    expected = {
        "structure": "open-circuit shunt λ/4 stub notch on a 50 Ω microstrip",
        "model": "authoring.distributed_elements synthesis (Hammerstad-Jensen widths, "
                 "Hammerstad εeff + open-end ΔL); notch at θ_stub = 90°",
        "inputs": {"frequency_hz": F0_HZ, "z0_ohm": Z0_OHM, "stackup": STACKUP},
        "synthesized": {
            "through_line": result["through_line"],
            "stub": result["stub"],
        },
        "analytic_verification": result["verification"],
        "fdtd_ports": emitted["ports"],
        "board": {"l_mm": emitted["board_l_mm"], "w_mm": emitted["board_w_mm"]},
        "pass_criteria": {
            "notch_freq_within_pct": NOTCH_FREQ_TOL_PCT,
            "notch_min_depth_db": NOTCH_MIN_DEPTH_DB,
            "note": "PRIMARY: the FDTD |S21| minimum lands within "
                    f"{NOTCH_FREQ_TOL_PCT}% of f0 = {F0_HZ / 1e9} GHz and cuts "
                    f"≥ {NOTCH_MIN_DEPTH_DB} dB below the low-band passband — "
                    "the synthesis' frequency prediction is field-accurate. "
                    "Requires a quiet box (see operational notes).",
        },
        "rig": RIG,
        "measured": MEASURED,
    }
    (here / "expected_stub_notch.json").write_text(
        json.dumps(expected, indent=2) + "\n")

    v = result["verification"]
    print(f"stub notch @ {F0_HZ / 1e9} GHz: stub "
          f"{result['stub']['length_mm']} mm (ΔL "
          f"{result['stub']['open_end_correction_mm']} mm), analytic notch "
          f"err {v['notch_freq_err_pct']}%, depth {v['notch_depth_db']} dB")
    print(f"board {emitted['board_l_mm']}×{emitted['board_w_mm']} mm, "
          f"ports {[p['at'] for p in emitted['ports']]}")
    print(f"wrote stub_notch.kicad_pcb + expected_stub_notch.json to {here}")


if __name__ == "__main__":
    main()
