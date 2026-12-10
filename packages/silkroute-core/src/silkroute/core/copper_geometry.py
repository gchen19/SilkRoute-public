"""Read a ``.kicad_pcb``'s copper and outline as drawable shapes (#2594).

One pass over the board file gives, per copper layer, the shapes that are copper —
tracks, arcs, vias, pads, the STORED zone fills and copper graphics — and the board
outline as closed loops. It is the geometry half of the copper-balance report; the
drawing half is :mod:`kicad_mcp.copper_raster`.

What it does not read is named, not hidden: copper TEXT and anything on a shape it
does not know land in ``BoardCopper.not_counted`` so the report can say so.
"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path
from typing import Any

from . import sexpr
from .copper_raster import Point, arc_points, circle_points, rot, shoelace

#: The shape kinds a layer's copper is reported under.
KINDS = ("zones", "tracks", "pads", "vias", "graphics")

#: Endpoints closer than this are one outline corner (mm).
OUTLINE_JOIN_TOL_MM = 0.01


@dataclass
class Shape:
    """One drawable: ``op`` is ``circle`` | ``capsule`` | ``rrect`` | ``poly``."""
    op: str
    args: tuple


@dataclass
class BoardCopper:
    copper_layers: list[str]
    #: ``{layer: {kind: [Shape, ...]}}``
    shapes: dict[str, dict[str, list[Shape]]]
    #: Closed outline loops (outer boundary and cut-outs alike), board mm.
    outline_loops: list[list[Point]]
    outline_closed: bool
    outline_bbox: tuple[float, float, float, float] | None
    zones: int = 0
    zones_filled: int = 0
    keepout_zones: int = 0
    #: ``{layer: mm²}`` — shoelace area of the stored fill polygons (analytic).
    zone_fill_area: dict[str, float] = field(default_factory=dict)
    #: ``{layer: names}`` of zones that carry no fill on that layer.
    zones_unfilled: dict[str, list[str]] = field(default_factory=dict)
    not_counted: dict[str, int] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    #: ``{layer: mm}`` — length of item boundary that is (or may be) curved, zone
    #: fills left out. An area KiCad takes from its polygonised shapes falls short of
    #: the true one by at most its chord error times this length (#3327).
    curved_edge_mm: dict[str, float] = field(default_factory=dict)


def _s(x: Any) -> str:
    v = sexpr._sym(x)
    return v if v is not None else str(x)


def _num(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _xy(node: list | None) -> Point | None:
    if node is None or len(node) < 3:
        return None
    return _num(node[1]), _num(node[2])


def _at(node: list) -> tuple[float, float, float]:
    at = sexpr.first(node, "at")
    if at is None:
        return 0.0, 0.0, 0.0
    rot_deg = at[3] if len(at) > 3 and isinstance(at[3], (int, float)) else 0.0
    return _num(at[1]), _num(at[2]), float(rot_deg)


def _stroke_width(node: list) -> float:
    stroke = sexpr.first(node, "stroke")
    if stroke is not None:
        return _num(sexpr.value_of(stroke, "width", 0.0))
    return _num(sexpr.value_of(node, "width", 0.0))


def _is_filled(node: list) -> bool:
    fill = sexpr.first(node, "fill")
    if fill is None or len(fill) < 2:
        return False
    return _s(fill[1]) not in ("no", "none")


def _pts(node: list, max_err: float) -> list[Point]:
    """The points of a ``(pts …)`` child, arcs flattened."""
    pts = sexpr.first(node, "pts")
    out: list[Point] = []
    for child in (pts or [])[1:]:
        tag = sexpr.tag_of(child)
        if tag == "xy":
            out.append((_num(child[1]), _num(child[2])))
        elif tag == "arc":
            a, m, e = (_xy(sexpr.first(child, k)) for k in ("start", "mid", "end"))
            if a and m and e:
                out.extend(arc_points(a, m, e, max_err))
    return out


def _layers_of(node: list) -> list[str]:
    lay = sexpr.first(node, "layers")
    if lay is not None:
        return [_s(x) for x in lay[1:]]
    one = sexpr.value_of(node, "layer")
    return [_s(one)] if one is not None else []


def _expand_copper(names: list[str], copper: list[str]) -> list[str]:
    out: list[str] = []
    for name in names:
        if name in ("*.Cu", "F&B.Cu"):
            picked = copper if name == "*.Cu" else [c for c in copper if c in ("F.Cu", "B.Cu")]
            out.extend(c for c in picked if c not in out)
        elif name in copper and name not in out:
            out.append(name)
    return out


def _curved_edge(op: str, args: tuple) -> float:
    """Length of one shape's boundary that KiCad would have to polygonise (mm).

    A polygon's whole perimeter counts: a filled circle and a polygon with arcs in it
    arrive here already flattened, and are not told apart from a straight-sided one.
    """
    if op == "circle":
        return 2.0 * math.pi * args[2]
    if op == "capsule":
        return math.pi * args[2]                        # the two round ends
    if op == "rrect":
        return 2.0 * math.pi * max(0.0, min(args[4], args[2] / 2.0, args[3] / 2.0))
    if op == "poly":
        pts = args[0]
        return sum(math.dist(a, b) for a, b in zip(pts, pts[1:] + pts[:1], strict=True))
    return 0.0


class _Reader:
    def __init__(self, doc: list, max_err: float):
        self.doc = doc
        self.max_err = max_err
        self.copper: list[str] = []
        for layer in (sexpr.first(doc, "layers") or [])[1:]:
            if isinstance(layer, list) and len(layer) >= 3 and \
                    _s(layer[2]) in ("signal", "power", "mixed", "jumper"):
                self.copper.append(_s(layer[1]))
        self.shapes: dict[str, dict[str, list[Shape]]] = {
            c: {k: [] for k in KINDS} for c in self.copper}
        self.edge_open: list[list[Point]] = []
        self.edge_loops: list[list[Point]] = []
        self.not_counted: Counter = Counter()
        self.curved: dict[str, float] = dict.fromkeys(self.copper, 0.0)

    def add(self, layer: str, kind: str, op: str, *args) -> None:
        if layer in self.shapes:
            self.shapes[layer][kind].append(Shape(op, args))
            if kind != "zones":         # a stored fill is KiCad's own polygon already
                self.curved[layer] = self.curved.get(layer, 0.0) + _curved_edge(op, args)

    def stroke(self, layer: str, kind: str, pts: list[Point], width: float,
               bent: bool = False) -> None:
        """The pen of ``width`` along ``pts``. ``bent``: ``pts`` is a flattened arc or
        circle, whose curved boundary is its two sides and one pen's ends — not a pair
        of round ends per chord."""
        if not bent:
            for a, b in pairwise(pts):
                self.add(layer, kind, "capsule", a, b, width)
        elif layer in self.shapes:
            self.shapes[layer][kind].extend(
                Shape("capsule", (a, b, width)) for a, b in pairwise(pts))
            self.curved[layer] = self.curved.get(layer, 0.0) + math.pi * width \
                + 2.0 * sum(math.dist(a, b) for a, b in pairwise(pts))

    # -- graphics (board level and inside a footprint) -------------------------
    def graphic(self, node: list, tf, kind: str = "graphics") -> None:
        """One ``gr_*`` / ``fp_*`` item. ``tf`` maps item coordinates to board mm."""
        tag = (sexpr.tag_of(node) or "")[3:]
        layers = _layers_of(node)
        on_edge = "Edge.Cuts" in layers
        cu = _expand_copper(layers, self.copper)
        if not on_edge and not cu:
            return
        width = _stroke_width(node)
        filled = _is_filled(node)
        loop: list[Point] | None = None
        line: list[Point] | None = None
        if tag == "line":
            a, b = _xy(sexpr.first(node, "start")), _xy(sexpr.first(node, "end"))
            if a and b:
                line = [tf(*a), tf(*b)]
        elif tag == "arc":
            a, m, e = (_xy(sexpr.first(node, k)) for k in ("start", "mid", "end"))
            if a and m and e:
                line = [tf(*p) for p in arc_points(a, m, e, self.max_err)]
        elif tag == "rect":
            a, b = _xy(sexpr.first(node, "start")), _xy(sexpr.first(node, "end"))
            if a and b:
                loop = [tf(a[0], a[1]), tf(b[0], a[1]), tf(b[0], b[1]), tf(a[0], b[1])]
        elif tag == "circle":
            c, e = _xy(sexpr.first(node, "center")), _xy(sexpr.first(node, "end"))
            if c and e:
                r = math.hypot(e[0] - c[0], e[1] - c[1])
                loop = [tf(*p) for p in circle_points(c[0], c[1], r, self.max_err)]
        elif tag == "poly":
            pts = _pts(node, self.max_err)
            if len(pts) >= 3:
                loop = [tf(*p) for p in pts]
        elif tag in ("text", "text_box"):
            if cu:
                self.not_counted["copper_text"] += 1
            return
        else:
            if cu:
                self.not_counted[f"copper_{tag or 'item'}"] += 1
            return
        if on_edge:
            if loop:
                self.edge_loops.append(loop)
            elif line:
                self.edge_open.append(line)
        for layer in cu:
            if loop:
                if filled or (tag == "poly" and sexpr.first(node, "fill") is None):
                    self.add(layer, kind, "poly", loop)
                if width > 0:
                    self.stroke(layer, kind, loop + loop[:1], width, bent=tag == "circle")
            elif line and width > 0:
                self.stroke(layer, kind, line, width, bent=tag == "arc")

    # -- tracks / vias ---------------------------------------------------------
    def track(self, node: list) -> None:
        a, b = _xy(sexpr.first(node, "start")), _xy(sexpr.first(node, "end"))
        layer = _s(sexpr.value_of(node, "layer", ""))
        width = _num(sexpr.value_of(node, "width", 0.0))
        if not (a and b) or width <= 0:
            return
        if sexpr.tag_of(node) == "arc":
            m = _xy(sexpr.first(node, "mid"))
            pts = arc_points(a, m, b, self.max_err) if m else [a, b]
        else:
            pts = [a, b]
        self.stroke(layer, "tracks", pts, width, bent=len(pts) > 2)

    def via(self, node: list) -> None:
        at = _xy(sexpr.first(node, "at"))
        size = _num(sexpr.value_of(node, "size", 0.0))
        span = [_s(x) for x in (sexpr.first(node, "layers") or [])[1:]]
        if at is None or size <= 0 or len(span) < 2:
            return
        idx = [self.copper.index(n) for n in span if n in self.copper]
        if len(idx) < 2:
            return
        if sexpr.first(node, "remove_unused_layers") is not None:
            self.not_counted["via_remove_unused_layers"] += 1
        if sexpr.first(node, "padstack") is not None:
            self.not_counted["via_custom_padstack"] += 1
        for layer in self.copper[min(idx):max(idx) + 1]:
            self.add(layer, "vias", "circle", at[0], at[1], size / 2.0)

    # -- pads ------------------------------------------------------------------
    def pad(self, node: list, fx: float, fy: float, frot: float) -> None:
        if len(node) < 4:
            return
        ptype, shape = _s(node[2]), _s(node[3])
        layers = _expand_copper(_layers_of(node), self.copper)
        if not layers:
            return
        px, py, prot = _at(node)
        size = sexpr.first(node, "size")
        w = _num(size[1]) if size is not None and len(size) > 1 else 0.0
        h = _num(size[2]) if size is not None and len(size) > 2 else w
        drill = sexpr.first(node, "drill")
        off = _xy(sexpr.first(drill, "offset")) if drill is not None else None
        if ptype == "np_thru_hole":
            dnum = [float(x) for x in (drill or [])[1:] if isinstance(x, (int, float))]
            dw = dnum[0] if dnum else 0.0
            dh = dnum[1] if len(dnum) > 1 else dw
            if w <= dw + 1e-9 and h <= dh + 1e-9:
                return                      # a bare mechanical hole: no copper
        if sexpr.first(node, "remove_unused_layers") is not None:
            self.not_counted["pad_remove_unused_layers"] += 1
        if sexpr.first(node, "padstack") is not None:
            self.not_counted["pad_custom_padstack"] += 1
        ox, oy = rot(px, py, -frot)
        cx, cy = fx + ox, fy + oy                       # pad origin, board mm

        def tf(u: float, v: float) -> Point:
            du, dv = rot(u, v, -prot)
            return cx + du, cy + dv

        sx, sy = tf(*off) if off else (cx, cy)          # shape centre
        for layer in layers:
            self._pad_shape(layer, shape, node, sx, sy, w, h, prot)
            if shape == "custom":
                # A primitive has no layer of its own: draw it on each pad layer.
                for prim in (sexpr.first(node, "primitives") or [])[1:]:
                    if isinstance(prim, list):
                        self._pad_primitive(prim, tf, layer)

    def _pad_shape(self, layer: str, shape: str, node: list, sx: float, sy: float,
                   w: float, h: float, prot: float) -> None:
        """The pad's own outline (for ``custom``, its anchor) on one layer."""
        if shape == "circle":
            self.add(layer, "pads", "circle", sx, sy, w / 2.0)
        elif shape == "oval":
            half = abs(w - h) / 2.0
            a, b = ((-half, 0.0), (half, 0.0)) if w >= h else ((0.0, -half), (0.0, half))
            du, dv = rot(*a, -prot)
            eu, ev = rot(*b, -prot)
            self.add(layer, "pads", "capsule", (sx + du, sy + dv), (sx + eu, sy + ev),
                     min(w, h))
        elif shape == "rect":
            self.add(layer, "pads", "rrect", sx, sy, w, h, 0.0, prot)
        elif shape == "roundrect":
            ratio = _num(sexpr.value_of(node, "roundrect_rratio", 0.25))
            if _num(sexpr.value_of(node, "chamfer_ratio", 0.0)) > 0 and \
                    sexpr.first(node, "chamfer") is not None:
                self.not_counted["pad_chamfer_drawn_unchamfered"] += 1
            self.add(layer, "pads", "rrect", sx, sy, w, h, ratio * min(w, h), prot)
        elif shape == "trapezoid":
            d = sexpr.first(node, "rect_delta")
            ddx = _num(d[1]) / 2.0 if d is not None and len(d) > 1 else 0.0
            ddy = _num(d[2]) / 2.0 if d is not None and len(d) > 2 else 0.0
            hw, hh = w / 2.0, h / 2.0
            corners = []
            for u, v in ((-hw + ddy, -hh - ddx), (hw - ddy, -hh + ddx),
                         (hw + ddy, hh - ddx), (-hw - ddy, hh + ddx)):
                du, dv = rot(u, v, -prot)
                corners.append((sx + du, sy + dv))
            self.add(layer, "pads", "poly", corners)
        elif shape == "custom":
            opts = sexpr.first(node, "options")
            anchor = _s(sexpr.value_of(opts, "anchor", "circle")) if opts else "circle"
            if anchor == "rect":
                self.add(layer, "pads", "rrect", sx, sy, w, h, 0.0, prot)
            else:
                self.add(layer, "pads", "circle", sx, sy, w / 2.0)
        else:
            self.not_counted[f"pad_shape_{shape}"] += 1

    def _pad_primitive(self, prim: list, tf, layer: str) -> None:
        tag = (sexpr.tag_of(prim) or "")[3:]
        width = _num(sexpr.value_of(prim, "width", 0.0))
        if tag == "poly":
            pts = [tf(*p) for p in _pts(prim, self.max_err)]
            if len(pts) >= 3:
                self.add(layer, "pads", "poly", pts)
                if width > 0:
                    for a, b in zip(pts, pts[1:] + pts[:1], strict=True):
                        self.add(layer, "pads", "capsule", a, b, width)
        elif tag == "line":
            a, b = _xy(sexpr.first(prim, "start")), _xy(sexpr.first(prim, "end"))
            if a and b and width > 0:
                self.add(layer, "pads", "capsule", tf(*a), tf(*b), width)
        elif tag == "arc":
            a, m, e = (_xy(sexpr.first(prim, k)) for k in ("start", "mid", "end"))
            if a and m and e and width > 0:
                # KiCad polygonises a pad primitive, and there an arc whose start is
                # its end has no sweep: it plots the pen put down once (#3325)
                pts = [tf(*a), tf(*a)] if math.dist(a, e) < 1e-9 else \
                    [tf(*p) for p in arc_points(a, m, e, self.max_err)]
                self.stroke(layer, "pads", pts, width, bent=len(pts) > 2)
        elif tag == "circle":
            c, e = _xy(sexpr.first(prim, "center")), _xy(sexpr.first(prim, "end"))
            if c and e:
                r = math.hypot(e[0] - c[0], e[1] - c[1])
                wc = tf(*c)
                if _is_filled(prim):
                    self.add(layer, "pads", "circle", wc[0], wc[1], r + width / 2.0)
                elif width > 0:
                    pts = [tf(*p) for p in circle_points(c[0], c[1], r, self.max_err)]
                    self.stroke(layer, "pads", pts + pts[:1], width, bent=True)
        elif tag == "rect":
            a, b = _xy(sexpr.first(prim, "start")), _xy(sexpr.first(prim, "end"))
            if a and b:
                pts = [tf(a[0], a[1]), tf(b[0], a[1]), tf(b[0], b[1]), tf(a[0], b[1])]
                if _is_filled(prim):
                    self.add(layer, "pads", "poly", pts)
                if width > 0:
                    for p, q in zip(pts, pts[1:] + pts[:1], strict=True):
                        self.add(layer, "pads", "capsule", p, q, width)
        else:
            self.not_counted[f"pad_primitive_{tag or 'item'}"] += 1

    def footprint(self, node: list) -> None:
        fx, fy, frot = _at(node)

        def tf(u: float, v: float) -> Point:
            du, dv = rot(u, v, -frot)
            return fx + du, fy + dv

        for child in node:
            tag = sexpr.tag_of(child)
            if tag == "pad":
                self.pad(child, fx, fy, frot)
            elif tag and tag.startswith("fp_"):
                self.graphic(child, tf)
            elif tag == "zone":
                self.not_counted["footprint_zone"] += 1


