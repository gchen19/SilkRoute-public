"""#1175 — a CLAIM LOST banner must mean work is at risk, not "a file is stale".

The breadcrumb under ``$GIT_COMMON_DIR/silkroute-claims/<n>.json`` is written by
the process that CLAIMS and deleted by the process that RELEASES. On this box
those are routinely different checkouts: a coordinating session claims a batch
of issues and dispatches one worker per issue into its own worktree/clone, and
each worker releases its own claim as it opens its PR — exactly what CLAUDE.md
instructs. The release cannot see the coordinator's breadcrumb, so it is
orphaned, and every later ``claim.py`` call from the claiming checkout printed

    !!! CLAIM LOST !!!  #1111: your claim record is gone (reaped) ...
      Nothing local is at risk.

and exited 4 — on the *correct* sequence, having itself computed one line
earlier that nothing could be lost. An alarm that cries wolf on correct
behaviour is worse than no alarm: it teaches the next agent to skim past the
real one, and the real one is #920 (six finished files, uncommitted, ref
deleted).

So the tests come in two halves and BOTH matter:

  * the four below the "false alarm" heading fail against pre-#1175 `claim.py`;
  * the five under "the genuine loss" are the sabotage direction — they pass
    before and after, and they are what stops this fix from being a mute
    button. Every one of them has work on this box that the server does not
    have.

The harness is #1131's, unchanged: a real bare origin, a real clone, real
``git worktree add`` worktrees, only the GitHub API faked. What this file adds
is a SECOND CLONE, because "released from a different checkout" is the whole
subject and it cannot be faked by monkeypatching a directory.
"""
from __future__ import annotations

import contextlib
from pathlib import Path

import pytest

from tests import test_claim_liveness_1131 as harness

_git = harness._git


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    """#1139's harness, re-instantiated locally (its own file does the same)."""
    build = getattr(harness.fleet, "__wrapped__", harness.fleet)
    return build(tmp_path, monkeypatch)


@contextlib.contextmanager
def checkout_b(fleet):
    """Run the enclosed block as a DIFFERENT clone of the same origin.

    A second clone, not a linked worktree: linked worktrees share one
    ``$GIT_COMMON_DIR`` and therefore one breadcrumb directory, so a release
    from a sibling worktree already cleans up correctly. The orphan needs two
    clones, which is what the coordinator/worker split on this box actually is.
    """
    clone = fleet.root / "checkoutB"
    if not clone.exists():
        _git("clone", str(fleet.hub.origin), str(clone), cwd=fleet.root)
    saved = fleet.claim._REPO_ROOT_CACHE
    fleet.claim._REPO_ROOT_CACHE = str(clone)
    try:
        yield clone
    finally:
        fleet.claim._REPO_ROOT_CACHE = saved


def crumbs(fleet) -> list[str]:
    return sorted(p.name for p in Path(fleet.claim._breadcrumb_dir()).glob("*.json"))


def _reap_the_record(fleet, issue: int) -> None:
    """Whatever removed the server record, the breadcrumb is left behind.

    `hub.handoff` is what a real reaper leaves: the claim comment gone, the
    branch kept, and — since #1141 — the claim lock ref dropped, so the next
    agent's `--adopt` has a lock to win.
    """
    fleet.hub.handoff(issue)


# --- the false alarm: nothing is at risk, so nothing may shout ---------------


def test_a_release_from_another_checkout_is_not_a_lost_claim(
    fleet, monkeypatch, capsys
):
    """THE #1175 reproduction. Claim in A, release in B, `status` in A."""
    branch = harness._claim(fleet, 1111, monkeypatch, agent="agentA")
    assert crumbs(fleet) == ["1111.json"]

    with checkout_b(fleet):
        assert fleet.run(["release", "1111"], machine="boxA", agent="agentA",
                         monkeypatch=monkeypatch) == 0
    assert crumbs(fleet) == ["1111.json"], "B cannot reach A's breadcrumb"
    assert branch in fleet.hub.refs(), "release does not delete the branch"

    rc = fleet.run(["status"], machine="boxA", agent="agentA",
                   monkeypatch=monkeypatch)
    err = capsys.readouterr().err

    assert rc == 0, "a correct release must not exit 4"
    assert "CLAIM LOST" not in err
    assert branch in err, "still say something — one line, naming the branch"
    assert crumbs(fleet) == [], "and reconcile, so it is said only once"


