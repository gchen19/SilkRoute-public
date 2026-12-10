"""#3419 — a via on its OWN net's pad is not clean by construction.

The tracked bq25622 ground-truth board carries a 0.6 mm SW via centred on U1
pad 16 (SW, 0.2 mm wide, 0.4 mm pitch). Its ring reaches the facing edges of
pad 17 (PMID) and pad 15 (GND) at exactly 0 mm. The via's uuid is the one
``stitching._emit_via`` derives for ``via/3/148.7125/104.05/F.Cu/B.Cu``, so it
came from the inline wide-net emitter (``build_pcb(wide_via_specs=…)``), which
put one via on each of the first ``min_vias`` pads of the net and checked
nothing. ``build_project`` stopped using that emitter the day after the board
was committed (E5, the DRC-filtered stamp), but two paths could still place the
same via: the inline emitter itself, and the stamp on a box with no kicad-cli,
where "no oracle" meant "no filter at all".

Both now refuse the via and say so. These tests use the tracked board as the
fixture for the stamp path — its pads are where the defect was measured — and a
circuit placed at the same pitch for the inline path.
"""
from __future__ import annotations

import math
import warnings
from pathlib import Path

import pytest

from kicad_mcp import sexpr
from kicad_mcp.authoring import pcb_writer
from kicad_mcp.authoring.footprint_resolver import footprint_to_catalog_entry
from kicad_mcp.authoring.pcb.sexpr_emit import _deterministic_uuid
from kicad_mcp.authoring.pcb.stitching import _emit_wide_net_vias
from kicad_mcp.authoring.pcb_writer import build_pcb, parse_spec
from kicad_mcp.authoring.recipes import (
    bind_recipe,
    generate_sense_vias,
    generate_wide_net_vias,
    library_recipe,
)
from kicad_mcp.authoring.recipes.hot_loop_drc import _pad_short_filter
from kicad_mcp.autorouter.dsn_si import FixedVia
from kicad_mcp.footprints.parse import parse_kicad_mod
from tests.conftest import seeded_footprints

REPO = Path(__file__).resolve().parents[2]
BOARD = REPO / "design/ground_truth_rubrics_2026-06-08/bq_board/recipe/bq.kicad_pcb"
_FP = "WQFN-HR18__RYK_TEX"
_FP_FILE = (Path(__file__).parent / "datasets/phase17_bq25622/footprints.pretty"
            / f"{_FP}.kicad_mod")

#: Where the tracked board's SW via sits: the centre of U1 pad 16.
PAD16 = (148.7125, 104.05)
VIA_MM, CLEARANCE_MM = 0.6, 0.2


@pytest.fixture(scope="module", autouse=True)
def _catalog():
    with seeded_footprints(_FP):
        entry, warns = footprint_to_catalog_entry(parse_kicad_mod(_FP_FILE))
        assert not warns, warns
        pcb_writer.FOOTPRINT_CATALOG[_FP] = entry
        pcb_writer.DEFAULT_SYMBOL_FOR_FOOTPRINT.setdefault(
            _FP, "Connector_Generic:Conn_01x18")
        yield


