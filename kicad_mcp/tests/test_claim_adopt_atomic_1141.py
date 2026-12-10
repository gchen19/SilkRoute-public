"""#1141 — taking a claim must be a test-and-set on EVERY path, adoption too.

The protocol's safety story was one API call: ``POST /git/refs`` for the work
branch returns 422 when the ref already exists, so of two agents racing for an
issue exactly one gets a branch and the other exits 3.

``--adopt`` never went through it. It exists precisely for a branch whose ref
is ALREADY there — one predating the protocol, or one the reaper handed off —
so there was no create-or-fail step in it and nothing serialised two agents
adopting the same branch at the same moment. Both wrote a claim comment
(last-write-wins), both took ``in-progress``, both believed they held the
issue: #1131's duplications through a different door. #1139 widened that door
on purpose, because the reaper now KEEPS a ref whenever it cannot prove nothing
would be lost, and every kept ref is an adopt candidate.

The fix is one shared primitive: a lock ref in a namespace of its own,
``refs/silkroute-claims/<issue>``, which is a create-or-fail whether or not the
branch exists. It points at a blob naming its holder — only meaningful now that
#1140 made identities per-session rather than per-box.

WHY THIS FILE SPAWNS PROCESSES
------------------------------------------------------------------------------
The defect is a MISSING test-and-set, and a sequential test cannot see one. Two
calls in a row into the same interpreter pass against the broken code and the
fixed code alike: the first finishes before the second starts, so the second
correctly finds the issue taken. The bug only exists when both are in flight.

So the two tests that carry the definition of done run two REAL ``claim.py``
processes, and:

  * ``origin`` is a real bare repo. The lock create is ``git update-ref
    --stdin`` with the ``create`` verb, which verifies the ref does not exist
    under git's own ref lock — a genuine compare-and-swap between processes,
    not a stub returning what the test wants.
  * a rendezvous BARRIER inside the fake ``gh`` holds each process at the read
    that begins an acquisition, and again at the lock create, until both have
    arrived. Both are therefore provably inside the critical section at the
    same instant. ``test_the_race_harness_actually_races`` asserts the barrier
    released rather than timed out, because a barrier that times out silently
    would turn every test here into a sequential one that proves nothing.
  * comments and labels are plain last-write-wins JSON, exactly like the real
    API, so a double win is VISIBLE as two claim comments rather than being
    prevented by the harness.

Reverting `_acquire_lock` out of the adopt path and re-running
``test_two_concurrent_adopts_exactly_one_wins`` gives two winners and two claim
comments — measured, not assumed.

The rest of the file is the in-process harness (#1139's), for the properties
that are about behaviour rather than timing: re-entrancy, the pre-#1141 claims
that are live on this box right now, and where the lock is dropped.
"""
from __future__ import annotations

import json
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from tests import test_claim_liveness_1131 as harness

_git = harness._git
_CLAIM_PY = Path(__file__).resolve().parents[2] / ".github" / "claim.py"
NWO = harness.NWO


# =============================================================================
# the multi-process harness
# =============================================================================

