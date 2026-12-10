"""#1131 — a busy agent must not silently lose its claim, and the reaper must
not delete a ref whose only copy of the work is a local worktree.

The failure this file pins down is not hypothetical. On **#920** an agent's
claim expired at 1287/480 min *while it was still working*; the reaper asked
GitHub "does ``fix/920-…`` have commits?", was told 0, deleted the ref, and six
files of finished work (re-recorded goldens, a ``ci_deselect`` un-declaration, a
lethal-floor change) survived only because a human noticed them sitting
uncommitted in a local worktree. On **#1012** and **#1076** the same expiry
handed live issues to a second agent, once overwriting the first agent's file.

Two properties are asserted here, and every test is written so that it FAILS
against the pre-#1131 code:

  1. *liveness* — any ``claim.py`` invocation refreshes the claims this agent
     holds, and a claim taken anyway is loud (``LOST_EXIT``) rather than silent.
  2. *safety*   — a ref is deleted only when the reaper can PROVE nothing is
     lost: no local worktree holding work, and a claim made on this machine.

The harness is deliberately high-fidelity. ``origin`` is a real bare repo,
the "checkout" is a real clone, the worktrees are real ``git worktree add``
worktrees, and ``_remote_branches`` / ``git status`` / ``git worktree list``
all run for real against them. Only the GitHub *API* is faked, by substituting
``claim._gh``; ref create/delete inside the fake mutate the real bare repo, so
the ref-existence test-and-set that is the protocol's atomicity primitive is
exercised rather than mocked.
"""
from __future__ import annotations

import base64
import importlib.util
import json
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

_CLAIM_PY = Path(__file__).resolve().parents[2] / ".github" / "claim.py"


def _load_claim():
    spec = importlib.util.spec_from_file_location("_claim_under_test", _CLAIM_PY)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_GIT_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
    "PATH": "/usr/bin:/bin",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
}


def _git(*args: str, cwd: Path, stdin: str | None = None) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True, check=False,
        input=stdin, env=_GIT_ENV | {"HOME": str(cwd)},
    )
    assert proc.returncode == 0, f"git {args}: {proc.stderr}"
    return proc.stdout.strip()


NWO = "gchen19/SilkRoute"


