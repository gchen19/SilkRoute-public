"""#320 — KiCad library-footprint pass-through for the PCB emitter.

The authoring PCB writer is otherwise catalog-only: ``PartSpec.footprint`` must
be one of the 26 parametric ``FOOTPRINT_CATALOG`` keys. This module lets a spec
reference **any real KiCad library footprint** by its fully-qualified
``Lib:Footprint`` id (a value containing ``:``), e.g.

    Package_SO:MSOP-8_3x3mm_P0.65mm
    Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical
    Connector_USB:USB_C_Receptacle_GCT_USB4105-xx-A_16P_TopMnt_Horizontal

It resolves the ``.kicad_mod`` through the same on-disk roots
``fetch_footprint`` uses (KiCad's shipped ``*.pretty`` dirs; on macOS under
``/Applications/KiCad/KiCad.app/Contents/SharedSupport/footprints``, plus the
``KICAD_FOOTPRINT_DIR`` override), then registers a ``FOOTPRINT_CATALOG`` entry
so every geometry consumer (bbox, placer, DRC pad map) works unchanged. The
entry also stashes the raw ``.kicad_mod`` text so :func:`emit_library_footprint`
can render the footprint **verbatim-equivalent** — real pad names (``A4``/``B4``/
``SH``), through-hole drills, silk/courtyard/fab graphics, and the ``(model …)``
3D reference are all preserved. Nets bind by pad **name**, not index.

Design note (CLAUDE.md pad-rotation gotcha): each pad's local ``(at px py)``
offset is emitted un-rotated exactly as the library stores it; the footprint's
outer ``(at fx fy frot)`` carries the placement rotation. We never pre-rotate
pad offsets.
"""
from __future__ import annotations

import contextlib
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Optional

import sexpdata
from silkroute.core import sexpr
from silkroute.core.lib_id_policy import check_lib_id, within_library
from silkroute.parts.footprints.parse import Footprint, parse_kicad_mod


class FootprintResolutionError(ValueError):
    """A ``Lib:Footprint`` id could not be resolved to a ``.kicad_mod`` on disk.

    Carries the tried search roots so the caller (build_project) can surface a
    clear "here's what I looked for" message instead of a silent substitution.
    """

    def __init__(self, fp_id: str, tried: list[str]):
        self.fp_id = fp_id
        self.tried = tried
        joined = "\n  ".join(tried) if tried else "(no library roots found)"
        super().__init__(
            f"could not resolve library footprint {fp_id!r}. Tried:\n  {joined}\n"
            "Check the Lib:Footprint id (KiCad's footprint chooser shows the exact "
            "library + name), or set KICAD_FOOTPRINT_DIR to the .pretty parent dir."
        )


def is_library_footprint_id(footprint: str) -> bool:
    """A footprint value is a library reference iff it contains ``:`` — the KiCad
    ``Lib:Footprint`` separator. (The dynamic ``11d:`` resolver keys also contain
    ``:`` but are registered into the catalog before emission, so they never
    reach this path.)"""
    return isinstance(footprint, str) and ":" in footprint


# --- #315 through-hole catalog families (aliases to the pass-through) ------
#
# Rather than hand-roll TH land geometry (drills, courtyards, silk) — which
# would duplicate what KiCad already ships and drift from it — the #315 catalog
# families are implemented as ALIASES that map a friendly parametric key to a
# real ``Lib:Footprint`` id resolved through the milestone-2 pass-through. This
# gives correct pads/drills/silk/3D-model for free, stays in lock-step with the
# installed KiCad libraries, and needs zero geometry code. See PROGRESS_320.md
# for the rationale.
#
# Parametric families (``N`` = pin count):
#   DIP-<N>            -> Package_DIP:DIP-<N>_W7.62mm            (300-mil row)
#   PinHeader_1x<N>    -> Connector_PinHeader_2.54mm:PinHeader_1x<NN>_P2.54mm_Vertical
#   PinHeader_2x<N>    -> Connector_PinHeader_2.54mm:PinHeader_2x<NN>_P2.54mm_Vertical
#   ScrewTerminal_1x<N>-> TerminalBlock_Phoenix:...MKDS-1,5-<N>-5.08_1x<NN>_P5.08mm_Horizontal
# Exact-name families:
#   Potentiometer_3386 -> Potentiometer_THT:Potentiometer_Bourns_3386P_Vertical (3-lead trimmer)
#   R_Axial_THT        -> Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal
#   C_Radial_THT       -> Capacitor_THT:CP_Radial_D5.0mm_P2.50mm  (radial electrolytic)
#   C_Disc_THT         -> Capacitor_THT:C_Disc_D5.0mm_W2.5mm_P5.00mm (disc / film)
_TH_ALIAS_EXACT: dict[str, str] = {
    "Potentiometer_3386": "Potentiometer_THT:Potentiometer_Bourns_3386P_Vertical",
    "R_Axial_THT": "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal",
    "C_Radial_THT": "Capacitor_THT:CP_Radial_D5.0mm_P2.50mm",
    "C_Disc_THT": "Capacitor_THT:C_Disc_D5.0mm_W2.5mm_P5.00mm",
}