def _spec(placed: bool = False) -> dict:
    """The circuit ``run_bq_end_to_end.py`` builds the tracked board from. With
    ``placed`` the three SW parts get explicit board positions, clear of each
    other, so the inline emitter can be driven without the placer."""
    at = ({"U1": (100.0, 100.0), "L1": (108.0, 100.0), "C8": (100.0, 108.0)}
          if placed else {})

    def part(ref, value, footprint, **kw):
        d = {"ref": ref, "value": value, "footprint": footprint, **kw}
        if ref in at:
            d["pcb_at_mm"] = list(at[ref])
        return d

    parts = [part("U1", "BQ25622RYKR", _FP), part("L1", "2.2uH", "1206"),
             part("C8", "100nF", "0402")]
    nets = [{"name": "PMID", "nodes": [["U1", "17"]]},
            {"name": "SW", "nodes": [["U1", "16"], ["L1", "1"], ["C8", "1"]]},
            {"name": "BTST", "nodes": [["U1", "1"], ["C8", "2"]]},
            {"name": "SYS", "nodes": [["U1", "9"], ["L1", "2"]]},
            {"name": "GND", "nodes": [["U1", "15"]]}]
    if not placed:
        parts += [part(r, v, f) for r, v, f in (
            ("C1", "10uF", "0805"), ("C2", "22uF", "1206"), ("C3", "1uF", "0603"),
            ("C4", "10uF", "0805"), ("C5", "22uF", "1206"), ("C6", "1uF", "0603"),
            ("C7", "10uF", "0805"), ("R1", "10k", "0402"), ("R2", "10k", "0402"))]
        nets = [
            {"name": "VBUS", "nodes": [["U1", "18"], ["C3", "1"]]},
            {"name": "PMID", "nodes": [["U1", "17"], ["C1", "1"], ["C2", "1"]]},
            {"name": "SW", "nodes": [["U1", "16"], ["L1", "1"], ["C8", "1"]]},
            {"name": "BTST", "nodes": [["U1", "1"], ["C8", "2"]]},
            {"name": "SYS", "nodes": [["U1", "9"], ["L1", "2"], ["C4", "1"], ["C5", "1"]]},
            {"name": "REGN", "nodes": [["U1", "2"], ["C6", "1"]]},
            {"name": "BAT", "nodes": [["U1", "8"], ["C7", "1"]]},
            {"name": "SDA", "nodes": [["U1", "12"], ["R1", "1"]]},
            {"name": "SCL", "nodes": [["U1", "13"], ["R2", "1"]]},
            {"name": "VPULL", "nodes": [["R1", "2"], ["R2", "2"]]},
            {"name": "GND", "nodes": [["U1", "15"], ["C1", "2"], ["C2", "2"], ["C3", "2"],
                                      ["C4", "2"], ["C5", "2"], ["C6", "2"], ["C7", "2"]]}]
    return {"board": {"layers": 4, "fab_profile": "jlcpcb_4layer"},
            "parts": parts, "nets": nets}


def _pad_rects(pcb: Path) -> list[tuple]:
    """``(x0, y0, x1, y1, net, "REF.PAD")`` of every pad on a board, read off the
    file here rather than through the guard under test. Quarter-turn pads only,
    which is all the bq board has."""
    out = []
    for fp in sexpr.find_all(sexpr.load(pcb), "footprint"):
        ref = next(str(c[2]).strip('"') for c in fp
                   if isinstance(c, list) and sexpr.tag_of(c) == "property"
                   and str(c[1]).strip('"') == "Reference")
        at = next(c for c in fp if isinstance(c, list) and sexpr.tag_of(c) == "at")
        fx, fy = float(at[1]), float(at[2])
        frot = float(at[3]) if len(at) > 3 else 0.0
        a = math.radians(-frot)
        for pad in fp:
            if not (isinstance(pad, list) and sexpr.tag_of(pad) == "pad"):
                continue
            pat = next(c for c in pad if isinstance(c, list) and sexpr.tag_of(c) == "at")
            px, py = float(pat[1]), float(pat[2])
            prot = float(pat[3]) if len(pat) > 3 else 0.0
            size = next(c for c in pad if isinstance(c, list) and sexpr.tag_of(c) == "size")
            w, h = float(size[1]), float(size[2])
            assert prot % 90.0 == 0.0
            if prot % 180.0:          # the file's pad angle is absolute (#3424)
                w, h = h, w
            cx = fx + px * math.cos(a) - py * math.sin(a)
            cy = fy + px * math.sin(a) + py * math.cos(a)
            net = next((str(c[-1]).strip('"') for c in pad
                        if isinstance(c, list) and sexpr.tag_of(c) == "net"), None)
            out.append((cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2, net,
                        f"{ref}.{str(pad[1]).strip(chr(34))}"))
    return out


def _vias(pcb: Path) -> list[tuple]:
    """``((x, y), net token)`` of every via on a board; the token is the id our
    emitter writes or the name ``stamp_fixed_wiring`` may."""
    out = []
    for via in sexpr.find_all(sexpr.load(pcb), "via"):
        at = next(c for c in via if isinstance(c, list) and sexpr.tag_of(c) == "at")
        net = next(c for c in via if isinstance(c, list) and sexpr.tag_of(c) == "net")
        out.append(((float(at[1]), float(at[2])), str(net[-1]).strip('"')))
    return out


def _ring_gap(rect, at, via_mm=VIA_MM) -> float:
    """Copper gap from a via's ring to a pad rectangle; 0 or below is contact."""
    x0, y0, x1, y1 = rect[:4]
    return math.hypot(max(x0 - at[0], at[0] - x1, 0.0),
                      max(y0 - at[1], at[1] - y1, 0.0)) - via_mm / 2


