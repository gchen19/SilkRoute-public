"""Phase 17 E2: the under-IC PGND thermal / return via field.

Split out of :mod:`hot_loop` (#1685); re-exported there.
"""
from __future__ import annotations

from pathlib import Path

from silkroute.analysis.analysis.thermal_geometry import exposed_pad_extent
from silkroute.route.autorouter.dsn_si import FixedVia

from .hot_loop_drc import (
    _drc_filter_return_vias,
)
from .schema import GROUND_ROLE_ALIASES

# --- Phase 17 E2: under-IC PGND thermal/return via field --------------------
#
# §11 (Fig 11-2): the cap grounds + the IC's GND/thermal pad return to the inner
# all-ground plane "through MULTIPLE vias UNDER the IC" — the primary return + the
# thermal path. We stitch the inner PGND planes together right under the IC with a
# via grid on the GND net, DRC-filtered (KiCad as the obstacle oracle — same idea
# as the return-via / hot-loop escape paths).
#
# Reality on a no-exposed-pad fine-pitch package (the WQFN-HR-18: 18 peripheral
# 0.4 mm-pitch pads, the largest GND pad 0.20 mm²): the EVM's ~12-20 via cluster
# lives in a central exposed thermal pad that THIS footprint does not have, so the
# field lands in the clear interior band between the peripheral pad rings. The
# count is therefore PACKAGE-LIMITED (a handful, not a dozen); the electrical
# deliverable is the DC return-resistance drop vs a single via (N parallel
# barrels ⇒ R/N), which the count drives. We over-generate a grid and let the DRC
# filter keep the offsets that clear the package's own pads.


def _ic_ground_net(circuit, ic_ref: str) -> "str | None":
    """The ground net the IC ``ic_ref`` sits on (first ground-aliased match)."""
    for n in circuit.nets:
        if n.name.rsplit("/", 1)[-1].upper() in GROUND_ROLE_ALIASES:
            if any(r == ic_ref for (r, _pad) in n.nodes):
                return n.name
    return None


def thermal_via_pitch_mm(board, *, via_size_mm: float = 0.6,
                         via_drill_mm: float = 0.3) -> float:
    """#1255: the tightest via-grid pitch the board's fab floors allow —
    ``max(drill + min_hole_to_hole, size + min_clearance)``. Without a board
    spec, KiCad's built-in floors (0.25 mm hole-to-hole, 0.2 mm clearance)."""
    h2h, clr = 0.25, 0.2
    if board is not None:
        from silkroute.core.authoring.board_spec import resolve_design_rules
        dr = resolve_design_rules(board)
        h2h = dr.min_hole_to_hole_mm or h2h
        clr = dr.min_clearance_mm or clr
    return round(max(via_drill_mm + h2h, via_size_mm + clr), 4)


def via_field_window(pads, ic_ref: str, *, inset_mm: float = 0.0):
    """The ``(x0, y0, x1, y1)`` window :func:`generate_thermal_via_field` grids.

    The IC's **exposed pad** when the package has one, else the pad-extent bbox
    of every IC pad. ``None`` when the IC has no pads or the window collapses.

    Split out so the choice is testable without a board build — it is the whole
    of #1325's generator half, and the fallback branch is a deliberate,
    measured exception (see the generator's own note).
    """
    ic_pads = [p for (ref, _num), p in pads.items() if ref == ic_ref]
    if not ic_pads:
        return None
    extent = exposed_pad_extent(pads, ic_ref)
    if extent is not None:
        x0, y0, x1, y1 = extent
    else:
        xs = [p.world_at[0] for p in ic_pads]
        ys = [p.world_at[1] for p in ic_pads]
        x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
    x0, x1 = x0 + inset_mm, x1 - inset_mm
    y0, y1 = y0 + inset_mm, y1 - inset_mm
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1, y1)