_TH_ALIAS_PATTERNS = [
    (re.compile(r"^DIP-(\d+)$"),
     lambda n: f"Package_DIP:DIP-{n}_W7.62mm"),
    (re.compile(r"^PinHeader_1x(\d+)$"),
     lambda n: f"Connector_PinHeader_2.54mm:PinHeader_1x{n:02d}_P2.54mm_Vertical"),
    (re.compile(r"^PinHeader_2x(\d+)$"),
     lambda n: f"Connector_PinHeader_2.54mm:PinHeader_2x{n:02d}_P2.54mm_Vertical"),
    (re.compile(r"^ScrewTerminal_1x(\d+)$"),
     lambda n: (f"TerminalBlock_Phoenix:TerminalBlock_Phoenix_MKDS-1,5-{n}-5.08"
                f"_1x{n:02d}_P5.08mm_Horizontal")),
]


def resolve_th_alias(key: str) -> Optional[str]:
    """Map a friendly #315 TH catalog key to a real ``Lib:Footprint`` id, else None.

    Recognises the exact-name families and the parametric ``DIP-<N>`` /
    ``PinHeader_1x<N>`` / ``PinHeader_2x<N>`` / ``ScrewTerminal_1x<N>`` forms.
    Returning an id does not guarantee the footprint is installed — resolution
    (and a clear error on a miss) happens in :func:`register_library_footprint`."""
    if not isinstance(key, str):
        return None
    if key in _TH_ALIAS_EXACT:
        return _TH_ALIAS_EXACT[key]
    for pat, build in _TH_ALIAS_PATTERNS:
        m = pat.match(key)
        if m:
            return build(int(m.group(1)))
    return None


def is_th_catalog_alias(key: str) -> bool:
    """True if ``key`` is a recognised #315 TH catalog family alias."""
    return resolve_th_alias(key) is not None


def footprint_search_roots() -> list[Path]:
    """The on-disk ``*.pretty`` parent roots, same as ``fetch_footprint`` uses."""
    from silkroute.parts.footprints.kicad_builtin import _footprint_roots, _symbol_roots
    return _footprint_roots(_symbol_roots())


def _lazy_search_roots() -> Iterator[Path]:
    """:func:`footprint_search_roots` in the same order, listing ``/tmp`` for an
    AppImage mount (about 2 ms on a busy box, 90 % of the cost) only for a
    caller the fixed roots did not satisfy. A re-check of registered footprints
    runs on every ``parse_spec`` — over 1000 times in one schematic build."""
    from silkroute.parts.authoring.symbol_lib import _fixed_stock_library_roots
    from silkroute.parts.footprints.kicad_builtin import _footprint_roots
    fixed = _footprint_roots([r for r in _fixed_stock_library_roots() if r.is_dir()])
    yield from fixed
    yield from (r for r in footprint_search_roots() if r not in fixed)


def resolve_library_footprint_path(
    fp_id: str, *, roots: Iterable[Path] | None = None,
) -> tuple[Path | None, list[str]]:
    """``Lib:Name`` → the first matching ``<root>/<Lib>.pretty/<Name>.kicad_mod``.

    Returns ``(path_or_None, tried)`` where ``tried`` is the list of candidate
    paths checked (for a clear error message on a miss). ``roots`` is
    :func:`footprint_search_roots` (the default), from a caller that resolves
    many ids at once."""
    lib, _, name = fp_id.partition(":")
    tried: list[str] = []
    if not lib or not name:
        return None, tried
    # #2655: under a workspace root neither half may be a path.
    check_lib_id(fp_id, what="footprint id")
    for root in footprint_search_roots() if roots is None else roots:
        cand = root / f"{lib}.pretty" / f"{name}.kicad_mod"
        tried.append(str(cand))
        if cand.is_file():
            return within_library(cand, root / f"{lib}.pretty", lib_id=fp_id,
                                  what="footprint id"), tried
    return None, tried


