"""#3437 — comb one side of an IC: fan its companions out together, then draw the wires.

``pin_pose`` (#3382) hangs ONE two-pin companion on the IC pin it serves. It
wires the net and the blind judge still prefers the sheet without it: a
resistor standing above its pin's row spans three pin rows, so the part is
wedged among its IC's pins and its captions land on its neighbours. One part
posed alone has no room, and nothing moves what already stands there.

This module plans a whole side at once. For the pins that leave one side of a
hub (a part of :data:`pin_pose.HUB_PINS` pins or more):

* every two-pin companion of the side's signal pins, and the decoupler of each
  of its supply pins, gets a **slot**: a depth out from the pin column, a pose
  (standing above its pin's row when its other pad goes to a rail, hanging
  below when it goes to ground, on the pin's axis otherwise) and a caption
  slot on its outward side (:func:`slot_boxes`);
* slots are handed out first-fit, nearest depth first, against everything
  already handed out: bodies, captions, the glyph on each far pad, each pin's
  row wire, the label or glyph of every pin that is not combed, and the parts
  that stay where they are. Two parts never span each other's row wire, so the
  result is a staircase: an upper pin's standing part nearer the IC than a
  lower pin's, mirrored for hanging parts. The order matters, so the fit is
  run over many orders (:func:`_solve`) and the plan that places the most
  parts at the least total depth is taken;
* an ``R`` whose far pad feeds one more part to ground or a rail (a
  compensation ``R``-``C``) takes that part with it, as one chain;
* the placer's own small parts that stand in a slot are shifted out of the
  column (:func:`evictions`, an ``open_lanes`` seed); a part a motif placed, or
  a big one, is planned round instead.

The plan is replayed by the mechanisms already there: the chains are
``pin_pose`` chain items (``"U1.6=up.R3:20.32,down.R4:7.62"``, spec ``draw``
entries generated at build time), the shifts are the ``open_lanes`` seed. Both
are recorded in the lever combo, so the sheet a user receives is one build.
The captions themselves are placed by the serializer's occupancy search, in
the room the plan left for them.

:func:`search` (behind :data:`ENABLED`) runs after the lane search and before
the single-part pose search, on the sides that carry a net still on labels.
One side per build; a plan is kept under the rule a lane shift is kept under
(``open_lanes.step_refusal``: strictly fewer nets joined by name and no new
one, no LETHAL, HARD or short gained in any lens, no port name dropped, no
drawn crossing, ...), with two differences. The sheet may grow by
:data:`MAX_AREA_GROWTH` instead of ``open_lanes.MAX_AREA_GROWTH``: room is the
point. And a plan one of whose chains declined is not kept: that part is
where the placer left it, in or beside a column planned without it.

Bounds: :data:`MAX_TRIALS` builds per search; depths :data:`D0` to
:data:`MAX_DEPTH`; :data:`PERM_MAX` / :data:`SAMPLES` orders per side.
"""
from __future__ import annotations

import itertools
import random

#: A/B switch. ``False``: the selector never plans (a recorded plan still applies).
#: ON. On the routine corpus it keeps two plans, six nets off labels (lt3045
#: ILIM, PG, SET; mcu_decoupling_congestion IO0, IO1, IO2), puts none on, and
#: gains no LETHAL or HARD in any lens. The blind judge preferred the combed
#: sheet on both (2-0, both orders, four identical controls clean); two sheets
#: are evidence, not a gate. On the other sheets with nets on labels the plan
#: is refused by the keep rule or one of its chains declines; see the issue.
ENABLED = True
#: Builds one search may spend on one sheet.
MAX_TRIALS = 6
#: The ink bounding box of the sheet may grow by this fraction at most. The
#: lane search allows a quarter; a comb is allowed to double the sheet.
MAX_AREA_GROWTH = 1.0
#: The nearest slot to the pin column, the depth grid, the furthest slot (mm).
D0 = 10.16
STEP = 2.54
MAX_DEPTH = 81.28
#: What a pin that is not combed keeps clear in front of it (its glyph or label).
BAND = 7.62
#: Caption character advance (mm) at the default 1.27 mm text size.
CHAR = 1.1
#: Half the height a row wire keeps clear.
ROW_MARGIN = 1.0
#: The run past the last part of a row that carries the row's net name.
LABEL_STUB = 3.81
#: The wire between a series part and the part hanging off its far pad.
LINK_GAP = 2.54
#: A decoupler this near (mm, Manhattan) a supply pin of the side is that pin's.
NEAR_DECAP = 30.0
#: Every order of up to this many parts is tried; above it, :data:`SAMPLES` drawn ones.
PERM_MAX = 5
SAMPLES = 150
#: The furthest an evicted part is shifted, in lanes.
EVICT_LANES = 30
#: Set to a list to collect what the search tried. ``None`` collects nothing.
TRACE: list | None = None

