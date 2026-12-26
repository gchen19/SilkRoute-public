"""The accept gate for router-in-the-loop placement repair (SR-1452).

A router-in-the-loop repair that keeps a round on ``(failures, router iterations)``
alone knows nothing about a datasheet recipe. Measured 2026-09-06 on bq25622: that key
closed the last net (SDA) by moving L1 8 mm, and our rule grade fell 1.000 → 0.968
(``path_short`` SYS↔VBUS 14.7 → 20.5 mm). :mod:`route_feedback_quench` asks this gate
after each round's route (:func:`judge`); as a command it grades one round by hand:
``CMD <placed> <routed> <route.json>`` prints one line ``SCORE=<float>`` (lower is
better), and a non-zero exit, or no SCORE line, **rejects** the round.

Verdict, in order (a REJECT is an exit code, a ranking is the SCORE):

1. **DRC in place** on the routed board, against the ORIGINAL project rules
   (``--rules-from``), after a zone refill — never the loop's staged copy,
   which the router may have written down (SR-1108/SR-1455). ``floor`` =
   unconnected + ERROR violations. A floor above the baseline REJECTS.
2. **The placement's own errors** (:func:`placement_errors`), of every kind DRC has: between
   parts, or between a part and an edge, a rule area or copper that was on the board before the
   route. The router did not make them and cannot repair them. More of any one kind than on
   the best board so far (``--best-placement-errors``) REJECTS, whatever the round closes:
   the floor alone would let two closed nets pay for a short.
   The loop asks the same of the placement BEFORE it routes it (:func:`placed_census`,
   :func:`at_fault`): there KiCad sees the parts alone, a pad in a pour included, and a DRC
   takes less than a second. Only a board from that check is routed and comes here.
3. **The recipe grade** (:func:`authoring.recipes.considerations_report.grade_considerations`, the
   body of the ``grade_layout_considerations`` tool)
   on the placed board. A ``placement_mean`` below the baseline minus
   ``--grade-tolerance`` REJECTS — the E3 regression is exactly this.
4. Otherwise ``SCORE = floor + 1e-9 · router_iterations`` (from the
   route.json when present): fewer open nets / errors first, cheaper route as
   the tie-break — the M5 key with the grade as a hard constraint rather than
   a weighted term (no measured exchange rate exists between them).

Runs as ``python -m silkrein.layout.authoring.pcb.route_feedback_accept …``.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import re
import sys
from collections import Counter
from collections.abc import Collection
from pathlib import Path
from typing import Any

REJECT_FLOOR = 3
REJECT_GRADE = 4
REJECT_ERROR = 5
REJECT_PLACEMENT = 6

#: What a kind may take the place of. KiCad reports two pads that touch as a short and not as
#: a clearance error too, so a part that comes out of a short but not yet far enough makes a
#: ``clearance`` error out of a ``shorting_items`` one. Of 129 rounds that the saved loop runs
#: of #908 had kept, this lets 8 repairs pass that a count of each kind alone would refuse.
_LESSER = {"clearance": ("shorting_items",)}
# How DRC words an item that belongs to a footprint, or to the board's edge.
_OF_A_PART = re.compile(r"^Footprint | of [^\]\s]+(?: on |$)")
_EDGE = " on Edge.Cuts"


def census(routed: Path, rules_from: Path, cli=None) -> dict:
    """``{unconnected, open_nets, drc_errors, drc_kinds, placement_errors, floor}`` for
    ``routed`` graded in place against ``rules_from``'s project, refilled first when it has
    zones. ``open_nets``: the nets of the unconnected items, as DRC prints them."""
    from silkrein.core.cli import KiCadCli
    from silkrein.core.run_report import require_report
    from silkrein.route.explain_board import nets_of
    cli = cli or KiCadCli()
    with contextlib.suppress(Exception):               # a refill that cannot run is not a verdict
        if "(zone" in routed.read_text(errors="replace"):
            cli.refill_zones(routed, rules_from=rules_from)
    rep = require_report(cli.drc(routed, report_path=routed.with_suffix(".accept.drc.json"),
                                 schematic_parity=False, rules_from=rules_from))
    unc = rep.get("unconnected_items", []) or []
    errs = [v for v in rep.get("violations", []) if v.get("severity") == "error"]
    kinds: dict[str, int] = {}
    for v in errs:
        kinds[str(v.get("type"))] = kinds.get(str(v.get("type")), 0) + 1
    return {"unconnected": len(unc), "open_nets": sorted({n for v in unc for n in nets_of(v, {})}),
            "drc_errors": len(errs), "drc_kinds": kinds,
            "placement_errors": placement_errors(errs, rules_from),
            "floor": len(unc) + len(errs)}


def placement_errors(errors: list[dict], board: Path, *, routed: bool = True) -> dict[str, int]:
    """How many of the DRC ``errors`` the placement alone makes, of each kind: a part, or
    anything a part carries, is in it, and nothing that the router laid. No kind is left out.
    One that a move cannot change (a ring too thin, a courtyard that does not close) is there
    as often before a move as after it.

    ``board`` is the board before the route: copper whose uuid it holds was there already.
    ``routed=False``: ``errors`` are of ``board`` itself, where the router has laid nothing. On
    a routed board a zone counts as the router's: its fill goes round the new tracks, and a
    pad's thermal spokes with it."""
    before = board.read_text(errors="replace") if routed and board.is_file() else ""

    def laid(item: dict) -> bool:
        words, uuid = str(item.get("description", "")), str(item.get("uuid", ""))
        return not (_OF_A_PART.search(words) or words.endswith(_EDGE)
                    or (not words.startswith("Zone") and uuid and uuid in before))
    return dict(Counter(
        str(v.get("type")) for v in errors
        if any(_OF_A_PART.search(str(i.get("description", ""))) for i in v.get("items") or [])
        and not (routed and any(map(laid, v["items"])))))