def _pad_geometry(fp: Footprint) -> tuple[list, dict]:
    """Build the ``(pads, pad_meta)`` a ``FOOTPRINT_CATALOG`` entry needs.

    ``pads`` are ``(number, (x, y), (w, h))`` tuples (the shape every geometry
    consumer expects); a 90°/270° pad swaps ``(w, h)`` so the axis-aligned land
    bbox stays correct (mirrors :func:`footprint_resolver.footprint_to_catalog_entry`).
    ``pad_meta`` carries per-pad through-hole info so even the *catalog* emit path
    would render drills correctly — the verbatim path uses the raw text instead."""
    pads: list = []
    pad_meta: dict = {}
    for p in fp.pads:
        if not p.number:
            continue  # mechanical / fiducial pad — not netlisted, no bbox weight
        w, h = p.size_mm
        rot = p.rotation_deg % 360.0
        if rot in (90.0, 270.0):
            w, h = h, w
        pads.append((p.number, (p.position_mm[0], p.position_mm[1]), (w, h)))
        if p.pad_type in ("thru_hole", "np_thru_hole"):
            pad_meta[p.number] = {
                "pad_type": p.pad_type,
                "shape": p.shape,
                "drill_mm": p.drill_mm,
                "layers": list(p.layers) if p.layers else ["*.Cu", "*.Mask"],
            }
    return pads, pad_meta


def build_catalog_entry(fp_id: str, path: Path) -> dict:
    """Parse ``path`` into a catalog entry that both places and emits verbatim.

    Extra keys beyond the standard ``{pads, attr, namespace}``:
      * ``pad_meta``     — per-pad TH metadata (belt-and-suspenders catalog emit)
      * ``library_fp_id``      — the lib-qualified id, emitted as the footprint name
      * ``library_source_text``— raw ``.kicad_mod`` text for verbatim emission
      * ``pad_shapes``   — ``{number: [shape, roundrect_rratio]}`` for every
        numbered pad (#2032): the verbatim emit writes the library's own pad
        shape, which the pad-collision test (:mod:`.pcb.pad_clash`) must judge —
        a stock ``rect`` switch or inductor land is not the catalog families'
        ``roundrect`` 0.25.
      * ``pad_angles``   — ``{number: degrees}`` for every numbered pad drawn at
        an angle that is not a multiple of 90° (#2032): ``pads`` keeps such a
        pad's size un-swapped, so :mod:`.pcb.pad_clash` turns its box by this on
        top of the footprint's rotation. A 90° / 270° pad is already swapped
        into ``pads`` and is not listed.
    """
    # One read: pads and verbatim text must come from the same version of a
    # file that may be rewritten under us (#3056).
    text = path.read_text()
    fp = parse_kicad_mod(path, text=text)
    pads, pad_meta = _pad_geometry(fp)
    if not pads:
        raise FootprintResolutionError(fp_id, [f"{path} (parsed but has no numbered pads)"])
    return {
        "pads": pads,
        "attr": fp.attr or "smd",
        "namespace": fp_id,
        "pad_meta": pad_meta,
        "pad_shapes": {p.number: [p.shape, p.roundrect_rratio] for p in fp.pads if p.number},
        "pad_angles": {p.number: p.rotation_deg % 360.0 for p in fp.pads
                       if p.number and (p.rotation_deg % 90.0) != 0.0},
        "library_fp_id": fp_id,
        "library_source_text": text,
    }


class _FromFile(dict):
    """A catalog entry :func:`register_library_footprint` read from a file —
    the only kind :func:`refresh_library_footprints` may replace (#3056).

    The ownership travels with the entry: a built-in family, a Phase 11d entry,
    a caller's own ``register_footprint`` or a ``{**entry, ...}`` derived from
    this one is a plain ``dict`` and is never touched."""


class _Replay:
    """An iterator's items, pulled once and replayed for every later pass."""

    def __init__(self, items: Iterator[Path]):
        self._rest = items
        self._seen: list[Path] = []

    def __iter__(self) -> Iterator[Path]:
        yield from self._seen
        for item in self._rest:
            self._seen.append(item)
            yield item


def _is_current(entry: _FromFile, roots: Iterable[Path]) -> bool:
    """Would resolving its id now read the text ``entry`` was built from?

    The content itself is compared, not ``(path, mtime, size)``: a same-size
    rewrite inside one mtime tick is invisible to a stat, and an id that now
    resolves to another file with the same text is the same footprint. Any
    failure to resolve or read is "no"; re-registering reports it."""
    try:
        path, _tried = resolve_library_footprint_path(entry["library_fp_id"], roots=roots)
        return path is not None and path.read_text() == entry["library_source_text"]
    except (OSError, ValueError):   # LibIdRefused / undecodable are ValueErrors
        return False