class FakeHub:
    """A stand-in for the GitHub API, backed by a real bare repo for refs."""

    def __init__(self, origin: Path) -> None:
        self.origin = origin
        self.now = datetime(2026, 8, 23, 12, 0, 0, tzinfo=timezone.utc)
        self.comments: dict[int, list[dict]] = {}
        self.labels: dict[int, set[str]] = {}
        self.titles: dict[int, str] = {}
        self.prs: dict[str, int] = {}
        self._next_id = 1000
        self.calls: list[list[str]] = []

    # -- helpers the tests drive ------------------------------------------
    def advance(self, minutes: float) -> None:
        self.now += timedelta(minutes=minutes)

    def all_refs(self) -> dict[str, str]:
        """{full refname: sha} — every ref, not just branches.

        #1141 puts the claim LOCK in `refs/silkroute-claims/<issue>`, outside
        `refs/heads`, precisely so it is a create-or-fail even when the work
        branch exists. The fake has to serve that namespace for real or the
        atomicity it is meant to prove is mocked away.
        """
        out = {}
        for line in _git("show-ref", cwd=self.origin).splitlines() or []:
            sha, _, ref = line.partition(" ")
            out[ref] = sha
        return out

    def refs(self) -> dict[str, str]:
        return {r[len("refs/heads/"):]: sha
                for r, sha in self.all_refs().items()
                if r.startswith("refs/heads/")}

    def handoff(self, issue: int) -> None:
        """What a reaper HANDOFF leaves behind: no claim record, branch kept.

        Since #1141 that includes dropping the claim LOCK ref. A handed-off
        branch whose lock nobody can win is a branch nobody can adopt, so the
        real `_reap` drops it; this is the shortcut for scenarios where the
        reap itself is not the thing under test.
        """
        self.comments[issue] = []
        ref = f"refs/silkroute-claims/{issue}"
        if ref in self.all_refs():
            _git("update-ref", "-d", ref, cwd=self.origin)

    def lock_holder(self, issue: int) -> dict | None:
        """The holder record on the #1141 lock ref, or None if unlocked.

        `{}` mirrors `claim._read_lock`: an unreadable lock is still HELD.
        """
        sha = self.all_refs().get(f"refs/silkroute-claims/{issue}")
        if sha is None:
            return None
        try:
            return json.loads(_git("cat-file", "-p", sha, cwd=self.origin))
        except json.JSONDecodeError:
            return {}

    def ref_deletes(self) -> list[str]:
        return [
            c[3].split("/git/refs/heads/", 1)[1]
            for c in self.calls
            if len(c) >= 4 and c[:3] == ["api", "-X", "DELETE"]
            and "/git/refs/heads/" in c[3]
        ]

    def claim_payload(self, issue: int) -> dict | None:
        for c in reversed(self.comments.get(issue, [])):
            m = re.search(r"```silkroute-claim\s*\n(.*?)\n```", c["body"], re.DOTALL)
            if m:
                return json.loads(m.group(1))
        return None

    # -- the gh surface ----------------------------------------------------
    def __call__(self, args: list[str], *, check: bool = True):
        self.calls.append(list(args))
        rc, out, err = self._dispatch(args)
        if check and rc != 0:
            pytest.fail(f"unhandled gh call: {args}\n{err}")
        return subprocess.CompletedProcess(args, rc, out, err)

    def _ok(self, payload) -> tuple[int, str, str]:
        return 0, json.dumps(payload), ""

    def _dispatch(self, a: list[str]) -> tuple[int, str, str]:
        if a[:4] == ["repo", "view", "--json", "nameWithOwner"]:
            return self._ok({"nameWithOwner": NWO})
        if a[:2] == ["api", "-i"] and a[2] == "rate_limit":
            stamp = self.now.strftime("%a, %d %b %Y %H:%M:%S GMT")
            return 0, f"HTTP/2 200\ndate: {stamp}\n\n{{}}\n", ""
        if a[0] == "api":
            return self._api(a[1:])
        if a[0] == "pr" and a[1] == "list":
            pr = self.prs.get(a[a.index("--head") + 1])
            return self._ok([{"number": pr}] if pr else [])
        if a[0] == "issue":
            return self._issue(a[1:])
        return 1, "", f"unhandled: {a}"

    def _issue(self, a: list[str]) -> tuple[int, str, str]:
        if a[0] == "view":
            num = int(a[1])
            return self._ok({
                "number": num, "title": self.titles.get(num, f"issue {num}"),
                "labels": [{"name": n} for n in sorted(self.labels.get(num, ()))],
                "state": "OPEN", "url": f"https://github.com/{NWO}/issues/{num}",
            })
        if a[0] == "list":
            want = a[a.index("--label") + 1]
            return self._ok([
                {"number": n, "title": self.titles.get(n, "")}
                for n in sorted(self.labels) if want in self.labels[n]
            ])
        if a[0] == "edit":
            bag = self.labels.setdefault(int(a[1]), set())
            for i, tok in enumerate(a):
                if tok == "--add-label":
                    bag.add(a[i + 1])
                elif tok == "--remove-label":
                    bag.discard(a[i + 1])
            return 0, "", ""
        return 1, "", f"unhandled issue verb: {a}"

    def _api(self, a: list[str]) -> tuple[int, str, str]:
        method = "GET"
        if a[:2] == ["-X", "PATCH"] or a[:2] == ["-X", "DELETE"]:
            method, a = a[1], a[2:]
        path = a[0]
        fields = {a[i + 1].split("=", 1)[0]: a[i + 1].split("=", 1)[1]
                  for i, t in enumerate(a) if t == "-f"}

        m = re.fullmatch(rf"repos/{NWO}/issues/(\d+)/comments", path)
        if m:
            num = int(m.group(1))
            if "body" in fields:
                cid = self._next_id
                self._next_id += 1
                self.comments.setdefault(num, []).append(
                    {"id": cid, "body": fields["body"],
                     "updated_at": self.now.strftime("%Y-%m-%dT%H:%M:%SZ")})
                return self._ok({"id": cid})
            return self._ok(self.comments.get(num, []))

        m = re.fullmatch(rf"repos/{NWO}/issues/comments/(\d+)", path)
        if m:
            cid = int(m.group(1))
            for lst in self.comments.values():
                for i, c in enumerate(lst):
                    if c["id"] != cid:
                        continue
                    if method == "DELETE":
                        lst.pop(i)
                    else:
                        c["body"] = fields["body"]
                        c["updated_at"] = self.now.strftime("%Y-%m-%dT%H:%M:%SZ")
                    return self._ok({"id": cid})
            return 1, "", "no such comment"

        return self._git_api(path, method, fields)

    def _git_api(self, path: str, method: str,
                 fields: dict[str, str]) -> tuple[int, str, str]:
        for handler in (self._blob_api, self._ref_write_api, self._ref_read_api):
            res = handler(path, method, fields)
            if res is not None:
                return res

        m = re.fullmatch(rf"repos/{NWO}/compare/(.+)\.\.\.(.+)", path)
        if m:
            n = _git("rev-list", "--count", f"{m.group(1)}..{m.group(2)}",
                     cwd=self.origin)
            return self._ok({"ahead_by": int(n)})

        return 1, "", f"unhandled api: {path}"

    def _blob_api(self, path, method, fields) -> tuple[int, str, str] | None:
        """#1141's lock ref points at a blob carrying the holder record."""
        if path == f"repos/{NWO}/git/blobs" and "content" in fields:
            sha = _git("hash-object", "-w", "--stdin", "-t", "blob",
                       cwd=self.origin, stdin=fields["content"])
            return self._ok({"sha": sha})

        m = re.fullmatch(rf"repos/{NWO}/git/blobs/([0-9a-f]{{40}})", path)
        if m:
            raw = _git("cat-file", "-p", m.group(1), cwd=self.origin)
            return self._ok({
                "sha": m.group(1), "encoding": "base64",
                "content": base64.b64encode(raw.encode()).decode(),
            })
        return None

    def _ref_write_api(self, path, method, fields) -> tuple[int, str, str] | None:
        m = re.fullmatch(rf"repos/{NWO}/git/refs/(.+)", path)
        if m and method == "DELETE":
            ref = f"refs/{m.group(1)}"
            if ref not in self.all_refs():
                return 1, "", "Reference does not exist"
            _git("update-ref", "-d", ref, cwd=self.origin)
            return self._ok({})

        if path == f"repos/{NWO}/git/refs":
            ref = fields["ref"]
            # The test-and-set. `git update-ref`'s `create` verb verifies the
            # ref does not exist under git's own ref lock, so this is a real
            # compare-and-swap against a real repo rather than a stub that
            # returns whatever the test wants.
            proc = subprocess.run(
                ["git", "update-ref", "--stdin"], cwd=str(self.origin),
                input=f"create {ref} {fields['sha']}\n",
                capture_output=True, text=True, check=False,
                env=_GIT_ENV | {"HOME": str(self.origin)},
            )
            if proc.returncode != 0:
                return 1, "", "Reference already exists"
            return self._ok({})
        return None

    def _ref_read_api(self, path, method, fields) -> tuple[int, str, str] | None:
        m = re.fullmatch(rf"repos/{NWO}/git/ref/(.+)", path)
        if not m:
            return None
        sha = self.all_refs().get(f"refs/{m.group(1)}")
        if not sha:
            return 1, "", "no ref"
        kind = _git("cat-file", "-t", sha, cwd=self.origin)
        return self._ok({"sha": sha, "type": kind})


