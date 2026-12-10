"""Vias drilled through a pad of a DIFFERENT net — the short KiCad cannot see.

``kicad-cli pcb drc --severity-all`` (KiCad 10.0.0) does **not** report a via
drilled through an SMD pad of another net (#1324, measured with a two-via
control: a GND via at exactly a VIN pad's centre and one on bare laminate 8 mm
away give identical output — one ``via_dangling`` warning each, zero errors).
So any gate that stamps strategic vias and asserts "0 DRC errors" is blind to
the one defect that matters most, and must be paired with this geometric audit.

:func:`_pad_short_filter` in :mod:`.hot_loop` applies the same rule to
*candidates* before they are stamped. This module audits a *built board*, and
#1353 is why it lives in product code rather than under ``tests/``: the E2
ground-truth rubric needs it too, and a filter and an audit that disagree about
what counts as a short would let exactly the class of defect #1324 found slip
between them. One rule, two callers — the same reason
:mod:`...analysis.thermal_geometry` is shared (#1325).

Reads net NAMES off the pad and via nodes rather than through the numeric net
table: our emitter writes ``(net N "GND")`` but KiCad's own writer emits
``(net "GND")``, name only, so a board that has been through ``zone refill`` or
``import_ses`` has no numeric table to look up (the dialect split
``fixed_wiring._net_token`` documents).
"""
from __future__ import annotations

import math
from pathlib import Path

from silkroute.analysis.analysis.pdn import _parse_at
from silkroute.core import sexpr


def _net_of(node) -> tuple[str | None, int | None]:
    """``(name, id)`` from a node's ``(net …)`` child — either dialect."""
    for child in node:
        if not (isinstance(child, list) and sexpr.tag_of(child) == "net"):
            continue
        name, nid = None, None
        for tok in child[1:]:
            text = str(tok).strip('"')
            if text.lstrip("-").isdigit() and nid is None:
                nid = int(text)
            elif text:
                name = text
        return name, nid
    return None, None


def _key(name) -> str | None:
    return str(name).rsplit("/", 1)[-1].upper() if name else None


def via_pad_shorts(pcb: Path | str, within=None) -> list[tuple[str, str, str]]:
    """``(pad, pad_net, via_net)`` for every via landing on a foreign-net pad.

    A land pattern may write one logical pad as several entries (the bq25622
    WQFN-HR corner pads are L-shaped pairs), so a (via, pad) pair is counted
    once — otherwise a single via reads as two shorts.

    ``within`` optionally restricts the audit to vias inside an
    ``(x0, y0, x1, y1)`` box, so a caller grading ONE structure (the E2 under-IC
    field, say) is not failed for a short another generator put elsewhere on the
    board. Default ``None`` audits the whole board, which is what a ship gate
    wants.

    ``pcb`` is a path to a ``.kicad_pcb`` **or** the board text itself — the E2
    rubric handler is called with the text and no path (``grade_board`` takes
    ``pcb_text``), and requiring a path there would have made the audit silently
    unavailable exactly where #1353 needs it.
    """
    doc = (sexpr.loads(pcb) if isinstance(pcb, str) and "(kicad_pcb" in pcb[:200]
           else sexpr.load(pcb))
    id_to_name: dict[int, str] = {}
    pads = []
    for fp in sexpr.find_all(doc, "footprint"):
        ref = "?"
        for prop in fp:
            if (isinstance(prop, list) and sexpr.tag_of(prop) == "property"
                    and str(prop[1]).strip('"') == "Reference"):
                ref = str(prop[2]).strip('"')
        fx, fy, frot = _parse_at(fp)
        a = math.radians(-frot)
        for pad in fp:
            if not (isinstance(pad, list) and sexpr.tag_of(pad) == "pad"):
                continue
            name, nid = _net_of(pad)
            if name and nid is not None:
                id_to_name[nid] = name
            px, py, prot = _parse_at(pad)
            size = [c for c in pad if isinstance(c, list) and sexpr.tag_of(c) == "size"]
            if not size or len(size[0]) < 3:
                continue
            w, h = float(size[0][1]), float(size[0][2])
            r = abs(frot + prot) % 180.0
            if abs(r - 90.0) < 1e-6:
                w, h = h, w
            pads.append((ref, str(pad[1]).strip('"'),
                         fx + px * math.cos(a) - py * math.sin(a),
                         fy + px * math.sin(a) + py * math.cos(a),
                         w / 2, h / 2, _key(name)))

    out, seen = [], set()
    for via in sexpr.find_all(doc, "via"):
        at = next(c for c in via
                  if isinstance(c, list) and sexpr.tag_of(c) == "at")
        vx, vy = float(at[1]), float(at[2])
        size = [c for c in via if isinstance(c, list) and sexpr.tag_of(c) == "size"]
        r = (float(size[0][1]) / 2) if size else 0.3
        if within is not None:
            wx0, wy0, wx1, wy1 = within
            if not (wx0 <= vx <= wx1 and wy0 <= vy <= wy1):
                continue
        vname, vid = _net_of(via)
        vnet = _key(vname or id_to_name.get(vid))
        for ref, num, px, py, hw, hh, pnet in pads:
            if pnet == vnet:
                continue
            if abs(vx - px) <= hw + r and abs(vy - py) <= hh + r:
                k = (round(vx, 3), round(vy, 3), ref, num)
                if k not in seen:
                    seen.add(k)
                    out.append((f"{ref}.{num}", str(pnet), str(vnet)))
    return out


#: Back-compat alias — the checker shipped as ``_pad_shorts`` under ``tests/``.
_pad_shorts = via_pad_shorts

__all__ = ["via_pad_shorts"]
