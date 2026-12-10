#!/usr/bin/env python3
"""Shard plan for the hosted test lanes (ci.yml's per-PR suite, heavy.yml).

A GitHub-hosted job is capped at 6 h, so a lane is split into named shards,
and a shard into ``parts`` jobs that run side by side. This file is the one
place that says which tests each job runs; the workflow reads its matrix back
out of ``matrix`` and checks the plan with ``check``.

    ci_shards.py matrix LANE              # GitHub matrix JSON: {"include": [...]}
    ci_shards.py markers LANE             # the lane's -m expression
    ci_shards.py select LANE SHARD PART   # write the job's node ids to stdout
    ci_shards.py check LANE               # every test of LANE in exactly one job

Run from ``kicad_mcp/`` with the project venv's python. ``select`` and
``check`` collect with pytest, so they see exactly what pytest would run.

Shards are either a list of files, the ``REMAINDER`` of the lane (every file
no other shard names), or ``LEDGER`` (the sch_gd_heavy ledger's own shard of
that name, ``tests/_sch_gd_heavy.py``). A shard's tests are dealt round-robin
over its parts, in node-id order, so a part's content is stable run to run.
A ``by_file`` shard deals whole files instead (largest first, each to the part
with the fewest tests so far), so a module fixture is built in one job only.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import tomllib

REMAINDER = "<remainder>"
LEDGER = "<ledger>"
MAX_MINUTES = 350           # hosted cap is 360; leave room for setup
PYPROJECT = Path(__file__).resolve().parents[1] / "kicad_mcp" / "pyproject.toml"


def default_markers() -> str:
    """The ``-m`` of pyproject's ``addopts``: what a bare ``pytest`` runs."""
    addopts = tomllib.loads(PYPROJECT.read_text())["tool"]["pytest"]["ini_options"]["addopts"]
    m = re.search(r"-m\s+'([^']*)'", addopts)
    if not m:
        raise SystemExit(f"no -m '...' in {PYPROJECT} addopts: {addopts!r}")
    return m.group(1)


@dataclass(frozen=True)
class Shard:
    name: str
    files: tuple[str, ...] | str   # files, REMAINDER or LEDGER
    parts: int = 1
    dist: str = "loadfile"
    workers: str = "auto"
    by_file: bool = False


@dataclass(frozen=True)
class Lane:
    markers: str
    shards: tuple[Shard, ...]
    needs: tuple[str, ...] = ()     # extra tools: "freerouting", "openems"


LANES: dict[str, Lane] = {
    # The per-PR suite (ci.yml): pyproject's default markers. ~24,700 tests,
    # ~600 runner-minutes on 2-vCPU private runners, more than one job's 3 h.
    "default": Lane(
        markers=default_markers(),
        needs=("freerouting",),
        shards=(Shard("default", REMAINDER, parts=8, by_file=True),),
    ),
    # Freerouting + bbox routing tests (~20 min).
    "routing": Lane(
        markers="(freerouting or bbox) and not openems",
        needs=("freerouting",),
        shards=(Shard("routing", REMAINDER),),
    ),
    # The slow tier. Shards follow the measured split of the old self-hosted
    # nightly; there they ran one after another, here side by side.
    "slow": Lane(
        markers="slow and not freerouting and not bbox and not openems and not sch_gd_heavy",
        shards=(
            Shard("registry", ("tests/test_sch_gd_registry.py",), dist="load"),
            Shard("corpus-sweeps", ("tests/test_netlist_equivalence.py",
                                    "tests/test_golden_harness.py"), parts=2),
            Shard("legibility", ("tests/test_legibility_floor.py",), dist="load"),
            Shard("solar-hier", ("tests/test_solar_charger_regression.py",), dist="load"),
            Shard("selection-invariant", ("tests/test_golden_selection_invariant.py",)),
            Shard("rescue-ladder", ("tests/test_rescue_fb_divider.py",)),
            Shard("remainder", REMAINDER),
        ),
    ),
    # openEMS FDTD solves. Each antenna acceptance test ran 4-5 h on an
    # 8-core box, so each gets its own job.
    "openems": Lane(
        markers="openems",
        needs=("openems",),
        shards=(
            Shard("antenna", ("tests/test_openems_744_meander_acceptance.py",
                              "tests/test_antenna_gate.py"), parts=3, dist="load"),
            Shard("rest", REMAINDER),
        ),
    ),
    # Weekly: the sch_gd_heavy rows. tps546c25's three rows took 2-3 h EACH.
    "sch-gd-heavy": Lane(
        markers="sch_gd_heavy and slow and not freerouting and not bbox and not openems",
        shards=(
            Shard("heavy-tps546c25", LEDGER, parts=3, dist="load"),
            Shard("heavy-corpus", LEDGER, parts=3, dist="load"),
            Shard("heavy-large-tier", LEDGER, parts=2, dist="load"),
        ),
    ),
}


