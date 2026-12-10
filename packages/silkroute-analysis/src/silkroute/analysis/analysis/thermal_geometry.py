"""Thermal source geometry from a footprint — issue #636.

Where the heat actually enters the board
----------------------------------------
#592's board model needs one number from the package: the area over which heat
crosses into the copper. Until now both callers guessed it, and
:func:`analyze_thermal` used a "largest pad" heuristic. That heuristic silently
assumes every part has a central exposed thermal pad. Measured against the
footprints tracked in this repo, three of four do not:

===============  ==================  =============  =========  =============
part             footprint           largest pad    resolved   source area
===============  ==================  =============  =========  =============
TPS25810         RVC0020A            4.16 (pad 21)  exposed    4.16 mm2
TPS61235P        RWL0009A            1.34 (a bar)   exposed    1.48 mm2
BQ25622          WQFN-HR18           0.20           lead frame **9.86 mm2**
MAX38641         21-0164B (uDFN-6)   0.25           lead frame **4.28 mm2**
===============  ==================  =============  =========  =============

The last two are the bug. For a package with **no** exposed pad the heat leaves
through the whole lead frame — every pad in parallel — not through whichever
single pad happens to be biggest. Treating BQ25622's 0.20 mm2 pad as the sole
source understates the heat-entry area by 48x and hands it a correspondingly
pessimistic theta-JA.

A lead frame is also a **distributed** source (#669): its pads ring the
package, and a distributed source spreads better than a concentrated one of
equal area. So its extent is the pad **bounding box** (9.86 mm2 on the
WQFN-HR18), not the summed metal (3.30 mm2) — see :func:`pad_bbox_area_mm2`.

Detecting an exposed pad
------------------------
A real exposed pad is *categorically* larger than the leads around it, so the
test is a ratio against the lead population rather than an absolute size: a pad
qualifies when it is at least :data:`EP_AREA_RATIO` times the median
non-largest pad area **and** clears :data:`EP_MIN_AREA_MM2`.

Shape is deliberately not part of the test. RWL0009A's thermal pad is a
3.04 x 0.44 mm *bar* rather than a centre square, but at 9.9x the median lead it
is unambiguously the die-attach path and is classified as an exposed pad —
which is thermally correct. Package-name sniffing is avoided for the same
reason: "QFN" in a footprint name says nothing about whether *this* variant has
a centre pad (WQFN-HR18 does not).

Duplicate pad numbers are summed rather than counted as separate leads — KiCad
routinely splits one logical pad into several rectangles, and RWL0009A declares
pad "2" twice.

Deterministic S-expression parsing, no model call — same rationale as #617's
datasheet parser.
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from pathlib import Path

from silkroute.core import sexpr

#: A pad must be this many times the median lead area to count as an exposed
#: pad. Measured on the in-repo footprints, the gap either side of 3x is wide:
#: TPS25810's centre pad is 34.7x and TPS61235P's thermal bar 9.9x, while
#: BQ25622 and MAX38641 — which have no thermal pad — top out near 1x. Nothing
#: observed lands near the threshold, so its exact value is not load-bearing.
EP_AREA_RATIO = 3.0

#: ...and it must be at least this big in absolute terms, so a fine-pitch part
#: whose leads are tiny cannot promote an ordinary pad by ratio alone.
EP_MIN_AREA_MM2 = 0.8

#: Copper layers a thermal pad can live on.
_OUTER_COPPER = ("F.Cu", "B.Cu", "*.Cu")


@dataclass
class ThermalGeometry:
    """The heat-entry geometry of one footprint."""
    source: str                       # "exposed_pad" | "lead_frame"
    source_area_mm2: float
    exposed_pad: dict | None = None      # {number, size_mm, at_mm, area_mm2}
    total_pad_area_mm2: float = 0.0
    n_pads: int = 0
    body_area_mm2: float | None = None
    footprint: str | None = None
    path: str | None = None
    warnings: list = None

    def __post_init__(self):
        if self.warnings is None:
            self.warnings = []

    @property
    def has_exposed_pad(self) -> bool:
        return self.source == "exposed_pad"

    @property
    def equivalent_radius_mm(self) -> float:
        """Radius of the disc with the same area — what the axisymmetric board
        model actually consumes."""
        return math.sqrt(self.source_area_mm2 / math.pi)

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "source_area_mm2": round(self.source_area_mm2, 4),
            "source_size_mm": self.source_size_mm(),
            "equivalent_radius_mm": round(self.equivalent_radius_mm, 4),
            "has_exposed_pad": self.has_exposed_pad,
            "exposed_pad": self.exposed_pad,
            "total_pad_area_mm2": round(self.total_pad_area_mm2, 4),
            "n_pads": self.n_pads,
            "body_area_mm2": (round(self.body_area_mm2, 4)
                              if self.body_area_mm2 else None),
            "footprint": self.footprint,
            "path": self.path,
            "warnings": self.warnings,
        }

    def source_size_mm(self) -> list:
        """The source as an equivalent ``[w, h]`` rectangle.

        An exposed pad reports its true rectangle; a lead frame has no single
        rectangle, so it reports the square of equal area — the board model is
        axisymmetric and only consumes the area."""
        if self.exposed_pad and self.has_exposed_pad:
            return list(self.exposed_pad["size_mm"])
        side = math.sqrt(self.source_area_mm2) if self.source_area_mm2 > 0 else 0.0
        return [round(side, 4), round(side, 4)]


def _num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _pad_layers(pad: list) -> list:
    spec = sexpr.first(pad, "layers")
    return [str(x) for x in spec[1:]] if spec else []


def _iter_pads(doc: list):
    """Yield ``(number, w, h, x, y, layers)`` for every pad with a real size."""
    for pad in sexpr.find_all(doc, "pad"):
        if len(pad) < 2:
            continue
        number = str(pad[1])
        size = sexpr.first(pad, "size")
        at = sexpr.first(pad, "at")
        if not size or len(size) < 3:
            continue
        w, h = _num(size[1]), _num(size[2])
        if w <= 0 or h <= 0:
            continue
        x = _num(at[1]) if at and len(at) > 2 else 0.0
        y = _num(at[2]) if at and len(at) > 2 else 0.0
        yield number, w, h, x, y, _pad_layers(pad)


def _body_area_mm2(doc: list) -> float | None:
    """Courtyard bounding-box area — an upper bound on the heat-entry area."""
    xs: list[float] = []
    ys: list[float] = []
    for tag in ("fp_line", "fp_rect", "fp_poly"):
        for node in sexpr.find_all(doc, tag):
            layer = str(sexpr.value_of(node, "layer", ""))
            if not layer.endswith(".CrtYd"):
                continue
            for key in ("start", "end", "center"):
                sub = sexpr.first(node, key)
                if sub and len(sub) >= 3:
                    xs.append(_num(sub[1]))
                    ys.append(_num(sub[2]))
            pts = sexpr.first(node, "pts")
            if pts:
                for xy in sexpr.find_all(pts, "xy"):
                    if len(xy) >= 3:
                        xs.append(_num(xy[1]))
                        ys.append(_num(xy[2]))
    if len(xs) < 2:
        return None
    area = (max(xs) - min(xs)) * (max(ys) - min(ys))
    return area if area > 0 else None


def pad_bbox_area_mm2(pads) -> float:
    """Axis-aligned bounding-box area of a pad set — the package's metal
    envelope, and the extent a lead-frame heat source is spread over (#669).

    ``pads`` is an iterable of ``(number, w, h, x, y, layers)``, the shape
    :func:`_iter_pads` yields; :func:`analyze_thermal` builds the same tuples
    from ``.kicad_pcb`` pads so both callers get an identical answer for the
    same part. Pad rotation is ignored — the centres dominate the envelope, and
    treating it consistently on both paths matters more than the few percent a
    rotated pad's corners would add."""
    xs: list[float] = []
    ys: list[float] = []
    for _n, w, h, x, y, *_ in pads:
        xs += [x - w / 2.0, x + w / 2.0]
        ys += [y - h / 2.0, y + h / 2.0]
    if len(xs) < 2:
        return 0.0
    return (max(xs) - min(xs)) * (max(ys) - min(ys))


def classify_thermal_source(
    pad_areas: dict,
    ep_area_ratio: float = EP_AREA_RATIO,
    ep_min_area_mm2: float = EP_MIN_AREA_MM2,
) -> dict:
    """Decide where heat enters, given ``{pad_number: area_mm2}``.

    Shared by the footprint reader and by :func:`analyze_thermal`, which sees
    pads from a laid-out ``.kicad_pcb`` rather than a ``.kicad_mod`` — the rule
    must be identical or a board result and a pre-layout estimate would
    disagree about the same part.

    Returns ``{source, source_area_mm2, exposed_pad_number, area_ratio,
    total_area_mm2, n_pads}`` with ``source`` in ``{"exposed_pad",
    "lead_frame"}``."""
    if not pad_areas:
        msg = "no pads to classify"
        raise ValueError(msg)
    ordered = sorted(pad_areas.items(), key=lambda kv: kv[1], reverse=True)
    total = sum(a for _, a in ordered)
    top_num, top_area = ordered[0]

    ratio = None
    is_ep = False
    if len(ordered) == 1:
        is_ep = top_area >= ep_min_area_mm2
    else:
        median_lead = statistics.median([a for _, a in ordered[1:]])
        ratio = (top_area / median_lead) if median_lead > 0 else float("inf")
        is_ep = ratio >= ep_area_ratio and top_area >= ep_min_area_mm2

    return {
        "source": "exposed_pad" if is_ep else "lead_frame",
        "source_area_mm2": top_area if is_ep else total,
        "exposed_pad_number": top_num if is_ep else None,
        "area_ratio": (round(ratio, 2) if ratio is not None else None),
        "total_area_mm2": total,
        "n_pads": len(ordered),
        "largest_pad_area_mm2": top_area,
    }


def thermal_geometry_from_footprint(
    kicad_mod_path: Path | str,
    ep_area_ratio: float = EP_AREA_RATIO,
    ep_min_area_mm2: float = EP_MIN_AREA_MM2,
) -> ThermalGeometry:
    """Resolve where heat enters the board for one ``.kicad_mod``.

    Returns a :class:`ThermalGeometry` whose ``source`` is either
    ``"exposed_pad"`` (a pad categorically larger than the leads) or
    ``"lead_frame"`` (no exposed pad — every pad conducts in parallel, so the
    source area is their sum).

    Duplicate pad numbers are summed, not double-counted as separate leads:
    KiCad footprints routinely split one logical pad into several rectangles
    (RWL0009A declares pad "2" twice)."""
    path = Path(kicad_mod_path)
    if not path.exists():
        msg = f"footprint not found: {path}"
        raise FileNotFoundError(msg)
    doc = sexpr.load(path)

    pads = list(_iter_pads(doc))
    warnings: list[str] = []
    if not pads:
        msg = f"footprint has no sized pads: {path}"
        raise ValueError(msg)

    # Group by pad number — one logical pad may be several rectangles.
    grouped: dict[str, dict] = {}
    for number, w, h, x, y, layers in pads:
        g = grouped.setdefault(number, {
            "number": number, "area_mm2": 0.0, "size_mm": (w, h),
            "at_mm": (x, y), "layers": layers, "n_rects": 0,
        })
        g["area_mm2"] += w * h
        g["n_rects"] += 1
        # Keep the largest single rectangle as the representative shape.
        if w * h >= g["size_mm"][0] * g["size_mm"][1]:
            g["size_mm"] = (w, h)
            g["at_mm"] = (x, y)

    entries = sorted(grouped.values(), key=lambda g: g["area_mm2"], reverse=True)
    by_number = {g["number"]: g["area_mm2"] for g in entries}
    verdict = classify_thermal_source(
        by_number, ep_area_ratio=ep_area_ratio, ep_min_area_mm2=ep_min_area_mm2)
    total = verdict["total_area_mm2"]
    biggest = entries[0]

    exposed = None
    if verdict["source"] == "exposed_pad":
        exposed = {
            "number": biggest["number"],
            "size_mm": [round(biggest["size_mm"][0], 4),
                        round(biggest["size_mm"][1], 4)],
            "at_mm": [round(biggest["at_mm"][0], 4), round(biggest["at_mm"][1], 4)],
            "area_mm2": round(biggest["area_mm2"], 4),
            "area_ratio_vs_median_lead": verdict["area_ratio"],
        }
        source, area = "exposed_pad", exposed["area_mm2"]

    body = _body_area_mm2(doc)

    if exposed is None:
        # #669: the leads ring the package, so the heat source is DISTRIBUTED
        # over the package envelope — not concentrated into a disc of pad-metal
        # area. A distributed source spreads better than a concentrated one of
        # equal area, so collapsing it to the pad total over-states the
        # spreading resistance (BQ25622 cross-check: +7.9 % -> +3.6 %).
        #
        # The extent is the pad BOUNDING BOX, not the courtyard: the courtyard
        # is absent from 2 of the 6 footprints in this repo, whereas the bbox
        # is derivable from pads alone — which also lets `analyze_thermal`,
        # which sees .kicad_pcb pads and no courtyard, apply the identical rule.
        # It is the actual metal envelope rather than assembly clearance, and
        # being smaller than the courtyard it errs pessimistic.
        #
        # Only ~20-35 % of that envelope is metal, which argues for an added
        # constriction term. The data does not support one: the bbox model is
        # still PESSIMISTIC (+3.6 %), and a constriction pushes it further the
        # wrong way. Left out deliberately.
        source = "lead_frame"
        area = max(pad_bbox_area_mm2(pads), total)
        warnings.append(
            f"no exposed pad — heat enters through the lead frame, distributed "
            f"over the {area:.2f} mm2 pad envelope ({total:.2f} mm2 of it is "
            f"metal), not the largest pad ({biggest['area_mm2']:.2f} mm2)")
    elif body and area > body * 1.05:
        warnings.append(
            f"source area {area:.2f} mm2 exceeds the courtyard "
            f"({body:.2f} mm2) — check the footprint")

    name = None
    if doc and len(doc) > 1 and isinstance(doc[1], str):
        name = str(doc[1])

    return ThermalGeometry(
        source=source, source_area_mm2=area, exposed_pad=exposed,
        total_pad_area_mm2=total, n_pads=len(entries), body_area_mm2=body,
        footprint=name, path=str(path), warnings=warnings,
    )


def exposed_pad_of(pads, ic_ref: str):
    """The IC's exposed (thermal) pad on a laid-out board, or ``None``.

    ``pads`` is an :func:`...analysis.pdn._parse_pads` mapping — ``{(ref, num):
    Pad}`` — so this answers the question for a ``.kicad_pcb`` using exactly the
    rule :func:`classify_thermal_source` applies to a ``.kicad_mod``. That
    sharing is the point (#1325): a generator that stamps a via field and a
    grader that scores it must agree about whether the package HAS a thermal
    pad, or one of them is measuring something the other says does not exist.

    Duplicate pad numbers are summed, matching :func:`classify_thermal_source`
    — KiCad routinely splits one logical pad into several rectangles. The
    returned Pad is the first rectangle of the winning number; callers wanting
    the full extent should use :func:`exposed_pad_extent`.

    Returns ``None`` for a lead-frame package (no pad categorically larger than
    the leads) — a SOT-23-5, an LTM4644 BGA, a WQFN-HR with no centre pad.
    """
    ic = {num: p for (r, num), p in pads.items() if r == ic_ref}
    if not ic:
        return None
    areas: dict = {}
    for num, p in ic.items():
        w, h = getattr(p, "size_mm", (0.0, 0.0))
        areas[num] = areas.get(num, 0.0) + w * h
    if not any(areas.values()):
        return None
    verdict = classify_thermal_source(areas)
    num = verdict["exposed_pad_number"]
    return ic.get(num) if num is not None else None


def exposed_pad_extent(pads, ic_ref: str):
    """``(x0, y0, x1, y1)`` of the IC's exposed pad, or ``None`` if it has none.

    The extent every same-numbered rectangle spans, so a split thermal pad
    yields the whole land rather than one of its pieces."""
    ep = exposed_pad_of(pads, ic_ref)
    if ep is None:
        return None
    num = next((n for (r, n), p in pads.items() if r == ic_ref and p is ep), None)
    xs: list[float] = []
    ys: list[float] = []
    for (r, n), p in pads.items():
        if r != ic_ref or n != num:
            continue
        w, h = getattr(p, "size_mm", (0.0, 0.0))
        x, y = p.world_at
        xs += [x - w / 2.0, x + w / 2.0]
        ys += [y - h / 2.0, y + h / 2.0]
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))
