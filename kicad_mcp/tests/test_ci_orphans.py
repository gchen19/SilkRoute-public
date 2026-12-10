"""Regression tests for ``.github/ci_orphans.py`` — the orphan-row derivation.

#1133: five times in one week an exact-value row (a lex tuple, a count, a combo
dict) went stale unnoticed because no lane that gates a change ever ran it.
``ci_orphans.py`` answers "which rows are those?" by *derivation* — the gate
train composes its own commands under ``GATE_TRAIN_DRYRUN=1`` and the workflows
are parsed for their real pytest invocations — precisely so the answer is not a
hand list that rots the same way (the issue: "a hand list is the same class of
bug one level up").

That derivation is the thing under test here. Two properties matter:

* **it reads the real sources.** A test that pinned a snapshot of the orphan
  set would be the very bug #1133 is about, so nothing below asserts a count.
  What they assert is that the parser recovers what the source actually says —
  the train's file lists, the workflows' marker expressions, the inline
  ``--deselect``s nightly-heavy writes that never pass through
  ``ci_deselect.py``.
* **it is a function of the tree, not a snapshot.** ``test_adding_a_file_to_a_
  train_group_removes_it_from_the_orphan_set`` is the load-bearing one: put a
  file behind the train and it must leave the orphan set with no edit to the
  script.

The collection-heavy paths are stubbed. A real ``build_report()`` shells out to
~15 ``pytest --collect-only`` runs plus four gate-train dry runs (~2 min); the
lane-discovery tests below run the dry run for real because it is seconds and
it is the half most likely to break, but nothing here collects a test.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_PROJECT_DIR = Path(__file__).resolve().parent.parent      # …/kicad_mcp
_REPO = _PROJECT_DIR.parent
_SCRIPT = _REPO / ".github" / "ci_orphans.py"


def _load():
    name = "_ci_orphans_under_test"
    spec = importlib.util.spec_from_file_location(name, _SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    # Register BEFORE exec: the module is `from __future__ import annotations`
    # plus `@dataclass`, and dataclasses resolves a string annotation through
    # `sys.modules[cls.__module__].__dict__`. Off-registry that is `None` and
    # every import here dies in `AttributeError` inside dataclasses.
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception:
        sys.modules.pop(name, None)
        raise
    return mod


@pytest.fixture(scope="module")
def mod():
    if not _SCRIPT.exists():
        pytest.skip(f"ci_orphans.py not present at {_SCRIPT}")
    return _load()


# --- argument parsing --------------------------------------------------------


def test_marker_paths_ignores_and_deselects_are_recovered(mod):
    marker, paths, ignores, deselects, unresolved = mod._parse_pytest_args(
        '-m "slow and not bbox" -n 4 --dist=load -q --ignore=tests/a.py '
        "--deselect tests/b.py::test_x tests/c.py"
    )
    assert marker == "slow and not bbox"
    assert paths == ["tests/c.py"]
    assert ignores == ["tests/a.py"]
    assert deselects == ["tests/b.py::test_x"]
    assert not unresolved


def test_an_unresolvable_selection_widens_the_lane_rather_than_narrowing_it(mod):
    """``${{ steps.sel.outputs.sel }}`` must not be read as a path.

    nightly-heavy's shards narrow by a step output we cannot expand. Treating
    it as a literal path would collect nothing and credit the lane with zero
    coverage — which would INVENT orphans. The lane is recorded unnarrowed
    instead, so an unexpandable token can only ever shrink the orphan set.
    """
    _marker, paths, ignores, _deselects, unresolved = mod._parse_pytest_args(
        '-m "$SLOW_MARKERS_EXPANDED" -n 4 ${{ steps.sel.outputs.sel }}'
    )
    assert unresolved
    assert paths == [] and ignores == []


def test_concrete_paths_survive_a_deselect_splice_in_front_of_them(mod):
    """ci-macos.yml writes ``$DESELECT`` before seven real test paths.

    The unresolvable token there is *options*, not a selection: the paths are
    the narrowing. Widening this lane to the whole default suite would credit
    the Mac with gating 10k tests it never runs.
    """
    _marker, paths, _ignores, _deselects, unresolved = mod._parse_pytest_args(
        "-p no:cacheprovider -q $DESELECT tests/test_cli_resolution.py tests/test_authoring.py"
    )
    assert not unresolved
    assert paths == ["tests/test_cli_resolution.py", "tests/test_authoring.py"]


def test_windows_backslash_paths_normalise(mod):
    _, paths, _, _, _ = mod._parse_pytest_args(r"-q tests\test_authoring.py")
    assert paths == ["tests/test_authoring.py"]


def test_line_continuations_join_and_comments_are_not_lanes(mod):
    run = (
        "# .venv/bin/python -m pytest -m nonsense tests/not_a_lane.py\n"
        "rc=0\n"
        ".venv/bin/python -m pytest -m openems \\\n"
        "  -p no:cacheprovider -q || rc=$?\n"
    )
    cmds = mod._pytest_invocations(run)
    assert len(cmds) == 1, cmds
    assert "openems" in cmds[0]
    assert "not_a_lane" not in cmds[0]
    assert "rc=$?" not in cmds[0]


def test_a_deselect_may_name_a_nodeid_or_a_whole_file(mod):
    ids = {"tests/a.py::test_1", "tests/a.py::test_2", "tests/b.py::test_3"}
    assert mod._apply_deselects(ids, ["tests/a.py::test_1"]) == {
        "tests/a.py::test_2", "tests/b.py::test_3"}
    assert mod._apply_deselects(ids, ["tests/a.py"]) == {"tests/b.py::test_3"}


def test_the_default_marker_expression_is_read_from_pyproject(mod):
    """Not restated. A fifth default-deselected marker must change this."""
    expr = mod.default_marker_expr()
    assert "not slow" in expr
    assert expr in (_PROJECT_DIR / "pyproject.toml").read_text(encoding="utf-8")


# --- lane discovery reads the real sources -----------------------------------


def test_gate_train_lanes_come_from_the_train_composing_its_own_commands(mod):
    """No restatement of ``MAIN_FILES`` — the train is asked.

    Both properties matter. The train must yield its groups, AND the two
    groups that carry the ``-m "slow or not slow"`` override must be seen to
    carry it: that override is the only reason the floor and registry files
    are NOT orphans, and a group without it gates a file's default-marker rows
    only (#786's shape, and why option (2) of #1133 is not just "add the file
    to MAIN_FILES").
    """
    lanes = mod.discover_gate_train_lanes(("full",))
    by_group = {ln.name.rsplit(":", 1)[1]: ln for ln in lanes}
    assert {"main", "floor", "scaffold", "registry"} <= set(by_group)   # legacy: #1732
    assert "tests/test_sch_gd_scorecard.py" in by_group["main"].paths
    assert by_group["main"].marker is None            # default addopts apply
    # #1484: both carry the override narrowed by the weekly lane's rows (the
    # GATE_TRAIN_INCLUDE_HEAVY default); the ledger match is pinned in
    # tests/test_sch_gd_heavy_lane_940.py.
    assert by_group["floor"].marker == "(slow or not slow) and not sch_gd_heavy"
    assert by_group["registry"].marker == "(slow or not slow) and not sch_gd_heavy"


def test_dedup_never_lets_a_nightly_lane_swallow_a_gate_lane(mod, monkeypatch, tmp_path):
    """Collapsing identical selections is right; collapsing across kinds is not.

    Workflows are walked in sorted filename order, so ``nightly.yml`` precedes
    ``pr.yml``. Keying the dedup on the selection alone would drop the PR
    gate's lane in favour of the nightly one, the gate union would lose it, and
    the script would report as orphaned a row the PR gate really does run —
    inventing exactly the false positive that would get the whole lane ignored.
    """
    step = "run: |\n          .venv/bin/python -m pytest -m widget -q\n"
    (tmp_path / "nightly.yml").write_text(
        f"on: {{}}\njobs:\n  regression:\n    steps:\n      - {step}")
    (tmp_path / "pr.yml").write_text(
        f"on: {{}}\njobs:\n  test:\n    steps:\n      - {step}")
    monkeypatch.setattr(mod, "WORKFLOWS", tmp_path)
    monkeypatch.setattr(mod, "REPO", tmp_path)
    kinds = sorted(ln.kind for ln in mod.discover_workflow_lanes())
    assert kinds == ["gate", "nightly"], kinds


# --- classification is a function of the tree, not a snapshot ----------------


def _fake_tree(mod, monkeypatch, gate_lanes, nightly_lanes, universe, markers):
    """Stub collection: ``universe`` maps a marker expression to node ids."""
    def fake_collect(marker, paths, ignores):
        ids = set(universe.get(marker if marker is not None else "DEFAULT", set()))
        if paths:
            ids = {i for i in ids if any(i.split("::")[0] == p for p in paths)}
        for ig in ignores:
            ids = {i for i in ids if i.split("::")[0] != ig}
        return ids
    monkeypatch.setattr(mod, "_collect", fake_collect)
    monkeypatch.setattr(mod, "default_marker_expr", lambda: "DEFAULT")
    monkeypatch.setattr(mod, "discover_gate_train_lanes", lambda *a, **k: list(gate_lanes))
    monkeypatch.setattr(mod, "discover_workflow_lanes", lambda: list(nightly_lanes))
    monkeypatch.setattr(mod, "GUARDED_MARKERS", markers)


def test_adding_a_file_to_a_train_group_removes_it_from_the_orphan_set(mod, monkeypatch):
    """THE property. The list is derived, so the tree moving moves the list.

    A hand-maintained orphan list would need editing here; this one must not.
    """
    universe = {
        "": {"tests/a.py::t_slow", "tests/a.py::t_plain", "tests/b.py::t_slow"},
        "DEFAULT": {"tests/a.py::t_plain"},
        "slow or not slow": {"tests/a.py::t_slow", "tests/a.py::t_plain", "tests/b.py::t_slow"},
        "GUARDED": set(),
    }
    L = mod.Lane
    nightly = [L(name="n", kind="nightly", source="nightly.yml", marker="DEFAULT")]

    before_train = [L(name="gate-train:full:main", kind="gate", source="t", marker="DEFAULT")]
    _fake_tree(mod, monkeypatch, before_train, nightly, universe, ("GUARDED",))
    before = mod.build_report()
    assert "tests/b.py::t_slow" in before.ungated
    assert "tests/a.py::t_slow" in before.ungated

    # Exactly the edit a maintainer would make: put tests/b.py behind a train
    # group that carries the slow-marker override. Nothing in ci_orphans.py
    # changes.
    after_train = [
        *before_train,
        L(name="gate-train:full:floor", kind="gate", source="t",
          marker="slow or not slow", paths=["tests/b.py"]),
    ]
    _fake_tree(mod, monkeypatch, after_train, nightly, universe, ("GUARDED",))
    after = mod.build_report()
    assert "tests/b.py::t_slow" not in after.ungated
    assert "tests/a.py::t_slow" in after.ungated       # untouched file stays


def test_a_default_marker_group_does_not_gate_a_files_slow_rows(mod, monkeypatch):
    """The trap behind option (2) of #1133.

    ``MAIN_FILES`` runs under pyproject's addopts, so naming a file there gates
    its plain rows and silently leaves its ``slow`` rows ungated. Anyone moving
    an exact-value row behind the train has to put it in a group with the
    ``-m "slow or not slow"`` override, or the move buys nothing.
    """
    universe = {
        "": {"tests/b.py::t_slow", "tests/b.py::t_plain"},
        "DEFAULT": {"tests/b.py::t_plain"},
        "GUARDED": set(),
    }
    L = mod.Lane
    train = [L(name="gate-train:full:main", kind="gate", source="t",
               marker=None, paths=["tests/b.py"])]
    _fake_tree(mod, monkeypatch, train, [], universe, ("GUARDED",))
    rep = mod.build_report()
    assert "tests/b.py::t_plain" not in rep.ungated
    assert "tests/b.py::t_slow" in rep.ungated


def test_unrun_needs_every_lane_to_miss_it_and_unselected_ignores_deselects(mod, monkeypatch):
    """``unrun`` vs ``unselected`` — the distinction ``--check`` turns on.

    A row a nightly *selects* and then deselects by name is `unrun` but not
    `unselected`: somebody wrote that exclusion down. A row no lane even names
    has no author, and that is the structural hole worth failing on.
    """
    universe = {
        "": {"tests/a.py::t1", "tests/a.py::t2", "tests/z.py::t3"},
        "DEFAULT": {"tests/a.py::t1", "tests/a.py::t2"},
        "GUARDED": set(),
    }
    L = mod.Lane
    nightly = [L(name="n", kind="nightly", source="nightly.yml", marker="DEFAULT",
                 deselects=["tests/a.py::t2"])]
    _fake_tree(mod, monkeypatch, [], nightly, universe, ("GUARDED",))
    rep = mod.build_report()
    assert rep.unrun == {"tests/a.py::t2", "tests/z.py::t3"}
    assert rep.unselected == {"tests/z.py::t3"}
    assert rep.declared_deselects == {"tests/a.py::t2"}


def test_runnable_drops_the_guarded_tiers_and_the_declared_deselects(mod, monkeypatch):
    """An unguarded lane must not re-run what needs a JDK, CSXCAD, or a hang.

    Freerouting/bbox/openems rows SKIP rather than fail where the tool is
    missing — running them here would manufacture the false green #1133 is
    about — and re-running a declared hang just imports the hang.
    """
    universe = {
        "": {"tests/a.py::slow", "tests/a.py::fr", "tests/a.py::hang"},
        "DEFAULT": set(),
        "GUARDED": {"tests/a.py::fr"},
        "GUARDEDM": {"tests/a.py::fr"},
    }
    L = mod.Lane
    nightly = [L(name="n", kind="nightly", source="nightly.yml", marker="",
                 deselects=["tests/a.py::hang"])]
    _fake_tree(mod, monkeypatch, [], nightly, universe, ("GUARDED",))
    rep = mod.build_report()
    assert rep.runnable(rep.ungated) == {"tests/a.py::slow"}


def test_runnable_hands_the_weekly_heavy_rows_back_to_their_weekly_lane(mod, monkeypatch):
    """``orphan-rows`` runs ``pytest -m ""``, so it re-selects every
    ``sch_gd_heavy`` row: the ledger of rows #940 moved to weekly-heavy.yml
    because no nightly fits them. #2622's three large-tier builds (~2 h each)
    joined that ledger on 11-25, and from 11-26 the orphan lane hit its cap or
    lost workers every night it ran them. The rows stay ungated in the report;
    they are just not the nightly lane's to run.
    """
    universe = {
        "": {"tests/a.py::slow", "tests/a.py::heavy"},
        "DEFAULT": set(),
        "GUARDED": set(),
        "sch_gd_heavy": {"tests/a.py::heavy"},
    }
    L = mod.Lane
    nightly = [L(name="n", kind="nightly", source="nightly.yml", marker="")]
    _fake_tree(mod, monkeypatch, [], nightly, universe, ("GUARDED",))
    rep = mod.build_report()
    assert "tests/a.py::heavy" in rep.ungated
    assert rep.runnable(rep.ungated) == {"tests/a.py::slow"}


def test_the_weekly_marker_is_the_heavy_ledgers_marker(mod):
    """The tier ``--runnable`` drops must be the marker conftest applies from
    the #940 ledger; a rename there would silently put the rows back."""
    import importlib
    heavy = importlib.import_module("tests._sch_gd_heavy")
    assert mod.WEEKLY_MARKERS == (heavy.MARKER,)


def test_check_fails_only_on_an_unselected_row(mod, monkeypatch, capsys):
    universe = {
        "": {"tests/a.py::t1", "tests/z.py::t3"},
        "DEFAULT": {"tests/a.py::t1"},
        "GUARDED": set(),
    }
    L = mod.Lane
    covered = [L(name="n", kind="nightly", source="nightly.yml", marker="")]
    _fake_tree(mod, monkeypatch, [], covered, universe, ("GUARDED",))
    assert mod.main(["--check"]) == 0

    narrowed = [L(name="n", kind="nightly", source="nightly.yml", marker="DEFAULT")]
    _fake_tree(mod, monkeypatch, [], narrowed, universe, ("GUARDED",))
    assert mod.main(["--check"]) == 1
    assert "tests/z.py::t3" in capsys.readouterr().out


# --- the lane this script feeds must keep existing ---------------------------


