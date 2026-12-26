"""Which poses a part may take while the placement repair loop moves it (#908).

The rules are SilkRein's own (:mod:`placement_check`), asked of many candidate poses at
once:

* the courtyard stays inside the board outline and off its cutouts, and the pads and the
  courtyard keep the board's copper-to-edge distance;
* courtyards on one side do not overlap (touching is legal: the clearance is inside the
  box), and a through-hole part's pads do not land in a courtyard on the other side, nor in
  one on its own side where they stick out of the part's own;
* no footprint or pad in a rule area that bars it, and no wired pad in one that bars
  tracks: the router could not join it without breaking the rule;
* pads keep the net classes' clearance to other parts' pads. A ``(clearance x)`` of a pad's
  own, or else of its footprint, goes in place of the classes', also where it is the
  smaller; of two the larger counts, and never less than the board's minimum;
* pads keep that clearance to the tracks, vias and drawings already on the board. Moving a
  part does not move copper, so a pad set down on another net's track is a short the router
  cannot remove;
* a hole keeps the board's hole rules, both ways round: a part's pads off the holes of
  other parts and vias, and its own holes off other copper and other holes.

What KiCad counts between a hole and copper or another hole, measured with kicad-cli
10.0.9: copper beside a plated hole of its own net is no error, beside an unplated hole it
always is; two round holes are too close whatever their nets, and a slot is not held to
that distance. An unplated hole without a copper ring is held to the hole rule alone by
KiCad; here pads keep their copper clearance to it as well, where that is more. An unplated
slot is milled, so copper keeps the board edge's distance from it.

All of it is asked of the real outlines, at the start as well as of each candidate: a pad's
copper at its angle (:mod:`quench_shapes`), the courtyard as drawn, the outline's slanted
sides. Boxes only say which pairs are worth that. So a board that is clean at the start gets
no pose that breaks a rule above; where an outline can only be known to hold the copper, it
is held against a candidate but excuses none.

Not looked at: zones, dimensions, tables and pictures on copper, a via's other shape on an
inner layer, and the rules of a ``.kicad_dru`` file beyond its hole rules. Rule areas are
still asked of boxes.

A board may start with a violation. A move may then leave a pair of parts, or a part and a
track, as bad as it is or better, never worse: no two pieces of copper that were apart may
touch, and there may be no more pads at fault nor a larger sum of what they lack. A part
that starts off the board may move only to a place that is less so.

"Not worse than at the start", "less off the board" and the exemption of a courtyard that
covers half the board are adapted from KiCadRoutingTools
(``py_placer/placement/quench.py``, ``legality.py``), MIT License,
Copyright (c) 2026 drandyhaas — see THIRD_PARTY_NOTICES.md.
"""
from __future__ import annotations

from collections.abc import Collection

import numpy as np

from .footprint_geom import _rotate2
from .placement_board import BoardPart
from .quench_board import Pose, RepairBoard
from .quench_clearance import Clearance
from .quench_kernels import Box, _hull, _shift, box_gap, box_line_distance, inside
from .quench_shapes import Outlines, gaps, turn

_TOL_MM = 1e-3                 # placement_check's
# A courtyard this much of the board is a frame round the design (a module's outline),
# not a body other parts must keep out of.
_FRAME_SHARE = 0.5
_STEP_SHARE = 0.004            # of its radius a circle strays from a 36-sided polygon
_OFF_THE_BOARD = 1000.0        # mm; outweighs any overhang