_NATURAL = {"rail": "up", "gnd": "down"}
_VERB = {"up": "shunt_up", "down": "shunt_down"}


def _hit(a, b) -> bool:
    return (a[0] < b[2] - 1e-6 and a[2] > b[0] + 1e-6
            and a[1] < b[3] - 1e-6 and a[3] > b[1] + 1e-6)


# --- the box model -----------------------------------------------------------

def slot_boxes(it: dict, pose: str, d: float) -> list:
    """The boxes ``(u0, y0, u1, y1)`` a companion takes in pose ``pose`` at
    depth ``d``: ``u`` is millimetres out from the pin column, ``y`` the sheet's.
    Body with its leads, the caption slot, the glyph or stub on the far pad,
    a supply rail's glyph on the near pad, and the part chained to the far pad."""
    y, span, hw = it["y"], it["span"], it["hw"]
    glyph = it["kind"] != "sig"
    out = []
    if pose == "series":
        # on the pin's axis; the far pad's glyph points outward, on the row
        out.append((d + 0.5, y - hw, d + span - 0.5, y + hw))
        cw = max(span, it["cap_w"])
        mid = d + span / 2.0
        out.append((mid - cw / 2.0, y - hw - 3.0, mid + cw / 2.0, y + hw + 3.0))
        if it.get("link"):
            out += slot_boxes(it["link"], _NATURAL[it["link"]["kind"]], d + span + LINK_GAP)
            out.append((d + span, y - ROW_MARGIN, d + span + LINK_GAP, y + ROW_MARGIN))
        else:
            reach = max(3.81, it["name_w"] + 2.54) if glyph else 2.54
            out.append((d + span, y - 1.27, d + span + reach, y + 1.27))
        return out
    s = -1.0 if pose == "up" else 1.0
    far = y + s * span
    lo, hi = sorted((y + s * 1.1, far))
    out.append((d - hw, lo, d + hw, hi))
    mid = y + s * span / 2.0
    out.append((d + hw + 0.3, mid - 3.4, d + hw + 0.3 + it["cap_w"], mid + 3.4))
    lo, hi = sorted((far, far + s * (5.0 if glyph else 2.54)))
    gw = (max(2.54, it["name_w"]) if glyph else 2.54) / 2.0
    out.append((d - gw, lo, d + gw, hi))
    if it["own_glyph"]:
        gw = max(2.54, CHAR * len(it["net"])) / 2.0
        lo, hi = sorted((y - s * 1.1, y - s * 5.0))
        out.append((d - gw, lo, d + gw, hi))
    return out


def _row_boxes(y: float, d: float, name_len: int) -> tuple:
    """What a pin's row takes when its last part is at depth ``d``: the wire,
    and past it the net's name (a label on the wire's outward end, its text
    above the wire)."""
    return ((0.0, y - ROW_MARGIN, d, y + ROW_MARGIN),
            (d, y - 2.2, d + LABEL_STUB + CHAR * name_len, y + ROW_MARGIN))


def _poses(it: dict) -> tuple:
    if it.get("link"):
        return ("series",)
    if it["kind"] != "sig":
        return (_NATURAL[it["kind"]], "series")
    # a capacitor lying on the axis has its captions inside its plates
    return ("down", "up", "series") if it["ref"][:1] == "C" else ("series", "down", "up")