def test_the_stale_breadcrumb_is_reported_once_not_forever(fleet, monkeypatch,
                                                           capsys):
    """The coordinator ran six lanes; it must not read six notes on every call
    for the rest of the session."""
    harness._claim(fleet, 1112, monkeypatch, agent="agentA")
    with checkout_b(fleet):
        fleet.run(["release", "1112"], machine="boxA", agent="agentA",
                  monkeypatch=monkeypatch)

    fleet.run(["status"], machine="boxA", agent="agentA", monkeypatch=monkeypatch)
    capsys.readouterr()

    rc = fleet.run(["status"], machine="boxA", agent="agentA",
                   monkeypatch=monkeypatch)
    err = capsys.readouterr().err

    assert rc == 0
    assert "1112" not in err, f"second invocation must be silent, got: {err!r}"


def test_an_open_pr_on_the_branch_is_not_a_lost_claim(fleet, monkeypatch,
                                                      capsys):
    """Rule (1) of the issue, and the reaper's own rule: a branch with an open
    PR is never reaped, so a missing record on one is a release, not a theft.

    The worktree here is DIRTY — leftover scratch files are the normal state of
    a worktree that just shipped a PR — and that must not be enough to shout,
    because the branch and its work are on the server for anyone to see.
    """
    branch = harness._claim(fleet, 1113, monkeypatch, agent="agentA")
    wt = fleet.worktree("wt1113", branch)
    fleet.dirty(wt, "scratch_notes.txt")
    fleet.hub.prs[branch] = 4242
    with checkout_b(fleet):
        fleet.run(["release", "1113"], machine="boxA", agent="agentA",
                  monkeypatch=monkeypatch)

    rc = fleet.run(["status"], machine="boxA", agent="agentA",
                   monkeypatch=monkeypatch)
    err = capsys.readouterr().err

    assert rc == 0
    assert "CLAIM LOST" not in err
    assert "4242" in err, "name the PR that explains the missing record"
    assert crumbs(fleet) == []


def test_a_foreign_takeover_with_nothing_at_risk_is_a_note(fleet, monkeypatch,
                                                           capsys):
    """Another agent holds it now and this box is holding nothing. Worth a
    line — the issue is not yours any more — but nothing can be lost by it."""
    harness._claim(fleet, 1114, monkeypatch, agent="agentA")
    _reap_the_record(fleet, 1114)
    with checkout_b(fleet):
        fleet.run(["claim", "1114", "--adopt", "--no-reap"], machine="boxA",
                  agent="agentB", monkeypatch=monkeypatch)
    assert fleet.hub.claim_payload(1114)["agent"] == "agentB"

    rc = fleet.run(["status"], machine="boxA", agent="agentA",
                   monkeypatch=monkeypatch)
    err = capsys.readouterr().err

    assert rc == 0
    assert "CLAIM LOST" not in err
    assert "agentB" in err
    assert crumbs(fleet) == []


# --- the genuine loss: work on this box the server does not have -------------
#
# These are the sabotage direction. They pass against pre-#1175 `claim.py` too;
# if any of them ever goes quiet, the fix has become a mute button and #920 can
# happen again.


def test_the_920_shape_still_shouts_and_exits_4(fleet, monkeypatch, capsys):
    """Breadcrumb + uncommitted work in the worktree + the ref deleted out from
    under it. This is the failure the banner exists for."""
    branch = harness._claim(fleet, 920, monkeypatch, agent="agentA", ttl=480)
    wt = fleet.worktree("wt920", branch)
    fleet.dirty(wt)
    _reap_the_record(fleet, 920)
    _git("update-ref", "-d", f"refs/heads/{branch}", cwd=fleet.hub.origin)

    rc = fleet.run(["status"], machine="boxA", agent="agentA",
                   monkeypatch=monkeypatch)
    err = capsys.readouterr().err

    assert rc == fleet.claim.LOST_EXIT
    assert "CLAIM LOST" in err
    assert "LOCAL WORK AT RISK" in err
    assert str(wt) in err
    assert f"git push -u origin {branch}" in err
    assert crumbs(fleet) == ["920.json"], "an unresolved loss keeps its breadcrumb"