class Legality:
    """The rules above for one board. ``poses`` is the live placement and is shared with
    the caller, which changes it as parts move; the start is copied here."""

    def __init__(self, board: RepairBoard, poses: dict[str, Pose]):
        self.board, self.poses, self.start = board, poses, dict(poses)
        placed = board.placed
        if placed.outline is None:
            msg = "the board has no Edge.Cuts outline"
            raise ValueError(msg)
        self.outline: Box = placed.outline
        self.edge_mm = placed.edge_clearance_mm
        self._bits = {ly: 1 << i for i, ly in enumerate(
            dict.fromkeys(["F.Cu", "B.Cu", *placed.copper_layers]))}
        self.clearance = Clearance(board, poses, self._mask)
        self._number = {r: i for i, r in enumerate(placed.parts)}
        self._boxes: dict[tuple[str, float], tuple[Box, Box | None, Box | None]] = {}
        # one row per part, kept up to date by _follow: its courtyard, and the box of its
        # drilled pads (nan for a part without)
        self._yards, self._drilled = (np.full((len(placed.parts), 4), np.nan) for _ in "ab")
        self._put: dict[str, Pose] = {}
        # the drawn courtyards, for the pairs whose boxes overlap
        self._drawn, self._drawn_over = _courtyards(list(placed.parts.values()))
        self._drawn_now = self._drawn.corners.copy()
        self._follow()
        area = max(1e-9, _area(self.outline))
        self.frames = {r for r in placed.parts if _area(self.courtyard(r)) >= _FRAME_SHARE * area}
        self._front = np.array([p.side == "F" for p in placed.parts.values()])
        self._body = np.array([r not in self.frames for r in placed.parts])
        self.walls = [np.array([(*a, *b) for a, b in zip(poly, poly[1:] + poly[:1], strict=True)])
                       for poly in (*([placed.outline_polygon] if placed.outline_polygon else []),
                                    *placed.cutouts)]

    # --- one part's shapes ---------------------------------------------------

    def _mask(self, layers) -> int:
        if "*.Cu" in layers:
            return -1
        outer = {"F.Cu", "B.Cu"} if "F&B.Cu" in layers else set()
        return sum(self._bits.get(ly, 0) for ly in {*layers, *outer})

    def part(self, ref: str) -> BoardPart:
        return self.board.placed.parts[ref]

    def _follow(self) -> None:
        """Takes over what has moved in :attr:`poses` since the last question."""
        for ref, pose in self.poses.items():
            if self._put.get(ref) == pose:
                continue
            i, at = self._number[ref], np.array([pose[0], pose[1]] * 2)
            yard, _pads, drilled = self._shape(ref, pose[2])
            self._yards[i] = at + yard
            self._drilled[i] = np.nan if drilled is None else at + drilled
            self.clearance.put(ref, pose)
            own = self._drawn.part(slice(i, i + 1))
            self._drawn_now[own] = turn(self._drawn.corners[own], pose[2]) + np.array(pose[:2])
            self._put[ref] = pose

    def yards(self) -> np.ndarray:
        """Every part's courtyard, in the order of the board's parts."""
        self._follow()
        return self._yards

    def _shape(self, ref: str, rot: float) -> tuple[Box, Box | None, Box | None]:
        """``(courtyard, box of the pads, box of the drilled pads)`` about the part's place.
        The last is what a part shows to the other side of the board."""
        if (ref, rot) not in self._boxes:
            part = self.part(ref)
            x0, y0, x1, y1 = part.courtyard_local
            pts = [_rotate2(x, y, rot) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
            pads = self._pad_boxes(ref, rot)
            drilled = [b for p, b in zip(part.pads, pads, strict=True)
                       if p.through and p.hole_radius > 0]
            self._boxes[ref, rot] = (_hull([(*p, *p) for p in pts]),
                                     _hull(pads) if pads else None,
                                     _hull(drilled) if drilled else None)
        return self._boxes[ref, rot]

    def _pad_boxes(self, ref: str, rot: float) -> list[Box]:
        return [tuple(b) for b in self.clearance.pads.turned(ref, rot).boxes.tolist()]

    def local_courtyard(self, ref: str, rot: float) -> Box:
        return self._shape(ref, rot)[0]

    def courtyard(self, ref: str) -> Box:
        x, y, rot = self.poses[ref]
        b = self.local_courtyard(ref, rot)
        return (b[0] + x, b[1] + y, b[2] + x, b[3] + y)

    # --- the rules, each a mask over candidate positions at one rotation -------

    def legal(self, ref: str, xs, ys, rot: float, exclude: Collection[str] = ()) -> np.ndarray:
        """``True`` per candidate ``(xs[i], ys[i], rot)`` that breaks no rule. ``exclude``:
        parts taken off the board for this question."""
        self._follow()
        xs, ys = np.asarray(xs, float), np.asarray(ys, float)
        ok = np.zeros(len(xs), bool)
        for i in range(0, len(xs), 4096):       # bounds the size of the pairwise arrays
            idx = np.arange(i, min(i + 4096, len(xs)))
            for rule in (self._on_board, self._courtyards_clear, self._outside_rule_areas,
                         self._pads_clear, self._tracks_clear):
                if not len(idx):
                    break
                idx = idx[rule(ref, xs[idx], ys[idx], rot, exclude)]
            ok[idx] = True
        return ok

    def _outside(self, box: np.ndarray, keep: float) -> np.ndarray:
        """By how much each box ``(n, 4)`` misses ``keep`` mm of room to the board's edge and
        its cutouts, 0 when it has it; a box that crosses one is off the board."""
        x0, y0, x1, y1 = self.outline
        sides = (x0 + keep - box[:, 0], y0 + keep - box[:, 1],
                 box[:, 2] + keep - x1, box[:, 3] + keep - y1)
        out = sum(np.maximum(s - _TOL_MM, 0.0) for s in sides)
        if not self.walls:
            return out
        inner = box + np.array([_TOL_MM, _TOL_MM, -_TOL_MM, -_TOL_MM])
        for lines in self.walls:
            near = box_line_distance(inner, lines).min(axis=1)
            out += np.maximum(keep - near, 0.0) + np.where(near <= 0.0, _OFF_THE_BOARD, 0.0)
        placed = self.board.placed
        mid = np.stack([(box[:, 0] + box[:, 2]) / 2, (box[:, 1] + box[:, 3]) / 2], axis=1)
        off = np.zeros(len(box), bool)
        if placed.outline_polygon:
            off |= ~inside(mid, placed.outline_polygon)
        for cutout in placed.cutouts:
            off |= inside(mid, cutout)
        return out + np.where(off, _OFF_THE_BOARD, 0.0)

    def _overhang(self, ref: str, xs, ys, rot: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """``(off, near, tight)``: how far each pose is off the board, how much its pads lack
        of the distance to the board's edge, and how much its courtyard lacks of it."""
        yard = _shift(self.local_courtyard(ref, rot), xs, ys)
        hull = self._shape(ref, rot)[1]
        near = np.zeros(len(xs)) if hull is None else self._outside(
            _shift(hull, xs, ys), self.edge_mm)
        return self._outside(yard, 0.0), near, self._outside(yard, self.edge_mm)

    def _pads_near_edge(self, ref: str, pose: Pose) -> bool:
        """Is the copper itself too near a slanted or inner edge, or off the board? The box
        of the pads says so too early."""
        lines = np.concatenate(self.walls).reshape(-1, 2, 2)
        edge = Outlines([[([tuple(p) for p in ends], 0.0)] for ends in lines.tolist()])
        copper, rows = self.clearance.pads.copper, self.clearance.pads.rows[ref]
        turned, corners = self.clearance.pads.turned(ref, pose[2]), copper.corners.copy()
        middle = (turned.boxes[:, :2] + turned.boxes[:, 2:]) / 2 + np.array(pose[:2])
        if self._outside(np.tile(middle, 2), 0.0).any():
            return True
        corners[copper.part(rows)] = turned.corners
        pads, walls = np.meshgrid(np.arange(rows.start, rows.stop), np.arange(len(lines)))
        which = np.arange(pads.size)
        gap = gaps(copper, corners, edge, edge.corners, (pads.ravel(), walls.ravel()), which,
                   np.tile(np.array(pose[:2]), (pads.size, 1)))
        return bool(gap.min() < self.edge_mm - _TOL_MM)

    def _on_board(self, ref, xs, ys, rot, _exclude) -> np.ndarray:
        """A pad at the edge distance is legal, but leaves the track and the via that join
        it no way out along the edge. So a courtyard keeps that distance too, unless the part
        began nearer the edge (a connector does): it then gets no nearer."""
        off, near, tight = self._overhang(ref, xs, ys, rot)
        if not (off.any() or near.any() or tight.any()):
            return np.ones(len(xs), bool)
        x, y, r = pose = self.poses[ref]
        now_off, now_near, now_tight = (float(v[0]) for v in self._overhang(
            ref, np.array([x]), np.array([y]), r))
        broken = off + near
        ok = (((broken == 0) | (broken < now_off + now_near - _TOL_MM))
              & (tight <= now_tight + _TOL_MM))
        if self.walls and now_near > 0 and not self._pads_near_edge(ref, pose):
            ok &= near == 0
        return ok

    def _overlaps(self, ref: str, xs, ys, rot: float,
                  exclude: Collection[str]) -> tuple[np.ndarray, list[tuple[int, int]]]:
        """How deep each candidate is in each courtyard it must stay out of, ``(n, pairs)``. A
        pair is the numbers of two parts: for two courtyards minus one and the other part, and
        else the part with the holes and the one with the courtyard."""
        me = self._number[ref]
        yard, _pads, through = self._shape(ref, rot)
        own = _shift(yard, xs, ys)
        rest = self._body.copy()
        rest[[me, *(self._number[r] for r in exclude)]] = False
        same = rest & (self._front == self._front[me])
        far = rest & ~same
        out = _sticks_out(self._drilled, self._yards)
        # drilled pads keep out of the courtyards of the other side, and of their own side
        # where they are outside the courtyard that would keep them out there
        drilled = (far & ~np.isnan(self._drilled[:, 0])) | (same & out)
        checks = [(own, self._yards[same]), (own, self._drilled[drilled])]
        pairs = [(-1, int(i)) for i in np.nonzero(same)[0]]
        pairs += [(int(i), me) for i in np.nonzero(drilled)[0]]
        if through:
            under = rest if _sticks_out(np.array([through]), np.array([yard]))[0] else far
            checks.append((_shift(through, xs, ys), self._yards[under]))
            pairs += [(me, int(i)) for i in np.nonzero(under)[0]]
        deep = [np.maximum(-box_gap(mine, theirs), 0.0) for mine, theirs in checks]
        deep = np.concatenate(deep, axis=1)
        mine, here = self._drawn_now.copy(), self._drawn.part(slice(me, me + 1))
        mine[here] = turn(self._drawn.corners[here], rot)
        for col in np.nonzero((deep >= _TOL_MM).any(axis=0))[0]:       # so do the boxes
            n = np.nonzero(deep[:, col] >= _TOL_MM)[0]
            at, (holed, yard) = np.stack([xs[n], ys[n]], axis=1), pairs[col]
            if holed < 0:
                gap = gaps(self._drawn, mine, self._drawn, self._drawn_now,
                           (np.array([me]), np.array([yard])), np.zeros(len(n), int), at)
            else:
                gap = self._drilled_gap(ref, rot, at, holed, mine if yard == me else self._drawn_now,
                                        yard)
            deep[n, col] = np.maximum(0.0, -gap)
        return deep, pairs

    def _drilled_gap(self, ref: str, rot: float, at: np.ndarray, holed: int, yards: np.ndarray,
                     yard: int) -> np.ndarray:
        """From the drilled pads of the part ``holed`` to the courtyard of the part ``yard``, one of
        which is ``ref`` at each of ``at``: the least distance at each place."""
        pads, now = self.clearance.pads, self.clearance.now
        rows, corners = np.nonzero((pads.owner == holed) & (pads.radius > 0))[0], now.corners
        if yard == self._number[ref]:
            apart = now.at[rows][None] - at[:, None]
        else:
            corners = corners.copy()
            corners[pads.copper.part(pads.rows[ref])] = pads.turned(ref, rot).corners
            apart = np.repeat(at[:, None], len(rows), axis=1)
        gap = gaps(pads.copper, corners, self._drawn, yards, (rows, np.full(len(rows), yard)),
                   np.tile(np.arange(len(rows)), len(at)), apart.reshape(-1, 2))
        return gap.reshape(len(at), -1).min(axis=1)

    def _surely(self, me: int, deep: float, pair: tuple[int, int]) -> bool:
        """Is the overlap ``deep`` of a :meth:`_overlaps` pair real where the parts are now? For a
        drilled pad that is its hole in the courtyard, which is what KiCad reports."""
        holed, yard = pair
        if holed < 0:
            return deep - self._drawn_over[me] - self._drawn_over[yard] >= _TOL_MM
        pads, now = self.clearance.pads, self.clearance.now
        rows = np.nonzero((pads.owner == holed) & (pads.radius > 0))[0]
        gap = gaps(pads.hole, now.hole_corners, self._drawn, self._drawn_now,
                   (rows, np.full(len(rows), yard)), np.arange(len(rows)), now.at[rows])
        return bool((gap - pads.radius[rows] <= -self._drawn_over[yard]).any())

    def _courtyards_clear(self, ref, xs, ys, rot, exclude) -> np.ndarray:
        if ref in self.frames:
            return np.ones(len(xs), bool)
        deep, _pairs = self._overlaps(ref, xs, ys, rot, exclude)
        if (deep < _TOL_MM).all():
            return np.ones(len(xs), bool)
        x, y, r = self.poses[ref]
        now, pairs = self._overlaps(ref, np.array([x]), np.array([y]), r, exclude)
        excused = now[0] >= _TOL_MM
        for i in np.nonzero(excused & (deep >= _TOL_MM).any(axis=0))[0]:
            excused[i] = self._surely(self._number[ref], now[0, i], pairs[i])
        return ((deep < _TOL_MM) | ((deep <= now[0]) & excused)).all(axis=1)

    def _outside_rule_areas(self, ref, xs, ys, rot, _exclude) -> np.ndarray:
        """Boxes against the area's box: stricter than KiCad on a slanted area, never
        looser. An area the part started in does not hold it."""
        ok = np.ones(len(xs), bool)
        part = self.part(ref)
        layers = [self._mask(("*.Cu",) if p.through else p.layers) for p in part.pads]
        yard, boxes = self.local_courtyard(ref, rot), self._pad_boxes(ref, rot)
        for area in self.board.placed.keepouts:
            bars_body = area.bars_footprints_on(part.side)
            barred = [box for p, box, on in zip(part.pads, boxes, layers, strict=True)
                      if on & self._mask(area.layers)
                      and ("pads" in area.bars or ("tracks" in area.bars and p.net))]
            if area.owner == ref or not (bars_body or barred):
                continue
            pts = area.outline
            box = np.array([[min(p[0] for p in pts), min(p[1] for p in pts),
                             max(p[0] for p in pts), max(p[1] for p in pts)]])
            start = self._at_start(ref, box)
            for mine in ([yard] if bars_body else []) + barred:
                if not start:
                    ok &= (box_gap(_shift(mine, xs, ys), box) > -_TOL_MM)[:, 0]
        return ok

    def _at_start(self, ref: str, box: np.ndarray) -> bool:
        x, y, rot = self.start[ref]
        at = _shift(self.local_courtyard(ref, rot), np.array([x]), np.array([y]))
        return bool(box_gap(at, box)[0, 0] <= -_TOL_MM)

    # --- copper and holes: quench_clearance --------------------------------------

    def _pads_clear(self, ref, xs, ys, rot, exclude) -> np.ndarray:
        return self.clearance.pads_clear(ref, xs, ys, rot, exclude)

    def _tracks_clear(self, ref, xs, ys, rot, _exclude) -> np.ndarray:
        return self.clearance.tracks_clear(ref, xs, ys, rot)

    def _start_shortfall(self, a: str, b: str) -> float:
        return self.clearance.start_shortfall(a, b)

    # --- two parts changing places --------------------------------------------

    def can_swap(self, a: str, b: str) -> bool:
        """May ``a`` and ``b`` take each other's pose? Only for two parts of one footprint
        on one side with equal courtyards: the space they fill is then the same, so what is
        left to ask is whether the nets now at each place clear what is round them."""
        pa, pb = self.part(a), self.part(b)
        if (pa.footprint != pb.footprint or pa.side != pb.side
                or not np.allclose(pa.courtyard_local, pb.courtyard_local, atol=_TOL_MM)):
            return False
        self._follow()
        for ref, other in ((a, b), (b, a)):
            x, y, rot = self.poses[other]
            at = (np.array([x]), np.array([y]), rot)
            if not (self._pads_clear(ref, *at, (other,))[0]
                    and self._tracks_clear(ref, *at, ())[0]):
                return False
        return self.clearance.pair_clear(a, self.poses[b], b, self.poses[a])


def _courtyards(parts: list[BoardPart]) -> tuple[Outlines, np.ndarray]:
    """Each part's courtyard as it is drawn, about its place, and how much larger it may be
    here. One of four corners is exact. Any other may be a curve that was cut in steps of
    10 degrees, and is grown by what a step can leave out."""
    rows, over = [], []
    for part in parts:
        x0, y0, x1, y1 = part.courtyard_local
        pieces = part.courtyard_pieces_local or [[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]]
        grow = 0.0 if len(pieces) == 1 and len(pieces[0]) <= 4 else (
            _STEP_SHARE * max(x1 - x0, y1 - y0) / 2)
        rows.append([(piece, grow) for piece in pieces])
        over.append(grow)
    return Outlines(rows), np.array(over)


def _sticks_out(inner: np.ndarray, outer: np.ndarray) -> np.ndarray:
    """Per row, is the first box partly outside the second? No for a row of nan."""
    return ((inner[:, :2] < outer[:, :2] - _TOL_MM) | (inner[:, 2:] > outer[:, 2:] + _TOL_MM)
            ).any(axis=1)


def _area(b: Box) -> float:
    return (b[2] - b[0]) * (b[3] - b[1])