def _close_outline(open_runs: list[list[Point]], tol: float):
    """Chain open runs end-to-end into closed loops. Returns ``(loops, leftovers)``."""
    runs = [list(r) for r in open_runs if len(r) >= 2]
    loops: list[list[Point]] = []
    left = 0
    while runs:
        cur = runs.pop()
        grew = True
        while grew and math.dist(cur[0], cur[-1]) > tol:
            grew = False
            for k, other in enumerate(runs):
                if math.dist(cur[-1], other[0]) <= tol:
                    cur += other[1:]
                elif math.dist(cur[-1], other[-1]) <= tol:
                    cur += other[::-1][1:]
                else:
                    continue
                runs.pop(k)
                grew = True
                break
        if math.dist(cur[0], cur[-1]) <= tol and len(cur) >= 4:
            loops.append(cur[:-1])
        else:
            left += 1
    return loops, left


def read_board_copper(pcb: Path | str, *, max_err_mm: float = 0.001) -> BoardCopper:
    """Parse ``pcb`` into per-layer copper shapes and the board outline."""
    doc = sexpr.load(pcb)
    rd = _Reader(doc, max_err_mm)
    zones = filled = keepouts = 0
    fill_area: dict[str, float] = dict.fromkeys(rd.copper, 0.0)
    unfilled: dict[str, list[str]] = {}

    def ident(x: float, y: float) -> Point:
        return x, y

    for node in doc:
        tag = sexpr.tag_of(node)
        if tag in ("segment", "arc"):
            rd.track(node)
        elif tag == "via":
            rd.via(node)
        elif tag == "footprint":
            rd.footprint(node)
        elif tag and tag.startswith("gr_"):
            rd.graphic(node, ident)
        elif tag == "zone":
            if sexpr.first(node, "keepout") is not None:
                keepouts += 1
                continue
            zones += 1
            zlayers = _expand_copper(_layers_of(node), rd.copper)
            name = _s(sexpr.value_of(node, "net_name", "") or
                      sexpr.value_of(node, "name", "") or "<no net>")
            got: set[str] = set()
            for fp in node:
                if sexpr.tag_of(fp) != "filled_polygon":
                    continue
                layer = _s(sexpr.value_of(fp, "layer", zlayers[0] if zlayers else ""))
                pts = _pts(fp, max_err_mm)
                if len(pts) < 3 or layer not in rd.shapes:
                    continue
                got.add(layer)
                rd.add(layer, "zones", "poly", pts)
                fill_area[layer] += shoelace(pts)
            if got:
                filled += 1
            for layer in zlayers:
                if layer not in got:
                    unfilled.setdefault(layer, []).append(name)

    loops, left = _close_outline(rd.edge_open, OUTLINE_JOIN_TOL_MM)
    all_loops = rd.edge_loops + loops
    bbox = None
    if all_loops or rd.edge_open:
        pts = [p for lp in all_loops for p in lp] or [p for r in rd.edge_open for p in r]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        bbox = (min(xs), min(ys), max(xs), max(ys))
    notes: list[str] = []
    if left:
        notes.append(f"{left} Edge.Cuts run(s) do not close into a loop")
    return BoardCopper(
        copper_layers=rd.copper, shapes=rd.shapes, outline_loops=all_loops,
        outline_closed=bool(all_loops) and not left, outline_bbox=bbox,
        zones=zones, zones_filled=filled, keepout_zones=keepouts,
        zone_fill_area={k: round(v, 4) for k, v in fill_area.items()},
        zones_unfilled=unfilled, not_counted=dict(rd.not_counted), notes=notes,
        curved_edge_mm=rd.curved)


__all__ = ["KINDS", "BoardCopper", "Shape", "read_board_copper"]
