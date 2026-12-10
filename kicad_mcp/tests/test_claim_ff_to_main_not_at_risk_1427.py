"""#1427 — "unpushed commits" must mean "commits that exist nowhere else".

`claim.py --adopt` refused a branch that held nothing:

    REFUSING to adopt #1031: a worktree on this box is holding unpushed work
      ~/SilkRoute/wt1031 [unpushed commits]

The worktree was clean and its HEAD was an ANCESTOR of `origin/main`. Somebody
had fast-forwarded `main` into the local branch and never pushed it, so the
branch was legitimately ahead of `origin/<branch>` — by five of main's own,
already-merged commits.

Why that is worth a test rather than a shrug: the refusal's own advice is
`--force`, and CLAUDE.md is explicit that `--force` on `--adopt` is the one
deliberate override — it breaks the `refs/silkroute-claims/<n>` lock as well as
the local-work refusal. A guard that false-positives on a routine state trains
agents to reach for exactly the override the lock exists to prevent.

The two halves both matter:

  * `test_a_branch_fast_forwarded_to_main_*` fail against pre-#1427 `claim.py`;
  * the sabotage half — `test_a_genuinely_local_commit_is_still_at_risk`,
    `test_uncommitted_work_is_untouched_by_this_change`,
    `test_work_pushed_to_the_branch_is_not_only_here`, and #1175's own
    `test_unpushed_commits_are_at_risk_even_though_the_branch_exists` — passes
    BEFORE and AFTER, and asserts behaviour rather than the new dict key so it
    can. Without that half this fix is a mute button, and the thing being muted
    is #920: six finished files, uncommitted, ref deleted.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests import test_claim_liveness_1131 as harness

_git = harness._git


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    build = getattr(harness.fleet, "__wrapped__", harness.fleet)
    return build(tmp_path, monkeypatch)


def _advance_main(fleet, name: str = "later.txt") -> str:
    """Land a commit on `main` at the origin, the way a merged PR does."""
    repo = fleet.repo
    (repo / name).write_text("landed on main\n")
    _git("add", "-A", cwd=repo)
    _git("commit", "-m", f"main: {name}", cwd=repo)
    _git("push", "origin", "main", cwd=repo)
    return _git("rev-parse", "HEAD", cwd=repo).strip()


def _ff_to_main(wt: Path) -> None:
    """Fast-forward this worktree's branch to `origin/main` and do NOT push —
    the #1427 state, and a routine one: it is what `git rebase origin/main` or a
    merge leaves behind before the next push."""
    _git("fetch", "origin", "main", cwd=wt)
    _git("merge", "--ff-only", "origin/main", cwd=wt)


def _holders(fleet, branch):
    return fleet.claim._local_holders(branch, fleet.hub.refs().get(branch))


# --- the false positive -----------------------------------------------------

def test_a_branch_fast_forwarded_to_main_holds_no_work(fleet, monkeypatch):
    """Every commit the worktree has is already on `origin/main`. Nothing can be
    lost by touching this branch, so nothing may be reported as at risk."""
    branch = harness._claim(fleet, 1427, monkeypatch)
    wt = fleet.worktree("wt1427", branch)
    _advance_main(fleet)
    _ff_to_main(wt)

    holders = _holders(fleet, branch)
    assert len(holders) == 1, holders
    assert holders[0]["dirty"] == 0
    assert holders[0]["only_here"] == [], holders[0]
    assert not holders[0]["unpushed"], (
        "a branch fast-forwarded to main is ahead of origin/<branch> by main's "
        "OWN commits — that is not work at risk")
    assert fleet.claim._holders_with_work(holders) == []


def test_the_head_really_is_ahead_of_the_remote_branch(fleet, monkeypatch):
    """The control. Without it the test above would pass for a fixture that
    never reproduced the condition — the guard's old predicate must be TRUE
    here, and only the new one false."""
    branch = harness._claim(fleet, 1428, monkeypatch)
    wt = fleet.worktree("wt1428", branch)
    _advance_main(fleet)
    _ff_to_main(wt)

    head = _git("rev-parse", "HEAD", cwd=wt).strip()
    remote_sha = fleet.hub.refs().get(branch)
    assert remote_sha and head != remote_sha, (
        "fixture did not reproduce #1427: the worktree must be ahead of the "
        "remote branch ref, which is what the OLD predicate tripped on")


def test_adopt_does_not_refuse_a_branch_that_is_only_ahead_by_main(
    fleet, monkeypatch, capsys
):
    """End to end: the refusal in the issue, gone. This is the behaviour that
    was pushing agents toward `--force`."""
    branch = harness._claim(fleet, 1429, monkeypatch, agent="agentA")
    wt = fleet.worktree("wt1429", branch)
    _advance_main(fleet)
    _ff_to_main(wt)
    fleet.hub.handoff(1429)          # record gone, branch left behind

    rc = fleet.run(["claim", "1429", "--adopt"], machine="boxA",
                   agent="agentB", monkeypatch=monkeypatch)
    out = capsys.readouterr()
    assert rc == 0, out.err
    assert "REFUSING" not in out.err
    assert wt.exists()


# --- the sabotage direction: real local work still refuses -------------------

def test_a_genuinely_local_commit_is_still_at_risk(fleet, monkeypatch):
    """A commit on neither `origin/main` nor `origin/<branch>` exists only in
    this worktree. Unchanged, and the reason the guard exists."""
    branch = harness._claim(fleet, 1430, monkeypatch)
    wt = fleet.worktree("wt1430", branch)
    fleet.commit(wt)

    holders = _holders(fleet, branch)
    assert holders[0]["unpushed"] is True
    assert fleet.claim._holders_with_work(holders) == holders


def test_the_message_names_the_commits(fleet, monkeypatch):
    """#1427's second ask: `[unpushed commits]` with no shas cost five manual
    `rev-parse`s to disprove — and what it disproved was the guard."""
    branch = harness._claim(fleet, 1431, monkeypatch)
    wt = fleet.worktree("wt1431", branch)
    fleet.commit(wt)
    head = _git("rev-parse", "--short", "HEAD", cwd=wt).strip()

    text = fleet.claim._describe_holders(_holders(fleet, branch))
    assert "commit(s) only here" in text, text
    assert head in text, f"the sha is what makes it self-diagnosing: {text}"


def test_uncommitted_work_is_untouched_by_this_change(fleet, monkeypatch):
    """The dirty-worktree half of the guard is correct and stays correct — #920
    was six UNTRACKED files, which no commit-reachability question can see."""
    branch = harness._claim(fleet, 1432, monkeypatch)
    wt = fleet.worktree("wt1432", branch)
    _advance_main(fleet)
    _ff_to_main(wt)
    fleet.dirty(wt)

    holders = _holders(fleet, branch)
    assert holders[0]["dirty"] == 1
    assert fleet.claim._holders_with_work(holders) == holders


def test_work_pushed_to_the_branch_is_not_only_here(fleet, monkeypatch):
    """Stricter than #1427's suggested `origin/main..<branch>`: work that IS
    pushed to `origin/<branch>` but not merged is on the server, cannot be lost,
    and is the normal state of every in-flight PR. Counting it would put the
    same false positive one branch over."""
    branch = harness._claim(fleet, 1433, monkeypatch)
    wt = fleet.worktree("wt1433", branch)
    fleet.commit(wt)
    fleet.push(wt, branch)

    holders = _holders(fleet, branch)
    assert not holders[0]["unpushed"], holders[0]
    assert fleet.claim._holders_with_work(holders) == []
