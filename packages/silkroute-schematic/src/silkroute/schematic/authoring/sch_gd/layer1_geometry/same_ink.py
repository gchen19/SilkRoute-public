"""#3165 — count a reroute's crossings on the line it draws, not its vertices.

``resolve_wire_crossings`` scores a candidate by ``_crossings_of_segs``, a
strict-interior test on both segments. A candidate that runs the SAME straight
line as the run it replaces, but with an extra vertex exactly where the line
crosses a foreign wire, therefore scores 0 crossings: each half merely ends on
the foreign wire. The pass took that as a resolution and drew the lead as two
collinear segments meeting on the other net's wire — the ``split_wire_crossing``
shape (#3140). Every routine instance on main a0c3b823d came from here, from a
pin-escape candidate whose escape vertex lands on the foreign riser in front of
the pin (lm2662 VIN/VOUT across N_CAPM, bus_with_third_consumer D0_T across
D1_T, tlv70033 VOUT across EN, timer_555_pwm CV across OUT).

:func:`ink_key` is the polyline with its collinear pass-through vertices
dropped — the same pixels, with no vertex for a crossing to hide on. The pass
counts crossings on it, for the run, its candidates and the other runs.
"""
from __future__ import annotations

_XY = tuple[float, float]
_EPS = 1e-3

#: The switch for the uncross pass (``resolve_wire_crossings``). ``False`` counts
#: on the vertices as before #3165 — a crossing can then hide on a vertex.
#:
#: OFF. Measured on #3245's branch (2026-12-08, production ``select_combo`` on
#: the 101 routine fixtures with this ON): the four sheets #3245 names keep
#: main's picks and no net goes from wires to labels, but lt8640 loses
#: ``port_labels`` — the lever is judged once, against a frame that now shows
#: the crossing, and never re-offered (#3365) — and ships without the names
#: BIAS / INTVCC / RT (blind judge: base, both orders). Turn it on with #3365.
COUNT_ON_DRAWN_LINE = False


def uncross_key(run: list[_XY]):
    """What the uncross pass counts a run's crossings on."""
    return ink_key(run) if COUNT_ON_DRAWN_LINE else run


def _between(p: _XY, v: _XY, q: _XY) -> bool:
    """``v`` is a pass-through vertex: ``p``-``v``-``q`` collinear on one axis
    and ``v`` strictly between them."""
    if abs(p[0] - v[0]) <= _EPS and abs(q[0] - v[0]) <= _EPS:
        return (p[1] - v[1]) * (q[1] - v[1]) < 0
    if abs(p[1] - v[1]) <= _EPS and abs(q[1] - v[1]) <= _EPS:
        return (p[0] - v[0]) * (q[0] - v[0]) < 0
    return False


def ink_key(run: list[_XY]) -> tuple[_XY, ...]:
    """``run`` rounded to 1 um, without repeated points or collinear
    pass-through vertices."""
    pts: list[_XY] = []
    for p in run:
        r = (round(p[0], 3), round(p[1], 3))
        if not pts or pts[-1] != r:
            pts.append(r)
    out: list[_XY] = []
    for p in pts:
        while len(out) >= 2 and _between(out[-2], out[-1], p):
            out.pop()
        out.append(p)
    return tuple(out)