def _crowded(pcb: Path, net: str, at, clearance=CLEARANCE_MM) -> dict:
    """``{pad: gap}`` for the other-net pads a ``net`` via at ``at`` is closer to
    than ``clearance``."""
    return {r[5]: round(_ring_gap(r, at), 4) + 0.0 for r in _pad_rects(pcb)
            if r[4] != net and _ring_gap(r, at) < clearance - 1e-9}


def _bound_and_circuit():
    circ = parse_spec(_spec(), strict=True)
    return bind_recipe(circ, library_recipe("bq25622_golden"))[0], circ


# -- the defect, read off the tracked board ----------------------------------
def test_the_tracked_via_is_the_inline_emitters_and_touches_both_neighbours():
    """What placed it, and what is wrong with it. The uuid is a deterministic
    function of the emitter's seed string, so matching it names the emitter."""
    text = BOARD.read_text()
    assert _deterministic_uuid("via/3/148.7125/104.05/F.Cu/B.Cu") in text
    assert _crowded(BOARD, "SW", PAD16) == {"U1.17": 0.0, "U1.15": 0.0}


# -- the stamp path with no kicad-cli ----------------------------------------
def test_no_oracle_wide_net_vias_refuse_the_fine_pitch_pad():
    """``generate_wide_net_vias`` without ``cli`` used to return the first
    ``min_vias`` pads of the net unchecked — U1.16 first. It now refuses that one,
    reports it, and still lands ``min_vias`` barrels on the pads that have room."""
    bound, circ = _bound_and_circuit()
    declined: list = []
    vias = generate_wide_net_vias(bound, circ, BOARD, cli=None, declined=declined)

    assert [v.net for v in vias] == ["SW", "SW"]
    for v in vias:
        assert _crowded(BOARD, "SW", v.at_mm) == {}, v.at_mm
    assert all(math.dist(v.at_mm, PAD16) > 1.0 for v in vias)

    assert len(declined) == 1
    rec = declined[0]
    assert rec["net"] == "SW" and rec["reason"] == "pad_clearance"
    assert rec["at_mm"] == [148.7125, 104.05]
    assert rec["via_size_mm"] == VIA_MM and rec["clearance_mm"] == CLEARANCE_MM
    assert {c["pad"]: (c["net"], c["gap_mm"]) for c in rec["conflicts"]} == {
        "U1.17": ("PMID", 0.0), "U1.15": ("GND", 0.0)}


def test_no_oracle_keeps_the_same_vias_where_every_pad_has_room():
    """The control: on a net whose pads all take a via, the guarded no-oracle
    result is the unguarded one — first ``min_vias`` pads, in pad order — and
    nothing is reported. A 0.1 mm via is used so that pad 16 itself has room
    (0.05 mm of ring + 0.2 mm clearance inside the 0.3 mm to each neighbour); the
    order is what is under test."""
    bound, circ = _bound_and_circuit()
    declined: list = []
    vias = generate_wide_net_vias(bound, circ, BOARD, cli=None, via_size_mm=0.1,
                                  via_drill_mm=0.05, declined=declined)
    assert declined == []
    assert len(vias) == 2
    assert vias[0].at_mm[0] == pytest.approx(PAD16[0])
    assert vias[0].at_mm[1] == pytest.approx(PAD16[1])


def test_the_guard_runs_without_an_oracle_and_never_judges_own_net_pads():
    """``_guard_candidate_vias(cli=None)`` is the geometric half alone: the pad-16
    via goes, a via on the inductor's SW pad stays."""
    from kicad_mcp.authoring.recipes.hot_loop_drc import _guard_candidate_vias
    l1 = next(r for r in _pad_rects(BOARD) if r[5] == "L1.1")
    on_l1 = ((l1[0] + l1[2]) / 2, (l1[1] + l1[3]) / 2)
    cands = [FixedVia(net="SW", at_mm=PAD16), FixedVia(net="SW", at_mm=on_l1)]
    declined: list = []
    kept = _guard_candidate_vias(BOARD, cands, None, via_size_mm=VIA_MM,
                                 via_drill_mm=0.3, declined=declined)
    assert kept == [cands[1]]
    assert [r["at_mm"] for r in declined] == [[148.7125, 104.05]]
    # the list is optional: the filter's old call shape still works
    assert _pad_short_filter(BOARD, cands, via_size_mm=VIA_MM,
                             clearance_mm=CLEARANCE_MM) == [cands[1]]


