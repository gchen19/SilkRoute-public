"""The copper and the holes of a part against everything they must keep away from, for the
placement repair loop (#908): the pads of other parts, and the tracks, vias and drawings on
the board. :mod:`quench_legality` says what the rules are.

A pad is a box. A hole is a box grown by its radius: a point for a round one, the centre
line for a slot. Each rule is a :class:`_Kind`, an array of the distances one part has at
many candidate poses, and :func:`_no_worse` holds those against what the part had at the
start.
"""
from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass

import numpy as np
from silkrein.core.authoring.hole_room import pad_hole_need

from .footprint_geom import _rotate2
from .placement_board import BoardPad, _rotated_size
from .quench_board import Pose, RepairBoard
from .quench_kernels import Box, _hull, _shift, box_gap, box_line_distance, inside

_TOL_MM = 1e-3                 # placement_check's
_SHORT_TOL_MM = 4e-4           # KiCad's DRC forgives 0.0005 mm
_TOUCH_MM = 1e-6
_CELLS = 400_000               # of one pairwise array


@dataclass
class _Kind:
    """One rule between the pads of a part and other copper: ``(poses, pads, others)``."""
    short: np.ndarray            # what is missing of the distance; not above 0 for none
    gap: np.ndarray

    def bad(self) -> np.ndarray:
        return self.short > _SHORT_TOL_MM


def _kind(gap: np.ndarray, need: np.ndarray) -> _Kind:
    """``need``: ``(pads, others)``, minus infinity where the rule does not hold."""
    return _Kind(need[None] - gap, gap)