class Fleet:
    """One box: a bare origin, a checkout, and the worktrees agents make."""

    def __init__(self, root: Path, claim_mod, hub: FakeHub) -> None:
        self.root, self.claim, self.hub = root, claim_mod, hub
        self.repo = root / "repo"

    def worktree(self, path_name: str, branch: str) -> Path:
        path = self.root / path_name
        _git("worktree", "add", "-B", branch, str(path), "main", cwd=self.repo)
        return path

    def dirty(self, wt: Path, name: str = "unpushed_work.txt") -> None:
        (wt / name).write_text("the only copy of six files of finished work\n")

    def commit(self, wt: Path, name: str = "committed.txt") -> None:
        (wt / name).write_text("x\n")
        _git("add", "-A", cwd=wt)
        _git("commit", "-m", "work", cwd=wt)

    def push(self, wt: Path, branch: str) -> None:
        _git("push", "origin", f"HEAD:refs/heads/{branch}", cwd=wt)

    def run(self, argv: list[str], *, machine: str, agent: str | None = None,
            monkeypatch) -> int:
        monkeypatch.setattr(self.claim.socket, "gethostname", lambda: machine)
        monkeypatch.setenv("SILKROUTE_AGENT", agent or machine)
        return self.claim.main(argv)


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    origin = tmp_path / "origin.git"
    repo = tmp_path / "repo"
    origin.mkdir()
    repo.mkdir()
    _git("init", "--bare", "-b", "main", ".", cwd=origin)
    _git("init", "-b", "main", ".", cwd=repo)
    (repo / "README").write_text("seed\n")
    _git("add", "-A", cwd=repo)
    _git("commit", "-m", "seed", cwd=repo)
    _git("remote", "add", "origin", str(origin), cwd=repo)
    _git("push", "-u", "origin", "main", cwd=repo)

    claim = _load_claim()
    hub = FakeHub(origin)
    claim._REPO_ROOT_CACHE = str(repo)
    claim._NWO_CACHE = NWO
    monkeypatch.setattr(claim, "_gh", hub)
    monkeypatch.delenv("SILKROUTE_CLAIM_NO_AUTO_HEARTBEAT", raising=False)
    return Fleet(tmp_path, claim, hub)