def _first_fit(order, static, d0: float) -> dict:
    """``{ref: (pose, depth)}`` — each part of ``order`` at the nearest depth
    its boxes and its row wire clear everything placed before it."""
    placed = list(static)             # (u0, y0, u1, y1, row y or None)
    rows: dict = {}                   # row y -> [(depth, pose)]
    names: dict = {}                  # row y -> len(net name)
    out: dict = {}
    for it in order:
        y = it["y"]
        mine = rows.get(y, [])
        series_at = next((dd for dd, pp in mine if pp == "series"), None)
        best = None
        for pose in _poses(it):
            if best is not None:
                break                 # a later pose only when the one before it has no slot
            d = d0
            while d <= MAX_DEPTH and (series_at is None or d < series_at):
                # a series part ends its row's chain: nothing of the row beyond it
                ok = pose != "series" or (series_at is None and all(dd < d for dd, _p in mine))
                if ok:
                    bx = slot_boxes(it, pose, d)
                    reach = max([d, *(dd for dd, _p in mine)])
                    own = () if it["own_glyph"] else _row_boxes(y, reach, len(it["net"]))
                    if pose == "series" or series_at is not None:
                        own = own[:1]     # the row's net ends on the series part
                    ok = not any(
                        (b[4] != y and any(_hit(r, b) for r in own))
                        or any(_hit(c, b) for c in bx) for b in placed)
                if ok:
                    ok = not any(
                        y2 != y and any(_hit(c, r) for c in bx for r in _row_boxes(
                            y2, max(dd for dd, _p in lst), names[y2])[:1 if any(
                                pp == "series" for _d, pp in lst) else 2])
                        for y2, lst in rows.items())
                if ok:
                    best = (pose, d, bx)
                    break
                d = round(d + STEP, 2)
        if best is None:
            continue
        pose, d, bx = best
        out[it["ref"]] = (pose, d)
        placed += [(*b, y) for b in bx]
        if not it["own_glyph"]:
            rows.setdefault(y, []).append((d, pose))
            names[y] = len(it["net"])
    return out


def _solve(items: list, static: list, d0: float = D0) -> tuple:
    """``(solution, orders tried)`` — the best first-fit over orders: most
    parts placed, fewest off their natural pose, least total depth. The first
    order is the staircase's own (rail parts top down, ground parts bottom
    up); every order when there are few parts, a fixed sample otherwise."""
    def cost(sol):
        return (len(items) - len(sol),
                sum(1 for it in items if it["ref"] in sol
                    and sol[it["ref"]][0] != _NATURAL.get(it["kind"], sol[it["ref"]][0])),
                round(sum(d for _p, d in sol.values()), 2))

    seed = ([i for i in items if i["kind"] == "rail"]
            + sorted((i for i in items if i["kind"] == "gnd"), key=lambda i: -i["y"])
            + [i for i in items if i["kind"] == "sig"])
    if len(items) <= PERM_MAX:
        orders = itertools.permutations(seed)
    else:
        rng = random.Random(",".join(i["ref"] for i in seed))
        orders = [seed, *(rng.sample(seed, len(seed)) for _ in range(SAMPLES))]
    best, best_cost, tried = {}, None, 0
    for order in orders:
        tried += 1
        sol = _first_fit(order, static, d0)
        c = cost(sol)
        if best_cost is None or c < best_cost:
            best, best_cost = sol, c
    return best, tried


# --- reading the sheet ---------------------------------------------------------

def _motif_owned(res) -> set:
    """Refs some Layer-2 template placed (the decoupler's included)."""
    return {r for e in (getattr(res, "layer2", None) or {}).get("engaged", ()) or ()
            for r in e.get("owns_refs", ()) or ()}


def _span(part, catalog) -> float:
    from ..sch.geometry import pin_world_position
    from ._util import _lib_id
    pads = [str(p) for p in catalog.pin_numbers(_lib_id(part))]
    a = pin_world_position(part, pads[0], catalog)
    b = pin_world_position(part, pads[1], catalog)
    return round(abs(a[0] - b[0]) + abs(a[1] - b[1]), 2)


