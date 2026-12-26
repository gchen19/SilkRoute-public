"""What the sheets say about supplies in words (#719, the owner's notes on projects not seen before).

* ``power_map``: on the top page, where each supply comes from and which sheets use it;
* ``feeds``: beside capacitors that stand apart from the pins they are for, whom their supply feeds, and
  the part a capacitor is for when the circuit's ``decouples`` says so.

All of it is read off the circuit. A supply whose source the circuit does not show is listed without one.
"""
from __future__ import annotations

import collections
import re

FEW = 3                 # chips on a supply that a note can still name
THROUGH = ("inductor", "ferrite_bead", "fuse")
EARTH = re.compile(r"GND|VSS|EARTH")


def supply_pins(spec: dict, circuit, types: dict) -> dict:
    """``{(part, pin): type}``: many symbols of regulators and switches call IN and OUT passive, so on a chip
    the name of such a pin counts."""
    from silkrein.parts.authoring.pcb.spec_parse import parse_spec
    from silkrein.parts.authoring.sch.symbol_catalog import SymbolCatalog
    cat, out = SymbolCatalog(preloaded=spec.get("_lib_symbols") or {}), {}
    symbol = {p.ref: p.symbol for p in parse_spec(spec, strict=False).parts}
    for (ref, pin), kind in types.items():
        name, body = "", circuit.package.get(ref, ref)
        if circuit.is_chip(body) and not kind.startswith("power"):
            try:
                cat.ensure(symbol[ref])
                name = cat.pin_name(symbol[ref], pin) or ""
            except (KeyError, LookupError, ValueError):
                name = ""
        way = re.fullmatch(r"P?V?_?(IN|OUT)\d*", name.upper())
        out[body, pin] = {"IN": "power_in", "OUT": "power_out"}[way[1]] if way else kind
    return out


def _pins(circuit, net, ref, only=()):
    """``U3 pins 34, 35``; ``only``: of these pins when some of them are on the net."""
    pins = [p for r, p in circuit.on[net] if r == ref]
    pins = [p for p in pins if (ref, p) in only] or pins
    return f"{ref} pin{'s' if len(pins) > 1 else ''} {', '.join(sorted(pins)[:4])}{' ...' if len(pins) > 4 else ''}"


def _source(circuit, types, net, rails) -> tuple[str, str]:
    """``(who makes the net, the supply that is made from)``, as far as the circuit shows it."""
    def made(n):
        return sorted({r for r, p in circuit.on[n] if types.get((r, p)) == "power_out"} | set(circuit.gives.get(n, ())))

    def fed(ref):
        """The supplies a chip lives on, without those it makes itself."""
        got = {n for n in circuit.nets[ref] & rails - {net}
               if any(types.get((r, p)) == "power_in" for r, p in circuit.on[n] if r == ref) and ref not in made(n)
               and not any(circuit.kind.get(r) == "inductor" for r, _p in circuit.on[n])}
        return " or ".join(sorted(got)) if len(got) <= FEW else ""
    if givers := made(net):
        return givers[0], fed(givers[0])
    for r, _p in circuit.on[net]:
        if circuit.kind.get(r) in THROUGH and len(circuit.nets[r]) == 2:
            far = next(iter(circuit.nets[r] - {net}))
            chips = [q for q, _p in circuit.on[far] if circuit.is_chip(q)]
            if far in circuit.signal and len(circuit.on[far]) < 5 and chips and circuit.kind.get(r) == "inductor":
                return f"{chips[0]} and {r}", fed(chips[0])
            if far not in circuit.signal and len(circuit.on[far]) > len(circuit.on[net]):
                return r, far
    plugs = sorted({r for r, _p in circuit.on[net] if circuit.kind.get(r) == "connector"})
    return (", ".join(plugs), "") if 0 < len(plugs) < 3 else ("", "")


def power_map(circuit, types: dict, sheets: dict, names: dict) -> list:
    """The lines of the map; ``sheets``: ``{part: its sheet}``, ``names``: what a net is drawn as."""
    def supply(n):          # one that the layout wires as a signal is a supply all the same
        return n not in circuit.signal or any(types.get(x) == "power_out" for x in circuit.on[n]) and sum(
            "capacitor" in str(circuit.kind.get(r)) for r, _p in circuit.on[n]) > 1
    rails = {n for n in circuit.on if supply(n) and not EARTH.search(n.upper()) and not n.startswith("Net-(")}
    used = {n: list(dict.fromkeys(sorted(sheets[r] for r, _p in circuit.on[n] if r in sheets))) for n in rails}
    come = {n: _source(circuit, types, n, rails) for n in rails}
    below = collections.defaultdict(list)
    for n in sorted(rails, key=lambda n: (-len(circuit.on[n]), n)):
        up = come[n][1]
        below[up if up in rails and up != n else ""].append(n)
    lines, seen = [], set()

    def tell(n, deep):
        if n in seen:
            return
        seen.add(n)
        who, up = come[n]
        from_ = f" from {who}" + (f", out of {names.get(up, up)}" if up and up not in rails else "") if who else ""
        lines.append("   " * deep + f"{names.get(n, n)}{from_}: {', '.join(used[n])}")
        for m in below[n]:
            tell(m, deep + 1)
    for n in (*below[""], *sorted(rails)):              # the second round is for supplies that feed each other
        tell(n, 0)
    return ["Power map (supply, its source, the sheets that use it)", *lines] if len(lines) > 1 else []


def feeds(circuit, types: dict, names: dict) -> dict:
    """``{net: "IPS feeds U4 pin 4"}`` for the supplies of a few chips."""
    out = {}
    for n, nodes in circuit.on.items():
        chips = sorted({r for r, _p in nodes if circuit.is_chip(r)})
        if EARTH.search(n.upper()) or not 0 < len(chips) <= FEW or sum("capacitor" in str(circuit.kind.get(r)) for r, _p in nodes) < 2:
            continue
        gives = [r for r in chips if any(types.get((q, p)) == "power_out" for q, p in nodes if q == r)]
        takes = [r for r in chips if r not in gives]
        out_ = {x for x in nodes if types.get(x) == "power_out"}
        who = [_pins(circuit, n, gives[0], out_)] if gives else [w for w in [_source(circuit, types, n, set())[0]] if w]
        takes = [r for r in takes if not (who and who[0].split()[0] == r)]
        said = ([f"from {who[0]}"] if who else []) + ([
            "for " + " and ".join(_pins(circuit, n, r) for r in takes)] if takes else [])
        out[names.get(n, n)] = f"{names.get(n, n)} " + ", ".join(said)
    return out
