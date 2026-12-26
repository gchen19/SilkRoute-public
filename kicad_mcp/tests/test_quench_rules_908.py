"""#908 — rules of KiCad's that the placement repair did not hold a part to, each on a board that
is clean at the start: the stroke of a filled drawing, a rule area the part only stands near,
a courtyard on the other side, a large module that is no frame, the solder mask. ``legal`` is
asked just inside and just outside of the limit, and KiCad's DRC is asked the same."""
from __future__ import annotations

import json
import shutil
import subprocess

import numpy as np
import pytest
from silkrein.layout.authoring.pcb import quench_board as qb
from silkrein.layout.authoring.pcb import quench_clearance as qc
from silkrein.layout.authoring.pcb import quench_legality as ql
from silkrein.layout.authoring.pcb import quench_moves as qm

from tests._quench_boards import board as _board
from tests._quench_boards import part as _part

needs_kicad = pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs kicad-cli")
graded = pytest.mark.parametrize("graded", [False, pytest.param(True, marks=needs_kicad)],
                                 ids=["legal", "kicad"])
RULE = 0.15


def _project(pcb, clearance=RULE):
    pcb.with_suffix(".kicad_pro").write_text(json.dumps({
        "board": {"design_settings": {"rules": {
            "min_clearance": 0.0, "min_hole_clearance": 0.1, "min_hole_to_hole": 0.1,
            "min_copper_edge_clearance": 0.1}, "rule_severities": {
                "pth_inside_courtyard": "error"}}},
        "net_settings": {"classes": [{"name": "Default", "clearance": clearance,
                                      "track_width": 0.2, "via_diameter": 0.6, "via_drill": 0.3}]},
        "meta": {"version": 1}}))
    return pcb


KINDS = {"clearance", "shorting_items", "hole_clearance", "courtyards_overlap",
         "copper_edge_clearance", "items_not_allowed", "solder_mask_bridge",
         "pth_inside_courtyard"}


def _errors(pcb) -> list[str]:
    out = pcb.with_suffix(".drc.json")
    subprocess.run(["kicad-cli", "pcb", "drc", "--format", "json", "--severity-all", "-o",
                    str(out), str(pcb)], check=True, capture_output=True)
    return sorted(v["type"] for v in json.loads(out.read_text())["violations"]
                  if v["type"] in KINDS)


def _ok(pcb, ref, pose, graded) -> bool:
    """May ``ref`` go to ``pose``: what ``legal`` says, or what KiCad finds on that board."""
    if graded:
        moved = pcb.with_name("moved.kicad_pcb")
        shutil.copy(pcb.with_suffix(".kicad_pro"), moved.with_suffix(".kicad_pro"))
        moved.write_text(qb.write_poses(pcb.read_text(), {ref: pose}))
        return not _errors(moved)
    board = qb.read_repair_board(pcb)
    x, y, rot = pose
    return bool(ql.Legality(board, board.poses).legal(ref, [x], [y], rot)[0])


def _search(pcb, cap=6.0, movable=("R1",)):
    got = qm.quench(qb.read_repair_board(pcb), movable=movable, failed_nets=["A"], cap_mm=cap)
    pcb.write_text(qb.write_poses(pcb.read_text(), got.poses))
    return got.poses


# --- a filled drawing with a stroke -----------------------------------------------------------

def _drawing(shape, stroke):
    what = {"poly": "gr_poly (pts (xy 14 4) (xy 16 4) (xy 16 16) (xy 14 16))",
            "rect": "gr_rect (start 14 4) (end 16 16)"}[shape]
    # a pad of the drawing's net lies in it, for KiCad to know the net by
    return (f'\t({what} (stroke (width {stroke}) (type solid)) (fill yes) (layer "F.Cu")'
            ' (net "Z"))\n') + _part("TP1", 15, 10, ("Z",), pads=[(0, 0)], body=(0.4, 0.4))


@graded
@pytest.mark.parametrize("shape", ["poly", "rect"])
@pytest.mark.parametrize("stroke", [0.2, 0.5, 1.0])
def test_the_stroke_of_a_filled_drawing_is_copper(tmp_path, shape, stroke, graded):
    """No rule of the board asks more than the clearance that holds here."""
    pcb = _project(_board(tmp_path, _part("R1", 5, 10, ("X", "A")), extra=_drawing(shape, stroke),
                          size=(30, 20)))
    edge = 14 - stroke / 2 - 1.1 - RULE
    assert _ok(pcb, "R1", (edge - 0.002, 10, 0), graded)
    assert not _ok(pcb, "R1", (edge + 0.01, 10, 0), graded)
    assert not _ok(pcb, "R1", (edge + 0.14, 10, 0), graded)


@needs_kicad
def test_a_search_beside_a_stroked_drawing_leaves_the_board_clean(tmp_path):
    for n in range(8):
        pull = "".join(_part(f"U{i}", 22, y, ("A",), pads=[(0, 0)]) for i, y in enumerate((4, 16)))
        pcb = _project(_board(tmp_path, _part("R1", 8.5 + 0.05 * n, 10, ("X", "A")), pull,
                              extra=_drawing("poly", 0.5), size=(30, 20)))
        assert not _errors(pcb)
        assert _search(pcb, cap=5.0) and not _errors(pcb), n


# --- solder mask ------------------------------------------------------------------------------