def _half_width(res, ref: str) -> float:
    bb = res.ref_bboxes.get(ref)
    return 1.27 if not bb else max(1.02, min(bb[2] - bb[0], bb[3] - bb[1]) / 2.0)


class _Sheet:
    """The census of one shipped build that every side's plan reads."""

    def __init__(self, res, circuit):
        from silkroute.core.authoring.sch.net_roles import is_ground_net, is_power_net

        from . import open_lanes
        self.res, self.circuit = res, circuit
        self.pins, _on, self.movable = open_lanes._census(res, circuit)
        self.nets = {n.name: [(r, str(p)) for r, p in n.nodes] for n in circuit.nets}
        self.pin_net = {(r, p): n for n, nodes in self.nets.items() for r, p in nodes}
        self.value = {p.ref: str(getattr(p, "value", "") or "") for p in circuit.parts}
        self.on_labels = (frozenset(open_lanes.converted_nets((None, res)))
                          & open_lanes._labels(res))
        self.owned = _motif_owned(res)
        self.ground, self.power = is_ground_net, is_power_net

    def rail(self, net: str) -> bool:
        return self.power(net) or self.ground(net)

    def other_net(self, ref: str, net: str) -> str:
        return next((n for (r, _p), n in sorted(self.pin_net.items())
                     if r == ref and n != net), "")

    def kind(self, other: str) -> str:
        return "gnd" if self.ground(other) else "rail" if self.power(other) else "sig"

    def cap_w(self, ref: str) -> float:
        return CHAR * max(len(ref), len(self.value.get(ref, ""))) + 1.0

    def item(self, ref: str, hub: str, pad: str, net: str, y: float, covered: bool) -> dict:
        other = self.other_net(ref, net)
        return {"ref": ref, "hub": hub, "pad": pad, "net": net, "y": y,
                "kind": self.kind(other), "other": other,
                "span": _span(self.res.parts[ref], self.res.catalog),
                "hw": _half_width(self.res, ref), "cap_w": self.cap_w(ref),
                "name_w": CHAR * len(other),
                "own_glyph": self.power(net) and not covered}

    def sides(self) -> list:
        """``[(hub, side, rows)]`` for every hub side with pins: ``side`` is
        +1 / -1 (the pins leave rightward / leftward), ``rows`` the pins top
        down as ``(y, tip x, pad, net)``. ICs before connectors."""
        from ..sch.geometry import pin_outward_unit, pin_world_position
        from .pin_pose import _CONNECTOR, HUB_PINS
        res, out = self.res, []
        hubs = sorted((r for r, k in self.pins.items() if k >= HUB_PINS and r in res.parts),
                      key=lambda r: (r[:1] in _CONNECTOR, r))
        for hub in hubs:
            rows: dict = {1: [], -1: []}
            for (r, pad), net in sorted(self.pin_net.items()):
                if r != hub:
                    continue
                try:
                    tip = pin_world_position(res.parts[hub], pad, res.catalog)
                    ox, oy = pin_outward_unit(res.parts[hub], pad, res.catalog)
                except Exception:
                    continue
                if abs(ox) >= abs(oy):
                    rows[1 if ox > 0 else -1].append((round(tip[1], 2), round(tip[0], 2), pad, net))
            out += [(hub, side, sorted(rs)) for side, rs in sorted(rows.items()) if rs]
        return out


def _row_companions(sheet: _Sheet, hub: str, rows: list, pad: str, net: str, y: float,
                    taken: set) -> list:
    """The parts that get a slot on the row of ``hub.pad``."""
    res, nodes = sheet.res, sheet.nets[net]

    def free(r):
        return sheet.pins.get(r, 0) == 2 and sheet.movable(r) and r not in taken

    if sheet.ground(net):
        return []
    if sheet.power(net):
        # the decouplers standing at this supply pin, not the rail's every part
        out = []
        for r, _p in nodes:
            if not free(r) or not sheet.ground(sheet.other_net(r, net)):
                continue
            cx, cy = res.parts[r].at_mm
            dist, nearest = min((abs(cy - y2) + abs(cx - x2), p2)
                                for y2, x2, p2, n2 in rows if n2 == net)
            if nearest == pad and dist <= NEAR_DECAP:
                out.append(r)
        return list(dict.fromkeys(out))
    if sum(1 for r, _p in nodes if r == hub) != 1:
        return []                     # a net on several pins of the hub is a bus, not a row
    return list(dict.fromkeys(r for r, _p in nodes if free(r)))