def _claim(fleet, issue, monkeypatch, *, machine="boxA", agent=None, ttl=240,
           title="a thing that takes a while"):
    fleet.hub.titles[issue] = title
    rc = fleet.run(["claim", str(issue), "--ttl", str(ttl)],
                   machine=machine, agent=agent, monkeypatch=monkeypatch)
    assert rc == 0
    payload = fleet.hub.claim_payload(issue)
    assert payload is not None
    return payload["branch"]


# --- the module must be importable without a network ------------------------


def test_import_makes_no_github_call(monkeypatch):
    """A `gh` outage used to traceback out of module scope, before argparse.

    It also made every test below impossible to write. `_NWO`/`_REPO_ROOT` are
    now memoized functions resolved on first use.
    """
    ran: list = []

    def explode(*a, **k):
        ran.append(a)
        raise RuntimeError  # no subprocesses may run at import time

    monkeypatch.setattr(subprocess, "run", explode)
    mod = _load_claim()
    assert not ran, f"import ran a subprocess: {ran}"
    assert mod._NWO_CACHE is None
    assert mod._REPO_ROOT_CACHE is None


# --- safety: what the reaper may and may not delete --------------------------


def test_reaper_deletes_an_empty_ref_it_can_prove_is_workless(fleet, monkeypatch):
    """Control. Same machine, no worktree on the branch, no commits."""
    branch = _claim(fleet, 900, monkeypatch)
    fleet.hub.advance(600)

    fleet.run(["reap"], machine="boxA", monkeypatch=monkeypatch)

    assert branch in fleet.hub.ref_deletes()
    assert branch not in fleet.hub.refs()
    assert fleet.hub.claim_payload(900) is None


def test_reaper_keeps_the_ref_when_a_local_worktree_holds_uncommitted_work(
    fleet, monkeypatch
):
    """THE #920 reproduction.

    Agent claims, works heads-down in a worktree, never commits, TTL burns
    down. The server sees an empty branch. Pre-#1131 the reaper deleted the ref
    and the work existed nowhere at all; now the local worktree is proof of
    life and the whole claim is left untouched.
    """
    branch = _claim(fleet, 920, monkeypatch, ttl=480)
    wt = fleet.worktree("wt920", branch)
    fleet.dirty(wt)
    fleet.hub.advance(1287)  # the real #920 number: 1287/480m

    # BEFORE: --ignore-local-holders is the pre-#1131 behaviour, kept as an
    # escape hatch. It deletes the ref out from under the live worktree.
    before = fleet.claim._reap(dry_run=True, only=920, quiet=True,
                               ignore_local=True)
    assert before[0]["action"] == "released (branch empty, ref deleted)"

    # AFTER: the default refuses. --no-auto-heartbeat so it is the REAPER's
    # guard under test here and not the liveness layer in front of it.
    rc = fleet.run(["reap", "--issue", "920", "--no-auto-heartbeat"],
                   machine="boxA", monkeypatch=monkeypatch)
    assert rc == 0
    assert fleet.hub.ref_deletes() == []
    assert branch in fleet.hub.refs()
    # and the claim itself is intact: comment, label, everything.
    assert fleet.hub.claim_payload(920) is not None
    assert "in-progress" in fleet.hub.labels[920]
    assert "stale-claim" not in fleet.hub.labels[920]