def collect(markers: str, paths: list[str] | None = None,
            ignores: list[str] | None = None) -> list[str]:
    cmd = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--collect-only",
           "-q", "-m", markers, *(paths or []), *(f"--ignore={p}" for p in ignores or [])]
    out = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if out.returncode not in (0, 5):   # 5 = nothing collected
        sys.stderr.write(out.stdout[-4000:] + out.stderr[-4000:])
        raise SystemExit(f"collection failed ({out.returncode}): {' '.join(cmd)}")
    return sorted(line for line in out.stdout.splitlines() if "::" in line)


def named_files(lane: Lane) -> list[str]:
    return [f for s in lane.shards if isinstance(s.files, tuple) for f in s.files]


def shard_nodeids(lane: Lane, shard: Shard) -> list[str]:
    if shard.files == LEDGER:
        sys.path.insert(0, "tests")
        from _sch_gd_heavy import shard_nodeids as ledger
        wanted = set(ledger(shard.name))
        return [n for n in collect(lane.markers) if n in wanted]
    if shard.files == REMAINDER:
        return collect(lane.markers, ignores=named_files(lane))
    return collect(lane.markers, list(shard.files))


def deal_files(ids: list[str], parts: int) -> list[list[str]]:
    by_file: dict[str, list[str]] = {}
    for n in ids:
        by_file.setdefault(n.split("::", 1)[0], []).append(n)
    dealt: list[list[str]] = [[] for _ in range(parts)]
    for f in sorted(by_file, key=lambda f: (-len(by_file[f]), f)):
        min(dealt, key=len).extend(by_file[f])
    return [sorted(d) for d in dealt]


def part_nodeids(lane: Lane, shard: Shard, part: int) -> list[str]:
    ids = shard_nodeids(lane, shard)
    if shard.by_file:
        return deal_files(ids, shard.parts)[part - 1]
    return ids[part - 1::shard.parts]


def matrix(lane_name: str) -> dict:
    lane = LANES[lane_name]
    return {"include": [
        {"shard": s.name, "part": p, "parts": s.parts, "dist": s.dist,
         "workers": s.workers}
        for s in lane.shards for p in range(1, s.parts + 1)]}


def check(lane_name: str) -> list[str]:
    lane = LANES[lane_name]
    bad = []
    names = [s.name for s in lane.shards]
    if len(set(names)) != len(names):
        bad.append(f"duplicate shard names: {names}")
    if sum(s.files == REMAINDER for s in lane.shards) > 1:
        bad.append("more than one REMAINDER shard")
    files = named_files(lane)
    if len(set(files)) != len(files):
        bad.append(f"a file is named by more than one shard: {files}")
    seen: dict[str, str] = {}
    for s in lane.shards:
        ids = shard_nodeids(lane, s)
        if not ids:
            bad.append(f"shard {s.name!r} selects no tests")
        if s.parts > len(ids) > 0:
            bad.append(f"shard {s.name!r} has {s.parts} parts but {len(ids)} tests")
        if s.by_file and ids:
            dealt = deal_files(ids, s.parts)
            if not all(dealt):
                bad.append(f"shard {s.name!r} has {s.parts} parts but fewer files")
            if sorted(n for d in dealt for n in d) != sorted(ids):
                bad.append(f"shard {s.name!r}: dealing by file lost or doubled tests")
        for n in ids:
            if n in seen:
                bad.append(f"{n} is in shard {seen[n]!r} and {s.name!r}")
            seen[n] = s.name
    everything = set(collect(lane.markers))
    missing = sorted(everything - set(seen))
    if missing:
        bad.append(f"{len(missing)} tests are in no shard, e.g. {missing[:5]}")
    print(f"{lane_name}: {len(everything)} tests in "
          f"{sum(s.parts for s in lane.shards)} jobs", file=sys.stderr)
    return bad


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[0] == "markers":
        print(LANES[argv[1]].markers)
        return 0
    if len(argv) >= 2 and argv[0] == "matrix":
        print(json.dumps(matrix(argv[1])))
        return 0
    if len(argv) == 4 and argv[0] == "select":
        lane = LANES[argv[1]]
        shard = next(s for s in lane.shards if s.name == argv[2])
        ids = part_nodeids(lane, shard, int(argv[3]))
        if not ids:
            print(f"::error::{argv[1]}/{argv[2]} part {argv[3]} selects no tests",
                  file=sys.stderr)
            return 1
        print("\n".join(ids))
        return 0
    if len(argv) == 2 and argv[0] == "check":
        bad = check(argv[1])
        for b in bad:
            print(f"::error::{argv[1]} shard plan: {b}", file=sys.stderr)
        return 1 if bad else 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