def _load(key: str, fp_id: str) -> None:
    """Read the file ``fp_id`` resolves to now and register it under ``key``."""
    from silkroute.parts.authoring.pcb.footprint_registry import (
        register_footprint,  # lazy: import cycle
    )

    path, tried = resolve_library_footprint_path(fp_id)
    if path is None:
        raise FootprintResolutionError(fp_id, tried)
    register_footprint(key, _FromFile(build_catalog_entry(fp_id, path)))


def refresh_library_footprints(keys) -> list[str]:
    """Re-read every catalog entry among ``keys`` that this module registered
    from a ``.kicad_mod`` which has since been rewritten, shadowed by another
    file on the search roots, or removed (#3056); return the keys that changed.

    ``parse_spec`` calls this once per spec, so a long-lived server answers as
    a fresh process would. An entry whose file is gone or no longer parses is
    removed, not kept: registering the id again then raises what a fresh
    process raises. The geometry caches in :mod:`.pcb.footprint_geom` compare
    the source text they were computed from, so they follow the new entry."""
    from silkroute.parts.authoring.pcb.footprint_catalog import (
        FOOTPRINT_CATALOG,  # lazy: import cycle
    )

    catalog = FOOTPRINT_CATALOG
    held = {k: catalog[k] for k in keys
            if isinstance(k, str) and isinstance(catalog.get(k), _FromFile)}
    if not held:
        return []
    roots = _Replay(_lazy_search_roots())
    changed: list[str] = []
    for key, entry in held.items():
        if _is_current(entry, roots):
            continue
        catalog.pop(key, None)
        changed.append(key)
        # A failure leaves it unregistered; the caller that needs it registers
        # it again and gets the error.
        with contextlib.suppress(Exception):
            _load(key, entry["library_fp_id"])
    return changed


def register_library_footprint(fp_id: str, *, catalog_key: Optional[str] = None) -> str:
    """Resolve + register ``fp_id`` into ``FOOTPRINT_CATALOG``; return the key.

    ``catalog_key`` (default ``fp_id``) is the key the entry is registered under
    — used by the #315 TH aliases so a friendly key (``DIP-8``) registers the
    resolved library footprint (``Package_DIP:DIP-8_W7.62mm``) while the emitted
    footprint still carries the real lib-qualified name.

    Idempotent while the file behind the id is unchanged; a rewritten file is
    read again (:func:`refresh_library_footprints`). A key this module did not
    register — a built-in family, a caller's own entry — is a no-op. Raises
    :class:`FootprintResolutionError` on a miss (no silent substitution)."""
    from silkroute.parts.authoring.pcb.footprint_catalog import FOOTPRINT_CATALOG
    key = catalog_key or fp_id
    refresh_library_footprints((key,))
    if key not in FOOTPRINT_CATALOG:
        _load(key, fp_id)
    return key


def register_th_alias(alias_key: str) -> str:
    """Register a #315 TH catalog alias (``DIP-8``, ``PinHeader_1x04``, …).

    Resolves the alias to a real ``Lib:Footprint`` id and registers it under the
    friendly ``alias_key``. Raises :class:`FootprintResolutionError` if the alias
    is unknown or the resolved footprint isn't installed."""
    lib_id = resolve_th_alias(alias_key)
    if lib_id is None:
        raise FootprintResolutionError(alias_key, ["not a known TH catalog alias"])
    return register_library_footprint(lib_id, catalog_key=alias_key)


# --- verbatim emission -----------------------------------------------------


def _sym(name: str) -> sexpdata.Symbol:
    return sexpdata.Symbol(name)