def _masked(tmp_path, margin, web, *parts, extra="", clearance=RULE):
    pcb = _board(tmp_path, *parts, size=(30, 20), extra=(
        f"\t(setup (pad_to_mask_clearance {margin}) (solder_mask_min_width {web}))\n") + extra)
    text = pcb.read_text()
    pcb.write_text(text.replace('\t\t(25 "Edge.Cuts" user)',
                                '\t\t(1 "F.Mask" user)\n\t\t(3 "B.Mask" user)\n'
                                '\t\t(25 "Edge.Cuts" user)'))
    return _project(pcb, clearance)


#: ``(margin, web, R1's pads, U1's pad) -> how far apart KiCad wants them``, at a clearance of
#: 0.15 mm. "own": a margin of the pad's own; "bare": covered by the mask; "fp": the footprint's
MASK = {(0.1, 0.0, "", ""): 0.2, (0.1, 0.1, "", ""): 0.3, (0.05, 0.1, "", ""): 0.2,
        (0.05, 0.0, "", ""): 0.15, (0.0, 0.25, "", ""): 0.25, (0.1, 0.1, "", "bare"): 0.2,
        (0.1, 0.0, "own 0.3", ""): 0.4, (0.2, 0.0, "own 0", ""): 0.2, (0.2, 0.0, "fp 0", ""): 0.2,
        (0.2, 0.1, "own -0.05", ""): 0.25, (0.1, 0.1, "bare", "bare"): 0.15}


def _covered(text, how):
    kind, _, value = how.partition(" ")
    if kind == "bare":
        return text.replace('"F.Paste" "F.Mask"', "")
    if kind == "own":
        return text.replace(' (net "', f' (solder_mask_margin {value}) (net "')
    first = '\t\t(property "Ref'
    new = f"\t\t(solder_mask_margin {value})\n{first}"
    return text.replace(first, new) if kind == "fp" else text


@graded
@pytest.mark.parametrize("case", MASK, ids=str)
def test_two_openings_in_the_mask_keep_what_the_mask_needs(tmp_path, case, graded):
    margin, web, mine, theirs = case
    tiny = {"body": (0.3, 0.2)}
    pcb = _masked(tmp_path, margin, web, _covered(_part("R1", 5, 10, ("X", "A"), **tiny), mine),
                  _covered(_part("U1", 15, 10, ("B", "C"), **tiny), theirs))
    edge = 15 - 2 * 1.1 - MASK[case]
    assert _ok(pcb, "R1", (edge - 0.002, 10, 0), graded)
    assert not _ok(pcb, "R1", (edge + 0.01, 10, 0), graded)


@graded
def test_an_opening_keeps_off_a_foreign_track_and_not_off_its_own_net(tmp_path, graded):
    def track(net, x):
        return (f'\t(segment (start {x} 5) (end {x} 15) (width 0.2) (layer "F.Cu")'
                f' (net "{net}"))\n'
                + _part(f"TP{net}", x, 5, (net,), pads=[(0, 0)], body=(0.4, 0.4)))
    pcb = _masked(tmp_path, 0.25, 0.1, _part("R1", 5, 10, ("X", "A"), body=(0.3, 0.2)),
                  extra=track("Z", 15) + track("A", 20))
    edge = 15 - 0.1 - 1.1 - 0.25
    assert _ok(pcb, "R1", (edge - 0.002, 10, 0), graded)
    assert not _ok(pcb, "R1", (edge + 0.01, 10, 0), graded)
    assert _ok(pcb, "R1", (19, 10, 0), graded)


@graded
def test_a_drawing_counts_as_open_itself(tmp_path, graded):
    """KiCad adds the board's margin to a drawing and not to a track."""
    pcb = _masked(tmp_path, 0.1, 0.0, _part("R1", 5, 10, ("X", "A"), body=(0.3, 0.2)),
                  extra=_drawing("rect", 0.2))
    edge = 14 - 0.1 - 1.1 - 0.2
    assert _ok(pcb, "R1", (edge - 0.002, 10, 0), graded)
    assert not _ok(pcb, "R1", (edge + 0.01, 10, 0), graded)


def test_openings_on_two_sides_do_not_meet(tmp_path):
    pcb = _masked(tmp_path, 0.3, 0.1, _part("R1", 5, 10, ("X", "A")),
                  _part("U1", 15, 10, ("B", "C"), side="B"))
    assert _ok(pcb, "R1", (15, 10, 0), False)


@needs_kicad
def test_a_search_with_wide_mask_openings_leaves_the_board_clean(tmp_path):
    for n in range(8):
        tiny = {"body": (0.4, 0.25)}
        pcb = _masked(tmp_path, 0.1, 0.1, _part("R1", 8 + 0.03 * n, 10, ("X", "A"), **tiny),
                      _part("U1", 14, 10, ("B", "C"), **tiny),
                      _part("U2", 20, 10, ("A", "C"), **tiny))
        assert not _errors(pcb)
        assert _search(pcb, cap=8.0) and not _errors(pcb), n


# --- one kind for another, and one part for another -------------------------------------------

def test_less_of_one_rules_violations_does_not_pay_for_anothers():
    """Two pads against one part, by two rules: at the start pad 1 breaks the second."""
    def rules(first, second):
        return {"copper": qc._Kind(np.array([[[s] for s in first]]), np.ones((1, 2, 1)), 0.0),
                "mask": qc._Kind(np.array([[[s] for s in second]]), np.ones((1, 2, 1)), 0.0)}

    def fine(now) -> bool:
        one = np.zeros(1, int)
        return bool(qc._no_worse(now, one, lambda: rules([0, 0], [0.2, 0]), one, one)[0])
    assert fine(rules([0, 0], [0.2, 0])) and fine(rules([0, 0], [0, 0.1]))
    assert not fine(rules([0, 0.1], [0, 0])) and not fine(rules([0, 0], [0.2, 0.1]))