def _link(sheet: _Sheet, it: dict, taken: set) -> dict | None:
    """The part chained to ``it``'s far pad: its far net has that one more
    two-pin part, which goes on to ground or a rail."""
    net = it["other"]
    if it["kind"] != "sig" or not net:
        return None
    rest = [(r, p) for r, p in sheet.nets.get(net, ()) if r != it["ref"]]
    if len(rest) != 1:
        return None
    ref = rest[0][0]
    if sheet.pins.get(ref, 0) != 2 or not sheet.movable(ref) or ref in taken:
        return None
    link = sheet.item(ref, it["hub"], it["pad"], net, it["y"], covered=True)
    return link if link["kind"] != "sig" else None


def plan_side(sheet: _Sheet, hub: str, side: int, rows: list, taken: set) -> dict | None:
    """The plan of one hub side, or ``None`` when it places nothing:
    ``{"hub", "side", "tip_x", "items", "skipped", "orders"}``. Each item
    carries its ``pose`` and ``depth``."""
    res = sheet.res
    tip_x = side * max(side * x for _y, x, _p, _n in rows)
    items, static, skipped, mine = [], [], [], set()
    for y, _x, pad, net in rows:
        comps = _row_companions(sheet, hub, rows, pad, net, y, taken | mine)
        covered = all(r in comps for r, p in sheet.nets[net] if (r, p) != (hub, pad))
        row_items = [sheet.item(r, hub, pad, net, y, covered) for r in comps]
        for it in row_items:
            link = _link(sheet, it, taken | mine | set(comps))
            if link is not None and len(row_items) == 1:
                it["link"] = link
                mine.add(link["ref"])
        mine |= set(comps)
        if row_items:
            items += row_items
        else:
            # a glyph, or the net's name when the build draws it as a label
            named = (getattr(res, "net_render", None) or {}).get(net) != "power"
            band = max(BAND, 5.08 + CHAR * len(net) + 1.27) if named else BAND
            static.append((0.0, y - ROW_MARGIN, band, y + ROW_MARGIN, None))
    if not items:
        return None
    def stays(ref):
        """The box of a part that stays where it is, captions and glyphs allowed for."""
        bb = res.ref_bboxes.get(ref)
        if bb is None:
            return None
        u0, u1 = sorted((side * (bb[0] - tip_x), side * (bb[2] - tip_x)))
        if u1 <= 0:
            return None
        two = sheet.pins.get(ref, 0) == 2
        gx = 1.27 + (sheet.cap_w(ref) if two else 0.0)
        gy = 3.81 if two else 1.27
        return (u0 - gx, bb[1] - gy, u1 + gx, bb[3] + gy, None)

    def evictable(ref):
        return sheet.movable(ref) and ref not in sheet.owned

    # what stays where it is: big parts and parts a motif placed (the placer's
    # own small parts are evicted afterwards)
    static += [b for ref in sorted(res.ref_bboxes) if ref != hub and ref not in mine
               and not evictable(ref) and (b := stays(ref)) is not None]
    tried = 0
    while True:
        sol, n = _solve(items, static)
        tried += n
        # a part with no slot that cannot be evicted either stays in the column:
        # the rest is planned again round it
        stuck = [it for it in items if it["ref"] not in sol and not evictable(it["ref"])]
        skipped += [it["ref"] for it in items if it["ref"] not in sol]
        items = [it for it in items if it["ref"] in sol]
        if not stuck or not items:
            break
        static += [b for it in stuck if (b := stays(it["ref"])) is not None]
    done = []
    for it in items:
        it["pose"], it["depth"] = sol[it["ref"]]
        done.append(it)
    if not done:
        return None
    return {"hub": hub, "side": side, "tip_x": tip_x, "items": done, "skipped": skipped,
            "orders": tried}