def _fmt_atom(a) -> str:
    if isinstance(a, sexpdata.Symbol):
        return a.value()
    if isinstance(a, bool):
        return "yes" if a else "no"
    if isinstance(a, int):
        return str(a)
    if isinstance(a, float):
        s = f"{a:.6f}".rstrip("0").rstrip(".")
        return "0" if s in ("", "-0") else s
    # string
    return '"' + str(a).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _dump_node(node, level: int) -> str:
    """Serialize a parsed S-expr node to KiCad-style tab-indented text.

    Leading scalar atoms ride the head line (``(pad "1" thru_hole roundrect``);
    every list child nests one tab deeper on its own line. Not byte-identical to
    KiCad's own writer, but structurally faithful and round-trip parseable —
    "verbatim-equivalent" per the issue."""
    tab = "\t" * level
    if not isinstance(node, list):
        return tab + _fmt_atom(node)
    if not node:
        return tab + "()"
    inline = [_fmt_atom(node[0])]
    i = 1
    while i < len(node) and not isinstance(node[i], list):
        inline.append(_fmt_atom(node[i]))
        i += 1
    line = tab + "(" + " ".join(inline)
    child_lines: list[str] = []
    while i < len(node):
        child = node[i]
        if isinstance(child, list):
            child_lines.append(_dump_node(child, level + 1))
        else:  # a scalar following a list child (rare) — own line
            child_lines.append("\t" * (level + 1) + _fmt_atom(child))
        i += 1
    if child_lines:
        return line + "\n" + "\n".join(child_lines) + "\n" + tab + ")"
    return line + ")"


# Footprint-level nodes that describe the *library template* instance and must
# be replaced with this board placement's own values.
_DROP_FP_LEVEL = {"version", "generator", "generator_version", "layer",
                  "uuid", "at", "tstamp", "path", "sheetname", "sheetfile"}

# --- #491 back-side emission ------------------------------------------------
#
# Library footprints are stored front-side. A part placed on ``B.Cu`` must have
# its per-layer geometry moved to the back, or KiCad and DRC read a back part's
# copper as being on the FRONT — on a two-sided board that silently shorts
# whatever is above it (the reported case: a back-mounted coin-cell holder's
# spring pads shorting every top-side net, 18 ``shorting_items``).
#
# Side-paired layers only. ``*.Cu`` / ``*.Mask`` wildcards on through-hole pads
# span every layer already and MUST NOT be rewritten.
_SIDE_LAYER_PAIRS = (
    ("F.Cu", "B.Cu"), ("F.Mask", "B.Mask"), ("F.Paste", "B.Paste"),
    ("F.SilkS", "B.SilkS"), ("F.CrtYd", "B.CrtYd"), ("F.Fab", "B.Fab"),
    ("F.Adhes", "B.Adhes"),
)
_FLIPPED_LAYER = {f: b for f, b in _SIDE_LAYER_PAIRS}
_FLIPPED_LAYER.update({b: f for f, b in _SIDE_LAYER_PAIRS})

# Nodes carrying text whose justification must gain ``mirror`` on a back layer
# (KiCad reads back silk through the board; without it DRC raises
# ``nonmirrored_text_on_back_layer``). Matches ``pcb_writer``'s catalog path.
_TEXT_TAGS = {"fp_text", "property", "gr_text"}


def _flip_layer_atoms(node: list) -> None:
    """Swap ``F.<x>``↔``B.<x>`` in a ``(layer …)`` / ``(layers …)`` node in place."""
    for i, atom in enumerate(node[1:], start=1):
        if isinstance(atom, str) and atom in _FLIPPED_LAYER:
            node[i] = _FLIPPED_LAYER[atom]


def _node_is_back(node: list) -> bool:
    layer = sexpr.first(node, "layer")
    if layer is None or len(layer) < 2:
        return False
    return isinstance(layer[1], str) and layer[1].startswith("B.")


def _mirror_text_justify(node: list) -> None:
    """Ensure a back-layer text node's ``(effects …)`` carries ``(justify mirror)``."""
    effects = sexpr.first(node, "effects")
    if effects is None:
        return
    justify = sexpr.first(effects, "justify")
    if justify is None:
        effects.append([_sym("justify"), _sym("mirror")])
        return
    if not any((sexpr._sym(a) or a) == "mirror" for a in justify[1:]):
        justify.append(_sym("mirror"))


def _flip_to_back(node) -> None:
    """Recursively move a footprint child's geometry to the back side.

    Layer names are swapped; local coordinates are left ALONE. That is
    deliberate and matches ``pcb_writer``'s catalog pad path, which documents the
    same choice: KiCad mirrors a ``B.Cu`` footprint across X on export, so the
    routed copper for a back part is the mirror of this un-negated layout. Closing
    that is a known, separately-scoped gap (see
    ``design/backside_relocation_result_2026-06-24.md``) — negating offsets here
    would shift the proven ``side="opposite"`` boot-cap path. This function's job
    is only to stop back-side copper being emitted on front-side layers.
    """
    if not isinstance(node, list):
        return
    tag = sexpr.tag_of(node)
    if tag in ("layer", "layers"):
        _flip_layer_atoms(node)
        return
    for child in node:
        if isinstance(child, list):
            _flip_to_back(child)
    if tag in _TEXT_TAGS and _node_is_back(node):
        _mirror_text_justify(node)


