"""#3245 — what the placement levers ``comb_planner`` and ``connector_ic_compact``
fire on, besides a dirty incumbent.

Both levers used to trigger only when the incumbent build scored a defect
(``comb_planner``: a visual short; ``connector_ic_compact``: a serialized
LETHAL / HARD). On lm2662 and tlv70033 that defect was the residue of the
uncross pass hiding a crossing on a vertex (#3165), so the pick depended on the
bug: count the crossing honestly, the incumbent reads clean, the lever never
fires, and the sheet ships a part flung across the page with its nets on labels.

Each lever now also fires on a fact of the drawing it exists to repair, and is
accepted on that fact — the wire-first order (#3165 decision, 2026-12-08): a
placement repair is tried before a label is left standing in for a wire.

``connector_ic_compact``
    a companion of the connector-as-IC sits BEHIND the body, on the side its
    pins do not face (:func:`flung_companions`). Its wire has to go round the
    body; the compact pose puts it on the pin side. Accepted when fewer
    companions are flung, lethal / HARD held by the guard, and the shipped
    sheet no worse.
``comb_planner``
    the incumbent ended a crossing by turning a wired net into labels
    (:func:`last_resort_labels` — ``Geometry.label_last_resort``, written by
    ``crossing_wire_first`` only after its wire repairs failed). Accepted when
    the comb leaves no more such labels and the sheet it SHIPS is strictly
    better (:func:`comb_beats_label`).

The legacy triggers and improvements are unchanged and still apply, so a build
that fired a lever before fires it now.

The selector's rescue gets the same order one level up (:func:`rescue`, its own
block after the family rescue in ``registry_select``). A pick that left a
last-resort label is not clean: the base candidates that left fewer are
re-folded, and the pick gives way to a closure — an end
closure or a candidate a lever declined — that takes nets OFF labels and puts none on
(:func:`label_joined_nets`) when the sheet that closure SHIPS is no worse
(:func:`shipped_not_worse`, :func:`closure_keeps_wires`).
tps56a37: ``{decap_anchor, port_labels}`` reads family-clean with BOOT, MODE and
PG on last-resort labels; the divider closure wires MODE, PG and FB and ships a
sheet better in the selector's and the ink lens.
"""
from __future__ import annotations

from collections import Counter


def last_resort_labels(build) -> int:
    """How many wired nets ``build`` drew as labels because a crossing was left
    after every wire repair."""
    recs = getattr(build[1].geometry, "label_last_resort", None) or {}
    return sum(1 for r in recs.values() if r.get("stage", "L3") == "L3")


def flung_companions(build, circuit) -> int:
    """Companions of ``build``'s connector-as-IC placed behind its body: on the
    far side of the IC's centre from the edge its pins leave by. 0 when the
    motif is absent."""
    from .layer2_templates.connector_ic import detect_connector_ic
    res = build[1]
    try:
        det = detect_connector_ic(res.parts, circuit, res.catalog)
    except Exception:
        return 0
    if det is None:
        return 0
    ic, out, companions = det
    ix, iy = res.parts[ic].at_mm
    n = 0
    for ref in sorted(companions):
        cx, cy = res.parts[ref].at_mm
        if (cx - ix) * out[0] + (cy - iy) * out[1] < 0:
            n += 1
    return n


def connector_ic_flung(ctx, chosen) -> bool:
    return flung_companions(chosen, ctx.circuit) > 0


def connector_ic_unflings(ctx, cand, chosen) -> bool:
    """Fewer flung companions, serialized (lethal, HARD) not worse, and the
    sheet it SHIPS no worse (:func:`shipped_not_worse`). same_net_doubled_wire:
    the compact pose un-flings R1 and ships soft 1 -> 3 in the production lens
    (the decaps end up far from the pin they bypass); refused, the pick stays."""
    return (tuple(cand[3][:2]) <= tuple(chosen[3][:2])
            and flung_companions(cand, ctx.circuit) < flung_companions(chosen, ctx.circuit)
            and shipped_not_worse(ctx.spec, cand[0], chosen[0]))


def comb_after_label(ctx, chosen) -> bool:
    return last_resort_labels(chosen) > 0


def _tiers(lex) -> tuple:
    return tuple(lex[:3])