def test_untracked_files_alone_count_as_work(fleet, monkeypatch):
    """#920's six files were UNTRACKED. `git status --porcelain` must include
    them, or the guard misses the exact case it exists for."""
    branch = _claim(fleet, 921, monkeypatch)
    wt = fleet.worktree("wt921", branch)
    (wt / "rerecord_920.log").write_text("untracked but precious\n")
    fleet.hub.advance(600)

    fleet.run(["reap", "--issue", "921", "--no-auto-heartbeat"],
              machine="boxA", monkeypatch=monkeypatch)
    assert branch in fleet.hub.refs()


def test_reaper_keeps_the_ref_when_the_claim_came_from_another_machine(
    fleet, monkeypatch
):
    """`git worktree list` only sees ONE box. A reap running here cannot prove
    the Windows box is not holding uncommitted work, so it must not delete."""
    branch = _claim(fleet, 930, monkeypatch, machine="boxB")
    fleet.hub.advance(600)

    fleet.run(["reap", "--issue", "930"], machine="boxA", monkeypatch=monkeypatch)

    assert fleet.hub.ref_deletes() == []
    assert branch in fleet.hub.refs()
    assert "stale-claim" in fleet.hub.labels[930]      # handed off, not stolen
    assert "in-progress" not in fleet.hub.labels[930]


def test_reaper_still_never_deletes_a_branch_with_commits(fleet, monkeypatch):
    """Pre-existing invariant. Must survive the change.

    Doubles as the negative control on the liveness layer: this worktree is
    clean and fully pushed, so it holds nothing the server lacks, and the
    auto-heartbeat must NOT revive the dead session's claim on its account.
    The protected thing is unpushed work, never the existence of a worktree.
    """
    branch = _claim(fleet, 940, monkeypatch)
    wt = fleet.worktree("wt940", branch)
    fleet.commit(wt)
    fleet.push(wt, branch)
    fleet.hub.advance(600)

    fleet.run(["reap", "--issue", "940"], machine="boxA", monkeypatch=monkeypatch)

    assert fleet.hub.ref_deletes() == []
    assert branch in fleet.hub.refs()
    assert "stale-claim" in fleet.hub.labels[940]


def test_reaper_still_never_touches_a_branch_with_an_open_pr(fleet, monkeypatch):
    """Pre-existing invariant. Must survive the change."""
    branch = _claim(fleet, 950, monkeypatch)
    fleet.hub.prs[branch] = 4242
    fleet.hub.advance(600)

    actions = fleet.claim._reap(dry_run=True, only=950, quiet=True)

    assert actions[0]["action"] == "kept (PR #4242 open)"
    assert fleet.hub.ref_deletes() == []
    assert branch in fleet.hub.refs()


# --- the whole failure sequence, end to end ---------------------------------


def test_expiry_while_busy_no_longer_hands_the_issue_to_the_next_agent(
    fleet, monkeypatch
):
    """The sequence that cost #1012 two hours and #920 six files.

    A claims, works locally without committing, blows its TTL. B runs `claim`
    on the same issue. Pre-#1131 B's opportunistic reap deleted A's ref and B
    got the issue. Now B is REFUSED and A's branch survives.
    """
    branch = _claim(fleet, 1012, monkeypatch, agent="agentA", machine="boxA")
    wt = fleet.worktree("wt1012", branch)
    fleet.dirty(wt, "test_routability_proxies.py")
    fleet.hub.advance(900)

    rc = fleet.run(["claim", "1012"], machine="boxA", agent="agentB",
                   monkeypatch=monkeypatch)

    assert rc == 3, "agent B must NOT be handed a live issue"
    assert branch in fleet.hub.refs()
    payload = fleet.hub.claim_payload(1012)
    assert payload is not None and payload["agent"] == "agentA"
    assert (wt / "test_routability_proxies.py").exists()