def _tally(kinds: Collection[_Kind], first: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """``(count, sum)`` of the violations with each group of others, ``(poses, groups)``;
    ``first``: the column each group begins at."""
    bad = [k.bad() for k in kinds]
    count = sum(b.sum(axis=1) for b in bad)
    total = sum(np.where(b, k.short, 0.0).sum(axis=1) for k, b in zip(kinds, bad, strict=True))
    return np.add.reduceat(count, first, axis=1), np.add.reduceat(total, first, axis=1)


def _no_worse(new: dict[str, _Kind], owner: np.ndarray, start: Callable[[], dict[str, _Kind]],
              start_owner: np.ndarray, seen: np.ndarray) -> np.ndarray:
    """Per pose: is it at least as good as the start against each other thing? ``owner``
    names what each column of ``new`` belongs to, in rising order. ``start`` gives the
    rules at the start, by the same names, for the columns ``start_owner``; ``seen`` are
    those ``new`` has. A rule that ``new`` lacks is broken nowhere there.

    As good: no two pieces touch that were apart, and with each other thing there are no
    more violations and they do not sum to more."""
    ok = np.ones(len(new["copper"].gap), bool)
    at_fault = np.logical_or.reduce([k.bad().any(axis=(1, 2)) for k in new.values()])
    if not at_fault.any():
        return ok
    idx = np.nonzero(at_fault)[0]
    new, old = {n: _Kind(k.short[idx], k.gap[idx]) for n, k in new.items()}, start()
    names, first = np.unique(owner, return_index=True)
    start_names, start_first = np.unique(start_owner, return_index=True)
    column = np.searchsorted(start_names, names)
    (count, total), (count0, total0) = _tally(new.values(), first), _tally(
        old.values(), start_first)
    good = ((count <= count0[:, column]) & (total <= total0[:, column] + _TOL_MM)).all(axis=1)
    for rule, k in new.items():
        good &= ~(k.bad() & (k.gap <= _TOUCH_MM)
                  & (old[rule].gap[:, :, seen] > _TOL_MM)).any(axis=(1, 2))
    ok[idx] = good
    return ok


class _Pads:
    """Every pad of the board, in the order of its parts: one row each."""

    def __init__(self, board: RepairBoard, mask: Callable[[Collection[str]], int]):
        placed, floors = board.placed, board.floors
        self.parts = placed.parts
        pads = [(i, p) for i, part in enumerate(placed.parts.values()) for p in part.pads]
        names = {"": 0}
        self.nets = names
        self.owner = np.array([i for i, _p in pads], int)
        self.net = np.array([names.setdefault(p.net, len(names)) for _i, p in pads], int)
        # a hole with no copper still keeps copper of every layer away
        self.layers = np.array([-1 if p.through else mask(p.layers) for _i, p in pads], np.int64)
        self.clear = np.array([max(placed.min_clearance_mm, placed.net_class(p.net)["clearance"])
                               for _i, p in pads])
        self.radius = np.array([p.hole_radius if p.through else 0.0 for _i, p in pads])
        self.round = np.array([p.through and p.slot_local == (0.0, 0.0) for _i, p in pads], bool)
        # what the hole must keep to a track or a via, and a via's hole to this pad's copper
        lead = [pad_hole_need(floors, p.kind, p.drill_mm)[1] for _i, p in pads]
        self.lead = np.array(lead)
        self.via = np.array([need if p.through else floors["via_hole_clearance"]
                             for need, (_i, p) in zip(lead, pads, strict=True)])
        first = np.cumsum([0, *(len(part.pads) for part in placed.parts.values())])
        self.rows = {ref: slice(int(a), int(b)) for ref, a, b in
                     zip(placed.parts, first[:-1], first[1:], strict=True)}
        self.number = {ref: i for i, ref in enumerate(placed.parts)}
        self._shapes: dict[tuple[str, float], tuple[np.ndarray, np.ndarray]] = {}

    def shape(self, ref: str, rot: float) -> tuple[np.ndarray, np.ndarray]:
        """``(boxes, holes)`` of a part's pads about its own place, ``(pads, 4)`` each."""
        if (ref, rot) not in self._shapes:
            pads = self.parts[ref].pads
            self._shapes[ref, rot] = (
                np.array([pad_box(p, rot) for p in pads], float).reshape(-1, 4),
                np.array([hole_line(p, rot) for p in pads], float).reshape(-1, 4))
        return self._shapes[ref, rot]


def pad_box(pad: BoardPad, rot: float) -> Box:
    cx, cy = _rotate2(*pad.copper_local_at, rot)
    w, h = _rotated_size(*pad.local_size, rot)
    return (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)


def hole_line(pad: BoardPad, rot: float) -> Box:
    """The hole is this box grown by its radius: a point, or a slot's centre line."""
    cx, cy = _rotate2(*pad.local_at, rot)
    dx, dy = _rotate2(*pad.slot_local, rot)
    return (cx - abs(dx), cy - abs(dy), cx + abs(dx), cy + abs(dy))


class _Lines:
    """The copper that no part carries: one row per straight piece, sorted by item."""

    def __init__(self, board: RepairBoard, pads: _Pads, mask: Callable[[Collection[str]], int]):
        tracks = sorted((t for t in board.tracks if mask(t.layers)), key=lambda t: t.item)
        number: dict[tuple[int, ...], int] = {}
        self.item = np.array([number.setdefault(t.item, len(number)) for t in tracks], int)
        self.lines = np.array([(*t.start, *t.end) for t in tracks], float).reshape(-1, 4)
        self.half = np.array([t.half_width for t in tracks])
        self.layers = np.array([mask(t.layers) for t in tracks], np.int64)
        self.net = np.array([pads.nets.setdefault(t.net, len(pads.nets)) for t in tracks], int)
        self.clear = np.array([board.placed.net_class(t.net)["clearance"] for t in tracks])
        self.drill = np.array([t.drill / 2 for t in tracks])
        self.areas: dict[int, list[np.ndarray]] = {}
        for a in board.areas:
            if a.item in number:
                self.areas.setdefault(number[a.item], []).append(np.array(a.corners, float))
        # what a pad must be near to be near the piece; the inside of a drawing counts
        x, y = np.sort(self.lines[:, [0, 2]], axis=1), np.sort(self.lines[:, [1, 3]], axis=1)
        self.reach = np.stack([x[:, 0] - self.half, y[:, 0] - self.half,
                               x[:, 1] + self.half, y[:, 1] + self.half], axis=1)
        for i, polygons in self.areas.items():
            pts = np.concatenate(polygons)
            self.reach[self.item == i] = (*pts.min(axis=0), *pts.max(axis=0))


class Clearance:
    """The rules between copper and copper and holes. The caller tells :meth:`put` where
    each part is; where they were when this was made is the start."""

    def __init__(self, board: RepairBoard, poses: dict[str, Pose],
                 mask: Callable[[Collection[str]], int]):
        self.floors = board.floors
        self.pads = _Pads(board, mask)
        self.lines = _Lines(board, self.pads, mask)
        self.start = dict(poses)
        n = len(self.pads.owner)
        self.boxes, self.holes = np.zeros((n, 4)), np.zeros((n, 4))
        for ref, pose in poses.items():
            self.put(ref, pose)
        self.boxes0, self.holes0 = self.boxes.copy(), self.holes.copy()
        needs = (self.pads.clear, self.lines.clear, self.pads.lead, self.pads.via)
        # nothing further off than this matters to any rule
        self._far = max(self.floors["pad_hole_to_hole"], self.floors["via_hole_to_hole"],
                        *(float(v.max()) for v in needs if len(v)))

    def put(self, ref: str, pose: Pose) -> None:
        at = np.array([pose[0], pose[1]] * 2)
        boxes, holes = self.pads.shape(ref, pose[2])
        rows = self.pads.rows[ref]
        self.boxes[rows], self.holes[rows] = boxes + at, holes + at

    def _mine(self, ref: str, xs, ys, rot: float) -> tuple[np.ndarray, np.ndarray]:
        """``(poses, pads, 4)`` of the part's pads and of their holes."""
        at = np.stack([xs, ys, xs, ys], axis=1)[:, None]
        boxes, holes = self.pads.shape(ref, rot)
        return at + boxes, at + holes

    def _start_of(self, ref: str) -> tuple[np.ndarray, np.ndarray]:
        x, y, rot = self.start[ref]
        return self._mine(ref, np.array([x]), np.array([y]), rot)

    # --- to other parts --------------------------------------------------------

    def _to_pads(self, ref: str, mine: tuple[np.ndarray, np.ndarray], others: np.ndarray,
                 boxes: np.ndarray, holes: np.ndarray) -> dict[str, _Kind]:
        """The rules between ``ref`` at ``mine`` and the pads ``others`` at ``boxes``."""
        p, a, b = self.pads, self.pads.rows[ref], others
        foreign = (p.net[a][:, None] != p.net[b][None]) | (p.net[a] == 0)[:, None]
        meet = (p.layers[a][:, None] & p.layers[b][None]) != 0
        ra, rb = p.radius[a], p.radius[b]
        none = -np.inf
        out = {"copper": _kind(_gaps(mine[0], boxes), np.where(
            foreign & meet, np.maximum(p.clear[a][:, None], p.clear[b][None]), none))}
        rule = self.floors["min_hole_clearance"]
        if rb.any():
            out["copper to hole"] = _kind(_gaps(mine[0], holes) - rb, np.where(
                foreign & (rb > 0) & (p.layers[a] != 0)[:, None], rule, none))
        if ra.any():
            out["hole to copper"] = _kind(_gaps(mine[1], boxes) - ra[:, None], np.where(
                foreign & (ra > 0)[:, None] & (p.layers[b] != 0), rule, none))
        if ra.any() and rb.any():
            out["hole to hole"] = _kind(_gaps(mine[1], holes) - ra[:, None] - rb, np.where(
                p.round[a][:, None] & p.round[b][None], self.floors["pad_hole_to_hole"], none))
        return out

    def pads_clear(self, ref: str, xs, ys, rot: float, exclude: Collection[str]) -> np.ndarray:
        p = self.pads
        others = np.nonzero(~np.isin(p.owner, [p.number[r] for r in (ref, *exclude)]))[0]
        return self._judge(
            ref, xs, ys, rot, others, _join(self.boxes, self.holes, p.radius)[others], p.owner,
            lambda mine, rows: self._to_pads(ref, mine, rows, self.boxes[rows], self.holes[rows]),
            lambda rows: self._to_pads(ref, self._start_of(ref), rows, self.boxes0[rows],
                                       self.holes0[rows]),
            lambda rows: (rows, p.owner[rows]))

    def _judge(self, ref: str, xs, ys, rot: float, others: np.ndarray, reach: np.ndarray,
               owner: np.ndarray, now: Callable, start: Callable, columns: Callable) -> np.ndarray:
        """:func:`_no_worse` for the poses and the rows ``others`` that are near each other.
        ``now(mine, rows)`` and ``start(rows)`` give the rules, and ``columns(rows)`` which
        column of them is what, and whose: two rising arrays."""
        ok = np.ones(len(xs), bool)
        own = self.pads.rows[ref]
        if own.start == own.stop or not len(others):
            return ok
        boxes, holes = self.pads.shape(ref, rot)
        hull = _hull(_join(boxes, holes, self.pads.radius[own]))
        near = box_gap(_shift(hull, xs, ys), reach) < self._far
        others, poses = others[near.any(axis=0)], np.nonzero(near.any(axis=1))[0]
        if not len(poses):
            return ok
        # at the start a near thing counts whole, also where no candidate comes to it
        whole = np.nonzero(np.isin(owner, owner[others]))[0]
        (here, whose), (there, whose0) = columns(others), columns(whole)
        seen = np.searchsorted(there, here)
        step = max(1, _CELLS // (len(boxes) * len(others)))
        for i in range(0, len(poses), step):
            at = poses[i:i + step]
            ok[at] = _no_worse(now(self._mine(ref, xs[at], ys[at], rot), others), whose,
                               lambda: start(whole), whose0, seen)
        return ok

    def _pair(self, a: str, pa: Pose, b: str, pb: Pose) -> dict[str, _Kind]:
        """The rules between two parts, ``a`` at ``pa`` and ``b`` at ``pb``."""
        mine = self._mine(a, np.array([pa[0]]), np.array([pa[1]]), pa[2])
        theirs = self._mine(b, np.array([pb[0]]), np.array([pb[1]]), pb[2])
        rows = self.pads.rows[b]
        return self._to_pads(a, mine, np.arange(rows.start, rows.stop), theirs[0][0], theirs[1][0])

    def pair_clear(self, a: str, pa: Pose, b: str, pb: Pose) -> bool:
        """Do ``a`` at ``pa`` and ``b`` at ``pb`` clear each other as well as at the start?"""
        rows = self.pads.rows[b]
        n = rows.stop - rows.start
        if not n or not len(self.pads.shape(a, pa[2])[0]):
            return True
        one = np.zeros(n, int)
        return bool(_no_worse(self._pair(a, pa, b, pb), one, lambda: self._pair(
            a, self.start[a], b, self.start[b]), one, np.arange(n))[0])

    def start_shortfall(self, a: str, b: str) -> float:
        """What two parts lack of their distances at the start, summed over their pads."""
        kinds = self._pair(a, self.start[a], b, self.start[b])
        return float(sum(k.short[k.bad()].sum() for k in kinds.values()))

    # --- to tracks, vias and drawings --------------------------------------------

    def _to_lines(self, ref: str, mine: tuple[np.ndarray, np.ndarray],
                  use: np.ndarray) -> dict[str, _Kind]:
        """The rules between ``ref`` at ``mine`` and the items the rows ``use`` make up."""
        p, t, a = self.pads, self.lines, self.pads.rows[ref]
        foreign = (p.net[a][:, None] != t.net[use][None]) | (p.net[a] == 0)[:, None]
        meet = foreign & ((p.layers[a][:, None] & t.layers[use][None]) != 0)
        ra, rv, none = p.radius[a], t.drill[use], -np.inf
        first = np.unique(t.item[use], return_index=True)[1]
        copper = self._line_gaps(mine[0], use)
        rules = {"copper": (copper - t.half[use], np.where(
            meet, np.maximum(p.clear[a][:, None], t.clear[use][None]), none))}
        if rv.any():
            rules["copper to hole"] = (copper - rv, np.where(
                meet & (rv > 0), p.via[a][:, None], none))
        if ra.any():
            hole = self._line_gaps(mine[1], use) - ra[:, None]
            rules["hole to copper"] = (hole - t.half[use], np.where(
                foreign & (ra > 0)[:, None], p.lead[a][:, None], none))
            if rv.any():
                rules["hole to hole"] = (hole - rv, np.where(
                    p.round[a][:, None] & (rv > 0), self.floors["via_hole_to_hole"], none))
        return {rule: _Kind(np.maximum.reduceat(need[None] - gap, first, axis=2),
                            np.minimum.reduceat(gap, first, axis=2))
                for rule, (gap, need) in rules.items()}

    def _line_gaps(self, boxes: np.ndarray, use: np.ndarray) -> np.ndarray:
        """From every box ``(poses, pads, 4)`` to every line; 0 inside a filled drawing."""
        flat = boxes.reshape(-1, 4)
        gaps = box_line_distance(flat, self.lines.lines[use])
        mid = (flat[:, :2] + flat[:, 2:]) / 2
        for item in set(self.lines.item[use].tolist()) & set(self.lines.areas):
            for polygon in self.lines.areas[item]:
                gaps[np.ix_(inside(mid, polygon), self.lines.item[use] == item)] = 0.0
        return gaps.reshape(*boxes.shape[:2], len(use))

    def tracks_clear(self, ref: str, xs, ys, rot: float) -> np.ndarray:
        t = self.lines
        return self._judge(
            ref, xs, ys, rot, np.arange(len(t.item)), t.reach, t.item,
            lambda mine, rows: self._to_lines(ref, mine, rows),
            lambda rows: self._to_lines(ref, self._start_of(ref), rows),
            lambda rows: (np.unique(t.item[rows]),) * 2)


def _gaps(mine: np.ndarray, theirs: np.ndarray) -> np.ndarray:
    return box_gap(mine.reshape(-1, 4), theirs).reshape(*mine.shape[:2], len(theirs))


def _join(boxes: np.ndarray, holes: np.ndarray, radius: np.ndarray) -> np.ndarray:
    """The box round each pad's copper and its hole."""
    grown = holes + radius[:, None] * np.array([-1.0, -1.0, 1.0, 1.0])
    drilled = (radius > 0)[:, None]
    low, high = np.minimum(boxes, grown), np.maximum(boxes, grown)
    return np.where(drilled, np.concatenate([low[:, :2], high[:, 2:]], axis=1), boxes)