def plan_refs(plan: dict) -> set:
    """Every part a plan poses."""
    return ({i["ref"] for i in plan["items"]}
            | {i["link"]["ref"] for i in plan["items"] if i.get("link")})


# --- the plan as combo values --------------------------------------------------

def chains(plan: dict) -> dict:
    """``{"HUB.PAD": [(verb, ref, gap), ...]}`` — the plan as ``pin_pose``
    chain items: per pin its parts nearest first, each with the wire run that
    precedes it."""
    by_pin: dict = {}
    for it in plan["items"]:
        by_pin.setdefault(it["pad"], []).append(it)
    out: dict = {}
    for pad, its in by_pin.items():
        its.sort(key=lambda i: (i["pose"] == "series", i["depth"]))
        steps, at = [], 0.0
        for it in its:
            steps.append((it["pose"], it["ref"], round(it["depth"] - at, 2)))
            at = it["depth"]
            if it["pose"] == "series" and it.get("link"):
                steps.append((_NATURAL[it["link"]["kind"]], it["link"]["ref"], LINK_GAP))
        out[f"{plan['hub']}.{pad}"] = steps
    return out


def evictions(sheet: _Sheet, plan: dict) -> dict:
    """``{ref: (dx, dy)}`` — the placer's own small parts standing where the
    plan puts a part, a caption or a row wire, each shifted by whole lanes to
    the nearest place clear of the plan and of every other part."""
    res, side, tip_x = sheet.res, plan["side"], plan["tip_x"]
    posed = plan_refs(plan)
    env, depth = [], {}
    for it in plan["items"]:
        if not it["own_glyph"]:
            depth[it["y"]] = max(depth.get(it["y"], 0.0), it["depth"])
        for b in slot_boxes(it, it["pose"], it["depth"]):
            x0, x1 = sorted((tip_x + side * b[0], tip_x + side * b[2]))
            env.append((x0, b[1], x1, b[3]))
    for y, d in depth.items():
        x0, x1 = sorted((tip_x, tip_x + side * d))
        env.append((x0, y - ROW_MARGIN, x1, y + ROW_MARGIN))
    fixed = {r: bb for r, bb in res.ref_bboxes.items() if bb is not None and r not in posed}

    def padded(ref, bb, dx=0.0, dy=0.0):
        gy = 3.81 if sheet.pins.get(ref, 0) == 2 else 1.27
        return (bb[0] - 1.27 + dx, bb[1] - gy + dy, bb[2] + 1.27 + dx, bb[3] + gy + dy)

    lanes = range(-EVICT_LANES, EVICT_LANES + 1)
    shifts = sorted(((i * STEP, j * STEP) for i in lanes for j in lanes if i or j),
                    key=lambda v: (abs(v[0]) + abs(v[1]), v))
    seed: dict = {}
    for ref in sorted(fixed):
        bb = fixed[ref]
        if (not sheet.movable(ref) or ref in sheet.owned
                or not any(_hit(padded(ref, bb), e) for e in env)):
            continue
        for dx, dy in shifts:
            box = padded(ref, bb, dx, dy)
            if any(_hit(box, e) for e in env) or any(
                    r2 != ref and _hit(box, b2) for r2, b2 in fixed.items()):
                continue
            seed[ref] = (round(dx, 2), round(dy, 2))
            fixed[ref] = (bb[0] + dx, bb[1] + dy, bb[2] + dx, bb[3] + dy)
            break
    return seed


def describe(plan: dict) -> str:
    """One line for a trace or a report."""
    def one(i):
        link = f"+{i['link']['ref']}" if i.get("link") else ""
        return f"{i['ref']}{link}@{i['pad']}({i['net']})={i['pose']}{i['depth']:g}"
    return (f"{plan['hub']} side {plan['side']:+d}: " + ", ".join(one(i) for i in plan["items"])
            + (f"; no slot for {plan['skipped']}" if plan["skipped"] else ""))


# --- the search ----------------------------------------------------------------

def _declines(res) -> int:
    return sum(1 for r in getattr(getattr(res, "diag", None), "records", ()) or ()
               if r.component == "user_pose" and r.decision == "declined")


