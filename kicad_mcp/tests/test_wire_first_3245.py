"""#3245 — wires first: a crossing is repaired with wires before a net becomes
labels, the placement levers fire on their own geometry, and a label that was
the last resort is recorded as one.

Three levels, one rule (user, 2026-12-08, on #3165): *optimise the wires first;
a label replaces a wire only after wire routing has been tried and failed.*

* ``layer1_geometry/crossing_wire_first`` — what the L3 crossing actor tries
  before it converts a net (reroute, lane shift), and the record it leaves.
* ``lever_wire_first`` — ``connector_ic_compact`` fires on a companion flung
  behind the body, ``comb_planner`` on a last-resort label; neither needs the
  incumbent frame to score a defect.
* ``registry_select`` — the rescue prefers a closure with fewer nets on labels
  when the sheet it ships is no worse.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from silkroute.schematic.authoring.sch_gd import lever_wire_first as lw
from silkroute.schematic.authoring.sch_gd.ir import Geometry, LabelGlyph, WireSeg
from silkroute.schematic.authoring.sch_gd.layer1_geometry import crossing_wire_first as wf


@pytest.fixture(autouse=True)
def _in_stage_repair_on(monkeypatch, request):
    """The in-stage redrawing ships OFF (``wf.IN_STAGE_REPAIR``); the tests of
    the repairs turn it on. The corpus tests at the bottom run as shipped."""
    if not request.node.name.startswith("test_the_recorded_pick_keeps_its_wires"):
        monkeypatch.setattr(wf, "IN_STAGE_REPAIR", True)


def _ctx(geo, pins, tips, outward=None, movable=("A", "B")):
    return wf.WireFirstCtx(ref_bboxes={}, net_pins=pins, pin_tips=tips,
                           pin_outward=outward or {}, movable=frozenset(movable))


def _gate(geo):
    """A stand-in for the L3 serialized gate: (lex, crossings, shorts)."""
    def score():
        return ((0, 0, 0, 0), wf.net_crossings(geo, "A"), 0)

    def accepted(pre, post):
        return post[1] < pre[1] and post[2] <= pre[2] and post[0][:3] <= pre[0][:3]
    return score, accepted


def _z_sheet():
    """Net A: a Z from U1.1 (0, 0) to U2.1 (20, 10) whose middle segment runs
    up x = 10. Net B: a short stub (8, 5) -> (12, 5) across it. A's ends are
    pinned by long end segments; B is a rail, so only A may move."""
    geo = Geometry(wires=[WireSeg(a=(0.0, 0.0), b=(10.16, 0.0), net="A"),
                          WireSeg(a=(10.16, 0.0), b=(10.16, 10.16), net="A"),
                          WireSeg(a=(10.16, 10.16), b=(20.32, 10.16), net="A"),
                          WireSeg(a=(8.89, 5.08), b=(12.7, 5.08), net="B")])
    tips = {("U1", "1"): (0.0, 0.0), ("U2", "1"): (20.32, 10.16),
            ("U3", "1"): (8.89, 5.08), ("U4", "1"): (12.7, 5.08)}
    pins = {"A": {("U1", "1"), ("U2", "1")}, "B": {("U3", "1"), ("U4", "1")}}
    return geo, pins, tips


def test_lane_shift_combs_a_run_past_the_wire_it_crossed():
    geo, pins, tips = _z_sheet()
    ctx = _ctx(geo, pins, tips, movable=("A",))
    assert wf.net_crossings(geo, "A") == 1
    wires = wf._improve(geo, "A", ctx, wf._lane_shapes)
    assert wires is not None
    geo.wires[:] = wires
    assert wf.net_crossings(geo, "A") == 0
    xs = {w.a[0] for w in geo.wires if w.net == "A" and abs(w.a[0] - w.b[0]) < 1e-6}
    assert xs and all(x < 8.89 or x > 12.7 for x in xs), xs     # the riser left B's span
    ends = {p for w in geo.wires if w.net == "A" for p in (w.a, w.b)}
    assert (0.0, 0.0) in ends and (20.32, 10.16) in ends          # the pins did not move


def test_repair_keeps_the_wires_and_reports_which_repair_did_it():
    geo, pins, tips = _z_sheet()
    score, accepted = _gate(geo)
    out, wires = wf.before_conversion(geo, "A", _ctx(geo, pins, tips, movable=("A",)),
                                      score, accepted, diag=None)
    assert wires is None                    # nothing left to convert
    assert out.cleared and out.before == 1 and out.after == 0
    assert out.kept and set(out.kept) <= set(wf.REPAIRS)
    assert geo.label_last_resort == {}


def test_a_label_on_the_segment_pins_it():
    """The slid segment carries the net's label: moving it would leave the label
    on nothing, so that lane shift is not a repair."""
    geo, pins, tips = _z_sheet()
    geo.labels.append(LabelGlyph(at=(10.16, 2.54), net="A"))
    wires = wf._improve(geo, "A", _ctx(geo, pins, tips, movable=("A",)), wf._lane_shapes)
    assert wires is None


def test_a_corner_on_the_foreign_wire_is_not_a_repair():
    """#3165's shape: the candidate that turns exactly on B's wire scores no
    strict-interior crossing. It is refused as a contact, and the count is taken
    on the drawn line."""
    geo, _pins, _tips = _z_sheet()
    runs = wf._all_runs(geo.wires)
    on_b = [(0.0, 0.0), (10.16, 0.0), (10.16, 5.08), (20.32, 5.08), (20.32, 10.16)]
    assert wf._touches_foreign(on_b, runs, "A", geo)
    split = [WireSeg(a=(10.16, 0.0), b=(10.16, 5.08), net="A"),
             WireSeg(a=(10.16, 5.08), b=(10.16, 10.16), net="A")]
    geo.wires[1:2] = split
    assert wf.net_crossings(geo, "A") == 1


def test_a_refused_repair_leaves_the_wires_and_the_label_is_recorded_as_last_resort():
    """No lane is free (B spans every lane the riser could reach), so the wires
    come back untouched; when L3 then keeps its conversion the record says which
    repairs were tried first."""
    geo, pins, tips = _z_sheet()
    geo.wires[-1] = WireSeg(a=(-40.0, 5.08), b=(60.0, 5.08), net="B")
    tips[("U3", "1")], tips[("U4", "1")] = (-40.0, 5.08), (60.0, 5.08)
    before = [(w.a, w.b, w.net) for w in geo.wires]
    score, accepted = _gate(geo)
    out, wires = wf.before_conversion(geo, "A", _ctx(geo, pins, tips, movable=("A",)),
                                      score, accepted, diag=None)
    assert wires is not None and not out.cleared
    assert [(w.a, w.b, w.net) for w in geo.wires] == before
    assert out.tried == wf.REPAIRS
    wf.record_last_resort(geo, out, pins=2, diag=None)
    rec = geo.label_last_resort["A"]
    assert rec["wire_repairs_tried"] == list(wf.REPAIRS)
    assert rec["not_tried"] == ["part_shift"] and rec["crossings_left"] == 1


def test_the_switch_restores_the_old_actor(monkeypatch):
    geo, pins, tips = _z_sheet()
    monkeypatch.setattr(wf, "WIRE_FIRST", False)
    score, accepted = _gate(geo)
    out, wires = wf.before_conversion(geo, "A", _ctx(geo, pins, tips), score, accepted, None)
    assert out is None and [(w.a, w.b) for w in wires] == [(w.a, w.b) for w in geo.wires]
    wf.record_last_resort(geo, out, pins=2, diag=None)
    assert geo.label_last_resort == {}


# --- the levers ---------------------------------------------------------------

def _build(labels=(), last_resort=(), render=None, lex=(0, 0, 0, 0)):
    geo = Geometry(labels=[LabelGlyph(at=(float(i), 0.0), net=n) for i, n in enumerate(labels)])
    geo.label_last_resort = {n: {} for n in last_resort}
    res = SimpleNamespace(geometry=geo, net_render=render or {})
    return ({}, res, 0.0, lex, 0, 0, 0)


def test_label_joined_counts_connections_by_name_not_port_names():
    b = _build(labels=["EN", "VIN", "VIN", "VIN", "+3V3", "+3V3"],
               render={"+3V3": "power", "VIN": "wire", "EN": "wire"})
    assert lw.label_joined_nets(b) == {"VIN"}    # EN is a port name, +3V3 a rail


def test_the_rescue_is_armed_by_a_last_resort_label_only():
    assert not lw.rescue_armed(_build(labels=["A", "A"]))
    assert lw.rescue_armed(_build(labels=["A", "A"], last_resort=["A"]))
    assert lw.seeds_fewer_labels(_build(), _build(last_resort=["A"]))
    assert not lw.seeds_fewer_labels(_build(last_resort=["B"]), _build(last_resort=["A"]))


def test_comb_beats_a_label_only_on_a_better_shipped_sheet(monkeypatch):
    from silkroute.schematic.authoring.sch_gd import ship_guard as sg
    ctx = SimpleNamespace(spec={}, circuit=None)
    chosen = _build(last_resort=["A", "B"])
    cand = ({"comb_planner": True}, *_build(last_resort=["A", "C"])[1:])
    from silkroute.schematic.authoring.sch_gd import registry_frames
    lex = {(): (0, 2, 0, 4), (("comb_planner", True),): (0, 1, 0, 4)}
    shorts = {(): (0, 0, 0, 0), (("comb_planner", True),): (0, 0, 0, 0)}
    for name in ("shipped_diag_lex", "shipped_ink_lex", "shipped_prod_lex"):
        monkeypatch.setattr(sg, name,
                            lambda spec, combo, res=None: lex[tuple(sorted(combo.items()))])
    monkeypatch.setattr(registry_frames, "_final_frame_shorts",
                        lambda spec, combo: shorts[tuple(sorted(combo.items()))])
    assert lw.comb_beats_label(ctx, cand, chosen)
    lex[(("comb_planner", True),)] = (0, 3, 0, 0)            # worse HARD when shipped
    assert not lw.comb_beats_label(ctx, cand, chosen)
    lex[(("comb_planner", True),)] = (0, 1, 0, 4)
    more = ({"comb_planner": True}, *_build(last_resort=["A", "C", "D"])[1:])
    assert not lw.comb_beats_label(ctx, more, chosen)        # more last-resort labels
    assert not lw.comb_beats_label(ctx, cand, _build())      # nothing to beat
    shorts[(("comb_planner", True),)] = (0, 3, 0, 0)         # max38641: ships overlay shorts
    assert not lw.comb_beats_label(ctx, cand, chosen)


def _closure_world(monkeypatch, shipped, wire_on=None, shorts=None):
    """Stub what ``closure_keeps_wires`` measures: the three shipped lenses (one
    table), the netlist floor (held) and the wire-on family (per combo key)."""
    from silkroute.schematic.authoring.sch_gd import registry_frames, scoring
    from silkroute.schematic.authoring.sch_gd import ship_guard as sg
    key = lambda combo: tuple(sorted(combo))                              # noqa: E731
    for name in ("shipped_diag_lex", "shipped_ink_lex", "shipped_prod_lex"):
        monkeypatch.setattr(sg, name, lambda spec, combo, res=None: shipped[key(combo)])
    monkeypatch.setattr(registry_frames, "_netlist_preserved_or_unknown", lambda res, spec: True)
    monkeypatch.setattr(registry_frames, "_final_frame_shorts",
                        lambda spec, combo: (shorts or {}).get(key(combo), (0, 0, 0, 0)))
    monkeypatch.setattr(lw, "keeps_names_and_floor", lambda ctx, alt, chosen: True)
    monkeypatch.setattr(scoring, "_orient_override_metrics",
                        lambda res, circuit: (0, (wire_on or {}).get(res.tag, 0), 0, 0, 0))
    return SimpleNamespace(spec={}, circuit=None)


def _tagged(tag, labels, last_resort=()):
    b = _build(labels=labels, last_resort=last_resort)
    b[1].tag = tag
    return ({tag: True}, *b[1:])


def test_the_rescue_takes_a_closure_that_only_takes_nets_off_labels(monkeypatch):
    """tps56a37's shape. The pick names BOOT, MODE and PG; ``wired`` names BOOT
    alone and ships no worse: taken. ``traded`` wires MODE and PG but puts SW on
    labels — fewer nets by count, yet a wire became a label: refused."""
    pick = _tagged("pick", ["BOOT", "BOOT", "MODE", "MODE", "PG", "PG"], ["BOOT", "MODE", "PG"])
    wired = _tagged("wired", ["BOOT", "BOOT"], ["BOOT"])
    traded = _tagged("traded", ["BOOT", "BOOT", "SW", "SW"])
    shipped = {("pick",): (0, 2, 7, 8), ("wired",): (0, 1, 1, 11), ("traded",): (0, 0, 0, 5)}
    ctx = _closure_world(monkeypatch, shipped)
    assert lw.closure_keeps_wires(ctx, wired, pick)
    assert not lw.closure_keeps_wires(ctx, traded, pick)
    assert lw.wired_fold_candidate(ctx, pick, [traded, pick, wired]) is wired
    # a pick with no last-resort label is not the rescue's business
    assert not lw.closure_keeps_wires(ctx, wired, _tagged("pick", ["MODE", "MODE"]))


def test_the_rescue_refuses_a_closure_that_ships_worse_or_wires_through_a_body(monkeypatch):
    pick = _tagged("pick", ["A", "A", "B", "B"], ["A", "B"])
    wired = _tagged("wired", ["A", "A"], ["A"])
    ctx = _closure_world(monkeypatch, {("pick",): (0, 1, 0, 0), ("wired",): (0, 2, 0, 0)})
    assert not lw.closure_keeps_wires(ctx, wired, pick)          # a HARD more when shipped
    # lm2662 {connection_aware_orient}: the "wire" runs through U1 — the shipped
    # lenses exempt a wire through its own part, the wire-on family does not
    ctx = _closure_world(monkeypatch, {("pick",): (0, 1, 0, 0), ("wired",): (0, 0, 0, 0)},
                         wire_on={"wired": 4})
    assert not lw.closure_keeps_wires(ctx, wired, pick)
    ctx = _closure_world(monkeypatch, {("pick",): (0, 1, 0, 0), ("wired",): (0, 0, 0, 0)},
                         shorts={("wired",): (0, 1, 0, 0)})
    assert not lw.closure_keeps_wires(ctx, wired, pick)          # ships an overlay short
    ctx = _closure_world(monkeypatch, {("pick",): (0, 1, 2, 0), ("wired",): (0, 1, 5, 9)})
    assert not lw.closure_keeps_wires(ctx, wired, pick)          # max38641: soft 2 -> 5
    ctx = _closure_world(monkeypatch, {("pick",): (0, 1, 0, 0), ("wired",): (0, 0, 0, 0)})
    assert lw.closure_keeps_wires(ctx, wired, pick)


def test_the_wire_first_rescue_seeds_and_takes_the_wired_closure(monkeypatch):
    """Armed by the pick's last-resort label; seeds the base candidate with fewer
    of them, the orient seed and pin_anchor on the pick and on the base pick;
    takes the closure that only takes nets off labels. Unarmed: no build at all."""
    from silkroute.schematic.authoring.sch_gd import registry_frames
    pick = _tagged("pick", ["A", "A", "B", "B"], ["A", "B"])
    base = _tagged("base", ["A", "A", "B", "B"], ["A", "B"])
    lean = _tagged("lean", ["A", "A", "B", "B"], ["A"])
    wired = _tagged("wired", ["A", "A"], ["A"])
    ctx = _closure_world(monkeypatch, {("pick",): (0, 1, 0, 0), ("wired",): (0, 1, 0, 0)})
    monkeypatch.setattr(registry_frames, "_family", lambda ctx, b: (0, 0, 0))
    asked, built = [], []

    def build(combo):
        asked.append(tuple(sorted(combo)))
        t = _tagged("+".join(sorted(combo)), ["A", "A", "B", "B"], ["A", "B"])
        return (dict(combo), *t[1:])

    def fold(seed, seen):
        return wired if seed[0] == {"base": True, "pin_anchor": True} else seed

    out = lw.rescue(ctx, pick, runs=[base, lean], cheap_best=base, pool=[], built=built,
                    build=build, fold=fold, stop=lambda: False)
    assert out is wired and built == [wired]      # refused seeds never reach the floors
    assert asked == [("lean",), ("connection_aware_orient",), ("pick", "pin_anchor"),
                     ("base", "pin_anchor")]
    asked.clear()
    unarmed = _tagged("pick", ["A", "A"])
    assert lw.rescue(ctx, unarmed, runs=[base, lean], cheap_best=base, pool=[], built=[],
                     build=build, fold=fold, stop=lambda: False) is unarmed and not asked


# --- the two sheets of #3245 --------------------------------------------------

def _candidate(fixture, flags):
    from silkroute.parts.authoring.pcb.spec_parse import parse_spec
    from silkroute.schematic.authoring.sch_gd.registry_levers import _Ctx
    from silkroute.schematic.authoring.sch_gd.selection import _build_candidate
    from silkroute.schematic.authoring.sch_gd.verification import golden
    spec = golden.load_spec(fixture)
    circuit = parse_spec(spec, strict=False)
    ctx = _Ctx(spec, circuit, {p.ref: p for p in circuit.parts})
    return ctx, _build_candidate(spec, circuit, dict.fromkeys(flags, True))


def test_tlv70033_compact_fires_on_the_flung_pull_up():
    """R1 (EN pull-up) lands behind U1 in the default pose. The trigger fires on
    that, whatever the frame scores, and the compact pose un-flings it."""
    from silkroute.schematic.authoring.sch_gd import registry_levers as rl
    ctx, flung = _candidate("tlv70033", ["port_labels"])
    assert lw.flung_companions(flung, ctx.circuit) == 1
    assert rl._connector_ic_trigger(ctx, flung)
    _, compact = _candidate("tlv70033", ["port_labels", "connector_ic_compact"])
    assert lw.flung_companions(compact, ctx.circuit) == 0
    clean = (flung[0], flung[1], flung[2], (0, 0, 0, 0), *flung[4:])
    assert rl._connector_ic_trigger(ctx, clean)              # no dirt needed
    assert rl._connector_ic_improves(ctx, compact, (compact[0], flung[1], flung[2],
                                                    compact[3], *flung[4:]))


def test_ams1117_is_not_flung_and_stays_untriggered():
    from silkroute.schematic.authoring.sch_gd import registry_levers as rl
    ctx, base = _candidate("ams1117", [])
    assert lw.flung_companions(base, ctx.circuit) == 0
    if base[3][0] + base[3][1] == 0:
        assert not rl._connector_ic_trigger(ctx, base)


@pytest.mark.parametrize("fixture,wired", [
    ("tlv70033", {"EN", "VIN", "VOUT"}),
    ("lm2662", {"N_CAPP", "VOUT"}),
])
def test_the_recorded_pick_keeps_its_wires(fixture, wired):
    """The nets main drew as wires on these two sheets are wires at the recorded
    combo (the selection goldens hold the combo), and every net the sheet does
    connect by name is on the last-resort record with the repairs tried."""
    import json

    from silkroute.schematic.authoring.sch_gd.verification import golden
    from silkroute.schematic.authoring.sch_gd.verification.emit_cache import cached_run_once
    spec = golden.load_spec(fixture)
    combo = json.loads((golden.GOLDEN_DIR / f"{fixture}.combo.json").read_text())["combo"]
    res = golden.shipped_build(spec, cached_run_once(spec, combo), combo)
    geo = res.geometry
    has_wire = {w.net for w in geo.wires}
    by_name = {n for n in {lb.net for lb in geo.labels}
               if sum(lb.net == n for lb in geo.labels) >= 2}
    assert wired <= has_wire and not (wired & by_name), (has_wire, by_name)
    assert by_name <= set(geo.label_last_resort), (by_name, geo.label_last_resort)
    # #3166: a recorded combo that carries ``open_lanes`` had lanes tried for it.
    lanes = [wf.LANE_OPEN] if combo.get("open_lanes") is not None else []
    for rec in geo.label_last_resort.values():
        assert rec["wire_repairs_tried"] == lanes                    # as shipped
        assert rec["not_tried"] == [*wf.REPAIRS, *([] if lanes else ["part_shift"])]


def test_off_the_stage_moves_no_wire_and_still_records(monkeypatch):
    monkeypatch.setattr(wf, "IN_STAGE_REPAIR", False)
    geo, pins, tips = _z_sheet()
    before = [(w.a, w.b, w.net) for w in geo.wires]
    score, accepted = _gate(geo)
    out, wires = wf.before_conversion(geo, "A", _ctx(geo, pins, tips, movable=("A",)),
                                      score, accepted, diag=None)
    assert wires is not None and out.tried == () and not out.cleared
    assert [(w.a, w.b, w.net) for w in geo.wires] == before
    wf.record_last_resort(geo, out, pins=2, diag=None)
    assert geo.label_last_resort["A"]["not_tried"] == [*wf.REPAIRS, "part_shift"]


def test_a_wire_is_not_bought_with_a_port_name(monkeypatch):
    """tps546c25's shape: the closure that wires BOOT is the pick without
    ``port_labels``. It drops port names the pick draws, so the rescue refuses
    it; the floor guard is not even asked."""
    from silkroute.schematic.authoring.sch_gd import registry_select
    from silkroute.schematic.authoring.sch_gd.layer3_judgment import detectors
    dropped = {"pick": set(), "bare": {"GOSNS", "PMB_ADDR"}, "kept": set()}
    monkeypatch.setattr(detectors, "_dropped_port_nets", lambda res, circuit: dropped[res.tag])
    asked = []
    monkeypatch.setattr(registry_select, "_legibility_not_worse",
                        lambda spec, a, c: asked.append(a) or True)
    ctx = SimpleNamespace(spec={}, circuit=None)
    pick, bare, kept = (_tagged(t, ["A", "A"]) for t in ("pick", "bare", "kept"))
    assert not lw.keeps_names_and_floor(ctx, bare, pick) and not asked
    assert lw.keeps_names_and_floor(ctx, kept, pick) and asked == [{"kept": True}]