def shipped_not_worse(spec, alt_combo, chosen_combo, *, strictly: bool = False) -> bool:
    """The sheet ``alt_combo`` SHIPS against the one ``chosen_combo`` ships:
    (lethal, HARD, soft) no higher, lexicographically, in the selector's lens,
    the ink lens and the production scorer, and no short kind (net merge,
    overlay, crossing, wire over a pin stub) higher on the final emit.
    ``strictly`` also asks for a strict gain in one lens, or on the selector's
    whole lex. Unmeasurable declines: every caller widens the pick set."""
    from . import ship_guard as sg
    from .registry_frames import _final_frame_shorts
    better = False
    for lens in (sg.shipped_diag_lex, sg.shipped_ink_lex, sg.shipped_prod_lex):
        a, c = lens(spec, alt_combo), lens(spec, chosen_combo)
        if a is None or c is None or _tiers(a) > _tiers(c):
            return False
        better = (better or _tiers(a) < _tiers(c)
                  or (lens is sg.shipped_diag_lex and a < c))
    sa, sc = _final_frame_shorts(spec, alt_combo), _final_frame_shorts(spec, chosen_combo)
    if sa is None or sc is None or any(x > y for x, y in zip(sa, sc, strict=True)):
        return False
    return better or not strictly


def comb_beats_label(ctx, cand, chosen) -> bool:
    """The comb candidate against an incumbent that fell back on labels: no more
    last-resort labels, and the sheet it SHIPS strictly better
    (:func:`shipped_not_worse`). The comb's guard declines the candidate-frame
    overlay count because its legacy improvement is that count falling; here the
    shipped sheet's shorts are held instead (max38641: ``{comb_planner}`` reads
    overlay 0 -> 3 and ships them, refused)."""
    if last_resort_labels(chosen) == 0 or last_resort_labels(cand) > last_resort_labels(chosen):
        return False
    return shipped_not_worse(ctx.spec, cand[0], chosen[0], strictly=True)


def label_joined_nets(build) -> frozenset:
    """The nets ``build`` connects by NAME: two or more labels of one net (a
    single label on a wired net is a port name, not a connection). Power nets,
    which are drawn with symbols, are not counted."""
    res = build[1]
    render = getattr(res, "net_render", None) or {}
    per_net = Counter(lb.net for lb in res.geometry.labels)
    return frozenset(net for net, n in per_net.items()
                     if n >= 2 and render.get(net) != "power")


def rescue_armed(chosen) -> bool:
    """The pick left a label standing in for a crossed wire: the rescue looks
    for a closure that keeps the wire."""
    return last_resort_labels(chosen) > 0


def seeds_fewer_labels(base, chosen) -> bool:
    """A base candidate worth re-folding from: fewer last-resort labels than the pick."""
    return last_resort_labels(base) < last_resort_labels(chosen)


def wire_on_family(build, circuit) -> int:
    """Wires over a foreign pin, a pin stub or through a body — the
    exemption-free quartet of ``_family``. The shipped lenses exempt a wire
    through its OWN part's body, so a closure that "keeps a wire" by drawing it
    through the IC reads clean there (lm2662 ``{connection_aware_orient}``:
    N_CAPP and N_CAPM straight through U1, shipped lex (0, 0, 0, 2))."""
    from .scoring import _orient_override_metrics
    return sum(_orient_override_metrics(build[1], circuit)[1:])


def closure_keeps_wires(ctx, alt, chosen) -> bool:
    """``alt`` instead of a pick that fell back on a label: the nets it connects
    by name are a PROPER SUBSET of the pick's — some net goes back to wires and
    none goes the other way (tps56a37 ``{joint_power_annotation, pin_anchor}``
    wires MODE, PG and FB but puts SW, the switch node, on labels: fewer nets by
    count, refused) — with candidate-frame lethal / HARD and the wire-on family
    not worse, the netlist partition not measured as changed (#770), and the
    shipped sheet no worse."""
    from .registry_frames import _netlist_preserved_or_unknown
    if not rescue_armed(chosen) or alt[0] == chosen[0]:
        return False
    if not label_joined_nets(alt) < label_joined_nets(chosen):   # a proper subset
        return False
    if alt[3][0] > chosen[3][0] or alt[3][1] > chosen[3][1]:
        return False
    if wire_on_family(alt, ctx.circuit) > wire_on_family(chosen, ctx.circuit):
        return False
    return (_netlist_preserved_or_unknown(alt[1], ctx.spec) is not False
            and shipped_not_worse(ctx.spec, alt[0], chosen[0]))


