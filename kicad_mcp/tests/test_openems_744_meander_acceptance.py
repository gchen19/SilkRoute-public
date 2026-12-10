"""Issue #744 — the meandered IFA at sub-GHz, end to end against the solver.

The generator's pieces each have their own tests (#803 fold arithmetic, #836
law + step policy, #837 tap law, #1047/#1056 detector). This file is the
issue's acceptance bar run as one thing: a folded arm at 915 MHz, bracketed
start, joint arm+tap search, **matched** (S11 ≤ −10 dB at f0) with the
bandwidth reported, a span materially shorter than the straight quarter
wave, the scaling law graded over the solves — and the emitted board run
through the #767 gate, which is what makes "it works" a verdict rather than
a number in a study file.

Sub-GHz solves are ~10–15 min each on a loaded box (1.2 M cells), so this is
``slow`` as well as ``openems``; the measured trajectory it pins is in
``design/openems_744_meander_closeout_2026-08-23.md``.
"""
from __future__ import annotations

import pytest

from tests.conftest import require_openems_solver_run

F0 = 915e6
BAND = [0.99 * F0, 1.01 * F0]


@pytest.mark.openems
@pytest.mark.slow
def test_a_coarse_fold_at_915_mhz_matches_fits_and_passes_the_gate(tmp_path):
    from kicad_mcp.openems.antenna_gate import antenna_gate, check_antenna_verdicts
    from kicad_mcp.openems.ifa import emit_ifa_board, tune_ifa

    t = tune_ifa(f0_hz=F0, max_iter=8, tol_pct=1.5, tune_tap=True,
                 match_target_db=-10.0, arm_iter_per_tap=3,
                 meander={"n_limbs": 4, "amplitude_mm": 8.0},
                 gnd_len_mm=60.0, gnd_width_mm=90.0,
                 band_span=0.45, n_band=451,
                 polish_res_bg_mm=3.0,
                 sim_dir=str(tmp_path / "tune"))
    # #1177 — this was a bare ``pytest.skip(f"solver unavailable: …")``. On the
    # nightly ``-m openems`` tier, whose whole reason to exist is to run the
    # engine, a solve that never ran is a false green, not a gap: under
    # ``KICAD_MCP_OPENEMS_SOLVER_REQUIRED=1`` it is now a hard failure. A
    # separate var from the bindings one on purpose — CSXCAD importing and a
    # solve completing are different facts.
    require_openems_solver_run(t)

    # Converges from the fold-aware bracket, on frequency AND match — and the
    # number that ships is the VERDICT rig's (#1127): the λ/30 background
    # mis-measures sub-GHz resonance by ~2 % (measured, both signs across
    # geometries — design/openems_1127_rig_calibration_2026-08-23.md), so the
    # polish stage re-tunes on the gate recipe's 3.0 mm background and must
    # itself have seen that shift.
    assert t["converged"] is True, (t.get("stop_reason"), t["history"])
    pol = t["polish"]
    assert pol["ok"] and pol["on_frequency"], pol
    assert abs(pol["mesh_shift_pct"]) >= 0.5, \
        (pol, ("the rig disagreement #1127 measured has vanished — if the "
               "rigs now agree, the polish stage may no longer be needed"))
    best = t["best"]
    res = best["resonance"]
    assert abs(res["detuning_pct"]) <= 1.5
    assert res["s11_at_f0_db"] <= -10.0, res
    assert res["bw_10db_hz"] > 0, "the achieved bandwidth is REPORTED"
    assert res["passive_ok"] and res["resonance_in_window"]
    checks = {c["name"]: c["pass"] for c in best["control"]["checks"]}
    assert checks["feed_and_short_touch_the_radiator"]
    assert checks["no_dropped_primitives"] and checks["matched_at_f0"]

    # The whole point: the fold fits a span materially shorter than the
    # straight λ/4 it replaces (measured 41.6 mm vs 73.6 mm unfolded).
    fold = best["layout"]["meander"]
    assert fold["span_mm"] < 0.65 * best["dims"]["arm_mm"], fold
    assert fold["gap_mm"] >= 0.30, "the fab-minimum limb gap holds"

    # The law, graded over the solves it walked — not assumed.
    law = t["scaling_law"]
    assert law["ok"] is True and law["product_spread_pct"] <= 5.0, law

    # And the emitted board — the file that would be fabricated — passes the
    # #767 gate on its own sweep, at a sub-GHz-appropriate resolution.
    board = emit_ifa_board(t, tmp_path / "ifa_915.kicad_pcb")
    g = antenna_gate(board["path"], antenna_ref="AE1", f0_hz=F0, band_hz=BAND,
                     port=board["port"], signal_layer="F.Cu", ref_layer="B.Cu",
                     resolution_mm=0.6, min_gap_mm=0.2,
                     sim_dir=str(tmp_path / "gate"))
    assert g.get("ok"), g.get("error")
    assert g["recipe"]["air_margin_mm"] > 80.0, "λ0/4 at 915 MHz, not 30 mm"
    # #1095: the run itself must be trustworthy — budget measured and raised
    # to cover the excitation, engine not condemned, port passive. A refusal
    # on rig grounds would mean #1095 regressed.
    assert g["timestep_budget"]["raised"] is True, g["timestep_budget"]
    assert g["engine_health"]["healthy"] is not False, g["engine_health"]
    assert g["s11"]["passive_ok"] is True, g["s11"]
    assert g["refused_on"] != "rig", g["reasons"]
    # The physics on the gate's rig: resonant near f0 with real bandwidth.
    assert abs(g["resonance"]["detuning_pct"]) <= 5.0, g["resonance"]
    assert g["s11"]["bandwidth_at_bar_hz"] > 0, g["s11"]
    # #1127 closed the rig gap: tuned on the verdict mesh, the board PASSES
    # the gate outright (measured 2026-08-24: 915 polished to 922.63 MHz on
    # the fine rig; gate PASS at in-band max −8.48 dB against the −6 bar).
    # A refusal here is a real regression now — of the tuner, the polish, or
    # the gate — not the old rig-shaped miss.
    assert g["passed"] is True, (g["reasons"], g["resonance"], g["s11"])
    assert check_antenna_verdicts(
        board["path"], [{"ref": "AE1", "f0_hz": F0}])["ok"]