def test_no_oracle_sense_via_is_guarded_too():
    """``generate_sense_vias`` puts one via on the IC's output pad and, without
    ``cli``, returned it unchecked. Pointed at the SW pad it is the same via."""
    bound, circ = _bound_and_circuit()
    bound.net_for_role["VOUT"] = "SW"
    declined: list = []
    assert generate_sense_vias(bound, circ, BOARD, cli=None, declined=declined) == []
    assert [(r["net"], r["at_mm"]) for r in declined] == [("SW", [148.7125, 104.05])]


def test_the_stamp_reports_what_it_declined_when_there_is_no_kicad_cli(tmp_path, monkeypatch):
    """Through ``_stamp_recipe_wide_net_vias`` with kicad-cli unavailable: the
    board gets the two clean vias, the report lists the refused one, and the
    warning names the pads in the way."""
    import shutil

    import silkroute.core.cli as core_cli
    from silkroute.authoring.authoring import recipe_stamps as RS

    def _no_cli(*_a, **_k):
        raise FileNotFoundError("kicad-cli")
    monkeypatch.setattr(core_cli, "KiCadCli", _no_cli)

    pcb = tmp_path / "bq.kicad_pcb"
    # the tracked board minus its own two SW vias, so the stamp starts clean
    text = BOARD.read_text()
    for seed in ("via/3/148.7125/104.05/F.Cu/B.Cu", "via/3/148.0375/111.0/F.Cu/B.Cu"):
        uid = _deterministic_uuid(seed)
        start = text.rindex("\t(via\n", 0, text.index(uid))
        text = text[:start] + text[text.index("\t)\n", text.index(uid)) + 3:]
    pcb.write_text(text)
    shutil.copy(BOARD.with_suffix(".kicad_pro"), pcb.with_suffix(".kicad_pro"))
    assert "(net 3)\n\t\t(uuid" not in text

    bound, circ = _bound_and_circuit()
    report: dict = {}
    assert RS._stamp_recipe_wide_net_vias(pcb, [bound], circ, report) == 2
    assert [r["at_mm"] for r in report["wide_net_vias_declined"]] == [[148.7125, 104.05]]

    stamped = [at for at, net in _vias(pcb) if net in ("3", "SW")]
    assert len(stamped) == 2
    for at in stamped:
        assert _crowded(pcb, "SW", at) == {}, at

    result: dict = {}
    RS.note_unplaced_copper(result, report, [])
    (warning,) = result["warnings"]
    assert warning.startswith("wide net vias: 1 via(s) not placed")
    assert "SW at (148.7125, 104.05) [U1.15/U1.17]" in warning


# -- with the oracle -----------------------------------------------------------
def _cli():
    from kicad_mcp.cli import KiCadCli, find_kicad_cli
    if find_kicad_cli() is None:
        pytest.skip("kicad-cli not found — the DRC oracle is unavailable")
    return KiCadCli()


def test_with_the_oracle_the_refused_pad_is_reported_too():
    """The DRC-filtered path already dropped the pad-16 via (the geometric half
    runs first); it now says so instead of returning a shorter list."""
    bound, circ = _bound_and_circuit()
    declined: list = []
    with warnings.catch_warnings():
        # the probe is the tracked board, pad-16 via and all: #3400 says so
        warnings.simplefilter("ignore", UserWarning)
        vias = generate_wide_net_vias(bound, circ, BOARD, cli=_cli(), declined=declined)
    assert all(math.dist(v.at_mm, PAD16) > 1.0 for v in vias)
    assert [(r["at_mm"], r["reason"]) for r in declined
            if math.dist(r["at_mm"], PAD16) < 1e-6] == [([148.7125, 104.05], "pad_clearance")]
    assert len(vias) + len(declined) == 3          # every SW pad is accounted for


def test_a_via_the_drc_half_drops_is_reported_with_its_violation_types(tmp_path):
    """Two GND vias 0.05 mm of laminate apart against a 0.5 mm hole-to-hole
    floor (the #1300 pair): what DRC removes is recorded with the DRC types."""
    from kicad_mcp.authoring.recipes.hot_loop_drc import _drc_filter_return_vias
    from tests.test_via_hole_to_hole_filter_1300 import _BOARD, _edges
    cli = _cli()
    pcb = tmp_path / "h2h.kicad_pcb"
    pcb.write_text(_BOARD.format(edges=_edges()))
    pcb.with_suffix(".kicad_pro").write_text(
        '{"board": {"design_settings": {"rules": {"min_hole_to_hole": 0.5},'
        ' "rule_severities": {"hole_to_hole": "error"}}}}')
    vias = [FixedVia(net="GND", at_mm=(150.0, 100.0)),
            FixedVia(net="GND", at_mm=(150.25, 100.25))]
    declined: list = []
    kept = _drc_filter_return_vias(pcb, vias, cli, via_size_mm=0.6, via_drill_mm=0.3,
                                   declined=declined)
    assert declined and len(kept) + len(declined) == 2
    for rec in declined:
        assert rec["reason"] == "drc" and "hole_to_hole" in rec["drc_types"]
        assert rec["net"] == "GND"