def test_unpushed_commits_are_at_risk_even_though_the_branch_exists(
    fleet, monkeypatch, capsys
):
    """The record is gone and the branch survives — the shape that produced the
    FALSE banner — but here the worktree holds a commit that exists nowhere
    else. Still loud.

    #1427 changed the WORDING, not this claim: the banner now names the commits
    ("1 commit(s) only here: <sha> work") instead of saying "unpushed commits",
    because the old phrase was also what a branch merely fast-forwarded to main
    printed. Asserting the count-and-sha phrase keeps this test on its own
    subject — work that exists only here — rather than on a string the fix had
    to make more specific."""
    branch = harness._claim(fleet, 1115, monkeypatch, agent="agentA")
    wt = fleet.worktree("wt1115", branch)
    fleet.commit(wt)
    _reap_the_record(fleet, 1115)

    rc = fleet.run(["status"], machine="boxA", agent="agentA",
                   monkeypatch=monkeypatch)
    err = capsys.readouterr().err

    assert rc == fleet.claim.LOST_EXIT
    assert "CLAIM LOST" in err
    assert "commit(s) only here" in err, err
    assert branch in fleet.hub.refs()


def test_a_foreign_takeover_with_work_at_risk_still_shouts(fleet, monkeypatch,
                                                           capsys):
    """#1012's shape: a second agent adopts the branch while the first is still
    sitting on uncommitted work. Being told by a one-line note is not enough."""
    branch = harness._claim(fleet, 1116, monkeypatch, agent="agentA")
    wt = fleet.worktree("wt1116", branch)
    fleet.dirty(wt)
    _reap_the_record(fleet, 1116)
    with checkout_b(fleet):
        fleet.run(["claim", "1116", "--adopt", "--no-reap"], machine="boxA",
                  agent="agentB", monkeypatch=monkeypatch)

    rc = fleet.run(["status"], machine="boxA", agent="agentA",
                   monkeypatch=monkeypatch)
    err = capsys.readouterr().err

    assert rc == fleet.claim.LOST_EXIT
    assert "CLAIM LOST" in err
    assert "agentB" in err
    assert str(wt) in err


def test_an_open_pr_does_not_silence_a_foreign_takeover(fleet, monkeypatch,
                                                        capsys):
    """The open-PR exemption is scoped to "nobody else took the record". A PR
    being open says nothing about the agent that just claimed the issue out
    from under a worktree full of unpushed work."""
    branch = harness._claim(fleet, 1117, monkeypatch, agent="agentA")
    wt = fleet.worktree("wt1117", branch)
    fleet.dirty(wt)
    fleet.hub.prs[branch] = 4343
    _reap_the_record(fleet, 1117)
    with checkout_b(fleet):
        fleet.run(["claim", "1117", "--adopt", "--no-reap"], machine="boxA",
                  agent="agentB", monkeypatch=monkeypatch)

    rc = fleet.run(["status"], machine="boxA", agent="agentA",
                   monkeypatch=monkeypatch)
    err = capsys.readouterr().err

    assert rc == fleet.claim.LOST_EXIT
    assert "CLAIM LOST" in err
    assert str(wt) in err


def test_an_explicit_heartbeat_on_a_gone_claim_still_exits_4(fleet, monkeypatch):
    """Deliberate scope limit. `status`/`claim` carry the ambient banner and
    must not cry wolf, but `heartbeat <n>` ASKED about this one issue: "you
    believed you held this and you do not" is the honest answer and exit 4 is
    how #1131 made it distinguishable from "you never claimed it" (exit 1)."""
    harness._claim(fleet, 1118, monkeypatch, agent="agentA")
    with checkout_b(fleet):
        fleet.run(["release", "1118"], machine="boxA", agent="agentA",
                  monkeypatch=monkeypatch)

    rc = fleet.run(["heartbeat", "1118"], machine="boxA", agent="agentA",
                   monkeypatch=monkeypatch)
    assert rc == fleet.claim.LOST_EXIT
