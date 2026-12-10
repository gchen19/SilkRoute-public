"""#1316 — a box-wide `gh auth switch` must not be reported as a lost claim.

`gh` keeps ONE active account per user, box-wide. When another session on this
machine runs `gh auth switch`, every other session's `gh` calls start failing
against this private repo — and the message says the REPOSITORY does not exist:

    Could not resolve to a Repository with the name 'gchen19/SilkRoute'.

To a caller reading a JSON result that is indistinguishable from "the record is
not there". Two of the inputs to `claim.py`'s CLAIM LOST decision are gh-shaped
— the claim record and `_open_pr` — so an account flip mid-session made the
script announce that a healthy claim had been taken and that local work was at
risk. Observed three times on 2026-08-28/29 (e.g. #1232).

That verdict is the one thing in this script that must never be wrong: #1175
already had to fix a false banner, and its reasoning applies verbatim — *an
alarm that cries wolf on correct behaviour teaches the next agent to skim past
the real one, and the real one is #920 (six finished files, uncommitted, ref
deleted).*

So an auth failure is raised, loudly, at the single `gh` choke point — never
returned to a caller that would read it as absence.
"""
from __future__ import annotations

import subprocess

import pytest

from tests.test_claim_liveness_1131 import _load_claim

claim = _load_claim()


class _Proc:
    def __init__(self, rc: int, out: str = "", err: str = "") -> None:
        self.returncode, self.stdout, self.stderr = rc, out, err


_AUTH_STDERR = (
    "GraphQL: Could not resolve to a Repository with the name "
    "'gchen19/SilkRoute'. (repository)"
)


@pytest.fixture
def _repo_root(monkeypatch):
    monkeypatch.setattr(claim, "_repo_root", lambda: ".")


# --- the failure must be loud ------------------------------------------------

@pytest.mark.parametrize("check", [True, False])
def test_an_auth_failure_raises_even_under_check_false(monkeypatch, _repo_root,
                                                       check):
    """``check=False`` is how callers say "absence is a valid answer". For an
    auth failure it is NOT a valid answer, so this raises either way — that is
    the whole fix. A caller that got a falsy result back would conclude the
    claim record is gone."""
    def fake_run(cmd, **kw):
        if cmd[:3] == ["gh", "auth", "status"]:
            return _Proc(0, "  Logged in to github.com account other-account")
        return _Proc(1, "", _AUTH_STDERR)

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(claim.ClaimError) as ei:
        claim._gh(["api", "repos/x/y"], check=check)
    msg = str(ei.value)
    assert "AUTH, not on the record" in msg
    assert "NOTHING has been concluded about your claim" in msg


def test_the_error_names_the_offending_account_and_the_fix(monkeypatch,
                                                           _repo_root):
    """The operator has to know WHICH account is active — the whole failure mode
    is that some other session switched it — and the one command that fixes it.
    A bare 'gh failed' would send them looking at the repo instead."""
    def fake_run(cmd, **kw):
        if cmd[:3] == ["gh", "auth", "status"]:
            return _Proc(0, "  Logged in to github.com account other-account "
                            "(keyring)")
        return _Proc(1, "", _AUTH_STDERR)

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(claim.ClaimError) as ei:
        claim._gh(["repo", "view"])
    msg = str(ei.value)
    assert "other-account" in msg, msg
    assert "gh auth switch" in msg


def test_an_unreadable_account_still_raises_with_the_real_error(monkeypatch,
                                                               _repo_root):
    """`gh auth status` failing too must not swallow the original failure — the
    diagnostic is best-effort and never replaces the error it is describing."""
    def fake_run(cmd, **kw):
        if cmd[:3] == ["gh", "auth", "status"]:
            raise OSError
        return _Proc(1, "", _AUTH_STDERR)

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(claim.ClaimError) as ei:
        claim._gh(["repo", "view"])
    assert "Could not resolve to a Repository" in str(ei.value)


# --- and it must stay narrow -------------------------------------------------

def test_an_ordinary_failure_under_check_false_still_returns(monkeypatch,
                                                             _repo_root):
    """The control, and the reason this is not just `check=True` everywhere.

    `claim.py` legitimately probes for things that may not exist — a claim ref,
    an open PR — and reads a non-zero exit as "absent". That must keep working;
    only the auth class is promoted to an exception. Without this test the
    change would pass for one that made every soft probe fatal.
    """
    monkeypatch.setattr(
        subprocess, "run",
        lambda cmd, **kw: _Proc(1, "", "gh: Not Found (HTTP 404)"))
    proc = claim._gh(["api", "repos/x/y/git/ref/heads/nope"], check=False)
    assert proc.returncode == 1
    assert "404" in proc.stderr


def test_a_successful_call_is_untouched(monkeypatch, _repo_root):
    """Belt and braces: the happy path must not acquire a cost or a behaviour
    change from an error-path guard."""
    monkeypatch.setattr(
        subprocess, "run", lambda cmd, **kw: _Proc(0, '{"ok": true}', ""))
    assert claim._gh(["api", "x"]).stdout == '{"ok": true}'


def test_the_marker_list_matches_what_gh_actually_prints():
    """The markers are matched case-insensitively against stderr. Pinned so a
    tidy-up cannot silently narrow them back to nothing — every string here is
    one `gh` really emits for this class."""
    for real in (
        "GraphQL: Could not resolve to a Repository with the name 'a/b'.",
        "gh: Bad credentials (HTTP 401)",
        "gh: This API operation requires authentication",
        "error: you must run `gh auth login` first",
        "gh: Resource not accessible (HTTP 403)",
    ):
        assert any(m in real.lower() for m in claim._GH_AUTH_FAILURE_MARKERS), \
            f"no marker matches a real gh message: {real}"