FAKE_GH = r'''#!@@PYTHON@@
"""A concurrency-safe GitHub stand-in for #1141's race tests.

Two real claim.py processes drive this at once, so unlike the in-process
FakeHub it cannot keep state in memory:

  * refs live in a real bare repo, and creating one is `git update-ref --stdin`
    with the `create` verb. THAT is the test-and-set under test; this script
    adds no locking of its own around it.
  * comments and labels are JSON under an flock. Last-write-wins is deliberate:
    two adopters both writing a claim comment is what the bug looked like, and
    a harness that prevented it would hide the thing being measured.
  * `barrier(name)` blocks until every racer has reached the same point, so the
    processes are concurrent by construction instead of by luck.
"""
import base64
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone

STATE = os.environ["FAKEHUB_STATE"]
NWO = "@@NWO@@"
ORIGIN = os.path.join(STATE, "origin.git")
ME = os.environ.get("FAKEHUB_AGENT", str(os.getpid()))
GIT_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
    "PATH": "/usr/bin:/bin", "HOME": STATE,
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
}


def git(*args, stdin=None, check=True):
    proc = subprocess.run(["git", *args], cwd=ORIGIN, input=stdin,
                          capture_output=True, text=True, env=GIT_ENV)
    if check and proc.returncode != 0:
        raise SystemExit("fake-gh: git %s: %s" % (args, proc.stderr))
    return proc


def log(event, **detail):
    with open(os.path.join(STATE, "calls.log"), "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.write(json.dumps(dict(agent=ME, event=event, **detail)) + "\n")


class Store:
    """comments + labels: last-write-wins, locked only for file integrity."""

    def __enter__(self):
        self.fh = open(os.path.join(STATE, "state.json"), "r+")
        fcntl.flock(self.fh, fcntl.LOCK_EX)
        self.data = json.load(self.fh)
        return self.data

    def __exit__(self, *exc):
        self.fh.seek(0)
        self.fh.truncate()
        json.dump(self.data, self.fh)
        self.fh.flush()
        fcntl.flock(self.fh, fcntl.LOCK_UN)
        self.fh.close()


def barrier(name):
    """Release every racer together, once each, at this point."""
    n = int(os.environ.get("FAKEHUB_BARRIER_N", "0"))
    if n < 2:
        return
    d = os.path.join(STATE, "barrier", name)
    os.makedirs(d, exist_ok=True)
    mine = os.path.join(d, ME)
    if os.path.exists(mine):
        return  # this claim.py process already passed this barrier
    open(mine, "w").close()
    deadline = time.time() + float(os.environ.get("FAKEHUB_BARRIER_TIMEOUT", "30"))
    while len(os.listdir(d)) < n:
        if time.time() > deadline:
            log("barrier-timeout", barrier=name)
            return
        time.sleep(0.002)
    log("barrier-pass", barrier=name)


def jq(expr, data):
    """The object-construction subset claim.py uses: `{k: .a.b, k2: .c}`."""
    m = re.fullmatch(r"\{(.*)\}", (expr or "").strip(), re.S)
    if not m:
        return data
    out = {}
    for part in m.group(1).split(","):
        key, _, path = part.partition(":")
        cur = data
        for seg in path.strip().lstrip(".").split("."):
            cur = cur.get(seg) if isinstance(cur, dict) else None
        out[key.strip()] = cur
    return out


def ok(payload, expr=None):
    print(json.dumps(jq(expr, payload)))
    raise SystemExit(0)


def fail(msg):
    print(msg, file=sys.stderr)
    raise SystemExit(1)


def all_refs():
    out = {}
    for line in git("show-ref", check=False).stdout.splitlines():
        sha, _, ref = line.partition(" ")
        out[ref] = sha
    return out


def handle_api(argv):
    method = "GET"
    if argv[:1] == ["-X"]:
        method, argv = argv[1], argv[2:]
    expr = None
    if "--jq" in argv:
        i = argv.index("--jq")
        expr = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    if argv[:1] == ["-i"]:  # `api -i rate_limit` — the server clock
        stamp = datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")
        print("HTTP/2 200\ndate: " + stamp + "\n\n{}")
        raise SystemExit(0)
    path = argv[0]
    fields = {}
    for i, tok in enumerate(argv):
        if tok == "-f":
            k, _, v = argv[i + 1].partition("=")
            fields[k] = v
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    m = re.fullmatch(r"repos/" + NWO + r"/issues/(\d+)/comments", path)
    if m:
        num = m.group(1)
        if "body" in fields:
            with Store() as st:
                st["next_id"] += 1
                cid = st["next_id"]
                st["comments"].setdefault(num, []).append(
                    {"id": cid, "body": fields["body"], "updated_at": stamp})
            log("comment-write", issue=num, id=cid)
            ok({"id": cid}, expr)
        barrier("acquire-read")
        with Store() as st:
            ok(st["comments"].get(num, []), expr)

    m = re.fullmatch(r"repos/" + NWO + r"/issues/comments/(\d+)", path)
    if m:
        cid = int(m.group(1))
        with Store() as st:
            for lst in st["comments"].values():
                for i, c in enumerate(list(lst)):
                    if c["id"] != cid:
                        continue
                    if method == "DELETE":
                        lst.pop(i)
                    else:
                        c["body"] = fields["body"]
                        c["updated_at"] = stamp
                    ok({"id": cid}, expr)
        fail("no such comment")

    if path == "repos/" + NWO + "/git/blobs" and "content" in fields:
        sha = git("hash-object", "-w", "--stdin", "-t", "blob",
                  stdin=fields["content"]).stdout.strip()
        ok({"sha": sha}, expr)

    m = re.fullmatch(r"repos/" + NWO + r"/git/blobs/([0-9a-f]{40})", path)
    if m:
        raw = git("cat-file", "-p", m.group(1)).stdout
        ok({"sha": m.group(1), "encoding": "base64",
            "content": base64.b64encode(raw.encode()).decode()}, expr)

    m = re.fullmatch(r"repos/" + NWO + r"/git/refs/(.+)", path)
    if m and method == "DELETE":
        ref = "refs/" + m.group(1)
        if ref not in all_refs():
            fail("Reference does not exist")
        git("update-ref", "-d", ref)
        log("ref-delete", ref=ref)
        ok({}, expr)

    if path == "repos/" + NWO + "/git/refs":
        ref = fields["ref"]
        if ref.startswith("refs/silkroute-claims/"):
            barrier("lock-create")
        # THE test-and-set: `create` verifies the ref is absent under git's own
        # ref lock. Nothing in this script serialises it.
        proc = git("update-ref", "--stdin",
                   stdin="create %s %s\n" % (ref, fields["sha"]), check=False)
        log("ref-create", ref=ref, won=proc.returncode == 0)
        if proc.returncode != 0:
            fail("Reference already exists")
        ok({}, expr)

    m = re.fullmatch(r"repos/" + NWO + r"/git/ref/(.+)", path)
    if m:
        sha = all_refs().get("refs/" + m.group(1))
        if not sha:
            fail("Not Found")
        kind = git("cat-file", "-t", sha).stdout.strip()
        ok({"object": {"sha": sha, "type": kind}}, expr)

    m = re.fullmatch(r"repos/" + NWO + r"/compare/(.+)\.\.\.(.+)", path)
    if m:
        n = git("rev-list", "--count", m.group(1) + ".." + m.group(2),
                check=False).stdout.strip() or "0"
        ok({"ahead_by": int(n)}, expr)

    fail("fake-gh: unhandled api path " + path)


def main(argv):
    log("call", argv=argv)
    if argv[:4] == ["repo", "view", "--json", "nameWithOwner"]:
        ok({"nameWithOwner": NWO})
    if argv[0] == "api":
        handle_api(argv[1:])
    if argv[0] == "pr" and argv[1] == "list":
        ok([])
    if argv[0] == "issue":
        if argv[1] == "view":
            num = argv[2]
            with Store() as st:
                labels = st["labels"].get(num, [])
                title = st["titles"].get(num, "issue " + num)
            ok({"number": int(num), "title": title, "state": "OPEN",
                "labels": [{"name": n} for n in labels],
                "url": "https://github.com/" + NWO + "/issues/" + num})
        if argv[1] == "edit":
            num = argv[2]
            with Store() as st:
                bag = set(st["labels"].get(num, []))
                for i, tok in enumerate(argv):
                    if tok == "--add-label":
                        bag.add(argv[i + 1])
                    elif tok == "--remove-label":
                        bag.discard(argv[i + 1])
                st["labels"][num] = sorted(bag)
            raise SystemExit(0)
        if argv[1] == "list":
            ok([])
    fail("fake-gh: unhandled " + str(argv))


main(sys.argv[1:])
'''