def _trial_combo(sheet: _Sheet, combo: dict, plan: dict) -> dict:
    """``combo`` with ``plan`` added: its chains on ``pin_pose``, and on
    ``open_lanes`` its evictions, less any earlier shift of a part it poses."""
    from . import open_lanes, pin_pose
    posed = plan_refs(plan)
    seed = {r: v for r, v in open_lanes.decode(combo.get("open_lanes")).items()
            if r not in posed}
    for ref, (dx, dy) in evictions(sheet, plan).items():
        px, py = seed.get(ref, (0.0, 0.0))
        seed[ref] = (round(px + dx, 2), round(py + dy, 2))
    value = pin_pose.encode_chains({**pin_pose.decode_chains(combo.get("pin_pose")),
                                    **chains(plan)})
    # #1866 turns ``label_outward_justify`` on by itself for a spec with
    # ``draw`` entries; a generated chain is one, so the combo says it.
    return {**combo, "pin_pose": value, "open_lanes": open_lanes.encode(seed),
            "label_outward_justify": True}


def _judge(ctx, plan, combo, current, base_area):
    """``(shipped build, refusal)`` of one trial combo; ``None`` keeps it."""
    from . import open_lanes
    res = open_lanes.shipped(ctx.spec, combo)
    if res is None:
        why = "no build"
    elif _declines(res) > _declines(current[1]):
        why = "a planned chain declined"
    elif not open_lanes._labels(res) < open_lanes._labels(current[1]):
        why = ("no net comes off labels"
               if open_lanes._labels(res) >= open_lanes._labels(current[1])
               else "puts another net on labels")
    else:
        # the comb's own area bound, through the lane search's test
        scaled = base_area * (1.0 + MAX_AREA_GROWTH) / (1.0 + open_lanes.MAX_AREA_GROWTH)
        why = open_lanes.step_refusal(ctx, (combo, res), current, scaled)
    if TRACE is not None:
        TRACE.append({"plan": describe(plan), "pin_pose": combo.get("pin_pose"),
                      "open_lanes": combo.get("open_lanes"),
                      "port_labels": bool(combo.get("port_labels")), "outcome": why or "kept"})
    return res, why


def search(ctx, combo: dict, base_area: float, stop=lambda: False) -> dict:
    """``combo`` with a comb for each hub side that carries a net still on
    labels and whose plan passes; ``combo`` itself when none is kept, the
    search is off, or the combo already carries poses. A side is planned
    whole or not at all (one part posed alone is #3382, and the judge's answer
    to it is on record); a plan refused only for a port name is tried once
    more with ``port_labels`` on."""
    from . import open_lanes
    if not ENABLED or combo.get("pin_pose") is not None or stop():
        return combo
    cur_res = open_lanes.shipped(ctx.spec, combo)
    if cur_res is None:
        return combo
    cur_combo, taken, tried, spent = combo, set(), set(), 0
    while spent < MAX_TRIALS and not stop():
        sheet = _Sheet(cur_res, ctx.circuit)
        todo = [(hub, side, rows) for hub, side, rows in sheet.sides()
                if (hub, side) not in tried
                and any(net in sheet.on_labels for _y, _x, _p, net in rows)]
        kept = None
        for hub, side, rows in todo:
            if spent >= MAX_TRIALS or stop():
                break
            tried.add((hub, side))
            plan = plan_side(sheet, hub, side, rows, taken)
            if plan is None:
                continue
            trials = [_trial_combo(sheet, cur_combo, plan)]
            while trials and kept is None:
                trial = trials.pop()
                spent += 1
                res, why = _judge(ctx, plan, trial, (cur_combo, cur_res), base_area)
                if why is None:
                    kept = (trial, res, plan)
                elif why.startswith("drops a port name") and not trial.get("port_labels"):
                    trials.append({**trial, "port_labels": True})
            if kept is not None:
                break
        if kept is None:
            return cur_combo
        cur_combo, cur_res = kept[0], kept[1]
        taken |= plan_refs(kept[2])
    return cur_combo
