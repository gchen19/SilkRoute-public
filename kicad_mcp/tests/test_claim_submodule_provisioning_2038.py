"""#2038 — a provisioned KRT submodule is not "uncommitted work".

`claim.py claim 1753 --adopt` exited 3 on a finished, fully-pushed worktree:
"1 uncommitted file". The one file was the `references/KiCadRoutingTools`
submodule, which git reported as modified because `.github/provision_krt.py`
had symlinked an untracked `.venv` into it (KRT's own `.venv/` ignore is
directory-only, so a symlink does not match it). Every worktree that ran
provision_krt therefore blocked `--adopt` and the reaper, and the only way
past was `--force` — the override the protocol reserves.

Fixed at both ends, and both are tested:

  * `claim._uncommitted_paths` looks INSIDE a submodule whose only dirt is
    untracked content and drops the provisioning artifacts on the allow-list;
  * `provision_krt.exclude_artifacts` adds those artifacts to the submodule's
    `info/exclude`, so a newly provisioned submodule is clean to begin with.

The sabotage half matters as much as the fix (#920: six finished files,
uncommitted, ref deleted): a modified tracked file in the submodule, any other
untracked file in it, or a moved submodule commit must still count.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from tests import test_claim_liveness_1131 as harness

_git = harness._git
SUB = "references/KiCadRoutingTools"
_PROVISION = Path(__file__).resolve().parents[2] / ".github/provision_krt.py"


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    build = getattr(harness.fleet, "__wrapped__", harness.fleet)
    fl = build(tmp_path, monkeypatch)
    # A KRT-shaped repo, added to `main` as a submodule at the real path.
    krt = tmp_path / "krt"
    krt.mkdir()
    _git("init", "-b", "main", ".", cwd=krt)
    (krt / "route.py").write_text("print('route')\n")
    (krt / ".gitignore").write_text(".venv/\n*.so\n")   # KRT's real shape
    _git("add", "-A", cwd=krt)
    _git("commit", "-m", "krt", cwd=krt)
    _git("-c", "protocol.file.allow=always", "submodule", "add", "-q",
         str(krt), SUB, cwd=fl.repo)
    _git("commit", "-m", "pin krt", cwd=fl.repo)
    _git("push", "origin", "main", cwd=fl.repo)
    return fl


@pytest.fixture(scope="module")
def pk():
    spec = importlib.util.spec_from_file_location("_provision_krt_2038", _PROVISION)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _provisioned_worktree(fleet, monkeypatch, issue: int):
    """A claimed branch, its worktree with the submodule checked out, the
    branch pushed — i.e. finished work, the #1753 state minus the artifacts."""
    branch = harness._claim(fleet, issue, monkeypatch, agent="agentA")
    wt = fleet.worktree(f"wt{issue}", branch)
    _git("-c", "protocol.file.allow=always", "submodule", "update", "--init",
         "-q", "--", SUB, cwd=wt)
    fleet.commit(wt)
    fleet.push(wt, branch)
    return branch, wt


def _venv_symlink(wt: Path, tmp_path: Path) -> None:
    """What provision_krt's `link_venv` does: a symlink to the shared venv."""
    target = tmp_path / "cache" / "venv-cpython-312-abc"
    target.mkdir(parents=True, exist_ok=True)
    (wt / SUB / ".venv").symlink_to(target, target_is_directory=True)


def _holders(fleet, branch):
    return fleet.claim._local_holders(branch, fleet.hub.refs().get(branch))


# --- the false positive -----------------------------------------------------

def test_the_fixture_reproduces_the_bug(fleet, monkeypatch, tmp_path):
    """Control: the superproject really does report the submodule as modified
    with untracked content — what the old `status --porcelain` line-count read
    as one uncommitted file."""
    _branch, wt = _provisioned_worktree(fleet, monkeypatch, 2038)
    _venv_symlink(wt, tmp_path)
    old = _git("status", "--porcelain", cwd=wt)
    assert old == f"M {SUB}", old         # " M <sub>" (the helper strips)
    v2 = _git("status", "--porcelain=v2", cwd=wt)
    assert " S..U " in v2, v2


def test_a_venv_symlink_in_the_submodule_is_not_work(fleet, monkeypatch, tmp_path):
    branch, wt = _provisioned_worktree(fleet, monkeypatch, 2039)
    _venv_symlink(wt, tmp_path)
    (wt / SUB / ".venv.broken-20261012").mkdir()
    (wt / SUB / ".venv.broken-20261012" / "pyvenv.cfg").write_text("x\n")

    holders = _holders(fleet, branch)
    assert len(holders) == 1
    assert holders[0]["dirty"] == 0, holders[0]
    assert fleet.claim._holders_with_work(holders) == []