class Race:
    """A bare origin, N clones, and a fake `gh` all N of them share."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.state = root / "state"
        self.origin = self.state / "origin.git"
        (self.state / "barrier").mkdir(parents=True, exist_ok=True)
        self.origin.mkdir()
        _git("init", "--bare", "-b", "main", ".", cwd=self.origin)
        (self.state / "state.json").write_text(json.dumps(
            {"comments": {}, "labels": {}, "titles": {}, "next_id": 1000}))
        (self.state / "calls.log").write_text("")

        seed = root / "seed"
        seed.mkdir()
        _git("init", "-b", "main", ".", cwd=seed)
        (seed / "README").write_text("seed\n")
        _git("add", "-A", cwd=seed)
        _git("commit", "-m", "seed", cwd=seed)
        _git("remote", "add", "origin", str(self.origin), cwd=seed)
        _git("push", "-u", "origin", "main", cwd=seed)

        bindir = root / "bin"
        bindir.mkdir()
        self.gh = bindir / "gh"
        self.gh.write_text(
            FAKE_GH.replace("@@PYTHON@@", sys.executable).replace("@@NWO@@", NWO))
        self.gh.chmod(self.gh.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP)

    # -- scenario setup ----------------------------------------------------
    def title(self, issue: int, text: str) -> None:
        data = json.loads((self.state / "state.json").read_text())
        data["titles"][str(issue)] = text
        (self.state / "state.json").write_text(json.dumps(data))

    def handed_off_branch(self, issue: int, slug: str) -> str:
        """A branch the reaper KEPT: commits on it, and no claim record.

        The #1139 population, and the only thing `--adopt` is for.
        """
        branch = f"fix/{issue}-{slug}"
        wt = self.root / f"seed-{issue}"
        _git("clone", str(self.origin), str(wt), cwd=self.root)
        _git("switch", "-c", branch, cwd=wt)
        (wt / f"work-{issue}.txt").write_text("half-finished\n")
        _git("add", "-A", cwd=wt)
        _git("commit", "-m", "wip", cwd=wt)
        _git("push", "-u", "origin", branch, cwd=wt)
        return branch

    def clone(self, name: str) -> Path:
        path = self.root / name
        _git("clone", str(self.origin), str(path), cwd=self.root)
        return path

    # -- running -----------------------------------------------------------
    def env(self, agent: str, racers: int) -> dict:
        return {
            "PATH": f"{self.gh.parent}:/usr/bin:/bin",
            "HOME": str(self.root),
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
            "FAKEHUB_STATE": str(self.state),
            "FAKEHUB_AGENT": agent,
            "FAKEHUB_BARRIER_N": str(racers),
            "FAKEHUB_BARRIER_TIMEOUT": "30",
            "SILKROUTE_AGENT": agent,
        }

    def race(self, argv: list[str], agents=("agentA", "agentB")) -> dict:
        """Start one claim.py process per agent and let them collide."""
        procs = {}
        for agent in agents:
            cwd = self.clone(f"checkout-{agent}")
            procs[agent] = subprocess.Popen(
                [sys.executable, str(_CLAIM_PY), *argv],
                cwd=str(cwd), env=self.env(agent, len(agents)),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
        out = {}
        for agent, proc in procs.items():
            stdout, stderr = proc.communicate(timeout=180)
            out[agent] = (proc.returncode, stdout, stderr)
        return out

    # -- reading the outcome ------------------------------------------------
    def events(self) -> list[dict]:
        return [json.loads(x) for x in
                (self.state / "calls.log").read_text().splitlines() if x.strip()]

    def claim_payloads(self, issue: int) -> list[dict]:
        data = json.loads((self.state / "state.json").read_text())
        out = []
        for c in data["comments"].get(str(issue), []):
            _, _, tail = c["body"].partition("```silkroute-claim\n")
            body, _, _ = tail.partition("\n```")
            if body:
                out.append(json.loads(body))
        return out

    def refs(self) -> dict[str, str]:
        out = {}
        for line in _git("show-ref", cwd=self.origin).splitlines():
            sha, _, ref = line.partition(" ")
            out[ref] = sha
        return out

    def lock_holder(self, issue: int) -> dict | None:
        sha = self.refs().get(f"refs/silkroute-claims/{issue}")
        if sha is None:
            return None
        return json.loads(_git("cat-file", "-p", sha, cwd=self.origin))


@pytest.fixture
def race(tmp_path):
    return Race(tmp_path)


# =============================================================================
# THE DEFINITION OF DONE — two processes, one winner
# =============================================================================


def test_two_concurrent_adopts_exactly_one_wins(race):
    """#1141's definition of done.

    A branch the reaper handed off, two agents running `claim --adopt` at the
    same instant. Before the fix both took it: adoption skipped the branch-ref
    create-or-fail (the branch is already there — that is what adoption MEANS),
    so nothing stood between them and both wrote a claim comment.
    """
    race.title(1141, "adopt is not atomic")
    branch = race.handed_off_branch(1141, "adopt-is-not-atomic")

    results = race.race(["claim", "1141", "--adopt", "--ttl", "60"])

    codes = sorted(rc for rc, _, _ in results.values())
    assert codes == [0, 3], (
        "exactly one adopter must win and the other must exit 3; got "
        f"{ {a: r[0] for a, r in results.items()} }\n"
        + "\n".join(f"--- {a} rc={r[0]}\n{r[1]}\n{r[2]}" for a, r in results.items())
    )

    payloads = race.claim_payloads(1141)
    assert len(payloads) == 1, (
        f"two agents wrote a claim record: {[p['agent'] for p in payloads]}")

    winner = next(a for a, r in results.items() if r[0] == 0)
    loser = next(a for a, r in results.items() if r[0] == 3)
    assert payloads[0]["agent"] == winner
    assert payloads[0]["branch"] == branch

    # The lock ref survives the race and NAMES its holder (#1140 made that
    # meaningful; before it, every agent on a box shared the box's name).
    holder = race.lock_holder(1141)
    assert holder is not None
    assert holder["agent"] == winner
    assert holder["mode"] == "adopt"
    assert holder["branch"] == branch

    # The loser is told who beat it, not just that it lost.
    assert winner in results[loser][2]
    assert "refs/silkroute-claims/1141" in results[loser][2]

    # And the branch itself is untouched: adoption never recreates it.
    assert f"refs/heads/{branch}" in race.refs()


def test_the_race_harness_actually_races(race):
    """The guard on every test above: a barrier that TIMED OUT proves nothing.

    If the two processes never met, each ran alone and would have "won"
    against the broken code too. So assert that both reached the acquisition
    read and both reached the lock create, and that neither timed out waiting.
    """
    race.title(1141, "adopt is not atomic")
    race.handed_off_branch(1141, "adopt-is-not-atomic")
    race.race(["claim", "1141", "--adopt", "--ttl", "60"])

    events = race.events()
    assert not [e for e in events if e["event"] == "barrier-timeout"], (
        "a barrier timed out — the processes did not overlap, so the test "
        "degenerated into two sequential runs")

    for name in ("acquire-read", "lock-create"):
        arrived = {e["agent"] for e in events
                   if e["event"] == "barrier-pass" and e["barrier"] == name}
        assert arrived == {"agentA", "agentB"}, (
            f"only {arrived} reached the {name} barrier")

    # Both were inside the critical section; the ref create arbitrated.
    attempts = [e for e in events if e["event"] == "ref-create"
                and e["ref"] == "refs/silkroute-claims/1141"]
    assert len(attempts) == 2, attempts
    assert [e["won"] for e in attempts].count(True) == 1, attempts


def test_two_concurrent_ordinary_claims_exactly_one_wins(race):
    """The path that was already safe must STAY safe on the shared primitive.

    The lock moved off the work branch, so this is a genuine regression risk,
    not a formality: if the new ref were re-entrant for strangers, or taken
    after the branch instead of before, the ordinary loser would stop exiting 3.
    """
    race.title(1200, "an ordinary unclaimed issue")

    results = race.race(["claim", "1200", "--ttl", "60"])

    codes = sorted(rc for rc, _, _ in results.values())
    assert codes == [0, 3], {a: r[0] for a, r in results.items()}
    assert len(race.claim_payloads(1200)) == 1

    winner = next(a for a, r in results.items() if r[0] == 0)
    branch = "fix/1200-an-ordinary-unclaimed-issue"
    assert f"refs/heads/{branch}" in race.refs()
    assert race.lock_holder(1200)["agent"] == winner
    assert race.lock_holder(1200)["mode"] == "claim"


# =============================================================================
# behaviour, in-process (#1139's harness)
# =============================================================================


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    build = getattr(harness.fleet, "__wrapped__", harness.fleet)
    return build(tmp_path, monkeypatch)


def _handed_off(fleet, issue, monkeypatch, *, agent="agentA") -> str:
    """Claim, commit, then hand off exactly as the reaper does."""
    branch = harness._claim(fleet, issue, monkeypatch, agent=agent)
    wt = fleet.worktree(f"wt{issue}", branch)
    fleet.commit(wt)
    fleet.push(wt, branch)
    fleet.hub.handoff(issue)
    return branch


def test_the_reaper_hands_off_a_lock_the_next_agent_can_win(fleet, monkeypatch):
    """The whole population #1141 is about.

    #1139's reaper KEEPS the ref whenever it cannot prove nothing is lost, and
    the next agent adopts. If the handoff left the dead agent's lock standing,
    every handed-off issue would be permanently unadoptable — the fix would
    have replaced a race with a deadlock.
    """
    branch = harness._claim(fleet, 1142, monkeypatch, agent="agentA")
    wt = fleet.worktree("wt1142", branch)
    fleet.commit(wt)
    fleet.push(wt, branch)
    assert fleet.hub.lock_holder(1142)["agent"] == "agentA"

    fleet.hub.advance(600)
    fleet.run(["reap"], machine="boxA", agent="agentC", monkeypatch=monkeypatch)

    assert branch in fleet.hub.refs(), "the reaper must keep a branch with commits"
    assert fleet.hub.lock_holder(1142) is None, "the handoff must drop the lock"

    rc = fleet.run(["claim", "1142", "--adopt"], machine="boxA", agent="agentB",
                   monkeypatch=monkeypatch)
    assert rc == 0
    assert fleet.hub.claim_payload(1142)["agent"] == "agentB"
    assert fleet.hub.lock_holder(1142)["agent"] == "agentB"


def test_release_drops_the_lock(fleet, monkeypatch):
    """A lock that outlives its claim makes the issue unclaimable forever."""
    harness._claim(fleet, 1143, monkeypatch, agent="agentA")
    assert fleet.hub.lock_holder(1143) is not None

    fleet.run(["release", "1143"], machine="boxA", agent="agentA",
              monkeypatch=monkeypatch)
    assert fleet.hub.lock_holder(1143) is None


def test_a_release_by_a_stranger_does_not_steal_the_lock(fleet, monkeypatch):
    """`release` with no claim record must not become a way to break a lock.

    The identity gate at the top of `cmd_release` only fires when there IS a
    claim comment; without one, anybody may release. That must not extend to
    somebody else's in-flight acquisition.
    """
    harness._claim(fleet, 1144, monkeypatch, agent="agentA")
    fleet.hub.comments[1144] = []  # record gone, lock still agentA's

    fleet.run(["release", "1144"], machine="boxA", agent="agentB",
              monkeypatch=monkeypatch)
    assert fleet.hub.lock_holder(1144)["agent"] == "agentA"

    fleet.run(["release", "1144", "--force"], machine="boxA", agent="agentB",
              monkeypatch=monkeypatch)
    assert fleet.hub.lock_holder(1144) is None


def test_adopting_our_own_lock_is_re_entrant(fleet, monkeypatch):
    """An agent must never be refused by its own lock.

    Adoption is not one atomic write — lock, comment, label, assignee — so a
    process killed part way leaves its own ref up. Refusing it on the retry
    would strand the agent outside its own work, which is the #920 shape.
    """
    _handed_off(fleet, 1145, monkeypatch)
    rc = fleet.run(["claim", "1145", "--adopt"], machine="boxA", agent="agentB",
                   monkeypatch=monkeypatch)
    assert rc == 0

    fleet.hub.comments[1145] = []  # the comment write lost; the lock stands
    rc = fleet.run(["claim", "1145", "--adopt"], machine="boxA", agent="agentB",
                   monkeypatch=monkeypatch)
    assert rc == 0, "agentB was refused by agentB's own lock"
    assert fleet.hub.claim_payload(1145)["agent"] == "agentB"


def test_a_pre_1141_live_claim_keeps_working_and_gains_a_lock(fleet, monkeypatch):
    """There are claims on this box that were taken before the lock existed.

    Such a claim has a branch and a comment and NO lock ref. Its owner must be
    able to re-acquire it (the new ref must not lock anyone out of live work),
    a stranger must still be refused, and the lock should be backfilled so the
    claim ends up on the current scheme.
    """
    branch = harness._claim(fleet, 1146, monkeypatch, agent="agentA")
    _git("update-ref", "-d", "refs/silkroute-claims/1146", cwd=fleet.hub.origin)
    assert fleet.hub.lock_holder(1146) is None  # a pre-#1141 claim, exactly

    rc = fleet.run(["claim", "1146"], machine="boxA", agent="agentB",
                   monkeypatch=monkeypatch)
    assert rc == 3, "a stranger must still be refused by the claim comment"
    assert fleet.hub.claim_payload(1146)["agent"] == "agentA"

    rc = fleet.run(["claim", "1146"], machine="boxA", agent="agentA",
                   monkeypatch=monkeypatch)
    assert rc == 0, "the owner must re-acquire its own pre-#1141 claim"
    assert fleet.hub.claim_payload(1146)["branch"] == branch
    holder = fleet.hub.lock_holder(1146)
    assert holder is not None and holder["agent"] == "agentA"
    assert holder["mode"] == "reacquire"


def test_force_breaks_a_lock_and_says_whose(fleet, monkeypatch):
    """`--force` is this command's deliberate override; it takes the lock too.

    Otherwise the message that tells an agent to re-run with `--force` would
    hand it straight into a second refusal it has no flag for.
    """
    _handed_off(fleet, 1147, monkeypatch)
    fleet.run(["claim", "1147", "--adopt"], machine="boxA", agent="agentB",
              monkeypatch=monkeypatch)
    fleet.hub.handoff(1147)
    # a lock left standing by a dead agent, with the claim record already gone
    _git("update-ref", "refs/silkroute-claims/1147",
         _git("hash-object", "-w", "--stdin", "-t", "blob",
              cwd=fleet.hub.origin,
              stdin=json.dumps({"machine": "boxA", "agent": "agentB",
                                "branch": "fix/1147-x", "mode": "adopt",
                                "taken_at": "2026-08-23T12:00:00Z",
                                "ttl_minutes": 240})),
         cwd=fleet.hub.origin)

    rc = fleet.run(["claim", "1147", "--adopt"], machine="boxA", agent="agentD",
                   monkeypatch=monkeypatch)
    assert rc == 3

    rc = fleet.run(["claim", "1147", "--adopt", "--force"], machine="boxA",
                   agent="agentD", monkeypatch=monkeypatch)
    assert rc == 0
    assert fleet.hub.lock_holder(1147)["agent"] == "agentD"


# --- the lock must not become a new way to get permanently stuck -------------


def _orphan_lock(fleet, issue: int, taken_at: str, ttl: int = 240) -> None:
    """A lock ref with no claim record: a process killed mid-acquisition."""
    sha = _git("hash-object", "-w", "--stdin", "-t", "blob",
               cwd=fleet.hub.origin,
               stdin=json.dumps({"machine": "boxA", "agent": "agentGhost",
                                 "branch": "", "mode": "claim",
                                 "taken_at": taken_at, "ttl_minutes": ttl}))
    _git("update-ref", f"refs/silkroute-claims/{issue}", sha, cwd=fleet.hub.origin)


def test_a_fresh_orphan_lock_is_left_alone(fleet, monkeypatch):
    """Within its TTL the lock is presumed live — that is the whole point."""
    _orphan_lock(fleet, 1148, "2026-08-23T11:55:00Z")  # 5 min old
    fleet.run(["reap", "--issue", "1148"], machine="boxA", agent="agentB",
              monkeypatch=monkeypatch)
    assert fleet.hub.lock_holder(1148) is not None


def test_an_expired_orphan_lock_is_broken_by_the_reaper(fleet, monkeypatch):
    """A process killed between taking the lock and writing the claim comment
    would otherwise leave the issue unclaimable forever, with no TTL anywhere
    to expire it. The reaper closes that the way it closes everything else."""
    _orphan_lock(fleet, 1149, "2026-08-23T11:55:00Z", ttl=60)
    fleet.hub.advance(120)

    fleet.hub.titles[1149] = "an issue whose lock was orphaned"
    rc = fleet.run(["claim", "1149"], machine="boxA", agent="agentB",
                   monkeypatch=monkeypatch)
    assert rc == 0, "the opportunistic reap must break an expired orphan lock"
    assert fleet.hub.lock_holder(1149)["agent"] == "agentB"


def test_break_lock_is_the_escape_hatch_for_an_unreadable_lock(fleet, monkeypatch):
    """A lock whose record cannot be parsed has no TTL to expire, so the reaper
    leaves it alone rather than guessing. `--break-lock` is the deliberate act.
    """
    sha = _git("hash-object", "-w", "--stdin", "-t", "blob",
               cwd=fleet.hub.origin, stdin="not json at all\n")
    _git("update-ref", "refs/silkroute-claims/1150", sha, cwd=fleet.hub.origin)

    fleet.run(["reap", "--issue", "1150"], machine="boxA", agent="agentB",
              monkeypatch=monkeypatch)
    assert fleet.hub.lock_holder(1150) is not None, (
        "an unreadable lock is still a HELD lock")

    fleet.run(["reap", "--issue", "1150", "--break-lock"], machine="boxA",
              agent="agentB", monkeypatch=monkeypatch)
    assert "refs/silkroute-claims/1150" not in fleet.hub.all_refs()


def test_the_lock_namespace_is_invisible_to_branch_listings(fleet, monkeypatch):
    """`refs/silkroute-claims/*` must not show up as branches, or every claim
    would look like a stray branch to `git branch -r`, to `_remote_branches`,
    and to GitHub's branch list."""
    branch = harness._claim(fleet, 1151, monkeypatch, agent="agentA")
    assert fleet.hub.lock_holder(1151) is not None
    assert set(fleet.hub.refs()) == {"main", branch}

    listed = _git("ls-remote", "--heads", str(fleet.hub.origin), cwd=fleet.repo)
    assert "silkroute-claims" not in listed