def _mark_dnp(kept: list) -> None:
    """Add ``dnp`` to the footprint's ``(attr …)`` node (one is added when the
    library footprint has none)."""
    attr = next((c for c in kept if isinstance(c, list)
                 and sexpr.tag_of(c) == "attr"), None)
    if attr is None:
        kept.insert(0, [_sym("attr"), _sym("dnp")])
    elif not any(str(t) == "dnp" for t in attr[1:]):
        attr.append(_sym("dnp"))


def emit_library_footprint(part, cat: dict, pad_net_assignments: dict,
                           bx: float, by: float, brot: float, fp_uuid: str) -> str:
    """Render a resolved library footprint as a board ``(footprint …)`` block.

    ``cat`` is the entry :func:`build_catalog_entry` registered (carries
    ``library_source_text``). ``pad_net_assignments[pad_name]`` = ``(net_id,
    net_name)`` — nets bind by pad NAME. ``(bx, by, brot)`` is the board pose;
    ``brot`` goes on the footprint's outer ``(at …)`` (pad offsets stay local).
    """
    root = sexpr.loads(cat["library_source_text"])
    if sexpr.tag_of(root) != "footprint":
        raise FootprintResolutionError(
            cat.get("library_fp_id", part.footprint),
            ["source text did not parse as a (footprint …) block"])

    fp_id = cat["library_fp_id"]
    children = list(root[2:])
    kept = [c for c in children
            if not (isinstance(c, list) and sexpr.tag_of(c) in _DROP_FP_LEVEL)]

    # Rewrite Reference/Value property values and inject per-pad nets in place.
    for c in kept:
        if not isinstance(c, list):
            continue
        tag = sexpr.tag_of(c)
        if tag == "property" and len(c) >= 3 and isinstance(c[1], str):
            if c[1] == "Reference":
                c[2] = part.ref
            elif c[1] == "Value":
                c[2] = part.value
        elif tag == "pad":
            pad_name = str(c[1]) if len(c) >= 2 else ""
            assign = pad_net_assignments.get(pad_name)
            if assign is not None:
                net_id, net_name = assign
                c.append([_sym("net"), int(net_id), str(net_name)])
            # #1253: a pad's ``(at x y angle)`` angle is ABSOLUTE in KiCad's file
            # format — the footprint rotation moves the pad's centre, the pad's
            # own angle orients its shape. A stock library stores pads at 0°, so
            # under a rotated outer ``(at … brot)`` the shapes stayed world-
            # aligned while their centres swung round (TPS62130 C1, a 1210 at
            # −120°: upright pads off a diagonal body). Mirror the catalog
            # emitter (``sexpr_emit._emit_pad``): add the footprint rotation to
            # every pad angle, normalised to [0, 360), omitted at 0 so unrotated
            # parts stay byte-identical. Local offsets are NOT rotated.
            if brot:
                at = sexpr.first(c, "at")
                if at is not None and len(at) >= 3:
                    local = float(at[3]) if len(at) >= 4 else 0.0
                    ang = (local + float(brot)) % 360.0
                    del at[3:]
                    if ang:
                        at.append(ang)

    # #2607: a DNP part is DNP on the board too — ``pcb export pos
    # --exclude-dnp`` reads the footprint, the BOM reads the symbol.
    if getattr(part, "dnp", False):
        _mark_dnp(kept)

    # #491: a part on the back needs its per-layer geometry on the back layers.
    # Library footprints are always stored front-side, so flip when placed there.
    if str(part.layer).startswith("B."):
        for c in kept:
            _flip_to_back(c)

    at_node = [_sym("at"), float(bx), float(by)]
    if brot:
        at_node.append(float(brot))
    new_root = [
        _sym("footprint"), fp_id,
        [_sym("layer"), str(part.layer)],
        [_sym("uuid"), fp_uuid],
        at_node,
        *kept,
    ]
    return _dump_node(new_root, 1)


__all__ = [
    "FootprintResolutionError",
    "is_library_footprint_id",
    "resolve_library_footprint_path",
    "register_library_footprint",
    "refresh_library_footprints",
    "resolve_th_alias",
    "is_th_catalog_alias",
    "register_th_alias",
    "build_catalog_entry",
    "emit_library_footprint",
]