def more_errors(mine: dict[str, int], best: dict[str, int]) -> dict[str, tuple[int, int]]:
    """The kinds of which ``mine`` has more than ``best``, ``{kind: (best, mine)}``. A kind is
    held to its own count, so that fewer errors of one do not pay for a new one of another;
    only the lesser half of a short may take its place (:data:`_LESSER`)."""
    out = {}
    for kind in sorted(mine):
        group = (kind, *_LESSER.get(kind, ()))
        was, now = (sum(c.get(k, 0) for k in group) for c in (best, mine))
        if now > was:
            out[kind] = (best.get(kind, 0), mine[kind])
    return out


def _wording(more: dict[str, tuple[int, int]]) -> str:
    return ", ".join(f"{kind} {was} -> {now}" for kind, (was, now) in more.items())


# --- the placement before its route -------------------------------------------------------

def placed_census(placed: Path, rules_from: Path, cli=None) -> dict:
    """``{kinds, errors}``: KiCad's errors on a board that is placed and not yet routed, its
    zones filled for the check alone, as :func:`placement_errors` counts them."""
    from silkrein.core.cli import KiCadCli
    from silkrein.core.run_report import require_report
    rep = require_report((cli or KiCadCli()).drc(
        placed, report_path=placed.with_suffix(".placed.drc.json"), schematic_parity=False,
        rules_from=rules_from, refill_zones=True))
    errs = [v for v in rep.get("violations", []) if v.get("severity") == "error"]
    return {"kinds": placement_errors(errs, placed, routed=False), "errors": errs}


def at_fault(new: dict, best: dict, moved: Collection[str]) -> tuple[set[str], str]:
    """``(refs, why)`` of a placement by the :func:`placed_census` of it and of the best one so
    far: the ``moved`` parts that its new errors name, and what those are. ``why`` is empty
    for a placement that is no worse."""
    more = more_errors(new["kinds"], best["kinds"])
    if not more:
        return set(), ""

    def key(v: dict) -> tuple:
        return v.get("type"), *sorted(str(i.get("description", "")) for i in v.get("items") or [])
    known = Counter(map(key, best["errors"]))
    fresh = Counter(map(key, new["errors"])) - known
    words = [w for kind, *items in fresh if kind in more for w in items]
    refs = {r for r in moved if any(_names(w, r) for w in words)}
    return refs, f"KiCad finds more errors on the placed board: {_wording(more)}"


def _names(words: str, ref: str) -> bool:
    """Is the item that DRC words so the part ``ref`` or something it carries?"""
    return words == f"Footprint {ref}" or words.endswith(f" of {ref}") or f" of {ref} on " in words


def grade(placed: Path, spec: dict, recipe: Any) -> float | None:
    """The recipe's ``placement_mean`` over every bound IC (min across ICs),
    or ``None`` when the recipe binds nothing on this board."""
    from ..recipes.considerations_report import grade_considerations as grade_layout_considerations
    g = grade_layout_considerations(str(placed), spec, recipe)
    means = [x.get("placement_mean") for x in (g.get("grades") or [])
             if isinstance(x.get("placement_mean"), (int, float))]
    return min(means) if means else None


def route_iterations(route_json: Path | None) -> int:
    if not route_json or not route_json.exists():
        return 0
    try:
        data = json.loads(route_json.read_text())
    except (OSError, json.JSONDecodeError):
        return 0
    for key in ("iterations", "total_iterations", "router_iterations"):
        v = data.get(key) if isinstance(data, dict) else None
        if isinstance(v, (int, float)):
            return int(v)
    return 0


