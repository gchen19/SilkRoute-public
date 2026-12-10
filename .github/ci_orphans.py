#!/usr/bin/env python3
"""#1133 — which tests does NO lane actually run?

The recurring bug this exists to end: a test pins an **exact measured value**
(a lex tuple, a count, a combo dict), lives behind a marker the default
``addopts`` deselects, and sits in a file no gate-train group names. It reads
as coverage on the coverage map and asserts nothing, so the row decays as the
tree moves and the staleness surfaces months later by accident. Five instances
in one week (#1065, #1064, #1080, #1097, #1084) is what filed #1133.

An exact-value row is a TRIPWIRE. A tripwire nothing runs is worse than no
tripwire.

WHY THIS IS DERIVED AND NOT A LIST
----------------------------------
#1133 is explicit: "the orphan list derived mechanically rather than
hand-maintained (a collect-only diff of ``-m ''`` against the union of the
train groups' selections). A hand list is the same class of bug one level up."
So every lane below is read out of the artifact that actually runs it:

* the gate-train groups come from ``GATE_TRAIN_DRYRUN=1
  scripts/sch_gd_gate_train.sh <mode>`` — the train composing its own commands,
  not this file restating ``MAIN_FILES``;
* the CI lanes come from parsing ``.github/workflows/*.yml`` — the marker
  expression, the positional paths, the ``--ignore``s and the *inline*
  ``--deselect``s of every ``pytest`` invocation in every step;
* the population comes from ``pytest -m "" --collect-only`` on this tree.

Add a file to ``MAIN_FILES`` and it leaves the orphan set on the next run, with
no edit here. That is the property being bought.

THE TWO ORPHAN TIERS
--------------------
``ungated``
    No *gate* lane collects it. Gate lanes are the ones a change has to pass
    before it lands: the gate-train groups (full / fast / floor / smoke) and
    the per-push / per-PR lanes (``ci.yml``, ``pr.yml``, ``ci-macos.yml``,
    ``ci-windows.yml``). An ungated test can still be run by a nightly — but
    nothing re-measures it at the moment a ruler changes, which is when the
    attribution is cheap. This is #1133's population.

``unrun``
    No lane at all collects it, nightly included. Usually an inline
    ``--deselect`` on a nightly run step: those never pass through
    ``ci_deselect.py``, so they are invisible to the ledger's own verifier
    (#1116) and to ``--verify``. #1084's two hang-deselects are exactly this.

MARKER-GATED vs PLAIN
---------------------
An orphan is reported as ``marker-gated`` when the default ``addopts`` marker
set (``not freerouting and not bbox and not slow and not openems``) does not
select it. Those are the dangerous ones: a developer running ``pytest
tests/that_file.py`` sees green and the row never executed. A *plain* orphan is
at least visible to anyone who runs its file by hand.

WHAT COUNTS AS "DESELECTED"
---------------------------
Only the ``--deselect``s written **literally into a lane's command** are
applied. ``$DESELECT`` — the splice of ``.github/ci_deselect.py`` — is not: the
known-red ledger is a declared, tracked list with its own staleness gate
(#1116, ``ci_deselect.py --verify``), and folding it in here would drown the
signal in debt that is already owned. An inline deselect has no such owner,
which is precisely why it belongs in ``unrun``.

USAGE
-----
    python .github/ci_orphans.py                 # human report
    python .github/ci_orphans.py --tier unrun    # only the nothing-runs-it set
    python .github/ci_orphans.py --files         # one orphan FILE per line
    python .github/ci_orphans.py --nodeids       # one orphan NODE ID per line
    python .github/ci_orphans.py --json          # full classification
    python .github/ci_orphans.py --lanes         # what each lane selects

``--files``/``--nodeids`` are what the nightly ``orphan-rows`` lane consumes.
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

SELF = Path(__file__).resolve()
REPO = SELF.parent.parent
PKG = REPO / "kicad_mcp"
WORKFLOWS = REPO / ".github" / "workflows"
GATE_TRAIN = PKG / "scripts" / "sch_gd_gate_train.sh"
GATE_TRAIN_MODES = ("full", "fast", "floor", "smoke")

# Workflows whose lanes gate a change *before* it lands. Everything else is a
# nightly (or an on-demand) lane: useful, but it cannot fail the PR that broke
# the row, which is the whole distinction #1133 turns on.
GATE_WORKFLOWS = {"ci.yml", "pr.yml", "ci-macos.yml", "ci-windows.yml"}

# pyproject's addopts. Read from the file rather than restated — a fifth
# default-deselected marker must not silently change what this script means.
_ADDOPTS_MARKER_RE = re.compile(r"addopts\s*=\s*\"-m '([^']*)'\"")

# `--foo` / `-n 8` style pytest options that take a value we must drop along
# with the flag when we replay a command as a collect-only.
_OPTS_WITH_VALUE = {"-n", "-p", "-k", "--durations", "--dist", "--timeout", "-m", "--deselect", "--ignore"}
# Options that are pure noise for a collection replay.
_DROP_FLAGS = {"-q", "-v", "-vv", "-s", "-x", "-ra", "--tb", "--no-header"}
# An invocation carrying one of these is a PROBE, not a lane: the collection
# sanity gate in ci.yml/pr.yml, and nightly-heavy's own shard-partition proof.
# It runs no test, so it covers nothing.
_PROBE_FLAGS = {"--co", "--collect-only"}

_UNRESOLVED_RE = re.compile(r"\$\{\{[^}]*\}\}|\$[@*]|\$\{?\w+\}?")

# Marker families that own a PROVISIONED lane of their own: `freerouting`/`bbox`
# need the JDK plus nightly-heavy's no-concurrent-Freerouting guard, `openems`
# needs the CSXCAD bindings guard. A lane without those guards does not fail on
# a missing tool, it SKIPS — which is the exact "reads green, asserted nothing"
# shape this script exists to end. `--runnable` therefore hands those rows back
# to the lanes that can prove they really ran them.
GUARDED_MARKERS = ("freerouting", "bbox", "openems")

# Marker families that a WEEKLY lane owns because no nightly can fit them:
# `sch_gd_heavy` is #940's ledger (`kicad_mcp/tests/_sch_gd_heavy.py`) of rows
# measured at ~1500-14000 s each, run by weekly-heavy.yml. `orphan-rows` runs
# `pytest -m ""`, which re-selects every one of them, so without this the
# nightly lane re-imported the exact rows #940 moved out of nightly for not
# fitting. #2622 (11-25) added the three large-tier default builds to that
# ledger, ~2 h each, and from 11-26 the lane was cancelled at its 390-min cap
# or lost workers mid-run on every night it ran them. `--runnable` hands these
# rows back to the weekly lane that runs them; they stay in the ungated report.
WEEKLY_MARKERS = ("sch_gd_heavy",)


@functools.lru_cache(maxsize=1)
def default_marker_expr() -> str:
    txt = (PKG / "pyproject.toml").read_text(encoding="utf-8")
    m = _ADDOPTS_MARKER_RE.search(txt)
    if not m:  # pragma: no cover - a shape change should be loud
        raise SystemExit("could not read the default marker expression out of pyproject.toml")
    return m.group(1)


@dataclass
class Lane:
    """One concrete pytest invocation somewhere in the CI surface."""

    name: str
    kind: str  # "gate" | "nightly"
    source: str
    marker: str | None = None
    paths: list[str] = field(default_factory=list)
    ignores: list[str] = field(default_factory=list)
    deselects: list[str] = field(default_factory=list)
    # True when a path-narrowing token could not be resolved (a matrix step
    # output, an affected-selection variable). We then treat the lane as
    # UNNARROWED — its marker expression alone. That is the honest direction
    # for both cases we actually have:
    #   * nightly-heavy's slow shards partition their job-level marker set and
    #     the workflow proves that partition total every night, so the union of
    #     the shards IS the marker expression;
    #   * ci.yml/pr.yml's affected selection falls back to the FULL default
    #     suite on a broad diff, so the unnarrowed form is a lane that really
    #     can run.
    # It widens coverage, so it can only ever SHRINK the orphan set — this
    # script never invents an orphan out of a token it failed to expand.
    unresolved: bool = False

    @property
    def key(self) -> tuple:
        return (self.marker, tuple(self.paths), tuple(self.ignores))


# --------------------------------------------------------------------------
# lane discovery: the gate train
# --------------------------------------------------------------------------


def _split_train_command(cmd: str) -> tuple[str | None, list[str], list[str]]:
    """(marker, paths, deselects) out of one composed train command."""
    toks = shlex.split(cmd)[1:]  # drop the pytest path
    marker: str | None = None
    paths: list[str] = []
    deselects: list[str] = []
    i = 0
    while i < len(toks):
        t = toks[i]
        if t == "-m" and i + 1 < len(toks):
            marker = toks[i + 1]
            i += 2
        elif t == "--deselect" and i + 1 < len(toks):
            deselects.append(toks[i + 1])
            i += 2
        elif t.startswith("--deselect="):
            deselects.append(t.split("=", 1)[1])
            i += 1
        elif t in _OPTS_WITH_VALUE:
            i += 2
        elif t.startswith("-"):
            i += 1
        else:
            paths.append(t)
            i += 1
    return marker, paths, deselects


def discover_gate_train_lanes(modes: Sequence[str] = GATE_TRAIN_MODES) -> list[Lane]:
    """Ask the train to compose its own commands (GATE_TRAIN_DRYRUN=1).

    ``GATE_TRAIN_NO_DESELECT=1`` because we want the train's SELECTION, not its
    known-red health: a ledger entry is owned debt, not an orphan (see the
    module docstring).
    """
    lanes: list[Lane] = []
    seen: set[tuple] = set()
    for mode in modes:
        env = dict(os.environ, GATE_TRAIN_DRYRUN="1", GATE_TRAIN_NO_DESELECT="1")
        # smoke's selection is diff-derived; pin it to the merge base so the
        # answer is the canonical minimum rather than whatever is uncommitted.
        env.setdefault("GATE_TRAIN_BASE", "origin/main")
        proc = subprocess.run(
            ["bash", str(GATE_TRAIN), mode],
            cwd=PKG, env=env, capture_output=True, text=True,
        )
        if proc.returncode != 0:
            raise SystemExit(
                f"gate-train dry run failed for mode {mode!r} (rc={proc.returncode}):\n"
                + proc.stdout + proc.stderr
            )
        for line in proc.stdout.splitlines():
            m = re.match(r">> (\w+): (\S*pytest .*)$", line)
            if not m:
                continue
            group, cmd = m.group(1), m.group(2)
            marker, paths, deselects = _split_train_command(cmd)
            lane = Lane(
                name=f"gate-train:{mode}:{group}",
                kind="gate",
                source=str(GATE_TRAIN.relative_to(REPO)),
                marker=marker, paths=paths, deselects=deselects,
            )
            if lane.key in seen:
                continue
            seen.add(lane.key)
            lanes.append(lane)
    return lanes


# --------------------------------------------------------------------------
# lane discovery: the workflows
# --------------------------------------------------------------------------


def _expand(text: str, env: dict[str, str], matrix: dict[str, object]) -> str:
    """Substitute what we can resolve; leave the rest for _UNRESOLVED_RE."""
    for k, v in matrix.items():
        text = re.sub(r"\$\{\{\s*matrix\." + re.escape(str(k)) + r"\s*\}\}", str(v), text)
    for k, v in env.items():
        text = re.sub(r"\$\{\{\s*env\." + re.escape(k) + r"\s*\}\}", str(v), text)
        text = re.sub(r"\$\{" + re.escape(k) + r"\}", str(v), text)
        text = re.sub(r"\$" + re.escape(k) + r"\b", str(v), text)
    return text


def _pytest_invocations(run: str) -> list[str]:
    """Every `pytest ...` command in a `run:` block, line continuations joined."""
    # Strip comments first: a `#`-commented example invocation is not a lane.
    lines = []
    for raw in run.splitlines():
        stripped = raw.lstrip()
        if stripped.startswith("#"):
            continue
        lines.append(raw)
    text = "\n".join(lines)
    # bash `\` and pwsh backtick continuations.
    text = re.sub(r"\\\n\s*", " ", text)
    text = re.sub(r"`\n\s*", " ", text)
    out = []
    for line in text.splitlines():
        idx = line.find("-m pytest ")
        if idx < 0:
            continue
        cmd = line[idx + len("-m pytest "):]
        # Drop a trailing shell tail (`|| rc=$?`, `2>&1`, `; then`, pipes).
        cmd = re.split(r"\s(?:\|\||\||;|&&|2>&1|>)\s?", cmd)[0]
        out.append(cmd.strip())
    return out


def _parse_pytest_args(cmd: str) -> tuple[str | None, list[str], list[str], list[str], bool]:
    """(marker, paths, ignores, deselects, unresolved)."""
    cmd = cmd.replace("\\", "/")  # ci-windows writes tests\foo.py
    # `${{ steps.sel.outputs.sel }}` has spaces inside it; shlex would shred it
    # into three tokens and only the first would look unresolved. Collapse any
    # surviving expression to ONE token first.
    cmd = re.sub(r"\$\{\{[^}]*\}\}", "${{EXPR}}", cmd)
    try:
        toks = shlex.split(cmd)
    except ValueError:
        toks = cmd.split()
    marker: str | None = None
    paths: list[str] = []
    ignores: list[str] = []
    deselects: list[str] = []
    unresolved = False
    i = 0
    while i < len(toks):
        t = toks[i]
        nxt = toks[i + 1] if i + 1 < len(toks) else None
        if t == "-m" and nxt is not None:
            if _UNRESOLVED_RE.search(nxt):
                unresolved = True
            else:
                marker = nxt
            i += 2
        elif t.startswith("--ignore="):
            v = t.split("=", 1)[1]
            (ignores.append(v) if not _UNRESOLVED_RE.search(v) else None)
            unresolved |= bool(_UNRESOLVED_RE.search(v))
            i += 1
        elif t == "--deselect" and nxt is not None:
            if _UNRESOLVED_RE.search(nxt):
                unresolved = True
            else:
                deselects.append(nxt)
            i += 2
        elif t in _OPTS_WITH_VALUE:
            i += 2
        elif t in _DROP_FLAGS or t.startswith("--tb") or t.startswith("--durations"):
            i += 1
        elif t.startswith("-"):
            i += 1
        elif _UNRESOLVED_RE.search(t):
            # An unexpandable positional/selection token ($PYTEST_TARGETS,
            # $DESELECT, ${{ steps.sel.outputs.sel }}). See Lane.unresolved.
            unresolved = True
            i += 1
        else:
            paths.append(t)
            i += 1
    if unresolved and not paths:
        # The command narrows by nothing we could read, so the honest reading
        # is "this lane can select its whole marker expression". That is the
        # FULL fallback for ci.yml/pr.yml's affected selection, and the union
        # of the shards for nightly-heavy's `${{ steps.sel.outputs.sel }}`.
        ignores = []
    elif unresolved:
        # It DOES name concrete files, so the unresolved token is options —
        # ci-macos.yml's `$DESELECT` splice sitting in front of its seven test
        # paths. The paths are the narrowing; keep them.
        unresolved = False
    return marker, paths, ignores, deselects, unresolved


def discover_workflow_lanes() -> list[Lane]:
    import yaml

    lanes: list[Lane] = []
    for wf in sorted(WORKFLOWS.glob("*.yml")):
        doc = yaml.safe_load(wf.read_text(encoding="utf-8")) or {}
        kind = "gate" if wf.name in GATE_WORKFLOWS else "nightly"
        wf_env = {k: str(v) for k, v in (doc.get("env") or {}).items()}
        for job_name, job in (doc.get("jobs") or {}).items():
            if not isinstance(job, dict):
                continue
            job_env = dict(wf_env)
            job_env.update({k: str(v) for k, v in (job.get("env") or {}).items()})
            includes = (((job.get("strategy") or {}).get("matrix") or {}).get("include")) or [{}]
            for inc in includes:
                inc = inc if isinstance(inc, dict) else {}
                shard = inc.get("shard") or inc.get("name")
                for step in job.get("steps") or []:
                    if not isinstance(step, dict) or "run" not in step:
                        continue
                    step_env = dict(job_env)
                    step_env.update({k: str(v) for k, v in (step.get("env") or {}).items()})
                    run = _expand(str(step["run"]), step_env, inc)
                    if SELF.name in run:
                        # The orphan lane itself. Its selection is the OUTPUT of
                        # this computation, so feeding it back in as an input
                        # makes the fixed point trivial: the lane appears to
                        # collect `-m ""`, every orphan acquires an owner, and
                        # `unrun` collapses to zero — the script would certify
                        # perfect coverage on the strength of its own existence.
                        continue
                    for cmd in _pytest_invocations(run):
                        if any(f in cmd.split() for f in _PROBE_FLAGS):
                            continue  # a --collect-only probe runs nothing
                        marker, paths, ignores, deselects, unresolved = _parse_pytest_args(cmd)
                        if marker is None and not paths and not unresolved:
                            continue
                        label = f"{wf.name}:{job_name}"
                        if shard and not unresolved:
                            label += f":{shard}"
                        elif shard:
                            # The shards partition the job's marker set and the
                            # workflow proves that partition total every night,
                            # so an unresolved shard selection IS the job.
                            label += ":all-shards"
                        # Two invocations in one job (ci-macos runs a smoke
                        # slice and the #594 advisory single test) must not
                        # collide on one dict key, or one silently replaces
                        # the other's coverage.
                        base, n = label, 2
                        while any(ln.name == label for ln in lanes):
                            label, n = f"{base}#{n}", n + 1
                        lanes.append(Lane(
                            name=label, kind=kind, source=str(wf.relative_to(REPO)),
                            marker=marker, paths=paths, ignores=ignores,
                            deselects=deselects, unresolved=unresolved,
                        ))
    # Same selection twice is one lane — pr.yml and ci.yml run the identical
    # affected-test command, and nightly-heavy's four shards collapse to one
    # unnarrowed marker expression.
    #
    # `kind` IS part of the key, and that is not cosmetic. Workflows are walked
    # in sorted filename order, so `nightly*.yml` precedes `pr.yml`: dedup on
    # the selection alone would let a nightly lane swallow a gate lane with the
    # same command, the gate union would lose it, and this script would report
    # orphans that a PR gate really does run. Collapsing only within a kind can
    # never do that.
    out, seen = [], set()
    for lane in lanes:
        k = (lane.kind, lane.key, tuple(lane.deselects))
        if k in seen:
            continue
        seen.add(k)
        out.append(lane)
    return out


# --------------------------------------------------------------------------
# collection
# --------------------------------------------------------------------------


def _collect(marker: str | None, paths: Sequence[str], ignores: Sequence[str]) -> set[str]:
    # marker=None means the lane wrote no `-m`, so pyproject's addopts applies.
    # It is NOT `-m ""`: a command-line `-m` REPLACES the one inside addopts
    # rather than intersecting with it (#809), so passing an empty expression
    # here would credit a default-marker lane with the whole slow/freerouting/
    # bbox/openems tier and dissolve the orphan set into nothing.
    argv = [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"]
    argv += ["-m", default_marker_expr() if marker is None else marker]
    argv += [f"--ignore={p}" for p in ignores]
    argv += list(paths)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PKG) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    proc = subprocess.run(argv, cwd=PKG, env=env, capture_output=True, text=True)
    if proc.returncode not in (0, 5):  # 5 == collected nothing, a real answer
        raise SystemExit(
            "collection failed for "
            f"marker={marker!r} paths={list(paths)} ignores={list(ignores)}:\n"
            + proc.stdout[-4000:] + proc.stderr[-4000:]
        )
    return {ln.split(" ")[0] for ln in proc.stdout.splitlines() if "::" in ln}


def _apply_deselects(ids: set[str], deselects: Iterable[str]) -> set[str]:
    out = set(ids)
    for d in deselects:
        if "::" in d:
            out.discard(d)
        else:  # a bare path deselects the whole file
            out -= {i for i in out if i.split("::")[0] == d}
    return out


# --------------------------------------------------------------------------
# classification
# --------------------------------------------------------------------------


@dataclass
class Report:
    total: int
    lanes: list[Lane]
    coverage: dict[str, set[str]]
    ungated: set[str]
    unrun: set[str]
    marker_gated: set[str]
    guarded: set[str]
    weekly: set[str]
    unselected: set[str]
    declared_deselects: set[str]
    owners: dict[str, list[str]]

    def tier(self, name: str) -> set[str]:
        return {"ungated": self.ungated, "unrun": self.unrun}[name]

    def runnable(self, ids: Iterable[str]) -> set[str]:
        """The subset an unguarded lane may safely execute itself.

        Drops (a) the guarded marker tiers, (b) the weekly-owned tiers
        (``WEEKLY_MARKERS``: rows measured too long for any nightly, which a
        weekly lane runs), and (c) anything a lane deselects by name — a
        written-down exclusion has an author and a reason (#1084's two >2 h
        hangs are the live example), and re-running it here would only import
        the hang into a second lane.
        """
        return set(ids) - self.guarded - self.weekly - self.declared_deselects


def build_report() -> Report:
    lanes = discover_gate_train_lanes() + discover_workflow_lanes()
    selections = {ln.key: None for ln in lanes}
    for key in list(selections):
        selections[key] = _collect(*key)
    coverage = {ln.name: _apply_deselects(selections[ln.key], ln.deselects) for ln in lanes}
    everything = _collect("", [], [])
    default_covered = _collect(default_marker_expr(), [], [])

    gate = set().union(*[coverage[ln.name] for ln in lanes if ln.kind == "gate"] or [set()])
    everywhere = set().union(*coverage.values() or [set()])
    # Everything some lane SELECTS, before deselects. A test outside this set
    # fell out of every lane's selection with nobody writing it down — the
    # structural failure `--check` exists to catch.
    selected = set().union(*selections.values() or [set()])
    declared = set().union(*[selections[ln.key] - coverage[ln.name] for ln in lanes] or [set()])

    owners: dict[str, list[str]] = {}
    ungated = everything - gate
    for nid in ungated:
        owners[nid] = sorted(n for n, ids in coverage.items() if nid in ids)
    return Report(
        total=len(everything),
        lanes=lanes,
        coverage=coverage,
        ungated=ungated,
        unrun=everything - everywhere,
        marker_gated=everything - default_covered,
        guarded=_collect(" or ".join(GUARDED_MARKERS), [], []),
        weekly=_collect(" or ".join(WEEKLY_MARKERS), [], []),
        unselected=everything - selected,
        declared_deselects=declared,
        owners=owners,
    )


# --------------------------------------------------------------------------
# output
# --------------------------------------------------------------------------


def _by_file(ids: Iterable[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for nid in sorted(ids):
        out.setdefault(nid.split("::")[0], []).append(nid)
    return out


def _print_report(rep: Report, tier: str) -> None:
    ids = rep.tier(tier)
    files = _by_file(ids)
    gated_files = {f: v for f, v in files.items() if any(i in rep.marker_gated for i in v)}
    print(f"population (pytest -m '' --collect-only): {rep.total} tests")
    print(f"lanes discovered: {len(rep.lanes)}  "
          f"({sum(1 for ln in rep.lanes if ln.kind == 'gate')} gate, "
          f"{sum(1 for ln in rep.lanes if ln.kind == 'nightly')} nightly)")
    print()
    print(f"UNGATED (no gate lane collects it): {len(rep.ungated)} tests "
          f"in {len(_by_file(rep.ungated))} files")
    print(f"UNRUN   (no lane at all collects it): {len(rep.unrun)} tests "
          f"in {len(_by_file(rep.unrun))} files")
    print(f"  of which UNSELECTED (no lane even names it): {len(rep.unselected)} "
          f"— this is what --check fails on")
    print(f"  of which declared by an inline --deselect: "
          f"{len(rep.unrun & rep.declared_deselects)}")
    print()
    runnable = rep.runnable(ids)
    print(f"--- tier {tier}: {len(ids)} tests in {len(files)} files "
          f"({len(gated_files)} carrying marker-gated rows) ---")
    print(f"    of these, {len(runnable)} in {len(_by_file(runnable))} files are "
          f"RUNNABLE by an unguarded lane (--runnable)")
    for f, nids in sorted(files.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        gated = [i for i in nids if i in rep.marker_gated]
        owners = sorted({o for i in nids for o in rep.owners.get(i, [])})
        tag = f"{len(gated)}/{len(nids)} marker-gated" if gated else f"{len(nids)} plain"
        print(f"  {f}  [{tag}]")
        print(f"      owned by: {', '.join(owners) if owners else 'NOBODY'}")
    if not files:
        print("  (none)")
    print()
    print("TRIAGE — a red here is not a known-red candidate. It is either")
    print("  (a) a stale exact-value row: re-measure and re-record it, file the")
    print("      re-bless under the lever/ruler issue that moved the number; or")
    print("  (b) a real regression nothing else was watching: file it as a bug")
    print("      with the `ci` label and this lane's run URL.")
    print("Either way the fix is a commit on the FILE named above — never a")
    print("`ci_deselect.py` entry, which would put the row straight back to sleep.")


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tier", choices=("ungated", "unrun"), default="ungated")
    ap.add_argument("--files", action="store_true", help="print orphan FILES, one per line")
    ap.add_argument("--nodeids", action="store_true", help="print orphan NODE IDS, one per line")
    ap.add_argument("--marker-gated-only", action="store_true",
                    help="restrict to rows the default marker set cannot reach")
    ap.add_argument("--runnable", action="store_true",
                    help="restrict to rows an UNGUARDED lane may execute: drops the "
                         "freerouting/bbox/openems tiers (they need provisioning guards "
                         "of their own), the weekly-owned sch_gd_heavy tier (too "
                         "long for a nightly; weekly-heavy.yml runs it) and "
                         "anything a lane deselects by name")
    ap.add_argument("--check", action="store_true",
                    help="exit 1 if any test is selected by NO lane at all")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--lanes", action="store_true", help="print each discovered lane and its size")
    args = ap.parse_args(argv)

    rep = build_report()

    if args.check:
        # Deliberately NOT keyed on `unrun`: an inline `--deselect` is a written
        # decision with an author (#1084's hangs), and failing on it would only
        # teach people to delete the annotation. What has no author is a test
        # that fell out of every lane's SELECTION — a marker added to addopts
        # and mirrored into no workflow, a path narrowed, a rename. Zero hand
        # list, and it fires the day the hole opens rather than the month
        # somebody trips over it.
        if rep.unselected:
            print(f"::error::{len(rep.unselected)} test(s) are selected by NO CI lane. "
                  f"Every lane's marker expression and path set is derived in "
                  f".github/ci_orphans.py; one of them stopped covering these.")
            for nid in sorted(rep.unselected):
                print(f"  {nid}")
            print("Fix the LANE (a workflow's -m expression, a train group, a path "
                  "narrowing) — do not silence this by deselecting the test.")
            return 1
        print(f"orphan check OK: all {rep.total} collected tests are named by at "
              f"least one CI lane.")
        return 0

    if args.lanes:
        for lane in rep.lanes:
            note = " (paths unresolved -> marker only)" if lane.unresolved else ""
            print(f"{len(rep.coverage[lane.name]):6d}  {lane.kind:8s} {lane.name}"
                  f"  m={lane.marker!r}{note}")
        return 0

    ids = rep.tier(args.tier)
    if args.marker_gated_only:
        ids &= rep.marker_gated
    if args.runnable:
        ids = rep.runnable(ids)

    if args.json:
        print(json.dumps({
            "total": rep.total,
            "tier": args.tier,
            "ungated": sorted(rep.ungated),
            "unrun": sorted(rep.unrun),
            "marker_gated": sorted(ids & rep.marker_gated),
            "owners": {k: v for k, v in sorted(rep.owners.items())},
            "lanes": [{"name": ln.name, "kind": ln.kind, "source": ln.source,
                       "marker": ln.marker, "paths": ln.paths, "ignores": ln.ignores,
                       "deselects": ln.deselects, "unresolved": ln.unresolved,
                       "collected": len(rep.coverage[ln.name])} for ln in rep.lanes],
        }, indent=2))
        return 0
    if args.files:
        for f in sorted(_by_file(ids)):
            print(f)
        return 0
    if args.nodeids:
        for nid in sorted(ids):
            print(nid)
        return 0

    _print_report(rep, args.tier)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