def generate_thermal_via_field(
    bound,
    circuit,
    pcb_path: "str | Path",
    *,
    cli=None,
    via_size_mm: float = 0.6,
    via_drill_mm: float = 0.3,
    pitch_mm: float | None = None,
    inset_mm: float = 0.0,
    wire_type: str = "fix",
) -> "list[FixedVia]":
    """Phase 17 E2 — the datasheet's under-IC PGND via field for ``bound``'s IC.

    ``pitch_mm`` ``None`` (#1255) ⇒ the tightest pitch the board's fab allows:
    ``max(drill + min_hole_to_hole, size + min_clearance)`` from the resolved
    design rules (JLC 0.6/0.3: 0.8 mm; the old hard-coded 0.4 mm drilled holes
    0.118 mm apart with overlapping annuli — a fab reject DRC only warned about).

    Lays a GND-net via grid over the IC's **exposed (thermal) pad** and DRC-filters
    it so only the vias that clear the package's own pads survive — the cluster
    couples the die-attach land to the inner PGND planes, the primary return +
    thermal path of Fig 11-2. Returns a :class:`FixedVia` list for
    :func:`...autorouter.fixed_wiring.stamp_fixed_wiring` / ``autoroute(stamp_fixed=)``.

    **The grid is anchored on the exposed pad when the package has one (#1325).**
    It used to grid the bbox of *every* IC pad, which on a leaded package spans
    the plastic between the leads — no bottom-side metal, so not a thermal path.
    The EP is identified by
    :func:`...analysis.thermal_geometry.exposed_pad_extent`, the same rule the
    footprint reader and ``analyze_thermal`` use, so a generator and a grader
    cannot disagree about whether the part has a thermal pad.

    A package with NO exposed pad keeps the pad-extent grid: on those boards the
    cluster is the only under-IC PGND plane stitch and the ground-truth rubric
    measures it (see the note in the body). It is not a thermal path there, and
    the ``thermal`` consideration now says so rather than scoring it.

    The via size defaults to the board's minimum (0.6 mm / 0.3 mm drill) — smaller
    barrels trip the fab's min-via / annular-ring rules on this stackup, so the
    field is honestly sparse on a tiny fine-pitch package (see the module note).
    ``cli`` is the DRC oracle; **without it the field is empty** (an unvetted grid
    under a 0.4 mm-pitch part would short its pads). Empty hot-loop IC ⇒ ``[]``."""
    from silkroute.analysis.analysis.pdn import _parse_pads as _pp
    from silkroute.core import sexpr as _sexpr

    if cli is None:
        return []
    if pitch_mm is None:
        pitch_mm = thermal_via_pitch_mm(getattr(circuit, "board", None),
                                        via_size_mm=via_size_mm, via_drill_mm=via_drill_mm)
    gnet = _ic_ground_net(circuit, bound.ic_ref)
    if gnet is None:
        return []
    pads = _pp(_sexpr.load(pcb_path))
    ic_pads = [p for (ref, _num), p in pads.items() if ref == bound.ic_ref]
    if not ic_pads:
        return []
    # #1325: when the package HAS an exposed pad, grid the pad — not the bbox of
    # every lead, which spans the plastic between them where there is no
    # bottom-side metal to conduct into. Measured on lmr33630 (SOIC-8-EP, 3.00 x
    # 3.00 mm EP): the bbox grid laid 24 vias of which only 8 fell on the thermal
    # pad, 13 on bare laminate and 3 straight through FOREIGN pads (#1324). The
    # EP grid lays 12, all 12 on the pad, none through anything. adp5052
    # (5.15 mm EP): 54 -> 30, likewise all on the pad.
    #
    # ⚠ A lead-frame package (no EP) keeps the pad-extent grid, deliberately.
    # #1325 asks for nothing to be stamped there, and for a *thermal* claim that
    # is right — measured on bq25622 (WQFN-HR-18, no EP), all of its vias land on
    # bare laminate, none inside any pad. But those vias are the board's only
    # under-IC PGND plane stitch, and the ground-truth rubric MEASURES them:
    # with the field removed `under_ic_via_field` reports
    # `dc_return_resistance_mohm: inf` and the E2 gate FAILS. Deleting a stitch a
    # gate measures, to fix a label, is the wrong trade. The mislabelling is
    # fixed where it is actually read — `_grade_thermal` now reports N/A for a
    # package with no exposed pad instead of scoring it 1.0.
    window = via_field_window(pads, bound.ic_ref, inset_mm=inset_mm)
    if window is None:
        return []
    x0, y0, x1, y1 = window
    # #1255: ``nx + 1`` vias share the span, so the realised pitch is
    # ``span / nx`` — ``round()`` could put it UNDER ``pitch_mm`` (1.46 mm
    # span at 0.8 → 0.73). Floor the count, and a span shorter than one pitch
    # gets a single via at its centre instead of two at the ends.
    def _axis(a0: float, a1: float) -> list[float]:
        n = int((a1 - a0) / pitch_mm)
        if n < 1:
            return [(a0 + a1) / 2.0]
        return [a0 + (a1 - a0) * i / n for i in range(n + 1)]
    cands = [FixedVia(net=gnet, at_mm=(x, y), wire_type=wire_type)
             for x in _axis(x0, x1) for y in _axis(y0, y1)]
    return _drc_filter_return_vias(
        pcb_path, cands, cli, via_size_mm=via_size_mm, via_drill_mm=via_drill_mm)