def verdict(placed: Path, routed: Path, route_json: Path | None, *, spec: dict, recipe: Any,
            rules_from: Path, baseline_floor: int | None, baseline_mean: float | None,
            grade_tolerance: float, best_placement_errors: dict[str, int] | None = None,
            cli=None) -> dict:
    """The gate as data: ``{accept, exit_code, score, floor, mean, why, census}``.
    ``best_placement_errors``: of the best board so far, by kind."""
    c = census(routed, rules_from, cli=cli)
    out: dict[str, Any] = {"census": c, "floor": c["floor"], "mean": None}
    if baseline_floor is not None and c["floor"] > baseline_floor:
        out.update(accept=False, exit_code=REJECT_FLOOR, score=None,
                   why=f"floor {c['floor']} > baseline {baseline_floor} "
                       f"({c['unconnected']}u + {c['drc_errors']}e: {c['drc_kinds']})")
        return out
    if best_placement_errors is not None and (
            more := more_errors(c.get("placement_errors") or {}, best_placement_errors)):
        out.update(accept=False, exit_code=REJECT_PLACEMENT, score=None,
                   why=f"the placement makes more errors than on the best board so far: "
                       f"{_wording(more)}")
        return out
    mean = grade(placed, spec, recipe)
    out["mean"] = mean
    if (mean is not None and baseline_mean is not None
            and mean < baseline_mean - grade_tolerance):
        out.update(accept=False, exit_code=REJECT_GRADE, score=None,
                   why=(f"placement_mean {mean:.4f} < baseline {baseline_mean:.4f} "
                        f"- tolerance {grade_tolerance}"))
        return out
    out.update(accept=True, exit_code=0, score=score(c["floor"], route_iterations(route_json)),
               why="ok")
    return out


def score(floor: int, iterations: int | None) -> float:
    """What ranks two placements the gate passes; lower is better."""
    return floor + 1e-9 * (iterations or 0)


def refusal(why: str) -> dict:
    """The verdict on a round that gave nothing to grade."""
    return {"accept": False, "exit_code": REJECT_ERROR, "score": None, "why": why,
            "floor": None, "mean": None}


def judge(placed: Path, routed: Path, route_json: Path | None, **kw) -> dict:
    """:func:`verdict`, with a round that cannot be graded refused, not raised."""
    try:
        return verdict(placed, routed, route_json, **kw)
    except Exception as exc:                          # the loop must see a REJECT, not a traceback
        return refusal(f"{type(exc).__name__}: {exc}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("placed", type=Path)
    ap.add_argument("routed", type=Path)
    ap.add_argument("route_json", type=Path, nargs="?")
    ap.add_argument("--spec", type=Path, required=True, help="circuit spec JSON")
    ap.add_argument("--recipe", required=True, help="library name or recipe JSON path")
    ap.add_argument("--rules-from", type=Path, required=True,
                    help="the ORIGINAL board (its .kicad_pro is the ruler)")
    ap.add_argument("--baseline-floor", type=int, default=None)
    ap.add_argument("--baseline-mean", type=float, default=None)
    ap.add_argument("--best-placement-errors", type=json.loads, default=None,
                    help="census.placement_errors of the best board so far, as JSON")
    ap.add_argument("--grade-tolerance", type=float, default=0.005)
    ap.add_argument("--log", type=Path, default=None, help="append the verdict as one JSON line")
    a = ap.parse_args(argv)
    try:
        spec = json.loads(a.spec.read_text())
        recipe: Any = a.recipe
        if a.recipe.endswith(".json") and Path(a.recipe).exists():
            recipe = json.loads(Path(a.recipe).read_text())
        v = judge(a.placed, a.routed, a.route_json, spec=spec, recipe=recipe,
                  rules_from=a.rules_from, baseline_floor=a.baseline_floor,
                  baseline_mean=a.baseline_mean, grade_tolerance=a.grade_tolerance,
                  best_placement_errors=a.best_placement_errors)
    except (OSError, ValueError) as exc:              # an unreadable spec or recipe
        v = refusal(f"{type(exc).__name__}: {exc}")
    v["placed"] = str(a.placed)
    v["routed"] = str(a.routed)
    if a.log:
        with a.log.open("a") as fh:
            fh.write(json.dumps(v, default=str) + "\n")
    brief = {k: v[k] for k in ("accept", "floor", "mean", "why")}
    print(f"ACCEPT_VERDICT: {json.dumps(brief, default=str)}")
    if v["accept"]:
        print(f"SCORE={v['score']}")
    return int(v["exit_code"])


if __name__ == "__main__":
    sys.exit(main())