def wired_fold_candidate(ctx, chosen, pool):
    """The fold candidate — accepted or declined — that keeps the most wires
    and passes :func:`closure_keeps_wires`, or ``None``. Ordered by nets on
    labels, serial lex, honest area, then the combo's flags, so the result is a
    pure function of the spec. Only already-built candidates are weighed."""
    if not rescue_armed(chosen):
        return None
    seen, ranked = set(), []
    for t in pool:
        k = tuple(sorted(t[0].items()))
        if k in seen or t[0] == chosen[0]:
            continue
        seen.add(k)
        if label_joined_nets(t) < label_joined_nets(chosen):
            ranked.append(((len(label_joined_nets(t)), tuple(t[3]), t[2], k), t))
    for _, t in sorted(ranked, key=lambda r: r[0]):
        if closure_keeps_wires(ctx, t, chosen) and keeps_names_and_floor(ctx, t, chosen):
            return t
    return None


def _strictly_cleaner(ctx, alt, chosen) -> bool:
    """The family rescue's own test: (lethal, HARD, family) strictly lower,
    lethal and HARD each not worse."""
    from .registry_frames import _family
    af, cf = _family(ctx, alt), _family(ctx, chosen)
    return af < cf and af[0] <= cf[0] and af[1] <= cf[1]


def keeps_names_and_floor(ctx, alt, chosen) -> bool:
    """A closure the rescue may take: it drops no port name the pick draws, and
    its shipped sheet holds the legibility floor's tier lex (the #2035 guard).
    tps546c25: the closure that wires BOOT is the pick without ``port_labels`` —
    GOSNS, PMB_ADDR and SMB_ALERT lose their names and the floor's lens reads
    HARD 0 -> 1. A wire is not bought with a name."""
    from .layer3_judgment.detectors import _dropped_port_nets
    from .registry_select import _legibility_not_worse
    if not (_dropped_port_nets(alt[1], ctx.circuit)
            <= _dropped_port_nets(chosen[1], ctx.circuit)):
        return False
    return _legibility_not_worse(ctx.spec, alt[0], chosen[0])


def rescue(ctx, chosen, *, runs, cheap_best, pool, built, build, fold, stop):
    """The wire-first rescue: from a pick that left a last-resort label, re-fold
    from the seeds that might keep the wire and take what does.

    Seeds: every base candidate with fewer last-resort labels than the pick; the
    orient seed; ``pin_anchor`` composed onto the pick and onto the base pick
    (tps56a37: the fold added ``port_labels`` on the way, and the closure that
    wires MODE, PG and FB is the base pick's, ``{decap_anchor, pin_anchor,
    fb_divider}``). A seed's end closure is taken when it is strictly cleaner by
    the family rescue's own test (timer_555_pwm: the ``decap_anchor`` seed leaves
    no last-resort label and its closure clears the pick's overlay short) or
    passes :func:`closure_keeps_wires`; then every candidate a fold built —
    here or in the family rescue (``pool``) — is weighed by
    :func:`wired_fold_candidate`. Whatever is taken also has to keep every port
    name and the legibility floor (:func:`keeps_names_and_floor`). ``built``
    gains only what is TAKEN: the ship-frame floors fall back over that list,
    and a seed this rescue built and refused must not become their fallback.
    Unarmed, or out of budget: the pick, untouched."""
    if not rescue_armed(chosen) or stop():
        return chosen
    combos = [t[0] for t in runs if t[0] != cheap_best[0] and seeds_fewer_labels(t, chosen)]
    combos.append({"connection_aware_orient": True})
    combos += [{**c, "pin_anchor": True} for c in (chosen[0], cheap_best[0])
               if not c.get("pin_anchor")]
    seen_keys, weighed = {tuple(sorted(chosen[0].items()))}, list(pool)
    for combo in combos:
        k = tuple(sorted(combo.items()))
        if k in seen_keys or stop():
            continue
        seen_keys.add(k)
        try:
            seed = build(combo)
        except Exception:
            continue
        if seed is None:
            continue
        seen: list = []
        alt = fold(seed, seen)
        weighed += [seed, *seen, alt]
        if ((_strictly_cleaner(ctx, alt, chosen) or closure_keeps_wires(ctx, alt, chosen))
                and keeps_names_and_floor(ctx, alt, chosen)):
            chosen = alt
            built.append(alt)
    alt = wired_fold_candidate(ctx, chosen, weighed)
    if alt is not None:
        chosen = alt
        built.append(alt)
    return chosen