# -- the inline emitter (build_pcb(wide_via_specs=…)) --------------------------
def _placed_circuit():
    return parse_spec(_spec(placed=True), strict=True)


def test_inline_emitter_refuses_the_fine_pitch_pad_and_reports_it():
    """``_emit_wide_net_vias`` placed a via on each of the first ``min_vias`` SW
    pads — U1.16 first. On the same 0.4 mm row it must leave that one out, name
    the two pads it would have touched, and take the next pads instead."""
    circ = _placed_circuit()
    from kicad_mcp.authoring.pcb.footprint_geom import pad_world_positions
    u1 = next(p for p in circ.parts if p.ref == "U1")
    pad16 = pad_world_positions(u1, at=(100.0, 100.0), rot_deg=0.0)["16"]

    declined: list = []
    vias = _emit_wide_net_vias(circ, {"SW": 3}, [{"net": "SW", "min_vias": 2}],
                               declined=declined)
    assert len(vias) == 2
    assert f"(at {pad16[0]:.4f} {pad16[1]:.4f})" not in "".join(vias)

    (rec,) = declined
    assert rec["net"] == "SW" and rec["reason"] == "pad_clearance"
    assert rec["at_mm"] == [round(pad16[0], 4), round(pad16[1], 4)]
    assert {c["pad"]: (c["net"], c["gap_mm"]) for c in rec["conflicts"]} == {
        "U1.17": ("PMID", 0.0), "U1.15": ("GND", 0.0)}


def test_inline_emitter_is_unchanged_where_the_pads_have_room():
    """Control: a net between two chip parts keeps its historical array — one via
    on each of the first ``min_vias`` pads, same uuids."""
    circ = parse_spec({
        "board": {"layers": 4},
        "parts": [{"ref": "L1", "value": "2.2uH", "footprint": "1206",
                   "pcb_at_mm": [100.0, 100.0]},
                  {"ref": "C1", "value": "10uF", "footprint": "1206",
                   "pcb_at_mm": [110.0, 100.0]}],
        "nets": [{"name": "SW", "nodes": [["L1", "1"], ["C1", "1"]]},
                 {"name": "GND", "nodes": [["L1", "2"], ["C1", "2"]]}]}, strict=True)
    declined: list = []
    vias = _emit_wide_net_vias(circ, {"SW": 1}, [{"net": "SW", "min_vias": 2}],
                               declined=declined)
    assert declined == [] and len(vias) == 2
    from kicad_mcp.authoring.pcb.footprint_geom import pad_world_positions
    for part, at in zip(circ.parts, ((100.0, 100.0), (110.0, 100.0)), strict=True):
        x, y = pad_world_positions(part, at=at, rot_deg=0.0)["1"]
        assert _deterministic_uuid(
            f"via/1/{round(x, 4)}/{round(y, 4)}/F.Cu/B.Cu") in "".join(vias)


def test_build_pcb_result_and_warnings_carry_the_declined_via(tmp_path):
    """Through ``build_pcb``: the refused via is in ``wide_net_vias_declined`` and
    in ``warnings``, and no SW via on the emitted board crowds another net's pad."""
    out = tmp_path / "inline.kicad_pcb"
    res = build_pcb(_spec(placed=True), out, place_board=False,
                    pour_specs=[{"net": "SW", "layer": "In2.Cu"}],
                    wide_via_specs=[{"net": "SW", "min_vias": 2}])
    (rec,) = res["wide_net_vias_declined"]
    assert {c["pad"] for c in rec["conflicts"]} == {"U1.15", "U1.17"}
    assert any("wide-net vias" in w and "U1.15" in w for w in res["warnings"])

    sw_vias = [at for at, _net in _vias(out)]
    assert len(sw_vias) == 2
    for at in sw_vias:
        assert _crowded(out, "SW", at) == {}, at