def test_adopt_succeeds_on_a_provisioned_finished_worktree(
    fleet, monkeypatch, tmp_path, capsys
):
    """The issue's own verification: provision, push, hand off, adopt -> 0."""
    _branch, wt = _provisioned_worktree(fleet, monkeypatch, 2040)
    _venv_symlink(wt, tmp_path)
    fleet.hub.handoff(2040)

    rc = fleet.run(["claim", "2040", "--adopt"], machine="boxA",
                   agent="agentB", monkeypatch=monkeypatch)
    out = capsys.readouterr()
    assert rc == 0, out.err
    assert "REFUSING" not in out.err
    assert fleet.hub.claim_payload(2040)["agent"] == "agentB"


# --- the sabotage direction: real submodule work still counts ----------------

def test_a_modified_tracked_file_in_the_submodule_is_work(
    fleet, monkeypatch, tmp_path
):
    branch, wt = _provisioned_worktree(fleet, monkeypatch, 2041)
    _venv_symlink(wt, tmp_path)
    (wt / SUB / "route.py").write_text("print('co-dev edit')\n")

    holders = _holders(fleet, branch)
    assert holders[0]["dirty"] >= 1, holders[0]
    assert fleet.claim._holders_with_work(holders) == holders


def test_another_untracked_file_in_the_submodule_is_work(
    fleet, monkeypatch, tmp_path
):
    branch, wt = _provisioned_worktree(fleet, monkeypatch, 2042)
    _venv_symlink(wt, tmp_path)
    (wt / SUB / "new_router_pass.py").write_text("the only copy\n")

    paths = fleet.claim._uncommitted_paths(str(wt))
    assert paths == [f"{SUB}/new_router_pass.py"], paths
    holders = _holders(fleet, branch)
    assert holders[0]["dirty"] == 1
    assert fleet.claim._holders_with_work(holders) == holders


def test_adopt_still_refuses_on_real_submodule_work(
    fleet, monkeypatch, tmp_path
):
    _branch, wt = _provisioned_worktree(fleet, monkeypatch, 2043)
    _venv_symlink(wt, tmp_path)
    (wt / SUB / "new_router_pass.py").write_text("the only copy\n")
    fleet.hub.handoff(2043)

    rc = fleet.run(["claim", "2043", "--adopt"], machine="boxA",
                   agent="agentB", monkeypatch=monkeypatch)
    assert rc == 3
    assert fleet.hub.claim_payload(2043) is None


def test_a_moved_submodule_commit_is_work(fleet, monkeypatch):
    """An unpinned submodule commit (co-dev step one, pointer not yet bumped)
    may exist nowhere else; it counts whole."""
    branch, wt = _provisioned_worktree(fleet, monkeypatch, 2044)
    sub = wt / SUB
    (sub / "route.py").write_text("print('v2')\n")
    _git("commit", "-am", "krt work", cwd=sub)

    holders = _holders(fleet, branch)
    assert holders[0]["dirty"] == 1, holders[0]


def test_the_allow_list_never_applies_to_the_superproject(fleet, monkeypatch):
    """An untracked `.venv` at the TOP of a worktree is not filtered — the
    exception is for submodules only."""
    _branch, wt = _provisioned_worktree(fleet, monkeypatch, 2045)
    (wt / ".venv").mkdir()
    (wt / ".venv" / "f").write_text("x\n")
    assert fleet.claim._uncommitted_paths(str(wt)) == [".venv/"]


# --- provision_krt's half ----------------------------------------------------

def test_exclude_artifacts_hides_the_venv_and_is_idempotent(
    fleet, monkeypatch, tmp_path, pk
):
    _branch, wt = _provisioned_worktree(fleet, monkeypatch, 2046)
    sub = wt / SUB
    assert (sub / ".git").is_file(), "a submodule's .git is a FILE (gitdir:)"
    _venv_symlink(wt, tmp_path)
    (sub / ".venv.broken-20261012").mkdir()
    (sub / ".venv.broken-20261012" / "f").write_text("x\n")

    first = pk.exclude_artifacts(sub)
    assert first.startswith("excluded"), first
    exclude = Path(_git("rev-parse", "--path-format=absolute", "--git-path",
                        "info/exclude", cwd=sub))
    text = exclude.read_text()
    for pat in pk.PROVISIONED_ARTIFACTS:
        assert text.splitlines().count(pat) == 1, text

    assert pk.exclude_artifacts(sub) == "already excluded"
    assert exclude.read_text() == text, "a second run must not append again"

    # The submodule is now clean in git's own eyes; its tracked files are not.
    assert _git("status", "--porcelain", cwd=sub) == ""
    assert _git("status", "--porcelain", cwd=wt) == ""
    assert _git("diff", "--quiet", "HEAD", "--", ".gitignore", cwd=sub) == ""


def test_the_two_lists_agree(fleet, pk):
    """provision_krt anchors its patterns at the submodule root; claim.py
    matches paths relative to it. Same set, or one end drifts."""
    assert {p.lstrip("/") for p in pk.PROVISIONED_ARTIFACTS} == set(
        fleet.claim.SUBMODULE_PROVISIONING_ARTIFACTS)