def test_adopt_refuses_while_a_worktree_still_holds_work(fleet, monkeypatch):
    """Even after a handoff, `--adopt` must not bury a live agent's worktree —
    that is how #1012's file got overwritten. `--force` is the deliberate act.
    """
    branch = _claim(fleet, 1013, monkeypatch, agent="agentA", machine="boxA")
    wt = fleet.worktree("wt1013", branch)
    fleet.dirty(wt)
    # simulate a completed handoff: the claim record is gone, the branch is not
    fleet.hub.handoff(1013)

    rc = fleet.run(["claim", "1013", "--adopt"], machine="boxA", agent="agentB",
                   monkeypatch=monkeypatch)
    assert rc == 3
    assert fleet.hub.claim_payload(1013) is None

    rc = fleet.run(["claim", "1013", "--adopt", "--force"], machine="boxA",
                   agent="agentB", monkeypatch=monkeypatch)
    assert rc == 0
    assert fleet.hub.claim_payload(1013)["agent"] == "agentB"


# --- liveness: heartbeating is now a side effect -----------------------------


def test_any_subcommand_refreshes_every_claim_this_agent_holds(fleet, monkeypatch):
    """The #1076 shape: claimed with --ttl 240, never heartbeated, mid-bisect.

    Working the fleet at all — here, a `status` call — now proves liveness on
    the claim the agent is heads-down on.
    """
    _claim(fleet, 1076, monkeypatch, agent="agentA", ttl=240)
    beat0 = fleet.hub.claim_payload(1076)["beat"]
    fleet.hub.advance(200)

    fleet.run(["status"], machine="boxA", agent="agentA", monkeypatch=monkeypatch)

    assert fleet.hub.claim_payload(1076)["beat"] > beat0
    # …so 200 min later it is still alive rather than 40 min from being reaped.
    fleet.hub.advance(200)
    assert fleet.claim._reap(dry_run=True, only=1076, quiet=True) == []


def test_claiming_a_second_issue_does_not_let_the_first_expire(fleet, monkeypatch):
    branch = _claim(fleet, 1080, monkeypatch, agent="agentA", ttl=240)
    fleet.hub.advance(200)
    _claim(fleet, 1081, monkeypatch, agent="agentA", ttl=240)
    fleet.hub.advance(100)  # 300 min since #1080 was claimed, ttl was 240

    assert fleet.claim._reap(dry_run=True, only=1080, quiet=True) == []
    assert branch in fleet.hub.refs()


def test_an_expired_shared_identity_claim_is_not_revived(fleet, monkeypatch):
    """The guard on the guard — RESCOPED by #1140, not removed.

    #1139 could not heartbeat an expired claim unconditionally because every
    agent on a box shared one identity, so reviving "my" claims would have
    revived all seven of the box's and made them immortal. #1140 gave sessions
    distinct identities, so an agent's OWN expired claim is now refreshed
    (``test_claim_identity_1140.py``). What still must age out is the case that
    remains unknowable: a record whose agent name IS the hostname. It names a
    box, not a session, so nothing can say whether its holder is alive.
    """
    _claim(fleet, 1090, monkeypatch, machine="boxA", agent="boxA", ttl=60)
    assert fleet.hub.claim_payload(1090)["agent"] == "boxA"  # hostname identity
    fleet.hub.advance(600)

    fleet.run(["status"], machine="boxA", agent="boxA", monkeypatch=monkeypatch)

    payload = fleet.hub.claim_payload(1090)
    assert payload["beat"] == 1, "a dead session's claim must age out"


