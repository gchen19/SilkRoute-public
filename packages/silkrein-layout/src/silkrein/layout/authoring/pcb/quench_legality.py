"""Which poses a part may take while the placement repair loop moves it (#908).

The rules are SilkRein's own (:mod:`placement_check`), asked of many candidate poses at
once:

* the courtyard stays inside the board outline and off its cutouts, and the pads and the
  courtyard keep the board's copper-to-edge distance;
* courtyards on one side do not overlap (touching is legal: the clearance is inside the
  box), and a through-hole part's pads do not land in a courtyard on the other side;
* no footprint or pad in a rule area that bars it, and no wired pad in one that bars
  tracks: the router could not join it without breaking the rule;
* pads keep the net classes' clearance to other parts' pads;
* pads keep that clearance to the tracks, vias and drawings already on the board. Moving a
  part does not move copper, so a pad set down on another net's track is a short the router
  cannot remove;
* a hole keeps the board's hole rules, both ways round: a part's pads off the holes of
  other parts and vias, and its own holes off other copper and other holes.

What KiCad counts between a hole and copper or another hole, measured with kicad-cli
10.0.9: copper beside a plated hole of its own net is no error, beside an unplated hole it
always is; two round holes are too close whatever their nets, and a slot is not held to
that distance. An unplated hole without a copper ring is held to the hole rule alone by
KiCad; here pads keep their copper clearance to it as well, where that is more.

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
from .quench_clearance import Clearance, pad_box
from .quench_kernels import Box, _hull, _shift, box_gap, box_line_distance, inside

_TOL_MM = 1e-3                 # placement_check's
# A courtyard this much of the board is a frame round the design (a module's outline),
# not a body other parts must keep out of.
_FRAME_SHARE = 0.5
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
            pads = [pad_box(p, rot) for p in part.pads]
            drilled = [b for p, b in zip(part.pads, pads, strict=True) if p.through]
            self._boxes[ref, rot] = (_hull([(*p, *p) for p in pts]),
                                     _hull(pads) if pads else None,
                                     _hull(drilled) if drilled else None)
        return self._boxes[ref, rot]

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

    def _overhang(self, ref: str, xs, ys, rot: float) -> tuple[np.ndarray, np.ndarray]:
        """``(broken, tight)``: how far each pose is off the board or has a pad too near its
        edge, and how much its courtyard lacks of the same distance."""
        yard = _shift(self.local_courtyard(ref, rot), xs, ys)
        broken = self._outside(yard, 0.0)
        if (hull := self._shape(ref, rot)[1]) is not None:
            broken = broken + self._outside(_shift(hull, xs, ys), self.edge_mm)
        return broken, self._outside(yard, self.edge_mm)

    def _on_board(self, ref, xs, ys, rot, _exclude) -> np.ndarray:
        """A pad at the edge distance is legal, but leaves the track and the via that join
        it no way out along the edge. So a courtyard keeps that distance too, unless the part
        began nearer the edge (a connector does): it then gets no nearer."""
        broken, tight = self._overhang(ref, xs, ys, rot)
        if not (broken.any() or tight.any()):
            return np.ones(len(xs), bool)
        x, y, r = self.poses[ref]
        now_broken, now_tight = (float(v[0]) for v in self._overhang(
            ref, np.array([x]), np.array([y]), r))
        return (((broken == 0) | (broken < now_broken - _TOL_MM))
                & (tight <= now_tight + _TOL_MM))

    def _overlaps(self, ref: str, xs, ys, rot: float, exclude: Collection[str]) -> np.ndarray:
        """How deep each candidate is in each courtyard it must stay out of: ``(n, pairs)``."""
        me = self._number[ref]
        yard, _pads, through = self._shape(ref, rot)
        own = _shift(yard, xs, ys)
        rest = self._body.copy()
        rest[[me, *(self._number[r] for r in exclude)]] = False
        same = rest & (self._front == self._front[me])
        far = rest & ~same
        checks = [(own, self._yards[same]),
                  (own, self._drilled[far & ~np.isnan(self._drilled[:, 0])])]
        if through:
            checks.append((_shift(through, xs, ys), self._yards[far]))
        return np.concatenate([np.maximum(-box_gap(mine, theirs), 0.0)
                               for mine, theirs in checks], axis=1)

    def _courtyards_clear(self, ref, xs, ys, rot, exclude) -> np.ndarray:
        if ref in self.frames:
            return np.ones(len(xs), bool)
        deep = self._overlaps(ref, xs, ys, rot, exclude)
        if (deep < _TOL_MM).all():
            return np.ones(len(xs), bool)
        x, y, r = self.poses[ref]
        now = self._overlaps(ref, np.array([x]), np.array([y]), r, exclude)[0]
        return ((deep < _TOL_MM) | (deep <= now)).all(axis=1)

    def _outside_rule_areas(self, ref, xs, ys, rot, _exclude) -> np.ndarray:
        """Boxes against the area's box: stricter than KiCad on a slanted area, never
        looser. An area the part started in does not hold it."""
        ok = np.ones(len(xs), bool)
        part = self.part(ref)
        layers = [self._mask(("*.Cu",) if p.through else p.layers) for p in part.pads]
        yard = self.local_courtyard(ref, rot)
        for area in self.board.placed.keepouts:
            bars_body = area.bars_footprints_on(part.side)
            pad_boxes = [pad_box(p, rot) for p, on in zip(part.pads, layers, strict=True)
                         if on & self._mask(area.layers)
                         and ("pads" in area.bars or ("tracks" in area.bars and p.net))]
            if area.owner == ref or not (bars_body or pad_boxes):
                continue
            pts = area.outline
            box = np.array([[min(p[0] for p in pts), min(p[1] for p in pts),
                             max(p[0] for p in pts), max(p[1] for p in pts)]])
            start = self._at_start(ref, box)
            for mine in ([yard] if bars_body else []) + pad_boxes:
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


def _area(b: Box) -> float:
    return (b[2] - b[0]) * (b[3] - b[1])