def test_a_claim_taken_anyway_is_loud_and_exits_4(fleet, monkeypatch, capsys):
    """Silence is the bug. If a claim goes away while we hold it, the next
    invocation must say so, name the at-risk worktree, and not exit 0."""
    branch = _claim(fleet, 1100, monkeypatch, agent="agentA", ttl=240)
    wt = fleet.worktree("wt1100", branch)
    fleet.dirty(wt)
    # a pre-#1131 reaper (or a --force release) takes it away underneath us
    fleet.hub.comments[1100] = []
    _git("update-ref", "-d", f"refs/heads/{branch}", cwd=fleet.hub.origin)

    rc = fleet.run(["status"], machine="boxA", agent="agentA",
                   monkeypatch=monkeypatch)
    err = capsys.readouterr().err

    assert rc == fleet.claim.LOST_EXIT
    assert "CLAIM LOST" in err
    assert "LOCAL WORK AT RISK" in err
    assert str(wt) in err
    assert f"git push -u origin {branch}" in err


def test_heartbeat_on_a_claim_that_was_taken_exits_4_not_1(fleet, monkeypatch):
    """`heartbeat` used to return 1 with "no claim record" — indistinguishable
    from "you never claimed it". That is the silence #1131 is about."""
    _claim(fleet, 1101, monkeypatch, agent="agentA")
    fleet.hub.comments[1101] = []

    rc = fleet.run(["heartbeat", "1101"], machine="boxA", agent="agentA",
                   monkeypatch=monkeypatch)
    assert rc == fleet.claim.LOST_EXIT


def test_a_merged_claim_is_quiet_and_forgets_its_breadcrumb(fleet, monkeypatch,
                                                            capsys):
    """A branch that is simply gone with nothing local behind it is a merge,
    not a theft. It must not shout, or the alarm stops meaning anything."""
    branch = _claim(fleet, 1110, monkeypatch, agent="agentA")
    fleet.hub.comments[1110] = []
    _git("update-ref", "-d", f"refs/heads/{branch}", cwd=fleet.hub.origin)

    rc = fleet.run(["status"], machine="boxA", agent="agentA",
                   monkeypatch=monkeypatch)
    err = capsys.readouterr().err

    assert rc == 0
    assert "CLAIM LOST" not in err
    assert not (Path(fleet.claim._breadcrumb_dir()) / "1110.json").exists()


def test_release_drops_the_breadcrumb(fleet, monkeypatch, capsys):
    _claim(fleet, 1120, monkeypatch, agent="agentA")
    assert (Path(fleet.claim._breadcrumb_dir()) / "1120.json").exists()

    fleet.run(["release", "1120"], machine="boxA", agent="agentA",
              monkeypatch=monkeypatch)

    assert not (Path(fleet.claim._breadcrumb_dir()) / "1120.json").exists()
    rc = fleet.run(["status"], machine="boxA", agent="agentA",
                   monkeypatch=monkeypatch)
    assert rc == 0
    assert "CLAIM LOST" not in capsys.readouterr().err


# --- the atomicity primitive must be untouched -------------------------------


def test_ref_create_is_still_the_test_and_set(fleet, monkeypatch):
    _claim(fleet, 1200, monkeypatch, agent="agentA")
    rc = fleet.run(["claim", "1200", "--no-reap"], machine="boxA",
                   agent="agentB", monkeypatch=monkeypatch)
    assert rc == 3


def test_a_deleted_worktree_stops_protecting_the_claim(fleet, monkeypatch):
    """The escape hatch on the safety guard.

    A worktree that holds work protects its claim indefinitely, which is the
    point — but it must be possible to end that. Removing the worktree makes
    git call it prunable, and `git status` there fails; a naive reader would
    see the failure as "unpushed work" and protect the branch forever.
    """
    import shutil

    branch = _claim(fleet, 1300, monkeypatch, ttl=60)
    wt = fleet.worktree("wt1300", branch)
    fleet.dirty(wt)
    fleet.hub.advance(600)
    assert fleet.claim._holders_with_work(fleet.claim._local_holders(branch))

    shutil.rmtree(wt)
    assert fleet.claim._local_holders(branch) == []

    fleet.run(["reap", "--issue", "1300", "--no-auto-heartbeat"],
              machine="boxA", monkeypatch=monkeypatch)
    assert branch in fleet.hub.ref_deletes()
